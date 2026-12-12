# 07 主线内核与 Debian 13

这一篇是主线内核和 Debian 的技术说明：构建、eMMC 布局、启动命令、安装链路、验证范围、硬件与驱动。给用户的教程在仓库首页 `README.md`，一步一步的细节在 [12](12-刷机步骤-从原厂盒子到-Debian13.md)。

## 1. 现状

**盒子拿走时的状态。** 盒子 2026-12-10 被作者拿走，之后做出来的东西都没有上过真机。它的 eMMC 上是 Debian 13（aarch64），自己从 eMMC 启动，不需要网络、U 盘或原厂系统的任何东西；2026-12-10 起是无桌面的精简版（前一版，squashfs `b16948e9…`），经救援网页的“全新安装”装上去的。内核 `ef2a6761…`，`recovery` 分区里的救援镜像 `f467fdfb…`。拿走前在装好的系统上核实过：`systemctl is-system-running` = running，0 个失败的单元；`max_segment_size` = 4096；eMMC 可写；从内核交接到登录提示 9.6 秒，重启一次之后的稳态启动 8.15 秒；eth0 `routable`，DHCP 拿到地址；kf-frontled、zramswap、kf-modules、networkd、resolved、timesyncd、ssh 都 active；LED 绿；`apt-get update` 正常；进出救援系统一个来回正常。

**现在发布的**（GitHub Releases 上，比盒子上的新）：内核 `bf1776a8…`、精简版 `67b34a7b…`、图形版 `2918dd48…`、救援镜像 `2b49c1b5…`、安装器镜像 `f462c4e8…`。都只在容器、演练和模拟器里验过（第 6 节）。

| 项目 | 值 |
|---|---|
| 内核 | 主线 Linux 7.3.6 + HG680KD-Mainline 的补丁、驱动和板级 DTS（KF 与 KD 同 SoC）+ 本项目的两处 eMMC 控制器修复（[08](08-eMMC-控制器两个硬件缺陷.md)）+ 第二个 USB 插座的驱动 + 前面板 LED + 桌面用的驱动（原生 HDMI 显示、HDMI 声音、三个视频编解码、红外、CEC、三个 GPU 修复）+ “任意分辨率”的 HDMI 驱动 + 网口驱动的修正（第 10 节）。发布的 final 是 `bf1776a8…`；盒子上是它的前一版 `ef2a6761…`，两者只差两处：少了三个用不到的网卡驱动（`dummy`、`sit`、`ip_vti`），板级文件里不带网口地址 |
| 启动方式 | 原厂 U-Boot 按新的 `bootcmd` 从 kfboot 分区（mmcblk0p18）读内核，根分区 mmcblk0p19 |
| 访问方式 | `ssh root@<盒子的地址>`（密钥登录，Debian 起来时可用）；串口控制台见 [03](03-串口控制台与-U-Boot.md) |
| 原厂 Android | 只剩 `work/emmc-backup`（[02](02-eMMC-备份.md)）；`install.py restore` 可以放回去 |

**回退用的内核**：盒子上 `/boot/uImage.previous` 是 `210e463c…`——**没有 ADMA 修复，绝不要用它启动一个会写盘的系统**。`kernel --write` 只在这个文件还不存在时才替换它，所以它一直留在那里。盒子上那一组内核（`ef2a6761…`）整套在 `work/mainline/out/kernel-ef2a6761/`，回到它的做法和换内核一样；更早的几组已经清掉，不能再直接回到它们。

## 2. 构建体系

| 位置 | 内容 |
|---|---|
| `tools/mainline/build.sh` | 在 linux/arm64 构建容器里跑：上游内核 + KD 仓库的补丁、驱动、板级 DTS + 内置 initramfs，打包成原厂 U-Boot 能用 `bootm` 在 `0x01FDFFC0` 启动的旧式 ARM64 uImage。两处 eMMC 修复、网口驱动的修正、KD 的补丁 0012–0022 和它们的驱动源文件（原生 HDMI、声音、三个编解码、红外、CEC、三个 Lima 修复）、对 KD 的 HDMI 发送端驱动的改动，都在这里打进去 |
| `tools/mainline/run.sh` | 宿主侧：构建镜像不存在就先构建，然后在容器里运行 `build.sh`（或 `tools/mainline/` 里的其他脚本）。中间产物在 Docker 卷 `hg680-mainline-build` 里，所以是增量构建 |
| `work/mainline/repo/` | KD 仓库的克隆（<https://github.com/HELPMEEADICE/HG680KD-Mainline>，提交 `9d3b1e3b`，未修改） |
| `work/mainline/dl/` | `linux-7.3.6.tar.xz`、`busybox-1.37.0.tar.bz2`、`u-boot-2022.07.tar.gz`（做环境变量工具用）、`sha256sums.asc` |
| `work/mainline/vendor-fw/` | 蓝牙固件 `rtl8761btv_vat_fw`/`_config`，取自盒子的 vendor 分区 |
| `work/mainline/out/` | 产物 |
| `work/mainline/stage/` | `install.py stage` 组装的、盒子要下载的东西（可随时重建） |

```sh
bash tools/mainline/run.sh                      # 构建（默认 VARIANT=ram，JOBS=8）
JOBS=10 VARIANT=debian bash tools/mainline/run.sh
bash tools/mainline/run.sh rootfs.sh            # 同一个容器里跑别的脚本（fwenv.sh、manifest.sh…）
```

### 六个变体

| `VARIANT=` | 目录后缀 | 用途 |
|---|---|---|
| `ram` | （无） | BusyBox 内存测试系统，控制台上有 shell；原厂 Android 分区表；eMMC 只读 |
| `debian` | `-debian` | Debian 13 网络启动测试：initramfs 把 `kf_root_http=` 指定的 squashfs 下载进内存并从中启动 systemd；原厂分区表；eMMC 只读 |
| `installer` | `-installer` | 同上的网络启动系统 + Debian 分区表 + 可写的 eMMC：运行 `kf-install.sh` |
| `final` | `-final` | 装到盘上的系统：没有 initramfs 的 shell（只内置蓝牙固件），`root=/dev/mmcblk0p19 rootwait rw`。**这就是写进 kfboot 分区的 uImage** |
| `probe` | `-probe` | final + 所有内核消息上控制台（`ignore_loglevel`）：网络启动它来看根文件系统为什么挂不上 |
| `rescue` | `-rescue` | BusyBox 内存系统 + 可写 eMMC + 原厂分区表：**回 Android 的路**（`kf-restore.sh`）。经 U-Boot 网络启动，不管 kfboot 和根分区上是什么都能起来 |

增量构建约 1 分钟。**构建是确定性的**：同一份源码得到同一个哈希。

### 发布集里的镜像

这一组 2026-12-10 整套重建，安装器镜像 2026-12-11 单独重编；**没有在盒子上启动过**。

| 变体 | uImage SHA-256 前缀 | 字节数 | DTB |
|---|---|---|---|
| ram | `c198997c` | 17,952,840 | `e638c556`（固件帧缓冲） |
| debian | `75148e97` | 24,234,056 | `3bf162d1`（原生显示） |
| installer | `f462c4e8` | 24,234,056 | `3bf162d1` |
| **final** | **`bf1776a8`** | 18,401,352 | `3bf162d1` |
| rescue | `18711cef` | 17,952,840 | `e638c556` |
| probe | `29346891` | 18,401,352 | `3bf162d1` |

和盒子上那一组（final `ef2a6761…`）相比只动了三处：

- **内核配置**：`board/kernel-kf-distro.config` 里 `CONFIG_DUMMY`、`CONFIG_IPV6_SIT`、`CONFIG_NET_IPVTI` 不设。这三个驱动一编进内核就各自带出一个默认设备（`dummy0`、`sit0`、`ip_vti0`），这里没有东西用它们。只有四个发行版变体编过它们，所以只有这四个变了，镜像各小 200,704 字节。
- **板级文件**：`board/…-dvfs.dts` 里 gmac 节点的 `local-mac-address` 去掉了（发行版变体用的 `…-distro.dts` 包含它，所以两份 DTB 都变了，各小 38 字节）。原因见下面“其他要点”。
- **网络启动的镜像不带电脑的地址**：`debian`、`installer` 两个变体内置命令行里的 `kf_root_http=` 是占位的 `000.000.000.000`（最长的 IPv4 地址），`ramboot.py` 每次运行在暂存的那一份里把它换成这台电脑的地址——逐字节等长，多出来的补空格，再重算镜像头的两个校验值。内核带着它的命令行两份，两处都换。内置命令行是强制的（`CONFIG_CMDLINE_FORCE`），U-Boot 传不进参数，所以只能这样做。只有 `installer` 重编过（旧的 `6ce8b5ce…` 留在 `work/mainline/out/kernel-6ce8b5ce/`）；`debian` 变体的镜像（不在 Releases 上）仍是带着作者网络的地址编出来的，工具只在这台电脑上接受它。

每个变体目录里有 `uImage`、`Image`、DTB/DTS、`kernel.config`、`kernel-build.log`、`SHA256SUMS`。救援镜像（`recovery` 分区里那套带网页的系统）用的是同一份板级文件：[05](05-升级-Recovery-与可刷系统.md)。

### 其他要点

