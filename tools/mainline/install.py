#!/usr/bin/env python3
"""Install Debian 13 onto the HG680-KF's eMMC, or put the stock Android back.

    python3 tools/mainline/install.py stage           # assemble what the box downloads, with checksums
    python3 tools/mainline/install.py check           # the images, the squashfs and the scripts
    python3 tools/mainline/install.py rehearse        # both scripts against a fake eMMC in a container (development
                                                    # scripts of the research folder, not of this repository)
    python3 tools/mainline/install.py run             # boot the installer image, look, write nothing
    python3 tools/mainline/install.py run --write     # ... and install: Android gives way to Debian
    python3 tools/mainline/install.py restore         # netboot the rescue image, put Android back
    python3 tools/mainline/install.py dress           # the eMMC boot path tried on the box, Android untouched
    python3 tools/mainline/install.py kernel          # boot the installer image, say which kernel the eMMC has
    python3 tools/mainline/install.py kernel --write  # ... and put the new one there (an installed box only)
    python3 tools/mainline/install.py web             # the box in the rescue system (board key at power-on): its page
    python3 tools/mainline/install.py web --write     # ... installs Debian -- no console, no TFTP; this Mac serves the files
    python3 tools/mainline/install.py web --profile slim [--write]   # ... the slim image instead (no graphics)
    python3 tools/mainline/install.py web --profile desktop [--write] # ... the desktop image (Xfce)
    python3 tools/mainline/install.py pack --profile slim|desktop [DIR]   # a release as a directory to hand on

The dress rehearsal writes the rescue image into the empty dfx partition, reboots, and has U-Boot
read it back and start it with exactly the commands the install will store in the environment,
running no network command before: so the kernel's eMMC write path, the cold FEPHY init and the
eMMC boot path are known to work before Android's partitions are touched.  dfx is emptied again
and the box is back in Android in about six minutes.

`kernel` is for a box that has Debian on its eMMC and a new final image (tools/mainline/kf-kernel.sh):
the installer image is netbooted into RAM, so the write is done by a kernel that is known to write
the eMMC right, and the way in stays open if it goes wrong.  It puts uImage-final on the kfboot
partition and replaces /boot/uImage (the old one stays as /boot/uImage.previous), reading both
back from the eMMC; without --write it only says what is there.  2026-12-05: the first kernels
built here let the eMMC's ADMA carry data to the wrong memory when a descriptor crossed a
128 MiB address boundary, so files came out wrong (tools/mainline/build.sh, sdhci-hi3798mv320.c).

What --write does on the box, in order (tools/mainline/kf-install.sh):
  1. the installer image is netbooted into RAM through U-Boot (TFTP): nothing is read from the
     kfboot or root partitions, so this way in stays open whatever happens to them later
  2. it checks the partition sizes, a writable eMMC, the stock environment, and the checksums
     of what it downloaded; any problem stops it before the first write
  3. a write test on the unused dfx partition (8 MiB written, read back from the eMMC, the
     original content put back and checked): Android is still intact if this fails
  4. uImage-final goes to the kfboot partition (the first 64 MiB of Android's system
     partition: from here the stock Android cannot boot any more) and is read back
  5. ext4 on the root partition (everything after kfboot), the Debian files copied into it
  6. the U-Boot environment: bootcmd now loads the kernel from kfboot (the stock command is
     kept as stock_bootcmd); a reboot starts Debian from the eMMC
Back: `restore` netboots the rescue image and runs kf-restore.sh, which puts the eight
overwritten partitions back from work/emmc-backup and ends with the stock environment.

`web` needs no serial console: the box is in the rescue system of its recovery partition (the
board key held at power-on, or `kf_rescue.py enter`), this Mac serves work/mainline/stage/http
over HTTP, and the page's install job (tools/mainline/kf-rescue/usr/lib/kf-rescue/install) does
the same seven steps -- it downloads the files, hashes them against SHA256SUMS-install, mounts the
squashfs under a writable layer in RAM and runs the same kf-install.sh in a chroot.  The page alone
can do it too (its section "全新安装 Debian 13": files uploaded from the browser, or an HTTP
address).  A fresh install has new ssh host keys; root's password is the full image's
(work/mainline/out/rootfs/ROOT_PASSWORD.txt) or, with --profile slim or desktop, the image's default.

`--profile slim` and `--profile desktop` put one of the two images to give away in the stage
(work/mainline/out/rootfs-slim, out/rootfs-desktop; tools/mainline/rootfs.sh with KF_PROFILE=slim
or desktop): headless without graphics, or with Xfce 4.  In both, root's password is the image's
default (tools/mainline/kf-default-password.txt, the same on every box), marked as expired: the
first login, over ssh or on the console, asks for a new one.  Both give eth0 the box's own address
at boot (tools/mainline/kf-mac) and name themselves in /etc/kf-release.  The installer system of
`run`, `kernel`, `dress` and `restore` is the full image, logged into on the console with its
password: they take no other profile.  The two are installed through the page: the page itself
(its section for a fresh install: the five files uploaded, or an HTTP address), or `web --profile
slim|desktop --write`.  `pack` makes the directory to hand on.

No address has a default (2026-12-10: until then the author's network was).  run, kernel, dress and
restore take --box-ip (the box's address while U-Boot downloads, netmask 255.255.255.0) and --adb (the
box's stock Android; not with --at-prompt or --power-cycle, and run and kernel can also start from
Debian's console, --debian-console); web takes --rescue-ip (where the rescue system's page is).  This
computer's address is --server-ip, or what macOS reports for en1.
"""
import argparse
import binascii
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ramboot                                                  # noqa: E402

HERE = ramboot.HERE
PROJ = ramboot.PROJ
OUT = os.path.join(PROJ, "work", "mainline", "out")
BOARD = "hi3798mv320-fiberhome-hg680kf-arm64-all-2g"
REL = {v: os.path.join(OUT, BOARD + s) for v, s in (
    ("ram", "-hdmi-bt-dvfs"), ("debian", "-hdmi-bt-dvfs-debian"), ("installer", "-hdmi-bt-dvfs-installer"),
    ("final", "-hdmi-bt-dvfs-final"), ("rescue", "-hdmi-bt-dvfs-rescue"))}
BACKUP = os.path.join(PROJ, "work", "emmc-backup")
STAGE = os.path.join(PROJ, "work", "mainline", "stage")
HTTP = os.path.join(STAGE, "http")
RESTORE = os.path.join(STAGE, "restore")
ROOT_PASSWORD = os.path.join(OUT, "rootfs", "ROOT_PASSWORD.txt")
DEFAULT_PASSWORD = os.path.join(HERE, "kf-default-password.txt")     # the images to give away: public
PROFILE = "full"                     # --profile: the image worked on (out/rootfs, out/rootfs-slim, out/rootfs-desktop)
GIVEAWAY = ("slim", "desktop")       # the images to give away: the default password changed at the first login,
                                     # the box's own address from deviceinfo (kf-mac), /etc/kf-release
INSTALL_FILES = ("SHA256SUMS-install", "uImage-final", "rootfs.squashfs", "rootfs.sha256", "kf-install.sh")
DIAG_DEBIAN = os.path.join(HERE, "diag-debian.txt")
# The rehearsal scripts (rehearse-inner.sh, rehearse-check.py) are development tools and not part of the
# published repository: on 2026-12-10 they went to the research folder next to it.  script_path() looks
# there for a script of this directory that is missing here.
OTHER_TOOLS = os.path.join(PROJ, "\u7814\u7a76\u8d44\u6599", "tools", "mainline")
RESTORE_PARTS = ("bootargs", "system", "cache", "vendor", "backup", "private", "cmcc", "userdata")
# As saved in the environment, in bootargs and bootargsbak alike (check() holds this literal against
# both images: a device number was missing from it on 2026-12-05, and the dress rehearsal stopped).
STOCK_BOOTCMD = ("mmc read 0 0x8020000 0x10000 0x1000;"
                 "mmc read 0 0x1FFBFC0 0x38000 0x7800;"
                 " mmc read 0 0x3FFBFC0 0x19000 0x3C;"
                 " bootm 0x1FFBFC0 - 0x3FFC000")
# The FEPHY as U-Boot's own network code leaves it (measured 2026-12-05), written before anything
# else at a boot that runs no network command.
FEPHY_INIT_CMD = ("mw.l f8a220cc 0;mw.l f8a220d0 100010;mw.l f8a22388 1;mw.l f8a223bc 10;"
                  "mw.l f984300c 1f")
# What U-Boot runs at a boot from the eMMC (kf-install.sh stores it as kfboot_cmd; check() holds the
# script to this).  The image is read into the 32 MiB window the stock flow keeps for its kernel
# (0x1FFBFC0 up to the DTB at 0x3FFC000): from 0x053e0000 on lie the firmware's log and dump buffers
# (the stock device tree's reserved-memory) and whatever else nothing here has mapped.
KFBOOT_LBA = 0x6A000                      # 212 MiB: where 64M(kfboot) starts
KFBOOT_COUNT = 0x10000                    # sectors of 512 B: 32 MiB, whatever the image's size
KFBOOT_MAX = KFBOOT_COUNT * 512 - 64      # bytes of image that fit behind the 64-byte header
KFBOOT_CMD = ("mw.l 0x1fdffc0 0 1;" + ramboot.mmc_read(0x8020000, 0x10000, 0x1000) + ";"
              + ramboot.mmc_read(0x1FDFFC0, KFBOOT_LBA, KFBOOT_COUNT) + ";bootm 0x1fdffc0")
# This U-Boot has no `run` command (2026-12-05: "Unknown command 'run'", found by the dress rehearsal
# before anything was written), so bootcmd is the whole command line, as the stock one is.
DEBIAN_BOOTCMD = "bootcmd=%s;%s" % (FEPHY_INIT_CMD, KFBOOT_CMD)
DTB_OFF = 64 + 0x1000                       # in the uImage: header, shim, then the DTB window
SECTORS = {"mmcblk0": "15147008", "mmcblk0p2": "1024", "mmcblk0p13": "40960", "mmcblk0p18": "131072",
           "mmcblk0p19": "14581760"}          # 512-byte sectors: disk, environment, dfx, kfboot, root
DFX_LBA = 0x24000                             # 20M(dfx): empty on this box, 72 MiB into the eMMC
ENV_OFF = 19 << 20                            # in dfx, behind the image: the environment of the dress rehearsal
ENV_SEEK = ENV_OFF // 65536                   # in blocks of 64 KiB
ENV_SECTORS = ENV_OFF // 512                  # in sectors
DRESS_COPY = "/run/kf-env.bin 0x000000 0x10000"   # the environment of the dress rehearsal: a copy, as a file
DRESS_CFG = "/run/kf-env.config"                # fw_setenv --config names a file holding that line (as the
                                                # rehearsal does it); the tools refuse anything else, and write nothing
ZERO_DFX = hashlib.sha256(bytes(20 << 20)).hexdigest()      # what dfx reads like when it is empty


class Stop(Exception):
    """A controlled stop: the message is for the user; the box is still in a known state."""


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def rootfs_dir():
    """The release directory of the root filesystem of the profile: out/rootfs, out/rootfs-slim or out/rootfs-desktop."""
    return os.path.join(OUT, "rootfs" if PROFILE == "full" else "rootfs-" + PROFILE)


def default_password():
    """The default root password of the images to give away, as a word (tools/mainline/kf-default-password.txt).
    Public: it is printed in the release's readme."""
    with open(DEFAULT_PASSWORD, encoding="utf-8") as fp:
        word = fp.read().strip()
    if not word:
        raise Stop("%s is empty" % DEFAULT_PASSWORD)
    return word


def replace_with_link(target, link):
    """One copy on disk: a hard link, or a copy when that fails."""
    if os.path.lexists(link):
        os.remove(link)
    try:
        os.link(target, link)
    except OSError:
        shutil.copyfile(target, link)


