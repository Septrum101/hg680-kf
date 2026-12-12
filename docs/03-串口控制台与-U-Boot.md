# 03 串口控制台与 U-Boot

## 1. 探针与串口

| 项目 | 值 |
|---|---|
| 探针 | DAPLink（“jixin.pro CMSIS-DAP_LU”，UID `LU_2022_8888`，USB `C251:F001`，序列号 `LU_2022_88881`） |
| 设备节点 | `/dev/cu.usbmodemLU_2022_88881` |
| 参数 | 115200 8N1 |
| U-Boot 提示符 | `fastboot#`（U-Boot 2022.07，Hisilicon，`cli_simple`，没有 hush） |
| 内核控制台 | `ttyAMA0`（原厂 Android 带 `quiet`，启动后串口上没有输出） |

**这个端口在 Mac 上不是独占的**：第二个进程照样能打开它，它写的内容会到达控制台，而它自己什么都读不到——敲进去的字会落进另一个正在运行的工具里。所以**每次使用前，在同一条命令里**执行：

```sh
lsof -t /dev/cu.usbmodemLU_2022_88881        # 必须什么都不输出才能继续
```

几行之前打印过的 `ps` 输出不算数，后台可能有一个要跑几小时的运行占着盒子。`tools/logo_flash.py` 自带这个检查，其他工具没有。

## 2. 这条链路的硬限制

- **DAPLink 的 CDC 链路会丢掉 Mac → 板子方向上的 `0x00` 字节**（`0x01` 能过）。任何二进制串口协议（YMODEM / `loady`、`loadx`、`loadb`）都用不了，只能走文本和网络。
- **串口 BREAK 不过去**，SysRq 用不了。
- **DAPLink 的 CDC 桥会“变聋”**（板子 → Mac 方向）：设备节点在，端口能打开，却一个字节都收不到；Ctrl+C 仍然每次都能落到板子上，于是每次断电重启都让盒子无声无息地停在 U-Boot 提示符下。症状是上电约 5 秒内没有 `Bootrom start`。**处理办法是重插 DAPLink 的 USB**，不要去调板子。设备节点的 mtime 说明不了任何问题：打开端口就会更新它。
- 端口打开后的头几个字节是乱码，先发一个一次性的 `\r`。
- **关端口前最后发出的字节会丢**。最后一条命令发出后要等它的效果出现（`reset` 之后约 5 秒内应有 `Bootrom start`）再关端口，没来就重发。
- DAPLink 的 USB 偶尔会在运行中途重新枚举（`SerialException: device reports readiness to read but returned no data`，设备节点被重建），而盒子继续在跑：停掉工具，重新打开端口，用 `tools/mainline/debshell.py` 接着做。

## 3. 怎么进 U-Boot

`bootdelay=0`，要在上电或重启期间**每约 150 ms 发一次 Ctrl+C** 才能落进提示符。

| 盒子当时的状态 | 办法 |
|---|---|
| Debian（eMMC 上的系统） | `install.py` / `ramboot.py` / `logo_flash.py` 的 `--debian-console`：从串口登录 root，`systemctl reboot`，同时发 Ctrl+C 截住 U-Boot（`to_uboot()` 在发出 reboot 一秒后才启动 breaker，避免把正在输入的 `systemctl reboot` 截断）。不需要 adb |
| 原厂 Android（带 adb 补丁） | `adb reboot` + Ctrl+C breaker：命令后约 11 秒盒子复位。补丁打上之前进入 U-Boot 必须断电重启 |
| 没有 adb，也没有 Debian | 断电重启的同时让驱动程序保持 Ctrl+C（`tools/uart.py capture --break S`）；`install.py --power-cycle SECONDS` |
| 已经在提示符下 | 各工具的 `--at-prompt` |

在空闲的 `fastboot#` 下发 Ctrl+C 会打印 `<INTERRUPT>` 和一个新提示符：它清空输入行、终止正在运行的命令（`ramboot.py` 在 `reset` 之前用它）。

## 4. 这个 U-Boot 的怪癖

**只有 37 个命令**：

```
? base bootm bootp cmp crc32 ddr env getinfo gzwrite help ir loadb loadx loady loop md mii mmc mmcinfo
mmcut mw otpwrite panic ping printenv reset saveenv setenv switchns tftp tftpboot tftpput unzip usb usbboot version
```

