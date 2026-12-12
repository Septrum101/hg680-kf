#!/usr/bin/env bash
# Builds a Debian 13 (trixie) arm64 root filesystem for the HG680-KF mainline kernel: a directory
# under the scratch volume (incremental) and a squashfs image of it in the release dir.
#
# Runs as root inside the linux/arm64 build container (`bash tools/mainline/run.sh rootfs.sh`), the
# same architecture as the box, so debootstrap and chroot need no emulation.  The rootfs carries no
# kernel: the test kernel has everything built in.  This script only writes under the Mac's
# work/mainline/out and the Docker volume; it never touches the box.
#
# Three root filesystems, chosen by KF_PROFILE (run.sh passes it on; full is the default):
#   full     the one so far, out/rootfs: systemd, ssh, the tools of a test system, Mesa, Bluetooth.
#            Root's password is the one of out/rootfs/ROOT_PASSWORD.txt, which the installer system
#            (a RAM boot of this squashfs) is logged into with.  Not given away: `install.py run`
#            installs it over the serial console and it is what the netbooted installer runs.
#   slim     out/rootfs-slim: headless -- no graphics, no Bluetooth, no package documentation, man
#            pages or translations -- with what this board needs put in: the front LED and zram
#            swap.
#   desktop  out/rootfs-desktop: the slim system's with Xfce 4 on Xorg (the Mali-450 draws it),
#            LightDM's login screen, Chinese fonts, fcitx5 with Pinyin, Firefox ESR, PulseAudio and
#            the key tables of the stock firmware's remote controls (kf-desktop-install.sh, in the research
#            folder since 2026-12-10, and kf-irinstall.sh, also there, did the same by hand on 2026-12-06/07).  Documentation, man pages
#            and translations stay.
#   slim and desktop are the two to give away, and alike in what matters at a box: root's password
#   is the image's default, the same on every box (tools/mainline/kf-default-password.txt, said in
#   the release's README), and the first login has to change it: the password is marked as
#   expired, so a login over ssh or on the console asks for a new one before anything else.  eth0
#   gets the box's own address from its deviceinfo partition at boot (tools/mainline/kf-mac).  Both
#   are installed through the rescue page only (install.py web --profile slim|desktop).
#
# Environment: ML_OUT (release dir) ML_FW (BT firmware blobs) ML_WORK (scratch volume)
#              MIRROR (Debian mirror) ML_ROOTFS (scratch rootfs directory) KF_PROFILE (full, slim, desktop)
set -euo pipefail
: "${ML_OUT:?}" "${ML_FW:?}" "${ML_WORK:?}"
mirror=${MIRROR:-http://mirrors.tuna.tsinghua.edu.cn/debian}
profile=${KF_PROFILE:-full}
case $profile in
    full)    root=${ML_ROOTFS:-$ML_WORK/rootfs-trixie};         out="$ML_OUT/rootfs" ;;
    slim)    root=${ML_ROOTFS:-$ML_WORK/rootfs-trixie-slim};    out="$ML_OUT/rootfs-slim" ;;
    desktop) root=${ML_ROOTFS:-$ML_WORK/rootfs-trixie-desktop}; out="$ML_OUT/rootfs-desktop" ;;
    *) echo "unknown KF_PROFILE '$profile' (full, slim or desktop)" >&2; exit 1 ;;
esac
export DEBIAN_FRONTEND=noninteractive LANGUAGE=C.UTF-8
mkdir -p "$out"
echo "== profile: $profile  (rootfs $root)"

echo "== debootstrap"
sed -i "s#http://deb.debian.org/debian#$mirror#g" /etc/apt/sources.list.d/debian.sources
apt-get update -qq
apt-get install -y -qq --no-install-recommends debootstrap squashfs-tools >/dev/null
if [[ ! -d $root ]]; then
    mkdir -p "$root"
    debootstrap --variant=minbase trixie "$root" "$mirror" >"$out/debootstrap.log" 2>&1 \
        || { tail -20 "$out/debootstrap.log"; exit 1; }
fi
echo "deb $mirror trixie main" >"$root/etc/apt/sources.list"

