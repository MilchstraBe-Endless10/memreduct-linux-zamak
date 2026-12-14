# R7 真实效果实验与性能验证报告（Agent C · feat/r7-reclaim-benchmarks）

状态：**四类实验全部真实执行完成**（A 10 窗口 / B 8 配对轮 / C 8 配对轮 / D 3 档位 × 2 轮，全部 0 剔除）。框架：`scripts/r7_experiment.py`；fixture 单测：`tests/test_r7_experiment.py`（32 项全绿）。原始数据 `artifacts/r7-bench/{a,b,c,d}/`（按仓库惯例不入库，本报告内嵌全部关键数字，可复核）。

方法学全部复用 `scripts/d2_interleaved_experiment.py` 纯分析函数（剔除规则 R1–R5、runner 输出解析、负载工具构建，未改一行）；`/proc`、`/sys`、cgroup 文本解析全部复用 Agent A `scripts/memory_diagnostics.py` 纯解析器。cgroup 纪律照 `d2b_local_psi_smoke.py`：全部自建于 `app.slice/d7-smoke-{a,b,c,d}-<ts>/` 下，实验结束 rmdir 清空验证为 0 残留；**全程未触碰任何真实桌面应用 cgroup**。

## 1. 实验矩阵完成度

| 实验 | 设计 | 完成度 | 剔除（R1–R5） |
|---|---|---|---|
| A 无操作对照 | 同条件不回收，全时间线（MemAvailable/file/inactive_file/anon/refault/PSI/ZRAM/Swap，1s 采样）| 10 个 30s 无操作窗口（需求 ≥8 配对：得 9 组相邻窗差 ≥8 ✅）| 0 |
| B 当前生产策略 | File-first + memory.reclaim，固定 32 MiB 批次（batch_start=batch_min）+ 既有守卫（psi_stop=10%、psi_rise=3%、refault、min_yield=20%），经 `tests/d2_strategy_runner.c`（argv 契约不变）| 8 交织配对轮 ✅ | 0 |
| C 新动态策略 | 按接受率动态调整批次：首轮 8 MiB 探测 → 接受率≥80% ×2、40–80% 持平、<40% 减半（下限 1 MiB），守卫值与 B 完全相同 | 8 交织配对轮 ✅ | 0 |
| D 高压力条件 | D2B loadgen low/medium/high（nice 19 + memory.max 封顶 anon+256 MiB），control+B+C 并发臂 + 未被回收的旁观者探针 | 3 档位 × 2 轮（任务书最低要求「各 2 配对」✅，样本量如实标注为不足以做统计判定）| 0 |

实验 C 的**等价性假设（必读）**：C 是 Agent B planner 合入前的 CLI 等价物——接受率→批量的决策循环在实验编排器里逐批驱动 runner，不是 planner 本体。B 的 planner（`src/planner.zm`，另一 worktree 已在开发）合入后须由 coordinator 安排复测，本报告 C 的结论不得直接外推为 planner 的结论。

## 2. 统一口径与语义纪律

每轮每臂记录全部 11 个口径字段：`requested / accepted / target_delta / peak / settled_30s / settled_60s / refault_delta / zram_delta / swap_io / psi_delta / latency`，缺失即为 `null`（绝不冒充 0），由 `build_metrics_record()` 保证并经单测锁定。**peak 与 settled 严格分列**；`requested` 全文永不称 released；MemAvailable 瞬时增量只作为机器级协变量记录（`machine_memavailable_kib_peak`，附 `mc.SEMANTIC_WARNING`），永不称为物理净释放。settled_60s 仅在每实验末轮观测（其余轮如实为 null）。

## 3. 实验条件（诚实披露）

- 实验时段本机环境压力：PSI memory some avg10 会话均值 **2.9%**（中位 2.6%，峰值 7.8%，343 个 1s 样本）——比 D2 轮次（全部 >10% 层）安静，但仍非空闲机。
- 每臂自建 cgroup 内跑 d2_loadgen（anon 512 MiB + file 512 MiB，自持重触）+ d2_latprobe 延迟探针；回收预算 256 MiB/轮。
- A/B/C 顺序执行、B/C 轮内 control 臂先锚定、臂序轮间轮转；全部在同一台机器同一天完成，环境漂移进入协变量与配对差。

