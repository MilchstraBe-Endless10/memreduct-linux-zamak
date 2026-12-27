# R13 冷匿名页识别（任务 C）

- 代码：`native/cold_anon.h/.c`
- 测试：`tests/test_r13_cold_anon.py`（17 tests，ASan/UBSan）
- 性质：只读证据分级器，**不是**逐页冷页 oracle；不申请特权，不读取其他进程内存，不修改任何 cgroup。

## 1. 问题与结论

**问题：是否存在可信的冷匿名页识别机制？**

**结论：在无特权的当前环境下，不存在可信到“逐页”的冷匿名页识别机制；只能做保守的 cgroup 级证据分级。**

已核对的内核接口（只读，未修改）：

| 接口 | 当前状态 | 为什么不能用 |
|---|---|---|
| DAMON admin（`/sys/kernel/mm/damon/admin/kdamonds/nr_kdamonds`） | 0600 root，不可读 | 需要 root 才能配置/读取访问模式 |
| `/sys/kernel/mm/page_idle/bitmap` | 0600 root | 需要 root；且是全局 bitmap |
| `/proc/<pid>/pagemap` | PFN 受限 | 无特权读不到 PFN/页状态 |
| `mincore` / `process_vm_readv` | 需要目标进程内存访问 | 不能对任意用户应用使用；会触碰应用内存 |
| `/proc/self/smaps_rollup` | 有 `Referenced` | 只覆盖自身、粒度粗，不能代表其他应用 |
| MGLRU | enabled `0x0007`，`min_ttl_ms=1000` | `inactive_anon` 在 MGLRU 下可能为 0（R12 anon 臂 t0 即 0），不能当作精确冷容量 |
| `/proc/sys/vm/swappiness` | 100 | 只是全局倾向，不是冷页识别 |

因此 R13 不实现“精确冷页识别”，而是实现 `native/cold_anon.c`：读取 cgroup 自己的 `memory.stat` 与 PSI 两次采样，按阈值给出 `unknown / none / weak / sufficient` 证据等级；只有 `sufficient` 才给出保守估算并允许候选。

## 2. 实现

`mr_cold_anon_read_sample(cgroup_dir, psi_path, out)` 读取：

- `memory.stat`：`anon`、`inactive_anon`、`active_anon`、`swapcached`、`workingset_refault_anon`、`workingset_activate_anon`、`workingset_restore_anon`、`pgscan`、`pgsteal`；
- PSI：`/proc/pressure/memory` 的 `some avg10`。

`mr_cold_anon_evaluate(before, after, cfg, out)` 是纯函数：

- 窗口 `< min_window_ms`（默认 1000 ms）→ `window_too_short`，返回 -1；
- 任一累计计数器回退 → `counter_reset`，返回 -1；
- 计算：`inactive_fraction_percent = inactive_anon * 100 / anon`；`refault_anon_pages_per_s`、`activate_anon_pages_per_s`、`pgsteal_pages_per_s`；
- 判定顺序：
  1. `anon <= 0` 或 `inactive_fraction < 40%` → `none` / `low_inactive`；
  2. `refault > 64 页/s` → `none` / `high_refault`；
  3. `activate > 32 页/s` → `none` / `high_activate`；
  4. PSI some avg10 > 5% → `weak` / `high_psi`；
  5. `inactive_fraction >= 60%` → `sufficient` / `sufficient`，`estimated_cold_bytes = inactive_anon * 50%`，`candidate_allowed = estimated_cold_bytes >= 16 MiB`；
  6. 否则 → `weak` / `insufficient_evidence`。
- 非 `sufficient` 时 `estimated_cold_bytes = 0`、`candidate_allowed = 0`。

默认配置（`mr_cold_anon_config_default`）：

| 参数 | 默认值 |
|---|---|
| `min_window_ms` | 1000 |
| `min_inactive_fraction_percent` | 40 |
| `sufficient_inactive_fraction_percent` | 60 |
| `max_refault_pages_per_s` | 64 |
| `max_activate_pages_per_s` | 32 |
| `max_psi_some_centi` | 500（5%） |
| `cold_fraction_percent` | 50 |
| `min_candidate_bytes` | 16 MiB |

## 3. 证据等级

