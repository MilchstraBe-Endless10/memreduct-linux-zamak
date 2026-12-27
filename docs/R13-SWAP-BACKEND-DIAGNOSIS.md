# R13 Swap 后端只读诊断（任务 A）

- 分支：`feat/r13-cold-anon`（基于 R12 `e553ce4`）
- 代码：`native/swap_backend.h/.c`、`scripts/r13_swap_diagnosis.py`
- 原始只读数据：`docs/evidence/r13/swap-backend-diagnosis.json`
- 测试：`tests/test_r13_swap_backend.py`（20 tests，ASan/UBSan + 真实只读快照）
- 性质：**只读**。不写 swap/ZRAM 参数，不调用 `swapon`/`swapoff`，不改优先级/容量，不写任何 cgroup 文件。

## 1. 结论摘要

1. **R12 的匿名页回收实际走了磁盘 Swap，不是 ZRAM。**
   - R12 三臂原始数据（`docs/evidence/r12/r12-anon-experiment.json`）：anon 臂 `zram` 的 `orig/compr/used` 在所有采样点均为 0 增长，`/swap/swapfile2` immediate +181.30 MiB、t300 +1,115.36 MiB（约 **1.09 GiB**），`swap_out` 46,218 页，6/6 批 192 MiB requested/accepted；file 臂 t300 `swapfile2` +1,575.36 MiB（约 1.54 GiB）、zram orig −405,504 B（约 0.39 MiB 下降）；control 臂 t300 `swapfile2` +116.32 MiB、zram Δ0。
   - R13 只读诊断（2026-12-27T12:59:54Z，kernel `7.2.15-1-omarchy`，3 个连续 2 s 窗口）：
     - 窗口 1：`pswpout` 7,294 页/s，`zram` Δ0，disk swap **+131,760,128 B** → backend `disk`，risk `high`，reason `disk_swap_active`；
     - 窗口 2：`pswpout` 8,360 页/s，`zram` Δ0，disk swap **+136,839,168 B** → `disk`/`high`；
     - 窗口 3（主快照）：`pswpout` 6,103 页/s，`zram` Δ0，disk swap **+71,888,896 B**，`MemAvailable` +36,737,024 B，PSI some avg10 1.15% → `disk`/`high`。
   - 结论：**新换出的匿名页没有进入 zram0；观测到的后端是磁盘，且磁盘 swap 活动速率超过 2,000 页/s 的高风险阈值。**

2. **为什么 `swappiness=200` 没有把匿名页送进 ZRAM。**
   - `memory.reclaim` 的 `swappiness` 只平衡匿名页与文件页的回收比例，**不选择 swap 后端**；后端由内核 swap 分配器决定。
   - 内核源码 `mm/swapfile.c`（master）：
     - `swap_alloc_fast` 使用 per-CPU `percpu_swap_cluster.si[order]` 缓存设备；
     - `swap_alloc_slow` 才按 `swap_avail_head` 的优先级轮转；
     - `cluster_alloc_swap_entry` 对 `SWP_SOLIDSTATE` 设备写 per-CPU 缓存；
     - `swapfile2` 位于 NVMe btrfs（rotational 0），也是 `SWP_SOLIDSTATE`；zram0 同样是 `SWP_SOLIDSTATE`。
   - 因此，即使 zram0 的优先级是 100、swapfile2 是 0，只要 per-CPU 缓存固定在 swapfile2，新分配仍会持续落到 swapfile2。`SwapCached` 约 3.66 GiB 说明部分换出页同时驻留内存；这可能进一步减少新分配需求（推断，未直接测量）。
   - **证据等级**：这是“有证据支持的最可能原因”。本轮**没有直接读取内核 per-CPU swap cluster 缓存**（无特权接口），结论来自观测到的 zram/disk 增量、`/proc/swaps` 设备优先级与内核源码路径。

