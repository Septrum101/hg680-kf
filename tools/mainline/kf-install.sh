#!/bin/sh
# Installs Debian 13 onto the HG680-KF's eMMC.  Run as root inside the RAM "installer" system
# (the VARIANT=installer image, netbooted by tools/mainline/install.py), never in an installed
# system.  Everything it needs comes from the HTTP root that served the squashfs:
#   uImage-final        the final kernel image (VARIANT=final) for the kfboot partition
#   SHA256SUMS-install  "sha256  uImage-final", "sha256  rootfs.squashfs", "sha256  kf-install.sh"
#                       and "sha256  rootfs.sha256"
#   rootfs.sha256       "sha256  ./path" for every file of the rootfs (tools/mainline/manifest.sh):
#                       what the squashfs and the installed system are hashed against
#
# What it does, in order (each step is checked before the next one starts):
#   1. checks that it runs in the installer image with the Debian partition table and a writable
#      eMMC, and that the files are the published ones
#   1c. hashes every file of the squashfs and compares with rootfs.sha256.  Nothing is written
#      while the squashfs does not read back as its manifest.
#   2. writes 8 MiB of the unused dfx partition, reads it back from the eMMC, and puts its
#      content back: the eMMC's write path is known to work before Android is touched
#   3. writes uImage-final to kfboot (mmcblk0p18) and reads it back.  This is the point of no
#      return for the stock Android: kfboot covers the first 64 MiB of its system partition.
#   4. makes the ext4 root filesystem on mmcblk0p19 and copies the squashfs into it
#   4b. unmounts the copy, mounts it read-only and hashes every file as read from the eMMC against
#      rootfs.sha256; what differs is copied again, three rounds at most
#   5. adjusts the copy for a real disk (fstab, machine-id, ssh keys, fw_env.config, kernel updater)
#   6. checks the new filesystem unmounted, as read from the eMMC
#   7. changes the U-Boot environment (bootcmd; fephy_init and the stock bootcmd are kept)
#
# Everything that is read back is read after blockdev --flushbufs or after the filesystem was
# unmounted, so it comes from the eMMC and not from the page cache it was just written through.
# That is not a formality: on 2026-12-05 the first real install wrote one file wrong (44 KiB of
# bluetoothd came out as the data of another file) and nothing reported it, because the copy was
# only trusted.  The cause was the eMMC controller's ADMA, which carries data to 128 MiB lower
# when one DMA descriptor crosses a 128 MiB address boundary (kfmm.c found it; in the research folder since 2026-12-10);
# the kernel puts one descriptor per page since the images of 2026-12-05 19:35 (tools/mainline/
# build.sh), and the check stays: the copy is what the box will run from.  An unmount drops the
# page cache of the filesystem, so what the 4b hashes are the bytes on the eMMC.
#
# Rehearsal without a box: KF_REHEARSAL=1 KF_DISK=/dev/loopN KF_BASE=http://host:port with the
# squashfs mounted at /run/kf-ram/ro runs every step against that loop disk (partitions
# loopNp2, loopNp13, loopNp18 and loopNp19) and refuses real mmcblk devices.  KF_TEST_CORRUPT=path
# damages that file of the copy before 4b, to see 4b catch and repair it.
#
# From the rescue system, with neither console nor TFTP: KF_RESCUE=1 KF_BASE=http://host:port.  The
# install job there (tools/mainline/kf-rescue/usr/lib/kf-rescue/install) downloads this script
# from the same HTTP root with the files, mounts the squashfs, puts a writable layer in RAM over
# it and runs this script in a chroot of that with the paths it knows from the installer system;
# the kernel is the rescue image's, with the same eMMC driver and the same partition table.  Steps
# 1c to 7 are the same code; what differs is where the base comes from and which checks say that
# this is the system meant to run it.  A rehearsal of that job (a loop device named by the rescue
# system's test configuration) adds KF_RESCUE_TEST=1.
set -eu