def next_log(prefix):
    os.makedirs(os.path.join(PROJ, "work", "uart"), exist_ok=True)
    n = 1
    while os.path.exists(os.path.join(PROJ, "work", "uart", "%s-%02d.log" % (prefix, n))):
        n += 1
    return os.path.join(PROJ, "work", "uart", "%s-%02d.log" % (prefix, n))


def stage():
    """work/mainline/stage: what the box downloads (http) and what the restore serves (restore)."""
    os.makedirs(HTTP, exist_ok=True)
    os.makedirs(RESTORE, exist_ok=True)
    rdir = rootfs_dir()
    replace_with_link(os.path.join(rdir, "rootfs.squashfs"), os.path.join(HTTP, "rootfs.squashfs"))
    shutil.copyfile(os.path.join(REL["final"], "uImage"), os.path.join(HTTP, "uImage-final"))
    shutil.copyfile(os.path.join(HERE, "kf-install.sh"), os.path.join(HTTP, "kf-install.sh"))
    shutil.copyfile(os.path.join(HERE, "kf-kernel.sh"), os.path.join(HTTP, "kf-kernel.sh"))
    shutil.copyfile(os.path.join(REL["rescue"], "uImage"), os.path.join(HTTP, "rescue.uimg"))   # the dress rehearsal
    # rootfs.sha256 (tools/mainline/manifest.sh): what kf-install.sh hashes the squashfs and the
    # installed system against
    shutil.copyfile(os.path.join(rdir, "rootfs.sha256"), os.path.join(HTTP, "rootfs.sha256"))
    with open(os.path.join(HTTP, "SHA256SUMS-install"), "w") as fp:
        for name in ("uImage-final", "rootfs.squashfs", "kf-install.sh", "kf-kernel.sh", "rootfs.sha256"):
            fp.write("%s  %s\n" % (sha256(os.path.join(HTTP, name)), name))
    # The restore serves the backup where it lies: links, nothing is copied or written there.
    manifest = json.load(open(os.path.join(BACKUP, "manifest.json")))
    published = {p["file"]: p["sha256"] for p in manifest["partitions"]}
    for part in RESTORE_PARTS:
        name = "p_%s.bin" % part
        link = os.path.join(RESTORE, name)
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(os.path.relpath(os.path.join(BACKUP, name), RESTORE), link)
    shutil.copyfile(os.path.join(HERE, "kf-restore.sh"), os.path.join(RESTORE, "kf-restore.sh"))
    with open(os.path.join(RESTORE, "SHA256SUMS-restore"), "w") as fp:
        for part in RESTORE_PARTS:
            name = "p_%s.bin" % part
            digest = sha256(os.path.join(BACKUP, name))       # the backup is read once, in full
            if digest != published.get(name):
                raise Stop("%s is not the image of the manifest (%s != %s)" % (name, digest, published.get(name)))
            fp.write("%s  %s\n" % (digest, name))
    for folder, keep in ((HTTP, {"rootfs.squashfs", "uImage-final", "kf-install.sh", "kf-kernel.sh",
                                 "SHA256SUMS-install", "rescue.uimg", "rootfs.sha256"}),
                         (RESTORE, {"SHA256SUMS-restore", "kf-restore.sh"} | {"p_%s.bin" % p for p in RESTORE_PARTS})):
        for name in os.listdir(folder):                       # nothing stale may linger next to them
            if name not in keep:
                os.remove(os.path.join(folder, name))


def dress_kfboot_cmd():
    """kfboot_cmd for the dress rehearsal: reading dfx instead of kfboot."""
    return KFBOOT_CMD.replace("0x%x" % KFBOOT_LBA, "0x%x" % DFX_LBA)


def dress_env():
    """What kf-install.sh writes into the environment, for the dress rehearsal: (name, value) pairs,
    with kfboot_cmd reading dfx instead of kfboot, and stock_bootcmd as the box has it."""
    return (("stock_bootcmd", STOCK_BOOTCMD),
            ("fephy_init", FEPHY_INIT_CMD),
            ("kfboot_cmd", dress_kfboot_cmd()),
            ("bootcmd", "%s;%s" % (FEPHY_INIT_CMD, dress_kfboot_cmd())))


def backup_env(part):
    """The saved U-Boot environment of a backup image as a dict (CRC32 little-endian, 64 KiB)."""
    raw = open(os.path.join(BACKUP, "p_%s.bin" % part), "rb").read(0x10000)
    if len(raw) != 0x10000 or binascii.crc32(raw[4:]) & 0xFFFFFFFF != struct.unpack("<I", raw[:4])[0]:
        raise Stop("p_%s.bin is not a saved environment with a good CRC" % part)
    env = {}
    for item in raw[4:].split(b"\0"):
        if not item:
            break
        name, _, value = item.decode().partition("=")
        env[name] = value
    return env


def cpio_entries(blob):
    """(name, mode) of every entry of the first newc archive in blob: the initramfs built into an
    image sits there uncompressed.  [(name, mode)], in archive order; [] if there is none."""
    pos = 0
    while True:
        pos = blob.find(b"070701", pos)
        if pos < 0:
            return []
        entries, at, whole = [], pos, True
        while at + 110 <= len(blob) and blob[at:at + 6] == b"070701":
            try:
                fields = [int(blob[at + 6 + i * 8:at + 14 + i * 8], 16) for i in range(13)]
            except ValueError:
                whole = False
                break
            size, namesize = fields[6], fields[11]
            if not 0 < namesize < 4096:
                whole = False
                break
            name = blob[at + 110:at + 110 + namesize - 1]
            at = (at + 110 + namesize + 3) & ~3          # name and data end on 4-byte bounds
            if at + size > len(blob):
                whole = False
                break
            at = (at + size + 3) & ~3
            if name == b"TRAILER!!!":
                return entries
            entries.append((name.decode("latin-1"), fields[1]))
        pos += 6


# What an image to give away (slim, desktop) has to hold, as regular files rootfs.sha256 names them: what
# kf-install.sh runs in a chroot of it (mkfs.ext4 -> mke2fs, e2fsck, wget, ssh-keygen of step 5,
# fw_printenv and fw_setenv of step 7), what the rescue page uses to set a password in the installed
# system (chpasswd), and what this board gets (the LED daemon and its Python, zram swap).  And since
# 2026-12-10: /etc/kf-release, by which kf-install.sh knows that root's password is the default, and
# the generator that gives eth0 the box's own address -- udev is what applies its file, so udev's rule
# for network devices has to be there too.  And what each must not hold.
GIVEAWAY_FILES = (
    "./usr/lib/systemd/systemd", "./usr/sbin/mke2fs", "./usr/sbin/e2fsck", "./usr/bin/wget",
    "./usr/bin/ssh-keygen", "./usr/sbin/chpasswd", "./usr/local/bin/fw_printenv", "./usr/local/bin/fw_setenv",
    "./etc/fw_env.config", "./etc/locale.conf", "./etc/shadow", "./usr/local/bin/kf-frontled.py",
    "./etc/systemd/system/kf-frontled.service", "./etc/systemd/system/zramswap.service.d/builtin.conf",
    "./usr/local/sbin/kf-modules", "./etc/systemd/system/kf-modules.service",
    "./usr/local/share/kf/modules/modules.builtin", "./usr/local/share/kf/modules/modules.builtin.modinfo",
    "./etc/apt/sources.list", "./etc/kf-release", "./usr/lib/systemd/system-generators/kf-mac",
    "./usr/lib/udev/rules.d/80-net-setup-link.rules")
GIVEAWAY_NO_FILES = (         # by the start of the name: (start, what it is)
    ("./usr/sbin/bluetoothd", "Bluetooth"),
    ("./etc/kf-firstboot", "the marker of the first-boot password service, which the image no longer has"),
    ("./etc/systemd/system/kf-firstboot", "the unit of the first-boot password service, which the image no longer has"),
    ("./usr/local/sbin/kf-firstboot", "the first-boot password service, which the image no longer has"))
SLIM_FILES = ("./etc/systemd/logind.conf.d/60-kf-powerkey.conf", "./etc/dpkg/dpkg.cfg.d/01-kf-slim")
SLIM_NO_FILES = (
    ("./usr/lib/aarch64-linux-gnu/libLLVM", "Mesa"),
    ("./usr/share/man/", "a man page"),
    ("./usr/share/locale/de/", "a translation"))
# The desktop image: the login screen and the session, what applies the remote controls' key tables
# (kf-irinstall.sh, in the research folder since 2026-12-10, names the same three), the input method's profile
    # with Pinyin (the
# account's own: fcitx5 reads no system one),
# rule that hides the stock partitions, and the window manager's setting for this GPU.  Not the
# power key drop-in: the user declined it for a desktop (2026-12-07).
DESKTOP_FILES = (
    "./usr/lib/systemd/system/lightdm.service", "./usr/bin/Xorg", "./usr/bin/startxfce4", "./usr/bin/xfwm4",
    "./usr/lib/udev/rules.d/70-infrared.rules", "./etc/rc_keymaps/rc-kf-all.toml", "./etc/rc_maps.cfg",
    "./root/.config/fcitx5/profile", "./etc/skel/.config/fcitx5/profile",
    "./etc/udev/rules.d/80-hg680-kf-stock-partitions.rules",
    "./root/.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml", "./usr/lib/firefox-esr/firefox-esr")   # regular files: the manifest has no links (/usr/bin/firefox-esr is one)
DESKTOP_NO_FILES = (
    ("./etc/systemd/logind.conf.d/60-kf-powerkey.conf", "logind ignoring the power key, which the image is not meant to"),
    ("./etc/dpkg/dpkg.cfg.d/01-kf-slim", "the slim image's dpkg excludes"))


def giveaway_manifest_problems(lines):
    """check() for an image to give away: its manifest's names against what it has to hold and not hold."""
    names = set(l.split(b"  ", 1)[1].decode() for l in lines if b"  " in l)
    image = "the %s image" % PROFILE
    problems = ["%s has no %s: built before that file was added to it (KF_PROFILE=%s bash tools/mainline/run.sh "
                "rootfs.sh)" % (image, n, PROFILE) for n in GIVEAWAY_FILES + PROFILE_FILES[PROFILE] if n not in names]
    problems += ["%s has %s: %s" % (image, what, n)
                 for n in sorted(names) for start, what in GIVEAWAY_NO_FILES + PROFILE_NO_FILES[PROFILE]
                 if n.startswith(start)]
    if not any(re.fullmatch(r"\./usr/bin/python3\.\d+", n) for n in names):
        problems.append("%s has no python3: the LED daemon needs it" % image)
    return problems


PROFILE_FILES = {"slim": SLIM_FILES, "desktop": DESKTOP_FILES}
PROFILE_NO_FILES = {"slim": SLIM_NO_FILES, "desktop": DESKTOP_NO_FILES}


def script_path(name):
    """Where a script of this directory is: here, or in the research folder (the rehearsal scripts only);
    None when it is nowhere."""
    path = os.path.join(HERE, name)
    if not os.path.exists(path):
        path = os.path.join(OTHER_TOOLS, name)
        if not os.path.exists(path):
            return None
    return path


