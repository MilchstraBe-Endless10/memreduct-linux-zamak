# R10 实施报告 — 六线统一集成与发布候选

- 日期：2026-12-26
- 统一发布分支：`feat/r10-release`（自 `feat/r10-f-integration` @ `c92e80a` 切出；
  代码 HEAD `c92e80a`，本报告及同批文档提交在其后）
- 基线：R9.2 / PR #54 head `d194dfe`（`feat/r9-2-scheduler-coop-safety`）；
  main `0ae2100`；merge-base(main, HEAD) = `0ae2100`
- 统一 Draft PR：见 `docs/R10-RELEASE-CANDIDATE.md`（面向 main，Draft，不自动合并）
- 纪律：无真实 PAGEOUT、无全局 drop_caches、无 Swap/ZRAM/swapoff、无杀用户应用、
  无 Polkit/PAM 修改、未覆盖系统安装文件、M1 默认 gate=0、未合并任何 PR、未删除分支、
  未向上游提交。

## 1. 一段话

R10 六条研发线（A 引擎优化、B 协作安全、C 托盘、D 自动规则、E 效果回归、F 集成与
交付）已全部汇入同一分支并核对为祖先关系。本轮在集成中修复了两个真实缺陷：
（1）**P0**：Zamak 0.2.0 原生对象缓存不追踪传递 `#include`，导致生产 wrapper 在
`native/gui_window.c` 变更后复用旧 `gui_window_prod.c` 对象；统一构建门
`scripts/zam-build.sh` 现在按项目源闭包失效、失败构建清理项目对象并恢复上一产物。
（2）R10-F 自动规则 5 个控件原先把数值旋钮折叠成 `!= 0`，默认非零导致打开即勾选、
取消不落盘、重启回弹；现改为合法值循环 + 显示当前值 + 立即落盘 + 重启恢复。
新增 `scripts/ci/r10-final-xvfb.sh` 产品交互车道（19/19 断言通过），并补齐五份 R10
最终报告。真实回收口径不变：默认仍是 R8-R8 验证过的文件页优先均衡清理；PAGEOUT 与
scope-slab 维持 opt-in；自动模式默认关闭；真实应用协作仍 BLOCKED。

## 2. 六线状态

| 线 | 交付 | 提交（分支） | 状态 |
|---|---|---|---|
| A 引擎优化 | exec/gui stop 词汇对齐（9cfe6b6..b372bd5）；规划器 PSI 折扣期望增益排序（fe57f11）、增益份额预算切分（9a0bec5）、结构化 scope 拒绝排除（577bfcc） | `feat/r10-a-engine-opt` @ `577bfcc`（9 提交） | **VERIFIED**（单元测试 + R10-E 9 场景 A/B：6 delta / 3 identical / 0 unexplained） |
| B 协作安全 | `native/app_coop.c` 安全加固（MSG_NOSIGNAL、CLOCK_MONOTONIC 有界等待、fail-closed 目录、SO_PEERCRED + cgroup scope 授权、TRIM 仅 AUTHORIZED 后）；调度器 coop gate 默认关闭；审计文档 `docs/R10-COOP-SAFETY.md` | `feat/r10-b-coop-safety` @ `e7a47f5`（2 提交） | **VERIFIED**（`test_r9_app_coop` 10/10、`test_r9_scheduler` 17/17，ASan/UBSan）；真实应用协作 **BLOCKED** |
| C 托盘 | `native/tray_bridge.c`（dlopen appindicator、GTK3 菜单、poll 标志）、`src/tray.zm`（60 槽 ring、tier 70/90%）、偏好 schema 2、hermetic 测试、`docs/R10-TRAY.md` | `feat/r10-c-tray` @ `a9d355e`（6 提交） | **VERIFIED**（hermetic 8+；Xvfb 标记 `CI_TRAY_START probe=1 started=1`、tier 一致、`ring_len>=2`）；曲线绘制未实现、SNI/DBusMenu 未自研、真实桌面托盘 **NOT VERIFIED** |
| D 自动规则 | `native/auto_rules.c/.h`（默认关闭、决策纯函数、无 PAGEOUT 位）、`auto_exec.c/.h`（白名单→调度器，全局位 −1）、`auto_exec_gui.c/.h`、schema 2 五键、ASan/UBSan 22+5、`docs/R10-AUTO-RULES.md` | `feat/r10-d-auto-rules` @ `5c77d49`（7 提交） | **VERIFIED**（决策/桥接/默认关闭）；真实自动执行 **NOT VERIFIED** |
| E 效果回归 | `scripts/r10e_planner_ab.py` 配对确定性差分回归；`docs/R10-E-AB-RESULTS.md`；`docs/evidence/r10e_planner_ab/`（report.json 与 report_rerun.json 字节一致） | `feat/r10-e-effect` @ `a28653a`（2 提交） | **VERIFIED**（确定性差分）；真实持续收益 **NOT VERIFIED** |
| F 集成与交付 | 六线合并；设置 UI 控件 160–164；p3a ABI 扩展；key_length 修复；prod 符号基线；P0 构建缓存修复；自动规则 UI 循环修复；新 Xvfb 车道；五份最终报告 | `feat/r10-f-integration` @ `c92e80a`（13 提交 + 6 集成提交） | **VERIFIED**（见 §6；最终结果以同一 HEAD 为准） |

