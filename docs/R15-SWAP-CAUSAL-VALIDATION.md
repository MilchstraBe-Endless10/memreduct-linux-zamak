# R15 Swap 后端因果验证与小容量真实回收方案

> **历史归档说明**：本文档记录 R14–R16 时点的探索与环境前置条件；这些旧前置条件已按 Owner 指示废弃，不再阻塞当前验证。当前验证采用当前真实主机受控模式，见 `docs/R19-C-EFFECT-EXPERIMENT.md` 与 `docs/R20-ANON-ZRAM.md`。


日期：2026-12-27（UTC）
状态：**PARTIAL PRELIMINARY OBSERVATION / CONDITIONAL GO（初步，限定范围；宿主 root 变更已完成；代表性 fixture 已实现；正式第二阶段因 preflight 失败未执行；完整 A–E 与 3-block/300s 未完成；`R15-EFFECT-RESULTS.json` 未生成）**

## 1. 目标与边界

- 第一阶段目标：在独立 Linux VM 中验证或否定 R13/R14 的 **per-CPU swap cluster 假设**，并观察实际 Swap 后端分配路径；不得仅凭全局占用变化认定具体函数调用路径。
- 第二阶段目标：在第一阶段安全通过后，按独立批准的预算执行小容量真实匿名页回收验证（64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch），作为初步机制验证，不将小样本视为最终产品效果证明。
- 第三阶段目标：仅在第二阶段满足条件且 Owner 再次批准后，使用独立 16 GiB 级环境和代表性应用工作负载扩大容量验证；不得自动扩大规模。
- 初始计划要求所有配置变更仅发生在获批准的独立实验 VM 内；Owner 2026-12-27 明确批准宿主 root 变更后，已在本机新增 zram1（见第 7 节）；其余红线仍适用：不执行 swapoff、不杀/冻结/注入应用、不修改已安装 production-release。

## 2. 第一阶段：Swap 后端根因验证

### 2.1 实验配置（A–E）

| 配置 | Swap 设置 | 目的 |
|---|---|---|
| A | 仅启用 ZRAM（无磁盘 Swap） | 基线：确认新增匿名页进入 zram0，建立无磁盘竞争时的分配行为 |
| B | ZRAM 高优先级、磁盘 Swap 低优先级 | 验证高优先级 ZRAM 是否被 fast path 绕过，或 slow path 是否按优先级选择 |
| C | 磁盘 Swap 先启用、ZRAM 后启用 | 验证后加入的高优先级设备是否改变 per-CPU 缓存/`swap_avail_head` 行为 |
| D | ZRAM 先启用、磁盘 Swap 后启用 | 验证后加入的低优先级磁盘设备是否接管 per-CPU 缓存 |
| E | 在可控条件下改变 Swap 分配历史 | 通过受控的分配/释放/激活顺序（例如先填充/释放某设备、切换优先级、重新激活）观察 per-CPU 缓存与 `swap_avail_head` 的变化；具体步骤在 VM 内记录，不触碰宿主 |

每个配置使用同一 VM 镜像/内核/配置；每个配置重复足够次数以区分稳定行为与瞬时噪声；记录实际内核源码/配置哈希、Swap 设备/优先级、激活顺序、CPU 绑定/并发、cgroup 与工作负载。

### 2.2 内核源码与运行时核对

- 核对实验 VM 的实际内核版本与配置（尽量接近目标系统 `7.2.15-1-omarchy`），确认 `mm/swapfile.c` 中 `folio_alloc_swap()`、`swap_alloc_fast()`、`swap_alloc_slow()`、`alloc_swap_scan_cluster()`、`cluster_alloc_swap_entry()`、`add_to_avail_list()`/`del_from_avail_list()` 的实现与目标内核一致；若发行版补丁不同，记录差异。
- 核对 `SWP_SOLIDSTATE` 条件（`si->bdev && !bdev_rot(si->bdev)`）、`swap_avail_head` 的 plist 优先级（`si->avail_list.prio = -si->prio`）、`plist_add()`/`plist_requeue()` 行为。
- 运行时核对：`/proc/swaps` 设备/优先级/使用量、zram `mm_stat`（`orig_data_size`、`compr_data_size`、`mem_used_total`）、`io_stat`、`/proc/vmstat` `pswpin/pswpout`、cgroup `memory.swap.current`、PSI、`MemAvailable`。

### 2.3 Tracing（仅在内核支持且获授权时）

- 若实验内核支持且 Owner 授权，使用适当的 tracing 机制（如 ftrace/kprobe/BPF tracepoint，按内核能力选择）观察：
  - `swap_alloc_fast` 的调用/返回与是否成功；
  - `swap_alloc_slow` 的调用/返回；
  - per-CPU cluster 选择（`percpu_swap_cluster.si/offset` 的读取/写回）；
  - Swap 设备分配（`cluster_alloc_swap_entry`/`alloc_swap_scan_cluster` 的目标设备）；
  - 高优先级设备被跳过或分配失败的原因（例如 `get_swap_device_info` 失败、`cluster_alloc_swap_entry` 失败、设备不在 `swap_avail_head`、`SWP_WRITEOK` 状态等）。