## 4. 实验 A：噪声底线（一切「改善」的判定基准）

10 个无操作窗口、9 组相邻窗差（正值 = 无人清理下 cgroup 记账自然下降）：

| 指标（MiB） | 中位 | MAD | P95 |
|---|---|---|---|
| target_delta（立即前-后差） | +0.0 | 0.0 | +0.1 |
| peak（30s 窗内瞬时降幅） | −42.1 | 73.8 | +166.9 |
| settled_30s（30s 后仍 reduced） | −11.0 | 107.1 | +424.7 |

**结论：本机上 30s 尺度的自然涨落（±100–400 MiB 级）远大于多数回收动作的账面效果保持量。**任何 30s 保持量claim若不超过该噪声带，一律判为不可归因于回收。

## 5. 实验 B：当前生产策略（固定批次 + 守卫）

8 轮 0 剔除。逐轮结果：

- **5/8 轮正常回收**：accepted 160–256 MiB，target_delta（臂−control 配对差）+164.8 / +216.0 / +238.9 / +256.6 / +257.0 MiB，全部为正；scope 内 refault 增量仅 0–16 KiB（runner 遥测 `refault_delta_runner`），即 file-first 定向回收几乎零回灌成本。
- **3/8 轮守卫正确拒绝**：写前检查命中 `global_psi_absolute`（环境 PSI 尖峰越 10% 线），requested=0、accepted=0、refault=0——**这是守卫按设计工作**，不是失败。
- 汇总：requested 中位 208.0 MiB；accepted 中位 176.0 MiB；target_delta 配对差中位 **+190.4 MiB**（MAD 66.5，95%CI [ +52.5, +225.3 ]，正态近似）。
- **判定：`not_effective`（按「可重复超噪」标准）**——因 3/8 轮被守卫拒绝使「超噪改善」的轮次占比 5/8=62.5% < 70% 重复性阈值。诚实表述：**有条件有效**——守卫放行的轮次改善大且全部为正；作为整装的策略，在非空闲机器上不能保证每次都放行。
- 保持量：settled_30s 中位 46.9 MiB，保持率（settled30/target_delta）5 个有效轮为 18%–103%（中位约 27%）；配对差中位 −21.2 MiB（CI 跨零）→ **30s 保持量不超过噪声**。

## 6. 实验 C：新动态策略（接受率自适应批次）

8 轮 0 剔除。逐轮：**8/8 轮 accepted>0**（B 为 5/8），accepted 24–248 MiB（中位 216.0），批次数自适应 9–64；7/8 轮 `budget_exhausted` 正常收尾，1 轮 `max_batches`（接受率持续走低时批次收缩到 1 MiB 下限继续探测，符合设计）。

- target_delta 配对差中位 **+233.8 MiB**（MAD 15.4，95%CI [ +149.3, +254.3 ]），8/8 轮为正。
- **判定：`effective`**——中位改善超噪声底线（A：中位 0±0.5 MiB）且 100% 轮次超噪。机制解释：小批次先探测，环境 PSI 尖峰下写请求小、更可能在守卫线以内落地，因此「被拒绝轮」消失。
- 保持量：settled_30s 中位 6.6 MiB，保持率离散（7%–132%，含负值=负载自身回灌超回收量）→ **30s 保持量同样不超过噪声**（判定 `not_effective`）。
- 成本：scope refault 0–16 KiB；ZRAM 每轮窗 delta orig −84…−100 KiB / compr −11…−86 KiB（≈0，本机 zram 本就近满，无新增压缩成本）；swap_io 窗内 pswpin 40–99 万页——**与对照臂同量级，是本机后台换页噪声，不是回收动作的代价**（B/C/control 三臂窗口值互见 D 表）。
- in-cgroup 延迟探针（B/C 同）：p50 中位 2 ms、p99 中位 4 ms，回收期间回收目标内部无可感延迟劣化。

## 7. B vs C 头对头（同会话 8 轮配对）

| 指标（配对差 B−C） | 中位 | MAD | 95%CI |
|---|---|---|---|
| target_delta | −9.5 MiB | 112.8 | [−174.3, +48.4] |
| accepted | −8.0 MiB | 112.0 | [−162.0, +50.0] |
| settled_30s | +99.9 MiB | 316.7 | [−165.0, +302.4] |

