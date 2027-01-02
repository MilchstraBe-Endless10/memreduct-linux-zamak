# 产品状态 — Mem Reduct Linux / Zamak Native

## 2027-01-02 UI parity — GTK3 X11 CSD 画布几何修正（Issue #3）

- 根因：GTK3 X11 CSD 在四周带 5 px 透明阴影（两轴合计 10 px）和 46 px 标题栏；旧 geometry hints 只按 canvas+标题栏钉住，导致 X11 实际画布缩成 327×359（主窗）与 548×325（设置窗），而文档契约为 337×369 与 558×335；P2C 截图还保留了阴影，比较器裁剪错位。
- 修复：`native/gui_window.c` 新增 `measure_x11_csd_insets()`，从 GTK preferred size 计算 CSD 阴影并仅在 `GdkX11Display` 上加入主窗/设置窗 geometry hints 与 resize；Wayland 保持原行为。实测 X11 toplevel 为主窗 347×425、设置窗 568×391；CI 测试构建的绘制标记确认 `CI_DRAW width=337.0 height=369.0`、`CI_CONTENT_SIZE_APPLIED tag=main content=337x369 bar_h=46 reached=337x369 delta=+0x+0`、`CI_CSD_INSET tag=main x=10 y=10 hint=347x425`、`CI_CSD_INSET tag=settings x=10 y=10 hint=568x391`、`provisional_canvas=558.0x335.0`。P2C 截图裁掉 5 px 阴影后保存为 337×415 / 558×381，画布位于底部 369 / 335 行；指针偏移加入 5 px 阴影与标题栏。
- 同步更新 `p2c-settings-xvfb.sh`、`p3a-preferences-xvfb.sh`、`p2b-production-xvfb.sh`、`p2b-negative-selftest.sh`、`r10-final-xvfb.sh`、`p3b-clean-simulation-xvfb.sh`、`p3b-production-gate-xvfb.sh`、`p3c-crossproc-simulation-xvfb.sh`、`q12-balanced-menu-xvfb.sh`、`p0a-production-clean-mock-xvfb.sh`、`p0b-self-preview-xvfb.sh`、`r7-smart-clean-xvfb.sh` 的几何/点击/裁剪断言；本地完整 P2C、P2E、P2B 负向自测和 P2B 生产 lane 通过。
- 重新基线：`docs/UI-PIXEL-BASELINE.md` 更新为修正后数值——light EN 7.17%–12.10%、light zh-CN 6.20%–12.44%、dark EN 7.68%–12.11%、dark zh-CN 48.01%–72.02%（Windows dark zh-CN 中文导航+英文内容语义差异仍在）；旧基线（如 General en light 17.9779%、Memory zh-CN dark 73.6714%）已归档到 `linux-baseline-pre-csd-fix` / `comparison-pre-csd-fix`，不可与新基线直接比较。全页像素对照仍 **NOT PASS**；`v0.4.0-beta.2` 产物不变。

## 2027-01-02 UI parity — 用户确认的更新下载、校验与用户级安装（Issue #3）

- 新增 `native/update_install.{c,h}`：仅在用户在更新确认模态框显式点击“安装”后启动后台线程，按固定 GitHub Release 资产路径下载 `memreduct-zamak-<version>-x86_64.tar.gz` 与 `.sha256`；有界 GIO TLS HTTPS（10 s 超时、归档上限 32 MiB、最多 4 次重定向且仅允许 HTTPS `github.com` / `release-assets.githubusercontent.com` / `objects.githubusercontent.com`），不构造 shell、不使用 root/sudo/pkexec、不写系统目录、不自动运行下载文件。
- 校验发布 `.sha256` 格式与归档 SHA-256，校验归档内 `production-release-sha256.txt` 与 `SHA256SUMS` 对 GUI 二进制与清单文件的绑定；gzip 解压与 tar 解析全部在内存中完成并有上限（64 MiB 解压、GUI 16 MiB、清单 16 KiB、SHA256SUMS 64 KiB），不向磁盘解包任意路径。
- 仅将 GUI 二进制原子安装到 `$HOME/.local/bin/memreduct-zamak`：`openat2`/`O_NOFOLLOW` + `RESOLVE_BENEATH` 拒绝 symlink，校验目录/目标/备份所有权与非 group/world writable；同目录临时文件 + 写全 + `fchmod 0755` + `fsync` + 读回 SHA-256 + `renameat` + 目录 `fsync`；原有用户二进制保留为 `memreduct-zamak.backup`，原子替换失败时恢复；不替换当前运行副本或系统包文件。测试注入（fetch/install root/redirect/fail-after-backup）仅在 `MR_UPDATE_INSTALL_TESTING` 编译，生产构建不导出任何 `mr_update_install_test_*` 符号。
- `src/main.zm`：Help > Check for updates（402）发现新版本时打开确认模态框（默认焦点“取消”，提供“安装 / 发布页 / 取消”，支持 Tab/Shift+Tab/Escape）；“安装”在测试模式仅发出 `CI_UPDATE_INSTALL action=install started=false network=false install=false test_mode=true`，不联网、不安装、不伪造成功；生产模式异步执行并在进度/结果模态框显示安装路径、已校验 SHA-256、备份说明与“当前运行副本与系统包文件未被替换”，成功结果提供“关闭 / 重新检查”，完成后需从已安装路径重启；安装进行中阻止关闭窗口、托盘退出与 File > Exit；自动更新检查仍只检查，不下载/安装。
- 新增 `tests/test_update_install.py`（13 个原生桥测试覆盖真实结构 fixture 安装、二次安装备份、备份后失败回滚、校验和/清单/归档篡改、symlink/不安全目录拒绝、重定向白名单、生产符号面、模态框接线与文档）及 `main.zm` Zamak 单测；本地生产编译原生桥经真实 GitHub 重定向下载实时 `v0.4.0-beta.2` 资产到隔离临时 HOME，SHA-256 校验 `1edea555…` 通过并安装 2,940,304 字节 GUI（`0755`），目录仅含 `memreduct-zamak`。全页像素对照仍 **NOT PASS**；`v0.4.0-beta.2` 产物保持不变。

