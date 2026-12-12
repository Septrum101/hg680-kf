# 05 救援系统

`recovery` 分区里放的是自己做的救援系统：一个 BusyBox 小系统，带一个中文网页。按住板上的键上电就进，不需要串口。引导程序（`fastboot` 分区）一个字节不动，用的是原厂 U-Boot 现成的恢复入口。

能做的事：换内核、往根分区写入镜像、全新安装 Debian 13、挂载根分区改密码、导出 19 个分区的备份、查看和修复 U-Boot 环境、命令行。

现在的镜像 `2b49c1b5…` 只在容器里验过，没有在盒子上启动过；在盒子上跑过的是它的前一版 `f467fdfb…`。两者差在哪、哪些验过哪些没验，见第 10 节。

## 1. 怎么进入

- 上电时 U-Boot 读一次板上的恢复键（GPIO5 组的第 2 脚，[03](03-串口控制台与-U-Boot.md) 第 4 节）。读到按下，它就往 `misc` 分区写一条引导消息（BCB，`boot-recovery`），从 `atf` 分区加载 ATF，把 `recovery` 分区读进内存，`bootm 0x2004000`。ATF 是加载的，所以这个分区里可以放自己的 64 位镜像。串口日志里，每次启动都有 `check remote recovery button begin` → `count=2` → `__recovery__into no IR KEY`，最后一句是没有进 recovery；进了 recovery 是 `==Enter recovery!`，救援系统的 init 接着打印 `misc: cleared`。
- 不按键也能进：`misc`（mmcblk0p16）里有这条消息就进。`kf_rescue.py enter` 写它再重启；救援系统启动时把它清掉（不清的话每次上电都会回到这里）；`leave` 让救援系统自己重启回 Debian。
- 按法：断电，按住板上的键，上电，过几秒再松开。这个键不是复位键，系统运行时按一下没有影响。不要按着遥控器的键上电，遥控器按键走同一条路。
- U-Boot 给 recovery 的内核命令行是 `recoverybootargs`（原厂 24 分区表）；救援内核用 `CONFIG_CMDLINE_FORCE`，不理会它。
- 换了一个新构建的镜像，先从内存启动试一次（`kf_rescue.py test`：TFTP 到 `0x2000000`、`bootm 0x2004000`、演练，不写 eMMC），再写入。

```sh
python3 tools/mainline/kf-serial-test.py --box root@<地址>                         # 每次串口运行之前
python3 tools/mainline/kf_rescue.py --box root@<地址> check                        # 只读：镜像、备份、盒子上 recovery 分区现在是什么、misc 是否干净
python3 tools/mainline/kf_rescue.py --box root@<地址> --box-ip <地址> test          # 从内存启动并演练，不写 eMMC
python3 tools/mainline/kf_rescue.py --box root@<地址> --box-ip <地址> apply --dry-run
python3 tools/mainline/kf_rescue.py --box root@<地址> --box-ip <地址> apply         # 写进 recovery 分区
python3 tools/mainline/kf_rescue.py --box root@<地址> --rescue-ip <地址> enter      # 不接触盒子进救援系统
python3 tools/mainline/kf_rescue.py --box root@<地址> --rescue-ip <地址> leave      # 回 Debian
```

**`recovery` 分区里还是原厂镜像时，不要在上电时按这个键。** 那时启动的是原厂 recovery。它按原厂的 24 分区表看 eMMC，cache（1412–2212 MiB）和 data（3718 MiB 起）的位置现在是 Debian 根分区的内容；按它的脚本，挂载失败或安装失败时它会清这两块、重装它们的镜像（它要的 `/backup/update.zip` 也已经不在盒子上），写掉的是根分区的中段和后段。这是推断（依据原厂 recovery 的脚本，分析不随仓库发布），没有实测，也不建议实测。自己的救援镜像写进去之后这条不再成立；`revert` 写回原厂镜像之后重新成立。

救援网页和它的命令行是 root 权限、不要密码，不要把它接到不可信的网络上。

## 2. 镜像