- **eMMC 只有在内核命令行带 `sdhci_hi3798mv320.kf_emmc_rw=1` 时才可写。** 驱动是内置的，所以模块参数要写驱动的对象名；光写 `kf_emmc_rw` 是一个未知参数，会被交给 init，什么也不做（系统起来是 `ro`）。生效时 `/sys/module/sdhci_hi3798mv320/parameters/kf_emmc_rw` 读出 `Y`。
- **`final` 和 `probe` 的 initramfs 只有固件、没有 `/init`**：内核自己挂根，然后需要内置 cpio 里有 `dir /dev`、`nod /dev/console`、`dir /root`。Linux 7.3.6 的 `do_mount_root()` → `create_dev("/dev/root")` 需要 `/dev`（否则 "Failed to create /dev/root: -2"），`init_mount(name, "/root", …)` 需要 `/root`（否则 "VFS: Cannot open root device … error -2"）。配置了 `CONFIG_INITRAMFS_SOURCE` 会整个替换内核自带的 `usr/default_cpio_list`，而 `gen_init_cpio` 不会创建父目录。`install.py check` 会从 final uImage 里把 cpio 读出来检查。
- **发行版变体用的板级文件**：`board/` 里有 `<板级文件>-distro.dts` 时，debian / installer / final / probe 四个变体用它，ram 和 rescue 仍用 `<板级文件>.dts`。`…-dvfs-distro.dts` 用原生显示驱动替掉固件帧缓冲（`/chosen` 里的 framebuffer 节点删掉），加上声音、三个编解码和红外，命令行多 `cma=384M`。于是发布集里有**两份 DTB**：ram / rescue 的 `e638c556…`（带固件帧缓冲），四个发行版变体的 `3bf162d1…`。构建会检查两边不串：带原生显示驱动的内核配固件帧缓冲的板级文件、或反过来，都直接报错（两个扫描输出会抢同一层）。产物目录里的 `.dts` 是编译用的那一份，`-distro` 版本另存为 `…-distro.dts`。
- **网口地址不在板级文件里。** `…-dvfs.dts` 的 gmac 节点没有 `local-mac-address`，原厂 U-Boot 也不往设备树里放（它的镜像里没有这个字符串），所以内核的 GMAC 驱动每次启动自己编一个随机的地址。每台盒子自己的地址在它 `deviceinfo` 分区的第一格（原厂 Android 和它的 U-Boot 用的就是它）。两个分发的镜像里，`tools/mainline/kf-mac`（`rootfs.sh` 装成 `/usr/lib/systemd/system-generators/kf-mac`）在每次启动的 generator 阶段读这个分区，给 eth0 写一份 `.link` 文件（`/run/systemd/network/70-kf-mac.link`：地址是盒子自己的，不带别的策略）；udev 处理这个设备时应用它——冷插拔发生在接口第一次 up 之前，这是唯一能改地址的时机（GMAC 驱动的 `eth_mac_addr()` 在接口运行时回 `-EBUSY`）——然后 networkd 按 `20-wired.network` 把 eth0 拉起来。分区读不到或里面不是地址时不写文件：eth0 的地址就不是盒子自己的了——内核编的那个随即被镜像自带的 udevd 换成一个在本机上生成的稳定地址（Debian 的 `99-default.link` 要求 `MACAddressPolicy=persistent`），每台装出来的系统各不相同。救援系统在它自己的 init 里做同一件事（[05](05-升级-Recovery-与可刷系统.md) 第 3 节）。验证只在容器里（以 dummy 接口顶替 eth0、以一个做出来的 `deviceinfo` 文件顶替分区）。**没有在真盒子上验过**：尤其是驱动在链路 down 时接受这个地址这一条，是读 `eth_mac_addr()` 的代码得出的，不是实测；而且用内存启动验不了它（见下一条）。
- **实验用的三个环境变量**（不设时行为不变）：`KF_DTS` 换成 `tools/mainline/board/` 里另一个板级文件的名字（不带 `.dts`），产物进它自己的 `out-…` 和发布目录，发布集的六个目录不受影响；`KF_EXTRA_CONFIG` 是再加的一段内核配置（容器里的路径）；`KF_DISTRO_DTS` 指定发行版变体用的板级文件（默认找 `<KF_DTS>-distro`，没有就用 `<KF_DTS>`）。

  ```sh
  KF_DTS=<板级文件名> KF_EXTRA_CONFIG=/w/tools/mainline/board/<配置片段> VARIANT=final bash tools/mainline/run.sh
  ```

  换了板级文件，`build.sh` 要求的配置项（`required` 清单，含 `USB_XHCI_HI3798MV320 USB_DWC3 USB_DWC3_HOST`）也必须有，缺了构建会失败。
- **没有 `kf-mac` 的系统，在这颗不带地址的内核下网口是随机地址**：完整版镜像里没有装它；从内存启动的 debian / installer 测试系统的 initramfs（`board/init-debian`）在 systemd 之前就用 udhcpc 把 eth0 配好了，分发的镜像里的 `.link` 文件也来不及应用（所以 `ramboot.py` 验不了 `kf-mac`，要等装到 eMMC 上之后）。DHCP 照样拿得到地址，但不一定是平时的那个。要让这条开发路也用盒子自己的地址，得让 `init-debian` 在 udhcpc 之前也读 `deviceinfo`，没有做。
- `console=tty0` 和 `loglevel=4` 是编进内核命令行的（`CONFIG_CMDLINE_FORCE`）。

## 3. Debian 的 eMMC 布局

分区表同样在内核命令行的 `blkdevparts=` 里（磁盘上没有分区表）：

| 分区 | 内容 |
|---|---|
| mmcblk0p1–p17 | 原厂的前 17 个分区，原样不动（共 212 MiB，到 LBA `0x6A000` = 434,176）。其中 dfx（p13，LBA 40,960，72 MiB 起）全零、Android 不用——安装时当暂存分区 |
| **mmcblk0p18 = kfboot** | `64M(kfboot)`，131,072 个扇区，uImage 原样从第一个扇区开始放 |
| **mmcblk0p19 = root** | `-(root)`，7,465,861,120 字节 = 14,581,760 个扇区，ext4 |

整盘 15,147,008 个扇区。p19 覆盖了原来 cache / vendor / backup / private / cmcc / userdata 的区域。

## 4. 启动命令

这个 U-Boot 没有 `run`（[03](03-串口控制台与-U-Boot.md) 第 4 节），所以 `bootcmd` 就是命令行本身，逐字如下：

```
mw.l f8a220cc 0;mw.l f8a220d0 100010;mw.l f8a22388 1;mw.l f8a223bc 10;mw.l f984300c 1f;mw.l 0x1fdffc0 0 1;mmc read 0 0x8020000 0x10000 0x1000;mmc read 0 0x1fdffc0 0x6a000 0x10000;bootm 0x1fdffc0
```

- 开头五个 `mw.l` 把 FEPHY 唤醒到 U-Boot 自己的 `ping` 之后留下的状态（在盒子上量过，与原厂启动后的值相同）；冷启动后网络照样可用（ping 3/3）。
- `mmc read 0 0x8020000 0x10000 0x1000`：ATF 读到 `0x8020000`。
- `mmc read 0 0x1fdffc0 0x6a000 0x10000`：从 kfboot 分区读 `0x10000` 个扇区 = **32 MiB**（原厂的内核窗口），不是整个 64 MiB 分区。
- 环境里另外保留 `fephy_init`、`kfboot_cmd`、`stock_bootcmd` 三个变量作为它的组成部分。
- 镜像最大 32 MiB − 64 字节（`install.py check` 和盒子上的 `kf-kernel-update` 都会检查）。

## 5. 安装、恢复、换内核

全部入口是 `tools/mainline/install.py`（`--log FILE` 是 install.py 自己的选项，**写在子命令之前**）：

```sh
python3 tools/mainline/install.py stage           # 组装盒子要下载的东西，带校验和
python3 tools/mainline/install.py check           # 检查镜像、squashfs 和脚本
python3 tools/mainline/install.py rehearse        # 在容器里对着一块假 eMMC 跑两个脚本（要演练脚本，不随仓库发布）
python3 tools/mainline/install.py --box-ip <地址> run             # 网络启动 installer 镜像，只看不写
python3 tools/mainline/install.py --box-ip <地址> run --write     # ……并安装：Android 让位给 Debian
python3 tools/mainline/install.py web --rescue-ip <地址> [--write]     # 盒子在救援系统里时，经它的网页全新安装（不要串口）
python3 tools/mainline/install.py --box-ip <地址> restore [--yes]     # 网络启动 rescue 镜像，放回 Android
python3 tools/mainline/install.py --box-ip <地址> dress           # 在盒子上试 eMMC 启动路径，不碰 Android
python3 tools/mainline/install.py --box-ip <地址> kernel          # 网络启动 installer 镜像，报告 eMMC 上是哪个内核
python3 tools/mainline/install.py --box-ip <地址> kernel --write  # ……并把新内核写进去（仅限已安装的盒子）
```

全局选项：`--at-prompt`（盒子已在 `fastboot#`）、`--debian-console`（盒子运行 eMMC 上的 Debian：在串口控制台登录 root 并重启它，breaker 截住 U-Boot，不需要 adb）、`--power-cycle 秒`（既没有 Android/adb 也没有 Debian 可用来重启时：持续发 Ctrl+C 直到出现 U-Boot 提示符，这期间给盒子断电重启）。地址没有默认值：`--box-ip` 每次都要；靠重启原厂 Android 进 U-Boot 时还要 `--adb <地址>:5555`，没有 `--adb` 时结尾不等 Android 回来。

**`check()` 把脚本约束在盒子真正需要的东西上**：原厂 `bootcmd` 的字面值 == 两份备份环境里的值，`kfboot_cmd`/`fephy_init`/`new_bootcmd` 的字面值，读 eMMC 的命令必须带设备号，每个镜像里 init 的种类和参数的名字。

### `run`（安装）

控制台检查 → 网络启动 installer → 只读检查（`installer_state`：命令行、`ro`=0、参数为 `Y`、扇区数、`fw_printenv bootcmd` 仍是原厂、HTTP 可用）→ 带 `--write` 时运行 `kf-install.sh`。在 "will not boot any more" 之后停下会让 installer 继续运行。成功 = 重启、串口上出现 eMMC 系统的登录提示、`ro`=0 且根是 `rw`、跑 diag，最后让盒子继续运行。

`kf-install.sh` 在 installer 系统里以 root 运行，每一步检查过才开始下一步（预演：`KF_REHEARSAL=1 KF_DISK=/dev/loopN KF_BASE=…`；在救援系统的网页里：`KF_RESCUE=1`，见下面 `web`）：

1. 检查自己运行在 installer 镜像里、命令行是 Debian 分区表、eMMC 可写、文件就是发布的那些。
2. **1b** 下载 `rootfs.sha256`（根文件系统每个文件的清单，`tools/mainline/manifest.sh` 生成）；**1c** 按它给整个 squashfs 求哈希。squashfs 读回来不对时什么都不写。
3. **2** 在 dfx 分区上做写测试（写 8 MiB、从 eMMC 读回、放回原内容）：动 Android 之前先确认 eMMC 的写路径是好的。
4. **3** 把 uImage-final 写到 kfboot（p18）并回读。**这是原厂 Android 的不归点**：kfboot 覆盖了它 system 分区的前 64 MiB。
5. **4** 在 p19 上 `mkfs.ext4`，`cp -a` 复制 squashfs 的内容。
6. **4b** 卸载，以只读重新挂载，把**从 eMMC 读出来的**每个文件与清单比对，不一致的再复制一遍（最多三轮）。没有这一步的话，复制错的一个文件不会被察觉。
7. **5** 为真实磁盘做调整：fstab、machine-id、ssh 主机密钥、`fw_env.config`、`kf-kernel-update`。
8. **6** 卸载状态下 `e2fsck -fn` + `/boot/uImage` 回读。
9. **7** `fw_setenv stock_bootcmd fephy_init kfboot_cmd bootcmd` 并回读。

