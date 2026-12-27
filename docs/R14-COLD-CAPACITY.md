# R14 冷匿名页容量评估（B 线；R15 修正版）

日期：2026-12-27（UTC）
范围：只读 cgroup/PSI/进程统计采样与容量模型；不写 cgroup、不触发 PAGEOUT、不修改 Swap/ZRAM、不启动 fixture。

> R15 修正说明：本文件保留 R14 只读证据，但修正了以下结论口径：
> 1. **安全策略允许的候选为 0，不等于实际冷页容量为 0**；实际冷页容量未测量（NOT MEASURED）。
> 2. `active_anon`/`inactive_anon` 是 LRU 统计，**不是严格的工作集边界**。
> 3. ZRAM 物理成本优先使用 `orig_data_size / mem_used_total`（`orig/used`），不是 `orig/compr`；新增页面的边际压缩率按 `Δorig/Δused`（以及 `Δorig/Δcompr`）记录。
> 4. 未运行真实实验，不得写成“实测收益为 0”；应标记 NOT RUN / BLOCKED。
> 5. 当前无特权路线不可行，不等于所有 Linux 技术路线均不可行。

## 1. 结论摘要

1. **安全策略允许的冷匿名页候选：0；实际冷页容量：NOT MEASURED（未知）**。R14 对 `app.slice` 做 3×1 s 只读采样：`inactive_anon` 占 `anon` 的 37%–67%，但 `workingset_refault_anon` 最高 7,552 页/s、`workingset_activate_anon` 最高 5,677 页/s、PSI some avg10 最高 8.31%，证据判定为 `none / high_refault`，`cold_candidate=0`、`candidate_allowed=0`。这是安全策略 fail-closed 的结果，不能推断实际冷页容量为 0；也不能把 `inactive_anon` 直接当作冷页容量。
2. **当前驻留匿名页容量**：`app.slice` `anon=3.040 GB`（2.832 GiB）；全局 `AnonPages=5.604 GiB`（`/proc/meminfo`，采样时）。`app.slice` 的 LRU `active_anon` 窗口最大值 2.172 GB（2.023 GiB，**不是严格工作集边界**）；`inactive_anon` 最新 1.210 GB（1.127 GiB），窗口范围 1.152–2.092 GB；`swapcached=1.674 GB`（1.559 GiB）单独报告，**不加入** `anon`。
3. **无法分类的匿名页容量**：`unclassified_anon = resident_anon - active_anon_max - cold_candidate = 868 MB`（0.809 GiB）；这部分是“未被证明为冷候选”的匿名页，不能当作可回收容量。由于 `active_anon` 不是严格工作集边界，该 residual 也不是严格分类。
4. **理论回收上限（不是实测）**：若把最新 `inactive_anon` 全部视为冷页（这是上界，不是主张），`app.slice` 理论毛上限 1.210 GB（1.127 GiB）；按 zram 物理成本比 `orig/used=3.3839` 计算，理论净物理上限约 852 MB（0.794 GiB），压缩成本约 358 MB（0.333 GiB）。但当前证据为 `none/high_refault`，**安全策略允许候选为 0**；该理论上限不能用于宣称收益，实际冷页容量未测量。
5. **预计有效压缩成本**：当前 `cold_candidate=0`，压缩成本 0；若仅作敏感性计算，假设 `inactive_anon` 的 50% 为冷候选（605 MB），压缩成本约 179 MB（0.167 GiB），理论净物理释放约 426 MB（0.397 GiB）——这是条件估算，不是实测，也不是当前证据允许的候选。
6. **不能精确识别冷页**：MGLRU 只暴露 `enabled`/`min_ttl_ms`（本机 `enabled=0x0007`、`min_ttl_ms=1000`），没有 `CONFIG_LRU_GEN_STATS`；DAMON admin 与 `page_idle/bitmap` 为 root-only；`pagemap` PFN 受限；`mincore`/`process_vm_readv` 只对可访问内存有效。没有逐页冷度 oracle；`inactive_anon`、refault、activate 只能作为粗粒度证据。

## 2. R13 阈值复核

R13 `cold_anon` 默认阈值：