if [[ $profile != full ]]; then
    # What dpkg leaves out from here on.  (What minbase unpacked before the file existed is taken
    # out below.)  The copyright files stay: they say under which licence everything may be passed on.
    mkdir -p "$root/etc/dpkg/dpkg.cfg.d"
    if [[ $profile == slim ]]; then
        cat >"$root/etc/dpkg/dpkg.cfg.d/01-kf-slim" <<'DPKG'
# HG680-KF, slim image: no package documentation, no man pages (the image has no man command), no
# translations (the system runs in C.UTF-8).  The copyright files stay.  To get a package's other
# files back: remove this file and reinstall the package.
path-exclude /usr/share/doc/*
path-include /usr/share/doc/*/copyright
path-exclude /usr/share/man/*
path-exclude /usr/share/info/*
path-exclude /usr/share/locale/*
path-include /usr/share/locale/en/*
DPKG
    else
        # The desktop keeps documentation and man pages; of the translations only English and
        # Chinese stay (the image is for one or the other; all the rest is 165 MiB uncompressed,
        # 48 MiB in the squashfs -- a third of what an install holds in RAM less).  The system's
        # own locales (/usr/lib/locale) are not these: zh_CN.UTF-8 is made below as ever.
        cat >"$root/etc/dpkg/dpkg.cfg.d/01-kf-languages" <<'DPKG'
# HG680-KF, desktop image: the programs' own translations in English and Chinese only.
# To get a package's other translations back: remove this file and reinstall the package.
path-exclude /usr/share/locale/*
path-include /usr/share/locale/locale.alias
path-include /usr/share/locale/en*
path-include /usr/share/locale/zh*
DPKG
    fi
fi

echo "== packages"
# Device nodes and a resolver for the maintainer scripts; the nodes are harmless later (devtmpfs
# is mounted over /dev) and urandom is what ssh-keygen and systemd-sysusers fall back on.
mkdir -p "$root/dev" "$root/proc" "$root/sys"
[[ -e $root/dev/null ]] || mknod -m 666 "$root/dev/null" c 1 3
[[ -e $root/dev/urandom ]] || mknod -m 666 "$root/dev/urandom" c 1 9
[[ -e $root/dev/random ]] || mknod -m 666 "$root/dev/random" c 1 8
[[ -e $root/dev/console ]] || mknod -m 600 "$root/dev/console" c 5 1
rm -f "$root/etc/resolv.conf"                  # a later run finds resolved's dangling symlink here
cp -L /etc/resolv.conf "$root/etc/resolv.conf"
# No service is started by a package's maintainer script while this builds: what invoke-rc.d and
# deb-systemd-invoke ask of policy-rc.d.  debootstrap answers the same way during its second
# stage; this one stands while packages are installed and is gone from the image before the
# squashfs is made (the desktop's packages start a good deal more services than the slim ones).
printf '#!/bin/sh\n# the HG680-KF image is being built: start nothing\nexit 101\n' >"$root/usr/sbin/policy-rc.d"
chmod 755 "$root/usr/sbin/policy-rc.d"
chroot "$root" apt-get update -qq
if [[ $profile == full ]]; then
    packages="systemd systemd-sysv systemd-resolved dbus openssh-server iproute2 iputils-ping procps \
        vim-tiny less ca-certificates locales tzdata kmod e2fsprogs parted u-boot-tools busybox \
        systemd-timesyncd rsync curl wget htop libgl1-mesa-dri libegl-mesa0 libgbm1 mesa-utils bluez"
else
    # What kf-install.sh runs in a chroot of this filesystem needs: systemd (/usr/lib/systemd/
    # system), wget, e2fsprogs, openssh-client (ssh-keygen) and coreutils.  udev: the block and
    # serial devices get their stable names under /dev/disk and /dev/serial (USB disks), and it is
    # what applies the .link file that gives eth0 the box's own address (tools/mainline/kf-mac).
    # python3 for the LED daemon.  zram-tools for swap: the box has 2 GiB and no disk swap.
    packages="systemd systemd-sysv systemd-resolved systemd-timesyncd udev openssh-server iproute2 \
        iputils-ping procps vim-tiny e2fsprogs ca-certificates tzdata kmod busybox wget \
        python3-minimal zram-tools"
fi
chroot "$root" apt-get install -y -qq --no-install-recommends $packages >"$out/packages.log" 2>&1 \
    || { tail -30 "$out/packages.log"; exit 1; }
if [[ $profile == desktop ]]; then
    # The set the user chose for this box on 2026-12-06 (kf-desktop-install.sh, now in the research folder), as
    # it was installed there: the core with what it recommends, then the add-ons without.  Two
    # packages joined: pulseaudio (it came by a recommendation on the box; the image should not
    # depend on one) and ir-keytable, whose udev rule loads the remote controls' key tables.
    # fcitx5-frontend-gtk3 is named because GTK applications (the terminal, Thunar) would otherwise
    # have no input module: it is only a recommendation of fcitx5.  locales: zh_CN.UTF-8 beside
    # en_US, so that a desktop can be switched to Chinese (the image itself runs in C.UTF-8).
    # fonts-noto-color-emoji (2026-12-10, from running the session in a container): the Pinyin of
    # fcitx5 offers an emoji among its first candidates, and no font of the image had one.
    core="xfce4 xfce4-terminal lightdm lightdm-gtk-greeter xserver-xorg-core xserver-xorg-input-libinput \
        fonts-wqy-microhei fonts-noto-color-emoji alsa-utils pulseaudio zram-tools glmark2"
    addons="fcitx5 fcitx5-chinese-addons im-config fcitx5-frontend-gtk3 firefox-esr ir-keytable \
        libdrm-tests v4l-utils locales"
    chroot "$root" apt-get install -y -qq $core >"$out/packages-desktop.log" 2>&1 \
        || { tail -30 "$out/packages-desktop.log"; exit 1; }
    chroot "$root" apt-get install -y -qq --no-install-recommends $addons >>"$out/packages-desktop.log" 2>&1 \
        || { tail -30 "$out/packages-desktop.log"; exit 1; }
fi
chroot "$root" apt-get clean
rm -rf "$root/var/lib/apt/lists/"*

if [[ $profile != full ]]; then
    echo "== $profile: what is in the tree that the excludes now leave out"
    # The same files dpkg leaves out from now on (the file in dpkg.cfg.d), from the packages of
    # minbase and -- for a tree that is built again -- from an earlier build without them.  dpkg's
    # lists still name them, as they would name files left out by the excludes.  Files first, then
    # the directories that are empty.
    [ -d "$root/usr/share/locale" ] && ( cd "$root/usr/share/locale" && find . -mindepth 1 -maxdepth 1 \
        ! -name 'locale.alias' ! -name 'en*' ! -name 'zh*' -exec rm -rf {} + ) || echo "  (no /usr/share/locale)"
    if [[ $profile == slim ]]; then
        [ -d "$root/usr/share/doc" ] || { echo "no /usr/share/doc in the rootfs" >&2; exit 1; }
        find "$root/usr/share/doc" -mindepth 2 \( -type f -o -type l \) ! -name copyright -delete
        find "$root/usr/share/doc" -mindepth 1 -type d -empty -delete
        rm -rf "$root/usr/share/man" "$root/usr/share/info"
        rm -f "$root/usr/share/locale/locale.alias"            # the slim image keeps English only
    fi
fi

echo "== configuration"
chroot "$root" bash -s -- "$profile" <<'EOS'
set -e
profile=$1
echo hg680kf >/etc/hostname
printf '127.0.0.1\tlocalhost\n127.0.1.1\thg680kf\n' >/etc/hosts
echo Asia/Shanghai >/etc/timezone
ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime
if [[ $profile == full ]]; then
    sed -i 's/^# *en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen
    locale-gen
    update-locale LANG=C.UTF-8
else
    # Where Debian 13's systemd looks for it (and where its tmpfiles rule /usr/lib/tmpfiles.d/
    # debian.conf points /etc/default/locale at: `L+ /etc/default/locale ... ../locale.conf` --
    # a file of our own there is replaced at every boot by a link to a file that would not exist,
    # which is what the first RAM boot of this image found, 2026-12-09).  C.UTF-8 is glibc's own:
    # no `locales` package is needed.
    printf 'LANG=C.UTF-8\n' >/etc/locale.conf
    ln -sfn ../locale.conf /etc/default/locale
fi
if [[ $profile == desktop ]]; then
    # Chinese and English as locales to choose from (LANG=zh_CN.UTF-8 in /etc/locale.conf switches
    # the desktop to Chinese); the image itself stays in C.UTF-8, as the system on this box ran.
    printf 'en_US.UTF-8 UTF-8\nzh_CN.UTF-8 UTF-8\n' >/etc/locale.gen
    locale-gen
fi
printf 'console\ntty1\nttyAMA0\n' >/etc/securetty   # serial console login
ln -sf /usr/lib/systemd/system/serial-getty@.service /etc/systemd/system/getty.target.wants/serial-getty@ttyAMA0.service
mkdir -p /etc/systemd/network
# The same for every profile.  (The slim image had RequiredFamilyForOnline=any for a few builds
# on 2026-12-09, against a two-minute wait for the network that was seen when the image was
# booted from RAM: that wait is the netboot initramfs's doing -- it configures eth0 with udhcpc
# before systemd runs and leaves networkd's setup state at "configuring" -- and does not happen
# when networkd brings the link up itself, as it does from the eMMC.  With "any", a network
# without an address of either family would wait those two minutes; the default does not.)
cat >/etc/systemd/network/20-wired.network <<'NET'
[Match]
Name=eth0

[Network]
DHCP=yes

[DHCPv4]
ClientIdentifier=mac
NET
systemctl enable systemd-networkd.service systemd-resolved.service remote-fs.target >/dev/null 2>&1 || true
ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
printf 'PermitRootLogin yes\n' >/etc/ssh/sshd_config.d/60-root.conf
EOS
# U-Boot's env tools and where the environment lives.  Debian's u-boot-tools package ships
# neither the tools nor a config; these are built from U-Boot 2022.07, the version the box runs
# (tools/mainline/fwenv.sh).  The installer changes the bootloader environment with them.
mkdir -p "$root/usr/local/bin"
if [[ ! -x $ML_OUT/fwenv/fw_printenv || ! -x $ML_OUT/fwenv/fw_setenv ]]; then
    echo "no fw_printenv in $ML_OUT/fwenv (bash tools/mainline/run.sh fwenv.sh builds it)" >&2
    exit 1
fi
install -m755 "$ML_OUT/fwenv/fw_printenv" "$root/usr/local/bin/fw_printenv"
install -m755 "$ML_OUT/fwenv/fw_setenv" "$root/usr/local/bin/fw_setenv"
printf '%s\n' "# HG680-KF: the U-Boot environment is the first 64 KiB of the bootargs partition" \
    "/dev/mmcblk0p2 0x000000 0x10000" >"$root/etc/fw_env.config"

if [[ $profile == full ]]; then
    # Root password: generated once and kept next to the image (never printed by the build).  Later
    # runs keep it, so the password of a running system stays valid.
    if [[ ! -s $out/ROOT_PASSWORD.txt ]]; then
        password=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
        printf '%s\n' "$password" >"$out/ROOT_PASSWORD.txt"
        chmod 600 "$out/ROOT_PASSWORD.txt"
    fi
    printf 'root:%s\n' "$(cat "$out/ROOT_PASSWORD.txt")" | chroot "$root" chpasswd
    # Bluetooth: the stock RTL8761BTV-VAT blobs under the names the KD btrtl patch asks for.
    install -D -m644 "$ML_FW/rtl8761btv_vat_fw" "$root/lib/firmware/rtl_bt/rtl8761btv_vat_fw.bin"
    install -D -m644 "$ML_FW/rtl8761btv_vat_config" "$root/lib/firmware/rtl_bt/rtl8761btv_vat_config.bin"
else
    echo "== $profile: an image to give away"
    # Which image this is, for whoever is at a box: `cat /etc/kf-release`.  kf-install.sh reads it
    # to know that root's password is the default, which the first login has to change.
    case $profile in
        slim)    what="slim image: no graphics" ;;
        desktop) what="desktop image: Xfce 4 on Xorg" ;;
    esac
    printf 'HG680-KF Debian 13, %s\n' "$what" >"$root/etc/kf-release"
    # Root's password is the image's default, the same on every box (tools/mainline/kf-default-password.txt),
    # and the first login has to change it: chage -d 0 marks it as expired, so a login over ssh or on the
    # console asks for a new one before anything else.  A password set on the rescue page before the first
    # boot is not expired (chpasswd sets today as the day of the change).
    # The hash is made here, with a salt of fixed bytes (crypt_gensalt_rn takes them), not by chpasswd:
    # the same sources have to give the same image, the hash included.
    hash=$(python3 - "$ML_TOOLS/kf-default-password.txt" <<'PY'
import ctypes, hashlib, sys          # this python has no crypt module: the library's functions directly

with open(sys.argv[1], encoding="utf-8") as f:
    password = f.read().strip().encode()
if not password:
    sys.exit("kf-default-password.txt is empty")
libc = ctypes.CDLL("libcrypt.so.1")
libc.crypt_gensalt_rn.restype = ctypes.c_char_p                  # the output, or None
libc.crypt_gensalt_rn.argtypes = [ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p, ctypes.c_int,
                                  ctypes.c_char_p, ctypes.c_int]
libc.crypt.restype = ctypes.c_char_p
libc.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
setting = ctypes.create_string_buffer(192)                       # CRYPT_GENSALT_OUTPUT_SIZE
salt = hashlib.sha256(b"HG680-KF slim image").digest()[:22]
if not libc.crypt_gensalt_rn(b"$y$", 0, salt, 22, setting, 192):
    sys.exit("crypt_gensalt_rn failed")
print(libc.crypt(password, setting.value).decode("ascii"))
PY
    )
    # usermod writes the hash as it is (chpasswd would make a salt of its own); then the day of the
    # last change becomes 0, which is what makes the password expired
    chroot "$root" usermod -p "$hash" root
    chroot "$root" chage -d 0 root
    # what was written: the hash, and the day 0.  And the hash opens with the default, as the
    # system's own crypt() (the one PAM asks) checks it at a login.
    [ "$(awk -F: '$1 == "root" { print $2 ":" $3 }' "$root/etc/shadow")" = "$hash:0" ] \
        || { echo "root's line in $root/etc/shadow is not the default's hash with the day of change 0:" >&2
             awk -F: '$1 == "root" { print "  field 2: " substr($2, 1, 12) "...  field 3: " $3 }' "$root/etc/shadow" >&2; exit 1; }
    perl -e 'my ($pw, $hash) = @ARGV; exit(crypt($pw, $hash) eq $hash ? 0 : 1)' \
        "$(cat "$ML_TOOLS/kf-default-password.txt")" "$hash" \
        || { echo "the hash of root's password does not open with the password of kf-default-password.txt" >&2; exit 1; }
    # The front LED (red without a network, green with one, blinking with traffic), as it runs on
    # the box since 2026-12-06 (tools/mainline/kf-frontled.py).
    install -m755 "$ML_TOOLS/kf-frontled.py" "$root/usr/local/bin/kf-frontled.py"
    install -m644 "$ML_TOOLS/kf-frontled.service" "$root/etc/systemd/system/kf-frontled.service"
    # zram swap: zram is built into this kernel (no module file), and zramswap's own stop removes
    # the module to get rid of the device, which cannot work here (tools/mainline/zramswap-builtin.conf).
    install -D -m644 "$ML_TOOLS/zramswap-builtin.conf" "$root/etc/systemd/system/zramswap.service.d/builtin.conf"
    # zram-tools starts with `modprobe zram`, which needs to find zram as built in: the kernel's own
    # list, under its release name, and depmod's files beside it (as on the box since 2026-12-06).
    # A kernel with another release name finds nothing there, so the list is kept once more where
    # kf-modules (below) makes that directory from it (tools/mainline/kf-modules).
    board=hi3798mv320-fiberhome-hg680kf-arm64-all-2g
    kbuild=$ML_WORK/out-$board-hdmi-bt-dvfs-final
    [[ -s $kbuild/modules.builtin && -s $kbuild/modules.builtin.modinfo && -s $kbuild/include/config/kernel.release ]] \
        || { echo "no modules.builtin in $kbuild (build VARIANT=final first)" >&2; exit 1; }
    cmp -s "$kbuild/.config" "$ML_OUT/$board-hdmi-bt-dvfs-final/kernel.config" \
        || { echo "$kbuild/.config is not the kernel.config of the release's final image: build the release set first" >&2; exit 1; }
    release=$(cat "$kbuild/include/config/kernel.release")
    install -m755 "$ML_TOOLS/kf-modules" "$root/usr/local/sbin/kf-modules"
    install -m644 "$ML_TOOLS/kf-modules.service" "$root/etc/systemd/system/kf-modules.service"
    mkdir -p "$root/lib/modules/$release" "$root/usr/local/share/kf/modules"
    install -m644 "$kbuild/modules.builtin" "$kbuild/modules.builtin.modinfo" "$root/lib/modules/$release/"
    install -m644 "$kbuild/modules.builtin" "$kbuild/modules.builtin.modinfo" "$root/usr/local/share/kf/modules/"
    : >"$root/lib/modules/$release/modules.order"       # none to order: every module is built in
    # The box's own Ethernet address, read from its deviceinfo partition at every boot and put
    # onto eth0 by udev before the link is ever up (tools/mainline/kf-mac says how).  The board
    # file holds none, so without this every boot would bring eth0 up with a random address.
    install -D -m755 "$ML_TOOLS/kf-mac" "$root/usr/lib/systemd/system-generators/kf-mac"
    chroot "$root" bash -s -- "$release" "$profile" <<'EOS'
set -e
release=$1
profile=$2
# zram swap as on the box: zstd, half of the RAM, ahead of any swap on a disk
sed -i 's/^#\?ALGO=.*/ALGO=zstd/; s/^#\?PERCENT=.*/PERCENT=50/; s/^SIZE=.*/SIZE=512/; s/^#\?PRIORITY=.*/PRIORITY=100/' \
    /etc/default/zramswap
