# R10 最终验收报告（Final Acceptance）

- 日期：2026-12-26
- 验收对象：R10 统一发布候选（`feat/r10-release`；代码 HEAD `c92e80a`，文档提交在其后）
- 基线：R9.2 / PR #54 head `d194dfe`；main `0ae2100`
- 统一 Draft PR：**#55**（https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/pull/55）
- 环境：12 核 / 15 GiB RAM；Zamak 0.2.0；GCC 16.2.1；GTK 3.24.52；Xvfb + Openbox +
  xdotool + ImageMagick；`libayatana-appindicator3`；非 root（uid 1000）；无 sudo；
  本机未安装 `wmctrl`；短 TMPDIR `/dev/shm/r10t`（0700）。
- 状态枚举：**VERIFIED** / **FAILED** / **NOT VERIFIED** / **NOT RUN** / **BLOCKED** /
  **SUPERSEDED**（旧车道被新行为取代）。

## 1. 结论

R10 六线已统一集成到同一分支；P0 构建缓存修复、自动规则 UI 修复、新 Xvfb 交互车道、
默认 production 构建、P3A ABI（默认 production）、gate 反汇编（默认 production）、
全量 unittest（1217 tests OK）均已实跑通过。三个生产构建（default、production-clean、
m1-opt-in-candidate）全部成功，P3A ABI 均 PASS（61 asserts），gate 反汇编均 4/4 PASS；
ASan/UBSan 专项 54 tests OK。
已知限制与 R11 批准项见 §4/§5；本报告不把未跑项写成 PASS。

## 2. 验收矩阵

### 2.1 构建、静态检查与全量测试

| 项 | 命令 | 结果 | 判定 |
|---|---|---|---|
| 项目/治理文件 | `python3 scripts/verify_project.py` | PASS（34 required files） | **VERIFIED** |
| Shell 语法 | `for f in scripts/*.sh scripts/ci/*.sh; do bash -n "$f"; done` | PASS（39 scripts） | **VERIFIED** |
| Zamak 静态检查 | `zam check .` | CHECK OK | **VERIFIED** |
| Zamak 单元测试 | `zam test .` | 192 passed, 0 failed | **VERIFIED** |
| 统一构建门 | `bash scripts/zam-build.sh .` | OK；输出 `build/memreduct_zamak-9d1754e2…`，sha `e031c61b…` | **VERIFIED** |
| 全量 unittest（短 TMPDIR） | `TMPDIR=/dev/shm/r10t python3 -m unittest discover -s tests -v` | **1217 tests OK**（skipped=6，expected failures=1，516.174 s） | **VERIFIED** |
| 发布卫生 | `tests/test_publication_hygiene.py` | 3/3 OK（含在 1217 内） | **VERIFIED** |
| 安装/回滚 | `tests/test_install_rollback.py` | 含在 1217 内 OK | **VERIFIED** |
| P0 构建缓存 | `tests/test_r10_build_cache.py`（7 快速 + 1 生产 wrapper 回归） | 8/8 OK（生产回归约 82 s） | **VERIFIED** |
| 构建缓存旧回归 | `tests/test_zam_builder.py` + `tests/test_zam_cache_repro.py` | 13/13 OK | **VERIFIED** |
| 最终验收守卫 | `tests/test_r10_final_acceptance.py` | 4/4 OK | **VERIFIED** |
| 自动规则 UI 单测 | `tests/test_r10f_auto_settings.py` | 含在 1217 内 OK | **VERIFIED** |

> 环境说明：长路径 TMPDIR 下全量测试会出现 54 failures + 2 errors（AF_UNIX 路径过长、
> install sandbox 目录 group-writable、路径边界），改用短 TMPDIR 后全部消失；这是
> 环境要求，不是产品缺陷（详见 `docs/R10-EFFECT-REGRESSION.md` §5）。

### 2.2 P0 构建缓存修复（Zamak 0.2.0 生产 wrapper）

| 项 | 结果 | 判定 |
|---|---|---|
| 删除 included `.c` / header 后重建 | 通过（`test_r10_build_cache`） | **VERIFIED** |
| 重命名 included `.c`（更新/不更新 include） | 通过（更新后重建；不更新失败后恢复） | **VERIFIED** |
| 失败构建清理项目对象/link 结果、无新缓存文件 | 通过 | **VERIFIED** |
| 增量 vs 干净构建符号与行为一致 | 通过 | **VERIFIED** |
| 生产 wrapper 回归：只改 `native/gui_window.c`，不改 `gui_window_prod.c` | 重建断言 `OBJECT MISS native/gui_window_prod.c`、wrapper sha 不变、二进制含 `mr_r10_cache_probe`、vendor 有 HIT；恢复后符号消失 | **VERIFIED** |
| 生产构建日志 | 默认 production 构建中 `gui_window_prod.c` 按新闭包编译；无手动改注释绕过 | **VERIFIED** |

