# 12 刷机步骤：从原厂盒子到 Debian 13

这一篇是每一步的详细版；给用户的教程是仓库首页 `README.md`。所有步骤只在一台盒子上做过（四川版，硬件版本 `HG680-NYSXC-0N`），换一台盒子会怎样没有验证过，能预见到的缺口在第 4 节。

## 1. 总览

原厂盒子**第一次必须开壳接串口**：原厂系统的 adb 是关的，按住板上的键启动的是原厂自己的 recovery（只认厂商签名的升级包），USB 口没有可用的入口。把自己的救援系统写进 `recovery` 分区之后，以后全靠“按住板上的键上电 → 网页”，不再需要串口。

| # | 步骤 | 要串口吗 | 在这台盒子上 |
|---|---|---|---|
| 1 | 准备电脑，备齐构建要用的输入 | 不用 | 各项是陆续手工备的，没有从空目录照着做一遍 |
| 2 | 开壳，接串口，接网线 | 要 | 做过 |
| 3 | 进入 U-Boot | 要 | 做过 |
| 4 | 备份整块 eMMC | 要 | 做过 |
| 5 | 构建内核、根文件系统、救援镜像、刷机包 | 不用 | 做过 |
| 6 | 经串口装上 Debian（完整版），放好 ssh 公钥 | 要 | 做过 |
| 7 | 把救援镜像写进 `recovery` 分区 | 要 | 做过 |
| 8 | 按住板上的键上电，在救援网页里全新安装（精简版或图形版） | 不用 | 做过一次，装的是上一版精简镜像；图形版和现在的精简镜像没有装过 |
| 9 | 第一次登录，改密码，核对 | 不用 | 做过 |
| 10 | 之后：进救援系统、回原厂 | 不用（回原厂要） | 进救援系统做过；回原厂没有做过，只在容器里预演过 |

第 6、7 步是绕路。现在只有“盒子上已经有 Debian”的时候才能写救援镜像（第 4 节第 1 条），所以要先装一遍完整版，只为把救援镜像写进去，再从网页换精简版。补上这个工具缺口以后，第 3 步后面可以直接写救援镜像，第 6、7 步都省掉。

## 2. 需要什么，会失去什么

**硬件**

- 盒子：四川版 HG680-KF（`HG680-NYSXC-0N`，8 GB eMMC）。湖北版、云南版（`HG680-KF_HB`、`HG680-KF_YN`）没有试过；安装脚本只核对 eMMC 的容量（7,755,268,096 字节）。
- 3.3 V 的 USB 转串口，接主板上的串口：115200 8N1（内核控制台 `ttyAMA0`）。这台用的是 DAPLink 自带的串口。串口焊盘在主板上的位置文档里没有记录。
- 网线，盒子和电脑在同一条局域网。U-Boot 下载走 TFTP（UDP 6969），安装器下载走 HTTP（TCP 8000）。
- 主板上的恢复键（GPIO5_2）。它不是复位键，按住它不影响运行中的系统；按住它上电，U-Boot 启动 `recovery` 分区里的东西。不要按着遥控器的键上电，那是同一条路。

**电脑**（这台是 macOS）

