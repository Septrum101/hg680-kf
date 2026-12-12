#!/usr/bin/env python3
"""RAM-boot the box's stock FiberHome kernel (Linux 4.9.118, arm32) with a small BusyBox initramfs,
to see what the vendor's own drivers do (eMMC speed and registers, remote, audio...).  Writes
nothing to the eMMC: kernel and initramfs come over TFTP, the device tree is read from its
partition the way the stock boot command reads it, and the bootloader environment is changed in
RAM only.  Afterwards the box boots Debian again (bootcmd is not touched).

    python3 tools/mainline/vendorboot.py --box-ip E.F.G.H --diag tools/mainline/diag-vendor-emmc.txt [--stay]

The box runs Debian from the eMMC (its console is used to reboot it into U-Boot), or sits at
fastboot# (--at-prompt).  --diag: a file of shell commands, one per line (# comments), run in the
BusyBox system and printed as they answer.  --stay leaves that system running for debshell.py
(its prompt is KFV#; debshell.py makes it KF# again).

Assets, rebuilt in work/mainline/stage/vendor/ when a source is newer:
  stock.uimg      the kernel's legacy uImage, as it sits behind the Android boot image header of
                  the stock boot partition (work/emmc-backup/p_boot.bin, page 16 KiB), CRC checked
  kf-vendor.uimg  a legacy uImage (RAM disk) around a newc cpio of tools/mainline/vendor-initramfs/
                  plus the static arm32 BusyBox of work/initramfs/dump-initramfs.cpio.gz

U-Boot, at fastboot# (the stock boot command, with a ramdisk added):
  mmc read 0 0x8020000 0x10000 0x1000      ATF
  mmc read 0 0x3FFBFC0 0x19000 0x3C        dtbo partition; the blob is at 0x3FFC000
  bootm 0x1FFBFC0 0x4100000 0x3FFC000      kernel, initramfs, device tree
  bootargs: console=ttyAMA0,115200 panic=5 rdinit=/init blkdevparts=<the stock table> kf.ip=<box-ip>/24
            (kf.ip is for the initramfs's init: the BusyBox system gets the address U-Boot had; no address
            is built into it)
  initrd_high=0xffffffff (in RAM: otherwise U-Boot fails to move the ramdisk below 0x3000000)
Run with the system python3 (pyserial).  Never send a bare Enter to this U-Boot: it repeats the
previous command.
"""
import argparse
import datetime
import os
import re
import stat
import struct
import subprocess
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ramboot as rb          # noqa: E402
import debshell               # noqa: E402

PROJ = rb.PROJ
BACKUP = os.path.join(PROJ, "work", "emmc-backup")
OLD_INITRAMFS = os.path.join(PROJ, "work", "initramfs", "dump-initramfs.cpio.gz")
SRC = os.path.join(HERE, "vendor-initramfs")
STAGE = os.path.join(PROJ, "work", "mainline", "stage", "vendor")
KERNEL, RAMDISK = "stock.uimg", "kf-vendor.uimg"

K_ADDR = 0x01FFBFC0            # where the stock boot command puts the kernel
RD_ADDR = 0x04100000           # above the stock ramdisk address: the dtbo chunk read to 0x3FFBFC0
                               # (30 KiB) reaches to 0x40033FC0, and the firmware reserves from 0x053E0000
DTBO = (0x3FFBFC0, 0x19000, 0x3C)      # addr, blk#, cnt: the dtbo partition (50 MiB, 30 KiB)
FDT_ADDR = 0x03FFC000          # the blob = DTBO address + the partition's 0x40-byte header
STOCK_PARTS = ("2M(fastboot),512K(bootargs),512K(bootargsbak),19M(recovery),2M(deviceinfo),"
               "8M(securestore),2M(atf),8M(baseparam),8M(pqparam),2M(dtbo),10M(logo),10M(logobak),"
               "20M(dfx),20M(recoverybak),60M(boot),20M(misc),20M(trustedcore),1200M(system)ro,"
               "800M(cache),400M(vendor)ro,800M(backup),50M(private),256M(cmcc),-(userdata)")
