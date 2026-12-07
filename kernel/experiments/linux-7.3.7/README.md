# Linux 7.3.7 liuqin 候选

本目录将本机日用 `7.3.5-liuqin-upstream2` 的全部在用补丁重放至 [kernel.org 官方 Linux 7.3.7](https://cdn.kernel.org/pub/linux/kernel/v7.x/ChangeLog-7.3.7)，默认叠加 `kit-fixes/` 中 3 项来自 `wkai343/liuqin-linux-kit` 的低风险增量修复（可通过 `LIUQIN_731_ADDON=` 单独关闭以对照纯 7.3.7 基线）。

## 相对 7.3.5 的队列变化

- **移除 4 份冗余/抵消补丁**：`ubuntu-v080/0001`（MDP 时钟）与 `ubuntu-v080/0002`（Lucid Ole PLL）已合入 Linux 7.3.6；`0012-ipcc-suspend` 与 `0001-restore-ipcc` 互相抵消。
- **重放 5 份上游相邻改动补丁**：`0005-power-soc`（顺应 7.3.6 `qcom_battmgr` 改用 `USB_ADAP_TYPE`）、`0006-media-camera-clocks`（顺应 7.3.6 `iris_platform_data.firmware_desc` 命名）、`0005-apm-lifetime`（吸收 7.3.6 `g_apm = NULL`）、`0014-geni-suspend-irq`（保留 7.3.6 console `pm_runtime_resume`）、`0032-gpu-cx-corner`（保留 7.3.6 `a6xx_gmu_rpmh_dep_votes_init` 传入 `&gpu->pdev->dev`）。
- **保留 7.3.6 / 7.3.7 全部稳定修复**：含 DWC3 USB gadget 7 项超时恢复、UCSI 通知初始化修复、LPASS RX 电源引用修复、ath11k 休眠恢复、双 DSI/DPU 熄屏顺序等；保留本机 `0028`（`pmic_glink` 延迟注册）。
- **默认附加层 `kit-fixes/`（`7.3.7-liuqin-upstream1`）**：
  1. `0001-adreno-hfi-rmb-and-preboot-clear.patch`：HFI 读队列 `dma_rmb()` 与 GMU 启动前清旧中断状态；
  2. `0002-bluetooth-liuqin-finish-request-before-suspend.patch`：WCN6855 休眠前等待活跃 HCI 请求完成；
  3. `0003-bluetooth-liuqin-reset-ibs-on-power-off.patch`：在既有 `0007-bluetooth-ibs` 基础上增加 `QCA_IBS_STOPPED` 防重入并排空串口时钟投票。
- **全栈媒体/相机附加层 `media-stack/`（`7.3.7-liuqin-upstream2`，当前日用持久 A）**：
  在 `kit-fixes/` 3 项之上叠加 `0004`–`0012`（参考 `wkai343/liuqin-linux-kit@4142bd5` 并补齐本机实测修复）：
  - `0004-liuqin-board-quirks-header.patch`：板级 quirk 公共头；
  - `0005-media-iris-sm8450-secure-encoder-and-h264-level.patch`：Iris2 安全 ARP H.264/H.265 编码与 SM8450 级别下限；
  - `0006-camera-front-imx596-gt9764-ife680-flash-cci0.patch`：前摄 IMX596 + 后摄 S5KJN1 IFE680 硬件 ISP + GT9764 对焦 + PM8350C 闪光 + CCI0；
  - `0007-asoc-lpass-macro-vote-order.patch`：LPASS macro 投票顺序加固；
  - `0008-drm-msm-bound-fault-dump-retry-and-force-off.patch`：有界 GMU dump 重试与强制关电；
  - `0009-camss-sm8475-ife680-clocks-and-csid-stop.patch`：`SM8475_VFE` 时钟/带宽表与 `CAMSS_SM8475` CSID 停流修复；
  - `0010-camcc-sm8475-gdsc-and-hw-clk-ctrl.patch`：`titan_top_gdsc`/`ife_0/1/2_gdsc` `PWRSTS_OFF_ON | RETAIN_FF_ENABLE`、7 个子 GDSC 统一父域与 11 路 RCG `hw_clk_ctrl`；
  - `0011-clk-qcom-gcc-sm8450-drop-camera-axi-bringup-force-on.patch`：撤除 `GCC_CAMERA_HF/SF_AXI_CLK` 常开；
  - `0012-media-iris-sm8450-drc-last-flag.patch`：SM8450 Iris2 DRC `HFI_BUF_FW_FLAG_LAST` 兼容，修复 Showtime `seek(0)` 硬解死锁。

## 构建与组装启动件

`media-stack/`（当前日用持久 A，`7.3.7-liuqin-upstream2`）使用 `LIUQIN_731_ADDON="$PWD/kernel/experiments/linux-7.3.7/media-stack"`，持久镜像加 `LIUQIN_731_SLOT_SUCCESS_MARKING=1` 且使用 `media-stack/bootargs.txt`（含 `qcom_camss.ife680_pix=1`）和 `--dtb-source stock-rom --stock-rom-dir inputs/stock-rom/extracted-boot/analysis --strict-kernel --standby-dt`。

以下为 `kit-fixes/`（`7.3.7-liuqin-upstream1`）临时启动件参考命令：

```sh
JOBS=20 LIUQIN_731_WORK=/tmp/liuqin-linux-7.3.7 \
  bash kernel/experiments/linux-7.3.7/build.sh

out="$PWD/out/kernel-stable-upgrade/linux-7.3.7"
LIUQIN_RAM_RELEASE=7.3.7-liuqin-upstream1 LIUQIN_731_DIST="$out/kernel/dist" \
  LIUQIN_731_RAM_OUT="$out/initramfs-ram" \
  python3 kernel/experiments/linux-7.3.1/prepare-ram.py
scripts/build-bootimg.sh --strict-kernel --standby-dt --kernel-out "$out/kernel" \
  --ramdisk "$out/initramfs-ram/liuqin-7.3.7-ram.cpio.gz" \
  --cmdline-file kernel/experiments/linux-7.3.7/bootargs.txt \
  --dtb-source stock-rom --stock-rom-dir out/stock-rom --out "$out/boot-ram"
```
