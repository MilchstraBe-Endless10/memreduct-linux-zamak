# R10 终版 — Mem Reduct 3.5.2 功能对照

- 日期：2026-12-26
- 对照基准：Henry++ Mem Reduct **v3.5.2**（tag `2f5c55d15f69a2c88859e036b16c6f4c971e1968`，见
  `docs/UPSTREAM_UI_BASELINE.md`）
- 被测对象：R10 统一发布候选（`feat/r10-release`，代码 HEAD `c92e80a` + 本报告所在文档提交）
- 状态枚举：**已实现** / **部分实现** / **未实现** / **Linux 无等价** / **默认关闭（opt-in）** /
  **需要重新设计**。每一项都给出代码或测试/车道证据；没有证据的能力不写「已实现」。

> 口径说明：本表对照的是「3.5.2 的功能面」而不是 Windows 内部机制。Linux 没有
> Windows 的 working set / standby list / modified page list / system cache 对象，
> 因此不会把 Linux 的 per-scope `memory.reclaim` 或 `drop_caches` 冒充成同名 Windows
> 机制；语义不同处在表中明确写出。

## 1. 主窗口与清理能力

| 3.5.2 功能 | Windows 机制 | R10 Linux 实现 | 状态 | 证据 |
|---|---|---|---|---|
| 主窗口三组统计（Physical memory / Pagefile / System working set） | `GlobalMemoryStatusEx` 等 | Physical memory 用 `/proc/meminfo` MemTotal/MemAvailable；Pagefile 用 SwapTotal/SwapFree；System working set 在 Linux 无对应对象，界面如实显示「Linux 无此指标」 | **已实现**（前两组）/ **Linux 无等价**（第三组，不伪造） | `src/main.zm`、`src/memory.zm`；`scripts/ci/r10-final-xvfb.sh` 断言主窗启动与 ≥2 次 `CI_MEMORY` |
| 一键清理（Clean 按钮） | 提权后按勾选区域执行 | R7 智能流程：分析（真实诊断）→ planner（worth 门）→ 既有 balance_exec 授权路径；`worth_cleaning=false` 时展示理由不执行；CI 用 mock 快照源，不触发真实清理 | **已实现**（更保守：证据决定是否动手） | `src/main.zm` `smart_open`；`scripts/ci/r7-smart-clean-xvfb.sh` PASS（analyzing → plan worth=false → declined，无 clean 激活） |
| 八区域勾选清理（working set / standby / modified / system cache 等） | `REDUCT_MASK_*` 位图 | Linux 无这 8 个区域；改为 per-scope 文件页优先（`memory.reclaim`，swappiness=0）+ 可选机制 | **需要重新设计**（已按 Linux 语义重设计） | `src/planner.zm`；`docs/R8-R8-RECLAIM-ENGINE.md`、`docs/R8-RECLAIM-MAP.md` |
| 文件页优先均衡清理 | — | 默认引擎；按 scope 回收冷文件页；低收益/压力恶化/冷却/refault 门保护 | **已实现**（默认） | R8-R8 实测：immediate scope_inactive_file 均值 −147 MB，CI [−278, −16]；refault_file 全负 CI [−3.3M, −0.7M]；major faults ≈0；PSI ±0.1%；n=3，保留不利样本 balanced#2 |
| scope-slab 回收 | — | R9.1 实测估算 66 MB vs 实收 0.2 MB（slab Δ=0，EAGAIN）；已降级 opt-in | **默认关闭（opt-in）** / 实测 **FAILED** | `docs/R9-1-ACCEPTANCE.md`、`docs/R9-1-AB-RESULTS.md`（含 R9.2 测量方法勘误） |
| 单进程 PAGEOUT（M1 workingset helper） | — | R8-R7 真机执行 4 次，advised==accepted（67.1 MiB/6 批或 4 KiB/1 批）；3 对交织实验净收益被系统回收淹没；t300 切回延迟 +196 ms（CI 全负） | **默认关闭（opt-in）** / 净收益 **FAILED** | `docs/R8-R7-ACCEPTANCE.md`、`docs/R8-R8-AB-RESULTS.md` |
| 全局 drop_caches（页缓存/slab） | — | helper 代码+测试就绪；默认 gate=0；未安装未执行；自动规则桥接层映射 −1，任何白名单组合都到不了 | **默认关闭（opt-in）** / 未执行 | `native/production_clean_gate_default.c`、`native/auto_exec.c`；gate 反汇编见 `docs/R10-RELEASE-CANDIDATE.md` |
| 清理结果反馈 | 状态栏/气泡「释放 N MB」 | 结果页分 requested / accepted / target_delta / settled_30s / settled_60s / refault / ZRAM 成本 / PSI 变化 / stop reason；明确「机器波动≠软件释放量」「持续收益尚未验证」 | **已实现**（比 3.5.2 更细分口径） | `src/smart_clean_ui.zm`、`src/main.zm`；`docs/R9-1-PRODUCT-STATUS.md` |