BOOTARGS = "console=ttyAMA0,115200 panic=5 rdinit=/init blkdevparts=mmcblk0:" + STOCK_PARTS

PROMPT = re.compile(r"KFV# ")     # not anchored: the stock kernel prints after a prompt
TAG = "KFV#"
READY = "=== KFV-READY"
# The controller as the vendor's U-Boot left it (it brought the card up in HS400ES at boot):
# SDHCI 0x00-0xFC, its own registers 0x500-0x54C, and the CRG's (0xF8A22000) eMMC clock, DLL,
# phase and status registers 0x280-0x2AC (the stock device tree: mmc_clk = CRG 0x288).
UBOOT_REGS = (("f9830000", 0x40), ("f9830500", 0x13), ("f8a22280", 0xb))


# ---- assets

def newc_entries(data):
    """(name, mode, contents) of every entry of a newc cpio, as cpio and gen_init_cpio write it."""
    pos = 0
    while pos + 110 <= len(data) and data[pos:pos + 6] in (b"070701", b"070702"):
        fields = [int(data[pos + 6 + 8 * i:pos + 14 + 8 * i], 16) for i in range(13)]
        mode, size, namesize = fields[1], fields[6], fields[11]
        name = data[pos + 110:pos + 110 + namesize - 1].decode()
        pos += 110 + namesize
        pos += -pos % 4
        body = data[pos:pos + size]
        pos += size
        pos += -pos % 4
        if name == "TRAILER!!!":
            break
        yield name, mode, body


def newc(entries):
    """A newc cpio out of (name, mode, data, rdev major, rdev minor)."""
    out = bytearray()

    def header(ino, mode, size, namesize, rmaj, rmin):
        return b"070701" + b"".join(b"%08X" % v for v in (
            ino, mode, 0, 0, 1, 0, size, 0, 0, rmaj, rmin, namesize, 0))

    for ino, (name, mode, data, rmaj, rmin) in enumerate(entries, 100):
        nb = name.encode() + b"\0"
        out += header(ino, mode, len(data), len(nb), rmaj, rmin) + nb
        out += b"\0" * (-len(out) % 4)
        out += data
        out += b"\0" * (-len(out) % 4)
    nb = b"TRAILER!!!\0"
    out += header(0, 0, 0, len(nb), 0, 0) + nb
    out += b"\0" * (-len(out) % 4)
    return bytes(out)


def uimage(data, name, typ, comp, arch, load=0, ep=0):
    """A legacy uImage (64-byte header, big-endian) around data."""
    head = (struct.pack(">4I", 0x27051956, 0, 0, len(data)) + struct.pack(">2I", load, ep)
            + struct.pack(">I", zlib.crc32(data) & 0xFFFFFFFF) + bytes([5, arch, typ, comp])
            + name.encode().ljust(32, b"\0"))
    return head[:4] + struct.pack(">I", zlib.crc32(head) & 0xFFFFFFFF) + head[8:] + data


def applets(busybox):
    """The applet names of a BusyBox binary: NUL separated, in one run of short strings."""
    import re
    at = busybox.find(b"cttyhack\0")
    if at < 0:
        raise SystemExit("the BusyBox has no applet name table")
    start = at
    while True:                                   # back to the first name of the run
        nul = busybox.rfind(b"\0", 0, start - 1)
        word = busybox[nul + 1:start - 1]
        if not re.fullmatch(rb"[a-z0-9_.\[\]-]{1,20}", word):
            break
        start = nul + 1
    end = at
    while True:                                   # on to the NUL after the last one
        nul = busybox.find(b"\0", end)
        word = busybox[end:nul]
        if not re.fullmatch(rb"[a-z0-9_.\[\]-]{1,20}", word):
            break
        end = nul + 1
    return busybox[start:end].decode().split("\0")[:-1]