构建：`bash tools/mainline/run.sh kf_rescue_build.sh`；打包：`tools/mainline/kf_pack_recovery.py`；产物：`work/mainline/out/kf-rescue/recovery.img`。

- **布局**：开头的 16 KiB 是一个 ANDROID! 头页（只为了让读这个头的程序看到一幅自洽的图），`0x4000` 处是 uImage 头，`load = entry = 0x1FE0000`。原厂镜像的头写的是 `0x02000000`，和载荷所在的位置（`0x02004040`）不同，所以 `bootm 0x2004000` 历来会先把载荷搬到 load 地址再启动。救援镜像走同一步搬运，搬完之后内存里的样子和一次正常启动（kfboot）完全一样：垫片 `0x1FE0000`、DTB `0x1FE1000`、内核 `0x02000000`。
- **入口垫片**是 KD 那六条指令的原样字节（x0 = DTB 地址，x1–x3 = 0，x4 = 内核地址，`br x4`）。垫片里不写网口的寄存器（第 4 节）。
- **大小**：分区 19 MiB（块 `0x1800`，38,912 块），内核最大可以到 18.9 MB。现在的镜像 15,553,024 字节：内核 15,405,064 字节，内置的 initramfs 3,266,048 字节（不压缩的 cpio），分区里还剩约 4.2 MiB。再大就要把 initramfs 改成 gzip 压缩（能省约 1.6 MB）。
- **探针垫片**（排错用：`kf_pack_recovery.py --kind trace|guard|plain`，`kf_rescue.py test --boot trace|guard|plain|kd`）跑在 EL2，要写的系统寄存器是 `VBAR_EL2`，指令编码按公式算。手写的 `msr vbar_el1` 编码（`0xD510C005`）是未分配的，执行到就是未定义指令异常，启动死寂。修好的探针没有在盒子上跑过；发布用的垫片不含这些指令。

## 3. 系统

**内核**（`build.sh` 的 `rescue` 变体，`7.3.6-…-all-2g-kfrescue`）：Debian 分区表、eMMC 可写（`kf_emmc_rw=1`）、16 个 64 MiB 的内存盘、内置救援系统的 initramfs。比 `final` 多的选项（和 installer 内核一样）：squashfs（zlib / zstd / xz，xattr）、overlayfs、tmpfs 的 xattr、ext4 的 POSIX ACL 和 security xattr。配置上的两个坑：`scripts/config --enable` 一次只收一个符号；squashfs 在 `MISC_FILESYSTEMS` 菜单下面，不开它，`olddefconfig` 会把 SQUASHFS 丢掉。

**用户空间**：BusyBox 1.37，自己编的一份（httpd 带 CGI 和基本认证、64 位 shell 算术、`dd conv=fsync`、`blockdev`、`cryptpw`、`chroot`）。

**init** 按顺序做的事：

1. 挂载；清掉 `misc` 里的引导消息（`bcb_clear`）。
2. 给 eth0 设地址：从 `deviceinfo` 分区的第一格读盒子自己的地址（`box_mac`）。读不到或里面不是地址时什么也不设——板级文件不带地址，这时每次启动是随机地址。
3. 唤醒网口（第 4 节）：`fephy_wake` 写五个寄存器（只在值不对时写）→ 等 1 秒 → 给 PHY 的复位位打一个脉冲（`fephy_pulse`）→ 等 2 秒 → `fephy_reprobe`：经 sysfs 把驱动 unbind / bind，最多三次，直到 PHY 的 ID 不是 0。
4. 起网页（BusyBox `httpd` + CGI，80 端口）和 telnet（23 端口，root 不要密码）；串口和屏幕上各一个 root shell。
5. `eth0` 用 DHCP 拿地址，15 秒拿不到就用固定地址 `192.168.99.1/24`，不带默认路由（`etc/kf-rescue.conf` 的 `FALLBACK_IP`、`FALLBACK_GW`）。

除了用户经网页或 shell 要求的写，它自己不碰 eMMC。内核启动后约 5 秒网页应答。

## 4. 网口的四个坑

