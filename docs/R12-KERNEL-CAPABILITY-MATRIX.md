# R12 — Linux 内核高级回收机制能力矩阵

- 日期：2026-12-27
- 目标内核：`7.2.15-1-omarchy`（本机 `uname -r`；配置来自 `/proc/config.gz`）
- 目标环境：Arch Linux x86_64，cgroup v2，ZRAM（zstd）+ 双磁盘 swapfile，PSI 可读
- 方法：只读核对内核配置、sysfs/proc 接口、权限与当前值；不修改任何系统配置，不重复 PAGEOUT 失败实验
- 纪律：**冷页识别 ≠ 物理内存释放**；只有能把页移出物理 RAM（丢弃干净页、压缩进 ZRAM、写换出到 swap）或减少物理占用的机制才算“回收能力”

## 1. 本机内核配置与运行时状态（只读核对）

| 项 | 值 | 来源 |
|---|---|---|
| 内核 | `7.2.15-1-omarchy` | `uname -r` |
| cgroup | v2（`0::/user.slice/...`） | `/proc/self/cgroup` |
| `CONFIG_MEMCG` / `CONFIG_SWAP` / `CONFIG_PSI` | `y` / `y` / `y` | `/proc/config.gz` |
| `CONFIG_LRU_GEN` / `CONFIG_LRU_GEN_ENABLED` | `y` / `y` | `/proc/config.gz` |
| `/sys/kernel/mm/lru_gen/enabled` | `0x0007`（MGLRU 启用） | sysfs |
| `/sys/kernel/mm/lru_gen/min_ttl_ms` | `1000` | sysfs |
| `CONFIG_DAMON` / `DAMON_VADDR` / `DAMON_PADDR` / `DAMON_SYSFS` | `y` / `y` / `y` / `y` | `/proc/config.gz` |
| `CONFIG_DAMON_RECLAIM` / `DAMON_LRU_SORT` / `DAMON_STAT` | `y` / `y` / `y` | `/proc/config.gz` |
| `/sys/kernel/mm/damon/admin` | 存在，`root:root` 0755（仅 root 可写） | sysfs |
| `CONFIG_ZRAM` | `m`（zstd，multi-comp，writeback，memory tracking） | `/proc/config.gz` |
| `/sys/block/zram0` | disksize 16.58 GB；orig 1.06 GB；compr 307 MB；used 314 MB；limit 0（无硬上限）；max_used 6.7 GB；压缩比 ≈ 3.46:1 | sysfs |
| `CONFIG_ZSWAP` / `ZSWAP_DEFAULT_ON` | `y` / `y`，但运行时 `/sys/module/zswap/parameters/enabled = N` | `/proc/config.gz` + sysfs |
| `CONFIG_KSM` / `/sys/kernel/mm/ksm/run` | `y` / `0`（未启用） | `/proc/config.gz` + sysfs |
| swap 设备 | `/dev/zram0` 15.4G prio 100（used ~1.0G）；`/swap/swapfile` 15.4G prio 0（used ~1.0G）；`/swap/swapfile2` 32G prio 0（used ~26.8G）；总 65.9G，已用 ~30G | `/proc/swaps`、`swapon --show` |
| PSI | `/proc/pressure/memory` 可读（实验时 some avg10 约 2–20%，随机器负载波动） | procfs |
| cgroup 委托 | `user@1000.service/memory.reclaim` 属主为 uid 1000（`rw-r--r--`）；`memory.high` 属主 root（`rw-r--r--`）；`app.slice/*.scope` 为委托叶子 | `ls -l` |
| `memory.reclaim` swappiness 参数 | 支持；实测 `swappiness=0` 只动文件页，`swappiness=200` 可回收匿名页（`native/balance_reclaim.c` 头注释；R12 复测见 `docs/R12-EFFECT-ACCEPTANCE.md`） | 源码注释 + R12 实验 |