## 2. 自动清理规则（R10-D 引擎 + R10-F UI）

| 3.5.2 功能 | R10 Linux 实现 | 状态 | 证据 |
|---|---|---|---|
| 占用达阈值时清理（%） | 规则引擎 `auto_rules`：threshold 75..98 默认 90；滞回 5..20 默认 10；冷却 5..1440 默认 30；PSI 守卫 1..10000 centi 默认 4000；机制掩码 1..15 默认 1（仅 file-first） | **已实现（默认关闭）** | `native/auto_rules.c/.h`；`tests/test_r10_auto_rules.py` 22 例 ASan/UBSan |
| 每隔指定时间清理（分钟） | `auto_interval_enable` 0/1 默认 0；`auto_interval_min` 5..1440 默认 30；定时路径仅在开关打开且压力未到线时进入 | **已实现（默认关闭）** | 同上；`test_timer_disabled_by_default_even_when_told_to_tick` |
| 自动清理规则编辑器（UI） | 设置 → Advanced 控件 160–164：四个数值旋钮在合法值集合内循环（160: 10→15→20→5→10；162: 30→60→120→5→30；163: 4000→5000→2500→1000→4000；164: 1→3→7→15→1），161 为 0/1 开关；标签显示当前值；点击/空格立即经 C setter 落盘；重启读回 | **已实现** | `src/settings_ui.zm`、`src/main.zm`；`scripts/ci/r10-final-xvfb.sh` 19/19 PASS（鼠标+键盘+重启恢复+越界回退） |
| 自动模式默认关闭、不得悄悄激活 | 默认 `enabled=0`、`interval_enable=0`；UI 初始不勾选；只有显式用户动作才写非默认值/1 | **已实现** | `native/auto_rules.c`；`r10-final-xvfb.sh` 断言默认运行无 `CI_AUTO_RUN` |
| 自动模式只走已验证 file-first 路径 | 可执行集 = 白名单 ∩ 调度器已注册候选；全局页缓存/全局 slab 位在桥接层映射 −1；无 PAGEOUT 位 | **已实现** | `native/auto_exec.c`；`tests/test_r10_auto_rules.py` `AutoExecBridgeTest` 5 例 |
| 自动模式真实执行效果 | 默认关闭；本轮未在真机开启自动模式执行真实回收 | **NOT VERIFIED**（真实自动执行） | 见 `docs/R10-FINAL-ACCEPTANCE.md` §R11 |
| 全局热键（3.5.2 默认 Ctrl+F1） | 设置页保留控件 131/132 但 Linux 禁用；无全局热键后端 | **未实现** | `src/settings_resources.zm:210-211`（`linux_enabled=false`） |
| 开机自启 / 最小化启动 / Skip UAC / 定期更新 | Linux 不写 `~/.config/autostart`；无 UAC/更新检查 | **未实现**（平台不适用或明确不做） | `scripts/ci/p3a-preferences-xvfb.sh` 断言不写 autostart；`docs/UPSTREAM_UI_BASELINE.md` §5 |

