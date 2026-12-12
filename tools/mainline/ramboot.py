#!/usr/bin/env python3
"""RAM-boot a mainline kernel on the HG680-KF through its stock U-Boot.

Writes nothing to the eMMC: no `mmc write`, no `saveenv`. The uImage is downloaded to RAM
over TFTP and started with `bootm`, after its size and CRC32 were checked against the file.
(What the downloaded system then does is up to its image: the ram and debian variants cannot
write, the installer and rescue variants can.)

    python3 tools/mainline/ramboot.py --box-ip E.F.G.H --image work/mainline/out/<board>/uImage
                                      [--at-prompt] [--stay] [--capture 420] [--log work/uart/ramboot-01.log]
                                      [--adb A.B.C.D:5555: to reboot the stock Android into U-Boot]
    python3 tools/mainline/ramboot.py --debian-console --login ROOT_PASSWORD.txt --image …-final/uImage
                                      --http-root DIR --diag FILE      # a kernel on the installed Debian
    python3 tools/mainline/ramboot.py --login tools/mainline/kf-default-password.txt --expired --image …-debian/uImage
                                      --http-root work/mainline/out/rootfs-slim --diag \u7814\u7a76\u8d44\u6599/tools/mainline/diag-slim.txt
                                                                        # the slim root filesystem in RAM

Steps: start tools/tftpsrv.py (downloads only, UDP 6969); unless --at-prompt, reboot the box
from adb while sending Ctrl+C every 150 ms (bootdelay=0) to land in U-Boot; record the saved
environment; set the network variables in RAM; ping; tftp; crc32; read the stock ATF into
0x8020000; `bootm 0x1fdffc0`; log the console; wait for the RAM system's shell prompt; run the commands
of --diag there;
reboot back to Android unless --stay. If a step fails at the U-Boot prompt the box is reset,
which boots Android.

No address has a default (2026-12-10: until then the author's network was).  --box-ip is the box's address while U-Boot downloads, every
time.  --adb is the box's stock Android: needed when the way into U-Boot is its reboot, not with
--at-prompt or Debian's console (--debian-console), and without it the end of the run does not wait
for Android.  This computer's address is --server-ip, or what macOS reports for en1.

The Netboot class does these steps one by one; tools/mainline/install.py drives the installer
and rescue images with it.  Run with the system python3 (pyserial 3.5). Never send a bare Enter
to this U-Boot: it repeats the previous command.  The console log keeps every byte that was
sent, except the password of --login (not in the log since 2026-12-07; the logs before it have it).
"""
import argparse
import datetime
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib

import serial

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
PROJ = os.path.dirname(TOOLS)
LOAD = 0x01FDFFC0                      # legacy uImage address (XIP: load == entry == 0x01FE0000)
IMAGE_OFF = 64 + 0x1000 + 0x1F000      # in pack_arm64.py's layout: header, shim, DTB window, Image
ATF = (0x8020000, 0x10000, 0x1000)     # (addr, blk#, cnt) of the atf partition, for mmc_read()


def mmc_read(addr, blk, cnt):
    """U-Boot's command: the device number comes first.  Typed without it twice on 2026-12-05,
    U-Boot answered with a line of usage and read nothing."""
    return "mmc read 0 0x%x 0x%x 0x%x" % (addr, blk, cnt)
