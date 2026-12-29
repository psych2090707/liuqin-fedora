# 构建说明

公开仓库保留维护中的源码、配置、补丁和构建脚本。Release 的源码附件提供本版使用的上游源码和本地构建材料，版本以附件清单为准。

## 构建内核

本版采用 kernel.org 的 Linux 7.3.7。使用 `kernel/experiments/linux-7.3.7/build.sh` 并传入 `LIUQIN_731_ADDON="$PWD/kernel/experiments/linux-7.3.7/media-stack"`，按队列重放设备适配、Ubuntu liuqin 增量、天马/华星触控自动选择（`0037`）、`CONFIG_NFT_FIB_*=m`、`kit-fixes/`（GMU HFI / WCN6855 蓝牙加固）与 `media-stack/`（前后摄 IFE680 硬件 ISP + GT9764 AF + 闪光灯 + Iris2 安全硬编与 DRC 修复 + LPASS 投票顺序），输出 `7.3.7-liuqin-upstream3`。完整镜像与内核 RPM 均传 `--bootargs kernel/experiments/linux-7.3.7/media-stack/bootargs.txt` 与 `--standby-dt`。源码归档摘要在 `kernel/experiments/linux-7.3.7/source.json`，最终配置及 GNU Build ID 随版本提供。

把 Release 附件 `linux-7.3.7.tar.xz` 放到 `out/kernel-stable-upgrade/downloads/`。内核编译使用无空格的独立工作目录。

## 构建路线 3 双系统原生触控 Recovery

双系统切换组件全部开源，位于 `tools/dual-boot-recovery/`：
1. `daemon/`：静态 C11 守护进程 `liuqin-recovery-daemon` 与主机 ASan/UBSan 单元测试；
2. `ui/`：LVGL 9.6.0 中文触控/按键界面与 `liuqin-ui-power`；
3. `kernel/`：精简 Linux 7.3.7 Recovery 内核与 `liuqin_bootloader_panel.ko`；
4. `build-recovery.py`：组装 `recovery-ram.img`（用于 RAM 试跑或公开导出去固件模板 `recovery-ram.base.img`）及本地注入原厂 `dtbo.img` + AVB RSA2048 签名的 `recovery-fixed.img`。

## 构建用户空间

`mkosi/` 默认使用 Fedora 45 / GNOME；基础账户默认 `user`。完整镜像由 `scripts/build-image.sh` 注入内核/设备包（含 `liuqin-audio 0.6.4-1` 与 `liuqin-device-support 0.6.0-9`）、相机 EEPROM 校准覆盖层、Showtime `liuqin-video` 包装器、亮度持久化扩展、预编 `libadwaita`/`libwacom 2.20.1`/`mutter 51.2-1.fc45.liuqin1` 补丁包、官方 `gnome-shell 51.2` 及 `/etc/dnf/versionlock.toml`，公开默认值通过 `--public-image --user user` 选择。

电源服务先用 `scripts/build-powerd.sh` 构建并运行 27 项状态机与调度测试。设备和移动栈软件包的配方在 `packaging/`，构建入口在 `scripts/`。

## 准备公开包（完整从头镜像 + 无损增量包）

发布者先在构建主机生成完整候选并验证，再用 `tools/release/prepare-image.py export --stock-audio DIR --recovery-ram recovery-ram.img` 生成去固件的完整基础包，并用 `tools/release/prepare-image.py export-update` 导出 `liuqin-public-update/1` 无损增量基础包（含 `boot.base.img`、`installer.base.img`、`recovery-ram.base.img`、`kernel-modules.tar.gz`、`rpm-updates.tar.gz`、`rootfs-overlay.tar.gz`）。导出会移除全部受限厂商固件与原厂扬声器调音，并拦截任何 `liuqin-firmware` RPM 与受保护用户路径；小米专有 `dtbo.img`、HyperOS `boot.img` 与私人 AVB 密钥绝不进入公开包。

## 检查产物

已有检查覆盖 ext4 一致性、必要目录、内核与模块匹配、Android v2 结构、去固件/补齐往返、单/双系统布局规划与 fake-fastboot 演练。回归入口：

```sh
scripts/check-docs.sh --quiet
sh tests/installer/run-all.sh
python3 tests/release/test-public-image.py --help
```

测试只操作临时文件和模拟 Fastboot。实机首次安装、唤醒、续航和恢复测试仍须分别记录，不能由离线通过代替。
