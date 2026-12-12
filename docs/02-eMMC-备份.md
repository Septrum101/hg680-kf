# 02 eMMC 备份

## 1. 概要

`work/emmc-backup/` 是这台盒子**原厂 Android 系统的唯一一份拷贝**。盒子从 2026-12-05 起整盘运行 Debian 13（见 [07](07-主线内核与-Debian13.md)），要回到 Android 只能从这里恢复（`tools/mainline/install.py restore`）。

内容是 24 个分区和 eMMC 的 boot0/boot1，共 7.23 GiB；RPMB 区和增强区没有转储。这套镜像的校验状态（2026-12-06 全量复核）：26 个镜像的大小、`.crc`/`.sha256` 校验文件、`manifest.json` 的记录、ext4 魔数全部一致，0 个问题；8 个 ext4 镜像 `e2fsck -fn` 结构完好；system 和 vendor 与另一条独立转储路径得到的拷贝逐字节相同。

## 2. 目录内容与校验方法

```
work/emmc-backup/
  p_<分区名>.bin        分区镜像（24 个）
  p_<分区名>.bin.crc    转储工具记录的 CRC32
  p_<分区名>.bin.sha256 Linux 路径转储的 6 个分区另有 SHA-256
  boot0.bin boot1.bin   eMMC 引导分区（+ .crc）
  manifest.json         清单：每个分区的大小、偏移、CRC32、SHA-256、类型、状态
  snapshots/            private 和 securestore 的两份较早的 tftpput 拷贝（不属于已验证集合）
```

校验：

```sh
python3 tools/backup_manifest.py --out work/emmc-backup
```

它重新计算每个镜像的 CRC32 + SHA-256，与校验文件和分区表给出的大小比对，**并重写 `manifest.json`**。退出码 1 表示有分区缺失或不符。

不要往这个目录里写任何东西。`tools/linux_dump.py` 把“带有校验文件的 `p_<name>.bin`”当作已转储并跳过，所以**它运行时绝不能动这个目录**。

## 3. 怎么转储的

两条路径，互相验证：

| 路径 | 用于 | 做法 |
|---|---|---|
| U-Boot `mmc read` + `tftpput` | 引导分区和各小分区（`tools/uboot_dump.py` + `tools/tftpsrv.py`） | U-Boot 自己的 `crc32` 校验一次，传回电脑后再校验一次 |
| 盒子自己的内核 + busybox root shell，`dd \| nc` 走 TCP | 大分区和 Android 会读写的分区（`tools/linux_dump.py`） | 接收端计算 CRC32 + SHA-256；转储前先用这条路径重读所有 tftpput 已交付的分区并比对 CRC32，以证明偏移正确 |

第二条路径的做法见 [03](03-串口控制台与-U-Boot.md)。两条路径都不向 eMMC 写入任何东西，也没有 `saveenv`。

## 4. 各分区里是什么

- 六个大分区（cache、system、vendor、backup、cmcc、userdata）都是普通 ext4（4 KiB 块，没有 ENCRYPT 标志，状态 clean）。
- **userdata**（`/data`）：未加密的 Android 9 数据区，6616 个文件，约 773 MiB（21%）。它的日志里还有一个未回放的事务，所以 `e2fsck -fn` 会报两处计数不符（空闲块 743556 对 743522，空闲 inode 229096 对 229095）。在克隆副本上回放日志即可消除，不是损坏。
- cache / backup / cmcc 不是空的：约 30 / 535 / 24 MiB。backup 里是出厂升级包 `/backup/update.zip`（530,090,403 字节）。
- misc 全零（备份时没有任何 recovery 请求）；dfx、logobak、trustedcore、boot0、boot1 全空。
- **securestore 是空的**：ext4，2048 个 inode 用了 11 个（10 个保留的 + `lost+found`），没有删除过的 inode，备份里超级块的挂载次数是 0。原厂 Android 把它挂到 `/securestore`，SELinux 策略只允许 `drmserver`、`mediadrmserver`、`tee` 和海思的 `hal_hwsysmanager` 读写它，设计用途是给 DRM 和安全世界（TEE）放恢复出厂设置后仍要保留的数据。整套固件里没有任何程序用这个路径，`trustedcore` 分区也是空的。

**userdata 的内容**：

