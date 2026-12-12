# Helpers of the HG680-KF rescue system (BusyBox ash): its CGI scripts and the flash job source
# this file.  Written for the BusyBox of this image (tools/mainline/kf_rescue_build.sh): it has
# arithmetic in the shell, dd with bs=/conv=/status=, blockdev, od and `httpd -d`.  The devices
# come from the config file (etc/kf-rescue.conf): a rehearsal sets KF_RESCUE_CONF to a file that
# names other ones.

. "${KF_RESCUE_CONF:-/etc/kf-rescue.conf}"
W=${KF_RESCUE_RUN:-/run/kf-rescue}      # tmpfs: staged uploads, the running job's lock and log
STAGE=$W/stage
JOB=$W/job                              # this directory exists while a job runs
# A fresh install (usr/lib/kf-rescue/install): the five files of a release in RAM -- uploaded
# through the page (upload?target=install) or downloaded by the job -- and the port on 127.0.0.1
# where the job serves them to kf-install.sh
IFILES=$W/install
INSTALL_PORT=8080
INSTALL_NAMES="SHA256SUMS-install uImage-final rootfs.squashfs rootfs.sha256 kf-install.sh"
# Caps against a file too big to mean anything (2026-12-09: 256 MiB and 512 MiB, for a squashfs of
# about 150 MiB; the desktop image of 2026-12-10 is larger than that).  What the box really has
# is asked of its memory: upload takes no slice that would not fit (cgi-bin/upload), and the
# install job does with what is free once the five are there (install_need, usr/lib/kf-rescue/install).
# (The sizes cannot be asked of the server first: this BusyBox's wget has no long options, so no
# --spider for a request of the head only.  A download that does not fit ends by itself: /run is a
# tmpfs of half the memory, and the file that overflows it stops with "no space left".)
INSTALL_FILE_MAX=1073741824             # 1 GiB for one of them
INSTALL_TOTAL_MAX=1207959552            # 1 GiB + 128 MiB for the five, in RAM
INSTALL_RAM_HEADROOM=134217728          # an install besides the squashfs and its pages: the copy's
                                        # dirty pages, what the chroot uses, a margin
INSTALL_RAM_FLOOR=67108864              # what has to be free before anything is taken into RAM


mem_available() {   # what meminfo says is available, in MiB; nothing when it does not say (no /proc here).
                    # MEMINFO: a rehearsal names a file of its own.
    awk '/^MemAvailable/ { print int($2 / 1024) }' "${MEMINFO:-/proc/meminfo}" 2>/dev/null
}

install_need() {     # BYTES (the squashfs of a release) -> on stdout: how many MiB of RAM the install needs
                    # now that the five are in RAM; on stderr: how that was worked out.  While it is
                    # installed the squashfs is read through its loop device, and what is read of it
                    # is the page cache's (clean pages: the kernel drops them under pressure, but the
                    # install goes better the more of them stay), so: the squashfs once more, and
                    # INSTALL_RAM_HEADROOM for the rest (the copy's dirty pages, the chroot).
    echo "the squashfs in RAM: $(( $1 / 1048576 )) MiB, read once more through its loop device while it is installed; headroom: $((INSTALL_RAM_HEADROOM / 1048576)) MiB" >&2
    echo $(( ($1 + INSTALL_RAM_HEADROOM) / 1048576 ))
}

# ---- answers of the CGI scripts

cgi() {          # a CGI script calls this first: BusyBox httpd sends a script's stderr to the browser
    mkdir -p "$W" 2>/dev/null
    exec 2>>"$W/cgi.log"          # /run/kf-rescue/cgi.log on the box: what went wrong where
}

c_type() { printf 'Content-Type: %s\r\n\r\n' "$1"; }
c_text() { c_type 'text/plain; charset=utf-8'; }
c_json() { c_type 'application/json'; }