def build_initramfs():
    directory = (None, stat.S_IFDIR | 0o755, b"", 0, 0)
    entries = [(".",) + directory[1:]]
    for root, dirs, files in os.walk(SRC):
        for name in sorted(dirs):
            entries.append((os.path.relpath(os.path.join(root, name), SRC),) + directory[1:])
        for name in sorted(files):
            path = os.path.join(root, name)
            rel = os.path.relpath(path, SRC)
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                entries.append((rel, stat.S_IFLNK | 0o777, os.readlink(path).encode(), 0, 0))
            elif stat.S_ISREG(st.st_mode):
                perm = 0o755 if rel == "init" or st.st_mode & 0o111 else 0o644     # init has to run
                entries.append((rel, stat.S_IFREG | perm, open(path, "rb").read(), 0, 0))
    old = zlib.decompress(open(OLD_INITRAMFS, "rb").read(), 31)
    busybox = [body for name, _, body in newc_entries(old) if name == "bin/busybox"]
    if len(busybox) != 1:
        raise SystemExit("%s has no single bin/busybox" % OLD_INITRAMFS)
    entries += [
        ("bin",) + directory[1:],
        ("bin/busybox", stat.S_IFREG | 0o755, busybox[0], 0, 0),
    ]
    # That BusyBox has no `--install`: one link per applet in /bin (PATH=/bin in init)
    entries += [("bin/" + name, stat.S_IFLNK | 0o777, b"busybox", 0, 0) for name in applets(busybox[0])]
    entries += [
        ("dev",) + directory[1:],
        ("dev/console", stat.S_IFCHR | 0o600, b"", 5, 1),
        ("dev/null", stat.S_IFCHR | 0o666, b"", 1, 3),
    ]
    for name in ("proc", "sys", "tmp", "root", "etc", "dev/pts"):
        entries.append((name,) + directory[1:])
    return newc(entries)


def check_uimage(data, what):
    """() -> (payload size, load, entry, crc32) after checking that the header describes the file."""
    magic, hcrc, _, size, load, ep, dcrc = struct.unpack_from(">7I", data)
    os_, arch, typ, comp = data[28:32]
    if magic != 0x27051956 or len(data) != 64 + size or arch != 2:
        raise SystemExit("%s is not an ARM (32-bit) legacy uImage describing the file" % what)
    head = bytearray(data[:64])
    struct.pack_into(">I", head, 4, 0)        # the header CRC is computed with its own field zero
    if zlib.crc32(head) & 0xFFFFFFFF != hcrc or zlib.crc32(data[64:]) & 0xFFFFFFFF != dcrc:
        raise SystemExit("%s: CRC mismatch in its uImage header" % what)
    return size, load, ep, dcrc, os_, typ, comp


def build_assets():
    """(path of each asset) -> (size, crc32), everything the box downloads checked against its file."""
    os.makedirs(STAGE, exist_ok=True)
    stamp = os.path.join(STAGE, ".stamp")
    newest = max([os.path.getmtime(p) for p in (OLD_INITRAMFS,) + tuple(
        os.path.join(r, n) for r, _, fs in os.walk(SRC) for n in fs)] + [os.path.getmtime(
        os.path.join(BACKUP, "p_boot.bin"))])
    if not os.path.exists(stamp) or os.path.getmtime(stamp) < newest:
        boot = open(os.path.join(BACKUP, "p_boot.bin"), "rb").read(32 * 1024 * 1024)
        if boot[:8] != b"ANDROID!":
            raise SystemExit("p_boot.bin does not start with an Android boot image header")
        kernel_size, page = struct.unpack_from("<I", boot, 8)[0], struct.unpack_from("<I", boot, 36)[0]
        kernel = boot[page:page + kernel_size]
        check_uimage(kernel, "the kernel in the stock boot partition")
        ramdisk = uimage(build_initramfs(), "kf-vendor", typ=3, comp=0, arch=2)
        for name, data in ((KERNEL, kernel), (RAMDISK, ramdisk)):
            with open(os.path.join(STAGE, name), "wb") as fp:
                fp.write(data)
        open(stamp, "w").write(datetime.datetime.now().isoformat() + "\n")
        print("assets rebuilt in work/mainline/stage/vendor/", flush=True)
    files = {}
    for name in (KERNEL, RAMDISK):
        data = open(os.path.join(STAGE, name), "rb").read()
        check_uimage(data, name)
        files[name] = (len(data), zlib.crc32(data) & 0xFFFFFFFF)     # what tftp moves and crc32 covers
        print("%s: %d bytes, crc32 %08x" % (name, len(data), files[name][1]), flush=True)
    return files