### 2.3 自动规则 UI（R10-F 修复）

| 项 | 结果 | 判定 |
|---|---|---|
| 控件 160–164 鼠标点击循环（15/1/60/5000/3） | 新车道断言通过 | **VERIFIED** |
| 键盘 Tab/Space 循环（20/0/120/2500/7） | 新车道断言通过 | **VERIFIED** |
| canonical schema=2 稀疏文件（144 字节 / 122 字节）与 0600 | 新车道 `cmp` 通过 | **VERIFIED** |
| 重启恢复（20→5、0→1、120→5、2500→1000、7→15） | 新车道断言通过 | **VERIFIED** |
| 越界 `auto_hysteresis=99` 回退默认 10 后点击→15，兄弟字段保留 | 新车道断言通过 | **VERIFIED** |
| 默认关闭、无 `CI_AUTO_RUN` | 新车道断言通过 | **VERIFIED** |
| 生产二进制 F-05 自动模式开关/禁用/无特权子进程 | `p3a-preferences-xvfb.sh` 108 ok 断言通过 | **VERIFIED** |

### 2.4 P3A 偏好 ABI（gdb 实跑）

| 二进制 | 结果 | 判定 |
|---|---|---|
| 默认 production（`artifacts/p2b/memreduct-zamak-production`） | `leg_a=PASS`，`leg_a_pass=61 leg_a_fail=0 leg_a_not_run=0` | **VERIFIED** |
| production-clean（`artifacts/p0a/memreduct-zamak-production-clean`） | `leg_a=PASS`，`leg_a_pass=61 leg_a_fail=0 leg_a_not_run=0` | **VERIFIED** |
| m1-opt-in-candidate（`artifacts/p3c-crossproc/memreduct-zamak-production-crossproc-candidate`） | `leg_a=PASS`，`leg_a_pass=61 leg_a_fail=0 leg_a_not_run=0` | **VERIFIED** |
| 缺二进制 | exit 2（`Production executable missing`），非 PASS | **VERIFIED**（`test_r10_final_acceptance`） |

### 2.5 生产构建、Gate 反汇编与符号隔离

| 构建 | 结果 | 判定 |
|---|---|---|
| 默认 production | 构建成功；无测试符号/字符串；gate 0/0/0/0 4/4 PASS；SHA `8f523896…` | **VERIFIED** |
| production-clean | 构建成功；无测试符号/字符串；gate 1/0/0/0 4/4 PASS；SHA `a0da910e…` | **VERIFIED** |
| m1-opt-in-candidate | 构建成功；无测试符号/字符串；gate 0/1/1/1 4/4 PASS；SHA `b25c7bd1…` | **VERIFIED** |
| m0+m1-candidate | 未构建（本轮不要求） | **NOT RUN** |

### 2.6 Xvfb 产品交互验收

| 车道 | 结果 | 判定 |
|---|---|---|
| `r10-final-xvfb.sh`（新） | **19/19 PASS**（主窗、≥2 次 `CI_MEMORY`、托盘 `probe=1 started=1`、tier、`ring_len>=2`、自动规则鼠标/键盘/持久化/重启/越界、默认关闭、Alt+F4 exit 0、无遗留进程） | **VERIFIED** |
| `p3a-preferences-xvfb.sh`（production 二进制） | **PASS**（108 ok，0 NOT RUN，0 FAIL；含 F-05 自动模式开关/禁用/无特权子进程、四组语言/主题、schema-2 always_on_top、Reset、ZRAM 只读行） | **VERIFIED** |
| `p2b-production-xvfb.sh`（production 二进制） | **PASS**（337×415、927 色、20 s 驻留、WM close exit 0） | **VERIFIED** |
| `r7-smart-clean-xvfb.sh` | **PASS**（analyzing → plan worth=false → declined；无 clean 激活） | **VERIFIED** |
| `p2e-return-key-focus-xvfb.sh` | **PASS**（Return/Tab/Space 到达焦点模型；无 clean 激活） | **VERIFIED** |
| `p3a-recovery-gui-xvfb.sh` | **PASS**（损坏恢复、schema=3 二次确认、符号链接拒绝 status=5） | **VERIFIED** |
| `input-integrity-xvfb.sh` | **PASS**（36/36 到达，0 丢失，loss_rate=0） | **VERIFIED** |
| `p3b-clean-simulation-xvfb.sh` | FAILED：断言点击 Clean 打开 `CI_CLEAN_MENU`，R7 起 Clean 进入智能流程 | **SUPERSEDED**（旧车道，不在 CI） |
| `p3c-crossproc-simulation-xvfb.sh` | FAILED：同上 | **SUPERSEDED**（旧车道，不在 CI） |
| `p3d-composition-panel-xvfb.sh` | 组合页可达且只读断言通过（`CI_COMPOSITION rows=10 ... read_only=true`）；在 `Shift+Tab` 反向导航断言失败（键桥把 `ISO_Left_Tab` 报成 `Tab`） | **FAILED（已知限制）** |
| `p2c-settings-xvfb.sh` | 本机缺 `wmctrl`，未运行 | **NOT RUN**（环境） |

