# R15 Swap 后端根因调查收尾

日期：2026-12-27（UTC）
状态：**ROOT CAUSE UNCONFIRMED**；本轮不执行新的 root 操作；不把观察写成已证实内核 bug。

## 1. 已观测的后端分配现象

- 无特权 ZRAM-only 路线（zram0 priority 100，磁盘 Swap priority 0）：16/32 MiB CPU 0 与 8 MiB × CPU 0–11 的 `MADV_PAGEOUT` 测试中，`VmSwap` 确认页面已换出，zram0 `orig_data_size` 增量均为 0，磁盘 Swap 净增量为正；详见 `docs/evidence/r15/host-madv-pageout-preliminary.json`。
- 新增 `/dev/zram1`（priority 200）后：12 个 CPU 的 8 MiB `MADV_PAGEOUT` 全部进入 zram1（zram1 orig 增量约 7.8–9.3 MB/CPU；zram0 增量 0；磁盘 Swap 净增量约 0 或略负）；详见 `docs/evidence/r15/host-zram1-preliminary.json`。
- 这是“后端分配现象”，不是函数调用路径证明；全局占用变化不能单独证明 `swap_alloc_fast`/`swap_alloc_slow` 的调用。

## 2. 源码支持的机制

- 内核 `mm/swapfile.c` 中 `folio_alloc_swap()` 先尝试 per-CPU fast path（`swap_alloc_fast()`），失败后进入 slow path（`swap_alloc_slow()`）；slow path 遍历 `swap_avail_head` 的 `plist`，按 `avail_list.prio` 选择可用设备。
- `swap_info_struct` 中 `avail_list` 是 `plist_node`，`prio` 字段位于 `avail_list` 起始处；`swap_avail_head` 是 `plist_head`，其 `node_list` 链接各设备的 `avail_list.node_list`。
- 新增高优先级 zram1（priority 200，`avail_list.prio=-200`）后，slow path 会优先看到 zram1；这可以解释“新增 swap-out 进入 zram1”的规避效果，但不能证明 slow path 是否在所有 CPU 上被调用，也不能证明 per-CPU cache 的具体内容。
- 源码支持“per-CPU cache 可能绕过 zram0”的假设，但本轮未直接读取 per-CPU cache，因此该假设仍是**未验证假设**。

## 3. 运行时读取方法与结构核对

- 读取脚本：`r15_read_percpu_swap_runtime.sh` / `r15_read_percpu_swap_runtime.gdb`；通过 `/proc/kallsyms` 获取运行时符号地址，使用 root gdb 读取 `/proc/kcore`。
- 结构偏移已用 `pahole` 对目标内核 `vmlinux` 核对：
  - `swap_info_struct`：`flags` +16、`prio` +24、`list` +32、`type` +72、`pages` +440、`inuse_pages` +448、`swap_file` +488、`avail_list` +616；大小 656 B。
  - `plist_node`：`prio` +0、`prio_list` +8、`node_list` +24；大小 40 B。
  - `plist_head`：`node_list` +0；大小 16 B。
  - `percpu_swap_cluster`：`si[10]` +0、`offset[10]` +80、`lock` +160；大小 160 B。
- 脚本读取 `swap_avail_head` 时使用 `node_offset=640`（`avail_list` 616 + `node_list` 24），读取 `swap_active_head` 时使用 `node_offset=56`（`list` 32 + `node_list` 24）；偏移与结构一致。
- 脚本读取 `si->avail_list.prio`（+616）与 `si->list.prio`（+32），但没有读取 `plist_node.prio` 的节点优先级字段（与 `avail_list.prio` 同一位置）之外的 `prio_list` 结构；没有读取 `swap_avail_lock`，读取时未持锁。
- `swap_info_struct` 没有 NUMA node 字段；`swap_avail_head` 是全局 plist，不是 per-NUMA 结构；per-CPU `percpu_swap_cluster` 是 per-CPU 数组，不是 NUMA 节点结构。
- 读取结果：`swap_avail_head` 顺序为 zram1(-200) → swapfile2(0) → zram0(-100) → swapfile(0)，未按 `avail_list.prio` 排序；`swap_active_head` 为 zram1(-200) → zram0(-100) → swapfile(0) → swapfile2(0)，正常排序；重复读取顺序一致。
- per-CPU `percpu_swap_cluster` 读取失败：`Cannot access memory at address ...`（vmalloc 地址无法通过 `/proc/kcore` 访问）；因此 per-CPU cache 内容仍未直接验证。
- 同步条件：读取未持 `swap_avail_lock`；虽然重复读取顺序一致，但不能排除并发修改、`plist_add`/`plist_requeue` 行为或读取时序造成的异常；不能据此断言内核 bug。

## 4. 四类结论的区分

| 类别 | 结论 | 证据强度 |
|---|---|---|
| 已观测的后端分配现象 | 无 zram1 时新增 swap-out 进入磁盘；有 zram1 priority 200 时 12 CPU 新增 swap-out 进入 zram1 | 初步观测；非函数调用路径证明 |
| 源码支持的机制 | fast path per-CPU cache + slow path `swap_avail_head` plist；高优先级 zram1 可被 slow path 优先选择 | 源码/结构核对；未 tracing |
| 未验证的 per-CPU cache 假设 | per-CPU cache 指向磁盘/swapfile2，导致 zram0 被绕过 | 未直接读取；仍是假设 |
| 新增高优先级 zram1 的规避效果 | 新增 zram1 后新增 swap-out 进入 zram1，磁盘净增量约 0 | 初步观测；不是根因证明 |

## 5. 根因状态

**ROOT CAUSE UNCONFIRMED。**

- `swap_avail_head` 顺序异常（zram0 在 swapfile2 之后）是新增 swap-out 进入磁盘的关键因素之一，但读取未持锁、未 tracing、未读取 per-CPU cache，不能证明是内核 bug 或唯一根因。
- 新增 zram1 priority 200 的规避效果已初步观测，但不等于修复根因；不能把 zram1 当作长期产品方案而不做系统级设计。

## 6. 需要新 tracing / 内核内存读取 / 独立 VM 的方案（等待批准）

1. **独立 VM（首选）**：2 vCPU、2–4 GiB RAM、512 MiB–1 GiB ZRAM、1 GiB 磁盘 Swap、独立内核；按 A–E 配置控制 Swap 激活顺序；使用 ftrace/kprobe/BPF 观察 `swap_alloc_fast`/`swap_alloc_slow`、per-CPU cluster、`cluster_alloc_swap_entry` 目标设备；记录 `swap_avail_head` 顺序与锁。
2. **宿主 tracing（需 Owner 单独授权）**：使用内核支持的 tracepoint/kprobe 观察分配路径；不修改内核参数；不杀/冻结应用；记录失败/无效运行。
3. **内核内存读取（需 Owner 单独授权）**：在持 `swap_avail_lock` 或使用安全的内核读取机制下读取 `swap_avail_head` 与 per-CPU cluster；当前 `/proc/kcore` vmalloc 读取失败，不能直接完成。
4. **本轮不执行上述操作**；等待 Owner 批准具体方案。
