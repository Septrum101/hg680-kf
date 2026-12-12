#!/usr/bin/env python3
"""Verify the eMMC backup and write <out>/manifest.json.

    python3 tools/backup_manifest.py --out work/emmc-backup                 # verify everything
    python3 tools/backup_manifest.py --out work/emmc-backup --allow-missing # partial backups are OK

Every partition image is re-hashed (CRC32 + SHA-256) and compared with the .crc/.sha256 sidecars
written by the dump tools and with the size the partition table promises (the table itself is read
back from the bootargs partition image). Older copies kept in <out>/snapshots are hashed as well.
Exit code 1 when a partition is missing or mismatched.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from uboot_dump import DEFAULT_PARTS, USER_MIB, parse_blkdevparts  # noqa: E402

MIB = 1024 * 1024
BOOT_MIB = 4
DEVICE = "FiberHome HG680-KF (Hi3798MV320, Android 9, build FVOS_HISI_9_CMCCSICHUAN)"
EMMC = {"model": "SPeMM (Manufacturer ID 0xea, MMC 5.1)", "user_area_bytes": USER_MIB * MIB,
        "boot_partition_bytes": BOOT_MIB * MIB, "rpmb_bytes": BOOT_MIB * MIB, "note": "RPMB not dumped"}
# Android mounts these read-write (vendor/etc/fstab.bigfish), so their content changes with every
# Android boot: the image is the state at dump time, read while nothing was mounted.
LIVE = {"cache", "securestore", "private", "backup", "cmcc", "userdata"}
NOTES = [
    "There is no GPT on this eMMC: the partition table is the blkdevparts= line of the bootargs "
    "partition and is reproduced under partitions (offsets/sizes in bytes).",
    "written_by_android marks the partitions Android mounts read-write; their images are only as "
    "current as the dump and were read while nothing was mounted (box kernel, busybox as init).",
    "The tftpput copies of securestore and private predate a few Android boots and differ from the "
    "backup only in the ext4 superblock's lifetime-writes counter (private also in its journal "
    "sequence); they are kept under snapshots/ and are not part of the verified set.",
    "RPMB and the eMMC's enhanced/general-purpose areas were not dumped; boot0/boot1 are the two "
    "eMMC boot partitions.",
    "Checks done on 2026-12-03 after the dump: every ext4 image passed `e2fsck -fn` (read-only); the "
    "six Linux-dumped partitions were compared with independently realigned copies of a 22:30 dump "
    "taken with a 1 MiB offset bug (work/emmc-backup-realigned): system and vendor are identical, "
    "cache/backup/cmcc differ only in superblock/journal blocks and userdata in 511 of 58848 64 KiB "
    "blocks, all explained by Android running in between (it mounts them read-write).",
]


def hash_file(paths):
    """CRC32 + SHA-256 over the concatenated files (a partition may come in .partNN pieces)."""
    crc, sha, size = 0, hashlib.sha256(), 0
    head = b""
    for p in paths:
        with open(p, "rb") as f:
            while True:
                b = f.read(8 * MIB)
                if not b:
                    break
                if len(head) < 4096:
                    head += b[:4096 - len(head)]
                crc = zlib.crc32(b, crc)
                sha.update(b)
                size += len(b)
    return crc & 0xFFFFFFFF, sha.hexdigest(), size, head


def fstype(head):
    """Informational: what the first bytes of the image look like."""
    magic = {
        b"ANDROID!": "android boot image", b"\x27\x05\x19\x56": "uImage", b"\xd7\xb7\xab\x1e": "hisilicon dtbo",
        b"\xd0\x0d\xfe\xed": "dtb", b"\x1f\x8b\x08": "gzip", b"\xfd7zXZ\x00": "xz", b"\x5d\x00\x00": "lzma",
        b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpeg", b"UBI#": "ubi", b"\x3a\xff\x26\xed": "android sparse",
        b"CrAmFs": "erofs (compressed)", b"\xe2\xe1\xf5\xe0": "erofs",
    }
    for m, name in magic.items():
        if head.startswith(m):
            return name
    if is_ext4(head):
        return "ext4"
    if head[1024:1028] == b"\x10\x20\xf5\xf2":
        return "f2fs"
    if not head.strip(b"\xff\x00"):
        return "empty"
    return "raw/unknown"


def is_ext4(head):
    return len(head) >= 1082 and head[1080:1082] == b"\x53\xef"


def ext4_state(head):
    """Superblock s_state: 1 clean, 2 not clean (journal recovery pending at the next mount), 3 errors."""
    if not is_ext4(head):
        return None
    return {1: "clean", 2: "not clean (journal recovery pending)", 3: "errors"}.get(
        struct.unpack_from("<H", head, 1024 + 58)[0], "unknown")


def read_sidecar(path):
    try:
        with open(path) as f:
            return f.read().split()
    except OSError:
        return None


def describe(name, paths, crc, sha, size, head):
    return {"name": name, "file": paths[0] if len(paths) == 1 else paths, "size_bytes": size,
            "crc32": "%08x" % crc, "sha256": sha, "fstype": fstype(head), "fs_state": ext4_state(head)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="work/emmc-backup")
    ap.add_argument("--allow-missing", action="store_true", help="exit 0 even if partitions are missing")
    args = ap.parse_args()

    parts = None
    try:
        with open(os.path.join(args.out, "p_bootargs.bin"), "rb") as f:
            parts = parse_blkdevparts(f.read().decode("latin-1"))
    except OSError:
        pass
    parts = parts or DEFAULT_PARTS

    rows, problems, off = [], [], 0
    for name, fn in (("boot0", "boot0.bin"), ("boot1", "boot1.bin")):
        p = os.path.join(args.out, fn)
        row = {"name": name, "file": fn, "size_bytes": BOOT_MIB * MIB}
        if os.path.exists(p):
            crc, sha, size, head = hash_file([p])
            side = read_sidecar(p + ".crc")
            row.update(describe(name, [fn], crc, sha, size, head), size_bytes=BOOT_MIB * MIB,
                       size_ok=size == BOOT_MIB * MIB, crc_ok=bool(side) and int(side[0], 16) == crc)
        else:
            row["missing"] = True
            problems.append("%s missing" % name)
        rows.append(row)

    total = USER_MIB * MIB
    for idx, (name, mib) in enumerate(parts, start=1):
        size = int(round(mib * MIB)) if mib else total - off
        row = {"index": idx, "name": name, "offset_bytes": off, "size_bytes": size,
               "size_mib": round(size / MIB, 2), "written_by_android": name in LIVE}
        off += size
        fn = "p_%s.bin" % name
        piece = re.compile(r"^p_%s\.part\d+\.bin$" % re.escape(name))
        cands = sorted(f for f in os.listdir(args.out) if piece.match(f))
        if os.path.exists(os.path.join(args.out, fn)):
            files = [fn]
        elif cands:
            files = cands
        else:
            files = []
        if not files:
            row["missing"] = True
            problems.append("%s missing" % name)
            rows.append(row)
            continue
        paths = [os.path.join(args.out, f) for f in files]
        crc, sha, size, head = hash_file(paths)
        side_crc = read_sidecar(paths[0].replace(".part00", "") + ".crc") if len(files) == 1 else None
        side_sha = read_sidecar(os.path.join(args.out, fn + ".sha256"))
        row.update(describe(name, files, crc, sha, size, head),
                   method="linux dd|nc" if side_sha else "u-boot tftpput",
                   size_ok=size == row["size_bytes"], crc_ok=bool(side_crc) and int(side_crc[0], 16) == crc,
                   sha_ok=bool(side_sha) and side_sha[0] == sha)
        if not row["size_ok"]:
            problems.append("%s: %d bytes, expected %d" % (name, size, row["size_bytes"]))
        if not row["crc_ok"]:
            problems.append("%s: crc sidecar missing or different" % name)
        if side_sha and not row["sha_ok"]:
            problems.append("%s: sha256 sidecar different" % name)
        rows.append(row)

    # older copies of partitions that changed since they were dumped (see linux_dump.py)
    snapshots = []
    snapdir = os.path.join(args.out, "snapshots")
    for f in sorted(os.listdir(snapdir)) if os.path.isdir(snapdir) else []:
        m = re.match(r"^p_(\w+)\.tftp-(\d{8}-\d{4})\.bin$", f)
        if not m:
            continue
        crc, sha, size, head = hash_file([os.path.join(snapdir, f)])
        side = read_sidecar(os.path.join(snapdir, f + ".crc"))
        snapshots.append(dict(describe(m.group(1), ["snapshots/" + f], crc, sha, size, head),
                              dumped=m.group(2), crc_ok=bool(side) and int(side[0], 16) == crc))
        if not snapshots[-1]["crc_ok"]:
            problems.append("snapshot %s: crc sidecar missing or different" % f)

    manifest = {
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "device": DEVICE, "emmc": EMMC, "block_size": 512, "notes": NOTES,
        "source": "boot partitions and small partitions: U-Boot mmc read + tftpput (CRC32 checked by "
                  "U-Boot crc32 and again here); large partitions and the partitions Android writes: "
                  "the box's own kernel with init=/bin/busybox -- sh -s, dd | nc over TCP (CRC32 + "
                  "SHA-256 computed by the receiver; offsets validated by re-reading every tftpput "
                  "partition and comparing CRC32s)",
        "boot_partitions": [r for r in rows if "index" not in r],
        "partitions": [r for r in rows if "index" in r],
        "snapshots": snapshots,
        "summary": {"partitions": len(parts),
                    "complete": sum(1 for r in rows if "index" in r and not r.get("missing")
                                    and r.get("size_ok") and r.get("crc_ok")),
                    "boot_partitions_ok": sum(1 for r in rows if "index" not in r and not r.get("missing")
                                              and r.get("size_ok") and r.get("crc_ok")),
                    "dumped_bytes": sum(r.get("size_bytes", 0) for r in rows if not r.get("missing")),
                    "problems": problems},
    }
    with open(os.path.join(args.out, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print("%-13s %11s %-24s %-5s %-10s %-16s %s" % ("partition", "bytes", "file", "size", "crc32", "type", "state"))
    for r in rows:
        if r.get("missing"):
            print("%-13s %11s %-24s %s" % (r["name"], "", "", "MISSING"))
            continue
        note = "" if r["crc_ok"] else "(no/other crc sidecar)"
        state = r.get("fs_state") or ("android-writable" if r.get("written_by_android") else "")
        print("%-13s %11d %-24s %-5s %s  %-16s %s %s" % (
            r["name"], r["size_bytes"], r["file"] if isinstance(r["file"], str) else "parts",
            "ok" if r["size_ok"] else "BAD", r["crc32"], r["fstype"], state, note))
    for s in snapshots:
        print("%-13s %11d %-24s       %s  %-16s %s%s" % (
            "snapshot " + s["name"], s["size_bytes"], s["file"], s["crc32"], s["fstype"], s["fs_state"] or "",
            "" if s["crc_ok"] else "(no/other crc sidecar)"))
    s = manifest["summary"]
    print("complete: %d/%d partitions (%d/2 boot partitions), %.3f GiB dumped, %d problem(s)" % (
        s["complete"], s["partitions"], s["boot_partitions_ok"], s["dumped_bytes"] / 2.0 ** 30, len(problems)))
    for p in problems:
        print("  ! " + p)
    sys.exit(0 if args.allow_missing or not problems else 1)


if __name__ == "__main__":
    main()