- **没有 `run`、`boot`/`bootd`、`sleep`、`test`、`bdinfo`、`env import`**。所以 `bootcmd` 必须是命令行本身（`mw.l …;mmc read …;bootm …`，原厂的就是这样）；`bootcmd=run x` 什么都不会启动。
- **用法错误只打印该命令的一行摘要**（`mmc - MMC sub system`、`env - environment handling commands`），别的什么都不做，很容易看漏。
- **`mmc read` 必须带设备号**：`mmc read 0 <地址> <扇区> <个数>`（512 字节扇区）。少了那个 `0` 就是上面那种用法错误。`install.py check` 会查各脚本里的这一条，`ramboot.mmc_read()` 负责拼命令。
- **按位置读，还是按名称读**：`bootcmd`（原厂的和本项目的）全部按位置读，扇区号写死在环境变量里（原厂：`atf` 0x10000、`boot` 0x38000、`dtbo` 0x19000；本项目的：kfboot 0x6a000），不看分区名。U-Boot **自带的功能才按名称读**：开机画面（`logo`，坏了退到 `logobak`）、恢复检查（`misc`、`atf`、`trustedcore`、`recovery` / `recoverybak`）和 `deviceinfo`、`baseparam`、`pqparam` 都经 `hi_flash_open_by_name`（`0xc66dbc`）打开。名字查的是**环境变量 `bootargs` 里的 `blkdevparts=`**：`0xc668f8` 取 `bootargs`，把 `blkdevparts=` 后面那一段交给解析器 `parse_parts`（`0xc31020`），按顺序和大小算出各分区的位置，列表缓存在 `0xd22400`，再由 `0xc31530` 逐项比名字。镜像里没有编死的分区表。所以 Debian 能启动是因为 `bootcmd` 只认扇区；但环境变量 `bootargs` 里**前 17 个分区的名字和顺序不能删改**，否则恢复检查和开机画面会报 `hi_flash_open_by_name error`。U-Boot 自己的环境也是按固定偏移从 MMC 读的（2 MiB 处，即 `bootargs` 分区），BootROM 同样只认位置（eMMC 用户区开头）。
- **`setenv` 原样保存参数**：引号会留在值里，`$var`/`${var}` 永远不展开（`setenv bootargs "${bootargs} x"` 会把值弄坏）。用一条不带引号的 `setenv bootargs <值>`（括号、逗号都没问题，控制台一行能收 1000 多个字符），再用 `printenv bootargs` 读回确认。`env import` / `env edit` / `env export` 都没有编译进来。
- 启动时 U-Boot 会在 `bootargs` 后面追加 `bootargs_2G`（`mem=2G mmz=ddr,0,0,52M vmalloc=500M`）；`--` 之后的内容交给 init。
- **在提示符下单独发一个回车会重复上一条命令**。绝不要向一个可能留有历史的 U-Boot 发一次性的 `\r`；会话的最后一条命令保持为只读，以防什么东西按了回车。
- `bootm` 的窗口默认是 48 MiB（`setenv bootm_size` / `bootm_mapsize` 可以加宽）。**外部 ramdisk 启动不了**：窗口加宽后内核报 `INITRD … overlaps in-use memory region - disabling initrd`，然后 panic。
- `md.l 0x2000000 1` 打印 `02000000: c4b782e3`（地址不带 `0x`）；`cmp.b` 打印 `Total of 4096 byte(s) were the same`。
- **`mmc write` 可用**：4 KiB 约 50 ms，10 MiB 约 0.15 s。
- **`usb` 命令在提示符下可用**：`usb start` 约 1.8 秒认出两路控制器——`USB0` 是 OTG 控制器 `0xf9890000`（切成主机，1 个口），`USB1` 是 `0xf98a0000`（3 个口）；`usb tree`、`usb storage`、`usb info <编号>` 都能用。这台盒子的两个插座分别接在 USB0 唯一的口和 USB1 的根端口 2 上，所以主线内核要两个插座都能用，两个控制器都得有驱动（见 [07](07-主线内核与-Debian13.md)）。
- `saveenv` 没有用过，保存的环境保持原样。**绝不要运行** `otp_set*` / `otpwrite` / `otp_burn*`。
- **恢复键是 GPIO5 组的第 2 脚**（GPIO 编号 42，组地址表的第 5 项是 `0xf8004000`，与两个 LED 是同一个控制器；PL061 式的按位读，`0xf8004010`）。它不是硬件复位键：系统运行时按一下只是电平拉低约 0.17 秒。在 Debian 里它是 `/dev/gpiochip1` 的第 2 线（这个内核只有 GPIO 的 v2 接口，读数 0 是按下）。每次上电 U-Boot 都读它一次，读到的值是 0 表示按下；连读两次都没按下就打印 `count=2`。按住时 U-Boot 自己往 misc 写 BCB（`boot-recovery`，留在那里的话每次上电都会再进 recovery），加载 ATF，再启动 `recovery` 分区。风险见 [05](05-升级-Recovery-与可刷系统.md)。在把自己的镜像写进 `recovery` 分区之前，**不要在上电时按板上那个键**。
- 网络：设置 `tftpdstp` 为 6969（Mac 上不需要 root）、`tftpblocksize 1468`、`tftpwindowsize 64`、`tftptimeoutcountmax 40` 之后 TFTP 双向可用。下到盒子约 1 MB 用 0.2 s；`tftpput` 上传只有约 0.28 MB/s，经 WiFi 还有成串的丢包，所以小分区走 `tftpput`，大分区走 Linux 路径（[02](02-eMMC-备份.md) 第 3 节）。
- **网口的五个寄存器**：上电后、U-Boot 没跑过网络命令时是 `f8a220cc=00000020 f8a220d0=00100001 f8a22388=00000011 f8a223bc=00000001 f984300c=00000000`；U-Boot 自己的 `ping` 一跑，它们就变成和原厂 `bootcmd` 的五个 `mw.l` 一样的值（`0 / 00100010 / 1 / 10 / 1f`），所以经过 TFTP 的启动从不缺这一步。只有没跑过网络命令的路径（按键进 recovery）需要别处来写：主线内核的驱动不写它们。**在 `eth0` 工作的时候改这五个寄存器里的任何一个，整机立刻挂死**（串口上只有 RCU stall，网络断，只能断电；写回原来的值无事）。原厂 `bootcmd` 没事，是因为它在上电时、网口还没用过之前写。

## 5. 串口日志

所有经过串口的运行都把原始控制台日志留在 `work/uart/<命令>-NN.{out,log}`（`.tftp` / `.http` 是那次运行的 TFTP / HTTP 服务器日志）。盒子上的脚本出错时，**先读原始控制台日志再改代码**：每一个真实故障在那里都是一行。

## 6. 相关

- 备份：[02](02-eMMC-备份.md)；升级与 recovery：[05](05-升级-Recovery-与可刷系统.md)
- 主线系统的串口工具：[07](07-主线内核与-Debian13.md)
