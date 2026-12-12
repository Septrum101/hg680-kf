#!/usr/bin/env python3
"""The rescue image of the HG680-KF on its recovery partition, from the U-Boot prompt.
The image is built by tools/mainline/kf_rescue_build.sh (work/mainline/out/kf-rescue/recovery.img):
the BusyBox system with the web page that the stock U-Boot boots when the board key (GPIO5_2) is
held at power-on, or when the bootloader message in misc says boot-recovery.

Run with the system python3 (pyserial):
    python3 tools/mainline/kf_rescue.py check                  # the image, the stock backup, the box, the console:
                                                             # writes nothing, opens no serial port
    python3 tools/mainline/kf_rescue.py test [--no-fephy]     # the image booted from RAM (TFTP to 0x2000000,
                                                             # (exit 0 only when every check passed)
                                                             # bootm 0x2004000: the recovery path's own call) and
                                                             # its page rehearsed against /dev/ram0..3:
                                                             # writes nothing to the eMMC
          test --boot trace|guard|plain|kd [--kernel final] [--fephy-el1]
                                                             # probes of that call (2026-12-07: three RAM
                                                             # boots hung after BL31's two lines): a probe shim
                                                             # says on the console what it does -- 0 as its
                                                             # first instruction, then around each of its
                                                             # five writes, K before the Image; guard also
                                                             # installs an exception table (V) and survives a
                                                             # write that faults; plain has no write; kd = this
                                                             # kernel in the layout of a normal boot (KD's
                                                             # shim, the five mw.l typed first).  --fephy-el1:
                                                             # in the rescue system, devmem writes the five
                                                             # registers (see fephy_el1_test)
    python3 tools/mainline/kf_rescue.py apply  [--at-prompt] [--dry-run]
                                                             # recovery partition <- recovery.img, read back two ways;
                                                             # --dry-run: the gates before the write only, nothing written
    python3 tools/mainline/kf_rescue.py revert [--at-prompt] [--dry-run]  # the stock recovery back (work/emmc-backup/p_recovery.bin)
    python3 tools/mainline/kf_rescue.py installtest [--no-fephy] [--stay]
                                                             # the image from RAM like test, then the install job of its
                                                             # page against a loop disk in RAM (the real eMMC read before
                                                             # and after, never written): a fresh Debian from a URL that
                                                             # this Mac serves, and from the five files uploaded through
                                                             # the page; 2026-12-09.  Needs a development script of
                                                             # the research folder, not of this repository
    python3 tools/mainline/kf_rescue.py enter  [--no-reboot]  # in Debian, over ssh: the bootloader message that makes
                                                             # the next boot come up in the recovery partition
    python3 tools/mainline/kf_rescue.py leave                 # the rescue system on the box restarts (its page's reboot)
    ... [--stay] [--log FILE] [--server-ip A.B.C.D] --box root@<the box's address>
        [--box-ip E.F.G.H] [--rescue-ip A.B.C.D]

Coming from Debian on the eMMC, the console reboots the box and the Ctrl+C breaker catches U-Boot
(tools/mainline/vendorboot.py); with --at-prompt the box sits at fastboot# already.  Nothing is
saved in the environment (setenv only in RAM, no saveenv).  Run  python3 tools/mainline/kf-serial-test.py
before every serial run (docs/03).  Debian itself is reached over ssh at --box (root@<the box's
address>): the first gate of apply, the box a test brings back, enter, and the Debian that comes
back after leave.

No address has a default (2026-12-10: until then the author's network was).  Every action takes --box; test, installtest, apply and revert
also --box-ip (the box's address while U-Boot downloads); enter and leave also --rescue-ip (where the
rescue system's page is).  This computer's address is --server-ip, or what macOS reports for en1.

apply's gates, in order -- a failed one leaves the eMMC as it was and boots Debian again:
  0. over ssh, the running system's own partition table: mmcblk0p4 ("recovery") is at block 0x1800
     with 38,912 blocks, where this tool writes (2026-12-08 22:07: the first apply stopped at
     gate 2 because this tool had the block wrong, 0x6000)
  1. the image is the built one: layout, CRCs, the shim, its sha256 as recovery.json and SHA256SUMS say
  2. `mmc read` of the whole partition into RAM: U-Boot's own crc32 must be the stock recovery's,
     or the start of the partition must be a rescue image this tool put there before -- not
     something unknown
  3. tftp of the image to RAM: bytes transferred and crc32 must match the file
  4. `mmc write` of the image's own blocks, then `mmc read` of those to a second address: crc32
     must match again, and what was read is uploaded with tftpput and hashed on the Mac (sha256)
     -- if not, the RAM copy of what was there before is written back and read back once more
The partition is 19 MiB (38,912 sectors at block 0x1800); the image is padded to 512 bytes and
only its own blocks are written: what lies beyond it in the partition (the stock image's tail)
is left as it is.

test, without --no-fephy, boots Debian's own kernel once without the five FEPHY writes of
bootcmd (what the recovery path is like: U-Boot runs no network command there) and says whether
its network comes up; --no-fephy skips that.  Then the rescue image itself: before bootm the five
registers are put back to their power-on values (--keep-fephy leaves what U-Boot's own network
commands wrote), so that the wake-up in the rescue system's init is a real one -- as it is when
the key is held at power-on -- and with it the second probe of the GMAC driver (fephy_reprobe:
that driver looks for the PHY at boot, once, while the PHY is still in reset).  In the rescue
system the page is pointed at RAM disks by a second
httpd, tools/mainline/kf_rescue_rehearsal.py drives it from this Mac (uploads, the flash job,
downloads from this Mac, mount and passwd on a RAM disk), and the real httpd is started again.

--exp <name>: the same test on an experiment's image, built with KF_EXP=<name> (a kernel with
one change tried in a tree of its own: work/mainline/out/kf-rescue-<name>).  It is booted from
RAM and never written; apply, revert and enter refuse it.  --stay leaves the box in the rescue
system that was booted, for experiments on the console.
"""

import argparse
import binascii
import datetime
import functools
import gzip
import hashlib
import http.server
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import ramboot as rb                                          # noqa: E402
import vendorboot as vb                                       # noqa: E402
import kf_pack_recovery as pk                                 # noqa: E402

REL = os.path.join(rb.PROJ, "work", "mainline", "out", "kf-rescue")
HISTORY = os.path.join(rb.PROJ, "work", "mainline", "out", "kf-rescue-history")
IMG = os.path.join(REL, "recovery.img")
INFO = os.path.join(REL, "recovery.json")
STOCK = os.path.join(rb.PROJ, "work", "emmc-backup", "p_recovery.bin")
MANIFEST = os.path.join(rb.PROJ, "work", "emmc-backup", "manifest.json")
# The recovery partition on the eMMC: block 0x1800 (3 MiB = 2M fastboot + 512K bootargs + 512K
# bootargsbak, the first three entries of the blkdevparts table -- the one U-Boot resolves names
# by and the one the kernel cuts mmcblk0p4 from), 38,912 blocks (19 MiB).
# Until 2026-12-08 22:07 this said 0x6000 (12 MiB: nine MiB inside the partition), a wrong
# constant: the first apply stopped at its second gate because what U-Boot read from there was
# not the stock recovery.  partition_place() asks the running system where mmcblk0p4 is before
# anything is written.
LBA, COUNT = 0x1800, 38912
PART = COUNT * 512
# In U-Boot's RAM: what the partition holds (19 MiB from 256 MiB), the image, what is read back.
# The image does not overlap the copy of the old content: a rollback writes from that copy.
CUR, NEW, BACK = 0x10000000, 0x11400000, 0x12000000
STAGE = os.path.join(rb.PROJ, "work", "mainline", "stage", "kf-rescue")
EVIDENCE = os.path.join(rb.PROJ, "work", "mainline", "evidence", "rescue")
FINAL_DIR = os.path.join(rb.PROJ, "work", "mainline", "out",
                         "hi3798mv320-fiberhome-hg680kf-arm64-all-2g-hdmi-bt-dvfs-final")   # Debian's kernel
TEST_UIMAGE = os.path.join(os.path.dirname(FINAL_DIR),
                           "hi3798mv320-fiberhome-hg680kf-arm64-all-2g-hdmi-bt-dvfs-desktop-final", "uImage")
RE_HANDOFF = re.compile(r"Built : [^\r\n]*")     # BL31's last line: the console is the kernel's after it
RE_TRACE = re.compile(r"[\r\n]*([0-5A-EKXSV]*)")  # what a probe shim prints, right after it
KERNEL_FIRST = "Booting Linux on physical CPU"
BOX = None                      # root@<the box's address>: --box of main() (no default since 2026-12-10)
LOAD = 0x02000000                        # where U-Boot reads the recovery partition; bootm 0x2004000
# The five FEPHY registers as a power-on leaves them (2026-12-07, and KD's UBOOT-USB-BOOT.md).
# U-Boot's own network commands set them to FEPHY_INIT, so a test that came by TFTP puts them
# back before bootm: the recovery path runs no network command, and init's fephy_wake has to do
# a real wake-up once.
FEPHY_RESET = {"f8a220cc": "00000020", "f8a220d0": "00100001", "f8a22388": "00000011",
               "f8a223bc": "00000001", "f984300c": "00000000"}
# the console prompt: 'kf-rescue# ' (this BusyBox's ash prints PS1 as it is); the first image
# of 2026-12-07 had set PS1='kf-rescue:$PWD # ', which it then printed literally.  The tag is
# what ends the output of a command for rb.output_of: a part of the prompt, as KF# is for
# Debian's.  (2026-12-08: it was still 'kf-rescue:', the first prompt's -- every output came
# back with the prompt line attached, and one that contained 'kf-rescue:' was cut short there;
# work/mainline/evidence/rescue/consolerun-test.py shows both against the image's own ash.)
RESCUE_PROMPT = re.compile(r"(?:^|[\r\n])kf-rescue(?::\$PWD)? ?# ?$")
RESCUE_TAG = "kf-rescue#"
TEST_CONF = ["KFBOOT=/dev/ram0", "ROOT=/dev/ram1", "RECOVERY=/dev/ram2", "MISC=/dev/ram3",
             "BOOTARGS=/dev/ram3", "DISK=/dev/ram0", "KFBOOT_MAX=33554368"]
RE_WRITTEN = re.compile(r"(\d+) blocks written: OK")


class Abort(Exception):
    """A gate did not pass: nothing has been written."""


def crc(data):
    return zlib.crc32(data) & 0xFFFFFFFF


def now():
    return datetime.datetime.now().strftime("%H:%M:%S")


def say(text):
    print("[%s] %s" % (now(), text), flush=True)


# ---- gates that need no console