| 参数 | 默认 | R14/R15 复核 |
|---|---:|---|
| `min_window_ms` | 1000 | 保留；多窗口采样每窗口 ≥1 s |
| `min_inactive_fraction_percent` | 40% | 保留为粗粒度下限；低于 40% 直接 `none/low_inactive` |
| `sufficient_inactive_fraction_percent` | 60% | 保留；但单独达到 60% 不足以证明冷，仍需 refault/activate/PSI 通过 |
| `max_refault_pages_per_s` | 64 | 保留；本机 7,552 页/s 远超阈值，判定 `none/high_refault` |
| `max_activate_pages_per_s` | 32 | 保留；本机 5,677 页/s 远超阈值 |
| `max_psi_some_centi` | 500（5%） | 保留；本机 831（8.31%）超阈值，至少 `weak/high_psi` |
| `cold_fraction_percent` | 50% | 保留为保守候选比例；不是精确冷页比例 |
| `min_candidate_bytes` | 16 MiB | 保留；候选低于 16 MiB 不允许 |

复核结论：

- `inactive_anon` 比例、refault、activate 速率只能作为**粗粒度证据**；它们不能证明某个具体页面是冷的，也不能证明换出后不会立即 refault。
- R13 的“只有 SUFFICIENT 才给 estimated = inactive_anon × 50%”是保守的；R14 进一步要求**所有窗口都 SUFFICIENT** 才给非零候选，并取各窗口估计的**最小值**作为保守候选。
- 当前 `app.slice` 的 `inactive_anon` 比例在 37%–67% 之间波动，且 refault/activate 很高；这正说明单窗口阈值容易受瞬时波动影响，多窗口聚合是必要的。
- R15 只读复核（`docs/evidence/r15/cold-capacity-recheck.json`，3×1 s）显示 `inactive_anon` 比例 28%–29%、`low_inactive`、`cold_candidate=0`；实际冷页容量仍未测量。两次采样都说明不能把 `inactive_anon` 当作实际冷页容量。

## 3. 多窗口容量模型

实现：`native/cold_anon.h/.c` 的 `mr_cold_anon_capacity_evaluate()`；脚本 `scripts/r14_cold_capacity.py` 复用生产 `cold_anon.c` 采样并输出证据。模型字段与口径：

| 字段 | 定义 | 口径/限制 |
|---|---|---|
| `resident_anon_bytes` | 最新窗口的 cgroup `anon` | 驻留匿名页；不含 `swapcached` |
| `active_anon_max_bytes` | 各窗口 `active_anon` 的最大值 | LRU 统计，**不是严格工作集边界**；保守取最大 |
| `inactive_anon_latest_bytes` | 最新窗口 `inactive_anon` | 仅 LRU 非活跃匿名页，不等于冷页 |
| `inactive_anon_min/max_bytes` | 各窗口 `inactive_anon` 范围 | 反映波动/不确定性 |
| `swapcached_bytes` | 最新窗口 `swapcached` | 单独报告；**不加入** `anon`，避免重复计算 |
| `cold_candidate_bytes` | 所有窗口均 SUFFICIENT 时，各窗口 `estimated_cold` 的最小值；否则 0 | 安全策略允许的保守候选；不是实际冷页容量 |
| `cold_candidate_low/high_bytes` | 各窗口 `estimated_cold` 的最小/最大值 | 仅在所有窗口 SUFFICIENT 时非零 |
| `unclassified_anon_bytes` | `max(0, resident_anon - active_anon_max - cold_candidate)` | 未被证明为冷候选的匿名页；不当作可回收 |
| `accounting_residual_bytes` | `resident_anon - active_anon_max - cold_candidate`（可为负） | 负值表示窗口漂移/统计差异；不隐藏 |
| `compression_cost_bytes` | `cold_candidate / zram_ratio_orig_to_used` | 预计压缩后物理占用；ratio 为 `orig_data_size/mem_used_total` |
| `cold_candidate_net_bytes` | `cold_candidate × (1 - 1/ratio)`（ratio>1 时；否则 0） | 理论净物理释放；不是压缩前数据量 |
| `theoretical_gross_ceiling_bytes` | 最新 `inactive_anon` | 若所有 inactive 都是冷页的毛上限；不是主张 |
| `theoretical_net_ceiling_bytes` | `theoretical_gross_ceiling × (1 - 1/ratio)` | 理论净上限；不是实测 |
| `confidence` / `reason` | 所有窗口 SUFFICIENT 才 SUFFICIENT；否则按 NONE/WEAK 聚合 | 任一窗口无效则 fail-closed 为 UNKNOWN |

