# R13 分层回收规划器（任务 D）

- 代码：`native/reclaim_planner.h/.c`
- 测试：`tests/test_r13_reclaim_planner.py`（16 tests，ASan/UBSan）
- 性质：纯函数规划器；不写 cgroup、不选择真实用户应用、不接 GUI/自动规则；默认 gate 仍关闭。

## 1. 分层结构

| 层 | 机制 | 条件 | 默认 |
|---|---|---|---|
| Layer 1 | file-first（现有 `mr_sched_estimate_scope_file_first`） | scope 的 `inactive_file > 0`，且 `active_file` 守卫通过（`inactive_file >= active_file / 8`） | 保持现有默认，不变 |
| Layer 2 | anon（`memory.reclaim` + `swappiness>0`） | `anon_enabled=1` + cold evidence `sufficient` 且 `candidate_allowed` + swap risk 非 `unknown`/`high` + PSI < 1200（12%） | 默认关闭 |
| Layer 3 | stop | 无候选、证据不足、后端未知/高风险、低收益、PSI 高 | — |

选择顺序：

1. 若 file-first 预算 ≥ 16 MiB → 选 `file_first`，anon 标记 `file_first_preferred`、预算 0、`zram_only_claim=0`；
2. 否则若 anon 预算 ≥ 16 MiB → 选 `anon`；
3. 否则 `stop`，原因取 anon 的 stop（优先）或 file-first 的 stop。

## 2. 规划字段

`struct mr_plan_candidate`：

- `layer`：`file_first` / `anon`；
- `reclaimable_bytes`：file-first 为 `inactive_file`；anon 为 `min(cold.estimated_cold_bytes, mr_sched_estimate_scope_anon(scope, cfg))`；
- `confidence`：file-first 固定 `sufficient`；anon 取 cold confidence；
- `compression_cost_bytes`：仅当 swap backend 为 `zram` 或 `mixed` 且压缩比 > 0 时，`estimate * 100 / (ratio * 100)`；
- `disk_swap_risk`：取 swap assessment 的 risk；
- `reaccess_cost_ms`：`estimate * 1000 / (30 MiB/s)`（保守重读成本估算）；
- `request_budget_bytes`：`min(estimate, max_request_bytes=256 MiB)`；MEDIUM 风险再乘 `medium_risk_budget_percent=50%`；低于 `min_request_bytes=16 MiB` → `low_yield`；
- `stop`、`reason`、`zram_only_claim`。

`struct mr_plan`：`selected_layer`、`file_first`、`anon`、`stop`、`zram_only_claim`、`reason`。

`zram_only_claim` 仅在 anon 被选中、swap assessment 的 `zram_only_claim=1`、`backend_observed=zram`、`risk=low` 时为 1。

## 3. 当前机器的可低代价回收量（问题 4）

以下为 2026-12-27 约 13:05 UTC 的只读采样（不写任何 cgroup）：

### 3.1 文件页（Layer 1）

- `/proc/meminfo`：`Inactive(file)` 2,164,712 kB（**2.06 GiB**）、`Active(file)` 463,236 kB（452.4 MiB）、`Cached` 2,673,352 kB（2.55 GiB）、`SReclaimable` 533,964 kB（521.4 MiB）。
- 逐 scope 读取 `app.slice/*.scope/memory.stat`（35 个 scope）：
  - `inactive_file` 合计 **440.97 MiB**；
  - file-first 估算（应用 `active_file/8` 守卫后）合计 **440.97 MiB**；
  - 主要来源：`app-capy-522245.scope` 122.2 MiB、`app-capy-475885.scope` 101.6 MiB、`dsh-subprocess-…scope` 84.0 MiB、`app-deepseek…desktop…scope` 56.7 MiB、`app-com.google.Chrome…scope` 51.1 MiB、`app-org.deepai.code…scope` 24.8 MiB。
- 限定：这是 file-first 的**候选估算**，不是保证释放量；R8-R8 真机 3 对 A/B 显示 `MemAvailable` 无稳定净增（CI 跨零，t300 均值 −235 MiB）；实际接受量取决于内核与并发活动；产品只对已纳入/委托的 scope 操作。