## 3. 提交映射（`d194dfe..c92e80a`，共 45 提交）

| 线 | 提交 |
|---|---|
| A（9） | `9cfe6b6` `c9f0cd6` `cd85aad` `6b3365f` `234eb6d` `b372bd5` `fe57f11` `9a0bec5` `577bfcc` |
| B（2） | `45aa501` `e7a47f5` |
| C（6） | `cab6cd3` `f68c7d7` `c0eb082` `fe793d7` `842be11` `a9d355e` |
| D（7） | `6652569` `b7b9f63` `c2812d5` `a9dc72d` `f9e9ed8` `b84c233` `5c77d49` |
| E（2） | `055f89e` `a28653a` |
| F 集成（6） | `e81a362`（merge A）`95d9045`（merge B）`f2d07c0`（merge C）`1cbbd3c`（preferences/zam.toml 并集）`fce54cf`（merge E）`e60ebb7`（preferences 括号修复） |
| F 实现（13） | `2f2c92b` `1e4faa3` `c74759a` `21006d8` `f988421` `8f37d3e` `4ce5283` `f1ac252` `2b75169` `e6d84be` `b2200d7` `aa59f70` `c92e80a` |

祖先核对：A/B/C/D/E 各分支 HEAD 均为 `feat/r10-f-integration` 的祖先；R9.2 `d194dfe`
为基线；main `0ae2100` 为 merge-base。

## 4. P0 — Zamak 0.2.0 生产构建缓存失效修复

### 根因

Zamak 0.2.0 的原生对象缓存按源文件自身哈希命中，不追踪传递 `#include`。生产构建
把 `native/gui_window.c` 换成 `native/gui_window_prod.c`（wrapper 包含
`gui_window.c`）；当只改 `native/gui_window.c` 时，`gui_window_prod.c` 的旧对象仍
命中缓存，生产二进制保留旧行为。R10-C 曾用「手动改注释强制重建」绕过，不可持续。

### 修复（`scripts/zam-build.sh`）

- 新增 `clean_cache()`：`invalidate` 模式删除项目源对应的 `.obj/.obj.sha256` 与
  `.exe/.exe.sha256`；`failed` 模式额外删除构建前快照之外的新缓存文件；keymap 缺失
  时删除全部 `.obj`；keymap 只记录项目源，保留 vendor 对象。
- `cc -MM` 依赖扫描镜像 zam 编译参数（`-std=c11 -O2 -funroll-loops`）；扫描失败不再
  `break`，记录 `scan_failed_sources` 并继续。
- 降级指纹包含 source dirs 全文件树哈希（`find` + `sha256sum`）+ 失败列表 + 已有
  闭包哈希 + `zam.toml` 哈希。
- 构建前快照 cache；失败时 `clean_cache failed`、恢复 `.prev`，消息
  `zam-build: FAILED — previous output restored, success state untouched, failed-build cache objects removed`。
- keymap 刷新只保留项目源。

### 验证

