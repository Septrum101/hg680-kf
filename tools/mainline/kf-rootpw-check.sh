#!/bin/bash
# Does the Debian root filesystem carry the root password of work/mainline/out/rootfs/ROOT_PASSWORD.txt?
#
# install.py boots the installer image into RAM and logs into its console with that password.
# The system it gets is rootfs.squashfs, which baked the password in when it was built
# (tools/mainline/rootfs.sh) -- so a password file changed since then is one the installer system
# refuses, and the box is left in the RAM system (2026-12-07: the password was changed on the
# box, the file replaced, and the kernel dry run ended at "Login incorrect").
# install.py check refuses a password file newer than the squashfs; this here is the real test,
# for after a rootfs.sh run.  Nothing is printed but the answer.  Read-only; runs in the build
# container (glibc's crypt knows yescrypt, macOS does not).
#
#   bash tools/mainline/kf-rootpw-check.sh        exit 0 when they match
set -euo pipefail
proj=$(cd "$(dirname "$0")/../.." && pwd)
image=${IMAGE:-kf-vdec-build:trixie}

docker run --rm -i -v "$proj:/w" -w /w "$image" bash -c '
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null 2>&1
apt-get install -y -qq --no-install-recommends squashfs-tools >/dev/null 2>&1
unsquashfs -cat "$1" etc/shadow >/tmp/kf-shadow 2>/dev/null
perl - /tmp/kf-shadow "$2"
rm -f /tmp/kf-shadow
' sh work/mainline/out/rootfs/rootfs.squashfs work/mainline/out/rootfs/ROOT_PASSWORD.txt <<'PERL'
# The root hash of a shadow file, and a password file: do they match?  Prints the answer only.
use strict;
use warnings;
my ($shadow, $pwfile) = @ARGV;
open(my $s, "<", $shadow) or die "no shadow file: $!";
my ($h) = map { /^root:([^:]*):/ ? $1 : () } <$s>;
die "no root hash in the shadow file" unless defined $h && length $h;
open(my $f, "<", $pwfile) or die "cannot open the password file: $!";
my $p = do { local $/; <$f> };
$p =~ s/\n+$//;
# The check on a hash this glibc makes itself, so that a "NO" below means what it says.
my $own = crypt("probe-password", $h);
printf "root hash %s…, the check verifies a hash it made itself: %s\n", substr($h, 0, 2),
    crypt("probe-password", $own) eq $own ? "yes" : "NO";
my $ok = crypt($p, $h) eq $h;
print "the root filesystem carries the password of ROOT_PASSWORD.txt: ", $ok ? "YES" : "NO", "\n";
exit($ok ? 0 : 1);
PERL