disk=${KF_DISK:-/dev/mmcblk0}
dfx=${disk}p13                        # 20M(dfx): empty on this box, not used by Android: the write test
kfboot=${disk}p18                     # 64M(kfboot): the uImage, raw, from its first sector
root=${disk}p19                       # -(root)
bootargs=${disk}p2                    # the U-Boot environment: 64 KiB at offset 0
kfsrc=${KF_KFSRC:-/run/kf-ram/ro}     # the squashfs, mounted read-only by the initramfs
squashfs=${KF_SQUASHFS:-/run/kf-ram/img/rootfs.squashfs}
work=/run/kf-install
disk_bytes=7755268096                 # 15,147,008 sectors: the HG680-KF eMMC
boot_lba=0x6a000                      # 212 MiB: where the kfboot partition starts
fephy_init='mw.l f8a220cc 0;mw.l f8a220d0 100010;mw.l f8a22388 1;mw.l f8a223bc 10;mw.l f984300c 1f'
# 0x10000 sectors = 32 MiB: the window the stock flow keeps for its kernel (0x1FFBFC0 up to the DTB
# at 0x3FFC000).  Beyond it, from 0x053e0000, lie the firmware's log and dump buffers, so the image
# has to fit the window however large the kfboot partition is.
kfboot_cmd="mw.l 0x1fdffc0 0 1;mmc read 0 0x8020000 0x10000 0x1000;mmc read 0 0x1fdffc0 $boot_lba 0x10000;bootm 0x1fdffc0"
# This U-Boot has no `run` command (2026-12-05: "Unknown command 'run'"), so bootcmd is the whole
# command line, as the stock one is; fephy_init and kfboot_cmd stay in the environment as its parts.
new_bootcmd="$fephy_init;$kfboot_cmd"
# Root's password of the images to give away (slim, desktop), which the first login has to change
# (tools/mainline/rootfs.sh).  The same word as tools/mainline/kf-default-password.txt; install.py
# check holds them together.  It is said at the end, so that nobody has to look it up after the install.
default_password='fh123456'

fail() { echo "kf-install: $*" >&2; exit 1; }
step() { echo; echo "=== $*"; }

export LANG=C
umask 022
[ "$(id -u)" = 0 ] || fail "run as root"
for tool in wget sha256sum dd mkfs.ext4 cp e2fsck fw_printenv fw_setenv blockdev od cmp ssh-keygen; do
    command -v $tool >/dev/null || fail "$tool is missing"
done

if [ "${KF_REHEARSAL:-}" = 1 ]; then
    case $disk in
        /dev/loop*) ;;
        *) fail "rehearsal needs KF_DISK=/dev/loopN" ;;
    esac
    base=${KF_BASE:?KF_REHEARSAL=1 needs KF_BASE=http://host:port}
elif [ "${KF_RESCUE:-}" = 1 ]; then
    # In a chroot the root is found through the file system's type, not through /proc/mounts, which
    # lists the whole system's mounts with their paths outside the chroot.  Only the real eMMC is
    # installed onto: a loop device is what a rehearsal of the install job names, and is taken
    # only with KF_RESCUE_TEST=1 (the kernel's command line is the rehearsal host's then, so the
    # two checks of it are left to the real thing: the job checks them on the box).
    base=${KF_BASE:?KF_RESCUE=1 needs KF_BASE=http://host:port}
    case $disk in
        /dev/mmcblk0) ;;
        /dev/loop*) [ "${KF_RESCUE_TEST:-}" = 1 ] || fail "KF_RESCUE installs onto /dev/mmcblk0; a loop disk is for a rehearsal (KF_RESCUE_TEST=1)" ;;
        *) fail "KF_RESCUE installs onto /dev/mmcblk0, not $disk" ;;
    esac
    [ "$disk" != /dev/mmcblk0 ] || grep -q 'sdhci_hi3798mv320.kf_emmc_rw=1' /proc/cmdline \
        || fail "the kernel was started without sdhci_hi3798mv320.kf_emmc_rw=1"
    [ "$disk" != /dev/mmcblk0 ] || grep -q '64M(kfboot),-(root)' /proc/cmdline \
        || fail "the kernel does not use the Debian partition table"
    [ "$(stat -f -c %T /)" = overlayfs ] || fail "the root is not the RAM copy of the squashfs: not the rescue system's install job"
    [ "$disk" != /dev/mmcblk0 ] || [ "$(cat /sys/block/mmcblk0/ro)" = 0 ] || fail "the eMMC is read-only in this kernel"
