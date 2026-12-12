#!/usr/bin/env bash
# Builds mainline Linux images for the FiberHome HG680-KF (Hi3798MV320).
#
# Runs inside the linux/arm64 build container (Dockerfile, started by run.sh), as a native
# arm64 build: upstream kernel + the patches, drivers and board DTS of
# HELPMEEADICE/HG680KD-Mainline (KD and KF share the SoC, U-Boot, BT part and DVFS tables)
# + a built-in initramfs, packed as the legacy ARM64 uImage the stock U-Boot boots with `bootm`
# at 0x01FDFFC0 (TFTP or a raw mmc read of the kfboot partition).
#
#   VARIANT=ram       (default) BusyBox RAM test system with a shell on the console; the stock
#                     Android partition table; eMMC read-only
#   VARIANT=debian    Debian 13 netboot test: distro kernel options (kernel-kf-distro.config),
#                     the initramfs downloads the squashfs named in kf_root_http= into RAM and
#                     starts systemd from it; stock partition table; eMMC read-only
#   VARIANT=installer the same netboot system with the Debian partition table and a writable
#                     eMMC (sdhci_hi3798mv320.kf_emmc_rw): runs tools/mainline/kf-install.sh
#   VARIANT=final     the installed system: distro kernel options, no initramfs shell (only the
#                     Bluetooth firmware is built in, the drivers probe before the root is
#                     mounted), root=/dev/mmcblk0p19, writable eMMC. This is the uImage the
#                     installer writes to the kfboot partition.
#   VARIANT=probe     like final, with every kernel message on the console: to see by netboot why
#                     the root filesystem does or does not mount (2026-12-05)
#   VARIANT=rescue    the BusyBox RAM system with a writable eMMC (same parameter) and the stock
#                     partition table: the way back to Android, see tools/mainline/kf-restore.sh.
#                     Netbooted through U-Boot, it works whatever is on the kfboot and root
#                     partitions, because the netboot never reads them.
#
# Partition tables seen by the kernel (the stock one is what U-Boot's bootargs says):
#   Android:  the stock 24 partitions
#   Debian:   the first 17 stock partitions unchanged (212 MiB: everything U-Boot and the BootROM
#             read, including the stock boot image), then 64M(kfboot) = mmcblk0p18 at LBA 0x6A000
#             holding the uImage raw at its start, then -(root) = mmcblk0p19 to the end of the
#             disk. Android's system, cache, vendor, backup, private, cmcc and userdata are gone.
#
# Environment: ML_REPO (KD clone) ML_DL (tarballs) ML_FW (BT firmware blobs)
#              ML_TOOLS (tools/mainline) ML_OUT (release dir) ML_WORK (scratch volume)
#              JOBS, LINUX_VER (optional), VARIANT,
#              KF_EXTRA_CMDLINE (appended to the forced kernel command line: experiments only),
#              KF_DTS (experiments: another board file of tools/mainline/board, without ".dts";
#                      its own out and release directories, so the release set is left alone),
#              KF_EXTRA_CONFIG (experiments: one more kernel config fragment, a path inside the
#                               container such as /w/tools/mainline/board/<fragment>.config)
#              KF_DISTRO_DTS (experiments: the board file of the distribution variants, without
#                               ".dts", instead of <dts>-distro)
#
# Board files: the RAM and rescue systems are always built from <dts>.dts, the firmware
# framebuffer through simpledrm.  The distribution variants (debian, installer, final, probe) are
# built from <dts>-distro.dts when that file exists: the native display driver with its HDMI
# transmitter takes the place of the firmware framebuffer, plus sound, the codecs and the
# infrared receiver (the node for the framebuffer in /chosen is deleted there, and the command
# line gets cma=384M).  The DTB of every variant keeps the name <dts>.dtb.
set -euo pipefail

: "${ML_REPO:?}" "${ML_DL:?}" "${ML_FW:?}" "${ML_TOOLS:?}" "${ML_OUT:?}" "${ML_WORK:?}"
linux_ver=${LINUX_VER:-7.3.6}
busybox_ver=1.37.0
jobs=${JOBS:-$(nproc)}
inputs="$ML_REPO/src"          # the KD scripts use one flat "inputs" dir; here it is src/ + patches/
pdir="$ML_REPO/patches"
board_src="$ML_TOOLS/board"
dts=${KF_DTS:-hi3798mv320-fiberhome-hg680kf-arm64-all-2g-hdmi-bt-dvfs}    # the DTB keeps its name
                                      # (KF_DTS: an experiment's own board file; see the header)
stock_parts='2M(fastboot),512K(bootargs),512K(bootargsbak),19M(recovery),2M(deviceinfo),8M(securestore),2M(atf),8M(baseparam),8M(pqparam),2M(dtbo),10M(logo),10M(logobak),20M(dfx),20M(recoverybak),60M(boot),20M(misc),20M(trustedcore)'
android_parts="$stock_parts,1200M(system)ro,800M(cache),400M(vendor)ro,800M(backup),50M(private),256M(cmcc),-(userdata)"
debian_parts="$stock_parts,64M(kfboot),-(root)"
# The debian and installer images download the root filesystem from the computer that netboots
# them, but carry no address (2026-12-11: until then KF_HTTP gave one, and an image worked only
# on the network it was built for).  The forced command line names the longest IPv4 address in its
# place, and the tool that netboots the image writes the computer's address into the copy it
# stages for the run, byte for byte (ramboot.py, stage_uimage).
netboot="loglevel=4 kf_root_http=http://000.000.000.000:8000/rootfs.squashfs"
# The eMMC driver is built into the kernel, so its module parameter goes by its object's name: a
# bare kf_emmc_rw on the command line is an unknown argument that is handed to init and does
# nothing (2026-12-05: the installer system came up with the eMMC read-only).
kf_rw=sdhci_hi3798mv320.kf_emmc_rw=1
distro=$board_src/kernel-kf-distro.config
# the kernel release string may not exceed 64 characters
case ${VARIANT:-ram} in
    ram)       extra_kernel=/dev/null; initramfs=full
               cmdline="ignore_loglevel"; parts=$android_parts; rw=""
               kver=-hi3798mv320-fiberhome-hg680kf-arm64-all-2g-hdmi-bt-dvfs ;;
    debian)    extra_kernel=$distro; initramfs=full
               cmdline=$netboot; parts=$android_parts; rw=""
               kver=-hi3798mv320-fiberhome-hg680kf-arm64-all-2g-debian ;;
    installer) extra_kernel=$distro; initramfs=full
               cmdline=$netboot; parts=$debian_parts; rw=$kf_rw
               kver=-hi3798mv320-fiberhome-hg680kf-arm64-all-2g-installer ;;
    final)     extra_kernel=$distro; initramfs=firmware
               cmdline="loglevel=4 root=/dev/mmcblk0p19 rootwait rw"; parts=$debian_parts; rw=$kf_rw
               kver=-hi3798mv320-fiberhome-hg680kf-arm64-all-2g ;;
    rescue)    extra_kernel=/dev/null; initramfs=full
               cmdline="loglevel=4"; parts=$android_parts; rw=$kf_rw
               kver=-hi3798mv320-fiberhome-hg680kf-arm64-all-2g-rescue ;;
    probe)     extra_kernel=$distro; initramfs=firmware
               cmdline="ignore_loglevel root=/dev/mmcblk0p19 rootwait rw"; parts=$debian_parts; rw=$kf_rw
               kver=-hi3798mv320-fiberhome-hg680kf-arm64-all-2g-probe ;;
    *)         echo "unknown VARIANT '$VARIANT' (ram, debian, installer, final, rescue or probe)" >&2; exit 1 ;;
esac
[[ $parts == "$debian_parts" ]] && table='(kfboot)' || table='(userdata)'
# Which PID 1 the built-in initramfs gets: the BusyBox test system's shell, or the netboot one
# that downloads the squashfs (kf_root_http=) and starts systemd from it
case ${VARIANT:-ram} in debian|installer) init_script=$board_src/init-debian ;; *) init_script=$board_src/init ;; esac
[[ ${VARIANT:-ram} == ram ]] && board=$dts || board=$dts-$VARIANT
case ${VARIANT:-ram} in debian|installer|final|probe) distro=y ;; *) distro="" ;; esac
board_file=$dts
if [[ -n $distro ]]; then
    board_file=${KF_DISTRO_DTS:-$dts-distro}
    [[ -e $board_src/$board_file.dts ]] || board_file=$dts
fi
desktop=""; [[ $board_file != "$dts" ]] && desktop=y
[[ -n $desktop ]] && cmdline+=" cma=384M"     # the native display, codecs and sound allocate from CMA
work="$ML_WORK"
linux="$work/src/linux-$linux_ver"
out="$work/out-$board"
release="$ML_OUT/$board"
dtsdir="$linux/arch/arm64/boot/dts/hisilicon"

export LC_ALL=C SOURCE_DATE_EPOCH=1764547200
export KBUILD_BUILD_TIMESTAMP="2025-12-01 00:00:00 UTC"
export KBUILD_BUILD_USER=hg680kf KBUILD_BUILD_HOST=build KBUILD_BUILD_VERSION=1
mkdir -p "$work/src" "$out" "$release"