json_of() {       # stdin -> one JSON string on stdout ("" for no input; lines joined with \n)
    # Byte by byte: " and \ get their backslash, a tab is \t, the other control characters of a line
    # are \u00xx (\b and \f as such), \r is dropped (as before), bytes that are not part of a valid
    # UTF-8 sequence are dropped (the browser would otherwise see a broken answer).  Plain
    # characters are printed in runs (the output of a command may be 200 KB).
    # 2026-12-09: the first version did this with gsub(), with one level of backslashes too few in
    # the replacement strings (there `\\` is one backslash) -- so `"`, `\` and a tab were not
    # escaped at all, and the answer was not JSON as soon as one of them was in an output
    # (`fw_printenv` prints ## Error: "name" not defined).
    awk 'BEGIN { ORS = ""
                 for (i = 1; i < 32; i++) ctl = ctl sprintf("%c", i)
                 c08 = sprintf("%c", 8); c0c = sprintf("%c", 12); c7f = sprintf("%c", 127)
                 c80 = sprintf("%c", 128); c8f = sprintf("%c", 143); c90 = sprintf("%c", 144)
                 c9f = sprintf("%c", 159); ca0 = sprintf("%c", 160); cbf = sprintf("%c", 191)
                 cc2 = sprintf("%c", 194); cdf = sprintf("%c", 223); ce0 = sprintf("%c", 224)
                 ced = sprintf("%c", 237); cee = sprintf("%c", 238); cef = sprintf("%c", 239)
                 cf0 = sprintf("%c", 240); cf4 = sprintf("%c", 244) }
         NR == 1 { printf "\"" }
         NR > 1 { printf "\\n" }
         { n = length($0); run = 1                     # run: where the plain characters still to print begin
           for (i = 1; i <= n; i++) {
               c = substr($0, i, 1)
               if (c >= " " && c < c7f && c != "\"" && c != "\\") continue
               if (i > run) printf "%s", substr($0, run, i - run)
               run = i + 1
               if (c == "\\") { printf "\\\\"; continue }
               if (c == "\"") { printf "\\\""; continue }
               if (c == "\t") { printf "\\t"; continue }
               if (c == "\r") continue
               k = index(ctl, c)
               if (k) { if (c == c08) printf "\\b"
                        else if (c == c0c) printf "\\f"
                        else printf "\\u%04x", k
                        continue }
               if (c == c7f) { printf "%s", c; continue }
               need = 0; lo = c80; hi = cbf            # a UTF-8 sequence: need bytes after the lead,
               if (c >= cc2 && c <= cdf) need = 1      # the first between lo and hi, the others 80..BF
               else if (c == ce0) { need = 2; lo = ca0 }
               else if (c > ce0 && c < ced) need = 2
               else if (c == ced) { need = 2; hi = c9f }
               else if (c >= cee && c <= cef) need = 2
               else if (c == cf0) { need = 3; lo = c90 }
               else if (c > cf0 && c < cf4) need = 3
               else if (c == cf4) { need = 3; hi = c8f }
               if (need == 0) continue                 # 80..C1, F5..FF: not the start of a character
               ok = 1
               for (k = 1; k <= need; k++) {
                   d = substr($0, i + k, 1)
                   if (d < (k == 1 ? lo : c80) || d > (k == 1 ? hi : cbf)) { ok = 0; break }
               }
               if (!ok) continue                       # this byte is dropped; the next ones are looked at alone
               printf "%s", substr($0, i, need + 1)
               i += need; run = i + 1
           }
           if (n >= run) printf "%s", substr($0, run, n - run + 1) }
         END { if (NR == 0) printf "\""; printf "\"\n" }'
}

j_err() {         # a JSON answer that says no
    c_json; printf '{"ok":false,"error":%s}\n' "$(printf '%s' "$1" | json_of)"
    exit 0
}

j_ok() {          # a JSON answer: what the callers built in $1 after {"ok":true,
    c_json; printf '{"ok":true%s}\n' "${1:+,$1}"
    exit 0
}

# ---- the query string

qv() {            # the decoded value of query parameter $1 ("" when there is none)
    local rest pair
    rest=${QUERY_STRING:-}
    while [ -n "$rest" ]; do
        pair=${rest%%&*}
        if [ "$pair" = "$rest" ]; then rest=; else rest=${rest#*&}; fi
        case $pair in
            "$1="*) httpd -d "${pair#*=}"; return 0 ;;
        esac
    done
    return 1
}