## 2027-01-02 UI parity — 更新检查（Issue #3）

- 新增 `native/update_check.{c,h}`：后台线程通过 GIO TLS 对固定公开端点 `https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/releases.atom` 执行有界 HTTPS GET（10 s 超时、32 KiB 响应头、512 KiB 正文、1 MiB 原始响应上限、chunked 解码、仅解析首条 release entry、固定可信发布页 URL 前缀），按语义版本（含预发布排序）与当前发布版本比较；不下载、不安装、不构造 shell、不发送遥测，测试注入仅在 `MR_UPDATE_CHECK_TESTING` 编译。
- 偏好 schema 2 新增稀疏布尔 `check_updates`（默认 1，与上游勾选一致，规范 36 字节文件不变；关闭写入 `check_updates=0`；非法参数拒绝、非法序列化值判损坏、重置清除）。资源 121 启用并读写该偏好，点击/Space 通过 action 24 持久化；主菜单 304 显示并切换同一勾选，402 即使关闭周期检查也可手动检查。
- `src/main.zm` 在开启时启动 5 s 后及每 24 h 自动检查，由现有 1 s tick 轮询后台状态，不阻塞 GUI；手动检查如实报告网络/TLS、HTTP、解析、大小、版本与线程错误，后台失败保持静默且不声称成功；测试模式不发起任何网络请求。发现新版本时状态栏写明可用版本与当前版本并明确“未自动下载或安装”；只有用户再次显式选择 Help > Check for updates 才通过 `mr_uri_open` 打开发布页，不自动替换系统或用户二进制。
- 新增 `tests/test_update_check.py`（稀疏偏好往返/校验、语义版本、异步状态机、HTTP/chunked/解析错误、URL 校验、设置/主程序接线与文档）及 `settings_ui.zm` Zamak 单测；本地生产编译原生桥对实时 Releases Atom 源实测返回 `v0.4.0-beta.2` 为 `UP_TO_DATE`（status 2, error 0）。全页像素对照仍 **NOT PASS**；`v0.4.0-beta.2` 产物保持不变。

## 2027-01-02 UI parity — 真实托盘宿主验证与像素基线（Issue #3）

- 真实 Hyprland 0.57.2 / Wayland 会话 + quickshell StatusNotifierWatcher/Host 验证：生产二进制注册 SNI 项、sparkline 图标名/路径与 32×32 PNG，宿主 `IsStatusNotifierHostRegistered=true`；实时 DBusMenu 读取中英文菜单（Settings/Website/About/Show window/Clean now/Quit）；通过真实 DBusMenu Event 触发六个动作，生产程序打开真实 Settings 窗口（558×382）、About 模态导致像素变化（`ABOUT_PIXEL_AE 4338.21`）、Quit 退出 0。
- `start_minimized=1` 下主窗口从 Hyprland clients 隐藏且进程存活，托盘 Show window 恢复（337×416 mapped/visible）；真实 Hyprland close 请求隐藏主窗口且进程存活，托盘 Show window 恢复，Quit 退出 0；zh-CN 生产标签与退出验证通过。
- 隐藏运行 190 s 后 sparkline 图标为 `memreduct-spark-t1-64.png`（32×32），63 个有色像素覆盖 x=2..30、y=5..8；真实顶栏前后截图差异 `AE 54.5464 (0.00109268)`，托盘 Quit 退出 0；完整 60 样本曲线与宿主重绘已验证。
- 全局热键：真实会话只读查询 `org.freedesktop.portal.GlobalShortcuts` 版本 1，应用真实启动探测 `available=true`；真实 `BindShortcuts` 确认对话框仍需用户交互，未自动执行，不声称已完成真实绑定。
- 新增 `.github/workflows/windows-ui-reference.yml`（opt-in workflow_dispatch/PR path 触发）与 `scripts/ci/compare_ui_pixel_baseline.py`；在 GitHub Actions Windows 2022 运行 `scripts/ci/windows-native-baseline.ps1`（run 53265350237，artifact `windows-native-3.5.2-reference`）取得官方 3.5.2 新参考图，并与当前 Linux 生产 P2C artifact 对比。X11 CSD 几何修正后基线为：light EN 7.17%–12.10%、light zh-CN 6.20%–12.44%、dark EN 7.68%–12.11%、dark zh-CN 48.01%–72.02%（Windows dark zh-CN 截图为中文导航+英文内容，含语义差异）；主窗口 Linux X11 toplevel 347×425（去 5 px 阴影后截图 337×415）vs Windows 截图 352×407，无同尺寸主窗口指标。旧基线数值已归档，不可直接比较。全页像素对照仍 **NOT PASS**，详见 `docs/UI-PIXEL-BASELINE.md` 与 `docs/UI-PARITY-STATUS.md`。
- 未改动 UI 生产源码，未发布新版本；v0.4.0-beta.2 产物保持不变。更新检查仍为 NOT IMPLEMENTED（本轮未引入联网）；更新检查方案见交付说明。

