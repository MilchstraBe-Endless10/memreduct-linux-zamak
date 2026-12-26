# R10-D：自动清理规则引擎（auto_rules）设计说明

角色：实现记录 / 设计说明。对应任务 D「自动清理规则编辑器」的决策核心，
以及 R10-D 新增的「白名单 → 调度器」桥接层。

版本：分支 `feat/r10-d-auto-rules`，实现提交 `c2812d5`（规则引擎）、
`a9dc72d`（桥接层）、`f9e9ed8`（桥接测试）、`b84c233`（链接入 zam 原生源）。

---

## 1. 一段话

自动模式是**默认关闭**的。用户打开后，规则引擎只在**白名单内的机制**上
做决策（默认仅 file-first 作用域回收），并受滞回、冷却、PSI 上限与（默认
关闭的）定时间隔四重约束。引擎本身**只决策、不执行**：可执行集合是「编辑
器白名单位」与「调度器已注册可运行机制」的纯交集，全局 drop_caches 路径
在该桥接层被硬编码为不可达（映射 -1）。

## 2. 产品红线如何落地（对应 AGENTS.md §2）

| 红线 | 落地位置 |
|---|---|
| 自动模式默认关闭、不得悄悄激活 | `mr_auto_rules_default()` 置 `enabled=0`、`interval_enable=0`（native/auto_rules.c）；`struct mr_auto_rules` 字段注释标注 DEFAULT 0（hard product rule） |
| 不启用高频全局 drop_caches 定时器 | 定时路径默认关闭；全局 drop_caches 位（GLOBAL_PAGECACHE/GLOBAL_SLAB）在桥接层映射 -1，任何白名单组合都到达不了 |
| 自动模式只走已验证 file-first 路径 | 默认掩码仅 `MR_AUTO_MECH_SCOPE_FILE`（=1<<0，唯一默认位）；可执行集=白名单 ∩ 调度器已注册候选（scope file-first 为常驻候选，collaborative trim 需已验证 opt-in 端点） |
| 绝不自动 PAGEOUT | `MR_AUTO_MECH_*` 位集合中**没有 PAGEOUT 位**（auto_rules.h:44-49，注释明确 PAGEOUT deliberately absent, R9） |
| 决策无害化 | 引擎纯函数：所有输入显式传入，不读文件/时钟/环境；测试在 ASan+UBSan 下跑 |

## 3. 机制白名单（4 位）

auto_rules.h:46-49：

| 位 | 名称 | 默认掩码 | 调度器映射（auto_exec.c） |
|---|---|---|---|
| 1<<0 | MR_AUTO_MECH_SCOPE_FILE（file-first 作用域回收） | **是（唯一默认位）** | MR_SCHED_SCOPE_FILE_FIRST（=1） |
| 1<<1 | MR_AUTO_MECH_COOP_APP（协作应用 TRIM） | 否 | MR_SCHED_APP_COOP（=3），运行时门控 |
| 1<<2 | MR_AUTO_MECH_GLOBAL_PAGECACHE（全局页缓存） | 否 | **-1**（调度器无已注册候选） |
| 1<<3 | MR_AUTO_MECH_GLOBAL_SLAB（全局 slab，opt-in） | 否 | **-1**（同左） |

- `mr_auto_rules_clamp()` 对掩码做 `& KNOWN_MECH_MASK`，丢弃未知位（auto_rules.c:50）。
- 未知编辑器位在桥接层同样映射 -1，绝不落入调度器枚举下标（测试 `exec 240 -> 0`）。

## 4. 非法值策略：越界回退默认，永不拒绝

编辑器/存储值统一走 `mr_auto_rules_clamp()`（auto_rules.h:116-120，注释
明确 "Never refuses"）。越界字段落回默认值，而不是报错或拒收整个文件，
与 preferences_store 的扩展策略一致（schema 2 越界文件字段回退默认、
不使整文件失效）。

| 字段 | 合法范围 | 默认 |
|---|---|---|
| threshold_percent | 75..98 | 90 |
| hysteresis_percent | 5..20 | 10 |
| cooldown_min | 5..1440 | 30 |
| interval_min | 5..1440 | 30 |
| psi_guard_centi | 1..10000（1..100.00%） | 4000（40.00%） |
| mechanism_mask | 1..15（4 已知位） | 1（scope-file） |
| enabled / interval_enable | 0 \| 1 | 0（硬产品规则） |

`mr_auto_rules_from_values(enabled, threshold, cooldown, &rules)` 由既有
`mr_preferences_*` getter 组装：enabled 非零即开（编辑器真值语义），其余
rule-only 字段（滞回/间隔/PSI/白名单）由调用方按运行时值传入，缺省走
safe defaults。

## 5. 决策状态机

