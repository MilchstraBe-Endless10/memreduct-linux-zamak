# R11 最终验收报告（R11-FINAL）

- 日期：2026-12-26
- 分支：`feat/r11-release`（自 `origin/main` @ `6448a35` 创建）
- 基线：PR #55 已合并（merge commit `6448a355c747792a49c4c57d75f81cfa44db83e3`，
  main CI run 51952749370 success）；main 历史含 R8 → R9 → R9.1 → R9.2 → R10-A..F →
  R10-FINAL（`aa650b5`）
- 统一 Draft PR：https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/pull/56
- 状态枚举：**VERIFIED** / **FAILED** / **NOT VERIFIED** / **NOT RUN** / **BLOCKED**

## 1. 结论

R11-FINAL 在继承 R11 真机验收成果（`docs/R11-REAL-MACHINE-ACCEPTANCE.md`，不重复基础
实验）的基础上完成：正式 `production-release` 构建、安装器正式接线（默认路径拒绝
CI-hook 构建，新增 `--production-release` / `--check-production-release`）、GUI 局部
收口、自动清理受控 fixture 验收、p3a 车道竞态修复与回归测试、四份 R11 文档归档脱敏。
真实系统安装/回滚/重装**未执行**，等待 Owner 明确批准后按 `docs/R11-INSTALL-PLAN.md`
执行 10 项验收。

## 2. 统一发布基线

| 项 | 值 |
|---|---|
| main 基线 | `6448a355c747792a49c4c57d75f81cfa44db83e3`（PR #55 合并提交） |
| 工作分支 | `feat/r11-release`（自 `origin/main` 创建） |
| 最终 HEAD | 08f1dc1（代码、测试与文档提交；本记录提交在其后） |
| 统一 Draft PR | https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/pull/56 |
| CI | PASS（PR #56，head 08f1dc1，15/15 checks 全绿；该 head 的 6 个 workflow run 全部 success；`linux` 1248 tests OK） |

## 3. 验收矩阵

### 3.1 构建、静态检查与测试

| 项 | 命令 | 结果 | 判定 |
|---|---|---|---|
| 项目/治理文件 | `python3 scripts/verify_project.py` | PASS（34 required files） | **VERIFIED** |
| Shell 语法 | `for f in scripts/*.sh scripts/ci/*.sh; do bash -n "$f"; done` | PASS | **VERIFIED** |
| Zamak 静态检查 | `zam check .` | CHECK OK | **VERIFIED** |
| Zamak 单元测试 | `zam test .` | 196 passed, 0 failed | **VERIFIED** |
| 全量 unittest（构建内，`TMPDIR=/tmp`） | `python3 -m unittest discover -s tests` | **1248 tests OK**（skipped=6，expected failures=1，483.360 s） | **VERIFIED** |
| 发布卫生 | `tests/test_publication_hygiene.py` | 3/3 OK | **VERIFIED** |
| 安装/回滚 | `tests/test_install_rollback.py` + `tests/test_install_uninstall_package.py` | 29 tests OK | **VERIFIED** |
| R11 安装器 release 测试 | `tests/test_r11_install_release.py` | 11 tests OK | **VERIFIED** |
| R11 p3a 车道竞态回归 | `tests/test_r11_hyprland_lane.py` | 4 tests OK | **VERIFIED** |
| R11 自动清理受控验收 | `tests/test_r11_auto_acceptance.py` | 12 tests OK | **VERIFIED** |
| CI 全量 unittest（head `08f1dc1`） | `linux` job | 1248 tests OK（skipped=33，expected failures=1，325.798 s） | **VERIFIED** |

- CI 首轮（head `a996cb6`）`linux` 失败于既有 flake：`tests/test_crossproc_candidates.py`
  的固定夹具 PID（5000..5039）与 runner 测试进程自身 PID（5018）冲突，扫描器按设计跳过
  自身 PID，导致 `test_candidate_after_previous_32_row_limit_is_offered` 得到 40 != 41。
  已在 `d245537` 修复（`add_process` 夹具 PID 避开测试进程自身 PID，直接写夹具改用
  `add_process` 返回目录），本地 26 tests OK + 自身 PID 碰撞模拟通过；`d245537` 的
  `linux` 全量 1244 tests OK。