## 2027-01-02 UI parity — 主菜单、帮助与托盘菜单（Issue #3）

- 主窗口 View / Settings 菜单接入已有设置与原生桥：201「窗口始终置顶」、203「清理前确认」显示并切换持久化勾选；301「开机启动」、302「最小化启动」调用用户级 XDG autostart 与稀疏 `start_minimized` 偏好并显示实际状态。303 Skip UAC 与 304 自动检查更新保持禁用，后者说明未发起网络请求。
- 新增 `native/uri_open.c/.h`：`mr_uri_open()` 只接受显式 `https://` URL（长度上限、拒绝空白/控制字符），通过 GIO 默认 URI handler 打开，不构造 shell 命令。Help > Website、托盘 Website 使用已审核项目 URL `https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak`；失败时如实提示，测试模式只发 `CI_HELP_ACTION` 不启动浏览器。
- Help > About、F1 与托盘 About 打开 About 模态框：显示独立移植声明（与 Henry++ 无隶属或背书关系）、版本 `0.4.0`、上游 Mem Reduct 3.5.2 归属、GPL-3.0-or-later 与项目 URL；不声称捐赠链接。Close/Escape/Enter/Space 可关闭。
- `native/tray_bridge.c` 托盘菜单新增 Settings/Website/About（poll 4/5/6），与 Show window/Clean now/Quit 一起在语言切换时重标；`src/main.zm` 分别路由到设置窗口、Website 与 About。真实 StatusNotifier 宿主验证仍为 PARTIAL。
- 新增 `tests/test_menu_help_parity.py`（URI bridge 校验/失败、菜单接线、About 模态输入、托盘路由与文档）并更新 `tests/test_tray_bridge.py`；更新 `docs/UI-PARITY-STATUS.md`、`docs/UI_INTERACTION_MATRIX.md`、`docs/UI_LINUX_COMPATIBILITY.md` 与 `CHANGELOG.md`。
- 仍未完成：真实托盘宿主/sparkline 绘制、更新检查（NOT IMPLEMENTED，本轮不引入联网）、全页像素对照（NOT PASS）。未发布新版本，v0.4.0-beta.2 产物不变。

## 2027-01-02 UI parity — 全局热键（Issue #3）

- 新增 `native/hotkey_bridge.{c,h}`：通过 XDG Desktop Portal `org.freedesktop.portal.GlobalShortcuts` 请求全局清理热键（首选触发键 `CTRL+F1`）。`mr_hotkey_probe()` 在缺少会话总线或 portal 接口时返回 0；启用时异步 `CreateSession` + `BindShortcuts`，按文档预测并预先订阅 Request 响应路径，收到 `Activated` 后排队事件，由 GTK/GLib 主循环回调与 1 秒 tick 消费。portal 拥有实际按键绑定，应用只显示 portal 返回的触发描述，不伪造全局注册。
- 偏好 schema 2 新增稀疏布尔 `hotkey_clean_enable`（默认 0，规范 36 字节文件不变；非法参数拒绝，非法序列化值判损坏，重置清除）。设置项 131/132 在 Linux 启用，但 131 仅在 portal 探测可用时可用；132 显示 portal 确认的触发键；点击/Space 131 返回 action 23，取消/未绑定/portal 错误时回退并提示真实原因。
- `src/main.zm` 启动时按已存偏好请求绑定；仅 portal 确认成功后写入 `hotkey_clean_enable=1`；取消/未绑定/错误会清除该偏好并恢复复选框；热键激活复用 `clean_menu_row_1()`（与托盘“立即清理”同一路径）；关闭热键或重置设置会释放 portal 会话。
- 新增 `tests/test_global_hotkey.py`（稀疏偏好往返/校验、私有总线 fake portal 的成功/取消/未绑定/错误与 Activated 事件、设置与主程序接线）及 `settings_ui.zm` Zamak 单测。真实桌面 portal 绑定需要用户在 portal 对话框确认，自动通道未执行；本机会话只读探测 `mr_hotkey_probe()` 返回 1（GlobalShortcuts 接口存在）。
- 仍未完成：真实桌面 portal 绑定确认与真实托盘宿主/sparkline 绘制、更新检查、全页像素对照（仍 NOT PASS）；详见 `docs/UI-PARITY-STATUS.md`。未发布新版本，v0.4.0-beta.2 产物不变。