- `tests/test_r10_build_cache.py`：7 个快速用例（删除 included `.c`、删除 header、
  重命名 included `.c` 并更新 include、重命名未更新 include 失败后恢复、失败构建清理
  项目对象/link 结果、失败构建无新缓存文件、增量 vs 干净构建符号与行为一致）+ 1 个
  生产 wrapper 回归（复制 repo 的 `zam.toml/src/native` 到临时目录，应用 production
  swaps：`gui_test.c→gui_runtime_prod.c`、`async_privileged.c→async_privileged_production.c`、
  `gui_window_ci.c→gui_window_prod.c`；基线构建；只改 `native/gui_window.c` 追加
  `int mr_r10_cache_probe(void) { return 0x5A5A; }`，不改 `native/gui_window_prod.c`；
  重建断言 `OBJECT MISS native/gui_window_prod.c`、wrapper sha 不变、二进制含符号、
  vendor 有 HIT；恢复 `gui_window.c` 再重建断言失效且符号消失）。该生产回归实跑
  **OK**（约 82 s）。
- `tests/test_zam_builder.py` + `tests/test_zam_cache_repro.py` 13/13 OK。
- `native/gui_window_prod.c`、`native/gui_window_ci.c` 移除 R10-C 手动改注释说明，
  改为说明统一构建门追踪传递 include。

## 5. R10-F 自动规则 UI 缺陷修复

### 根因

R10-F 原实现把 4 个数值旋钮（160/162/163/164）的勾选态写成
`mr_preferences_auto_*() != 0`；它们的默认值（10/30/4000/1）本来就非零，导致打开
设置窗即显示勾选、取消勾选不落盘、重启后又变回勾选；且 `persist_auto_*` 只写默认值。

### 修复

- `src/settings_ui.zm`：5 个 auto 字段由 bool 改 i64（默认 10/0/30/4000/1）；
  `set_preferences` 接收 i64；新增 `auto_*_default()` 与 `next_auto_*()` 循环
  （160: 10→15→20→5→10；161: 0→1→0；162: 30→60→120→5→30；163:
  4000→5000→2500→1000→4000；164: 1→3→7→15→1；非循环值 fallback 15/1/60/5000/3）；
  `checkbox_checked` 对 160/162/163/164 为「偏离默认值」，161 为「非 0」；标签显示
  当前值；click/Space 循环并写状态文案；自测更新/新增 3 个函数。
- `src/main.zm`：`persist_auto_*` 接收 i64 值并调用 setter；
  `sync_persisted_window_preferences` 与 `settings_initial` 直接传 getter 值（不再
  `!= 0`）；`CI_TRAY_UPDATE` 增加 `ring_len={tray.ring_len(&s.tray_ring)}`。
- `docs/R10-F-INTEGRATION.md` 更新 §2/§3/§4/§5/§8；`tests/test_r10f_auto_settings.py`
  新增 `test_ui_cycle_values_persist_and_reload`（15/1/60/5000/3）。
- `zam check .` OK；`zam test .` 192 passed 0 failed。
- 新车道 `scripts/ci/r10-final-xvfb.sh`：**19/19 PASS**（主窗启动、≥2 次 `CI_MEMORY`、
  托盘 `probe=1 started=1`、tier 与 percent 一致、`ring_len>=2`、Advanced 页鼠标点击
  160–164、canonical schema=2 文件 144 字节、键盘 Tab/Space 循环、Escape 关设置、
  Alt+F4 正常退出 status=0、重启恢复（20→5、0→1、120→5、2500→1000、7→15）、越界
  `auto_hysteresis=99` 回退默认 10 后点击→15 且保留其他字段、默认关闭无
  `CI_AUTO_RUN`、无遗留进程）。

## 6. 验证矩阵（同一 HEAD）

> 最终结果以 `docs/R10-FINAL-ACCEPTANCE.md` 为准；本节只列摘要。所有测试使用短
> TMPDIR（`/dev/shm/r10t`，0700），原因见 `docs/R10-EFFECT-REGRESSION.md` §5。

