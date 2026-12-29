# 对应源码

Release 同时提供系统下载和源码材料。安装系统只需要基础镜像分卷；想研究、修改或重新构建时，再下载下面的源码附件。

## 项目代码

本仓库包含本版使用的构建脚本、设备配置、双系统触控 Recovery 源码（`tools/dual-boot-recovery/`）和本地补丁。公开历史从首次整理后的版本开始，上游版权、文件级许可和来源说明保留。

## 内核

`linux-7.3.7.tar.xz` 是对应的原始完整源码（同时用于桌面内核 `7.3.7-liuqin-upstream3` 与路线 3 Recovery 内核 `7.3.7-liuqin-recovery`）。使用 `kernel/experiments/linux-7.3.7/build.sh` 与 `tools/dual-boot-recovery/kernel/build-recovery-kernel.sh` 重建对应内核。Linux 内核和衍生补丁遵循 GPL-2.0 及各文件标明的许可。

## 本地组件

`sources-local.tar.zst` 收录移动栈的原始源码和补丁、设备工程的开源部分、AudioReach topology、BusyBox、AOSP mkbootimg、Rust 依赖、时钟/`libwacom 2.20.1`/`libadwaita`/`libcamera`/`mutter 51.2-1.fc45.liuqin1` 补丁构建输入，以及 `kernel-final.config` 与 `kernel-build.json`。各组件保留原有版权和许可证。

## Fedora 软件包

本版沿用 `alpha.2` 的 Fedora 基础软件包版本并同步升级官方 `gnome-shell-51.2-1.fc45` / `mutter-51.2-1.fc45` / `libwacom-2.20.1-1.fc45`；`libadwaita-1.10.0-2.fc45.src.rpm`、`libcamera` 基线包与其余 610 个 GPL/LGPL 源 RPM 继续由 [alpha.2 源码分卷](https://github.com/psych2090707/liuqin-fedora/releases/tag/v0.1.0-alpha.2) 提供；本版新增的 `mutter-51.2-1.fc45.src.rpm` 与 `libwacom-2.20.1-1.fc45.src.rpm` 补丁及构建配方均位于公开仓库及 `sources-local.tar.zst`（官方 `gnome-shell-51.2-1.fc45.src.rpm` 来自 Fedora 45 Koji）。

## 许可

根目录 [LICENSE](LICENSE) 用于项目原创代码。内核、LVGL、cJSON、Noto Sans SC 字体子集、GNOME 衍生资源、传感器栈、指纹组件和其他第三方材料各自保留原许可；[NOTICE](NOTICE)、`LICENSES/` 及相应源码里的声明给出详细信息。

厂商固件与小米原厂 ROM 仍归其所有者。使用者在自己的电脑上补入固件、原厂 `dtbo.img`/Android `boot.img` 与个人密码后生成的 `prepared/` 安装包留作自用，不属于本项目公开下载的附件。
