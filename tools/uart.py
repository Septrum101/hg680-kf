#!/usr/bin/env python3
"""Drive the board's serial console through a USB-serial adapter.

  uart.py capture                               # just log everything to --log
  uart.py capture --break 180                   # also send Ctrl+C until U-Boot drops to its prompt
  uart.py capture --break 180 --cmds help --cmds printenv
                                                # ... then run the commands one by one and keep logging
  uart.py send --cmds "printenv" --expect 10    # board already at a prompt: run commands

Run with the system python3 (pyserial 3.5):
    python3 tools/uart.py --port /dev/cu.usbmodemLU_2022_88881 capture --break 180 --log work/uart/boot.log
"""
import argparse
import datetime
import re
import sys
import threading
import time

import serial

PROMPT_RE = re.compile(r"(?:^|[\r\n])[^\r\n]{0,48}[#>$] ?$")   # U-Boot 'fastboot#', mksh 'console:/ $'
MORE_RE = re.compile(r"--More--\s*$")


def now():
    return datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]


class Console:
    def __init__(self, args):
        self.ser = serial.Serial(args.port, args.baud, timeout=0.05, write_timeout=1)
        self.fp = open(args.log, "a") if args.log else None
        self.buf = ""                      # everything received since the last prompt
        self.last_rx = time.monotonic()
        self.breaking = False
        self.stop = threading.Event()
        self.quiet = args.quiet
        self.prompt_re = PROMPT_RE     # callers may narrow this (e.g. U-Boot's progress output ends in '#')

    def log(self, text):
        if self.fp:
            self.fp.write(text)
            self.fp.flush()

    def emit(self, text):
        """Incoming text: timestamp on every new line."""
        stamp = "%s " % now()
        out = stamp + text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\n" + stamp)
        self.log(out)
        if not self.quiet:
            sys.stdout.write(out)
            sys.stdout.flush()

    def send(self, data, label=True):
        self.ser.write(data)
        self.ser.flush()
        if label:
            self.log("[%s] >>> %r\n" % (now(), data))

    def read_some(self):
        chunk = self.ser.read(4096)
        if chunk:
            self.last_rx = time.monotonic()
            text = chunk.decode("utf-8", "replace")
            self.buf += text
            if len(self.buf) > 400000:
                self.buf = self.buf[-200000:]
            self.emit(text)
            return text
        return ""

    def at_prompt(self):
        tail = self.buf[-400:].replace("\r\n", "\n").replace("\r", "\n")
        return bool(self.prompt_re.search(tail.rstrip("\n"))) or bool(MORE_RE.search(tail))

    def wait_prompt(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self.stop.is_set():
            self.read_some()
            if MORE_RE.search(self.buf[-40:]):
                self.send(b" ", label=False)          # pager: next page
                self.buf += " "
            elif self.at_prompt() and time.monotonic() - self.last_rx > 0.3:
                return True
            time.sleep(0.02)
        return False

    def run_cmds(self, cmds, expect):
        for cmd in cmds:
            if self.stop.is_set():
                break
            self.buf = ""
            self.send((cmd + "\r").encode())
            if not self.wait_prompt(expect):
                self.log("[%s] !!! no prompt within %ss after %r\n" % (now(), expect, cmd))
                return False
            time.sleep(0.2)
        return True

    def breaker(self, total):
        """Send Ctrl+C every 150 ms until interrupted or the bootloader reports <INTERRUPT>."""
        end = time.monotonic() + total
        n = 0
        while time.monotonic() < end and not self.stop.is_set() and self.breaking:
            if "<INTERRUPT>" in self.buf or self.at_prompt():
                self.log("[%s] --- stop sending Ctrl+C after %d bytes\n" % (now(), n))
                self.breaking = False
                break
            self.send(b"\x03", label=(n == 0))
            n += 1
            time.sleep(0.15)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--quiet", action="store_true", help="do not echo to stdout")
    ap.add_argument("--log", required=True)
    ap.add_argument("--duration", type=float, default=0, help="seconds to keep logging (0 = until Ctrl+C)")
    sub = ap.add_subparsers(dest="mode", required=True)
    cap = sub.add_parser("capture", help="log; optionally break into U-Boot and run commands")
    cap.add_argument("--break", dest="brk", type=float, default=0, metavar="SECONDS",
                     help="send Ctrl+C for at most SECONDS while waiting for the bootloader prompt")
    cap.add_argument("--wait", type=float, default=600, help="max seconds to wait for the prompt")
    sen = sub.add_parser("send", help="run commands on a console that already shows a prompt")
    for p in (cap, sen):
        p.add_argument("--cmds", action="append", default=[], help="command to run once at the prompt (repeatable)")
        p.add_argument("--expect", type=float, default=15, help="seconds to wait for the prompt after each command")
    args = ap.parse_args()

    con = Console(args)
    con.log("\n[%s] ==== open %s @ %d ====\n" % (now(), args.port, args.baud))
    t = None
    if args.mode == "capture" and args.brk:
        con.breaking = True
        t = threading.Thread(target=con.breaker, args=(args.brk,), daemon=True)
        t.start()
    try:
        if args.cmds:
            ok = con.wait_prompt(args.wait if args.mode == "capture" else 3)
            if not ok and args.mode == "capture":
                con.log("[%s] !!! no bootloader prompt seen within %ss\n" % (now(), args.wait))
            else:
                con.run_cmds(args.cmds, args.expect)
        start = time.monotonic()
        while not con.stop.is_set() and (not args.duration or time.monotonic() - start < args.duration):
            con.read_some()
    except KeyboardInterrupt:
        pass
    finally:
        con.breaking = False
        con.stop.set()
        if t:
            t.join(timeout=1)
        con.log("[%s] ==== close ====\n" % now())
        con.ser.close()
        if con.fp:
            con.fp.close()


if __name__ == "__main__":
    main()