所有回读都在 `blockdev --flushbufs` 之后、或文件系统卸载之后进行。

### `web`（经救援系统的网页安装，不要串口）

盒子在救援系统里的时候（按住板上的键上电，或 `kf_rescue.py enter`），`python3 tools/mainline/install.py web --rescue-ip <地址> --write` 不用串口就把 Debian 全新装上：电脑在 8000 端口提供 `stage/http` 里的发布文件 → 让页面的安装任务启动 → 跟着看任务的日志 → 经页面读回 eMMC 上的 kfboot、`bootcmd` / `fephy_init` / `kfboot_cmd` / `stock_bootcmd` 和 misc → 页面的重启 → 等 sshd 的新主机密钥（新系统是新密钥，`ssh-keygen -R`）→ 能登录就进去看一遍。不带 `--write` 只做检查，什么也不启动。`--test-disk /dev/loopN` 是演练用：页面配置里的盘是回环盘，装完不重启。安装任务把五个文件下载进内存、逐个核对、只读挂载 squashfs 并盖一层内存里的可写层、在 chroot 里运行同一份 `kf-install.sh`；详情在 [05](05-升级-Recovery-与可刷系统.md) 第 5 节。

### 精简刷机包（`--profile slim`）

**用途**：分发用的无头系统。安装链路不变——同一个内核（发布集的 final）、同一份 `kf-install.sh`、同一个救援页面安装任务，换的只是根文件系统：`KF_PROFILE=slim bash tools/mainline/run.sh rootfs.sh` 生成 `work/mainline/out/rootfs-slim/`。图形版是同一条链路上的第三个 profile（下一小节）。

| | 完整版（`out/rootfs`） | 精简版（`out/rootfs-slim`） | 图形版（`out/rootfs-desktop`） |
|---|---|---|---|
| squashfs | 149,106,688 字节 | **54,276,096 字节（`67b34a7b…`）** | **597,630,976 字节（`2918dd48…`）** |
| 包 / 文件 | 217 / 9348 | 150 / 4876 | 800 / 33,255 |
| 装到盘上 | 约 0.5 GB | 约 0.23 GB | 约 1.8 GB |
| 图形 | Mesa 一组（45 个包，202 MiB） | 无 | Xfce 4、Xorg、Mesa（Mali-450 画） |
| 蓝牙 | 有 | 无 | 无 |
| 文档 / man / 翻译 | 有 | 无（每个包的 copyright 留着） | 文档和 man 有；软件自己的翻译只有英文和中文 |
| 板子配套 | 无 | 前面板 LED、zram 交换、电源键被忽略、`kf-mac` | 同精简版，加遥控器键表 |
| root 密码 | `ROOT_PASSWORD.txt` 里的那个 | 镜像自带的默认密码，第一次登录必须改 | 同精简版 |
| 怎么装 | `install.py run --write`（串口） | 救援页面 | 救援页面（要 2026-12-10 或之后构建的救援系统） |
| 构建 | — | 可复现 | 可复现 |

**精简版装了什么**：minbase（78 个包）之上 `systemd systemd-sysv systemd-resolved systemd-timesyncd udev openssh-server iproute2 iputils-ping procps vim-tiny e2fsprogs ca-certificates tzdata kmod busybox wget python3-minimal zram-tools`。`kf-install.sh` 在它的 chroot 里运行时要用的都在：systemd（`/usr/lib/systemd/system`）、wget、e2fsprogs、openssh-client 的 `ssh-keygen`、自己编的 `fw_printenv` / `fw_setenv`。去掉的是 Mesa、locales（20 MiB，C.UTF-8 是 glibc 自带的）、parted、u-boot-tools（里面没有 `fw_printenv`）、curl、rsync、htop、less，以及 dpkg 装包时排除的文档、man、info 和非英文翻译（`/etc/dpkg/dpkg.cfg.d/01-kf-slim`；copyright 留着，分发时要带上版权说明）。

**精简版带的板子配套**（`rootfs.sh` 打进镜像，`kf-install.sh` 不用改）：

- 前面板 LED：`kf-frontled.py` 和它的服务（python3-minimal，squashfs 多 5.3 MB）。
- zram 交换：zram-tools（zstd、内存的 50%、优先级 100）加 `zramswap-builtin.conf`。zram-tools 用 `modprobe zram` 起步，要内核版本号下有内建模块清单；镜像里放了一份（`/lib/modules/<final 的版本>/`），另有 `kf-modules.service` 在运行中的内核版本号不同时（内存启动的 debian 变体、以后换上的新内核）用镜像里另存的那份现做。
- root 的默认密码：`rootfs.sh` 把它的 yescrypt 哈希写进 `/etc/shadow`。盐不用随机的：`crypt_gensalt_rn` 收下一串固定的字节，所以同样的源得到同一个镜像。设置串不能自己拼（`crypt()` 对拼出来的参数一律回 `*0`），要让 `crypt_gensalt_rn` 生成。然后用 `chage -d 0` 把密码标记为过期。
- logind 忽略电源键（`/etc/systemd/logind.conf.d/60-kf-powerkey.conf`）：这块板子的固件不支持软件关机，按电源键只会挂住。
- apt 源加了 `trixie-updates` 和 `trixie-security`。
- `kf-mac`：每次启动读 `deviceinfo` 分区给 eth0 设地址（第 2 节“其他要点”）。

**怎么装**：只走救援页面。`install.py run` / `kernel` 的 installer 系统是完整版，用 `ROOT_PASSWORD.txt` 登录，所以它们不接受 `--profile slim`。页面的“全新安装 Debian 13”里上传五个文件或填 HTTP 地址；或者 `python3 tools/mainline/install.py web --profile slim --write`。打包：`python3 tools/mainline/install.py --profile slim pack <目录>` → 五个安装文件的真复制 + `README.md`（按 `kf-release-slim.md` 填好事实）+ `PACKAGES.txt` + `SHA256SUMS`，八个文件。`SHA256SUMS-install` 里有一行 `kf-kernel.sh`（完整版的 stage 里才有、`install.py kernel` 用的脚本），精简包里没有这个文件，所以包里的人工核对用 `SHA256SUMS`。

给运行精简系统的盒子换内核照旧用不带 profile 的 `install.py kernel --write`（它启动的始终是完整版的 installer 系统）；但完整版的 `check` 在 squashfs 用现在的 `ROOT_PASSWORD.txt` 重建之前会拒绝（见下面 `kernel` 的“密码”）。

**首次登录**：镜像带一个默认的 root 密码，每个盒子都一样，写在包里的 `README.md` 里；它是仓库里的一个固定常量（`tools/mainline/kf-default-password.txt`）。镜像把它标记为“下次登录必须改”：

- 串口（或 HDMI 控制台）：`login` 先要密码，然后打印 “You are required to change your password immediately (administrator enforced).”，依次要当前密码、两遍新密码，然后直接进 shell。
- ssh：输一次密码，然后要两遍新密码（不再要当前密码），进 shell。
- 改过一次之后不再提醒。在救援页面上预先设的密码不过期（`chpasswd` 把修改日期写成当天）。
- root 选新密码不受“太简单”的限制（`pam_unix` 的 `obscure` 检查不管 root）。

**验证范围**：现在的精简镜像没有在真盒子上启动过（第 6 节）。在盒子上完整地装过一次的是它的前一版 `b16948e9…`（经救援网页全新安装、从 eMMC 启动、重启、进出救援系统，都正常）；它和现在这一版逐文件比，去掉 3 个首次启动服务的文件、新增 2 个（`/etc/kf-release`、`kf-mac`）、改动 9 个，其余 4865 个文件哈希相同。

### 图形版刷机包（`--profile desktop`）

**用途**：分发用的带桌面的系统：Xfce 桌面、网口地址按盒子自己取、带上遥控器键表。安装链路不变；`KF_PROFILE=desktop bash tools/mainline/run.sh rootfs.sh` 生成 `work/mainline/out/rootfs-desktop/`。它是精简版的基础上装的桌面，**不带**视频硬解的用户态（第 10 节）和蓝牙。

**装了什么**：精简版的那一套，再加——带推荐包的 `xfce4 xfce4-terminal lightdm lightdm-gtk-greeter xserver-xorg-core xserver-xorg-input-libinput fonts-wqy-microhei fonts-noto-color-emoji alsa-utils pulseaudio zram-tools glmark2`，不带推荐包的 `fcitx5 fcitx5-chinese-addons im-config fcitx5-frontend-gtk3 firefox-esr ir-keytable libdrm-tests v4l-utils locales`（`libdrm-tests`、`v4l-utils`、`glmark2` 是测试工具）。软件的翻译用 dpkg 的 `path-exclude` 只留 `en*` 和 `zh*`（全带是解压后 165 MiB，其余语言占 squashfs 48 MiB）；`zh_CN.UTF-8` 和 `en_US.UTF-8` 两个 locale 做了出来，系统自己运行在 `C.UTF-8`（`update-locale LANG=zh_CN.UTF-8` 再登录就是中文桌面）。

**`rootfs.sh` 打进镜像的配置**：

- 显示管理器和启动目标：`display-manager.service → lightdm.service`、`default.target → graphical.target`、`getty@tty1`。链接是自己建的并回读核对——构建容器里 `systemctl enable` 做不全（它漏过 `display-manager.service`，镜像启动到的是文字登录），而且要 `/proc`。
- 原厂分区不在文件管理器里出现（`80-hg680-kf-stock-partitions.rules`）。
- 遥控器键表：`/etc/rc_keymaps/rc-kf-all.toml`（原厂七种遥控器合一，281 键）加 `rc_maps.cfg` 末尾一条（`* rc-fiberhome-hg680kd /etc/rc_keymaps/rc-kf-all.toml`），`ir-keytable` 包自带的 udev 规则在接收器出现时执行 `ir-keytable -a /etc/rc_maps.cfg -s rc0`。构建时核对键表里有 200 个以上的键、没有 logind 会理会的键（电源键一律 `KEY_EXIT`）。
- xfwm4 的合成器关掉（属性 `/general/use_compositing`；root 和 `/etc/skel`，KD 的调法）。
- fcitx5 的 profile（root 和 `/etc/skel`）：默认组 = 美式键盘 + 拼音，`Ctrl+空格` 切换。它只认账户自己目录里的 profile：`/usr/share` 下放一份没用（容器里试过，只放那里时它自己建的组里只有英文键盘）；镜像里也没有配置工具。
- 表情字体 `fonts-noto-color-emoji`：fcitx5 的拼音候选里前几个就有一个表情，没有它画不出来。
- **不带** `HandlePowerKey=ignore`：遥控器的电源键是 `KEY_EXIT`，不受影响；USB 键盘的电源键会让 logind 关机，盒子卡在最后一行直到断电（包里的 `README.md` 写了）。