1. **`eth0` 工作时改网口的五个寄存器，整机立刻挂死。** 实测：救援系统在线时 `devmem 0xf8a223bc w 0x11`（原值 `0x10`），网络瞬间断掉，串口上只有 `rcu: rcu_sched detected stalls`，只能断电；写回原值则无事。五个寄存器是哪五个见 [03](03-串口控制台与-U-Boot.md) 第 4 节。所以只在网口还没被使用的时候写：原厂 `bootcmd` 在上电时写，救援系统的 init 在 `eth0` 拉起之前写。
2. **U-Boot 自己的网络命令（`ping`、`tftp`）就会把这五个寄存器写成和 `bootcmd` 一样的值。** 所以经 TFTP 的启动从不缺这一步，也就检验不了 init 的唤醒。`kf_rescue.py test` 因此在 `bootm` 之前先把它们恢复成上电默认值（`--keep-fephy` 不恢复），和按住键上电时一样；不带 `--no-fephy` 时它还会先用 Debian 自己的内核走一次没有这五个写入的启动，报告网络起没起来。上电时这五个寄存器是上电默认值；第五个 `f984300c` 在设备树里是网口驱动自己的第二个寄存器区，救援系统的 init 运行时它已经是 `0x1f`，谁写的没有查。
3. **驱动第一次找 PHY 时，PHY 还在复位态。** `hix5hd2_gmac`（驱动名 `hisi-gmac`，设备 `f9840000.ethernet`）只在 probe 里扫一次 MDIO 总线，probe 在 init 之前，那时 PHY 的时钟还没开（KD 的设备树里网口节点只有 `mac_core` / `mac_ifc` 两根复位线，没有 PHY 的复位线）。PHY 在复位时 MDIO 读回全 0，所以 probe **不会失败**：内核照常登记一个 `phy_id = 0x00000000` 的设备（`/sys/bus/mdio_bus/devices/f9840000.ethernet-mii:01/phy_id`），`eth0` 建得出来，链路也显示 up，但一个包都过不去——MAC 把线路上的噪声当成帧收，驱动按队列位置把帧和缓冲区配对，一错位就在 `inconsistent rx_skb` 上空转（中断关着，刷屏）。PHY 本身没有问题：寄存器写好之后 0.25 秒内它答 0，0.3 秒起 ID 就是 `2066.9908`，1.9 秒后链路 up（带复位脉冲也一样）。所以 init 要先唤醒、再让驱动重探。只要探测时 ID 是对的，端口每次都通。冷启动（按键上电）和暖启动（`enter`）两条路都需要：暖重启之后五个寄存器同样是上电默认值。
4. **驱动自己的毛病，和修正**（`tools/mainline/kf-gmac-queues.patch`，在每个内核里）。
   - 毛病：`hix5hd2_net_close()` 释放全部收包缓冲区，却不动硬件队列的指针，也不复位 MAC；下一次 open 时队列的读写指针和软件里的缓冲区表对不上，收到的就是垃圾。`hix5hd2_rx()` 按 BQ 的位置取 `rx_skb[]`，遇到空位只 `break`，读指针不动，却仍返回“处理了 num 个”，poll 永远不结束，中断一直关着——上面那条的刷屏就是它。ID 为 0 时的错位多半也是这个配对方式造成的（推断，没有单独验证）。
   - 修正六处：① `open()` 每次先复位 MAC 核心（原厂驱动的时序；在盒子上证实复位把八个队列指针全部清零）再重新初始化；② 收包按完成描述符里的缓冲区地址找缓冲区，不认识的地址丢这一帧、指针照常前进，`rx()` 返回真正处理的个数；③ 补缓冲因为缺内存做不完时，1 秒后再试；④ 发送完成队列里的空位计数后跳过；⑤ 打开网口时 PHY 的 ID 是 0 就拒绝；⑥ 硬件取走没还回来的缓冲区，由后面先回来的帧证明丢了再放弃。
   - 这个 MAC 会**预先取走 8 个缓冲区**（寄存器上空闲队列的读指针比写指针超前 8 格），帧少的时候一个缓冲区等几分钟是常态。所以不能按时间放弃缓冲区（这样做过的那一版每秒拆掉一个预取的缓冲区）；硬件按取用的顺序归还，第 ⑥ 条的判据可靠。
   - 在盒子上触发过的是 ①②③⑥（down/up 覆盖 ①，故障注入的开关覆盖 ②③⑥）；④⑤ 只经过编译和读代码——④ 没有注入的办法，⑤ 因为 init 总是先把 PHY 弄醒再重探，打开网口时 ID 总是对的。
   - 修了之后对 `eth0` 做 down/up 是安全的：救援系统里 32 轮、Debian 里也测过，载波约 2 秒回来，载波之后发出的包一个没丢。init 的唤醒和重探**仍然需要**。
   - 没有移植原厂驱动（`higmac.c`）：它的收发出错路径是同一个写法（遇到不一致就 `break`），三千行 4.4 时代的接口和厂商私有调用在这块板子上测不全。搬过来的是它对硬件的理解：MAC 复位的时序、PHY 的 ID 是 0 就判失败、补缓冲的定时器、“复位 → 寄存器 → 缓冲区”的恢复顺序。