3. **当前 ZRAM 的真实可用容量。**
   - `disksize` = 16,577,986,560 B（**15.44 GiB**）；
   - `orig` = 1,062,498,304 B（0.99 GiB），`compr` = 307,247,598 B，`used` = 313,974,784 B（**299.4 MiB**）；
   - **逻辑空闲** = `disksize - orig` = 15,515,488,256 B（**14.45 GiB**）；
   - 压缩比：`orig/compr` = **3.4581**，`orig/used` = **3.3840**；
   - `limit` = 0（unlimited）；`mem_limit` 文件为 root-only，本进程不可读（`mem_limit_readable=0`）；
   - `backing_dev` = `none`，`compressed_writeback` = 0，`initstate` = 1，`failed_reads` = 0，`failed_writes` = 0，`invalid_io` = 0；
   - `max_used` = 6,698,958,848 B（6.24 GiB），`same_pages` = 606，`pages_compacted` = 622,839,064，`huge_pages` = 26,963；
   - **重要限定**：14.45 GiB 是 zram0 的**逻辑容量上限**，不是“新匿名页一定会进入 zram0”的可用量。当前观测到新 swap-out 没有进入 zram0；`mem_limit` 不可读且为 unlimited，`zram_physical_headroom_bytes` 在模块中按 0 记录并带 `zram_limit_unlimited=1`。因此“真实可用容量”应表述为：**设备健康、逻辑空闲 14.45 GiB、物理已用 299.4 MiB、无写回/无失败 I/O；但在当前观测窗口内未观测到新匿名页进入 zram0，因此不能把 14.45 GiB 计为可用的新匿名页容量。**

4. **当前 swap 设备与整机状态（主快照）。**

| 设备 | 类型 | 容量 | 已用 | 优先级 |
|---|---|---|---|---|
| `/swap/swapfile` | file | 15.44 GiB | 0.98 GiB | 0 |
| `/dev/zram0` | partition | 15.44 GiB | 1.02 GiB | 100 |
| `/swap/swapfile2` | file | 32.00 GiB | 25.18 GiB | 0 |

   - `/proc/meminfo`：MemTotal 15.44 GiB、MemAvailable 2.48 GiB、SwapTotal 62.88 GiB、SwapFree 35.70 GiB、SwapCached 3.66 GiB、AnonPages 6.60 GiB、Cached 2.66 GiB、Shmem 44.1 MiB、SReclaimable 485.1 MiB、SUnreclaim 1.09 GiB、PageTables 343.2 MiB。
   - `/proc/vmstat`：`pswpin` 20,656,709,623、`pswpout` 20,859,173,869、`pgmajfault` 21,325,083,401、`workingset_refault_anon` 21,276,020,946、`workingset_activate_anon` 4,741,838,123、`workingset_restore_anon` 4,742,820,199、`pgsteal_anon` 23,327,157,285、`pgscan_anon` 45,000,760,935。
   - PSI：some avg10 1.15%、avg60 1.09%、avg300 4.74%；full avg10 1.08%。
   - cgroup `user@<uid>.service`：`memory.swap.current` 17,514,254,336 B（16.31 GiB）、`memory.swap.max` = max（unlimited）、`memory.swap.events` high 0 / max 76,378,450 / fail 257,085,118；`memory.stat` anon 2.94 GiB、inactive_anon 1.27 GiB、active_anon 1.71 GiB、swapcached 1.41 GiB、workingset_refault_anon 18,835,924,401、workingset_activate_anon 4,338,962,273、workingset_restore_anon 4,339,787,737、pgscan 277,885,411,351、pgsteal 50,146,041,894。

## 2. 模块与判定规则

`native/swap_backend.c` 只读以下文件：

- `/proc/swaps`、`/proc/meminfo`、`/proc/vmstat`、`/proc/pressure/memory`；
- `/sys/block/zram0/{disksize,mm_stat,io_stat,bd_stat,comp_algorithm,backing_dev,compressed_writeback,initstate,mem_limit}`；
- 可选 cgroup：`memory.swap.{current,max,events}`、`memory.stat`。

派生字段：

