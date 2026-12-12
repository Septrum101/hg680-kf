#!/usr/bin/env python3
"""TFTP server for U-Boot: `tftpput` uploads (WRQ) into --root, and optionally `tftp` downloads
(RRQ) of files from --read-root.

    python3 tools/tftpsrv.py --root work/emmc-backup --allow A.B.C.D --port 6969

U-Boot side: `setenv tftpdstp 6969` (otherwise it talks to port 69, which needs root on the Mac).
Only hosts in --allow are served and remote names are reduced to a safe basename (--allow has no
default, 2026-12-10: until then the author's network was: the tools that start this server themselves give the box's address). The blksize /
windowsize / tsize options are honoured. An upload is written to <name>.partial and renamed to
<name> when its last (short) block arrives; downloads are retransmitted window by window.
"""
import argparse
import datetime
import ipaddress
import os
import re
import socket
import struct
import sys
import time

OP_RRQ, OP_WRQ, OP_DATA, OP_ACK, OP_ERR, OP_OACK = 1, 2, 3, 4, 5, 6
MAX_BLKSIZE = 65464
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
IDLE_TIMEOUT = 60.0          # seconds without packets before a transfer is abandoned
KEEP_DONE = 120.0            # keep finished transfers around to re-ACK retransmits

_LOG_FP = None


def log(msg):
    line = "%s %s" % (datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3], msg)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    if _LOG_FP:
        _LOG_FP.write(line + "\n")
        _LOG_FP.flush()


class Transfer:
    def __init__(self, root, name, blksize, windowsize, tsize, peer):
        self.path = os.path.join(root, name)
        self.fp = open(self.path + ".partial", "wb")
        self.name = name
        self.blksize = blksize
        self.windowsize = windowsize
        self.tsize = tsize
        self.peer = peer
        self.last = 0              # last block stored (unwrapped counter)
        self.nbytes = 0
        self.block_count = 0
        self.dups = 0
        self.start = time.monotonic()
        self.last_rx = self.start
        self.done_at = None

    def finish(self):
        self.fp.close()
        os.rename(self.path + ".partial", self.path)
        self.done_at = time.monotonic()
        dt = self.done_at - self.start
        log("DONE %-28s %11d bytes in %6.1fs (%.2f MB/s), tsize=%s%s" % (
            self.name, self.nbytes, dt, self.nbytes / dt / 1e6 if dt else 0, self.tsize,
            "" if self.tsize in (None, self.nbytes) else " !! SIZE MISMATCH"))

    def abandon(self):
        self.fp.close()
        log("ABANDONED %s after %d bytes" % (self.name, self.nbytes))
        try:
            os.remove(self.path + ".partial")
        except OSError:
            pass


class ReadTransfer:
    """One RRQ: blocks of --read-root file, resent a window at a time until the client ACKs the end."""

    def __init__(self, path, blksize, windowsize, peer):
        self.data = open(path, "rb").read()
        self.name = os.path.basename(path)
        self.blksize = blksize
        self.windowsize = windowsize
        self.peer = peer
        nblocks = (len(self.data) + blksize - 1) // blksize
        self.last_block = nblocks + 1 if len(self.data) % blksize == 0 else nblocks   # empty final block on a multiple
        self.acked = 0          # highest block the client has ACKed (unwrapped)
        self.sent = 0           # highest block put on the wire
        self.start = time.monotonic()
        self.last_rx = self.start
        self.done_at = None

    def send_window(self, sock, resend=False):
        """Keep up to `windowsize` unACKed blocks in flight; `resend` repeats the open window."""
        lo = self.acked + 1 if resend else max(self.acked + 1, self.sent + 1)
        hi = min(self.acked + self.windowsize, self.last_block)
        for n in range(lo, hi + 1):
            off = (n - 1) * self.blksize
            sock.sendto(struct.pack("!HH", OP_DATA, n % 65536) + self.data[off:off + self.blksize], self.peer)
        self.sent = max(self.sent, hi)