一次没有解释的异常：有一轮 down/up，盒子自己的 3 个 ping（载波后约 1.4–3.4 秒发出）4 秒内一个回复都没收到，紧接着电脑发过去的 3 个都回了；之后救援系统里 32 轮、Debian 里 3 轮没有再出现。当时没有抓包，原因不明。

## 5. 网页

页面是单文件 `tools/mainline/kf-rescue/www/index.html`（134,495 字节），不依赖任何库，样式和脚本都在这一个文件里；Ant Design 只用了它的设计变量（写在 `:root` 里的普通数值）。接的是 `www/cgi-bin/` 下的 CGI 脚本（status、job、flash、upload、install、run、mount、passwd、env、reboot、dump、verify）。

**页面**

- 六个页签，数字键 1–6 换：状态、内核、系统、修复、备份、控制台；右边一栏日志记着页面向设备请求了什么、设备回了什么。没有弹窗，表单内嵌。手机宽度（390 px）可用。
- 写 kfboot 和 root 固定成四步：选镜像 → 确认（写到哪里、怎么写、出了事会怎样，勾选确认）→ 写入（阶段、进度、设备的输出）→ 完成或失败（卡片上是设备的原话和下一步怎么办，不自动消失）。
- 上传之前先看文件头：uImage 的魔数、装载和入口地址（必须是 `0x01FE0000`）、类型、大小（U-Boot 最多读 32 MiB）；ext4 的魔数和卷标。填了 sha256 就先在浏览器里算整个文件，对不上不写；设备下载时 sha256 必填（设备自己下载两遍，第一遍只算 sha256）。粘贴 `sha256sum` 的整行输出也认。
- kfboot：分片传到内存再写入。root：每 8 MiB 一片直接写入，逐片和整体回读校验（第一片必须是 ext4 镜像头）。每一次写入都回读校验：U-Boot 的 crc32 之外，上传回来再算一次 sha256。
- 状态页：设备、分区表（大小是问设备要的）、已装系统。系统页：挂载根分区（只读或读写）、改 Debian 的 root 密码、全新安装 Debian 13。
- 修复页：查看和写回 U-Boot 环境（`fephy_init` / `kfboot_cmd` / `bootcmd`）。bootcmd 分三种说法：正常、不是启动 Debian 的那条、U-Boot 环境没读到（状态未知，不给按钮）。
- 备份页：19 个分区逐个导出（kfboot、root 和 17 个出厂分区），每一行是一个普通的下载链接；只用于读。不认识的分区名、带 `..` 的都被拒。
- 控制台页是命令行，正好一屏。
- 页面自己挡住、并且说明原因的几件事：root 挂载着不能写 root、不能全新安装（指去卸载）；eMMC 只读时所有写入、改密码、写回环境变量都关掉；有任务在跑时别的写入都关掉。重启和写回 bootcmd 是“再点一次确认”，8 秒不点就复原。
- 页面打开时设备上已经有任务在跑（页面刷新过，或任务是从别处开始的）：页面跟着显示它的输出。写入期间关页面，浏览器会问一句。