## 2. 机制逐项矩阵

| 机制 | 内核接口 / 配置 | 权限与可用性 | 能否真正减少物理 RAM | 与现有 file-first 的区别 | 判定 |
|---|---|---|---|---|---|
| **cgroup v2 `memory.reclaim` + `swappiness>0`** | `<cgroup>/memory.reclaim`，写入 `"<bytes> swappiness=<N>"`（N=1..200） | 委托的 app scope 对 uid 1000 可写；`user@1000.service` 的 `memory.reclaim` 也可写（本机属主 uid 1000）；无需 root | **能**：把冷匿名页换出到 ZRAM/swap；净物理收益 = anon 下降 − ZRAM 实占增长（ZRAM 压缩比 ≈3.46:1） | file-first 固定 `swappiness=0`，只动文件页；本机制显式允许匿名页 | **选中并实现**（`native/anon_reclaim.c`，默认关闭，opt-in；R12 实验见 `docs/R12-EFFECT-ACCEPTANCE.md`） |
| **cgroup v2 `memory.high` 限流脉冲** | `<cgroup>/memory.high` 写目标值，持数秒后写回 `max` | `user@1000.service/memory.high` 属主 root（**需 root**）；委托 app scope 的 `memory.high` 用户可写 | **能**：限流迫使内核把该 cgroup 的冷匿名页压进 ZRAM/swap；ADR-0009 实测多 scope 脉冲瞬时 +1.06 GiB，但 1 分钟后回落到 ~40 MiB（机器持续分配） | 不是单次 `memory.reclaim` 请求，而是持续数秒的限流；需要 watchdog 保证恢复 `max` | **候选，未在 R12 实现**：现有 `native/balance_pulse.c` 实际写的是 `memory.reclaim`（不是 `memory.high`）且无调用者；session 层需 root + 新授权设计；per-scope 版本可无特权，但需要 GUI/恢复 watchdog 设计，留待后续 |
| **DAMON / DAMOS** | `/sys/kernel/mm/damon/admin`（kdamonds/contexts/schemes）；DAMOS actions：`pageout`、`cold`、`lru_prio`、`lru_deprio`、`migrate_hot`、`migrate_cold`、`stat` 等 | sysfs admin 仅 root 可写；`DAMON_RECLAIM`/`DAMON_LRU_SORT` 为内核模块 | `pageout` = 对冷区域发 `MADV_PAGEOUT`（与 M1 同一物理机制；R8-R7 实测净收益 FAILED）；`cold` = 仅冷标记（不释放）；`lru_prio`/`lru_deprio` 调 LRU 优先级；`migrate_*` 是 NUMA 迁移；`DAMON_RECLAIM` 是内核侧持续主动回收（root-only，非一键动作） | 没有超出 `memory.reclaim`/`memory.high` 的新物理释放机制；`pageout` 与已失败 PAGEOUT 同源 | **淘汰（产品不采用）**：不重复 PAGEOUT 实验；root-only；不把冷页识别当释放 |
| **MGLRU（多代 LRU）** | `/sys/kernel/mm/lru_gen/{enabled,min_ttl_ms}`；`CONFIG_LRU_GEN=y` | 已启用（`0x0007`）；sysfs 只有 `enabled`/`min_ttl_ms`，无逐代年龄只读通道 | 不直接释放；改善内核在压力下的冷页选择，使 `memory.reclaim`/`memory.high` 的回收更准 | 内核侧使能器，不是用户可触发的回收接口 | **保留为内核使能器**；不作为独立机制 |
| **MADV_COLD** | `madvise(MADV_COLD)` 或 `process_madvise(MADV_COLD)` | 自进程无特权；跨进程需 `CAP_SYS_NICE` | **不能**：只把页移到 inactive LRU/清 accessed 位；R8 实测 RSS 不变、Swap 不变（`docs/R8-RECLAIM-MAP.md` §3.4） | 冷页识别，不是释放 | **淘汰（单独使用）**；不得把冷页识别等同于物理释放 |
| **MADV_PAGEOUT / process_madvise** | `process_madvise(pidfd, ..., MADV_PAGEOUT)` | 跨进程需 `CAP_SYS_NICE`（本机实测非特权 EPERM）；自进程无特权 | 能（把匿名页压入 swap/ZRAM），但 R8-R7 实测 3 对净收益被系统回收淹没、t300 切回延迟 +196 ms | 与 R12 的 `memory.reclaim swappiness>0` 不同：PAGEOUT 是逐进程/逐 VMA 的显式页级操作；`memory.reclaim` 是 cgroup LRU 级请求 | **不重复**：M1 保持默认关闭；R12 不重跑 PAGEOUT |
| **MADV_FREE** | `madvise(MADV_FREE)` | 仅进程对自己的匿名页有意义；外部 `process_madvise` 不支持/不安全 | 理论上可让内核在压力下丢弃页而不占 swap，但外部对他人页调用会导致数据丢失（应用读回零页） | 不是可对任意应用安全使用的外部接口 | **拒绝**（数据完整性红线） |
| **MADV_DONTNEED** | `madvise(MADV_DONTNEED)` | 自进程；跨进程 `process_madvise` 对匿名页会清零 | 对匿名页是数据丢失；对干净文件页只是丢弃缓存（file-first 已覆盖） | 不安全 | **拒绝**（匿名页）；文件页不新增能力 |
| **zswap** | `/sys/module/zswap/parameters/enabled`；`CONFIG_ZSWAP=y` | 运行时 `N`；启用需内核 cmdline/模块参数（系统配置变更） | 若启用，swap 页先压缩进 RAM（zswap）再写磁盘；但本机已用 ZRAM，zswap 与 ZRAM 功能重叠 | 不是用户态可触发的回收接口；需改系统配置 | **淘汰**（不修改系统配置） |
| **KSM** | `/sys/kernel/mm/ksm/run`；`MADV_MERGEABLE` | 运行时 `0`；需 root 开启；只有应用自己标记 `MADV_MERGEABLE` 的页才参与合并 | 仅对重复页去重，可能减少物理占用；不能对任意应用外部标记 | 不是通用回收；需应用 opt-in | **淘汰（通用场景）**；不修改系统配置 |
| **ZRAM（zstd）** | `/sys/block/zram0/{disksize,mm_stat}` | 已配置；只读观测；不修改 | 是匿名页换出的物理载体：压缩比 ≈3.46:1；净收益 = anon 下降 − ZRAM used 增长 | 现有产品只读展示；R12 把它作为 anon 回收的物理账本 | **保留（只读账本 + 物理收益计算）** |
| **全局 `drop_caches=1`（M0）** | `/proc/sys/vm/drop_caches` | root helper + Polkit；R11 真机 VERIFIED | 能（丢弃全机干净页缓存）；不触碰匿名页 | 已有 M0 手动动作；不是新能力 | **保留（M0）**；不新增全局 drop_caches=2/3 |
| **`memory.reclaim` on `user@1000.service`** | 会话层 cgroup 的 `memory.reclaim` | 本机属主 uid 1000，可写；但影响整个用户会话（所有应用） | 能（会话级匿名页/文件页回收）；ADR-0009 实测高压下净收益不稳定 | 比 per-scope 更广，但影响面大；需要更严格的授权/守卫 | **不在 R12 原型中启用**；per-scope 优先（影响面可控） |
| **`memory.high` on `user@1000.service`** | 会话层 `memory.high` | 属主 root（需 root） | 能（限流脉冲）；ADR-0009 实测 +1.06 GiB 瞬时、1 分钟回落 | 需 root + 新 helper 动作 + Polkit 策略 | **未实现**；需 Owner 批准新特权动作后再设计 |

