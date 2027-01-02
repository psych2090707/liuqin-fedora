# 硬件支持情况

仅适用于 Xiaomi Pad 6 Pro（liuqin，SM8475）。不适用于 Pad 6/pipa、Pad 6 Max/yudi 或其他型号。

| 项目 | 实机验证证据（7.3.7-liuqin-upstream3 / F45 / GNOME 51.2） | 当前限制 |
|---|---|---|
| 启动、显示、触屏 | 维护设备（华星屏）以 `7.3.7-liuqin-upstream3`/F45 正常启动，自动选择 `fw_csot.bin`；多位社区用户已使用公共安装器在原厂机实刷过 `v0.2.0-beta.1`；本版桌面与 Recovery 内核均补齐天马屏（`m81_36_02_0a` → `fw_tm.bin`）自动切换 | 天马屏实机触控效果由离线编译与字符串核验保证，待社区天马屏设备首轮实机反馈 |
| HyperOS + Fedora 双系统 | 维护设备（512 GB 华星屏 + `OS3.0.7.0`）已完成路线 3 双系统与 `7.3.7` 触控 Recovery 双向切换实测，免 Root 防 OTA 生效 | 需本地自备同代原厂 ROM 封装 `recovery-fixed.img` |
| 磁吸键盘、触控板 | 有日常使用、登录和 Recovery 导航证据；屏幕键盘修复 `NO_EMOJI` 缓存键 | 默认带 `nowake` 规则；睡醒可能丢失硬件光标旋转导致指针方向异常，尚未根治 |
| 电源键、合盖/开盖与待机 | Rust 统一 `liuqin-powerd` 已改为事件驱动自适应休眠（熄屏空闲 0 ticks/10s）并放行多会话挂起；`7.3.7` + `OS3.0.7.0` + SLPI 启用实测连续运行 **16 天零重启、零睡死**，纯电池长睡 **0.33–0.40%/h** | 默认 `s2idle`；短按电源键挂起、长按默认无动作（防误触强制关机），正常关机/重启请使用桌面右上角电源菜单或 `poweroff`；NVT 唤醒偶发 1–5 s 恢复等待 |
| Wi-Fi、USB、防火墙 | 日常联网与 USB NCM 维护稳定；本版开启 `CONFIG_NFT_FIB_*=m`，实机验证 `firewalld` 默认 `IPv6_rpfilter=strict` 正常启动；`v0.3.1` 起将 `usb0` 默认划入 `trusted` 区域放行 USB DHCP/SSH，同时保持 `wlp1s0` 在 `public` 区域 | 必须补齐固件并使用该设备自身的校准/地址；不共享其他设备数据 |
| 蓝牙 | 合入 WCN6855 休眠请求等待与 IBS 防重入修复 | WCN6855 + 2.4 GHz Wi-Fi 共存下，部分激进连接参数（`7.5 ms / Latency=44`）的 BLE-only HID 鼠标可能出现 `HCI 0x3e` 断连循环（社区 Issue #3 已定位上游 MSFT 广告过滤补丁，待下版内核实机评估）；单槽位蓝牙鼠标双系统切换后易失联，建议优先用 5 GHz Wi-Fi 或 2.4 GHz USB 接收器；睡醒后长期重连可靠性仍待观察 |
| 扬声器、麦克风 | `liuqin-audio 0.6.4-1` 修正横屏左右声道分组（`TL+TR` 左 / `BL+BR` 右）与 4.0 映射，并新增系统级 WirePlumber 内联扬声器 EQ（`250 Hz→4 kHz` 倾斜降低 `11.4 dB`，保留 CS35L41 0 dB + DRE + 动态噪声门） | 安装时需要 [原厂调音](STOCK-AUDIO.md)；EQ 仅挂物理扬声器节点，不影响蓝牙/USB-C 音频 |
| 触控笔与桌面稳定 | 书写、压感、磁吸供电、顶栏电量扩展、`libwacom 2.20.1-1.fc45.liuqin1` 横竖屏映射实机通过；预装合入 4 项上游手写笔 `SIGSEGV` 修复的 `mutter 51.2-1.fc45.liuqin1` 与官方 `gnome-shell 51.2` | 低电量 SOC 增长、倾斜和掌触未完整验收；手写笔 `mutter` 崩溃修复在维护机正常无回归，原反馈机型待社区复验 |
| 走时与亮度持久化 | 维护机实测 `liuqin-rtc-restore` 开机从 PMK8350 计数器恢复离线走时（不写硬件 RTC）、`liuqin-backlight-restore` 登录前恢复背光；预装 GNOME 51 无 EDID 亮度持久化扩展 `brightness-persist` | 需至少联网 `chronyd` 校时一次写入标定样本后生效 |
| GTK / 桌面渲染 | 镜像预装带 `FD_MESA_DEBUG=flush` 构造器的补丁版 `libadwaita`（已 `versionlock`），`v0.3.1` 补齐 `/etc/environment.d/50-liuqin-gnome-render.conf`（`GDK_DISABLE=dmabuf`、`WEBKIT_DISABLE_DMABUF_RENDERER=1`）使补丁生效，设置与商店滚动色块已规避 | 属于应用层局部规避，非 Mesa/Freedreno 根因修复；Flatpak 沙箱应用不受宿主库影响 |
| 摄像头（前后双摄） | 前摄 IMX596 与后摄 S5KJN1 均走 IFE680 硬件 ISP（NV12 + 开机自动读本机 EEPROM 校准，输出至 `/run/libcamera/`，`v0.3.1` 放宽超时至 30 s 并增加 I2C 读取重试），后摄 GT9764 自动对焦（退流下电）与 PM8350C 闪光灯实机通过 | Snapshot 录像中途不可直接热切镜头（需先停录再切换）；SC202CS 深度相机未启用 |
| 视频硬编/硬解与播放 | Iris2 安全 ARP H.264/H.265 硬编（4K 60fps 录像通过）与 SM8450 DRC `seek(0)` 硬解修复通过；`liuqin-video` 消除 Showtime 60fps 撕裂 | 未涵盖浏览器硬解或超长片压力测试 |
| 自动旋转、自动亮度 | 维护设备使用与当前底包同代的 SLPI 固件及逐文件 SHA-256 守卫验证旋转与自动亮度通过 | **公开镜像默认仍保留 SLPI 禁用保护**（防不同代底包失配复位），需按文档核对底包代际后手动启用 |
| 指纹 | 历史 F44 有基础证据 | F45 未验收；默认不用于登录认证 |
| 充电 | 普通 PD 实测约 17.5 W，五路温度可读 | 小米私有 67 W 未走通，不能按硬件广告宣称支持 |
| 系统更新 | 官方用户态软件可由 `dnf` 管理，定制包（`libadwaita`、`libwacom*`、`libcamera*`、`mutter*`）受 `/etc/dnf/versionlock.toml` 保护；本版起提供 `liuqin-public-update/1` 无损增量更新包（支持内核+模块+RPM+覆盖层+Recovery） | `liuqin-public-update/1` 已通过完整离线模拟测试，社区旧机实刷首轮体验待收集反馈 |

版本号相同不代表内核相同。发布文件记录内核 GNU Build ID 和 SHA256；实机验证必须核对 `/sys/kernel/notes`，不能只看 `uname -r` 或 fastboot 命令成功。

离线检查包括文件系统、目录/属主/权限/扩展属性、boot 结构、内核与模块匹配、双系统布局与守护进程单元测试，以及去固件/本地补齐往返比较。**这些检查不能代替实机首次安装、唤醒、续航或恢复验证。**