**全新安装 Debian 13**（“系统”页下方；步骤见 [12](12-刷机步骤-从原厂盒子到-Debian13.md) 第 8 步）

- 给文件有两种方式，跑的是同一个安装任务。**让盒子自己下载**：电脑在一个目录里起 HTTP 服务，页面填 `http://<电脑的地址>:8000`，地址后面还可以带上清单自己的 sha256（清单不是指定的那份就什么都不写）。**在浏览器里上传**：刷机包的五个文件（`SHA256SUMS-install`、`uImage-final`、`rootfs.squashfs`、`rootfs.sha256`、`kf-install.sh`），8 MiB 一片传进盒子的内存；一个文件最多 1 GiB，五个合计 1 GiB + 128 MiB，每一片都以设备当时剩余的内存为限。安装任务在五个文件已在内存里的前提下，再要一遍 squashfs 和 128 MiB 的余量（图形版合计约 1.26 GiB），不够就拒绝、什么都不写。
- 安装任务（`/usr/lib/kf-rescue/install`）：五个文件逐个和 `SHA256SUMS-install` 比对 → squashfs 只读挂载（zstd），上面盖一层内存里的可写层（overlayfs），绑上 `/dev`、`/proc`、`/sys` 和一个私有的 `/run`，**在 chroot 里运行同一份 `kf-install.sh`**（`KF_RESCUE=1`：只是开头的自我检查不同，它确认自己在救援系统里、盘是 eMMC；第 1c–7 步一行没改）→ 卸载、清临时文件。它要的文件由任务自己在 `127.0.0.1:8080` 上提供。
- 所以安装脚本只有一份，内存安装器和救援网页装出来的系统一样（在盒子上把装出来的根分区逐个文件对过清单：9348 个文件里 9 个改、1 个删、3 个增，正是安装器第 5 步说的 fstab、machine-id、ssh 密钥、`fw_env.config`、`/boot/uImage`）。
- 任务只对着 eMMC（`/dev/mmcblk0`）；根分区被挂载着、eMMC 只读、别的盘名，都拒绝启动。下载来的文件任务结束时删掉，上传的留着（盒子重启就没了）。
- 耗时（精简版，在盒子上量的）：从 URL 下载约 50 秒，上传之后再装约 30 秒。
- 从电脑上是一条命令：`python3 tools/mainline/install.py web --rescue-ip <地址>`（只检查）或 `… --write`——电脑起发布文件的 HTTP 服务、让页面开始任务、跟着看日志、经页面读回 eMMC、重启、等 sshd。盒子要先在救援系统里。

**为什么不引入组件库**：评估过 Ant Design。BusyBox httpd 不压缩响应，救援系统不联网，脚本只能原样内嵌进页面：antd 6.7.3 全量 1,473,632 字节，React 19.3.1 625,168 字节，按需打包估计 0.7–1.2 MB，空间放得下。不引入的原因是代价：多一套 Node / 打包器 / React 的构建链，几年后重建镜像时还得能跑；救援页面是系统起不来时最后能用的入口，React 应用里一处没接住的脚本异常就是白屏；日志栏和命令提示符没有现成的组件；手机上默认控件高 32 px。什么时候值得引入：救援网页要长成完整的管理控制台，或者要和别的 React 项目共用组件。

## 6. 这套 BusyBox 和 httpd 的坑

