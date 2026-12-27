# R12 — 需求追溯矩阵（原始需求 → 后续变更 → 当前实现 → 真实执行 → 实际效果）

- 日期：2026-12-27
- 分支：`feat/r12-anon-reclaim`（基于 `feat/r11-release` @ `948fe2a`，即暂停中的 v0.3.0-beta.1 发布候选）
- 需求来源：`docs/PRD.md` v1.0（原始需求）、`docs/ARCHITECTURE.md`、`docs/SECURITY.md`、`docs/ROADMAP.md`、`docs/CAPABILITY-AUDIT.md`、R8–R11 验收/决策文档、R12 指令
- 纪律：**CI 全绿 ≠ 需求全部达标；测试数量 ≠ 产品效果**。本矩阵把“工程功能完成 / 真实执行完成 / 实际效果达标 / 用户需求达标”分开记录，不用前一层替代后一层。

## 0. 状态口径

| 层 | 含义 | 证据类型 |
|---|---|---|
| **工程功能完成** | 代码、测试、构建、文档存在且通过 | 单元测试、ASan/UBSan、构建产物、符号检查、CI |
| **真实执行完成** | 在真机/真实内核/真实桌面/真实安装上实际执行过 | 真机日志、真实内核调用、真实 Polkit 授权、真实安装记录 |
| **实际效果达标** | 受控实验或真机数据证明达到了该条款想要的**效果** | A/B 实验、受控 fixture 实验、真机测量 |
| **用户需求达标** | 原始核心目标（一键真实降低物理内存、保护应用/数据/功能）是否满足 | 以上三层的综合判断，**不因 CI 全绿而升级** |

状态枚举：**VERIFIED** / **PARTIAL** / **FAILED** / **NOT VERIFIED** / **NOT RUN** / **BLOCKED** / **SUPERSEDED** / **PAUSED**。

## 1. 原始 PRD 功能需求（F-01..F-07）