STAGE_NAME = "kf-ramboot.uimg"
UBOOT_PROMPT = re.compile(r"(?:^|[\r\n])fastboot# ?$")
SHELL_PROMPT = re.compile(r"(?:^|[\r\n])kf-ram:\S*# ?$")
SHELL_TAG = "kf-ram:"
ROOT_PROMPT = re.compile(r"(?:^|[\r\n])root@\S+:\S*# ?$")        # bash of root on the Debian system
RE_LOGIN = re.compile(r"(?:^|[\r\n])\S+ login: ?$")
RE_PASSWORD = re.compile(r"Password: ?$")
# What the console's login prints when root's password is marked as to be changed at this login (an
# image's default password: tools/mainline/rootfs.sh), in this order (a pty in the container and the
# box's serial console, 2026-12-10)
RE_EXPIRED = re.compile(r"(?:^|[\r\n])You are required to change your password immediately")
RE_CURRENT = re.compile(r"Current password: ?$")
RE_NEW = re.compile(r"New password: ?$")
RE_RETYPE = re.compile(r"Retype new password: ?$")
# Set by login_at_prompt.  No line-start anchor: bash emits bracketed-paste escape sequences
# with an embedded CR right in front of every prompt.
KF_PROMPT = re.compile(r"KF# ?$")
KF_TAG = "KF#"
RE_TRANSFERRED = re.compile(r"Bytes transferred = (\d+) \(([0-9a-f]+) hex\)")
RE_CRC = re.compile(r"==> ?(?:0x)?([0-9a-f]{8})")
RE_BLOCKS = re.compile(r"(\d+) blocks read: OK")
RE_ALIVE = re.compile(r"host (\S+) is alive")
RE_RESTARTING = re.compile(r"reboot: Restarting system")           # the kernel, last line before the reset
RE_PING_FAIL = re.compile(r"is not alive|ping failed|Retry count exceeded|failed", re.I)
RE_TFTP_FAIL = re.compile(r"TFTP error|Retry count exceeded|failed", re.I)
# The FEPHY as U-Boot's own network code leaves it.  kf-install.sh stores these writes as the
# U-Boot variable fephy_init, because a boot that runs no network command (from the eMMC) has
# to make them for Linux, and U-Boot's `ping` is the first command that touches the PHY.
FEPHY_INIT = {
    "f8a220cc": "00000000",
    "f8a220d0": "00100010",
    "f8a22388": "00000001",
    "f8a223bc": "00000010",
    "f984300c": "0000001f",
}
GPIO_REGS = ("f8b24000", "f8b24400")   # GPIO4 data and direction: BT_REG_ON as left by U-Boot
# The KD eMMC driver keeps the eMMC read-only unless its parameter kf_emmc_rw is set.  The driver is
# built into the kernel, so the parameter goes by the driver's object name there: a bare
# `kf_emmc_rw` on the command line is an unknown argument, handed to init, that does nothing
# (2026-12-05: the installer system came up with the eMMC read-only).
EMMC_RW = "sdhci_hi3798mv320.kf_emmc_rw"
EMMC_RW_ARG = EMMC_RW + "=1"            # on the kernel command line
EMMC_RW_SYSFS = "/sys/module/sdhci_hi3798mv320/parameters/kf_emmc_rw"   # reads Y or N
# bash on the box switches bracketed paste off in front of a command's output and on again in
# front of every prompt (\x1b[?2004l, \x1b[?2004h).  Left in, they glued themselves to the first and
# the last output line and no comparison held (dress rehearsal 2026-12-05).
RE_ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def now():
    return datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]


class Port:
    """Serial console with a raw log file and a text window used for matching."""

    def __init__(self, path, baud, log):
        self.ser = serial.Serial(path, baud, timeout=0.05, write_timeout=1)
        self.fp = open(log, "a", encoding="utf-8", errors="replace")
        self.text = ""
        self.rx_at = time.monotonic()
        self.fp.write("\n[%s] ==== open %s @ %d ====\n" % (now(), path, baud))

    def log(self, line):
        self.fp.write("[%s] %s\n" % (now(), line))
        self.fp.flush()

    def send(self, data, secret=False):
        self.ser.write(data)
        self.ser.flush()
        # Every byte that goes over the console is logged, except what is marked secret (the
        # password at a login prompt): the logs are kept and are read when a run went wrong.
        self.fp.write("[%s] >>> %s\n" % (now(), "<%d bytes, a password>" % len(data) if secret
                                         else repr(data)))
        self.fp.flush()

    def read(self):
        chunk = self.ser.read(8192)
        if not chunk:
            return ""
        text = chunk.decode("utf-8", "replace")
        self.rx_at = time.monotonic()
        self.fp.write("[%s] %s" % (now(), text.replace("\n", "\n[%s] " % now())))
        self.fp.flush()
        self.text += text
        if len(self.text) > 400000:
            self.text = self.text[-200000:]
        return text

    def idle_for(self):
        return time.monotonic() - self.rx_at

    def close(self):
        self.ser.close()
        self.fp.write("[%s] ==== close ====\n" % now())
        self.fp.close()


def wait_for(port, needle, timeout):
    """Until `needle` (a string, or a compiled pattern) shows in the console window."""
    hit = needle.search if hasattr(needle, "search") else (lambda text: needle in text)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        port.read()
        if hit(port.text):
            return True
        time.sleep(0.02)
    return False


def run_line(port, cmd, prompt, timeout, marks={}):
    """Send exactly one command line and wait for the next prompt.

    Returns (whole exchange, {name: match}) with every mark (name -> regex) that was seen, once
    the echoed command and the prompt are in the window and 0.4 s passed without input.
    """
    port.text = ""
    port.send((cmd + "\r").encode())
    deadline = time.monotonic() + timeout
    found = {}
    while time.monotonic() < deadline:
        port.read()
        for name, pat in (marks or {}).items():
            if name not in found:
                m = pat.search(port.text)
                if m:
                    found[name] = m
        if cmd in port.text and prompt.search(port.text) and port.idle_for() > 0.4:
            return port.text, found
        time.sleep(0.02)
    raise TimeoutError("no prompt within %.0fs after %r; last output: %r" % (
        timeout, cmd, port.text[-400:]))