def check():
    """The images and scripts as built, against what the install needs.  Returns the facts."""
    facts = {}
    blobs = {}
    for variant in ("final", "installer", "rescue"):
        path = os.path.join(REL[variant], "uImage")
        size, _, _, _ = ramboot.check_uimage(path)
        if size > KFBOOT_MAX:
            raise Stop("%s uImage is larger than the %d MiB U-Boot reads at boot"
                       % (variant, (KFBOOT_MAX + 64) >> 20))
        data = open(path, "rb").read()
        blobs[variant] = data
        facts[variant] = {"size": size, "sha256": hashlib.sha256(data).hexdigest(), "cmdline": None}
        m = re.search(rb"console=ttyAMA0,115200n8 [^\x00]*", data[ramboot.IMAGE_OFF:])
        if m:
            facts[variant]["cmdline"] = m.group(0).decode()
    final, installer, rescue = (facts[v]["cmdline"] for v in ("final", "installer", "rescue"))
    problems = []
    # The eMMC parameter goes by the name the driver has in the kernel (EMMC_RW); its bare name is
    # an unknown argument there, and a kernel that came up with the eMMC read-only is of no use.
    if not final or "root=/dev/mmcblk0p19 rootwait rw" not in final or ramboot.EMMC_RW_ARG not in final \
            or "(kfboot),-(root)" not in final or "kf_root_http" in final:
        problems.append("final image: wrong command line %r" % final)
    if not installer or ramboot.EMMC_RW_ARG not in installer or "(kfboot),-(root)" not in installer:
        problems.append("installer image: wrong command line %r" % installer)
    # The installer system downloads the root filesystem from the computer that netboots it.  The
    # image names it by a placeholder and takes the computer's address at a run (ramboot.stage_uimage),
    # so it must not have one built in (2026-12-11: until then KF_HTTP put this Mac's in).
    built_in = re.search(rb"kf_root_http=http://[^\x00\s]*", blobs["installer"])
    if built_in and built_in.group(0) != ramboot.HTTP_PLACEHOLDER:
        problems.append("installer image: built with an address in it (%s) where the placeholder goes: build it "
                        "again (tools/mainline/run.sh, VARIANT=installer)"
                        % built_in.group(0)[len(b"kf_root_http="):].decode())
    elif not built_in:
        problems.append("installer image: its command line does not name the root filesystem by the placeholder")
    if not rescue or ramboot.EMMC_RW_ARG not in rescue or "-(userdata)" not in rescue \
            or "kf_root_http" in rescue:
        problems.append("rescue image: wrong command line %r" % rescue)
    for variant in ("final", "installer", "rescue"):
        if facts[variant]["cmdline"] and " kf_emmc_rw" in facts[variant]["cmdline"]:
            problems.append("%s image: the eMMC parameter by its bare name, which the kernel ignores" % variant)
        if (ramboot.EMMC_RW + "\x00").encode() not in blobs[variant]:
            problems.append("%s image: its kernel does not know the parameter %s" % (variant, ramboot.EMMC_RW))
    # The built-in initramfs sits raw in the image: the installer has to carry the netboot init
    # that downloads the squashfs and starts systemd (2026-12-05 one was built with the BusyBox
    # init instead and came up as a test shell), the rescue image the BusyBox one.
    if b"kf: starting systemd" not in blobs["installer"]:
        problems.append("installer image: its initramfs has no netboot init, it would not become a Debian system")
    if b"kf: starting systemd" in blobs["rescue"] or b"kf: starting systemd" in blobs["final"]:
        problems.append("rescue/final image: its initramfs carries the netboot init")
    # The final image has no /init: the kernel mounts the root itself in the initramfs rootfs, and
    # our list replaces the kernel's usr/default_cpio_list entirely, so it has to carry what that
    # one has: /dev (the kernel creates /dev/root there before devtmpfs exists), /dev/console, and
    # /root as the mount point of do_mount_root().  Read from the cpio that is really in the image,
    # not from the list file.  First boots from the eMMC, 2026-12-05: no /dev -> "Failed to create
    # /dev/root: -2"; then no /root -> "VFS: Cannot open root device ... error -2"; both a panic.
    # Neither gen_init_cpio nor the kernel makes parent directories.
    entries = dict(cpio_entries(blobs["final"]))
    for name, kind, why in (("dev", 0o040000, "the kernel cannot create /dev/root"),
                            ("dev/console", 0o020000, "init has no console"),
                            ("root", 0o040000, "the kernel cannot mount the root there (error -2)")):
        if (entries.get(name, 0) & 0o170000) != kind:
            problems.append("final image: its initramfs has no %s %s: %s"
                            % ("directory" if kind == 0o040000 else "device node", name, why))
    uimg = open(os.path.join(REL["final"], "uImage"), "rb").read()
    dtb = open(os.path.join(REL["final"], BOARD + "-hdmi-bt-dvfs.dtb"), "rb").read()
    if uimg[DTB_OFF:DTB_OFF + len(dtb)] != dtb:
        problems.append("final image: the DTB in it is not the release DTB")
    if b"FiberHome HG680KF" not in dtb:
        problems.append("final image: the DTB is not the KF's")
    # No address in the board file (until 2026-12-10 it held this box's): one there would be every
    # box's, and the kernel only falls back to a random one when the device tree has none.  Each
    # box's own address is set from its deviceinfo partition at boot (tools/mainline/kf-mac).
    # "mac-address" covers local-mac-address and mac-address: both are names in the DTB's strings.
    if b"mac-address" in dtb:
        problems.append("final image: the DTB names a MAC address property (every box that boots this "
                        "kernel would run with the same address)")
    for part in ("bootargs", "bootargsbak"):          # the box has to be as it was backed up
        saved = backup_env(part).get("bootcmd")
        if saved != STOCK_BOOTCMD:
            problems.append("STOCK_BOOTCMD is not the bootcmd saved in p_%s.bin: %r" % (part, saved))
    script = open(os.path.join(HERE, "kf-install.sh")).read()
    m = re.search(r"^boot_lba=(0x[0-9a-fA-F]+)[^\n]*\n.*?^kfboot_cmd=\"([^\"]+)\"", script, re.M | re.S)
    stored = m and m.group(2).replace("$boot_lba", m.group(1))
    if stored != KFBOOT_CMD:
        problems.append("kf-install.sh stores kfboot_cmd=%r, not %r" % (stored, KFBOOT_CMD))
    m = re.search(r"^fephy_init='([^']+)'$", script, re.M)
    if not m or m.group(1) != FEPHY_INIT_CMD:
        problems.append("kf-install.sh stores fephy_init=%r, not %r" % (m and m.group(1), FEPHY_INIT_CMD))
    m = re.search(r'^new_bootcmd="([^"]+)"$', script, re.M)
    if not m or m.group(1) != "$fephy_init;$kfboot_cmd":
        problems.append("kf-install.sh stores new_bootcmd=%r, not $fephy_init;$kfboot_cmd" % (m and m.group(1)))
    # The word kf-install.sh says at the end of an install of an image to give away is the image's default
    # (tools/mainline/kf-default-password.txt, which rootfs.sh bakes in): said otherwise it opens nothing.
    # And it knows such an image by /etc/kf-release (it used to be the slim image's dpkg excludes).
    m = re.search(r"^default_password='([^']*)'$", script, re.M)
    with open(DEFAULT_PASSWORD, encoding="utf-8") as fp:
        default = fp.read().strip()
    if not m or m.group(1) != default:
        problems.append("kf-install.sh says the default password of the images to give away is %r, not the one of %s"
                        % (m and m.group(1), DEFAULT_PASSWORD))
    if "/mnt/kfroot/etc/kf-release" not in script:
        problems.append("kf-install.sh does not know an image to give away by /etc/kf-release")
    # The U-Boot of the box has no `run` (nor `boot`, nor `sleep`: its 37 commands are in the log of
    # 2026-12-03): bootcmd has to be the command line itself.
    for name in ("kf-install.sh", "fwenv.sh", "rehearse-inner.sh"):
        path = script_path(name)
        if path and re.search(r"run (fephy_init|kfboot_cmd)", open(path).read()):
            problems.append("%s builds bootcmd with U-Boot's run command, which the box does not have" % name)
    if " run " in DEBIAN_BOOTCMD:
        problems.append("DEBIAN_BOOTCMD uses U-Boot's run command, which the box does not have")
    # A read of the eMMC in U-Boot names the device first (mmc_read()); typed without it, U-Boot
    # answers with a line of usage and reads nothing.  That happened three times on 2026-12-05.
    bare = re.compile("mmc re" + r"ad (?!0 )")
    for name in ("install.py", "ramboot.py", "kf-install.sh", "kf-restore.sh", "kf-kernel.sh", "fwenv.sh",
                 "rehearse-inner.sh"):
        path = script_path(name)
        if path and bare.search(open(path).read()):
            problems.append("%s types an eMMC read without the device number" % name)
    for script in ("kf-install.sh", "kf-restore.sh", "kf-kernel.sh"):
        if subprocess.run(["sh", "-n", os.path.join(HERE, script)], capture_output=True).returncode:
            problems.append("%s does not parse: %s" % (script, subprocess.run(
                ["sh", "-n", os.path.join(HERE, script)], capture_output=True, text=True).stderr.strip()))
    squashfs = os.path.join(rootfs_dir(), "rootfs.squashfs")
    with open(squashfs, "rb") as fp:
        if fp.read(4) != b"hsqs":
            problems.append("%s is not a squashfs" % squashfs)
    if PROFILE == "full":
        if not os.path.getsize(ROOT_PASSWORD):
            problems.append("no root password in %s" % ROOT_PASSWORD)
        # The root filesystem carries the root password as it was when it was built (rootfs.sh), and
        # the installer system, booted from it into RAM, is logged into on the console with
        # ROOT_PASSWORD.txt.  A password file newer than the squashfs is one the installer system
        # would refuse: the box would be left in the RAM system with no way to reboot it from here
        # (2026-12-07: the password was changed on the box and the file replaced; the kernel dry run
        # ended at "Login incorrect").
        if os.path.getmtime(ROOT_PASSWORD) > os.path.getmtime(squashfs):
            problems.append("%s is newer than the root filesystem: the installer system would refuse this "
                            "login, so nothing is started and nothing is written.  Run `bash tools/mainline/"
                            "run.sh rootfs.sh` first" % ROOT_PASSWORD)
    # rootfs.sha256 (tools/mainline/manifest.sh) is what kf-install.sh hashes the squashfs and the
    # installed system against: one "sha256  ./path" per file, no escaped names (it repairs by name).
    # 2026-12-05, the first real install: one file came out wrong on the eMMC and nothing compared.
    manifest = os.path.join(rootfs_dir(), "rootfs.sha256")
    if not os.path.exists(manifest):
        problems.append("no %s: run `bash tools/mainline/run.sh manifest.sh`" % manifest)
    else:
        raw = open(manifest, "rb").read()
        lines = [l for l in raw.split(b"\n") if l]
        odd = [l for l in lines if not re.fullmatch(rb"[0-9a-f]{64}  \./[^\\\n]+", l)]
        if len(lines) < 1000 or odd:
            problems.append("rootfs.sha256: %d lines, %d not of the form \"sha256  ./path\"" % (len(lines), len(odd)))
        staged = os.path.join(HTTP, "rootfs.sha256")
        if os.path.exists(staged) and open(staged, "rb").read() != raw:
            problems.append("the staged rootfs.sha256 is not the one in %s" % os.path.dirname(manifest))
        if PROFILE != "full" and not odd:
            problems.extend(giveaway_manifest_problems(lines))
    if open(os.path.join(HERE, "kf-install.sh")).read().count("sha256sum --quiet -c $manifest") < 2:
        problems.append("kf-install.sh does not hash the squashfs and the installed system against the manifest")
    if problems:
        raise Stop(";\n  ".join(problems))
    print("images (profile %s, root filesystem %s):" % (PROFILE, rootfs_dir()))
    for variant in ("final", "installer", "rescue"):
        print("  %-9s %9d bytes  sha256 %s" % (variant, facts[variant]["size"], facts[variant]["sha256"][:16]))
        print("            %s" % facts[variant]["cmdline"])
    print("  squashfs  %9d bytes  sha256 %s" % (os.path.getsize(squashfs), sha256(squashfs)[:16]))
    return facts


