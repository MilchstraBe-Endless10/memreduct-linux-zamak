# R7 Windows 3.5.2 对照矩阵：本轮四条线的能力映射

> 基础：`docs/CAPABILITY-AUDIT.md`（Windows 3.5.2 权威源码逐项审计，350 行）。
> 本文只追加第七轮（诊断 / 智能引擎 / 实验 / GUI）的能力行，不重复审计已有结论。
> 状态枚举：**已实现 / 部分实现 / 未实现 / Linux 无等价 / 需要重新设计**。
> 证据一律给 `文件:行` 或测试名；CI 的 336×348 探针尺寸不是生产 UI 目标（AGENTS.md §1）。

## 1. 内存构成诊断（Agent A · `src/diagnostics.zm`）

| Windows 3.5.2 行为 | Windows 机制 | Linux 本轮实现 | 状态 | 证据 |
|---|---|---|---|---|
| 物理内存分组（usage/available/total，`IDS_GROUP_1`） | `GlobalMemoryStatusEx` 经 `_r_sys_getmemoryinfo` | `SysSnapshot` 的 `mem_total_kib / mem_available_kib / …`（meminfo 原值 KiB，未知=-1 绝不写 0） | 已实现 | `src/diagnostics.zm` `parse_sys`；`tests/test_r7_diagnostics.py` 46 项 |
| 分页池/非分页池（paged/nonpaged pool） | `SYSTEM_PERFORMANCE_INFORMATION` | `slab_kib / sreclaimable_kib`（Slab+SReclaimable 是相近但不同口径，字段名如实命名，不冒充分页池） | 部分实现（口径不同，已注明） | `src/diagnostics.zm`；审计 §2「System working set 三格 Not available」同纪律 |
| 系统工作集（`IDS_GROUP_3`，只读统计） | `mem_info.system_cache` | Linux 无此对象；本轮**未**伪造等价指标，继续标「Linux 无此指标」 | Linux 无等价 | `src/main.zm:1917-1920`（既有）；本轮未改动 |
| 进程级内存归因（任务管理器式） | `EnumProcesses` + `GetProcessMemoryInfo`（psapi） | cgroup v2 归因：`ScopeSnapshot`（leaf-scope only，祖先 slice 永不聚合，wrapper 让位给子 scope）+ 归因一致性自检 `attribution_consistent`（fail-closed） | 已实现（机制不同，语义更强：可自检） | `src/diagnostics.zm` `scopes_under` / `attribution_consistent`；本机实测 16 叶子、3.14 GiB ≤ 分母 7.89 GiB |
| 无（Windows 无 LRU 冷热拆分） | — | `active/inactive_anon`、`active/inactive_file`、`cached_file=Cached−Shmem` 拆分 + 增长速率（vmstat 双读窗口） | 已实现（Linux 原生超集，不对应 Windows 任何行） | `src/diagnostics.zm` `sample_sys`；`rate_kib_per_s` |
| 无（Windows 无压力指标） | — | PSI（some/full，厘百分比）+ refault 速率（workingset 优先、pgrefault 回退，缺分量整组 -1） | 已实现（Linux 原生） | `src/diagnostics.zm` `refault_pages` |
| 内存压缩存储统计（Windows 无直接对应，GetSystemInfo 不含） | — | ZRAM orig/compr 双列 + 压缩比（mm_stat col0/col1），swap 行排除 /dev/zram* 防双算 | 已实现（Linux 原生） | `src/diagnostics.zm`（沿用 composition.zm 纪律） |

## 2. 智能清理策略（Agent B · `src/planner.zm` + `native/balance_reclaim.*`）