def uboot(port, cmd, timeout=30, marks=None):
    return run_line(port, cmd, UBOOT_PROMPT, timeout, marks)


def first_command(port):
    """`printenv` as the first command to U-Boot.  The first bytes over a freshly opened port can
    arrive garbled, so a second attempt follows a Ctrl+C, which clears U-Boot's input line."""
    try:
        return uboot(port, "printenv", timeout=30)
    except TimeoutError:
        port.log("first command unanswered: clearing the line and retrying")
        port.send(b"\x03")
        time.sleep(0.5)
        port.read()
        port.text = ""
        return uboot(port, "printenv", timeout=30)


def wait_console(port, pattern, timeout, what):
    """Wait until the console has been silent for 0.5 s and ends with `pattern`."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        port.read()
        if pattern.search(port.text) and port.idle_for() > 0.5:
            return True
        time.sleep(0.05)
    raise RuntimeError("no %s within %.0f s; console tail: %r" % (what, timeout, port.text[-600:]))


def throwaway_password():
    """A password made up here, for one system that runs from RAM: what the forced change of an
    image's default password is answered with.  Letters and digits without 0, O, 1, l, I."""
    return "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789") for _ in range(14))


def login_at_prompt(port, password_file, password=None, change=None):
    """`login:` is the last thing on the console: log in as root and give the shell the KF#
    prompt.  bash prints its own prompt with colour and bracketed-paste escape sequences in
    front (Debian's /root/.bashrc), so the stock prompt is not what a script should match.
    The password is the one given, or the one in the file.
    With change: the password is marked as to be changed at this login.  login then asks for the
    current one and for a new one twice; the new one is `change`."""
    port.text = ""
    port.send(b"root\r")
    wait_console(port, RE_PASSWORD, 30, "password prompt")
    port.text = ""
    secret = password if password is not None else open(password_file).read().strip()
    port.send(secret.encode() + b"\r", secret=True)
    if change is not None:
        wait_console(port, RE_EXPIRED, 60, "the notice that the password has to be changed")
        wait_console(port, RE_CURRENT, 60, "the question for the current password")
        port.text = ""
        port.send(secret.encode() + b"\r", secret=True)
        wait_console(port, RE_NEW, 60, "the question for a new password")
        port.text = ""
        port.send(change.encode() + b"\r", secret=True)
        wait_console(port, RE_RETYPE, 60, "the question to type the new password again")
        port.text = ""
        port.send(change.encode() + b"\r", secret=True)
        port.log("the password was marked as to be changed at this login: the change was answered with one "
                 "made up for this boot (not logged)")
    time.sleep(2)
    port.read()
    port.text = ""
    port.send(b"PS1='KF# '\r")
    wait_console(port, KF_PROMPT, 60, "root shell after the login")


def console_login(port, password_file, timeout, expired=False):
    """Wait for the serial getty of a Debian system, log in as root (password from the file) and
    return the tag of the KF# prompt.  With expired: the password is an image's default, marked as
    to be changed at this login (the slim image, tools/mainline/rootfs.sh); the change is answered
    with a password made up for this boot."""
    wait_console(port, RE_LOGIN, timeout, "login prompt")
    print("login prompt after boot", flush=True)
    time.sleep(1)
    login_at_prompt(port, password_file, change=throwaway_password() if expired else None)
    return KF_TAG


def leave_uboot(port):
    """`reset` from the U-Boot prompt and wait for the Bootrom banner, after which Android boots
    by itself.  Ctrl+C first stops any command still running.  Only the banner counts: the bytes
    written just before the port was closed were lost once (2026-12-05) and the box stayed in
    U-Boot.  Returns whether the banner was seen."""
    for attempt in range(4):
        port.text = ""
        port.send(b"\x03")
        time.sleep(0.5)
        port.read()
        port.text = ""
        port.send(b"reset\r")
        if wait_for(port, "Bootrom start", 5):
            return True
        port.log("reset: no Bootrom banner within 5 s, trying again")
    return False


def clean(line):
    """A console line without terminal escape sequences and without leading or trailing blanks."""
    return RE_ESCAPES.sub("", line).strip()


def output_of(text, cmd, tag=SHELL_TAG):
    """Lines between the echoed command and the next shell prompt, cleaned."""
    start = text.find(cmd)
    start = text.find("\n", start) + 1 if start >= 0 else 0
    end = text.rfind(tag)
    # up to the tag, also when the tag comes at once (no output: nothing, not the prompt line;
    # 2026-12-08, found by work/mainline/evidence/rescue/consolerun-test.py); -1: no tag seen
    body = text[start:end] if end >= start else text[start:]
    return [line for line in map(clean, body.split("\n")) if line]


