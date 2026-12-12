#!/bin/sh
# Puts a new kernel image onto the eMMC of an installed HG680-KF, and nothing else.  Run as root
# inside the RAM "installer" system (tools/mainline/install.py kernel), which comes up through
# U-Boot and TFTP and does not read the kernel on the eMMC: should the write go wrong, that way in
# is still open.  It also writes with a kernel that has the eMMC's ADMA fix (tools/mainline/
# build.sh), which the kernel on the eMMC may not have.  Without KF_KERNEL_WRITE=1 it only looks.
#
# Everything it needs comes from the HTTP root that served the squashfs:
#   uImage-final        the final kernel image (VARIANT=final)
#   SHA256SUMS-install  "sha256  uImage-final"
#
# What it does, in order (each step is checked before the next one starts):
#   1. checks that it runs in the installer image, and that uImage-final is the published one and
#      is packed for this box
#   2. mounts the root partition read-only and makes sure it is the installed Debian (fstab,
#      /boot/uImage); says what kernel is on the eMMC now, and stops if it is already this one
#   3. the kernel partition: uImage-final goes to kfboot (mmcblk0p18), raw from its first sector,
#      and is read back from the eMMC and hashed.  Only when that is right:
#   4. the root filesystem: the old /boot/uImage is kept as /boot/uImage.previous, the new one
#      put in its place, and read back from the eMMC after the filesystem was unmounted
# The bootloader environment is not touched: bootcmd reads the kernel from kfboot.
#
# Rehearsal without a box: KF_REHEARSAL=1 KF_DISK=/dev/loopN KF_BASE=http://host:port against a
# loop disk the installer rehearsal has installed to (loopNp18, loopNp19), and refuses real
# mmcblk devices.
set -eu

disk=${KF_DISK:-/dev/mmcblk0}
kfboot=${disk}p18                     # 64M(kfboot): the uImage, raw, from its first sector
root=${disk}p19                       # -(root)
mnt=/mnt/kfroot
work=/run/kf-kernel

fail() { echo "kf-kernel: $*" >&2; exit 1; }
step() { echo; echo "=== $*"; }

export LANG=C
umask 022
[ "$(id -u)" = 0 ] || fail "run as root"
for tool in wget sha256sum dd blockdev; do
    command -v $tool >/dev/null || fail "$tool is missing"
done

