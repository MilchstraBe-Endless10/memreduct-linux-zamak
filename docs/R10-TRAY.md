# R10-C 托盘接线实现报告（TRAY / R10-C）

状态：已实现并通过验证（分支 feat/r10-c-tray）。本文档按**最终实现**描述；旧设计稿
`docs/TRAY-DESIGN.md`（Q18-D，t14）已被本文档取代，仅作历史留档。

## 一、背景

R10-C 任务要求在 Mem Reduct Linux（Zamak Native）加入**系统托盘**：托盘图标按内存占用
分档染色、托盘菜单可显示主窗口 / 立即清理 / 退出。实现分两层：

| 层 | 文件 | 职责 |
|---|---|---|
| Zamak 纯逻辑 | `src/tray.zm`（97 行） | 样本 Ring（60 容量）、tier 分档、无 IO/FFI/时钟，可单测 |
| C 桥 | `native/tray_bridge.c`（461 行）+ `tray_bridge.h` | 托盘生命周期、菜单构造、图标切换，libayatana-appindicator3 用 **dlopen 运行时加载**（最小系统缺包时二进制仍可启动）；GTK3 保持链接期直接链接 |

接线点（`src/main.zm`）：extern 声明 :415-419；`tray_ring` 初始化 :5249
（`tray: tray.ring_new()`）；CI emit 三处（见 §八）。

## 二、最终架构

```
GUI tick（1s）
  ├─ 每 3s 取一个样本（与 refresh() 同节奏）
  │    percent_hundredths ← memory.percent_hundredths()（6.70% = 670，整数×100）
  │    ring_push(&tray_ring, percent_hundredths)          ── 纯逻辑，Zamak 侧
  │    tier ← tray_tier(percent_hundredths)               ── 纯逻辑，Zamak 侧（C 侧不重复推导阈值）
  │    mr_tray_update(percent, tier, psi_centi, zh)       ── C 桥刷新状态行 + 换图标
  │         ↳ test_mode 时 emit CI_TRAY_UPDATE
  ├─ mr_tray_poll() 消费至多一个挂起动作（1=show / 2=quit / 3=clean）
  │    ↳ test_mode 时 emit CI_TRAY_ACTION；动作 3 走 clean_menu_row_1(s) 后 canvas.redraw
  └─ 启动时一次：mr_tray_probe() → mr_tray_start_default(zh)
        ↳ test_mode 时 emit CI_TRAY_START
```

关键设计：**菜单动作不回灌 Zamak**。菜单 handler 只置 volatile 标志
（take_show_window / take_clean_request / take_quit_request），GUI tick 轮询这些标志并
走与主窗口自身相同的 `set_settings_open(false)` / `activate(501.0)` / `close_window`
路径；**零 FFI 回调跨回 Zamak、零窗口枚举**。Quit 特意路由到 close_window，使进行中的
内存操作能像点 X 一样阻塞它；Clean now 与弹出菜单的 Clean 行同入口，托盘点击不会偏离
菜单点击。

## 三、契约 3 语义（mr_tray_poll）

`mr_tray_poll` 每次调用**至多消费一个**挂起动作，按优先级：take_show_window → **1**；
take_quit_request → **2**；take_clean_request → **3**；无挂起 → **0**。三个标志均为
volatile，只有一个线程（GUI tick）读写，无跨线程竞态。

对应 CI_TRAY_ACTION 输出（test_mode 时，main.zm :4195-4208）：

| action | 语义 | emit |
|---|---|---|
| 1 | 显示主窗口 | `CI_TRAY_ACTION action=show_window presented={mr_gui_show_main_window()}` |
| 2 | 退出 | `CI_TRAY_ACTION action=quit requested=true`（随后 close_window(s)） |
| 3 | 立即清理 | `CI_TRAY_ACTION action=clean_now dispatched={clean_menu_row_1(s)}`（随后 canvas.redraw()） |

## 四、tray_tier 分档（src/tray.zm）

阈值单位是**百分之百分数**（6.70% = 670；70% = 7000；90% = 9000），与
memory.percent_hundredths() 和 C 桥消费的单位一致：

