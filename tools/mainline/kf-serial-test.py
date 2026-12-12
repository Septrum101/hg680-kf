#!/usr/bin/env python3
"""Are both directions of the box's serial console alive?  Run this before anything that needs
the console (a RAM boot, the kernel dry run, kernel --write).

    python3 tools/mainline/kf-serial-test.py --box root@<the box's address> [--port /dev/cu.usbmodemLU_2022_88881]

On 2026-12-07 the DAPLink's USB went away for a moment while a RAM boot's breaker was sending
Ctrl+C; from then on the box's output still arrived on the Mac, but nothing written on the Mac
reached the box.  So three checks:

  1. box -> Mac   `echo kf-serial-test-1 > /dev/console` over ssh must arrive on the Mac
  2. Mac -> box   with the console's getty stopped and ttyAMA0 read raw on the box
                  (kf-rxtest.sh), three lines written on the Mac must arrive there byte for byte
  3. Mac -> box   one Enter written on the Mac must bring the getty's `login:` back

The Enter goes to the getty of the running Debian system only: the tool refuses when the box
does not answer ssh as the Debian system (never an Enter to U-Boot), and when another program
holds the port (looked up right before the port is opened).
Exit status 0 when all three hold.  The box is the Debian system reached over ssh at --box
(root@<the box's address>; no address has a default, 2026-12-10: until then the author's network was).  Log: work/uart/serial-test-<date>.log
"""

import argparse
import datetime
import os
import subprocess
import sys
import time

import serial

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", ""]     # the box: --box of main()


def box(command, check=True, timeout=60):
    r = subprocess.run(SSH + [command], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        sys.exit("the box did not run `%s`: %s" % (command, r.stderr.strip()))
    return r.stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--box", required=True, help="the box's Debian system over ssh: root@<the box's address>")
    a = ap.parse_args()
    if "@" not in a.box or a.box.startswith("@") or " " in a.box:
        ap.error("--box is root@<the box's address>, for example root@192.168.1.20")
    global SSH
    SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", a.box]   # box() and the upload below read it
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    os.makedirs(os.path.join(root, "work", "uart"), exist_ok=True)
    log = os.path.join(root, "work", "uart", "serial-test-%s.log" %
                       datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))

    # Who else has the port: looked up here, right before it is opened.
    holders = subprocess.run(["lsof", "-t", a.port], capture_output=True, text=True).stdout.split()
    if holders:
        sys.exit("another program holds %s (pid %s): stopped" % (a.port, " ".join(holders)))
    # Only the running Debian system gets an Enter.
    state = box("uname -r; . /etc/os-release; echo $ID; systemctl is-active serial-getty@ttyAMA0.service; "
                "uptime -p").split("\n")
    kernel, os_id, getty = state[0], state[1], state[2]
    if os_id != "debian" or "hg680kf" not in kernel:
        sys.exit("not the Debian system on the box (kernel %s, %s): no Enter is sent" % (kernel, os_id))
    print("box: kernel %s, console getty %s, up %s" % (kernel, getty, " ".join(state[3:])))
    with open(os.path.join(here, "kf-rxtest.sh"), "rb") as fh:		# the raw reader, into /run
        subprocess.run(SSH + ["cat >/run/kf-rxtest.sh"], stdin=fh, check=True, timeout=30)

    fp = open(log, "w", encoding="utf-8", errors="replace")

    def stamp():
        return datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]

    def note(line):
        fp.write("[%s] %s\n" % (stamp(), line))
        fp.flush()

    ser = serial.Serial(a.port, a.baud, timeout=0.2, write_timeout=1)
    ok = False
    try:
        note("open %s @ %d" % (a.port, a.baud))

        def collect(seconds):				# everything that arrives in that time
            got = ""
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                chunk = ser.read(4096)
                if chunk:
                    text = chunk.decode("utf-8", "replace")
                    note("<<< %r" % text)
                    got += text
            return got

        def send(data):
            ser.write(data)
            ser.flush()
            note(">>> %r" % data)

        collect(1)					# what was waiting

        # 1. box -> Mac
        box("echo kf-serial-test-1 > /dev/console")
        got = collect(3)
        one = "kf-serial-test-1" in got
        print("1. box -> Mac (/dev/console over ssh): %s" % ("arrives on the Mac" if one else "NOTHING ARRIVED: %r" % got))

        # 2. Mac -> box, raw: the reader runs 14 s on the box, the getty is stopped meanwhile
        box("setsid nohup sh /run/kf-rxtest.sh 14 >/run/kf-rxtest.out 2>&1 </dev/null &")
        time.sleep(3)
        for _ in range(3):
            send(b"abc\r\n")
            time.sleep(1)
        time.sleep(13)
        raw = box("cat /run/kf-rxtest.out").strip().replace("BOX raw receive", "received").replace("\n", " | ")
        two = ("received in 14 s: 15 bytes" in raw and "a b c \\r \\n a b c \\r \\n a b c \\r \\n" in raw)

        # 3. Mac -> box, the getty (started again at the end of kf-rxtest.sh)
        time.sleep(2)
        collect(0.5)
        send(b"\r")
        got = collect(4)
        three = "login:" in got
        print("2. Mac -> box (raw on ttyAMA0): %s" % raw)
        print("3. Mac -> box (one Enter brings the getty's prompt): %s" %
              ("login: seen" if three else "NO login: %r" % got))
        ok = one and two and three
    finally:
        ser.close()
        note("close")
        fp.close()
    getty = box("systemctl is-active serial-getty@ttyAMA0.service").strip()
    print("console getty afterwards: %s; log %s" % (getty, log))
    print("both directions work" if ok else "NOT both directions: no RAM boot, no dry run, no kernel write")
    sys.exit(0 if ok and getty == "active" else 1)


if __name__ == "__main__":
    main()