| ID | 原始条款（PRD v1.0） | 后续变更/补充 | 当前实现（文件/符号） | 真实执行证据 | 实际效果证据 | 工程完成 | 真实执行 | 实际效果 | 用户需求达标 |
|---|---|---|---|---|---|---|---|---|---|
| **F-01** | 中文原生 GUI，真实内存数据；Wayland 下正常打开、刷新，不阻塞 | R11 精简主窗 ZRAM、内存构成页 4 行只读详情、Windows 专有指标标注；R12 未改 GUI | `src/main.zm`、`src/memory.zm`、`native/gui_window*.c`、`native/gui_runtime_prod.c`、`native/zram_status.c` | R11 真机 Hyprland 输入（`input-integrity` 36/36 到达）、真实托盘（SNI + DBusMenu）、Xvfb/Wayland 探针；R11 CI 15/15 | GUI 显示真实 `/proc/meminfo`、ZRAM、PSI；无 mock 数据（测试模式除外） | **VERIFIED** | **VERIFIED**（R11 真机） | **VERIFIED**（可用、真实数据） | **PARTIAL**：GUI 可用且数据真实；Windows 3.5.2 视觉对照历史已执行（隔离 GitHub Runner 采集截图并生成比较证据），控件几何 184/184 PASS、最大偏差 1.5 px，但整页 1:1 像素一致性 **NOT PASS**（`docs/RELEASE-READY.md`、`docs/UI_FIDELITY_TEST_PLAN.md`）；12 项译文差异仍 `DECISION_REQUIRED` |
| **F-02** | 手动回收：页缓存（M0）、单进程 PAGEOUT（M1）或用户应用 cgroup v2 `memory.reclaim`；单次授权、单次请求；256/512 MiB 与 1 GiB 请求上限；按实时 RSS 或 anon+file 收费量限幅；显示状态与前后观测，不能称作保证释放量 | R8-R8 默认均衡清理（per-scope file-first，swappiness=0）；R8-R7 PAGEOUT 实测失败保持 opt-in；R9-1 scope-slab 降级 opt-in；**R12 新增 per-scope anon reclaim（`memory.reclaim` + `swappiness>0`，默认关，opt-in）** | M0：`native/memreduct_helper.c` + `packaging/polkit-1/actions/`；file-first：`native/balance_reclaim.c`、`native/balance_exec.c`、`native/scheduler.c`；PAGEOUT：`native/workingset_helper.c`、`native/crossproc_advise.c`；**R12 anon：`native/anon_reclaim.c/.h`、`native/scheduler.c`（`MR_SCHED_SCOPE_ANON`、`mr_sched_execute_scope_anon`）、`tests/test_r12_anon_reclaim.py`** | M0：R11 真机 Polkit 授权 + 真实 `drop_caches=1` **VERIFIED**；file-first：R8-R8 真机 3 对 A/B；PAGEOUT：R8-R7 4 次真实 `process_madvise(MADV_PAGEOUT)`；**R12 anon：受控 fixture 实验（`scripts/r12_anon_experiment.py`，自建 `app-r12-exp-*` scope，非用户应用）** | M0：丢弃全机干净页缓存，不触碰匿名页；file-first：immediate scope inactive_file 均值 −147 MB（CI [−278, −16]），**MemAvailable 无稳定净增**（CI 跨零，t300 均值 −235 MiB）；PAGEOUT：3 对净收益被系统回收淹没、t300 切回延迟 +196 ms → **FAILED（净收益）**；**R12 anon：immediate scope anon −181.38 MiB、file −16.16 MiB、MemAvailable +106.8 MiB、ZRAM 0 增长、net_est 181.38 MiB、6/6 批、stop=budget_met；t300 anon −377.22 MiB vs control −315.71 MiB（增量约 61.5 MiB）；VERIFY 校验和通过，重读 384 MiB anon 10.8 s；详见 `docs/R12-EFFECT-ACCEPTANCE.md`** | **VERIFIED** | M0/file-first/PAGEOUT：**VERIFIED**（真机）；R12 anon：**VERIFIED（受控 fixture）**，真实用户应用 **NOT RUN** | M0：**VERIFIED（页缓存）**；file-first：**VERIFIED（即时）** / **NOT VERIFIED（MemAvailable 持续净增）**；PAGEOUT：**FAILED**；R12 anon：**VERIFIED（即时 anon 回收，受控 fixture）** / **NOT VERIFIED（持续 MemAvailable 净增；真实用户应用）** | **PARTIAL**：手动回收真实可用，但“一键真实降低整机物理内存”在 production-release 上只覆盖文件页；匿名页回收在 R12 原型中默认关闭、仅受控实验 |
| **F-03** | 透明的恢复影响说明与错误信息；取消授权、无权限、不支持均可见 | R11 清理结果三段式（请求状态/目标变化/整机观测变化）+ `causal_attribution=none`；R12 anon 停止原因（EAGAIN/short write/PSI/refault/ZRAM 成本/swap-out 速率）双语文案 | `src/main.zm`、`native/balance_gui.c`、`native/scheduler.c`（停止文案）、`native/anon_reclaim.c`（`stop_reason`） | R8-R7 真实取消/认证失败/错误身份拒绝（helper 零执行）；R11 Xvfb/Wayland 探针；R12 单测覆盖全部停止原因 | 取消授权零副作用；无权限/不支持可见；结果不把 MemAvailable 变化归因为软件释放 | **VERIFIED** | **VERIFIED**（R8-R7/R11） | **VERIFIED**（文案/行为） | **PARTIAL**：说明透明；但“整机净物理内存释放”仍无法给出稳定因果数字（并发负载下观测值） |
| **F-04** | 可恢复设置与操作历史；有状态持久化和关闭机制 | R10-F 自动规则编辑器 8 个值；R11 事务写 schema 2、损坏/未来 schema 备份恢复 | `native/preferences_store.c/.h`、`src/main.zm` | R11 真机 `p3a-recovery-gui-hyprland`（损坏配置备份恢复、符号链接拒绝）；`tests/test_r10f_auto_settings.py`、`tests/test_r11_auto_acceptance.py` | 设置重启后恢复；损坏配置不丢数据（备份 0600） | **VERIFIED** | **VERIFIED**（R11 真机） | **VERIFIED** | **VERIFIED** |
| **F-05** | 可选自动执行和冷却保护；默认为关；不重复弹授权；可停用 | R10-D 自动规则（阈值/定时/冷却/滞回/PSI 守卫/机制掩码）；R11 受控 fixture 验收；R12 anon 不加入自动规则（`anon_enabled` 默认 0，自动规则掩码无 anon 位） | `native/auto_rules.c/.h`、`native/auto_exec.c`、`native/auto_exec_gui.c`、`native/scheduler.c` | R11 `tests/test_r11_auto_acceptance.py` 12 tests（ASan/UBSan，fake cgroup/proc，不触碰真实 cgroup）；R10-D 22+5 tests | 默认关闭；关闭后立即停止调度；只走 file-first；全局位 −1；真实自动执行 **NOT VERIFIED**（未在真机自动触发） | **VERIFIED** | **NOT VERIFIED**（真实自动执行） | **NOT VERIFIED**（真实自动执行） | **PARTIAL**：自动执行能力就绪且默认关，但真实自动执行未验证 |
| **F-06** | ZRAM 只读状态及可选受控策略；检测现有配置、不暗中 swapoff | R11 主窗一行摘要 + 内存构成页 4 行只读详情；R12 把 ZRAM `mm_stat` 作为 anon 回收的物理账本（只读） | `native/zram_status.c/.h`、`src/main.zm`、`native/anon_reclaim.c`（只读 `/sys/block/zram0/mm_stat`、`disksize`） | R11 真机托盘/主窗显示；R12 单测 fake ZRAM 路径；R12 实验读取真实 ZRAM `mm_stat` | 只读展示；不 swapoff；不修改 ZRAM 配置；R12 实验记录 ZRAM orig/compr/used 前后 | **VERIFIED** | **VERIFIED**（只读） | **VERIFIED**（只读） | **VERIFIED**（只读条款） |
| **F-07** | Arch Linux 安装/卸载、发布包；可重装可卸载，回滚说明完整 | R11 正式 `production-release` 构建、安装器 `--production-release` / `--check-production-release`、默认路径拒绝 CI-hook 构建；R12 暂停发布，不转 Ready/不合并/不 tag/不 Release | `scripts/install-arch.sh`、`scripts/rollback-arch.sh`、`scripts/uninstall-arch.sh`、`scripts/ci/build-production-release-gui.sh`、`docs/R11-INSTALL-PLAN.md`、`docs/R11-PRODUCTION-RELEASE.md` | 沙箱安装→回滚→重装 **VERIFIED**（`test_r11_install_release` 11 tests + `test_install_rollback`）；预检查拒绝项 **VERIFIED**；**真实系统安装/回滚/重装 VERIFIED**（R11 §8 第 1–10 项：`Rollback complete: 6 target(s) restored to their exact pre-install state.`、重装 EXIT=0、6 目标 SHA-256 匹配；`docs/R11-INSTALL-PLAN.md` §8、`docs/R11-FINAL-ACCEPTANCE.md` §7.1/§8.4/§8.5） | 沙箱往返通过；真实系统安装/回滚/重装已完成（R11） | **VERIFIED** | **VERIFIED**（R11 真实系统） | **VERIFIED**（R11 真实系统） | **VERIFIED**（R11 真实系统；R12 未重复执行；发布仍暂停） |