# ---- through U-Boot

def to_uboot(port, args):
    time.sleep(0.5)
    if not args.at_prompt:
        # The box runs Debian from the eMMC: its console reboots it and the breaker catches U-Boot.
        if not debshell.root_shell(port, args.login, 30):
            raise SystemExit("no root shell on Debian's console within 30 s (pass --login FILE, "
                             "or use --at-prompt)")
        port.log("rebooting Debian from its console")
        port.text = ""
        port.send(b"systemctl reboot\r")
        # The breaker only once the line is typed and started: a Ctrl+C that follows it closely
        # cuts it ("ystemctl: command not found", 2026-12-05) and the box does not restart.
        time.sleep(1.0)
        breaker = rb.Breaker(port)
        breaker.start()
        port.log("breaker on")
        if not rb.wait_for(port, "fastboot#", 120):
            breaker.stop()
            raise SystemExit("no U-Boot prompt within 120 s (see the log); Debian should boot again "
                             "by itself")
        breaker.join(timeout=10)
    time.sleep(0.6)              # let the breaker's last Ctrl+C land, then drop what it drew
    port.read()
    port.text = ""
    text, _ = rb.first_command(port)
    for line in text.splitlines():
        if line.startswith(("bootcmd=", "bootargs=")):
            port.log("env " + line[:120])
    for reg, count in UBOOT_REGS:       # how the vendor's own U-Boot left the controller
        text, _ = rb.uboot(port, "md.l %s 0x%x" % (reg, count), timeout=20)
        words = [word for line in text.splitlines() if re.match(reg[:5] + r"[0-9a-f]{3}:", line)
                 for word in line.split(":")[1].split()[:4]]      # every line of md.l, not its ASCII column
        print("uboot regs %s: %s" % (reg, " ".join(words)), flush=True)