def parse_options(rest):
    fields = rest.split(b"\0")
    if len(fields) < 2 or fields[-1] != b"":
        return None, None, None, None
    name = fields[0].decode("ascii", "replace")
    mode = fields[1].decode("ascii", "replace").lower()
    opts = {}
    try:
        for k, v in zip(fields[2::2], fields[3::2]):
            opts[k.decode("ascii", "replace").lower()] = v.decode("ascii", "replace")
    except Exception:                                      # noqa: BLE001
        return name, mode, None, None
    return name, mode, opts, None


def serve(sock, root, read_root, allow, log):
    transfers = {}                         # WRQ uploads
    reads = {}                             # RRQ downloads
    while True:
        try:
            data, peer = sock.recvfrom(65536)
        except socket.timeout:
            data = None
        now = time.monotonic()
        for key in [k for k, t in transfers.items()
                    if now - (t.done_at or t.last_rx) > (KEEP_DONE if t.done_at else IDLE_TIMEOUT)]:
            t = transfers.pop(key)
            if t.done_at is None:
                t.abandon()
        for key, t in list(reads.items()):
            if t.done_at is not None:
                if now - t.done_at > 30.0:
                    reads.pop(key, None)
            elif now - t.last_rx > IDLE_TIMEOUT:
                reads.pop(key, None)
                log("ABANDONED download of %s (last ACK block %d)" % (t.name, t.acked))
            elif now - t.last_rx > 0.3:
                t.send_window(sock, resend=True)   # a packet was lost: repeat the open window
        if data is None:
            continue
        if not any(ipaddress.ip_address(peer[0]) in net for net in allow):
            continue
        if len(data) < 2:
            continue
        op = struct.unpack("!H", data[:2])[0]
        t = transfers.get(peer)
        if op == OP_RRQ:
            name, mode, opts, _ = parse_options(data[2:])
            if not read_root or not name or not SAFE_NAME.match(name):
                sock.sendto(struct.pack("!HH", OP_ERR, 2), peer)
                log("REFUSED RRQ from %s: %r" % (peer[0], name))
                continue
            path = os.path.join(read_root, name)
            if not os.path.isfile(path):
                sock.sendto(struct.pack("!HH", OP_ERR, 1), peer)       # file not found
                log("RRQ %s from %s: not found" % (name, peer[0]))
                continue
            size = os.path.getsize(path)
            blksize = 512
            windowsize = 1
            reply = []
            if opts:
                if "blksize" in opts:
                    try:
                        blksize = min(max(int(opts["blksize"]), 8), MAX_BLKSIZE)
                    except ValueError:
                        blksize = 512
                    reply.append(b"blksize\0%d\0" % blksize)
                if "windowsize" in opts:
                    try:
                        windowsize = min(max(int(opts["windowsize"]), 1), 128)
                    except ValueError:
                        windowsize = 1
                    reply.append(b"windowsize\0%d\0" % windowsize)
                if "tsize" in opts:
                    reply.append(b"tsize\0%d\0" % size)
            rt = ReadTransfer(path, blksize, windowsize, peer)
            reads[peer] = rt
            log("RRQ %s from %s: %d bytes blksize=%d windowsize=%d" % (name, peer[0], size, blksize, windowsize))
            if reply:
                sock.sendto(struct.pack("!H", OP_OACK) + b"".join(reply), peer)
            else:
                rt.send_window(sock)
            continue
        if op == OP_ACK and peer in reads:
            rt = reads[peer]
            b = struct.unpack("!H", data[2:4])[0]
            cand = rt.acked + ((b - (rt.acked % 65536)) % 65536)
            if rt.acked <= cand <= rt.sent:
                rt.acked = cand
            rt.last_rx = now
            if rt.acked >= rt.last_block and rt.done_at is None:
                rt.done_at = now
                log("SENT %-28s %11d bytes in %6.1fs (%.2f MB/s)" % (
                    rt.name, len(rt.data), now - rt.start, len(rt.data) / (now - rt.start) / 1e6))
            elif rt.done_at is None:
                rt.send_window(sock)
            continue
        if op == OP_WRQ:
            name, mode, opts, _ = parse_options(data[2:])
            if not name or not SAFE_NAME.match(name):
                sock.sendto(struct.pack("!HH", OP_ERR, 2), peer)       # access violation
                log("REFUSED WRQ from %s: bad name %r" % (peer[0], name))
                continue
            if mode not in ("octet", "binary", "netascii"):
                sock.sendto(struct.pack("!HH", OP_ERR, 0), peer)       # undefined error
                log("REFUSED WRQ from %s: mode %r" % (peer[0], mode))
                continue
            blksize = 512
            windowsize = 1
            tsize = None
            reply = []
            if opts:
                if "blksize" in opts:
                    try:
                        blksize = min(max(int(opts["blksize"]), 8), MAX_BLKSIZE)
                    except ValueError:
                        blksize = 512
                    reply.append(b"blksize\0%d\0" % blksize)
                if "windowsize" in opts:
                    try:
                        windowsize = min(max(int(opts["windowsize"]), 1), 128)
                    except ValueError:
                        windowsize = 1
                    reply.append(b"windowsize\0%d\0" % windowsize)
                if "tsize" in opts:
                    try:
                        tsize = int(opts["tsize"])
                    except ValueError:
                        tsize = None
                    reply.append(b"tsize\0%s\0" % opts["tsize"].encode())
            if t and t.done_at is None:
                t.abandon()
            t = Transfer(root, name, blksize, windowsize, tsize, peer)
            transfers[peer] = t
            log("WRQ %s from %s blksize=%d windowsize=%d tsize=%s" % (name, peer[0], blksize, windowsize, tsize))
            if reply:
                sock.sendto(struct.pack("!H", OP_OACK) + b"".join(reply), peer)
            else:
                sock.sendto(struct.pack("!HH", OP_ACK, 0), peer)
            continue
        if op == OP_DATA and t is not None:
            t.last_rx = time.monotonic()
            if len(data) < 4:
                continue
            block = struct.unpack("!H", data[2:4])[0]
            payload = data[4:]
            expected = (t.last + 1) % 65536       # block numbers on the wire wrap at 65536
            if t.done_at is None:
                if block == expected:
                    t.block_count += 1
                    if payload:
                        t.fp.write(payload)
                        t.nbytes += len(payload)
                        t.last += 1
                    if len(payload) < t.blksize or (t.tsize is not None and t.nbytes >= t.tsize):
                        t.finish()
                elif block == (t.last % 65536):
                    t.dups += 1
                else:
                    log("!! %s: out-of-order block %d (expected %d)" % (t.name, block, expected))
            sock.sendto(struct.pack("!HH", OP_ACK, t.last % 65536), peer)
            continue
        # ACK / ERROR from the client: nothing to do for a write-only server.
        if op == OP_ERR and t is not None and t.done_at is None:
            log("!! client error on %s: %r" % (t.name, data[4:]))
            transfers.pop(peer, None)
            t.abandon()