### 2.7 ASan/UBSan 专项

| 套件 | 结果 | 判定 |
|---|---|---|
| `tests/test_r9_scheduler.py` | 17/17 OK（ASan+UBSan） | **VERIFIED** |
| `tests/test_r9_app_coop.py` | 10/10 OK（ASan+UBSan） | **VERIFIED** |
| `tests/test_r10_auto_rules.py` | 27/27 OK（22 规则 + 5 桥接，ASan+UBSan） | **VERIFIED** |

### 2.8 核心回收证据（整合，不重跑）

| 项 | 结果 | 判定 |
|---|---|---|
| R8-R8 文件页即时回收 | immediate scope_inactive_file 均值 −147 MB，CI [−278, −16]；refault_file 全负 CI [−3.3M, −0.7M]；major faults ≈0；PSI ±0.1%；n=3 | **VERIFIED**（即时）；**NOT VERIFIED**（MemAvailable 持续净增） |
| R8-R7 PAGEOUT | 4 次真实执行，advised==accepted；3 对净收益被系统回收淹没；t300 +196 ms | **FAILED**（净收益）；维持 opt-in |
| R9.1 scope-slab | 估算 66 MB vs 实收 0.2 MB；slab Δ=0；EAGAIN | **FAILED**；降级 opt-in |
| R10-E 规划器 A/B | 9 场景；6 delta / 3 identical / 0 unexplained；purity 9/9；zero-budget 9/9；两次运行字节一致 | **VERIFIED**（确定性差分）；真实持续收益 **NOT VERIFIED** |
| R10-D 自动规则 | 22+5 ASan/UBSan；默认关闭；无 PAGEOUT 位；全局位 −1 | **VERIFIED**（决策/桥接）；真实自动执行 **NOT VERIFIED** |
| R10-B 协作安全 | 10/10 + 17/17 ASan/UBSan；五项安全不变量成立；coop gate 默认关闭 | **VERIFIED**（代码/审计）；真实应用 **BLOCKED** |
| R10-C 托盘 | tier/ring/菜单 hermetic + Xvfb 标记通过；曲线绘制未实现；SNI/DBusMenu 未自研 | **VERIFIED**（tier/ring/菜单）；曲线/真实桌面 **NOT VERIFIED** |

### 2.9 统一 Draft PR CI

**PASS**（PR #55，head `1d87f0d`，16/16 checks 全绿；该 head 的 7 个 workflow run 全部
`success`）：

| Workflow run | 事件 | 结果 |
|---|---|---|
| build-and-test（51944359620） | pull_request | success |
| build-and-test（51944355182） | push | success |
| P2B production main window（51944359632） | pull_request | success |
| P2A-R4 isolated GUI probes（51944359676） | pull_request | success |
| R8-R1 opt-in candidate gate evidence（51944359689） | pull_request | success |
| input-integrity（51944359631） | pull_request | success |
| d2b-local-psi（51944359688） | pull_request | success |

覆盖的 16 项检查：`linux` ×2、`P2C settings window under Xvfb` ×2、`zam-cache-regression` ×2、
`Keyboard focus bridge (Return/Tab/Space) under Xvfb` ×2、`Production UI window under X11 (Xvfb)`、
`Production UI surface under Wayland (Weston Headless / Pixman)`、`The production lane still rejects
what it claims to reject`、`m1-opt-in-candidate build + 4-gate disassembly proof`、
`GTK Canvas input (Xvfb / XTEST)`、`GTK Canvas lifecycle (Weston Headless / Pixman)`、
`xvfb-input-integrity`、`d2b-local-psi`。

首轮 CI（head `ebc0c2b`）仅 `linux` 失败：`test_p3a_abi_missing_binary_is_not_run_not_pass`
断言缺生产二进制时必须打印 “Production executable missing”，但 GitHub runner 未安装 `gdb`，
脚本先打印 “Missing ABI test command: gdb” 并同样 exit 2（NOT RUN，不是 PASS）。已在 `9732daa`
修正测试接受任意 exit 2 的缺工具/缺二进制提示；`1d87f0d` 重跑全绿。

## 3. 生产构建与 ABI 明细

### 3.1 production-clean（m0-installed-release）