- 不以全局 `pswpout`/zram/磁盘占用变化单独认定具体函数调用路径；全局占用只作为旁证，必须与 tracing/设备分配证据结合。
- 若 tracing 不可用或未获授权，明确标记“仅观测，不足以证实函数调用路径”，不得把 per-CPU 缓存假设写成已证实根因。

### 2.4 第一阶段验收标准

- 能区分 fast path 与 slow path 是否被调用（在 tracing 可用时）；
- 能观察/记录 per-CPU cluster 指向的设备及其变化；
- 能解释 A–E 配置下新增匿名页进入 zram0 或磁盘 Swap 的实际分配路径；
- 能验证或否定“per-CPU 缓存导致高优先级 zram0 被绕过”的假设；
- 记录所有失败/无效运行；不凭单一窗口下结论。

### 2.5 第一阶段停止条件

- 宿主 `MemAvailable < 512 MiB` 或 PSI some avg10 > 10%；
- VM 内 zram `failed_reads`/`failed_writes` > 0 或 zram 不健康；
- 磁盘 swap 增长 > 8 MiB/s 或出现非预期磁盘后端；
- 数据完整性校验失败；
- 任何宿主 Swap/ZRAM/cgroup/内核配置变化；
- 超出批准资源预算或 VM 启动失败；
- 未获 Owner 批准或批准范围不明确。

## 3. 第二阶段：小容量真实回收验证

仅在第一阶段安全通过且 Owner 批准后执行：

- 匿名页 fixture：64 MiB；文件页 fixture：32 MiB；请求预算：32 MiB；批次：16 MiB。
- 比较：`control`（无回收）、`production file-first`、`R14 anon`。
- 至少 3 个平衡随机 block（每个 block 包含三种 arm 各一次，block 内顺序随机并记录 seed）；作为初步机制验证，不将小样本视为最终产品效果证明。
- 记录：
  - `requested` / `accepted`；
  - scope resident anon/file；
  - `MemAvailable`；
  - ZRAM `orig_data_size` / `compr_data_size` / `mem_used_total`（物理成本优先 `orig/used`）；
  - 新增页面边际压缩率 `Δorig/Δused`（物理成本口径）与 `Δorig/Δcompr`（压缩口径）；无正增量时记录为不可用/0，不用历史平均 ratio 代替；
  - 磁盘 Swap 分配及实际 I/O；
  - PSI、major faults、refault；
  - 即时、30、60、300 秒收益；
  - 数据完整性；
  - 重访问延迟。
- 持续收益采样结束后再执行完整性重读；完整性结果与持续收益分开报告。
- 保留全部失败和无效样本；不静默丢弃。
- 分别测试具有代表性的不同压缩率数据（例如可压缩、中等可压缩、低可压缩/随机数据），禁止仅使用高度可压缩的全零页面证明产品效果。
- 停止条件同第一阶段；任一触发即停止并保留现场。

## 4. 第三阶段：是否值得扩大容量

仅当第二阶段证明以下全部条件，才提交扩大容量的实验申请：

1. 新增匿名页能够进入预期 Swap 后端；
2. 数据完整性通过；
3. 相对于无清理对照存在明确净收益；
4. 性能代价可接受；
5. 没有异常 PSI、OOM 或持续磁盘换出。

最终容量验证应使用独立 16 GiB 级实验环境，具有代表性的应用工作负载，而不是仅依靠人工创建的大量冷页。不得自动扩大实验规模；每次扩大需 Owner 明确批准。

## 5. 当前状态与交付

- **初始状态：NOT RUN / BLOCKED**；后续 Owner 批准宿主 root 变更并完成初步实验（见第 6–8 节）；当前为 PARTIAL PRELIMINARY / CONDITIONAL GO（初步）。
- `R15-EFFECT-RESULTS.json` **未生成**：完整 3-block/300s 第二阶段未完成；已有初步真实实验（见第 7–8 节），不得写成“实测收益为 0”。
- 现有脚本：`scripts/r14_isolated_experiment.py`（隔离计划/预检/dry-run）、`scripts/r13_effect_experiment.py`（三策略随机平衡块、阶段预算、指标、完整性/延迟汇总、批准门槛）；R15 仅做必要修正（物理成本 `orig/used`、边际压缩率、字段语义），不增加无实际回收价值的新模块。
- 下一步：Owner 决策是否接受 CONDITIONAL GO 条件并批准完整第二阶段/A–E；当前宿主 zram1 保持启用（见第 7–8 节）。


## 6. 2026-12-27 后续更新：Owner 批准与初步观测

