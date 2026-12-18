# R8-R8 回收引擎审计 — 默认均衡清理（Agent B）

- 日期：2026-12-18
- 方法：逐项对照任务书 10 项要求与 `native/balance_*.c|h` 实际代码 +
  测试；不做无证据结论。

## 10 项要求 × 代码映射（全部 VERIFIED）

| # | 要求 | 实现 | 证据 |
|---|---|---|---|
| 1 | 文件页优先 | per-scope `memory.reclaim` 写入固定 `swappiness=0`；无任何代码路径做匿名回收 | `balance_reclaim.c:34-46`、`balance_pulse.c:265`（按实测压力选 swappiness） |
| 2 | inactive_file 可回收量估算 | `cold = scope->inactive_file`，`cold_fraction_centi` 折算请求量 | `balance_policy.c:100-105`、`balance_policy.h:134` |
| 3 | 活跃工作集保护 | `inactive < active_file/8` 的 scope 直接跳过；refault 预算按 file 比例（>10% file 回来=热） | `balance_policy.c:88-104` |
| 4 | PSI 分级守卫 | 三级：入轮基线 / 轮内峰值 / 恶化即停；整机绝对上限独立门 | `balance_policy.h:261-273`、`balance_pulse.c` |
| 5 | workingset_refault_file 反馈 | 每 scope 记录 refault_file；超预算→冷却 + `MR_POL_STOP_REFAULT` | `balance_policy.c:88-120` |
| 6 | 实际回收产出率反馈 | `yield_centi` < `min_yield_centi` → `MR_BAL_EXEC_STOP_LOW_YIELD` / NO_GAIN | `balance_exec.c:629-630,728` |
| 7 | 动态批次预算 | `ADAPT_CONTINUE/SHRINK`（批减半）+ per-round 双上限 | `balance_policy.h:261-273`、`balance_policy.c:157-159` |
| 8 | 冷却和滞回 | per-scope `cooldown_until_ms`；恢复期追踪 + `recover_ms` 一轮后静默 | `balance_policy.c:81-85`、`balance_plan.c:178,285` |
| 9 | 低收益自动停止 | `ADAPT_STOP_LOW_YIELD` | `balance_policy.h:269` |
| 10 | 压力恶化立即停止 | `ADAPT_STOP_PRESSURE` + `MR_POL_STOP_PRESSURE_WORSE` | `balance_policy.h:268`、`mr_pol_stop:3` |

## 触发/缩批/停止/拒绝条件

- **开始回收**：用户发起 → 快照 → 规划器按触发前置 + cold-score 降序选
  **一个** scope；无触发 = `MR_POL_STOP_NO_TRIGGER`。
- **缩小批次**：批间复验不理想 → `ADAPT_SHRINK`（批减半）。
- **停止**：水位达成 / 预算用尽 / refault / 压力恶化 / 低收益 / 遥测缺失
  （fail-closed）/ 用户取消。
- **拒绝清理**：活跃保护失败、冷却中、refault 超预算、受保护名单、
  匿名回收路径在代码中不存在（结构性拒绝）。

## 结论与差距

1. 引擎语义完整；**PAGEOUT 未接入**（workingset helper 为独立 opt-in 路径，
   默认 gate=0，本轮未改动）。
2. 本轮新增：整机内存构成诊断模块（Agent A），补足引擎此前只有 per-scope
   视角的缺口——整机 MemAvailable/InactFile 归因现在可复核。
3. GUI 提示语要求：「预计回收量 = inactive_file × cold_fraction」是估算，
   不是承诺（Agent D 设计约束）。