- 产物：`artifacts/p0a/memreduct-zamak-production-clean`（2,363,440 B，SHA-256
  `a0da910e02a2448e6233296d25fe411750612dbf810a45bb853685e9d7786a68`）；
  helper `00d0debc…`。
- Gate：`mr_production_clean_enabled=1`，其余 0；4/4 PASS。
- P3A ABI：PASS（61 asserts，0 fail，0 not run）。
- 全量 unittest：1217 OK（520.604 s）；`zam test .` 192 passed。

### 3.2 m1-opt-in-candidate

- 产物：`artifacts/p3c-crossproc/memreduct-zamak-production-crossproc-candidate`
  （2,363,440 B，SHA-256 `b25c7bd11493d71a45272d479013bf53b5a3019baa37a153de43e74a39dcc7b5`）；
  workingset helper `d2809f5f…`（35,112 B）。
- Gate：`mr_production_clean_enabled=0`，`mr_xproc_capability_enabled=1`，
  `mr_crossproc_advise_enabled=1`，`mr_workingset_gui_enabled=1`；4/4 PASS。
- P3A ABI：PASS（61 asserts，0 fail，0 not run）。
- 全量 unittest：1217 OK（536.226 s）；`zam test .` 192 passed。
- 未安装、未执行任何特权/回收操作。

## 4. 剩余缺陷与限制

1. **旧车道过时**：`p3b-clean-simulation-xvfb.sh`、`p3c-crossproc-simulation-xvfb.sh`、
   `p0a-production-clean-mock-xvfb.sh`、`p0b-self-preview-xvfb.sh`、
   `p3b-production-gate-xvfb.sh` 仍断言点击 Clean 打开 `CI_CLEAN_MENU`；R7 起 Clean
   按钮进入智能清理流程（`smart_open`）。这些车道不在当前 CI workflow 中；当前一键
   流程由 `r7-smart-clean-xvfb.sh` 覆盖。更新旧车道属 R11。
2. **Shift+Tab 反向导航**：键桥把 `ISO_Left_Tab` 重写为 Tab scancode，libui 报告
   `Tab` 而非 `Shift+Tab`；`p3d` 车道因此失败。实验证明仅移除拦截仍报告 `Tab`；
   本轮未改键桥。
3. **`p2c-settings-xvfb.sh` 本机 NOT RUN**：依赖 `wmctrl`，本机未安装且无 sudo；
   CI runner 安装 wmctrl 后已运行并通过（head `1d87f0d`，`P2C settings window under Xvfb` ×2 PASS）。
4. **托盘历史曲线绘制未实现**：只有 60 槽 ring 数据与 tier 图标；`docs/R10-TRAY.md`
   提到的 sparkline 未落地，按实际代码标注。
5. **SNI/DBusMenu 只验不实现**：Xvfb 无托盘宿主，真实桌面托盘未验证。
6. **真实应用协作 BLOCKED**：无带官方外部接口的应用；首次真实执行需 Owner 批准。
7. **自动模式真实执行未验证**：默认关闭；本轮只验证决策/桥接/UI/默认关闭。
8. **PAGEOUT / scope-slab / 全局 drop_caches**：均非默认；前两者实测净收益不成立，
   后者未批准未执行。
9. **真实桌面验收未做**：Hyprland/Wayland 输入、真实托盘宿主、真实安装/回滚、
   Polkit 正常授权留 R11。
10. **Windows 3.5.2 像素级截图对照**：本机无 Windows 环境，真实 3.5.2 截图对照
    仍为 NOT RUN（见 `docs/UPSTREAM_UI_BASELINE.md`）。

## 5. R11 真机安装验收所需批准事项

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

## 6. 证据索引

- 构建产物与 SHA：`artifacts/p2b/`、`artifacts/p0a/`、`artifacts/p3c-crossproc/`
  （本地构建目录，不入库）；`docs/R10-RELEASE-CANDIDATE.md` §2
- Gate 反汇编：`r10final_tmp/gate-default.txt`（本地证据）；`docs/R10-RELEASE-CANDIDATE.md` §4
- P3A ABI：`r10final_tmp/abi-default/`（本地证据）；`docs/R10-RELEASE-CANDIDATE.md` §5
- Xvfb 车道：`r10final_tmp/lanes/`（本地证据）；`docs/R10-RELEASE-CANDIDATE.md` §3
- 全量测试日志：`/dev/shm/r10t/logs/prod-default.log`（本地证据）
- 核心回收：`docs/R10-EFFECT-REGRESSION.md`、`docs/R8-R8-AB-RESULTS.md`、
  `docs/R8-R7-ACCEPTANCE.md`、`docs/R9-1-ACCEPTANCE.md`、`docs/R9-1-AB-RESULTS.md`、
  `docs/evidence/r10e_planner_ab/`
- 3.5.2 对照：`docs/R10-MEMREDUCT-352-PARITY.md`