grep -q '^ALGO=zstd$' /etc/default/zramswap && grep -q '^PERCENT=50$' /etc/default/zramswap \
    && grep -q '^SIZE=512$' /etc/default/zramswap && grep -q '^PRIORITY=100$' /etc/default/zramswap \
    || { echo "/etc/default/zramswap does not have the four values:"; cat /etc/default/zramswap; exit 1; }
depmod -a "$release"
# depmod's files are there but empty: no module file, only the list of the built-in ones
[ -e /lib/modules/$release/modules.dep ] || { echo "depmod wrote no modules.dep" >&2; exit 1; }
# -S names the kernel's directory: the kernel running this container is another one
modprobe -S "$release" -q zram || { echo "modprobe zram does not find zram as built in" >&2; exit 1; }
systemctl enable zramswap.service kf-frontled.service kf-modules.service 2>&1 | grep -v '^$' || true
for unit in multi-user.target.wants/zramswap.service multi-user.target.wants/kf-frontled.service \
            sysinit.target.wants/kf-modules.service; do
    [ -e /etc/systemd/system/$unit ] || { echo "not enabled: $unit" >&2; exit 1; }
done
# What an earlier build left in the scratch tree and this image no longer has: the first-boot service
# that made root a password (2026-12-09 and earlier)
rm -f /etc/systemd/system/kf-firstboot.service /etc/systemd/system/sysinit.target.wants/kf-firstboot.service \
      /usr/local/sbin/kf-firstboot /etc/kf-firstboot
