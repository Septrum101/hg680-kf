#!/usr/bin/env python3
"""Put a boot logo image onto the box's `logo` partition (mmcblk0p11) from the U-Boot prompt.
The image comes from tools/logo.py (`make`, or the stock backup work/emmc-backup/p_logo.bin).

Run with the system python3 (pyserial):
    python3 tools/logo_flash.py check  [--image FILE] [--at-prompt]   # read the partition, compare, stop
    python3 tools/logo_flash.py apply  --image FILE [--at-prompt]     # the gates, then write
    python3 tools/logo_flash.py revert [--at-prompt]                  # the stock logo back
    ... --box-ip E.F.G.H [--stay] [--log FILE] [--server-ip A.B.C.D]

Coming from Debian on the eMMC, the console reboots it and the Ctrl+C breaker catches U-Boot
(tools/mainline/vendorboot.py); with --at-prompt the box sits at fastboot# already.
Nothing is saved in the environment (setenv only in RAM, no saveenv).

No address has a default (2026-12-10: until then the author's network was): --box-ip is the box's address while U-Boot downloads, and this
computer is --server-ip, or what macOS reports for en1.

Gates, in order — a failed one leaves the eMMC as it was and boots Debian again:
  1. the image passes `logo.py check` and is 10 MiB;
  2. `mmc read` of the partition (LBA 0x1A000, 0x5000 blocks, 10 MiB) into RAM: U-Boot's own
     crc32 must be the stock image's (apply) — or the new one, then there is nothing to do;
  3. tftp of the image to RAM: bytes transferred and crc32 must match the file;
  4. `mmc write`, then `mmc read` to a second address: crc32 must match again — if not, the
     RAM copy of what was there before is written back and read back once more.
In the end the box is reset and the U-Boot boot log is read for the decoder's line
("hard in <w> <h> out <w> <h>"), then Debian is logged in on the console.
"""
import argparse
import datetime
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "mainline"))
import logo                                                   # noqa: E402
import ramboot as rb                                          # noqa: E402
import vendorboot as vb                                       # noqa: E402

PART = 10 * 1024 * 1024
# where the logo partition starts, from the stock partition table (bootargs' blkdevparts):
# 2M(fastboot),512K(bootargs),512K(bootargsbak),19M(recovery),2M(deviceinfo),8M(securestore),
# 2M(atf),8M(baseparam),8M(pqparam),2M(dtbo),10M(logo)
LBA = 52 * 1024 * 1024 // 512                                 # 0x1A000
COUNT = PART // 512                                           # 0x5000
STOCK = os.path.join(rb.PROJ, "work", "emmc-backup", "p_logo.bin")
STOCK_MD5 = "1c8f327250caa4c59d3141a0d64d31eb"
KNOWN_DIR = os.path.join(rb.PROJ, "work", "logo")       # its *.img are the pictures put on the box
CUR = 0x10000000          # what the partition holds now (kept for the way back after a bad write)
NEW = 0x11000000          # the image as tftp brought it
BACK = 0x12000000         # where the written partition is read to
STAGE = os.path.join(rb.PROJ, "work", "mainline", "stage", "logo")
RE_JPGD = re.compile(r"hard in (\d+) (\d+) out (\d+) (\d+)")
RE_WRITTEN = re.compile(r"(\d+) blocks written: OK")


class Abort(Exception):
    """A gate did not pass: nothing has been written."""


def others_on_port(path):
    """PIDs of other processes holding the console.  The box's tools do not lock the port, and a second
    process on it reads nothing while its bytes still reach the console: on 2026-12-05 a `check`
    opened it under a running ramboot.py and typed `root` into that run's login prompt."""
    out = subprocess.run(["lsof", "-t", path], capture_output=True, text=True).stdout.split()
    return [int(pid) for pid in out if int(pid) != os.getpid()]


def wait_for_port(args):
    t0 = time.monotonic()
    while True:
        busy = others_on_port(args.port)
        if not busy:
            return
        if time.monotonic() - t0 >= args.wait:
            raise SystemExit("the console %s is held by pid %s: another run is talking to the box "
                             "(wait, or pass --wait SECONDS)" % (args.port, ", ".join(map(str, busy))))
        time.sleep(1)