| 等级 | 条件 | 输出 |
|---|---|---|
| `unknown` | 遥测缺失、窗口过短、计数器回退 | 估算 0，不允许候选 |
| `none` | `inactive_anon` 比例 < 40%，或 refault/activate 过高 | 估算 0，不允许候选 |
| `weak` | 比例 40–60%，或 PSI > 5% | 估算 0，不允许候选 |
| `sufficient` | 比例 ≥ 60%，refault ≤ 64 页/s，activate ≤ 32 页/s，PSI ≤ 5% | 估算 = `inactive_anon × 50%`；仅当 ≥ 16 MiB 才允许候选 |

## 4. 当前机器实测

只读快照（`docs/evidence/r13/swap-backend-diagnosis.json`，2026-12-27T12:59:54Z）：

- cgroup `user@<uid>.service`：`anon` 3,157,344,256 B（2.94 GiB）、`inactive_anon` 1,365,983,232 B（1.27 GiB）、`active_anon` 1,838,084,096 B（1.71 GiB）、`swapcached` 1,509,191,680 B（1.41 GiB）；
- `inactive_anon / anon` = **43.3%**（低于 60% 的 sufficient 阈值）；
- 累计计数器：`workingset_refault_anon` 18,835,924,401、`workingset_activate_anon` 4,338,962,273、`workingset_restore_anon` 4,339,787,737、`pgscan` 277,885,411,351、`pgsteal` 50,146,041,894；
- 该快照的 inactive 比例本身只到 `weak` 区间；是否 `none` 取决于窗口内 refault/activate 速率。

只读预检（`docs/evidence/r13/effect-preflight.json`，2026-12-27T13:02:50Z，200 ms 窗口）：

- `inactive_fraction_percent` = 63%（≥ 60%）；
- `refault_pages_per_s` = 1,598（> 64）→ `confidence=none`，`reason=high_refault`；
- `activate_pages_per_s` = 0；
- `estimated_cold_bytes` = 0，`candidate_allowed=false`；
- 结论：`do_not_run_anon_arm`。

R12 anon 臂 t0 的 `inactive_anon=0`（MGLRU）→ `none/low_inactive`。

**因此当前机器没有足够证据支持“可信冷匿名页池”用于自动回收；`cold_anon` 只能作为保守 gate，不能作为“可释放 N GB”的依据。**

## 5. 明确不是什么

- 不是逐页冷页 oracle；不能精确到页。
- 不是工作集裁剪（`MADV_COLD`/`MADV_PAGEOUT` 不在此模块）。
- 不是物理归还；`estimated_cold_bytes` 只是 `inactive_anon × 50%` 的保守估算。
- 不把进程空闲时间、RSS/PSS 大小、`inactive_anon` 单独一项当作“全部内存都冷”的证据。
- 不把 `workingset_*` 累计值直接当速率；必须两次采样差分。

## 6. 测试

`tests/test_r13_cold_anon.py`（17 tests，ASan/UBSan）：

- 解析 `memory.stat` + PSI；缺失文件/缺失必需键 → 失败；
- sufficient 证据：70% inactive、refault 10 页/s、activate 5 页/s、PSI 1% → `estimated_cold = inactive × 50%`、`candidate_allowed=1`；
- low inactive（30%）、MGLRU inactive=0 → `none/low_inactive`；
- high refault（100 页/s）、high activate（50 页/s）→ `none`；
- high PSI（6%）→ `weak/high_psi`；
- 中间比例（50%）→ `weak/insufficient_evidence`；
- 小候选（20 MiB anon、14 MiB inactive → 7 MiB < 16 MiB）→ `sufficient` 但 `candidate_allowed=0`；
- 窗口过短、计数器回退、无效样本 → 失败并保持 `candidate_allowed=0`；
- `mr_cold_anon_sample` 对 fake 树 1 s 采样 → sufficient；
- 真实 cgroup 只读读取 → valid=1、anon>0。

## 7. 局限与后续

- 若未来要精确到页，需要 DAMON 特权或内核提供无特权接口；本轮不申请特权、不安装组件、不修改系统配置。
- `inactive_anon` 在 MGLRU 下可能为 0 或波动；阈值是保守工程选择，不是内核保证。
- 真实用户应用上的冷页证据需要 Owner 批准的实验计划；本轮只做只读预检与确定性测试。