# ---- checks

is_num() { [ -n "${1:-}" ] && ! printf '%s' "$1" | grep -q '[^0-9]'; }
is_sha() { printf '%s' "${1:-}" | grep -q -E '^[0-9a-f]{64}$'; }

# Numbers over 2^31 -- a partition's size in bytes, bytes of RAM -- are compared in the shell's own
# arithmetic, which is 64-bit here (FEATURE_SH_MATH_64).  This BusyBox's test compares 32-bit ones
# (FEATURE_TEST_64 is not set): the 7.4 GiB of the root partition read as a negative number there,
# and every size beside it came out wrong (found 2026-12-10: `[ 8388608 -le 7486837760 ]` was false,
# so the page refused the first slice for the root partition of a real box; every rehearsal until
# then had written to targets of 64 MiB).
le() { [ $(($1 <= $2)) = 1 ]; }        # A B: is A at most B
lt() { [ $(($1 < $2)) = 1 ]; }
ge() { [ $(($1 >= $2)) = 1 ]; }

# No od -A / od -t here: this BusyBox is built without DESKTOP, where those options live.  dd
# has no status=none either (and with it dd fails silently), so its summary goes where stderr goes.
# And there is no mkfifo: a named pipe is made with mknod NAME p.
bytes_hex() {     # OFFSET LENGTH FILE -> that many bytes of the file, as hex
    dd if="$3" bs=1 skip="$1" count="$2" 2>/dev/null | hexdump -v -e '/1 "%02x"'
}

be32() {          # the big-endian u32 at offset $1 of file $2, as a decimal
    set -- $(dd if="$2" bs=1 skip="$1" count=4 2>/dev/null | hexdump -v -e '/1 "%u "') "$2"
    echo $(( ($1 << 24) + ($2 << 16) + ($3 << 8) + $4 ))
}

dev_size() { blockdev --getsize64 "$1" 2>/dev/null || stat -c %s "$1"; }
disk_ro() { [ -b "$DISK" ] && cat "/sys/block/$(basename "$DISK")/ro" || echo 0; }

target_of() {     # kfboot | root -> the device; anything else is refused
    case $1 in
        kfboot) echo "$KFBOOT" ;;
        root)   echo "$ROOT" ;;
        *) return 1 ;;
    esac
}

part_table() {     # the partition table the kernel was given, as SIZE(name),SIZE(name)...: the conf's
                   # (PART_TABLE -- a rehearsal's host has a command line of its own) or the kernel's
                   # command line (blkdevparts; what follows it on the line is cut off)
    if [ -n "${PART_TABLE:-}" ]; then echo "$PART_TABLE"; return 0; fi
    sed -n 's/.*blkdevparts=[^:]*://p' /proc/cmdline 2>/dev/null | cut -d' ' -f1
}

part_dev() {       # NAME -> the device of that partition of the eMMC.  kfboot, root and recovery as the
                   # conf names them; any other by its place in the table (the first entry is p1): the
                   # kernel cuts the disk from that table, so a partition's name is known only from there.
                   # Only read paths use it (cgi-bin/dump, 2026-12-09: every partition can be saved).
    local list entry n name oldifs
    case $1 in
        kfboot) echo "$KFBOOT" ;;
        root) echo "$ROOT" ;;
        recovery) echo "$RECOVERY" ;;
        *)
            case $1 in ""|*[!a-zA-Z0-9_-]*) return 1 ;; esac
            list=$(part_table)
            [ -n "$list" ] || return 1
            n=0
            oldifs=$IFS
            IFS=,
            for entry in $list; do
                n=$((n + 1))
                name=${entry##*(}
                if [ "${name%)}" = "$1" ]; then
                    IFS=$oldifs
                    echo "${DISK}p$n"
                    return 0
                fi
            done
            IFS=$oldifs
            return 1 ;;
    esac
}

