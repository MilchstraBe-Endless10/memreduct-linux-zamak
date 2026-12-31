# R14 Swap 后端根因调查（A 线）

日期：2026-12-27（UTC）
范围：只读源码核对、只读本机诊断、接口权限审查；不修改宿主 Swap/ZRAM 配置，不执行 `swapon`/`swapoff`，不触发新的 PAGEOUT，不读取内核 per-CPU 缓存。

## 1. 结论摘要

1. **源码能证明的机制**：目标内核的 `folio_alloc_swap()` 先走 `swap_alloc_fast()`，它只读取当前 CPU 的 `percpu_swap_cluster.si[order]` / `offset[order]`，**不检查 `si->prio`，也不遍历 `swap_avail_head`**；只有 fast path 失败时才调用 `swap_alloc_slow()`，后者才按 `swap_avail_head` 的优先级 plist 轮转设备。`alloc_swap_scan_cluster()` 会把本次分配成功的设备写入 per-CPU 缓存。因此，一旦某个 CPU 的缓存指向 `swapfile2`，只要该缓存 cluster 还能分配，新增 swap-out 就会继续进入 `swapfile2`，即使 `zram0` 优先级更高、逻辑空间充足且健康。
2. **本机观测能证明的现象**：`zram0` 优先级 100、逻辑空闲 14.45 GiB、`orig/compr/used` 健康、`failed_reads/writes=0`、`mem_limit` 为 0（无限制）；`swapfile2` 优先级 0、已用约 27.85 GiB。R14 只读窗口（5×2 s）中 `pswpout` 在窗口 1/2/5 为 1,653–15,492 页/s（窗口 3/4 无 swap-out），`zram0` 的 `orig/compr/used` 与 `/proc/swaps` 使用量全程 Δ0，而磁盘 swap 与目标 `app.slice` 的 `memory.swap.current` 同向增长（窗口 5：+69.86 MB 磁盘 / +72.29 MB scope；窗口 1：+2.22 MB / +2.11 MB；窗口 2：+0.76 MB / +0.71 MB）。R13 的 3×2 s 窗口同样观测到 `pswpout` 6,103–8,360 页/s、`zram0` Δ0、磁盘 swap 每 2 s 增长 71.9–136.8 MB。**新增 swap-out 实际进入磁盘 swap，而不是 zram0。**
3. **尚待验证的因果关系**：未直接读取内核 per-CPU 缓存（无特权接口）；未证明缓存为何指向 `swapfile2`（启动/激活顺序、zram0 历史满载/重新加入、slow path 是否被触发、zram0 是否在 `swap_avail_head` 上、slow path 对 zram0 的分配是否失败等均未排除）；未做内核 tracing 或受控隔离实验。因此 **per-CPU 缓存是源码支持的最强解释，但不是已证实根因**。
4. **接口结论**：当前内核没有面向普通应用的安全接口可以选择 Swap 后端。`swapon`/`swapoff`、Swap 优先级、zram sysfs 写入、`zswap`、`vm.swappiness` 等均需要 root/CAP_SYS_ADMIN 或并非后端选择；`memory.reclaim` 的 `swappiness` 只平衡 anon/file，`memory.swap.max` 只限制总量，`madvise` 不选择后端。**不能伪造 ZRAM-only 能力；要让新增匿名页进入 zram0，必须改变宿主 Swap 配置/分配器（root）或使用独立内核环境。**

## 2. 基线与准确源码