| 检查 | 结果 |
|---|---|
| `python3 scripts/verify_project.py` | PASS（34 required files） |
| `bash -n scripts/*.sh scripts/ci/*.sh` | PASS（39 scripts） |
| `python3 -m unittest discover -s tests -v`（短 TMPDIR） | **1217 tests OK**（skipped=6，expected failures=1，516.174 s） |
| `zam check .` / `zam test .` / `bash scripts/zam-build.sh .` | CHECK OK / 192 passed 0 failed / OK（sha `e031c61b…`） |
| ASan/UBSan：`test_r9_scheduler` / `test_r9_app_coop` / `test_r10_auto_rules` | 54 tests OK（17 + 10 + 27，7.55 s） |
| 生产构建：default / production-clean / m1-opt-in-candidate | 三者全部成功；SHA 见 `docs/R10-RELEASE-CANDIDATE.md` §2 |
| P3A ABI（`scripts/ci/p3a-preferences-abi.sh`） | 三个二进制均 PASS（各 61 asserts，0 fail，0 not run） |
| Gate 反汇编（`scripts/ci/verify-gate-disassembly.sh`） | default 0/0/0/0、production-clean 1/0/0/0、m1 0/1/1/1 均 4/4 PASS |
| Xvfb 车道（新车道 + 既有车道） | 新车道 19/19 PASS；p3a-preferences PASS（108 ok）；p2b-production PASS；r7/p2e/p3a-recovery/input-integrity PASS；p3b/p3c/p3d 见 §9；p2c NOT RUN（缺 wmctrl） |
| `tests/test_install_rollback.py` / `tests/test_publication_hygiene.py` | 含在 1217 内 OK |
| 统一 Draft PR CI | 见 `docs/R10-RELEASE-CANDIDATE.md`（推送后记录） |

## 7. 核心回收真实增量（摘要）

- **默认均衡清理（R8-R8）**：immediate scope_inactive_file 均值 **−147 MB**，
  CI **[−278, −16] MB**；MemAvailable 全时点 CI 跨零；refault_file 全负 CI
  **[−3.3M, −0.7M]**；major faults ≈0；PSI ±0.1%；n=3，保留不利样本 balanced#2。
  判定：即时文件页回收 **VERIFIED**；MemAvailable 持续净增 **NOT VERIFIED**。
- **PAGEOUT（R8-R7）**：4 次真实执行，advised==accepted（67.1 MiB/6 批或 4 KiB/1 批）；
  3 对交织实验净收益被系统回收淹没；t300 切回延迟 **+196 ms**（CI 全负）；维持 opt-in。
- **scope-slab（R9.1）**：估算 66 MB vs 实收 0.2 MB，slab Δ=0，EAGAIN；**FAILED**，
  降级 opt-in；R9.2 已标注测量方法限制。
- **R10-E 规划器 A/B**：9 场景，6 delta / 3 identical / 0 unexplained；purity 9/9；
  zero-budget 9/9；两次运行字节一致；**VERIFIED（确定性差分）**。
- **R10-D 自动规则**：22+5 ASan/UBSan；默认关闭；无 PAGEOUT 位；全局位 −1；
  **VERIFIED（决策/桥接）**；真实自动执行 **NOT VERIFIED**。
- **R10-B 协作**：10/10 + 17/17 ASan/UBSan；五项安全不变量成立；真实应用 **BLOCKED**。
- **R10-C 托盘**：tier/ring/菜单 **VERIFIED**；曲线绘制未实现；真实桌面托盘
  **NOT VERIFIED**。
- **R10-F UI**：19/19 PASS；**VERIFIED**。

详见 `docs/R10-EFFECT-REGRESSION.md`。

## 8. 3.5.2 对照（摘要）

已覆盖：主窗三组统计（第三组如实标注 Linux 无等价）、一键智能清理流程、文件页优先
均衡清理、自动规则引擎 + 设置 UI（默认关闭）、托盘图标分档/菜单/历史 ring、五页设置
+ 内存构成只读页、偏好 schema 2/恢复/ABI、诊断与 PSI/refault/ZRAM 只读展示、
per-scope 应用级清理、事务化安装/回滚、键盘 Tab/Return/Space 与鼠标交互。

明确差距：托盘历史曲线绘制未实现；SNI/DBusMenu 未自研；真实应用协作 BLOCKED；
自动模式真实执行未验证；Shift+Tab 反向导航未实现；全局热键/开机自启/最小化启动/
Skip UAC/更新检查未实现；PAGEOUT/scope-slab/全局 drop_caches 非默认；真实桌面验收
留 R11。详见 `docs/R10-MEMREDUCT-352-PARITY.md`。

## 9. 剩余缺陷与限制

