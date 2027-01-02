# 安装 liuqin Fedora Remix（单系统 / 双系统）

适用于**已解锁 Bootloader 的小米平板 6 Pro（`liuqin`）**。当前为 **`v0.3.1` 维护增量小版本**（基于 `v0.3.0` 基础包，仅约 76 MiB，无需重新下载 2.6 GB 完整基础镜像），通过同一入口 `liuqin-install.py` 同时提供：

- **方案 A · Linux 单系统（`--layout linux-only`）**：清空 Android `userdata`，全盘安装 Fedora 45（`v0.3.0` 基础包 + `--update-base` 离线叠加 `v0.3.1` 补丁）。
- **方案 B · 路线 3 脱电脑双系统（`--layout dual-boot`）**：保留 HyperOS（免 Root）+ 并存 Fedora 45，在 `recovery_a` 刷入固定原生触控 Recovery（LVGL 中文界面 + 华星/天马自动切换触控 + 实体键兜底），`recovery_b` 留原厂 Recovery、`boot_b` 留 Fedora 应急副本；可在平板上直接脱离电脑与键盘套往返切换系统。`v0.3.1` 已修复 RAM 安装器缺少 `recovery_a` 软链与非 256 GB 机型默认余量布局被拒的问题。
- **方案 C · 已刷 `v0.2.0-beta.1` / `v0.3.0` 用户的无损增量更新（`liuqin-public-update/1`）**：不改分区表、不清 `userdata`、不动 `/home` 与密码，支持电脑端 Fastboot+RAM 与平板机内 `liuqin-apply-update` 两条路径直接升级至 `v0.3.1`。

> **验收边界说明**：多位社区用户已使用公共安装器在原厂小米平板 6 Pro 上实刷过 `v0.2.0-beta.1`；维护者本机（512 GB 华星屏 + `OS3.0.7.0.VMYCNXM`）已实机验收 `v0.3.0` 全部组件（`7.3.7-liuqin-upstream3`、`firewalld strict`、RTC 离线走时恢复、背光恢复、音频 EQ、`mutter`/`gnome-shell 51.2`、`libwacom 2.20.1` 与新版触控 Recovery）；天马屏实机触控与 `v0.3.0` 增量更新包在旧机上的首轮端到端实刷仍待社区反馈确认。

## 开始前

1. Windows 11 或 Linux 电脑、可靠的 USB 数据线、充足电的平板。
2. 平板已解锁 Bootloader，能在 Fastboot 下被电脑识别。
3. **把照片、应用数据和其他重要文件备份到平板之外**。无论单系统还是首次切分双系统，都会修改分区表并清空 `userdata`；分区/GPT 备份不能恢复已清空的个人文件。
4. 阅读并确认你有权在本机使用本版本锁定的厂商固件；如选择**双系统**，另需准备与你平板当前底包一致的小米官方 Fastboot 线刷包 `.tgz`（或提取出的 `dtbo.img` 与 `boot.img`，且本机具备 `avbtool` 与 `openssl` 用于本地封装固定 `recovery-fixed.img`）。

Windows 不需要 WSL 或 Linux 虚拟机。安装入口会在需要时把 Python、Android platform-tools 和 zstd 放到你的用户目录，不要求管理员权限，也不修改系统 PATH。

## 安装入口与公共准备（单/双系统共用）

同一套命令，Windows 用 `install-liuqin.ps1` 引导，Linux 直接运行 `liuqin-install.py`。在源码仓库里分别位于 `installer/windows/install-liuqin.ps1` 和 `installer/liuqin-install.py`；在 Release 解包目录里位于根部。

```sh
# 1. 环境检查（Windows 把 python3 liuqin-install.py 换成 powershell -ExecutionPolicy Bypass -File install-liuqin.ps1）
python3 liuqin-install.py doctor

# 2. 下载公开基础镜像并合并校验（使用 v0.3.1 的 liuqin-install.py 时会自动拉取 v0.3.0 完整基础包 + v0.3.1 补丁包；
#    若本地已有 v0.3.0 的 install/image，只需运行 fetch --update-only --out install/update 下载 ~76 MiB 补丁包）
python3 liuqin-install.py fetch --repo https://github.com/psych2090707/liuqin-fedora --out install

# 3. 本地补齐锁定固件与原厂五份扬声器调音文件（见 STOCK-AUDIO.md）
python3 liuqin-install.py firmware --base install/image --out firmware \
  --accept-firmware-terms --stock-audio stock-audio
```

---

## 方案 A：Linux 单系统安装（`--layout linux-only`）

```sh
# 4A. 生成本地安装包（离线叠加 v0.3.1 补丁，会提示为平板账户 user 设置密码）
python3 liuqin-install.py prepare --base install/image --update-base install/update/update-base \
  --firmware firmware --out prepared

# 5A. 设备只读演练（不写入设备）
python3 liuqin-install.py install --bundle prepared --layout linux-only \
  --serial SERIAL --backup backup-SERIAL --erase-userdata --allow-unverified --dry-run

# 6A. 确认备份路径与演练输出无误后实写
python3 liuqin-install.py install --bundle prepared --layout linux-only \
  --serial SERIAL --backup backup-SERIAL --erase-userdata --allow-unverified --yes-write-device
```

---

## 方案 B：路线 3 脱电脑双系统安装（`--layout dual-boot`）

