#!/usr/bin/env python3
"""Run commands in a Debian system on the box's serial console (RAM image or installed).

    python3 tools/mainline/debshell.py --log work/uart/debshell-NN.log [--login FILE]
                                      [--diag FILE] [--cmd 'ip -br addr'] [--reboot] [--android]

Finds a root shell on the console: logs in at a login prompt (root, password from --login) or
reuses one that is already logged in, then sets a plain prompt (KF# ) so that bash's coloured
prompt does not matter, and runs the commands of --diag (default tools/mainline/diag-debian.txt,
--diag none to skip) and every --cmd, printing up to 40 output lines each.  With --reboot it ends
with `systemctl reboot` and waits for the Bootrom banner; --android then waits for Android, which
needs --adb (no address has a default, 2026-12-10: until then the author's network was).  @SERVER_IP@ in a command of --diag is this
computer.
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ramboot                                                  # noqa: E402

ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


def root_shell(port, password_file, timeout):
    """A newline until the console answers, then a shell with the KF# prompt.  A `login:` prompt
    is logged in first.  Returns whether a root shell is up."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        port.text = ""
        port.send(b"\r")
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            port.read()
            time.sleep(0.05)
        tail = ANSI.sub("", port.text).rstrip()
        if tail.endswith("login:"):
            if not password_file:
                raise SystemExit("a login prompt answered; pass --login FILE")
            ramboot.login_at_prompt(port, password_file)
            ramboot.run_line(port, "stty cols 250 rows 50", ramboot.KF_PROMPT, 30)
            return True
        if tail.endswith("#"):
            ramboot.run_line(port, "PS1='KF# '", ramboot.KF_PROMPT, 30)
            ramboot.run_line(port, "stty cols 250 rows 50", ramboot.KF_PROMPT, 30)
            return True
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--log", required=True)
    ap.add_argument("--login", metavar="FILE", help="root password file, for a login prompt")
    ap.add_argument("--diag", default=os.path.join(ramboot.HERE, "diag-debian.txt"),
                    help="file of commands to run, one per line (none to skip)")
    ap.add_argument("--cmd", action="append", default=[], help="extra command to run (repeatable)")
    ap.add_argument("--timeout", type=float, default=180, help="seconds per command")
    ap.add_argument("--reboot", action="store_true", help="finish with `systemctl reboot` and wait for the Bootrom")
    ap.add_argument("--android", action="store_true", help="after the reboot, wait for Android (adb)")
    ap.add_argument("--adb", help="the box's stock Android, A.B.C.D:5555 (needed with --android)")
    args = ap.parse_args()
    if args.android and not ramboot.adb_address(args.adb):
        raise SystemExit("--android waits for Android over adb: give its address (--adb A.B.C.D:5555)")

    commands = []
    if args.diag != "none":
        server_ip = ramboot.this_computer()     # @SERVER_IP@ in a command is this computer
        for line in open(args.diag).read().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                commands.append(line.replace("@SERVER_IP@", server_ip))
    commands += args.cmd

    port = ramboot.Port(args.port, args.baud, args.log)
    restarted = False
    try:
        time.sleep(0.5)
        if not root_shell(port, args.login, 30):
            raise SystemExit("no root shell on %s within 30 s (log: %s)" % (args.port, args.log))
        print("root shell up", flush=True)
        for cmd in commands:
            try:
                text, _ = ramboot.run_line(port, cmd, ramboot.KF_PROMPT, args.timeout)
            except TimeoutError as exc:
                text = cmd + "\n!! %s" % exc
            print("--- $ %s\n%s" % (cmd, "\n".join(ramboot.output_of(text, cmd, ramboot.KF_TAG)[:40])),
                  flush=True)
        if args.reboot:
            port.text = ""
            port.send(b"systemctl reboot\r")
            restarted = ramboot.wait_for(port, "Bootrom start", 60)
            print("systemctl reboot: %s" % ("Bootrom banner seen" if restarted else "NO Bootrom banner in 60 s"),
                  flush=True)
    finally:
        port.close()
        if args.android:
            ok = restarted and ramboot.wait_android(args.adb, 300)
            print("android back: %s" % ("yes" if ok else "not confirmed; power-cycle the box"), flush=True)


if __name__ == "__main__":
    main()
