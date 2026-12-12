#!/usr/bin/env python3
"""Back up the box's eMMC from U-Boot over the network, driven through the serial console.

    python3 tools/uboot_dump.py --out work/emmc-backup --server A.B.C.D --ip E.F.G.H            # everything
    python3 tools/uboot_dump.py --out work/emmc-backup --server A.B.C.D --ip E.F.G.H --only bootargs,deviceinfo
    python3 tools/uboot_dump.py --out work/emmc-backup --server A.B.C.D --ip E.F.G.H --skip userdata,cache,backup

--server is this computer's address and --ip the box's static address while it is in U-Boot: both have
to be given (no address has a default, 2026-12-10: until then the author's network was), and tools/tftpsrv.py has to allow the box
(--allow E.F.G.H).
Needs tools/tftpsrv.py running on this Mac (UDP 6969) and the box on the same LAN.
Start this first, then power-cycle the board. It sends Ctrl+C until U-Boot drops to `fastboot#`,
applies a volatile network/TFTP setup (never `saveenv`), then for every partition chunk:

    mmc read 0 0x10000000 <blk> <cnt>  ->  crc32  ->  tftpput  ->  verify size + CRC32 locally

Finished chunks get a `<file>.crc` sidecar and are skipped on the next run. If the board resets
on its own (watchdog), it is intercepted again and the dump resumes where it stopped.
"""
import argparse
import datetime
import json
import os
import re
import sys
import threading
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from uart import Console, now  # noqa: E402

UBOOT_PROMPT_RE = re.compile(r"(?:^|[\r\n])[^\r\n]{0,48}fastboot# ?$")   # TFTP progress lines end in '#'

BLK = 512
ADDR = "0x10000000"
USER_MIB = 7396                       # eMMC user area seen with `mmc info`
DEFAULT_PARTS = [("fastboot", 2), ("bootargs", 0.5), ("bootargsbak", 0.5), ("recovery", 19),
                 ("deviceinfo", 2), ("securestore", 8), ("atf", 2), ("baseparam", 8), ("pqparam", 8),
                 ("dtbo", 2), ("logo", 10), ("logobak", 10), ("dfx", 20), ("recoverybak", 20),
                 ("boot", 60), ("misc", 20), ("trustedcore", 20), ("system", 1200), ("cache", 800),
                 ("vendor", 400), ("backup", 800), ("private", 50), ("cmcc", 256), ("userdata", None)]
SMALL_FIRST = {"bootargs", "bootargsbak", "fastboot", "deviceinfo", "securestore", "atf", "baseparam",
               "pqparam", "dtbo", "private", "misc", "boot", "recovery", "recoverybak", "trustedcore",
               "logo", "logobak", "dfx"}
FAIL_RE = re.compile(r"Retry count exceeded|ARP Retry count|TFTP error|TFTP server died|mmc read failed|"
                     r"ERROR!|Unknown command|is not alive|not supported", re.I)


class BoardReset(Exception):
    pass


class SessionError(Exception):
    pass


class MappingError(Exception):
    """The blocks read back are not where the partition table says they are."""


def say(msg, fp=None):
    line = "[%s] %s" % (now(), msg)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    if fp:
        fp.write(line + "\n")
        fp.flush()


def parse_blkdevparts(text):
    """`blkdevparts=mmcblk0:2M(fastboot),512K(bootargs),...,-(userdata)` -> [(name, MiB or None)]."""
    m = re.search(r"blkdevparts=mmcblk0:([^\r\n ]+)", text)
    if not m:
        return None
    parts = []
    for size, name in re.findall(r"(\d+[MK]|-)\((\w+)\)", m.group(1)):
        if size == "-":
            parts.append((name, None))
        else:
            parts.append((name, int(size[:-1]) / (1024.0 if size[-1] == "K" else 1.0)))
    return parts or None