- **httpd 编了 CGI、没编基本认证时，目录地址一律 404。** 对以 `/` 结尾的地址，httpd 先接上 `index.html`，又在 `check_user_passwd()` 之前把它截掉，只在编了 `FEATURE_HTTPD_BASIC_AUTH` 时才接回去。镜像里打开了它（没有任何 `auth` 规则，不保护任何东西）。
- **CGI 应答里的字符串必须转义**：`common.sh` 的 `json_of` 逐字节处理（引号、反斜杠、制表符转义，其它控制字符写成 `\u00xx`，回车丢掉，不是合法 UTF-8 的字节丢掉）。输出里只要有一个引号（`fw_printenv` 对不存在的变量就打印 `## Error: "name" not defined`），没转义的应答就不是合法 JSON，“命令行”只报错，带引号的日志整块显示不出来。用 awk 的 `gsub` 做这件事要在替换串里多写一层反斜杠（`gsub` 里 `\\` 表示一个反斜杠）。
- 构建脚本里 `busybox --list | grep -qx` 配 `set -o pipefail` 会失败：BusyBox 一行一行地写，grep 一满就退出，BusyBox 吃到 SIGPIPE 以 141 结束。先把清单存进变量再查。
- `fw_printenv` 要在 `/var/lock` 建锁文件，initramfs 里要有这个目录。
- **这份 BusyBox 的 `test` 按 32 位比较数**（没编 `FEATURE_TEST_64`）：根分区的 7,486,837,760 字节在里面成了负数（`[ 8388608 -le 7486837760 ]` 是假）。大小比较一律走 shell 的 64 位算术（`common.sh` 的 `le` / `lt` / `ge`）。盒子上现在那一版镜像（`f467fdfb…`）带着这个缺陷：对 Debian 根分区不能导出备份、不能写入镜像、不能校验；装精简版不受影响（安装任务不经这条比较）。对着 64 MiB 的演练目标撞不上它，只有真盒子会遇到。
- 这份 BusyBox：ash 没有 `command`（用 `[ -x /bin/$tool ]`）；没有 `truncate`；`losetup` 没有偏移选项；没有 `sha256sum -c`；`find` 没有 `-type`；awk 里 `exit` 一个没定义的变量等于 `exit 0`（要写 `exit found ? 1 : 0` 配 `|| fail`）；`/dev` 用 `rbind` 绑定之后 `umount` 报 EBUSY，要先普通卸载再 `umount -l`。
- 配置文件是被 shell 读的，分区表里的括号要加引号。
- 页面的改密码在目标系统自己的 `chpasswd` 失败时退到手写哈希，“下次登录必须改”的日期原样留着——对着分发的镜像（日期是 0）这样设的密码第一次登录还会被要求改一次。三个镜像里 `chpasswd` 都在，走不到这条退路。

## 7. 工具

| 工具 | 作用 |
|---|---|
| `bash tools/mainline/run.sh kf_rescue_build.sh` | 内核、BusyBox、initramfs、镜像、容器里的演练。只重做后半段：`work/mainline/evidence/rescue/repack.sh`（不随仓库发布）——`PACK_ONLY=1` 只打包，`LINK_ONLY=1` 从 initramfs 起，`BUSYBOX_ONLY=1` 从 BusyBox 起；加 `REHEARSAL=1` 才跑演练 |
| `tools/mainline/kf_pack_recovery.py` | 把内核 + DTB 打包成 `recovery` 分区的镜像；`verify()` 是 `kf_rescue.py check` 的第一道闸 |
| `kf_rescue.py check` | 只读：镜像、备份、控制台是否空闲、盒子上 recovery 分区现在是什么、misc 是否干净。分区按两段比：镜像占的那一段和它的 sha256 比，后面那一段和原厂镜像的尾巴比（`apply` 只写镜像自己的块） |
| `kf_rescue.py test` | 镜像经 TFTP 送到 `0x2000000`，按 recovery 路径的方式 `bootm 0x2004000` 启动；在救援系统里把网页指向内存盘（`/dev/ram0..3`），由电脑上的 `kf_rescue_rehearsal.py` 跑一遍。**不写 eMMC**，退出码跟随演练的结果 |
| `kf_rescue.py apply` / `revert` | 写入 `recovery` 分区（块 `0x1800`）并两种方式回读；`--dry-run` 只走到写入之前，并把 U-Boot 读出的整个分区传回来比对。`revert` 写回原厂镜像（`work/emmc-backup/p_recovery.bin`）。闸见下 |
| `kf_rescue.py enter` / `leave` | 不接触盒子进出救援系统：往 misc 写 `boot-recovery` 再重启 / 让救援系统自己重启回 Debian |
| `kf_rescue.py installtest` | 会安装的镜像从内存启动，安装任务对着内存里的回环盘装三遍（URL、上传、`install.py web`），每遍之后读回核对，eMMC 前后比对；**不写 eMMC**。要用一个不随仓库发布的脚本 |
| `kf_rescue_rehearsal.py` | 对着救援系统的网页跑一遍：上传、乱序和错误 sha256 的拒绝、kfboot 写入并回读、root 分片与整体校验、从 URL / gzip URL 下载、misc 的引导消息清除，加挂载和改密码。容器里 `--chroot` 起自己的 httpd。**它会把页面的 kfboot 和 root 目标整个写掉**，所以目标不是 `/dev/ramN`（容器里则不是 chroot 内的文件）就拒绝 |
| `install.py web` | 经救援系统的网页全新安装，不要串口；`--test-disk /dev/loopN` 是演练用 |