apply_patch() {  # idempotent, like the KD scripts
    local p="$pdir/$1"
    if ! patch -d "$linux" -p1 --reverse --dry-run --silent <"$p" >/dev/null 2>&1; then
        patch -d "$linux" -p1 --forward --batch <"$p"
    fi
}
apply_ours() {  # PATCH FILE LINE: one of our patches (tools/mainline), applied unless FILE has LINE
    grep -q -- "$3" "$linux/$2" && return
    patch -d "$linux" -p1 --forward --batch <"$ML_TOOLS/$1"
}

# ---- 1. kernel source
if [[ ! -d $linux ]]; then
    echo "== extracting linux-$linux_ver"
    tar -xf "$ML_DL/linux-$linux_ver.tar.xz" -C "$work/src"
fi

# ---- 2. patches, drivers, board DTS (the KD all-2g-hdmi-bt-dvfs set; 7.3 clk hooks)
echo "== patching kernel"
apply_patch 0002-USB-xhci-Hi3798MV320-diagnostic.patch
install -m644 "$inputs/xhci-hi3798mv320.c" "$linux/drivers/usb/host/"
apply_patch 0003-MMC-Hi3798MV320-read-only-diagnostic.patch
install -m644 "$inputs/sdhci-hi3798mv320.c" "$linux/drivers/mmc/host/"
# The KD driver keeps the eMMC read-only for good. Here it becomes writable only when kf_emmc_rw
# is on the (forced) kernel command line ($kf_rw: installer, final and rescue images); the boot
# partitions (boot0/boot1) stay inaccessible in every image.
python3 -I - "$linux/drivers/mmc/host/sdhci-hi3798mv320.c" <<'PY'
import sys

path = sys.argv[1]
src = open(path).read()
old_caps = "\t\thost->mmc->caps2 |= MMC_CAP2_FORCE_READ_ONLY | MMC_CAP2_BOOTPART_NOACC;\n"
new_caps = ("\t\t/* HG680-KF: writable only with kf_emmc_rw on the kernel command line */\n"
            "\t\tif (!kf_emmc_rw)\n"
            "\t\t\thost->mmc->caps2 |= MMC_CAP2_FORCE_READ_ONLY;\n"
            "\t\thost->mmc->caps2 |= MMC_CAP2_BOOTPART_NOACC;\n")
anchor = '#include "sdhci-pltfm.h"\n'
param = ("#include <linux/mm.h>\t\t/* PAGE_SIZE */\n" + anchor +
         "\n/* HG680-KF: the eMMC stays read-only unless kf_emmc_rw on the kernel "
         "command line (sdhci_hi3798mv320.kf_emmc_rw: built-in parameters go by the object's "
         "name) */\nstatic bool kf_emmc_rw;\nmodule_param(kf_emmc_rw, bool, 0444);\n")
# The ADMA of this controller wraps to the start of its 128 MiB address window when one descriptor
# crosses a 128 MiB physical address boundary: the pages after the boundary are filled from, or
# written to, 128 MiB lower (2026-12-05: 44 KiB of a copied file came out as other data; a probe
# with pagemap showed the same at 0x20000000 and 0x28000000, never when the boundary was the
# first page of a descriptor).  With one descriptor per page no descriptor can cross one: a page
# is 4 KiB aligned and so is the boundary.  The block queue takes max_seg_size when the card's
# block device is made, after init_card has run.
# The stock U-Boot and the stock kernel read the eMMC at 190 MB/s and this driver, as it came
# from the KD port, at 26 (2026-12-05, tools/mainline/vendorboot.py and kfsweep.py -- the latter in the research folder since 2026-12-10): with the
# stock kernel's register values written back one at a time, 0x510 bit 0 was what made the
# difference.  See the C comment below.
anchor_tail = ("\tclk_ctrl |= SDHCI_CLOCK_CARD_EN;\n"
               "\tsdhci_writew(host, clk_ctrl, SDHCI_CLOCK_CONTROL);\n"
               "\tudelay(75);\n"
               "\thost->mmc->actual_clock = actual;\n"
               "}\n")
new_tail2 = ("\tclk_ctrl |= SDHCI_CLOCK_CARD_EN;\n"
             "\tsdhci_writew(host, clk_ctrl, SDHCI_CLOCK_CONTROL);\n"
             "\thi3798mv320_sdhci_fast_reads(host);\n"
             "\tudelay(75);\n"
             "\thost->mmc->actual_clock = actual;\n"
             "\thi3798mv320_sdhci_show_regs(host, actual);\n"
             "}\n")
anchor_iocfg = "static void hi3798mv320_sdhci_set_iocfg(struct sdhci_host *host,\n"
speed = """/* HG680-KF: the eMMC read speed.  At its reset value, 0x0703000f, register 0x510 makes ADMA
 * reads run at 26 MB/s; the stock U-Boot and the stock kernel leave 0x0703000e there and read
 * 190 MB/s (2026-12-05: tools/mainline/vendorboot.py, ubshell.py and kfsweep.py -- the latter two in the research folder
         since 2026-12-10).  No source names
 * the bit, so it is cleared the way the stock software leaves it, once the card's clock is on.
 * kf_emmc_regs makes the driver print the controller's registers: the standard ones at every
 * clock change from 48 MHz up (three times), the whole 4 KiB block once the card runs at its
 * top clock.
 */
#define NEBULA_VENDOR_0X510\t0x510

static unsigned int kf_emmc_regs;
module_param(kf_emmc_regs, uint, 0444);

static void hi3798mv320_sdhci_fast_reads(struct sdhci_host *host)
{
	u32 val = sdhci_readl(host, NEBULA_VENDOR_0X510);

	if (val & BIT(0))
		sdhci_writel(host, val & ~BIT(0), NEBULA_VENDOR_0X510);
}

static void hi3798mv320_sdhci_show_line(struct device *dev, const char *tag, unsigned int base,
					const u32 *vals)
{
	char line[120];
	int i, n = scnprintf(line, sizeof(line), "%s%03x:%08x", tag, base, vals[0]);

	for (i = 1; i < 8 && n < sizeof(line); i++)
		n += scnprintf(line + n, sizeof(line) - n, " %03x:%08x", base + 4 * i, vals[i]);
	dev_info(dev, "kf: %s", line);
}

static void hi3798mv320_sdhci_show_regs(struct sdhci_host *host, unsigned int clock)
{
	struct hi3798mv320_sdhci_priv *priv = sdhci_pltfm_priv(sdhci_priv(host));
	static const unsigned int ranges[][2] = { {0x000, 0x060}, {0x0e0, 0x100}, {0x500, 0x550} };
	struct device *dev = mmc_dev(host->mmc);
	static unsigned int shown, whole;
	u32 vals[8];
	unsigned int base, i, r;

	if (!kf_emmc_regs || clock < 48000000)
		return;
	if (clock >= 100000000 && !whole++) {
		dev_info(dev, "kf: timing %u, clock %u: the whole block", host->mmc->ios.timing, clock);
		for (base = 0; base < 0x1000; base += 32) {
			for (i = 0; i < 8; i++)
				vals[i] = sdhci_readl(host, base + 4 * i);
			hi3798mv320_sdhci_show_line(dev, "", base, vals);
		}
		return;
	}
	if (shown >= 3)
		return;
	shown++;
	dev_info(dev, "kf: timing %u, clock %u", host->mmc->ios.timing, clock);
	for (r = 0; r < ARRAY_SIZE(ranges); r++)
		for (base = ranges[r][0]; base < ranges[r][1]; base += 32) {
			for (i = 0; i < 8; i++)
				vals[i] = sdhci_readl(host, base + 4 * i);
			hi3798mv320_sdhci_show_line(dev, "", base, vals);
		}
	if (!priv->emmc)
		return;
	for (base = 0x280; base < 0x2b0; base += 32) {
		for (i = 0; i < 8; i++)
			regmap_read(priv->crg, base + 4 * i, &vals[i]);
		hi3798mv320_sdhci_show_line(dev, "crg", base, vals);
	}
}

"""
old_tail = "\treturn sdhci_add_host(host);\n}\n"
new_tail = "\thost->mmc_host_ops.init_card = hi3798mv320_sdhci_init_card;\n" + old_tail
anchor_ops = "static const struct sdhci_ops hi3798mv320_sdhci_ops = {\n"
init_card = ("/* HG680-KF: the ADMA wraps inside a 128 MiB window, so one descriptor per page */\n"
             "static void hi3798mv320_sdhci_init_card(struct mmc_host *mmc, struct mmc_card *card)\n"
             "{\n"
             "\tmmc->max_seg_size = PAGE_SIZE;\n"
             "}\n\n")
if (new_caps in src and "kf_emmc_rw;\nmodule_param" in src and new_tail in src and init_card in src
        and "hi3798mv320_sdhci_fast_reads(host);\n" in src and "NEBULA_VENDOR_0X510" in src):
    sys.exit(0)
if src.count(old_caps) != 1 or src.count(anchor) != 1:
    sys.exit("sdhci-hi3798mv320.c does not have the expected read-only line")