def mac_address():
    return subprocess.run(["ipconfig", "getifaddr", "en1"], capture_output=True, text=True).stdout.strip()


def preflight(args):
    stage()
    facts = check()
    facts["server_ip"] = args.server_ip or mac_address()
    if not facts["server_ip"]:
        raise Stop("could not determine this Mac's address (use --server-ip)")
    print("stage: %s (this Mac %s)" % (HTTP, facts["server_ip"]))
    return facts


# ---- rehearsal: no box
def serve(port, root, bind="127.0.0.1"):
    return subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", bind, "--directory", root],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def cmd_rehearse(args):
    preflight(args)
    inner = script_path("rehearse-inner.sh")
    if not inner:
        print("rehearse: rehearse-inner.sh and rehearse-check.py are not part of the published repository "
              "(development scripts, kept in the research folder next to it) -- nothing was run")
        return 2
    servers = [serve(8000, HTTP), serve(8001, RESTORE)]
    log = os.path.join(OUT, "rehearse.log")
    try:
        time.sleep(1)
        with open(log, "w") as fp:
            status = subprocess.run(["docker", "run", "--rm", "--privileged", "--platform", "linux/arm64",
                                     "-v", PROJ + ":/w", "-v", "hg680-mainline-build:/build",
                                     "-e", "KF_BASE=http://host.docker.internal:8000",
                                     "-e", "KF_BACKUP=http://host.docker.internal:8001",
                                     "-e", "ML_OUT=/w/work/mainline/out", "-e", "ML_WORK=/build",
                                     "-e", "KF_SKIP_RESTORE=%s" % ("1" if args.skip_restore else ""),
                                     "-e", "KF_PROFILE=%s" % PROFILE,
                                     "hg680-mainline-build", "bash", "/w/" + os.path.relpath(inner, PROJ)],
                                    stdout=fp, stderr=subprocess.STDOUT).returncode
    finally:
        for server in servers:
            server.terminate()
    text = open(log, errors="replace").read()
    print(text[-12000:] if args.full else "\n".join(line for line in text.splitlines()
                                                  if not line.startswith("  | ")))
    print("rehearse: exit %d (log: %s)" % (status, log))
    return status


ADMA_SEG = "cat /sys/block/mmcblk0/queue/max_segment_size"


def adma_fixed(state):
    """Whether the kernel that came up has the fix for the eMMC controller's ADMA (tools/mainline/
    build.sh): one DMA descriptor per page, so none can cross a 128 MiB address boundary."""
    return state.get(ADMA_SEG) == ["4096"]


def adma_warning(state):
    return ("!! the kernel that runs has no fix for the eMMC's ADMA (max_segment_size %s): what it writes to "
            "the eMMC can come out wrong.  Put a kernel built after 2026-12-05 19:35 on it (install.py kernel "
            "--write)." % " ".join(state.get(ADMA_SEG) or ["?"]))


# ---- the installer system, before anything is written
def installer_state(boot, base):
    """Read-only look at the installer system.  Prints what it found; returns whether all is as it
    has to be for kf-install.sh."""
    found = {}
    for name, cmd in (("cmdline", "cat /proc/cmdline"),
                      ("ro", "cat /sys/block/mmcblk0/ro"),
                      ("param", "cat %s" % ramboot.EMMC_RW_SYSFS),
                      ("sizes", "for p in mmcblk0 mmcblk0p2 mmcblk0p13 mmcblk0p18 mmcblk0p19; do echo $p $(cat /sys/class/block/$p/size); done"),
                      ("bootcmd", "fw_printenv bootcmd"),
                      ("http", "wget -q -O /dev/null %s/SHA256SUMS-install && echo http-ok" % base),
                      ("memory", "grep -E 'MemTotal|MemAvailable' /proc/meminfo"),
                      ("mmc", "dmesg | grep -iE 'mmc(mmcblk|0|blk)|sdhci' | tail -6")):
        try:
            found[name] = boot.run(cmd)
        except TimeoutError as exc:
            found[name] = ["!! %s" % exc]
        print("  %-8s %s" % (name, " | ".join(found[name])[:230]))
    sizes = dict(line.split() for line in found["sizes"] if len(line.split()) == 2)
    problems = []
    if ramboot.EMMC_RW_ARG not in " ".join(found["cmdline"]) \
            or "64M(kfboot),-(root)" not in " ".join(found["cmdline"]):
        problems.append("the kernel command line is not the installer's")
    if found["param"] != ["Y"]:
        problems.append("the kernel did not take the eMMC parameter (%s)" % ramboot.EMMC_RW)
    if found["ro"] != ["0"]:
        problems.append("the eMMC is not writable in this kernel")
    if sizes != SECTORS:
        problems.append("partition sizes %s, not %s" % (sizes, SECTORS))
    if found["bootcmd"] != [DEBIAN_BOOTCMD] and not (
            len(found["bootcmd"]) == 1 and found["bootcmd"][0].startswith("bootcmd=" + STOCK_BOOTCMD)):
        problems.append("fw_printenv does not read the stock environment")
    if "http-ok" not in found["http"]:
        problems.append("the stage is not reachable over HTTP")
    return problems


def console_alive(args):
    """The serial console answers before the box is rebooted into it (the DAPLink's UART goes
    deaf now and then, and a box stopped in U-Boot over a dead link needs a power cycle): one
    harmless kernel line from Android, written through a one-line script in /data/local/tmp that
    is removed again."""
    script = "/data/local/tmp/kf-console.sh"

    def adb(*a):
        return ramboot.adb("-s", args.adb, "shell", *a, timeout=15)

    adb("echo 'echo \"<3>kf-console-test\" > /dev/kmsg' > %s" % script)
    port = ramboot.Port(args.port, args.baud, args.log)
    try:
        time.sleep(0.5)
        port.ser.reset_input_buffer()
        port.text = ""
        adb("su", "0", "sh", script)
        alive = ramboot.wait_for(port, "kf-console-test", 10)
    finally:
        port.close()
        adb("rm", "-f", script)
    print("serial console: %s" % ("answers" if alive else "DOES NOT ANSWER"), flush=True)
    return alive


def to_android(boot):
    """Out of the RAM system the ordinary way: reboot, and U-Boot's stock bootcmd starts Android."""
    try:
        boot.reboot()
    except (Exception, SystemExit) as exc:
        print("!! the system did not reboot: %r" % (exc,), flush=True)


def cmd_run(args):
    facts = preflight(args)
    base = "http://%s:8000" % facts["server_ip"]
    ns = SimpleNamespace(image=os.path.join(REL["installer"], "uImage"), port=args.port, baud=args.baud,
                         adb=args.adb, box_ip=args.box_ip, server_ip=facts["server_ip"], tftp_port=6969,
                         at_prompt=args.at_prompt, power_cycle=args.power_cycle, stay=args.stay, capture=420, login=ROOT_PASSWORD,
                         http_root=HTTP, log=args.log, from_debian=args.debian_console)
    if not args.at_prompt and not args.power_cycle and not args.debian_console and not console_alive(args):
        raise Stop("the serial console does not answer: re-plug the DAPLink's USB before the box is rebooted")
    boot = ramboot.Netboot(ns)
    reached = "U-Boot"       # how far it got, for the last line
    try:
        boot.to_uboot()
        boot.load()
        boot.bootm()
        reached = "installer"
        print("installer system up; read-only checks:", flush=True)
        problems = installer_state(boot, base)
        if problems:
            raise Stop("the installer system is not as it has to be: " + "; ".join(problems))
        if not args.write:
            print("\nAll checks passed; nothing was written to the eMMC (--write installs).", flush=True)
            if not args.stay:
                to_android(boot)
            return
        if boot.fephy["after"] != ramboot.FEPHY_INIT and not args.ignore_fephy:
            ns.stay = True
            raise Stop("U-Boot's own network code leaves the FEPHY in a state other than fephy_init "
                       "assumes; the installer system is left running to look at it")
        print("\ninstalling (kf-install.sh):", flush=True)
        want = sha256(os.path.join(HTTP, "kf-install.sh"))
        lines = boot.run("wget -q -O /run/kf-install.sh %s/kf-install.sh && sha256sum /run/kf-install.sh" % base)
        if not any(line.startswith(want) for line in lines):
            raise Stop("kf-install.sh did not arrive intact: %s" % lines)
        try:
            lines = boot.run("sh /run/kf-install.sh > /run/kf-install.out 2>&1; echo kf-install-exit=$?",
                             timeout=1500)
        except TimeoutError as exc:
            ns.stay = True
            raise Stop("no prompt after kf-install.sh (%s); the installer system is left running, "
                       "look at /run/kf-install.out" % exc)
        code = re.search(r"kf-install-exit=(\d+)", " ".join(lines))
        code = int(code.group(1)) if code else -1
        out = boot.run("cat /run/kf-install.out", timeout=60)
        print("\n".join(out), flush=True)
        if code != 0:
            if any("will not boot any more" in line for line in out):
                ns.stay = True
                raise Stop("kf-install.sh stopped after it started writing kfboot (exit %d): the stock "
                           "Android will not boot now.  The installer system is left running; fix the "
                           "cause and run `sh /run/kf-install.sh` again (tools/mainline/debshell.py), "
                           "or restore Android (tools/mainline/install.py restore)." % code)
            raise Stop("kf-install.sh stopped before it touched Android's partitions (exit %d); the box "
                       "reboots into the stock Android" % code)
        print("\ninstalled; rebooting into Debian from the eMMC", flush=True)
        ns.stay = True
        boot.port.text = ""
        boot.ram_up = False                # what comes up now is the eMMC system
        boot.port.send(boot.reboot_command())
        if not ramboot.wait_for(boot.port, "Bootrom start", 60):
            raise Stop("no Bootrom banner after the reboot: the installer system is probably still up")
        reached = "reboot"
        ramboot.console_login(boot.port, ROOT_PASSWORD, 300)
        boot.tag, boot.prompt = ramboot.KF_TAG, ramboot.KF_PROMPT
        reached = "installed"
        print("\nDebian is up from the eMMC:", flush=True)
        state = {}
        for cmd in ("cat /proc/cmdline", "cat /sys/block/mmcblk0/ro", "findmnt -no SOURCE,FSTYPE,OPTIONS /",
                    "fw_printenv bootcmd kfboot_cmd", "ls -l /dev/disk/by-id/ | grep mmcblk0p18 | head -2",
                    "systemctl is-system-running --wait", "systemctl --failed --no-legend", ADMA_SEG):
            try:
                state[cmd] = boot.run(cmd)
            except TimeoutError as exc:
                state[cmd] = ["!! %s" % exc]
            print("  $ %s\n    %s" % (cmd, "\n    ".join(state[cmd])[:400]), flush=True)
        if not adma_fixed(state):
            print(adma_warning(state), flush=True)
        mounts = [opt for line in state["findmnt -no SOURCE,FSTYPE,OPTIONS /"]
                  for opt in line.split()[2:3] for opt in opt.split(",")]
        writable = state["cat /sys/block/mmcblk0/ro"] == ["0"] and "rw" in mounts
        if not writable:
            print("!! the root file system is not writable (ro=%s, mount options %s)" % (
                state["cat /sys/block/mmcblk0/ro"], mounts), flush=True)
        if args.diag != "none":
            boot.diag(args.diag)
    except Stop as exc:
        print("!! %s" % exc, flush=True)
        if reached == "installer" and not ns.stay:
            to_android(boot)
        elif reached == "U-Boot" or reached == "start":
            boot.fail(exc)
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        boot.fail(exc)
    finally:
        boot.close()
    if reached == "installed":
        print("Done: Debian runs from the eMMC%s (log: %s)"
              % (", writable" if writable else ", READ-ONLY", args.log))
    elif reached == "reboot":
        print("The box did not come up with a login prompt after the reboot: read %s" % args.log)
    else:
        print("Stopped at %s; nothing was written (log: %s)" % (reached, args.log), flush=True)
    return 0 if reached == "installed" else 1


