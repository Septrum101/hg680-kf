#!/usr/bin/env python3
"""Check that what git would publish carries nothing private: exit status 0 = clean, 1 = do not push.

usage: publish_check.py            check the files git would track; say what was read and what was found
       publish_check.py --list     only list those files (the tracked ones plus what .gitignore lets through)
       publish_check.py --quiet    the findings and the verdict only

The files are the ones `git ls-files --cached --others --exclude-standard` names here.  Before there is
a repository, .gitignore is read by a throwaway one in a temporary directory.

The private values are read where they live and never printed: this box's five items of the deviceinfo
partition (work/emmc-backup/p_deviceinfo.bin) and -- in the research folder, not published since
2026-12-10 -- the values of iptv-credentials.txt, the box identity (launcher-session/box.json) and the
account's tokens (launcher-session/session.json).  A source
that is missing is skipped and named in the output.  Files are read as bytes, so binaries are covered.

A value of six characters or more is looked for anywhere in a file (whatever its case), a shorter one
only as a whole word; values under four characters are not looked for.  The MAC is looked for in every
way of writing six bytes that a source file or an image could hold: with colons, without separators,
dashed, spaced, as a C array, as \\xNN and %NN escapes, as decimal octets, base64, and as the bytes
themselves (either byte order).  Also reported: a private key in PEM form, a file whose name says
password or key, a file of 50 MB or more (GitHub refuses 100 MB).

The root password is not looked for: since 2026-12-10 it is the slim image's default, which is public
(tools/mainline/kf-default-password.txt, said in the release's readme).
"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESEARCH = os.path.join(ROOT, "\u7814\u7a76\u8d44\u6599")     # the research folder (ignored by git): the IPTV account and
                                                             # the launcher's identity live there since 2026-12-10
ITEMS = ("mac", "stbid", "deviceid", "devicetype", "devicemodel", "hardwareversion", "cmei", "authkey",
         "productdate", "modulevendor")                 # the vendor's names, item n at n * 0x60
# what differs between two boxes of this model: the model, its hardware version and the production
# month are the same on every HG680-KF, so a hit on them would only be noise
OWN_ITEMS = ("mac", "stbid", "deviceid", "cmei", "authkey")
ACCOUNT_KEYS = ("custId", "spToken", "spTokenPrevious", "uid", "abilityString")   # session.json, top level
TMS_KEYS = ("token", "userId", "accountId", "password")                          # session.json, "tms"
PEM = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")
SECRET_NAME = re.compile(r"(?i)(^|/)(root_password\.txt|iptv-credentials\.txt|box\.json|session\.json|"
                         r"\.env(\..*)?|[^/]*\.(pem|key|p12|pfx|jks))$")
WORD_CHAR = re.compile(rb"[0-9A-Za-z_.-]")
BIG = 50 * 1000 * 1000


def git_files():
    """The files git would track: the tracked ones plus the untracked ones that .gitignore lets through."""
    cmd = ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    p = subprocess.run(["git"] + cmd, cwd=ROOT, capture_output=True)
    if p.returncode != 0:            # no repository here (yet): a throwaway one reads .gitignore
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            p = subprocess.run(["git", "--git-dir", os.path.join(tmp, ".git"), "--work-tree", ROOT] + cmd,
                               cwd=ROOT, capture_output=True)
    if p.returncode != 0:
        sys.exit("git: %s" % p.stderr.decode(errors="replace").strip())
    return sorted(x.decode("utf-8", "surrogateescape") for x in p.stdout.split(b"\0") if x)


class Values:
    """The private values as (label, text, whole word only); the text is never printed."""

    def __init__(self):
        self.items = []
        self.read = 0
        self.skipped = []

    def add(self, label, text, whole=False, raw=False):
        """`raw`: the value is bytes (a file may hold them as they are); it is looked for as it is,
        not lower-cased with the file"""
        text = bytes(text).strip() if isinstance(text, (bytes, bytearray)) else str(text).strip()
        if len(text) >= 6:
            self.items.append((label, text, whole, raw))
        elif len(text) >= 4:                                   # a short user name or password, as a word
            self.items.append((label, text, True, raw))
        # shorter ones are not looked for: the platform's own three-letter defaults are also words of
        # everyday use here (a package name)

    def source(self, path, load):
        """read `path` with `load(file object)`, or name it as missing"""
        if not os.path.exists(path):
            self.skipped.append(os.path.relpath(path, ROOT))
            return
        with open(path, "rb") as f:
            load(f)
        self.read += 1

    def fragments(self, label, text):
        # the start of the authkey is the same on every box ("00010001"), so the first cut is taken at 8
        for part, name in ((text[8:16], "start"), (text[-8:], "end")):
            if len(part) == 8 and re.fullmatch(r"[0-9A-Za-z]+", part):
                self.items.append((label + " (" + name + ")", part, False, False))


def collect():
    v = Values()

    def deviceinfo(f):
        img = f.read(0x60 * len(ITEMS))
        for n, name in enumerate(ITEMS):
            if name not in OWN_ITEMS:
                continue
            item = img[n * 0x60:(n + 1) * 0x60].split(b"\0")[0].decode("utf-8", "replace").strip()
            if name == "mac":
                for form in (item, item.lower(), item.replace(":", ""), item.replace(":", "-"),
                             " ".join(item.split(":"))):
                    v.add("deviceinfo mac", form)
                # The same six bytes written in other ways (2026-12-10: install.py held them as a
                # Python byte string, `\xNN` escapes, and none of the forms above saw it)
                o = [int(x, 16) for x in item.split(":")]
                if len(o) == 6:
                    v.add("deviceinfo mac (as bytes)", bytes(o), raw=True)
                    v.add("deviceinfo mac (as bytes, the other way round)", bytes(o[::-1]), raw=True)
                    v.add("deviceinfo mac (\\xNN)", "".join("\\x%02x" % b for b in o))
                    v.add("deviceinfo mac (decimal octets)", ".".join(str(b) for b in o))
                    v.add("deviceinfo mac (C array)", "".join("0x%02x, " % b for b in o))
                    v.add("deviceinfo mac (%NN)", "".join("%%%02x" % b for b in o))
                    v.add("deviceinfo mac (base64)", base64.b64encode(bytes(o)).decode("ascii"))
            else:
                v.add("deviceinfo " + name, item)
                v.fragments("deviceinfo " + name, item)

    def credentials(f):
        # "<label> = <value>" lines; a `check` line's right-hand side is a URL and an expected answer
        for n, line in enumerate(f.read().decode("utf-8", "replace").splitlines(), 1):
            if "=" not in line or line.lstrip().startswith("#"):
                continue
            label = re.split(r"==|=", line, 1)[0].strip()
            if label == "check":
                continue
            for tok in re.split(r"[\s/,():]+", re.split(r"==|=", line)[-1]):
                if re.fullmatch(r"[0-9A-Za-z@._-]{3,}", tok):
                    v.add("credentials line %d (%s)" % (n, label[:40]), tok)

    def box(f):
        for k, item in json.load(f).items():
            v.add("box.json " + k, item)

    def session(f):
        s = json.load(f)
        for k in ACCOUNT_KEYS:
            v.add("session.json " + k, s.get(k) or "")
        for k in TMS_KEYS:                                     # its state and template ids are not private
            v.add("session.json tms." + k, (s.get("tms") or {}).get(k) or "")

    v.source(os.path.join(ROOT, "work/emmc-backup/p_deviceinfo.bin"), deviceinfo)
    v.source(os.path.join(RESEARCH, "iptv-credentials.txt"), credentials)
    v.source(os.path.join(RESEARCH, "launcher-session", "box.json"), box)
    v.source(os.path.join(RESEARCH, "launcher-session", "session.json"), session)
    return v


def scan(files, values):
    """-> findings (file, line, what); the value itself is never among them."""
    findings = []
    for rel in files:
        try:
            with open(os.path.join(ROOT, rel), "rb") as f:
                data = f.read()
        except OSError as e:
            findings.append((rel, 0, "unreadable: %s" % e.strerror))
            continue
        if SECRET_NAME.search(rel):
            findings.append((rel, 0, "the name says password or key"))
        if len(data) >= BIG:
            findings.append((rel, 0, "%d MB: GitHub takes up to 100 MB per file" % round(len(data) / 1e6)))
        m = PEM.search(data)
        if m:
            findings.append((rel, data.count(b"\n", 0, m.start()) + 1, "a private key in PEM form"))
        low = data.lower()
        for label, text, whole, raw in values.items:
            if raw:
                needle = text
                hay = data
            else:
                needle = text.lower().encode("utf-8", "replace")
                hay = low
            i = hay.find(needle)
            while i >= 0:
                if not whole:
                    break
                before = data[i - 1:i] if i else b""
                after = data[i + len(needle):i + len(needle) + 1]
                if not WORD_CHAR.match(before) and not WORD_CHAR.match(after):
                    break
                i = hay.find(needle, i + 1)
            if i >= 0:
                findings.append((rel, data.count(b"\n", 0, i) + 1, label))
    return findings


def main():
    argv = sys.argv[1:]
    if argv not in ([], ["--list"], ["--quiet"]):
        sys.exit(__doc__)
    files = git_files()
    if argv == ["--list"]:
        print("\n".join(files))
        return 0
    values = collect()
    findings = scan(files, values)
    if not argv:
        size = sum(os.path.getsize(os.path.join(ROOT, f)) for f in files if os.path.isfile(os.path.join(ROOT, f)))
        groups = {}
        for f in files:
            groups[f.split("/")[0]] = groups.get(f.split("/")[0], 0) + 1
        print("%d files, %.2f MB, that git would publish: %s" % (
            len(files), size / 1e6, ", ".join("%s %d" % kv for kv in sorted(groups.items()))))
        print("private values compared: %d, from %d of the 4 sources (the backup and the research folder)%s" % (
            len(values.items), values.read,
            (" (not here: %s)" % ", ".join(values.skipped)) if values.skipped else ""))
    for rel, line, what in findings:
        print("%s:%d: %s" % (rel, line, what))
    print("FAIL: %d finding%s, do not push" % (len(findings), "" if len(findings) == 1 else "s") if findings
          else "CLEAN: nothing private among the files git would publish")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