def load_image():
    if not os.path.exists(IMG):
        raise SystemExit("no %s: run  bash tools/mainline/run.sh kf_rescue_build.sh" % IMG)
    data = open(IMG, "rb").read()
    found = pk.verify(data)
    info = json.load(open(INFO, encoding="ascii"))
    if found["sha256"] != info["sha256"] or found["version"] != info["version"]:
        raise Abort("%s is not the image recovery.json describes (sha256 %s there, %s in the file)"
                    % (IMG, info["sha256"][:16], found["sha256"][:16]))
    sums = open(os.path.join(REL, "SHA256SUMS"), encoding="ascii").read()
    if ("%s  recovery.img\n" % found["sha256"]) not in sums:
        raise Abort("SHA256SUMS does not list this recovery.img with its sha256")
    return data, found


def load_stock():
    data = open(STOCK, "rb").read()
    entry = [p for p in json.load(open(MANIFEST, encoding="utf-8"))["partitions"] if p["name"] == "recovery"][0]
    digest = hashlib.sha256(data).hexdigest()
    if len(data) != PART or entry["sha256"] != digest or entry["crc32"] != "%08x" % crc(data):
        raise Abort("%s is not the verified stock backup (size %d, sha256 %s)" % (STOCK, len(data), digest[:16]))
    return data


def rescue_images():
    """[(path, bytes)] of the rescue images this tool may write over: out/kf-rescue and the copies
    it kept in out/kf-rescue-history."""
    paths = [IMG]
    if os.path.isdir(HISTORY):
        for name in sorted(os.listdir(HISTORY)):
            path = os.path.join(HISTORY, name, "recovery.img")
            if os.path.exists(path):
                paths.append(path)
    return [(path, open(path, "rb").read()) for path in paths if os.path.exists(path)]


def ssh_box(command, timeout=60):
    """One command in Debian on the box, over ssh; its output.  (The command is passed as one word.)"""
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", BOX, command],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise Abort("the box did not run `%s`: %s" % (command, r.stderr.strip()[:200]))
    return r.stdout


def partition_place():
    """Where the running Debian has the recovery partition, as its kernel cut it from the command
    line's blkdevparts: (start block, blocks).  Nothing is returned when mmcblk0p4 is not called
    "recovery" there (Abort)."""
    out = ssh_box("tr ' ' '\\n' </proc/cmdline | sed -n 's/^blkdevparts=mmcblk0://p' | cut -d, -f4; "
                  "cat /sys/block/mmcblk0/mmcblk0p4/start /sys/block/mmcblk0/mmcblk0p4/size").split("\n")
    name, start, size = out[0].strip(), out[1].strip(), out[2].strip()
    if name != "19M(recovery)":
        raise Abort("the fourth partition of the running system's blkdevparts is %r, not '19M(recovery)': "
                    "where its recovery partition is, is not known here" % name)
    return int(start), int(size)


def box_state(image_bytes):
    """What Debian on the box says: the kernel; the recovery partition's sha256 over its first
    image_bytes -- the room apply writes -- and over the rest, which apply leaves as it was (it
    writes the image's blocks only, so the stock tail stays behind a 15 MiB image in a partition
    of 19); and how many bytes of misc's first 4 KiB are not zero."""
    out = ssh_box("uname -r; head -c %d /dev/mmcblk0p4 | sha256sum | cut -d' ' -f1; "
                  "tail -c +%d /dev/mmcblk0p4 | sha256sum | cut -d' ' -f1; "
                  "head -c 4096 /dev/mmcblk0p16 | tr -d '\\000' | wc -c" % (image_bytes, image_bytes + 1))
    kernel, head, tail, misc = out.split("\n")[:4]
    return {"kernel": kernel, "head": head, "tail": tail, "misc_nonzero": int(misc.strip())}


def recovery_holds(state, data, found):
    """What the recovery partition holds, as box_state(len(data)) sees it: ("rescue" | "stock" |
    None, the sentence).  The first len(data) bytes are compared with this rescue image and with
    the stock recovery's start, the rest with the stock tail."""
    stock = load_stock()
    tail = stock[len(data):]
    stock_tail = hashlib.sha256(tail).hexdigest()
    if state["head"] == found["sha256"]:
        if state["tail"] != stock_tail:
            after = "something else after it (sha256 %s)" % state["tail"][:16]
        else:
            after = "zeros after it (the stock image's tail is zeros too)" if not any(tail) \
                else "the stock image's tail after it, as apply leaves it"
        return "rescue", "the rescue image (this one), %s" % after
    if state["head"] == hashlib.sha256(stock[:len(data)]).hexdigest() and state["tail"] == stock_tail:
        return "stock", "the STOCK recovery: holding the board key at power-on would boot it (docs/12, step 3)"
    return None, "something else (sha256 %s)" % state["head"][:16]


def others_on_port(path):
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


def other_runs():
    out = subprocess.run(["pgrep", "-fl", "ramboot.py|install.py|netboot.py|ubshell.py|logo_flash.py|"
                          "vendorboot.py|debshell.py|ramboot_sim|install_sim|"
                          # kf_rescue.py counts with one of these actions behind its options: --box and the rest
                          # may stand before the action (2026-12-10; until then such a run was not seen here)
                          "kf_rescue.py( +[^ ]+)* +(test|installtest|apply|revert)( |$)"],
                         capture_output=True, text=True).stdout
    # only lines that start with a pid: a long command line comes back wrapped, and any shell whose
    # own command text contains these names is listed too (2026-12-07: one such line broke `check`)
    runs = []
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0].isdigit() and int(parts[0]) != os.getpid():
            runs.append(" ".join(parts[1:])[:120])
    return runs