## 2. 原始非功能要求与约束

| 条款 | 当前实现/证据 | 状态 |
|---|---|---|
| GPL-3.0-or-later，独立实现并保留 Henry++ 署名；依赖声明齐全 | `LICENSE`、`NOTICE`、`docs/` 依赖声明；`verify_project.py` 34 required files PASS | **VERIFIED** |
| 低常驻资源；性能目标须实测，不得猜数字 | GUI 轻量栈（libui-ng/GTK3）；未做专门常驻 RSS 基准（如实记录：**NOT VERIFIED**） | **NOT VERIFIED** |
| GUI 禁 root；系统写操作封闭白名单 | `docs/SECURITY.md`；helper 只接受固定动作；Polkit action 固定 `exec.path`；R8-R7 错误身份/取消/认证失败零副作用；R11 真机 Polkit 授权 + `drop_caches=1` | **VERIFIED**（代码/测试/真机） |
| 不主动杀进程 | 代码无 kill；R8-R7 fixture 存活+完整；R12 实验 VERIFY 校验和 | **VERIFIED** |
| 不承诺系统速度完全无影响 | UI/文档注记；R8-R8 切回延迟测量；R8-R7 t300 +196 ms 如实记录 | **VERIFIED**（文案/测量） |
| `drop_caches` 不是日常性能优化建议；默认侧重 ZRAM、只读观察、按需回收 | M0 仅手动；自动规则不含全局位（−1）；默认 file-first；ZRAM 只读 | **VERIFIED** |
| 对需要 root 的后台自动化必须先明确授权模型并经过安全验收 | 自动规则默认关；全局位 −1；R11 受控 fixture 验收；真实自动执行 NOT VERIFIED | **PARTIAL** |
| 256 MiB / 512 MiB / 1 GiB 是请求上限，不是回收结果承诺 | UI/文档；R12 anon 默认 budget 256 MiB、batch 32 MiB、max_batches 64；结果含 requested/accepted/net_physical_estimate | **VERIFIED** |
| 整应用 cgroup 请求只允许精确当前用户 app scope、无子 cgroup、逐一核验成员 | `native/scheduler.c`、`native/balance_reclaim.c` 校验；R12 `anon_reclaim.c` 拒绝非本人 scope；测试覆盖 | **VERIFIED**（代码/测试） |
| 内存差异是并发负载下观测值，不是本次回收量的因果测量 | UI `causal_attribution=none`；R12 文档/实验区分 scope 变化、ZRAM 实占、MemAvailable | **VERIFIED**（文案/口径） |
| 提交前必须区分 Linux 页缓存回收与程序匿名内存压缩的技术机制 | `docs/R12-WINDOWS-RECLAIM-PARITY.md`、`docs/R12-KERNEL-CAPABILITY-MATRIX.md`、`docs/R12-EFFECT-ACCEPTANCE.md` | **VERIFIED**（文档） |
| 版本边界：v0.2.0 原型；P6 后才考虑正式公开二进制 | v0.3.0-beta.1 发布 **PAUSED**（PR #56 保持 Draft，未合并/未 tag/未 Release） | **PAUSED** |

