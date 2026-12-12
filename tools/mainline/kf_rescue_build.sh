#!/usr/bin/env bash
# The rescue image of the HG680-KF for its recovery partition: hold the board key (GPIO5_2) at
# power-on -- or leave the bootloader message "boot-recovery" in misc -- and the stock U-Boot
# boots this system: BusyBox, a web page that flashes kfboot and root or installs Debian afresh
# (the installer's own kf-install.sh, run in a chroot of the squashfs: usr/lib/kf-rescue/install),
# telnet, and a root shell on the serial console and on the screen.  tools/mainline/kf_rescue.py
# puts it on the box (check | test | apply | revert).
#
# Run it in the build container:    bash tools/mainline/run.sh kf_rescue_build.sh
# Again, on what a full build left in the volume:
#     sh work/mainline/evidence/rescue/repack.sh            steps 5-6 (PACK_ONLY=1): the packer or the
#                                                               image layout changed
#     sh work/mainline/evidence/rescue/repack.sh link       steps 4-6 (LINK_ONLY=1): something under
#                                                               tools/mainline/kf-rescue/ changed
#     sh work/mainline/evidence/rescue/repack.sh bb         steps 2-6 (BUSYBOX_ONLY=1): the BusyBox's
#                                                               configuration changed
#   The kernel options of step 3 (and the BusyBox's) are set by `repack.sh bb` only: steps 2-6.
#   The install job itself is rehearsed apart from step 6, which has no loop devices and a kernel
#   without zstd squashfs: tools/mainline/kf_rescue_install_rehearsal.sh (a privileged container).
#
# The release set is left alone.  In order:
#   1. tools/mainline/build.sh with VARIANT=rescue under the board name …-kfrescue (KF_DTS): the
#      patched kernel tree, the kernel configuration and the BusyBox sources, in the build
#      volume's own out-…-kfrescue-rescue directory.  (The release directory build.sh fills on the
#      way is removed again: what it holds is the BusyBox test system on this kernel, not the
#      image of the partition.)
#   2. BusyBox once more, in its own build directory (busybox-out-kfrescue), with what the page
#      needs: httpd with CGI, shell arithmetic (64 bit), dd with conv=fsync, blockdev, ...
#   3. the initramfs out of tools/mainline/kf-rescue/ (no test programs)
#   4. the kernel linked once more with that initramfs, the Debian partition table and the eMMC
#      writable, squashfs and overlayfs for the install (step 3), under its own name
#      (…-all-2g-kfrescue)
#   5. the image in the layout of the recovery partition (tools/mainline/kf_pack_recovery.py)
#   6. a rehearsal in this container (REHEARSAL=0 leaves it out): the page's own httpd and CGI
#      scripts in the extracted initramfs, files standing in for the partitions, driven through
#      HTTP by tools/mainline/kf_rescue_rehearsal.py
#
# KF_EXP=<name> [KF_LINUX_DIR=<tree>] (docker run ... -e KF_EXP=gmacfix ...): an experiment on this
# kernel, in directories of its own -- see below.  Step 1 is not run: the tree KF_LINUX_DIR is
# taken as it is (a copy of the patched tree with a change of its own), the kernel configuration
# comes from the plain rescue build, the BusyBox too.  The result is tested from RAM with
# tools/mainline/kf_rescue.py --exp <name> and is never written to the box.
#
# Output: work/mainline/out/kf-rescue/ -- recovery.img (what goes into the partition, padded to
# 512 bytes), recovery.json, shim.dis, Image, board.dtb, kernel.config, the BusyBox and its
# config, initramfs-rescue.{cpio,list}, the logs, rehearsal.txt, SHA256SUMS.  The kernel is
# built as deterministically as build.sh builds it; the version line in the image carries the
# time of the build.
set -euo pipefail