else
    base=$(sed -n 's/.*kf_root_http=\([^ ]*\)\/rootfs\.squashfs.*/\1/p' /proc/cmdline)
    [ -n "$base" ] || fail "no kf_root_http= on the kernel command line: this is not the installer image"
    # the parameter goes by the driver's name in the kernel; its bare name there does nothing
    grep -q 'sdhci_hi3798mv320.kf_emmc_rw=1' /proc/cmdline \
        || fail "the kernel was started without sdhci_hi3798mv320.kf_emmc_rw=1"
    grep -q '64M(kfboot),-(root)' /proc/cmdline || fail "the kernel does not use the Debian partition table"
    awk '$2 == "/" && $3 == "overlay" { ok = 1 } END { exit !ok }' /proc/mounts \
        || fail "the root is not the RAM overlay: not the installer image"
    [ "$(cat /sys/block/mmcblk0/ro)" = 0 ] || fail "the eMMC is read-only in this kernel"
fi
[ -z "${KF_TEST_CORRUPT:-}" ] || [ "${KF_REHEARSAL:-}" = 1 ] || [ "${KF_RESCUE_TEST:-}" = 1 ] \
    || fail "KF_TEST_CORRUPT is for a rehearsal only"
[ "$(blockdev --getsize64 $disk)" = "$disk_bytes" ] || fail "$disk has an unexpected size"
[ "$(blockdev --getsize64 $dfx)" = 20971520 ] || fail "$dfx is not the 20 MiB of the stock dfx partition"
[ "$(blockdev --getsize64 $kfboot)" = 67108864 ] || fail "$kfboot is not 64 MiB"
[ "$(blockdev --getsize64 $root)" = $((disk_bytes - 212 * 1048576 - 64 * 1048576)) ] \
    || fail "$root has an unexpected size"
[ "$(blockdev --getsize64 $bootargs)" = 524288 ] || fail "$bootargs is not 512 KiB"
# The netboot init moves the tmpfs that carries the squashfs mount under the overlay that reads it,
# and the mount is lost on the way (2026-12-05: /run/kf-ram/ro was empty on the box; a rehearsal
# has the rootfs bind-mounted there).  The image is still in place: mount it again.
if [ ! -d $kfsrc/usr/lib/systemd/system ]; then
    mkdir -p $kfsrc
    mount -o loop,ro $squashfs $kfsrc 2>/dev/null || fail "cannot mount $squashfs at $kfsrc"
fi
[ -d $kfsrc/usr/lib/systemd/system ] || fail "$kfsrc is not the Debian squashfs"
[ -f $squashfs ] || fail "$squashfs is missing"
for dev in $dfx $kfboot $root; do
    awk -v d="$dev" '$1 == d { m = 1 } END { exit m }' /proc/mounts || fail "$dev is mounted"
done
printf '%s\n' "# HG680-KF: the U-Boot environment is the first 64 KiB of the bootargs partition" \
    "$bootargs 0x000000 0x10000" >/etc/fw_env.config
old=$(fw_printenv bootcmd 2>&1)
case $old in
    "bootcmd=$new_bootcmd") ;;                     # a second run finds what it set before
    bootcmd=*bootm\ 0x1FFBFC0*) ;;                 # the stock command
    *) fail "fw_printenv does not see the stock environment: $old" ;;
esac

step "1. downloads and checks"
mkdir -p $work
cd $work
wget -q "$base/SHA256SUMS-install" -O SHA256SUMS-install
wget -q "$base/uImage-final" -O uImage-final
grep ' uImage-final$' SHA256SUMS-install | sha256sum -c - || fail "uImage-final does not match its checksum"
want=$(awk '$2 == "rootfs.squashfs" { print $1 }' SHA256SUMS-install)
[ -n "$want" ] || fail "SHA256SUMS-install has no line for rootfs.squashfs"
[ "$(sha256sum $squashfs | cut -d' ' -f1)" = "$want" ] || fail "the squashfs is not the published one"
# The legacy uImage header (64 bytes): magic 27051956, data size (12) = file size - 64, load and
# entry point (16, 20) = 01FE0000 as pack_arm64.py lays it out, and at 28: Linux (5), ARM64 (22),
# kernel (2), uncompressed (0).
[ "$(od -An -tx1 -N4 uImage-final | tr -d ' ')" = 27051956 ] || fail "uImage-final is not a legacy uImage"
set -- $(od -An -tu1 -j12 -N4 uImage-final)
[ $(( ($1 << 24) + ($2 << 16) + ($3 << 8) + $4 )) = $(( $(stat -c %s uImage-final) - 64 )) ] \
    || fail "the uImage header does not describe the file"
