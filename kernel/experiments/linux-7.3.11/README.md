# Linux 7.3.11 LTS liuqin 候选

本目录将日用 `7.3.7-liuqin-upstream2` + `0037`（天马屏触控固件自动选择）与 `CONFIG_NFT_FIB_*` 重放至官方 **[Linux 7.3.11 LTS](https://cdn.kernel.org/pub/linux/kernel/v7.x/ChangeLog-7.3.11)**（SHA256 `8113b22d…`），并在 `media-stack/` 叠加 2026-12-28 精选审计的 `wkai343/liuqin-linux-kit@4142bd5` 与 `Seeker0472/liuqin-nixos@ed3f04cb` 低风险修复（`7.3.11-liuqin-upstream1`）。

## 相对 7.3.7 的队列变化

- **吸收 Linux 7.3.8–7.3.11 LTS 上游修复**：含 FastRPC 7 项修复（防挂死/初始化竞态/泄漏）、AudioReach S24_LE 32-bit 容器与路线修复、SoundWire 关时钟前关中断、Adreno A6xx/A730 挂起重置抢占记录与 GMU 关电检查、QCOM GENI SPI 关机静默、hci_qca 防重开失败误用、DWC3 gadget 退出 UAF、UFS 6 项 PM 恢复修复。
- **移除 1 份已进上游补丁**：`0020-audio-clock-probe-order.patch` 已随 Linux 7.3.8（`1826067b4664`）进入主线。
- **重放 2 份相邻改动补丁**：`0004-audio.patch`（保留本机 Q27 `q_factor` 契约并吸收 7.3.8 32-bit 容器修复）、`0032-gpu-cx-corner.patch`（上下文刷新）。
- **新增配置**：`CONFIG_NFT_FIB{,_IPV4,_IPV6,_INET}=m`（修复 `firewalld` 默认 `IPv6_rpfilter=strict`）、`CONFIG_HOTPLUG_PCI=y` + `CONFIG_HOTPLUG_PCI_PCIE=y`（允许 WLAN 桥进 D3cold）、`CONFIG_LRU_GEN=y` + `CONFIG_LRU_GEN_ENABLED=y`（MGLRU）。
- **新增附加补丁（`media-stack/patches/0013`–`0034`）**：
  - `0013`–`0014`：SoundWire v1.7 CPU1 命令 FIFO（kit `0054`）+ 自动枚举中断确认（nixos `0635`）；
  - `0015`–`0019`：DPU 清理残留 teardown flush（kit `0059`）、双 DSI 单次刷新（kit `0064`）、A730 抢占恢复 bank 模式（kit `0062`）、A730 5s 计算超时（kit `0063`）、GMU OOB 超时调用方日志与初始化失败同步放票（kit `0082` 增量）；
  - `0020`–`0024`：SM8450 CDSP→DDR interconnect（nixos `0235`）、SM8475 GPIO80 phase_flag（nixos `996345cb`）、UFS 独立 ICE 运行时 PM 联动（nixos `0295`）、QRTR 注册/MHI 重启 HELLO 顺序（nixos `0316`）、专用电平唤醒中断保屏蔽防 PCIe WAKE# 风暴（nixos `0345`）；
  - `0025`–`0027`：NT36523 卸载释放传输缓冲（nixos `bfe56dbc`）、KTZ8866 背光写错误上报与先写亮度再使能（nixos `d19188ff`）、q6apm 等 GPR 回调就绪再查 DSP 状态（nixos `0615`）；
  - `0028`–`0031`：SNPS PHY 重试中继器退出（nixos `0705`）、UCSI/Type-C/battmgr CC 方向工作休眠冻结与 FSA4480 重试（nixos `0725`）、DWC3 Liuqin HS PHY 休眠与 xHCI 全掉电恢复标记（nixos `0735`/`0736`）；
  - `0034`：关闭 `mpss_mem`（306 MiB）释放未用基带预留内存（经 `OS3.0.7.0` 原厂 DTBO `entry 15` `fragment@51/52` 核对，保留 `remoteproc_mpss` 禁用状态与引用）。
