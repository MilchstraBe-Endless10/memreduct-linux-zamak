# R13 效果实验方法整改与待批准实验计划（任务 E）

- 脚本：`scripts/r13_effect_experiment.py`（`--plan` / `--preflight` / `--dry-run` / `--analyze` / `--run --owner-approved`）
- 历史脚本：`scripts/r12_anon_experiment.py`（已加 `--owner-approved` gate，并更新 14 参数 harness 调用）
- 测试：`tests/test_r13_experiment_plan.py`（15 tests）
- 只读预检证据：`docs/evidence/r13/effect-preflight.json`
- 本轮状态：**真实匿名页换出实验 NOT RUN**（等待独立计划 + Owner 批准）；只做只读预检、dry-run 与确定性测试。

## 1. R12 实验方法的问题

1. 固定顺序 `control → file → anon`，没有随机化/平衡，时间漂移与顺序效应无法区分。
2. 没有可比性检查：机器 PSI、swap-out 速率、磁盘 swap 增长、zram 健康度变化时仍继续执行。
3. 无效样本（如 file 臂 `inactive_file=0` 跳过）只记录在 action 里，没有统一保留/标注机制。
4. 完整性重读（VERIFY）紧接在采样后，可能影响后续持续收益采样；没有把“完整性”和“持续收益”分开。
5. 只报告单臂 delta，没有 control-adjusted 收益与不确定性（CI）。
6. 单次实验容易被解读为“持续收益/性能改善”，缺少明确禁止声明。

## 2. R13 方法整改

### 2.1 随机/交织平衡顺序

`make_plan(seed, blocks, arms)`：

- 每个 block 包含 `control`、`file`、`anon` 各一次；
- block 内顺序由 `random.Random(seed)` 洗牌，seed 记录在 plan 中；
- 同一 seed 可复现；不同 seed 顺序不同；
- 默认 `blocks=3`、`seed=20261227`。

### 2.2 可比性检查

`check_comparability(before, after, cfg)` 在每次 arm 执行前检查（默认阈值）：

| 检查 | 阈值 |
|---|---|
| `mem_available_ok` | `MemAvailable ≥ 512 MiB` |
| `psi_ok` | PSI some avg10 ≤ 10% |
| `pswpout_rate_ok` | `pswpout` 速率 ≤ 2,000 页/s |
| `zram_healthy_ok` | zram `compr > 0`、压缩比 ≥ 1.20、failed_reads/writes = 0 |
| `disk_swap_rate_ok` | 磁盘 swap 增长 ≤ 8 MiB/s |

不满足时：该 arm 标记 `valid=false`，`invalid_reasons` 记录失败项，**样本保留**在结果中并进入 `invalid_samples`，不静默丢弃；不执行回收动作。

### 2.3 采样与完整性分离

- 采样点：`t0`、`immediate`、`30 s`、`60 s`、`300 s`；
- 完整性重读（fixture 重新读取匿名 buffer 与文件、SHA-256 校验、记录延迟）在**最后一个持续采样之后**执行；
- 分析输出中 `verify` 单独统计（`ok_count`、`anon_ms_mean`、`file_ms_mean`），不与持续收益混在一起。

### 2.4 Control-adjusted 收益与不确定性

`analyze(records, cfg)`：

- 每个 block 内，`file`/`anon` 的每个指标减去同 block 的 `control`；
- 指标：`scope_anon_delta`、`scope_file_delta`、`mem_available_delta`、`zram_orig_delta`、`zram_used_delta`、`zram_swap_used_delta`、`disk_swap_used_delta`、`psi_some_avg10`、`pswpout_delta`、`pswpin_delta`、`refault_anon_delta`；
- 聚合：`n`、`mean`、`median`、`stdev`、`sem`、95% CI（t 分布临界值，df 1–30）、`min`、`max`；
- 无效样本（arm 无效、control 无效、缺样本、缺 control）保留在 `invalid_samples`，不计入聚合；
- `claims` 固定为 `sustained_benefit=false`、`performance_improvement=false`，并注明“单次实验仅描述性，不宣称持续收益或性能改善”。

### 2.5 只读预检

`preflight(cfg, window_ms)` 读取真实 `/proc`、`/sys`、当前用户 cgroup 两次（默认 200 ms），输出：

- `comparability`：上述 5 项检查；
- `cold`：inactive 比例、refault/activate 速率、confidence、estimated_cold、candidate_allowed；
- `zram`：可读性、压缩比、逻辑空闲、物理已用、失败 I/O；
- `ok` 与 `recommendation`（`conditions_acceptable_for_owner_review` / `do_not_run_anon_arm`）；
- `read_only=true`，不启动 fixture、不写 cgroup。

