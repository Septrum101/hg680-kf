#!/usr/bin/env python3
"""Fast eMMC backup: boot the box's own kernel with a root shell on the serial console, then pull
every partition over TCP.

    python3 tools/linux_dump.py --out work/emmc-backup --server A.B.C.D --ip E.F.G.H
    python3 tools/linux_dump.py ... --skip cache,backup        # leave some partitions out
    python3 tools/linux_dump.py ... --in-linux                # box already runs the dump shell
    python3 tools/linux_dump.py ... --sysrq-reboot            # box is in Android: try SysRq-b first

--server is this computer's address (the dumps arrive by nc on --tcp-port) and --ip the box's address in
the dump shell: both have to be given (no address has a default, 2026-12-10: until then the author's network was).

At the U-Boot prompt it repeats the bootcmd loads, sets a volatile `bootargs` (never `saveenv`) and
runs the bootcmd's `bootm kernel - dtb`. Dead ends that shaped the command line: an external
ramdisk is rejected by this kernel (U-Boot can only place it where the kernel sees reserved
memory); Android's own binaries abort as PID 1 because Bionic needs /proc before anything can
mount it. So the kernel gets the vendor partition as its read-only root and the static
/bin/busybox as init (`init=/bin/busybox -- sh -s`). If the kernel dies anyway, the box reboots by
itself and the next command line is tried after re-intercepting U-Boot. In that shell (PID 1,
device nodes on a tmpfs, no Android daemon running) each partition is streamed with `dd | nc`;
here a small TCP receiver writes <out>/<file>.partial, renames it on success and records
CRC32 + SHA-256. Before anything else the path is validated by re-reading partitions that
U-Boot's tftpput already delivered and comparing the CRC32s (partitions Android mounts
read-write are expected to have changed: the re-read replaces them, the old copy is archived).
Nothing is written to the eMMC.
"""
import argparse
import datetime
import hashlib
import os
import re
import socket
import sys
import threading
import time
import zlib

import serial

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from uart import Console, now                       # noqa: E402
from uboot_dump import Dumper, parse_blkdevparts, DEFAULT_PARTS, BoardReset, SessionError, say  # noqa: E402

UBOOT_PROMPT_RE = re.compile(r"(?:^|[\r\n])[^\r\n]{0,48}fastboot# ?$")
BOOT_LOADS = ("mmc read 0 0x8020000 0x10000 0x1000", "mmc read 0 0x1FFBFC0 0x38000 0x7800",
              "mmc read 0 0x3FFBFC0 0x19000 0x3C")
KIB = 1024
HALF_MIB = 512 * KIB
BIG_ORDER = ["userdata", "cmcc", "backup", "cache", "system", "vendor"]
EXT4_PARTS = {"securestore", "private", "system", "vendor", "cache", "backup", "cmcc", "userdata"}
BOOT_FAIL_RE = re.compile(r"Bad Magic|Wrong Image|is corrupt|not supported|ERROR:|Couldn't find", re.I)
# what the console shows when the box resets by itself (a watchdog nobody feeds in this shell)
RESET_RE = re.compile(r"Bootrom start|U-Boot 20\d\d\.")
# The box side: busybox ash as PID 1 on the read-only vendor partition. Android's own binaries
# are dynamically linked and Bionic aborts as PID 1 (no /proc yet), so the static busybox is the
# shell; `-- sh -s` passes the applet to it (and -s keeps U-Boot's appended mem= tokens harmless).
VENDOR_ROOT = "/dev/mmcblk0p20"
INIT = "/bin/busybox"
SCRATCH = "/app"             # empty directories of the vendor image: tmpfs mount points
DEVD = "/lost+found"
MARKER = 'echo "@@""rc=$?"'  # the echoed command line cannot match its own output "@@rc=<n>"
# The vendor image links only a few applets in /bin, so everything is called through busybox
# itself ($BB, exported by the setup; a subshell inherits it).
SETUP = [
    "export PATH=/bin:/usr/bin:/sbin:/usr/sbin PS1='DUMP# ' BB=/bin/busybox",
    # device nodes: devtmpfs when the kernel has it, otherwise tmpfs + the one node needed
    "$BB mount -t devtmpfs devtmpfs %(d)s || { $BB mount -t tmpfs tmpfs %(d)s && $BB mknod %(d)s/mmcblk0 b 179 0; }"
    % {"d": DEVD},
    "export DEVDIR=%s" % DEVD,
    "$BB mount -t tmpfs tmpfs %s && export TMPD=%s" % (SCRATCH, SCRATCH),
    "$BB blockdev --getsize64 %s/mmcblk0; $BB ls %s" % (DEVD, DEVD),
    # idempotent (--in-linux runs this again in a shell that is already set up): the address
    # stays configured, so what counts is that it is listed afterwards
    "$BB ip link set lo up; $BB ip link set eth0 up; $BB ip addr add __IP__/24 dev eth0; "
    "$BB ip addr show eth0 | $BB grep -q 'inet __IP__/'",
]
# Partitions Android mounts read-write (vendor/etc/fstab.bigfish); their bytes change as soon as
# the box has booted Android since an earlier dump. securestore and private are the only ones of
# the tftpput-delivered set: on 2026-12-03 both differed from the 19:32 dumps in exactly the
# superblock's lifetime-writes counter (and private's journal sequence) after a few Android boots.
LIVE_PARTS = {"securestore", "private"}