## 2027-01-02 UI parity — 最小化/关闭到托盘（Issue #3）

- 新增原生托盘路由：`mr_gui_set_tray_routing` 在主窗口连接 `window-state-event`，记录最小化请求；`mr_gui_hide_main_window` 隐藏主窗口，`mr_gui_show_main_window` 通过 show + present 恢复隐藏或最小化窗口。生产 wrapper 仍不含窗口状态控制符号。
- `src/main.zm` 仅在托盘桥启动且状态处理器连接成功时启用路由；关闭和最小化请求在执行时再次调用 `mr_tray_host_available()`。确认 StatusNotifier host 存在时关闭设置窗口并隐藏主窗口到托盘；无宿主时关闭仍按原路径退出、最小化仍留在任务栏；清理/helper 忙时保留原有阻止或取消逻辑，托盘退出和 File > Exit 仍无条件退出。
- `tests/test_tray_routing.py` 覆盖原生接线、实时宿主探测与回退、忙状态与退出路径区分及文档；本地 Xvfb/Openbox GTK harness 验证真实 X11 最小化事件、隐藏与恢复，私有会话总线 fake StatusNotifier watcher 冒烟验证关闭/最小化隐藏标记。
- 仍未完成：全局热键、真实托盘宿主与 sparkline 绘制、更新检查、全页像素对照（仍 NOT PASS）；详见 `docs/UI-PARITY-STATUS.md`。未发布新版本，v0.4.0-beta.2 产物不变。

## 2027-01-01 UI parity — 最小化启动（Issue #3）

- 设置项 118「Start minimized」启用：偏好 schema 2 新增稀疏布尔 `start_minimized`（默认 0，保持默认 36 字节文件不变；非法参数拒绝，非法序列化值判损坏，重置清除扩展）。设置页复选框在显式点击或聚焦 Space 后通过 action 22 持久化，仅下次启动生效。
- 启动时 `mr_gui_set_start_minimized` 在主窗口首次 idle 映射后、仅当托盘桥已启动且 `mr_tray_host_available()` 通过会话 D-Bus 确认 `org.kde.StatusNotifierWatcher`（或 freedesktop 旧名）的 `IsStatusNotifierHostRegistered=true` 才隐藏主窗口；无总线、查询失败或无宿主时保持窗口可见，避免无法恢复。托盘「显示主窗口」通过 `gtk_widget_show` + `gtk_window_present` 恢复隐藏窗口；生产 wrapper 不引入窗口状态控制符号。
- `scripts/ci/p3a-preferences-xvfb.sh` 验证点击 118 写入稀疏 `start_minimized=1`，无会话总线的重启后设置保留且主窗口仍可见（安全回落），再关闭恢复规范 33 字节；`tests/test_start_minimized.py` 与 `tests/test_tray_bridge.py` 覆盖存储、校验、接线与宿主探测。
- 仍未完成：全局热键、最小化到托盘/托盘关闭行为、真实托盘宿主与 sparkline 绘制、更新检查、全页像素对照（仍 NOT PASS）；详见 `docs/UI-PARITY-STATUS.md`。未发布新版本，v0.4.0-beta.2 产物不变。

## 2027-01-01 UI parity — 用户级 XDG 开机自启（Issue #3）

- 新增 `native/autostart_store.{c,h}`：只操作用户级 `$XDG_CONFIG_HOME/autostart/memreduct-zamak.desktop`（XDG 未设或为相对路径时回落 `$HOME/.config/autostart/memreduct-zamak.desktop`），不写偏好配置、系统路径或 root 服务；以 `openat2`/`O_NOFOLLOW` 与所有权、权限检查拒绝 symlink、非当前用户所有或 group/world writable 的 root/目录/条目，临时文件+`fsync`+`rename`+目录 `fsync` 原子写入，`Exec` 使用 `/proc/self/exe` 并按 Desktop Entry 规则引用与转义。
- 设置项 117「Load on system startup」启用：启动时从实际条目读取勾选状态；只有用户显式点击或聚焦后按 Space 才通过 action 21 创建/删除条目，并回读实际状态更新状态栏；不修改偏好文件。119「Skip UAC」、121「Periodically check for updates」保持禁用（118「Start minimized」已在上一节实现）。
- `scripts/ci/p3a-preferences-xvfb.sh` 在隔离 XDG 目录验证点击 117 创建当前用户所有、非 symlink、含 `[Desktop Entry]`/带引号 `Exec`/`X-GNOME-Autostart-enabled=true` 的条目且偏好文件哈希不变，再次点击删除条目；新增 `tests/test_autostart_store.py` 覆盖 native 桥、拒绝路径、XDG/HOME 回落与 UI 接线。
- 仍未完成：最小化启动（118）、全局热键、最小化到托盘、真实托盘宿主与 sparkline 绘制、更新检查、全页像素对照（仍 NOT PASS）；详见 `docs/UI-PARITY-STATUS.md`。未发布新版本，v0.4.0-beta.2 产物不变。