- 统一 Draft PR CI（head `08f1dc1`）：15/15 checks 全绿；该 head 的 6 个 workflow run
  （`build-and-test` pull_request + push、`input-integrity`、`P2A-R4 isolated GUI probes`、
  `P2B production main window`、`R8-R1 opt-in candidate gate evidence`）全部 success。
- 前序 head `d245537`（1244 tests OK）与 `8ba09e5`（1248 tests OK）同样 15/15 checks 全绿。
- CI 第二轮（head `30012e7`）`R8-R1` 失败于另一处既有 PID 冲突 flake：
  `test_crossproc_helper.FixtureTreeTest.test_app_scope_accepts_multiple_verified_members_in_the_same_scope`
  的夹具目标 PID 4242 恰好被 helper 子进程自身拿到，helper 按设计拒绝 `target_is_self`。
  已在 `08f1dc1` 修复（`run_helper` 遇到 `target_is_self` 时换新子进程 PID 重试；
  真正的 self-refusal 回归仍会在重试后失败），本地 `FixtureTreeTest` 48 tests OK，
  `08f1dc1` 的 `R8-R1` 与 `linux`（1248 tests OK）均通过。

### 3.2 正式 production-release 产物

构建命令：

```bash
ARTIFACT_DIR="$PWD/artifacts/r11/production-release" \
  bash scripts/ci/build-production-release-gui.sh
```

| 产物 | SHA-256 |
|---|---|
| `memreduct-zamak-production-release` | eb4b9587e61df7119cf52b7c57c83f043252c471ec174ca00b8a1b957103f8f0 |
| `memreduct-zamak-helper` | 00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68 |
| `io.github.milchstrasse_endless10.memreduct.zamak.policy` | 1f4eced31a2c8da2fb9f67f7af3c5c8e518d95f8138ad7441f43396a5394b029 |

- `production-release-sha256.txt`：三行与上表一致。
- `profile.txt`：`profile=production-release`、`base_profile=m0-installed-release`、
  `pagecache_gate=enabled`、`crossproc_gate=disabled`、`advise_gate=disabled`、
  `workingset_gate=disabled`、`runtime=production-no-test-hooks`。
- `gate-disassembly.txt`：4/4 PASS（`mr_production_clean_enabled` returns_1，`mr_xproc_capability_enabled` / `mr_crossproc_advise_enabled` / `mr_workingset_gui_enabled` returns_0）
- `p3a-abi.log`：`leg_a=PASS`，`leg_a_pass=61 leg_a_fail=0 leg_a_not_run=0`
- 生产符号检查：无测试钩子/禁用 gate 符号（`forbidden_count=0`），4 个 gate 符号均为 `T`，18 个必需功能符号齐全
- 干净构建与增量构建一致性：`scripts/zam-build.sh` 强制重建；
  `tests/test_r10_build_cache.py` 覆盖增量 vs 干净构建符号与行为一致。

### 3.3 安装器正式接线

| 项 | 结果 | 判定 |
|---|---|---|
| 默认无参 `install-arch.sh` | exit 2 拒绝（提示 CI-hook 构建不得进入正式安装） | **VERIFIED** |
| `--manifest` | 6 个 release 目标（无 crossproc/workingset） | **VERIFIED** |
| `--check-production-release <release gui>` | 通过（`Production-release preflight passed: profile=production-release pagecache_gate=enabled crossproc_gate=disabled advise_gate=disabled workingset_gate=disabled no_test_hooks=true … install=not_run`） | **VERIFIED** |
| 预检查拒绝项 | pagecache gate=0、crossproc gate=1、测试钩子字符串、缺功能符号、manifest 不匹配、policy 未固定 helper 路径、实验性 helper marker 均拒绝 | **VERIFIED**（`test_r11_install_release`） |
| 沙箱安装 → 回滚 → 重装 | 通过（只装 6 目标、不装 crossproc/workingset、备份/恢复/重装往返） | **VERIFIED**（`test_r11_install_release` + `test_install_rollback`） |
| 真实系统安装/回滚/重装 | 未执行（需 sudo，等待 Owner 批准） | **NOT RUN** |