# the kernel's own partition table (cmdline parser): there is no GPT on this eMMC
BLKDEVPARTS = ("blkdevparts=mmcblk0:2M(fastboot),512K(bootargs),512K(bootargsbak),19M(recovery),"
               "2M(deviceinfo),8M(securestore),2M(atf),8M(baseparam),8M(pqparam),2M(dtbo),10M(logo),"
               "10M(logobak),20M(dfx),20M(recoverybak),60M(boot),20M(misc),20M(trustedcore),"
               "1200M(system)ro,800M(cache),400M(vendor)ro,800M(backup),50M(private),256M(cmcc),-(userdata)")


class MappingError(Exception):
    pass


class Receiver(threading.Thread):
    """TCP server the box streams into: 'PUT <file> <size>\\n' + data + 'END <rc>\\n' + dd stderr."""

    def __init__(self, out, port, fp):
        super().__init__(daemon=True)
        self.out = out
        self.fp = fp
        self.results = {}
        self.events = {}
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("0.0.0.0", port))
        self.srv.listen(4)
        self.srv.settimeout(1.0)
        self.stop = threading.Event()
        self.cur = None            # the transfer in progress, so a reset of the box cannot stall it

    def expect(self, name):
        self.events[name] = threading.Event()
        return self.events[name]

    def abort(self):
        """The box went away in the middle of a transfer: drop the connection instead of waiting
        for its read timeout; this loop is serial and the next boot's first transfer needs it."""
        try:
            self.cur.shutdown(socket.SHUT_RDWR)
        except (OSError, AttributeError):
            pass

    def run(self):
        while not self.stop.is_set():
            try:
                conn, addr = self.srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.cur = conn
            with conn:
                conn.settimeout(120.0)
                try:
                    self.handle(conn, addr)
                except Exception as e:                        # noqa: BLE001
                    say("!! receiver error from %s: %r" % (addr[0], e), self.fp)
            self.cur = None

    def handle(self, conn, addr):
        f = conn.makefile("rb")
        line = f.readline(4096).decode("ascii", "replace").strip()
        m = re.match(r"PUT (\S+) (\d+)$", line)
        if not m:
            say("!! bad request from %s: %r" % (addr[0], line), self.fp)
            return
        name, size = m.group(1), int(m.group(2))
        ev = self.events.get(name)
        if ev is None:
            say("!! unexpected transfer %r from %s (ignored)" % (name, addr[0]), self.fp)
            return
        path = os.path.join(self.out, name)
        t0 = time.monotonic()
        res = {"size": 0, "crc": 0, "sha": "", "rc": None, "dd": "", "ok": False, "error": ""}
        head = b""
        try:
            crc = 0
            sha = hashlib.sha256()
            got = 0
            with open(path + ".partial", "wb") as o:
                while got < size:
                    chunk = f.read(min(1 << 20, size - got))
                    if not chunk:
                        break
                    if len(head) < 4096:
                        head += chunk[:4096 - len(head)]
                    o.write(chunk)
                    crc = zlib.crc32(chunk, crc)
                    sha.update(chunk)
                    got += len(chunk)
            res.update(size=got, crc=crc & 0xFFFFFFFF, sha=sha.hexdigest(), head=head)
            if got < size:
                raise IOError("connection closed after %d of %d bytes" % (got, size))
            end = f.readline(4096).decode("ascii", "replace").strip()
            parts_ = end.split()
            res["rc"] = int(parts_[1]) if end.startswith("END ") and len(parts_) > 1 and parts_[1].isdigit() else None
            conn.settimeout(2.0)
            lines = []
            for _ in range(6):
                ln = f.readline(4096)
                if not ln:
                    break
                lines.append(ln.decode("ascii", "replace").strip())
            res["dd"] = " | ".join(l for l in lines if l)
        except Exception as e:                                # noqa: BLE001
            res["error"] = repr(e)
        res["secs"] = time.monotonic() - t0
        res["ok"] = res["size"] == size and res["rc"] == 0 and "error" not in res["dd"].lower()
        if res["ok"]:
            os.rename(path + ".partial", path)
            with open(path + ".crc", "w") as c:
                c.write("%08x %d\n" % (res["crc"], size))
            with open(path + ".sha256", "w") as c:
                c.write("%s  %s\n" % (res["sha"], name))
        else:
            try:
                os.remove(path + ".partial")
            except OSError:
                pass
        self.results[name] = res
        say("%s %-26s %11d bytes in %6.1fs (%.2f MB/s) crc=0x%08X%s%s%s" % (
            "OK " if res["ok"] else "!! ", name, res["size"], res["secs"],
            res["size"] / res["secs"] / 1e6 if res["secs"] else 0, res["crc"],
            "" if res["rc"] == 0 else " dd rc=%s" % res["rc"],
            (" " + res["error"]) if res["error"] else "",
            (" dd: " + res["dd"].replace("\n", " | ")[:160]) if res["dd"] and "records" not in res["dd"] else ""),
            self.fp)
        ev.set()