| Windows 3.5.2 行为 | Windows 机制 | Linux 本轮实现 | 状态 | 证据 |
|---|---|---|---|---|
| Working set 清理（`REDUCT_WORKING_SET=0x01`，系统级 `MemoryEmptyWorkingSets`） | `NtSetSystemInformation(SystemMemoryListInformation, MemoryEmptyWorkingSets)` 清全部进程工作集 | **不实现**。Linux 无系统工作集对象；本轮 planner 恰恰以「冷页优先、active 主导的 scope 排除（`active_dominated`）」为设计原则，方向与清工作集相反 | Linux 无等价（且设计上回避） | `src/planner.zm` worth 门 + 目标排除规则；审计 §1 行 1 |
| 一键「全部清理」（提权后 8 项按勾选执行） | `_app_memoryclean`，非提权重启自己 | 一键流程 = 采样→`planner.plan`→worth 门→既有 balance_exec 授权路径（**授权门禁零改动**）；`worth_cleaning=false` 时展示理由不执行 | 部分实现（更保守：由证据决定是否动手） | `src/main.zm` `smart_open`→`planner.plan`；`src/planner.zm` |
| 自动清理（空闲时/阈值触发） | `REDUCT_MASK_*` 定时器 + 阈值 | **默认关闭且未激活**；本轮仅建立手动一键流程。安全策略验收前不碰自动定时器（AGENTS.md §2） | 未实现（有意保留） | `docs/CAPABILITY-AUDIT.md` §4.6；`src/policy.zm` 仍未接线（纪律保持） |
| 清理范围选择（8 项勾选子菜单） | 区域勾选，非提权全禁用 | 无勾选式区域选择；planner 按 per-scope 冷页预算自动分配（inactive_file 降序），高级信息面板可折叠查看 | 需要重新设计（Linux 无这 8 个区域可勾） | `src/planner.zm` 预算分配；`src/main.zm` 3359-3395 |
| 停止条件（Windows：做完即返回，无守卫） | 无中途守卫概念 | 新增 zram 成本守卫（轮累计 compr 增量>绝对上限即停，fail-closed）+ swap IO 守卫（pswpin+pswpout 速率，fail-closed），默认 0=禁用，现网行为不变 | 已实现（Windows 无对应物，Linux 原生安全护栏） | `native/balance_policy.c` `mr_pol_zram_cost_review`/`mr_pol_swap_io_review`；`tests/test_r7_exec_guards.py` 18 项 |
| 批次概念（无） | 一次全量 | 动态批次入口：`batch_start=0` → 首轮探测批=batch_min，按实测接受率 ≥80%→4×/40-80%→2×/<40%→min+加严，探测是唯一一次放大 | 已实现（Linux 原生，实验 C 验证可重复性 8/8） | `native/balance_reclaim.c:982-1090`；`docs/R7-BENCHMARK-REPORT.md` |

## 3. 结果统计与留存（Agent A+B+C · 遥测）

| Windows 3.5.2 行为 | Windows 机制 | Linux 本轮实现 | 状态 | 证据 |
|---|---|---|---|---|
| 清理后数字反馈（状态栏/气泡：释放 N MB） | 清理前后 `mem_info` 差值直接报告 | **严禁**瞬时峰值冒充释放：结果页分开 requested / accepted / target_delta / settled_30s / settled_60s / refault / ZRAM 成本 / PSI 变化 / stop reason；30/60s 观测经 GLib timeout 后台采样，遥测写 XDG cache | 已实现（比 Windows 原版诚实：区分「请求/接受/维持」） | `src/main.zm` `CI_SMART_SETTLE`/遥测 JSON；`scripts/r7_experiment.py` 口径字段 |
| 历史图表（`IDS_CHART`，内存历史曲线） | 自绘 chart 控件 | 本轮未做历史曲线 GUI（CLI `memory_diagnostics.py --watch/--jsonl-out` 已具备数据面） | 未实现（数据面已就绪） | `scripts/memory_diagnostics.py` |
| 无留存概念 | 每次清理即焚 | 清理遥测 JSON 持久化到 XDG 数据目录（不碰 preferences.conf） | 已实现 | `src/main.zm` 遥测路径；`tests/test_smart_clean_ui.py` |

## 4. 实验验证（Agent C · `docs/R7-BENCHMARK-REPORT.md`）

Windows 3.5.2 无任何效果验证体系（无对照、无留存、无守卫审计）——本轮建立的
A 无操作对照 / B 固定批次 / C 动态批次 / D 受控压力四类实验在 Windows 原版**无对应物**，
属 Linux 线的自主增量，不参与保真度对照。诚实结论：量级 B/C 不可区分、
C 可重复性占优（8/8 vs 5/8）、30s 保持量不超噪声底线（MAD 107 MiB）。

## 5. GUI 保真度（Agent D · `src/smart_clean_ui.zm`）

| 检查项 | 结论 | 证据 |
|---|---|---|
| 主窗口尺寸契约 337×369 | 未破坏：面板内嵌主窗，无新顶层窗口 | `scripts/ci/r7-smart-clean-xvfb.sh` 车道 PASS |
| 交互契约 102/103/104、F9/F10、clean 按钮 | 语义零改动；一键流程只接管 clean 按钮后的展示层 | `src/main.zm` 接线 diff；车道注释「no clean activation」 |
| 结果页/高级信息（Windows 无此 UI） | 新增，遵守 DLU 网格；高级信息默认折叠 | `src/smart_clean_ui.zm`（778 行）；`CI_SMART_FOLD state=folded` 开门即宣布 |

## 6. 汇总计数

| 状态 | 行数 |
|---|---|
| 已实现 | 9（§1×4、§2×2、§3×2、§5 折叠面板） |
| 部分实现 | 2（slab 口径、一键流程保守化） |
| 未实现 | 2（自动清理=有意、历史图表 GUI） |
| Linux 无等价 | 2（系统工作集、working set 清理） |
| 需要重新设计 | 1（区域勾选→冷页预算） |
