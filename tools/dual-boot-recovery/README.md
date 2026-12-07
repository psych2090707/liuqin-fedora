# tools/dual-boot-recovery — 路线 3 原生触控 Recovery 与双系统切换工具

本目录实现小米平板 6 Pro（`liuqin`）**脱离电脑、脱离键盘套、HyperOS 免 Root** 的路线 3 双系统切换方案：

- 正常开机从 `boot_a` 直接进入默认系统（HyperOS 3 或 Fedora 45）；
- 切换系统时从系统内重启或按「电源 + 音量上」进入固定在 `recovery_a` 的原生 Linux 触控 Recovery（LVGL 9.6.0 中文界面 + 华星/天马触屏 + 音量/电源键兜底），校验并切换 `boot_a` 后自动清理 `misc` BCB 并重启进入目标系统。

## 目录结构

| 路径 | 职责 | 许可与来源 |
|---|---|---|
| `ui/` | LVGL 9.6.0 中文触控/按键界面与 `liuqin-ui-power` | MIT；复用 `wkai343/liuqin-linux-kit@4142bd5` `device/recovery/ui/`，含 Noto Sans SC OFL 子集字体 |
| `daemon/` | 静态 C11 切换与 BCB 守卫守护进程 `liuqin-recovery-daemon` + ASan/UBSan 单元测试 | MIT；实现 `/run/liuqin-recovery-ui.sock` 全套协议、`BLKROSET` 封存、写后全分区回读校验与失败自动回滚 |
| `kernel/` | 精简版 Linux 7.3.7 Recovery 内核构建脚本、`recovery.config`、`native-display-overlay.dts`、触控衔接模块 `liuqin_bootloader_panel.ko` | MIT / GPL-2.0；基于本仓库 7.3.7 补丁队列与 `liuqin-linux-kit` 衔接补丁 |
| `initramfs/` | Recovery PID 1 `/init`（等待 simplefb/UFS、加载触控衔接模块、启动守护进程与 LVGL UI） | MIT |
| `fedora/` | Fedora 侧辅助工具：`liuqin-reboot-recovery`（安全写 `misc` BCB 进 Recovery）、`liuqin-boot-store`（管理 `linux_boot` 引导仓库）、桌面快捷方式 | MIT |
| `build-recovery.py` | 离线组装 RAM 试跑镜像 `recovery-ram.img` 与固定封装镜像 `recovery-fixed.img`（v2 + 内嵌 DTBO + RSA2048 AVB Hash Footer） | MIT |
| `inspect-hyperos-rom.py` | 离线核验并提取小米 Fastboot `.tgz`（如 `OS3.0.7.0.VMYCNXM`）的关键启动/固件/AVB 元数据 | MIT |

## 离线构建与测试流程

```sh
# 1. 构建并测试切换守护进程（主机 ASan/UBSan + 静态 ARM64）
python3 tools/dual-boot-recovery/daemon/test_daemon.py out/dual-boot/build/daemon-host/liuqin-recovery-daemon

# 2. 构建精简 Linux 7.3.7 Recovery 内核与触控衔接模块
bash tools/dual-boot-recovery/kernel/build-recovery-kernel.sh

# 3. 组装 RAM 试跑版 Recovery（及带 --dtbo 的固定版 recovery_a）
python3 tools/dual-boot-recovery/build-recovery.py \
  --out out/dual-boot/recovery-images
```

完整设计、分区规划、兼容检查和阶段验收见 tasks/dual-boot-recovery/PLAN.md。