| 项目 | 核对结果 |
|---|---|
| 运行内核 | `7.2.15-1-omarchy`（`/proc/version` 构建时间 2026-11-02 10:32:17 UTC） |
| 已安装内核包 | `linux-omarchy 7.2.15-4`（运行内核仍为 7.2.15-1；`/lib/modules/7.2.15-1-omarchy/build` 只有头文件/Kconfig/脚本，没有 `mm/*.c` 源码） |
| 上游源码 | 从 stable `v7.2.15` 获取 `mm/swapfile.c`、`mm/swap.h`、`include/linux/swap.h`、`lib/plist.c`、`include/linux/plist.h`、`drivers/block/zram/zram_drv.c`、`mm/memcontrol.c` 等 |
| 发行版补丁 | Omarchy `7.2.15-1` PKGBUILD（提交 `326470ed1e`；`5973b1f2b7` 的补丁列表相同）共 188 个补丁；已下载全部 188 个补丁并做目标文件 grep，已重点检查 mm/swap/zram 相关补丁：`0280-mm-updates.patch` 触及 `drivers/block/zram/zram_drv.c`、`include/linux/swap.h`、`mm/vmscan.c`、`mm/zswap.c` 等，但**不触及 `mm/swapfile.c` 或 `mm/plist.c`**；`0250-zsmalloc.patch` 只触及 `mm/zsmalloc.c`；`0260-mglru-exec-protect.patch` 触及 `mm/rmap.c`/`mm/vmscan.c`；`0360-gpu-mem-cgroup.patch` 触及 GPU/cgroup dmem；`8204`–`8206` 触及 compaction/page_alloc/vmscan。对全部 188 个补丁 grep 后，没有任何补丁以 `mm/swapfile.c` 或 `mm/plist.c` 为目标。 |
| 运行内核二进制核对 | `/lib/modules/7.2.15-1-omarchy/build/vmlinux` 的 `folio_alloc_swap` 反汇编可见：先读 per-CPU `si/offset` 并尝试 cluster 分配；失败后锁 `swap_avail_head`、调用 `plist_requeue`、再调用 `cluster_alloc_swap_entry`。`alloc_swap_scan_cluster` 符号存在。 |
| 配置 | `CONFIG_SWAP=y`、`CONFIG_ZRAM=m`、`CONFIG_ZRAM_WRITEBACK=y`、`CONFIG_ZRAM_MEMORY_TRACKING=y`、`CONFIG_ZRAM_MULTI_COMP=y`、`CONFIG_ZSWAP=y`（运行时 `enabled=N`）、`CONFIG_LRU_GEN=y`、`CONFIG_DAMON=y`、`CONFIG_THP_SWAP=y`、`CONFIG_MEMCG=y` |

> 说明：运行内核是 7.2.15-1，而当前安装的 headers/build 是 7.2.15-4；本报告以运行内核版本对应的上游 `v7.2.15` 源码 + 7.2.15-1 补丁列表为准，并用运行内核 `vmlinux` 反汇编核对关键路径。未把 7.2.15-4 的源码差异当作 7.2.15-1 的行为。

## 3. 源码机制（v7.2.15）

### 3.1 分配入口

`mm/swapfile.c` 的 `folio_alloc_swap()`（约 1761–1764 行）：

```c
again:
    local_lock(&percpu_swap_cluster.lock);
    if (!swap_alloc_fast(folio))
        swap_alloc_slow(folio);
    local_unlock(&percpu_swap_cluster.lock);
```

### 3.2 fast path：per-CPU 缓存，不检查优先级

`swap_alloc_fast()`（约 1361–1388 行）：

```c
si = this_cpu_read(percpu_swap_cluster.si[order]);
offset = this_cpu_read(percpu_swap_cluster.offset[order]);
if (!si || !offset || !get_swap_device_info(si))
    return false;

ci = swap_cluster_lock(si, offset);
if (cluster_is_usable(ci, order)) {
    if (cluster_is_empty(ci))
        offset = cluster_offset(si, ci);
    alloc_swap_scan_cluster(si, ci, folio, offset);
} else {
    swap_cluster_unlock(ci);
}
put_swap_device(si);
return folio_test_swapcache(folio);
```

- 只使用当前 CPU 缓存的 `si` 与 `offset`；**没有 `si->prio` 比较，也没有 `swap_avail_head` 遍历**。
- `alloc_swap_scan_cluster()`（约 1006–1008 行）在 `SWP_SOLIDSTATE` 设备上把本次分配的设备写回 per-CPU 缓存：

```c
if (si->flags & SWP_SOLIDSTATE) {
    this_cpu_write(percpu_swap_cluster.offset[order], next);
    this_cpu_write(percpu_swap_cluster.si[order], si);
}
```

- `SWP_SOLIDSTATE` 在 `swapon` 时按 `si->bdev && !bdev_rot(si->bdev)` 设置（约 3724 行）。本机 `zram0` 的 `queue/rotational=0`；`swapfile2` 位于 `/dev/mapper/root`（btrfs，底层 NVMe，`ROTA=0`），两者都满足 solid-state 条件，都会进入 per-CPU 缓存路径。
- `zram0` 是块设备（`SWP_BLKDEV`），`swapfile2` 是文件；order-0 分配两者都可使用；大 folio 分配在 `cluster_alloc_swap_entry()` 中要求 `SWP_BLKDEV`（约 1103 行），因此大页只能走块设备，但本机观测到的新增 swap-out 以 order-0 为主时不受此限制。

### 3.3 slow path：按优先级 plist 轮转