class Breaker(threading.Thread):
    """Ctrl+C every 150 ms until U-Boot reports its prompt."""

    def __init__(self, port):
        threading.Thread.__init__(self, daemon=True)
        self.port = port
        self.count = 0
        self.stopped = False

    def stop(self):
        self.stopped = True

    def run(self):
        try:
            while not self.stopped:
                if "<INTERRUPT>" in self.port.text or UBOOT_PROMPT.search(self.port.text[-200:]):
                    self.port.log("breaker: prompt seen after %d Ctrl+C" % self.count)
                    return
                self.port.ser.write(b"\x03")
                self.count += 1
                time.sleep(0.15)
        except (serial.SerialException, OSError, ValueError):   # the port was closed underneath
            self.port.log("breaker: port gone after %d Ctrl+C" % self.count)


class AdbTimeout:
    returncode = 124
    stdout = ""
    stderr = "adb did not answer"


def adb(*args, timeout=20):
    try:
        return subprocess.run(["adb"] + list(args), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return AdbTimeout()


def wait_android(serial_arg, timeout):
    """Poll until adb reports the box booted.  A stale adb server (connects that keep failing)
    is restarted after three misses in a row."""
    deadline = time.monotonic() + timeout
    misses = 0
    while time.monotonic() < deadline:
        adb("connect", serial_arg, timeout=15)
        state = adb("-s", serial_arg, "get-state", timeout=15).stdout.strip()
        booted = adb("-s", serial_arg, "shell", "getprop sys.boot_completed", timeout=15).stdout.strip()
        if state == "device" and booted == "1":
            return True
        misses += 1
        if misses == 3:
            print("adb: no answer from %s three times, restarting the adb server" % serial_arg, flush=True)
            adb("kill-server", timeout=15)
        time.sleep(5)
    return False


def check_uimage(path):
    """() -> (size, load, entry, crc32) after checking that the header describes the file."""
    data = open(path, "rb").read()
    magic, hcrc, _, size, load, ep, dcrc, _, arch, typ, comp = struct.unpack_from(">7I4B", data)
    if magic != 0x27051956 or arch != 22 or typ != 2 or comp != 0 \
            or data[IMAGE_OFF + 0x38:IMAGE_OFF + 0x3C] != b"ARM\x64":
        raise SystemExit("%s is not an uncompressed ARM64 kernel legacy uImage" % path)
    head = bytearray(data[:64])
    struct.pack_into(">I", head, 4, 0)
    if size != len(data) - 64 or zlib.crc32(data[64:]) != dcrc or zlib.crc32(head) != hcrc:
        raise SystemExit("%s: uImage header does not describe the file" % path)
    return len(data), load, ep, zlib.crc32(data) & 0xFFFFFFFF


HTTP_PLACEHOLDER = b"kf_root_http=http://000.000.000.000:8000/rootfs.squashfs"


def http_token(server_ip):
    """The netboot images' argument with this computer's address: what stands in for HTTP_PLACEHOLDER."""
    return ("kf_root_http=http://%s:8000/rootfs.squashfs" % server_ip).encode()


def stage_uimage(source, target, server_ip):
    """Copy a uImage for one run into the stage.  () -> (size, load, entry, crc32, places) of the
    copy: what a run checks the loaded image by, and in how many places an address went in.

    The netboot images (the debian and installer variants) carry no address: their forced command
    line names the root filesystem by HTTP_PLACEHOLDER, the longest IPv4 address in place of this
    computer's (2026-12-11; until then the address was built in and the image worked only on the
    network it was built for).  Here the address goes in byte for byte, and what is left of the
    placeholder's length becomes spaces in front of the next argument.  The kernel carries its
    command line twice (init/main.c and the scan of the chosen node), so every occurrence goes.
    The header's two CRCs are made to describe the copy again.  An image with an address built in
    is taken only when it is this computer's; any other is refused."""
    data = open(source, "rb").read()
    if re.search(r"\s", server_ip):
        raise SystemExit("this computer's address %r has whitespace in it (use --server-ip)" % server_ip)
    new = http_token(server_ip)
    places = data.count(HTTP_PLACEHOLDER)
    if places:
        if len(new) > len(HTTP_PLACEHOLDER):
            raise SystemExit("this computer's address %s does not fit the image's placeholder" % server_ip)
        data = data.replace(HTTP_PLACEHOLDER, new.ljust(len(HTTP_PLACEHOLDER), b" "))
        head = bytearray(data[:64])
        struct.pack_into(">I", head, 4, 0)
        struct.pack_into(">I", head, 24, zlib.crc32(data[64:]))
        struct.pack_into(">I", head, 4, zlib.crc32(head))
        with open(target, "wb") as fp:
            fp.write(bytes(head) + data[64:])
    else:
        built_in = re.search(rb"kf_root_http=http://[^\x00\s]*", data)
        if built_in and built_in.group(0) != new:
            raise SystemExit("%s was built with another computer's address in it (%s): the netboot images "
                             "are built without one now and take this computer's at a run -- build it "
                             "again (tools/mainline/run.sh, VARIANT=debian or installer)"
                             % (source, built_in.group(0)[len(b"kf_root_http="):].decode()))
        shutil.copyfile(source, target)
        return check_uimage(source) + (0,)
    return check_uimage(target) + (places,)


def ipv4(text):
    """A dotted quad and nothing else."""
    return bool(text) and re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}", text) is not None \
        and all(int(part) < 256 for part in text.split("."))