## 2027-01-01 UI parity — Shift+Tab 反向导航（Issue #3）

- 修复真实 X11/libui 下 Shift+Tab 反向导航：`native/gui_window.c` 键桥在投递 Tab 事件时记录该事件是否来自 `ISO_Left_Tab`/Shift+Tab，并通过同步查询 `mr_gui_take_shift_tab()` 交给应用；不改变 libui 与既有正向 Tab 路径。
- `src/main.zm` 主窗口焦点支持反向循环（`4→3→2→1→0→4`），跨进程选择/确认页焦点支持反向步进，清理确认与设置页接受反向 Tab；`ISO_Left_Tab` 规范化为 `Shift+Tab`，`src/settings_ui.zm` 顶层也接受 `ISO_Left_Tab`。
- P2E Xvfb 车道新增真实 X11 `ISO_Left_Tab` 与 `shift+Tab` 注入（主窗口 `0→4→0→4→0`、设置窗口 `105→100→105`），并保留无清理动作/无关闭窗口断言；新增 `tests/test_ui_parity.py` 与 Zamak 单测。
- 当时仍未完成：全局热键、开机自启/最小化启动、最小化到托盘、真实托盘宿主与 sparkline 绘制、更新检查、全页像素对照（仍 NOT PASS）；其中开机自启已在下一节实现，最小化启动仍待完成；详见 `docs/UI-PARITY-STATUS.md`。未发布新版本，v0.4.0-beta.2 产物不变。

## 2027-01-01 R20 多 block 配对 pilot（Issue #69 / Issue #73）

- 新增 `scripts/r20_anon_paired_experiment.py`（`--plan`/`--preflight`/`--dry-run`/`--analyze` 只读；`--run` 需 `--owner-approved`/`--out`/`--workroot`/`--commit`/可执行 CLI/未阻塞 preflight，少于 10 blocks 需 `--pilot`）与 `tests/test_r20_anon_paired.py`（15 tests）。
- 协议：随机平衡 block 配对 Control 与 Anon；每个 arm 使用自有有界 `app-r20-anon-*` scope、96 MiB anon fixture、仅写该 scope 的 `memory.high=80 MiB→max` priming，T0 延迟窗口从 priming 完成后开始；Anon 动作为 `memreduct-cli --clean --mode smart --allow-anon --scope ... --target-available ... --max-request 64M --max-batches 3 --json`；T0/T1/+30/+60/+300 采样；scope-local refault、workload P95/errors 与 512 MiB 硬下限为运行时安全门，宿主背景 PSI/refault/swap/ZRAM 作 Control 校正描述；不修改宿主 Swap/ZRAM、不执行 `drop_caches`/系统 PAGEOUT、不安装或覆盖系统文件。
- 真实主机 3-block pilot（脚本 commit `ecdcd27`，约 1812 s）：6 个 arm 全部 valid、无 invalid sample/anomaly/global safety stop；Anon 各 block 3 批 `stop=budget_spent`，`requested=accepted` 分别 `37,858,304 / 40,275,968 / 38,457,344 B`，`scope_anon_delta_bytes` 分别 `-37,691,392 / -40,046,592 / -37,998,592 B`；Control 校正 T1 scope anon delta 均值 `-37.31 MiB`（95% CI `[-40.37, -34.26]`），机制端点 `PASS`；宿主 T1/30/60/300 校正 `MemAvailable` 均值 `+49.72 / -58.80 / +180.42 / +271.38 MiB`，95% CI 均跨 0；`verdict=INCONCLUSIVE`、`complete_blocks=3/10`、`safety_fail=false`、`net_benefit_claimed=false`。原始输出 `~/.capy/work/r20-anon-paired-3block-pilot`，详见 `docs/R20-ANON-PAIRED.md`。
- 不宣称净收益、持续收益、压缩率或延迟改善；未发布新版本，v0.4.0-beta.2 已发布生产二进制与 tarball 未改变。

## 2027-01-01 R19-D 热页保护与 refault 反馈产品侧验证（Issue #69）