`apply` 的五道闸，按顺序，任何一道不过 eMMC 都保持原样、盒子回到 Debian：

0. 经 ssh 问运行中系统自己的分区表：`mmcblk0p4`（recovery）在块 `0x1800`，38,912 块。
1. 镜像是构建出来的那一个：布局、CRC、垫片，sha256 和 `recovery.json`、`SHA256SUMS` 一致。
2. `mmc read` 读出整个分区：U-Boot 自己的 crc32 必须是原厂 recovery 的，或者分区开头是本工具以前写进去的救援镜像——不是内容不明的东西。所以另一台盒子的原厂 recovery 如果是另一个版本，要先做它自己的备份（[12](12-刷机步骤-从原厂盒子到-Debian13.md) 第 4 步）。
3. 镜像经 TFTP 传到内存：字节数和 crc32 和文件对得上。
4. 写入镜像自己的块，回读到另一个地址再比 crc32，读出的内容传回电脑算 sha256；不符时把内存里的原件写回去，再回读一次。

每次串口运行之前先跑 `kf-serial-test.py`（[10](10-工具清单.md)）。环境只在 RAM 里用 `setenv` 改，不 `saveenv`。

## 8. 刷不死的层级

1. 根分区坏 → 按键进救援，重装。
2. kfboot 里的内核坏 → 按键进救援（按键检查在 `bootcmd` 之前）。
3. `recovery` 分区也坏 → 要串口 + TFTP（`ramboot.py`）。
4. 引导程序（前 2 MiB）或 `bootargs` 坏 → 只剩 BootROM 的 USB 模式（开壳短接 R61，U 盘放 `fastboot.bin` 等固定文件），没有验证过。BootROM 按 LSADC 的电压选启动介质（启动日志 `lsadc voltage … index: 0000000B` → `Boot Media: EMMC`；标签上的 `lsadcix=11`）。
5. `baseparam`、`deviceinfo` 一带坏 → 无法恢复。`deviceinfo` 坏了丢的是因机而异的五项（MAC、STBID、deviceId、cmei、authkey）；按 U-Boot 的代码看盒子还能启动、只是换一个随机 MAC，没有实测。这也是规则里绝不可刷写 `deviceinfo` 的原因。

## 9. 引导程序：不动

引导程序在整条链里风险最高、收益最小。各条路的结论：

