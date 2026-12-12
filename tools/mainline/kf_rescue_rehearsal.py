#!/usr/bin/env python3
"""Rehearsal of the HG680-KF rescue system's web page: everything the page can do to the eMMC,
done to other devices.

    python3 kf_rescue_rehearsal.py --base URL --uImage FILE --ext4 FILE [--serve HOST:PORT]
                                   [--chroot DIR] [--mount-tests] [--skip url] [--evidence FILE]

HTTP only -- what the browser does, with urllib: the page, the status, one command; a uImage
uploaded in slices and staged, then flashed to the kfboot target and read back; an ext4 image
written to the root target slice by slice and verified whole; wrong inputs refused (out of
order, a bad name, another sha256 than told, not an ext4 image); downloads the box does
itself (url: and gzip-url:, served by --serve from the directory of --uImage and --ext4); what the
page refuses before a fresh install even starts (the install job itself, against a loop disk, is
rehearsed by tools/mainline/kf_rescue_install_rehearsal.sh).

The targets are whatever KF_RESCUE_CONF names for the httpd in question: files in the build
container (--chroot DIR starts the image's own httpd in that extracted root), /dev/ram0 and
/dev/ram1 on the box while a test run points the page at them.  The rehearsal writes its kfboot
and root targets over, so it asks first what the page may write and stops before anything is
written when that is not RAM disks (/dev/ramN) on the box, or files in the chroot: the real
page names partitions of the eMMC.  --mount-tests mounts the
root target, writes a password into its /etc/shadow and unmounts it again (needs /proc and
block devices: the box).  Exit status 0 when every check passed; --evidence keeps what was
checked.
"""

import argparse
import functools
import gzip
import hashlib
import http.server
import json
import os
import re
import shutil
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SLICE = 8 * 1024 * 1024
ROOT = "/mnt/root"
DEVICES = ("KFBOOT", "ROOT", "RECOVERY", "MISC", "BOOTARGS", "DISK")     # the conf's paths to things written


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def unsafe_targets(named, chroot):
    """Of {name: path} -- what the page's httpd may write -- those the rehearsal must not run
    against: on the box only RAM disks are allowed (/dev/ramN), in the chroot anything but a
    device (/dev/null excepted).  The real page names partitions of the eMMC: run against it,
    the rehearsal writes kfboot and the root filesystem over."""
    bad = []
    for name, path in named.items():
        if re.fullmatch(r"/dev/ram\d+", path or ""):
            continue
        if chroot and (path or "").startswith("/dev/") and path != "/dev/null":
            bad.append("%s=%s" % (name, path))
        elif not chroot:
            bad.append("%s=%s" % (name, path))
    return bad


def start_httpd(root, port, more_env=None):
    """os.chroot + the image's own httpd in it (the container has no chroot binary): (pid, what went wrong).
    more_env: environment of that httpd besides its configuration file -- what its CGI scripts get."""
    env = dict(KF_RESCUE_CONF="/etc/kf-rescue-test.conf", PATH="/bin")
    env.update(more_env or {})
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                      # the httpd: keeps running after the rehearsal
        try:
            os.close(r)
            os.setsid()
            os.chroot(root)
            os.chdir("/")
            os.execve("/bin/busybox", ["/bin/busybox", "httpd", "-f", "-p", str(port), "-h", "/www"], env)
        except BaseException as exc:
            os.write(w, repr(exc).encode())
        os._exit(127)
    os.close(w)
    return pid, os.read(r, 400).decode()