if src.count(old_tail) != 1 or src.count(anchor_ops) != 1:
    sys.exit("sdhci-hi3798mv320.c does not have the expected end of probe / sdhci_ops")
if src.count(anchor_tail) != 1 or src.count(anchor_iocfg) != 1:
    sys.exit("sdhci-hi3798mv320.c does not have the expected end of set_clock / set_iocfg")
src = src.replace(old_caps, new_caps).replace(anchor, param)
src = src.replace(old_tail, new_tail).replace(anchor_ops, init_card + anchor_ops)
src = src.replace(anchor_tail, new_tail2).replace(anchor_iocfg, speed + anchor_iocfg)
open(path, "w").write(src)
PY
# kf-gmac-queues.patch below edits lines that are the context of some hunks of KD's 0004: applied
# second, it makes 0004's reverse dry run fail, and `patch --forward` then skips 0004 with an error
# (exit status 1, fatal under `set -e`) on every later build.  So 0004 is guarded by a line it
# adds, like the patches of 2b.
grep -q 'hisilicon,hi3798mv320-gmac' "$linux/drivers/net/ethernet/hisilicon/hix5hd2_gmac.c" \
    || apply_patch 0004-NET-hix5hd2-try-Hi3798MV320-GMAC.patch
# HG680-KF: the Ethernet driver's queues (2026-12-09).  After an administrative down/up the port
# only transmitted until a reboot: close() freed the RX buffers and left the hardware queues as
# they were, open() reset nothing, and rx() paired a frame with its buffer by queue position and
# spun on `inconsistent rx_skb` once out of step (as it did with a PHY still in reset at the first
# probe).  The patch resets and re-initialises the MAC at every open, pairs a frame with its buffer
# by the address in the done descriptor, keeps refilling when short of memory (a timer), refuses
# to open the port for a PHY whose ID is 0, and gives a fetched buffer up as lost only when a later
# frame proves it.  Tried on the box in a RAM-booted rescue kernel (four runs):
# work/mainline/evidence/rescue/driver/gmacfix/README.md.
apply_ours kf-gmac-queues.patch drivers/net/ethernet/hisilicon/hix5hd2_gmac.c 'hix5hd2_rx_lost'
apply_patch 0005-CLK-hisi-register-Hi3798MV320-reset-controller-7.3.patch
install -m644 "$inputs/crg-hi3798mv320-reset.c" "$linux/drivers/clk/hisilicon/"
install -m644 "$inputs/hisilicon,hi3798mv320-jpgd.h" "$linux/include/dt-bindings/clock/"
apply_patch 0006-Bluetooth-Realtek-RTL8761BTV-serdev.patch
apply_patch 0007-Bluetooth-btrtl-support-RTL8761BTV-VAT-ROM.patch
apply_patch 0008-PM-Hi3798MV320-TSENSOR-and-CPU-PWM.patch
apply_patch 0009-CLK-hisi-initialize-reset-controller-7.3.patch
install -m644 "$inputs/hi3798mv320-thermal.c" "$linux/drivers/thermal/"
install -m644 "$inputs/hi3798mv320-cpu-regulator.c" "$linux/drivers/regulator/"
# ---- 2b. the rest of the KD set (2026-12-06): the three Lima fixes and the Kconfig/Makefile
# hooks of the drivers the distribution variants use.  0017-0019 fix the shared interrupt of the
# two pixel processors: without them a job that uses one of them never completes (measured on
# this box: lima-test -p 1 times out, -p 2 passes) and Mesa submits both kinds.  The hooks and
# sources of the display, sound, codec and infrared drivers are inert until the kernel config
# asks for them (kernel-kf-distro.config / a KF_EXTRA_CONFIG fragment).
# Several of these patch the same place, so a later one changes the context of an earlier one
# and the reverse dry run of apply_patch no longer recognises it as applied (the second build
# after the merge, 2026-12-06: "Hunk #1 FAILED" from 0012).  Each is guarded by a line it adds.
apply_new() {  # PATCH FILE LINE: apply PATCH unless FILE contains LINE
    grep -q -- "$3" "$linux/$2" && return
    apply_patch "$1"
}
apply_new 0012-media-add-Hi3798MV320-vdec.patch drivers/media/platform/Kconfig '^config VIDEO_HI3798MV320_VDEC$'
apply_new 0013-media-add-Hi3798MV320-vdec-NEON.patch drivers/media/platform/Makefile 'hi3798mv320-vdec.o'
apply_new 0014-drm-add-Hi3798MV320-vdp.patch drivers/gpu/drm/Kconfig '^config DRM_HI3798MV320_VDP$'
apply_new 0015-ALSA-add-Hi3798MV320-AIAO.patch sound/drivers/Kconfig '^config SND_HI3798MV320_AIAO$'
apply_new 0016-media-add-Hi3798MV320-jpgd.patch drivers/media/platform/Kconfig '^config VIDEO_HI3798MV320_JPGD$'
apply_new 0017-drm-lima-handle-shared-pp-irq-once.patch drivers/gpu/drm/lima/lima_pp.c 'pipe->bcast_processor && irq == pipe->bcast_processor->irq'
apply_new 0018-drm-lima-match-pp-broadcast-to-job.patch drivers/gpu/drm/lima/lima_bcast.c 'lima_bcast_get_pp_mask'
apply_new 0019-drm-lima-rearm-shared-pp-broadcast-irq.patch drivers/gpu/drm/lima/lima_bcast.c 'lima_bcast_set_irq_mask'
apply_new 0020-media-add-Hi3798MV320-venc.patch drivers/media/platform/Kconfig '^config VIDEO_HI3798MV320_VENC$'
apply_new 0021-drm-hi3798mv320-native-hdmi.patch drivers/gpu/drm/Kconfig 'select CEC_CORE'
apply_new 0022-media-hi3798mv320-ir.patch drivers/media/rc/Kconfig '^config IR_HI3798MV320$'
find "$linux" -name '*.rej' -delete     # a failed patch leaves one; the tree above is complete
install -m644 "$inputs/hi3798mv320-vdp.c" "$inputs/hi3798mv320-hdmi.c" "$inputs/hi3798mv320-hdmi.h" \
    "$inputs/hi3798mv320-tiled.h" "$linux/drivers/gpu/drm/"
install -m644 "$inputs/hi3798mv320-vdec.c" "$linux/drivers/media/platform/hi3798mv320-vdec-core.c"
install -m644 "$inputs/hi3798mv320-vdec-neon.S" "$inputs/hi3798mv320-vdec-cabac.h" \
    "$inputs/hi3798mv320-vdh.h" "$inputs/hi3798mv320-tiled.h" "$inputs/hi3798mv320-jpgd.c" \
    "$inputs/hi3798mv320-venc.c" "$inputs/hi3798mv320-venc-r002.h" "$linux/drivers/media/platform/"
install -m644 "$inputs/hi3798mv320-aiao.c" "$linux/sound/drivers/"
install -m644 "$inputs/hi3798mv320-ir.c" "$linux/drivers/media/rc/"
# HG680-KF: changes to the HDMI transmitter (KD's driver, accepted there with an MS2131 capture
# card) for the sinks met on this box.
# 1. Every failed step of the link setup says which step it was and what the transmitter, PHY and
#    clock registers held; failed DDC transfers and the SCDC values are logged too.  KD's driver
#    returns a bare errno (2026-12-06: "HDMI link enable failed: -5", then -110, on an IOC 28C1Q).
# 2. SCDC is only used with a sink that advertises it (HF-VSDB).  KD also probed it with a sink
#    that does not, and made any error fatal; the 28C1Q answers the probe and then fails the TMDS
#    configuration read-back with a bus-low error, so it never got a picture.
# 3. CRG 0xd8 (the display channel's clock) is written whole, as the vendor kernel's
#    vdp_open_clk_and_init_crg_config leaves it: 0x19, bit 16 and bit 30 set, bit 6, [19:18] and
#    bits 27-29 cleared.  KD's driver only set bit 16 and [19:18] and kept the rest from U-Boot:
#    clear on the HG680KD (0x400d0019), but set on this box (0x50000059, its 1080p logo), and with
#    bit 6 or 28 set the channel runs at half the clock (VT1 30.000 Hz for 1080p60, the TX
#    latches 4400/3840 pixels per line, so "horizontal timing latched" times out; 2026-12-06).
# 4. With the clock right (VT1 60.000 Hz) the transmitter of this box latches the totals of
#    its input a few units off the mode -- 2202/1124 for 1080p60, active 1920/1080 exact --
#    where the HG680KD latches the mode itself, and KD's driver required equality: the totals
#    may now differ by up to four units (the supported modes differ by at least 12 %), and
#    what was latched is logged at every link setup.  The tolerance function and the debugfs
#    file below are in kf-hdmi-regs.c, appended to the driver.
# 5. The transmitter's registers are in debugfs (/sys/kernel/debug/dri/N/hdmi-regs): reading
#    lists them, a written line changes one.  For bring-up on a new sink or board.
# 6. SCDC: a sink that has just woken up, or has just lost and got back its signal, does not
#    answer for a moment (IOC 28C1Q: -5 at the mode set right after a boot with the monitor on,
#    or right after it woke; 0 once it is calm), and KD made every error fatal, so the screen
#    stayed dark until the next hot-plug (2026-12-06 20:45).  Three tries 20 ms apart, and
#    below 340 MHz -- where the link needs nothing from SCDC -- a silent sink is a warning.
# 7. Every progressive mode of the sink's EDID with a pixel clock from 25 to 340 MHz is
#    accepted (2026-12-06; the user: "支持任意分辨率").  KD's driver carried four fixed rows
#    and declared the rest bad (a 28C1Q: one of thirteen).  The clocks of the others are
#    computed the way the vendor kernel's format table does it: kf-hdmi-modes.c replaces
#    mv320_hdmi_find_mode and carries the derivation at its top.  The link is now kept in
#    the CRTC state by value; modes up to 4096 lines are accepted and G0 scans them out at
#    their own size, like 4K30 (a knob to scan them at half size was dropped again, see below);
#    and only 1080p60 is the preferred mode (before: every 1920x1080).
#    hi3798mv320_drm.kf_hp_hold=1 takes the sink as present whatever HPD says, for trying those
#    clocks while the sink is asleep (its EDID EEPROM answers then, a 28C1Q's does; otherwise
#    debugfs edid_override).
#    (Both drivers are one built-in object, hi3798mv320-drm: that is the module name of
#    their parameters.)
python3 -I - "$linux/drivers/gpu/drm/hi3798mv320-hdmi.c" "$linux/drivers/gpu/drm/hi3798mv320-hdmi.h" \
    "$linux/drivers/gpu/drm/hi3798mv320-vdp.c" "$ML_TOOLS/kf-hdmi-regs.c" "$ML_TOOLS/kf-hdmi-modes.c" <<'PY'
