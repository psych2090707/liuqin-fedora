# Mutter 51 手写笔崩溃（SIGSEGV）补丁包

针对 Fedora 45（GNOME 51.1 / 51.2）Wayland 会话下使用手写笔时可能触发的 4 类上游 Mutter `SIGSEGV` 崩溃提供本地补丁与可复现 RPM 构建入口，面向 `v0.2.0-beta.1` 用户反馈的“手写笔点击后跳回 `user` 登录界面”假设根因。

> [!NOTE]
> 这组补丁目前已完成上游缺陷核对、对 `mutter-51.1` 与 `mutter-51.2` 零偏移应用校验与 ARM64 RPM 离线编译；**尚未在真实平板上复现原崩溃并做实机回归验收**，也未自动写入维护者日用平板。

## 补丁来源、用途与撤除条件

4 个补丁位于 [patches/](patches/)（按 [patches/series](patches/series) 顺序应用），对 `mutter-51.1-1.fc45` 与 `mutter-51.2-1.fc45` 均可零偏移直接适用：

| 补丁 | 上游追踪 | 根因与用途 | 撤除条件 |
|---|---|---|---|
| `0001-wayland-tablet-tool-clear-implicit-grab-on-destroy.patch` | [GNOME/mutter#5344](https://gitlab.gnome.org/GNOME/mutter/-/issues/5344)（`!5043` 回归） | 手写笔按下期间目标窗口/弹出层关闭时，`current_surface_destroyed()` 先于 `implicit_grab_surface_destroyed()` 触发焦点同步，`default_get_focus_surface()` 把已销毁且无 `wl_resource`/role 的表面重新设为焦点，导致下一次笔移动（`meta_wayland_surface_get_relative_coordinates`）或光标请求崩溃。修复：销毁当前表面时先清空匹配的 `implicit_grab_surface`，`implicit_grab_surface_destroyed()` 同步失效焦点，`CLUTTER_PROXIMITY_OUT` 同步清隐式抓取，并防止按键掩码越界与计数下溢 | 上游合并 `#5344` 修复并进入 Fedora 45 官方 `mutter` 更新包 |
| `0002-wayland-tablet-tool-guard-null-focus-resource-and-axes.patch` | [GNOME/mutter#5215](https://gitlab.gnome.org/GNOME/mutter/-/issues/5215)、[#5257](https://gitlab.gnome.org/GNOME/mutter/-/issues/5257)、[!5518](https://gitlab.gnome.org/GNOME/mutter/-/merge_requests/5518) | 客户端发出 `wp_cursor_shape_device_v1.set_shape` 或 `zwp_tablet_tool_v2.set_cursor` 时，`meta_wayland_tablet_tool_check_focus_serial()` 未判空 `tool->focus_surface->resource` 直接传给 `wl_resource_get_client(NULL)` 崩溃。一并补齐 `create_new_resource`、`broadcast_proximity_in`、`handle_motion_event`/`handle_button_event`、`repick_for_event`、`cursor_surface->role` 与 `clutter_event_get_axes()` 空指针保护 | 上游合并 `!5518` 及同文件空指针防护并进入 Fedora 45 官方更新 |
| `0003-wayland-tablet-guard-null-and-removed-tablet.patch` | [GNOME/mutter#5043](https://gitlab.gnome.org/GNOME/mutter/-/issues/5043)、[#5052](https://gitlab.gnome.org/GNOME/mutter/-/issues/5052)、[!5322](https://gitlab.gnome.org/GNOME/mutter/-/merge_requests/5322) | 收到 `CLUTTER_PROXIMITY_OUT` 或无匹配数位板事件时，`meta_wayland_tablet_update_sprite()` 直接解引用 `NULL` `tablet` 导致崩溃；另外设备移除时 `meta_wayland_tablet_seat_device_removed()` 释放 `MetaWaylandTablet` 却未清理 `tool->current_tablet`，留下悬空指针。修复：加 `if (!tablet) return;`，并在移除设备前清空引用该 `tablet` 的工具状态 | 上游合并 `!5322` 及移除清理并进入 Fedora 45 官方更新 |
| `0004-compositor-cursor-renderer-guard-null-cursor.patch` | [GNOME/mutter#4957](https://gitlab.gnome.org/GNOME/mutter/-/issues/4957) | 手写笔进出感应或光标切换时，`has_overlapping_cursor_overlay_foreach()` 将 `NULL` `ClutterCursor` 传入 `meta_cursor_renderer_calculate_rect()` → `clutter_cursor_realize_texture(NULL)` 崩溃。修复：在两处入口分别判空返回 | 上游合并 `#4957` 修复并进入 Fedora 45 官方更新 |

## 为什么基于 `mutter-51.2-1.fc45` 构建

- Fedora 45 正式源已于 2026-12-10 交付 `mutter-51.2-1.fc45` 与 `gnome-shell-51.2-1.fc45`；
- `mutter 51.2` 在保持 `mutter-51` ABI 兼容（同时满足 `v0.2.0-beta.1` 的 `gnome-shell 51.1` `Requires: mutter >= 51.1` 与最新 `gnome-shell 51.2` `Requires: mutter >= 51.2`）的前提下，还额外自带上游 `13ed6cae`（触摸空焦点崩溃修复）、`4c9508ba`（数位板按键时间戳单位修复）、`2eab9400`（点击输入框立即弹出屏幕键盘）、`94553ecf`（光标 dumb buffer stride 修复）与 `0ea8f3b2`（背光 UAF 修复）；
- 若将版本锁死在 `51.1`，用户执行 `dnf upgrade` 升级 `gnome-shell 51.2`（内含 `loginDialog`/`authPrompt` 密码框与用户名恢复修复，对应反馈中“重输密码进不去”现象）会产生依赖冲突；基于 `51.2-1.fc45.liuqin1` 构建可同时兼容两代 `gnome-shell` 并允许 `gnome-shell` 顺利升级。

## 构建入口与资源边界

使用 [scripts/build-mutter-rpm.sh](../../scripts/build-mutter-rpm.sh)：

```sh
# 仅离线解包、改写 spec 并做零偏移补丁校验（无需容器与网络）
scripts/build-mutter-rpm.sh --prepare-only \
  --srpm /path/to/mutter-51.2-1.fc45.src.rpm \
  --out out/mutter-stylus-fix/prepare-51.2

# 在受控 Fedora 45 ARM64 容器中完整编译 RPM（遵循 build-environment.md 资源上限）
scripts/build-mutter-rpm.sh \
  --srpm /path/to/mutter-51.2-1.fc45.src.rpm \
  --out out/mutter-stylus-fix/rpmbuild-51.2
```

构建容器默认限制 `--cpus=8 --memory=12g --pids-limit=512`，并以 `--define '_smp_mflags -j12' --define '_lto_cflags %{nil}'` 防止 qemu-user 下 LTO 链接 OOM（见构建环境）；默认关闭 `mutter-tests`（`-Dtests=disabled -Dinstalled_tests=false`，将构建目标从 4035 减至 885，如需同时出测试子包可追加 `--with-tests`），完整保留 `mutter`、`mutter-common`、`mutter-devel`、`mutter-devkit`、`debuginfo`/`debugsource` 与正常 strip。

### 2026-12-28 离线构建产物核验（未安装到设备）

- 源包：Fedora 45 `mutter-51.2-1.fc45.src.rpm`（Koji）
- 产物位置：`out/mutter-stylus-fix/rpmbuild-51.2/RPMS/`
  - `mutter-51.2-1.fc45.liuqin1.aarch64.rpm`（2.5 MiB，SHA-256 `8a06e320ccf2cf1c5906acee7e6b6d0556d46b0bd50c94748759761431d76349`）
  - `mutter-common-51.2-1.fc45.liuqin1.noarch.rpm`（20 KiB，SHA-256 `22568e78e682074bfe831d79da952a53e7acd5c9d22de59f07ede278bf1161ee`）
- 二进制核验：`libmutter-51.so.0.0.0` 为 stripped ARM64 ELF，GNU Build ID `807b917daf745c6703e2ce8b001694c01659e00e`；`nm` 与 `mutter-debugsource` 均确认 4 个补丁符号与空指针保护已编入。
- 离线回归测试：`python3 tests/desktop-admission/test-mutter-stylus-patches.py --srpm out/mutter-stylus-fix/mutter-51.2-1.fc45.src.rpm` 对 `mutter-51.1` 与 `mutter-51.2` 两版源码均零偏移通过。

## 设备侧安装、版本锁与回退（须逐次授权后执行）

安装时必须成对更新 `mutter` 与 `mutter-common`（建议一并升级官方 `gnome-shell-51.2` 以带入登录框/密码框修复）：

```sh
# 1. 备份当前官方包信息并安装补丁包
rpm -q mutter mutter-common gnome-shell
sudo rpm -Uvh --nosignature \
  mutter-51.2-1.fc45.liuqin1.aarch64.rpm \
  mutter-common-51.2-1.fc45.liuqin1.noarch.rpm

# 2. 加入 dnf versionlock 防止被未修复的官方 51.2 覆盖
sudo dnf versionlock add mutter-51.2-1.fc45.liuqin1 mutter-common-51.2-1.fc45.liuqin1
```

需要注销并重新登录（或重启）后新 `libmutter-51.so.0` 才生效。

**回退到 Fedora 官方包**：

```sh
sudo dnf versionlock delete mutter mutter-common
sudo dnf distro-sync mutter mutter-common
```

面向已刷 `v0.2.0-beta.1` 用户的公开更新时，待下次统一发版并入 `liuqin-public-update/1` 无损增量方案或配套 RPM 渠道，不要求用户整机重刷或清空数据。