## 3. 系统托盘（R10-C）

| 3.5.2 功能 | R10 Linux 实现 | 状态 | 证据 |
|---|---|---|---|
| 托盘图标按占用分档染色 | tier 0/1/2（<70% / 70–89.99% / ≥90%），图标名 `utilities-system-monitor` / `dialog-warning` / `dialog-error` | **已实现** | `src/tray.zm`、`native/tray_bridge.c`；`tests/test_tray_bridge.py`；`r10-final-xvfb.sh` 断言 `CI_TRAY_START probe=1 started=1`、tier 与 percent 一致 |
| 托盘菜单（显示主窗口 / 立即清理 / 退出） | 5 项菜单（状态行 + 分隔线 + 3 动作）；动作只置 volatile 标志，由 GUI tick 轮询走与主窗口相同路径 | **已实现**（hermetic 测试） | `tests/test_tray_bridge.py` 8 项；Xvfb 无 StatusNotifier 宿主，菜单点击不在 Xvfb 车道覆盖 |
| 托盘历史曲线（sparkline） | 60 槽 ring 历史数据（每 3 s 一个样本，覆盖最近 3 分钟）已维护并随 `CI_TRAY_UPDATE ring_len=` 暴露；**曲线绘制未实现** | **部分实现**（数据面有，绘制无） | `src/tray.zm` `ring_*`；`src/main.zm` `tray_face_push`；`docs/R10-TRAY.md` 提到的 sparkline 未落地，按实际代码标注 |
| 托盘单击/中键动作配置 | 3.5.2 的单击/中键动作配置未实现；R10-C 只提供固定菜单动作 | **未实现** | `docs/R10-TRAY.md` §六 |
| SNI / DBusMenu | 只验证不实现；dlopen `libayatana-appindicator3`，缺失时静默缺席不阻断应用 | **部分实现**（依赖 appindicator 的 xembed/SNI 行为，仓库内无自研 SNI/DBusMenu） | `docs/R10-TRAY.md` §九；Xvfb 无托盘宿主，真实桌面托盘 **NOT VERIFIED** |

## 4. 设置、偏好与恢复

| 3.5.2 功能 | R10 Linux 实现 | 状态 | 证据 |
|---|---|---|---|
| 五页设置（General / Memory cleaning / Appearance / Tray icon / Advanced） | 五页 + 第 6 页只读「内存构成」；控件 ID 与 3.5.2 资源对齐；中英双语 | **已实现** | `src/settings_ui.zm`、`src/settings_resources.zm`；`scripts/ci/p3a-preferences-xvfb.sh`（生产二进制，真实用户模式） |
| 偏好持久化 | `preferences.conf` schema 2，稀疏序列化（仅非默认写行），0600，canonical 字节序 | **已实现** | `native/preferences_store.c`；`scripts/ci/p3a-preferences-abi.sh`（生产二进制 gdb 实跑，见 `R10-RELEASE-CANDIDATE.md`） |
| 损坏/未来版本/不安全对象恢复 | 损坏文件走恢复事务；schema=3 二次确认；符号链接拒绝（status=5）且不建备份 | **已实现** | `scripts/ci/p3a-recovery-gui-xvfb.sh` PASS（场景 A/B/C） |
| Reset 二次确认 | 有（控件 105 → 模态 701/702） | **已实现** | `src/settings_ui.zm`；`p3a-preferences-xvfb.sh` |
| 语言切换（English / 简体中文） | 有；设置页与主窗菜单/托盘 relabel | **已实现** | `p3a-preferences-xvfb.sh`；`tests/test_tray_bridge.py` relabel 用例 |
| 暗色主题 / 置顶 / 清理前确认 | 有（schema 2 键 theme / always_on_top / confirm_clear） | **已实现** | `p3a-preferences-xvfb.sh`；`p3a-preferences-abi.sh` |

