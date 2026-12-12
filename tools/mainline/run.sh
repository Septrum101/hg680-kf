#!/usr/bin/env bash
# Host side of the HG680-KF mainline build: builds the linux/arm64 build image if it is
# missing and runs tools/mainline/build.sh in it. The scratch tree lives in the Docker
# volume hg680-mainline-build so later runs are incremental.
#
#   bash tools/mainline/run.sh            # build (JOBS=8 by default)
#   JOBS=10 bash tools/mainline/run.sh
#   bash tools/mainline/run.sh rootfs.sh  # any other script of tools/mainline, same container
#   VARIANT=debian bash tools/mainline/run.sh     # the Debian variant of build.sh (see there)
#   VARIANT=installer bash tools/mainline/run.sh  # the installer variant (no address is built in)
#   KF_PROFILE=slim bash tools/mainline/run.sh rootfs.sh    # the slim root filesystem (see there);
#   KF_PROFILE=desktop bash tools/mainline/run.sh rootfs.sh   # the same, without the excludes and with the desktop
# VARIANT, MIRROR, LINUX_VER, KF_EXTRA_CMDLINE, KF_DTS, KF_EXTRA_CONFIG and KF_PROFILE
# are passed through to the script.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
proj=$(cd "$here/../.." && pwd)
image=${IMAGE:-hg680-mainline-build}
volume=${VOLUME:-hg680-mainline-build}
script=${1:-build.sh}

if ! docker image inspect "$image" >/dev/null 2>&1; then
    docker build --platform linux/arm64 -t "$image" "$here"
fi
exec docker run --rm --platform linux/arm64 \
    -v "$proj:/w" -v "$volume:/build" \
    -e ML_REPO=/w/work/mainline/repo -e ML_DL=/w/work/mainline/dl \
    -e ML_FW=/w/work/mainline/vendor-fw -e ML_TOOLS=/w/tools/mainline \
    -e ML_OUT=/w/work/mainline/out -e ML_WORK=/build -e JOBS="${JOBS:-8}" \
    -e VARIANT="${VARIANT:-}" -e MIRROR="${MIRROR:-}" -e LINUX_VER="${LINUX_VER:-}" \
    -e KF_EXTRA_CMDLINE="${KF_EXTRA_CMDLINE:-}" -e KF_DTS="${KF_DTS:-}" \
    -e KF_EXTRA_CONFIG="${KF_EXTRA_CONFIG:-}" -e KF_PROFILE="${KF_PROFILE:-}" \
    "$image" bash "/w/tools/mainline/$script"