**登录界面上的第一次登录**（和 ssh、串口都不同；LightDM 1.32.0 + lightdm-gtk-greeter 2.0.9）：输入 `root` 和默认密码、回车，屏幕出现一行 `Changing password for root.`，密码框被清空——这时它要的是**当前密码**（界面上没有写明），输入默认密码回车；然后按提示输入两遍新密码（`New password:`、`Retype new password:`），进桌面。任何一步输错或两次新密码不一致，都只是 `Your password is incorrect. Please try again.`、回到密码框，密码没有变，重新输入默认密码来过。原因是 LightDM 认证成功之后让 PAM 改过期的密码（`pam_acct_mgmt` 回 `PAM_NEW_AUTHTOK_REQD`），而 `pam_unix` 的这一步在 LightDM 里要再问一遍当前密码（sshd 会把验过的密码转交给它，所以 ssh 不问）。文字控制台是 `Ctrl+Alt+F1`（那里是串口那种四问），回登录界面是 `Ctrl+Alt+F7`。

**验证范围**：图形版没有在真盒子上运行过（第 6 节）。同样的桌面软件在一台盒子上手工装过、用过（开机到登录界面、root 登录进桌面正常），但那些配置是装好之后手工做的。虚拟屏（1280×720）上看到的两处小毛病，没有在真显示器上看过：面板上的时钟折成了两行，面板右侧有一排空白的灰色窗口按钮。在盒子上没有验过的：真实显示器、键鼠和显卡驱动上的画面与操作，声音，Firefox 在这颗 CPU 上的速度；遥控器键表开机自动加载；登录界面和文字控制台之间的切换；关掉合成器后眼睛看的差别。图形版的安装任务合计要约 1.26 GiB 内存，盒子的 2 GiB 够不够没有在盒子上试过。

**怎么装**：和精简版一样，只走救援页面（`install.py --profile desktop web --write`，或在页面上传五个文件 / 填 HTTP 地址）。打包：`python3 tools/mainline/install.py --profile desktop pack <目录>`（说明的模板是 `kf-release-desktop.md`）。

### `kernel`（给已安装的盒子换内核）

`kf-kernel.sh` 在网络启动的 installer 系统里运行：先说 eMMC 上现在是什么内核（`/boot/uImage` 和 kfboot 的哈希）；带 `--write` 时把 uImage-final 写到 kfboot，回读，然后替换 `/boot/uImage`（旧的留作 `/boot/uImage.previous`——**只在这个文件还不存在时**），卸载后再回读；**不碰 bootloader 环境**；最后让盒子从 eMMC 启动 Debian，打印 `/boot/uImage` 的哈希和 `queue/max_segment_size`（4096 = 内核带 ADMA 修复；其他值会打印警告，`run --write` 之后和 `diag-debian.txt` 里也一样）。kfboot 回读失败时让 installer 继续运行，不重启。

为什么换内核也要走网络启动的 installer：这是一条已知正确的写路径；在带缺陷内核的系统里用 `kf-kernel-update` 写，写本身就是错的。

**密码**：installer 系统是 squashfs 里的 Debian，root 密码是打包那天（`rootfs.sh`）从 `ROOT_PASSWORD.txt` 烤进去的；`install.py` 用这个文件在串口上登录它。

- 密码文件比 squashfs 新时，`install.py check`（每个子命令一开始都跑它）拒绝往下走。否则登录会被拒，脚本没跑，**盒子被留在内存里的 installer 系统上**——内核没有串口 SysRq，系统里只开着 sshd，从电脑这边没法让它重启，只能断电再上电（eMMC 没有被写）。
- 真要核对用 `bash tools/mainline/kf-rootpw-check.sh`（容器里的 glibc 才会 yescrypt；只回答是或否）。
- 改过密码之后重新 `bash tools/mainline/run.sh rootfs.sh`，再 `install.py stage`。
- 登不上的时候 `install.py kernel` 会明说盒子被留在了哪里，并以非零退出。
- `kf_rescue.py` 和 `ramboot.py --login` 没有这道闸：它们要文件里的密码和盒子上一致。盒子上的密码改过而文件没改（或反过来），会在登录 Debian 时被拒——发生在写入之前。

### `restore`（放回 Android）

网络启动 rescue 镜像（不读 kfboot 和根分区，所以不管它们坏了没有都能起来），运行 `kf-restore.sh`：以 HTTP 只读方式提供 `work/emmc-backup` 和一份 `SHA256SUMS-restore`。安装时替换过的是 U-Boot 环境、system、cache、vendor、backup、private、cmcc、userdata，所以只恢复这些，其他分区不动。每个镜像从 HTTP 直接流到分区（那么大的东西放不进内存），然后丢掉页缓存回读、与校验和比对，才开始下一个。环境最后写：在它写好之前 U-Boot 仍然启动 Debian，绝不会启动一个恢复了一半的 Android。恢复出来的是备份那天的 Android，**不含 adb 补丁**。预演：`KF_REHEARSAL=1 KF_DISK=/dev/loopN`，`KF_ONLY="cache private"` 限定分区；拒绝真实的 mmcblk 设备。脚本是为 rescue 镜像的 BusyBox 写的（那个 shell 没有 `$(( ))`）。**没有在盒子上做过。**

### `dress`（预演，不碰 Android 的任何东西，只用 dfx 和内存）

0. 在 dfx 上建 ext4、写文件、卸载、`e2fsck -fn`、从 eMMC 读回。
1. 把 rescue 镜像写进 dfx，读回。
2. 用 `fw_setenv --config /run/kf-env.config`（一个**文件**，内容 `/run/kf-env.bin 0x000000 0x10000`）备份一份环境到 dfx 的 19 MiB 处；再通过默认配置把盒子自己的环境读一遍。
3. `reboot_to_uboot()`：U-Boot 自己的 `crc32 0x2000004 0xfffc` == 备份的第一个字（它没有 `env import`）；用 `setenv` 在 RAM 里设置变量，然后把 bootcmd **当作 U-Boot 将要执行的命令行本身敲进去** → 从 dfx 启动内核 → 检查参数 `Y`/`0`，冷启动后的 `ping`。
4. dfx 清零并读回全零；`reboot -f` → 回到 Android。

## 6. 验证范围

**在盒子上做过的**

- **真实安装三次**。两次经串口（2026-12-05）：第一次内核挂不上根（final 的 initramfs 缺目录，第 2 节“其他要点”），而且复制到 eMMC 上的文件里有一个是错的（44 KiB 的 `bluetoothd` 是 `libz3` 的数据）；加上从 eMMC 读回的清单比对之后第二次成功（回读第一轮 3 个文件不对、第二轮另外 2 个，都是读错了；第三轮 0 个）。两次的根因都是 [08](08-eMMC-控制器两个硬件缺陷.md) 里的 ADMA 缺陷。第三次（2026-12-10）是精简版的前一版，经救援网页的“全新安装”：任务 34 秒，回读一轮 0 个文件不同，重启后第一次从 eMMC 启动正常。
- **换内核五次**（`install.py kernel --write`）：每次 kfboot 回读和 `/boot/uImage` 的哈希一致，盒子带着新内核从 eMMC 起来，`max_segment_size` 4096。
- **每次换完的内核在装好的系统上核实**：`running`，0 个失败的单元；CmaTotal 384 MiB；`/dev/dri/card0` = lima、`card1` = hi3798mv320-vdp、`renderD128`；HDMI 声音、`video0–2`、`media0`、`cec0`、`lirc0`、红外的 `event0` 都在；eMMC 读速 209 / 201 MB/s（4 MiB O_DIRECT）/ 171（1 MiB）/ 116（64 KiB）/ 223（页缓存）；串口上两次 down/up 之后网络 2 秒内回来。
- **各硬件**：第 10 节各项里写了各自的实测范围。
- **救援系统**：[05](05-升级-Recovery-与可刷系统.md) 第 10 节。

**只在容器、演练和模拟器里验过的**

- 发布集的整套：`install.py stage` + `check`，完整版的预演（0 个问题），两个模拟器。
- 精简版和图形版：镜像内容和用镜像自己的 `login` / `sshd` 实际登录（精简版 51 项、图形版 68 项）；图形版用自己的 systemd 启动到登录界面、在虚拟显示器上走完第一次登录的改密、进桌面、拼音输入（41 项）；`kf-mac` 的 generator、udevd、networkd 对一个做出来的 `deviceinfo`；救援网页的安装任务对着两个镜像各装两遍（65 项）。
- 安装器镜像不带电脑的地址：填的位置核对过，填的过程在模拟器里验过。

**没有做的**

- 盒子拿走之后做出来的东西都没有上过真机：内核 `bf1776a8…` 整套、精简版 `67b34a7b…`、图形版 `2918dd48…`、救援镜像 `2b49c1b5…`、安装器镜像 `f462c4e8…`。有盒子回来时按这个顺序做，每一步写入之前先列步骤、得到确认：
  1. 串口自检（`kf-serial-test.py`），然后**只从内存启动、不写 eMMC**：`ramboot.py --debian-console --login tools/mainline/kf-default-password.txt --expired --image …-debian/uImage --http-root work/mainline/out/rootfs-slim`。要看的是：新内核起来，`ip link` 里没有 `dummy0`、`sit0`、`ip_vti0`；强制改密走通；日志里有 `kf-mac: eth0 gets …`。这一步里 eth0 的地址**不会**是盒子自己的（initramfs 在 systemd 之前就把 eth0 配起来了，第 2 节“其他要点”）；`kf-mac` 要到装到 eMMC 上之后才看得到。图形版也从内存启动一次，看登录界面（要显示器或采集卡）。
  2. 先更新救援系统（`kf_rescue.py test` 从内存启动一次，再 `apply`）：`2b49c1b5…` 能装图形版、能对 Debian 根分区导出 / 写入 / 校验。先做这一步，后面出问题随时有页面可回。
  3. 换内核（`install.py kernel --write`）：`bf1776a8…` 写进 kfboot。盒子上那一版精简系统里没有 `kf-mac`，换了内核之后 eth0 的地址就不再是盒子自己的（按 udev 的 `persistent` 策略推出来的，没有实测），路由器会给它另一个地址。
  4. 经救援页面把精简版和图形版各全新安装一次：第一次启动、登录界面上的改密、遥控器（键表开机自动加载是第一次实测）、声音、`Ctrl+Alt+F1` / `F7`。