def main():
    global _LOG_FP
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, help="directory that receives the files")
    ap.add_argument("--port", type=int, default=6969, help="UDP port to listen on (default 6969)")
    ap.add_argument("--allow", action="append", required=True,
                    help="address or network allowed to talk to this server (repeatable); there is no default")
    ap.add_argument("--read-root", default=None, help="directory whose files may be downloaded (RRQ)")
    ap.add_argument("--log", default=None, help="also append the transfer log to this file")
    args = ap.parse_args()

    try:
        allow = [ipaddress.ip_network(n, strict=False) for n in args.allow]
    except ValueError as exc:          # an address or a network, and nothing else
        ap.error("--allow: %s" % exc)
    root = os.path.abspath(args.root)
    os.makedirs(root, exist_ok=True)
    _LOG_FP = open(args.log, "a") if args.log else None
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    except OSError:
        pass
    sock.bind(("0.0.0.0", args.port))
    sock.settimeout(1.0)
    if os.geteuid() == 0 and os.environ.get("SUDO_UID"):
        os.setgid(int(os.environ["SUDO_GID"]))
        os.setuid(int(os.environ["SUDO_UID"]))
    read_root = os.path.abspath(args.read_root) if args.read_root else None
    log("tftpsrv listening on UDP %d, root=%s, read-root=%s, allow=%s, uid=%d" % (
        args.port, root, read_root, ",".join(str(n) for n in allow), os.geteuid()))
    try:
        serve(sock, root, read_root, allow, log)
    except KeyboardInterrupt:
        pass
    finally:
        log("tftpsrv stopped")


if __name__ == "__main__":
    main()