uimage_ok() {     # FILE: the header of a legacy uImage as U-Boot boots it from kfboot; sets why
    f=$1
    [ -b "$f" ] || ge "$(stat -c %s "$f")" 64 || { why="too small for a uImage"; return 1; }
    [ "$(bytes_hex 0 4 "$f")" = 27051956 ] || { why="no uImage magic (27051956) at the start"; return 1; }
    [ "$(bytes_hex 16 8 "$f")" = 01fe000001fe0000 ] \
        || { why="not packed for load = entry = 0x01FE0000, which is how U-Boot boots kfboot"; return 1; }
    [ "$(bytes_hex 28 4 "$f")" = 05160200 ] \
        || { why="not an uncompressed ARM64 Linux kernel uImage"; return 1; }
    usize=$(be32 12 "$f")
    le "$usize" $((KFBOOT_MAX - 64)) || { why="larger than the window U-Boot reads at boot"; return 1; }
    uname_img=$(dd if="$f" bs=1 skip=32 count=32 2>/dev/null | tr -d '\000')
}

ext4_ok() {       # FILE: an ext2/3/4 image (the superblock's magic at byte 1080); sets why
    f=$1
    [ -b "$f" ] || ge "$(stat -c %s "$f")" 1082 || { why="too small for a filesystem image"; return 1; }
    [ "$(bytes_hex 1080 2 "$f")" = 53ef ] \
        || { why="no ext4 magic (0xEF53 at byte 1080): not a filesystem image"; return 1; }
}

image_ok() {      # TARGET FILE: the checks of that target on what there is of FILE
    case $1 in
        kfboot) uimage_ok "$2" ;;
        root)   ext4_ok "$2" ;;
        *) why="unknown target $1"; return 1 ;;
    esac
}

readback() {      # DEVICE LENGTH [OFFSET] -> sha256 of LENGTH bytes from OFFSET, as the device holds them
    sync
    { echo 3 >/proc/sys/vm/drop_caches; } 2>/dev/null || true     # not what was just written through
    [ -b "$1" ] && blockdev --flushbufs "$1" 2>/dev/null || true
    if [ -z "${3:-}" ]; then
        head -c "$2" "$1"
    else
        dd if="$1" bs=4096 skip=$((${3:-0} / 4096)) 2>/dev/null | head -c "$2"      # head ends the read
    fi | sha256sum | cut -d' ' -f1
}

# The job is over once its exit code is written -- whether or not anything has reaped the shell that
# wrote it.  (2026-12-09: in a container whose PID 1 reaps nothing, that shell stayed a zombie,
# `kill -0` kept succeeding and every poll of cgi-bin/job said "running" for ever.)
job_running() { [ ! -f "$JOB/exit" ] && [ -f "$JOB/pid" ] && kill -0 "$(cat "$JOB/pid")" 2>/dev/null; }

# ---- the bootloader message in misc
#
# U-Boot reads the first 6 KiB of the misc partition at every boot and boots the recovery
# partition when its command field says "boot-recovery" (or "boot-setlable" at +0xC00).  When
# the key or an IR key makes it enter recovery it writes such a message itself
# ("boot-recovery" + "recovery\n--update_package=/backup/update.zip"; p_fastboot.bin 0xC54F44,
# 0xC553FC, disassembly of 2026-12-07).  Left there, the box would come back here at every
# boot: the stock Android recovery clears it when it is done, and so does this system.  The
# first 4 KiB: command, status, the recovery text and that second field.  Only written when
# there is something to clear.

bcb_clear() {
    [ -e "$MISC" ] || return 0
    mkdir -p "$W" 2>/dev/null
    dd if="$MISC" of="$W/bcb.bin" bs=4096 count=1 2>/dev/null || { echo "misc: cannot be read"; return 1; }
    if [ "$(tr -d '\000' <"$W/bcb.bin" | wc -c)" = 0 ]; then
        echo "misc: no bootloader message, nothing to clear"
        return 0
    fi
    echo "misc: U-Boot left a bootloader message ($(tr -d '\000' <"$W/bcb.bin" | head -c 48 | tr '\n' '/')): clearing the first 4 KiB"
    dd if=/dev/zero of="$MISC" bs=4096 count=1 conv=fsync 2>/dev/null || { echo "misc: clearing it failed"; return 1; }
    dd if="$MISC" of="$W/bcb2.bin" bs=4096 count=1 2>/dev/null
    if [ "$(tr -d '\000' <"$W/bcb2.bin" | wc -c)" = 0 ]; then echo "misc: cleared"; else echo "misc: still not empty"; return 1; fi
}