## 3. 后续轮次要求（R8–R12）

| 轮次 | 要求/决策 | 实现/证据 | 实际效果 | 状态 |
|---|---|---|---|---|
| R8-R8 | 默认均衡清理（per-scope file-first，swappiness=0）；不把内核自然回收算作软件收益 | `balance_reclaim.c`、`balance_exec.c`；`docs/R8-R8-AB-RESULTS.md`（3 对 A/B） | 即时 scope inactive_file −147 MB（CI [−278, −16]）；MemAvailable 无稳定净增（CI 跨零）；refault 全负；major faults ≈0；PSI ±0.1% | 即时 **VERIFIED**；持续净增 **NOT VERIFIED** |
| R8-R7 | 真实 PAGEOUT 产品收益 | `workingset_helper.c`、`crossproc_advise.c`；`docs/R8-R7-ACCEPTANCE.md`（4 次真实执行） | 3 对净收益被系统回收淹没；t300 切回延迟 +196 ms | **FAILED（净收益）**；保持 opt-in 默认关 |
| R9-1 | scope-slab 估计 | `capacity_ledger.c`；`docs/R9-1-PRODUCT-STATUS.md` | 估算 66 MB vs 实收 0.2 MB；slab Δ=0；EAGAIN | **FAILED**；降级 opt-in |
| R9 | 应用协作式释放（`malloc_trim` 参考后端） | `app_coop.c/.h`；`tests/test_r9_app_coop.py` 10/10 ASan/UBSan | 架构/安全不变量 VERIFIED；真实应用 **BLOCKED**（无带官方外部接口的应用） | 架构 **VERIFIED**；真实应用 **BLOCKED** |
| R10-E | 规划器确定性差分 | `balance_plan.c`；9 场景 A/B | 6 delta / 3 identical / 0 unexplained；purity 9/9；zero-budget 9/9 | 确定性 **VERIFIED**；真实持续收益 **NOT VERIFIED** |
| R10-D | 自动规则决策/桥接 | `auto_rules.c`、`auto_exec.c`；22+5 ASan/UBSan | 默认关闭；无 PAGEOUT 位；全局位 −1 | 决策/桥接 **VERIFIED**；真实自动执行 **NOT VERIFIED** |
| R10-C / R11 | 托盘 tier/ring/菜单/曲线 | `tray_bridge.c`、`src/tray.zm`；`tests/test_tray_bridge.py` 19 tests；R11 真机 SNI/DBusMenu | 真实 Hyprland 托盘菜单/状态行/Show/Quit VERIFIED；曲线 PNG 生成 VERIFIED | **VERIFIED** |
| R11 | 正式 production-release 构建/安装器/预检查/沙箱 | `docs/R11-PRODUCTION-RELEASE.md`、`docs/R11-FINAL-ACCEPTANCE.md`；CI 15/15 | 沙箱安装→回滚→重装 VERIFIED；真实系统安装/回滚/重装 **VERIFIED**（R11 §8 第 1–10 项） | 工程 **VERIFIED**；真实安装 **VERIFIED**（R11） |
| **R12** | 暂停 v0.3.0-beta.1 发布；重新对齐“一键真实降低物理内存（16 GB → 约 8–9 GB 挑战目标，保护应用/数据/功能）”；交付 5 份文档 + 可行机制代码/测试/构建/受控实验 + Draft PR | 见 §4 与 `docs/R12-EFFECT-ACCEPTANCE.md` | 见 §4 | **进行中**（发布保持 PAUSED） |