if [[ $profile == slim ]]; then
    # The stock firmware (BL31) has no power-off: a power key from any input device makes logind run
    # poweroff, and the box hangs at "reboot: Power down" until it is unplugged (2026-12-07).  A
    # headless box has no use for a power key: logind ignores it.  Restart with `reboot`.
    # (Not in the desktop image: the user declined it there on 2026-12-07.  Its remote controls'
    # power keys are KEY_EXIT, which logind does not act on; a USB keyboard's power key still
    # switches the box off, and it hangs until unplugged -- the release's README says so.)
    mkdir -p /etc/systemd/logind.conf.d
    cat >/etc/systemd/logind.conf.d/60-kf-powerkey.conf <<'CONF'
[Login]
HandlePowerKey=ignore
HandleSuspendKey=ignore
HandleHibernateKey=ignore
CONF
else
    rm -f /etc/systemd/logind.conf.d/60-kf-powerkey.conf      # what a scratch tree of another day may hold
fi
EOS
    # Security updates too, and not only the main suite
    cat >"$root/etc/apt/sources.list" <<APT
deb $mirror trixie main
deb $mirror trixie-updates main
deb $mirror-security trixie-security main
APT
fi

if [[ $profile == desktop ]]; then
    echo "== desktop: what was done by hand on the box on 2026-12-06/07"
    # The desktop offers every partition of the eMMC that carries a file system as a volume, and one
    # click mounts it: the stock partitions (deviceinfo and securestore among them) and kfboot get no
    # icon (tools/mainline/80-hg680-kf-stock-partitions.rules).
    install -D -m644 "$ML_TOOLS/80-hg680-kf-stock-partitions.rules" \
        "$root/etc/udev/rules.d/80-hg680-kf-stock-partitions.rules"
    # The remote controls: ir-keytable's package rule loads /etc/rc_maps.cfg into the receiver at
    # every boot, and that file has no entry for this receiver (rc-fiberhome-hg680kd) -- one line
    # of our own makes it load the key tables of all seven remote models of the stock firmware,
    # power keys as KEY_EXIT (the same three things as kf-irinstall.sh applies; that script is in the research folder since 2026-12-10).
    toml=$ML_TOOLS/board/rc-kf-all.toml
    [ -s "$toml" ] || { echo "no $toml (python3 tools/mainline/kf-irkeymap.py makes it)" >&2; exit 1; }
    keys=$(grep -c -E '^0x[0-9a-f]+ = "KEY_' "$toml")
    [ "$keys" -gt 200 ] || { echo "$toml has only $keys keys" >&2; exit 1; }
    if grep -q -E '= "KEY_(POWER|POWER2|SLEEP|SUSPEND|RESTART)"' "$toml"; then
        echo "$toml has a key logind acts on: it would switch the box off; regenerate it with kf-irkeymap.py" >&2
        exit 1
    fi
    install -d -m 755 "$root/etc/rc_keymaps"
    install -m 644 "$toml" "$root/etc/rc_keymaps/rc-kf-all.toml"
    # An earlier entry and its two comment lines go first, then the trailing blank lines, so that
    # building again gives the same file (as kf-irinstall.sh in the research folder does on a box).
    sed -i -e '\#/etc/rc_keymaps/rc-kf-all.toml$#d' \
           -e '/^# HG680-KF: every remote model of the stock firmware/,+1d' "$root/etc/rc_maps.cfg"
    sed -i -e :a -e '/^[[:space:]]*$/{$d;N;ba' -e '}' "$root/etc/rc_maps.cfg"
    printf '\n# HG680-KF: every remote model of the stock firmware (tools/mainline/kf-irkeymap.py); the power keys are KEY_EXIT,\n# because logind would switch the box off on them and the box cannot be switched off by software.\n*\trc-fiberhome-hg680kd\t/etc/rc_keymaps/rc-kf-all.toml\n' \
        >>"$root/etc/rc_maps.cfg"
    [ "$(grep -c -E '^\*[[:space:]]+rc-fiberhome-hg680kd[[:space:]]+/etc/rc_keymaps/rc-kf-all\.toml$' "$root/etc/rc_maps.cfg")" = 1 ] \
        || { echo "the entry for the receiver is not in $root/etc/rc_maps.cfg exactly once:" >&2; tail -5 "$root/etc/rc_maps.cfg" >&2; exit 1; }
    # The window manager's compositor off, on this GPU (KD's tuning; the same switch as on the box,
    # xfconf's /general/use_compositing): for root, and for every account made later (/etc/skel).
    for home in "$root/root" "$root/etc/skel"; do
        mkdir -p "$home/.config/xfce4/xfconf/xfce-perchannel-xml"
        cat >"$home/.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml" <<'XML'