公式说明：

- 压缩前候选 `C` 不是物理节省；zram 物理占用约 `C / r`，净物理释放约 `C × (1 - 1/r)`，其中 `r = orig_data_size / mem_used_total`（本机 3.3839，`1 - 1/r = 0.7045`）。`orig/compr=3.4581` 只作为压缩比参考，不用于物理成本。
- 新增页面的边际压缩率记录为 `Δorig/Δused`（物理成本口径）和 `Δorig/Δcompr`（压缩口径）；没有正增量时为 0/不可用，不能用历史平均 ratio 代替边际 ratio。
- 若 `r ≤ 1`（不可压缩），净释放为 0，压缩成本至少等于候选；不能把“写入 zram 的逻辑量”当作节省。
- `swapcached` 是 swap cache 占用，和 `anon` 可能重叠；本模型只报告，不求和。全局 `AnonPages` 与 cgroup `anon` 也不求和；`Cached`/`Shmem` 不加入匿名容量；`proc RssAnon` 只作交叉检查，不加入 cgroup `anon`。

## 4. 可观测接口与权限

| 来源 | 本机可读性 | 能提供什么 | 不能提供什么 |
|---|---|---|---|
| cgroup `memory.stat`（`anon`、`inactive_anon`、`active_anon`、`swapcached`、`workingset_refault_anon`、`workingset_activate_anon`、`workingset_restore_anon`、`pgscan`、`pgsteal`、`pgmajfault`、`anon_thp`、`zswap`、`zswapped`） | 可读（自有 cgroup） | 粗粒度 LRU/refault/activate/扫描统计 | 逐页访问时间、逐页冷度、严格工作集边界 |
| cgroup `memory.swap.current` | 可读 | scope 自身 swap 占用；用于区分 scope 变化与全局磁盘 swap | 后端选择（zram/disk） |
| `/proc/meminfo` | 可读 | 全局 `AnonPages`、`Active/Inactive(anon)`、`Cached`、`SwapCached` 等 | 逐 cgroup/逐页归属；不能与 cgroup 统计相加 |
| `/proc/vmstat` | 可读 | `pswpin/pswpout`、`workingset_refault_anon`、`pgsteal_anon` 等全局计数 | 逐 cgroup 归属 |
| `/proc/pressure/memory` | 可读 | 全局 PSI some/full avg10/60/300 | 逐 cgroup PSI（cgroup `memory.pressure` 可读自有 scope） |
| `/proc/<pid>/status` `RssAnon` | 同 uid 可读 | 合法进程驻留匿名页求和（交叉检查） | 共享匿名页会重复计数；不是精确 PSS；不能替代 cgroup `anon` |
| `/proc/<pid>/smaps_rollup` | 自有/可访问进程可读 | PSS/Referenced 等 | 其他用户进程可能不可读；仍非逐页冷度 |
| `/sys/kernel/mm/lru_gen/enabled`、`min_ttl_ms` | 可读 | MGLRU 开关与最小 TTL | 无 `CONFIG_LRU_GEN_STATS`，无逐代统计/逐页冷度 |
| `/sys/kernel/mm/damon/admin/kdamonds` | root-only | DAMON 监测/回收配置 | 普通应用不可读/不可写；不能作为无特权冷页 oracle |
| `/sys/kernel/mm/page_idle/bitmap` | root-only | page idle 跟踪 | 普通应用不可用 |
| `/proc/self/pagemap` | 可读但 PFN 受限 | 自有页表信息 | 无 CAP_SYS_ADMIN 时 PFN 受限；不能读其他进程 |
| `mincore` / `process_vm_readv` | 仅自有/可访问内存 | 自有内存驻留/访问 | 不能扫描其他应用；不是全局冷页 oracle |

**结论**：当前没有合法、无特权的逐页冷度接口；容量评估只能给出带不确定性的粗粒度候选，必须 fail-closed。

## 5. 当前只读证据

证据文件：`docs/evidence/r14/cold-capacity.json`（`scripts/r14_cold_capacity.py --windows 3 --window-ms 1000`，目标 `app.slice`，只读；R14 采样快照）。