## 4. R12 指令逐项追溯

| R12 要求 | 交付/证据 | 状态 |
|---|---|---|
| 暂停 v0.3.0-beta.1 发布；保留 production-release、安装包、校验清单、PR 和历史分支；不合并、不 tag、不 Release | PR #56 保持 Draft（head `948fe2a`，CI 15/15）；未转 Ready/未合并/未 tag/未 Release/未关闭旧 PR；审批请求已撤回 | **VERIFIED** |
| 任务 A：Windows 3.5.2 效果级研究 | `docs/R12-WINDOWS-RECLAIM-PARITY.md`（源码行号 + 8 个清理动作效果分类 + Linux 对应与差距） | **VERIFIED**（文档） |
| 任务 B：Linux 内核高级回收能力矩阵 | `docs/R12-KERNEL-CAPABILITY-MATRIX.md`（DAMON/DAMOS、MGLRU、MADV_COLD、cgroup v2、zswap、KSM、ZRAM、drop_caches；权限/可用性/限制/淘汰理由） | **VERIFIED**（文档） |
| 任务 C：应用级内存归还 | `docs/R12-APP-MEMORY-RELEASE.md`（glibc/jemalloc/JVM/Electron/Firefox/Node/IDE；外部可合法调用=unsupported；不注入/不强制 GC/不杀进程） | **VERIFIED**（文档；真实应用 BLOCKED） |
| 任务 D：匿名页与压缩内存能力/容量模型 | `docs/R12-EFFECT-ACCEPTANCE.md` §容量模型；`native/anon_reclaim.c` 物理收益口径（scope anon 下降 − ZRAM used 增长）；不修改 Swap/ZRAM 配置 | **VERIFIED**（文档 + 代码） |
| 任务 E：真实产品效果验收（代表性工作负载、基线 vs 新机制 vs 无清理对照、0/30/60/300 s、原始数据、失败样本） | `scripts/r12_anon_experiment.py` + `docs/evidence/r12/r12-anon-experiment.json` + `docs/R12-EFFECT-ACCEPTANCE.md`（control/file/anon 三臂，384 MiB anon + 128 MiB file fixture，t0/immediate/30/60/300 s，VERIFY 校验和与重读延迟；anon 臂 6/6 批、immediate anon −181.38 MiB、net_est 181.38 MiB、ZRAM 0 增长、MemAvailable +106.8 MiB、重读 10.8 s；file 臂因 `inactive_file=0` 跳过，保留为失败样本） | **VERIFIED（受控 fixture）**；真实用户应用 **NOT RUN** |
| 任务 F：实际代码与集成（优先复用调度器/权限模型/GUI；共享文件单一负责人；独立实验分支 + Draft PR） | `native/anon_reclaim.c/.h`、`native/scheduler.c/.h`（`MR_SCHED_SCOPE_ANON`、`MR_SCHED_STOP_ANON_GUARD`）、`zam.toml`、`tests/test_r12_anon_reclaim.py`（23 tests）、`tests/r12_anon_harness.c`、`tests/r12_file_harness.c`、`scripts/r12_anon_experiment.py`；分支 `feat/r12-anon-reclaim`；Draft PR 待创建 | **进行中**（代码/测试完成，PR 待创建） |
| 禁止重复 R8–R11 低价值实验 | 未重跑 PAGEOUT、未重跑 scope-slab、未重跑安装/回滚、未重跑 GUI 像素对照 | **VERIFIED** |
| 禁止把主要资源投入发布文档/GUI 装饰/测试数量 | R12 新增代码集中在 `anon_reclaim.c` + 调度器接入 + 受控实验；未改 GUI 装饰 | **VERIFIED** |
| 禁止为凑数字关闭应用/删数据/强制换出活跃工作集/改统计口径 | 实验只用自建 fixture scope；VERIFY 校验 SHA-256；不杀用户应用；不修改统计口径；不修改 Swap/ZRAM 配置 | **VERIFIED** |
| 禁止未经批准执行特权回收/修改系统配置/安装实验组件/读取历史密码 | 全程无 sudo、无 Polkit 特权动作、无系统配置修改、无安装；仅用户自管 cgroup 写入 | **VERIFIED** |
| 真实高压力实验需另行申请批准 | 未制造整机高压力；fixture 仅 384 MiB anon + 128 MiB file；未触碰用户应用 | **VERIFIED** |
| 不允许只提交研究报告后宣布研发成功 | 已交付可编译执行器 + 调度器接入 + 测试 + 受控实验数据；但**不宣布产品研发成功**（见 §5） | **VERIFIED**（交付）/ **NOT CLAIMED**（成功） |