- `zram_logical_free_bytes = max(0, disksize - orig)`；
- `zram_physical_used_bytes = used`；
- `zram_physical_headroom_bytes`：`limit > 0` 时为 `max(0, limit - used)`，否则 0 并置 `zram_limit_unlimited=1`；
- `zram_ratio_orig_to_compr = orig / compr`，`zram_ratio_orig_to_used = orig / used`；
- `disk_swap_free_bytes = sum(disk device size - used)`。

`mr_swap_backend_assess` 用两次快照的差值判定：

- **只把累计计数器 `pswpout`/`pswpin` 当作单调计数器**；回退 → `counter_reset`，fail-closed（risk `unknown`）。
- zram `orig/compr/used`、`/proc/swaps` 的 `Used` 是**实时占用**，swap-in/释放时会合法下降；负增量按有符号观测处理，不当作计数器回退。
- `zram_receiving` = `zram_orig_delta > 0 || zram_used_delta > 0 || zram_swap_used_delta > 0`；
- `disk_swap_receiving` = `disk_swap_used_delta > 0`；
- `backend_observed`：两者都真 → `mixed`；仅 zram → `zram`；仅 disk → `disk`；都假 → `none`（risk `unknown`，fail-closed）。

风险分级：

| 风险 | 条件（按顺序） |
|---|---|
| `unknown` | 遥测缺失/不可读、计数器回退、窗口非法、无 swap 活动（`none`） |
| `high` | PSI some avg10 ≥ 12%；或 `pswpout` > 2,000 页/s；或观测到 disk backend；或 zram 不健康（不可读/未初始化/失败 I/O/压缩比 < 1.20/逻辑空闲为 0） |
| `medium` | 观测到 mixed backend；或 `pswpout` 在 1,000–2,000 页/s 之间 |
| `low` | 观测到 zram backend、zram 健康、PSI < 12%、`pswpout` ≤ 1,000 页/s |

`zram_only_claim` 仅在 `backend=zram`、`zram_receiving=1`、`disk_swap_receiving=0`、`zram_healthy=1`、`risk=low` 时为 1。

## 3. 诊断脚本

```bash
python3 scripts/r13_swap_diagnosis.py --window-ms 2000 --samples 3 \
  --out docs/evidence/r13/swap-backend-diagnosis.json
```

脚本把 `native/swap_backend.c` 编译进临时目录的 JSON harness，读取真实 `/proc`、`/sys` 和当前用户 cgroup，连续采样并写出 `before`/`after`/`assessment`/`series`/`interpretation`。不写系统文件；临时目录在结束时删除。

## 4. 对 R12 结论的纠正

- `swappiness=200` **不是** “ZRAM-only”；它只影响匿名页 vs 文件页的回收倾向。
- R12 的 `net_est`（scope anon 下降 − zram used 增长）是 **scope-local 观测**，不是整机净物理收益；R13 已移除 `net_physical_estimate_bytes`，改为分离字段 + `scope_local_net_observation_bytes`。
- 健康的 zram 压缩比（3.46:1）**不能**推断新匿名页会进入 zram；必须观测 zram/disk 增量。
- 当前机器的磁盘 swap 活动（6,103–8,360 页/s）高于 R13 的 2,000 页/s 高风险阈值；R13 的 anon 执行器在此状态下会在 preflight 直接拒绝（`disk_swap_active`），不会写入 `memory.reclaim`。

## 5. 局限

- 未直接读取内核 per-CPU swap cluster 缓存；磁盘分配原因属于“有证据支持的最可能原因”。
- `mem_limit` 为 root-only；本模块只能记录 `mem_limit_readable=0` 与 `limit=0`（unlimited）。
- 只读快照反映采样时刻；机器负载变化会改变 `pswpout`/disk 增量（例如同一机器在低活动窗口可能观测到 `none`/`unknown`，模块会 fail-closed）。
- 诊断不改变系统，也不构成“已修复 swap 分配”的声明；R13 不调整 ZRAM/Swap 优先级或容量。