# ---- the Ethernet PHY and the MAC
#
# What bootcmd's fephy_init writes (etc/kf-rescue.conf), register by register.  A normal boot
# does it in U-Boot before anything else; the recovery path runs no network command before the
# kernel, so there the five are as a power-on leaves them (REG_CRG_FEPHY 0x11: the PHY's reset
# bit still set) and nothing has woken the PHY.
# init writes them before eth0 is ever opened -- and only then: with eth0 running, changing one
# of them stops a CPU for good (2026-12-07: `devmem 0xf8a223bc w 0x11` on a working eth0; RCU
# stalls on the console, the network gone, only a power cycle helps).
# That alone is not enough: the kernel's GMAC driver (hix5hd2_gmac.c, "hisi-gmac") looks for
# the PHY once, when it probes at boot -- before this init runs -- and the MDIO block answers 0
# for a PHY that is still in reset.  So the probe does not fail: it registers a device for the
# PHY with ID 0 (sysfs .../devices/f9840000.ethernet-mii:01/phy_id = 0x00000000), eth0 comes up
# on it, and the port passes nothing: the MAC takes noise for frames, hundreds to a thousand a
# second, and the driver -- which matches frames to buffers by queue position -- loses step and
# spins on `inconsistent rx_skb` (2026-12-08: 07:10, 18:37, 19:18, 19:43, 20:37).  The PHY is
# not at fault: read over MDIO with the driver off, it answered 0 for 0.25 s after the wake-up
# and right from 0.3 s (ID 2066.9908), its link was up 1.9 s after it.
# So when the PHY on the MDIO buses has ID 0 (or there is none), the driver is probed again
# (fephy_reprobe): the PHY's reset is pulsed first (fephy_pulse), then the driver is unbound and
# bound through sysfs, and this time the probe finds the PHY.  With the ID right at the probe
# the port passed traffic both ways every time (2026-12-08 19:46, 19:47, 20:48, 20:49).
# What this does not cure, because it is in the driver (hix5hd2_gmac.c): `ip link set eth0 down`
# and `up` again makes the port pass garbage until the driver is unbound and bound again
# (2026-12-06 on Debian, 2026-12-08 20:05 on this system).  Nothing here does that.  On the
# console of the rescue system: unbind and bind (fephy_reprobe does it), then `ip link set eth0
# up` and the address.
# In a test that came by TFTP the five are at bootcmd's values already: U-Boot's network code
# puts them there (bootcmd itself never ran -- the console stops U-Boot before it), so the
# wake-up is only a real one after they have been put back to the power-on values by hand
# (kf_rescue.py test does that before bootm).
# The entry shim (KD's six instructions) does none of this: the one boot that tried it there
# (2026-12-07 21:11) never started its kernel, cause not isolated.

FEPHY_WROTE=""      # the registers fephy_wake wrote, as it last ran

fephy_regs() {     # the five as "register=value" lines, in fephy_init's order
    printf '%s\n' "${FEPHY_INIT:-}" | tr ';' '\n' | sed -n 's/^ *mw\.l \([0-9a-f]*\) \([0-9a-f]*\) *$/\1=\2/p'
}

fephy_read() {     # REGISTER -> its value as a number; nothing when it cannot be read
    local v
    [ -r /dev/mem ] || return 1
    v=$(devmem "0x$1" w 2>/dev/null | tr -d '\r\n')
    [ -n "$v" ] && echo $(( $v ))
}