`swap_alloc_slow()`（约 1391–1425 行）：

```c
spin_lock(&swap_avail_lock);
start_over:
    plist_for_each_entry_safe(si, next, &swap_avail_head, avail_list) {
        plist_requeue(&si->avail_list, &swap_avail_head);
        spin_unlock(&swap_avail_lock);
        if (get_swap_device_info(si)) {
            cluster_alloc_swap_entry(si, folio);
            put_swap_device(si);
            if (folio_test_swapcache(folio))
                return;
            if (folio_test_large(folio))
                return;
        }
        ...
    }
```

- `swap_avail_head` 是 `PLIST_HEAD`（约 104 行）；`si->avail_list.prio = -si->prio`（约 3787 行）。`lib/plist.c` 的 `plist_add()` 按 prio 升序插入，`plist_requeue()` 只把节点移到**同优先级**末尾；因此高 Swap 优先级（更大的 `si->prio`，更小的 `-si->prio`）排在前面。
- 如果 slow path 被调用，且 `zram0` 在 `swap_avail_head` 上、`get_swap_device_info()` 成功、`cluster_alloc_swap_entry()` 能分配，那么 `zram0`（prio 100）应先于 `swapfile2`（prio 0）被尝试。
- `add_to_avail_list()` / `del_from_avail_list()`（约 1190–1265 行）用 `SWAP_USAGE_OFFLIST_BIT` 管理设备是否在 `swap_avail_head` 上；设备满时移除，释放后重新加入。`swap_usage_add()` / `swap_usage_sub()`（约 1272–1299 行）负责触发。

### 3.4 机制推论

- **fast path 成功时，优先级不参与决策**；只有 fast path 失败（缓存 cluster 不可用/已满/设备失效）才进入 slow path。
- 因此，若某 CPU 的 `percpu_swap_cluster.si[0]` 指向 `swapfile2`，且 `swapfile2` 当前 cluster 仍有可分配槽位，新增 order-0 swap-out 会继续进入 `swapfile2`；`zram0` 的优先级 100 不会打断它。
- 这解释了“优先级高、逻辑空间充足、压缩比健康，但新增匿名页仍进入 swapfile2”的现象；但**没有解释缓存为何指向 `swapfile2`**，也没有证明 slow path 是否被调用、`zram0` 是否在 `swap_avail_head` 上或 slow path 对 `zram0` 的分配是否失败。

## 4. 本机观测（R14 只读证据）

证据文件：`docs/evidence/r14/swap-backend-root-cause.json`（`scripts/r13_swap_diagnosis.py --samples 3 --window-ms 2000 --cgroup-dir .../app.slice`，只读）。

### 4.1 设备与配置

| 设备 | 类型 | 优先级 | 大小 | 已用（采样时） | 备注 |
|---|---|---:|---:|---:|---|
| `/swap/swapfile` | file | 0 | 15.44 GiB | 1,056,403,456 B（0.984 GiB） | btrfs 文件 |
| `/dev/zram0` | partition | 100 | 15.44 GiB | 1,092,481,024 B（1.017 GiB） | zstd，`backing_dev=none`，`compressed_writeback=0`，`initstate=1`，`ro=0`，`rotational=0`，`discard_max_bytes>0` |
| `/swap/swapfile2` | file | 0 | 32.00 GiB | 29,904,117,760 B（27.85 GiB） | btrfs 文件，底层 NVMe `ROTA=0` |

`zram0` 关键计数（采样时）：

- `disksize=16,577,986,560 B`（15.44 GiB），`orig=1,062,469,632 B`，`compr=307,241,260 B`，`used=313,974,784 B`（299.4 MiB），`limit=0`，`max_used=6,698,958,848 B`（6.24 GiB），`same_pages=606`，`pages_compacted=622,839,064`，`huge_pages=26,963`，`failed_reads=0`，`failed_writes=0`，`invalid_io=0`，`notify_free=5,573,084,796`。
- `orig/compr=3.4581`（压缩比参考），`orig/used=3.3839`（物理成本比，优先使用 `orig_data_size / mem_used_total`）；逻辑空闲 `disksize - orig ≈ 14.45 GiB`。新增页面的边际压缩率记录为 `Δorig/Δused`（物理成本口径）与 `Δorig/Δcompr`（压缩口径）；没有正增量时为 0/不可用。
- `mem_limit` 文件权限为 `--w-------`（root-only write，不可读）；`mm_stat` 的 `limit` 字段为 0；`mem_limit_readable=0`。因此普通用户无法读取 `mem_limit` 的配置值，只能从 `mm_stat` 的 `limit` 字段和 `used/max_used` 推断当前无限制。
- `zram0` 的 `stat` 显示历史读写量很大（约 20.8 TB 读扇区、22.1 TB 写扇区），`notify_free` 与 `pages_compacted` 也很大，说明 zram0 **历史上被大量使用过**；当前 `orig/used` 仅约 1 GiB/0.3 GiB，且 `max_used` 6.24 GiB 远低于 15.44 GiB 逻辑容量。历史使用与当前不再接收新增页并不矛盾，但增加了“缓存历史/曾满/重新加入”假设的合理性。