[ "$(od -An -tx1 -j16 -N8 uImage-final | tr -d ' ')" = 01fe000001fe0000 ] || fail "the uImage is not packed for 0x01FE0000"
set -- $(od -An -tu1 -j28 -N4 uImage-final)
[ "$1 $2 $3 $4" = "5 22 2 0" ] || fail "the uImage is not an uncompressed ARM64 Linux kernel image"
size=$(stat -c %s uImage-final)
[ "$size" -le $((32 * 1048576 - 64)) ] || fail "the uImage is larger than the 32 MiB U-Boot reads at boot"
if grep -aq 'kf_root_http=' uImage-final; then fail "uImage-final is a netboot image"; fi
grep -aq 'root=/dev/mmcblk0p19' uImage-final || fail "uImage-final does not mount mmcblk0p19 as root"

step "1b. the manifest of the root filesystem"
wget -q "$base/rootfs.sha256" -O rootfs.sha256 || fail "cannot download rootfs.sha256"
grep ' rootfs.sha256$' SHA256SUMS-install | sha256sum -c - || fail "rootfs.sha256 does not match its checksum"
manifest=$work/rootfs.sha256
files=$(wc -l <$manifest)
[ "$files" -gt 1000 ] || fail "rootfs.sha256 lists only $files files"
odd=$(grep -c -v -E '^[0-9a-f]{64}  \./[^\\]+$' $manifest || true)
[ "$odd" = 0 ] || fail "rootfs.sha256 has $odd lines that are not \"sha256  ./path\""

# The names of the files that did not read back as the manifest, as sha256sum prints them on
# failure ("./path: FAILED", "./path: FAILED open or read" when it is missing).
failed() { sed -n 's/^\(\..*\): FAILED.*$/\1/p' "$1"; }

step "1c. the squashfs reads back as the manifest, every file"
# This runs before anything is written, and it leaves the page cache holding what was hashed, so
# the copy in 4. copies the very pages that just read back right.
sync
n=1
for round in 1 2 3; do
    if (cd $kfsrc && sha256sum --quiet -c $manifest) >$work/squashfs.out 2>&1; then
        n=0
    else
        n=$(grep -c ': FAILED' $work/squashfs.out || true)
    fi
    echo "round $round: $n of $files file(s) differ from the manifest"
    [ "$n" = 0 ] && break
    failed $work/squashfs.out | head -10 | sed 's/^/    /'
    sync
    echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true     # read the image again, not the pages just hashed
done
[ "$n" = 0 ] || fail "the squashfs does not read back as its manifest ($n file(s)): nothing was written, do not install from this squashfs"
found=$(cd $kfsrc && find . -type f | wc -l)
[ "$found" = "$files" ] || fail "$kfsrc has $found files and the manifest $files: not the same tree; nothing was written"
echo "squashfs: every file reads back as its manifest"

step "2. write test on $dfx: 8 MiB written, read back from the eMMC, original content back"
dd if=$dfx of=$work/dfx.before bs=1M count=8 status=none
echo "the first 8 MiB of dfx before: sha256 $(sha256sum $work/dfx.before | cut -c1-16)"
dd if=/dev/urandom of=$work/dfx.pattern bs=1M count=8 status=none
t0=$(date +%s)
dd if=$work/dfx.pattern of=$dfx bs=1M count=8 conv=fsync status=none
sync
blockdev --flushbufs $dfx
head -c 8388608 $dfx | cmp - $work/dfx.pattern || fail "the eMMC does not read back what was written to $dfx: Android is untouched"
dd if=$work/dfx.before of=$dfx bs=1M count=8 conv=fsync status=none
sync
blockdev --flushbufs $dfx
head -c 8388608 $dfx | cmp - $work/dfx.before || fail "the original content of $dfx did not come back"
echo "write test ok, $(( $(date +%s) - t0 )) s"

step "3. kfboot: uImage-final -> $kfboot, read back"
if [ "${KF_REHEARSAL:-}" != 1 ] && [ "${KF_RESCUE_TEST:-}" != 1 ]; then
    echo "From here on the stock Android will not boot any more (its system partition starts inside kfboot)."
fi
dd if=uImage-final of=$kfboot bs=4M conv=fsync
sync
blockdev --flushbufs $kfboot       # what is read back now comes from the eMMC, not the page cache
want=$(sha256sum uImage-final | cut -d' ' -f1)
got=$(head -c $size $kfboot | sha256sum | cut -d' ' -f1)
[ "$got" = "$want" ] || fail "$kfboot reads back differently than it was written: do not reboot"
head -c $size $kfboot | cmp - uImage-final || fail "$kfboot is not byte-for-byte identical: do not reboot"
echo "kfboot: $size bytes, sha256 $got, read back identical"