| 区间（percent_hundredths） | tier | 图标名（freedesktop 图标主题，tray_bridge.c :144-147） |
|---|---|---|
| < 7000 | 0 NORMAL | `utilities-system-monitor` |
| 7000 – 8999 | 1 WARNING | `dialog-warning` |
| ≥ 9000 | 2 DANGER | `dialog-error` |

阈值与上游 Mem Reduct 3.5.2 的染色语义同源（70% 橙 / 90% 红）。tier 在 Zamak 侧每个样本
算一次后**作为数字**交给 mr_tray_update，C 侧只把 tier 映射成图标名、**从不重复推导阈值**
（tray_bridge.h 明示），sparkline 用同一 tier，两视图不可能互相矛盾。C 侧还有 clamped_tier
兜底（tier<0→0；tier>2→2）。

## 五、pump 3s / 样本 Ring 60

- Ring 容量 `RING_CAPACITY = 60`（固定容量，不扩容；填满后覆盖最旧样本，`head` 循环写）。
- 采样节奏 = GUI tick 每 3s 追加一个样本（与 refresh() 同节奏），60 个样本覆盖最近
  **三分钟**，与上游 3 分钟窗口一致。
- `src/tray.zm` 全部函数无文件、无时钟、无 FFI，纯逻辑可单测：
  - `ring_new` / `ring_push` / `ring_at` / `ring_len`（覆盖填充态与满态，`ring_at` 对两态统一
    用 `(head + i) % n`，填满前 head==len 模运算即恒等）
  - `tray_tier` 边界单测：0/520/6999→NORMAL；7000/8999→WARNING；9000/10000→DANGER（:68-75）

## 六、菜单与语言 relabel

- 菜单构造（tray_bridge.c :305-333）：状态行（insensitive）＋ 分隔线 ＋ 显示主窗口 ＋
  **立即清理（Child 3）** ＋ 分隔线 ＋ 退出（Child 5）＝ 5 项含状态行和两条 separator。
- **3 个 connect 全部是 "activate" 信号**，分别对应 Child 2（show）/ Child 3（clean）/
  Child 5（quit）——不用菜单 id / 其它信号的混合路由。
- 入口 `mr_tray_start_default("Mem Reduct Linux", tier_icon_names[0], zh)`：zh=1 时菜单文案为
  **显示主窗口 / 立即清理 / 退出**（含状态行共四项 relabel 目标）。
- mr_tray_update（:358-385）在语言切换时 relabel 全部四项（状态行 + 三个动作项），
  图标只在 tier 变化时换；成功返 1。

## 七、start 幂等 / probe 返 1 / 每进程一次

- `mr_tray_start` 幂等：**第二次调用是 no-op，报告缓存结果**。状态机：缓存 ≠ -2 直接返
  缓存；`tray_load() != 1` 返 -1；菜单失败返 -1；indicator NULL 返 -1；成功置 1。
- `mr_tray_probe`：so 与全部必需符号解析成功返 **1**；库缺失返 0；dlopen/dlsym 其它错误返 -1。
- 每次/每个动作的统一不变量：**probe 与 start 每进程各只跑一次**（main.zm :5332-5335 启动路径），
  不构成轮询；之后 GUI tick 只调 update/poll。
- `mr_tray_update` 前置短路：`tray_start_result != 1 || tray_indicator == NULL` 时直接返 -1
  （托盘从未成功启动则不再尝试）。
- 依赖：libayatana-appindicator3.so.1 运行时 dlopen（缺失时 probe=0，托盘静默缺席，应用可用）；
  dbus-python / pygobject(Gtk3) / openbox / xdotool 仅测试链依赖。

## 八、CI 三 emit 与测试断言

| emit | 位置 | 内容 | 测试断言 |
|---|---|---|---|
| CI_TRAY_START | main.zm :5332-5335（启动路径 test_mode 分支） | `probe={tray_probe} started={tray_started}` | 有（test_tray_bridge.py） |
| CI_TRAY_UPDATE | main.zm :3979-3985（tray_face_push 内） | `percent_hundredths={} tier={} psi_centi={} applied={}` | **无断言、不补**（契约决定） |
| CI_TRAY_ACTION | main.zm :4195-4208（tick 内 poll 后） | 见 §三 | 有（test_tray_bridge.py） |