<?xml version="1.0" encoding="UTF-8"?>

<channel name="xfwm4" version="1.0">
  <property name="general" type="empty">
    <property name="use_compositing" type="bool" value="false"/>
  </property>
</channel>
XML
        chmod 644 "$home/.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml"
    done
    # fcitx5 with Pinyin in its default group (the US keyboard first, Ctrl+Space switches).  It is
    # the account's own profile, and no other: fcitx5 reads none from /usr/share (2026-12-10, tried
    # in a container: with a file there alone it built a group with the US keyboard only), so root
    # has it, and /etc/skel gives it to every account made later.  Without it fcitx5 starts with a
    # US keyboard only, and the config tool is not in the image.
    # (tools/mainline/fcitx5-profile-pinyin is the file the running instance wrote on the box.)
    for home in "$root/root" "$root/etc/skel"; do
        mkdir -p "$home/.config/fcitx5"
        cat >"$home/.config/fcitx5/profile" <<'FCITX'
[Groups/0]
# Group Name
Name=Default
# Layout
Default Layout=us
# Default Input Method
DefaultIM=keyboard-us

[Groups/0/Items/0]
# Name
Name=keyboard-us
# Layout
Layout=

[Groups/0/Items/1]
# Name
Name=pinyin
# Layout
Layout=