### 3.4 GUI 局部收口

| 项 | 实现 | 判定 |
|---|---|---|
| 精简主窗 ZRAM | 主窗只保留一行摘要（设备、已用/总量、压缩比、算法）；`zram_line2`/`zram_line3` 字段移除 | **VERIFIED**（`zam test .` + `zam check .`） |
| 详细 ZRAM/Swap 移入内存构成页 | 内存构成页新增 4 行：ZRAM 详情（算法/磁盘/原始→压缩/压缩比）、ZRAM 内存（已用/峰值/上限）、Swap 详情（已用/总量/空闲/zram 交换）、只读声明；`CI_COMPOSITION` 新增 10 个字段与 `detail_lines=4` | **VERIFIED**（`zam test .`；p3d 车道断言已扩展） |
| 明确 Linux 不支持的 Windows 指标 | 系统工作集三格改为 `Windows-only metric` / `Windows 专有指标` | **VERIFIED** |
| 区分默认均衡清理与手动全局页缓存清理 | 主窗 Clean 按钮 → 均衡清理（默认）面板；清理菜单第 2 行 `Manual: clean page cache — ENTIRE MACHINE…`，第 10 行 `Default: balanced clean — enrolled apps, file pages only`；M0 确认框标题 `Clean page cache — entire machine` | **VERIFIED** |
| 清理结果三段式 | M0 结果面板分开展示：请求状态 / 目标变化（Cached 前→后）/ 整机观测变化（MemAvailable 前→后），并注明“观测变化不是软件释放量”“Cached 下降是页缓存回收，不是整机净物理内存释放”；`CI_CLEAN` 增加 before/after/delta 字段与 `causal_attribution=none` | **VERIFIED**（`zam check .` / `zam test .`） |
| 保持 3.5.2 视觉结构与轻量栈 | 画布 337×369 不变；仅新增只读文本行与结果面板（复用既有 309×180 面板几何） | **VERIFIED** |

### 3.5 核对：托盘历史曲线、自动清理规则编辑器、设置持久化

| 项 | 核对结果 | 判定 |
|---|---|---|
| 托盘历史曲线（sparkline） | **已实现（R11 后续补全）**：`native/tray_bridge.c` 维护与 `src/tray.zm` 同节奏的 60 槽镜像 ring，每次 `mr_tray_update` 生成 32×32 RGBA PNG 曲线（tier 同色：绿 <70% / 橙 70–89.99% / 红 ≥90%），写入 `$XDG_RUNTIME_DIR/memreduct-zamak-tray/` 并经 `app_indicator_set_icon_theme_path` + 唯一图标名 `memreduct-spark-t<tier>-<seq>` 交给 SNI 宿主；库/目录不可用时回退 tier 图标名。`tests/test_tray_bridge.py` 19 tests OK（PNG 校验、tier 颜色、ring 回绕、回退）；真实 Hyprland + quickshell 桌面验证：SNI `IconName=memreduct-spark-t1-*`、`IconThemePath=/run/user/<uid>/memreduct-zamak-tray`，顶栏显示曲线图标 | **VERIFIED** |
| 自动清理规则编辑器 | 已实现：设置页控件 160–164（滞回 5–20、定时开关、间隔 5–1440、PSI 守卫 1–10000、机制掩码 1–15），鼠标/键盘循环与持久化由 `tests/test_r10f_auto_settings.py` 与 p3a 车道覆盖 | **VERIFIED** |
| 设置保存及重启恢复 | 已实现：`preferences_store.c` 事务写、schema 2 稀疏序列化、损坏/未来 schema 备份恢复；`tests/test_r10f_auto_settings.py`、`tests/test_r11_auto_acceptance.py`（隔离配置根）覆盖 | **VERIFIED** |