## 3. 真正区别于现有 file-first 的能力（筛选结果）

1. **per-scope `memory.reclaim` + `swappiness>0`（匿名页 → ZRAM/swap）**：唯一无需新特权、可在委托 app scope 上直接落地、且物理收益可核算的新能力。**R12 已实现并做受控实验**（`native/anon_reclaim.c`、`native/scheduler.c` 的 `MR_SCHED_SCOPE_ANON`、`tests/test_r12_anon_reclaim.py`、`scripts/r12_anon_experiment.py`）。
2. **per-scope `memory.high` 限流脉冲**：ADR-0009 有 +1.06 GiB 瞬时证据，但现有代码不是 memory.high 实现；需要恢复 watchdog 与授权设计。**R12 只做能力核对，不实现、不执行**。
3. **DAMON/DAMOS**：内核配置齐全但 sysfs 仅 root；`pageout` 与已失败 PAGEOUT 同源，`cold` 不是释放，`DAMON_RECLAIM` 是内核持续策略而非一键动作。**淘汰**。
4. **MGLRU**：已启用，是内核侧使能器；**保留但不作为独立机制**。
5. **zswap / KSM**：需改系统配置或应用 opt-in；**淘汰**。
6. **MADV_COLD / MADV_FREE / MADV_DONTNEED**：冷标记或数据风险；**淘汰**。