### 4.2 采样窗口

| 窗口 | `pswpout` 页/s | `pswpin` 页/s | `zram0` orig/used Δ | 磁盘 swap Δ | `app.slice` `memory.swap.current` Δ | 观测后端 | 风险 |
|---|---:|---:|---:|---:|---:|---|---|
| 1 | 3,061 | 757 | 0 / 0 | +2,224,128 B | +2,113,536 B | disk | high |
| 2 | 1,653 | 1,041 | 0 / 0 | +757,760 B | +712,704 B | disk | high |
| 3 | 0 | 417 | 0 / 0 | −274,432 B | −24,576 B | none | unknown |
| 4 | 0 | 470 | 0 / 0 | −528,384 B | −57,344 B | none | unknown |
| 5 | 15,492 | 462 | 0 / 0 | +69,861,376 B | +72,286,208 B | disk | high |

- 窗口 1、2、5：`zram0` 的 `orig/compr/used` 与 `/proc/swaps` 使用量全程 Δ0；磁盘 swap 与目标 `app.slice` 的 `memory.swap.current` 同向增长（窗口 5 的 scope 增量略高于磁盘增量，差值约 2.4 MB，可能来自其他设备/统计粒度/时间差）。这不仅是全局噪声，而是**目标 scope 自身的 swap 占用增长**。
- 窗口 3、4：`pswpout` 为 0，磁盘 swap 与 scope swap current 都下降（swap-in/free 超过 swap-out），因此模块 fail-closed 为 `none/unknown`，不把下降误判为后端选择。
- R13 的 3×2 s 窗口（`docs/evidence/r13/swap-backend-diagnosis.json`）同样为 `pswpout` 6,103–8,360 页/s、`zram0` Δ0、磁盘 swap +71.9–136.8 MB/2 s；R12 anon 臂 zram Δ0、`swapfile2` 增加约 1.09 GiB、`swap_out` 46,218 页。两次独立观测一致。
- R14 采样期间宿主 `MemAvailable` 约 2.0–3.4 GiB；不同采样窗口 PSI 有波动（swap 证据窗口 some avg10 0.5–0.77%，cold-capacity 采样时 8.31%）。窗口中出现 swap-in/out，且模块在磁盘 swap 活跃时给出 `disk_swap_active`/`high` 风险，与 R13 一致。

### 4.3 为什么缓存会指向 `swapfile2`？未证实

以下均为待验证假设，不能写成已证实根因：

1. **启动/激活顺序**：`zram0` 与 `swapfile` 的 systemd swap unit 自 2026-11-18 01:41:55 起 active；`swapfile2` 自 2026-11-29 23:10:10 起 active。`swapfile2` 是后来加入的；如果某个 CPU 在加入前已有缓存，加入本身不会改变缓存；但也不能解释缓存为何从 `zram0`/`swapfile` 变成 `swapfile2`。
2. **zram0 历史满载/重新加入**：`zram0` 的 `max_used=6.24 GiB`、历史 I/O 很大；如果 zram0 曾在逻辑上满载，`del_from_avail_list()` 会把它移出 `swap_avail_head`；释放后 `add_to_avail_list()` 应重新加入。若重新加入存在竞态/未加入，slow path 可能跳过 zram0。未读取内核 `swap_avail_head`，未验证。
3. **slow path 被调用但 zram0 分配失败**：`zram0` 有 `Options=discard`（`SWP_PAGE_DISCARD`），`cluster_alloc_swap_entry()` 会先扫描 `free_clusters`，再 `nonfull_clusters`/`frag_clusters`；若这些列表状态异常或 `SWP_WRITEOK`/`get_swap_device_info()` 失败，slow path 可能落到 `swapfile2`。未验证。
4. **fast path 一直成功**：`swapfile2` 当前 cluster 可能因 swap-in 释放槽位而长期未满，`swap_alloc_fast()` 一直成功，slow path 从未被调用；这可以解释 zram0 完全不被尝试，但仍需解释缓存初始为何是 `swapfile2`。
5. **其他**：内核 per-CPU 缓存未直接读取；没有 ftrace/kprobe/BPF 证据；没有受控的 swap 激活顺序实验。