- 产品侧近期 refault 规则新增绝对下限（`max_refault_pages_per_s=64`，严格大于 64 pages/s 判 `refault_high`），与原有相对 10%/s 规则并行；候选评分与 file batch 后批反馈共用 `mr_rs_recent_refault_high()`，避免大文件 scope 以低比例掩盖真实热页 refault。
- 每个成功 file batch 后增加 250ms 后批观测窗（从动作开始计），读取 post-action scope 统计后按实际窗口评估近期 refault；命中设置 `stop=refault_high` 并结束后续阶段；既有单批 >8 MiB `refault`、reset/unknown fail-closed 与全部安全门保持不变；不依赖 mlock。
- 新增 `scripts/r19d_hot_page_product.py` 真实主机产品侧探针（无 mlock 冷/热文件负载，T0/T1/post 采样并保存 `result.json`、`latency.jsonl`、`manifest.sha256`）与 8 个脚本测试；产品夹具新增延迟 refault 用例，reclaim engine 新增绝对速率用例。R19-B.1/R19-C/R19-D 测试通过。
- 真实主机验证（cold 32 MiB / hot 32 MiB、probe 64 KiB/1ms、quick、budget 128 MiB）：修复后 CLI（commit `53f5dd9`）`batches=3`、`accepted=38,709,248 B`、`stop=refault_high`、`cli_scope_refault_file_pages=425`；基线 CLI `batches=3`、`accepted=38,709,248 B`、`stop=none`、`cli_scope_refault_file_pages=0`；两者 post 窗口均观测到 1344 pages 延迟 refault。证据：`~/.capy/work/r19d-hotprod-after/final-quick-cold32-hot32`（result.json SHA-256 `4c208a2b…`）与 `~/.capy/work/r19d-hotprod-before/final-quick-cold32-hot32`（`7705eabb…`）。
- 不宣称净内存收益/长期收益/延迟改善；未修改宿主 Swap/ZRAM，未执行系统 PAGEOUT/全局 `drop_caches`，未安装/覆盖系统文件；v0.4.0-beta.2 已发布二进制与 tarball 未改变，本改动尚未发布。

## 2027-01-01 R19-C 机制端点与 30/60/300 s 窗口探索（Issue #69）

- 分析脚本新增独立机制端点：`mechanism_verdict`、`mechanism_supported`、arm `t1_scope_file_adjusted`/`scope_reduction_supported`/`mechanism_verdict` 与 `claims.scope_file_reduction_claimed`；要求 Quick/Smart 均 `n>=10`、T1 `scope_file_delta` 的 Control 校正均值 ≤ `-8 MiB`、95% CI 上界 < 0、block 完整且无安全违规。该端点只表达 scope-local file 页实测减少，不是宿主净收益，不改变主 `verdict`（宿主 MemAvailable T1）与安全门。新增 4 个测试，R19-C 测试 49/49 通过。
- 对 `~/.capy/work/r19c-mlock-full-out/records.json` 只读重分析（原始 manifest 四项校验仍 OK），派生结果 `~/.capy/work/r19c-mlock-full-out-analysis-mechanism.json`（SHA-256 `9ffd99d93a4024cb831e123ec21b39286aceb86fe3873fdc7ec4fb0c37e9dbd2`）：主判定保持 `verdict=INCONCLUSIVE`、`net_benefit_claimed=false`；机制端点 `mechanism_verdict=PASS`、`scope_file_reduction_claimed=true`。Quick T1 scope file Control 校正均值 `-113.64 MiB`（95% CI `[-145.91, -81.37]`），Smart `-120.16 MiB`（95% CI `[-161.28, -79.04]`）。
- 30/60/300 s 窗口探索：Control 原始 MemAvailable 漂移均值 T1/30/60/300 为 `-77.71/-421.96/-434.35/-411.11 MiB`，stdev 约 93–260 MiB；Quick 校正均值 `+39.04/+183.37/+166.14/+126.87 MiB`，Smart `+59.44/+146.38/+238.92/+11.67 MiB`；仅 Smart 60s 95% CI `[+40.33, +437.51]` 不跨 0，但它是单一非预定义主终点窗口，不构成协议 PASS、持续收益或净收益结论。
- 不修改宿主 Swap/ZRAM，不执行系统 PAGEOUT/全局 `drop_caches`，不安装/覆盖系统文件；v0.4.0-beta.2 生产产物与 tarball 未改变。

## 2027-01-01 R19-C 热页 mlock 修订与完整 10/10 结果（Issue #69）