: "${ML_REPO:?}" "${ML_DL:?}" "${ML_FW:?}" "${ML_TOOLS:?}" "${ML_OUT:?}" "${ML_WORK:?}"
jobs=${JOBS:-$(nproc)}
linux_ver=${LINUX_VER:-7.3.6}
busybox_ver=1.37.0
base=hi3798mv320-fiberhome-hg680kf-arm64-all-2g-hdmi-bt-dvfs
dts=$base-kfrescue                   # tools/mainline/board/$dts.dts includes the base file
src="$ML_TOOLS/kf-rescue"           # the root filesystem of the rescue system
# KF_EXP=<name>: an experiment on this kernel in directories of its own -- out-…-kfrescue-<name>-rescue,
# out/kf-rescue-<name>, the kernel named …-kfrescue-<name>, its own stage of the rehearsal.  It is
# built from the tree KF_LINUX_DIR (default: the patched tree), which a change of one's own has
# been applied to, and with the kernel configuration of the plain rescue build: step 1 is not run,
# the BusyBox is that build's.  tools/mainline/kf_rescue.py --exp <name> tests it from RAM; such an
# image is never written to the box.  (2026-12-08: the fix of the GMAC driver's queues,
# work/mainline/evidence/rescue/driver/gmacfix/.)
exp=${KF_EXP:+-$KF_EXP}
# the kernel's own name is limited to 64 characters and the plain one has 58: an experiment with a
# longer name says what the kernel may call it (KF_EXP_KERNEL, default: KF_EXP)
# (both unset in a plain build: under `set -u` the default word must not name a bare unset one --
# 2026-12-09: `${KF_EXP_KERNEL:-$KF_EXP}` stopped every plain build with "KF_EXP: unbound variable")
eks=${KF_EXP_KERNEL:-${KF_EXP:-}}
rel="$ML_OUT/kf-rescue$exp"
linux=${KF_LINUX_DIR:-$ML_WORK/src/linux-$linux_ver}
out="$ML_WORK/out-$dts$exp-rescue"
inputs="$ML_REPO/src"
export LC_ALL=C SOURCE_DATE_EPOCH=1764547200
export KBUILD_BUILD_TIMESTAMP="2025-12-01 00:00:00 UTC"
export KBUILD_BUILD_USER=hg680kf KBUILD_BUILD_HOST=build KBUILD_BUILD_VERSION=1

step() { echo; echo "== $*"; }
fail() { echo "kf_rescue_build: $*" >&2; exit 1; }

bbout="$ML_WORK/busybox-out-kfrescue"
stock_parts='2M(fastboot),512K(bootargs),512K(bootargsbak),19M(recovery),2M(deviceinfo),8M(securestore),2M(atf),8M(baseparam),8M(pqparam),2M(dtbo),10M(logo),10M(logobak),20M(dfx),20M(recoverybak),60M(boot),20M(misc),20M(trustedcore)'
debian_parts="$stock_parts,64M(kfboot),-(root)"
cmdline="console=tty0 console=ttyAMA0,115200n8 earlycon=pl011,mmio32,0xf8b00000 loglevel=4 sdhci_hi3798mv320.kf_emmc_rw=1 clk_ignore_unused blkdevparts=mmcblk0:$debian_parts"
localversion="-hi3798mv320-fiberhome-hg680kf-arm64-all-2g-kfrescue${eks:+-$eks}"
reh="$ML_WORK/kf-rescue-rehearsal$exp"
image="$out/arch/arm64/boot/Image"
dtb="$out/arch/arm64/boot/dts/hisilicon/$dts.dtb"
resync() {         # after scripts/config: olddefconfig, then auto.conf and kernel.release anew
    make -s -C "$linux" O="$out" ARCH=arm64 olddefconfig
    make -s -C "$linux" O="$out" ARCH=arm64 syncconfig      # `make kernelrelease` alone would read the old ones
}

# LINK_ONLY=1 (docker run ... -e LINK_ONLY=1 ...): steps 1-3 ran before and what they made is
# still in the build volume; the initramfs is made and the kernel linked again (4), the image
# packed (5) and the rehearsal run (6) -- after a change of tools/mainline/kf-rescue/.  With
# PACK_ONLY=1 step 4 is left out too: only 5 and 6, after a change of the packer.  With
# BUSYBOX_ONLY=1 only step 1 is left out: the BusyBox is built again (its own build directory;
# its options are in tools/mainline/kf-rescue/busybox-kfrescue.config), then 3-6.
if [[ ${LINK_ONLY:-0} == 0 && ${PACK_ONLY:-0} == 0 ]]; then

if [[ -n ${KF_EXP:-} ]]; then
step "1. experiment $KF_EXP: the tree $linux, the kernel configuration of the rescue build"
[[ -f $linux/Makefile && -f $linux/scripts/config ]] || fail "KF_LINUX_DIR=$linux is no kernel tree"
[[ $linux != "$ML_WORK/src/linux-$linux_ver" ]] || fail "KF_EXP: KF_LINUX_DIR is the shared tree -- an experiment is built from a copy"
mkdir -p "$out"
if [[ ! -f $out/.config ]]; then
    cp "$ML_WORK/out-$dts-rescue/.config" "$out/.config"