## 4. 本机内存构成与物理收益口径（只读采样，2026-12-27）

| 项 | 值 | 说明 |
|---|---|---|
| MemTotal | 16.19 GB | `/proc/meminfo` |
| MemAvailable | 2.2–4.0 GB（随机器负载波动） | 观测值 |
| AnonPages | 5.3–6.8 GB | 驻留匿名页（含 swapcache 部分） |
| Cached | 2.1–3.2 GB | 文件页缓存（含 shmem 等） |
| SwapCached | 3.2–4.2 GB | 已在 swap 且仍在内存的页 |
| ZRAM orig / compr / used | 1.06 GB / 307 MB / 314 MB | 压缩比 ≈3.46:1；limit 0（无硬上限）；max_used 6.7 GB |
| 磁盘 swap 已用 | ~28 GB（swapfile + swapfile2） | 已换出的历史，不是可释放 RAM；换入有 I/O 成本 |
| PSI some avg10 | 2–20%（随机器负载） | 守卫输入 |

**物理收益口径**（R12 执行器与实验统一使用）：

- `scope_anon_drop = scope.anon_before − scope.anon_after`
- `zram_used_growth = zram.used_after − zram.used_before`
- `net_physical_estimate = scope_anon_drop − zram_used_growth`
- `MemAvailable` 变化单独报告，**不归因**为软件释放量（机器并发分配/回收会淹没它）。
- 若页被换出到磁盘 swap（非 ZRAM），`zram_used_growth` 可能为 0，`net_physical_estimate` 接近 `scope_anon_drop`，但换入延迟更高；实验同时记录 `pswpin/pswpout` 与重读延迟。

## 5. 结论

- 本机内核（7.2.15）确实具备 DAMON/DAMOS、MGLRU、zswap、KSM、ZRAM 等高级机制，但**真正能新增“物理内存回收能力”且无需新特权/系统配置变更的，只有 cgroup v2 `memory.reclaim` 的匿名页路径（swappiness>0）**；`memory.high` 脉冲是第二候选（需 root 或 per-scope 授权设计）。
- DAMON/DAMOS 的 `pageout` 与已失败 PAGEOUT 同源，`cold` 只是冷标记；MGLRU 是内核使能器；zswap/KSM 需系统配置或应用 opt-in；MADV_FREE/DONTNEED 有数据风险。以上均**淘汰**，不重复实验。
- R12 的实现与实验只验证 per-scope anon reclaim；不修改 Swap/ZRAM 配置，不安装实验组件，不执行全局 drop_caches=2/3，不重复 PAGEOUT。