- R19-C workload 新增 `--mlock-hot`（harness 默认启用）：锁定 16 MiB 合成热点 fixture，避免 MGLRU 下 hot file 仍计入 inactive_file 后被 scope `memory.reclaim` 回收而产生虚假 scope-local refault；`hot_mlock_requested/applied` 写入 ready/records，请求 mlock 失败时 workload fail-closed 退出；scope-local refault 64 pages/s、512 MiB 硬下限、workload P95/错误等安全门均未放宽。测试覆盖 `--mlock-hot` 路径。
- 完整 10-block（commit `fce76e596de97dff2f11293e7381ad735970f603`；fixture 256/16/64 MiB、budget 128 MiB、max_batches 8、`--age 0`、`--mlock-hot`；9064 s）结果：verdict `INCONCLUSIVE`、`complete=true`、`complete_blocks=10/10`、`reasons=['benefit_not_distinguishable_from_drift']`、`safety_fail=false`、`net_benefit_claimed=false`；无 invalid block、无 global safety stop、全部 arm `hot_mlock_applied=true`。Quick 10/10 有效（T1 校正均值 +40,939,929.6 B，95% CI -34,069,196.56 至 +115,949,055.76 B）；Smart 10/10 有效（T1 校正均值 +62,330,470.4 B，95% CI -66,722,812.11 至 +191,383,752.91 B）；两者 CI 均跨 0，不满足 PASS 收益判定。PR #85 的 `target_met` 重试在 block 1 Smart 生效（重试接受 75,634,688 B）。原始输出 `~/.capy/work/r19c-mlock-full-out`；manifest：plan.json `11e33421…`、records.json `22de90b6…`、analysis.json `a79800e7…`、samples.csv `49a7aac2…`。
- 结论：修复了合成热页 refault 与无效 block，首次取得完整 10/10 且无安全违规的真实主机结果；但效果与宿主漂移无法区分，仍不宣称净收益。
- 发布：上述 harness 修订与完整结果作为 `v0.4.0-beta.2` 发布（production-release 二进制与 `v0.4.0-beta.1` 逐字节相同；发布说明与 tarball 更新，见 `docs/R22-RELEASE-READINESS.md` 第 8 节）。

## 2026-12-31 v0.4.0-beta.1 发布与 R19-C 重跑（Issue #79 / Issue #69）

- PR 堆叠 #56–#63 已按顺序合并到 `main`（#56 `df963c9`、#57 `5d81fdd`、#58 `140ef8a`、#59 `3120114`、#60 `9e12a7c`、#61 `8804cce`、#62 `245ef54`、#63 `7cc2f5d`）；PR #85 先合并到 `feat/r18-product-completeness`（`a4f346e`）再随 #63 进入 `main`。合并时各 PR 的 Capy Review 因 credits 不足未完成、无 findings；CI 全绿。
- 版本决定：`v0.4.0-beta.1`（首个公开发布的 public beta；此前 `v0.3.0-beta.1` 候选暂停未发布）；`zam.toml` manifest 版本同步为 `0.4.0`（zam 要求三段数字），发布说明为 `docs/release-notes/v0.4.0-beta.1.{en,zh-CN}.md`；`docs/R22-RELEASE-READINESS.md` 记录最终发布决定、产物哈希与验证。
- R19-C 真实主机完整 10-block 重跑（代码提交 `e0d3c37`，经 PR #85 合并；8046 s；fixture 256/16/64 MiB、budget 128 MiB、max_batches 8）verdict `FAIL`、`complete_blocks=5/10`、`net_benefit_claimed=false`：Quick 7/10 有效（T1 校正均值 +48,202,313 B，95% CI -38,586,280 至 +134,990,906 B），Smart 6/10 有效（T1 校正均值 +64,406,187 B，95% CI -568,243 至 +129,380,617 B）；5 次安全停止（block 0 control 宿主 MemAvailable 519,016,448 B 低于 512 MiB 硬下限；block 1 Quick 与 block 5/7/8 Smart scope-local file refault 233.68/449.31/144.13/149.62>64 pages/s）；block 5 Quick 为 CLI `no_target` 零动作。PR #85 的 `target_met` 零动作重试在 Smart block 0 生效（重试接受 134,217,728 B、4 批、`budget_spent`）。原始输出 `~/.capy/work/r19c-real-full-10block-rerun-out`，manifest SHA-256：plan.json `f863100e…`、records.json `c0ae2558…`、analysis.json `33be7cc9…`、samples.csv `108eb814…`。
- R20 opt-in anon 多批验证保持 3 批 `requested=accepted=33,718,784 B`、`scope_refault_anon_pages=0`；R19-C/R20 均不宣称净收益，未修改宿主 Swap/ZRAM、未执行系统 PAGEOUT/全局 `drop_caches`、未安装或覆盖系统文件。

## 2026-12-30 R22 收口与真实主机验证补充（Issue #79 / Issue #69）

- R19-A/B/C 历史交接项已修复：零实测减少不再报 OK；`memory.current` 不可读按 `telemetry_missing`；`no_progress` 纳入 early-stop；R19-C 真实主机模式不再因宿主全局 PSI/refault/swap 或 Control 宿主 I/O 超限停止/判 invalid，宿主背景压力只记录并作为 Control 校正后的描述性指标，运行时保留 scope-local refault、workload P95/错误与 MemAvailable 硬下限门。
- R19-C 已切换为当前真实主机受控模式：`--preflight` 仅因能力/容量/工具缺失或 512 MiB 硬下限/fixture headroom 不足阻断，宿主 MemAvailable/PSI 在硬下限以上偏高记入 `warnings`；`--dry-run` 通过；真实受控测量按 `docs/R19-C-EFFECT-EXPERIMENT.md` 执行并记录原始数据，未运行前不宣称净收益。R22 发布准备见 `docs/R22-RELEASE-READINESS.md`，尚未决定版本号、tag、打包或发布。

## 2026-12-30 R21 产品化补充（Issue #77）