import sys

path, hpath, vpath, rpath, mpath = sys.argv[1:6]
src = open(path).read()

name = "hi3798mv320-hdmi.c"           # the file `src` holds, for the messages

def swap(old, new):
    """Replaces old by new in src; the expected code may already have been replaced."""
    global src
    if src.count(new) == 1 and src.count(old) == 0:
        return
    if src.count(old) != 1:
        sys.exit("%s does not have the expected code near %r" % (name, old[:50]))
    src = src.replace(old, new)

def swap_from(start, end, new):
    """Replaces the text from the unique start up to and including the first end after start."""
    global src
    if src.count(new) == 1 and src.count(start) == 0:
        return
    if src.count(start) != 1:
        sys.exit("%s does not have the expected code near %r" % (name, start[:50]))
    a = src.index(start)
    b = src.index(end, a + len(start)) + len(end)
    src = src[:a] + new + src[b:]

head = ("static int mv320_ddc_transfer(struct mv320_hdmi *hdmi, u8 slave, u8 offset,\n"
        "\t\t\t      u8 segment, u8 *data, unsigned int length, bool write)\n{\n")
raw = head.replace("mv320_ddc_transfer(", "mv320_ddc_transfer_raw(")
tail = "\treturn idle ?: (release ?: ret);\n}\n"
wrapper = tail + '''
/* HG680-KF: a failed transfer says what it was and what the controller showed. */
static int mv320_ddc_transfer(struct mv320_hdmi *hdmi, u8 slave, u8 offset,
			      u8 segment, u8 *data, unsigned int length, bool write)
{
	int ret = mv320_ddc_transfer_raw(hdmi, slave, offset, segment, data, length, write);

	if (ret)
		dev_err(hdmi->dev,
			"DDC %s 0x%02x offset 0x%02x segment %u, %u byte%s: %d; TX status 0x%08x, command 0x%08x, count 0x%08x, request 0x%08x, AON DDC 0x%08x pins 0x%08x\\n",
			write ? "write" : "read", slave, offset, segment, length, length == 1 ? "" : "s", ret,
			readl(hdmi->tx + DDC_STATUS), readl(hdmi->tx + DDC_CMD), readl(hdmi->tx + DDC_COUNT),
			readl(hdmi->tx + DDC_REQ), readl(hdmi->aon + AON_DDC_ERR), readl(hdmi->aon + AON_DDC_PINS));
	return ret;
}

/* HG680-KF: every failed step of the link setup says which one and what the registers hold. */
static int kf_hdmi_step(struct mv320_hdmi *hdmi, const char *step, int ret)
{
	u32 crg[6];

	if (!ret)
		return 0;
	regmap_read(hdmi->crg, CRG_HPLL0, &crg[0]);
	regmap_read(hdmi->crg, CRG_HPLL1, &crg[1]);
	regmap_read(hdmi->crg, CRG_TX, &crg[2]);
	regmap_read(hdmi->crg, CRG_PHY, &crg[3]);
	regmap_read(hdmi->crg, CRG_HD0, &crg[4]);
	regmap_read(hdmi->crg, CRG_VDP, &crg[5]);
	dev_err(hdmi->dev,
		"HDMI TX: %s failed: %d; TX reset 0x%08x; packets stable 0x%08x link 0x%08x encoder 0x%08x; video 0xc0 0x%08x 0xc4 0x%08x 0x134 0x%08x 0x180 0x%08x; audio ctrl 0x%08x N 0x%08x SW CTS 0x%08x HW CTS 0x%08x ACR 0x%08x; PHY power 0x%08x status 0x%08x; CRG HPLL0 0x%08x HPLL1 0x%08x HD0 0x%08x TX 0x%08x PHY 0x%08x VDP 0x%08x; AON HPD 0x%08x\\n",
		step, ret, readl(hdmi->tx + TX_RESET), readl(hdmi->packets + PKT_STABLE),
		readl(hdmi->packets + PKT_LINK_MODE), readl(hdmi->packets + PKT_ENCODER),
		readl(hdmi->video + 0xc0), readl(hdmi->video + 0xc4), readl(hdmi->video + 0x134),
		readl(hdmi->video + 0x180), readl(hdmi->audio + AUD_CTRL), readl(hdmi->audio + AUD_N),
		readl(hdmi->audio + AUD_SW_CTS), readl(hdmi->audio + AUD_HW_CTS), readl(hdmi->audio + AUD_ACR),
		readl(hdmi->phy + PHY_POWER), readl(hdmi->phy + PHY_LOCK_STATUS),
		crg[0], crg[1], crg[4], crg[2], crg[3], crg[5], readl(hdmi->aon + AON_HPD_STATUS));
	return ret;
}

/*
 * HG680-KF: the totals the transmitter latches may differ from the mode by a few units (this
 * box: 2202/1124 for 1080p60, active 1920/1080 exact; the HG680KD: the mode itself).
 */
static bool mv320_timing_latched(u32 value, unsigned int total, unsigned int display)
{
	unsigned int latched = value >> 13;

	return latched + 4 >= total && latched <= total + 4 && (value & 0x1fff) == display;
}
'''
swap(head, raw)
swap(tail, wrapper)
swap("#include <linux/bitfield.h>\n#include <linux/delay.h>\n",
     "#include <linux/bitfield.h>\n#include <linux/debugfs.h>\n#include <linux/delay.h>\n")
# 3. CRG 0xd8 whole (see above); CRG 0xd8 is CRG_HD0 in the driver.
swap("\tret = regmap_update_bits(crg, CRG_HD0, BIT(16) | GENMASK(19, 18),\n"
     "\t\t\t\t BIT(16) | (mode->hd0_div << 18));\n",
     "\t/* HG680-KF: the whole word, as the vendor kernel leaves it (bit 6 and bit 28 kept from\n"
     "\t * U-Boot made the channel run at half the clock on this box). */\n"
     "\tret = regmap_update_bits(crg, CRG_HD0,\n"
     "\t\t\t\t BIT(30) | GENMASK(29, 27) | GENMASK(19, 16) | GENMASK(6, 0),\n"
     "\t\t\t\t BIT(30) | BIT(16) | (mode->hd0_div << 18) | 0x19);\n")
swap("struct mv320_hdmi {\n\tvoid __iomem *tx, *aon, *video, *audio, *packets, *phy;\n\tstruct regmap *crg;\n",
     "struct mv320_hdmi {\n\tstruct device *dev;\t\t/* HG680-KF: for the log of a failed step */\n"
     "\tvoid __iomem *tx, *aon, *video, *audio, *packets, *phy;\n\tstruct regmap *crg;\n")
swap("\thdmi->crg = crg;\n\thdmi->connector = connector;\n",
     "\thdmi->dev = dev;\n\thdmi->crg = crg;\n\thdmi->connector = connector;\n")
# 7. A sink that keeps HPD low (a 28C1Q drops it when it sleeps) is taken as present: the
#    transmitter's clocks can then be tried for every mode without the sink, with its EDID
#    forced (debugfs edid_override).
swap("static bool mv320_hdmi_connected(struct mv320_hdmi *hdmi)\n{\n"
     "\t/* RxSense shares the event IRQ. Only HPD establishes DDC presence. */\n"
     "\treturn readl(hdmi->aon + AON_HPD_STATUS) & AON_HPD;\n}\n",
     '''/* HG680-KF: the sink is taken as present whatever HPD says.  For a sink asleep (a 28C1Q
 * drops HPD when it sleeps): nothing can be read from it then, so the connector's EDID is
 * forced (debugfs edid_override) and the transmitter's clocks are tried for every mode. */
static unsigned int kf_hp_hold;
module_param(kf_hp_hold, uint, 0644);
MODULE_PARM_DESC(kf_hp_hold, "1: the sink is taken as present whatever HPD says");

static bool mv320_hdmi_connected(struct mv320_hdmi *hdmi)
{
	/* RxSense shares the event IRQ. Only HPD establishes DDC presence. */
	return kf_hp_hold || (readl(hdmi->aon + AON_HPD_STATUS) & AON_HPD);
}
''')

