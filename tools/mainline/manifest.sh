#!/usr/bin/env bash
# rootfs.sha256: every file of the root filesystem directory with its sha256.  It is the reference
# the installer checks against, twice (tools/mainline/kf-install.sh): the squashfs before anything
# is written, and the installed system after it has been written and read back from the eMMC.
# 2026-12-05, the first real install: one file came out wrong on the eMMC (44 KiB of bluetoothd
# were the data of another file) and nothing reported it, because nothing compared.
#
# Runs as root inside the linux/arm64 build container:
#   bash tools/mainline/run.sh manifest.sh       # make the manifest and prove that the squashfs
#                                                # reads back as it
# rootfs.sh does the same after it has made a new squashfs.
#
# Environment: ML_OUT (release dir) ML_WORK (scratch volume) ML_ROOTFS (scratch rootfs directory)
#              KF_PROFILE (full, slim, desktop: which of the three root filesystems of rootfs.sh)
set -euo pipefail
: "${ML_OUT:?}" "${ML_WORK:?}"
case ${KF_PROFILE:-full} in
    full) root=${ML_ROOTFS:-$ML_WORK/rootfs-trixie}; out="$ML_OUT/rootfs" ;;
    slim) root=${ML_ROOTFS:-$ML_WORK/rootfs-trixie-slim}; out="$ML_OUT/rootfs-slim" ;;
    desktop) root=${ML_ROOTFS:-$ML_WORK/rootfs-trixie-desktop}; out="$ML_OUT/rootfs-desktop" ;;
    *) echo "unknown KF_PROFILE '${KF_PROFILE}' (full, slim or desktop)" >&2; exit 1 ;;
esac
export LC_ALL=C DEBIAN_FRONTEND=noninteractive

apt-get update -qq
apt-get install -y -qq --no-install-recommends squashfs-tools >/dev/null

echo "== manifest of $root"
# The same walk and the same names as on the box: find in C order, one "sha256  ./path" per file.
# A name with a newline or a backslash is printed with a leading backslash; the installer repairs
# files by name and cannot handle those, so there must not be any.
( cd "$root" && find . -path ./boot -prune -o -type f -print0 | sort -z | xargs -0 sha256sum ) >"$out/rootfs.sha256"
files=$(wc -l <"$out/rootfs.sha256")
odd=$(grep -c -v -E '^[0-9a-f]{64}  \./[^\\]+$' "$out/rootfs.sha256" || true)
[ "$odd" = 0 ] || { echo "$odd lines of the manifest are not \"sha256  ./path\" (a name with a newline or a backslash?)" >&2; exit 1; }
[ "$files" -gt 1000 ] || { echo "the manifest lists only $files files" >&2; exit 1; }
echo "$files files, $(cut -c1-64 "$out/rootfs.sha256" | sha256sum | cut -c1-16) over their hashes"

echo "== the squashfs reads back as the manifest"
sq=/tmp/kf-manifest-sq
rm -rf "$sq"
unsquashfs -q -no-xattrs -d "$sq" "$out/rootfs.squashfs" >/dev/null
( cd "$sq" && sha256sum --quiet -c "$out/rootfs.sha256" ) && echo "squashfs: every file reads back as the manifest"
extra=$(cd "$sq" && find . -type f | wc -l)
[ "$extra" = "$files" ] || { echo "the squashfs has $extra files, the manifest $files" >&2; exit 1; }
rm -rf "$sq"
ls -la "$out/rootfs.sha256" "$out/rootfs.squashfs"