### 3.6 自动清理受控 fixture + 隔离配置验收

`tests/test_r11_auto_acceptance.py`（ASan + UBSan，12 tests OK）：规则引擎
（`auto_rules.c`）+ 白名单桥（`auto_exec.c` / `auto_exec_gui.c`）+ 调度器
（`scheduler.c`）+ 隔离配置（`preferences_store.c` 编译期测试根指向临时目录）+
fake cgroup / fake `/proc` 树；不触碰真实 cgroup、不制造整机高内存压力。

| 要求 | 结果 |
|---|---|
| 阈值触发 | 通过（pressure 路径触发一轮 file-first） |
| 定时触发 | 通过（仅 `interval_enable=1` 且到间隔） |
| 最小间隔 | 通过（未到间隔 `WAIT_TIMER`） |
| 冷却 | 通过（冷却窗口内 `WAIT_COOLDOWN`，过后可再触发） |
| 滞回 | 通过（活跃期 `WAIT_HYSTERESIS`，恢复过阈值+滞回后 `recovered=1`） |
| 重复触发防护 | 通过（活跃期阻断定时 tick 与二次压力触发） |
| 无候选安全停止 | 通过（空 scope 树 → `NO_CANDIDATE`，accepted=0，双语停止文本） |
| 关闭后立即停止调度 | 通过（`enabled=0` → `DISABLED`，不跑轮次、不改状态；GUI 桥 `last_status=-1`） |
| 只走已验证 file-first 路径 | 通过（默认掩码 → `1<<FILE_FIRST`；全局 pagecache/slab 位映射为 -1；coop 位在默认门禁下为 0；调度器全局 gate 恒 0） |
| 不自动调 M0/M1/全局 Slab/未授权协作释放 | 通过（同上 + `slab_enabled=0`、`coop_enabled=0`、`mr_sched_gate_global_slab()=0`） |
| 隔离配置持久化与重载 | 通过（编辑器 8 个值写入临时配置根，新进程重载后驱动同一决策函数） |

### 3.7 p3a 车道竞态修复

- `scripts/ci/p3a-recovery-gui-hyprland.sh`：新增 `resolve_app_pid()` 轮询解析
  （40×0.05s，`ps -o comm=` 匹配 `*memreduct*` 或 `pgrep -P` 子进程），替换原
  `[[ -n "$resolved" ]] && app_pid=...` 的 `set -e` 竞态；失败时打印明确错误并退出 1。
- `tests/test_r11_hyprland_lane.py`（4 tests OK）：覆盖 stdbuf→app 竞态、子进程解析、
  不可解析失败、脚本不再含旧模式。
- 未改历史原始观测数据（`artifacts/r11-real/` 保持原样）。

## 4. 文档归档（已脱敏）

| 文档 | 内容 |
|---|---|
| `docs/R11-REAL-MACHINE-ACCEPTANCE.md` | R11 真机验收记录（真实 Hyprland 输入、托盘、Polkit 授权 + 真实 `drop_caches=1`），已脱敏：不含本机用户名、主机名、私有路径、PID 与会话标识 |
| `docs/R11-PRODUCTION-RELEASE.md` | 正式 production-release 构建、profile、功能对照、禁止项、gate 语义、SHA-256、符号检查 |
| `docs/R11-INSTALL-PLAN.md` | 安装目标清单、预检查、沙箱往返、真实安装/回滚/重装命令、10 项验收、剩余风险 |
| `docs/R11-FINAL-ACCEPTANCE.md` | 本文件 |

## 5. 已知限制与未完成项

1. **托盘历史曲线（sparkline）**：R11 后续已实现（见 §3.5）；曲线按 60 槽固定 x 轴
   从左向右生长，满 3 分钟后铺满图标宽度。