def load(port, args, server_ip, files):
    for cmd in ("setenv ipaddr %s" % args.box_ip, "setenv netmask 255.255.255.0",
                "setenv serverip %s" % server_ip, "setenv tftpdstp %d" % args.tftp_port,
                "setenv tftpblocksize 1468", "setenv tftpwindowsize 64",
                "setenv tftptimeoutcountmax 40"):
        rb.uboot(port, cmd, timeout=20)
    _, found = rb.uboot(port, "ping %s" % server_ip, timeout=60,
                        marks={"ok": rb.RE_ALIVE, "fail": rb.RE_PING_FAIL})
    if "fail" in found:
        raise RuntimeError("ping %s failed: %s" % (server_ip, found["fail"].group(0)))
    print("ping %s: alive" % server_ip, flush=True)
    for name, addr in ((KERNEL, K_ADDR), (RAMDISK, RD_ADDR)):
        size, crc = files[name]
        rb.uboot(port, "mw.l 0x%x 0 1" % addr, timeout=20)        # nothing there if tftp fails
        t0 = time.monotonic()
        _, found = rb.uboot(port, "tftp 0x%x %s" % (addr, name), timeout=300,
                            marks={"ok": rb.RE_TRANSFERRED, "fail": rb.RE_TFTP_FAIL})
        got = int(found["ok"].group(1)) if "ok" in found else -1
        print("tftp %s to %#x: %d of %d bytes in %.1f s" % (name, addr, got, size, time.monotonic() - t0),
              flush=True)
        if "fail" in found or got != size:
            raise RuntimeError("tftp transfer of %s failed" % name)
        _, found = rb.uboot(port, "crc32 0x%x 0x%x" % (addr, size), timeout=90, marks={"crc": rb.RE_CRC})
        if int(found["crc"].group(1), 16) != crc:
            raise RuntimeError("CRC32 mismatch on %s: board %s, file %08x" % (name, found["crc"].group(1), crc))
        print("crc32 ok: %08x" % crc, flush=True)
    _, found = rb.uboot(port, rb.mmc_read(*DTBO), timeout=60, marks={"ok": rb.RE_BLOCKS})
    print("dtbo: %s blocks read" % found["ok"].group(1), flush=True)
    _, found = rb.uboot(port, rb.mmc_read(*rb.ATF), timeout=90, marks={"ok": rb.RE_BLOCKS})
    print("atf: %s blocks read" % found["ok"].group(1), flush=True)
    # kf.ip= is read by tools/mainline/vendor-initramfs/init: the BusyBox system gets the address U-Boot has
    rb.uboot(port, "setenv bootargs %s kf.ip=%s/24" % (BOOTARGS, args.box_ip), timeout=20)
    # Without this U-Boot moves the ramdisk into the first 48 MiB ("Failed to allocate ... below
    # 0x3000000", 2026-12-05); 0xffffffff leaves it where it is.
    rb.uboot(port, "setenv initrd_high 0xffffffff", timeout=20)


def bootm(port):
    t0 = time.monotonic()
    port.text = ""
    port.send(("bootm 0x%x 0x%x 0x%x\r" % (K_ADDR, RD_ADDR, FDT_ADDR)).encode())
    if not rb.wait_for(port, READY, 150):
        raise RuntimeError("the stock kernel did not reach the initramfs within 150 s; console tail: %r"
                           % port.text[-800:])
    if not rb.wait_for(port, PROMPT, 30):
        raise RuntimeError("no shell prompt in the initramfs; console tail: %r" % port.text[-400:])
    print("stock kernel up with the initramfs after %.1f s (%s)" % (
        time.monotonic() - t0, port.text[port.text.rfind(READY):].split("\n")[0][:110]), flush=True)
    time.sleep(2)


def run(port, cmd, timeout):
    """One command in the BusyBox system; returns the whole exchange.  That console is not quiet:
    the stock kernel prints lines of its own after a prompt (every 100 s or so), and the tty
    wraps a long command at 80 columns, so the echo is matched without line breaks and the
    prompt need not end the window (2026-12-05: with rb.run_line three commands each waited
    out their 300 s)."""
    port.text = ""
    port.send((cmd + "\r").encode())
    deadline = time.monotonic() + timeout
    echoed = re.sub(r"\s+", "", cmd)
    while time.monotonic() < deadline:
        port.read()
        flat = re.sub(r"[\r\n]+", "", port.text).replace(" ", "")
        start = port.text.find(cmd[:16])
        if (start >= 0 and echoed in flat and PROMPT.search(port.text, start + len(cmd))
                and port.idle_for() > 0.4):
            return port.text
        time.sleep(0.02)
    raise TimeoutError("no prompt within %.0fs after %r; last output: %r" % (
        timeout, cmd, port.text[-400:]))


