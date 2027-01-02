# Liuqin Fedora

**适用于小米平板 6 Pro（liuqin / SM8475）的 Fedora Linux 移植项目。**

当前版本基于 Fedora 45、GNOME 51.2 和 Linux 7.3.7（`7.3.7-liuqin-upstream3`），**同时提供 Linux 单系统、HyperOS + Fedora 脱电脑双系统（路线 3 固定原生触控 Recovery）的完整安装镜像，以及面向已刷机用户的无损增量更新包（`liuqin-public-update/1`）**。

**[下载 v0.3.1 维护增量包并查看修复说明](https://github.com/psych2090707/liuqin-fedora/releases/tag/v0.3.1)** · 2027-01-02（完整基础包复用 [v0.3.0](https://github.com/psych2090707/liuqin-fedora/releases/tag/v0.3.0)）

- **`v0.3.1` 社区问题修复（增量维护小版本，仅 ~76 MiB）**：修复双系统安装器 RAM 镜像缺少 `/dev/disk/by-partlabel/recovery_a` 软链与非 256 GB 机型默认余量布局被 `confirm_plan` 拦截；`usb0` 默认划入 `firewalld` `trusted` 区域修复 USB DHCP；补齐 `/etc/environment.d/50-liuqin-gnome-render.conf`（`GDK_DISABLE=dmabuf`）使补丁版 `libadwaita` 真正生效；放宽前后摄校准服务超时至 30 s 并加入 I2C 读取重试；更新 `/usr/lib/clock-epoch` 避免无网冷启动时 `rpm-sequoia` 拒认新签名 RPM；安装器 `tar` 补 `--selinux`、修复 Windows `openssl passwd -6 -stdin` 字节输入；`prepare` 新增 `--update-base` 支持已有 `v0.3.0` 基础包离线叠加补丁免重下 2.6 GiB。

- **天马屏 & 华星屏触控固件自动选择**：桌面内核 `7.3.7-liuqin-upstream3` 与触控 Recovery 内核同步按启动参数自动切换 `mdss_dsi_m81_36_02_0a`（天马 `fw_tm.bin`）与 `mdss_dsi_m81_42_02_0b`（华星 `fw_csot.bin`），修复天马屏半屏触控与手写笔镜像反转。
- **首次同时提供无损增量更新包（`liuqin-public-update/1`）**：已刷 `v0.2.0-beta.1` 的单/双系统用户可选择电脑端 `liuqin-install.py update` 或平板机内 `sudo liuqin-apply-update` 无损升级，不动分区表、不清 `userdata`、不碰 `/home` 与密码，自动保留旧模块与回退槽。
- **声音调音升级（`liuqin-audio 0.6.4-1`）**：修正横屏左右声道分组（`TL+TR` 左 / `BL+BR` 右）与 4.0 映射，并新增系统级 WirePlumber 内联扬声器 EQ（客观实测 `250 Hz→4 kHz` 倾斜降低 `11.4 dB`，零额外虚拟设备、不影响外接音频）。
- **手写笔崩溃修复与 GNOME 51.2**：预装合入 4 项上游追踪 Wayland 手写笔/光标 `SIGSEGV` 修复的 `mutter-51.2-1.fc45.liuqin1`、官方 `gnome-shell 51.2`（含登录/密码框修复）与 `libwacom 2.20.1-1.fc45.liuqin1`，与 `libadwaita`、`libcamera*` 一并加入 `/etc/dnf/versionlock.toml` 保护。
- **16 天长跑验证与日常细节打磨**：`7.3.7` 基线实测连续运行 16 天零重启、零睡死，纯电池长睡 `0.33–0.40%/h`；内核启用 `CONFIG_NFT_FIB_*=m` 修复 `firewalld` 默认 `IPv6_rpfilter=strict` 开机退出；`liuqin-powerd` 改为事件驱动自适应唤醒（熄屏空闲 0 ticks/10s）并放行多会话挂起；新增 PMK8350 离线走时恢复、登录前背光恢复、无 EDID 亮度持久化扩展与屏幕键盘 `NO_EMOJI` 缓存修复。

## 键盘新视觉

![Liuqin 键盘随GNOME主题色变化](docs/assets/keyboard-themes.png)

键盘跟随 GNOME 的明暗模式与强调色变化。五行电脑键布局，圆角字母键与胶囊动作键混排，拼音与候选词放在同一条输入栏；保留 Ctrl、Super、Alt、Fn 和方向键。

吸附键盘套时不自动弹出，需要时仍可从底部上滑唤出。扩展已预装，[点击查看启用方法](OPTIONAL.md#定制屏幕键盘实验性)。

## 安装（支持单系统 & 双系统）

### 交给 AI 辅助安装

将下面的指令复制给**能够访问本机终端的 AI 编程助手**：

```text
请协助我在小米平板 6 Pro（liuqin）上安装此仓库的 Fedora（单系统或路线 3 双系统）：
https://github.com/psych2090707/liuqin-fedora

先阅读仓库的 README.md、INSTALL.md 和 AGENTS.md，按文档使用 Releases 中对应版本的安装工具。先向我确认是要安装 Linux 单系统（--layout linux-only）还是 HyperOS + Fedora 双系统（--layout dual-boot，及希望给 Android 留多大空间）。根据我的电脑系统和设备状态，完成环境检查、文件校验、固件/原厂 ROM 本地准备、备份和安装演练（dry-run），然后告诉我检查结果和下一步操作。任何实际刷写、清除数据或修改分区的操作，都必须先取得我的明确确认；遇到型号、分区布局或校验不符时停止，不要自行猜测或绕过检查。
```

### 手动安装

1. **确认设备**：仅适用于小米平板 6 Pro（`liuqin`），需要事先解锁 Bootloader。
2. **获取文件**：从 [v0.3.1 发布页](https://github.com/psych2090707/liuqin-fedora/releases/tag/v0.3.1) 下载工具源码与无损增量补丁包（`liuqin-update-v0.3.1-base.tar.gz`，约 76 MiB）；首次从原厂安装的用户按 `INSTALL.md` 使用 `v0.3.1` 的 `liuqin-install.py fetch` 会自动拉取 `v0.3.0` 完整基础包与 `v0.3.1` 补丁包（已有 `v0.3.0` 基础包的用户无需重下 2.6 GiB）。GitHub 自动生成的 *Source code* 压缩包不是系统镜像。
3. **运行安装工具**：在 Windows 11 或 Linux 电脑上解压安装包，进入其目录，先检查安装环境：
   - Windows：`powershell -ExecutionPolicy Bypass -File install-liuqin.ps1 doctor`
   - Linux：`python3 liuqin-install.py doctor`
4. **选择单系统或双系统**：
   - **单系统（`--layout linux-only`）**：清空 `userdata`，全盘安装 Fedora 45。
   - **路线 3 双系统（`--layout dual-boot`）**：在 `prepare` 阶段额外传入本机对应的 HyperOS Fastboot 原厂 `.tgz`（或提取出的 `dtbo.img` + `boot.img`），在本地生成专属 `recovery-fixed.img`（不公开分发小米专有 DTBO），支持自定义 Android/Linux 空间比例（如 `--android-size 50%`）。
5. **按步骤安装与登录**：继续阅读 [INSTALL.md](INSTALL.md)，完成固件补齐、设置密码、演练（`--dry-run`）与正式写入。首次使用账户 `user` 和准备阶段设置的密码登录。

> **风险提示**：无论是单系统还是首次切分双系统，都会改写分区表并清空现有 `userdata`；请先将照片与应用数据备份到平板之外。

## 硬件支持

显示、触屏、Wi-Fi、防火墙默认严格模式、磁吸键盘、触控笔、前后双摄（IFE680 硬件 ISP + 自动对焦 + 闪光灯）、Iris2 4K 60fps 硬编/硬解、Showtime 无撕裂回放、四声道扬声器与系统级 EQ、PMK8350 离线走时恢复、亮度持久化、16 天长待机（`0.33–0.40%/h`）与路线 3 脱电脑双系统切换均已在维护者实机验证；多位社区用户也已使用公共安装器在原厂机上实刷过 `v0.2.0-beta.1`。公开安装包的自动旋转（SLPI）仍默认关闭以防与不同版本底包失配。

扬声器四声道调音已纳入本地准备流程，所需文件见 [原厂调音说明](STOCK-AUDIO.md)。

具体支持范围、已知问题与测试状态见 [HARDWARE.md](HARDWARE.md)。可选的屏幕键盘和外观定制见 [OPTIONAL.md](OPTIONAL.md)。

## 构建与维护

如果需要自行构建镜像或修改设备补丁，请从 [BUILD.md](BUILD.md) 开始。对应的内核源码、补丁和第三方组件见 [SOURCES.md](SOURCES.md)。系统日常更新与软件管理可参考 [GENERAL-RECOMMENDATIONS.md](GENERAL-RECOMMENDATIONS.md)。

遇到问题可在 [Issues](https://github.com/psych2090707/liuqin-fedora/issues) 反馈，提交前请阅读 [SUPPORT.md](SUPPORT.md)。

## 来源与说明

设备适配主要参考 [xiaomipad-6pro-mainline](https://github.com/yzddmr6/xiaomipad-6pro-mainline)、[linux-sm8450-liuqin](https://github.com/yzddmr6/linux-sm8450-liuqin)、[liuqin-linux-kit](https://github.com/wkai343/liuqin-linux-kit) 和 [liuqin-nixos](https://github.com/Seeker0472/liuqin-nixos)；Fedora 构建参考 [pipa-fedora-builder-43](https://github.com/rr1111/pipa-fedora-builder-43)。各组件保留其原有许可证，详见 [NOTICE](NOTICE) 和 `LICENSES/`。

这是个人维护的社区项目。安装方式与硬件支持情况随版本记录在 [INSTALL.md](INSTALL.md) 和 [HARDWARE.md](HARDWARE.md)。