1. **p3b / p3c / p0a / p0b / p3b-production-gate 旧车道已过时**：它们断言点击 Clean
   按钮打开 `CI_CLEAN_MENU`，而 R7 起 Clean 按钮进入智能清理流程（`smart_open`）。
   这些车道不在当前 CI workflow 中；当前一键流程由 `r7-smart-clean-xvfb.sh` 覆盖。
   更新旧车道属 R11 工作。
2. **p3d 车道的 Shift+Tab 断言失败**：键桥把 `ISO_Left_Tab` 重写为 Tab scancode，
   libui 报告 `Tab` 而非 `Shift+Tab`；设置页反向 Tab 导航不生效。这是已知产品限制，
   本轮未改键桥（实验证明仅移除拦截仍报告 `Tab`）。
3. **p2c-settings 车道本机 NOT RUN**：依赖 `wmctrl`，本机未安装且无 sudo；CI runner
   安装 wmctrl 后可运行。
4. **托盘曲线绘制未实现**：只有 60 槽 ring 数据与 tier 图标；`docs/R10-TRAY.md` 提到
   的 sparkline 未落地，按实际代码标注。
5. **SNI/DBusMenu 只验不实现**：Xvfb 无托盘宿主，真实桌面托盘未验证。
6. **真实应用协作 BLOCKED**：无带官方外部接口的应用；首次真实执行需 Owner 批准。
7. **自动模式真实执行未验证**：默认关闭；本轮只验证决策/桥接/UI/默认关闭。
8. **PAGEOUT / scope-slab / 全局 drop_caches**：均非默认；前两者实测净收益不成立，
   后者未批准未执行。
9. **真实桌面验收未做**：Hyprland/Wayland 输入、真实托盘宿主、真实安装/回滚、
   Polkit 正常授权留 R11。

## 10. R11 真机安装验收所需批准事项

以下每一项都需要 Owner 明确批准后才能执行；本轮**未执行**：

1. **真机安装/回滚/重装**：在目标机器运行 `scripts/install-arch.sh` /
   `scripts/rollback-arch.sh` / `scripts/uninstall-arch.sh`，覆盖系统文件前需批准。
2. **Polkit 正常授权路径**：用非管理员自身凭据完成一次授权→helper root 启动；
   需要批准修改/使用 Polkit 规则或提供测试凭据。
3. **真实桌面托盘**：在带 StatusNotifierWatcher 的桌面（GNOME/KDE/Hyprland 托盘桥）
   验证图标、菜单、语言 relabel；Xvfb 不能替代。
4. **Hyprland/Wayland 输入**：`scripts/ci/input-integrity-hyprland.sh` 与真实键盘
   Tab/Return/Space/Shift+Tab 验收。
5. **真实应用协作释放**：选择带官方外部接口的应用，批准首次真实 TRIM 执行。
6. **自动模式真实执行**：批准开启自动模式并观察真实回收/冷却/PSI 守卫行为。
7. **真实 PAGEOUT / scope-slab / 全局 drop_caches**：与本次 RC 分开审批；本轮 RC
   不包含这些默认能力，也不构成对其收益的认可。
8. **合并本 Draft PR 到 main**：需 Owner 审查与批准；不自动合并。

## 11. 交付物

- 代码：`scripts/zam-build.sh`、`src/settings_ui.zm`、`src/main.zm`、
  `native/gui_window_prod.c`、`native/gui_window_ci.c`、`scripts/ci/r10-final-xvfb.sh`
- 测试：`tests/test_r10_build_cache.py`、`tests/test_r10_final_acceptance.py`、
  `tests/test_r10f_auto_settings.py`
- 文档：`docs/R10-IMPLEMENTATION-REPORT.md`（本文件）、`docs/R10-EFFECT-REGRESSION.md`、
  `docs/R10-RELEASE-CANDIDATE.md`、`docs/R10-MEMREDUCT-352-PARITY.md`、
  `docs/R10-FINAL-ACCEPTANCE.md`；既有 `docs/R10-F-INTEGRATION.md`、
  `docs/R10-AUTO-RULES.md`、`docs/R10-COOP-SAFETY.md`、`docs/R10-E-AB-RESULTS.md`、
  `docs/R10-TRAY.md`
- 证据：`docs/evidence/r10e_planner_ab/`、`docs/R9-1-SLAB-DATA.json` 等