# 2. SCDC only with a sink that advertises it; its values are logged on every path.
start_old = ("\tint ret;\n\n\tmutex_lock(&hdmi->ddc_lock);\n"
             "\tret = mv320_ddc_transfer(hdmi, SCDC_ADDR, SCDC_SINK_VERSION, 0, &version, 1, false);\n")
start_new = ("\tint ret;\n\n"
             "\t/* HG680-KF: the sink does not advertise SCDC (no HF-VSDB bit): leave it alone. */\n"
             "\tif (!required)\n\t\treturn 0;\n\n"
             "\tmutex_lock(&hdmi->ddc_lock);\n"
             "\tret = mv320_ddc_transfer(hdmi, SCDC_ADDR, SCDC_SINK_VERSION, 0, &version, 1, false);\n")
swap(start_old, start_new)
swap("\tu8 version, value, config, flags = high ? SCDC_TMDS_MASK : 0;\n",
     "\tu8 version = 0, value = 0, config = 0, flags = high ? SCDC_TMDS_MASK : 0;\n")
swap("\tif (!ret && (value & SCDC_TMDS_MASK) != flags)\n\t\tret = -EIO;\n\nunlock:\n",
     "\tif (!ret && (value & SCDC_TMDS_MASK) != flags)\n\t\tret = -EIO;\n\nunlock:\n"
     "\t/* HG680-KF: the values of every SCDC step, for a sink that answers differently. */\n"
     "\tdev_info(hdmi->dev,\n"
     "\t\t \"SCDC (%s, %s): sink version %u, TMDS config 0x%02x written, 0x%02x read back: %d\\n\",\n"
     "\t\t required ? \"required\" : \"optional\", high ? \"above 340 MHz\" : \"up to 340 MHz\",\n"
     "\t\t version, config, value, ret);\n")

# 1b. The steps of the link setup.
swap("\tret = readl_poll_timeout(hdmi->phy + PHY_LOCK_STATUS, value, !(value & PHY_PLL_LOCK),\n"
     "\t\t\t\t 10, 3000);\n\tif (ret)\n\t\treturn ret;\n"
     "\tret = mv320_hdmi_clocks(hdmi, mode);\n\tif (ret)\n\t\treturn ret;\n"
     "\tret = mv320_hdmi_phy(hdmi, mode);\n\tif (ret)\n\t\treturn ret;\n",
     "\tret = kf_hdmi_step(hdmi, \"PHY PLL power-down\", readl_poll_timeout(hdmi->phy + PHY_LOCK_STATUS,\n"
     "\t\t\t\t\t\t\t\t   value, !(value & PHY_PLL_LOCK), 10, 3000));\n\tif (ret)\n\t\treturn ret;\n"
     "\tret = kf_hdmi_step(hdmi, \"clocks\", mv320_hdmi_clocks(hdmi, mode));\n\tif (ret)\n\t\treturn ret;\n"
     "\tret = kf_hdmi_step(hdmi, \"PHY\", mv320_hdmi_phy(hdmi, mode));\n\tif (ret)\n\t\treturn ret;\n")
swap("\tret = readl_poll_timeout(audio + AUD_HW_CTS, cts,\n"
     "\t\t\t\t abs((int)(cts & AUD_ACR_VALUE) - (int)tmds_khz) <= 8, 1000, 180000);\n\tif (ret)\n\t\treturn ret;\n",
     "\tret = kf_hdmi_step(hdmi, \"audio CTS\", readl_poll_timeout(audio + AUD_HW_CTS, cts,\n"
     "\t\t\t\t abs((int)(cts & AUD_ACR_VALUE) - (int)tmds_khz) <= 8, 1000, 180000));\n\tif (ret)\n\t\treturn ret;\n")
swap("\tret = readl_poll_timeout(hdmi->packets + PKT_STABLE, value, value & BIT(0), 1000, 180000);\n\tif (ret)\n\t\treturn ret;\n",
     "\tret = kf_hdmi_step(hdmi, \"packets stable\", readl_poll_timeout(hdmi->packets + PKT_STABLE, value,\n"
     "\t\t\t\t\t\t\t    value & BIT(0), 1000, 180000));\n\tif (ret)\n\t\treturn ret;\n")
swap("\tret = readl_poll_timeout(hdmi->video + 0xc0, value,\n"
     "\t\t\t\t (value & GENMASK(25, 0)) == (m->htotal << 13 | m->hdisplay),\n"
     "\t\t\t\t 1000, 180000);\n\tif (ret)\n\t\treturn ret;\n",
     "\tret = kf_hdmi_step(hdmi, \"horizontal timing latched\",\n"
     "\t\t\t readl_poll_timeout(hdmi->video + 0xc0, value,\n"
     "\t\t\t\t\t mv320_timing_latched(value, m->htotal, m->hdisplay),\n"
     "\t\t\t\t\t 1000, 180000));\n\tif (ret)\n\t\treturn ret;\n")
swap("\tret = readl_poll_timeout(hdmi->video + 0xc4, value,\n"
     "\t\t\t\t (value & GENMASK(25, 0)) == (m->vtotal << 13 | m->vdisplay),\n"
     "\t\t\t\t 1000, 180000);\n\tif (ret)\n\t\treturn ret;\n",
     "\tret = kf_hdmi_step(hdmi, \"vertical timing latched\",\n"
     "\t\t\t readl_poll_timeout(hdmi->video + 0xc4, value,\n"
     "\t\t\t\t\t mv320_timing_latched(value, m->vtotal, m->vdisplay),\n"
     "\t\t\t\t\t 1000, 180000));\n\tif (ret)\n\t\treturn ret;\n"
     "\tdev_info(hdmi->dev,\n"
     "\t\t \"HDMI TX: input timing latched: H %u/%u, V %u/%u (total/active; the mode has %u/%u and %u/%u)\\n\",\n"
     "\t\t readl(hdmi->video + 0xc0) >> 13, readl(hdmi->video + 0xc0) & 0x1fff,\n"
     "\t\t readl(hdmi->video + 0xc4) >> 13, readl(hdmi->video + 0xc4) & 0x1fff,\n"
     "\t\t m->htotal, m->hdisplay, m->vtotal, m->vdisplay);\n")
swap("\tbool high = mode->tmds_khz > 340000;\n\tu32 value;\n\tint ret;\n",
     "\tbool high = mode->tmds_khz > 340000;\n\tu32 value;\n\tint ret;\n\tunsigned int tries;\n")
swap("\t\tret = mv320_scdc_configure(hdmi, scdc, high);\n\t\tif (ret && (scdc || high))\n\t\t\treturn ret;\n",
     "\t\t/* HG680-KF: a sink that has just woken up, or has just lost and got back its\n"
     "\t\t * signal, does not answer SCDC for a moment (IOC 28C1Q: -5 at the mode set right\n"
     "\t\t * after a boot with the monitor on, or right after it woke; 0 once it is calm):\n"
     "\t\t * three tries, 20 ms apart.  Below 340 MHz the link needs nothing from SCDC --\n"
     "\t\t * the write only puts the sink back to unscrambled -- so a sink that stays\n"
     "\t\t * silent there costs a warning, not the picture.\n"
     "\t\t */\n"
     "\t\tfor (tries = 0; tries < 3; tries++) {\n"
     "\t\t\tret = mv320_scdc_configure(hdmi, scdc, high);\n"
     "\t\t\tif (!ret)\n"
     "\t\t\t\tbreak;\n"
     "\t\t\tmsleep(20);\n"
     "\t\t}\n"
     "\t\tif (ret) {\n"
     "\t\t\tret = kf_hdmi_step(hdmi, \"SCDC\", ret);\n"
     "\t\t\tif (high)\n"
     "\t\t\t\treturn ret;\n"
     "\t\t\tdev_warn(hdmi->dev,\n"
     "\t\t\t\t \"SCDC did not answer: the link is enabled without it (nothing below 340 MHz needs it)\\n\");\n"
     "\t\t}\n")
swap("\t\tret = mv320_scdc_wait_lock(hdmi);\n", "\t\tret = kf_hdmi_step(hdmi, \"SCDC lock\", mv320_scdc_wait_lock(hdmi));\n")
swap("\tret = mv320_hdmi_audio(hdmi, mode->tmds_khz);\n\tif (ret)\n\t\treturn ret;\n",
     "\tret = kf_hdmi_step(hdmi, \"audio\", mv320_hdmi_audio(hdmi, mode->tmds_khz));\n\tif (ret)\n\t\treturn ret;\n")