fephy_ok() {       # are all five what fephy_init leaves?
    local kv have
    for kv in $(fephy_regs); do
        have=$(fephy_read "${kv%%=*}") || return 1
        [ "$have" = $(( 0x${kv##*=} )) ] || return 1
    done
    return 0
}

fephy_wake() {     # write what is not as fephy_init leaves it; says what it did
    local kv reg changed=""
    FEPHY_WROTE=""
    [ -r /dev/mem ] || { echo "fephy: no /dev/mem to reach the registers with"; return 1; }
    for kv in $(fephy_regs); do
        reg=${kv%%=*}
        have=$(fephy_read "$reg") || { echo "fephy: 0x$reg cannot be read"; return 1; }
        [ "$have" = $(( 0x${kv##*=} )) ] && continue
        devmem "0x$reg" w "0x${kv##*=}" 2>/dev/null || { echo "fephy: 0x$reg was not written"; return 1; }
        changed="$changed 0x$reg"
        FEPHY_WROTE="$FEPHY_WROTE 0x$reg"
    done
    if [ -z "$changed" ]; then echo "fephy: the registers are as fephy_init leaves them"; return 0; fi
    if fephy_ok; then echo "fephy: written:$changed -- they read back as written"; return 0; fi
    echo "fephy: written:$changed, but they do not all read back as written"; return 1
}

mdio_devices() {   # what the MDIO buses hold, on one line (" <name>..."): the PHY is there or not
    local d
    for d in ${MDIO_SYS:-/sys/bus/mdio_bus}/devices/*; do
        [ -e "$d" ] && printf ' %s' "${d##*/}"
    done
}

mdio_phy_id() {    # the ID of the first PHY on the MDIO buses, as the driver read it at its probe
                   # ("0x00000000" for one that was in reset then); nothing when there is none
    local f
    for f in ${MDIO_SYS:-/sys/bus/mdio_bus}/devices/*/phy_id; do
        [ -e "$f" ] || continue
        cat "$f" 2>/dev/null
        return 0
    done
    return 1
}

mdio_phy_ok() {    # a PHY is on the MDIO buses and the driver knows its ID
    local id
    id=$(mdio_phy_id) || return 1
    [ -n "$id" ] && [ "$id" != 0x00000000 ]
}

fephy_values() {   # the five as they read now, "register=<decimal>" with a space between
    local kv out=""
    for kv in $(fephy_regs); do
        out="$out ${kv%%=*}=$(fephy_read "${kv%%=*}")"
    done
    echo "${out# }"
}

fephy_pulse() {     # the PHY's reset bit (bit 4 of REG_CRG_FEPHY) pulsed while its clock runs: 0 = done
    local v reg=f8a22388
    v=$(fephy_read "$reg") || { echo "fephy: 0x$reg cannot be read: the PHY's reset is not pulsed"; return 1; }
    [ $(( v & 1 )) = 1 ] || { echo "fephy: the PHY's clock is off (0x$reg=$(printf '0x%x' "$v")): the PHY's reset is not pulsed"; return 1; }
    devmem "0x$reg" w "$(( v | 0x10 ))" 2>/dev/null || { echo "fephy: 0x$reg was not written: the PHY's reset is not pulsed"; return 1; }
    devmem "0x$reg" w "$v" 2>/dev/null || { echo "fephy: 0x$reg was not released: the PHY is LEFT IN RESET"; return 1; }
    return 0
}

fephy_reprobe() {  # the GMAC driver probed again, the PHY reset first: pulse, unbind, bind; up to three times
                   # -- until the PHY is on the MDIO buses with its ID
    local root=${GMAC_SYS:-/sys/bus/platform} dev=f9840000.ethernet path drv name link try
    path=$root/devices/$dev
    [ -d "$path" ] || { echo "fephy: no $path: the driver cannot be probed again"; return 1; }
    # The driver's own directory on the bus, there as long as the driver is registered.  The
    # device's `driver` link is not: the kernel removes it with the unbind.  (The first version,
    # 2026-12-08 01:41, took that link and wrote bind through it after unbinding:
    # "can't create .../devices/f9840000.ethernet/driver/bind: nonexistent directory" -- so eth0
    # was gone from the rescue system on the box.  The offline test's tree was static, a link
    # that stayed; consolerun-test.py plays the kernel's part since.)
    name=hisi-gmac
    if [ -L "$path/driver" ]; then
        link=$(readlink "$path/driver")
        [ -n "$link" ] && [ -d "$root/drivers/${link##*/}" ] && name=${link##*/}
    fi
    drv=$root/drivers/$name
    [ -d "$drv" ] || { echo "fephy: no $drv: the driver cannot be probed again"; return 1; }
    sleep 1              # the PHY answers 0 over MDIO for 0.25 s after the wake-up, right from 0.3 s (2026-12-08)
    fephy_pulse || echo "fephy: the PHY is probed as it is"
    sleep 2              # its start-up after the reset: its link was up 1.9 s after it (2026-12-08)
    for try in 1 2 3; do
        [ "$try" -gt 1 ] && sleep "$try"
        if [ -e "$drv/$dev" ] && ! echo "$dev" >"$drv/unbind" 2>/dev/null; then
            echo "fephy: $dev did not unbind: the driver stays on the MAC; it is not probed again"
            return 1
        fi
        # echo's redirection inside a group with its own: a bind file that cannot be opened is
        # reported by ash to its error output, and that is the file this way round
        if ! ( echo "$dev" >"$drv/bind" ) 2>/tmp/fephy-bind.err; then
            echo "fephy: $dev did not bind again: $(tr '\n' ' ' </tmp/fephy-bind.err)"; return 1
        fi
        mdio_phy_ok && break
        echo "fephy: the PHY is not on the MDIO buses with its ID after the probe (try $try of 3)"
    done
    if ! mdio_phy_ok; then
        id=$(mdio_phy_id) || id=none
        echo "fephy: $dev probed again, but the PHY's ID reads $id"
        echo "fephy: the five read $(fephy_values) -- $(fephy_ok && echo as fephy_init leaves them || echo NOT as fephy_init leaves them)"
        return 1
    fi
    echo "fephy: $dev probed again; on the MDIO buses now:$(mdio_devices), ID $(mdio_phy_id)"
}

# ---- the box's own Ethernet address
#
# The board file puts no address into the device tree -- until 2026-12-10 it held one box's, so
# every box that booted that kernel ran with the same address -- and the stock U-Boot does not put
# one there either, so the kernel's GMAC driver gives eth0 a random address at every boot.  A
# box's own address, the one its stock Android and its U-Boot run with, is the first item of its
# deviceinfo partition, found by its name in the partition table (part_dev, as the page's backup
# list finds the partitions).  init puts it onto eth0 before the link is ever opened -- the only
# time an address can be set, the driver answers "busy" to a running interface.  Nothing is set
# when the partition cannot be read or holds no address: eth0 keeps the random one, and the box is
# on the network as it was before.

box_mac() {         # -> the box's own address, lower case, or nothing; why nothing goes to stderr
    local dev mac
    dev=$(part_dev deviceinfo) \
        || { echo "mac: the partition table names no deviceinfo partition: eth0 keeps the address the kernel gave it" >&2; return 0; }
    [ -r "$dev" ] || { echo "mac: $dev cannot be read: eth0 keeps the address the kernel gave it" >&2; return 0; }
    mac=$(dd if="$dev" bs=1 count=17 2>/dev/null | tr -d '\000')
    if [ -z "$mac" ]; then
        echo "mac: the deviceinfo partition holds no address: eth0 keeps the address the kernel gave it" >&2
        return 0
    fi
    if [ "${#mac}" != 17 ] || [ "$(bytes_hex 17 1 "$dev")" != 00 ] \
            || ! printf '%s' "$mac" | grep -q -E '^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$'; then
        echo "mac: the first item of the deviceinfo partition is not an address: eth0 keeps the address the kernel gave it" >&2
        return 0
    fi
    mac=$(printf '%s' "$mac" | tr 'A-F' 'a-f')
    case $mac in
        00:00:00:00:00:00|ff:ff:ff:ff:ff:ff)
            echo "mac: the deviceinfo partition holds no address: eth0 keeps the address the kernel gave it" >&2
            return 0 ;;
    esac
    if [ $((0x${mac%%:*} & 1)) != 0 ]; then
        echo "mac: $mac is a group address: eth0 keeps the address the kernel gave it" >&2
        return 0
    fi
    echo "$mac"
}