# ---- a new kernel on an installed box
def cmd_kernel(args):
    """Boot the installer image into RAM and run tools/mainline/kf-kernel.sh there: with --write the
    new final image goes onto the eMMC, without it only the look.  The box ends up booting what its
    bootcmd says (Debian from the eMMC), unless --stay leaves the installer system running."""
    facts = preflight(args)
    base = "http://%s:8000" % facts["server_ip"]
    ns = SimpleNamespace(image=os.path.join(REL["installer"], "uImage"), port=args.port, baud=args.baud,
                         adb=args.adb, box_ip=args.box_ip, server_ip=facts["server_ip"], tftp_port=6969,
                         at_prompt=args.at_prompt, power_cycle=args.power_cycle, stay=True, capture=420,
                         login=ROOT_PASSWORD, http_root=HTTP, log=args.log, from_debian=args.debian_console)
    if not args.at_prompt and not args.power_cycle and not args.debian_console and not console_alive(args):
        raise Stop("the serial console does not answer: re-plug the DAPLink's USB before the box is rebooted")
    boot = ramboot.Netboot(ns)
    reached = "U-Boot"           # how far it got, for the last line
    try:
        boot.to_uboot()
        boot.load()
        boot.bootm()
        reached = "installer"
        print("installer system up; read-only checks:", flush=True)
        problems = installer_state(boot, base)
        if problems:
            raise Stop("the installer system is not as it has to be: " + "; ".join(problems))
        want = sha256(os.path.join(HTTP, "kf-kernel.sh"))
        lines = boot.run("wget -q -O /run/kf-kernel.sh %s/kf-kernel.sh && sha256sum /run/kf-kernel.sh" % base)
        if not any(line.startswith(want) for line in lines):
            raise Stop("kf-kernel.sh did not arrive intact: %s" % lines)
        try:
            boot.run("%ssh /run/kf-kernel.sh > /run/kf-kernel.out 2>&1; echo kf-kernel-exit=$?"
                     % ("KF_KERNEL_WRITE=1 " if args.write else ""), timeout=900)
        except TimeoutError as exc:
            ns.stay = True
            raise Stop("no prompt after kf-kernel.sh (%s); the installer system is left running, "
                       "look at /run/kf-kernel.out" % exc)
        out = boot.run("cat /run/kf-kernel.out", timeout=60)
        print("\n".join(out), flush=True)
        written = args.write and any(line.startswith("kf-kernel: done") for line in out)
        there = any("already has this kernel" in line for line in out)
        if args.write and not written and not there:
            ns.stay = True
            raise Stop("kf-kernel.sh did not put the kernel on the eMMC (see above): the installer system is "
                       "left running; whatever kfboot holds now is what the box would boot")
        if args.stay:
            return                         # close() says that the RAM system is left running
        boot.port.text = ""
        boot.ram_up = False                # what comes up now is the eMMC system
        boot.port.send(boot.reboot_command())
        if not ramboot.wait_for(boot.port, "Bootrom start", 60):
            raise Stop("no Bootrom banner after the reboot: the installer system is probably still up")
        reached = "reboot"
        ramboot.console_login(boot.port, ROOT_PASSWORD, 300)
        boot.tag, boot.prompt = ramboot.KF_TAG, ramboot.KF_PROMPT
        reached = "installed"
        print("\nDebian is up from the eMMC:", flush=True)
        state = {}
        for cmd in ("sha256sum /boot/uImage", "cat /sys/block/mmcblk0/queue/max_segment_size",
                    "systemctl is-system-running --wait", "systemctl --failed --no-legend"):
            try:
                state[cmd] = boot.run(cmd)
            except TimeoutError as exc:
                state[cmd] = ["!! %s" % exc]
            print("  $ %s\n    %s" % (cmd, "\n    ".join(state[cmd])[:400]), flush=True)
        if not adma_fixed(state):
            print(adma_warning(state), flush=True)
    except Stop as exc:
        print("!! %s" % exc, flush=True)
        if reached == "installer" and not ns.stay:
            to_android(boot)
        elif reached == "U-Boot" or reached == "start":
            boot.fail(exc)
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        boot.fail(exc)
    finally:
        boot.close()
    if reached == "installed":
        print("Done: %s (log: %s)" % ("the kernel is on the eMMC and Debian runs from it with it" if written
                                    else "the eMMC already had this kernel; Debian runs from the eMMC" if there
                                    else "nothing was written; Debian runs from the eMMC (--write puts the kernel there)",
                                    args.log))
    elif reached == "reboot":
        print("The box did not come up with a login prompt after the reboot: read %s" % args.log)
    else:
        print("Stopped at %s; nothing was written (log: %s)" % (reached, args.log), flush=True)
    return 0 if reached == "installed" else 1


# ---- the boot path from the eMMC, tried before anything of Android is touched
def blind_reboot(boot):
    """`reboot -f` to a console that did not show the prompt expected: the BusyBox init may be
    there all the same.  Returns whether the Bootrom banner came."""
    boot.port.text = ""
    boot.port.send(b"\rreboot -f\r")
    return ramboot.wait_for(boot.port, "Bootrom start", 20)