## 3. 当前机器只读预检结果

`docs/evidence/r13/effect-preflight.json`（2026-12-27T13:02:50Z，kernel `7.2.15-1-omarchy`，200 ms 窗口）：

- `comparability.comparable = true`：MemAvailable、PSI、pswpout（0 页/s）、zram（ratio 3.4581，无失败 I/O）、disk swap（−81,564 B/s，下降）均通过；
- `cold`：inactive 比例 63%，但 `refault_pages_per_s = 1,598`（> 64）→ `confidence=none`、`reason=high_refault`、`estimated_cold_bytes=0`、`candidate_allowed=false`；
- `ok = false`，`recommendation = do_not_run_anon_arm`，`reasons = ["cold_evidence_none"]`。

结论：当前机器在只读预检下**不满足** anon 实验前置条件（冷证据不足）；即使可比性通过，也不应运行 anon 臂。R13 不运行真实实验。

## 4. 待 Owner 批准的实验计划（本轮不执行）

### 4.1 目标

在受控 fixture 上验证：per-scope anon reclaim 是否能把新匿名页送入 ZRAM（而非磁盘）、是否带来可测的 scope anon / MemAvailable 变化，以及数据完整性/重读延迟；不触碰真实用户应用。

### 4.2 设计

- 3 blocks × 3 arms（control / file / anon），seed 20261227；每 block 内随机顺序；
- fixture：384 MiB 匿名 buffer + 128 MiB 真实文件页缓存；自建 `app-r13-exp-*` user scope；
- 参数：budget 256 MiB、batch 32 MiB、swappiness 200、age 12 s、settle 300 s；
- 采样：t0 / immediate / 30 / 60 / 300 s；verify 在 300 s 采样之后；
- 分析：control-adjusted per-block delta + 95% CI；无效样本保留；不宣称持续收益/性能改善。

### 4.3 前置条件（全部满足才运行）

1. Owner 明确批准本计划，并给出 `--owner-approved`；
2. `--preflight` 返回 `ok=true`（comparability 通过 + cold `sufficient` + candidate_allowed）；
3. 当前 swap 后端不是 disk/high（`swap_backend` 诊断 risk 非 high/unknown）；
4. 仅使用自建 `app-r13-exp-*` scope；不触碰用户应用 cgroup；不修改系统 swap/ZRAM；不安装组件；无 sudo。

### 4.4 停止条件

- preflight 不满足 → 不运行 anon 臂（保留为 invalid sample）；
- 运行中 PSI 升高、disk backend、identity 变化、refault 增长、zram cost 增长、swap I/O 超限 → 执行器粘性停止；
- 任何异常 → 停止 fixture，保留原始记录。

### 4.5 运行命令（批准后）

```bash
# 只读预检
python3 scripts/r13_effect_experiment.py --preflight --window-ms 200

# dry-run（只读）
python3 scripts/r13_effect_experiment.py --dry-run --seed 20261227 --blocks 3

# 真实运行（需要 Owner 批准；本轮不执行）
python3 scripts/r13_effect_experiment.py --run --owner-approved \
  --seed 20261227 --blocks 3 --out artifacts/r13/r13-effect-experiment.json
```

`--run` 未带 `--owner-approved` 时在启动任何 fixture 前退出（exit 2）；`scripts/r12_anon_experiment.py` 同样加了该 gate。

## 5. 测试覆盖

`tests/test_r13_experiment_plan.py`（15 tests）：

- plan 确定性、每 block 为三臂排列、不同 seed 不同顺序、samples 0/30/60/300、verify 在最后采样后、单次实验不宣称持续收益/性能改善；
- comparability：good、高 PSI、高 pswpout、低 MemAvailable、zram 不健康（低压缩比/失败写）、磁盘 swap 增长；
- analyze：control-adjusted 均值/中位数/CI、无效样本保留（`psi_ok`）、缺样本、缺 control、verify 汇总、claims 为 false；
- preflight 只读（真实读取，不写）；
- CLI：`--plan`、`--dry-run`、`--analyze`、`--run` 无 `--owner-approved` 退出 2；
- `scripts/r12_anon_experiment.py` 无 `--owner-approved` 退出 2。

## 6. 本轮未做

- 未运行真实匿名页换出实验；
- 未启动任何 `app-r13-exp-*` fixture；
- 未修改真实应用 cgroup 的 `memory.high`；
- 未修改系统 swap/ZRAM 配置；
- 未安装任何组件。