> 字段说明：R14 历史证据 JSON 生成时使用旧字段名 `active_lower_bound` 与 `zram_ratio`（`orig/compr=3.4581`）；R15 修正为 `active_anon_max` 与 `zram_ratio_orig_to_used`（`orig/used=3.3839`）。本文件按修正口径计算理论净上限（852,577,507 B / 0.794 GiB），历史 JSON 保留原快照不重写；R15 只读复核见 `docs/evidence/r15/cold-capacity-recheck.json`。

### 5.1 目标 `app.slice`

| 指标 | 值 |
|---|---:|
| 窗口数 / 窗口长度 | 3 / 1000 ms |
| `resident_anon` | 3,040,337,920 B（2.832 GiB） |
| `active_anon_max`（窗口最大；非严格工作集边界） | 2,172,301,312 B（2.023 GiB） |
| `inactive_anon_latest` | 1,210,212,352 B（1.127 GiB） |
| `inactive_anon_min/max` | 1,152,245,760 / 2,092,384,256 B（1.073 / 1.949 GiB） |
| `inactive_fraction` 范围 | 37%–67% |
| `swapcached`（单独报告） | 1,673,940,992 B（1.559 GiB） |
| `inactive_file` | 1,205,280,768 B（1.123 GiB） |
| `memory.swap.current` | 15,879,348,224 B（14.79 GiB） |
| `refault_anon` 最大速率 | 7,552 页/s |
| `activate_anon` 最大速率 | 5,677 页/s |
| PSI some avg10 最大 | 8.31% |
| 证据判定 | `none / high_refault` |
| 安全策略允许候选 `cold_candidate` | 0 |
| `candidate_allowed` | 0 |
| 实际冷页容量 | **NOT MEASURED（未知）** |
| `unclassified_anon` | 868,036,608 B（0.809 GiB） |
| `theoretical_gross_ceiling` | 1,210,212,352 B（1.127 GiB） |
| `theoretical_net_ceiling`（`orig/used=3.3839`） | 852,577,507 B（0.794 GiB） |
| `compression_cost`（当前候选 0） | 0 |
| 进程 `RssAnon` 求和（交叉检查） | 3,047,546,880 B，279 个进程；与 cgroup `anon` 比值约 1.002 |

> `RssAnon` 求和是合法进程驻留统计的交叉检查；共享匿名页可能被多个进程重复计数，因此不加入 cgroup `anon`。本次比值接近 1，说明 cgroup `anon` 与进程统计量级一致，但仍不能当作精确冷页容量。

### 5.2 全局 `/proc/meminfo`（采样时）

| 指标 | 值 |
|---|---:|
| `MemTotal` | 15.44 GiB |
| `MemAvailable` | 3.20 GiB |
| `AnonPages` | 5.604 GiB |
| `Active(anon)` | 3.57 GiB |
| `Inactive(anon)` | 2.31 GiB |
| `Cached` | 2.11 GiB |
| `Inactive(file)` | 1.52 GiB |
| `SwapCached` | 3.63 GiB |
| `SwapTotal` / `SwapFree` | 62.88 / 34.29 GiB |
| zram `orig` / `compr` / `used` | 0.989 / 0.286 / 0.292 GiB |
| zram `orig/used`（物理成本比） | 3.3839 |
| zram `orig/compr`（压缩比参考） | 3.4581 |

> 全局 `AnonPages` 与 `app.slice` `anon` 不是同一层级，不能相加；`SwapCached` 与 `Cached` 也不加入匿名容量。全局 `Inactive(anon)` 2.31 GiB 只是全局 LRU 统计，不是可回收冷页。

## 6. 容量与不确定性

### 6.1 当前可低代价回收的匿名容量

- **安全策略允许的冷候选：0**。当前 `app.slice` 证据为 `none/high_refault`；不能把 `inactive_anon` 1.127 GiB 或全局 `Inactive(anon)` 2.31 GiB 当作冷页。
- **实际冷页容量：NOT MEASURED（未知）**。安全策略 fail-closed 不等于实际冷页容量为 0；需要独立实验环境中的受控测量才能估计。
- **理论毛上限**：`app.slice` 最新 `inactive_anon` 1.127 GiB；全局 `Inactive(anon)` 2.31 GiB。若所有 inactive 都是冷页（不成立/未证明），才可谈这个上限。
- **理论净上限**：按 `orig/used=3.3839`，`app.slice` 0.794 GiB；全局 1.629 GiB。这是“所有 inactive 都是冷页且 ZRAM 接收”的条件上限，不是实测。
- **无法分类**：`app.slice` 0.809 GiB（`unclassified_anon`）；全局还有大量 `Active(anon)` 3.57 GiB 和 `SwapCached` 3.63 GiB，不能算作可回收冷页。