fi
# what step 5 puts next to the image, of the BusyBox that build made
cp "$ML_WORK/out-$dts-rescue/busybox-rescue.fragment" "$ML_WORK/out-$dts-rescue/busybox-rescue-build.log" "$out/"
# the program that packs the initramfs (step 4 of build.sh makes it for the other variants)
gcc -O2 -o "$out/gen_init_cpio" "$linux/usr/gen_init_cpio.c"

elif [[ ${BUSYBOX_ONLY:-0} == 0 ]]; then
step "1. build.sh: VARIANT=rescue, board name $dts"
if ! VARIANT=rescue KF_DTS=$dts bash "$ML_TOOLS/build.sh" >"$ML_WORK/kf-rescue-step1.log" 2>&1; then
    tail -40 "$ML_WORK/kf-rescue-step1.log"
    exit 1
fi
grep -E '^== ' "$ML_WORK/kf-rescue-step1.log" | tr '\n' ' '; echo
[[ -f $out/arch/arm64/boot/Image && -x $out/gen_init_cpio && -f $out/.config ]] || fail "build.sh left no kernel in $out"
# What build.sh put in the release directory is its own variant (the RAM test system with a
# writable eMMC) on this kernel -- not the image of the recovery partition.
[[ $ML_OUT/$dts-rescue == "$ML_OUT/$base-kfrescue-rescue" ]] && rm -rf "$ML_OUT/$dts-rescue"
fi


if [[ -z ${KF_EXP:-} ]]; then      # an experiment uses the BusyBox of the plain rescue build
step "2. BusyBox with what the page needs (own build directory: the shared busybox-out is not touched)"
bb="$ML_WORK/busybox-$busybox_ver"
mkdir -p "$bbout"
make -s -C "$bb" O="$bbout" allnoconfig >/dev/null
cat "$inputs/busybox.config" "$inputs/busybox-fastfetch.config" "$inputs/busybox-2g.config" \
    "$inputs/busybox-net.config" "$ML_TOOLS/board/busybox-kf.config" "$src/busybox-kfrescue.config" \
    >"$out/busybox-rescue.fragment"
