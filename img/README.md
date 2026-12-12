# 现成的镜像

编译好的镜像不放在仓库里，放在本仓库的 [Releases](../../../releases)。三个文件，都用 `tar -xzf` 解压。

<!-- files: start -->
| 文件 | 大小 | SHA-256 |
|---|---|---|
| `kf-flash-kit-20261210.tar.gz` | 184 MB | `60d1464d98536c9c1f2f2223edb7efbf6044800384820dd12eee7287dad62357` |
| `kf-debian13-slim-20261210.tar.gz` | 63 MB | `d21f0863a18a5659c9da4080a233108f276c1717f5447379e41b6cc393d44739` |
| `kf-debian13-desktop-20261210.tar.gz` | 606 MB | `07e65b02e001154eefbebfe8cfe72278740209ed61fca4960c01056b8eb202a7` |
<!-- files: end -->

`SHA256SUMS` 在这个目录里，随仓库一起走，所以校验值不依赖下载页。

## 每个文件是什么

| 文件 | 用在哪一步 | 解压到哪里 | 里面是什么 |
|---|---|---|---|
| 刷机套件 | 第 5 步（代替编译）；第 6、7 步用 | `work/` | 安装器系统的内核、完整版的根文件系统和它的清单、密码文件，救援镜像和它的清单 |
| 精简版刷机包 | 第 8 步 | 任意目录，比如 `work/release/` | 八个文件：救援网页“全新安装”要的五个、软件包清单、说明（默认密码写在里面）、校验清单 |
| 图形版刷机包 | 第 8 步 | 同上 | 同上 |

从一台原厂盒子刷到精简版或图形版，三个文件都要：第 6、7 步是绕路，要先用套件里的完整版把救援镜像写进去（见[首页](../README.md#流程)）。

## 怎么用

```sh
# 1. 校验：三个文件和这个目录里的 SHA256SUMS 放在同一个目录
shasum -a 256 -c SHA256SUMS            # Linux 上是 sha256sum -c SHA256SUMS

# 2. 套件解压到 work/，让工具做检查（在项目根目录）
mkdir -p work
tar -xzf kf-flash-kit-<日期>.tar.gz -C work
python3 tools/mainline/install.py stage
python3 tools/mainline/install.py check

# 3. 刷机包解压出来，第 8 步在救援网页里用
mkdir -p work/release
tar -xzf kf-debian13-<slim 或 desktop>-<日期>.tar.gz -C work/release
```

- 用 `tar` 解压套件，不要用别的工具再复制里面的文件：工具靠文件的时间判断密码文件是不是比根文件系统新。
- 套件里的安装器镜像不带电脑的地址（2026-12-11 重编的）：第 6 步运行时，工具把这台电脑的地址填进它暂存的那一份，电脑可以是任何地址（见[首页的“地址”](../README.md#地址)）。
- 之后和第 6 步起相同。

## 状态

两个刷机包和套件里的根文件系统、救援镜像是 2026-12-10 构建的；套件里的安装器镜像是 2026-12-11 重编的（不带电脑的地址），套件随之在那天重新打过。**都没有在真盒子上启动过**，只在容器、演练和模拟器里验证过。套件本身验证到工具这一层：解压到空目录后 `install.py stage`、`check` 通过，`kf_rescue.py` 里不碰盒子的检查通过。全部的验证状态在[首页的“先读这几件事”](../README.md#先读这几件事)。

镜像的内容在发布前逐个文件查过，不含任何一台具体盒子的标识，也不含账号。

## 来源与许可

Debian 的软件包按各自的许可证分发，版权说明在系统里的 `/usr/share/doc/*/copyright`。内核是 Linux（GPL 2）加 [HG680KD-Mainline](https://github.com/HELPMEEADICE/HG680KD-Mainline) 的补丁和驱动。镜像里带着原厂的蓝牙固件（Realtek RTL8761BTV），它是厂商的二进制文件，不在这些许可之下。镜像里本项目写的脚本（`kf-install.sh`、`kf-mac`、`kf-frontled.py` 等）按 [GNU AGPL 第 3 版](../LICENSE) 或更新版本发布，源码在仓库的 `tools/mainline/`。