def cmd_dress(args):
    facts = preflight(args)
    base = "http://%s:8000" % facts["server_ip"]
    ns = SimpleNamespace(image=os.path.join(REL["installer"], "uImage"), port=args.port, baud=args.baud,
                         adb=args.adb, box_ip=args.box_ip, server_ip=facts["server_ip"], tftp_port=6969,
                         at_prompt=args.at_prompt, power_cycle=args.power_cycle, stay=False, capture=420, login=ROOT_PASSWORD,
                         http_root=HTTP, log=args.log)
    image = os.path.join(REL["rescue"], "uImage")
    size, _, _, crc = ramboot.check_uimage(image)
    count = KFBOOT_COUNT                        # the count of the real boot command, from dfx's LBA
    want = sha256(image)
    if not args.at_prompt and not args.power_cycle and not console_alive(args):
        raise Stop("the serial console does not answer: re-plug the DAPLink's USB before the box is rebooted")
    boot = ramboot.Netboot(ns)
    where = "U-Boot"       # where the box is: at U-Boot's prompt, in the installer, in the system from the eMMC
    net_ok = emmc_ok = env_ok = False
    try:
        boot.to_uboot()
        boot.load()
        boot.bootm()
        where = "installer"
        print("installer system up; read-only checks:", flush=True)
        problems = installer_state(boot, base)
        if problems:
            raise Stop("the installer system is not as it has to be: " + "; ".join(problems))

        # The root file system of the install is an ext4 on this eMMC under this kernel, written by
        # mkfs.ext4 and a mounted file system (journal, flushes), not by dd: so is this one.
        print("\ndress rehearsal, 0: an ext4 file system on dfx, a file written, unmounted, checked, read back "
              "from the eMMC", flush=True)
        mnt = "/run/kf-dress.mnt"
        lines = boot.run("mkfs.ext4 -q -F /dev/mmcblk0p13 && mkdir -p %s && mount /dev/mmcblk0p13 %s "
                         "&& head -c 16777216 /dev/urandom > %s/file && sync && sha256sum %s/file "
                         "&& umount %s && blockdev --flushbufs /dev/mmcblk0p13 "
                         "&& echo 3 > /proc/sys/vm/drop_caches && echo unmounted" % ((mnt,) * 5))
        first = lines               # mount says a word about systemd and fstab in between: only digests count
        lines = boot.run("e2fsck -fn /dev/mmcblk0p13 >/dev/null 2>&1; echo e2fsck-exit=$?; mount /dev/mmcblk0p13 %s "
                         "&& sha256sum %s/file; umount %s" % ((mnt,) * 3))
        digests = lambda out: [m.group(1) for m in (re.match(r"([0-9a-f]{64})\s", line) for line in out) if m]
        written, read = digests(first), digests(lines)
        if len(written) != 1 or written != read or "unmounted" not in first or "e2fsck-exit=0" not in lines:
            raise Stop("the file system does not read back from the eMMC as it was written: %s, then %s"
                       % (first, lines))
        print("  written and read back identical (%s), e2fsck clean" % written[0][:16], flush=True)

        print("\ndress rehearsal, 1: the rescue image (%d bytes) into dfx, read back from the eMMC" % size, flush=True)
        lines = boot.run("wget -q -O /run/kf-dress.uimg %s/rescue.uimg && sha256sum /run/kf-dress.uimg" % base)
        if not any(line.startswith(want) for line in lines):
            raise Stop("the rescue image did not arrive intact: %s" % lines)
        lines = boot.run("dd if=/run/kf-dress.uimg of=/dev/mmcblk0p13 bs=4M conv=fsync status=none && sync "
                         "&& blockdev --flushbufs /dev/mmcblk0p13 && head -c %d /dev/mmcblk0p13 | sha256sum" % size)
        if not any(line.startswith(want) for line in lines):
            raise Stop("dfx does not read back the rescue image: %s" % lines)
        emmc_ok = True
        print("  written, and read back identical", flush=True)

        # The environment as the install will write it, made by the same fw_setenv from a copy of
        # the box's, goes behind the image in dfx: U-Boot imports it from there in step 2 (into RAM
        # only; nothing is saved).  The copy is named with fw_setenv's --config option, the way the
        # rehearsal proves these tools take it: the 2022.07 tools do not know FW_ENV_CONFIG, and
        # would have written the box's own environment (found in their source on 2026-12-05, before
        # the first run).  The last command reads the box's environment through the default config:
        # it has to be the stock one still.
        print("\ndress rehearsal, 1b: the environment as the install will write it, into dfx at %d MiB, "
              "behind the image" % (ENV_OFF >> 20), flush=True)
        env = dress_env()
        cfg = DRESS_CFG
        lines = boot.run("head -c 65536 /dev/mmcblk0p2 > /run/kf-env.bin && printf '%%s\\n' '%s' > %s "
                         "&& cat %s" % (DRESS_COPY, cfg, cfg))
        if lines != [DRESS_COPY]:
            raise Stop("the environment copy and its config file did not come about: %s" % lines)
        for name, value in env:                    # one command each: nothing else on the line
            lines = boot.run("fw_setenv --config %s %s '%s'" % (cfg, name, value))
            if lines:
                raise Stop("fw_setenv %s says: %s" % (name, lines))
        want = ["%s=%s" % pair for pair in env]
        lines = boot.run("fw_printenv --config %s %s" % (cfg, " ".join(name for name, _ in env)))
        if lines != want:
            raise Stop("fw_printenv does not read back what fw_setenv wrote into the copy: %s, not %s"
                       % (lines, want))
        lines = boot.run("fw_printenv bootcmd")     # the default config: the box's own environment
        if lines != ["bootcmd=" + STOCK_BOOTCMD]:
            raise Stop("the box's own environment is no longer the stock one: %s" % lines)
        print("  fw_setenv wrote it, fw_printenv reads it back; the box's own environment is still the "
              "stock one", flush=True)
        cmd = ("dd if=/run/kf-env.bin of=/dev/mmcblk0p13 bs=65536 seek=%d conv=fsync status=none && sync "
               "&& blockdev --flushbufs /dev/mmcblk0p13 && dd if=/dev/mmcblk0p13 bs=65536 skip=%d count=1 "
               "status=none | sha256sum && sha256sum /run/kf-env.bin" % (ENV_SEEK, ENV_SEEK))
        lines = boot.run(cmd)
        digests = [line.split()[0] for line in lines if line.split()]
        if len(digests) != 2 or len(digests[0]) != 64 or digests[0] != digests[1]:
            raise Stop("the environment does not read back from dfx: %s" % lines)
        print("  written at %d MiB, and read back identical" % (ENV_OFF >> 20), flush=True)

        print("\ndress rehearsal, 2: a cold boot.  U-Boot checks that environment and runs its bootcmd,\n"
              "the way it will after the install, running no network command before it", flush=True)
        boot.reboot_to_uboot()
        where = "U-Boot"
        ramboot.uboot(boot.port, ramboot.mmc_read(0x2000000, DFX_LBA + ENV_SECTORS, 0x80), timeout=60,
                      marks={"ok": ramboot.RE_BLOCKS})
        # This U-Boot has no `env import` (it answered with a line of usage, 2026-12-05), so what
        # stands in for its reading the environment at boot is its own crc32 over the copy: the
        # first check of env_import().  The variables then go into its RAM with setenv, not saved.
        text, _ = ramboot.uboot(boot.port, "md.l 0x2000000 1", timeout=20)
        stored = re.search(r"^02000000: ([0-9a-f]{8})", ramboot.clean(text), re.M)
        _, found = ramboot.uboot(boot.port, "crc32 0x2000004 0xfffc", timeout=30, marks={"crc": ramboot.RE_CRC})
        computed = found["crc"].group(1) if "crc" in found else None
        crc_ok = bool(stored) and stored.group(1) == computed
        for name, value in env:
            ramboot.uboot(boot.port, "setenv %s '%s'" % (name, value), timeout=20)
        cmd = "printenv bootcmd kfboot_cmd fephy_init"
        lines = ramboot.output_of(ramboot.uboot(boot.port, cmd, timeout=30)[0], cmd, "fastboot#")
        expected = ["%s=%s" % pair for pair in (env[3], env[2], env[1])]     # in the order asked for
        env_ok = crc_ok and lines == expected
        if env_ok:
            print("U-Boot's own crc32 over the environment copy is the one fw_setenv stored (%s); the "
                  "variables as the copy holds them:" % computed, flush=True)
            print("  " + "\n  ".join(lines), flush=True)
            print("... and bootcmd typed as U-Boot executes it at a boot (it has no `run`):", flush=True)
            boot.at_uboot = False
            boot.port.text = ""
            boot.port.send((dict(env)["bootcmd"] + "\r").encode())
        else:
            print("!! the environment copy does not pass U-Boot's own check: stored %s, crc32 %s; the "
                  "variables read back as %s" % (stored.group(1) if stored else None, computed, lines), flush=True)
            print("... so the rest is tried with the same commands typed by hand", flush=True)
        fephy = ";".join("mw.l %s %s" % (reg, value) for reg, value in ramboot.FEPHY_INIT.items())
        if not env_ok:
            ramboot.uboot(boot.port, fephy, timeout=30)
            ramboot.uboot(boot.port, "mw.l 0x%x 0 1" % ramboot.LOAD, timeout=20)
            ramboot.uboot(boot.port, ramboot.mmc_read(ramboot.LOAD, DFX_LBA, count), timeout=120,
                          marks={"ok": ramboot.RE_BLOCKS})
            _, found = ramboot.uboot(boot.port, "crc32 0x%x 0x%x" % (ramboot.LOAD, size), timeout=90,
                                     marks={"crc": ramboot.RE_CRC})
            if int(found["crc"].group(1), 16) != crc:
                raise RuntimeError("CRC32 mismatch after the eMMC read: U-Boot %s, file %08x"
                                   % (found["crc"].group(1), crc))
            print("U-Boot read the image from the eMMC, crc32 ok: %08x" % crc, flush=True)
            ramboot.uboot(boot.port, ramboot.mmc_read(*ramboot.ATF), timeout=90, marks={"ok": ramboot.RE_BLOCKS})
            boot.at_uboot = False
            boot.port.text = ""
            boot.port.send(("bootm 0x%x\r" % ramboot.LOAD).encode())
        if not ramboot.wait_for(boot.port, ramboot.SHELL_TAG, ns.capture):
            reset = blind_reboot(boot)
            where = "gone"
            raise Stop("the kernel read from the eMMC did not start (console log: %s).  %s" % (
                args.log, "The box was reset and boots Android." if reset else
                "Switch it off and on: the environment is unchanged, Android boots."))
        boot.tag, boot.prompt = ramboot.SHELL_TAG, ramboot.SHELL_PROMPT
        where = "rescue"           # the system from the eMMC is up, nothing of it checked yet
        time.sleep(3)
        print("the system from the eMMC is up; the FEPHY saw nothing but fephy_init:", flush=True)
        cmd = "cat %s /sys/block/mmcblk0/ro" % ramboot.EMMC_RW_SYSFS
        state = boot.run(cmd)
        print("  $ %s\n    %s" % (cmd, "\n    ".join(state)), flush=True)
        if state != ["Y", "0"]:
            raise Stop("the kernel from the eMMC did not take the eMMC parameter (%s -> %s): dfx cannot be "
                       "emptied" % (cmd, state))
        where = "dress"
        cmd = "ip -4 addr show eth0"
        print("  $ %s\n    %s" % (cmd, "\n    ".join(boot.run(cmd))), flush=True)
        lines = boot.run("ping -c 3 -W 2 %s" % facts["server_ip"], timeout=60)
        print("  $ ping %s\n    %s" % (facts["server_ip"], "\n    ".join(lines)), flush=True)
        got = [int(m.group(1)) for line in lines for m in [re.search(r"(\d+) packets? received", line)] if m]
        net_ok = bool(got) and got[0] == 3
    except Stop as exc:
        print("!! %s" % exc, flush=True)
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        print("!! %r" % (exc,), flush=True)
        if where == "U-Boot" and not boot.at_uboot:      # bootm was sent and nothing came up
            where = "gone" if blind_reboot(boot) else where

    clean = False
    if where == "dress":           # the system from the eMMC is up: dfx back to empty before leaving
        try:
            print("\ndress rehearsal, 3: dfx back to empty", flush=True)
            boot.run("dd if=/dev/zero of=/dev/mmcblk0p13 bs=1M count=20 && sync && echo 3 > /proc/sys/vm/drop_caches")
            lines = boot.run("sha256sum /dev/mmcblk0p13")          # from the eMMC, not from the page cache
            clean = any(line.startswith(ZERO_DFX) for line in lines)
        except TimeoutError as exc:
            print("!! while emptying dfx: %s" % exc, flush=True)
    if boot.at_uboot:
        boot.port.log("reset: leaving U-Boot so Android boots")
        boot.returning = ramboot.leave_uboot(boot.port)
    elif boot.tag and where in ("installer", "dress", "rescue"):
        to_android(boot)
    elif where == "gone":
        pass
    else:
        print("!! the box was left as it is (log: %s)" % args.log, flush=True)
    boot.close()
    print("dress rehearsal: eMMC read back %s, U-Boot's new environment %s, network after a cold start %s, "
          "dfx %s" % ("ok" if emmc_ok else "NOT tried", "ok" if env_ok else ("FAILED" if emmc_ok else "NOT tried"),
                      "ok" if net_ok else "FAILED", "empty again" if clean else "NOT emptied"), flush=True)
    return 0 if emmc_ok and env_ok and net_ok and clean else 1


# ---- the way back
def cmd_restore(args):
    stage()
    server_ip = args.server_ip or mac_address()
    if not server_ip:
        raise Stop("could not determine this Mac's address (use --server-ip)")
    base = "http://%s:8001" % server_ip
    ns = SimpleNamespace(image=os.path.join(REL["rescue"], "uImage"), port=args.port, baud=args.baud,
                         adb=args.adb, box_ip=args.box_ip, server_ip=server_ip, tftp_port=6969,
                         at_prompt=args.at_prompt, power_cycle=args.power_cycle, stay=True, capture=420, login=None,
                         http_root="none", log=args.log)
    if not args.at_prompt and not args.power_cycle and not console_alive(args):
        raise Stop("the serial console does not answer: re-plug the DAPLink's USB before the box is rebooted")
    server = serve(8001, RESTORE, server_ip)
    boot = ramboot.Netboot(ns)
    up = False
    try:
        time.sleep(1)
        boot.to_uboot()
        boot.load()
        boot.bootm()
        up = True
        print("rescue system up; the partitions it sees:", flush=True)
        print("  " + "\n  ".join(boot.run("for p in 2 18 19 20 21 22 23 24; do echo mmcblk0p$p $(cat /sys/class/block/mmcblk0p$p/size); done")))
        want = sha256(os.path.join(RESTORE, "kf-restore.sh"))
        lines = boot.run("wget -q -O /run/kf-restore.sh %s/kf-restore.sh && sha256sum /run/kf-restore.sh" % base)
        if not any(line.startswith(want) for line in lines):
            raise Stop("kf-restore.sh did not arrive intact: %s" % lines)
        if not args.yes:
            print("\nThe rescue system is up and the stage is reachable; nothing was written "
                  "(--yes restores Android).", flush=True)
            return
        print("\nrestoring (%s): about 7.2 GiB, 15 minutes or so" % base, flush=True)
        try:
            lines = boot.run("KF_RESTORE=erase KF_BASE=%s sh /run/kf-restore.sh > /run/kf-restore.out 2>&1; "
                             "echo kf-restore-exit=$?" % base, timeout=3600)
        except TimeoutError as exc:
            raise Stop("no prompt after kf-restore.sh (%s); look at /run/kf-restore.out" % exc)
        code = re.search(r"kf-restore-exit=(\d+)", " ".join(lines))
        print("\n".join(boot.run("cat /run/kf-restore.out", timeout=60)), flush=True)
        if not code or code.group(1) != "0":
            raise Stop("kf-restore.sh did not finish (exit %s); run it again, it starts over" % (code.group(1) if code else "?"))
        boot.reboot()
        up = False
        print("restored and rebooting; waiting for the Android kernel on the console", flush=True)
        if ramboot.wait_for(boot.port, "Linux version", 300):
            print("Android is starting (log: %s).  The restored system has no adb: the backup was taken "
                  "before the adb patch." % args.log)
        else:
            print("!! no Android kernel banner within 300 s (log: %s)" % args.log)
    except Stop as exc:
        print("!! %s" % exc, flush=True)
        if not up:
            boot.fail(exc)
    except (Exception, SystemExit, KeyboardInterrupt) as exc:
        boot.fail(exc)
    finally:
        boot.close()
        server.terminate()


# ---- a fresh install through the rescue system's page: no console, no TFTP
RESCUE_TARGETS = {"kfboot": "/dev/mmcblk0p18", "root": "/dev/mmcblk0p19", "recovery": "/dev/mmcblk0p4"}
# A fresh install has new ssh host keys: the checks after it take the key sshd presents, and say so
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "StrictHostKeyChecking=no", "-o", "LogLevel=ERROR"]