### 3.2 匿名页（Layer 2）

- 35 个 scope 的 `anon` 合计 1,989.2 MiB，`inactive_anon` 合计 1,311.0 MiB；
- 但冷页证据：`docs/evidence/r13/effect-preflight.json`（200 ms 窗口）测得 inactive 比例 63%、refault 1,598 页/s（> 64）、activate 0 → `confidence=none`、`reason=high_refault`、`estimated_cold_bytes=0`、`candidate_allowed=false`；
- swap 后端：`docs/evidence/r13/swap-backend-diagnosis.json` 观测到 disk backend、`pswpout` 6,103–8,360 页/s、risk `high`；
- 因此规划器对 anon 的结论：`cold_evidence_insufficient` / `disk_swap_risk_high`，**anon 可回收量 = 0**。

### 3.3 ZRAM

- 逻辑空闲 14.45 GiB（`disksize - orig`），物理已用 299.4 MiB，压缩比 3.4581；
- 但新 swap-out 未观测到进入 zram0（zram Δ0，disk swap 增长）；`zram_only_claim=0`；
- 因此 ZRAM 的 14.45 GiB **不能**计入“可低代价回收”。

### 3.4 结论

- 当前机器可低代价回收的候选：**约 0.43 GiB 的文件页**（35 个 app.slice scope 的 inactive_file 估算上限），加上不可保证的整机 `Inactive(file)` 2.06 GiB 理论上限；
- 匿名页：**0**（冷证据不足 + 磁盘 swap 高风险）；
- ZRAM：**0**（未观测到接收新换出页）；
- 整机 `MemAvailable` 2.26 GiB；`SwapCached` 3.56 GiB（已换出页缓存，不是新可回收量）；
- **不能**从当前数据推出“16 GB → 8–9 GB”；可低代价回收量在**亚 GiB 到约 2 GiB 文件页上限**之间，且实际产品只覆盖已纳入 scope 的文件页。

## 4. 与 `memory.high` 脉冲的关系

- R13 仅核对新增价值，不修改真实应用 cgroup 的 `memory.high`，不重复低持续收益实验。
- 结论：`memory.high` 脉冲只触发内核在该 cgroup 内回收，**不选择 swap 后端**，也不提供冷页识别；在磁盘 swap 高活动、冷证据不足时，它不能解决 R13 的核心问题，反而可能增加磁盘 swap 压力。因此不纳入 R13 默认路径。

## 5. 测试覆盖

`tests/test_r13_reclaim_planner.py`（16 tests）：

- 默认值：max 256 MiB、min 16 MiB、medium 50%、PSI stop 1200、reaccess 30 MiB/s、ratio 120；
- file-first 优先（Layer 1），anon 标记 `file_first_preferred`；
- cold sufficient + swap LOW/ZRAM → 选 anon，预算 256 MiB，压缩成本 350 MiB × 100/300，重读成本 350 MiB / 30 MiB/s，`zram_only_claim=1`；
- anon 关闭 → `anon_disabled`；
- cold weak / candidate 不允许 → `cold_evidence_insufficient`；
- swap unknown/fail-closed → `swap_backend_unknown`；
- swap HIGH disk → `disk_swap_risk_high`；HIGH zram unhealthy → `zram_unhealthy`；
- MEDIUM mixed → 预算减半（128 MiB），无 `zram_only_claim`；
- MEDIUM disk → 预算减半，压缩成本 0；
- PSI ≥ 1200 → `psi_high`；
- 估算 < 16 MiB → `low_yield`；
- scheduler anon 上限（scope anon × 50%）限制估算；
- file-first 低于 16 MiB → 落到 anon；
- swap `zram_only_claim=0` 时规划器不宣称 ZRAM-only。

## 6. 边界

- 规划器不执行任何写操作；执行仍由 `anon_reclaim`/`balance_reclaim` 在显式 opt-in 下进行。
- 不接 GUI、不接自动规则；`anon_enabled` 默认 0。
- 不把 scope 局部估算当作整机净收益；不把 ZRAM 逻辑空闲当作可回收量。