step "4. root filesystem on $root"
mkfs.ext4 -q -F -L KF_ROOT -m 1 $root
mkdir -p /mnt/kfroot
mount $root /mnt/kfroot
cp -a $kfsrc/. /mnt/kfroot/
# A rehearsal damages one file here to see step 4b catch it.
[ -z "${KF_TEST_CORRUPT:-}" ] || dd if=/dev/urandom of="/mnt/kfroot/$KF_TEST_CORRUPT" bs=4096 seek=100 count=11 conv=notrunc status=none

step "4b. the copy, unmounted and read back from the eMMC, hashed against the manifest"
# The unmount drops the page cache of the filesystem; the read-only mount reads the eMMC.
for round in 1 2 3; do
    sync
    umount /mnt/kfroot
    mount -o ro $root /mnt/kfroot
    if (cd /mnt/kfroot && sha256sum --quiet -c $manifest) >$work/readback.out 2>&1; then
        n=0
    else
        n=$(grep -c ': FAILED' $work/readback.out || true)
    fi
    echo "round $round: $n of $files file(s) differ from the manifest"
    [ "$n" = 0 ] && break
    # What is on the eMMC where a file differs: from which byte to which, and 32 bytes of it at
    # the start, the middle and the end of that range.  Enough to find where the data came from
    # (2026-12-05: 44 KiB of bluetoothd were the data of another file of the copy).
    failed $work/readback.out | head -10 | while IFS= read -r name; do
        set -- $(cmp -l "$kfsrc/$name" "/mnt/kfroot/$name" 2>/dev/null | sed -n '1p;$p' | awk '{print $1}')
        if [ -n "${1:-}" ]; then
            first=$1
            last=${2:-$1}
            echo "    $name: differing bytes $first..$last (byte numbers); the eMMC has there:"
            for pos in $first $(( (first + last) / 2 )) $((last > 32 ? last - 31 : last)); do
                echo "        at byte $pos:"
                dd if="/mnt/kfroot/$name" bs=1 skip=$((pos - 1)) count=32 2>/dev/null | od -An -tx1 | sed 's/^/          /'
            done
        else
            echo "    $name: missing, or not a file"
        fi
    done
    [ $round -lt 3 ] || break
    mount -o remount,rw /mnt/kfroot
    echo "copying them again"
    failed $work/readback.out >$work/again.list
    tr '\n' '\0' <$work/again.list >$work/again.list0
    (cd $kfsrc && xargs -0 -a $work/again.list0 cp -a --parents -t /mnt/kfroot) || fail "copying again did not work"
done
[ "$n" = 0 ] || fail "the copy does not read back from the eMMC as its manifest after three rounds ($n file(s)): do not reboot; the stock Android will not boot any more"
mount -o remount,rw /mnt/kfroot
echo "every file of the copy reads back from the eMMC as the manifest"
sync

step "5. the copy gets ready for a real disk"
cat >/mnt/kfroot/etc/fstab <<EOF
# HG680-KF with Debian 13.  The partition table is the kernel's own (blkdevparts on the command
# line; there is no on-disk table), so the device names are fixed:
#   mmcblk0p2   U-Boot environment    mmcblk0p18  kfboot: the kernel, a raw uImage
#   mmcblk0p19  this root filesystem, ext4 to the end of the eMMC
$root  /  ext4  defaults,noatime  0 1
EOF
: >/mnt/kfroot/etc/machine-id            # systemd generates one at the first boot
rm -f /mnt/kfroot/var/lib/dbus/machine-id
# The ssh host keys of the image are on the Mac too: new ones for the installed system
rm -f /mnt/kfroot/etc/ssh/ssh_host_*
chroot /mnt/kfroot ssh-keygen -A >/dev/null
printf '%s\n' "# HG680-KF: the U-Boot environment is the first 64 KiB of the bootargs partition" \
    "$bootargs 0x000000 0x10000" >/mnt/kfroot/etc/fw_env.config