**结论**：源码机制 + 本机观测足以证明“fast path 绕过优先级、当前新增 swap-out 实际进入磁盘 swap”，但不足以证明“per-CPU 缓存是唯一/已证实根因”。需要独立 VM 中控制 swap 激活顺序、用内核 tracing 读取 `percpu_swap_cluster`/`swap_avail_head`/`cluster_alloc_swap_entry` 返回值，才能把因果关系闭合。

## 5. cgroup Swap 限制与 ZRAM `mem_limit`

- 目标 `app.slice` 及其祖先（`user@<uid>.service`、`user-<uid>.slice`、`user.slice`）的 `memory.swap.max` 均为 `max`，`memory.swap.high` 均为 `max`；没有当前生效的 cgroup swap 上限阻止换出。
- 目标 `app.slice` 的 `memory.swap.events` 在 R14 证据中 `max=0`、`fail=144,724,852`（历史累计）；祖先 cgroup 的早期采样曾见更大的历史计数，但当前 `memory.swap.max=max`。这些是历史事件计数，不能当作当前限制。`memory.swap.current` 可读，R14 用它区分 scope 自身 swap 增长与全局磁盘 swap 增长。
- `memory.swap.max`/`memory.swap.high` 只限制 cgroup 的 swap 总量，**不选择后端**；把 `memory.swap.max` 设为 0 只会阻止 swap-out，不会让页面改走 zram0。
- `zram0` 的 `mem_limit` 是 `DEVICE_ATTR_WO`（sysfs 权限 0200，root-only write，不可读）；`mm_stat` 的 `limit` 字段为 0，`max_used=6.24 GiB`，`used=299.4 MiB`，`disksize=15.44 GiB`。普通用户无法读取或修改 `mem_limit`；`mem_limit` 只限制 zram 物理页分配，不决定 Swap 后端选择。`zram_can_store_page()` 在超过 `limit_pages` 时返回 false，`zram_write_page()` 返回 `-ENOMEM`，`zram_bio_write()` 增加 `failed_writes` 并返回 `BLK_STS_IOERR`；R14 执行器的 `zram_unhealthy` 守卫会捕获 `failed_reads/writes` 增长。
- `zram0` 的 `io_stat` 当前 `failed_reads=0`、`failed_writes=0`、`invalid_io=0`；`backing_dev=none`、`compressed_writeback=0`，没有 writeback 目标。

## 6. 是否存在应用级安全接口影响 Swap 后端？

| 接口 | 权限/可写性 | 是否影响 Swap 后端选择 | 结论 |
|---|---|---|---|
| `swapon` / `swapoff` / `-p` 优先级 | root / CAP_SYS_ADMIN | 是（添加/移除设备、设置优先级） | 普通应用不可用；R14 红线禁止 |
| `/sys/block/zram0/disksize` | root write（`-rw-r--r--`） | 改变 zram 容量 | 普通应用不可写 |
| `/sys/block/zram0/mem_limit` | root-only write（`--w-------`） | 限制 zram 物理页 | 普通应用不可读/不可写 |
| `/sys/block/zram0/reset`、`compact`、`idle`、`recompress`、`algorithm_params`、`mem_used_max` | root-only write | 改变 zram 状态/压缩 | 普通应用不可用 |
| `/sys/block/zram0/comp_algorithm`、`recomp_algorithm`、`backing_dev`、`writeback*` | root write | 改变压缩/写回 | 普通应用不可用 |
| `/sys/module/zswap/parameters/*` | root write | zswap 是 swap 前端缓存，不是 zram0 后端选择；当前 `enabled=N` | 普通应用不可用；不能把 zswap 当作 zram0 |
| `/proc/sys/vm/swappiness` | root write | 只平衡 anon/file 回收，不选择后端 | 普通应用不可用；即使可写也不选后端 |
| cgroup `memory.reclaim`（`swappiness=`） | 委托 cgroup 可写 | 只平衡 anon/file；后端由内核分配器决定 | 不能选择 zram0；R13/R14 已观测进入磁盘 |
| cgroup `memory.swap.max` / `memory.swap.high` | 委托/root | 只限制总量 | 不能选择后端 |
| `madvise(MADV_PAGEOUT/COLD/FREE)` / `process_madvise` | 对自有内存可用 | 不选择后端；`MADV_PAGEOUT` 仍由内核分配器选设备 | 不能保证 zram0；且真实 PAGEOUT 是 R14 红线 |
| `mlock` / `munlock` | 对自有内存可用 | 不选择后端 | 不能保证 zram0 |
| `/sys/kernel/mm/swap/vma_ra_enabled` | root write | 只控制 swap readahead | 不选择后端 |
| `/sys/kernel/mm/lru_gen/*` | root write（`enabled`/`min_ttl_ms`） | 只影响 LRU 策略 | 不选择后端 |
| `/sys/kernel/mm/damon/admin/*` | root-only | 只读监测/回收策略；不是后端选择 | 普通应用不可用 |
| `/sys/kernel/mm/page_idle/bitmap` | root-only | 页面 idle 跟踪 | 普通应用不可用 |
| `perf`/`BPF`/`ftrace`/`kprobe` | root/CAP_BPF/CAP_SYS_ADMIN | 可观测，不可作为普通应用后端选择 | 普通应用不可用 |