## 5. 四层状态总表（核心能力）

| 能力 | 工程功能完成 | 真实执行完成 | 实际效果达标 | 用户需求达标 |
|---|---|---|---|---|
| 中文原生 GUI + 真实内存数据 | VERIFIED | VERIFIED（R11 真机） | VERIFIED（可用/真实） | PARTIAL（整页像素 1:1 NOT PASS；几何 184/184 PASS） |
| M0 全局页缓存回收（`drop_caches=1`） | VERIFIED | VERIFIED（R11 真机 Polkit + 真实执行） | VERIFIED（页缓存丢弃；不触碰匿名页） | PARTIAL（只动文件页） |
| per-scope file-first 均衡清理（默认） | VERIFIED | VERIFIED（R8-R8 真机） | 即时 VERIFIED；MemAvailable 持续净增 NOT VERIFIED | PARTIAL |
| PAGEOUT（M1，opt-in） | VERIFIED | VERIFIED（R8-R7 4 次真实执行） | **FAILED**（净收益不成立；t300 +196 ms） | 不达标（保持默认关） |
| scope-slab（opt-in） | VERIFIED | VERIFIED（R9-1 真机） | **FAILED**（估算 66 MB vs 实收 0.2 MB） | 不达标（降级 opt-in） |
| 应用协作式释放（`app_coop`） | VERIFIED（10/10 ASan/UBSan） | **BLOCKED**（无真实应用） | NOT VERIFIED | 不达标（真实应用 BLOCKED） |
| 自动规则（默认关） | VERIFIED（12 tests 受控 fixture） | **NOT VERIFIED**（真实自动执行） | NOT VERIFIED | PARTIAL |
| 设置持久化/恢复 | VERIFIED | VERIFIED（R11 真机） | VERIFIED | VERIFIED |
| 托盘/状态行/曲线 | VERIFIED | VERIFIED（R11 真机） | VERIFIED | VERIFIED |
| 安装/卸载/回滚 | VERIFIED（沙箱 + R11 真实系统） | **VERIFIED**（R11 真实系统） | **VERIFIED**（R11 真实系统） | **VERIFIED**（R11 真实系统；发布仍暂停） |
| **R12 per-scope anon reclaim（`memory.reclaim` + `swappiness>0`）** | **VERIFIED**（23 tests ASan/UBSan + 构建） | **VERIFIED（受控 fixture）**；真实用户应用 NOT RUN | **VERIFIED（即时 anon 回收：−181.38 MiB，net_est 181.38 MiB，ZRAM 0 增长，数据完整）**；**NOT VERIFIED（持续 MemAvailable 净增；真实用户应用）** | **PARTIAL**（默认关、opt-in；整机 16→8–9 GB 未在真实工作负载验证） |
| **核心目标：一键真实降低物理内存（16 GB → 约 8–9 GB）** | 部分（file-first + M0 + R12 anon 原型） | 部分（受控 fixture；真实用户应用未执行） | **未达标**（见 §6） | **未达标** |

## 6. 未达标的核心要求（如实清单）