# 7. Modes outside the table (see above): the fragment takes the place of
#    mv320_hdmi_find_mode, the lookup by the sink's limits says why a mode does not fit, and
#    only 1080p60 is preferred.
swap("#include <linux/io.h>\n#include <linux/iopoll.h>\n#include <linux/mfd/syscon.h>\n",
     "#include <linux/io.h>\n#include <linux/iopoll.h>\n#include <linux/math64.h>\n"
     "#include <linux/mfd/syscon.h>\n#include <linux/module.h>\n")
swap_from("const struct mv320_hdmi_mode *mv320_hdmi_find_mode(const struct drm_display_mode *mode)\n",
          "\treturn NULL;\n}\n", open(mpath).read())
swap_from("const struct mv320_hdmi_mode *mv320_hdmi_select_mode(struct mv320_hdmi *hdmi,\n",
          "\treturn NULL;\n}\n",
'''/* HG680-KF: a row of the table, or a link computed for any other mode the sink and the clocks
 * can carry (kf_hdmi_mode_link); says why not otherwise. */
enum drm_mode_status mv320_hdmi_select_mode(struct mv320_hdmi *hdmi,
					    const struct drm_display_mode *mode,
					    struct mv320_hdmi_mode *link)
{
	const struct drm_display_info *info = &hdmi->connector->display_info;
	unsigned int max_tmds = info->max_tmds_clock ?: 165000;
	enum drm_mode_status status;
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(mv320_hdmi_modes); i++) {
		const struct mv320_hdmi_mode *row = &mv320_hdmi_modes[i];

		if (!mv320_mode_matches(mode, row) || row->tmds_khz > max_tmds)
			continue;
		if (row->y420 ? !drm_mode_is_420(info, mode) : drm_mode_is_420_only(info, mode))
			continue;
		if (row->tmds_khz > 340000 &&
		    (!info->is_hdmi || !info->hdmi.scdc.supported))
			continue;
		*link = *row;
		return MODE_OK;
	}
	status = kf_hdmi_mode_link(mode, link);
	if (status != MODE_OK)
		return status;
	if (link->tmds_khz > max_tmds)
		return MODE_CLOCK_HIGH;
	if (drm_mode_is_420_only(info, mode))
		return MODE_NO_420;
	return MODE_OK;
}
''')
swap_from("\tcount = drm_edid_connector_add_modes(connector);\n\tif (count) {\n",
          "\t\treturn count;\n\t}\n",
'''	count = drm_edid_connector_add_modes(connector);
	if (count) {
		/*
		 * fbdev uses a full-size dumb buffer.  Preferred is the one mode whose clocks
		 * and PHY settings are known to work on this box -- 1080p60 -- and only it
		 * (HG680-KF: with every mode of an EDID accepted, the sink's own preferred
		 * mode, a 28C1Q's 2560x2880 at 30 Hz, is what a desktop would pick).
		 */
		struct drm_display_mode *safe = NULL;
		unsigned int match = DRM_MODE_MATCH_TIMINGS | DRM_MODE_MATCH_CLOCK |
				     DRM_MODE_MATCH_FLAGS;

		list_for_each_entry(mode, &connector->probed_modes, head)
			if (drm_mode_match(mode, &mv320_hdmi_modes[0].timing, match))
				safe = mode;
		if (safe)
			list_for_each_entry(mode, &connector->probed_modes, head) {
				if (drm_mode_match(mode, &mv320_hdmi_modes[0].timing, match))
					mode->type |= DRM_MODE_TYPE_PREFERRED;
				else
					mode->type &= ~DRM_MODE_TYPE_PREFERRED;
			}
		return count;
	}
''')
swap("\tmv320_hdmi_update(phy, 0x74, GENMASK(17, 6), high ? 0 : 0x0002da00);\n"
     "\twritel(high ? 0x60606060 : 0x20202060, phy + 0x78);\n",
     "\tmv320_hdmi_update(phy, 0x74, GENMASK(17, 6),\n"
     "\t\t\t  mode->computed ? mode->phy74 : high ? 0 : 0x0002da00);\n"
     "\twritel(mode->computed ? mode->phy78 : high ? 0x60606060 : 0x20202060, phy + 0x78);\n")
swap("\tvoid __iomem *video = hdmi->video;\n\tu32 value;\n\tint ret;\n\n"
     "\tmv320_hdmi_update(hdmi->phy, PHY_POWER, PHY_PLL_PD, PHY_PLL_PD);\n",
     "\tvoid __iomem *video = hdmi->video;\n\tu32 value;\n\tint ret;\n\n"
     "\tif (mode->computed)\t\t/* HG680-KF: a mode outside the table */\n"
     "\t\tkf_hdmi_log_link(hdmi, mode);\n"
     "\tmv320_hdmi_update(hdmi->phy, PHY_POWER, PHY_PLL_PD, PHY_PLL_PD);\n")
regs = open(rpath).read()
swap("\tmv320_hdmi_update(hdmi->packets, PKT_GCP, AVMUTE_SET | AVMUTE_CLEAR, AVMUTE_CLEAR);\n"
     "\treturn 0;\n}\n",
     "\tmv320_hdmi_update(hdmi->packets, PKT_GCP, AVMUTE_SET | AVMUTE_CLEAR, AVMUTE_CLEAR);\n"
     "\tif (hdmi_sink && scdc)\n"
     "\t\t/* HG680-KF: what the sink reports of the link, once it has had the signal. */\n"
     "\t\tkf_hdmi_sink_status(hdmi);\n"
     "\treturn 0;\n}\n" + regs)
open(path, "w").write(src)

name, src = "hi3798mv320-hdmi.h", open(hpath).read()
swap("struct platform_device;\nstruct regmap;\n", "struct platform_device;\nstruct regmap;\nstruct dentry;\n")
swap("\t\t      bool hdmi_sink, bool scdc);\n",
     "\t\t      bool hdmi_sink, bool scdc);\n"
     "void mv320_hdmi_debugfs_init(struct mv320_hdmi *hdmi, struct dentry *root);\n")
# 7. The computed fields of a link, and the lookups fill a link instead of returning a row.
swap("\tu8 vic, vdp_div, hd0_div, ssc_div, tmds_div, phy_divsel;\n\tbool y420;\n};\n",
     "\tu8 vic, vdp_div, hd0_div, ssc_div, tmds_div, phy_divsel;\n\tbool y420;\n"
     "\t/* HG680-KF: set for a mode kf_hdmi_mode_link computed (not one of the four rows) */\n"
     "\tbool computed;\n\tu32 phy74, phy78;\n};\n")
swap_from("const struct mv320_hdmi_mode *mv320_hdmi_find_mode(const struct drm_display_mode *mode);\n",
          "const struct drm_display_mode *mode);\n",
          "enum drm_mode_status mv320_hdmi_find_mode(const struct drm_display_mode *mode,\n"
          "\t\t\t\t\t  struct mv320_hdmi_mode *link);\n"
          "enum drm_mode_status mv320_hdmi_select_mode(struct mv320_hdmi *hdmi,\n"
          "\t\t\t\t\t    const struct drm_display_mode *mode,\n"
          "\t\t\t\t\t    struct mv320_hdmi_mode *link);\n")
open(hpath, "w").write(src)

name, src = "hi3798mv320-vdp.c", open(vpath).read()
swap("static const struct drm_driver mv320_drm_driver = {\n",
     "static void mv320_debugfs_init(struct drm_minor *minor)\n"
     "{\n"
     "\tstruct mv320_vdp *vdp = to_vdp(minor->dev);\n\n"
     "\tif (vdp->hdmi)\n"
     "\t\tmv320_hdmi_debugfs_init(vdp->hdmi, minor->debugfs_root);\n"
     "}\n\n"
     "static const struct drm_driver mv320_drm_driver = {\n")
swap("\t.dumb_create = mv320_dumb_create,\n", "\t.dumb_create = mv320_dumb_create,\n"
     "\t.debugfs_init = mv320_debugfs_init,\n")
# 7. The link by value in the CRTC state; a mode may be taller than G0 scans out.
swap("\tconst struct mv320_hdmi_mode *link;\n\tbool hdmi_sink;\n",
     "\tstruct mv320_hdmi_mode link;\t/* HG680-KF: by value: a computed mode is in no table */\n"
     "\tbool hdmi_sink;\n")
swap("mv320_hdmi_enable(vdp->hdmi, native->link, ", "mv320_hdmi_enable(vdp->hdmi, &native->link, ")
swap("mv320_hdmi_prepare(vdp->hdmi, native->link, ", "mv320_hdmi_prepare(vdp->hdmi, &native->link, ")
swap("\t\t\t\t  native->link->y420 ? HD0_GDM_RGB_TO_YUV : 0);\n",
     "\t\t\t\t  native->link.y420 ? HD0_GDM_RGB_TO_YUV : 0);\n")
swap("writel(native->link->y420 ?", "writel(native->link.y420 ?")
swap("\tif (vdp->hdmi)\n\t\treturn mv320_hdmi_find_mode(mode) ? MODE_OK : MODE_BAD;\n",
     "\tif (vdp->hdmi) {\n\t\tstruct mv320_hdmi_mode link;\n\n"
     "\t\treturn mv320_hdmi_find_mode(mode, &link);\n\t}\n")