**结论**：不存在面向普通应用的安全接口可以强制新增匿名页进入 zram0。`memory.reclaim` + `swappiness=200` 只能表达“偏好匿名页回收”，不能表达“只使用 zram0”。任何“ZRAM-only”能力都需要宿主 Swap 配置/分配器改变（例如移除/禁用磁盘 swap、改变 Swap 优先级/分配器、内核补丁）或在独立 VM 中控制配置；这超出当前应用权限与 R14 红线，必须由 Owner 明确批准，且不能把 `swappiness=200` 宣传为 ZRAM-only。

## 7. 交付的只读诊断改进

- `native/swap_backend.h/.c`：
  - 新增 `zram.rotational`、`zram.discard_max_bytes` 只读字段，用于核对 `SWP_SOLIDSTATE`/discard 条件；
  - 新增 `zram_marginal_ratio_orig_to_used`、`zram_marginal_ratio_orig_to_compr`，记录新增页面的边际压缩率；物理成本优先 `orig/used`；
  - 新增 `min_window_ms`（默认 100 ms），拒绝过短采样窗口（`invalid_window`）；
  - 新增 `cgroup_observed` 与 `cg_swap_current_delta_bytes`，把目标 cgroup 的 swap 增长与全局磁盘 swap 增长分开报告；
  - `zram_only_claim` 重命名为 `zram_only_observed`，明确为观测语义，不暗示因果保证；
  - 修复 PSI `avg300` 解析的边界检查（`p + 7`）。
- `scripts/r13_swap_diagnosis.py`：输出新字段；在解释中加入 scope swap current 证据与“per-CPU 缓存未直接读取、非已证实根因”的明确 caveat；`zram_only_observed` 仅作观测标签。
- 证据：`docs/evidence/r14/swap-backend-root-cause.json`（只读，无用户名/主机名/私有挂载路径）。 R14 历史证据 JSON 生成于边际压缩率字段加入前；R15 代码与 `docs/evidence/r15/swap-backend-recheck.json` 包含 `zram_marginal_ratio_orig_to_used`/`zram_marginal_ratio_orig_to_compr`。
- 测试：`tests/test_r13_swap_backend.py` 增加窗口有效性、cgroup swap delta、rotational/discard 字段测试；`tests/test_r13_anon_safety.py` 增加 scope swap current 缺失/符号链接/全局增长但 scope 未增长等测试。

## 8. 最终判断

- **已证实**：源码存在 fast path 绕过优先级、slow path 才按优先级轮转的机制；本机新增 swap-out 实际进入磁盘 swap，目标 `app.slice` 的 `memory.swap.current` 同步增长，而 `zram0` 健康、空闲且优先级更高。
- **未证实**：per-CPU 缓存是唯一根因；缓存为何指向 `swapfile2`；slow path 是否被调用；`zram0` 是否在 `swap_avail_head` 上；是否存在 slow path 分配失败。
- **能力上限**：当前权限下没有应用级 ZRAM-only 接口；不修改宿主配置就无法强制新增匿名页进入 zram0。下一步若要把根因从“最强解释”升级为“已证实”，必须在独立 VM 中做受控实验（见 `docs/R14-ISOLATED-EXPERIMENT.md`）；当前宿主环境 BLOCKED，不能强行制造内存压力或修改 Swap 配置。