[GroupOrder]
0=Default
FCITX
        chmod 644 "$home/.config/fcitx5/profile"
    done
    cmp -s "$root/root/.config/fcitx5/profile" "$root/etc/skel/.config/fcitx5/profile" \
        || { echo "root's fcitx5 profile and the one in /etc/skel differ" >&2; exit 1; }
    rm -f "$root/usr/share/fcitx5/profile"            # what a build of 2026-12-10 before this one put there
    # The links are made by hand, and read back: `systemctl enable` needs /proc and a booted system
    # to do all it does (2026-12-10: in the build container it left display-manager.service out).
    ln -sf /usr/lib/systemd/system/lightdm.service "$root/etc/systemd/system/display-manager.service"
    ln -sfn /usr/lib/systemd/system/graphical.target "$root/etc/systemd/system/default.target"
    # The screen's text console too, for a keyboard and no desktop (the serial console is ttyAMA0)
    ln -sf /usr/lib/systemd/system/getty@.service "$root/etc/systemd/system/getty.target.wants/getty@tty1.service"
    for link in display-manager.service:lightdm.service default.target:graphical.target \
                getty.target.wants/getty@tty1.service:getty@.service; do
        [ "$(readlink "$root/etc/systemd/system/${link%%:*}")" = "/usr/lib/systemd/system/${link##*:}" ] \
            || { echo "/etc/systemd/system/${link%%:*} does not point at ${link##*:}" >&2; exit 1; }
        [ -e "$root/usr/lib/systemd/system/${link##*:}" ] \
            || { echo "there is no /usr/lib/systemd/system/${link##*:} in the image" >&2; exit 1; }
    done