2. **顶栏托盘图标可见性**：R11 后续已按 Owner 批准修改本机 Omarchy 栏布局
   （`bar.layout.right` 加入 `omarchy.tray` 并 pin `memreduct-linux`），顶栏已显示
   曲线图标；备份与恢复方法见 §6。
3. **真实应用协作释放（app_coop）**：BLOCKED（无带官方接口的应用）。
4. **真实 PAGEOUT / scope-slab / 全局 drop_caches=2/3**：默认关闭；scope-slab 真机
   复测见 §8；PAGEOUT 需临时安装实验性 workingset helper 并经 Polkit 授权（R8-R7 已
   做过真实 PAGEOUT 并判定收益 FAILED）；全局 drop_caches=2/3 需 root，等待 Owner
   在终端输入 sudo 密码后执行。
5. **真实系统安装/回滚/重装**：Owner 已批准，但 sudo 终端提示两次各 5 分钟未输入
   密码而超时；等待 Owner 在终端输入密码后按 `docs/R11-INSTALL-PLAN.md` §8 执行。
6. **真实全局 M0 页缓存回收再次执行**：需 root/Polkit，等待 Owner 在终端输入密码。

## 6. Omarchy 托盘显示说明

- 现象：托盘 StatusNotifierItem 已注册到 quickshell 的
  `org.kde.StatusNotifierWatcher`，DBusMenu（状态行 / Show window / Clean now / Quit）
  工作正常，但顶栏不显示图标。
- 原因：本机 `~/.config/omarchy/shell.json` 的 `bar.layout.tray = []`，且
  `bar.layout.right` 中没有 `omarchy.tray` 控件；这是桌面栏布局配置，不是应用缺陷。
- **已按 Owner 批准修改（R11 后续）**：备份 `~/.config/omarchy/shell.json` 到
  `artifacts/r11-real/tray/shell.json.before-r11`，在 `bar.layout.right` 首位加入
  `{ "id": "omarchy.tray", "pinned": ["memreduct-linux"] }`（`omarchy.tray` 与
  `/usr/share/omarchy/config/omarchy/shell.json` 默认布局一致；`pinned` 让图标直接
  显示在顶栏而不是折叠在托盘抽屉里），执行 `omarchy-restart-shell` 生效。
- 验证：真实 Hyprland + quickshell 桌面顶栏显示曲线图标（`artifacts/r11-real/tray-sparkline/`
  截图），SNI `IconName=memreduct-spark-t1-*`、`IconThemePath=/run/user/<uid>/memreduct-zamak-tray`。
- 恢复方法：`cp artifacts/r11-real/tray/shell.json.before-r11 ~/.config/omarchy/shell.json`
  后执行 `omarchy-restart-shell`；或删除 `bar.layout.right` 中的 `omarchy.tray` 条目。
- 结论：不把该桌面配置限制误判为应用缺陷；应用侧注册、菜单与动作已在真实桌面验证。

## 7. Owner 批准与执行状态

1. Owner 已批准继续剩余项并批准 sudo（2026-12-27）。真实安装/回滚/重装 10 项验收已全部
   执行（§8.4）；真实 M0 页缓存回收再验证与全局 `drop_caches=2/3` 受控实验已完成
   （§8.5）。
2. 不默认执行 PAGEOUT / 全局 Slab / 其他实验性回收；不合并 main、不删除历史分支、
   不发布正式 Release。

## 8. R11 后续：托盘曲线、栏布局与真机实验

### 8.1 托盘历史曲线（sparkline）— VERIFIED

- 实现：`native/tray_bridge.c` 在每次 `mr_tray_update` 把样本推入 60 槽镜像 ring，
  生成 32×32 RGBA PNG 曲线（tier 同色：绿 <70% / 橙 70–89.99% / 红 ≥90%），写入
  `$XDG_RUNTIME_DIR/memreduct-zamak-tray/memreduct-spark-t<tier>-<seq>.png`，通过
  `app_indicator_set_icon_theme_path` + 唯一图标名交给 SNI 宿主；库或目录不可用时
  回退 tier 图标名（`utilities-system-monitor` / `dialog-warning` / `dialog-error`）。