swap("\tnative->link = mv320_hdmi_select_mode(vdp->hdmi, &s->mode);\n\tif (!native->link)\n"
     "\t\treturn -EINVAL;\n",
     "\tif (mv320_hdmi_select_mode(vdp->hdmi, &s->mode, &native->link) != MODE_OK)\n"
     "\t\treturn -EINVAL;\n")
swap("conn_state->hdmi.output_format = native->link->y420 ?",
     "conn_state->hdmi.output_format = native->link.y420 ?")
swap("conn_state->hdmi.tmds_char_rate = native->link->tmds_khz * 1000ULL;",
     "conn_state->hdmi.tmds_char_rate = native->link.tmds_khz * 1000ULL;")
swap("\tstruct mv320_hdmi *hdmi = to_vdp(connector->dev)->hdmi;\n\n"
     "\treturn !hdmi || mv320_hdmi_select_mode(hdmi, mode) ? MODE_OK : MODE_BAD;\n",
     "\tstruct mv320_hdmi *hdmi = to_vdp(connector->dev)->hdmi;\n"
     "\tstruct mv320_hdmi_mode link;\n\n"
     "\treturn hdmi ? mv320_hdmi_select_mode(hdmi, mode, &link) : MODE_OK;\n")
# KD's mv320_g0_scale() is left as it is (2x only for 4K60): a mode taller than 4K goes through
# G0 at its own size like 4K30 -- 2560x2880 at 30 Hz did not underflow on the box (2026-12-07).
# A knob that scanned such modes at half size (kf_g0_half, builds of 2026-12-06) was dropped:
# the legacy SETCRTC refuses a framebuffer smaller than the mode (drm_crtc_check_viewport ->
# -ENOSPC), so it needed the atomic API and a userspace made for it.
swap("\tdrm->mode_config.max_height = 2176;\n",
     "\t/* HG680-KF: modes taller than 4K (a 28C1Q's 2560x2880 at 30 Hz) with the HDMI transmitter. */\n"
     "\tdrm->mode_config.max_height = native_hdmi ? 4096 : 2176;\n")
open(vpath, "w").write(src)
PY
for d in arm64 arm64-all-2g arm64-all-2g-hdmi arm64-all-2g-hdmi-bt \
         arm64-all-2g-hdmi-bt-emmc-hs400 arm64-all-2g-hdmi-bt-dvfs; do
    install -m644 "$inputs/hi3798mv320-fiberhome-hg680kd-$d.dts" "$dtsdir/"
done
install -m644 "$inputs/hi3798mv320-jpgd.dtsi" "$dtsdir/"     # the -distro board file includes it
# <dts>.dts is installed under its own name (the -distro file includes it by name) and is also
# what the RAM and rescue variants build; the distribution variants build $board_file instead.
for b in $dts $board_file; do
    install -m644 "$board_src/$b.dts" "$dtsdir/"
    if ! grep -Fq " $b.dtb" "$dtsdir/Makefile"; then
        echo "dtb-y += $b.dtb" >>"$dtsdir/Makefile"
    fi
done

# ---- 3. BusyBox (static, glibc) with the KD fragments plus the KF additions
if [[ $initramfs == full ]]; then
    echo "== BusyBox"
    bb="$work/busybox-$busybox_ver"
    bbout="$work/busybox-out"
    mkdir -p "$bbout"
    if [[ ! -d $bb ]]; then
        tar -xf "$ML_DL/busybox-$busybox_ver.tar.bz2" -C "$work"
    fi
    make -s -C "$bb" O="$bbout" allnoconfig
    cat "$inputs/busybox.config" "$inputs/busybox-fastfetch.config" "$inputs/busybox-2g.config" \
        "$inputs/busybox-net.config" "$board_src/busybox-kf.config" >"$out/busybox-fragment"
    while IFS='=' read -r key value; do
        [[ $key == CONFIG_* && $value == y ]] || continue
        "$linux/scripts/config" --file "$bbout/.config" --enable "${key#CONFIG_}"
    done <"$out/busybox-fragment"
    make -s -C "$bb" O="$bbout" oldconfig < <(yes '') >/dev/null
    if ! make -s -C "$bb" O="$bbout" -j"$jobs" >"$out/busybox-build.log" 2>&1; then
        tail -40 "$out/busybox-build.log"
        exit 1
    fi

    # ---- 4. test programs and the initramfs
    echo "== initramfs"
    hdr="$work/hdro"
    if [[ ! -d $hdr/usr/include/drm ]]; then
        mkdir -p "$hdr"
        make -s -C "$linux" O="$hdr" ARCH=arm64 headers_install
    fi
    for t in lima-test memtest-2g fb-test bt-test; do
        gcc -O2 -static -Wall -Wextra -I"$hdr/usr/include" -o "$out/$t" "$inputs/$t.c"
    done
    gcc -O2 -o "$out/gen_init_cpio" "$linux/usr/gen_init_cpio.c"
    # U-Boot's env tools (static): the installer changes the bootloader environment with them.
    # Debian's u-boot-tools package has none, so they are built from U-Boot itself.
    if [[ ! -x $ML_OUT/fwenv/fw_printenv ]]; then
        bash "$ML_TOOLS/fwenv.sh" >"$out/fwenv-build.log" 2>&1 || { tail -20 "$out/fwenv-build.log"; exit 1; }
    fi
    printf 'hg680kf\n' >"$out/hostname"
    printf 'root::0:0:root:/:/bin/sh\n' >"$out/passwd"
    printf '%s\n' "# U-Boot environment: the first 64 KiB of the bootargs partition" \
        "/dev/mmcblk0p2 0x000000 0x10000" >"$out/fw_env.config"
    {
        echo "dir /bin 0755 0 0"
        echo "dir /dev 0755 0 0"
        echo "dir /etc 0755 0 0"
        echo "dir /lib 0755 0 0"
        echo "dir /lib/firmware 0755 0 0"
        echo "dir /lib/firmware/rtl_bt 0755 0 0"
        echo "dir /proc 0755 0 0"
        echo "dir /sys 0755 0 0"
        echo "dir /tmp 01777 0 0"
        echo "nod /dev/console 0600 0 0 c 5 1"
        echo "file /init $init_script 0755 0 0"
        echo "file /bin/busybox $bbout/busybox 0755 0 0"
        echo "file /etc/udhcpc.script $board_src/udhcpc.script 0755 0 0"
        echo "file /etc/hostname $out/hostname 0644 0 0"
        echo "file /etc/passwd $out/passwd 0644 0 0"
        echo "file /etc/fw_env.config $out/fw_env.config 0644 0 0"
        echo "file /bin/fw_printenv $ML_OUT/fwenv/fw_printenv 0755 0 0"
        echo "file /bin/fw_setenv $ML_OUT/fwenv/fw_setenv 0755 0 0"
        echo "file /lib/firmware/rtl_bt/rtl8761btv_vat_fw.bin $ML_FW/rtl8761btv_vat_fw 0644 0 0"
        echo "file /lib/firmware/rtl_bt/rtl8761btv_vat_config.bin $ML_FW/rtl8761btv_vat_config 0644 0 0"
        for t in lima-test memtest-2g fb-test bt-test; do
            echo "file /bin/$t $out/$t 0755 0 0"
        done
        for applet in $("$bbout/busybox" --list); do
            echo "slink /bin/$applet busybox 0777 0 0"
        done
    } >"$out/initramfs.list"
    grep -q "^file /init $init_script " "$out/initramfs.list" || { echo "initramfs.list does not carry $init_script as /init" >&2; exit 1; }
else
    echo "== initramfs (firmware only)"
    {
        # No /init here: the kernel mounts the root itself, and that means it creates /dev/root in
        # this initramfs rootfs before devtmpfs is mounted (mount_root() comes before
        # devtmpfs_mount() in Linux 7.3.6).  Without a /dev it panics with "Failed to create
        # /dev/root: -2" (first boot from the eMMC, 2026-12-05).  /dev/console is init's stdio.
        # The root goes to /root of this rootfs (do_mount_root(): init_mount(name, "/root", ...)):
        # without that directory the mount returns -2 and it panics "VFS: Cannot open root device
        # ... error -2" (same day, second try).  The three lines are the kernel's own
        # usr/default_cpio_list, which a configured initramfs source replaces altogether.
        # Neither gen_init_cpio nor the kernel makes parent directories: the dir lines are a must.
        echo "dir /dev 0755 0 0"
        echo "nod /dev/console 0600 0 0 c 5 1"
        echo "dir /root 0700 0 0"
        echo "dir /lib 0755 0 0"
        echo "dir /lib/firmware 0755 0 0"
        echo "dir /lib/firmware/rtl_bt 0755 0 0"
        echo "file /lib/firmware/rtl_bt/rtl8761btv_vat_fw.bin $ML_FW/rtl8761btv_vat_fw 0644 0 0"
        echo "file /lib/firmware/rtl_bt/rtl8761btv_vat_config.bin $ML_FW/rtl8761btv_vat_config 0644 0 0"
    } >"$out/initramfs.list"
    gcc -O2 -o "$out/gen_init_cpio" "$linux/usr/gen_init_cpio.c"