枚举 auto_rules.h:51-60；决策是纯函数，`mr_auto_rules_decide(rules, state, input, out)`
只在 TRIGGER（记 last_trigger_ms、phase=1）或恢复（phase=0）时改动状态，
其余结果不动状态。

| 值 | 状态 | 语义 |
|---|---|---|
| 0 | IDLE | 无触发；可能包含恢复 |
| 1 | TRIGGER | 本轮可跑，`out.mechanism_mask` 列提案机制 |
| 2 | WAIT_HYSTERESIS | 活跃期；等内存恢复到 threshold+hysteresis |
| 3 | WAIT_COOLDOWN | 上次触发后冷却窗内，拒绝新压力触发 |
| 4 | REFUSED_PSI | 机器 some-stall 超上限，拒绝本轮（即便有压力） |
| 5 | DISABLED | 开关关（默认） |
| 6 | NO_MECHANISM | 已启用但白名单为空 |
| 7 | WAIT_TIMER | 定时路径未到间隔 |

- **滞回**：触发后 phase=1；内存回到 threshold+hysteresis 才回 IDLE 并置
  `recovered=1`，防止在阈值附近来回抖触发（边界值 = 恰好达线即恢复）。
- **冷却**：与恢复独立 —— 恢复结束本轮后，冷却窗内的新压力触发拒绝
  （last_trigger 间隔制）。
- **PSI 守卫**：`psi_some_centi > psi_guard_centi` 即拒绝（边界值允许）；
  优先级高于冷却/阶段判断 —— 活跃期内 PSI 飙高同样拒绝，绝不让已卡顿
  的机器更糟。
- **定时路径**：仅 `interval_enable=1` 且定时触发源（`trigger_source=1`）
  且已过 `interval_min` 才 TRIGGER；默认 interval_enable=0 时即使收到
  timer tick 也保持 IDLE（测试 `test_timer_disabled_by_default_even_when_told_to_tick`）。
  活跃期（滞回中）的 timer tick 被滞回优先压住，不被定时绕过。

## 6. 桥接层：白名单 → 调度器（native/auto_exec.c，仅 68 行）

三个函数，桥接层不掺业务逻辑：

1. **`mr_auto_mech_to_sched(bit)`**：静态查表。SCOPE_FILE→1、
   COOP_APP→3；**GLOBAL_PAGECACHE/GLOBAL_SLAB 及一切未知位 → -1**。
   -1 表示调度器没有对应已注册候选 —— 全局 drop_caches 路径从未注册进
   `mr_sched_round` 的候选表，因此自动轮**在任何白名单组合下都够不到**
   它们。这就是「file-first 已验证路径」硬约束的强制执行点。
2. **`mr_auto_sched_gate_default(sched_id)`**：委托调度器真实门：
   - scope 机制（MR_SCHED_SCOPE_FILE_FIRST / MR_SCHED_SCOPE_SLAB）→
     `mr_sched_gate_scope_mechanisms()`（用户自己的 cgroups 恒开）
   - 协作（MR_SCHED_APP_COOP）→ `mr_sched_gate_app_coop()`（仅当宿主有
     已验证 opt-in 端点）
   - 全局路径/未知 id → 0（恒拒绝）
3. **`mr_auto_executable_mechanisms(rules, gate_fn)`**：纯交集。遍历 4 个
   已知编辑器位：位不在白名单→跳过；映射到调度器 id 为负→跳过；运行时
   门拒绝→跳过；否则置 `1<<sched_id`。**空结果 = 自动轮不得运行**，即使
   引擎对原始白名单报了 TRIGGER。

bridge 语义由 `tests/test_r10_auto_rules.py` 的 `AutoExecBridgeTest` 覆盖
（permissive gate 隔离桥本身的位翻译；product gate 只断言环境无关恒量：
scope 恒可跑、global/未知恒 0，协作位按宿主实时门推导，不硬编码环境）。

## 7. 测试覆盖摘要

`tests/test_r10_auto_rules.py`（578 行，ASan+UBSan C 裸机 harness）：

- `AutoRulesTest`（规则引擎，22 用例）：默认全关且仅 scope-file；
  禁用引擎永不触发/不改状态；压力触发；阈值边界 IDLE；滞回保持与恢复
 （含恰达线恢复边界）；冷却窗内拒绝、冷却后再次触发；PSI 守卫（含上界
 边界允许、活跃期内拒绝）；定时默认关、开启后触发、间隔等待、活跃期不
 被定时绕过；空白名单 NO_MECHANISM；clamp 丢弃未知位（0xff→15、0x30→0）；
 越界回退默认（enabled 越界→1 保持、thr 99→90 等）；legal 值保留；
  `from_values` 组装与 rule-only 默认；中英决策文案对 8 个决策+未知值
  非空。
