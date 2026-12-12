#!/usr/bin/env python3
"""Build the small initramfs used to boot the box into plain Linux for a fast eMMC dump.

    python3 tools/mk_dump_initramfs.py --busybox work/fhupgrade-recovery/vendor/bin/busybox \
        --out-dir work/initramfs --ip <the box>/24

(--busybox = the static 32-bit ARM BusyBox of the box's vendor partition; the copy above was taken
from work/emmc-backup/p_vendor.bin, where /bin/busybox can be read again with debugfs.)

Writes dump-initramfs.cpio.gz (newc cpio) and dump-initramfs.uimg (same data behind a legacy
uImage header, which is what U-Boot's `bootm` wants for a ramdisk). /init mounts the basics,
brings up eth0 with a static address, feeds /dev/watchdog if there is one, and starts a root
shell on the serial console (prompt "DUMP# "). Nothing in it writes to any block device.
"""
import argparse
import gzip
import os
import struct
import time
import zlib

IH_MAGIC = 0x27051956
IH_OS_LINUX, IH_ARCH_ARM, IH_TYPE_RAMDISK, IH_COMP_GZIP = 5, 2, 3, 1

INIT = r"""#!/bin/sh
# dump initramfs: root shell on the serial console, eMMC is only ever read.
export PATH=/bin:/sbin
export PS1='DUMP# '
mount -t proc proc /proc
/bin/busybox --install -s 2>/dev/null
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev 2>/dev/null || { mount -t tmpfs tmpfs /dev; /bin/busybox mdev -s; }
mkdir -p /dev/pts && mount -t devpts devpts /dev/pts
mount -t tmpfs tmpfs /tmp
if [ -e /dev/watchdog ]; then
	( while :; do echo 1 > /dev/watchdog 2>/dev/null; sleep 1; done ) &
	echo "watchdog keeper started"
fi
echo "=== DUMP-READY $(cat /proc/version)"
echo "net ifaces: $(ls /sys/class/net | tr '\n' ' ')  block devices: $(ls /dev/mmcblk* 2>/dev/null | tr '\n' ' ')"
ip link set lo up
ip link set eth0 up && ip addr add __IP__ dev eth0
ip addr show eth0 | head -n 3
exec setsid cttyhack sh
"""


def cpio_newc(entries):
    """entries: (name, mode, data_or_target, nlink, rdevmajor, rdevminor)."""
    out = bytearray()
    ino = 100
    for name, mode, data, nlink, rmaj, rmin in entries + [("TRAILER!!!", 0, b"", 1, 0, 0)]:
        ino += 1
        nb = name.encode() + b"\0"
        fields = (ino, mode, 0, 0, nlink, int(time.time()), len(data), 0, 0, rmaj, rmin, len(nb), 0)
        out += b"070701" + b"".join(b"%08X" % f for f in fields) + nb
        out += b"\0" * (-len(out) % 4)
        out += data
        out += b"\0" * (-len(out) % 4)
    out += b"\0" * (-len(out) % 512)
    return bytes(out)


def uimage(data, name):
    """Legacy uImage: 64-byte big-endian header; ih_hcrc is the CRC32 of the whole header with
    ih_hcrc zeroed (U-Boot's image_check_hcrc), ih_dcrc the CRC32 of the payload."""
    hdr = struct.pack(">IIIIIIIBBBB32s", IH_MAGIC, 0, int(time.time()), len(data), 0, 0,
                      zlib.crc32(data), IH_OS_LINUX, IH_ARCH_ARM, IH_TYPE_RAMDISK, IH_COMP_GZIP,
                      name.encode()[:31])
    assert len(hdr) == 64
    return hdr[:4] + struct.pack(">I", zlib.crc32(hdr)) + hdr[8:] + data


def check_uimage(img):
    """Recompute both checksums the way U-Boot does; returns a list of problems."""
    bad = []
    magic, hcrc, _, size, _, _, dcrc = struct.unpack(">7I", img[:28])
    if magic != IH_MAGIC:
        bad.append("magic")
    if len(img) != size + 64:
        bad.append("size field %d vs payload %d" % (size, len(img) - 64))
    if hcrc != zlib.crc32(img[:4] + b"\0" * 4 + img[8:64]):
        bad.append("header crc")
    if dcrc != zlib.crc32(img[64:]):
        bad.append("data crc")
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--busybox", required=True, help="static ARM busybox from the firmware (vendor/bin/busybox)")
    ap.add_argument("--out-dir", default="work/initramfs")
    ap.add_argument("--ip", required=True, help="static address of the box's eth0 while dumping, A.B.C.D/24")
    ap.add_argument("--name", default="dump-initramfs")
    args = ap.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)

    busybox = open(args.busybox, "rb").read()
    if busybox[:4] != b"\x7fELF" or busybox[4] != 1:
        raise SystemExit("%s is not a 32-bit ELF" % args.busybox)
    applets = ["sh", "ash", "mount", "dd", "nc", "ls", "cat", "ip", "sleep", "sha256sum", "setsid", "cttyhack"]
    entries = [
        (".", 0o040755, b"", 2, 0, 0),
        ("init", 0o100755, INIT.replace("__IP__", args.ip).encode(), 1, 0, 0),
        ("bin", 0o040755, b"", 2, 0, 0),
        ("bin/busybox", 0o100755, busybox, 1, 0, 0),
        ("dev", 0o040755, b"", 2, 0, 0),
        ("dev/console", 0o020600, b"", 1, 5, 1),
        ("dev/null", 0o020666, b"", 1, 1, 3),
        ("proc", 0o040755, b"", 2, 0, 0),
        ("sys", 0o040755, b"", 2, 0, 0),
        ("tmp", 0o041777, b"", 2, 0, 0),
        ("etc", 0o040755, b"", 2, 0, 0),
        ("sbin", 0o040755, b"", 2, 0, 0),
        ("usr", 0o040755, b"", 2, 0, 0),
        ("usr/bin", 0o040755, b"", 2, 0, 0),
        ("usr/sbin", 0o040755, b"", 2, 0, 0),
        ("root", 0o040700, b"", 2, 0, 0),
    ]
    for a in applets:
        entries.append(("bin/%s" % a, 0o120777, b"busybox", 1, 0, 0))

    cpio = cpio_newc(entries)
    gz = gzip.compress(cpio, 9)
    open(os.path.join(args.out_dir, args.name + ".cpio.gz"), "wb").write(gz)
    img = uimage(gz, args.name)
    open(os.path.join(args.out_dir, args.name + ".uimg"), "wb").write(img)
    bad = check_uimage(img)
    if bad:
        raise SystemExit("uImage self-check failed: " + ", ".join(bad))
    print("cpio %d bytes -> gzip %d -> uImage %d bytes (%s.uimg), checksums verified" % (
        len(cpio), len(gz), len(img), args.name))
    print("at 115200 baud ymodem takes roughly %d s" % (len(img) * 10 / 115200 + 5))


if __name__ == "__main__":
    main()