fi
"$out/gen_init_cpio" -t "$SOURCE_DATE_EPOCH" "$out/initramfs.list" >"$out/initramfs.cpio"

# ---- 5. kernel: allnoconfig seeded with the KD fragments (same chain as build_arm64.sh)
echo "== kernel config"
cfg="$out/all.config"
{
    sed '/^CONFIG_LOCALVERSION=/d; /^CONFIG_CMDLINE=/d' "$inputs/arm64.config"
    sed '/^CONFIG_LOCALVERSION=/d' "$inputs/arm64-all-2g.config"
    sed '/^CONFIG_LOCALVERSION=/d; /^CONFIG_CMDLINE=/d' "$inputs/arm64-all-2g-hdmi.config"
    sed '/^CONFIG_LOCALVERSION=/d' "$inputs/arm64-all-2g-hdmi-bt-emmc-hs400.config"
    cat "$inputs/arm64-all-2g-hdmi-bt-dvfs.config"
    cat "$inputs/arm64-7.3.5-f2fs-zram.config"
    cat "$board_src/kernel-kf.config"
    echo "CONFIG_CMDLINE=\"console=tty0 console=ttyAMA0,115200n8 earlycon=pl011,mmio32,0xf8b00000 $cmdline${rw:+ $rw}${KF_EXTRA_CMDLINE:+ $KF_EXTRA_CMDLINE} clk_ignore_unused blkdevparts=mmcblk0:$parts\""
    echo "CONFIG_LOCALVERSION=\"$kver\""
} >"$cfg"
if [[ -e $extra_kernel ]]; then
    sed '/^CONFIG_LOCALVERSION=/d; /^CONFIG_CMDLINE=/d' "$extra_kernel" >>"$cfg"
fi
if [[ -n ${KF_EXTRA_CONFIG:-} ]]; then     # experiments: one more fragment, after the variant's own
    [[ -e $KF_EXTRA_CONFIG ]] || { echo "KF_EXTRA_CONFIG: no such file: $KF_EXTRA_CONFIG" >&2; exit 1; }
    sed '/^CONFIG_LOCALVERSION=/d; /^CONFIG_CMDLINE=/d' "$KF_EXTRA_CONFIG" >>"$cfg"
fi
if (( $(wc -l <"$cfg") < 100 )); then      # an empty fragment silently keeps the previous .config
    echo "all.config has only $(wc -l <"$cfg") lines" >&2
    exit 1
fi
make -s -C "$linux" O="$out" ARCH=arm64 KCONFIG_ALLCONFIG="$cfg" allnoconfig
"$linux/scripts/config" --file "$out/.config" --set-str INITRAMFS_SOURCE "$out/initramfs.cpio"
make -s -C "$linux" O="$out" ARCH=arm64 olddefconfig
required="ARM64 ARM_GIC_V3 ARM_PSCI_FW ARM_ARCH_TIMER SMP OF SERIAL_AMBA_PL011_CONSOLE \
    SERIAL_EARLYCON CMDLINE_FORCE ARCH_HISI USB_XHCI_HI3798MV320 USB_DWC3 USB_DWC3_HOST \
    MMC_SDHCI_HI3798MV320 HIX5HD2_GMAC DRM_LIMA COMMON_CLK_HI3798MV320_RESET DRM_SIMPLEDRM FB_DEVICE \
    UNIX DEVMEM \
    CMDLINE_PARTITION EXT4_FS FW_LOADER BT SERIAL_DEV_BUS BT_HCIUART_SERDEV BT_HCIUART_RTL \
    HI3798MV320_THERMAL REGULATOR_HI3798MV320_CPU CPUFREQ_DT BLK_DEV_INITRD"
if [[ $extra_kernel != /dev/null ]]; then
    required+=" CGROUPS CGROUP_SCHED CGROUP_PIDS MEMCG INOTIFY_USER FANOTIFY NAMESPACES NET_NS \
        SECCOMP_FILTER OVERLAY_FS SQUASHFS SQUASHFS_ZSTD TMPFS_POSIX_ACL EXT4_FS_POSIX_ACL \
        IPV6 NF_TABLES IP_NF_IPTABLES_LEGACY BRIDGE VETH TUN USB_HID INPUT_EVDEV"
fi
# The distro board file deletes the firmware framebuffer, so its kernel has to carry the native
# display driver and sound (and CMA for their buffers); a kernel with these drivers on the firmware
# framebuffer's board file would have two scan-outs fighting over the same layer.
if [[ -n $desktop ]]; then
    required+=" DRM_HI3798MV320_VDP SND_HI3798MV320_AIAO SND DRM_GEM_DMA_HELPER CMA"
else
    for key in DRM_HI3798MV320_VDP SND_HI3798MV320_AIAO; do
        grep -qx "CONFIG_$key=y" "$out/.config" \
            && { echo "CONFIG_$key=y needs the distro board file (the firmware framebuffer is still in this one)" >&2; exit 1; }
    done
fi
for key in $required; do
    grep -qx "CONFIG_$key=y" "$out/.config" || { echo "Missing CONFIG_$key" >&2; exit 1; }
done
# The forced command line decides what the image may do to the eMMC: only installer, final and
# rescue images carry the eMMC parameter, by the name the kernel gave it, and the partition table
# has to be the variant's own.
cmdline_line=$(grep '^CONFIG_CMDLINE=' "$out/.config")
if [[ -n $rw ]]; then
    [[ $cmdline_line == *" $kf_rw "* ]] || { echo "writable image without $kf_rw on the command line" >&2; exit 1; }
else
    [[ $cmdline_line != *kf_emmc_rw* ]] || { echo "read-only image carries the eMMC parameter" >&2; exit 1; }
fi
[[ $cmdline_line == *"$table"* ]] || { echo "the command line has no $table partition" >&2; exit 1; }
if [[ -n $desktop ]]; then
    [[ $cmdline_line == *" cma=384M"* ]] || { echo "the distro board file without cma=384M on the command line" >&2; exit 1; }
fi

echo "== kernel build ($jobs jobs)"
if ! make -C "$linux" O="$out" ARCH=arm64 -j"$jobs" Image "hisilicon/$board_file.dtb" \
        >"$out/kernel-build.log" 2>&1; then
    tail -60 "$out/kernel-build.log"
    exit 1
fi
if grep -E 'warning:|Error 1' "$out/kernel-build.log" | head -20; then
    echo "(warnings above, if any)"
fi
# The built-in initramfs sits raw in the Image, so what PID 1 it carries can be read off it:
# 2026-12-05 the installer variant was built with the BusyBox init and came up as a test shell.
case ${VARIANT:-ram} in
    debian|installer) grep -aq 'kf: starting systemd' "$out/arch/arm64/boot/Image" ;;
    *) ! grep -aq 'kf: starting systemd' "$out/arch/arm64/boot/Image" ;;
esac || { echo "the Image does not carry the init script of VARIANT=${VARIANT:-ram}" >&2; exit 1; }
# The image that mounts its root itself (final, probe) has to carry the kernel's default rootfs
# entries in its initramfs: /dev for /dev/root, /dev/console, /root as the mount point.
if [[ ${VARIANT:-ram} == final || ${VARIANT:-ram} == probe ]]; then
    for line in 'dir /dev 0755 0 0' 'nod /dev/console 0600 0 0 c 5 1' 'dir /root 0700 0 0'; do
        grep -qxF "$line" "$out/initramfs.list" \
            || { echo "the initramfs of VARIANT=$VARIANT lacks the line '$line': the kernel cannot mount its root" >&2; exit 1; }
    done
fi
# ...and a writable image's kernel has to know the parameter under the name its command line uses.
if [[ -n $rw ]]; then
    grep -aq "${kf_rw%%=*}" "$out/arch/arm64/boot/Image" \
        || { echo "the kernel does not know the parameter ${kf_rw%%=*}" >&2; exit 1; }
fi

# ---- 6. release
install -m644 "$out/arch/arm64/boot/Image" "$release/Image"
install -m644 "$out/arch/arm64/boot/dts/hisilicon/$board_file.dtb" "$release/$dts.dtb"
install -m644 "$out/.config" "$release/kernel.config"
install -m644 "$out/initramfs.cpio" "$release/initramfs.cpio"
install -m644 "$out/initramfs.list" "$release/initramfs.list"
install -m644 "$out/kernel-build.log" "$release/kernel-build.log"
if [[ -n $desktop ]]; then     # the distro file includes <dts>.dts by name: both belong to the release
    install -m644 "$board_src/$dts.dts" "$release/$dts.dts"
    install -m644 "$board_src/$board_file.dts" "$release/$board_file.dts"
    extra_dts=" $board_file.dts"
else
    install -m644 "$board_src/$dts.dts" "$release/$dts.dts"
    extra_dts=""
fi
python3 -I "$ML_REPO/scripts/pack_arm64.py" --image "$release/Image" --dtb "$release/$dts.dtb" \
    --out "$release" --name uImage
(cd "$release" && sha256sum Image "$dts.dtb" uImage initramfs.cpio kernel.config "$dts.dts" $extra_dts >SHA256SUMS)
ls -la "$release"