class LinuxDumper:
    def __init__(self, con, args, recv):
        self.con = con
        self.args = args
        self.recv = recv
        self.fp = con.fp

    def wait_rc(self, deadline):
        """Output so far plus the exit code of the command, read from its marker line."""
        con = self.con
        while True:
            con.read_some()
            if RESET_RE.search(con.buf[-400:]):
                raise BoardReset()
            out = con.buf.replace("\r\n", "\n").replace("\r", "\n")
            m = re.search(r"(?:^|\n)@@rc=(\d+)\n", out)
            if m:
                return int(m.group(1)), out
            if time.monotonic() > deadline:
                return None, out
            time.sleep(0.03)

    def run(self, cmd, timeout=30):
        """One command line; completion is the marker line, so kernel messages on the console (or
        prompt oddities) can neither be mistaken for the end nor hide it."""
        con = self.con
        con.buf = ""
        con.send((' %s; %s\r' % (cmd, MARKER)).encode())
        rc, out = self.wait_rc(time.monotonic() + timeout)
        if rc is None:
            raise SessionError("timeout (%ds) after %r — tail: %r" % (timeout, cmd[:70], out[-300:]))
        return rc, out

    def stream(self, name, dev, skip, cnt, size, tmp_name=None):
        """One 'dd | nc' job; waits for the receiver to finish it and for nc to exit."""
        fname = tmp_name or name
        ev = self.recv.expect(fname)
        timeout = max(90, size / (400 * KIB))
        cmd = '( echo "PUT %s %d"; $BB dd if=%s bs=%d skip=%d count=%d 2>$TMPD/dd.err; echo "END $?"; $BB cat $TMPD/dd.err ) ' \
              '| $BB nc %s %d; %s' % (fname, size, dev, HALF_MIB, skip, cnt, self.args.server, self.args.tcp_port, MARKER)
        t0 = time.monotonic()
        self.con.buf = ""
        self.con.send((cmd + "\r").encode())
        while not ev.wait(0.5):
            self.con.read_some()
            if RESET_RE.search(self.con.buf[-400:]):
                raise BoardReset()
            if time.monotonic() - t0 > timeout:
                raise SessionError("timeout streaming %s" % name)
        rc, out = self.wait_rc(time.monotonic() + 60)
        if rc is None:
            self.con.log("[%s] !! no prompt after %s: %r\n" % (now(), name, out[-200:]))
        return self.recv.results.get(fname)