| 做法 | 能得到什么 | 代价与风险 | 判断 |
|---|---|---|---|
| 不动引导程序，把自己的救援镜像写进 `recovery` 分区（19 MiB；`recoverybak` 20 MiB 是 misc[`0x7c0`] == 'b' 时的备选） | 按住键上电 → 救援系统 → 刷内核、根分区、恢复 Android，不要串口 | 要写一次 `recovery` 分区（有备份 `p_recovery.bin`，可回读） | 采用 |
| 只改环境：`bootcmd` 改成先试网络启动 | 不接触盒子也能远程救援。这个 U-Boot 的命令行里一条命令失败后会继续执行下一条，KD 的“回落到 Android”靠的就是它 | 每次开机多等一次 TFTP 超时；要设 `netretry=no`，否则没有服务器时会一直重试 | 可选的补充，没有做 |
| 二进制补丁 `p_fastboot.bin` | 改默认环境、屏蔽按键逻辑这类小改动 | 没有这个构建的源码；镜像末尾有 1039 KiB 空余，但 SDK 部分运行时自搬移、全局变量走 GOT；镜像里没有 TCP，做不出网页 | 不值得 |
| 用公开的 SDK 源码重编 | — | 公开的 SDK 树（`84896150/HiSTBLinuxV100R005C00SPC060-Hi3798MV320`）里引导程序是 U-Boot 3.3.0 的底子，`board/` 和 `include/configs/` 没有 MV320；盒子里的 2022.07 来自更新的、不公开的 SDK（原厂 SDK 串 `HiHuanglong_V100R009C01SPC023`） | 走不通 |
| 换成主线 U-Boot | hush 脚本、bootmenu、USB 存储 gadget（第二个 USB 口是 OTG 控制器）、环境文件 | MV300 上有人做了（`hataketsu/hi3798mv300-mainline`），MV320 没人做；网卡、eMMC、时钟的驱动都要移植。写坏引导程序后的退路是第 8 节第 4 条，没有验证过 | 不建议 |

## 10. 验证范围

**在盒子上验过的**（12-08 起的各版救援镜像；最后写进分区的是 `f467fdfb…`）：

- 从内存启动，按按键路径的条件（五个寄存器是上电默认值），网口每次都正常；网页演练 53 项全过（分片上传、该拒绝的输入、写入并逐片回读校验、从 URL 下载、misc 的处理、挂载根分区和改密码）。
- 写入 `recovery` 分区，U-Boot 回读的 crc32 和传回电脑的 sha256 都和镜像一致。
- 从分区启动：经 misc 的引导消息（`enter` / `leave`）多版都验过；按住板上的键上电在 12-08、12-09 的两版上通过。之后的版本启动路径没动，但没有再按过。
- 带驱动修正的版本上 down/up 32 轮（第 4 节）。
- 安装演练 `installtest` 37 项：对着内存盘装三遍，每遍之后读回核对，真实 eMMC 前后一致。
- 真用一次：精简版经这一页全新安装并重启进新系统。
- 备份按名字导出：`cgi-bin/dump?part=deviceinfo&size=64` 答应的 64 字节和 Debian 里读 `mmcblk0p5` 的一致。

**只在容器里验过的**：

- 现在的镜像 `2b49c1b5…`。它和 `f467fdfb…` 差四处：安装上限放到 1 GiB / 1 GiB + 128 MiB（旧版 256 MiB / 512 MiB，装不了图形版）；根分区大小的比较（第 6 节的 32 位缺陷）；init 从 `deviceinfo` 给 eth0 设地址（旧版的地址在板级文件里）；内核按新的板级文件重编（救援内核的配置没变）。容器里：构建脚本自带的演练，安装任务对着精简版、图形版各装两遍（65 项），页面的浏览器测试（真 CGI、手机宽度、模拟 CGI 共 167 项）。
- 备用地址 `192.168.99.1`：把 init 的原文对着四种网络各跑一遍（没有 DHCP 服务器、有、慢的服务器、没有但配了备用网关），都符合预期。“真的没有 DHCP 服务器”没法在这台盒子上试（它的网线接着路由器）；要试就拔掉网线、按住键上电，电脑直接接盒子并设成 `192.168.99.x`，打开 `http://192.168.99.1/`。
- 图形版的全新安装。

**没有做的**

- `2b49c1b5…` 没有在盒子上启动过。第一次上盒子：先 `kf_rescue.py test`（从内存启动、演练），再 `apply`。
- `installtest` 没有在 `f467fdfb…` 上重跑（安装任务脚本在那之后没改）。
- 按住键上电没有在 `f467fdfb…` 和 `2b49c1b5…` 上试。
- 第 4 节末尾那一次 ping 异常没有解释。
- 真的拔插网线、EEE、IPv6、VLAN、网桥都没有试过。
- 修好的探针垫片没有在盒子上跑过。