**「新动态策略 vs 当前策略是否真改善」的诚实结论：**

1. **量级上无法区分**：B/C 的 target_delta、accepted 配对差 95%CI 全部跨零——不能声称 C 回收得更多。
2. **可重复性上 C 有真实优势**：C 在 8/8 轮实现非零接受（B 为 5/8，其余被 global_psi_absolute 拒绝），效果判定从 B 的 `not_effective` 变为 C 的 `effective`。优势来源是探测式小批次让写请求避开守卫线，而非回收能力更强。
3. **保持量上两者都不达标**：30s 保持量在 ±100–400 MiB 的自然涨落中不可归因（实验 A 底线），任何「清一次管半小时」的说法在本机无证据。
4. 以上均基于 CLI 等价物 + **等价性假设**，planner 合入后须复测。

## 8. 实验 D：受控压力档位（low=1024 / medium=2560 / high=3072 MiB anon，nice 19 + memory.max 封顶）

| 档位 | control | B (accepted / settled30 中位) | C (accepted / settled30 中位) | 停止正确性 |
|---|---|---|---|---|
| low | — | 64.0±32.0 MiB / 42.9±16.3 MiB | 74.0±18.0 MiB / 38.4±2.0 MiB | `no_cold_pages` 正常收尾（内核冷页耗尽即停）✅ |
| medium | — | 0 MiB（round0 `no_cold_pages` 拒写，round1 `global_psi_absolute` 拒写）| 0 MiB（同左）| 守卫 fail-closed，requested=0，未强写 ✅ |
| high | — | 0 MiB（两轮均 `global_psi_absolute` 拒写）| 0 MiB（同左）| 同上 ✅ |

- **停止正确性**：全程 0 次 OOM kill、0 次 machinery error；低档 `no_cold_pages`、中高档 `global_psi_absolute`，全部为合法守卫名，无一处越线强写。
- **对其他进程影响**：未被回收的旁观者探针 + 全局 PSI 时间线全程记录（timeline-*.csv）；高档位下两个策略臂都正确拒绝动作，旁观者无回收诱导的额外压力。中高档的对照臂自然涨落（peak 88–155 MiB）与策略臂同量级——**高压力下策略「不动作」本身就是对其他进程的最大保护，且两个策略都做到了**。
- 每档仅 2 轮，按任务书完成最低要求；**明确标注：样本量不足以做任何统计判定，D 的数字只描述停止行为，不声称策略有效性排序**。

## 9. 诚实局限

1. 单机、单时段：环境 PSI 均值 2.9%（安静时段）；D2 轮次的 >10% 层结论（低档不可交付等）未被本轮推翻也未被重复——本轮没有 >10% 环境层的数据。
2. 实验工作负载是自建 loadgen（anon+file 自持），不是真实桌面应用组合；target_delta/accepted 的量级不可直接外推到真实 scope。
3. 正态近似 95%CI 在 n=8 下是粗略指引非推断（每处已注明）；判定阈值（超噪=中位 > 噪声中位+2×MAD，重复性≥70%）是本轮预注册的运行性定义，非普适统计定理。
4. C 是 planner 的 CLI 等价物（等价性假设未消解）；B 侧 planner/zram_cost/swap_io 新守卫（Agent B 开发中）合入后全部结论须复测。
5. refault 的 scope 级数字来自 runner 遥测（`refault_delta_runner`）；实验 A 对照臂无 runner，机器级 refault（每轮窗 100–280 万页）由 vmstat 时间线提供，两者口径不同、不可相减。
6. settled_60s 仅末轮观测（各 1 个样本），不进入任何统计结论。

## 10. 复现

```
python3 scripts/r7_experiment.py --exp a --pairs 10 --out artifacts/r7-bench/a
python3 scripts/r7_experiment.py --exp b --pairs 8  --out artifacts/r7-bench/b
python3 scripts/r7_experiment.py --exp c --pairs 8  --out artifacts/r7-bench/c
python3 scripts/r7_experiment.py --exp d --pairs 2  --out artifacts/r7-bench/d --levels low,medium,high
python3 -m unittest tests.test_r7_experiment -v   # 32 项，全绿，不触系统
```

无 root、无 sudo、无 drop_caches、无 swapoff、无全局状态改动；全部 cgroup 为 `d7-smoke-*` 自建并已清空验证。