- 冷启动（拔电再上电）没有试过，做过的都是热重启。
- 接显示器的 HDMI 文字控制台上的登录，没有人看过。
- 其他硬件版本（`HG680-KF_HB` / `_YN`）和别的盒子没有试过；`kf-install.sh` 只核对 eMMC 的容量（7,755,268,096 字节），不核对型号。
- `install.py restore`、重装覆盖、`kf-kernel-update`、断电恢复、长时间连续运行。
- 第 10 节各项里写着的“没测”。

## 7. 安装和启动链路上的坑（都已修）

第一次做预演时抓到的，每一条都会让盒子起不来：

- installer 镜像一开始用的是 BusyBox 的 init，不行。
- 可写参数只写了 `kf_emmc_rw`，被忽略（系统起来是 `ro`）。
- 交互式 bash 的括号粘贴转义（`\x1b[?2004l/h`）粘在输出行上：`ramboot.clean()` 在 `output_of()` 里剥掉 CSI 序列。
- Ctrl+C breaker 在 `systemctl reboot` 正被敲入时把它截断：`reboot_to_uboot()` 现在先等 `reboot: Restarting system`。
- `STOCK_BOOTCMD` 敲错（少一个设备号和一个空格）：现在与备份镜像核对。
- `mmc read` 不带设备号。
- `bootcmd=run …`，而这个 U-Boot 没有 `run`。
- 从 kfboot 读 64 MiB，读到了固件的日志缓冲区：所以只读 32 MiB。
- `FW_ENV_CONFIG` 是 2022.07 的 fw 工具不认识的环境变量（它们会悄悄写盒子的真实环境）：只有 `--config FILE` 有效。

正面的结论：主线内核能正确地写这块 eMMC（dd 带 sync 约 45 MB/s，带日志的 ext4，`blockdev --flushbufs` 之后全部读回一致）；U-Boot 自己的 crc32 接受 `fw_setenv` 写出的内容；光凭那几个 FEPHY 的 `mw.l` 冷启动后网络就是通的（ping 3/3）。

## 8. 辅助工具

工具的完整清单在 [10](10-工具清单.md)。这里只写几个的用法要点：

- `tools/mainline/ramboot.py`：经原厂 U-Boot 把主线内核网络启动进内存，不写 eMMC、不 `saveenv`。`--debian-console --login FILE --image …-final/uImage --http-root DIR --diag FILE` 在已安装的 Debian 上试一个内核，结束时停在 Debian 的登录提示；`--stay` 让那个系统继续运行（之后经 ssh 测，测完 `reboot` 回到 eMMC 上的系统）。
- `tools/mainline/debshell.py`：在控制台上当前起来的任何 Debian 里执行命令：`--cmd` 每条最多打印 40 行，`--timeout` 是每条命令的；复杂或很长的行放进脚本，让盒子经 HTTP 取回后 `bash 文件`；长任务用 nohup 起来，日志用 `cat 文件 >/dev/tcp/<电脑的地址>/端口` 拉进电脑上先起好的 `nc -l 端口`。
- `tools/mainline/vendorboot.py`：网络启动盒子的**原厂**内核（Linux 4.9.118，arm32）加一个小 BusyBox initramfs，看厂商自己的驱动怎么做。资源在 `work/mainline/stage/vendor/`：`stock.uimg`（`p_boot.bin` 里 Android 启动头后面的旧式 uImage，校验 CRC）、`kf-vendor.uimg`（`tools/mainline/vendor-initramfs/` 的 cpio + `work/initramfs/dump-initramfs.cpio.gz` 里的静态 arm32 BusyBox）。U-Boot 侧地址：uImage `0x1FFBFC0`、initramfs `0x0410000`、DTB `mmc read 0 0x3FFBFC0 0x19000 0x3C` → `0x3FFC000`、ATF `mmc read 0 0x8020000 0x10000 0x1000`、`setenv initrd_high 0xffffffff`（否则 "Failed to allocate … below 0x3000000"）、`bootm 0x1FFBFC0 0x4100000 0x3FFC000`；它的内核 panic 后自己重启（`panic=5`）。
- `tools/mainline/fwenv.sh`：用盒子自己的 U-Boot（2022.07）源码编静态的 `fw_printenv` / `fw_setenv`（Debian 的 u-boot-tools 没带），并在 `p_bootargs.bin` 的拷贝上核对：与 `kf-install.sh` 相同的四次 `fw_setenv`，结果与原厂文件比对。产物在 `out/fwenv/`（arm64，要在容器里运行）。
- `/sys/kernel/debug/dri/N/hdmi-regs`：原生显示驱动的 debugfs 接口（`tools/mainline/kf-hdmi-regs.c`，由 `build.sh` 接在驱动的末尾）：读是 HDMI 发送端全部寄存器和 CRG 的几个时钟寄存器，写一行改一个（`echo "crg hd0 40010019"`）。仅 root。

## 9. 环境与操作上的坑

**盒子上**

- `poweroff` / `halt` 会卡住，用 `reboot`（第 10 节“关机”）。
- `ip link set eth0 down`（管理性的 down/up）在带网口驱动修正的内核里是安全的（2026-12-09 起，盒子上是 `ef2a6761…`）：up 之后 2 秒载波回来，再过约 40 毫秒重新拿到 DHCP 地址。从 ssh 会话里做仍会断掉自己这条连接（盒子约 3 秒后自己恢复）；要看着过程就走串口控制台。在这之前的内核上它让端口只发不收、只能重启。
- 网络启动之后几秒，盒子对电脑的 ARP 可能失败（"No route to host"），而 GNU wget 的 `-O` 会留下一个空文件（空脚本会静默运行）：重试，或先 `ip neigh replace <电脑的地址> lladdr <电脑的 MAC> dev eth0 nud permanent`。`install.py kernel --write` 的只读检查里有一条 `wget …/SHA256SUMS-install`，只试一次；ARP 失败时工具按设计停下（installer 系统留着运行，什么都没写，输出里是 "the stage is not reachable over HTTP"）。确认串口和端口空了直接重跑即可。
- 控制台上交互式 bash 会展开发过去的命令行里的 `!!`（`echo "!! …"` 会重跑上一条命令）：debshell / diag 的行里不要有 `!`；经 HTTP 取回的脚本文件不受影响。
- `debshell` 的命令行里出现 `tr "\n"` 或多行文本会让 shell 挂住：发 Ctrl+C，把逻辑放进经 HTTP 取回的脚本。
- `/run` 是 tmpfs，重启后是空的（盒子上只有 394 MB，大文件别往那儿放）；`/dev/shm` 和 `/tmp` 是 985 MB 的 tmpfs。
- 没有网络时送小脚本的办法：把脚本 base64 后当一行命令打进去（`echo … | base64 -d > /run/x.py; python3 /run/x.py`）。
- 盒子上是 Python 3.13，没有 `crypt` 模块了；要在盒子上核对密码哈希用 `perl -e 'crypt …'`。
- `ramboot.py --stay` 之后盒子跑的是网络启动的系统（内核在内存里，根还是 eMMC 上那个，照常可写）：测完经 ssh `reboot`，它自己回到 eMMC 上的内核。要弄清盒子此刻跑的是哪个内核，比 `/proc/config.gz` 的哈希与发布目录里的 `kernel.config`——`/boot/uImage` 和 `uname -r` 在网络启动的系统里看的是盘上的东西，说明不了正在运行的是谁。

**比磁盘内容的时候**

- 读块设备的带缓存读会在文件被写入之后返回过期的页缓存页：回读之前要 `blockdev --flushbufs` 或 `echo 3 > /proc/sys/vm/drop_caches`。
- 但 `drop_caches` 本身是一条内核消息，journald 会把它写进 `/var/log/journal`，每次提交都重写 ext4 日志：**比对磁盘内容时绝不要丢缓存**，也要预期日志和 timesync 所在的段会变。查一个块属于谁：在盒子上 `debugfs -R "icheck 块号"` / `"ncheck inode号"`。
- 量磁盘读速时 `dd` 一定要写 `of=/dev/null`：`dd … 2>&1 | tail -1` 不写 `of=`，量到的是管道速度（这台盒子上 110–120 MB/s）。

**网络启动的系统**

- 从内存启动 Debian 镜像时，eth0 是 initramfs 先配好的（`init-debian` 用 udhcpc 拿地址），之后 networkd 接手，eth0 的配置状态一直停在 `configuring`、没有 IPv6，`systemd-networkd-wait-online` 等满两分钟才失败，系统是 `degraded`。在系统里 `ip link set eth0 down; ip link set eth0 up` 一次就正常。判断网络相关的问题时先想到这一层；从 eMMC 启动不是这样（`wait-online` 在交接后 6.6 秒就通过）。
- 网络启动的 Debian 里 `mount` 会打印两行关于 fstab 的 systemd 提示。
- `init-debian` 在移动 `/mnt` 时会丢失 squashfs 的挂载（`kf-install.sh` 自己又挂了一次）。

**构建**

- bash 是边读边执行 `build.sh` 的：**构建循环进行时不要编辑它**；`run.sh | tail` 的循环需要 `set -o pipefail` 才能显示出失败的构建。
- 可写镜像的检查要求命令行里有两侧都带空格的 ` kf_emmc_rw=1 `（命令行是按 `$cmdline${rw:+ $rw}${KF_EXTRA_CMDLINE:+ $KF_EXTRA_CMDLINE} clk_ignore_unused` 拼出来的）。
- 编环境变量工具需要 `tools/env/*.c` 的包装并加 `-DUSE_HOSTCC`。
- `build.sh` 里 `apply_ours` 按 `hix5hd2_rx_lost` 这一行判断网口驱动的补丁打没打过；KD 的 0004 按它自己加的 `hisilicon,hi3798mv320-gmac` 判断。我们的补丁改了它几处上下文，靠反向空跑来判断会失败，`patch --forward` 报错退出。
- 基础镜像里没有 `python3`，也没有 `bc`。
- sh 里的花括号组在 `}` 前需要 `;`（`{ …; fail "x" }` 会吞掉花括号，解析器说 "unexpected end of file"）。
- 镜像里的 BusyBox 没有 `$(( ))`、`command`、`pipefail`，dd 没有 `conv=fsync`。
- awk 的 `index()` 找得到时返回的位置从 1 起，找不到才是 0：判断“以某个前缀开头”要写 `index(s, t) == 1`。
- zsh 的工具包装会拒绝某些 heredoc：把脚本写成文件。