mkdir -p /mnt/kfroot/boot /mnt/kfroot/usr/local/sbin
# An image to give away (/etc/kf-release names it: slim or desktop) gives root its default
# password, which the first login has to change: said again at the end.  (The full image carries
# the password of its own release.)
giveaway=
[ ! -e /mnt/kfroot/etc/kf-release ] || giveaway=1
cp uImage-final /mnt/kfroot/boot/uImage
cp SHA256SUMS-install /mnt/kfroot/boot/SHA256SUMS-install
cat >/mnt/kfroot/usr/local/sbin/kf-kernel-update <<'EOF'
#!/bin/sh
# Copy a uImage to the kfboot partition and read it back from the eMMC.  U-Boot runs at every
# boot:  mmc read 0 0x8020000 0x10000 0x1000; mmc read 0 0x1fdffc0 0x6a000 0x10000; bootm 0x1fdffc0
set -eu
img=${1:-/boot/uImage}
part=${KFBOOT:-/dev/mmcblk0p18}       # 64M(kfboot): only a rehearsal has another name for it
[ "$(id -u)" = 0 ] || { echo "root only" >&2; exit 1; }
[ "$(od -An -tx1 -N4 "$img" | tr -d ' ')" = 27051956 ] || { echo "$img is not a legacy uImage" >&2; exit 1; }
[ "$(od -An -tx1 -j16 -N8 "$img" | tr -d ' ')" = 01fe000001fe0000 ] || { echo "$img is not packed for 0x01FE0000" >&2; exit 1; }
[ "$(od -An -tu1 -j28 -N4 "$img" | tr -s ' \n' ' ')" = " 5 22 2 0 " ] || { echo "$img is not an uncompressed ARM64 kernel" >&2; exit 1; }
size=$(stat -c %s "$img")
[ "$size" -le $((32 * 1048576 - 64)) ] || { echo "$img is larger than the 32 MiB U-Boot reads at boot" >&2; exit 1; }
dd if="$img" of="$part" bs=4M conv=fsync status=none
sync
blockdev --flushbufs "$part"      # read back from the eMMC, not from the page cache
want=$(sha256sum "$img" | cut -d' ' -f1)
got=$(head -c "$size" "$part" | sha256sum | cut -d' ' -f1)
if [ "$want" = "$got" ]; then
    echo "kfboot updated: $img, sha256 $got"
else
    echo "kfboot reads back differently: do not reboot, write it again" >&2
    exit 1
fi
EOF
chmod 755 /mnt/kfroot/usr/local/sbin/kf-kernel-update
sync

step "6. the new filesystem, checked unmounted"
umount /mnt/kfroot
sync
blockdev --flushbufs $root         # e2fsck reads the eMMC, not what was just written
e2fsck -fn $root || fail "e2fsck complains about the new root filesystem"
mount -o ro $root /mnt/kfroot      # /boot/uImage as it is on the eMMC
cmp /mnt/kfroot/boot/uImage uImage-final || fail "/boot/uImage does not read back as uImage-final: do not reboot"
umount /mnt/kfroot

step "7. U-Boot environment"
old=$(fw_printenv bootcmd | cut -d= -f2-)
printf '%s\n' "$old" >$work/bootcmd.before
echo "bootcmd before: $old"
if [ "$old" != "$new_bootcmd" ]; then      # a second run keeps what the first one saved
    fw_setenv stock_bootcmd "$old"
fi
fw_setenv fephy_init "$fephy_init"
fw_setenv kfboot_cmd "$kfboot_cmd"
fw_setenv bootcmd "$new_bootcmd"
sync
blockdev --flushbufs $bootargs     # fw_printenv reads the eMMC, not what fw_setenv just wrote
fw_printenv bootcmd kfboot_cmd fephy_init stock_bootcmd
[ "$(fw_printenv bootcmd | cut -d= -f2-)" = "$new_bootcmd" ] || fail "bootcmd did not stick"
[ "$(fw_printenv kfboot_cmd | cut -d= -f2-)" = "$kfboot_cmd" ] || fail "kfboot_cmd did not stick"
[ "$(fw_printenv fephy_init | cut -d= -f2-)" = "$fephy_init" ] || fail "fephy_init did not stick"
sync
echo
echo "kf-install: done.  The next boot loads the kernel from $kfboot and mounts $root."
echo "Back to the stock Android: netboot the rescue image and run kf-restore.sh (tools/mainline/install.py restore)."
[ -z "$giveaway" ] || cat <<NOTE
This image gives root the password "$default_password".  The first login -- ssh or the console --
asks for a new one and does not let anything run before it is changed.  To choose one beforehand:
mount the root filesystem here, set the password, unmount, then reboot.  Lost: hold the board key
at power-on and set one on the page.
NOTE