- 测试：`tests/test_tray_bridge.py` 19 tests OK（PNG 签名/CRC/32×32/tier 颜色/透明背景、
  ring 回绕、回退路径）；全量 unittest 1248 tests OK（构建内）。
- 真机验证：真实 Hyprland + quickshell 桌面，SNI `IconName=memreduct-spark-t1-*`、
  `IconThemePath=/run/user/<uid>/memreduct-zamak-tray`，顶栏显示曲线图标
  （`artifacts/r11-real/tray-sparkline/`）。

### 8.2 Omarchy 栏布局 — VERIFIED

- 备份 `~/.config/omarchy/shell.json` → `artifacts/r11-real/tray/shell.json.before-r11`；
  在 `bar.layout.right` 首位加入 `{ "id": "omarchy.tray", "pinned": ["memreduct-linux"] }`；
  `omarchy-restart-shell` 生效；顶栏显示曲线图标。恢复方法见 §6。

### 8.3 scope-slab 真机复测 — FAILED（EAGAIN 部分回收）

- 命令：`python3 scripts/r9_1_slab_verify.py --out artifacts/r11-real/experiments/r11-scope-slab.json`
- 结果：请求 58,671,296 B（inactive_file 47,083,520 + slab_reclaimable/2 11,587,776），
  `write()` 返回 -1 / errno 11（EAGAIN，部分回收）；立即快照：scope memory.current
  Δ 55,603,200 B、slab Δ 8,334,704 B、file Δ 47,079,424 B；重读后 slab Δ 15,204,296 B；
  20000 文件 SHA-256 前后一致（`5ecf5910…`），无数据损坏；重读重建 0.235 s。
- 判定：**FAILED**（EAGAIN，slab 实际回收 8.3 MB 低于 slab 份额 11.6 MB）；产品默认
  `slab_enabled=0` 不变。

### 8.4 真实安装/回滚/重装（10 项验收）— 第 1–7 项 VERIFIED，第 8–10 项等待 sudo 密码

- 预检查（不需要 root）已在最终产物上通过：
  `gui_sha256=eb4b9587e61df7119cf52b7c57c83f043252c471ec174ca00b8a1b957103f8f0`。
- 安装前状态已记录：`artifacts/r11-real/install-acceptance/01-pre-install-state.txt`
  （旧 GUI `950c69b7…`、旧 helper `b0652c8a…`、policy `1f4eced3…` 等 6 目标）。
- 沙箱 install→rollback→reinstall 已在最终产物上通过（6 目标、SHA-256 匹配、回滚恢复
  安装前状态、重装 SHA-256 匹配）。