class Rehearsal:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.bad = 0
        self.lines = []

    def note(self, text):
        print(text, flush=True)
        self.lines.append(text)

    def check(self, name, ok, detail=""):
        if not ok:
            self.bad += 1
        self.note("%-4s %s%s" % ("ok" if ok else "FAIL", name, (": " + str(detail)[:400]) if detail else ""))
        return ok

    def api(self, path, body=None, timeout=600):
        req = urllib.request.Request(self.base + "/" + path.lstrip("/"), data=body,
                                     method="POST" if body is not None else "GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers, r.read()

    def j(self, path, body=None, timeout=600):
        status, head, data = self.api(path, body, timeout)
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError:
            raise SystemExit("%s answered %r, not JSON" % (path, data[:200]))

    def job(self, path, timeout=1800):
        """Start a flash job, wait for its end: (exit code, log)."""
        started = self.j(path)
        if not (started.get("ok") and started.get("started")):
            return None, "not started: %s" % started
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            s = self.j("cgi-bin/job")
            if not s["running"]:
                return s["exit"], s["log"]
            time.sleep(0.5)
        raise SystemExit("the job did not end within %d s" % timeout)

    def run(self, cmd):
        return self.j("cgi-bin/run", cmd.encode("utf-8")).get("output", "")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="http://host:port of the page")
    ap.add_argument("--uimage", required=True, help="a real uImage for the kfboot target")
    ap.add_argument("--ext4", required=True, help="an ext4 (ext2) image for the root target")
    ap.add_argument("--serve", help="HOST:PORT: an HTTP server for the box's own downloads")
    ap.add_argument("--chroot", help="start the image's own httpd in this extracted root (the build container)")
    ap.add_argument("--port", type=int, default=18080, help="the httpd's port inside --chroot")
    ap.add_argument("--mount-tests", action="store_true", help="mount, passwd, umount on the root target")
    ap.add_argument("--skip", action="append", default=[], choices=["url"],
                    help="leave a group out (url: the box's downloads, when this Mac cannot be reached)")
    ap.add_argument("--evidence", help="write everything that was checked to this file")
    args = ap.parse_args()

    r = Rehearsal(args.base)
    httpd = server = None
    try:
        if args.chroot:
            httpd, err = start_httpd(args.chroot, args.port)
            time.sleep(1)
            if err or os.waitpid(httpd, os.WNOHANG)[0]:
                raise SystemExit("the httpd in the chroot did not start: %s" % err)
        if args.serve and "url" not in args.skip:
            host, port = args.serve.rsplit(":", 1)
            serve_dir = os.path.dirname(os.path.abspath(args.uimage))
            ext_copy = os.path.join(serve_dir, os.path.basename(args.ext4))
            if os.path.abspath(args.ext4) != os.path.abspath(ext_copy):
                shutil.copyfile(args.ext4, ext_copy)          # one directory is served: that of the uImage
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=serve_dir)
            server = http.server.ThreadingHTTPServer((host, int(port)), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url_base = "http://%s:%s/" % (args.serve.split(":")[0], port)
            r.note("downloads are served from %s at %s" % (serve_dir, url_base))

        # ---- the page, the status, a command
        status, head, page = r.api("index.html")
        r.check("the page comes as UTF-8 HTML", status == 200 and "text/html" in head.get("Content-Type", "")
                and "救援系统" in page.decode("utf-8"), head.get("Content-Type"))
        # The address init prints has no index.html in it.  (2026-12-08 21:22, the first rehearsal on
        # the box: that address answered 404.  BusyBox 1.37's httpd appends index.html to a directory
        # URL, cuts it off again for check_user_passwd(), and puts it back only in a build with
        # basic authentication -- CGI without it serves "/" as not found.)
        try:
            status, head, page = r.api("")
            root_why = head.get("Content-Type")
            root_ok = status == 200 and "text/html" in root_why and "救援系统" in page.decode("utf-8")
        except urllib.error.HTTPError as exc:
            root_ok, root_why = False, "HTTP %d for the address init prints" % exc.code
        r.check("the page at the address init prints (no index.html in the URL)", root_ok, root_why)
        s = r.j("cgi-bin/status")
        r.check("status answers JSON: the version line, the targets", s.get("ok") is True and s.get("version", "").startswith("KF-RESCUE")
                and s.get("targets", {}).get("kfboot"), json.dumps(s, ensure_ascii=False)[:300])
        if not args.chroot:
            r.check("status: the partition table of the kernel's command line", "64M(kfboot),-(root)" in s.get("parts", ""), str(s.get("parts"))[:200])
        r.check("the eMMC is writable for this httpd", s.get("emmc_ro") in (0, "0"), str(s.get("emmc_ro")))
        r.target_root = s.get("targets", {}).get("root", "/dev/UNKNOWN")
        r.misc = "/dev/UNKNOWN"
        conf = {}
        for line in r.run("cat ${KF_RESCUE_CONF:-/etc/kf-rescue.conf}").split("\n"):
            m = re.match(r"^([A-Z_]+)=(.*)$", line)
            if m:
                conf[m.group(1)] = m.group(2).strip().strip("'\"")
        r.misc = conf.get("MISC", r.misc)
        # ---- what this page may write, before anything is written.  (2026-12-08: until now nothing
        # asked -- on the box a test run's second httpd that fails to take the port leaves the real
        # page answering, and the rehearsal would have gone on to write kfboot and the root.)
        named = dict((k, v) for k, v in conf.items() if k in DEVICES)
        targets = s.get("targets", {})
        named.update(("status:" + k, v) for k, v in targets.items())
        missing = [k for k in ("KFBOOT", "ROOT", "MISC") if not conf.get(k)] + \
                  [k for k in ("kfboot", "root") if not targets.get(k)]
        bad = unsafe_targets(named, args.chroot)
        if missing or bad:
            raise SystemExit("REFUSED, nothing has been written: %s%s -- the page's targets have to be RAM disks "
                             "(/dev/ramN) on the box, files in the chroot; never the real partitions"
                             % (("not named: %s" % ", ".join(missing)) if missing else "",
                                ("; not allowed: %s" % ", ".join(bad)) if bad else ""))
        r.check("the page's targets are %s, not the eMMC's partitions" % (
            "RAM disks" if not args.chroot else "files in the chroot"),
            " ".join("%s=%s" % kv for kv in sorted(named.items())))
        out = r.run("echo hello from the shell; id -u; echo $((4000000000 + 777))")
        r.check("run: output, root, 64-bit shell arithmetic", out == "hello from the shell\n0\n4000000777\n[exit 0]", repr(out))
        # Output with what a JSON string has to escape (2026-12-09: the first version of json_of left `"`,
        # `\` and a tab as they were, and the answer was not JSON any more as soon as one of them was in an
        # output -- `fw_printenv` prints ## Error: "name" not defined).  The function itself is tried on
        # thousands of inputs by work/mainline/evidence/rescue/json-of-test.py; this is the way through
        # httpd and the CGI script.  Expected: a quote and a backslash escaped, a tab, ESC, backspace,
        # form feed and vertical tab as their characters, a truncated UTF-8 sequence dropped, a CR dropped.
        try:
            out = r.run(r"""printf 'a"b\na\\b\nx\ty\n\033[31m\010\014\013\n\303\251\340\344\270\255\177\r\n'""")
        except SystemExit as exc:
            out = "SystemExit: %s" % exc
        r.check("run: a quote, a backslash, a tab, control characters, UTF-8 and a byte that is not UTF-8 come "
                "through the answer as they should", out == "a\"b\na\\b\nx\ty\n\x1b[31m\x08\x0c\x0b\n"
                "\u00e9\u4e2d\x7f\n[exit 0]", repr(out))
        try:
            out = r.run("fw_printenv no_such_variable")
        except SystemExit as exc:
            out = "SystemExit: %s" % exc
        r.check("run: what fw_printenv says of a variable there is not (with quotes) is a JSON answer",
                out.endswith("]") and re.search(r"\[exit \d+\]$", out) is not None
                and ("## Error:" not in out or '## Error: "no_such_variable" not defined' in out), repr(out))
        # fw_printenv locks /var/lock/fw_printenv.lock: the directory has to be in the image
        # (2026-12-08 21:22 on the box: "Error opening lock file", nothing of the environment)
        env = r.api("cgi-bin/env")[2].decode("utf-8", "replace")
        r.check("the U-Boot environment reads" + ("" if not args.chroot else " (as far as the chroot goes)"),
                "Error opening lock file" not in env and "the environment as it is" in env
                and (args.chroot or "bootcmd=" in env), env[:200])

        # ---- kfboot: staged upload in slices
        data = open(args.uimage, "rb").read()
        whole = sha256(data)
        offset = 0
        while offset < len(data) and offset >= 0:
            part = data[offset:offset + SLICE]
            a = r.j("cgi-bin/upload?target=kfboot&name=uImage&offset=%d" % offset, part)
            if not (a.get("ok") and a.get("sha256") == sha256(part) and a.get("size") == offset + len(part)):
                r.check("upload slice at %d" % offset, False, str(a)[:200])
                offset = -1
                break
            offset += len(part)
        if offset == len(data):
            r.check("uImage uploaded in %d slices, every slice's sha256 as sent" % ((len(data) + SLICE - 1) // SLICE), True)
        a = r.j("cgi-bin/upload?target=kfboot&name=uImage&offset=999", b"12345678")
        r.check("an out-of-order slice is refused", a.get("ok") is False and "out of order" in a.get("error", ""), str(a)[:160])
        a = r.j("cgi-bin/upload?target=kfboot&name=..%2Fetc%2Fpasswd&offset=0", b"x")
        r.check("a staged name with a path is refused", a.get("ok") is False, str(a)[:160])
        a = r.j("cgi-bin/flash?target=fastboot&source=stage:uImage")
        r.check("a target that is not kfboot or root is refused", a.get("ok") is False, str(a)[:160])
        code, log = r.job("cgi-bin/flash?target=kfboot&source=stage:uImage&sha256=%s" % ("0" * 64))
        r.check("a staged file with another sha256 than told is refused, nothing written",
                code not in (0, "0", None) and "nothing was written" in log, log[-200:])
        s = r.j("cgi-bin/status")
        r.check("kfboot not a valid uImage after the refused job", not s["kfboot"].get("valid"), str(s["kfboot"])[:160])
        a = r.j("cgi-bin/flash?target=kfboot&source=stage:uImage")
        r.check("the staged file is gone once a job took it", a.get("ok") is False and "nothing is staged" in a.get("error", ""), str(a)[:160])

        # upload again, then flash for real
        offset = 0
        while offset < len(data):
            part = data[offset:offset + SLICE]
            r.j("cgi-bin/upload?target=kfboot&name=uImage&offset=%d" % offset, part)
            offset += len(part)
        code, log = r.job("cgi-bin/flash?target=kfboot&source=stage:uImage&sha256=%s&label=%s" % (
            whole, urllib.parse.quote(os.path.basename(args.uimage))))
        r.check("kfboot: staged uImage written and read back identical",
                code in (0, "0") and "done: kfboot holds the image" in log and whole in log, log[-300:])
        j = r.j("cgi-bin/job")
        r.check("job says which target it wrote (the page shows a job it follows on that page)",
                j.get("target") == "kfboot" and j.get("name") == os.path.basename(args.uimage), str(j)[:160])
        s = r.j("cgi-bin/status")
        r.check("status: kfboot is the uImage, read back with its sha256", s["kfboot"].get("valid")
                and s["kfboot"].get("sha256") == whole and s["kfboot"].get("size") == len(data), str(s["kfboot"])[:200])
        status, head, dump = r.api("cgi-bin/dump?part=kfboot")
        r.check("dump of kfboot is the uImage, byte for byte", int(head.get("Content-Length", -1)) == len(data)
                and sha256(dump) == whole, "%d bytes, content-length %s" % (len(dump), head.get("Content-Length")))
        v = r.j("cgi-bin/verify?target=kfboot&size=%d" % len(data))
        r.check("verify of kfboot", v.get("sha256") == whole, str(v)[:160])

        # ---- a partition by its name in the kernel's table (2026-12-09: the page's backup list saves
        # every partition).  In the chroot the stage made the stock ones as files under DISK
        # (/work/diskp1 ...); on the box a test run's DISK is a RAM disk without partitions, so there
        # the name is resolved the same way and the device it names is missing -- and the real eMMC is
        # never read by this rehearsal.
        out = r.run(". /usr/lib/kf-rescue/common.sh; for p in fastboot bootargs trustedcore root kfboot recovery "
                    "nope '../x'; do part_dev $p || echo none; done")
        want = "".join("%s\n" % d for d in (
            "/work/diskp1", "/work/diskp2", "/work/diskp17", "/work/root.img", "/work/kfboot.img", "/work/recovery.img",
            "none", "none")) if args.chroot else "".join("%s\n" % d for d in (
            "/dev/ram0p1", "/dev/ram0p2", "/dev/ram0p17", "/dev/ram1", "/dev/ram0", "/dev/ram2", "none", "none"))
        r.check("part_dev: stock partitions by their place in the table, kfboot / root / recovery as the conf names them",
                out == want + "[exit 0]", repr(out))
        if args.chroot:
            r.run("echo bootloader | dd of=/work/diskp1 bs=64 conv=notrunc 2>/dev/null")   # a mark; the size stays
            status, head, dump = r.api("cgi-bin/dump?part=fastboot")
            mark = b"bootloader\n"
            r.check("dump of a stock partition by its name: the whole partition",
                    status == 200 and int(head.get("Content-Length", -1)) == 2 * 1048576
                    and dump.startswith(mark) and dump[len(mark):] == b"\0" * (2 * 1048576 - len(mark)),
                    "%d bytes, content-length %s, starts %r" % (len(dump), head.get("Content-Length"), dump[:12]))
            status, head, dump = r.api("cgi-bin/dump?part=bootargs")
            r.check("dump of the first 512 KiB partition of the table (p2)",
                    int(head.get("Content-Length", -1)) == 512 * 1024 and dump == b"\0" * (512 * 1024),
                    "%d bytes" % len(dump))
            status, head, dump = r.api("cgi-bin/dump?part=recovery")
            r.check("dump of recovery: the conf's device, not p4 of the table",
                    int(head.get("Content-Length", -1)) == 64 * 1048576, "%d bytes" % len(dump))
        else:
            a = r.j("cgi-bin/dump?part=fastboot")
            r.check("dump of a stock partition on a test run: the name is resolved under the RAM disk, "
                    "which has no such partition: refused, nothing read from the eMMC",
                    a.get("ok") is False and "is missing" in a.get("error", ""), str(a)[:160])
        a = r.j("cgi-bin/dump?part=nosuchpartition")
        r.check("dump of a name that is not in the table: a JSON refusal", a.get("ok") is False
                and "unknown partition" in a.get("error", ""), str(a)[:160])
        a = r.j("cgi-bin/dump?part=..%2Fetc%2Fpasswd")
        r.check("dump of something that is not a partition name: refused", a.get("ok") is False, str(a)[:160])

        # ---- numbers over 2^31, compared as 64-bit ones (common.sh: le, lt, ge; 2026-12-10).  This
        # BusyBox's test compares 32-bit numbers: with it the root partition of a real box (7.4 GiB)
        # read as a negative size, and the page refused the first slice for it.
        out = r.run(". /usr/lib/kf-rescue/common.sh; le 8388608 7486837760 && echo a; le 4294967296 7486837760 && echo b; "
                    "le 7486837760 7486837760 && echo c; le 7486837761 7486837760 || echo d; lt 4294967295 4294967296 && echo e; "
                    "lt 5 5 || echo f; ge 7486837760 4294967296 && echo g; ge 1 4294967297 || echo h")
        r.check("le, lt, ge: a partition's size in bytes is compared as a 64-bit number",
                out == "a\nb\nc\nd\ne\nf\ng\nh\n[exit 0]", repr(out))

        # ---- the box's own Ethernet address (init, 2026-12-10).  The board file holds none, so the
        # kernel gives eth0 a random one; init puts the first item of the deviceinfo partition onto eth0
        # instead -- /work/diskp5 in the chroot, as the table names it.  box_mac reads and checks it;
        # putting it on the interface is init's ifconfig, rehearsed with the image's BusyBox by
        # work/mainline/evidence/kf-mac/udev-test.sh.
        if args.chroot:
            keep = "eth0 keeps the address the kernel gave it"

            def box_mac(name, item, want):
                r.run("dd if=/dev/zero of=/work/diskp5 bs=64 count=1 conv=notrunc 2>/dev/null")
                if item:
                    r.run("printf '%s' | dd of=/work/diskp5 bs=64 conv=notrunc 2>/dev/null" % item)
                out = r.run(". /usr/lib/kf-rescue/common.sh; box_mac 2>&1; echo \" rc=$?\"")
                r.check(name, out == want, repr(out))

            box_mac("box_mac: the first item of the deviceinfo partition, in lower case", "02:0A:0B:0C:0D:0E",
                    "02:0a:0b:0c:0d:0e\n rc=0\n[exit 0]")
            box_mac("box_mac: a partition with no address: nothing, and it says so", "",
                    "mac: the deviceinfo partition holds no address: %s\n rc=0\n[exit 0]" % keep)
            box_mac("box_mac: something that is not an address: nothing", "neither here nor there",
                    "mac: the first item of the deviceinfo partition is not an address: %s\n rc=0\n[exit 0]" % keep)
            box_mac("box_mac: an item longer than 17 characters: nothing", "02:0a:0b:0c:0d:0eX",
                    "mac: the first item of the deviceinfo partition is not an address: %s\n rc=0\n[exit 0]" % keep)
            box_mac("box_mac: a group address: nothing", "01:00:5e:00:00:01",
                    "mac: 01:00:5e:00:00:01 is a group address: %s\n rc=0\n[exit 0]" % keep)
            r.run("dd if=/dev/zero of=/work/diskp5 bs=64 count=1 conv=notrunc 2>/dev/null")      # the file as it was

        # ---- root: written slice by slice
        ext = open(args.ext4, "rb").read()
        ewhole = sha256(ext)
        a = r.j("cgi-bin/upload?target=root&offset=0", b"\xde\xad\xbe\xef" * 1024)      # no filesystem magic at 1080
        r.check("root: a first slice that is not an ext4 image is refused, nothing written", a.get("ok") is False
                and "nothing was written" in a.get("error", ""), str(a)[:200])
        a = r.j("cgi-bin/upload?target=root&offset=123", b"\x00" * 4096)
        r.check("root: an offset that is not a multiple of 4096 is refused", a.get("ok") is False, str(a)[:160])
        offset = 0
        while offset < len(ext) and offset >= 0:
            part = ext[offset:offset + SLICE]
            a = r.j("cgi-bin/upload?target=root&offset=%d" % offset, part)
            mine = sha256(part)
            if not (a.get("ok") and a.get("sha256") == mine and a.get("readback") == mine):
                r.check("root slice at %d" % offset, False, str(a)[:240])
                offset = -1
                break
            offset += len(part)
        r.check("root: ext4 image written in %d slices, each read back as sent" % ((len(ext) + SLICE - 1) // SLICE),
                offset == len(ext))
        v = r.j("cgi-bin/verify?target=root&size=%d" % len(ext))
        r.check("root: the whole image reads back with its sha256", v.get("sha256") == ewhole, str(v)[:160])
        status, head, dump = r.api("cgi-bin/dump?part=root&size=%d" % len(ext))
        r.check("dump of root is the image", sha256(dump) == ewhole, "%d bytes" % len(dump))

        # ---- downloads the box does itself
        if server is not None:
            name = urllib.parse.quote(os.path.basename(args.uimage))
            other = ("f" if whole[0] != "f" else "e") * 64
            code, log = r.job("cgi-bin/flash?target=kfboot&source=%s&sha256=%s" % (
                urllib.parse.quote("url:" + url_base + name), other), timeout=900)
            r.check("kfboot from a URL with a wrong sha256: refused before anything was written",
                    code not in (0, "0", None) and "nothing was written" in log and "not to the expected" in log, log[-240:])
            s = r.j("cgi-bin/status")
            r.check("kfboot still the uImage from before", s["kfboot"].get("sha256") == whole, str(s["kfboot"])[:160])
            code, log = r.job("cgi-bin/flash?target=kfboot&source=%s&sha256=%s" % (
                urllib.parse.quote("url:" + url_base + name), whole), timeout=900)
            r.check("kfboot from a URL: downloaded twice, written, read back",
                    code in (0, "0") and "pass 2" in log and "done: kfboot" in log and whole in log, log[-240:])
            gz = os.path.join(serve_dir, os.path.basename(args.ext4) + ".gz")
            with gzip.open(gz, "wb", compresslevel=1) as fp:
                fp.write(ext)
            code, log = r.job("cgi-bin/flash?target=root&source=%s&sha256=%s" % (
                urllib.parse.quote("gzip-url:" + url_base + urllib.parse.quote(os.path.basename(gz))), ewhole), timeout=900)
            r.check("root from a gzip URL: unpacked on the way, written, read back",
                    code in (0, "0") and "done: root" in log and ewhole in log, log[-240:])
            v = r.j("cgi-bin/verify?target=root&size=%d" % len(ext))
            r.check("root reads back as the uncompressed image", v.get("sha256") == ewhole, str(v)[:160])
        else:
            r.note("(the box's own downloads were not rehearsed: no --serve)")

        # ---- a fresh install (cgi-bin/install, usr/lib/kf-rescue/install): the files are checked and
        # what is wrong is refused before anything is mounted.  (2026-12-09.)  The job itself, on a
        # loop disk, is rehearsed by tools/mainline/kf_rescue_install_rehearsal.sh.
        s = r.j("cgi-bin/status")
        inst = s.get("install")
        # (in the build container's plain rehearsal there is no /proc, so "can" is false there)
        r.check("status: whether this system can install, and what is staged",
                isinstance(inst, dict) and isinstance(inst.get("can"), bool) and isinstance(inst.get("staged"), dict)
                and (inst["can"] or args.chroot), str(inst)[:160])
        a = r.j("cgi-bin/install")
        r.check("install without a source is refused", a.get("ok") is False and "no source" in a.get("error", ""), str(a)[:160])
        a = r.j("cgi-bin/install?source=url:https://example.com/")
        r.check("install from an https address is refused", a.get("ok") is False and "http://" in a.get("error", ""), str(a)[:160])
        a = r.j("cgi-bin/install?source=stage")
        r.check("install from staged files when none were uploaded: refused, no job started",
                a.get("ok") is False and "was not uploaded" in a.get("error", "") and not r.j("cgi-bin/job")["running"], str(a)[:160])
        a = r.j("cgi-bin/upload?target=install&name=..%2Fetc%2Fpasswd&offset=0", b"x")
        r.check("install: a file that is not one of the five is refused", a.get("ok") is False, str(a)[:160])
        a = r.j("cgi-bin/upload?target=install&name=rootfs.sha256&offset=5", b"x")
        r.check("install: a slice out of order is refused", a.get("ok") is False and "out of order" in a.get("error", ""), str(a)[:160])
        # five files whose hashes are not those SHA256SUMS-install names: the job checks and stops
        zero = "0" * 64
        fake = {"SHA256SUMS-install": "".join("%s  %s\n" % (zero, n) for n in (
                   "uImage-final", "rootfs.squashfs", "rootfs.sha256", "kf-install.sh", "kf-kernel.sh")).encode(),
                "uImage-final": data[:65536], "rootfs.squashfs": b"not a squashfs\n" * 100,
                "rootfs.sha256": ("%s  ./bin/sh\n" % zero).encode(),
                "kf-install.sh": b"#!/bin/sh\n# mentions KF_RESCUE, as the real one does\n"}
        staged = all(r.j("cgi-bin/upload?target=install&name=%s&offset=0" % name, blob).get("sha256") == sha256(blob)
                     for name, blob in fake.items())
        r.check("install: five files staged in RAM, each with the sha256 of what was sent", staged)
        a = r.j("cgi-bin/upload?target=install&name=rootfs.sha256&offset=0", b"over")
        r.check("install: a slice for offset 0 starts that file over", a.get("ok") and a.get("size") == 4, str(a)[:160])
        fake["rootfs.sha256"] = b"over"
        s = r.j("cgi-bin/status")
        got = s.get("install", {}).get("staged", {})
        r.check("status lists the staged files with their sizes", got == {n: len(b) for n, b in fake.items()}, str(got)[:300])
        if args.chroot:
            # no /proc in this container: the page cannot look at the mounts, so it starts no job here
            a = r.j("cgi-bin/install?source=stage")
            r.check("install: the job is not started where the mounts cannot be looked at",
                    a.get("ok") is False and "cannot tell" in a.get("error", ""), str(a)[:160])
        else:
            code, log = r.job("cgi-bin/install?source=stage", timeout=300)
            r.check("install: files that are not those of SHA256SUMS-install: the job stops, nothing mounted or written",
                    code not in (0, "0", None) and "uImage-final hashes to " in log and "nothing was written" in log
                    and "kf-install.sh in the chroot" not in log, log[-300:])
        r.run("rm -rf /run/kf-rescue/install")
        s = r.j("cgi-bin/status")
        r.check("install: nothing staged after the rehearsal dropped its files",
                s.get("install", {}).get("staged") == {}, str(s.get("install"))[:160])

        # ---- the bootloader message in misc (what U-Boot writes when it enters recovery)
        out = r.run(". /usr/lib/kf-rescue/common.sh; bcb_clear")
        r.check("misc with no bootloader message: nothing written", "no bootloader message, nothing to clear" in out, repr(out))
        out = r.run("echo boot-recovery | dd of=" + r.misc + " bs=512 count=1 conv=notrunc 2>/dev/null; "
                    ". /usr/lib/kf-rescue/common.sh; bcb_clear; hexdump -n 32 " + r.misc)
        r.check("misc with boot-recovery: the first 4 KiB cleared",
                "left a bootloader message (boot-recovery" in out and "misc: cleared" in out
                and "[exit 0]" in out
                and "0000000 0000 0000 0000 0000 0000 0000 0000 0000" in out, repr(out))

        # ---- the installed system
        if args.mount_tests:
            # Only the box can mount (first run 2026-12-08 21:22: three of these checks failed there,
            # two of them on the checks themselves).  The test image is an empty ext2 -- lost+found
            # and nothing else -- so it gets an /etc first, on the root target mounted read-write.
            a = r.j("cgi-bin/mount?what=root-mount")
            r.check("root target mounted read-write, to give the test filesystem an /etc",
                    a.get("ok") and "read-rw" in a.get("message", ""), str(a)[:160])
            out = r.run("mkdir -p %s/etc && printf 'root:x:0:0:root:/root:/bin/sh\\n' >%s/etc/passwd && "
                        "printf 'root:*:20000:0:99999:7:::\\n' >%s/etc/shadow; ls %s" % (ROOT, ROOT, ROOT, ROOT))
            # (the image's ls lists the directory's order, not alphabetical: lost+found came first)
            r.check("etc/passwd and etc/shadow written into the test filesystem",
                    {"etc", "lost+found"} <= set(out.split()) and "[exit 0]" in out, repr(out))
            r.j("cgi-bin/mount?what=root-umount")
            a = r.j("cgi-bin/mount?what=root-mount&ro=1")
            r.check("root target mounted read-only", a.get("ok") and "read-ro" in a.get("message", ""), str(a)[:160])
            # the mount options come from the line of the mount POINT (/proc/mounts: device, point, …)
            out = r.run("ls %s | tr '\\n' ' '; awk -v d=%s '$2 == d { print $4 }' /proc/mounts" % (ROOT, ROOT))
            r.check("the mounted filesystem lists etc and lost+found, mounted ro",
                    "lost+found" in out and "etc" in out and "ro" in out, repr(out))
            a = r.j("cgi-bin/passwd", b"never-mind")
            r.check("passwd refused on a read-only mount", a.get("ok") is False, str(a)[:160])
            r.j("cgi-bin/mount?what=root-umount")
            a = r.j("cgi-bin/mount?what=root-mount")
            r.check("root target mounted read-write", a.get("ok") and "read-rw" in a.get("message", ""), str(a)[:160])
            a = r.j("cgi-bin/passwd", b"test-password-1")
            r.check("root password written into the mounted system's shadow", a.get("ok"), str(a)[:200])
            out = r.run("cut -d: -f1-2 %s/etc/shadow | head -3; ls %s/etc/shadow*" % (ROOT, ROOT))
            r.check("shadow: root line with a $6$ hash, the backup kept",
                    "root:$6$" in out and "shadow.kf-rescue-bak" in out, repr(out[:300]))
            a = r.j("cgi-bin/mount?what=root-umount")
            r.check("root target unmounted", a.get("ok"), str(a)[:160])
            out = r.run("ls -A %s" % ROOT)
            r.check("nothing left under %s" % ROOT, out.strip() == "[exit 0]", repr(out))

        r.note("")
        r.note("%d check(s) failed" % r.bad if r.bad else "every check passed")
    finally:
        if server is not None:
            server.shutdown()
        if httpd is not None:
            try:
                os.kill(httpd, signal.SIGTERM)
                os.waitpid(httpd, 0)
            except OSError:
                pass
        if args.evidence:
            with open(args.evidence, "w", encoding="utf-8") as fp:
                fp.write("\n".join(r.lines) + "\n")
    return 1 if r.bad else 0


if __name__ == "__main__":
    sys.exit(main())