def crc(data):
    return zlib.crc32(data) & 0xFFFFFFFF


def ub_crc(port, addr, timeout=120):
    _, found = rb.uboot(port, "crc32 0x%x 0x%x" % (addr, PART), timeout=timeout, marks={"crc": rb.RE_CRC})
    return int(found["crc"].group(1), 16)


def ub_read(port, addr):
    _, found = rb.uboot(port, rb.mmc_read(addr, LBA, COUNT), timeout=120, marks={"ok": rb.RE_BLOCKS})
    if int(found["ok"].group(1)) != COUNT:
        raise Abort("mmc read moved %s blocks, not %d" % (found["ok"].group(1), COUNT))


def ub_tftp(port, args, server_ip, new_crc):
    """the staged logo.img to NEW: bytes and crc32 must match the file"""
    for cmd in ("setenv ipaddr %s" % args.box_ip, "setenv netmask 255.255.255.0",
                "setenv serverip %s" % server_ip, "setenv tftpdstp %d" % args.tftp_port,
                "setenv tftpblocksize 1468", "setenv tftpwindowsize 64",
                "setenv tftptimeoutcountmax 40"):
        rb.uboot(port, cmd, timeout=20)
    _, found = rb.uboot(port, "ping %s" % server_ip, timeout=60,
                        marks={"ok": rb.RE_ALIVE, "fail": rb.RE_PING_FAIL})
    if "fail" in found:
        raise Abort("ping %s failed: %s" % (server_ip, found["fail"].group(0)))
    rb.uboot(port, "mw.l 0x%x 0 1" % NEW, timeout=20)          # nothing there if tftp fails
    t0 = time.monotonic()
    _, found = rb.uboot(port, "tftp 0x%x logo.img" % NEW, timeout=300,
                        marks={"ok": rb.RE_TRANSFERRED, "fail": rb.RE_TFTP_FAIL})
    got = int(found["ok"].group(1)) if "ok" in found else -1
    print("tftp logo.img to %#x: %d of %d bytes in %.1f s" % (NEW, got, PART, time.monotonic() - t0), flush=True)
    if "fail" in found or got != PART:
        raise Abort("tftp transfer failed (%s)" % (found["fail"].group(0) if "fail" in found else "size"))
    if ub_crc(port, NEW) != new_crc:
        raise Abort("crc32 of the transferred image is not the file's %08x" % new_crc)
    print("image in RAM: crc32 ok %08x" % new_crc, flush=True)


def ub_write(port, addr):
    """`mmc write`; raises Abort when U-Boot did not confirm it (the caller then reads the
    partition back all the same — what is on the eMMC decides, not the message)"""
    text, _ = rb.uboot(port, "mmc write 0 0x%x 0x%x 0x%x" % (addr, LBA, COUNT), timeout=300)
    m = RE_WRITTEN.search(text)
    if not m or int(m.group(1)) != COUNT or "block # %d," % LBA not in text:
        raise Abort("mmc write did not report %d blocks written: %r" % (COUNT, text.splitlines()[-6:]))


def load_image(path):
    data = open(path, "rb").read()
    if len(data) != PART:
        raise Abort("%s is %d bytes, the partition is %d (tools/logo.py make pads to it)" % (path, len(data), PART))
    if logo.check(path, PART):
        raise Abort("%s does not pass tools/logo.py check (see above)" % path)
    return data


def dims(image):
    h = logo.parse_header(image)
    ji = logo.jpeg_info(image[logo.HDR_REGION:logo.HDR_REGION + h["length"]])
    return ji.get("w"), ji.get("h")


def decoder_line(text, image):
    """what U-Boot's decoder printed in the boot log at hand (the last boot in the window)"""
    m = list(RE_JPGD.finditer(text))[-1:]                # the window may hold more than one boot
    if not m:
        print("!! no jpgd line in the boot log: the logo was not decoded", flush=True)
        return False
    line = text[text.rfind("jpgd_dfx_print_timestamp"):].splitlines()[0]
    ok = image is None or (int(m[0].group(1)), int(m[0].group(2))) == dims(image)
    print("U-Boot decoded the logo: %s%s" % (line.strip()[:120],
          "" if ok else "  !! not the image's %dx%d" % dims(image)), flush=True)
    return ok