| # | 验收项 | 结果 | 证据 |
|---|---|---|---|
| 1 | 旧版本完整备份 | **VERIFIED**：备份目录 `/var/lib/memreduct-zamak-backup/20261227-140718-634911520`，manifest 6 条 `existed`，`files/` 6 文件 SHA-256 与安装前一致 | `01-pre-install-state.txt`、`04-backup-contents.txt` |
| 2 | 正式安装 | **VERIFIED**：`sudo bash scripts/install-arch.sh --production-release "$PWD/artifacts/r11/production-release/memreduct-zamak-production-release"` → EXIT=0，输出成功消息 | `03-install.txt` |
| 3 | 已安装文件 SHA-256 | **VERIFIED**：6 目标逐一匹配（GUI `eb4b9587…`、helper `00d0debc…`、policy `1f4eced3…`、desktop `9a6ffadd…`、LICENSE `3972dc97…`、THIRD-PARTY `05032acf…`） | `05-installed-sha256.txt` |
| 4 | GUI 启动 | **VERIFIED**：普通用户以隔离 `HOME`/`XDG_*` 启动 `/usr/bin/memreduct-zamak`，主窗 class `memreduct-zamak`、title `Mem Reduct`、337×416，显示物理内存/交换/ZRAM 行、Auto: off、Clean memory | `screens/01-main-window.png` |
| 5 | Hyprland 输入及托盘 | **VERIFIED**：真实键盘事件到达（F2 打开 `Settings - Mem Reduct`；Tab/Space/End/Return 改语言；Escape 关闭）；SNI `Id=memreduct-linux`、`IconName=memreduct-spark-t1-*`、`IconThemePath=/run/user/<uid>/memreduct-zamak-tray`、`Status=Active`；DBusMenu `Show window`（id=4）聚焦主窗、`Quit`（id=7）使进程退出 | `05-tray-sni.txt`、`screens/02-settings-window.png`、`screens/03-settings-zh.png` |
| 6 | 设置持久化 | **VERIFIED**：键盘改语言为 `zh-CN` → `preferences.conf`（0600）`schema=1 language=zh-CN theme=light`；Escape 关闭后重启，主窗中文界面恢复；损坏文件（`07-corrupt-preferences.conf`）走恢复路径：Reset 确认后生成 0600 备份 `.preferences.bak.9b83e295…`（原损坏内容），`preferences.conf` 恢复默认 `schema=1 language=en theme=light`，状态栏 “Original settings backed up; defaults restored.” | `06-preferences-zh.conf`、`screens/04-main-zh.png`、`screens/05-main-zh-after-restart.png`、`screens/08-reset-modal-corrupt.png`、`screens/09-settings-recovered.png` |
| 7 | 受控 file-first 清理 | **VERIFIED**：主窗 Tab×5 + Return 进入智能清理 → 2 tick 后 Confirm scope → Return 执行；telemetry `requested_bytes=100663296`（96 MiB）、`accepted_bytes=99708928`（95.1 MiB）、`batches=3`、`stop_name=pressure_worse`、`verdict_name=idle`、`settled_30s_bytes=234065920`、`settled_60s_bytes=533504000`（整机 MemAvailable 观测值，不归因为软件释放）、`refault_delta_pages=1540783`、`zram_cost_delta_kib=0`；执行器只对已纳入 scope 的 `memory.reclaim` 写 `swappiness=0`（仅文件页）；全程无 helper/pkexec 进程（未触发 M0/M1/全局 Slab） | `11-smart-clean-last.json`、`10-smart-clean-before.txt`、`12-smart-clean-after.txt`、`screens/11-smart-after-ticks.png`、`screens/13-smart-result2.png`、`screens/14-smart-settled.png` |
| 8 | 安装事务回滚 | **VERIFIED**：`sudo bash scripts/rollback-arch.sh /var/lib/memreduct-zamak-backup/20261227-140718-634911520` → `Rollback complete: 6 target(s) restored to their exact pre-install state.`；6 目标 SHA-256 与安装前一致（GUI `950c69b7…`、helper `b0652c8a…`、policy `1f4eced3…`、desktop `9a6ffadd…`、LICENSE `3972dc97…`、THIRD-PARTY `05032acf…`） | `13-rollback.txt` |
| 9 | 旧版本恢复验证 | **VERIFIED**：回滚后的旧版本 GUI（`950c69b7…`，2247168 B）以普通用户启动，主窗正常显示（337×416，物理内存/交换/ZRAM 行）；旧构建早于托盘桥接，无 SNI 图标属预期 | `screens/15-old-version-main.png` |
| 10 | 正式版本重新安装 | **VERIFIED**：再次执行 `install-arch.sh --production-release` → EXIT=0，新备份 `/var/lib/memreduct-zamak-backup/20261227-142505-586200576`；6 目标 SHA-256 与 `production-release-sha256.txt` 一致（GUI `eb4b9587…`、helper `00d0debc…`、policy `1f4eced3…`、desktop `9a6ffadd…`、LICENSE `3972dc97…`、THIRD-PARTY `05032acf…`）；重装后 GUI 启动正常，SNI `memreduct-spark-t1-*` 注册 | `14-reinstall.txt`、`15-reinstall-gui.txt`、`screens/16-reinstalled-main.png` |