def action_check(args):
    data, found = load_image()
    print("recovery.img: %d bytes (%d of the partition's %d sectors), sha256 %s" % (
        found["bytes"], found["sectors"], COUNT, found["sha256"]))
    print("              %s" % found["version"])
    print("              Image %d bytes; uImage header at %#x in the partition, load = entry = %#x "
          "(bootm copies it there)" % (found["image_bytes"], LOAD + pk.PAGE, pk.SHIM_ADDR))
    stock = load_stock()
    print("stock backup: %s, sha256 %s (the manifest's)" % (STOCK, hashlib.sha256(stock).hexdigest()[:16]))
    runs = other_runs()
    if runs:
        print("!! other runs that talk to the box:\n   " + "\n   ".join(runs))
    busy = others_on_port(args.port)
    print("console %s: %s" % (args.port, "free" if not busy else "HELD by pid %s" % ", ".join(map(str, busy))))
    try:
        state = box_state(len(data))
    except (Abort, subprocess.SubprocessError) as exc:
        print("box: not reachable as Debian over ssh (%s)" % exc)
        return 1
    kind, what = recovery_holds(state, data, found)
    print("box: kernel %s" % state["kernel"])
    print("     recovery partition holds %s" % what)
    print("     misc's first 4 KiB: %s" % ("zeros" if state["misc_nonzero"] == 0 else
          "%d bytes that are not zero: a bootloader message, the next boot goes to recovery" % state["misc_nonzero"]))
    start, size = partition_place()
    print("     the running system has this partition at block %d, %d blocks: %s" % (
        start, size, "where this tool writes" if (start, size) == (LBA, COUNT) else
        "NOT where this tool writes (block %d, %d blocks) -- apply would refuse" % (LBA, COUNT)))
    if (start, size) != (LBA, COUNT):
        print("check: apply would refuse: the block this tool writes at is not where the box has the partition")
        return 1
    print("check: apply would %s" % ("have nothing to do" if kind == "rescue" else
          "download %d bytes by TFTP, `mmc write` %d sectors at LBA %#x (the rest of the partition stays), "
          "read them back (crc32, then tftpput and sha256 here)" % (len(data), len(data) // 512, LBA)))
    return 0


# ---- through the console

def ub_read(port, addr, count=COUNT):
    _, found = rb.uboot(port, rb.mmc_read(addr, LBA, count), timeout=120, marks={"ok": rb.RE_BLOCKS})
    if int(found["ok"].group(1)) != count:
        raise Abort("mmc read moved %s blocks, not %d" % (found["ok"].group(1), count))


def ub_crc(port, addr, length):
    _, found = rb.uboot(port, "crc32 0x%x 0x%x" % (addr, length), timeout=120, marks={"crc": rb.RE_CRC})
    return int(found["crc"].group(1), 16)


def net_up(port, args, server_ip):
    for cmd in ("setenv ipaddr %s" % args.box_ip, "setenv netmask 255.255.255.0",
                "setenv serverip %s" % server_ip, "setenv tftpdstp %d" % args.tftp_port,
                "setenv tftpblocksize 1468", "setenv tftpwindowsize 64",
                "setenv tftptimeoutcountmax 40"):
        rb.uboot(port, cmd, timeout=20)
    _, found = rb.uboot(port, "ping %s" % server_ip, timeout=60, marks={"ok": rb.RE_ALIVE, "fail": rb.RE_PING_FAIL})
    if "fail" in found:
        raise Abort("ping %s failed: %s" % (server_ip, found["fail"].group(0)))
    say("ping %s: alive" % server_ip)


def ub_tftp(port, name, addr, data):
    """the staged file into RAM at addr: bytes transferred and crc32 must match the file"""
    want = crc(data)
    rb.uboot(port, "mw.l 0x%x 0 1" % addr, timeout=20)          # nothing there if tftp fails
    t0 = time.monotonic()
    _, found = rb.uboot(port, "tftp 0x%x %s" % (addr, name), timeout=600,
                        marks={"ok": rb.RE_TRANSFERRED, "fail": rb.RE_TFTP_FAIL})
    got = int(found["ok"].group(1)) if "ok" in found else -1
    say("tftp %s to %#x: %d of %d bytes in %.1f s" % (name, addr, got, len(data), time.monotonic() - t0))
    if "fail" in found or got != len(data):
        raise Abort("tftp transfer failed (%s)" % (found["fail"].group(0) if "fail" in found else "size"))
    if ub_crc(port, addr, len(data)) != want:
        raise Abort("crc32 of the transferred image is not the file's %08x" % want)
    say("image in RAM: crc32 ok %08x" % want)


def ub_tftpput(port, name, addr, length):
    """RAM to the Mac (the stage directory): the file's bytes."""
    path = os.path.join(STAGE, name)
    if os.path.exists(path):
        os.remove(path)
    _, found = rb.uboot(port, "tftpput 0x%x 0x%x %s" % (addr, length, name), timeout=900,
                        marks={"ok": rb.RE_TRANSFERRED, "fail": rb.RE_TFTP_FAIL})
    got = int(found["ok"].group(1)) if "ok" in found else -1
    for _ in range(30):                 # the server renames .partial to the name after the last block
        if os.path.exists(path) or "fail" in found:
            break
        time.sleep(0.2)
    if "fail" in found or got != length or not os.path.exists(path) or os.path.getsize(path) != length:
        raise Abort("tftpput of what was read back moved %d of %d bytes" % (got, length))
    return open(path, "rb").read()


def ub_write(port, addr, count=COUNT):
    text, _ = rb.uboot(port, "mmc write 0 0x%x 0x%x 0x%x" % (addr, LBA, count), timeout=300)
    m = RE_WRITTEN.search(text)
    if not m or int(m.group(1)) != count or "block # %d," % LBA not in text:
        raise Abort("mmc write did not report %d blocks written: %r" % (count, text.splitlines()[-6:]))


def read_regs(port, regs):
    values = {}
    for reg in regs:
        text, _ = rb.uboot(port, "md.l %s 1" % reg, timeout=20)
        m = re.search(r"%s: ([0-9a-f]{8})" % reg, text)
        values[reg] = m.group(1) if m else None
    return values


def reboot_to_uboot(port, command):
    """From the system that runs (Debian or the rescue system): its reboot command, then Ctrl+C
    until U-Boot's prompt (bootdelay=0).  The breaker starts only once the system says it
    restarts (a Ctrl+C that follows the typed line closely cuts it: 2026-12-05)."""
    port.text = ""
    port.send(command)
    if not rb.wait_for(port, command.decode().strip(), 10):
        raise RuntimeError("the console does not echo %r; tail: %r" % (command, port.text[-200:]))
    if not rb.wait_for(port, rb.RE_RESTARTING, 60):
        raise RuntimeError("the system does not restart after %r; console tail: %r" % (command, port.text[-300:]))
    breaker = rb.Breaker(port)
    breaker.start()
    ok = rb.wait_for(port, "fastboot#", 120)
    breaker.stop()
    breaker.join(timeout=10)
    if not ok:
        raise RuntimeError("no U-Boot prompt within 120 s of the reboot (see the log)")
    time.sleep(0.6)              # let the breaker's last Ctrl+C land, then drop what it drew
    port.read()
    port.text = ""
    rb.first_command(port)


def fephy_test(port, args, server_ip):
    """Does the installed Debian's network come up when U-Boot ran no network command and wrote
    none of the five FEPHY registers (what the recovery path is like)?  Debian's own kernel, from
    kfboot, started the way bootcmd does minus the mw.l."""
    before = read_regs(port, list(rb.FEPHY_INIT))
    say("FEPHY registers as U-Boot left them (no network command ran): %s" % " ".join(
        "%s=%s" % (r, v) for r, v in before.items()))
    say("  %s" % ("already what fephy_init writes" if before == rb.FEPHY_INIT
                  else "NOT what the five mw.l of bootcmd write"))
    rb.uboot(port, "mw.l 0x%x 0 1" % rb.LOAD, timeout=20)
    rb.uboot(port, rb.mmc_read(*rb.ATF), timeout=90, marks={"ok": rb.RE_BLOCKS})
    rb.uboot(port, rb.mmc_read(rb.LOAD, 0x6a000, 0x10000), timeout=90, marks={"ok": rb.RE_BLOCKS})
    say("starting Debian's kernel from kfboot without those writes ...")
    port.text = ""
    port.send(b"bootm 0x1fdffc0\r")
    rb.console_login(port, args.login, 240)
    cmd = "ip -4 -br addr show eth0; ping -c 3 -W 2 %s | tail -n 3" % server_ip
    try:
        text, _ = rb.run_line(port, cmd, rb.KF_PROMPT, 60)
        out = "\n".join(rb.output_of(text, cmd, rb.KF_TAG))
    except TimeoutError as exc:
        out = "no answer: %s" % exc
    up = " 0% packet loss" in out or ", 3 received" in out
    say("Debian without the FEPHY writes: network %s" % ("WORKS" if up else "DOES NOT WORK"))
    for line in out.splitlines()[:8]:
        say("  | " + line[:150])
    return {"registers_before": before, "network_up": up, "output": out}


RE_JOB_NOTICE = re.compile(r"^\[\d+\][+ -]? +\S.*")     # ash before a prompt: "[2]+  Terminated  httpd ..."


def rescue_run(port, cmd, timeout=120):
    """One command in the rescue system's shell; its output without the prompt and without the
    notices ash prints for its own background jobs that ended (the httpd a test run swaps)."""
    text, _ = rb.run_line(port, cmd, RESCUE_PROMPT, timeout)
    return "\n".join(line for line in rb.output_of(text, cmd, RESCUE_TAG) if not RE_JOB_NOTICE.match(line))


def http_get(url, timeout=20):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def boot_image(args, found):
    """What a test boots: (bytes, name in the stage directory, where TFTP puts it, what bootm is
    given, whether U-Boot writes the five FEPHY registers first, a description)."""
    if args.boot == "release" and args.kernel == "rescue":
        return open(IMG, "rb").read(), "recovery.img", LOAD, LOAD + pk.PAGE, False, "the built rescue image"
    if args.kernel == "final":
        folder, dtb_name, what = FINAL_DIR, "hi3798mv320-fiberhome-hg680kf-arm64-all-2g-hdmi-bt-dvfs.dtb", \
            "Debian's own kernel"
    else:
        folder, dtb_name, what = REL, "board.dtb", "the rescue kernel"
    image = open(os.path.join(folder, "Image"), "rb").read()
    dtb = open(os.path.join(folder, dtb_name), "rb").read()
    if args.boot == "kd":
        sys.path.insert(0, os.path.join(rb.PROJ, "work", "mainline", "repo", "scripts"))
        import pack_arm64                                       # noqa: E402
        return pack_arm64.pack_uimage(image, dtb), "probe-uImage", rb.LOAD, rb.LOAD, True, \
            what + " in the layout of a normal boot"
    kind = args.boot                                            # trace, plain; or release with another kernel
    data = pk.pack(image, dtb, "KF-RESCUE probe: %s shim, %s" % (kind, what), "", "KF probe", kind)
    return data, "probe-%s.img" % kind, LOAD, LOAD + pk.PAGE, False, what + " with the %s shim" % kind


def wait_system(port, args):
    """After bootm, until a prompt: which system came up (rescue, debian) and what the console
    showed between BL31's last line and the kernel's first one.  A hand-off after which nothing
    comes is reported as such once it cannot be a slow kernel any more.
    A rescue shell behind a kernel that keeps printing (2026-12-08: `inconsistent rx_skb` without
    end) never has the prompt at the end of the window, and the prompt itself does not match in
    the middle of the flood.  The shell still takes its input -- a line typed before the shell
    starts waits in the console's input buffer -- so once the kernel has printed that message for
    5 s without a pause, `dmesg -n 1` is typed blind, which ends the kernel's output."""
    t0 = time.monotonic()
    kernel_at = None
    quieted, last_quiet = 0, time.monotonic()
    while True:
        port.read()
        text = port.text
        m = RE_HANDOFF.search(text)
        trace = RE_TRACE.match(text, m.end()).group(1) if m else ""
        if RESCUE_PROMPT.search(text[-300:]):
            return "rescue", trace, time.monotonic() - t0
        if rb.RE_LOGIN.search(text[-200:]):
            return "debian", trace, time.monotonic() - t0
        if kernel_at is None and KERNEL_FIRST in text:
            kernel_at = time.monotonic()
            say("the kernel starts %s after the hand-off%s" % (
                "%.1f s" % (kernel_at - t0), " -- the shim's writes did not stop it" if trace.endswith("K") else ""))
        now = time.monotonic()
        if port.idle_for() > 0.4:
            last_quiet = now
        floods = text.count("inconsistent rx_skb") + text.count("that is not ours")
        if quieted < 2 and kernel_at is not None and now - last_quiet > 5 and now - kernel_at > 8 and floods >= 10:
            quieted += 1
            say("the kernel prints without end (%d x 'inconsistent rx_skb' in the window) and the console had no "
                "pause for %.0f s: typing `dmesg -n 1` blind (%d)" % (floods, now - last_quiet, quieted))
            port.send(b"dmesg -n 1\r")
            last_quiet = now
        silent = now - (kernel_at or t0)
        if kernel_at is None and silent > args.silent:
            raise RuntimeError("no kernel output for %d s after BL31's hand-off (%s): the console went silent "
                               "after %r; tail: %r" % (args.silent, "the kernel never started" if not trace.endswith("K")
                                                       else "the shim finished, the kernel did not start", trace[-60:],
                                                       rb.clean(text[-240:])))
        if kernel_at is not None and silent > 150:
            raise RuntimeError("the kernel started but no prompt came for 150 s%s; tail: %r" % (
                "" if not floods else " (%d x 'inconsistent rx_skb' in the window)" % floods, rb.clean(text[-400:])))
        time.sleep(0.2)


def fephy_el1_test(port):
    """In the rescue system -- the kernel at EL1, its MMU on -- can it write the five registers?
    Each gets the value it holds already (nothing changes, whoever may write it) and is read
    back.  A register the kernel may not write takes the box down here (an abort at EL1 with the
    kernel's own vectors: an oops at best), so this runs only when asked for."""
    result = {}
    for reg, value in rb.FEPHY_INIT.items():
        out = rescue_run(port, "devmem 0x%s w 0x%s; devmem 0x%s w" % (reg, value, reg), 30)
        lines = [l.strip() for l in out.splitlines() if l.strip()]
        result[reg] = lines[-1] if lines else out.strip()[:120]
        say("  devmem %s w %s, read back: %s" % (reg, value, result[reg]))
    ok = all(v.lower().endswith(value) for v, value in zip(result.values(), rb.FEPHY_INIT.values()))
    say("the kernel at EL1 writes the five registers: %s" % (
        "yes, all five read back as written" if ok else "NO -- not every one reads back as written"))
    return ok


def facts_commands(server_ip):
    """What rehearse() asks the console, (name, command).  The last line of a command's output
    must end with a newline: a prompt that follows an unterminated line (`... | tr '\\n' ' '`)
    is not the end of the window, and rescue_run does not find it (2026-12-08 21:10 on the box:
    60 s, then the run gave up -- the port itself was fine).  consolerun-test.py runs these."""
    return (("cmdline", "cat /proc/cmdline"),
            ("emmc", "cat /sys/block/mmcblk0/ro /sys/module/sdhci_hi3798mv320/parameters/kf_emmc_rw"),
            ("ram", "ls /dev/ram* | wc -l; cat /sys/block/ram0/size"),
            ("misc", "head -c 4096 /dev/mmcblk0p16 | tr -d '\\000' | wc -c"),
            ("leds", "cat /sys/class/leds/green/brightness /sys/class/leds/red/brightness"),
            # the PHY as the driver knows it now (ID 0: it was in reset at the probe at boot -- common.sh)
            ("phy", "for f in /sys/bus/mdio_bus/devices/*/phy_id; do echo ${f##*/} $(cat $f); done"),
            ("dev", "tr -s ' ' </proc/net/dev | grep ' eth0'"),        # its counters: errors and drops say noise
            ("ping", "ping -c 3 -W 2 %s | tail -n 2" % server_ip))


def rehearse(port, args, server_ip, evidence):
    """In the rescue system: the facts of the console, then the page against the RAM disks, driven
    from this Mac; 0 when everything passed."""
    facts = {}
    for name, cmd in facts_commands(server_ip):
        facts[name] = rescue_run(port, cmd, 60)
        say("  %-8s %s" % (name + ":", facts[name].replace("\n", "\n           ")[:300]))
    if "loglevel=4 sdhci_hi3798mv320.kf_emmc_rw=1" not in facts["cmdline"] or "64M(kfboot),-(root)" not in facts["cmdline"]:
        raise RuntimeError("the rescue kernel's command line is not the built one: %r" % facts["cmdline"])
    if facts["misc"].strip().split("\n")[-1] != "0":
        raise RuntimeError("misc's first 4 KiB are not all zero: %r" % facts["misc"])
    if not facts["emmc"].startswith("0"):
        raise RuntimeError("the eMMC is read-only in the rescue system: %r" % facts["emmc"])
    # the page, against the RAM disks: a second httpd with other devices
    rescue_run(port, "printf '%%s\\n' %s > /etc/kf-rescue-test.conf" % " ".join(TEST_CONF))
    rescue_run(port, "kill $(cat /run/httpd.pid); sleep 1; "
                     "KF_RESCUE_CONF=/etc/kf-rescue-test.conf httpd -f -p 80 -h /www & echo $! >/run/httpd.pid")
    ip = ""
    for _ in range(30):
        out = rescue_run(port, "ip -4 -o addr show dev eth0", 30)
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+/\d+)", out)
        if m:
            ip = m.group(1).split("/")[0]
            break
        time.sleep(2)
    if not ip:
        raise RuntimeError("the rescue system got no address on eth0: %r" % out)
    status = json.loads(http_get("http://%s/cgi-bin/status" % ip).decode("utf-8"))
    say("rescue system on %s; the page's status: %s" % (ip, json.dumps(status, ensure_ascii=False)[:500]))
    # The page has to be the test httpd's -- the RAM disks -- before the rehearsal writes
    # anything: a second httpd that did not take the port leaves the real page answering, and
    # the rehearsal writes its kfboot and root targets over (kf_rescue_rehearsal.py refuses
    # them as well since 2026-12-08; until then nothing here asked).
    want = dict(re.findall(r"^([A-Z_]+)=(\S+)$", "\n".join(TEST_CONF), re.M))
    targets = status.get("targets", {})
    if any(targets.get(k.lower()) != want[k] for k in ("KFBOOT", "ROOT", "RECOVERY")):
        rescue_run(port, "kill $(cat /run/httpd.pid) 2>/dev/null; sleep 1; "
                         "httpd -f -p 80 -h /www & echo $! >/run/httpd.pid")
        raise RuntimeError("the page on the box names %s, not the RAM disks (%s): the test httpd did not take over "
                           "port 80, so the rehearsal was not run (the real page is up again)"
                           % (targets, " ".join("%s=%s" % (k, want[k]) for k in ("KFBOOT", "ROOT", "RECOVERY"))))
    say("the page names the RAM disks: %s" % targets)
    dl = os.path.join(STAGE, "dl")
    os.makedirs(dl, exist_ok=True)
    shutil.copyfile(TEST_UIMAGE, os.path.join(dl, "uImage"))
    ext = os.path.join(dl, "root.img")
    with gzip.open(os.path.join(REL, "test-root.ext2.gz")) as src, open(ext, "wb") as dst:
        shutil.copyfileobj(src, dst)
    say("the rehearsal, from this Mac against the page on the box ...")
    cmd = [sys.executable, "-I", os.path.join(HERE, "kf_rescue_rehearsal.py"), "--base", "http://%s/" % ip,
           "--uimage", os.path.join(dl, "uImage"), "--ext4", ext, "--serve", "%s:18081" % server_ip,
           "--mount-tests", "--evidence", os.path.join(evidence, "rehearsal.txt")] + args.rehearsal
    with open(os.path.join(evidence, "rehearsal.out"), "w", encoding="utf-8") as fp:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in proc.stdout:
            sys.stdout.write("  " + line[:220] + ("" if line.endswith("\n") else "\n"))
            fp.write(line)
            sys.stdout.flush()
        code = proc.wait()
    say("rehearsal on the box: exit %d (%s)" % (code, os.path.join(evidence, "rehearsal.txt")))
    # the real page again: the partition devices
    rescue_run(port, "kill $(cat /run/httpd.pid); sleep 1; httpd -f -p 80 -h /www & echo $! >/run/httpd.pid")
    time.sleep(1)
    status = json.loads(http_get("http://%s/cgi-bin/status" % ip).decode("utf-8"))
    json.dump(status, open(os.path.join(evidence, "status.json"), "w"), indent=2, ensure_ascii=False)
    env_text = http_get("http://%s/cgi-bin/env" % ip).decode("utf-8", "replace")
    open(os.path.join(evidence, "u-boot-env.txt"), "w", encoding="utf-8").write(env_text)
    if "bootcmd=" not in env_text:            # 2026-12-08 21:22: fw_printenv could not lock (/var/lock)
        raise RuntimeError("the page does not read the U-Boot environment: %r" % env_text[:200])
    try:
        page = http_get("http://%s/" % ip).decode("utf-8")
    except urllib.error.HTTPError as exc:     # the address init prints; 2026-12-08 21:22: 404 there
        raise RuntimeError("the page at http://%s/ answers HTTP %d (the address init prints)"
                           % (ip, exc.code)) from None
    say("the real page: targets %s; recovery partition: %r" % (status["targets"], status["recovery"][:60]))
    say("  the five FEPHY registers: %s (%s)" % (status.get("fephy"), "as fephy_init leaves them" if status.get("fephy_ok")
                                               else "NOT all as fephy_init leaves them"))
    say("  eth0 %s; on the MDIO buses:%s%s" % (
        "exists" if status.get("eth0") else "DOES NOT EXIST", status.get("mdio") or " nothing",
        "" if status.get("mdio") else "  <-- no PHY: the GMAC driver's probe found none"))
    say("  index.html from the box: %d bytes (%s)" % (len(page), "the built one" if "救援系统" in page else "NOT the built one"))
    misc = rescue_run(port, "head -c 4096 /dev/mmcblk0p16 | tr -d '\\000' | wc -c").strip().split("\n")[-1]
    if misc != "0":
        raise RuntimeError("misc's first 4 KiB are not all zero after the rehearsal: %r" % misc)
    say("misc is as it was (zeros): nothing was written to the eMMC")
    # The fixed address for a network where no DHCP server answers (FALLBACK_IP in the config; the
    # user's choice of 2026-12-09: 192.168.99.1/24).  Here the cable leads to a DHCP server, so that
    # way cannot be taken: only that the address goes onto eth0 and the page answers on it.  (The
    # way itself -- init's lines with this BusyBox, with and without a server -- is
    # work/mainline/evidence/rescue/netaddr-test.py.)
    fixed = rescue_run(port, "sed -n 's/^FALLBACK_IP=//p' /etc/kf-rescue.conf").strip().split("\n")[-1]
    added = rescue_run(port, 'ip addr add "%s" dev eth0 2>&1; echo rc=$?' % fixed)
    try:
        on_fixed = rescue_run(port, 'wget -q -O - "http://%s/cgi-bin/status" | head -c 60; echo' % fixed.split("/")[0])
    finally:
        rescue_run(port, 'ip addr del "%s" dev eth0 2>&1; echo' % fixed)
    say("  the fixed address %s (%s): the page on it answers %r" % (
        fixed, "went onto eth0 and is gone again" if added.rstrip().endswith("rc=0") else added[-100:], on_fixed[:60]))
    if not added.rstrip().endswith("rc=0") or '"ok":true' not in on_fixed:
        code = 1
        say("!! the page does not answer on the fixed address")
    if args.fephy_el1:
        fephy_el1_test(port)
    return 0 if code == 0 else 1


def action_test(port, args, server_ip, data, tftp):
    """The image from RAM, the page against the RAM disks; nothing is written to the eMMC.
    Returns (exit code, whether the box runs Debian now)."""
    evidence = os.path.join(EVIDENCE, ("installtest-" if args.what == "installtest" else "test-")
                            + (args.exp + "-" if args.exp else "") + datetime.datetime.now().strftime("%m%d-%H%M%S"))
    os.makedirs(evidence, exist_ok=True)
    say("evidence: %s" % evidence)
    if args.no_fephy:
        net_up(port, args, server_ip)
    else:
        result = fephy_test(port, args, server_ip)
        json.dump(result, open(os.path.join(evidence, "fephy.json"), "w"), indent=2)
        say("back to U-Boot ...")
        reboot_to_uboot(port, b"systemctl reboot\r")
        net_up(port, args, server_ip)
    data, name, addr, entry, mw_first, what = boot_image(args, load_image()[1])
    digest = hashlib.sha256(data).hexdigest()
    if name != "recovery.img":                         # a probe: into the stage directory, and kept
        open(os.path.join(STAGE, name), "wb").write(data)
        shutil.copyfile(os.path.join(STAGE, name), os.path.join(evidence, name))
    say("booting %s: %d bytes, sha256 %s" % (what, len(data), digest[:16]))
    ub_tftp(port, name, addr, data)
    if mw_first:                                    # what bootcmd does before it boots anything
        for reg, value in rb.FEPHY_INIT.items():
            rb.uboot(port, "mw.l %s %s 1" % (reg, value), timeout=20)
        say("the five FEPHY registers written by U-Boot, as bootcmd does")
    elif not args.keep_fephy:                       # as the key path finds them (ping set them)
        for reg, value in FEPHY_RESET.items():
            rb.uboot(port, "mw.l %s %s 1" % (reg, value), timeout=20)
        say("the five FEPHY registers put back to their power-on values")
    _, found = rb.uboot(port, rb.mmc_read(*rb.ATF), timeout=90, marks={"ok": rb.RE_BLOCKS})
    regs = read_regs(port, list(rb.FEPHY_INIT))          # what the shim (or nothing) starts from
    say("atf: %s blocks read; the five FEPHY registers: %s; bootm %#x" % (
        found["ok"].group(1), " ".join("%s=%s" % kv for kv in regs.items()), entry))
    t0 = time.monotonic()
    port.text = ""
    port.send(b"bootm 0x%x\r" % entry)
    system, trace, seconds = wait_system(port, args)
    say("%s is up after %.1f s; the shim printed %r%s" % (
        system, seconds, trace, "" if not trace else " (" + "; ".join(
            "%s = %s" % (c, pk.TRACE[c]) for c in trace) + ")"))
    json.dump({"what": what, "sha256": digest, "fephy_registers_before": regs, "trace": trace,
               "system": system, "seconds": round(seconds, 1)},
              open(os.path.join(evidence, "probe.json"), "w"), indent=2)
    open(os.path.join(evidence, "console-after-bootm.txt"), "w", encoding="utf-8").write(
        "\n".join(rb.clean(l) for l in port.text.split("\n") if l.strip()) + "\n")
    if system == "debian":
        time.sleep(1)
        rb.login_at_prompt(port, args.login)
        cmd = "ip -4 -br addr show eth0; ping -c 3 -W 2 %s | tail -n 3" % server_ip
        text, _ = rb.run_line(port, cmd, rb.KF_PROMPT, 60)
        out = "\n".join(rb.output_of(text, cmd, rb.KF_TAG))
        say("Debian there: network %s" % ("works" if " 0% packet loss" in out or ", 3 received" in out
                                           else "DOES NOT WORK (no address, or no answer to the ping)"))
        for line in out.splitlines()[:5]:
            say("  | " + line[:150])
        info = json.load(open(os.path.join(evidence, "probe.json")))
        info["network"] = out
        json.dump(info, open(os.path.join(evidence, "probe.json"), "w"), indent=2)
        return 0
    time.sleep(3)
    for line in port.text.split("\n"):                 # what init said before the banner (and
        line = rb.clean(line)                          # what ash itself complained about, /init:)
        if line.startswith(("misc:", "fephy:", "eth0:", "udhcpc:", "/init: ")):
            say("  | " + line[:200])
    banner = port.text[port.text.find("HG680-KF rescue system"):]
    for line in banner.split("\n")[:9]:
        say("  | " + rb.clean(line)[:150])
    if args.what == "installtest":
        return install_rehearse(port, args, server_ip, evidence)
    return rehearse(port, args, server_ip, evidence)


# ---- the install job of the page, against a loop disk in RAM (the image booted from RAM)
STAGE_HTTP = os.path.join(rb.PROJ, "work", "mainline", "stage", "http")     # what `install.py stage` assembles
INSTALL_DL_PORT = 18083                 # this Mac serves the release files and the stock environment on it
# What has to be as it was when the rehearsal is over -- the eMMC's kfboot, environment and misc,
# read before and after (the job of the page is given a loop disk only).  Two console lines: one
# line of the console takes at most 148 characters (emmc_fingerprint()).
INSTALL_EMMC = ("cat /sys/block/mmcblk0/ro; head -c 67108864 /dev/mmcblk0p18 | sha256sum",
                "head -c 65536 /dev/mmcblk0p2 | sha256sum; head -c 4096 /dev/mmcblk0p16 | tr -d '\\000' | wc -c")
# the rehearsal's "eMMC": five sparse files in RAM, a loop device on each (this BusyBox's losetup has no
# offsets), the partitions symlinked as /dev/loopNpN -- (name, sectors of 512 bytes)
LOOP_FILES = (("disk", 15147008), ("p2", 1024), ("p13", 40960), ("p18", 131072), ("p19", 14581760))
# what the install changes on purpose in the root (tools/mainline/kf-install.sh, step 5), what it removes
# and what it adds; this BusyBox has no `sha256sum -c`, so the tree is hashed and compared with awk
INSTALL_CHANGED = re.compile(r"^\./(etc/fstab|etc/fw_env.config|etc/machine-id|etc/ssh/ssh_host_[a-z0-9_]+(\.pub)?)$")
INSTALL_NEW = re.compile(r"^\./(boot/uImage|boot/SHA256SUMS-install|usr/local/sbin/kf-kernel-update)$")
# the tree is hashed from the console: no time limit there, as cgi-bin/run has one.  In a subshell: a `cd`
# on the console leaves the shell's working directory inside the mount, and it cannot be unmounted (EBUSY) --
# which the next install refuses on, as it should (2026-12-09 17:02)
# (and this BusyBox's find has no -type: 2026-12-09 17:25 `find: unrecognized: -type`, an empty list, one line
# hashed -- so the regular files are picked out in the shell; 137 characters, the console takes 148)
TREE_LIST = "(cd /mnt/kf-inst-root && find . | while read f; do [ -f \"$f\" -a ! -h \"$f\" ] && echo \"$f\"; " \
            "done | sort >/run/kf-inst/files) && echo listed"
TREE_HASH = "(cd /mnt/kf-inst-root && xargs sha256sum </run/kf-inst/files >/run/kf-inst/tree.sha 2>&1); echo hashed"
TREE_MOUNT = "mount -o ro %sp19 /mnt/kf-inst-root"            # %s: the loop disk; the mount point is made before
TREE_UMOUNT = "umount /mnt/kf-inst-root; rmdir /mnt/kf-inst-root 2>/dev/null; grep -c kf-inst-root /proc/mounts"
TREE_AWK = ("rm -f /run/kf-inst/differ.out; awk 'NR == FNR { want[substr($0, 67)] = substr($0, 1, 64); next } "
            "{ name = substr($0, 67); seen[name] = 1; "
            "if (!(name in want)) { extra++; print \"extra \" name > \"/run/kf-inst/differ.out\" } "
            "else if (want[name] != substr($0, 1, 64)) { bad++; print \"differ \" name > \"/run/kf-inst/differ.out\" } } "
            "END { missing = 0; for (n in want) if (!(n in seen)) missing++; "
            "printf \"manifest %d tree %d differ %d missing %d extra %d\\n\", length(want), FNR, bad, missing, extra }' "
            "/run/kf-inst/rootfs.sha256 /run/kf-inst/tree.sha; cat /run/kf-inst/differ.out 2>/dev/null")


def emmc_fingerprint(port):
    """The eMMC's ro flag, sha256 of kfboot's first 64 MiB and of the environment's 64 KiB, and how
    many bytes of misc's first 4 KiB are not zero -- as text, to compare with a later reading."""
    return "\n".join(rescue_run(port, cmd, 240) for cmd in INSTALL_EMMC)


def env_of(path, offset=0):
    """The saved U-Boot environment of a file as a dict (CRC32 little-endian, 64 KiB); None when it is not one."""
    with open(path, "rb") as fp:
        fp.seek(offset)
        raw = fp.read(0x10000)
    if len(raw) != 0x10000 or binascii.crc32(raw[4:]) & 0xFFFFFFFF != struct.unpack("<I", raw[:4])[0]:
        return None
    env = {}
    for item in raw[4:].split(b"\0"):
        if not item:
            break
        name, _, value = item.decode().partition("=")
        env[name] = value
    return env


def install_commands():
    """(fephy_init, kfboot_cmd) as the staged kf-install.sh stores them."""
    text = open(os.path.join(STAGE_HTTP, "kf-install.sh"), encoding="utf-8").read()
    fephy = re.search(r"^fephy_init='([^']+)'$", text, re.M).group(1)
    boot = re.search(r'^kfboot_cmd="([^"]+)"$', text, re.M).group(1).replace("$boot_lba", "0x6a000")
    return fephy, boot


def install_rehearse(port, args, server_ip, evidence):
    """In the rescue system, booted from RAM: the install job of the page against a loop disk in RAM
    -- a fresh Debian onto files under /run/kf-inst, with the eMMC read before and after (kfboot,
    the environment, misc) and never written.  Driven from this Mac through the page: first from a
    URL that this Mac serves, then with the five files uploaded through the page and this Mac's
    server stopped.  After each: what the disk holds, read through the page, read-only.  Returns 0
    when every check passed.  (2026-12-09: the squashfs is really mounted here -- compressed with
    zstd, by this kernel -- where the build container's rehearsal has a directory stand in for it.)"""
    sys.path.insert(0, HERE)
    # since 2026-12-10 the install rehearsal is a development script of the research folder, not of the repository
    sys.path.append(os.path.join(os.path.dirname(os.path.dirname(HERE)), "\u7814\u7a76\u8d44\u6599", "tools", "mainline"))
    from kf_rescue_rehearsal import Rehearsal, SLICE                 # noqa: E402
    from kf_rescue_install_rehearsal import FIVE                     # noqa: E402
    import install as installer                                      # noqa: E402
    r = Rehearsal("")
    if subprocess.run(["pgrep", "-f", "tools/linux_dump.py"], capture_output=True).returncode == 0:
        raise RuntimeError("tools/linux_dump.py runs: it works in work/emmc-backup, whose stock environment "
                           "this rehearsal reads -- later")
    try:
        installer.stage()
        installer.check()
    except installer.Stop as exc:
        raise RuntimeError("install.py check: %s" % exc)
    facts = {}
    for name, cmd in facts_commands(server_ip):
        facts[name] = rescue_run(port, cmd, 60)
        say("  %-8s %s" % (name + ":", facts[name].replace("\n", "\n           ")[:300]))
    if "loglevel=4 sdhci_hi3798mv320.kf_emmc_rw=1" not in facts["cmdline"] or "64M(kfboot),-(root)" not in facts["cmdline"]:
        raise RuntimeError("the rescue kernel's command line is not the built one: %r" % facts["cmdline"])
    if not facts["emmc"].startswith("0"):
        raise RuntimeError("the eMMC is read-only in the rescue system: %r" % facts["emmc"])
    say("the eMMC as it is before (ro, kfboot, the environment, misc) ...")
    before = emmc_fingerprint(port)

    # ---- the rehearsal's disk: five sparse files in RAM, a loop device on each
    rescue_run(port, "mkdir -p /run/kf-inst")
    for name, sectors in LOOP_FILES:
        rescue_run(port, "dd if=/dev/zero of=/run/kf-inst/%s.img bs=512 seek=%d count=1" % (name, sectors - 1))
    out = rescue_run(port, "D=$(losetup -f); losetup $D /run/kf-inst/disk.img && echo disk=$D")
    m = re.search(r"^disk=(/dev/loop\d+)$", out, re.M)
    if not m:
        raise RuntimeError("no loop device for the rehearsal's disk: %r" % out)
    disk = m.group(1)
    for name in ("p2", "p13", "p18", "p19"):
        rescue_run(port, "L=$(losetup -f); losetup $L /run/kf-inst/%s.img && ln -s $L %s%s" % (name, disk, name))
    sizes = rescue_run(port, "for n in '' p2 p13 p18 p19; do blockdev --getsize64 %s$n; done" % disk).split()
    r.check("the rehearsal's disk %s and its partitions have the eMMC's sizes" % disk,
            sizes == [str(sectors * 512) for _, sectors in LOOP_FILES], " ".join(sizes))
    server = None
    ip = ""
    try:
        # ---- the page with a test configuration: its disk is the loop device, its flash targets RAM disks
        conf = [("DISK=" + disk) if line.startswith("DISK=") else line for line in TEST_CONF]
        rescue_run(port, ": >/etc/kf-rescue-test.conf")
        rescue_run(port, "printf '%%s\\n' %s >>/etc/kf-rescue-test.conf" % " ".join(conf[:4]))
        rescue_run(port, "printf '%%s\\n' %s >>/etc/kf-rescue-test.conf" % " ".join(conf[4:]))
        rescue_run(port, "kill $(cat /run/httpd.pid); sleep 1; "
                         "KF_RESCUE_CONF=/etc/kf-rescue-test.conf httpd -f -p 80 -h /www & echo $! >/run/httpd.pid")
        for _ in range(30):
            out = rescue_run(port, "ip -4 -o addr show dev eth0", 30)
            m = re.search(r"inet (\d+\.\d+\.\d+\.\d+/\d+)", out)
            if m:
                ip = m.group(1).split("/")[0]
                break
            time.sleep(2)
        if not ip:
            raise RuntimeError("the rescue system got no address on eth0: %r" % out)
        r.base = "http://%s" % ip
        status = json.loads(http_get("http://%s/cgi-bin/status" % ip).decode("utf-8"))
        targets = status.get("targets", {})
        want_targets = dict(re.findall(r"^([A-Z_]+)=(\S+)$", "\n".join(TEST_CONF), re.M))
        if any(targets.get(k.lower()) != want_targets[k] for k in ("KFBOOT", "ROOT", "RECOVERY")):
            raise RuntimeError("the page on the box names %s, not the RAM disks: the test httpd did not take over "
                               "port 80, so the rehearsal was not run" % targets)
        disk_there = r.run("grep '^DISK=' /etc/kf-rescue-test.conf")
        r.check("the page names the loop device as its disk, and RAM disks as its flash targets",
                disk_there == "DISK=%s\n[exit 0]" % disk, disk_there + str(targets))
        r.check("the page says this system can install (squashfs and overlayfs in this kernel)",
                (status.get("install") or {}).get("can") is True, str(status.get("install"))[:200])
        # ---- this Mac: the release files and the stock environment
        dl = os.path.join(STAGE, "install-dl")
        os.makedirs(dl, exist_ok=True)
        for name in FIVE:
            shutil.copyfile(os.path.join(STAGE_HTTP, name), os.path.join(dl, name))
        shutil.copyfile(os.path.join(rb.PROJ, "work", "emmc-backup", "p_bootargs.bin"), os.path.join(dl, "p_bootargs.bin"))
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=dl)
        server = http.server.ThreadingHTTPServer((server_ip, INSTALL_DL_PORT), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = "http://%s:%d" % (server_ip, INSTALL_DL_PORT)

        def stock_env_again():
            out = rescue_run(port, "wget -q -O /run/kf-inst/env.bin %s/p_bootargs.bin && echo got" % base)
            out += rescue_run(port, "dd if=/run/kf-inst/env.bin of=%sp2 bs=64k count=1 && echo env-ok" % disk)
            if "env-ok" not in out:
                raise RuntimeError("the stock environment did not go onto the rehearsal's partition: %r" % out)

        uimage = open(os.path.join(STAGE_HTTP, "uImage-final"), "rb").read()
        uhash = hashlib.sha256(uimage).hexdigest()
        fephy, boot = install_commands()
        stock = env_of(os.path.join(rb.PROJ, "work", "emmc-backup", "p_bootargs.bin"))
        manifest = sum(1 for line in open(os.path.join(STAGE_HTTP, "rootfs.sha256"), "rb") if line.strip())

        def rehearsal_unmounted():
            """The rehearsal's mount is gone (and its mount point with it): the count of its mounts, 0."""
            return r.run("grep -c kf-inst-root /proc/mounts; ls -d /mnt/kf-inst-root 2>/dev/null | wc -l") == \
                "0\n0\n[exit 0]"

        def look_installed(tag):
            """Through the page, read-only: what the rehearsal's disk holds after an install."""
            got = r.run("head -c %d %sp18 | sha256sum" % (len(uimage), disk)).split()[0]
            r.check("%s: kfboot of the rehearsal's disk holds uImage-final" % tag, got == uhash, got)
            r.run("printf '%%s 0x000000 0x10000\\n' %sp2 >/run/kf-inst/fwenv.config" % disk)
            lines = [l for l in r.run("fw_printenv --config /run/kf-inst/fwenv.config bootcmd kfboot_cmd fephy_init "
                                      "stock_bootcmd").split("\n") if l and not l.startswith("[exit")]
            want = ["bootcmd=%s;%s" % (fephy, boot), "kfboot_cmd=" + boot, "fephy_init=" + fephy,
                    "stock_bootcmd=" + stock["bootcmd"]]
            r.check("%s: the environment on the disk is what the install writes (the stock bootcmd kept)" % tag,
                    lines == want, " | ".join(lines)[:500])
            # the image has /mnt/root only; this mount point is the rehearsal's, made and removed here (from the
            # console: no time limit there; 2026-12-09: without it mount said "No such file or directory")
            out = rescue_run(port, "mkdir -p /mnt/kf-inst-root; " + TREE_MOUNT % disk + " 2>&1; echo rc=$?")
            r.check("%s: the new root mounts, ext4" % tag, out.rstrip().endswith("rc=0"), out[-200:])
            if not out.rstrip().endswith("rc=0"):
                return
            try:
                fstab = r.run("grep -c '^%sp19  /  ext4  defaults,noatime  0 1$' /mnt/kf-inst-root/etc/fstab" % disk)
                r.check("%s: fstab names the root partition" % tag, fstab.startswith("1\n"), fstab[:200])
                listed = rescue_run(port, TREE_LIST, 300)
                r.check("%s: the regular files of the installed root are listed" % tag, listed.strip() == "listed",
                        listed[-200:])
                t0 = time.monotonic()
                hashed = rescue_run(port, TREE_HASH, 1200)
                r.check("%s: they are hashed" % tag, hashed.strip() == "hashed", hashed[-200:])
                out = r.run(TREE_AWK)
            finally:
                left = rescue_run(port, TREE_UMOUNT, 120).split("\n")[0]
            r.check("%s: the rehearsal's mount is gone again" % tag, left.strip() == "0" and rehearsal_unmounted(),
                    "mounts left: %r" % left)
            lines = out.split("\n")
            m = re.search(r"manifest (\d+) tree (\d+) differ (\d+) missing (\d+) extra (\d+)", lines[0] if lines else "")
            if not m:
                r.check("%s: the installed tree against the manifest" % tag, False, out[:300])
                return
            n_manifest, n_tree, n_differ, missing, n_extra = map(int, m.groups())
            names = [l.split(" ", 1) for l in lines[1:] if " " in l]
            differ = [l for kind, l in names if kind == "differ"]
            extra = [l for kind, l in names if kind == "extra"]
            r.check("%s: every file of the installed root reads as the manifest but for those the installer changes "
                    "(manifest %d: %d differ, %d gone, %d new; %.0f s)" % (
                        tag, n_manifest, n_differ, missing, n_extra, time.monotonic() - t0),
                    n_manifest == manifest and missing == 1 and n_tree + missing - n_extra == n_manifest
                    and all(INSTALL_CHANGED.match(l) for l in differ) and all(INSTALL_NEW.match(l) for l in extra)
                    and "./etc/fstab" in differ and "./etc/fw_env.config" in differ
                    and any(l.startswith("./etc/ssh/ssh_host_") for l in differ), " | ".join(lines[1:])[:400])

        def nothing_left():
            return r.run("grep -c kf-ram /proc/mounts; grep -c kf-inst-root /proc/mounts; "
                         "ls /run/kf-rescue/install | wc -l") == "0\n0\n0\n[exit 0]"

        sums = open(os.path.join(STAGE_HTTP, "SHA256SUMS-install"), "rb").read()
        stock_env_again()
        # the manifest, to compare the installed tree with (this BusyBox has no `sha256sum -c`: awk, TREE_AWK)
        manifest_sha = hashlib.sha256(open(os.path.join(STAGE_HTTP, "rootfs.sha256"), "rb").read()).hexdigest()
        got = rescue_run(port, "wget -q -O /run/kf-inst/rootfs.sha256 %s/rootfs.sha256 && sha256sum "
                               "/run/kf-inst/rootfs.sha256" % base).split()[0]
        r.check("the manifest is on the box for the tree comparison, with the sha256 of this Mac's",
                got == manifest_sha, got)

        # ---- 1. refused before anything is mounted: another SHA256SUMS-install than the one named
        code, log = r.job("cgi-bin/install?source=%s&sha256=%s" % (
            urllib.parse.quote("url:" + base), "f" * 64), timeout=300)
        r.check("url: another SHA256SUMS-install than the one named: the job stops, nothing written",
                code not in (0, "0", None) and "SHA256SUMS-install hashes to" in log and "nothing was written" in log,
                log[-300:])
        # ---- 2. from a URL
        say("the install from %s ..." % base)
        t0 = time.monotonic()
        code, log = r.job("cgi-bin/install?source=%s&sha256=%s" % (
            urllib.parse.quote("url:" + base), hashlib.sha256(sums).hexdigest()), timeout=1800)
        open(os.path.join(evidence, "install-url.log"), "w", encoding="utf-8").write(log or "")
        url_ok = code in (0, "0") and "kf-install: done" in log \
            and "done: Debian is installed on the rehearsal disk %s." % disk in log
        r.check("url: the install finished in %.0f s" % (time.monotonic() - t0), url_ok, log[-400:])
        r.check("url: the job said it is a rehearsal, mounted the squashfs, and hashed the squashfs and the copy "
                "against the manifest", "a rehearsal disk; the eMMC is not touched" in log
                and "squashfs: every file reads back as its manifest" in log
                and "every file of the copy reads back from the eMMC as the manifest" in log
                and log.count("round 1: 0 of") == 2 and "copying them again" not in log, log[-700:])
        r.check("url: no mount of the job is left and the files are gone from RAM", nothing_left(),
                r.run("cat /proc/mounts")[-300:])
        for line in (log or "").splitlines():
            if line.startswith(("!!", "kf-install:")) or " s" == line[-2:]:
                say("  | " + line[:160])
        if url_ok:
            look_installed("url")
        after = emmc_fingerprint(port)
        r.check("the real eMMC is as it was (kfboot, the environment, misc)", after == before,
                "before %r after %r" % (before[-120:], after[-120:]))

        # ---- 3. the five files through the page, then the install with this Mac's server stopped
        stock_env_again()
        for name in FIVE:
            blob = open(os.path.join(STAGE_HTTP, name), "rb").read()
            offset, bad = 0, 0
            while offset < len(blob):
                part = blob[offset:offset + SLICE]
                a = r.j("cgi-bin/upload?target=install&name=%s&offset=%d" % (name, offset), part, timeout=300)
                if not (a.get("ok") and a.get("sha256") == hashlib.sha256(part).hexdigest()):
                    bad += 1
                    break
                offset += len(part)
            r.check("stage: %s uploaded through the page (%d bytes), every slice with the sha256 of what was sent"
                    % (name, len(blob)), bad == 0)
        status = json.loads(http_get("http://%s/cgi-bin/status" % ip).decode("utf-8"))
        r.check("the page lists the five files with their sizes",
                (status.get("install") or {}).get("staged") == {n: os.path.getsize(os.path.join(STAGE_HTTP, n)) for n in FIVE},
                str(status.get("install"))[:300])
        server.shutdown()
        server.server_close()
        server = None
        say("the install from the staged files, with this Mac's HTTP server stopped ...")
        t0 = time.monotonic()
        code, log = r.job("cgi-bin/install?source=stage", timeout=1800)
        open(os.path.join(evidence, "install-stage.log"), "w", encoding="utf-8").write(log or "")
        stage_ok = code in (0, "0") and "kf-install: done" in log \
            and "done: Debian is installed on the rehearsal disk %s." % disk in log
        r.check("stage: the install finished in %.0f s" % (time.monotonic() - t0), stage_ok, log[-400:])
        r.check("stage: nothing had to be copied again, no mount is left",
                "copying them again" not in log and nothing_left())
        if stage_ok:                        # (the disk is looked at only after an install that ran)
            look_installed("stage")

        # ---- 4. this Mac's own way in: `install.py web --write` on the rehearsal's disk (a third install) --
        # what is run when there is no console at all; it does not reboot the box on a --test-disk
        say("install.py web --write, on the rehearsal's disk ...")
        web_args = SimpleNamespace(server_ip=server_ip, http_port=8000, rescue_ip=ip, write=True, timeout=1800,
                                   test_disk=disk, log=os.path.join(evidence, "web.log"))
        try:
            rc = installer.cmd_web(web_args)
        except installer.Stop as exc:
            say("!! install.py web: %s" % exc)
            rc = 1
        r.check("install.py web --write installed onto the rehearsal's disk, read back by itself (exit %s)" % rc, rc == 0)
        r.check("after install.py web: no mount of a job is left, the files are gone from RAM", nothing_left())
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        # the stand-ins go: loop devices, the files in RAM, the symlinks; the real page again
        try:
            rescue_run(port, TREE_UMOUNT, 120)
            rescue_run(port, "for n in p2 p13 p18 p19; do losetup -d $(readlink -f %s$n) 2>/dev/null; rm -f %s$n; done; "
                             "echo p-off" % (disk, disk))
            rescue_run(port, "losetup -d %s; rm -rf /run/kf-inst; echo cleaned" % disk)
            rescue_run(port, "kill $(cat /run/httpd.pid); sleep 1; httpd -f -p 80 -h /www & echo $! >/run/httpd.pid")
            time.sleep(1)
            after = emmc_fingerprint(port)
            r.check("after the rehearsal: the real eMMC is as it was (kfboot, the environment, misc)", after == before,
                    "before %r after %r" % (before[-120:], after[-120:]))
            status = json.loads(http_get("http://%s/cgi-bin/status" % ip).decode("utf-8"))
            json.dump(status, open(os.path.join(evidence, "status.json"), "w"), indent=2, ensure_ascii=False)
            r.check("the real page answers again (the partitions of the eMMC), no mount of the rehearsal left",
                    status.get("targets") == {"kfboot": "/dev/mmcblk0p18", "root": "/dev/mmcblk0p19",
                                              "recovery": "/dev/mmcblk0p4"}
                    and "kf-ram" not in r.run("cat /proc/mounts"), str(status.get("targets")))
        except Exception as exc:                                      # noqa: BLE001
            r.check("the stand-ins were removed and the real page started again: %r" % (exc,), False)
    with open(os.path.join(evidence, "install-rehearsal.txt"), "w", encoding="utf-8") as fp:
        fp.write("\n".join(r.lines) + "\n")
    say("install rehearsal on the box: %s (%s)" % ("every check passed" if not r.bad else "%d check(s) failed" % r.bad,
                                                  os.path.join(evidence, "install-rehearsal.txt")))
    return 0 if r.bad == 0 else 1




# ---- what writes

def action_flash(port, args, server_ip, data, what, name):
    """apply (the rescue image) or revert (the stock recovery).  Only the image's own blocks are
    written (blocks): what lies beyond them in the partition stays as it is."""
    # (The network was never set up on this path: the first dry run, 2026-12-08 22:14, had U-Boot
    # ask the env's default server 192.168.1.1 and time out.  action_test always did this first.)
    net_up(port, args, server_ip)
    ub_read(port, CUR)
    now_crc = ub_crc(port, CUR, PART)
    new_crc = crc(data)
    stock_crc = crc(load_stock())
    blocks = len(data) // 512
    length = blocks * 512
    head_crc = ub_crc(port, CUR, length)        # the image's room in the partition as it is now
    say("recovery partition on the eMMC: crc32 %08x over all %d blocks, %08x over the first %d "
        "(stock %08x, this image %08x)" % (now_crc, COUNT, head_crc, blocks, stock_crc, new_crc))
    if what == "apply":
        if head_crc == new_crc:
            say("the partition already holds this image: nothing to write")
            return False
        known = STOCK if now_crc == stock_crc else None
        for path, image in rescue_images():
            if ub_crc(port, CUR, len(image) - len(image) % 512) == crc(image):
                known = path
                break
        if known is None:
            raise Abort("the partition holds neither the stock recovery nor a rescue image of this tool at its "
                        "start (crc32 %08x): not writing over something unknown (revert puts the stock recovery "
                        "back)" % now_crc)
        say("it holds %s" % known)
    ub_tftp(port, name, NEW, data)
    if args.dry_run:
        say("dry run: the gates before the write passed; nothing is written, the partition stays as it is")
        got = ub_tftpput(port, "partition-as-read.bin", CUR, PART)
        say("  what U-Boot read from block %#x, uploaded here: %d bytes, sha256 %s -- %s" % (
            LBA, len(got), hashlib.sha256(got).hexdigest()[:16],
            "byte for byte the stock recovery" if got == load_stock() else "NOT the stock recovery"))
        return False
    say("writing %d blocks at LBA %#x" % (blocks, LBA))
    write_error = None
    try:
        ub_write(port, NEW, blocks)
    except Abort as exc:                   # not confirmed: read back before saying anything
        write_error = exc
    ub_read(port, BACK, blocks)
    back_crc = ub_crc(port, BACK, length)
    back = ub_tftpput(port, "readback.bin", BACK, length)
    back_sha = hashlib.sha256(back).hexdigest()
    want_sha = hashlib.sha256(data[:length]).hexdigest()
    if back_crc == crc(data[:length]) and back_sha == want_sha:
        say("read back from the eMMC: crc32 %08x, sha256 %s -- identical" % (back_crc, back_sha[:16]))
    else:
        say("!! read back gives crc32 %08x / sha256 %s, not the image's: writing what was there before back" % (
            back_crc, back_sha[:16]))
        ub_write(port, CUR, blocks)
        ub_read(port, BACK, blocks)
        if ub_crc(port, BACK, length) != head_crc:
            raise Abort("the partition is neither the new nor the old image now: run kf_rescue.py revert")
        raise Abort("the write did not stick; the previous content was written back (crc32 %08x)" % head_crc)
    if write_error is not None:
        raise Abort("the partition holds the new image, but mmc write did not confirm it (%s)" % write_error)
    return True


def action_enter(args):
    """In Debian, over ssh: the bootloader message.  The next boot comes up in the recovery
    partition; the rescue system clears the message when it starts, so it is one boot."""
    data, found = load_image()
    state = box_state(len(data))
    if "hg680kf" not in state["kernel"]:
        raise Abort("the box does not run the Debian system (kernel %s)" % state["kernel"])
    kind, what = recovery_holds(state, data, found)
    if kind != "rescue":
        raise Abort("the recovery partition does not hold this rescue image, it holds %s: apply it first" % what)
    if state["misc_nonzero"]:
        raise Abort("misc's first 4 KiB are not zero (%d bytes): a bootloader message is already there; "
                    "the next boot goes to recovery anyway" % state["misc_nonzero"])
    ssh_box("printf boot-recovery | dd of=/dev/mmcblk0p16 bs=512 count=1 conv=fsync 2>/dev/null; sync; "
            "blockdev --flushbufs /dev/mmcblk0p16")
    got = ssh_box("head -c 13 /dev/mmcblk0p16").strip()
    if got != "boot-recovery":
        raise Abort("misc does not read back 'boot-recovery': %r" % got)
    say("misc: 'boot-recovery' written and read back; the rest of the partition as it was")
    if args.no_reboot:
        say("not rebooting (--no-reboot): the next boot comes up in the recovery partition")
        return 0
    say("rebooting: the box comes up in the rescue system (its page: http://%s/), which clears the message "
        "there;  python3 tools/mainline/kf_rescue.py leave  restarts it into Debian" % args.rescue_ip)
    subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", BOX, "systemctl reboot"],
                   capture_output=True, text=True, timeout=30)
    return 0


def action_leave(args):
    """The rescue system on the box (its page) restarts the box: bootcmd boots Debian."""
    url = "http://%s/" % args.rescue_ip
    status = json.loads(http_get(url + "cgi-bin/status", timeout=10).decode("utf-8"))
    if not status.get("version", "").startswith("KF-RESCUE"):
        raise Abort("%s is not the rescue system's page" % url)
    say("rescue system there: %s" % status["version"])
    http_get(url + "cgi-bin/reboot")
    say("reboot asked for; waiting for Debian over ssh ...")
    t0 = time.monotonic()
    while time.monotonic() - t0 < 240:
        try:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", BOX,
                                "uptime -p; head -c 4096 /dev/mmcblk0p16 | tr -d '\\000' | wc -c"],
                               capture_output=True, text=True, timeout=8)
            if r.returncode == 0:
                lines = r.stdout.split("\n")
                say("Debian is back: %s; misc's first 4 KiB: %s non-zero bytes" % (lines[0], lines[1].strip()))
                time.sleep(20)            # sshd and the rest of Debian's boot, as main() does
                key_reader_again()        # the reader lives in RAM: the reboot ended it (done by hand 2026-12-08 22:56)
                return 0
        except subprocess.SubprocessError:
            pass
        time.sleep(4)
    raise Abort("Debian did not answer within 240 s (power-cycle the box: bootcmd boots Debian)")