- anon/ZRAM 路径改为显式 opt-in，默认关闭：Quick 与自动清理保持 file-only；CLI 需 `--allow-anon`（`--no-anon` 兼容）；GUI Smart/Deep 在确认页明确提示冷匿名页为 opt-in，点击 Execute 后才启用；保留全部 PSI/refault/Swap I/O/ZRAM/disk-swap/identity/取消安全门与冻结 ABI。
- CLI 文本/JSON 增加 `anon_policy=opt_in`、`allow_anon` 与可读停止原因；`scripts/check-anon-preflight.sh` 只读报告 cgroup v2、Swap、ZRAM 健康/空间与 `anon_runtime_ready`，缺失/未知 fail-closed；production-release preflight 摘要增加 `anon_policy=opt_in anon_default=off anon_runtime_ready=...`。
- R19-C 与 R20 真实效果测量已按当前真实主机受控入口执行（Issue #69）：R20 opt-in anon 路径先执行 1 批 12,446,720 B，随后多批验证执行 3 批 `requested=accepted=33,718,784 B`、`observed_anon=33,542,144`、`scope_refault_anon_pages=0`、`stop=budget_spent`（`~/.capy/work/r20-real-multi-1/cli.json`）；R19-C 完整 10-block 已执行（`ccb4069`，8918s），verdict `FAIL`、`complete_blocks=8/10`、`net_benefit_claimed=false`：Smart 10/10 有效但 T1 校正 CI 下界 < 0，Quick block 9 scope-local refault `284.31>64`、block 6 CLI `target_met` 零动作（宿主 MemAvailable 瞬时 +559 MB）；原始输出 `~/.capy/work/r19c-real-full-10block-out`。两者均不宣称净收益；production-release profile/gate 不变，未安装或覆盖系统文件。

- 更新：2026-12-18（R8-R7 实测完成）
- 依据：R8-R5 真机安装/回滚/重装闭环（PR #48 CI 10/10）、R8-R6 能力
  审查与 harness（PR #49 CI 10/10）。

## 当前能力（全部有源码 + 测试 + 真机证据支撑）

| 能力 | 状态 | 说明 |
|---|---|---|
| 默认均衡清理（sync/compact 路径） | 可用，默认 profile **gate=0**（opt-in 安装、默认关闭） | M0 链路；R8-R1..R5 验收 |
| 单进程 PAGEOUT（M1 workingset helper） | 已安装未启用；**真机已执行 4 次** | advised==accepted（6 批 67 MiB 实测）；本机 swap 持续活动下 gate 2 限每轮 1 批后停；R8-R7 §2.3 |
| 用户委托 per-scope cgroup v2 `memory.reclaim` | **已实现**（R18-R21 产品路径；file-only 默认，匿名页需显式 opt-in） | 仅普通用户 delegated subtree；不新增 root helper/daemon，不修改系统 Swap/ZRAM |
| 特权 helper 级 cgroup 回收 / Architecture B 系统级配置 | **未实现**（helper 零副作用拒绝） | 需独立 ADR、威胁模型与 Owner 批准；不得在产品文档宣称 |
| 安装/回滚/重装 | 真机闭环 VERIFIED | 事务化安装器 + 逐文件 SHA 复验 + 备份目录 |
| Polkit 认证链 | 授权→helper root 启动 VERIFIED；对话框/取消路径**环境性不可测**（empower 组全放行） | 处置建议见 R5 报告 §3.6 |

## 实测结论（R8-R7，Owner 批准后执行）

- 真实 PAGEOUT **已执行**：advised==accepted（67129344 B，6 批）或 4096 B
  （1 批，受 gate 2 DISK_SWAP_ACTIVE 限制）；fixture 存活且校验完整。
- **配对实验（3 对）净收益被系统自身回收淹没**：对照组 RSS 同样 1.4 GiB→
  ~5 MiB（zram+swap 压力）；t300 切回延迟 m1 组更慢 196 ms（CI 全负）。
- polkit 真机：拒绝/取消/认证失败/错误身份全部 VERIFIED（零副作用）；
  正常授权（非管理员自身凭据）NOT VERIFIED（action 需 admin）。

## 产品决策待办（依实测数据）

1. M1 是否继续 opt-in → **维持 opt-in，暂不开放**（实测净收益不成立，切回延迟变差）。
2. 是否对指定应用开放 → 待收益/延迟数据。
3. 卡顿场景 → **已实测**：清理后 60–300 s 切回，延迟 +196 ms（zram 解压主导）。
4. 默认均衡清理是否调整 → 待数据。
5. 应用级清理选择 → **值得做，按应用 opt-in**（不支持自动全选）。
6. 特权 helper 级 cgroup 回收 / Architecture B 系统级 ZRAM/Swap 配置 → 本树未实现；需独立 ADR +
   威胁模型 + Owner 批准，当前**不建议**。用户委托 per-scope cgroup v2 `memory.reclaim` 已由 R18-R21 实现并默认 file-only。