def build_plan(parts, chunk_mib, only, skip):
    """[(dev, blk, cnt, name, label)] — dev 1/2 are the eMMC boot partitions, 0 the user area."""
    plan = [("boot0.bin", 1, 0, 0x2000), ("boot1.bin", 2, 0, 0x2000)]
    off = 0
    chunks_mib = chunk_mib * 1024 * 1024 // BLK
    for name, mib in parts:
        blocks = int(round(mib * 1024 * 1024 / BLK)) if mib else (USER_MIB * 2048 - off)
        if name in skip or (only and name not in only):
            off += blocks
            continue
        n = 0
        done = 0
        while done < blocks:
            cnt = min(chunks_mib, blocks - done)
            suffix = "" if n == 0 and cnt == blocks else ".part%02d" % n
            plan.append(("p_%s%s.bin" % (name, suffix), 0, off + done, cnt))
            done += cnt
            n += 1
        off += blocks
    # small, device-specific partitions first (ascending offset), big ones after
    def key(job):
        name = os.path.basename(job[0])
        small = any(("p_%s" % p) in name for p in SMALL_FIRST)
        return (0 if job[1] else 1 if small else 2, job[2])
    return sorted(plan, key=key)


class Dumper:
    def __init__(self, con, args, fp):
        self.con = con
        self.args = args
        self.fp = fp
        self.cur_dev = None
        self.speed = None          # bytes/s of the last tftpput
        self.jobs_done = 0
        self.jobs_failed = []

    # ---- serial helpers
    def run(self, cmd, timeout=20, label=None):
        """Send one command line, return the text printed before the next prompt."""
        con = self.con
        con.buf = ""
        con.send((cmd + "\r").encode())
        deadline = time.monotonic() + timeout
        while True:
            con.read_some()
            if "Bootrom start" in con.buf:
                raise BoardReset()
            if con.at_prompt() and time.monotonic() - con.last_rx > 0.4:
                out = con.buf.replace("\r\n", "\n").replace("\r", "\n")
                if UBOOT_PROMPT_RE.search(out.rstrip("\n")):
                    return out
            if con.stop.is_set():
                raise KeyboardInterrupt
            if time.monotonic() > deadline:
                raise SessionError("timeout (%ds) waiting for prompt after %r — tail: %r" % (
                    timeout, cmd[:60], con.buf[-300:]))
            time.sleep(0.03)

    def wait_uboot(self, wait):
        """Intercept the next boot (Ctrl+C) and settle at the prompt."""
        con = self.con
        con.breaking = True
        t = threading.Thread(target=con.breaker, args=(wait,), daemon=True)
        t.start()
        deadline = time.monotonic() + wait + 60
        nudged = time.monotonic()
        try:
            while time.monotonic() < deadline:
                con.read_some()
                if con.at_prompt() and time.monotonic() - con.last_rx > 1.0 \
                        and "fastboot#" in con.buf[-200:]:
                    con.breaking = False
                    time.sleep(1.0)              # let leftover Ctrl+C bytes be consumed
                    con.read_some()
                    con.buf = ""
                    self.cur_dev = None
                    return True
                if con.stop.is_set():
                    raise KeyboardInterrupt
                if time.monotonic() - con.last_rx > 2.0 and time.monotonic() - nudged > 2.0:
                    nudged = time.monotonic()          # an idle prompt answers a bare Enter
                    con.send(b"\r", label=False)
                time.sleep(0.05)
        finally:
            con.breaking = False
            t.join(timeout=2)
        return False

    # ---- U-Boot session
    def net_setup(self, test_put=True):
        a = self.args
        for var, val in (("ipaddr", a.ip), ("netmask", a.netmask), ("serverip", a.server),
                         ("tftpdstp", str(a.tftp_port)), ("tftpblocksize", "1468"),
                         ("tftpwindowsize", "64"), ("tftptimeout", "1000"), ("tftptimeoutcountmax", "5000")):
            self.run("setenv %s %s" % (var, val), 10)
        out = self.run("ping " + a.server, 30)
        if "is alive" not in out:
            raise SessionError("ping %s failed from U-Boot: %r" % (a.server, out[-300:]))
        say("network OK: %s -> %s" % (a.ip, a.server), self.fp)
        # 256-byte smoke test of the whole path before spending time on real chunks
        if not test_put:
            return
        out = self.run("tftpput %s 0x100 %s" % (ADDR, a.hello), 30)
        hello = self.wait_file(a.hello, 256, 15)
        if not hello:
            raise SessionError("tftpput test did not arrive (UDP %d): %r" % (a.tftp_port, out[-300:]))
        os.remove(hello)

    def wait_file(self, name, size, timeout):
        path = os.path.join(self.args.out, name)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if os.path.exists(path):
                if os.path.getsize(path) == size:
                    return path
                say("!! %s has %d bytes, expected %d" % (name, os.path.getsize(path), size), self.fp)
                os.remove(path)
                return None
            time.sleep(0.1)
        return None

    def dump(self, job):
        name, dev, blk, cnt = job
        path = os.path.join(self.args.out, name)
        size = cnt * BLK
        if dev != self.cur_dev:
            out = self.run("mmc dev 0 %d" % dev, 15)
            if "(part %d)" % dev not in out:
                raise SessionError("could not select eMMC partition %d: %r" % (dev, out[-200:]))
            self.cur_dev = dev
        out = self.run("mmc read 0 %s 0x%X 0x%X" % (ADDR, blk, cnt), 120)
        if "%d blocks read: OK" % cnt not in out:
            raise SessionError("mmc read blk=0x%X cnt=0x%X failed: %r" % (blk, cnt, out[-300:]))
        out = self.run("crc32 %s 0x%X" % (ADDR, size), 60)
        m = re.search(r"==> ?(?:0x)?([0-9a-fA-F]{8})", out)     # Hisilicon prints "==> 1147406a"
        if not m:
            raise SessionError("no crc32 output: %r" % out[-200:])
        crc = int(m.group(1), 16)
        timeout = 90 + 4 * size / (self.speed or 300 * 1024)
        t0 = time.monotonic()
        out = self.run("tftpput %s 0x%X %s" % (ADDR, size, name), timeout)
        dt = time.monotonic() - t0
        got = self.wait_file(name, size, 20)
        fail = FAIL_RE.search(out)
        if not got or fail:
            if got:
                os.remove(got)
            raise SessionError("tftpput %s failed (%s): %r" % (
                name, "no file" if not got else fail.group(0), out[-300:]))
        self.speed = size / dt
        h = 0
        with open(got, "rb") as f:
            while True:
                b = f.read(4 << 20)
                if not b:
                    break
                h = zlib.crc32(b, h)
        if (h & 0xFFFFFFFF) != crc:
            os.remove(got)
            raise SessionError("CRC mismatch for %s: uboot 0x%08X, local 0x%08X" % (name, crc, h & 0xFFFFFFFF))
        if name == "p_bootargs.bin":
            with open(got, "rb") as f:
                head = f.read(4096)
            if b"bootcmd=" not in head or b"bootargs=" not in head:
                os.remove(got)
                raise MappingError("p_bootargs.bin does not look like the U-Boot environment: %r" % head[:80])
        with open(path + ".crc", "w") as f:
            f.write("%08x %d\n" % (crc, size))
        self.jobs_done += 1
        say("OK %-28s %10d bytes  blk=0x%07X cnt=0x%06X  crc=0x%08X  %.2f MB/s" % (
            name, size, blk, cnt, crc, self.speed / 1e6), self.fp)

    def session(self, plan):
        self.net_setup()
        for job in plan:
            path = os.path.join(self.args.out, job[0])
            if os.path.exists(path + ".crc") and os.path.exists(path):
                continue
            for attempt in range(3):
                try:
                    self.dump(job)
                    break
                except (BoardReset, MappingError):
                    raise
                except SessionError as e:
                    say("!! attempt %d: %s" % (attempt + 1, e), self.fp)
                    if attempt == 0 and self.jobs_done == 0:
                        raise
                    time.sleep(2)
            else:
                self.jobs_failed.append(job[0])
                say("!! giving up on %s for this run" % job[0], self.fp)


