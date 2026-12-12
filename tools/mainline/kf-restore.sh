#!/bin/sh
# Puts the stock Android of the HG680-KF back onto its eMMC from the backup on the Mac.
#
# Run as root in the RAM "rescue" system: the VARIANT=rescue image, netbooted through U-Boot by
# tools/mainline/install.py (`restore`).  That kernel has the stock partition table and a
# writable eMMC, and the netboot works whatever is on the kfboot and root partitions.
#
#   KF_RESTORE=erase KF_BASE=http://10.0.0.199:8001 sh kf-restore.sh
#
# KF_BASE serves the backup (work/emmc-backup on the Mac) read-only and a SHA256SUMS-restore
# file with one "sha256  <file>" line per image.  kf-install.sh replaced the U-Boot environment
# and the Android system, cache, vendor, backup, private, cmcc and userdata partitions; every
# other partition was left alone, so they are left alone here too.  Each image is streamed from
# HTTP straight to its partition (nothing that large fits in RAM), then read back with the page
# cache dropped and compared with the checksum before the next one starts.  The environment
# comes last: until it is written U-Boot still boots Debian, never a half-restored Android.
#
# After it: the box runs the Android of 2026-12-03 again, without the adb enable patch, which
# was applied to the system partition a day after the backup was taken.
#
# Written for the BusyBox of the rescue image: no $((...)) (that shell has it disabled).
# Rehearsal without a box: KF_REHEARSAL=1 KF_DISK=/dev/loopN, and KF_ONLY="cache private"
# limits a run to a loop disk and to some of the partitions; mmcblk devices are refused.
set -eu

disk=${KF_DISK:-/dev/mmcblk0}
base=${KF_BASE:-}
only=${KF_ONLY:-}
work=/run/kf-restore

fail() { echo "kf-restore: $*" >&2; exit 1; }
devsectors() {   # size of a block device in 512-byte sectors, through /sys
    cat "/sys/class/block/$(basename "$(readlink -f "$1")")/size"
}
seconds() { echo "$2 $1" | awk '{ print $1 - $2 }'; }

export LANG=C
[ "$(id -u)" = 0 ] || fail "run as root"
[ "${KF_RESTORE:-}" = erase ] || { echo "kf-restore: this overwrites the eMMC; set KF_RESTORE=erase" >&2; exit 1; }
[ -n "$base" ] || fail "KF_BASE=http://host:port/ is missing: where the backup is served"
for tool in wget sha256sum dd cmp awk readlink which; do     # no `command` in this BusyBox shell
    which $tool >/dev/null 2>&1 || fail "$tool is missing"
done
if [ "${KF_REHEARSAL:-}" = 1 ]; then
    case $disk in
        /dev/loop*) ;;
        *) fail "rehearsal needs KF_DISK=/dev/loopN" ;;
    esac
else
    # the parameter goes by the driver's name in the kernel; its bare name there does nothing
    grep -q 'sdhci_hi3798mv320.kf_emmc_rw=1' /proc/cmdline \
        || fail "the kernel was started without sdhci_hi3798mv320.kf_emmc_rw=1"
    grep -q -- '-(userdata)' /proc/cmdline || fail "the kernel does not use the stock partition table"
    [ "$(cat /sys/block/mmcblk0/ro)" = 0 ] || fail "the eMMC is read-only in this kernel"
fi
[ "$(devsectors "$disk")" = 15147008 ] || fail "$disk is not 15147008 sectors"

# What kf-install.sh overwrote, in the order it is restored: the environment last.
#   name       partition  file            sectors of 512 bytes
#   bootargs   p2         p_bootargs.bin       1024   the U-Boot environment (stock bootcmd)
#   system     p18        p_system.bin       2457600
#   cache      p19        p_cache.bin        1638400
#   vendor     p20        p_vendor.bin        819200
#   backup     p21        p_backup.bin       1638400
#   private    p22        p_private.bin       102400
#   cmcc       p23        p_cmcc.bin          524288
#   userdata   p24        p_userdata.bin     7532544
set -- system:18:2457600 cache:19:1638400 vendor:20:819200 backup:21:1638400 \
    private:22:102400 cmcc:23:524288 userdata:24:7532544 bootargs:2:1024
[ -n "$only" ] || only="system cache vendor backup private cmcc userdata bootargs"

mkdir -p $work
cd $work
wget -q -O SHA256SUMS-restore "$base/SHA256SUMS-restore"
[ -s SHA256SUMS-restore ] || fail "SHA256SUMS-restore is empty"
for item; do
    part=${item%%:*}
    case " $only " in
        *" $part "*) ;;
        *) continue ;;
    esac
    rest=${item#*:}
    index=${rest%%:*}
    sectors=${rest#*:}
    dev=${disk}p$index
    [ -b "$dev" ] || fail "$dev is missing"
    [ "$(devsectors "$dev")" = "$sectors" ] || fail "$dev is not the $sectors sectors of the stock partition"
    file=p_$part.bin
    want=$(awk -v f="$file" '$2 == f { print $1 }' SHA256SUMS-restore)
    [ -n "$want" ] || fail "SHA256SUMS-restore has no line for $file"
    t0=$(date +%s)
    printf '%-9s %s -> %s (%s sectors) . ' "$part" "$file" "$dev" "$sectors"
    ( wget -q -O - "$base/$file" | dd of=$dev bs=4M 2>/dev/null ) &   # this BusyBox dd has no conv=fsync
    job=$!
    while kill -0 $job 2>/dev/null; do
        sleep 10
        printf '.'
    done
    echo ' '
    wait $job || fail "writing $file to $dev failed; run it again"
    sync                                  # and that is what conv=fsync would have done
    echo 3 >/proc/sys/vm/drop_caches     # so that the read-back comes from the eMMC
    got=$(sha256sum $dev | cut -d' ' -f1)
    [ "$got" = "$want" ] || fail "$dev does not read back as $file"
    echo "          sha256 ok, $(seconds "$t0" "$(date +%s)") s"
done
echo
echo "kf-restore: done: $only"
[ -n "${KF_ONLY:-}" ] && exit 0
echo "The next boot starts the stock Android (bootcmd is the stock one again)."
