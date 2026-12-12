#!/usr/bin/env python3
"""Everything the box's serial console sends, into a log file: the watch of a boot that none of
our tools drives (2026-12-10: the first boot of the slim Debian from the eMMC, installed through
the rescue page -- that boot prints root's new password on this console).

    python3 tools/mainline/kf-serial-log.py --log FILE [--port /dev/cu.usbmodemLU_2022_88881]
                                            [--baud 115200] [--seconds N]

Nothing is ever sent.  The run ends at --seconds, at SIGTERM / SIGINT, or when a file named
FILE.stop exists (how a run in the background is ended: `touch FILE.stop`); exit 0.  It refuses
when another program holds the port (lsof, looked up right before the port is opened), and while
it runs every other console tool refuses in turn.
Every line is written with the time it arrived, as the other console logs under work/uart.
The log holds what the console showed, passwords typed at a `Password:` prompt included, and
the first boot of the image of 2026-12-10 00:08 printed a made-up password (`kf-firstboot:   root`):
never paste lines around such a prompt or line into a chat.

Run python3 tools/mainline/kf-serial-test.py before every serial run (docs/03).
"""

import argparse
import os
import signal
import subprocess
import sys
import time

import serial

DEFAULT_PORT = "/dev/cu.usbmodemLU_2022_88881"


def now():
    return time.strftime("%H:%M:%S") + (".%03d" % (int(time.time() * 1000) % 1000))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default=DEFAULT_PORT)
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--log", required=True)
    ap.add_argument("--seconds", type=int, default=3600)
    args = ap.parse_args()

    holders = subprocess.run(["lsof", "-t", args.port], capture_output=True, text=True).stdout.split()
    if holders:
        sys.exit("%s is held by pid %s: nothing opened" % (args.port, ", ".join(holders)))
    if not os.path.exists(args.port):
        sys.exit("%s does not exist (the debug probe is not connected?)" % args.port)

    stop_file = args.log + ".stop"
    if os.path.exists(stop_file):
        os.remove(stop_file)
    alive = [True]

    def end(signum, frame):                      # noqa: ARG001
        alive[0] = False

    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    ser = serial.Serial(args.port, args.baud, timeout=0.05, write_timeout=1)
    t0 = time.monotonic()
    received = 0
    pending = b""
    with open(args.log, "a", encoding="utf-8", errors="replace") as fp:
        fp.write("\n[%s] ==== kf-serial-log: open %s @ %d (sending nothing) ====\n" % (now(), args.port, args.baud))
        fp.flush()
        while alive[0] and time.monotonic() - t0 < args.seconds and not os.path.exists(stop_file):
            try:
                data = ser.read(4096)            # never ser.in_wait: a link that died would spin here
            except serial.SerialException as exc:
                # the probe's USB went away (it did on 2026-12-07 and 12-08): say so, where the log ends
                fp.write("[%s] ==== kf-serial-log: the port failed (%s) ====\n" % (now(), exc))
                fp.flush()
                ser.close()
                print("kf-serial-log: the port failed after %.0f s, %d bytes: %s" % (
                    time.monotonic() - t0, received, exc))
                return 1
            if not data:
                continue
            received += len(data)
            pending += data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            *lines, pending = pending.split(b"\n")
            for line in lines:
                fp.write("[%s] %s\n" % (now(), line.rstrip(b"\t ").decode("utf-8", "replace")))
                # one flush per line: the log is complete up to the last line when the box is looked at meanwhile
                fp.flush()
        if pending.strip():
            fp.write("[%s] %s\n" % (now(), pending.rstrip(b"\t ").decode("utf-8", "replace")))
        fp.write("[%s] ==== kf-serial-log: closed after %.0f s, %d bytes ====\n" % (
            now(), time.monotonic() - t0, received))
    ser.close()
    print("kf-serial-log: %s, %.0f s, %d bytes%s" % (args.log, time.monotonic() - t0, received,
          " (stop file)" if os.path.exists(stop_file) else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