def page_restart(args):
    """A failure left the console unusable and the box in the rescue system: its page is asked to
    restart the box into Debian (what `leave` does; it waits for Debian and restarts the key
    reader).  Says what became of it; raises nothing."""
    try:
        action_leave(args)
    except Exception as exc:                                      # noqa: BLE001
        say("the page could not restart the box either (%r): type `reboot -f` on the console, or power-cycle "
            "the box" % (exc,))


def key_reader_again():
    """The reader of the board key lives in RAM on the box (/run): a reboot ends it."""
    reader = os.path.join(HERE, "kf-rescuekey.sh")
    if not os.path.exists(reader):
        return
    try:
        r = subprocess.run(["sh", reader, "start"], capture_output=True, text=True, timeout=40)
        lines = (r.stdout + r.stderr).strip().splitlines()
        say("key reader on the box: %s" % (lines[-1][:120] if lines else "no answer"))
    except (OSError, subprocess.SubprocessError) as exc:
        say("key reader on the box: could not be started again (%s)" % exc)


def main():
    global REL, IMG, INFO, STAGE, BOX
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("check", "test", "installtest", "apply", "revert", "enter", "leave"))
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--box-ip", help="the box's address while U-Boot downloads (test, installtest, apply, revert)")
    ap.add_argument("--server-ip", help="this Mac (default: ipconfig getifaddr en1)")
    ap.add_argument("--tftp-port", type=int, default=6969)
    ap.add_argument("--at-prompt", action="store_true", help="the box already sits at fastboot#")
    ap.add_argument("--stay", action="store_true", help="test: leave the box in the rescue system")
    ap.add_argument("--no-fephy", action="store_true", help="test: without Debian's network without the FEPHY writes")
    ap.add_argument("--boot", default="release", choices=("release", "trace", "guard", "plain", "kd"),
                    help="test: what to boot (see the docstring)")
    ap.add_argument("--kernel", default="rescue", choices=("rescue", "final"), help="test: whose kernel")
    ap.add_argument("--silent", type=int, default=25,
                    help="test: seconds without a kernel line after the hand-off that count as a hang")
    ap.add_argument("--fephy-el1", action="store_true",
                    help="test: in the rescue system, after the rehearsal, write the five FEPHY registers "
                         "with devmem (each its own value) and read them back")
    ap.add_argument("--keep-fephy", action="store_true",
                    help="test: leave the FEPHY registers as the ping left them (the shim then writes "
                         "what is there already)")
    ap.add_argument("--no-reboot", action="store_true", help="enter: write the bootloader message, do not reboot")
    ap.add_argument("--dry-run", action="store_true",
                    help="apply / revert: every gate up to the write, and what U-Boot read of the partition uploaded "
                         "here; nothing is written")
    ap.add_argument("--rescue-ip", help="where the rescue system's page is (enter, leave)")
    ap.add_argument("--box", help="the box's Debian system over ssh, root@<the box's address>: the first gate of "
                    "apply, what a test brings back, enter, leave")
    ap.add_argument("--rehearsal", action="append", default=[], help="test: more options of kf_rescue_rehearsal.py")
    ap.add_argument("--wait", type=int, default=0, help="seconds to wait for another run to release the console")
    ap.add_argument("--login", default=os.path.join(rb.PROJ, "work", "mainline", "out", "rootfs", "ROOT_PASSWORD.txt"))
    ap.add_argument("--exp", help="check / test: the image of an experiment, built with KF_EXP=<name> (work/mainline/out/"
                                  "kf-rescue-<name>, its own stage directory).  An experiment's image is never written")
    ap.add_argument("--log", help="the console log (default: work/uart/kf-rescue[-<exp>]-<date>.log)")
    args = ap.parse_args()
    need = []
    if not (args.box and "@" in args.box and not args.box.startswith("@") and " " not in args.box):
        need.append("--box root@A.B.C.D  (the box's Debian system over ssh)")
    if args.what in ("test", "installtest", "apply", "revert") and not rb.ipv4(args.box_ip):
        need.append("--box-ip A.B.C.D  (the box's address while U-Boot downloads)")
    if args.what in ("enter", "leave") and not rb.ipv4(args.rescue_ip):
        need.append("--rescue-ip A.B.C.D  (where the rescue system's page is)")
    if need:
        raise SystemExit("no address, or not a proper one, was given for:\n   " + "\n   ".join(need))
    BOX = args.box                # ssh_box() and the two direct ssh calls read it when they run
    if args.exp:
        # 2026-12-08: an experiment on the rescue kernel (the GMAC driver fix) is built in
        # directories of its own -- KF_EXP in tools/mainline/kf_rescue_build.sh -- and tested from
        # RAM like the image itself; the image of the partition and its history are not touched.
        if not re.fullmatch(r"[a-z0-9]+", args.exp):
            raise SystemExit("--exp takes letters and digits only")
        if args.what not in ("check", "test"):
            raise SystemExit("--exp is for check and test: an experiment's image does not go near the eMMC")
        REL = os.path.join(os.path.dirname(REL), "kf-rescue-" + args.exp)
        IMG = os.path.join(REL, "recovery.img")
        INFO = os.path.join(REL, "recovery.json")
        STAGE = os.path.join(os.path.dirname(STAGE), "kf-rescue-" + args.exp)
    if not args.log:
        args.log = os.path.join(rb.PROJ, "work", "uart", "kf-rescue%s-%s.log" % (
            "-" + args.exp if args.exp else "", datetime.datetime.now().strftime("%m%d-%H%M%S")))

    data, found = load_image()
    if args.what == "check":
        sys.exit(action_check(args))
    if args.what == "enter":
        sys.exit(action_enter(args))
    if args.what == "leave":
        sys.exit(action_leave(args))
    if args.what == "installtest" and not os.path.exists(os.path.join(
            os.path.dirname(os.path.dirname(HERE)), "\u7814\u7a76\u8d44\u6599", "tools", "mainline",
            "kf_rescue_install_rehearsal.py")):
        raise SystemExit("installtest needs kf_rescue_install_rehearsal.py, a development script that is not part of "
                         "the published repository (it is in the research folder next to it): nothing was done")

    server_ip = args.server_ip or subprocess.run(["ipconfig", "getifaddr", "en1"], capture_output=True,
                                                 text=True).stdout.strip()
    if not server_ip:
        raise SystemExit("could not determine this Mac's address (use --server-ip)")
    if pk.PART_SECTORS != COUNT or pk.PART_ADDR != LOAD:
        raise SystemExit("kf_pack_recovery.py and this tool disagree on the partition geometry")
    runs = other_runs()
    if runs and not args.at_prompt:
        raise SystemExit("other runs that talk to the box:\n   " + "\n   ".join(runs))
    name = "recovery.img"
    if args.what == "revert":
        data, name = load_stock(), "stock-recovery.bin"
    os.makedirs(STAGE, exist_ok=True)
    shutil.copyfile(STOCK if args.what == "revert" else IMG, os.path.join(STAGE, name))
    if args.what in ("apply", "revert"):
        # (2026-12-08 22:07: the block this tool wrote at was a wrong constant; the running system's
        # own partition table is asked before anything else happens)
        start, size = partition_place()
        if (start, size) != (LBA, COUNT):
            raise SystemExit("the running system has the recovery partition at block %d (%d blocks), not at block %d "
                             "(%d blocks) where this tool writes: nothing is written" % (start, size, LBA, COUNT))
        say("the running system places the recovery partition at block %#x, %d blocks: where this tool writes%s" % (
            start, size, " (dry run: nothing will be written)" if args.dry_run else ""))
    os.makedirs(EVIDENCE, exist_ok=True)
    tftp = subprocess.Popen([sys.executable, os.path.join(rb.TOOLS, "tftpsrv.py"),
                             "--root", STAGE, "--read-root", STAGE,
                             "--port", str(args.tftp_port), "--log", args.log + ".tftp",
                             "--allow", args.box_ip],          # only the box may talk to it
                            stdout=subprocess.DEVNULL)
    time.sleep(0.6)
    if tftp.poll() is not None:
        raise SystemExit("UDP %d is in use (another run's tftpsrv?): %s" % (args.tftp_port, args.log + ".tftp"))
    port = None
    code = 1
    back_in_debian = False
    try:
        wait_for_port(args)
        port = rb.Port(args.port, args.baud, args.log)
        vb.to_uboot(port, args)
        if args.what in ("test", "installtest"):
            code = action_test(port, args, server_ip, data, tftp)
            if args.stay:
                say("the box is left in the rescue system (log: %s)" % args.log)
                port.close()
                port = None
                sys.exit(code)
            say("leaving the system that was booted ...")
            reboot_to_uboot(port, b"reboot -f\r")
        else:
            if action_flash(port, args, server_ip, data, args.what, name):
                os.makedirs(HISTORY, exist_ok=True)
                keep = os.path.join(HISTORY, found["sha256"][:8])
                os.makedirs(keep, exist_ok=True)
                for f in ("recovery.img", "recovery.json"):
                    if not os.path.exists(os.path.join(keep, f)):
                        shutil.copyfile(os.path.join(REL, f), os.path.join(keep, f))
                say("kept a copy in %s (apply knows it from there on)" % keep)
        if not rb.leave_uboot(port):
            raise RuntimeError("U-Boot did not reset")
        rb.console_login(port, args.login, 240)
        say("Debian is back from the eMMC (log: %s)" % args.log)
        back_in_debian = True
        if args.what not in ("test", "installtest"):
            code = 0        # a test keeps what its rehearsal said: the box being back is not its verdict
                            # (until 2026-12-08 21:37 a test with failed checks left with 0)
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        say("!! %r" % (exc,))
        if port is not None:
            if rb.UBOOT_PROMPT.search(port.text[-300:]):
                port.log("failed at the U-Boot prompt: %s" % exc)
                back_in_debian = rb.leave_uboot(port)        # boots Debian again: bootcmd still points at it
            elif RESCUE_PROMPT.search(port.text[-300:]):
                port.log("failed in the rescue system: restarting the box from there")
                try:
                    reboot_to_uboot(port, b"reboot -f\r")
                    back_in_debian = rb.leave_uboot(port)
                except Exception as second:
                    say("could not restart it from the rescue system (%r): the page is asked to" % (second,))
                    page_restart(args)
            else:
                port.log("failed with the console neither at fastboot# nor at the rescue prompt")
                # 2026-12-09: a kernel that printed without end (a driver's error per frame) kept the
                # prompt from ever being the last thing; the box sat in the rescue system until the
                # page was asked to restart it in the morning.  The page needs no console.
                back_in_debian = False
                page_restart(args)
        if isinstance(exc, SystemExit) and exc.code in (0, None):
            raise                                     # --stay: the box was left where it should be
        if not isinstance(exc, SystemExit):
            raise SystemExit("%s: %s (log: %s)" % (type(exc).__name__, exc, args.log))
        raise
    finally:
        if port is not None:
            port.close()
        tftp.terminate()
        if back_in_debian:
            time.sleep(20)            # sshd and the rest of Debian's boot
            key_reader_again()
    sys.exit(code)


if __name__ == "__main__":
    main()
