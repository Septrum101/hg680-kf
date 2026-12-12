# Build environment for the HG680-KF mainline Linux test images: linux/arm64, native build
# (no cross compiler, no QEMU). Build and use it through tools/mainline/run.sh, or directly:
#   docker build --platform linux/arm64 -t hg680-mainline-build tools/mainline
ARG MIRROR=mirrors.tuna.tsinghua.edu.cn
FROM debian:trixie-slim
ARG MIRROR
RUN sed -i "s#http://deb.debian.org/debian#http://${MIRROR}/debian#g" /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential bc bison flex libssl-dev libelf-dev python3 cpio rsync xz-utils file \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