**Debian 镜像**

- `mksquashfs`（squashfs-tools 4.6.1）会忽略 `-e` 之后的全部选项（同一棵树压两次只差一个字节，就是超级块里的创建时间）。完整版一直写的是 `-comp zstd -e boot -noappend -no-progress -all-root`，所以后面的三个选项从来没有生效过：前面先 `rm -f` 才没有变成追加，文件保留的是软件包给的属主属组（`/etc/shadow` 是 root:shadow，`unix_chkpwd` 是 setgid shadow——真按 `-all-root` 反而会让非 root 用户用密码登录出问题）。完整版保持原样不动；分发的两个镜像把 `-e boot` 放在最后，并用 `-all-time`、`-mkfs-time` 把时间固定成 2026-01-01T00:00:00Z，于是同样的源和包得到同一个 squashfs。
- Debian 13 的 `/etc/default/locale` 是符号链接：systemd 包的 `/usr/lib/tmpfiles.d/debian.conf` 里有一行 `L+ /etc/default/locale - - - - ../locale.conf`，每次开机都会把它变成指向 `/etc/locale.conf` 的链接。自己在这里写一个普通文件，开机后就不见了（登录时 `pam_env` 报 "Unable to open env file"）。要设语言就写 `/etc/locale.conf`。
- `networkd` 的 `.network` 文件里，键写错了段只会打一行 "Unknown key … ignoring"（`journalctl -u systemd-networkd`）然后被忽略；`systemd-analyze verify` 不检查它。容器里用 `chroot <根文件系统目录> /usr/lib/systemd/networkd --test` 让 networkd 自己读一遍配置。不要加 `RequiredFamilyForOnline=any`：它会让没有地址的网络反而多等两分钟。
- 构建容器里不要靠 `systemctl enable` 往镜像里放启动链接：它做不全，而且要 `/proc`。链接自己 `ln -s`，再逐个回读核对。
- U-Boot 环境 = bootargs 分区（`p_bootargsbak.bin` 相同）开头 65,532 字节上的小端 CRC32。
- `python3 -I` 导不进 pyserial：这些工具用普通的 `python3` 跑。
- `--profile` 要写在子命令之前。
- `pack` 会把 stage 改写成它那个 profile 的（它先 `stage` 再 `check`）：演练、模拟器运行的时候不要跑它；一串步骤做完之后 `install.py stage`（不带 profile）把 stage 恢复成完整版。

**只在容器里遇到的**

- OrbStack：特权容器拿到 loop0-3，可以 mknod 更多设备，overlay 的 upper 在自己的 tmpfs 上，`host.docker.internal` 能访问 127.0.0.1 上的服务器。它的内核挂不了 zstd 的 squashfs。
- LightDM 只在 logind 说这个座位能出图形时才启动：这个构建的 LightDM 1.32.0 不带 libseat，靠监听 logind 的座位对象，`CanGraphical=yes` 才启动 greeter；容器没有 VT，于是什么也不起，日志里只有一句 "Monitoring logind for seats"。盒子上不会遇到。
- 伪终端的主设备在子进程活着的时候也会回 EIO（`login` 的 `init_tty()` 关掉自己的 0、1、2 三个描述符、`vhangup()`、再重新打开终端，这中间约 0.2 毫秒）：只有 `waitpid` 真的收回子进程才算结束；`waitpid(pid, WNOHANG)` 对活着的子进程返回 `(0, 0)`，第二个 0 不是退出状态。
- 往一个还没人占的 D-Bus 名字发调用，总线的激活会替你把程序再起一份：先问总线守护进程名字有主了没有（`GetNameOwner`，这一问不激活任何东西）再调用。

## 10. 硬件与驱动

这一节各项是在桌面系统上（2026-12-06 至 12-07）做的实测，内核里的驱动现在的发布集都带着；其中带 ★ 的用户态软件不在分发的两个镜像里。

**关机。** `poweroff` 走到最后一行 `reboot: Power down` 后盒子停住，网络消失，HDMI 停在这一行，只能断电。此时文件系统已经同步并卸载，断电是安全的。原因：内核经 PSCI `SYSTEM_OFF` 请原厂 BL31 断电，而这台盒子的 BL31（`work/emmc-backup/p_atf.bin`）里是 TF-A 的默认实现——只有一句 `System Off: operation not handled.`，没有板级的断电代码。这条消息只出在串口上。**要远程重启用 `reboot`，不要用 `poweroff` / `halt`。** 真正的关机（待机：关 HDMI 输出、LED、遥控器唤醒）没有做。

**USB 口。** 两个插座都能用。

- 两个插座、两个控制器。`0xf98a0000`（KD 驱动 `xhci-hi3798mv320`，3 个口，支持 USB3）的 port02 一直能用。另一个插座接的是芯片的另一个控制器——可切换 Host/Device 的 DWC3 OTG（`0xf9890000`，SPI 63）：KD 的板级文件只给 `0xf98a0000` 写了节点，内核也没编 `CONFIG_USB_DWC3`，而且这个控制器一直被按在复位里（CRG `0xb8` 主线是 `0x10131`、原厂软件是 `0x10130`，CRG `0xbc` 是 `0x33` 对 `0x30`）。供电是硬件常开的，所以插上去的设备灯会亮，而内核什么都没看到。
- 驱动：KF 板级文件 `board/…-dvfs.dts` 的 `&{/soc}` 里加了 `usb@f9890000` 节点——`compatible = "snps,dwc3"`，`reg` 64 KiB，SPI 63，`clocks = <&osc24m>` / `clock-names = "ref"`，`resets = <&crg 0xbc 0>, <&crg 0xbc 1>, <&crg 0xb8 0>`（驱动探测时自己放开复位），`dr_mode = "host"`，`maximum-speed = "high-speed"`，`snps,usb2-lpm-disable`；`kernel-kf.config` 加 `CONFIG_USB_DWC3=y`、`CONFIG_USB_DWC3_HOST=y`。不需要 PHY 驱动。
- 在盒子上量的（SanDisk Ultra Fit，16 GB，vfat）：`usb1` 是 `f9890000.usb`（`xhci-hcd.0.auto`），`usb2`/`usb3` 是 `f98a0000.usb`。两个插座都是 480 Mb/s，直接 I/O 都是约 31.5 MB/s（2 GiB 每 512 MiB 都是 31.6–31.9），读出的哈希相同。热插拔：拔出到重新出现分区 4.9 秒。在 sysfs 里把设备停用再启用、把 `dwc3` 驱动卸载再装上，都重新枚举成功，读速不变。CPU 频率有一点影响：钉在 200 MHz 是 31.4 MB/s，1 GHz 是 36.6 MB/s；4 核满载（温控把 CPU 压到 400 MHz）时 29–30 MB/s，4 KiB 的小请求从 11 降到 4.7 MB/s。
- 一个没弄清的读数：有一段时间两个插座都贴着 20 MB/s，之后都是 31–37 MB/s；启动路径、CPU 频率、负载和温度、U 盘的写入、断电和重新插拔都排除过，剩下的是 U 盘自身或它当时插得怎么样的物理状态。
- 操作上的事实：这个内核里经 usbfs 读端口状态会被 STALL（EPIPE），只能看 debugfs 的 `/sys/kernel/debug/usb/xhci/<控制器>/ports/port0N/portsc`。
- 没测：冷启动（断电再上电）之后的第二个插座；两个插座同时插设备；USB3 速率、UAS、写入、键鼠等别的设备。
- U-Boot 下 `usb start` 也认得出两路控制器（[03](03-串口控制台与-U-Boot.md) 第 4 节）。

**前面板 LED。**

- 接法：**红灯是 GPIO5_1，绿灯是 GPIO5_0**，都低电点亮。依据是原厂系统里的脚本（`setledcolor.sh`、`ledctl_auto.sh`、`net_red_blink.sh`、`net_green_blink.sh`）：用 `devmem` 写 `0xf8004400`（GPIO5 的方向寄存器）= `0x3`，再写 `0xf800400c`（数据寄存器）= `0x1`（GPIO5_0 = 1、GPIO5_1 = 0）红、`0x2` 绿、`0x3` 灭。原厂的开机流程是启动完成前红灯闪，之后按网络状态切红绿。原厂设备树里没有 LED 节点，只有 `gpio5`（`0xf8004000`，PL061）。
- 主线这边加的：KF 板级文件里加了 `gpio@f8004000`（`arm,pl061`，不带中断）和 `gpio-leds` 节点（`red`、`green`，`GPIO_ACTIVE_LOW`，红灯开机默认亮）；`kernel-kf.config` 加 `CONFIG_NEW_LEDS=y`、`LEDS_CLASS`、`LEDS_GPIO`、`LEDS_TRIGGERS` 和 timer / netdev / heartbeat 三个触发器。**`CONFIG_NEW_LEDS` 必须有**：LED 菜单挂在它下面，不加这一行其余几行会被 kconfig 悄悄丢掉。驱动不用改：主线 PL061 写数据寄存器用的地址掩码（`BIT(offset + 2)`）和原厂脚本的 `0x400c` 是同一种。引脚复用没碰。
- 守护程序 `tools/mainline/kf-frontled.py`（两个分发的镜像里自带）：没可用的网络（没有载波，或有载波但没有地址）红灯；有则绿灯；有流量（每秒 ≥ 10 个包）时绿灯每闪一下暗 40 毫秒，每秒的闪数 = 1 + log₂(包/秒 ÷ 10)，1–12 次。
- 在盒子上量的：`/sys/class/leds/` 有 `red`、`green`、`mmc0::`，开机时红灯亮、绿灯灭；开机 3 秒后 "network up: green"；空闲占一个核的约 1%；电脑传 90 MB 时绿灯每秒暗 9–10 次；断链 2 秒后 "network down: red"。灯的颜色由人在盒子前确认过。没测：真的拔插网线（只有载波变化，不走 down/up 那条驱动的路径）。

**蓝牙 ★。** 控制器是 RTL8761BTV，接在 UART2（H5）上，HCI 5.0，有 Secure Connections；LE 只有最基本的能力（加密；缓冲 27 字节 ×16；没有 DLE，没有扩展广播）。固件在原厂 vendor 分区的 `/firmware/`，每个内核的 initramfs 里都带着。