- Owner 于 2026-12-27T15:49:55Z 批准 R15 方案，并于 2026-12-27T16:20:53Z 明确批准宿主 root 变更（Swap/ZRAM/分配器）。
- 已尝试通过终端运行只读 per-CPU swap cache 诊断和可逆 zram1 变更脚本；终端等待 sudo 密码超时，当时未修改宿主 Swap/ZRAM/内核配置；后续改用 pkexec 完成 root 变更（见第 7 节）。
- 小规模非 root `MADV_PAGEOUT` 观测（16/32 MiB CPU 0；8 MiB × CPU 0–11）：`VmSwap` 确认页面已换出，`zram0` `orig_data_size` 增量均为 0，磁盘 Swap 净增量为正；详见 `docs/evidence/r15/host-madv-pageout-preliminary.json`。
- 该观测不是完整 A–E 因果验证，也不是第二阶段 64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch 的随机平衡块实验；per-CPU swap cache 与 `swap_avail_head` 尚未读取；宿主 PSI some avg10 在会话中约 2.9%–17.1% 波动。
- 后续：通过 pkexec polkit 认证执行 root 脚本，新增 zram1（见第 7 节）；不再依赖 sudo 密码。


## 7. 2026-12-27 后续：zram1 验证与 swap_avail_head 顺序异常

- 已通过 Owner 授权的 root 变更新增 `/dev/zram1`（1 GiB、zstd、priority 200、mem_limit 初始 256 MiB，后调为 512 MiB），未修改现有 zram0/磁盘 Swap。
- 12 个 CPU 的 8 MiB `MADV_PAGEOUT` 测试全部进入 zram1（zram1 `orig_data_size` 增量约 7.8–9.3 MB/CPU；zram0 增量 0；磁盘 Swap 净增量约 0 或略负）；详见 `docs/evidence/r15/host-zram1-preliminary.json`。
- root gdb 读取 `swap_avail_head` 顺序为 zram1(-200) → swapfile2(0) → zram0(-100) → swapfile(0)，而 `swap_active_head` 为 zram1(-200) → zram0(-100) → swapfile(0) → swapfile2(0)；`swap_avail_head` 未按 `avail_list.prio` 排序，zram0 排在 swapfile2 之后；详见 `docs/evidence/r15/host-swap-avail-head.json`。
- 该观察提示 slow path 的 `swap_avail_head` 顺序是关键因素，R14 的 per-CPU cache 假设需要修正/补充；per-CPU cache 内存未能通过 `/proc/kcore` 读取（vmalloc 地址不可访问），需要 tracing 或进一步验证。
- 完整 A–E 因果验证与第二阶段 3-block/300s 随机平衡块实验仍未完成；`R15-EFFECT-RESULTS.json` 仍未生成。


## 8. 2026-12-28 更新：第二阶段初步结果

- 非冷匿名页 fixture：1 block、30s、stage 1；control/file/anon 三臂 valid；anon 臂 requested/accepted 16,777,216 B，`anon_drop=0`、`file_drop=16,777,216 B`；外部 probe 生成器污染 zram 指标；详见 `docs/evidence/r15/phase2-preliminary.json`。
- 冷匿名页 fixture（`R15_COLD_ANON=1`）：第一次 run control/file invalid、anon valid（`anon_drop=26,578,944 B`、`file_drop=7,127,040 B`）；第二次 run control valid、anon valid、file invalid（`pswpout_rate_ok`），anon 臂 requested/accepted 33,554,432 B，`anon_drop=24,809,472 B`、`file_drop=8,781,824 B`、`zram_orig_delta=25,718,784 B`、`zram_used_delta=192,512 B`、`disk_swap_used_delta=0`、verify ok；详见 `docs/evidence/r15/phase2-cold-anon-preliminary1.json` 与 `phase2-cold-anon-preliminary2.json`。
- 结论：冷匿名页 + root 级高优先级 zram1 下 anon 臂显示初步回收能力；非冷 anon fixture 下回收 file 而非 anon。完整 3-block/300s、代表性压缩率数据、16 GiB 级代表性工作负载、A–E 与 per-CPU tracing 未完成；`R15-EFFECT-RESULTS.json` 未生成。
- 当前判定：**CONDITIONAL GO（初步，限定范围）**；条件见 `docs/R15-TECHNICAL-DECISION.md` 第 3 节。


## 9. 2026-12-28 R15-FINAL 收尾：代表性 fixture、预检失败与根因状态

- 代表性 fixture 已实现：`high/medium/low/mixed` 数据分布、`none/madv-cold/natural-age` 冷页模式、`active_fraction` 活跃/冷混合工作集、`fixture_seed`；人工 `MADV_COLD` 与自然老化在 `READY`/meta 中区分；`VERIFY` 保留完整性校验；`--max-attempts` 默认 1，不自动重试。
- 正式第二阶段未执行：只读 preflight 失败（`pswpout_rate_ok`、`cold_evidence_none`、`zram_full`），详见 `docs/evidence/r15/preflight-formal-phase2.json`；未放宽安全门，未运行真实回收实验，`R15-EFFECT-RESULTS.json` 未生成。
- 根因状态：`ROOT CAUSE UNCONFIRMED`；`docs/R15-ROOT-CAUSE-AUDIT.md` 记录 `swap_avail_head` 读取方法、`pahole` 结构偏移核对、未持锁与 per-CPU vmalloc 读取失败；本轮未执行新的 root 操作。
- 当前 zram1 生命周期与恢复方案见 `docs/R15-ZRAM1-LIFECYCLE.md`；产品化仅设计，不启用，见 `docs/R15-PRODUCTIZATION-FEASIBILITY.md`。