def page(ip, path, body=None, timeout=20):
    """One answer of the rescue system's page, as JSON."""
    req = urllib.request.Request("http://%s/%s" % (ip, path), data=body, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def built_rescue_installs():
    """Whether the rescue image as built (work/mainline/out/kf-rescue) can install: its kernel's
    configuration and its initramfs list.  (What the partition holds is asked on the box.)"""
    try:
        with open(os.path.join(OUT, "kf-rescue", "kernel.config"), encoding="utf-8") as fp:
            config = "\n" + fp.read() + "\n"
        with open(os.path.join(OUT, "kf-rescue", "initramfs-rescue.list"), encoding="utf-8") as fp:
            listing = fp.read()
    except OSError:
        return False
    return all("\nCONFIG_%s=y\n" % sym in config for sym in ("SQUASHFS_ZSTD", "OVERLAY_FS", "TMPFS_XATTR")) \
        and "file /usr/lib/kf-rescue/install " in listing


def host_key(ip):
    """The ed25519 host key sshd presents at ip ("type blob"), or None when nothing answers."""
    try:
        r = subprocess.run(["ssh-keyscan", "-T", "5", "-t", "ed25519", ip], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] == "ssh-ed25519":
            return parts[1] + " " + parts[2]
    return None


def known_host_key(ip):
    """The key this Mac has in known_hosts for ip, the same way ("type blob"); None when there is none."""
    r = subprocess.run(["ssh-keygen", "-F", ip], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 3:
            return parts[1] + " " + parts[2]
    return None


def cmd_web(args):
    """A fresh Debian 13 on the eMMC through the rescue system's page.  Without --write: the checks
    and nothing started.  With it: the install job of the page runs tools/mainline/kf-install.sh
    (this Mac serving the stage), the box is rebooted into Debian and what came up is looked at."""
    stage()
    check()
    server_ip = args.server_ip or mac_address()
    if not server_ip:
        raise Stop("could not determine this Mac's address (use --server-ip)")
    base = "http://%s:%d" % (server_ip, args.http_port)
    ip = args.rescue_ip
    sums = open(os.path.join(HTTP, "SHA256SUMS-install"), "rb").read()
    try:
        s = page(ip, "cgi-bin/status", timeout=10)
    except (OSError, ValueError) as exc:
        raise Stop("no rescue system answers at http://%s/ (%s).  The box has to be in the rescue system first: hold "
                   "the board key at power-on, or, from Debian, `python3 tools/mainline/kf_rescue.py enter`"
                   % (ip, exc))
    if not str(s.get("version", "")).startswith("KF-RESCUE"):
        raise Stop("http://%s/ is not the rescue system's page: %s" % (ip, str(s)[:200]))
    print("rescue system: %s" % s["version"])
    print("  kernel %s; address %s; eMMC %s" % (s.get("kernel"), s.get("ip"), "writable" if s.get("emmc_ro") in (0, "0")
                                                else "READ-ONLY"))
    print("  kfboot now: %s" % ("uImage, sha256 %s" % s["kfboot"]["sha256"][:16] if s.get("kfboot", {}).get("valid")
                              else "no valid uImage"))
    print("  bootcmd now: %s" % str(s.get("bootcmd"))[:150])
    problems = []
    if s.get("emmc_ro") not in (0, "0"):
        problems.append("the eMMC is read-only in the rescue kernel")
    if not (s.get("install") or {}).get("can"):
        problems.append("this rescue image cannot install (its kernel has no squashfs or overlayfs): put the built one "
                        "on the box first -- python3 tools/mainline/kf_rescue.py apply (%s in work/mainline/out/kf-rescue)"
                        % ("which can" if built_rescue_installs() else "which cannot either: rebuild it"))
    if (s.get("job") or {}).get("running"):
        problems.append("a job is running on the page")
    if (s.get("root") or {}).get("mounted"):
        problems.append("the root filesystem is mounted on the page: unmount it there first")
    test_disk = args.test_disk
    if test_disk:
        # A rehearsal (tools/mainline/kf_rescue.py installtest sets it up): the page's configuration names a
        # loop device as its disk and RAM disks as its flash targets, so nothing can reach the eMMC.  Both is
        # asked for here; the box is not rebooted at the end.
        if not re.fullmatch(r"/dev/loop\d+", test_disk):
            raise Stop("--test-disk takes a loop device (/dev/loopN)")
        named = page(ip, "cgi-bin/run", ("grep '^DISK=' ${KF_RESCUE_CONF:-/etc/kf-rescue.conf}").encode()).get("output", "")
        if named != "DISK=%s\n[exit 0]" % test_disk:
            raise Stop("the page's disk is %r, not the rehearsal's %s: nothing was started" % (named, test_disk))
        if any(t in RESCUE_TARGETS.values() for t in (s.get("targets") or {}).values()):
            raise Stop("the page names a partition of the eMMC as one of its flash targets: not a rehearsal")
    elif s.get("targets") != RESCUE_TARGETS:
        problems.append("the page names %s, not the eMMC's partitions %s (a test run's httpd is answering)"
                        % (s.get("targets"), RESCUE_TARGETS))
    if "64M(kfboot),-(root)" not in str(s.get("parts")):
        problems.append("the rescue kernel's partition table is not the Debian one: %s" % str(s.get("parts"))[-80:])
    if problems:
        raise Stop("the rescue system is not as it has to be: " + "; ".join(problems))
    server = serve(args.http_port, HTTP, server_ip)
    log = ""
    try:
        time.sleep(1)
        try:
            with urllib.request.urlopen(base + "/SHA256SUMS-install", timeout=5) as r:
                mine = r.read()
        except OSError as exc:
            raise Stop("the stage is not served at %s: %s" % (base, exc))
        if mine != sums:
            raise Stop("this Mac reads another SHA256SUMS-install from its own server than it staged")
        print("stage: %s (profile %s), served at %s" % (HTTP, PROFILE, base))
        print("\nWhat --write does on the box (the page's install job running tools/mainline/kf-install.sh):")
        print("  1. the five files into the box's RAM, each hashed against SHA256SUMS-install")
        print("  2. every file of the squashfs hashed against the manifest; a write test on dfx")
        print("  3. uImage-final onto kfboot, read back -- from here on what boots is what kfboot holds")
        print("  4. ext4 on the root partition, made anew: everything on it is gone; the files copied and hashed")
        print("     as read back from the eMMC")
        print("  5. bootcmd for Debian from kfboot (the stock command kept as stock_bootcmd); then a reboot")
        if not args.write:
            print("\nAll checks passed; nothing was started (--write installs).", flush=True)
            return 0
        print("\ninstalling through the page; the job's log as the box writes it:", flush=True)
        query = urllib.parse.urlencode({"source": "url:" + base, "sha256": hashlib.sha256(sums).hexdigest()})
        started = page(ip, "cgi-bin/install?" + query)
        if not started.get("ok"):
            raise Stop("the page did not start the install: %s" % started.get("error"))
        shown, t0 = 0, time.monotonic()
        while True:
            time.sleep(2)
            j = page(ip, "cgi-bin/job", timeout=30)
            if len(j.get("log") or "") < shown:           # it outgrew the window the page shows
                print("... (the log is longer than the page shows; its end follows)", flush=True)
                shown = 0
            log = j.get("log") or ""
            if len(log) > shown:
                print(log[shown:] + ("" if log.endswith("\n") else "\n"), end="", flush=True)
                shown = len(log)
            if not j.get("running"):
                code = j.get("exit")
                break
            if time.monotonic() - t0 > args.timeout:
                raise Stop("the install did not end within %d s: the box stays in the rescue system and its page shows "
                           "the job's log" % args.timeout)
        print("install job: exit %s, %.0f s" % (code, time.monotonic() - t0), flush=True)
    finally:
        server.terminate()
        with open(args.log, "w", encoding="utf-8") as fp:
            fp.write("rescue system: %s\n\n%s\n" % (s.get("version"), log))
    # What the job says at its end: on a rehearsal's disk it says so (the eMMC is not touched there)
    done = ("done: Debian is installed on the rehearsal disk %s." % test_disk if test_disk
            else "done: Debian 13 is installed on the eMMC")
    if code not in (0, "0") or done not in log:
        raise Stop("the install stopped (exit %s): the box stays in the rescue system, its page has the log.  Read "
                   "what kf-install.sh said above: a second start goes on from what the first one left, or put the "
                   "stock Android back (install.py restore).  (log: %s)" % (code, args.log))
    # What is on the disk, as the page reads it -- not what the job says it wrote
    uimage = sha256(os.path.join(HTTP, "uImage-final"))
    if test_disk:
        # the rehearsal's disk, with the environment file kf_rescue.py installtest made for fw_printenv: the same
        # four values, whole, as the eMMC's are read below (sha256sum of stdin prints "<hash>  -")
        out = page(ip, "cgi-bin/run", ("head -c %d %sp18 | sha256sum | cut -d' ' -f1; fw_printenv --config "
                                      "/run/kf-inst/fwenv.config bootcmd kfboot_cmd fephy_init stock_bootcmd "
                                      "| cut -d= -f2-; head -c 4096 /dev/mmcblk0p16 | tr -d '\\000' | wc -c"
                                      % (os.path.getsize(os.path.join(HTTP, "uImage-final")), test_disk)).encode()).get("output", "")
        want = [uimage, DEBIAN_BOOTCMD[len("bootcmd="):], KFBOOT_CMD, FEPHY_INIT_CMD, STOCK_BOOTCMD, "0", "[exit 0]"]
        if out.split("\n") != want:
            raise Stop("on the rehearsal's disk: %r -- not what the install writes (log: %s)" % (out[:400], args.log))
        print("on the rehearsal's disk, read by the page: kfboot is uImage-final, the environment as the install writes "
              "it, the real eMMC's misc zero", flush=True)
        print("rehearsal (--test-disk): the box is not rebooted (log: %s)" % args.log, flush=True)
        return 0
    s = page(ip, "cgi-bin/status")
    bad = []
    if not (s["kfboot"].get("valid") and s["kfboot"].get("sha256") == uimage):
        bad.append("kfboot does not read back as uImage-final")
    if s.get("bootcmd") != DEBIAN_BOOTCMD[len("bootcmd="):]:
        bad.append("bootcmd reads %r" % str(s.get("bootcmd"))[:120])
    out = page(ip, "cgi-bin/run", b"fw_printenv kfboot_cmd fephy_init stock_bootcmd; "
                                 b"head -c 4096 /dev/mmcblk0p16 | tr -d '\\000' | wc -c").get("output", "")
    want = ["kfboot_cmd=" + KFBOOT_CMD, "fephy_init=" + FEPHY_INIT_CMD, "stock_bootcmd=" + STOCK_BOOTCMD, "0", "[exit 0]"]
    if out.split("\n") != want:
        bad.append("the environment reads %r" % out[:300])
    if bad:
        raise Stop("installed, but on the eMMC: %s -- do not reboot; look at the page (log: %s)"
                   % ("; ".join(bad), args.log))
    print("on the eMMC, read by the page: kfboot is uImage-final, bootcmd/fephy_init/kfboot_cmd/stock_bootcmd as the "
          "install writes them, misc zero", flush=True)
    print("\nrebooting into Debian from the eMMC (the page's reboot) ...", flush=True)
    before = known_host_key(ip)
    try:
        page(ip, "cgi-bin/reboot", timeout=5)
    except OSError:
        pass                                      # it answers first and restarts a second later; or it went already
    t0 = time.monotonic()
    while time.monotonic() - t0 < 60:             # the page goes away
        try:
            page(ip, "cgi-bin/status", timeout=3)
            time.sleep(2)
        except (OSError, ValueError):
            break
    key = None
    while time.monotonic() - t0 < 300:
        key = host_key(ip)                        # sshd: the rescue system has none
        if key:
            break
        time.sleep(4)
    if not key:
        raise Stop("no sshd answered at %s within %.0f s: Debian did not come up from the eMMC, or its network did "
                   "not.  The box cannot be reached without a console now (log: %s)" % (ip, time.monotonic() - t0, args.log))
    print("sshd answers at %s after %.0f s, host key %s" % (ip, time.monotonic() - t0, key.split()[1][:24] + "..."))
    if key != before:
        print("  the host key is a new one, as a fresh install makes it: this Mac's known_hosts still has the previous "
              "system's.  `ssh-keygen -R %s` drops it." % ip)
    box = "root@%s" % ip
    r = subprocess.run(["ssh"] + SSH_OPTS + [box, "cat /proc/cmdline; cat /sys/block/mmcblk0/ro; findmnt -no SOURCE,FSTYPE,OPTIONS /; "
                                             "cat /sys/block/mmcblk0/queue/max_segment_size; sha256sum /boot/uImage; "
                                             "systemctl is-system-running --wait; systemctl --failed --no-legend; "
                                             "head -c 4096 /dev/mmcblk0p16 | tr -d '\\000' | wc -c"],
                       capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        if PROFILE != "full":
            how = ("the %s image gives root its default password (tools/mainline/kf-default-password.txt), which "
                   "the first login makes you change; or set one on the page before the reboot (mount the root "
                   "filesystem there)" % PROFILE)
        else:
            how = "root's password is the one of the release (%s) or the one set on the page" % ROOT_PASSWORD
        print("  no login without a password (this Mac's key is not in the new system): the look inside needs one.  "
              "%s." % how, flush=True)
        print("Done: Debian answers from the eMMC with new ssh host keys (log: %s)" % args.log, flush=True)
        key_reader_again()
        return 0
    lines = r.stdout.split("\n")
    print("\nDebian is up from the eMMC:", flush=True)
    for name, value in (("cmdline", lines[0]), ("eMMC ro", lines[1]), ("root", lines[2]), ("max_segment_size", lines[3]),
                        ("/boot/uImage", lines[4]), ("system", lines[5]), ("failed units", lines[6:])):
        print("  %-17s %s" % (name, value if isinstance(value, str) else " | ".join(value)), flush=True)
    ok = True
    if "root=/dev/mmcblk0p19 rootwait rw" not in lines[0] or ramboot.EMMC_RW_ARG not in lines[0]:
        print("!! the command line is not the final image's", flush=True)
        ok = False
    if lines[1].strip() != "0" or "rw" not in lines[2].split(","):
        print("!! the root file system is not writable (ro=%s, %s)" % (lines[1].strip(), lines[2]), flush=True)
        ok = False
    if not adma_fixed({"cat /sys/block/mmcblk0/queue/max_segment_size": [lines[3].strip()]}):
        print(adma_warning({"cat /sys/block/mmcblk0/queue/max_segment_size": [lines[3].strip()]}), flush=True)
    if not lines[4].startswith(uimage):
        print("!! /boot/uImage is not uImage-final", flush=True)
        ok = False
    key_reader_again()
    print("Done: Debian runs from the eMMC, installed through the page%s (log: %s)" % (
        ", writable" if ok else ", SEE ABOVE", args.log), flush=True)
    return 0 if ok else 1


def key_reader_again():
    """The reader of the board key lives in RAM on the box (/run): a reboot ends it."""
    reader = os.path.join(HERE, "kf-rescuekey.sh")
    if os.path.exists(reader):
        subprocess.run(["sh", reader, "start"], capture_output=True, text=True, timeout=40)


def cmd_pack(args):
    """A release as a directory to hand on (slim or desktop): the five files the rescue page installs from,
    the package list, a readme with the facts filled in (tools/mainline/kf-release-<profile>.md) and a
    checksum over all of them.  The five are copies, not links: stage() rewrites its own
    kf-install.sh, rootfs.sha256 and SHA256SUMS-install in place, so links to them would change
    with every stage (2026-12-09: a package verified all right, then did not after the next stage)."""
    stage()
    check()
    if PROFILE not in GIVEAWAY:
        raise Stop("the %s image is not given away: there is no readme to fill in (tools/mainline/kf-release-<profile>.md)"
                   % PROFILE)
    dest = args.dir or os.path.join(OUT, "release", "kf-debian13-%s-" % PROFILE + time.strftime("%Y%m%d"))
    os.makedirs(dest, exist_ok=True)
    for name in INSTALL_FILES:
        shutil.copyfile(os.path.join(HTTP, name), os.path.join(dest, name))
    shutil.copyfile(os.path.join(rootfs_dir(), "packages.txt"), os.path.join(dest, "PACKAGES.txt"))
    squashfs = os.path.join(dest, "rootfs.squashfs")
    built = time.localtime(os.path.getmtime(os.path.join(rootfs_dir(), "rootfs.squashfs")))   # the original, not the copy
    facts = {
        "KERNEL": sha256(os.path.join(dest, "uImage-final"))[:16],
        "KERNEL_BYTES": "%d" % os.path.getsize(os.path.join(dest, "uImage-final")),
        "SQUASHFS": sha256(squashfs)[:16],
        "SQUASHFS_BYTES": "%d" % os.path.getsize(squashfs),
        "SQUASHFS_MB": "%.0f" % (os.path.getsize(squashfs) / 1e6),
        "FILES": "%d" % sum(1 for l in open(os.path.join(dest, "rootfs.sha256"), "rb").read().split(b"\n") if l),
        "PACKAGES": "%d" % sum(1 for l in open(os.path.join(dest, "PACKAGES.txt"), encoding="utf-8") if l.strip()),
        "DATE": time.strftime("%Y-%m-%d %H:%M", built),
        "ROOT_PASSWORD": default_password(),           # said in the readme: the first login makes it changed
    }
    readme = open(os.path.join(HERE, "kf-release-%s.md" % PROFILE), encoding="utf-8").read()
    for key, value in facts.items():
        readme = readme.replace("{{%s}}" % key, value)
    left = re.findall(r"\{\{[A-Z_]+\}\}", readme)
    if left:
        raise Stop("the readme template has facts this pack does not know: %s" % " ".join(sorted(set(left))))
    with open(os.path.join(dest, "README.md"), "w", encoding="utf-8") as fp:
        fp.write(readme)
    with open(os.path.join(dest, "SHA256SUMS"), "w") as fp:
        for name in INSTALL_FILES + ("PACKAGES.txt", "README.md"):
            fp.write("%s  %s\n" % (sha256(os.path.join(dest, name)), name))
    print("packed: %s" % dest)
    for name in INSTALL_FILES + ("PACKAGES.txt", "README.md", "SHA256SUMS"):
        print("  %-20s %10d bytes" % (name, os.path.getsize(os.path.join(dest, name))))
    print("  squashfs %s: %s bytes, %s files, %s packages; built %s; kernel %s" % (
        facts["SQUASHFS"], facts["SQUASHFS_BYTES"], facts["FILES"], facts["PACKAGES"], facts["DATE"], facts["KERNEL"]))
    print("  the stage (%s) holds the same files: install.py web --profile %s --write serves them" % (HTTP, PROFILE))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/cu.usbmodemLU_2022_88881")
    ap.add_argument("--adb", help="the box's stock Android, A.B.C.D:5555: to reboot it into U-Boot (not needed with "
                        "--at-prompt or --power-cycle, or --debian-console of run and kernel)")
    ap.add_argument("--box-ip", help="the box's address while U-Boot downloads from this computer (netmask "
                        "255.255.255.0: it has to reach this computer)")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--server-ip", help="this Mac (default: ipconfig getifaddr en1)")
    ap.add_argument("--at-prompt", action="store_true", help="the box already sits at fastboot#")
    ap.add_argument("--power-cycle", type=int, default=0, metavar="SECONDS",
                    help="no Android to reboot from: Ctrl+C is sent to the console until U-Boot's prompt shows, "
                         "for at most SECONDS (switch the box off and on meanwhile)")
    ap.add_argument("--log", help="console log (default: work/uart/<command>-NN.log)")
    ap.add_argument("--debian-console", action="store_true",
                    help="the box runs Debian from the eMMC: its root shell on the serial console reboots it "
                         "(password from work/mainline/out/rootfs/ROOT_PASSWORD.txt)")
    ap.add_argument("--profile", choices=("full", "slim", "desktop"), default="full",
                    help="which root filesystem goes into the stage: the full one (default), the slim one "
                         "(out/rootfs-slim; no graphics) or the desktop one (out/rootfs-desktop; Xfce).  The two to "
                         "give away have the image's default as root's password, changed at the first login, and "
                         "the rescue page installs them")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("stage", help="assemble the stage")
    sub.add_parser("check", help="check the images")
    pack = sub.add_parser("pack", help="a release to hand on as a directory (five files, checksums, readme): "
                                         "--profile slim or desktop")
    pack.add_argument("dir", nargs="?", help="where (default work/mainline/out/release/kf-debian13-<profile>-<date>)")
    rehearse = sub.add_parser("rehearse", help="run both scripts against a fake eMMC in a container (development "
                                          "scripts of the research folder, not of this repository)")
    rehearse.add_argument("--skip-restore", action="store_true", help="leave out the 7.2 GiB restore part")
    rehearse.add_argument("--full", action="store_true", help="print the scripts' output too")
    run = sub.add_parser("run", help="boot the installer image")
    run.add_argument("--write", action="store_true", help="install (overwrites the stock Android)")
    run.add_argument("--stay", action="store_true", help="leave the installer system running after the checks")
    run.add_argument("--ignore-fephy", action="store_true", help="go on although U-Boot leaves the FEPHY differently")
    run.add_argument("--diag", default=DIAG_DEBIAN, help="after the install (none to skip)")
    sub.add_parser("dress", help="try the boot path from the eMMC on the box, Android untouched")
    kernel = sub.add_parser("kernel", help="boot the installer image and say which kernel the eMMC has")
    kernel.add_argument("--write", action="store_true", help="put uImage-final on the eMMC (an installed box)")
    kernel.add_argument("--stay", action="store_true", help="leave the installer system running afterwards")
    restore = sub.add_parser("restore", help="put the stock Android back")
    restore.add_argument("--yes", action="store_true", help="really overwrite the eMMC")
    web = sub.add_parser("web", help="a fresh Debian through the rescue system's page: no console, no TFTP")
    web.add_argument("--write", action="store_true", help="install (everything on the eMMC's Debian is gone)")
    web.add_argument("--rescue-ip", required=True, help="where the rescue system's page is (A.B.C.D)")
    web.add_argument("--http-port", type=int, default=8000, help="where this Mac serves the stage")
    web.add_argument("--timeout", type=int, default=1800, help="seconds the install job may take")
    web.add_argument("--test-disk", metavar="/dev/loopN",
                     help="a rehearsal (kf_rescue.py installtest): the page's disk is this loop device and its flash "
                          "targets are RAM disks; the box is not rebooted at the end")
    args = ap.parse_args()
    args.log = args.log or next_log({"run": "install"}.get(args.command, args.command))
    args.stay = getattr(args, "stay", False)
    global PROFILE
    PROFILE = args.profile
    try:
        if args.command in ("run", "kernel", "dress", "restore"):
            missing = ramboot.missing_addresses(SimpleNamespace(
                box_ip=args.box_ip, adb=args.adb, at_prompt=args.at_prompt, power_cycle=args.power_cycle,
                from_debian=args.debian_console and args.command in ("run", "kernel")))   # only run and kernel can
                                                                                   # start from Debian's console
            if missing:
                raise Stop("no address, or not a proper one, was given for:\n   " + "\n   ".join(missing))
        if PROFILE != "full" and args.command in ("run", "kernel", "dress", "restore"):
            # Their installer system is the staged root filesystem booted into RAM and logged into on the
            # console with ROOT_PASSWORD.txt, which is the full image's password, not the default of an
            # image to give away.  (The kernel of a box that runs such an image is changed with `kernel
            # --write` just the same: it always boots the full one.)
            raise Stop("`%s` boots the staged root filesystem as its installer system and logs into it with the "
                       "password of the full image, which the %s image does not have: run it without "
                       "--profile (it installs nothing but the kernel).  The %s image is installed with "
                       "`web --profile %s` or from the rescue page." % (args.command, PROFILE, PROFILE, PROFILE))
        if args.command == "stage":
            stage()
            print("stage: %s (profile %s)" % (STAGE, PROFILE))
        elif args.command == "check":
            check()
        elif args.command == "rehearse":
            return cmd_rehearse(args)
        elif args.command == "run":
            cmd_run(args)
        elif args.command == "dress":
            return cmd_dress(args)
        elif args.command == "kernel":
            return cmd_kernel(args)
        elif args.command == "restore":
            cmd_restore(args)
        elif args.command == "web":
            return cmd_web(args)
        elif args.command == "pack":
            return cmd_pack(args)
    except Stop as exc:
        print("!! %s" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