fi
# The last package is installed: the answer for a system that is being built goes
rm -f "$root/usr/sbin/policy-rc.d"

if [[ $profile != full ]]; then
    chroot "$root" dpkg-query -W -f='${Package}\t${Version}\n' | sort >"$out/packages.txt"
fi

echo "== squashfs"
rm -f "$out/rootfs.squashfs"
if [[ $profile == full ]]; then
    # Here -e comes second, so -noappend, -no-progress and -all-root have no effect (see below):
    # this image has always been made like that.  The rm -f above is what keeps it from
    # appending, and the ownership is the packages', as in every Debian.
    mksquashfs "$root" "$out/rootfs.squashfs" -comp zstd -e boot -noappend -no-progress -all-root
else
    # Reproducible: the same sources and the same packages give the same image, file times and
    # all (2026-01-01T00:00:00Z for every file and for the filesystem itself).  -e comes last:
    # mksquashfs 4.6.1 ignores every option that follows it.  No -all-root: the files keep the
    # owner and the group their packages gave them (/etc/shadow root:shadow, unix_chkpwd setgid
    # shadow -- what a login with a password of a user other than root is built on).
    image_epoch=1767225600
    mksquashfs "$root" "$out/rootfs.squashfs" -comp zstd -noappend -no-progress -all-time "$image_epoch" \
        -mkfs-time "$image_epoch" -e boot
fi
du -sh "$root" "$out/rootfs.squashfs"
ls -la "$out"
if [[ $profile != full ]]; then
    echo "packages: $(wc -l <"$out/packages.txt"), files: $(find "$root" -type f ! -path "$root/boot/*" | wc -l), kernel release of /lib/modules: $release"
fi

# The manifest the installer checks the squashfs and the installed system against (manifest.sh
# makes it and proves that the squashfs reads back as it).
bash "$ML_TOOLS/manifest.sh"