def write_manifest(out, parts, plan, failed):
    off_mib = 0
    rows = []
    for name, mib in parts:
        size = (USER_MIB - off_mib) if mib is None else mib
        pat = re.compile(r"^p_%s(\.bin|\.part\d+\.bin)$" % re.escape(name))
        files = sorted(j[0] for j in plan if pat.match(os.path.basename(j[0])))
        rows.append({"partition": name, "offset_mib": off_mib, "size_mib": size, "files": files,
                     "missing": [f for f in failed if f in files]})
        off_mib += size
    with open(os.path.join(out, "manifest.json"), "w") as f:
        json.dump({"created": datetime.datetime.now().isoformat(timespec="seconds"),
                   "source": "U-Boot mmc read + tftpput, verified with crc32",
                   "block_size": BLK, "emmc_user_mib": USER_MIB,
                   "emmc_boot_partitions": [{"name": "boot0", "file": "boot0.bin", "size_mib": 4},
                                            {"name": "boot1", "file": "boot1.bin", "size_mib": 4}],
                   "partitions": rows}, f, indent=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--log", default=None, help="serial log file (default work/uart/uboot-dump-<time>.log)")
    ap.add_argument("--quiet", action="store_true", help="do not echo serial data to stdout (default on)")
    ap.add_argument("--out", required=True, help="directory for the backup (served by tftpsrv --root)")
    ap.add_argument("--server", required=True, help="this computer's address (what the box's tftpput talks to)")
    ap.add_argument("--ip", required=True, help="static IP the box uses while in U-Boot")
    ap.add_argument("--netmask", default="255.255.255.0")
    ap.add_argument("--tftp-port", type=int, default=6969, help="UDP port tftpsrv listens on")
    ap.add_argument("--chunk-mib", type=int, default=64, help="bytes per mmc read + tftpput (default 64)")
    ap.add_argument("--only", default=None, help="comma list of partition names to dump")
    ap.add_argument("--skip", default=None, help="comma list of partition names to skip")
    ap.add_argument("--wait", type=float, default=1800, help="seconds to wait for the board to be power-cycled")
    ap.add_argument("--no-reset", action="store_true", help="leave the board at the U-Boot prompt afterwards")
    args = ap.parse_args()
    if not args.log:
        os.makedirs("work/uart", exist_ok=True)
        args.log = "work/uart/uboot-dump-%s.log" % datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    args.hello = "hello-%d.bin" % (int(time.time()) % 100000)
    args.quiet = True
    only = set(args.only.split(",")) if args.only else None
    skip = set(args.skip.split(",")) if args.skip else set()
    os.makedirs(args.out, exist_ok=True)

    con = Console(args)
    con.log("\n[%s] ==== uboot_dump open %s @ %d ====\n" % (now(), args.port, args.baud))
    d = Dumper(con, args, con.fp)
    parts = None
    plan = None
    try:
        while True:
            say("waiting for U-Boot (power-cycle the box; Ctrl+C is being sent for %ds)..." % int(args.wait), con.fp)
            if not d.wait_uboot(args.wait):
                say("no U-Boot prompt seen — giving up", con.fp)
                sys.exit(2)
            say("at U-Boot prompt", con.fp)
            try:
                if plan is None:
                    env = d.run("printenv", 30)
                    for cmd in ("mmc info", "getinfo", "otp_getbootmode", "otp_gettrustzonestat"):
                        try:
                            d.run(cmd, 20)
                        except SessionError as e:
                            say("%r: %s" % (cmd, e), con.fp)
                    parts = parse_blkdevparts(env) or DEFAULT_PARTS
                    plan = build_plan(parts, args.chunk_mib, only, skip)
                    say("plan: %d chunks, %.1f MiB" % (
                        len(plan), sum(j[3] * BLK for j in plan) / 2.0 ** 20), con.fp)
                d.jobs_done = sum(1 for j in plan
                                  if os.path.exists(os.path.join(args.out, j[0] + ".crc")))
                if d.jobs_done:
                    say("%d chunks already complete, resuming" % d.jobs_done, con.fp)
                d.session(plan)
                break
            except MappingError as e:
                say("PARTITION MAPPING MISMATCH, stopping (board left at the prompt): %s" % e, con.fp)
                sys.exit(4)
            except BoardReset:
                say("!! board reset by itself — re-intercepting and resuming", con.fp)
                time.sleep(1)
                continue
            except SessionError as e:
                say("session error: %s" % e, con.fp)
                if d.jobs_done == 0:
                    sys.exit(3)
                continue
        write_manifest(args.out, parts, plan, d.jobs_failed)
        say("DONE: %d chunks ok, %d failed %s" % (d.jobs_done, len(d.jobs_failed), d.jobs_failed or ""), con.fp)
        if not args.no_reset:
            try:
                con.send(b"reset\r")
                say("board reset -> boots normally (environment was never saved)", con.fp)
            except Exception:                                 # noqa: BLE001
                pass
    except KeyboardInterrupt:
        pass
    finally:
        con.stop.set()
        con.breaking = False
        con.log("[%s] ==== close ====\n" % now())
        con.ser.close()
        if con.fp:
            con.fp.close()


if __name__ == "__main__":
    main()