双系统在 `prepare` 阶段需要传入**你自己的小米官方 Fastboot ROM**（推荐 `OS3.0.7.0.VMYCNXM` `.tgz` 或已解压目录，也可显式传 `--recovery-dtbo dtbo.img --android-boot boot.img`）。工具会在本地校验 `dtbo.img` 与 Android `boot.img`，生成独立 RSA2048 AVB 密钥并封装 100 MiB 的 `recovery-fixed.img`（不上传、不共享）：

```sh
# 4B. 生成支持单/双系统的本地安装包（离线叠加 v0.3.1 补丁，--stock-rom 传入本地 HyperOS Fastboot .tgz 或解压目录）
python3 liuqin-install.py prepare --base install/image --update-base install/update/update-base \
  --firmware firmware --stock-rom /path/to/liuqin_images_OS3.0.7.0.VMYCNXM_*.tgz --out prepared

# 5B. 设备只读演练（默认 50% 给 HyperOS userdata、2 GiB 给 linux_boot、其余给 linux_root；
#     可按需调整如 --android-size 128G 或 --android-size 40%）
python3 liuqin-install.py install --bundle prepared --layout dual-boot --android-size 50% \
  --serial SERIAL --backup backup-SERIAL --erase-userdata --allow-unverified --dry-run

# 6B. 确认分区规划与演练输出后实写（自动备份 boot_a/boot_b/recovery_a/persist/GPT）
python3 liuqin-install.py install --bundle prepared --layout dual-boot --android-size 50% \
  --serial SERIAL --backup backup-SERIAL --erase-userdata --allow-unverified --yes-write-device
```

### 双系统安装后使用与防 OTA

- **在 Fedora 中切到 HyperOS**：点击桌面应用菜单「切换系统（进入引导菜单）」或在终端运行 `sudo liuqin-reboot-recovery`，自动重启进入中文触控 Recovery，手指点选「HyperOS → 确认」即可切换。
- **在 HyperOS 中切回 Fedora**：重启平板并按住「音量上」键进入触控 Recovery，手指点选「Fedora 45 → 确认」。
- **强烈建议在 HyperOS 首次开机后做免 Root 防 OTA**（防止系统静默更新覆盖固定 `recovery_a` 或 `boot_a`）：
  1. 在 HyperOS 设置中关闭系统更新自动下载与自动安装；
  2. 电脑通过 ADB 执行：
     ```sh
     adb shell settings put global ota_disable_automatic_update 1
     adb shell pm suspend --user 0 com.android.updater
     adb shell cmd appops set com.android.updater RUN_IN_BACKGROUND ignore
     adb shell am force-stop com.android.updater
     ```

---

## 方案 C：已刷机用户的无损增量更新（单系统 / 双系统通用）

本版提供轻量增量更新包 `liuqin-update-v0.3.1-base.tar.gz`（解压得到 `update-base/`），**不会修改分区表、不会清空 HyperOS `userdata`、不会触碰 Fedora `/home` 或账户密码**，并自动保留旧内核模块与回退槽。已刷机用户（`v0.2.0-beta.1` 或 `v0.3.0`）复用首次安装时的本地 `firmware/` 目录即可（无需重新设密码）：

```sh
# 0. 解压增量更新包（或直接运行 liuqin-install.py fetch --repo https://github.com/psych2090707/liuqin-fedora --update-only --out update）
tar -xzf liuqin-update-v0.3.1-base.tar.gz

# 1. 本地还原增量更新包（双系统若同时更新触控 Recovery，额外传 --stock-rom 或 --recovery-dtbo）
python3 liuqin-install.py prepare-update --base update-base --firmware firmware --out prepared-update

# 2A. 电脑端 Fastboot 无损更新（适合天马屏触控或桌面异常时；先 --dry-run 再 --yes-write-device）
python3 liuqin-install.py update --bundle prepared-update \
  --serial SERIAL --backup backup-update-SERIAL --dry-run
python3 liuqin-install.py update --bundle prepared-update \
  --serial SERIAL --backup backup-update-SERIAL --yes-write-device

# 2B. 平板 Fedora 机内原地更新（可正常进终端时；支持 --rollback 一键回退）
#     若旧系统尚未装 liuqin-apply-update，可先从仓库 tools/liuqin-apply-update 拷入直接用 python3 运行
sudo liuqin-apply-update --bundle /path/to/prepared-update --dry-run
sudo liuqin-apply-update --bundle /path/to/prepared-update --apply
```

---

## 安装后与常见问题

- 使用 **`user`** 和 `prepare` 阶段设置的密码登录 Fedora。root 密码登录和 SSH 默认关闭，sudo 使用你的用户密码。
- 镜像已通过 `/etc/dnf/versionlock.toml` 锁定本机定制包（`libadwaita`、`libwacom*`、`libcamera*`、`mutter*`），常规 `dnf upgrade` 不会覆盖它们；解锁升级前请核对上游是否已合入等效修复。
- `prepared/` 含本机固件、个人密码散列及（双系统时）原厂 `dtbo`/`boot`，**只留本机自用，不要上传或分享**。
- 分区表无法识别或校验失败时立即停止，保留日志、`backup-SERIAL/` 和 `liuqin-install-report.json`；可用同一设备的 `--restore-partition-table backup-SERIAL` 恢复原厂 GPT。
- 单独回退 `boot_a`/`boot_b` 镜像**不等于完整系统回滚**（不会恢复根文件系统、已装软件包或个人数据），维护与更新前仍请保留独立数据备份。

更完整的项目说明见仓库 <https://github.com/psych2090707/liuqin-fedora>；Agent 执行边界见仓库根 `AGENTS.md`。