def sidecar(out, name):
    p = os.path.join(out, name + ".crc")
    if os.path.exists(p) and os.path.exists(os.path.join(out, name)):
        crc, size = open(p).read().split()[:2]
        return int(crc, 16), int(size)
    return None


def ext4_id(path):
    """(volume label, UUID) of an ext4 image; None when it does not carry an ext4 superblock."""
    with open(path, "rb") as f:
        sb = f.read(2048)[1024:]
    if sb[56:58] != b"\x53\xef":
        return None
    return sb[120:136].rstrip(b"\0"), sb[104:120]


def write_sidecars(out, name, res):
    with open(os.path.join(out, name + ".crc"), "w") as c:
        c.write("%08x %d\n" % (res["crc"], res["size"]))
    with open(os.path.join(out, name + ".sha256"), "w") as c:
        c.write("%s  %s\n" % (res["sha"], name))


def move(src, dst):
    try:
        os.replace(src, dst)
    except OSError:
        pass


def stale_copy(out, ref, res):
    """The re-read differs from the tftpput dump. For a partition Android mounts read-write that is
    expected as soon as the box has booted since: when both are the same ext4 filesystem the copy
    just read becomes the backup and the older one is archived under snapshots/. None otherwise."""
    new, old = os.path.join(out, "verify-" + ref), os.path.join(out, "p_%s.bin" % ref)
    if ref not in LIVE_PARTS or ext4_id(new) is None or ext4_id(new) != ext4_id(old):
        return None
    snap = os.path.join(out, "snapshots")
    os.makedirs(snap, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M", time.localtime(os.path.getmtime(old)))
    for ext in ("", ".crc"):
        move(old + ext, os.path.join(snap, "p_%s.tftp-%s.bin%s" % (ref, stamp, ext)))
    name = "p_%s.bin" % ref
    os.replace(new, os.path.join(out, name))
    for ext in (".crc", ".sha256"):                         # written under the verify- name
        try:
            os.remove(new + ext)
        except OSError:
            pass
    write_sidecars(out, name, res)
    return ("%s is mounted rw by Android and changed since the tftpput dump, but it is the same ext4 "
            "filesystem: the copy just read is the backup now, the older one is kept in snapshots/" % ref)


def quarantine(out, ref):
    """Keep the bytes of a mismatch (the finally block only cleans up verify-* names)."""
    q = os.path.join(out, "quarantine")
    os.makedirs(q, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for ext in ("", ".crc", ".sha256"):
        move(os.path.join(out, "verify-%s%s" % (ref, ext)),
             os.path.join(q, "mismatch-%s-%s.bin%s" % (ref, stamp, ext)))


def build_jobs(parts, total_bytes, out, only, skip, verify, dev="$DEVDIR/mmcblk0"):
    """[(file, dev, skip_512K, cnt_512K, size)] in the order they should be dumped.
    Offsets are kept in 512 KiB blocks: two partitions are exactly that wide, and bookkeeping in
    MiB silently dropped them (1 // 2 == 0), shifting everything after them by one MiB."""
    jobs = []
    off_blk = 0
    total_blk = total_bytes // HALF_MIB
    for idx, (name, mib) in enumerate(parts, start=1):
        blocks = int(round(mib * 2)) if mib else total_blk - off_blk
        size = blocks * HALF_MIB
        if name not in skip and (not only or name in only):
            if verify or sidecar(out, "p_%s.bin" % name) is None:
                jobs.append(("p_%s.bin" % name, dev, off_blk, blocks, size))
        off_blk += blocks

    def key(j):
        n = j[0][2:-4]
        return (0 if n not in BIG_ORDER else 1, BIG_ORDER.index(n) if n in BIG_ORDER else 0)
    return sorted(jobs, key=key)


def bootargs_variants(env):
    """Kernel command lines to try, in order. This U-Boot appends bootargs_2G (mem= mmz= vmalloc=)
    behind whatever is set, but with `--` on the line everything after it belongs to init, so
    the first variant states them explicitly (and `sh -s` turns stray tokens into parameters)."""
    blk = re.search(r"(blkdevparts=\S+)", env)
    cmdline = "console=ttyAMA0,115200 %s root=%s rootwait init=%s" % (
        blk.group(1) if blk else BLKDEVPARTS, VENDOR_ROOT, INIT)
    variants = [
        ("vendor partition as root, busybox sh", cmdline + " mem=2G mmz=ddr,0,0,52M vmalloc=500M -- sh -s"),
        ("the same without mem=/mmz=/vmalloc=", cmdline + " -- sh -s"),
    ]
    for label, c in variants:
        if len(c) + 48 >= 1024:                             # COMMAND_LINE_SIZE of this arm32 kernel
            raise SessionError("command line too long (%s): %d" % (label, len(c)))
    return variants


def boot_shell(d, con, args, label, cmdline):
    """Volatile bootargs + the bootcmd's own loads and bootm, then wait for the shell prompt.
    Raises BoardReset when the kernel dies and the box reboots (the caller re-intercepts U-Boot)."""
    env = d.run("printenv", 30)
    parts = parse_blkdevparts(env)
    d.run("mmc dev 0 0", 15)
    for cmd in BOOT_LOADS:
        out = d.run(cmd, 60)
        if "blocks read: OK" not in out:
            raise SessionError("%s failed: %r" % (cmd, out[-200:]))
    # This U-Boot's setenv stores its arguments verbatim: quote characters stay in the value and
    # "$var" is never expanded, so the command line goes in unquoted (parentheses are fine there)
    # and is read back to make sure every byte arrived.
    d.run("setenv bootargs " + cmdline, 15)
    out = d.run("printenv bootargs", 15)
    if not re.search(r"(?:^|\n)bootargs=%s\r?\n" % re.escape(cmdline), out):
        raise SessionError("bootargs did not round-trip: %r" % out[-700:])
    con.log("bootargs (%s) -> %s\n" % (label, cmdline))
    say("booting the box kernel with the %s" % label, con.fp)
    con.buf = ""
    con.send(b"bootm 0x1FFBFC0 - 0x3FFC000\r")
    t0 = time.monotonic()
    deadline = t0 + 150
    tried = 0.0
    booted = False
    reason = None
    while time.monotonic() < deadline:
        con.read_some()
        tail = con.buf.replace("\r\n", "\n").replace("\r", "\n")
        if booted and reason is None:
            m = re.search(r"reboot_reason is (\w+)", tail)
            if m:
                reason = m.group(1)
                say("kernel reports the previous reset as %s" % reason, con.fp)
        if not booted:
            fail = BOOT_FAIL_RE.search(tail.split("Starting kernel")[0])
            if fail:
                raise SessionError("bootm refused: %r" % tail[-400:])
            if "Starting kernel" in tail:
                booted = True
                con.buf = ""
                continue
        if "Bootrom start" in tail:
            con.log("[%s] kernel died: %r\n" % (now(), tail[-600:]))
            raise BoardReset()
        if "Attempted to kill init" in tail:
            con.log("[%s] init exited: %r\n" % (now(), tail[-600:]))
            raise BoardReset()
        m = re.search(r"(?:^|\n)@@rc=(\d+)\n", tail)
        if m and int(m.group(1)) == 0:
            con.buf = ""
            say("root shell on the box's own kernel (%.1fs after bootm)" % (time.monotonic() - t0), con.fp)
            return parts or DEFAULT_PARTS
        if m:                                              # the shell answered, but the line failed
            raise SessionError("the shell answered with rc=%s: %r" % (m.group(1), tail[-400:]))
        if time.monotonic() - con.last_rx > 1.0 and time.monotonic() - tried > 5 and time.monotonic() - t0 > 6:
            tried = time.monotonic()                       # the shell may not exist yet: try again later
            con.buf = ""
            con.send(b" PS1='DUMP# '; %s\r" % MARKER.encode())
            continue
    raise SessionError("no shell after bootm; see the serial log")


def setup_shell(ld, con, args):
    for cmd in SETUP:
        cmd = cmd.replace("__IP__", args.ip)
        rc, out = ld.run(cmd, 40)
        con.log(out)
        if rc != 0:
            raise SessionError("setup command failed (rc=%d): %s\n%r" % (rc, cmd, out[-300:]))
    rc, out = ld.run("$BB blockdev --getsize64 $DEVDIR/mmcblk0", 30)
    m = re.search(r"\n(\d{7,})\r?\n", out)
    if rc != 0 or not m:
        raise SessionError("cannot read the eMMC size: %r" % out[-300:])
    # the vendor image has no /proc directory and is read-only: proc goes onto the scratch tmpfs
    rc, out = ld.run("$BB mkdir -p $TMPD/proc; $BB mount -t proc proc $TMPD/proc; $BB cat $TMPD/proc/uptime", 30)
    u = re.search(r"\n(\d+\.\d+) \d", out)
    if rc != 0 or not u:
        raise SessionError("cannot read the kernel uptime: %r" % out[-300:])
    return int(m.group(1)), time.monotonic() - float(u.group(1))


def validate(ld, con, args, parts, total_bytes):
    """Re-read every partition U-Boot's tftpput delivered (small ones first) and compare CRC32s.
    This is what proves the offsets: the first version of this script dropped the two 512 KiB
    partitions from its bookkeeping and shifted everything by 1 MiB. A partition Android writes
    cannot be compared byte for byte with an older dump; the re-read is kept as the backup there
    (same ext4 filesystem, or it is a mapping error). Raises MappingError."""
    refs = [n for n, _ in parts if sidecar(args.out, "p_%s.bin" % n)]
    live = []
    for ref in refs:
        j = [x for x in build_jobs(parts, total_bytes, args.out, {ref}, set(), True)][0]
        sc = sidecar(args.out, "p_%s.bin" % ref)
        res = ld.stream(ref, j[1], j[2], j[3], j[4], tmp_name="verify-" + ref)
        if not res or not res["ok"]:
            raise MappingError("validation re-read of %s failed: %r" % (ref, res))
        if res["crc"] == sc[0]:
            for ext in ("", ".crc", ".sha256"):
                try:
                    os.remove(os.path.join(args.out, "verify-" + ref + ext))
                except OSError:
                    pass
            say("validation OK: %-13s crc 0x%08X (offset %.1f MiB)" % (ref, sc[0], j[2] / 2.0), con.fp)
            continue
        note = stale_copy(args.out, ref, res)
        if note is None:
            quarantine(args.out, ref)
            raise MappingError("CRC mismatch on %s at offset %.1f MiB: tftpput 0x%08X vs Linux 0x%08X"
                               % (ref, j[2] / 2.0, sc[0], res["crc"]))
        live.append(ref)
        say(note, con.fp)
    if refs:
        say("offsets validated against all %d partitions delivered by U-Boot%s" % (
            len(refs), " (%d of them written by Android, re-dumped)" % len(live) if live else ""), con.fp)


def shell_alive(ld):
    """True when the dump shell answers, i.e. the box kept running it while this process was not
    attached (restarted run, USB adapter re-enumerated). The probe is a busybox call with shell
    arithmetic: at a U-Boot prompt it is just an unknown command, so U-Boot cannot be mistaken for
    the shell (and vice versa: U-Boot is then intercepted as usual)."""
    con = ld.con
    con.buf = ""
    con.send(b"\r")                     # the first bytes after the port opens can arrive garbled
    time.sleep(0.3)
    con.read_some()
    con.buf = ""
    con.send(b'/bin/busybox echo "@@probe:$((6*7))"\r')
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        con.read_some()
        if re.search(r"(?:^|[\r\n])@@probe:42(?:\r?\n|$)", con.buf):
            return True
        time.sleep(0.05)
    return False


def watch_port(con):
    """The USB serial adapter may re-enumerate; the port opened before that never delivers a byte
    again. The node comes back with another inode: end the run (exit 5) so that the supervisor
    starts it over on the new node (the box is found again through the shell probe or U-Boot)."""
    port = con.ser.port
    ino = os.stat(port).st_ino
    while True:
        time.sleep(1.0)
        try:
            now_ino = os.stat(port).st_ino
        except OSError:
            continue
        if now_ino != ino:
            con.log("[%s] !! %s was re-enumerated (inode %d -> %d): this port is deaf\n" % (now(), port, ino, now_ino))
            say("!! the USB serial adapter re-enumerated: restarting on the new port", con.fp)
            con.log("[%s] ==== close ====\n" % now())
            os._exit(5)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--log", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--server", required=True, help="this computer's address (the dumps arrive by nc on --tcp-port)")
    ap.add_argument("--netmask", default="255.255.255.0")
    ap.add_argument("--ip", required=True, help="the box's address in the dump shell")
    ap.add_argument("--tcp-port", type=int, default=9000)
    ap.add_argument("--only", default=None)
    ap.add_argument("--skip", default=None)
    ap.add_argument("--verify", action="store_true", help="re-dump partitions that already have a .crc")
    ap.add_argument("--limit-mib", type=float, default=0, help="stop after this many MiB (0 = all)")
    ap.add_argument("--rate", type=float, default=9.0e6,
                    help="bytes/s a transfer is planned with once the box has shown to reset itself (9e6)")
    ap.add_argument("--in-linux", action="store_true", help="the box already runs the dump shell")
    ap.add_argument("--sysrq-reboot", action="store_true",
                    help="the box is in Android: send a serial BREAK + 'b' (SysRq) and intercept the reboot")
    ap.add_argument("--wait", type=float, default=900)
    ap.add_argument("--no-reboot", action="store_true", help="leave the box in the dump shell")
    args = ap.parse_args()
    if not args.log:
        os.makedirs("work/uart", exist_ok=True)
        args.log = "work/uart/linux-dump-%s.log" % datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    args.hello = "hello-%d.bin" % (int(time.time()) % 100000)
    args.quiet = True
    only = set(args.only.split(",")) if args.only else None
    skip = set(args.skip.split(",")) if args.skip else set()
    budget = args.limit_mib * 2.0 ** 20
    os.makedirs(args.out, exist_ok=True)
    for stale in [f for f in os.listdir(args.out) if f.endswith(".partial")]:
        os.remove(os.path.join(args.out, stale))

    con = None
    waited = said = time.monotonic()
    while con is None:                # the adapter may be unplugged or just re-enumerating
        try:
            con = Console(args)
        except serial.SerialException as e:
            if time.monotonic() - waited > args.wait:
                say("!! %s is not available: %s" % (args.port, e))
                sys.exit(5)
            if time.monotonic() - said > 10:
                said = time.monotonic()
                say("waiting for %s to appear" % args.port)
            time.sleep(1.0)
    con.prompt_re = UBOOT_PROMPT_RE
    con.log("\n[%s] ==== linux_dump open %s @ %d ====\n" % (now(), args.port, args.baud))
    d = Dumper(con, args, con.fp)
    recv = Receiver(args.out, args.tcp_port, con.fp)
    recv.start()
    ld = LinuxDumper(con, args, recv)
    say("receiver listening on TCP %d" % args.tcp_port, con.fp)
    threading.Thread(target=watch_port, args=(con,), daemon=True).start()
    if not args.in_linux and shell_alive(ld):
        args.in_linux = True
        say("the box already runs the dump shell (it answered the probe): continuing in it", con.fp)
    done = failed = boots = 0
    validated = False
    dumped = 0
    window = 0.0          # seconds a boot lasts before the box resets by itself (0 = it does not)
    try:
        while True:       # one boot of the dump shell per iteration
            boots += 1
            planned = False
            booted_at = None
            try:
                if boots == 1 and args.in_linux:
                    parts = DEFAULT_PARTS
                else:
                    if boots == 1 and args.sysrq_reboot:
                        say("sending SysRq-b to Android (serial BREAK, then 'b')", con.fp)
                        con.ser.send_break(0.3)
                        time.sleep(0.2)
                        con.ser.write(b"b")
                        con.ser.flush()
                    if not d.wait_uboot(args.wait if boots == 1 else 180):
                        say("no U-Boot prompt seen — power-cycle the box and run again", con.fp)
                        sys.exit(2)
                    say("at U-Boot prompt" + ("" if boots == 1 else " after the reset"), con.fp)
                    variants = bootargs_variants(d.run("printenv", 30))
                    for i, (label, cmdline) in enumerate(variants):
                        if i:
                            con.prompt_re = UBOOT_PROMPT_RE
                            if not d.wait_uboot(180):
                                raise SessionError("no U-Boot prompt after the reset")
                        try:
                            parts = boot_shell(d, con, args, label, cmdline)
                            break
                        except BoardReset:
                            say("!! the kernel died and the box reset (%s); trying the next command line" % label, con.fp)
                    else:
                        con.prompt_re = UBOOT_PROMPT_RE             # stay in U-Boot rather than boot Android
                        d.wait_uboot(180)
                        raise SessionError("none of the command lines brought up a shell (box left in U-Boot)")
                for stale in [f for f in os.listdir(args.out) if f.endswith(".partial")]:
                    os.remove(os.path.join(args.out, stale))     # cut off by the last reset
                total_bytes, booted_at = setup_shell(ld, con, args)
                say("eMMC user area: %d bytes (%.1f MiB); kernel up for %.0f s" % (
                    total_bytes, total_bytes / 2.0 ** 20, time.monotonic() - booted_at), con.fp)
                if not validated:
                    validate(ld, con, args, parts, total_bytes)
                    validated = True
                jobs = build_jobs(parts, total_bytes, args.out, only, skip, args.verify)
                if not jobs:
                    break
                deadline = booted_at + window if window else None
                deferred = progress = False
                for job in jobs:
                    need = job[4] / args.rate * 1.1 + 5
                    # Only a boot that already achieved something gives way: the first job starts
                    # whatever the window (it cannot get a better moment, so rebooting would loop).
                    if deadline and progress and time.monotonic() + need > deadline:
                        say("%s (%d MiB, ~%.0f s) would not finish before the box resets itself: rebooting it "
                            "now rather than losing the transfer" % (job[0], job[4] // 2.0 ** 20, need), con.fp)
                        deferred = True
                        break
                    if budget and dumped >= budget:
                        break
                    try:
                        res = ld.stream(*job)
                        name = job[0][2:-4]
                        if res and res["ok"] and name in EXT4_PARTS and res["head"][1080:1082] != b"\x53\xef":
                            raise MappingError("%s does not start with an ext4 superblock — wrong offset?" % name)
                        if not res or not res["ok"]:
                            failed += 1
                            say("!! failed: %s %r" % (job[0], res), con.fp)
                        else:
                            done += 1
                            progress = True
                            dumped += job[4]
                    except SessionError as e:
                        failed += 1
                        say("!! %s" % e, con.fp)
                if deferred:
                    planned = True
                    con.send(b"$BB reboot -f\r")
                    say("reboot requested (U-Boot environment was never saved)", con.fp)
                    raise BoardReset()
                break
            except BoardReset:
                # Nobody feeds a watchdog in this shell, so the box may reset by itself; the reset
                # goes through Bootrom and U-Boot, where the Ctrl+C breaker picks it up again.
                recv.abort()
                if planned:
                    continue
                if booted_at is None:
                    say("!! the box reset itself during boot %d" % boots, con.fp)
                    continue
                up = time.monotonic() - booted_at
                window = up - max(5.0, min(20.0, up / 20))
                say("!! the box reset itself %.0f s after boot (boot %d); later boots are planned with a "
                    "%.0f s window" % (up, boots, window), con.fp)
        say("DONE: %d ok, %d failed, %d boot(s)" % (done, failed, boots), con.fp)
        if failed:
            say("not rebooting: the box stays in the dump shell, fix the cause and run again with --in-linux", con.fp)
        elif not args.no_reboot:
            try:
                con.send(b"$BB reboot -f\r")
                say("reboot requested (U-Boot environment was never saved; the box boots Android again)", con.fp)
            except Exception:                                 # noqa: BLE001
                pass
    except MappingError as e:
        say("VALIDATION FAILED, stopping: %s" % e, con.fp)
        sys.exit(4)
    except KeyboardInterrupt:
        pass
    except SessionError as e:
        say("session error: %s" % e, con.fp)
        sys.exit(3)
    except serial.SerialException as e:
        say("!! serial port failed (DAPLink re-enumerated or cable moved?): %s" % e, con.fp)
        sys.exit(5)
    finally:
        recv.stop.set()
        con.stop.set()
        con.breaking = False
        for stale in [f for f in os.listdir(args.out) if f.startswith("verify-")]:
            os.remove(os.path.join(args.out, stale))         # leftovers of an aborted validation
        con.log("[%s] ==== close ====\n" % now())
        con.ser.close()
        if con.fp:
            con.fp.close()


if __name__ == "__main__":
    main()