- 系统自带的 `python3` 加 pyserial；Docker（这台用 OrbStack），构建在 linux/arm64 容器里进行。
- 工具不带地址的默认值：电脑的地址、U-Boot 下载时盒子的地址、装好之后盒子的地址，每条命令里都要给，见[首页的“地址”](../README.md#地址)。还带默认值的只有串口设备名（`--port`，照这台 Mac 的适配器写）和电脑的地址（macOS 上自动探测，`ipconfig getifaddr en1`；别的系统上，或网卡不叫 `en1` 时每次给 `--server-ip`；`uboot_dump.py`、`linux_dump.py` 的 `--server` 每次都要给）。

**会失去的**

- Android 系统，也就是 IPTV 机顶盒的功能。Debian 的根分区占原厂 system、cache、vendor、backup、private、cmcc、userdata 这七个分区的位置，kfboot 占 system 的前 64 MiB。要回原厂只能靠第 4 步的备份。

**不变的**

- 引导程序（`fastboot` 分区）一个字节不动；它没有任何锁（[01](01-硬件与启动链.md) 第 4 节）。
- 原厂前 17 个分区里只有两处会变：`recovery` 换成救援镜像（第 7 步），`bootargs` 里保存的环境在安装时改 `bootcmd`（原厂那条保留在 `stock_bootcmd` 里）。`deviceinfo` 等其余分区不动。

## 3. 步骤

每一步写的是：做什么、命令、做完的标志。往盒子里写的动作（第 6、7、8 步）都先有不写的空跑，空跑通过、步骤列清楚之后再写。

### 第 1 步：准备电脑

取得项目，装好 Python 和 pyserial。下面是构建才要的（Docker，以及 `work/` 下的输入），**用第 5 步现成镜像的人不需要，这些输入也都不在发布的仓库里**：

| 路径 | 内容 | 怎么来 |
|---|---|---|
| `work/mainline/repo/` | KD 仓库（HELPMEEADICE/HG680KD-Mainline）的克隆，提交 `9d3b1e3b` | `git clone` 后检出这个提交。`build.sh` 从这里取补丁、驱动和板级 dts，自己不下载 |
| `work/mainline/dl/` | `linux-7.3.6.tar.xz`、`busybox-1.37.0.tar.bz2`、`u-boot-2022.07.tar.gz` | 自己下载。u-boot 的源码包是用来编 U-Boot 环境工具 `fw_printenv` / `fw_setenv` 的（安装器改 `bootcmd` 用它），`build.sh` 缺了会自己编 |
| `work/mainline/vendor-fw/` | 蓝牙固件 `rtl8761btv_vat_fw`、`rtl8761btv_vat_config` | 在原厂 vendor 分区的 `/firmware/`，从第 4 步的备份里取，命令见第 4 步末尾。每个内核的 initramfs 里都有它，没有就构建不了 |
| `work/emmc-backup/` | 这台盒子自己的整盘备份 | 第 4 步。安装和救援工具的检查都读它（原厂的 `bootcmd`、原厂的 `recovery` 分区）；构建时编环境工具也要拿 `p_bootargs.bin` 做核对。所以要先备份、后构建 |
| `work/mainline/out/rootfs/ROOT_PASSWORD.txt` | 完整版的 root 密码 | 可以先不放：构建时生成一个并写进这个文件 |

### 第 2 步：开壳，接串口

断电，开壳，接串口和网线。串口只接收也要先确认没有别的程序占着：

```sh
lsof -t /dev/cu.usbmodemLU_2022_88881     # 必须什么都不输出（设备名换成自己的）
```

这台 Mac 上这个端口不是独占的，第二个程序照样能打开它。所有串口工具都认这个设备名，换适配器用 `--port`。

### 第 3 步：进入 U-Boot

`bootdelay=0`，上电或重启期间要每约 150 ms 发一次 Ctrl+C 才能停在 `fastboot#`。工具自己做这件事（断电重启的同时保持 Ctrl+C），手工做用：

```sh
python3 tools/uart.py capture --break 180 --log work/uart/boot.log
```

在 U-Boot 提示符下有三条规矩（[03](03-串口控制台与-U-Boot.md) 第 4 节）：

- 不发单独的回车，它会重复上一条命令。
- 不 `saveenv`。在提示符下改的环境只在内存里；安装器改保存的环境走的是另一条路（`fw_setenv`，只改那几个变量，写完回读）。
- 不碰 `otp_set*`、`otpwrite`、`otp_burn*`。

**第 6 步到第 7 步之间不要按住板上的键上电**：那时盘上已经是 Debian，`recovery` 分区里还是原厂镜像，原厂 recovery 很可能会把根分区的大半清掉（推断，没有实测；见 [05](05-升级-Recovery-与可刷系统.md)）。原厂盒子上按它启动的是自己的 recovery，无害；第 7 步之后按它启动的是救援系统。

### 第 4 步：备份整块 eMMC

这是原厂系统唯一的一份拷贝，以后回原厂、取蓝牙固件都靠它。两条路径互相印证（[02](02-eMMC-备份.md) 第 3 节），都不往 eMMC 写：

```sh
# 终端 1：U-Boot 上传要用的 TFTP 服务器
python3 tools/tftpsrv.py --root work/emmc-backup --allow 10.0.0.222 --port 6969    # --allow：只接受这个地址来的传输，就是下面两条命令里的 --ip

# 终端 2：先开工具，再给盒子断电、上电。U-Boot 的 mmc read + tftpput，引导分区和小分区
python3 tools/uboot_dump.py --out work/emmc-backup --server 10.0.0.199 --ip 10.0.0.222

# 大分区和 Android 会读写的分区：用盒子自己的内核起一个 root shell，dd | nc 走 TCP
python3 tools/linux_dump.py --out work/emmc-backup --server 10.0.0.199 --ip 10.0.0.222

# 校验
python3 tools/backup_manifest.py --out work/emmc-backup
```

做完的标志：`backup_manifest.py` 退出码 0，24 个分区加 boot0/boot1 都在。备好之后至少再存一份到别处，并且不要放进要发布的仓库。

注意：

- 备份尽量在盒子刚到手、原厂系统还没怎么启动过的时候做。cache、userdata 这几个分区 Android 每次启动都会写，晚做的备份和出厂状态差得更多。
- 转储用的 shell 可能在启动约 10 分钟后被看门狗复位，两个工具都会重新截住 U-Boot、从断的地方接着传。

然后从备份里取出蓝牙固件（第 1 步表里的 `work/mainline/vendor-fw/`），每个内核的 initramfs 里都有它，没有就编译不了。用 e2fsprogs 的 `debugfs`（macOS 上 `brew install e2fsprogs`，程序在 `/opt/homebrew/opt/e2fsprogs/sbin/`）：

```sh
mkdir -p work/mainline/vendor-fw
debugfs -R "dump /firmware/rtl8761btv_vat_fw work/mainline/vendor-fw/rtl8761btv_vat_fw" work/emmc-backup/p_vendor.bin
debugfs -R "dump /firmware/rtl8761btv_vat_config work/mainline/vendor-fw/rtl8761btv_vat_config" work/emmc-backup/p_vendor.bin
ls -l work/mainline/vendor-fw        # 65,988 字节和 110 字节
```

这台盒子的 vendor 镜像里两个文件在 `/firmware/`，`/etc/firmware/` 是空的。另一台盒子的位置如果不同，用 `debugfs -R "ls /firmware" work/emmc-backup/p_vendor.bin` 或 `ls /etc/firmware` 找到文件名再导出。

### 第 5 步：构建

全部在容器里跑，`run.sh` 第一次会自己构建容器的镜像。

```sh
# 内核，六个变体（增量约 1 分钟一个；构建是确定性的）
for v in ram debian installer final rescue probe; do VARIANT=$v JOBS=10 bash tools/mainline/run.sh; done

# 根文件系统（完整版）和它的清单——第 6 步的安装器系统就是它
bash tools/mainline/run.sh rootfs.sh
bash tools/mainline/run.sh manifest.sh
python3 tools/mainline/install.py stage
python3 tools/mainline/install.py check

# 救援镜像（BusyBox + 网页），写进 recovery 分区用的
bash tools/mainline/run.sh kf_rescue_build.sh
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 check        # 盒子上还没有 Debian 时，后半段会报 ssh 不通、退出码 1，前半段的镜像信息仍可看

# 精简版和图形版（分发的两个）和刷机包；rootfs.sh 最后自己调 manifest.sh
KF_PROFILE=slim bash tools/mainline/run.sh rootfs.sh
python3 tools/mainline/install.py --profile slim stage
python3 tools/mainline/install.py --profile slim check
python3 tools/mainline/install.py --profile slim pack work/mainline/out/release/<包目录>
KF_PROFILE=desktop bash tools/mainline/run.sh rootfs.sh
python3 tools/mainline/install.py --profile desktop stage
python3 tools/mainline/install.py --profile desktop check
python3 tools/mainline/install.py --profile desktop pack work/mainline/out/release/<包目录>
python3 tools/mainline/install.py stage            # 把 stage 恢复成完整版（stage 会被上面几步改写）

# 包的校验
(cd work/mainline/out/release/<包目录> && shasum -c SHA256SUMS)
```

做完的标志：三个 `install.py check` 都通过，`shasum -c` 每一行 OK，每个刷机包目录里有八个文件（`SHA256SUMS-install`、`uImage-final`、`rootfs.squashfs`、`rootfs.sha256`、`kf-install.sh`、`PACKAGES.txt`、`README.md`、`SHA256SUMS`）。

要分发的话，打包之前对着**最后的**镜像跑一遍测试（都在容器里，不碰盒子；验证脚本不在这个仓库里）。它们和 `pack` 共用 stage，要一个接一个跑。

**用现成的镜像，不构建。** 编译好的镜像放在 GitHub Releases 上（仓库的单个文件上限 100 MiB，图形版的包 606 MB）。三个文件：精简版刷机包、图形版刷机包，和一个刷机套件（安装器镜像、完整版的根文件系统连同密码文件、救援镜像，以及它们的清单）；套件解压到 `work/`，就是工具找它们的地方。文件名、校验值和用法在仓库的 `img/README.md`。用套件的人不需要 Docker、KD 仓库、源码包和蓝牙固件；第 4 步不能省，工具的检查读 `work/emmc-backup`。

- 套件里的安装器镜像不带电脑的地址：第 6 步运行时工具把这台电脑的地址填进去，用套件的电脑可以是任何地址。
- 完整版的 root 密码是公开的默认密码，不强制修改，第 8 步换系统时才换掉。
- **套件只验证到工具这一层**：解压到一个只含仓库的 `tools/` 和备份的空目录里，`install.py stage`、`check` 的输出与自己构建出来的相同，`kf_rescue.py` 里不碰盒子的检查通过。没有上过盒子。

### 第 6 步：经串口装上 Debian（完整版）

原厂系统没有 adb 也没有 Debian，让工具持续发 Ctrl+C，这期间给盒子断电再上电：

```sh
python3 tools/mainline/install.py --box-ip 10.0.0.222 --power-cycle 60 run            # 空跑：网络启动安装器、只读检查，什么都不写，最后回 Android
python3 tools/mainline/install.py --box-ip 10.0.0.222 --power-cycle 60 run --write    # 再来一遍，这次写
```

`--write` 做的事（`kf-install.sh`，[07](07-主线内核与-Debian13.md) 第 5 节）：检查 → 在不用的 dfx 分区上做写测试 → 把内核写进 kfboot 并回读（**从这一步起原厂 Android 不能再启动**）→ 在根分区上建 ext4、复制、按清单逐个核对从 eMMC 读回的文件 → 调整 fstab、主机密钥等 → 改 `bootcmd` → 重启进 Debian。任何一步检查不过就停在该步之前。

做完的标志：工具打印 `Done: Debian runs from the eMMC, writable`，并给出系统状态和 `max_segment_size`（应当是 4096）。盒子的地址由 DHCP 分配，root 密码是 `work/mainline/out/rootfs/ROOT_PASSWORD.txt` 里的。

然后放好电脑的 ssh 公钥，第 7 步的工具经 ssh（只用密钥）向盒子核对分区表：

```sh
ssh-copy-id -i <电脑上的公钥文件> root@<盒子的地址>     # 密码同上
ssh -o BatchMode=yes root@<盒子的地址> 'uname -r'       # 不问密码就通了
```

这一步装的是完整版，不是精简版：串口安装这条路不支持精简版（第 4 节第 2 条）。它只是为了让第 7 步能做。

### 第 7 步：把救援镜像写进 `recovery` 分区

从 Debian 的串口控制台登录、重启、截住 U-Boot，TFTP 把镜像送进内存，`mmc write` 写到块 `0x1800`，两种方式回读比对。之后每次上电，按住板上的键，U-Boot 启动的就是救援系统。

```sh
python3 tools/mainline/kf-serial-test.py --box root@10.0.0.100       # 串口两个方向都通才继续（退出码 0）
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 check
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 --box-ip 10.0.0.222 apply --dry-run
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 --box-ip 10.0.0.222 apply
```

换过一个新构建的镜像时，先让它从内存启动一次、对着内存盘演练（不写 eMMC），再写入：

```sh
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 --box-ip 10.0.0.222 test     # TFTP 启动新镜像、把网页指向内存盘跑演练
```

做完的标志：`apply` 打印 `read back from the eMMC … identical`，随后 `Debian is back from the eMMC`；再跑一次 `check`，说分区里是这个镜像。`revert` 可以把原厂的 recovery 写回去。**现在构建的救援镜像（页面上 `KF-RESCUE 2026-12-10 …` 或更晚）还没有在盒子上启动过**；装不了图形版的是它的前一版（[05](05-升级-Recovery-与可刷系统.md)）。

按住键上电进救援系统也在这一步之后验一次：断电，按住板上的键，上电，过几秒再松开（U-Boot 在上电开头读它一次），网页在 `http://<盒子的地址>/`。

### 第 8 步：在救援网页里全新安装（精简版或图形版）

这一步起不需要串口。

1. 断电，按住板上的键，上电，过几秒再松开。盒子的地址由 DHCP 分配；网络上没有 DHCP 服务器时（比如电脑直接接盒子）是 `192.168.99.1`，电脑设成 `192.168.99.x`，这条备用地址的路只在容器里验过。
2. 电脑上打开 `http://<盒子的地址>/`。救援网页和它的命令行是 root 权限、不要密码，不要把它接到不可信的网络上。
3. “系统”页下方的“全新安装 Debian 13”，两种方式二选一：浏览器上传刷机包里的五个文件（`SHA256SUMS-install`、`uImage-final`、`rootfs.squashfs`、`rootfs.sha256`、`kf-install.sh`）；或者电脑在一个目录里起 HTTP 服务（`python3 -m http.server 8000`），地址填 `http://<电脑的地址>:8000`。
4. “下一步”，勾选“已知悉”，“开始安装”，等日志走完（精简版的任务约半分钟；图形版要几分钟）。想自己先定好密码，就在重启之前在“系统”页里以读写方式挂载根分区、改密码、卸载。
5. 点“重启设备”。

装**图形版**是同样的步骤，五个文件来自图形版的包。它要求 `recovery` 分区里的救援系统是 **2026-12-10 或之后构建**的（页面上“救援系统”一栏的日期）：旧的单个文件上限 256 MiB，而图形版的 squashfs 有 597,630,976 字节，页面会拒绝。

从电脑上是一条命令，它自己起 HTTP 服务、让页面开始任务、读回 eMMC、重启：盒子先在救援系统里，然后

```sh
python3 tools/mainline/install.py web --profile slim --rescue-ip 10.0.0.100        # 只检查
python3 tools/mainline/install.py web --profile slim --rescue-ip 10.0.0.100 --write
```

`--profile desktop` 是图形版。这一步清空的是第 6 步装上的根分区，换成一个全新的精简系统或图形版。**现在的精简镜像和图形版都还没有在盒子上装过**（装过一次的是前一版精简镜像）。

### 第 9 步：第一次登录

- ssh：`ssh root@<盒子的地址>`，输入默认密码（写在刷机包的 `README.md` 里），再输入两遍新密码。电脑之前连过这台盒子的话先 `ssh-keygen -R <地址>`。
- 串口或接显示器的控制台：默认密码，然后是当前密码和两遍新密码。
- 图形版的登录界面：输入 `root` 和默认密码、回车；出现 `Changing password for root.`、密码框清空后，再输一遍默认密码（它要的是当前密码，界面上没写明），然后两遍新密码。任何一步错都是 `Your password is incorrect. Please try again.`，密码没变，重新输入默认密码。文字控制台是 `Ctrl+Alt+F1`。

改过一次之后不再提醒。核对：

```sh
systemctl is-system-running                      # running
systemctl --failed --no-legend                   # 没有输出
cat /sys/block/mmcblk0/queue/max_segment_size    # 4096（带 eMMC 修复的内核）
sha256sum /boot/uImage                           # 等于刷机包里 uImage-final 的哈希
```

装好之后可以合上外壳。日常注意：不要用 `poweroff` 或 `halt`（固件不支持，会停在最后一行，直接拔电是安全的），重启用 `reboot`；精简版里遥控器没有配置，图形版带了键表（开机自动加载，还没有在盒子上验证过）；网口是 100M。

### 第 10 步：之后

- **进救援系统**：任何时候断电、按住板上的键上电。网页能刷内核和根分区、全新安装、挂载根分区改密码、导出 19 个分区的备份、查看和修复 U-Boot 环境、命令行。
- **换内核、重装**：都在救援网页里做，不需要串口。
- **回原厂**：`python3 tools/mainline/install.py --box-ip 10.0.0.222 --power-cycle 60 restore --yes`，网络启动另一个内存系统，把 `work/emmc-backup` 写回去。这一条要串口，也要第 4 步的备份。

## 4. 原厂新机器会遇到的缺口

都还没有验证过，按遇到的先后排：

1. **写救援镜像的工具要求盒子上已经有 Debian。** `kf_rescue.py apply` 的第一道闸经 ssh 问运行中的 Debian 分区表，写完之后还要登录 Debian；`check` 的后半段同样。原厂系统没有 ssh，所以在第 3 步之后用不了。这是第 6、7 步绕路的原因。补的办法是让它在没有 Debian 时改用原厂分区表（`recovery` 在块 `0x1800`，两种布局的前 17 个分区相同），或者先经串口手工做一次（TFTP 送进内存、`mmc write`、`mmc read` 回读比 crc32）。
2. **串口安装只能装完整版。** `install.py run` 不接受 `--profile slim`，精简版只能经救援网页装。
3. **按键上电和网页安装都没有在“原厂布局的盘”上试过。** 按键这条路和网页全新安装各自在这台盒子上验过，但那时盘上都已经是 Debian 的布局；合在一起（原厂盘 → 按键 → 网页安装）没有做过。
4. **现在要分发的精简镜像、图形版、新内核（`bf1776a8…`）和新救援镜像（`2b49c1b5…`）都没有在真盒子上启动过**（[07](07-主线内核与-Debian13.md) 第 6 节）。这台盒子上装的是前一版精简镜像和与它配套的那一版内核；之后的差别是：默认密码和强制改密、`kf-mac`、内核少三个用不到的网卡驱动、板级文件不带网口地址、救援系统的两处修正。这些只在容器、演练和模拟器里验过，图形版的桌面（显示器、键鼠、声音、遥控器）一次都没有在盒子上跑过。有盒子可用时先做 [07](07-主线内核与-Debian13.md) 第 6 节列的四步。
5. **从空目录照着发布的仓库构建没有试过。** 第 1 步表里的五项在这台 Mac 上是手工备的。
6. **别的系统上的默认值**：命令里的地址要换成自己的；还照这台 Mac 写的只有串口设备名（`--port`）和探测电脑地址的 `ipconfig`，别的系统上要给 `--port`、`--server-ip`。
7. **串口焊盘在主板上的位置没有记录。**
8. **网口地址“每台盒子取自己的”没有在盒子上验过**：板级 dts 不再带地址；分发的两个镜像用 `kf-mac` 在每次启动时读 `deviceinfo` 分区设到 eth0 上。没有这一步的系统（完整版镜像、从内存启动的 debian / installer 测试系统）在这颗内核下网口是随机地址，DHCP 拿到的不一定是平时的那个（[07](07-主线内核与-Debian13.md) 第 2 节“其他要点”）。
9. **救援系统没有 DHCP 服务器时的备用地址** `192.168.99.1` 只在容器里验过。
10. **救援镜像的闸认的是“这台盒子备份里的原厂 recovery”。** 另一台盒子的原厂 recovery 如果是另一个版本，`apply` 会拒绝写，所以每台盒子都得先做第 4 步，把备份放进 `work/emmc-backup`。
11. **用 Releases 的刷机套件从第 6 步走下去没有试过。** 套件验证到工具这一层（第 5 步），它装的仍是第 4 条说的那一套没有上过盒子的镜像。
12. **安装器镜像不带电脑的地址，没有在盒子上验过。** 镜像编译时放的是一个占位地址，第 6 步运行时工具把这台电脑的地址填进它暂存的那一份。填的位置核对过（就是编译时放地址的那两处），填的过程只在模拟器里验过。

## 5. 出问题时

([05](05-升级-Recovery-与可刷系统.md) “刷不死的层级”)

| 坏了什么 | 怎么回来 |
|---|---|
| 根分区 | 按住板上的键上电进救援系统，重装 |
| kfboot 里的内核 | 同上（U-Boot 查按键在 `bootcmd` 之前） |
| `recovery` 分区里的救援镜像 | 要串口加 TFTP |
| 引导程序或 `bootargs` 分区 | 只剩 BootROM 的 USB 模式（开壳短接 R61），没有验证过 |
| `baseparam`、`deviceinfo` 一带 | 无法恢复，所以规则里绝不写 `deviceinfo` |

第 6 步写入之后如果安装中途停下：在“原厂 Android 不能再启动”那一句之前停的，盒子重启回原厂，什么都没坏；在那之后停的，工具会把安装器系统留在内存里等着，照它的提示从停的地方接着做，或者 `install.py restore`。

## 6. 可选

- **开机画面**：换成自己的图（`tools/logo.py make`，`tools/logo_flash.py apply`，见 [09](09-开机画面.md)）。
- **adb 补丁**：只是研究原厂系统时用的，刷 Debian 用不到（那些工具不随仓库发布）。
