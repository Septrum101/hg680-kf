#!/bin/sh
# On the box: stop the console's getty, read ttyAMA0 raw for N seconds into /run/kf-rx.bin and
# print what arrived; then start the getty again.  Used to test the Mac -> box direction
# (tools/mainline/kf-serial-test.py sends).
#   sh kf-rxtest.sh [SECONDS]      (the caller sends from the Mac meanwhile)
# cat, not dd: dd with count=1 stops at the first short read, which is one line when the lines
# come a second apart; printf, not echo: dash's echo turns \r and \n in the listing into bytes.
secs=${1:-20}
systemctl stop serial-getty@ttyAMA0.service
sleep 1
stty -F /dev/ttyAMA0 raw -echo 2>/dev/null
rm -f /run/kf-rx.bin
timeout "$secs" cat /dev/ttyAMA0 >/run/kf-rx.bin 2>/dev/null
systemctl start serial-getty@ttyAMA0.service
printf 'BOX raw receive in %s s: %s bytes [%s]\n' "$secs" "$(stat -c %s /run/kf-rx.bin 2>/dev/null)" \
	"$(od -An -c /run/kf-rx.bin 2>/dev/null | tr -s ' ' | tr '\n' ' ')"
sleep 1
printf 'getty: %s\n' "$(systemctl is-active serial-getty@ttyAMA0.service)"