- `/app` 下有 6 个用户安装的应用：`com.cibn.tv`、`com.cmgame.gamehalltv`、`com.cmhi.qaqc.tv.bugoff`、`com.iflytek.xiri`、`com.istv.appstore`、`tv.huan.bilibili.scmcc`。
- FiberHome / CMCC 的状态：`data/com.fh.tr069/files/*.xml`（TR-069 参数）、`com.fiberhome.*/databases/*.db`、`users/0/settings_*.xml`，其中有 IPTV 账号与 option60 凭据。
- 7 个 tombstone（6 个是 tv.icntv.ott 的 `YstQOSASS`）和 1 个 ANR（com.fh.tr069）。
- 没有 WiFi 配置，没有用户媒体文件。

## 5. 哪些分区会随启动变化

Android 以读写方式挂载 cache、securestore、private、backup、cmcc（fstab 里的 `by-name/ctc`）和 userdata，所以它们**每次 Android 启动后都不一样**（实测只在 ext4 超级块的 lifetime-writes 计数上不同，private 还有日志序号，文件完全相同）。

因此：

- 不要把这些分区与更早的转储做逐字节比较后下结论。
- `tools/linux_dump.py` 对这几个分区的处理：CRC 不同时，只要两份是同一个 ext4 文件系统（标签 + UUID 相同）就接受，并把新读的留作备份，旧拷贝放进 `snapshots/`；其他分区必须一致，否则整个流程停下。

## 6. 从备份解出参考树

这些解包树不在工作区里，需要时重做（下面用到的解包工具不随仓库发布）：

| 想要什么 | 怎么得到 |
|---|---|
| system 分区的文件 | `extract_ext4.py --image work/emmc-backup/p_system.bin --out work/emmc-files/system`（几分钟；有第 7 节的坑，大小写冲突的 7 个文件会丢） |
| 原厂设备树 | dtbo 分区里的 DTB：`dtc -I dtb -O dts` |
| userdata 的文件 | `extract_ext4.py`（建议先在克隆上回放日志）；读取 IPTV 账号与桌面状态的工具不随仓库发布 |
| 日志已回放的 userdata 克隆 | `cp -c work/emmc-backup/p_userdata.bin <克隆>`，再 `e2fsck -f -y <克隆>` |
| 原厂内核 Image | `bootimg.py unpack work/emmc-backup/p_boot.bin <outdir>`（不随仓库发布的工具，几秒） |

`tools/mainline/vendorboot.py` 直接读 `p_boot.bin`，不依赖这些中间产物。

## 7. 在 macOS 上解包 ext4 的坑

`extract_ext4.py` 用 Homebrew 的 debugfs `rdump /` 直接解到 Mac 的大小写不敏感 APFS 卷上：**同一目录里只差大小写的两个文件会互相覆盖，而工具照样报告成功**（它输出的 “problem lines” 只是非 root 改属主失败的 `Operation not permitted`，无害）。

system 分区实测 2575 个条目里会丢 7 个：`/system/media/audio/ringtones` 下的 Perseus/PERSEUS、Andromeda/ANDROMEDA、CanisMajor/CANISMAJOR、Hydra/hydra、UrsaMinor/URSAMINOR，和 `/system/media/audio/notifications` 下的 arcturus/Arcturus、Vega/vega。

所以用这个工具解任何分区之后，要**逐目录比对名称清单、逐条目比对类型和大小**（`debugfs -f cmdfile` 批量 `ls -l` / `stat`；回复里回显的带引号路径与 `Inode:` 在同一行，用不锚定的 `Inode: (\d+)\s+Type:` 和 `Size: (\d+)` 去匹配），期望 `条目数 = 已用 inode − 9 个保留 − 1 个根`。丢失的文件用 `debugfs` 的 `dump -p "<镜像内路径>" "<目标>"` 恢复到**旁边的另一棵树**里，不要写进同一目录。

## 8. 使用这些镜像的规则

- 用 `python3 -I` 加绝对路径运行分析脚本，并且不要在解包目录里运行解释器（`python3 -I` 下导不进 pyserial，所以转储工具本身不带 `-I`）。
- 分析任何 `p_*.bin` 之前，先确认偏移 1080 处是 ext4 魔数 `53 ef`，且文件大小等于分区表的值。
- **绝不可刷写** `deviceinfo`：里面是整机唯一的数据（MAC、STBID、deviceid、cmei、authkey 等十项），坏了无法恢复。原厂 U-Boot 每次启动读它取 MAC；分发的 Debian 镜像和救援系统也在每次启动时读它取网口地址。`securestore` 也不要写：它里面没有凭据（是空的，见第 4 节），但 `install.py restore` 不恢复它，保持原样才能恢复出与出厂一致的分区。
- 恢复 Android：`python3 tools/mainline/install.py --box-ip <地址> --power-cycle 60 restore --yes`（先读 [07](07-主线内核与-Debian13.md)）。恢复出来的是备份那天的 Android，不含后来打的 adb 补丁。