if [ "${KF_REHEARSAL:-}" = 1 ]; then
    case $disk in
        /dev/loop*) ;;
        *) fail "a rehearsal needs KF_DISK=/dev/loopN" ;;
    esac
    base=${KF_BASE:?KF_REHEARSAL=1 needs KF_BASE=http://host:port}
else
    base=$(sed -n 's/.*kf_root_http=\([^ ]*\)\/rootfs\.squashfs.*/\1/p' /proc/cmdline)
    [ -n "$base" ] || fail "no kf_root_http= on the kernel command line: this is not the installer image"
    awk '$2 == "/" && $3 == "overlay" { ok = 1 } END { exit !ok }' /proc/mounts \
        || fail "the root is not the RAM overlay: not the installer image"
fi
[ "$(blockdev --getsize64 $kfboot)" = 67108864 ] || fail "$kfboot is not 64 MiB"
awk -v d="$kfboot" '$1 == d { m = 1 } END { exit m }' /proc/mounts || fail "$kfboot is mounted"
mkdir -p $work $mnt
cd $work

step "1. the image"
wget -q "$base/SHA256SUMS-install" -O SHA256SUMS-install || fail "cannot download SHA256SUMS-install"
wget -q "$base/uImage-final" -O uImage-final || fail "cannot download uImage-final"
grep ' uImage-final$' SHA256SUMS-install | sha256sum -c - || fail "uImage-final does not match its checksum"
# The legacy uImage header (64 bytes), as kf-install.sh reads it: magic 27051956, load and entry
# point = 01FE0000, Linux (5), ARM64 (22), kernel (2), uncompressed (0).
[ "$(od -An -tx1 -N4 uImage-final | tr -d ' ')" = 27051956 ] || fail "uImage-final is not a legacy uImage"
[ "$(od -An -tx1 -j16 -N8 uImage-final | tr -d ' ')" = 01fe000001fe0000 ] || fail "uImage-final is not packed for 0x01FE0000"
set -- $(od -An -tu1 -j28 -N4 uImage-final)
[ "$1 $2 $3 $4" = "5 22 2 0" ] || fail "uImage-final is not an uncompressed ARM64 Linux kernel image"
size=$(stat -c %s uImage-final)
[ "$size" -le $((32 * 1048576 - 64)) ] || fail "uImage-final is larger than the 32 MiB U-Boot reads at boot"
if grep -aq 'kf_root_http=' uImage-final; then fail "uImage-final is a netboot image"; fi
grep -aq 'root=/dev/mmcblk0p19' uImage-final || fail "uImage-final does not mount mmcblk0p19 as root"
new=$(sha256sum uImage-final | cut -d' ' -f1)
echo "uImage-final: $size bytes, sha256 $new"

step "2. what is on the eMMC now"
mount -o ro $root $mnt || fail "cannot mount $root read-only"
grep -q "$root  /  ext4" $mnt/etc/fstab || { umount $mnt; fail "$root is not the installed Debian (nothing mounts it as / in its fstab)"; }
[ -f $mnt/boot/uImage ] || { umount $mnt; fail "there is no /boot/uImage on $root: not an installed system"; }
old_boot=$(sha256sum $mnt/boot/uImage | cut -d' ' -f1)
umount $mnt
sync
blockdev --flushbufs $kfboot       # read back from the eMMC, not from the page cache
old_kfboot=$(head -c $size $kfboot | sha256sum | cut -d' ' -f1)
echo "/boot/uImage:                      $old_boot"
echo "kfboot's first $size bytes: $old_kfboot"
if [ "$old_boot" = "$new" ] && [ "$old_kfboot" = "$new" ]; then
    echo "kf-kernel: the eMMC already has this kernel: nothing to do"
    exit 0
fi
if [ -z "${KF_KERNEL_WRITE:-}" ]; then
    echo "kf-kernel: nothing was written (KF_KERNEL_WRITE=1 puts uImage-final on kfboot and /boot/uImage)"
    exit 0
fi

step "3. the kernel partition"
dd if=uImage-final of=$kfboot bs=4M conv=fsync status=none || fail "writing $kfboot failed: do not reboot; netboot the installer and run this again"
sync
blockdev --flushbufs $kfboot
have=$(head -c $size $kfboot | sha256sum | cut -d' ' -f1)
[ "$have" = "$new" ] || fail "kfboot does not read back as uImage-final ($have): do not reboot; netboot the installer and run this again"
echo "kfboot holds uImage-final, read back from the eMMC: $have"

step "4. the root filesystem"
mount $root $mnt || fail "cannot mount $root read-write (kfboot is done, /boot/uImage is not)"
if [ -e $mnt/boot/uImage.previous ]; then
    echo "/boot/uImage.previous is already there and stays"
else
    cp -a $mnt/boot/uImage $mnt/boot/uImage.previous || { umount $mnt; fail "cannot keep the old /boot/uImage"; }
fi
cp uImage-final $mnt/boot/uImage.next || { umount $mnt; fail "cannot copy uImage-final to /boot"; }
mv -f $mnt/boot/uImage.next $mnt/boot/uImage || { rm -f $mnt/boot/uImage.next; umount $mnt; fail "cannot replace /boot/uImage"; }
sync || { umount $mnt; fail "sync of $root failed"; }
umount $mnt || fail "cannot unmount $root"
mount -o ro $root $mnt
have=$(sha256sum $mnt/boot/uImage | cut -d' ' -f1)
umount $mnt
[ "$have" = "$new" ] || fail "/boot/uImage does not read back from the eMMC as uImage-final ($have); the kernel in kfboot is right, so the box boots"
echo
echo "kf-kernel: done.  kfboot and /boot/uImage hold uImage-final (sha256 $new); the kernel before it is /boot/uImage.previous."