### 8.5 真实 M0 页缓存回收再验证与全局 drop_caches=2/3 受控实验

- 环境：已安装的 production-release（GUI `eb4b9587…`、helper `00d0debc…`）；实验期间机器处于活跃使用状态，所有 Δ 为整机观测值，**不归因为软件净释放**。
- 证据：`artifacts/r11-real/experiments/r11-m0-and-drop-caches.json` 及 `m0-*.txt`、`drop2-*.txt`、`drop3-*.txt`、`*-run.txt`。

| 实验 | 动作 | 观测结果（Δ，kB） | 结论 |
|---|---|---|---|
| 真实 M0 页缓存回收 | `sudo /usr/libexec/memreduct-zamak-helper pagecache`（`drop_caches=1`），EXIT=0 | `Cached` −2,621,936（≈−2.50 GiB）、`Inactive(file)` −2,574,432、`Active(file)` −50,116、`MemFree` +2,568,752（≈+2.45 GiB）、`MemAvailable` −55,808、`Slab` −4,584、`SReclaimable` −24、`SUnreclaim` −4,560、dentry −10、inode −11 | **VERIFIED（请求被内核接受）**：干净页缓存被回收；`MemAvailable` 未上升（观测噪声内略降），说明 Cached 下降不是整机净物理内存释放；helper 不测量回收字节数 |
| 全局 `drop_caches=2` | `echo 2 > /proc/sys/vm/drop_caches`（dentry/inode slab），EXIT=0 | `Slab` −70,548、`SReclaimable` −70,440、`SUnreclaim` −108、dentry −151,392、inode −147,558、`MemAvailable` +81,204、`MemFree` +122,424、`Cached` −6,308 | **VERIFIED（受控实验）**：仅可回收 slab（dentry/inode）下降约 70 MB，SUnreclaim 基本不变；产品默认 `slab_enabled=0` 不变 |
| 全局 `drop_caches=3` | `echo 3 > /proc/sys/vm/drop_caches`（page cache + slab），EXIT=0 | `Cached` −1,661,940（≈−1.58 GiB）、`Inactive(file)` −1,649,808、`Active(file)` −17,900、`MemFree` +1,687,180（≈+1.61 GiB）、`MemAvailable` +16,744、`Slab` −8,468、`SReclaimable` −5,460、`SUnreclaim` −3,008、dentry −14,757、inode −15,345 | **VERIFIED（受控实验）**：页缓存与少量 slab 被回收；`MemAvailable` 仅小幅观测变化，不宣称整机净释放；产品默认不执行全局 drop_caches |

- 说明：M0 实验经 `sudo` 直接调用已安装 helper（与 Polkit 路径调用同一二进制；Polkit 授权路径已在 R11 真机验收中验证）。全局 `drop_caches=2/3` 仅作为受控实验记录，不改变产品默认行为（默认均衡清理仍为 file-first、仅已纳入应用、仅文件页）。

### 8.6 最终提交与 CI

- 代码提交：`a2922a0`（`test: wait for openbox to manage the window before Alt+F4 in the X11 production lane`），
  PR #56 head `capy/r11-final-production-release`。
- CI（`a2922a0`）：15/15 checks 全绿（`linux` 全量 unittest 1248 tests OK；P2C/P2B/P2A-R4/input-integrity/
  R8-R1/m1-opt-in-candidate/zam-cache-regression 等 10 个 workflow runs 全部 success）。
- 说明：`6691521` 的 CI 仅 `Production UI window under X11 (Xvfb)` 因 openbox 刚启动尚未接管窗口时
  发送 Alt+F4 的测试竞态失败（同一 HEAD 的另一次运行通过）；`a2922a0` 在 `scripts/ci/p2b-production-xvfb.sh`
  中等待 `WM_STATE Normal` 并重试关闭请求后修复。
- 本记录提交为 docs-only，代码与 `a2922a0` 相同。