1. **“一键真实降低物理内存”尚未在 production-release 上覆盖匿名页**：production-release 的默认一键路径是 file-first（只动文件页）；M0 只动页缓存；PAGEOUT 实测净收益 FAILED；R12 anon 原型默认关闭、仅受控 fixture 实验（immediate anon −181.38 MiB、net_est 181.38 MiB、ZRAM 0 增长、MemAvailable +106.8 MiB、重读 10.8 s），未接入 GUI 一键入口、未在真实用户应用上执行。
2. **16 GB → 约 8–9 GB 挑战目标未达成**：本机当前内存构成（AnonPages 6.87 GiB、Cached 2.32 GiB、SwapCached 3.97 GiB、ZRAM 已用 0.30 GiB、磁盘 swap 已用 28.7 GiB、MemAvailable 2.30 GiB）下，可回收的冷文件页只有 GB 级以下且内核本来就在回收；匿名页回收受冷 anon 池、ZRAM 压缩比/容量、活跃工作集、换入成本与 PSI 限制。受控实验的物理收益（384 MiB fixture 上即时 181.38 MiB）**不等于**整机 16→8–9 GB；按容量模型，本机当前构成下不换出活跃工作集/不丢弃热缓存就无法达到 8–9 GB。
3. **真实用户应用上的匿名页回收未验证**：R12 实验只用自建 fixture scope（384 MiB anon + 128 MiB file），未对用户真实应用执行；真实应用的工作集/换入延迟/数据完整性需另行批准后验证。
4. **真实系统安装/回滚/重装已在 R11 完成并 VERIFIED**（`docs/R11-INSTALL-PLAN.md` §8 第 1–10 项；`docs/R11-FINAL-ACCEPTANCE.md` §7.1/§8.4/§8.5；含回滚 6 目标恢复、重装 EXIT=0、SHA-256 匹配）；R12 未重复执行。注：`docs/R11-FINAL-ACCEPTANCE.md` 早期段落（line 17/99）与 §8.4 标题仍写“未执行/第 8–10 项等待 sudo 密码”，属过时文本，以 §7.1/§8.4 表格/§8.5 为准。
5. **真实自动执行未验证**（自动规则默认关，仅受控 fixture）。
6. **真实应用协作释放 BLOCKED**（无带官方外部接口的应用；不注入/不强制 GC）。
7. **Windows 3.5.2 视觉对照历史已执行，但整页 1:1 像素一致性 NOT PASS**（`docs/RELEASE-READY.md` line 125；`docs/UI_FIDELITY_TEST_PLAN.md` line 120）；控件几何 184/184 PASS、最大分量偏差 1.5 px（line 119–121）；12 项译文差异仍 `DECISION_REQUIRED`。不是 NOT RUN/BLOCKED。
8. **低常驻资源未量化**（无专门常驻 RSS 基准）。
9. **R12 anon 机制未接入 GUI 一键入口/自动规则**：仅 `native/anon_reclaim.c` + `scheduler.c` API + 测试 + 实验脚本；默认关闭（`anon_enabled=0`），不改变 production-release 行为。

## 7. 结论

- 原始需求中**工程功能**大部分已完成并有测试/构建/CI 证据；**真实执行**在 M0、file-first、PAGEOUT、设置恢复、托盘、真机输入/Polkit 上已完成；**实际效果**只有 file-first 即时回收、M0 页缓存回收、设置/托盘等达标，PAGEOUT/scope-slab 失败，MemAvailable 持续净增未验证。
- **用户核心需求“一键真实降低物理内存（16 GB → 约 8–9 GB）”未达标**：R12 找到了并实现了唯一无需新特权/系统配置的新物理回收路径（per-scope anon → ZRAM/swap），但它是 opt-in 原型、受控 fixture 实验，不是 production-release 的默认一键能力；整机 16→8–9 GB 未在真实工作负载上验证。
- **CI 15/15 全绿只说明工程层通过，不代表需求达标**：R11 CI 全绿的同时，真实应用协作 BLOCKED、PAGEOUT 净收益 FAILED、MemAvailable 持续净增 NOT VERIFIED、16→8–9 GB 未达标；真实安装/回滚/重装已在 R11 后补执行并 VERIFIED（§8.4），整页像素 1:1 NOT PASS。
- 发布保持 **PAUSED**：PR #56 保持 Draft，不转 Ready、不合并、不 tag、不 Release；R12 成果在独立分支 `feat/r12-anon-reclaim` 的 Draft PR 中，不影响已安装 production-release。