## 5. 诊断与内存构成

| 3.5.2 功能 | R10 Linux 实现 | 状态 | 证据 |
|---|---|---|---|
| 物理内存/交换/ZRAM 只读展示 | 主窗三组 + ZRAM 只读行（orig/compr/ratio）；不写 `/sys/block/zram*`、不 swapon/swapoff | **已实现** | `src/main.zm`、`src/zram.zm`；`p3a-preferences-xvfb.sh` ZRAM 行 OCR 检查（本机无 tesseract 时如实 NOT RUN） |
| 内存构成诊断 | 设置第 6 页只读面板 10 行（MemAvailable / inactive file / active file / anon / cached / slab reclaimable / slab unreclaimable / ZRAM used / disk swap used / PSI some avg10），标注三种口径（瞬时估计/动作后留存/预期收益） | **已实现**（只读） | `src/composition.zm`、`src/settings_ui.zm` `draw_composition`；`scripts/ci/p3d-composition-panel-xvfb.sh`（见 §8 限制） |
| 进程级内存归因 | cgroup v2 leaf-scope 归因 + 一致性自检；不聚合祖先 slice | **已实现**（Linux 原生，强于 3.5.2 的进程枚举） | `src/diagnostics.zm`；`docs/R7-WINDOWS-MATRIX.md` §1 |
| PSI / refault 压力指标 | PSI some/full（centi）+ refault 速率（workingset 优先、pgrefault 回退，缺分量整组 −1） | **已实现**（Linux 原生） | `src/diagnostics.zm`、`src/memory.zm` |

## 6. 应用级清理（逐进程 / 协作）

| 3.5.2 功能 | R10 Linux 实现 | 状态 | 证据 |
|---|---|---|---|
| Empty working set（逐进程） | Linux 等价是 per-scope `memory.reclaim`（文件页优先）；语义不同，已记录 | **已实现**（语义不同） | `docs/R8-RECLAIM-MAP.md`、`docs/R8-R8-RECLAIM-ENGINE.md` |
| 应用协作式释放（malloc_trim over unix socket） | 适配器 + 参考后端；`SO_PEERCRED` + cgroup scope 授权；auth≠authorization；调度器 coop gate 默认关闭 | **架构 VERIFIED / 真实应用 BLOCKED** | `native/app_coop.c/.h`；`docs/R10-COOP-SAFETY.md`；`tests/test_r9_app_coop.py` 10/10 ASan/UBSan |
| 真实应用支持 | 本机无带官方外部接口的应用；首次真实应用执行需 Owner 批准 | **BLOCKED** | `docs/R9-1-ACCEPTANCE.md` §B；`docs/R10-FINAL-ACCEPTANCE.md` §R11 |

## 7. 安装、权限与回滚

| 3.5.2 功能 | R10 Linux 实现 | 状态 | 证据 |
|---|---|---|---|
| 安装/卸载/回滚 | 事务化安装器 + 逐文件 SHA 复验 + 备份目录；`tests/test_install_rollback.py` | **已实现**（测试/既有真机闭环）；R11 真机安装验收待批准 | `scripts/install-arch.sh`、`scripts/rollback-arch.sh`、`scripts/uninstall-arch.sh`；`docs/R8-R7-ACCEPTANCE.md` |
| 提权清理（pkexec/helper） | 授权→helper root 启动链已实现；默认 production gate=0；production-clean 构建 gate=1 但未安装未执行 | **默认关闭（opt-in）** | `native/production_clean_gate_default.c`、`native/async_privileged_production.c`；gate 反汇编见 `R10-RELEASE-CANDIDATE.md` |
| Polkit 对话框/取消路径 | 拒绝/取消/认证失败/错误身份 VERIFIED；正常授权（非管理员自身凭据）NOT VERIFIED | **部分 VERIFIED** | `docs/PRODUCT-STATUS.md`、`docs/R8-R7-ACCEPTANCE.md` |

## 8. 输入与键盘