RE_STAMP = re.compile(r"\[\d\d:\d\d:\d\d\.\d{3}\] ")


def decoder_line_in_log(log, image):
    """the same from the raw console log (tools/mainline/vendorboot.py clears the console window
    once the prompt is there, so the boot that led to it lives only in the file)"""
    try:
        text = RE_STAMP.sub("", open(log, encoding="utf-8", errors="replace").read())
    except OSError:
        return False
    return decoder_line(text, image)


def boot_debian(port, args, image):
    """reset, read what U-Boot's decoder says about the logo, log in on Debian's console"""
    if args.stay:
        print("the box is left at fastboot# (log: %s)" % args.log, flush=True)
        return
    if not rb.leave_uboot(port):
        raise RuntimeError("U-Boot did not reset")
    if image is not None and rb.wait_for(port, "jpgd_dfx_print_timestamp", 60):
        decoder_line(port.text, image)
    if os.path.exists(args.login):
        rb.console_login(port, args.login, 180)
        print("Debian is back from the eMMC (log: %s)" % args.log, flush=True)
    else:
        rb.wait_console(port, rb.RE_LOGIN, 180, "Debian's login prompt")
        print("Debian is back from the eMMC, at its login prompt (log: %s)" % args.log, flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("check", "apply", "revert"))
    ap.add_argument("--image", help="the logo partition image (apply: required; check: what to compare with)")
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--box-ip", help="the box's address while U-Boot downloads (every run needs it)")
    ap.add_argument("--server-ip", help="this Mac (default: ipconfig getifaddr en1)")
    ap.add_argument("--tftp-port", type=int, default=6969)
    ap.add_argument("--at-prompt", action="store_true", help="the box already sits at fastboot#")
    ap.add_argument("--stay", action="store_true", help="leave the box at fastboot#")
    ap.add_argument("--wait", type=int, default=0, help="seconds to wait for another run to release the console")
    ap.add_argument("--login", default=os.path.join(rb.PROJ, "work", "mainline", "out", "rootfs",
                                                    "ROOT_PASSWORD.txt"))
    ap.add_argument("--log", default=os.path.join(
        rb.PROJ, "work", "uart", datetime.datetime.now().strftime("logo-%m%d-%H%M%S.log")))
    args = ap.parse_args()
    if not rb.ipv4(args.box_ip):
        raise SystemExit("no address, or not a proper one, was given for: --box-ip A.B.C.D  (the box's address "
                         "while U-Boot downloads)")

    stock = open(STOCK, "rb").read()
    if len(stock) != PART or hashlib.md5(stock).hexdigest() != STOCK_MD5:
        raise SystemExit("%s is not the verified stock backup" % STOCK)
    stock_crc = crc(stock)
    # what the partition may hold before an apply: the stock picture or an image that was put
    # there with this tool (work/logo/*.img); anything else is not written over
    known = {stock_crc: STOCK}
    for name in sorted(os.listdir(KNOWN_DIR)) if os.path.isdir(KNOWN_DIR) else []:
        if name.endswith(".img"):
            f = os.path.join(KNOWN_DIR, name)
            if os.path.getsize(f) == PART:
                known.setdefault(crc(open(f, "rb").read()), f)
    image = None
    if args.what == "revert":
        image, path = stock, STOCK
    elif args.image:
        image, path = load_image(args.image), args.image
    elif args.what == "apply":
        raise SystemExit("apply needs --image FILE (tools/logo.py make)")
    if args.what == "check" and image is None:
        image, path = stock, STOCK

    server_ip = args.server_ip or subprocess.run(
        ["ipconfig", "getifaddr", "en1"], capture_output=True, text=True).stdout.strip()
    if not server_ip:
        raise SystemExit("could not determine this Mac's address (use --server-ip)")
    if LBA != 0x1A000 or COUNT != 0x5000:
        raise SystemExit("partition geometry %#x/%#x is not the expected 0x1a000/0x5000" % (LBA, COUNT))
    if image is not None:
        os.makedirs(STAGE, exist_ok=True)
        shutil.copyfile(path, os.path.join(STAGE, "logo.img"))
    port = None
    tftp = None
    written = False
    try:
        tftp = subprocess.Popen([sys.executable, os.path.join(rb.TOOLS, "tftpsrv.py"),
                                 "--root", STAGE, "--read-root", STAGE,
                                 "--port", str(args.tftp_port), "--log", args.log + ".tftp",
                                 "--allow", args.box_ip],          # only the box may talk to it
                                stdout=subprocess.DEVNULL)
        time.sleep(0.6)
        if tftp.poll() is not None:
            raise SystemExit("UDP %d is in use (another run's tftpsrv?): %s" % (args.tftp_port, args.log + ".tftp"))
        wait_for_port(args)
        port = rb.Port(args.port, args.baud, args.log)
        vb.to_uboot(port, args)
        decoder_line_in_log(args.log, image)   # the boot that led to this prompt
        ub_read(port, CUR)
        now_crc = ub_crc(port, CUR)
        new_crc = crc(image) if image is not None else None
        print("logo partition on the eMMC: crc32 %08x (stock %08x%s)" % (
            now_crc, stock_crc, ", image %08x" % new_crc if new_crc is not None else ""), flush=True)
        if args.what == "check":
            if image is not None:
                print("check: %s" % ("the partition holds the image" if now_crc == new_crc else
                                     "the partition does NOT hold the image"), flush=True)
                ub_tftp(port, args, server_ip, new_crc)        # the transfer too, writing nothing
        elif new_crc == now_crc:
            print("the partition already holds %s: nothing to write" % path, flush=True)
        elif args.what == "apply" and now_crc not in known:
            raise Abort("the partition holds crc32 %08x, neither the stock logo nor an image from "
                        "%s: not writing over something unknown (tools/logo_flash.py revert puts the "
                        "stock logo back)" % (now_crc, KNOWN_DIR))
        else:
            ub_tftp(port, args, server_ip, new_crc)
            print("writing %d blocks at LBA %#x" % (COUNT, LBA), flush=True)
            written = True
            write_error = None
            try:
                ub_write(port, NEW)
            except Abort as exc:               # not confirmed: read back before saying anything
                write_error = exc
            ub_read(port, BACK)
            back_crc = ub_crc(port, BACK)
            if back_crc == new_crc and write_error is None:
                print("read back from the eMMC: crc32 %08x — the logo partition now holds %s" % (new_crc, path),
                      flush=True)
            elif back_crc == new_crc:
                raise Abort("the partition holds the new image, but mmc write did not confirm it (%s)" % write_error)
            else:
                print("!! read back gives crc32 %08x, not %08x: writing what was there before back" % (
                    back_crc, new_crc), flush=True)
                ub_write(port, CUR)
                ub_read(port, BACK)
                if ub_crc(port, BACK) != now_crc:
                    raise Abort("the partition is neither the new nor the old image now: run "
                                "tools/logo_flash.py revert")
                raise Abort("the write did not stick; the previous content was written back (crc32 %08x)" % now_crc)
        boot_debian(port, args, None if args.what == "check" else image)
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        if port is not None and rb.UBOOT_PROMPT.search(port.text[-300:]):
            port.log("failed at the U-Boot prompt: %s" % exc)
            # boots Debian again (bootcmd still points at it) and, after a write, tells what the
            # decoder says on the way (2026-12-05: the first apply died here, right after the write)
            if rb.leave_uboot(port) and written and image is not None:
                if rb.wait_for(port, "jpgd_dfx_print_timestamp", 60):
                    decoder_line(port.text, image)
        raise SystemExit("%s: %s (log: %s)" % (type(exc).__name__, exc, args.log))
    finally:
        if port is not None:
            port.close()
        if tftp is not None:
            tftp.terminate()


if __name__ == "__main__":
    main()