def adb_address(text):
    """host:port, as adb -s takes it."""
    return bool(text) and re.fullmatch(r"[^:\s]+:\d+", text) is not None


def missing_addresses(args):
    """What a run needs and was not given.  No address has a default (2026-12-10: until then the author's network was).
    --box-ip every time: U-Boot downloads from it.  --adb when the way into U-Boot is a reboot of
    the stock Android; with --at-prompt or --power-cycle it is not needed, and without it the end
    of the run does not wait for Android."""
    missing = []
    if not ipv4(getattr(args, "box_ip", None)):
        missing.append("--box-ip A.B.C.D  (the box's address while U-Boot downloads)")
    from_debian = getattr(args, "from_debian", False)
    by_adb = not (getattr(args, "at_prompt", False) or getattr(args, "power_cycle", 0) or from_debian)
    if by_adb and not adb_address(getattr(args, "adb", None)):
        missing.append("--adb A.B.C.D:5555  (the box's stock Android: to reboot it into U-Boot)")
    return missing


def this_computer(given=None):
    """--server-ip when given, else what macOS reports for en1: '' when there is nothing."""
    if given:
        return given
    try:
        return subprocess.run(["ipconfig", "getifaddr", "en1"], capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


class Netboot:
    """One RAM boot of a uImage: the servers, the console, and the box's way through U-Boot.

    args needs: image port baud adb box_ip server_ip tftp_port at_prompt stay login http_root log.
    Call to_uboot(), load(), bootm() in that order; on an error call fail() so the box is not
    left in U-Boot, and close() at the end (which reboots nothing: reboot() does, or close()
    waits for Android when the box was told to boot again).
    """

    def __init__(self, args):
        self.args = args
        check_uimage(args.image)
        self.server_ip = args.server_ip or subprocess.run(
            ["ipconfig", "getifaddr", "en1"], capture_output=True, text=True).stdout.strip()
        if not self.server_ip:
            raise SystemExit("could not determine this Mac's address (use --server-ip)")

        stage = os.path.join(PROJ, "work", "mainline", "stage")
        os.makedirs(os.path.join(stage, "in"), exist_ok=True)
        self.size, _, _, self.crc, placed = stage_uimage(args.image, os.path.join(stage, STAGE_NAME),
                                                         self.server_ip)
        print("image: %d bytes, crc32 %08x; server %s" % (self.size, self.crc, self.server_ip), flush=True)
        if placed:
            print("image: this computer's address put in for the placeholder, in %d place%s"
                  % (placed, "" if placed == 1 else "s"), flush=True)
        self.tftp = subprocess.Popen([sys.executable, os.path.join(TOOLS, "tftpsrv.py"),
                                      "--root", os.path.join(stage, "in"), "--read-root", stage,
                                      "--port", str(args.tftp_port), "--log", args.log + ".tftp",
                                      "--allow", args.box_ip],          # only the box may talk to it
                                     stdout=subprocess.DEVNULL)
        self.http = None
        if args.login and args.http_root != "none":
            self.http = subprocess.Popen([sys.executable, "-m", "http.server", "8000", "--bind", self.server_ip,
                                          "--directory", args.http_root],
                                         stdout=subprocess.DEVNULL,
                                         stderr=open(args.log + ".http", "ab"))   # its requests
        # (The HTTP server's Popen is a Dummy in the simulators: nothing of it is asked here.)
        self.port = Port(args.port, args.baud, args.log)
        self.breaker = None
        self.at_uboot = False          # True while the box sits at fastboot# and a `reset` would recover it
        self.returning = False         # the box was sent back to Android
        self.ram_up = False            # the system netbooted here is what runs now
        self.started = False           # bootm was sent: what runs now came from the image
        self.stranded = False          # that system is up and there is no shell in it: nothing here reboots it
        self.tag = self.prompt = None  # of the system that came up after bootm()
        self.fephy = {}                # register -> value, as read before and after U-Boot's ping

    def reboot_command(self):
        """What restarts the system that is up: Debian's systemctl, or BusyBox's reboot -f (also
        what a netbooted Debian image answers to before its getty came up)."""
        return b"systemctl reboot\r" if self.tag == KF_TAG else b"reboot -f\r"

    # ---- through U-Boot
    def to_uboot(self):
        """Land at fastboot# and record the saved environment."""
        time.sleep(0.5)
        if not self.args.at_prompt:
            power_cycle = getattr(self.args, "power_cycle", 0)
            from_debian = getattr(self.args, "from_debian", False)
            limit = power_cycle or 120
            if from_debian:
                # The box runs Debian from the eMMC, so there is no adb: the root shell on its serial
                # console reboots it (logged in first if it has to be) and the breaker catches U-Boot.
                import debshell                                          # it imports this module: only here
                self.port.log("rebooting Debian from its console, breaker on")
                if not debshell.root_shell(self.port, self.args.login, 30):
                    raise SystemExit("no root shell on Debian's console within 30 s (pass --login FILE, "
                                     "or use --at-prompt)")
            elif power_cycle:
                # No Android to reboot from (the installed system does not come up, or the box runs
                # Debian already): with bootdelay=0 a Ctrl+C that is waiting stops U-Boot at its
                # prompt whenever the box restarts, by itself or by hand.
                self.port.log("no adb to reboot from: breaker on, waiting up to %d s for a restart "
                              "(switch the box off and on)" % limit)
            else:
                if adb("-s", self.args.adb, "get-state", timeout=10).stdout.strip() != "device":
                    raise SystemExit("adb device %s is not online" % self.args.adb)
                self.port.log("rebooting from adb, breaker on")
            if from_debian:
                self.port.text = ""
                self.port.send(b"systemctl reboot\r")
                time.sleep(1.0)      # a Ctrl+C that follows the typed line closely cuts it (2026-12-05)
            self.breaker = Breaker(self.port)
            self.breaker.start()
            if not from_debian and not power_cycle:
                adb("-s", self.args.adb, "reboot", timeout=15)
            self.returning = True          # whatever happens now, the box ends up booting again
            if not wait_for(self.port, "fastboot#", limit):
                raise SystemExit("no U-Boot prompt within %d s (see %s).  %s" % (
                    limit, self.args.log, "Switch the box off and on while this runs" if power_cycle
                    else "Power-cycle the box: once it is in Android again, so can this"))
            self.breaker.join(timeout=10)
        self.at_uboot = True
        time.sleep(0.6)              # let the breaker's last Ctrl+C land, then drop what it drew
        self.port.read()
        self.port.text = ""
        text, _ = first_command(self.port)
        for line in text.splitlines():
            if line.startswith(("bootcmd=", "bootdelay=", "bootargs_2G=")):
                self.port.log("env " + line[:160])
        for reg in GPIO_REGS:
            text, _ = uboot(self.port, "md.l %s 1" % reg, timeout=20)
            m = re.search(r"%s: ([0-9a-f]{8})" % reg, text)
            print("uboot %s: %s" % (reg, m.group(1) if m else "no answer"), flush=True)
        self.fephy["before"] = self.read_regs(list(FEPHY_INIT))

    def read_regs(self, regs):
        values = {}
        for reg in regs:
            text, _ = uboot(self.port, "md.l %s 1" % reg, timeout=20)
            m = re.search(r"%s: ([0-9a-f]{8})" % reg, text)
            values[reg] = m.group(1) if m else None
        return values

    def load(self):
        """Network up, the uImage into RAM, checked, and the stock ATF next to where it goes."""
        for cmd in ("setenv ipaddr %s" % self.args.box_ip, "setenv netmask 255.255.255.0",
                    "setenv serverip %s" % self.server_ip, "setenv tftpdstp %d" % self.args.tftp_port,
                    "setenv tftpblocksize 1468", "setenv tftpwindowsize 64",
                    "setenv tftptimeoutcountmax 40"):
            uboot(self.port, cmd, timeout=20)
        _, found = uboot(self.port, "ping %s" % self.server_ip, timeout=60,
                         marks={"ok": RE_ALIVE, "fail": RE_PING_FAIL})
        if "fail" in found:
            raise RuntimeError("ping %s failed: %s" % (self.server_ip, found["fail"].group(0)))
        print("ping %s: alive" % self.server_ip, flush=True)
        self.fephy["after"] = self.read_regs(list(FEPHY_INIT))
        same = self.fephy["after"] == FEPHY_INIT
        print("fephy after U-Boot's ping: %s (%s)" % (
            " ".join("%s=%s" % (r, v) for r, v in self.fephy["after"].items()),
            "what fephy_init writes" if same else "DIFFERS from fephy_init"), flush=True)
        uboot(self.port, "mw.l 0x%x 0 1" % LOAD, timeout=20)
        t0 = time.monotonic()
        _, found = uboot(self.port, "tftp 0x%x %s" % (LOAD, STAGE_NAME), timeout=300,
                         marks={"ok": RE_TRANSFERRED, "fail": RE_TFTP_FAIL})
        got = int(found["ok"].group(1)) if "ok" in found else -1
        print("tftp: %d of %d bytes in %.1f s" % (got, self.size, time.monotonic() - t0), flush=True)
        if "fail" in found or got != self.size:
            raise RuntimeError("tftp transfer failed")
        _, found = uboot(self.port, "crc32 0x%x 0x%x" % (LOAD, self.size), timeout=90, marks={"crc": RE_CRC})
        if int(found["crc"].group(1), 16) != self.crc:
            raise RuntimeError("CRC32 mismatch: board %s, file %08x" % (found["crc"].group(1), self.crc))
        print("crc32 ok: %08x" % self.crc, flush=True)
        _, found = uboot(self.port, mmc_read(*ATF), timeout=90, marks={"ok": RE_BLOCKS})
        print("atf: %s blocks read" % found["ok"].group(1), flush=True)
        self.at_uboot = False

    def bootm(self):
        """Start the image and wait until its system answers: a Debian login prompt (args.login)
        or the BusyBox shell."""
        t0 = time.monotonic()
        self.port.text = ""
        self.port.send(("bootm 0x%x\r" % LOAD).encode())
        self.started = True
        if self.args.login:
            self.tag = console_login(self.port, self.args.login, self.args.capture,
                                     getattr(self.args, "expired", False))
            self.prompt = KF_PROMPT
            print("system up after %.1f s" % (time.monotonic() - t0), flush=True)
        else:
            # Not the banner: a kernel message printed through the console split it on the first
            # boot (2026-12-05).  The shell prompt is the last thing init prints.
            if not wait_for(self.port, SHELL_TAG, self.args.capture):
                raise RuntimeError("the RAM system's shell prompt did not appear; console tail: %r"
                                   % self.port.text[-600:])
            self.tag, self.prompt = SHELL_TAG, SHELL_PROMPT
            print("RAM system up after %.1f s" % (time.monotonic() - t0), flush=True)
            time.sleep(3)
        self.ram_up = True

    def run(self, cmd, timeout=240):
        """One command in the system that came up; returns its output lines."""
        text, _ = run_line(self.port, cmd, self.prompt, timeout)
        return output_of(text, cmd, self.tag)

    def diag(self, path, timeout=240):
        """The commands of a file, one per line (# comments), printed as they answer."""
        for cmd in open(path).read().splitlines():
            cmd = cmd.strip()
            if cmd and not cmd.startswith("#"):
                cmd = cmd.replace("@SERVER_IP@", self.server_ip)   # this computer, where a command names it
                try:
                    text, _ = run_line(self.port, cmd, self.prompt, timeout)
                except TimeoutError as exc:
                    text = cmd + "\n!! %s" % exc
                print("--- $ %s\n%s" % (cmd, "\n".join(output_of(text, cmd, self.tag)[:40])), flush=True)

    def reboot(self):
        """`systemctl reboot` (Debian) or `reboot -f` (BusyBox) and the Bootrom banner.  What
        boots after that is not this class' business: Android unless the environment was changed."""
        self.port.text = ""
        self.port.send(self.reboot_command())
        self.returning = True
        self.ram_up = False
        if not wait_for(self.port, "Bootrom start", 30):
            raise RuntimeError("the system did not restart after the reboot; console tail: %r"
                               % self.port.text[-300:])

    def reboot_to_uboot(self):
        """From the system that came up: its reboot command, then Ctrl+C until U-Boot's prompt
        (bootdelay=0), the way to_uboot() catches it after `adb reboot`.  The breaker starts only
        once the system says it restarts: a Ctrl+C that follows the typed line closely cuts it, the
        tty drops what is left of the line on SIGINT (2026-12-05: `systemctl reboot` became
        `systemctl re` and the box stayed where it was)."""
        cmd = self.reboot_command()
        self.port.text = ""
        self.port.send(cmd)
        if not wait_for(self.port, cmd.decode().strip(), 10):
            raise RuntimeError("the console does not echo %r; tail: %r" % (cmd, self.port.text[-200:]))
        if not wait_for(self.port, RE_RESTARTING, 60):
            raise RuntimeError("the system does not restart after %r; console tail: %r"
                               % (cmd, self.port.text[-300:]))
        self.returning = True
        self.breaker = Breaker(self.port)
        self.breaker.start()
        if not wait_for(self.port, "fastboot#", 120):
            raise RuntimeError("no U-Boot prompt within 120 s of the reboot (see %s)" % self.args.log)
        self.breaker.join(timeout=10)
        self.at_uboot = True
        time.sleep(0.6)              # let the breaker's last Ctrl+C land, then drop what it drew
        self.port.read()
        self.port.text = ""

    def fail(self, exc):
        print("!! %r" % (exc,), flush=True)
        if self.at_uboot:
            if self.breaker and self.breaker.is_alive():
                self.breaker.join(timeout=10)
            self.port.log("reset: leaving U-Boot so Android boots")
            self.returning = leave_uboot(self.port)
        elif self.started and re.search(r"login: ?$|Login incorrect|Password: ?$", self.port.text[-4000:]):
            self.stranded = True
            # The image was started and its system is up, but there is no shell in it (a login
            # that was refused).  Nothing here reboots it -- these kernels take no SysRq over the
            # serial line -- so it stays until the box is switched off and on (2026-12-07).
            print("the system started from the image is up at its login prompt and could not be "
                  "logged into; nothing was written.  It stays there until the box is switched off "
                  "and on, and then boots what its bootcmd says (tools/mainline/install.py check "
                  "knows of a password the installer system would refuse)", flush=True)

    def close(self):
        if self.breaker and self.breaker.is_alive():
            self.breaker.stop()
            self.breaker.join(timeout=2)
        if self.stranded:
            pass                         # nothing comes back by itself: fail() said what is left to do
        elif not self.args.stay and getattr(self.args, "from_debian", False):
            # Debian from the eMMC boots again (no adb there): its login prompt on the console,
            # while the port is still open
            ok = self.returning and wait_for(self.port, RE_LOGIN, 240)
            print("debian back: %s (log: %s)" % (
                "yes, at its login prompt" if ok else "not confirmed; it boots by itself", self.args.log),
                flush=True)
        self.port.close()
        time.sleep(1)
        self.tftp.terminate()
        if self.http:
            self.http.terminate()
        if self.args.stay:
            # Only while the netbooted system still runs: run --write and kernel --write reboot
            # the box into the eMMC system before they get here.
            if self.ram_up:
                print("RAM system left running (log: %s)" % self.args.log, flush=True)
        elif self.stranded:
            pass                         # see above: it does not come back by itself
        elif not getattr(self.args, "from_debian", False):
            if self.args.adb:
                ok = self.returning and wait_android(self.args.adb, 300)
                print("android back: %s (log: %s)" % ("yes" if ok else "not confirmed; power-cycle the box",
                      self.args.log), flush=True)
            else:                      # --at-prompt or --power-cycle without --adb (2026-12-10: until then an address stood here as the default)
                print("android back: not confirmed (no --adb was given); the box boots it by itself "
                      "(log: %s)" % self.args.log, flush=True)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--image", required=True, help="uImage built by tools/mainline/build.sh")
    ap.add_argument("--adb", help="the box's stock Android, A.B.C.D:5555: to reboot it into U-Boot, and to see "
                        "it come back at the end (not needed with --at-prompt, or Debian's console)")
    ap.add_argument("--box-ip", help="the box's address while U-Boot downloads (every run needs it)")
    ap.add_argument("--server-ip", help="this Mac (default: ipconfig getifaddr en1)")
    ap.add_argument("--tftp-port", type=int, default=6969)
    ap.add_argument("--at-prompt", action="store_true", help="the box already sits at fastboot#")
    ap.add_argument("--debian-console", dest="from_debian", action="store_true",
                    help="the box runs Debian from the eMMC: with --login, its console reboots it into "
                         "U-Boot (no adb), and the way back waits for Debian's login prompt")
    ap.add_argument("--stay", action="store_true", help="leave the RAM system running")
    ap.add_argument("--capture", type=float, default=420,
                    help="seconds to keep logging when the RAM system does not come up")
    ap.add_argument("--diag", default=os.path.join(HERE, "diag.txt"),
                    help="shell commands to run in the RAM system, one per line (none to skip)")
    ap.add_argument("--login", metavar="FILE",
                    help="the image is a Debian system: wait for its serial login prompt, log in as "
                         "root with the password from FILE, run --diag there, end with systemctl reboot")
    ap.add_argument("--diag-timeout", type=float, default=240, help="seconds per --diag command")
    ap.add_argument("--expired", action="store_true",
                    help="with --login: root's password is an image's default, marked as to be changed at this "
                         "login (the slim root filesystem); the change is answered with a password made up "
                         "for this boot")
    ap.add_argument("--http-root", default=os.path.join(PROJ, "work", "mainline", "out", "rootfs"),
                    help="with --login: directory served on port 8000 for kf_root_http (none to skip)")
    ap.add_argument("--log", required=True)
    return ap.parse_args(argv)


def main():
    args = parse_args()
    missing = missing_addresses(args)
    if missing:
        raise SystemExit("no address, or not a proper one, was given for:\n   " + "\n   ".join(missing))
    boot = Netboot(args)
    try:
        boot.to_uboot()
        boot.load()
        boot.bootm()
        if args.diag != "none":
            boot.diag(args.diag, args.diag_timeout)
        if not args.stay:
            boot.reboot()
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        boot.fail(exc)
    finally:
        boot.close()


if __name__ == "__main__":
    main()