- 收发都通：`bluetoothctl scan` 20 秒看到 19 个设备；12 秒 98 份广播、19 个设备，其中对 Mac 的扫描请求回了 20 次扫描应答。
- 经典蓝牙做主机：`bluetoothctl connect` 寻呼 Mac 约 80 毫秒连上 ACL，SDP 读出 12 个 UUID，然后因为盒子这边没有对应的 profile 断开。`l2ping` 没有应答：macOS 不回 L2CAP Echo Request。
- BLE 做主机：126–187 毫秒连上，连接间隔 45 毫秒，MTU 247；发现 7 个主服务、12 个特征值并读出值；带应答的写 89 毫秒，不带应答的写对端也收到了；开通知的写入有应答。
- 没测：盒子做外围设备（广播、别的设备读盒子的 GATT）、通知真的到来、和手机配对。
- bluez 的 `bluetoothctl connect` 对双模地址一律走 BR/EDR，要连 LE 得自己开原始 L2CAP 套接字（先 bind 到 CID 4）；这种套接字打开期间，对端发来的 ATT 包只交给它。macOS 不广播应用给的 128 位服务 UUID 和应用名。

**GPU、温度、调频。**

- GPU：Mali-450。Mesa 的 `lima_dri.so` 在，经 GBM 报告 "Mali450"，上下文建得起来。只让一个像素处理器干的作业会超时，原因是两个 PP 共用一条中断线（SPI 94），广播掩码和这次任务用的 PP 数对不上时完成中断丢了；KD 用补丁 0017、0018、0019 修它，现在的内核都带着（修后单 PP 4/4 通过）。桌面上：Xorg 的 `modesetting` 驱动接管 card1，"glamor X acceleration enabled on Mali450"；`glxinfo` 是 direct rendering、OpenGL 2.1 / ES 2.0；`glmark2` 离屏 1280×720 是硬件速度（build 164、shading 47–131、desktop blur 18 / shadow 54 FPS，场景重的那几个十几到二十帧）。GPU `f9200000.gpu` 的 devfreq 是 200 / 300 MHz。
- 温度：SoC 空闲 58–67 °C，温控点 68 / 83 / 86 / 88 °C，空闲时 `cpufreq-cpu0` 把上限在 1000 和 800 MHz 之间来回切；4 线程满载 70–71 °C 时压到 400 MHz。
- 调频：默认 `schedutil`，档位 200 / 400 / 600 / 800 / 1000 MHz。U-Boot 以 1.25 GHz 进内核，原厂表到 1.5 GHz，更高的档位没有试过。`cpuidle` 的 PSCI 驱动编了但没注册。
- 网速：经 ssh 入 10.9 MB/s、出 9.5 MB/s（百兆口）。
- 网卡的丢弃计数（`/proc/net/dev` 的 drop）偶尔跳，驱动自己从不加 `rx_dropped`，原因没查到；被动抓包 15 分钟 0 次丢弃。

**网口驱动的缺陷（已修）。** `hix5hd2_gmac` 做管理性的 down/up（`ip link set eth0 down/up`、`networkctl reconfigure`、ifdown/ifup）之后盒子只能发、收不全。原因、修正和在救援系统里的验证在 [05](05-升级-Recovery-与可刷系统.md) 第 4 节；补丁是 `tools/mainline/kf-gmac-queues.patch`，`build.sh` 在 KD 的 0004 之后应用它。在 Debian 上（2026-12-09 起，盒子上是 `ef2a6761…`）：up → 载波 2.0 秒，载波 → DHCP 地址 30–50 毫秒，收包错误 0；七轮里载波之后发出的请求一个没丢。拔插网线只是载波变化，不调用 stop/open，理论上不受影响，待验证。

**Linux 桌面：补齐驱动。**

- 起点只有 `simpledrm`（固件留下的帧缓冲：固定 1080p，没有 EDID、热插拔、场同步），没有声音、视频编解码、红外、CMA。缺的都在 KD 仓库里（同一个 SoC、同一个 Linux 7.3.6，在 HG680KD 上验收过），KF 的原厂设备树里这些模块的地址和中断号与 KD 相同：红外 `0xf8001000` / SPI 47、AIAO 84、HDMI 88、VDP 90、JPGD 97、VENC 101、CEC 147、VDH 137 / 104 / 149。
- 并入构建：KD 的补丁 0012–0022（Kconfig / Makefile 的挂钩、三个 Lima 修复、原生 HDMI）和它们的驱动源文件；发行版变体改用自己的板级文件 `…-dvfs-distro.dts`；选项是 `kernel-kf-distro.config` 的最后一节。板级文件里要有 VDP 的 `hisilicon,crg`、`video-decoder@f8c30000`、AIAO 节点，CRG 兼容串里的 `crg-vpu-probe`，去掉 `chosen` 里的 simplefb 节点，命令行加 `cma=384M`。两个坑：`allnoconfig` + `KCONFIG_ALLCONFIG` 对依赖没打开的请求**不报错直接丢**（`V4L_MEM2MEM_DRIVERS` 在 `MEDIA_PLATFORM_DRIVERS` 菜单下面，红外在 `RC_DEVICES` 下面）；KD 的补丁打在同一个源码树里，后面的补丁改掉前面的上下文之后 `patch -R --dry-run` 就认不出旧补丁了，所以 `apply_new` 用 grep 的标记判断是否已经打过。

| 功能 | KD 的补丁和源文件 | 在这台盒子上验到的 | 没验的 |
|---|---|---|---|
| GPU 双 PP 修复 | 0017、0018、0019 | 单 PP、双 PP、交替都过 | — |
| 原生 HDMI 输出（VDP + TX） | 0014 + 0021，`src/hi3798mv320-vdp.c`、`hi3798mv320-hdmi.c`：带 EDID、热插拔中断、场同步的 KMS，G0 做 OSD、V0 做视频层 | DDC 读到 EDID、热插拔中断、1080p60 链路建立、场中断 60.000 Hz、真接收端上翻页 347 次 / 6.01 s、欠载 0；登录界面和桌面 | 24p、HDR / 10 bpc |
| 声音（AIAO） | 0015，`src/hi3798mv320-aiao.c` | 声卡的 PCM 按时钟取数；驱动层的测试音 | 桌面里 PulseAudio 出声的效果（显示器的 EDID 里没有音频数据块，不能拿 EDID 判断它会不会出声） |
| 视频硬解（VDEC） | 0010、0012、0013 | H.264、HEVC、MPEG-1/2 的 V4L2 无状态接口（见“视频硬解的用户态”） | — |
| JPEG 解码、H.264 编码 | 0016、0020 | JPEG 硬解与软件解码比对 PSNR 81–84 dB（1080p 40 ms，720p 19 ms）；H.264 编码 720p60 40.6 帧/秒 | — |
| 红外遥控 | 0022，`src/hi3798mv320-ir.c` | 真实遥控器的按键（见“红外遥控的键表”） | — |
| HDMI CEC | 0021 | `/dev/cec0` 注册、广播帧发出（见“HDMI CEC”） | 接收、接真的电视 |

- **KD 的 HDMI 驱动在这台盒子上要改四处**（KD 只用 MS2131 采集卡试过；改动在 `build.sh` 对 `hi3798mv320-hdmi.c` 的补丁里）：
  1. SCDC：EDID 没宣告 SCDC 的接收端不再去碰（KD 对每个接收端都读，出错就放弃）。
  2. **CRG `0xd8`（显示通道的时钟）要整字写。** KD 只改 bit 16 和 [19:18]，其余沿用固件：KD 那台的 U-Boot 留下 `0x400d0019`，这台的留下 **`0x50000059`**——多出 bit 6 和 bit 28，带着它们显示通道的时钟只有一半（1080p60 的场中断是 30.000 Hz）。现在按原厂内核 `vdp_open_clk_and_init_crg_config` 的结果写：`0x19`、bit 16、bit 30 置位，bit 6、[19:18]、27–29 清零（1080p60 得到 `0x40010019`，与 KD 文档里的值一致）。
  3. **发送端锁定的总计值在这台盒子上不准**：H 在 2200 / 2202、V 在 1124 / 1126 之间跳动（有效区 1920 / 1080 精确）；KD 的检查要求完全相等，于是 "vertical timing latched" 超时。现在有效区要求精确、总计允许 ±4（支持的几个模式之间至少差 12%），每次建立链路都打印读到的值（`HDMI TX: input timing latched: …`）。为什么跳动没查清。
  4. **接收端刚被惊动时不应答 SCDC。** 显示器醒着的时候重启盒子，驱动在启动 0.23 s 做第一次模式设置，读 SCDC 得 `-5`；KD 把任何 SCDC 错误都当致命，链路就没建立，而且之后再没有热插拔事件来重试——屏幕一直黑着。现在：重试 3 次（间隔 20 ms）；低于 340 MHz 的模式本来不需要 SCDC，三次都不应答只警告、照常出画面；高于 340 MHz 的模式仍然必须有 SCDC。

  另外加的：链路建立的每一步失败时打印是哪一步和当时的发送端 / PHY / CRG 寄存器（`HDMI TX: <步骤> failed: …`），DDC 传输失败时打印控制器的状态，发送端的寄存器放进 debugfs（第 8 节）。
- **显示器 IOC 28C1Q**（2560×2880，EDID 里的 VIC 没有超过 1080p 的，驱动能给的只有 1920×1080@60）：没信号就睡（HPD 拉低），**要按键才醒，不会因为信号来了自己醒**（对着有效信号 200 秒 HPD 始终是低）；醒着的时候一直保持连接。所以显示器睡着时启动盒子，要按一下显示器的键才出画面。它的 EDID 是宣告了 SCDC 的。
- U-Boot 提示符下读的寄存器不能当 1080p 的参照：这台的 U-Boot 到 `fastboot#` 时显示控制器还没启动（HD0 的寄存器全 0），画面是启动内核前才开的。没有显示器时发送端这一侧也能测：`KF_ANY_CONNECTOR=1 kf-kms test` 对没接的连接器做一次模式设置（`kf-kms` 不随仓库发布）。
- 桌面软件：同样的桌面软件在一台盒子上手工装过、用过（841 个包）：开机到登录界面、root 登录进桌面正常，桌面空闲时 CPU 全为 0，窗口合成器按 KD 的做法关掉了。这一组现在由图形版刷机包带（第 5 节）。装的时候遇到的：`polkit` 在它的系统用户建好之前被拉起而失败，装完后 `systemctl start polkit` 即好；zram-tools 的 `modprobe zram` 在没有模块目录的内核上必然失败（所以有了 `kf-modules`）；`securestore` 被桌面挂载过一次（它是空的 ext4，与备份比只有超级块的挂载时间和日志不同），之后加了隐藏原厂分区的 udev 规则。
- 没验证：冷启动时的画面；在输入框里打中文；合成器关掉后眼睛看的差别；4K 的几个模式、别的显示器或电视。