tray 相关 unittest 8 项全绿（含 poll 优先级、show/clean/quit 消费、语言切换 relabel、
空 ring、probe stub 库、start 建菜单），见 §十验证清单。

## 九、SNI / xembed 与 Xvfb 环境限制（实证）

- 契约：**SNI/DBusMenu 只验不实现**。
- 实机观测（`build/tray-sni-test/`，2026-12-23 23:09-23:10，dbus-monitor.log 440 行铁证）：
  应用唯一会话（:1.2）在启动时依次发 GetNameOwner / GetAll /StatusNotifierWatcher 打到
  watcher(:1.0) 并收到 PropertiesChanged 广播，**随后整个 440 行日志无一条
  RegisterStatusNotifierItem / RegisterStatusNotifierHost method_call**（两轮一致）。
- 判定：fake_sni_watcher.py 的 `IsStatusNotifierHostRegistered()` 返 `dbus.Boolean(False)`
  → appindicator 判定「无托盘宿主」→ 放弃 SNI 注册 → 走 xembed fallback；而 Xvfb 纯 X11
  **无系统托盘宿主**（xprop 只见 `_XKB_RULES_NAMES`，无 `_NET_SYSTEM_TRAY_S0`）→ 图标
  无可安置处 → shot-root.png 为空白（263B）。
- 结论：这是**环境限制，不是代码缺陷**；已证 watcher 侧无丢消息（gdbus 手动注册立收），
  差异 100% 在 app 侧协议选择。禁止伪造注册成功。真实桌面（GNOME/KDE/Hyprland 托盘桥 +
  StatusNotifierWatcher 在线）下 SNI 路径按相同构造走。
- 证据文件：fake_sni_watcher.py、run-watcher-smoke.sh（冒烟通过）、run-sni-test.sh
  （sni-events.log / watcher.out.log / app.out.log / openbox.log / found.txt=927,2097439 /
  window-titles.txt 空 / shot-root.png 空白）、run-sni-observe.sh + dbus-monitor.log + xprops.txt。

## 十、5 命令验证清单（真实退出码）

| # | 命令 | 结果 |
|---|---|---|
| 1 | `zam check .` | exit 0 |
| 2 | `bash -n scripts/*.sh` | OK |
| 3 | `zam test .` | **183 passed**, exit 0 |
| 4 | `zam build .` | BUILD_EXIT=0（OBJECT HIT） |
| 5 | `python3 -m unittest discover -s tests -v` | **1155 tests / 419.8s**, failures=2（基线已知：
①路径边界 ②gtk_window_deiconify 符号），skipped=7，expected failures=1，exit 1 |

tray 相关 8 项 unittest 全 ok：test_actions_bind_to_show_clean_quit /
test_language_switch_relabels_rows_and_status / test_placeholder_stays_bare_when_nothing_measured /
test_poll_empty_returns_zero / test_poll_prioritizes_quit_over_clean /
test_poll_show_clean_quit_then_consumed / test_probe_resolves_stub_library /
test_start_builds_documented_menu。

## 十一、偏好存储（托盘无关，一并实证）

`$XDG_CONFIG_HOME`（绝对）否则 `$HOME/.config`；目录 `memreduct-zamak`（0700）；
格式 `schema=%d\nlanguage=%s\ntheme=%s\n`。测试预写样本
`build/shot-home-agent3/.config/memreduct-zamak/preferences.conf`（0600）。

## 十二、风险与注意

- 生产构建（test_mode=false / clean_simulation=false）的「立即清理」是**真 pkexec**：绝不
  在测试环境点击。
- 托盘缺失不阻断应用（probe=0 时静默缺席）；未使用 SNI/DBusMenu 实现，xembed 在无托盘
  宿主环境无处安放，属于上游 appindicator 既定协议选择。
