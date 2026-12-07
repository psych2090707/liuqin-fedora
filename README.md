# Liuqin Fedora

**适用于小米平板 6 Pro（liuqin / SM8475）的 Fedora Linux 移植项目。**

当前版本基于 Fedora 45、GNOME 51 和 Linux 7.3.7（`7.3.7-liuqin-upstream2`），**同时提供 Linux 单系统与 HyperOS + Fedora 脱电脑双系统（路线 3 固定原生触控 Recovery）安装方案**。

**[下载 v0.2.0-beta.1 并查看更新说明](https://github.com/psych2090707/liuqin-fedora/releases/tag/v0.2.0-beta.1)** · 2026-12-07 · 里程碑测试预发布（Pre-release）

- **单系统 & 脱电脑双系统二合一**：`liuqin-install.py` 同时支持 `--layout linux-only`（全盘单系统）与 `--layout dual-boot`（路线 3 双系统：在固定原生触控 `recovery_a` 内直接手指点按切换 Fedora 与 HyperOS，无需电脑、无需键盘套、HyperOS 免 Root，支持 128G/256G/512G 自定义分区比例）。
- **Linux 7.3.7 相机与硬编/硬解全栈**：前摄 IMX596 + 后摄 S5KJN1 均启用 IFE680 硬件 ISP 与开机自动读取本机 EEPROM 校准，支持后摄 GT9764 自动对焦（退流下电）与闪光灯、Iris2 H.264/H.265 4K 60fps 安全硬件编码，并修复 Showtime 硬解 `seek(0)` 卡死与 60fps 播放撕裂。
- **声音削波与 GTK 色块修复**：`liuqin-audio 0.6.3` 将 CS35L41 数字增益从 `+12 dB` 削波改回 `0 dB` 并开启 DRE 与动态硬件噪声门；镜像预装带 `FD_MESA_DEBUG=flush` 构造器的补丁版 `libadwaita`（与 `libwacom*`、`libcamera*` 一并加入 `dnf versionlock` 保护）。
- **延续低功耗待机与输入体验**：保留 `--standby-dt` 5 项低待机设备树修正与正式版挂起关无线钩子 `55-liuqin-radio-off`，预装定制屏幕键盘 v10（修复中文退格）与触控笔电量顶栏扩展。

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
2. **获取文件**：从 [v0.2.0-beta.1 发布页](https://github.com/psych2090707/liuqin-fedora/releases/tag/v0.2.0-beta.1) 下载两个 `*-base.tar.part-*` 分卷和 `BASE.SHA256`，按发布说明合并并校验。GitHub 自动生成的 *Source code* 压缩包不是系统镜像。
3. **运行安装工具**：在 Windows 11 或 Linux 电脑上解压安装包，进入其目录，先检查安装环境：
   - Windows：`powershell -ExecutionPolicy Bypass -File install-liuqin.ps1 doctor`
   - Linux：`python3 liuqin-install.py doctor`
4. **选择单系统或双系统**：
   - **单系统（`--layout linux-only`）**：清空 `userdata`，全盘安装 Fedora 45。
   - **路线 3 双系统（`--layout dual-boot`）**：在 `prepare` 阶段额外传入本机对应的 HyperOS Fastboot 原厂 `.tgz`（或提取出的 `dtbo.img` + `boot.img`），在本地生成专属 `recovery-fixed.img`（不公开分发小米专有 DTBO），支持自定义 Android/Linux 空间比例（如 `--android-size 50%`）。
5. **按步骤安装与登录**：继续阅读 [INSTALL.md](INSTALL.md)，完成固件补齐、设置密码、演练（`--dry-run`）与正式写入。首次使用账户 `user` 和准备阶段设置的密码登录。

> **风险提示**：无论是单系统还是首次切分双系统，都会改写分区表并清空现有 `userdata`；请先将照片与应用数据备份到平板之外。

## 硬件支持

显示、触屏、Wi-Fi、磁吸键盘、触控笔、前后双摄（IFE680 硬件 ISP + 自动对焦 + 闪光灯）、Iris2 4K 60fps 硬编/硬解、Showtime 无撕裂回放、四声道扬声器与路线 3 脱电脑双系统切换均已在维护者实机验证。公开安装包的自动旋转（SLPI）仍默认关闭以防与不同版本底包失配，7.3.7 内核下的长时纯电池待机仍待复测。

扬声器四声道调音已纳入本地准备流程，所需文件见 [原厂调音说明](STOCK-AUDIO.md)。

具体支持范围、已知问题与测试状态见 [HARDWARE.md](HARDWARE.md)。可选的屏幕键盘和外观定制见 [OPTIONAL.md](OPTIONAL.md)。

## 构建与维护

如果需要自行构建镜像或修改设备补丁，请从 [BUILD.md](BUILD.md) 开始。对应的内核源码、补丁和第三方组件见 [SOURCES.md](SOURCES.md)。系统日常更新与软件管理可参考 [GENERAL-RECOMMENDATIONS.md](GENERAL-RECOMMENDATIONS.md)。

遇到问题可在 [Issues](https://github.com/psych2090707/liuqin-fedora/issues) 反馈，提交前请阅读 [SUPPORT.md](SUPPORT.md)。

## 来源与说明

设备适配主要参考 [xiaomipad-6pro-mainline](https://github.com/yzddmr6/xiaomipad-6pro-mainline)、[linux-sm8450-liuqin](https://github.com/yzddmr6/linux-sm8450-liuqin)、[liuqin-linux-kit](https://github.com/wkai343/liuqin-linux-kit) 和 [liuqin-nixos](https://github.com/Seeker0472/liuqin-nixos)；Fedora 构建参考 [pipa-fedora-builder-43](https://github.com/rr1111/pipa-fedora-builder-43)。各组件保留其原有许可证，详见 [NOTICE](NOTICE) 和 `LICENSES/`。

这是个人维护的社区项目。安装方式与硬件支持情况随版本记录在 [INSTALL.md](INSTALL.md) 和 [HARDWARE.md](HARDWARE.md)。
