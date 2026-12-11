# Q18-A 容量账本与保守预算报告（t12）

- 交付：`native/capacity_ledger.c` + `native/capacity_ledger.h` + `tests/test_capacity_ledger.py`
- 输入数据：`docs/Q18-A-SAMPLE-20261126T2305.md`（船长代采，commit 7d52dba，只读）
- 测试结果：`python3 -m unittest discover -s tests` 中本模块 22/22 全绿（详见 §6）
- 红线遵守：本任务全程只读。代码只 open 只读文件；测试只碰 tempfile fixture；没有任何写入 /proc/sys/*、/sys 块设备、cgroup 控制文件；无 swapoff/reset/kill；无真实回收动作。

---

## 1. 双口径核查：Q17 报告的 9.3~11.6 GiB 到底是什么

三个数全部来自同一个公式家族——「极限落点 = 当前 used − 可清缓存 − zram 净赚」——差异只在代入的快照与 zram 净赚口径。它们都是**理想化收益上限**（假设候选页立刻弃置、不被重缺页吃回、PSI 不设限），不是任何一次清理能拿到的结果。

| 数 | 量 | 单位 | 推导链 | 代表什么 |
|---|---|---|---|---|
| **9.3** | 极限落点 | GiB（物理 RAM 量纲） | 任务书快照：used 12.86 − 可清缓存 2.29 − zram 净赚 1.24 = 9.33。其中 1.24 GiB 的推导未随快照给出，按可复现口径 (15.44−14.14)×(1−1/3.18) 只得 0.89 | 任务书快照时点（更早、更闲）的理想上限；其 zram 净赚一项不可复现 |
| **9.7** | 极限落点 | GiB | 同一快照，但 zram 净赚用可复现的 0.89：12.86 − 2.29 − 0.89 = 9.68 | 任务书快照的可复现版本 |
| **11.6** | 极限落点 | GiB | t5 写作时点（23:30 前的更满状态）：used 14.45 − 可清缓存 1.69 − zram 净赚 1.12 = 11.64。净赚 = (15.44−13.78)×(1−1/3.06) = 1.12 | 写作时点的理想上限；机器越忙落点越差 |

关键定性：这三个数都是**「used 仪表还能降多少」的上界**，量纲是物理 RAM 的 GiB。它们不是「能释放的内存」——t6 实验 C 完整回收的 settled 只有 +257 MiB，比理想上限低一个数量级；实验 B 证明机器 5 秒自然漂移 ±334 MiB。写进 UI 的任何数字都不许拿这三个数冒充单次收益。

### 1.1 不得计入可释放的两笔账（核心红线）

- **磁盘 swapfile 已换出 14.72 GiB**（/proc/swaps：/swap/swapfile used 15,439,384 kB）。这些页已经不在 RAM 里。把「已用」减下来然后再减它一次 = 双重计算。
- **zram 压缩数据本身 4.70 GiB**（mm_stat mem_used_total 5,044,236,288 字节）。它是 14.03 GiB 逻辑数据压进物理 RAM 后的收据——回收已发生的痕迹。`mr_cap_swapped_receipt_bytes()` 把两笔合计（≈19.4 GiB）单独暴露出来，预算查询的输出恒小于它，并有单元测试钉死（`test_swapped_receipt_excluded_from_budget`）。

## 2. 账本设计：四组被单数字混淆的量

`native/capacity_ledger.h` 顶部注释即设计文档，此处是给报告的展开：

| 混淆 | 账本如何拆开 | 证据字段 |
|---|---|---|
| 槽位记账 vs 物理占用 | /proc/swaps 是逻辑槽位（zram0 的 16,189,304 kB 槽位装着 14.03 GiB 逻辑数据）；物理占用看 mm_stat mem_used（4.70 GiB）。两者都采，分开报 | `swap[].size/used`、`zram_orig_data/compr_data/mem_used` |
| 驻留 vs 已换出 | AnonPages 6.13 GiB 只是驻留匿名；已换出部分在 `memory.swap.current` / /proc/swaps，永不进预算 | `anon_pages` vs `mr_cap_cgroup_scope_stat()` 的 swap_out 出参 |
| 计费 vs 实占 | 顶层 cgroup memory.current 合计 8.40 GiB 是进程计费；used(=total−available) 14.50 GiB 减去它得内核侧 6.11 GiB（zram 池 4.70 + slab 0.89 + 页表 0.44 + 栈 0.07 ≈ 6.105，闭合误差 ~3 MiB） | `mr_cap_kernel_gap_bytes()` |
| 冷热估计 vs 可安全回收 | Active/Inactive file、SReclaimable、Inactive anon 都只是上界；预算按保守折扣（60% / 50% / 25%）再过 PSI/槽位/floor 门 | `file_safe/slab_safe/anon_cold` 候选字段 + 门控后的 `total_safe_bytes` |

## 3. 预算/拒绝逻辑（执行器接口）

```c
int mr_cap_budget_query(const struct mr_cap_ledger *led,
                        const struct mr_cap_config *cfg,
                        struct mr_cap_budget *out);
```

三档判定 + 五个瓶颈位 + 四个拒绝原因位：

- **REFUSE**（任何一条命中）：PSI some avg10 ≥ 12%（默认拒绝档）；MemAvailable ≤ 512 MiB floor；证据缺失（meminfo/PSI 读不到——不许在看不见的地方猜）；候选全为 0。
- **THROTTLE_FILE_ONLY**：PSI 在 8%~12% 带内——只允许 file/slab 类候选，总量封顶 256 MiB。
- **ALLOW**：file/slab 候选放行；anon 候选只有 zram 槽位占用 < 99.5% 且压缩比可测时才并入。

设计上 PSI 只是五个瓶颈位之一（BN_PSI），同时报告 zram 槽位、avail floor、dirty/writeback 在途、压缩比不可测——满足「不把 PSI 单点当唯一瓶颈」。拒绝档下候选字段照常计算输出（file_cold/file_safe/slab_safe/zram_room/zram_net_gain），报告可以展示「条件更好时有什么」，但 `total_safe_bytes` 恒为 0。

zram 净赚公式的诚实性：`zram_net_gain_bytes = (disksize − mem_used) × (1 − compr/orig)`，这是「再压 N 字节 anon 进 zram 能省多少物理 RAM」的上界，被槽位门控和 anon 冷页折扣双重限制，且与 file/slab 预算完全分账——绝不与「可释放 RAM」混同。

## 4. 23:05 采样上的判定与保守预算

把 23:05 真机数据喂给账本（`SampleBudgetTest`）：

- **判定：REFUSE**。拒绝原因 = psi_above_refuse（some avg10 = 18.28 ≥ 12%）。同时置位 zram_slots 瓶颈（槽位占用 99.999% ≥ 99.5%）。
- **门控前候选（只展示，不给执行）**：
  - file 冷页估计 = Active(file)+Inactive(file)−dirty−writeback = 1,421,512 kB ≈ **1.36 GiB**（注：采样只给 Cached−Shmem 总和 1,423,900 kB，Act/Inact 拆分是重构值，测试与 fixture 均如实标注）
  - file 保守候选（×60%）≈ **0.81 GiB**
  - slab 保守候选（SReclaimable 0.24 GiB × 50%）≈ **0.12 GiB**
  - anon 冷页候选：Inactive(anon) 采样未含；zram 槽位近满，无论如何被门掉
  - zram room 10.74 GiB、净赚上界 ≈ 7.2 GiB（anon 专用，被槽位门死，不进预算）
- **此刻可安全回收预算 = 0**（拒绝档）。
- **若 PSI 回落 < 8% 的预算上界**：file 0.81 + slab 0.12 ≈ **0.93 GiB**，anon 不并入（zram 近满）。这是当前机器状态下的诚实上限，且 §1 的教训仍然适用：t6 实测单轮 settled 只有 0.25 GiB 量级。
- **无法归因余量**：used 与 cgroup 计费的 6.11 GiB 差值中，zram 池 4.70 + slab 0.89 + 页表 0.44 + 栈 0.07 = 6.105 GiB 已闭合（误差 ~3 MiB）。GPU 独立记账（GPUActive 765 MB，在 23:05 采样前 20:45 采到，t5 已记录）不在这条闭合链里，属于单独的驱动侧账目；本次采样未含 mglru（`/sys/kernel/mm/mglru` 不存在，C 线注意）。

## 5. 与 Q17 报告的一致性

本报告确认 PRODUCT-STATUS §3.3 的三个落点（9.3 / 9.7 / 11.6）及其定性正确，并补上它的未竟事项：9.3 的 zram 净赚 1.24 GiB 按可复现口径算不出（0.89），维持 t5 的诚实重算。双口径的完整推导链已在 §1 固化；后续任何 UI 文案引用「物理极限」必须同时引用「理想上限 ≠ 单次收益」。

## 6. 测试证据

```
$ python3 -m unittest tests.test_capacity_ledger -v
Ran 22 tests in 1.202s
OK
```

覆盖三组：LedgerParserTest（fixture /proc+/sys 树，7 项——meminfo kB→bytes、PSI 百分位、双 swap 设备、zram mm_stat 字节单位、顶层 cgroup、缺源报告不清零、scope 驻留/换出分离）；BudgetLogicTest（纯逻辑，14 项——含 23:05 基线 PSI 18.28 → 拒绝档、槽位门控、净赚公式、内核侧闭合、收据排除）；SampleBudgetTest（真机账本判定 + 候选值固化）。

其余既有模块测试不受影响（capacity_ledger.c 为新增独立编译单元，未改动任何现有文件）。

## 7. 已知边界

- Active/Inactive(file) 拆分是重构值（采样未含）；下次采样建议原样带上这两行。
- Inactive(anon) 未在采样中，anon 候选只能以门控状态呈现，无真实数值。
- budget_query 的 PSI 用 avg10 快照值；执行器在批次间应继续用 balance_exec 的 PSI delta 守卫（那是速率视角，两者互补而非重复）。
- 512 MiB floor、12%/8% PSI 档、99.5% 槽位门均为默认保守值，Config 结构体可被上层按授权调整——但默认值刻意落在「宁可拒绝」侧。