while IFS='=' read -r key value; do
    value=${value%%#*}                                  # a comment after the value
    [[ $key == CONFIG_* && ${value//[[:space:]]/} == y ]] || continue
    "$linux/scripts/config" --file "$bbout/.config" --enable "${key#CONFIG_}"
done <"$out/busybox-rescue.fragment"
make -s -C "$bb" O="$bbout" oldconfig < <(yes '') >/dev/null 2>&1
if ! make -s -C "$bb" O="$bbout" -j"$jobs" >"$out/busybox-rescue-build.log" 2>&1; then
    tail -40 "$out/busybox-rescue-build.log"
    exit 1
fi
for sym in FEATURE_HTTPD_CGI FEATURE_HTTPD_BASIC_AUTH FEATURE_HTTPD_ENCODE_URL_STR FEATURE_SH_MATH FEATURE_SH_MATH_64 \
           FEATURE_DD_IBS_OBS BLOCKDEV CRYPTPW CHROOT OD FEATURE_MOUNT_FLAGS FEATURE_FANCY_HEAD; do
    grep -qx "CONFIG_$sym=y" "$bbout/.config" || fail "the BusyBox came without CONFIG_$sym"
done
# (fw_printenv and fw_setenv are not BusyBox applets: they come from U-Boot's tools, fwenv.sh)
# The list is taken once and grepped from a variable: `busybox --list | grep -qx …` is a race
# under `set -o pipefail` -- busybox writes its applets line by line, `grep -q` leaves at the
# first match, and busybox then dies of SIGPIPE (141), which pipefail turns into a failure of the
# whole line (2026-12-09: "the BusyBox has no applet httpd" for a busybox byte-identical to the
# one of 2026-12-08, with the machine still busy from the build).
applets=$("$bbout/busybox" --list) || fail "the BusyBox does not run: $bbout/busybox"
for applet in httpd wget udhcpc telnetd dd sha256sum tee head od blockdev cryptpw chroot mke2fs \
              xargs cmp lsusb strings timeout; do
    grep -qx "$applet" <<<"$applets" || fail "the BusyBox has no applet $applet"
done
fi
[[ -x $bbout/busybox ]] || fail "no BusyBox in $bbout (the plain rescue build makes it)"

step "3. kernel configuration: Debian partition table, writable eMMC, RAM disks, squashfs, its own name"
# Under its own name: build.sh gives the rescue variant "-…-all-2g-rescue", which would make this
# kernel say the same as the netbooted rescue image with the stock partition table.
# and the RAM disks (16 of 64 MiB, as the installed Debian's kernel has them): what a test run of
# the page writes to instead of the eMMC (tools/mainline/kf_rescue.py test)
"$linux/scripts/config" --file "$out/.config" --set-str CMDLINE "$cmdline" --set-str LOCALVERSION "$localversion" \
    --enable BLK_DEV_RAM
# (scripts/config takes one symbol per --enable: 2026-12-09, several behind one printed its usage)
# (squashfs lies under the MISC_FILESYSTEMS menu: without that one on, olddefconfig drops it again)
for sym in MISC_FILESYSTEMS SQUASHFS SQUASHFS_FILE_DIRECT SQUASHFS_ZLIB SQUASHFS_ZSTD SQUASHFS_XZ SQUASHFS_XATTR \
           OVERLAY_FS TMPFS_XATTR EXT4_FS_POSIX_ACL EXT4_FS_SECURITY; do
    "$linux/scripts/config" --file "$out/.config" --enable "$sym"
done
# (the size of one RAM disk is asked for only once they are on: set after the first resync)
resync
grep -q "^CONFIG_CMDLINE=\"$cmdline\"$" "$out/.config" || fail "the command line did not make it into the configuration"
grep -qx "CONFIG_BLK_DEV_RAM=y" "$out/.config" || fail "CONFIG_BLK_DEV_RAM did not make it into the configuration"
# What the install job needs (usr/lib/kf-rescue/install): the squashfs of a release mounted
# read-only under a writable layer in RAM, and the copy on ext4 with everything a file carries.
# The same options as the installer kernel has (tools/mainline/board/kernel-kf-distro.config);
# the image was without them until 2026-12-09 and could only flash images, not install.
for sym in SQUASHFS SQUASHFS_ZSTD SQUASHFS_XATTR OVERLAY_FS TMPFS_XATTR EXT4_FS_POSIX_ACL EXT4_FS_SECURITY; do
    grep -qx "CONFIG_$sym=y" "$out/.config" || fail "CONFIG_$sym did not make it into the configuration"
done
"$linux/scripts/config" --file "$out/.config" --set-val BLK_DEV_RAM_SIZE 65536      # 64 MiB: the size of the kfboot partition
resync
grep -qx "CONFIG_BLK_DEV_RAM_SIZE=65536" "$out/.config" || fail "the RAM disks are not 64 MiB"
release_str=$(make -s -C "$linux" O="$out" ARCH=arm64 kernelrelease)
[[ $release_str == "$linux_ver$localversion" ]] || fail "the kernel would be called $release_str"
else
    release_str=$(make -s -C "$linux" O="$out" ARCH=arm64 kernelrelease)
    [[ $release_str == "$linux_ver$localversion" ]] || fail "the kernel in $out is called $release_str"
fi

if [[ ${PACK_ONLY:-0} == 0 ]]; then
step "4. initramfs (tools/mainline/kf-rescue), then the kernel with it"
printf 'KF-RESCUE %s UTC, Linux %s' "$(date -u '+%Y-%m-%d %H:%M')" "$release_str" >"$out/kf-rescue-version"
# the program that reads and writes the PHY's registers over the kernel's MDIO bus (2026-12-08: a
# 4 KiB static one; typing it in on the console is what made the debug probe's USB go away)
gcc -static -nostdlib -O2 -o "$out/mdioreg" "$ML_TOOLS/mdioreg.c" 2>"$out/mdioreg-build.log" \
    || { cat "$out/mdioreg-build.log"; fail "mdioreg (tools/mainline/mdioreg.c) did not build"; }
{
    # /var/lock: fw_printenv and fw_setenv lock /var/lock/fw_printenv.lock (2026-12-08: without the
    # directory the page's view of the U-Boot environment was one line, "Error opening lock file")
    for d in /bin /dev /etc /mnt /mnt/root /proc /root /run /sys /tmp /usr /usr/bin /usr/lib /usr/lib/kf-rescue \
             /var /var/lock /www /www/cgi-bin; do
        mode=0755
        [[ $d == /tmp ]] && mode=01777
        [[ $d == /root ]] && mode=0700
        echo "dir $d $mode 0 0"
    done
    echo "nod /dev/console 0600 0 0 c 5 1"
    echo "nod /dev/null 0666 0 0 c 1 3"
    # devtmpfs covers these at boot; a rehearsal in this container runs without it
    echo "nod /dev/zero 0666 0 0 c 1 5"
    echo "nod /dev/urandom 0666 0 0 c 1 9"
    echo "nod /dev/tty 0666 0 0 c 5 0"
    echo "file /init $src/init 0755 0 0"
    echo "file /bin/busybox $bbout/busybox 0755 0 0"
    echo "file /usr/bin/mdioreg $out/mdioreg 0755 0 0"
    echo "file /etc/udhcpc.script $src/etc/udhcpc.script 0755 0 0"
    for f in passwd hostname fw_env.config kf-rescue.conf; do
        echo "file /etc/$f $src/etc/$f 0644 0 0"
    done
    echo "file /etc/kf-rescue-version $out/kf-rescue-version 0644 0 0"
    echo "file /usr/lib/kf-rescue/common.sh $src/usr/lib/kf-rescue/common.sh 0644 0 0"
    echo "file /usr/lib/kf-rescue/flash $src/usr/lib/kf-rescue/flash 0755 0 0"
    echo "file /usr/lib/kf-rescue/install $src/usr/lib/kf-rescue/install 0755 0 0"
    echo "file /www/index.html $src/www/index.html 0644 0 0"
    for script in "$src"/www/cgi-bin/*; do
        echo "file /www/cgi-bin/$(basename "$script") $script 0755 0 0"
    done
    echo "file /bin/fw_printenv $ML_OUT/fwenv/fw_printenv 0755 0 0"
    echo "file /bin/fw_setenv $ML_OUT/fwenv/fw_setenv 0755 0 0"
    for applet in $("$bbout/busybox" --list); do
        echo "slink /bin/$applet busybox 0777 0 0"
    done
} >"$out/initramfs-rescue.list"
grep -q "^file /init $src/init " "$out/initramfs-rescue.list" || fail "the initramfs list does not carry init as /init"
"$out/gen_init_cpio" -t "$SOURCE_DATE_EPOCH" "$out/initramfs-rescue.list" >"$out/initramfs-rescue.cpio"
ls -la "$out/initramfs-rescue.cpio" | awk '{ print "initramfs: " $5 " bytes" }'
"$linux/scripts/config" --file "$out/.config" --set-str INITRAMFS_SOURCE "$out/initramfs-rescue.cpio"
resync
if ! make -C "$linux" O="$out" ARCH=arm64 -j"$jobs" Image "hisilicon/$dts.dtb" >"$out/kernel-rescue-build.log" 2>&1; then
    tail -60 "$out/kernel-rescue-build.log"
    exit 1
fi
else
    for f in "$image" "$dtb" "$out/.config" "$out/initramfs-rescue.cpio" "$out/initramfs-rescue.list" \
             "$out/busybox-rescue.fragment" "$out/busybox-rescue-build.log" "$out/kernel-rescue-build.log" \
             "$bbout/.config" "$bbout/busybox"; do
        [[ -f $f ]] || fail "PACK_ONLY: $f is missing (run the whole build once)"
    done
fi
grep -aq 'HG680-KF rescue system' "$image" || fail "the Image does not carry the rescue system's init"
if grep -aq 'HG680-KF mainline RAM test' "$image"; then fail "the Image carries the RAM test system's init"; fi
grep -aq "$cmdline" "$image" || fail "the Image does not carry its command line"
grep -aq 'kf_emmc_rw' "$image" || fail "the kernel does not know the parameter kf_emmc_rw"
ls -la "$image" | awk '{ print "Image: " $5 " bytes" }'

step "5. recovery partition image (kf_pack_recovery.py)"
mkdir -p "$rel"
rm -f "$rel/recovery.img" "$rel/recovery.json" "$rel/shim.dis"
objdump=$(command -v objdump || true)
python3 -I "$ML_TOOLS/kf_pack_recovery.py" --image "$image" --dtb "$dtb" --out "$rel" \
    --version "$(cat "$out/kf-rescue-version")" --cmdline "$cmdline" \
    --name "KF rescue Linux $linux_ver" ${objdump:+--objdump "$objdump"}
# the image as tools/mainline/kf_rescue.py will judge it before it goes near the box
python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import kf_pack_recovery as p; \
    found = p.verify(open(sys.argv[2], "rb").read()); print("verify: %s" % found["sha256"])' \
    "$ML_TOOLS" "$rel/recovery.img" || fail "recovery.img does not pass kf_pack_recovery.verify"
install -m644 "$image" "$rel/Image"
install -m644 "$dtb" "$rel/board.dtb"
install -m644 "$out/.config" "$rel/kernel.config"
install -m644 "$bbout/.config" "$rel/busybox.config"
install -m644 "$bbout/busybox" "$rel/busybox"
install -m644 "$out/initramfs-rescue.cpio" "$out/initramfs-rescue.list" "$out/busybox-rescue.fragment" \
    "$out/busybox-rescue-build.log" "$out/kernel-rescue-build.log" "$rel/"
echo "---- the entry shim as objdump reads it ($rel/shim.dis):"
sed -n '8,14p' "$rel/shim.dis"
echo "   ..."
tail -n 3 "$rel/shim.dis"

if [[ ${REHEARSAL:-1} != 0 ]]; then
    step "6. rehearsal in this container"
    rm -rf "$reh"
    mkdir -p "$reh/root/work" "$reh/dl"
    (cd "$reh/root" && cpio -idm --quiet <"$rel/initramfs-rescue.cpio")
    truncate -s 64M "$reh/root/work/kfboot.img" "$reh/root/work/root.img" "$reh/root/work/recovery.img"
    cat >"$reh/root/etc/kf-rescue-test.conf" <<EOF
# the rehearsal's targets: files in the extracted root (the real ones: kf-rescue.conf)
KFBOOT=/work/kfboot.img
ROOT=/work/root.img
RECOVERY=/work/recovery.img
MISC=/work/misc.img
BOOTARGS=/dev/null
DISK=/work/disk
KFBOOT_MAX=33554368
# the partition table as the kernel on the box gets it (this host's command line is its own): the
# stock partitions are the files /work/diskp1 ... under DISK, in the table's order.  (The conf is
# sourced by the shell: the table has brackets and needs its quotes.)
PART_TABLE="$debian_parts"
EOF
    truncate -s 4096 "$reh/root/work/misc.img"
    # the stock partitions of the table as (sparse) files, p1 upwards: what the page's backup list
    # reads by name (cgi-bin/dump -> part_dev)
    n=0
    printf '%s\n' "$stock_parts" | tr ',' '\n' | while read -r entry; do
        n=$((n + 1))
        truncate -s "${entry%%(*}" "$reh/root/work/diskp$n"
    done
    # an ext2 image (the magic the page looks for is the same for ext4) to write to the root target
    "$bbout/busybox" mke2fs -F "$reh/root/work/root.img" >"$reh/mke2fs.log" 2>&1 \
        || { cat "$reh/mke2fs.log"; fail "mke2fs failed"; }
    gzip -1 -c "$reh/root/work/root.img" >"$rel/test-root.ext2.gz"
    # any uImage that passes the page's checks: the release's final one (until 2026-12-10 the image of a
    # build variant of 2026-12-07 that no longer exists in the build)
    test_uimage=${KF_TEST_UIMAGE:-$ML_OUT/$base-final/uImage}
    [[ -f $test_uimage ]] || fail "no uImage for the rehearsal: $test_uimage"
    cp "$test_uimage" "$reh/dl/uImage"
    set +e
    python3 -I "$ML_TOOLS/kf_rescue_rehearsal.py" --chroot "$reh/root" --base http://127.0.0.1:18080 \
        --serve 127.0.0.1:18081 --uimage "$reh/dl/uImage" --ext4 "$reh/root/work/root.img" \
        --evidence "$rel/rehearsal.txt" 2>&1 | tee "$rel/rehearsal.out"
    status=${PIPESTATUS[0]}
    set -e
    cp "$reh/root/work/kfboot.img" "$reh/kfboot.img.after"
    echo "(the rehearsal's files are in $reh)"
    [[ $status == 0 ]] || fail "the rehearsal failed ($status check groups): see $rel/rehearsal.out"
fi

(cd "$rel" && sha256sum $(ls | grep -v -E '^(SHA256SUMS|rehearsal\.out)$') >SHA256SUMS)
echo
echo "kf_rescue_build: done.  $(python3 -I -c 'import json;d=json.load(open("'"$rel"'/recovery.json"));print("recovery.img %d bytes, sha256 %s" % (d["bytes"], d["sha256"]))')"
echo "next: python3 tools/mainline/kf_rescue.py check"