| 3.5.2 功能 | R10 Linux 实现 | 状态 | 证据 |
|---|---|---|---|
| 键盘 Tab/Return/Space 到达应用焦点模型 | P2E 修复：GTK 窗口级绑定不再吞掉 typewriter 键；主窗 Return 打开根菜单、设置窗 Space 打开语言弹窗且窗口不关闭 | **已实现** | `scripts/ci/p2e-return-key-focus-xvfb.sh` PASS；`scripts/ci/input-integrity-xvfb.sh` PASS（36/36 到达，0 丢失） |
| Shift+Tab 反向导航 | 键桥把 `ISO_Left_Tab` 重写为 Tab scancode，libui 报告 `Tab` 而非 `Shift+Tab`；设置页反向 Tab 导航不生效 | **未实现 / 已知限制** | `scripts/ci/p3d-composition-panel-xvfb.sh` 在 `CI_SETTINGS_KEY name=Shift+Tab` 断言失败；`native/gui_window.c` `canvas_typewriter_scancode` |
| 鼠标点击/菜单/设置控件 | XTEST 真实指针点击；R10-FINAL 新车道覆盖自动规则控件鼠标+键盘循环 | **已实现** | `scripts/ci/r10-final-xvfb.sh` 19/19 PASS；`p3a-preferences-xvfb.sh` |

## 9. 汇总：与 3.5.2 的差距

**已覆盖的功能面**：主窗口三组统计（第三组如实标注无等价）、一键智能清理流程、
文件页优先均衡清理、自动清理规则引擎 + 设置 UI（默认关闭）、托盘图标分档/菜单/历史
ring、五页设置 + 内存构成只读页、偏好 schema 2/恢复/ABI、诊断与 PSI/refault/ZRAM
只读展示、per-scope 应用级清理、事务化安装/回滚、键盘 Tab/Return/Space 与鼠标交互。

**明确差距（不粉饰）**：

1. **托盘历史曲线绘制**未实现（只有 60 槽 ring 数据与 tier 图标）；SNI/DBusMenu 未自研，
   Xvfb 无托盘宿主，真实桌面托盘未验证。
2. **真实应用协作释放** BLOCKED（无带官方接口的应用；首次执行需 Owner 批准）。
3. **自动模式真实执行**未验证（默认关闭；本轮只验证决策引擎、桥接、UI 持久化与默认关闭）。
4. **Shift+Tab 反向导航**未实现（键桥限制，p3d 车道因此失败）。
5. **全局热键、开机自启、最小化启动、Skip UAC、更新检查**未实现（平台不适用或明确不做）。
6. **PAGEOUT / scope-slab / 全局 drop_caches** 均非默认：PAGEOUT 与 slab 实测净收益不成立，
   全局 drop_caches 未批准未执行。
7. **真实桌面验收**（Hyprland/Wayland 输入、真实托盘宿主、真实安装/回滚、Polkit 正常授权）
   留待 R11，需 Owner 逐项批准。

## 10. 证据索引

- 上游基准：`docs/UPSTREAM_UI_BASELINE.md`、`docs/CAPABILITY-AUDIT.md`
- 回收引擎与实测：`docs/R8-R8-RECLAIM-ENGINE.md`、`docs/R8-R8-AB-RESULTS.md`、
  `docs/R8-R7-ACCEPTANCE.md`、`docs/R9-1-ACCEPTANCE.md`、`docs/R9-1-AB-RESULTS.md`
- R10 各线：`docs/R10-AUTO-RULES.md`、`docs/R10-COOP-SAFETY.md`、`docs/R10-E-AB-RESULTS.md`、
  `docs/R10-TRAY.md`、`docs/R10-F-INTEGRATION.md`
- 最终验收：`docs/R10-FINAL-ACCEPTANCE.md`、`docs/R10-RELEASE-CANDIDATE.md`、
  `docs/R10-EFFECT-REGRESSION.md`、`docs/R10-IMPLEMENTATION-REPORT.md`