### 6.2 条件敏感性（仅用于说明，不是候选）

若假设 `inactive_anon` 的 50% 是冷候选（R13 的 `cold_fraction_percent=50`）：

| 范围 | 候选 C | 压缩成本 C/r | 理论净释放 C×(1−1/r) |
|---|---:|---:|---:|
| `app.slice` 最新 inactive 1.127 GiB | 0.564 GiB | 0.167 GiB | 0.397 GiB |
| 全局 Inactive(anon) 2.313 GiB | 1.156 GiB | 0.342 GiB | 0.814 GiB |

但当前证据不满足 SUFFICIENT（`high_refault`），所以这些数字**不能作为当前可回收容量**；只能用于说明“即使假设 50% 冷，当前规模也远小于 4.42–5.42 GiB 净收益目标”。

### 6.3 达到 1/2/4/6 GiB 净收益所需的冷候选

按 `r=3.3839`、`net = C × 0.7045`：

| 目标净释放 | 所需候选 C | 若冷比例 50%，所需 `inactive_anon` | 当前全局 `Inactive(anon)` 2.31 GiB 是否足够 |
|---:|---:|---:|---|
| 1 GiB | 1.419 GiB | 2.839 GiB | 不足（2.31 < 2.839） |
| 2 GiB | 2.839 GiB | 5.678 GiB | 不足；且接近全局总 `AnonPages` 5.60 GiB |
| 4 GiB | 5.678 GiB | 11.356 GiB | 不可能（超过总 anon） |
| 6 GiB | 8.517 GiB | 17.034 GiB | 不可能（超过总 anon） |

即使把冷比例放宽到 100%（所有 inactive 都是冷页），1 GiB 净需要 1.419 GiB inactive（当前全局 2.31 GiB 理论上够），2 GiB 净需要 2.839 GiB（当前 2.31 GiB 不够），4/6 GiB 仍超过总 anon。**当前证据下，1 GiB 净收益也不成立；2/4/6 GiB 更不可能。**

### 6.4 与原始目标的关系（R15 修正）

- 当前占用口径：`MemTotal 15.44 GiB - MemAvailable 2.02 GiB = 13.42 GiB`。
- 若目标为 **8–9 GiB**：需要净收益 **4.42–5.42 GiB**。
- 若原始目标为 **8–9 GB（十进制）**：8 GB = 7.45 GiB、9 GB = 8.38 GiB；从 13.42 GiB 需要净收益 **5.04–5.97 GiB**。
- 即使全部 `AnonPages` 5.60 GiB 都冷且进入 zram，理论净释放约 **3.948 GiB**，低于 4.42 GiB；因此 **ZRAM-only 匿名页路线在当前工作负载下即使采用“全部匿名页都冷”的极端假设也达不到 8–9 GiB 目标**。这不等于所有 Linux 技术路线均不可行；其他路线（不同 Swap 配置、内核补丁、不同工作负载、文件缓存/产品范围调整）尚未验证。

## 7. 结论与限制

- 安全策略允许的冷匿名页候选：**0**；实际冷页容量：**NOT MEASURED（未知）**；理论毛/净上限分别为 `app.slice` 1.127/0.794 GiB、全局 2.31/1.629 GiB，但均未证明、不可当作实测。
- 不能把所有匿名页视为冷页；不能把 `inactive_anon`、`SwapCached`、`Cached`、`AnonPages`、ZRAM 和 cgroup 层级统计重复相加；不能把压缩前数据量当作物理节省；不能把 `active_anon`/`inactive_anon` 当作严格工作集边界。
- 多窗口模型已实现并测试；当前证据为 `none/high_refault`，执行器应继续 fail-closed，默认关闭匿名页机制。
- 若要在受控环境验证不同冷匿名页容量/压缩率，需要独立 VM（见 `docs/R14-ISOLATED-EXPERIMENT.md` 与 `docs/R15-EXPERIMENT-ENVIRONMENT.md`）；当前宿主环境 BLOCKED，不能强行制造内存压力或修改宿主配置。
