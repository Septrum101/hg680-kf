# HG680-KF 刷 Debian 13

烽火 HG680-KF 机顶盒（海思 Hi3798MV320）刷入 Debian 13 的完整流程：编译内核和系统、备份原厂固件、刷写，以及之后的救援和恢复。内核是主线 Linux 7.3.6 加上 [HG680KD-Mainline](https://github.com/HELPMEEADICE/HG680KD-Mainline) 的补丁、驱动和板级设备树（KD 和 KF 是同一颗 SoC），系统是 Debian 13（arm64）。

最后装上去的是两种系统之一，都在救援网页里装：

| | 精简版 | 图形版 |
|---|---|---|
| 界面 | 字符界面，ssh 登录 | Xfce 桌面，LightDM 登录界面 |
| 大小 | 约 54 MB，150 个包 | 约 598 MB，800 个包 |
| 遥控器 | 没有键表 | 带原厂七种遥控器的键表 |
| 另有 | — | fcitx5 拼音、Firefox ESR、PulseAudio |

两种系统的内核里都有两个 USB 插座、100M 网口、前面板指示灯、HDMI（含声音）、红外接收和 CEC 的驱动；都不带蓝牙和视频硬解的用户态。

## 先读这几件事

- **只在一台盒子上做过。** 四川版 HG680-KF（硬件版本 `HG680-NYSXC-0N`，8 GB eMMC）。湖北版、云南版没有试过，安装脚本只核对 eMMC 的容量。
- **现在这一套镜像没有在真盒子上启动过。** 2026-12-10 重新编译的内核、精简版、图形版和救援镜像只在容器、演练和模拟器里验证过；那台盒子上跑过的是它们的上一版。之后改了五处：默认密码和第一次登录强制改密、每台盒子启动时取自己的网口地址、内核去掉三个用不到的网卡驱动、救援系统的两处修正、安装器镜像不带电脑的地址（2026-12-11 重编）。
- **一台原厂的新盒子照着本页从头走到尾，没有试过。** 各个步骤在开发时分别做过，连起来没有。能预见到的缺口在 [docs/12 第 4 节](docs/12-刷机步骤-从原厂盒子到-Debian13.md#4-原厂新机器会遇到的缺口)。
- **工具不带任何地址的默认值。** 每条命令里的地址都要给，缺了工具就停。本页的命令写的是作者的（电脑 `10.0.0.199`，盒子下载时 `10.0.0.222`，装好之后 `10.0.0.100`），换成你的，见[地址](#地址)。
- **编译好的镜像在 [Releases](../../releases)，不在仓库里。** 两个刷机包和一个刷机套件，清单和校验值在 [img/](img/README.md)。不想编译的在第 5 步直接用它们，不用 Docker；第 4 步的备份仍然不能省。
- **刷写有风险。** 第一次必须开壳接串口。备份做好之前什么都不要写；引导程序、`bootargs`、`baseparam`、`deviceinfo` 坏了，没有验证过的办法恢复（见[出问题时](#出问题时)）。

## 需要什么

**硬件**

- 四川版 HG680-KF。
- 3.3 V 的 USB 转串口（TTL），接主板上的串口：115200 8N1。只接 GND、TX、RX，不接 VCC。串口焊盘在主板上的位置没有记录。
- 网线。盒子和电脑在同一条局域网；引导程序下载走 TFTP（UDP 6969），安装器下载走 HTTP（TCP 8000），电脑的防火墙要放行这两个端口。
- 主板上的恢复键。它不是复位键，按住它不影响运行中的系统；按住它上电，引导程序启动 `recovery` 分区里的系统。不要按着遥控器的键上电，那是同一条路。

**电脑**

- `python3`（开发时用的是 3.9）加 pyserial 3.5，`git`，`ssh` 和 `ssh-copy-id`。
- 自己编译才要：Docker，能跑 linux/arm64 容器。编译在容器里原生进行，Apple 芯片的 Mac 和 arm64 的 Linux 直接可用，x86 机器上要靠模拟，没有试过；编译时要上网，下载容器的基础镜像和 Debian 的软件包。
- 自己编译才要：e2fsprogs 的 `debugfs`，从备份里取蓝牙固件用。Linux 一般自带；macOS 用 `brew install e2fsprogs`，程序在 `/opt/homebrew/opt/e2fsprogs/sbin/`，不在 PATH 里。

**会失去的**：原厂 Android，也就是 IPTV 机顶盒的功能。Debian 的根分区占用原厂 system、cache、vendor、backup、private、cmcc、userdata 这七个分区的位置。要回原厂只能靠第 4 步的备份。

**不变的**：引导程序（`fastboot` 分区）一个字节不动。原厂前 17 个分区里只有两处会变——`recovery` 换成救援镜像（第 7 步），`bootargs` 里的 `bootcmd` 改成启动 Debian（原厂那条保留为 `stock_bootcmd`）。其余分区不动。

**仓库里有什么**

| 路径 | 内容 |
|---|---|
| `tools/` | 备份、串口、开机画面的工具 |
| `tools/mainline/` | 内核和系统的构建脚本、安装器、救援系统 |
| `docs/` | 每个专题的详细文档：只写结论，并注明哪些在盒子上验证过、哪些没有 |
| `LICENSE` | 许可证全文（GNU AGPL 第 3 版）；哪些文件不在其列见[许可](#许可) |
| `img/` | 现成镜像的清单和校验值；镜像本身在 [Releases](../../releases) |
| `work/` | 不在仓库里。放备份，以及自己编译时的输入和产物 |

## 地址

工具不带任何地址的默认值：命令里写的地址每次都要给，缺了工具就停下，说明缺哪个。本页的命令写的是下面三个地址，换成你的。

| 命令里写的 | 是什么 | 怎么定 |
|---|---|---|
| `10.0.0.199` | 这台电脑在局域网里的地址 | 电脑自己的。macOS 上 `ipconfig getifaddr en1` 能看到，网卡不叫 `en1` 的换成相应的名字；Linux 上是 `ip -4 addr`。工具默认自己探测，探测不到或不对时用 `--server-ip` 给（`uboot_dump.py`、`linux_dump.py` 是 `--server`，每次都要给） |
| `10.0.0.222` | 盒子下载时用的地址：工具在 U-Boot 里临时设的，不保存 | 和电脑同一网段、没人用的一个地址 |
| `10.0.0.100` | 盒子装好 Debian 之后的地址，也是救援系统的地址，都由 DHCP 分配 | 在路由器上给盒子固定一个；不固定的话，每次到路由器上查它拿到的是哪个。经 ssh 登录写成 `root@10.0.0.100` |

镜像里不带电脑的地址：套件里的安装器镜像编译时放的是一个占位地址，第 6 步运行时工具把这台电脑的地址填进它暂存的那一份，用现成镜像的也是这样。

## 流程

| 步骤 | 做什么 | 串口 |
|---|---|---|
| [1](#第-1-步准备电脑备齐软件) | 准备电脑；自己编译的再备齐源码 | 不用 |
| [2](#第-2-步开壳接串口和网线) | 开壳，接串口和网线 | 要 |
| [3](#第-3-步停在-u-boot) | 停在 U-Boot | 要 |
| [4](#第-4-步备份整块-emmc) | 备份整块 eMMC | 要 |
| [5](#第-5-步镜像用现成的或者编译) | 镜像：用现成的，或者自己编译 | 不用 |
| [6](#第-6-步经串口装上-debian) | 经串口装上 Debian（完整版） | 要 |
| [7](#第-7-步写入救援系统) | 把救援镜像写进 `recovery` 分区 | 要 |
| [8](#第-8-步在救援网页里全新安装) | 按住恢复键上电，在救援网页里全新安装 | 不用 |
| [9](#第-9-步第一次登录) | 第一次登录，改密码，核对 | 不用 |
| [10](#第-10-步之后) | 之后：进救援系统，回原厂 | 回原厂要 |

第 6、7 步是绕路。写救援镜像的工具要求盒子上已经有 Debian（它经 ssh 向盒子核对分区表），而原厂系统没有 ssh；所以要先经串口装一遍完整版——开发用的系统——只为把救援镜像写进去，再从网页换成精简版或图形版。救援镜像写好之后不再需要串口。

## 第 1 步：准备电脑，备齐软件

```sh
git clone https://github.com/Septrum101/hg680-kf.git && cd hg680-kf     # 或者下载压缩包后解压
python3 -m pip install --user pyserial           # macOS 自带的 python3
```

下面的命令都在项目根目录运行。用现成镜像的人到这里就够了，直接去第 2 步。自己编译的人再确认 Docker 能跑 linux/arm64 容器（`docker run --rm --platform linux/arm64 hello-world`），并备齐下面的输入——它们都不在仓库里，放进 `work/`：

| 路径 | 内容 | 怎么来 |
|---|---|---|
| `work/mainline/repo/` | KD 仓库的克隆，提交 `9d3b1e3b` | `build.sh` 从这里取补丁、驱动和板级设备树，自己不下载 |
| `work/mainline/dl/` | `linux-7.3.6.tar.xz`、`busybox-1.37.0.tar.bz2`、`u-boot-2022.07.tar.gz` | 分别从 kernel.org、busybox.net、ftp.denx.de 下载 |
| `work/mainline/vendor-fw/` | 蓝牙固件 `rtl8761btv_vat_fw`、`rtl8761btv_vat_config` | 从自己盒子的备份里取，第 4 步末尾 |
| `work/emmc-backup/` | 这台盒子自己的整盘备份 | 第 4 步。安装和救援工具的检查都读它，所以先备份、后编译 |
| `work/mainline/out/rootfs/ROOT_PASSWORD.txt` | 完整版（第 6 步装的）的 root 密码 | 可以不放：编译时生成一个并写进这个文件 |

```sh
mkdir -p work/mainline/dl
git clone https://github.com/HELPMEEADICE/HG680KD-Mainline work/mainline/repo
git -C work/mainline/repo checkout 9d3b1e3b
```

三个源码包的 SHA-256（作者用的那一份）：

| 文件 | SHA-256 |
|---|---|
| `linux-7.3.6.tar.xz` | `8183d475a76a0faffa92d6cd500af421f589dfd0300a0f1060bb875e11d45723` |
| `busybox-1.37.0.tar.bz2` | `3311dff32e746499f4df0d5df04d7eb396382d7e108bb9250e7b519b837043a4` |
| `u-boot-2022.07.tar.gz` | `1730dea306c016348efe641d812d4974745be3910af4769aecef740de549c81b` |

## 第 2 步：开壳，接串口和网线

断电，开壳，接上串口和网线。这个端口在 macOS 上不是独占的，别的程序开着它也能再打开，所以每次用串口之前先确认没有人占用：

```sh
lsof -t /dev/cu.usbmodemLU_2022_88881     # 必须什么都不输出；设备名换成自己的
```

## 第 3 步：停在 U-Boot

原厂的环境是 `bootdelay=0`，上电或重启期间要不停地发 Ctrl+C 才能停在 `fastboot#`。工具来做这件事：

```sh
mkdir -p work/uart
python3 tools/uart.py capture --break 180 --log work/uart/boot.log
```

命令开始后给盒子断电再上电。屏幕上出现 `fastboot#` 就是停住了；串口的全部输出同时记在日志里。

在 U-Boot 的提示符下有三条规矩（[docs/03](docs/03-串口控制台与-U-Boot.md) 第 4 节）：

- 不发单独的回车，它会重复上一条命令。
- 不 `saveenv`。安装器改环境走的是另一条路（`fw_setenv`，只改那几个变量，写完回读）。
- 不碰 `otp_set*`、`otpwrite`、`otp_burn*`。

**第 6 步到第 7 步之间不要按住恢复键上电。** 那时盘上已经是 Debian，`recovery` 分区里还是原厂镜像，原厂 recovery 很可能会把根分区的大半清掉（推断，没有实测）。原厂状态下按它启动的是自己的 recovery，无害；第 7 步之后启动的是救援系统。

## 第 4 步：备份整块 eMMC

这是原厂系统唯一的一份拷贝，以后回原厂、取蓝牙固件都靠它。两条路径互相印证（[docs/02](docs/02-eMMC-备份.md) 第 3 节），都不往 eMMC 写：

```sh
# 终端 1：引导程序上传要用的 TFTP 服务器
python3 tools/tftpsrv.py --root work/emmc-backup --allow 10.0.0.222 --port 6969    # --allow：只接受这个地址来的传输，就是下面两条命令里的 --ip

# 终端 2：先开工具，再给盒子断电、上电。U-Boot 的 mmc read + tftpput：引导分区和小分区
python3 tools/uboot_dump.py --out work/emmc-backup --server 10.0.0.199 --ip 10.0.0.222

# 大分区和 Android 会读写的分区：用盒子自己的内核起一个 root shell，dd | nc 走 TCP
python3 tools/linux_dump.py --out work/emmc-backup --server 10.0.0.199 --ip 10.0.0.222

# 校验
python3 tools/backup_manifest.py --out work/emmc-backup
```

做完的标志：`backup_manifest.py` 退出码 0，24 个分区加 boot0/boot1 都在，共约 7.3 GB。至少再存一份到别处；里面有这台盒子自己的标识和 IPTV 账号，不要分发。

注意：

- 备份尽量在盒子刚到手、原厂系统还没怎么启动过的时候做：cache、userdata 这几个分区 Android 每次启动都会写。
- 转储用的 shell 可能在启动约 10 分钟后被看门狗复位，两个工具都会重新截住 U-Boot、从断的地方接着传。
- `linux_dump.py` 运行时不要动 `work/emmc-backup/`。

自己编译的人再做一件事：从备份里取出蓝牙固件——每个内核的 initramfs 里都有它，没有就编译不了（用现成镜像的不用）：

```sh
mkdir -p work/mainline/vendor-fw
debugfs -R "dump /firmware/rtl8761btv_vat_fw work/mainline/vendor-fw/rtl8761btv_vat_fw" work/emmc-backup/p_vendor.bin
debugfs -R "dump /firmware/rtl8761btv_vat_config work/mainline/vendor-fw/rtl8761btv_vat_config" work/emmc-backup/p_vendor.bin
ls -l work/mainline/vendor-fw        # 65,988 字节和 110 字节
```

这是作者那台盒子的 vendor 镜像里的位置。另一台盒子的如果不同，用 `debugfs -R "ls /firmware" work/emmc-backup/p_vendor.bin`（或者 `ls /etc/firmware`）找到这两个文件名再导出。

## 第 5 步：镜像，用现成的或者编译

两条路通到同一个地方：`work/mainline/out/` 里放着工具要用的镜像，`install.py check` 通过。用现成的不用编译，也不用 Docker。

### 用现成的镜像

从 [Releases](../../releases) 下载刷机套件、精简版刷机包和图形版刷机包（文件名和校验值见 [img/README.md](img/README.md)）。

```sh
# 校验：三个文件和仓库里的 img/SHA256SUMS 放在同一个目录里
shasum -a 256 -c SHA256SUMS                      # Linux 上是 sha256sum -c

# 在项目根目录：套件解压到 work/（用 tar，它保留文件的时间），让工具检查
mkdir -p work
tar -xzf <下载目录>/kf-flash-kit-<日期>.tar.gz -C work
python3 tools/mainline/install.py stage
python3 tools/mainline/install.py check

# 刷机包解压出来，第 8 步用
mkdir -p work/release
tar -xzf <下载目录>/kf-debian13-<slim 或 desktop>-<日期>.tar.gz -C work/release
```

做完的标志：`install.py check` 通过，输出和下面自己编译的一样。套件里是第 6、7 步要用的三样——安装器系统、完整版的根文件系统（连同它的密码文件）、救援镜像。

用现成镜像的要知道一件事：

- **完整版的 root 密码就是公开的默认密码**（写在刷机包的 `README.md` 里），而且不强制修改。装好完整版后接着做第 7、8 步，把它换掉。要在这里停下，先在盒子上用 `passwd` 改掉，再把新密码写进 `work/mainline/out/rootfs/ROOT_PASSWORD.txt`——第 7 步的工具靠这个文件登录。

### 自己编译

全部在容器里跑，`run.sh` 第一次会自己构建容器的镜像。

```sh
# 内核：六个变体
for v in ram debian installer final rescue probe; do VARIANT=$v JOBS=10 bash tools/mainline/run.sh; done

# 根文件系统（完整版）和它的清单
bash tools/mainline/run.sh rootfs.sh
bash tools/mainline/run.sh manifest.sh
python3 tools/mainline/install.py stage
python3 tools/mainline/install.py check

# 救援镜像：BusyBox 加网页
bash tools/mainline/run.sh kf_rescue_build.sh
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 check

# 精简版和图形版，各自的刷机包
KF_PROFILE=slim bash tools/mainline/run.sh rootfs.sh
python3 tools/mainline/install.py --profile slim stage
python3 tools/mainline/install.py --profile slim check
python3 tools/mainline/install.py --profile slim pack
KF_PROFILE=desktop bash tools/mainline/run.sh rootfs.sh
python3 tools/mainline/install.py --profile desktop stage
python3 tools/mainline/install.py --profile desktop check
python3 tools/mainline/install.py --profile desktop pack
python3 tools/mainline/install.py stage            # 把 stage 恢复成完整版，第 6 步要用

# 校验两个包
(cd work/mainline/out/release/kf-debian13-slim-<日期> && shasum -c SHA256SUMS)
(cd work/mainline/out/release/kf-debian13-desktop-<日期> && shasum -c SHA256SUMS)
```

- `JOBS=` 是并行编译数，按电脑的核心数设。内核的构建是确定性的，六个变体增量约 1 分钟一个，第一次要编译整棵树，久一些。六个变体里 `installer` 是第 6 步的安装器系统，`final` 是装到盒子上的内核，`rescue` 是回原厂时用的内存系统，其余三个（`ram`、`debian`、`probe`）是测试和排错用的（[docs/07](docs/07-主线内核与-Debian13.md) 第 2 节）。
- `MIRROR=` 换根文件系统用的 Debian 镜像站，默认是清华镜像站。
- 安装器镜像（`debian`、`installer` 两个变体）不带电脑的地址：编译时命令行里放的是一个占位地址，第 6 步运行时工具把这台电脑的地址填进它暂存的那一份。编译不用给地址，编好的镜像在任何网络都能用。
- 这些命令改写同一个暂存目录（`work/mainline/stage`），要按上面的顺序一条接一条跑，不要并行。

做完的标志：

- 三个 `install.py check` 都通过（退出码 0）。
- `kf_rescue.py check` 打印出镜像的信息。这时盒子上还没有 Debian，它的后半段会报 ssh 不通、退出码 1，是正常的。
- 两个刷机包目录里各有八个文件，`shasum -c` 每一行都是 `OK`。

刷机包在 `work/mainline/out/release/kf-debian13-<slim 或 desktop>-<日期>/`：

| 文件 | 用途 |
|---|---|
| `SHA256SUMS-install`、`uImage-final`、`rootfs.squashfs`、`rootfs.sha256`、`kf-install.sh` | 救援网页“全新安装”要的五个文件 |
| `PACKAGES.txt` | 软件包清单 |
| `README.md` | 给收到包的人的说明，默认密码写在这里 |
| `SHA256SUMS` | 整个包的校验 |

## 第 6 步：经串口装上 Debian

原厂系统没有 adb，也没有别的不开壳的入口。让工具在串口上持续发 Ctrl+C，这期间给盒子断电再上电；工具截住 U-Boot，经 TFTP 把安装器系统下载进内存启动。先空跑：

```sh
python3 tools/mainline/install.py --box-ip 10.0.0.222 --power-cycle 60 run
```

空跑只做只读检查，什么都不写，最后回到 Android。空跑的输出里没有问题之后再写入：

```sh
python3 tools/mainline/install.py --box-ip 10.0.0.222 --power-cycle 60 run --write
```

`--write` 按顺序做（[docs/07](docs/07-主线内核与-Debian13.md) 第 5 节）：检查 → 在不用的 dfx 分区上做写测试 → 把内核写进 kfboot 并回读（**从这一步起原厂 Android 不能再启动**）→ 在根分区上建 ext4、复制、按清单逐个核对从 eMMC 读回的文件 → 调整 fstab、主机密钥等 → 改 `bootcmd` → 重启进 Debian。任何一步检查不过就停在该步之前。

做完的标志：工具打印 `Done: Debian runs from the eMMC, writable`，并给出系统状态和 `max_segment_size`（应当是 4096）。如果那一行的末尾是 `READ-ONLY`，系统不可写，按日志查清之前不要进第 7 步。

盒子的地址由 DHCP 分配，root 密码在 `work/mainline/out/rootfs/ROOT_PASSWORD.txt` 里。然后放好电脑的 ssh 公钥——第 7 步的工具经 ssh（只用密钥）向盒子核对分区表：

```sh
ssh-copy-id -i ~/.ssh/id_ed25519.pub root@<盒子的地址>     # 公钥文件换成自己的
ssh -o BatchMode=yes root@<盒子的地址> 'uname -r'       # 不问密码就通了
```

## 第 7 步：写入救援系统

救援系统是一个带网页的 BusyBox 系统，写进 `recovery` 分区。之后按住恢复键上电，引导程序启动的就是它。工具从 Debian 的串口控制台登录、重启、截住 U-Boot，TFTP 把镜像送进内存，`mmc write` 写到分区，再用两种方式回读比对。

```sh
python3 tools/mainline/kf-serial-test.py --box root@10.0.0.100       # 串口两个方向都通才继续（退出码 0）
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 --box-ip 10.0.0.222 test       # 刚编译的镜像：先从内存启动、对着内存盘演练，不写 eMMC
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 check
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 --box-ip 10.0.0.222 apply --dry-run
python3 tools/mainline/kf_rescue.py --box root@10.0.0.100 --box-ip 10.0.0.222 apply         # 写入并回读，盒子回到 Debian
```

做完的标志：`apply` 打印 `read back from the eMMC … identical`，随后 `Debian is back from the eMMC`；再跑一次 `check`，说分区里是这个镜像。

注意：

- 工具用 `ROOT_PASSWORD.txt` 里的密码在串口控制台上登录 Debian。第 6 步之后改了盒子上的 root 密码，就要同步改这个文件，否则工具停在写入之前。
- `revert` 可以把原厂的 recovery 写回去。写回之后，在写入新的救援镜像之前不要按恢复键上电。

然后验一次按键这条路：断电，按住恢复键，上电，过几秒再松开（引导程序只在上电开头读它一次）。网页在 `http://<盒子的地址>/`。

## 第 8 步：在救援网页里全新安装

从这一步起不需要串口。下面说的“刷机包”是一个目录：用现成镜像的在 `work/release/` 里，自己编译的在 `work/mainline/out/release/` 里。

1. 断电，按住恢复键，上电，过几秒再松开。盒子的地址由 DHCP 分配；网络上没有 DHCP 服务器时（比如电脑直接接盒子）是 `192.168.99.1`，电脑设成 `192.168.99.x`——这条备用地址只在容器里验过。
2. 电脑上打开 `http://<盒子的地址>/`。救援网页和它的命令行是 root 权限、不要密码，不要把它接到不可信的网络上。
3. “系统”页下方的“全新安装 Debian 13”，两种方式二选一：浏览器上传刷机包里的五个文件（`SHA256SUMS-install`、`uImage-final`、`rootfs.squashfs`、`rootfs.sha256`、`kf-install.sh`）；或者电脑在刷机包的目录里起 HTTP 服务（`python3 -m http.server 8000`），地址填 `http://<电脑的地址>:8000`。
4. 点“下一步”，勾选“已知悉”，点“开始安装”，等日志走完（精简版不到一分钟，图形版几分钟）。想自己先定好密码，就在重启之前在“系统”页里以读写方式挂载根分区、改密码、卸载。
5. 点“重启设备”。

装图形版要求 `recovery` 分区里的救援系统是 2026-12-10 或之后构建的（页面上“救援系统”一栏的日期）：旧的单个文件上限 256 MiB，装不下图形版。按第 5 步编译的镜像满足这一条。

也可以从电脑上做，盒子先在救援系统里；工具自己起 HTTP 服务、让页面开始任务、读回 eMMC、重启：

```sh
python3 tools/mainline/install.py web --profile slim --rescue-ip 10.0.0.100    # 只检查
python3 tools/mainline/install.py web --profile slim --rescue-ip 10.0.0.100 --write
```

`--profile desktop` 是图形版。用现成刷机包的，先把包里的 `rootfs.squashfs` 和 `rootfs.sha256` 复制到 `work/mainline/out/rootfs-slim/`（图形版是 `rootfs-desktop/`），这两条命令才找得到。这一步清空的是第 6 步装上的根分区，换成一个全新的系统。

## 第 9 步：第一次登录

root 的默认密码写在刷机包的 `README.md` 里。第一次登录必须改，改过之后不再提醒。

- **ssh**：`ssh root@<盒子的地址>`，输入默认密码，再输入两遍新密码。电脑之前连过这台盒子的话先 `ssh-keygen -R <地址>`。
- **串口或接显示器的控制台**：默认密码，然后是当前密码和两遍新密码。
- **图形版的登录界面**：输入 `root` 和默认密码、回车；出现 `Changing password for root.`、密码框清空后，再输一遍默认密码（它要的是当前密码），然后两遍新密码。任何一步错都是 `Your password is incorrect. Please try again.`，密码没变，重新输入默认密码。文字控制台是 `Ctrl+Alt+F1`。

核对：

```sh
systemctl is-system-running                      # running
systemctl --failed --no-legend                   # 没有输出
cat /sys/block/mmcblk0/queue/max_segment_size    # 4096
sha256sum /boot/uImage                           # 等于刷机包里 uImage-final 的哈希
```

装好之后可以合上外壳。日常注意：不要用 `poweroff` 或 `halt`（固件不支持，盒子会停在最后一行，直接拔电是安全的），重启用 `reboot`；网口是 100M。

## 第 10 步：之后

- **进救援系统**：任何时候断电、按住恢复键上电。网页能刷内核和根分区、全新安装、挂载根分区改密码、导出分区的备份、查看和修复 U-Boot 环境，还有命令行。
- **换内核、重装**：在救援网页里做，不需要串口。
- **回原厂**：`python3 tools/mainline/install.py --box-ip 10.0.0.222 --power-cycle 60 restore --yes`——网络启动另一个内存系统，把 `work/emmc-backup` 写回去。要串口，也要第 4 步的备份；没有在盒子上做过，只在容器里预演过。
- **换开机画面**（可选）：`tools/logo.py make` 做图，`tools/logo_flash.py --box-ip 10.0.0.222 apply --image <文件>` 写入，见 [docs/09](docs/09-开机画面.md)。

## 参数

每个工具的 `--help` 列出全部参数。地址没有默认值，见[地址](#地址)；各命令要给的是：

| 命令 | 地址参数 |
|---|---|
| `tftpsrv.py` | `--allow <地址>`：接受哪个地址来的传输 |
| `uboot_dump.py`、`linux_dump.py` | `--server`（电脑）、`--ip`（盒子下载时的地址） |
| `install.py run` / `kernel` / `dress` / `restore` | `--box-ip`；靠重启原厂 Android 进 U-Boot 时另加 `--adb <地址>:5555`（原厂系统没有 adb，所以用 `--power-cycle`） |
| `install.py web` | `--rescue-ip`（救援系统的地址） |
| `kf_rescue.py` | `--box`（写成 `root@<地址>`）；`test`、`apply`、`revert` 另加 `--box-ip`；`enter`、`leave` 另加 `--rescue-ip` |
| `kf-serial-test.py` | `--box`（写成 `root@<地址>`） |
| `logo_flash.py` | `--box-ip` |

缺了哪个，工具在碰串口、开端口之前就停下，并说出是哪一个。

还带默认值的参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--port` | `/dev/cu.usbmodemLU_2022_88881` | 串口设备，照作者的适配器写的；Linux 上一般是 `/dev/ttyUSB0` |
| `--server-ip` | 这台电脑的地址 | macOS 上自动探测（`ipconfig getifaddr en1`）；别的系统上，或者网卡不叫 `en1` 时，每次都要给 |
| `--netmask` | `255.255.255.0` | 盒子下载时用的掩码 |
| `MIRROR=` | 清华镜像站 | 编译根文件系统用的 Debian 镜像站 |

镜像里不带电脑的地址：安装器镜像编译时放的是一个占位地址，用到安装器系统的命令（第 6 步的 `install.py run`，以及 `kernel`、`dress`）在运行时把这台电脑的地址填进它暂存的那一份。所以编译不用给地址，用现成套件的电脑可以是任何地址。


## 出问题时

| 坏了什么 | 怎么回来 |
|---|---|
| 根分区 | 按住恢复键上电进救援系统，重装 |
| kfboot 里的内核 | 同上（引导程序查按键在 `bootcmd` 之前） |
| `recovery` 分区里的救援镜像 | 要串口加 TFTP |
| 引导程序或 `bootargs` 分区 | 只剩 BootROM 的 USB 模式（开壳短接 R61），没有验证过 |
| `baseparam`、`deviceinfo` 一带 | 无法恢复——所以工具绝不写 `deviceinfo` |

第 6 步写入之后如果安装中途停下：在“原厂 Android 不能再启动”那一句之前停的，盒子重启回原厂，什么都没坏；在那之后停的，工具会把安装器系统留在内存里等着，照它的提示从停的地方接着做，或者 `install.py restore`。

## 许可

本仓库自己的文件（脚本、文档、构建配置、救援系统）按 [GNU Affero 通用公共许可证第 3 版](LICENSE)（AGPL-3.0-or-later）或更新版本发布。现成镜像里本项目写的脚本（`kf-install.sh`、`kf-mac`、`kf-frontled.py` 等）出自这里，许可是同一个。

不在此列的，按各自的许可分发：

- 内核这一侧，GPL 2：`tools/mainline/kf-hdmi-regs.c`、`kf-hdmi-modes.c`（拼进内核驱动的两段代码）和 `tools/mainline/kf-gmac-queues.patch`（对内核驱动的修改）；编译出来的内核是 Linux（GPL 2）加 [HG680KD-Mainline](https://github.com/HELPMEEADICE/HG680KD-Mainline) 的补丁和驱动。
- `tools/mainline/board/` 下的设备树，GPL 2 或 BSD 2：在 HG680KD-Mainline 的板级文件上改出来的。
- 镜像里的 Debian 软件包，各自的许可证，版权说明在系统里的 `/usr/share/doc/*/copyright`。
- 镜像里的原厂蓝牙固件（Realtek RTL8761BTV），厂商的二进制文件，不在以上任何一个许可之下。

## 更多文档

| 文档 | 内容 |
|---|---|
| [12 刷机步骤：从原厂盒子到 Debian 13](docs/12-刷机步骤-从原厂盒子到-Debian13.md) | 本页每一步的详细版：做完的标志、注意事项、原厂新机器会遇到的十二处缺口 |
| [01 硬件与启动链](docs/01-硬件与启动链.md) | 板卡规格、24 个分区、原厂启动流程 |
| [02 eMMC 备份](docs/02-eMMC-备份.md) | 备份集与校验方法、怎么转储的、各分区内容 |
| [03 串口控制台与 U-Boot](docs/03-串口控制台与-U-Boot.md) | 怎么进 U-Boot、这个 U-Boot 的 37 个命令和怪癖 |
| [05 救援系统](docs/05-升级-Recovery-与可刷系统.md) | 怎么进入、救援系统和它的网页、网口的坑、验证范围、刷不死的层级 |
| [07 主线内核与 Debian 13](docs/07-主线内核与-Debian13.md) | 构建体系与六个内核变体、eMMC 布局、启动命令、三个根文件系统、安装和恢复工具、验证范围、硬件与驱动 |
| [08 eMMC 控制器的两个硬件缺陷](docs/08-eMMC-控制器两个硬件缺陷.md) | 内核里修掉的两个缺陷：ADMA 跨 128 MiB 边界回卷，读速只有 26 MB/s |
| [09 开机画面](docs/09-开机画面.md) | `logo` 分区格式、换画面的流程 |
| [10 工具清单](docs/10-工具清单.md) | 每个脚本的用途和运行方式 |