**视频硬解的用户态 ★。** 不在分发的两个镜像里，脚本和源码包也不在仓库里。

- 自编了 Kwiboo 的 FFmpeg（`v4l2-request-n8.1` + KD 的 NV21 / MV320 排列两个补丁）和 mpv 0.41（+ KD 的 `drmprime-overlay` 补丁），Debian 自带的 ffmpeg / mpv 用不了这个解码器。**FFmpeg 硬解出来的每一帧都和软件解码逐帧哈希相同**（H.264 1080p60、HEVC 1080p60、HEVC Main10 1080p60 和 4K60；MPEG-2 差在反余弦变换的舍入，PSNR 约 70 dB）。纯解码（CPU 最高频率）1080p60 H.264 124–127 帧/秒，4K60 HEVC Main10 70 帧/秒。
- 桌面里能放，瓶颈是 Mali-450 的填充率：硬解后拷回内存、GPU 画，全屏 1080p24 不丢帧、1080p30 每秒丢 1.3 帧、1080p60 每秒丢 43 帧。零拷贝进 GL 没做成。剧院模式里遥控器不能用（mpv 没编 LIRC / udev 输入）。
- **剧院模式**（KD 的办法：把显示切到空闲的文字控制台，解码器的帧原样送到显示控制器的视频层）：1080p60 每秒 1.01 秒、不丢帧、0.17 个核，**4K60 HEVC Main10 实时**。在盒子上装过一次（`/opt/kf-vdec`、菜单项、`kf-theatre@.service`），随桌面系统一起没有了。

**红外遥控的键表。**

- 原厂固件把七种遥控器的键表都带着（`key.xml`，每个值是一帧 NEC）。KD 驱动自带的键表只对应 `fiberhome-key`（39 键，逐键一致）；`sccmcc-key` 一节是 NEC-X（地址两字节不互反，扫描码 `0x2014xx`），KD 的表对它无效。`tools/mainline/kf-irkeymap.py` 把七个型号（`sccmcc` 31、`fiberhome` 39、`cmcc` 44、`ctc` 46、`ctcblack` 36、`goke` 85）和合在一起的 281 键都转成 ir-keytable 的 toml；在盒子上用 Debian 的 `ir-keytable` 逐个加载验证过（普通 NEC 249 键 + NEC-X 32 键）。
- “四川移动红外遥控器”发的是**普通 NEC、地址 `0x22`，对应 `cmcc-key` 型号**（44 键），不是 `sccmcc-key`：24 个不同的扫描码全部解码正确，47 次按键里输入设备记录覆盖到的 41 次全部只从红外接收器 `event0` 进来。接收器的中断计数（`/proc/interrupts` 的 `f8001000.ir`）每帧都加、与键表无关，是“红外到没到接收器”的原始指标。
- **电源键会把盒子关掉然后卡死。** systemd 257 的 logind 对 `KEY_POWER` 和 `KEY_POWER2` 一视同仁：`Power key pressed short.` → poweroff → `reboot: Power down` 卡住。udev 给所有 `ID_INPUT_KEY` 的设备打 `power-switch` 标签让 logind 盯着，所以 USB 键盘声明的电源键同样会关机卡死。**键表里的电源键因此一律是 `KEY_EXIT`**（logind 不理它；生成器就这么写）。
- 图形版镜像自带合一的键表，由 udev 规则开机加载。在盒子上只在 `/run` 里临时加载验证过（281 键），永久安装后重启的验证没有做过。精简版没有键表。

**HDMI CEC。** `/dev/cec0`（`hi3798mv320-cec`，物理地址 `1.0.0.0`，以 Playback Device 1 的身份）。广播帧（`Active Source`）发出成功；发给电视的定向帧“无应答”——总线上只有盒子自己（接的是没有 CEC 线的采集卡），和 KD 验收时的现象相同。发送通路是通的。**接收和被真电视应答没测**，要接一台支持 CEC 的电视。

**任意分辨率。**

- **原因**：KD 的驱动只带四行固定的模式（1080p60、4K30、4K60 4:2:0、4K60），`mode_valid` 对其余一律返回“不能用”，内核就把 EDID 里的其他模式都剪掉了：IOC 28C1Q 的 26 个模式只剩 1920×1080@60。它的 EDID 里其实有 2560×1440@60（241.70 MHz）、2560×2880@30（239.09 MHz）、1080p50、720p50 / 60、576p、480p、640×480 / 800×600 / 1024×768 / 1280×1024 的十几个 VESA 模式；原生模式 2560×2880@60 要 481.69 MHz（HDMI 2.0，加扰），不支持。
- **原厂内核的算法**（从 58 行格式数据反推，并用同一套规则回代验证）：
  - PLL：`Fvco = 24 MHz × (fbdiv + frac / 2²⁴) / refdiv`，输出再除以 postdiv；HPLL0 = `frac[23:0] | postdiv[26:24] | bit 28`，HPLL1 = `fbdiv[11:0] | refdiv[17:12]`——**字段里就是分频值本身**。PLL 输出压在 806～1546 MHz。
  - 通道分频按格式号查跳转表：sel 0 / 1 / 3 / 7 对应 ÷4 / 8 / 16 / 32；大于 2048×1200 的格式（2560×1440、2560×1600、1920×1440、4K）走 ÷2 / 4 / 8 / 16，并把 CRG `0xd8[19:18]` 写 3。
  - PHY 分频表按 TMDS 时钟分行（25–50、50–100、100–200、200–340 MHz，再往上 340–600 是 HDMI 2.0），寄存器里写的是表里的分频值减一。**发送器时钟 = PLL 输出 ÷ 表里的 tmds_div，在每一行都正好是像素时钟的 4 倍**——所以查到哪一行，通道分频也就定了。模拟参数（驱动、预加重）另有四个区间的表（25–100、100–165、165–340、340–600 MHz）。KD 表里的值和原厂的不同，但在这台盒子的 1080p60 上是验证过的，所以默认沿用 KD 的；`hi3798mv320_drm.kf_phy_vendor=1` 换成原厂的。
- **驱动改动**（`tools/mainline/kf-hdmi-modes.c`，`build.sh` 把它插在 KD 的 `mv320_hdmi_find_mode` 的位置，文件顶部有完整说明）：
  - 25～340 MHz 的逐行模式都接受：TMDS 时钟落在 PHY 表的哪一行就取那一行的三组分频，通道分频跟着行走（PLL 在像素时钟的 32 / 16 / 8 / 4 倍）；像素时钟正好等于 KD 表里某一行的（148.5、297 MHz）就直接用那一行的时钟树。隔行、倍扫、复合同步、25 MHz 以下、340 MHz 以上不接受，`mode_valid` 给出原因。
  - 链路配置按值存进 CRTC 状态；模式高度上限放到 4096 行，G0 按模式原来的尺寸扫描。
  - **只有 1080p60 是首选模式**（以前凡 1920×1080 都算），免得桌面挑中显示器自己首选的 2560×2880@30。
  - 每次建立链路在内核日志里打印算出来的时钟、发送端锁定的时序，并读一次显示器的 SCDC（时钟检出、三个通道锁定、字符错误计数）——新模式的信号质量有一个不靠眼睛的判据。
  - 两个运行时开关（`/sys/module/hi3798mv320_drm/parameters/`）：`kf_phy_vendor`（模拟参数换成原厂的）、`kf_hp_hold`（不管 HPD，当作接收端在场——显示器休眠时它的 EDID 仍然读得到，发送端可以单独测）。
- **在盒子上的结果**：显示器 IOC 28C1Q 的 26 个模式，发送端全部正常（TMDS 时钟和模式像素时钟逐 kHz 相等，锁定的时序就是模式自己的，vblank 率等于场频，没有欠载），`xrandr` 列出 26 个模式并能切换。采集卡 EDID 的 37 个模式里 36 个链路正常（包括 4096×2160 的 30 / 25 / 24 Hz），逐个切换抓帧，画面都是完整、干净的登录界面。**3840×2160@60 被内核拒绝，是 KD 驱动的设计**：像素时钟正好 594 MHz 时 G0 层只接受 1920×1080 的帧缓冲放大 2 倍，全尺寸的帧缓冲 `SETCRTC` 返回 EINVAL，所以 4K60 当不了全分辨率的桌面模式。
- 没验证：显示器那 26 个模式在发布内核上的画面（发送端的数据量过，画面要在显示器接回盒子时看）；KD 的模拟参数在 25～242 MHz 各档显示器认不认；长时间欠载；桌面下的表现。4K 的几个模式在真显示器上没看过（采集卡抓帧看过 4K30）。另有一次在显示器上逐个切换模式时，后几步是黑屏，没有查清。

**没测过的功能**：USB 的写入、UAS、键鼠、串口、集线器、USB3 速率，两个插座同时用，冷启动后的第二个插座；IPv6、VLAN、网桥、WireGuard、nftables；swap 真正被用上、exFAT、NTFS、f2fs；更高的 CPU 档位、cpuidle、eMMC TRIM；`install.py restore`、重装覆盖、`kf-kernel-update`、断电恢复、长时间连续运行；拔插网线之后网络和灯的恢复；真的拔插 HDMI 线、`xrandr` 的热插拔。没有驱动的：看门狗、待机。

## 11. 操作规则

- **除了 `install.py run --write` / `install.py kernel --write` / `install.py restore` / `install.py web --write` / `kf_rescue.py apply`，不要用任何别的方式往盒子里写东西。** 每次写入之前先列出步骤、看清楚再确认；确认过一次不等于确认下一次。
- 往盒子里写的动作都先跑不带 `--write` 的那一遍。
- 盒子上的脚本出错时，先读原始控制台日志再改代码——每一个真实故障在那里都是一行。
- 盒子上的每一步写入之后都要从 eMMC 回读并比对。
- 改了 `install.py` / `ramboot.py` / `kf-install.sh` / `rootfs.sh` 之后，重跑演练和两个模拟器（不随仓库发布）；改了分发的镜像之后，对着**最后的**那个 squashfs 重跑它的容器测试。
- 包目录里的东西要以最后一次测试的那个镜像为准：重建过镜像就重新 `pack`，并把包里的 squashfs 哈希和测试记录里的对一遍。
- `pack` 会把 stage 改写成它那个 profile 的：演练、模拟器运行时不要跑它；做完之后 `install.py stage`（不带 profile）把 stage 恢复成完整版。