- `AutoExecBridgeTest`（桥接，5 用例）：位→调度器 id 映射（含 -1 三例）；
  permissive gate 下纯交集（1→2、2→8、4/8→0、15→10、240→0、0→0）；
  product gate 恒量（scope 恒 1、global 恒 0、NONE/未知恒 0）；
  协作交集按宿主实时门推导；NULL rules→空集。
- 每轮本地回归基线（agent-4 实跑）：`zam check .` exit=0、`zam test .`
  exit=0、`zam build .` exit=0、`python3 -m unittest discover -s tests -v`
  **Ran 1167 tests · 431.7s · OK（skipped=7, expected failures=1）**，
  两条红线测试保持绿：
  `test_disabled_settings_click_does_not_change_reference_defaults`、
  `test_regions_list_scroll_is_bounded_and_keeps_all_rows_read_only`。

## 8. 存储层（preferences_store.h 8 个新键，已有实现提交 b7b9f63）

| 键 | getter/setter | 范围 | 默认 |
|---|---|---|---|
| auto_hysteresis | mr_preferences_auto_hysteresis / _set_auto_hysteresis | 5..20 点 | 10 |
| auto_interval_enable | mr_preferences_auto_interval_enable / _set_auto_interval_enable | 0\|1 | 0 |
| auto_interval_min | mr_preferences_auto_interval_min / _set_auto_interval_min | 5..1440 分钟 | 30 |
| auto_psi_guard_centi | mr_preferences_auto_psi_guard_centi / _set_auto_psi_guard_centi | 1..10000 centi | 4000 |
| auto_mechanism_mask | mr_preferences_auto_mechanism_mask / _set_auto_mechanism_mask | 1..15 | 1 |

setter 越界拒绝写（MR_PREFERENCES_INVALID_ARGUMENT，事务路径不落盘）；
文件中越界字段回退默认、不使整文件失效。既有的 F-05 三键（auto_enabled、
auto_threshold、auto_cooldown_min）继续由老 getter/setter 承载。

## 9. 留给 t6 的集成缺口（本任务**未动**，明确不越权）

> **2026-12-24 t6 收口（feat/r10-f-integration）**：第 2、3 条已完成。
> `native/auto_exec_gui.c/.h`（平面桥，唯一会面点）已入 zam.toml sources 并链接通过；
> `src/main.zm` 已 extern 5 个偏好 getter + 桥 7 函数，`auto_mode_tick` 决策/执行段
> 改走桥：压力路径（source=0）优先、timer 路径（source=1）仅在压力未到线且
> interval_enable=1 时进入；TRIGGER+非空可执行集走 `mr_sched_round`（psi_stop 取
> 用户 psi_guard），`no-mechanism` 按桥头契约回落 F-05 自我回收；PSI 读不到传 -1
> → REFUSED_PSI（fail-closed）。第 1 条（settings UI 暴露 auto_* 偏好）仍未做，
> 偏好 setter 未接线。zam check OK、zam build LINK OK、zam test 189/189。


以下在提交范围内**没有改动**，文档在此点明给集成者：

1. **settings UI 未暴露 5 个新键（+既有 3 键的规则页）**：本任务无权改
   settings_ui.zm 的规则编辑器版面（裁决未授权），UI 暴露留 t6。
2. **main.zm FFI/分发未接线**：`src/main.zm` 目前只 extern 了
   `mr_preferences_auto_enabled/threshold/cooldown_min` 及 `set_auto_enabled`
   一个 setter（:381-384，F-05 遗留），R10-D 的 5 个 getter/setter（hysteresis /
   interval_enable / interval_min / psi_guard_centi / mechanism_mask）
   **没有** extern 声明，也没有 `mr_auto_rules_*`/`mr_auto_exec_*` 的 FFI
   与 tick 分发——t6 需要：extern 新 10 个偏好函数；把 `auto_mode_tick`（
   src/auto_mode.zm）的内存副本字段扩展（main.zm :539-553 现有
   auto_enabled/auto_threshold/auto_cooldown_min 结构）到 rule-only 字段；
   引入 `mr_auto_rules` 装配 + `mr_auto_rules_decide` 决策 + `executable`
   交集；tick 里用 `mr_auto_sched_gate_default` 做生产门。
3. **决策结果消费链**：本实现只到「决策 + 可执行位集合」，真正的回收执行
   仍在 scheduler.c（保持自动化轮走已验证回收路径），t6 把 TRIGGER+exec
   位接到 `mr_sched_round`。

红线复审（agent-4 归档在提交记录）：无 PAGEOUT 位；无高频全局 drop_caches
定时器（全局路径桥接层-1）；未启用默认自动；决策文案中英双语齐备。