def diag(port, path, timeout=300):
    for cmd in open(path).read().splitlines():
        cmd = cmd.strip()
        if not cmd or cmd.startswith("#"):
            continue
        try:
            text = run(port, cmd, timeout)
        except TimeoutError as exc:
            text = cmd + "\n!! %s" % exc
            port.send(b"\x03")                  # a hung command must not block the rest
            time.sleep(1)
            port.read()
        print("--- $ %s\n%s" % (cmd, "\n".join(rb.output_of(text, cmd, TAG)[:60])), flush=True)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--box-ip", help="the box's address while U-Boot downloads; the BusyBox system gets it too (kf.ip=)")
    ap.add_argument("--server-ip", help="this Mac (default: ipconfig getifaddr en1)")
    ap.add_argument("--tftp-port", type=int, default=6969)
    ap.add_argument("--at-prompt", action="store_true", help="the box already sits at fastboot#")
    ap.add_argument("--stay", action="store_true", help="leave the stock kernel's system running")
    ap.add_argument("--in-vendor", action="store_true",
                    help="the stock kernel's system runs already (--stay before): only --diag and the "
                         "way back, or --stay again")
    ap.add_argument("--diag", default=os.path.join(HERE, "diag-vendor-emmc.txt"),
                    help="shell commands to run in the BusyBox system, one per line (none to skip)")
    ap.add_argument("--login", default=os.path.join(PROJ, "work", "mainline", "out", "rootfs",
                                                    "ROOT_PASSWORD.txt"),
                    help="the root password of the Debian system, for the way back")
    ap.add_argument("--log", default=os.path.join(
        PROJ, "work", "uart", datetime.datetime.now().strftime("vendorboot-%m%d-%H%M%S.log")))
    return ap.parse_args(argv)


def main():
    args = parse_args()
    if not rb.ipv4(args.box_ip):
        raise SystemExit("no address, or not a proper one, was given for: --box-ip A.B.C.D  (the box's address "
                         "while U-Boot downloads)")
    files = build_assets()
    server_ip = args.server_ip or subprocess.run(
        ["ipconfig", "getifaddr", "en1"], capture_output=True, text=True).stdout.strip()
    if not server_ip:
        raise SystemExit("could not determine this Mac's address (use --server-ip)")
    tftp = subprocess.Popen([sys.executable, os.path.join(rb.TOOLS, "tftpsrv.py"),
                             "--root", STAGE, "--read-root", STAGE,
                             "--port", str(args.tftp_port), "--log", args.log + ".tftp",
                             "--allow", args.box_ip],          # only the box may talk to it
                            stdout=subprocess.DEVNULL)
    port = None
    try:
        port = rb.Port(args.port, args.baud, args.log)
        if args.in_vendor:
            port.send(b"\x03")                   # a fresh prompt; then a wide tty for long lines
            time.sleep(1)
            port.read()
            run(port, "stty cols 250 rows 50", 30)
            print("back in the stock kernel's system", flush=True)
        else:
            to_uboot(port, args)
            load(port, args, server_ip, files)
            bootm(port)
            run(port, "stty cols 250 rows 50", 30)
        if args.diag != "none":
            diag(port, args.diag)
        if args.stay:
            print("the stock kernel's system is left running (log: %s)" % args.log, flush=True)
            return
        port.text = ""
        port.send(b"reboot -f\r")
        if not rb.wait_for(port, "Bootrom start", 30):
            raise RuntimeError("the stock kernel did not restart; console tail: %r" % port.text[-300:])
        if args.login and os.path.exists(args.login):
            rb.console_login(port, args.login, 180)
            print("Debian is back from the eMMC (log: %s)" % args.log, flush=True)
        else:
            rb.wait_console(port, rb.RE_LOGIN, 180, "Debian's login prompt")
            print("Debian is back from the eMMC, at its login prompt (log: %s)" % args.log, flush=True)
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        if port is not None and rb.UBOOT_PROMPT.search(port.text[-300:]):
            port.log("failed at the U-Boot prompt: %s" % exc)
            rb.leave_uboot(port)           # boots Debian again: bootcmd still points at it
        raise SystemExit("%s: %s (log: %s)" % (type(exc).__name__, exc, args.log))
    finally:
        if port is not None:
            port.close()
        tftp.terminate()


if __name__ == "__main__":
    main()
