# R14 产品级可行性决策（F 线；R15 修正版）

> **历史归档说明**：本文档记录 R14–R16 时点的探索与环境前置条件；这些旧前置条件已按 Owner 指示废弃，不再阻塞当前验证。当前验证采用当前真实主机受控模式，见 `docs/R19-C-EFFECT-EXPERIMENT.md` 与 `docs/R20-ANON-ZRAM.md`。


日期：2026-12-27（UTC）
范围：基于 A–E 线证据形成明确技术决策；不修改宿主 Swap/ZRAM，不执行真实 PAGEOUT，不发布、不合并、不转 Ready。

> R15 修正说明：本文件修正 R14 的目标口径、物理成本口径、冷容量语义和结论范围：
> 1. 当前占用口径为 `MemTotal 15.44 GiB - MemAvailable 2.02 GiB = 13.42 GiB`；达到 8–9 GiB 需要 **4.42–5.42 GiB** 净收益，不再使用 7–8 GiB。
> 2. 原始 **GB** 与 **GiB** 必须区分：8–9 GB（十进制）= 7.45–8.38 GiB；从 13.42 GiB 需要 **5.04–5.97 GiB** 净收益。
> 3. ZRAM 物理成本优先使用 `orig_data_size / mem_used_total`（本机 `orig/used=3.3839`），并记录新增页面的边际压缩率 `Δorig/Δused`（以及 `Δorig/Δcompr`）。
> 4. 安全策略允许候选为 0，**不等于实际冷页容量为 0**；实际冷页容量 **NOT MEASURED**。
> 5. `active_anon`/`inactive_anon` 不是严格的工作集边界。
> 6. 未运行真实实验，必须标记 **NOT RUN / BLOCKED**，不得写成“实测收益为 0”。
> 7. 当前无特权路线不可行，**不等于所有 Linux 技术路线均不可行**；R15 总体判定为 **BLOCKED**（无独立实验环境），不能形成 GO/CONDITIONAL GO/NO-GO 的实验结论。

## 1. 决策摘要

**R14 结论（限定范围）：当前宿主、当前权限、当前工作负载下，无特权 ZRAM-only 路线 NO-GO；安全策略允许冷候选为 0；实际冷页容量 NOT MEASURED；真实实验 NOT RUN / BLOCKED。R15 总体判定：BLOCKED（独立实验环境未获授权/不可用），不能形成 GO/CONDITIONAL GO/NO-GO 的实验结论。**

| 问题 | 结论 |
|---|---|
| ZRAM 未接收新增匿名页的根因是否已证实？ | **未完全证实**。源码机制 + 本机观测证明 fast path 绕过优先级、新增 swap-out 实际进入磁盘；per-CPU 缓存是最强解释，但未直接读取缓存，未证明缓存为何指向 `swapfile2`、slow path 是否调用、`zram0` 是否在 `swap_avail_head`、slow path 是否失败。 |
| 是否存在不修改宿主系统配置的解决方案？ | **当前宿主上没有**。没有应用级安全接口能强制 ZRAM-only；`memory.reclaim`/`swappiness`/`memory.swap.max`/`madvise` 都不选择后端。唯一不修改宿主配置的路径是独立 VM，但当前宿主隔离环境 BLOCKED，且需 Owner 批准资源。 |
| 当前机器真正可低代价回收的容量是多少？ | **安全策略允许候选：0；实际冷页容量：NOT MEASURED（未知）**。`app.slice` 冷候选 0；`inactive_anon` 1.127 GiB 不是冷页；理论毛/净上限 `app.slice` 1.127/0.794 GiB、全局 2.31/1.629 GiB，均未证明、不可当作实测。 |
| 正常 ZRAM 后端环境中理论上/实测上能节省多少？ | **实测：NOT RUN / BLOCKED（未运行真实实验，无实测收益数据）**；**理论**（`orig/used=3.3839`）：`app.slice` 净上限 0.794 GiB、全局净上限 1.629 GiB；若全部 5.60 GiB anon 都冷且进 zram，净 3.948 GiB。均为条件上限，不是实测。 |
| 是否存在足以接近原始目标的技术路线？ | **当前宿主/当前权限/当前工作负载/当前无特权 ZRAM-only 路线：没有**。8–9 GiB 目标需 4.42–5.42 GiB 净收益；即使全部 anon 冷且 ZRAM-only 净 3.948 GiB，仍低于 4.42 GiB。**但当前路线不可行不等于所有 Linux 技术路线均不可行**；独立 VM、不同 Swap 配置、内核补丁、不同工作负载等尚未验证。 |
| 下一步需要 Owner 批准什么？ | 批准隔离 VM 资源与 stage 1 真实实验；或单独批准宿主 Swap/ZRAM 配置/分配器变更（root，R14 红线禁止本轮执行）；或批准产品范围调整。 |
| 没有可行路线时的技术上限？ | 当前宿主无特权 ZRAM-only 路线技术上限：安全策略允许候选 0；理论净上限全局 1.629 GiB；全部 anon 冷且 ZRAM-only 净 3.948 GiB，低于 4.42–5.42 GiB 目标。R15 总体判定 BLOCKED；停止无效研发，继续暂停发布。 |

## 2. 三场景容量模型

### 场景 A：当前宿主、当前配置（无特权）

- 当前 Swap：`/dev/zram0` prio 100（15.44 GiB，used 1.017 GiB，orig 0.989 GiB，compr 0.286 GiB，`orig/used=3.3839`，`orig/compr=3.4581`，`mem_limit` 不可读但 `mm_stat limit=0`，`failed_reads/writes=0`）；`/swap/swapfile` prio 0（15.44 GiB，used 0.984 GiB）；`/swap/swapfile2` prio 0（32.00 GiB，used 27.85 GiB）。
- 观测：R14 5×2 s 窗口中 `pswpout` 在窗口 1/2/5 为 1,653–15,492 页/s（窗口 3/4 无 swap-out），`zram0` Δ0，磁盘 swap 与 `app.slice` `memory.swap.current` 同向增长（窗口 5：+69.86 MB/+72.29 MB；窗口 1：+2.22 MB/+2.11 MB；窗口 2：+0.76 MB/+0.71 MB）；R13 同样 `zram0` Δ0、磁盘 swap 增长。新增 swap-out 实际进入磁盘。
- 冷容量：`app.slice` `anon=2.832 GiB`、`active_anon_max=2.023 GiB`（LRU 统计，不是严格工作集边界）、`inactive_anon` 最新 1.127 GiB（窗口 1.073–1.949 GiB）、`swapcached=1.559 GiB`（单独报告）、`swap.current=14.79 GiB`；refault 最高 7,552 页/s、activate 最高 5,677 页/s、PSI 最高 8.31%；证据判定 `none/high_refault`，安全策略允许 `cold_candidate=0`、`candidate_allowed=0`、`unclassified_anon=0.809 GiB`；**实际冷页容量 NOT MEASURED**。
- 全局：`MemTotal=15.44 GiB`、`MemAvailable=2.02 GiB`（R15 基线；fresh preflight 动态约 2.78–3.06 GiB）、`AnonPages=5.604 GiB`、`Active(anon)=3.57 GiB`、`Inactive(anon)=2.31 GiB`、`Cached=2.11 GiB`（含 `Shmem=0.26 GiB`）、`Inactive(file)=1.52 GiB`、`SwapCached=3.63 GiB`、`SwapTotal/SwapFree=62.88/34.29 GiB`。
- 目标口径：当前占用 `15.44 - 2.02 = 13.42 GiB`；到 8–9 GiB 需 **4.42–5.42 GiB** 净收益；若原目标为 8–9 GB（十进制，7.45–8.38 GiB），需 **5.04–5.97 GiB** 净收益。
- 容量结论：安全策略允许候选 **0**；实际冷页容量 **NOT MEASURED**；理论毛/净上限 `app.slice` 1.127/0.794 GiB、全局 2.31/1.629 GiB（未证明）；1 GiB 净需候选 1.419 GiB（50% 冷需 inactive 2.839 GiB，当前全局 2.31 GiB 不足）；2 GiB 净需候选 2.839 GiB（50% 冷需 inactive 5.678 GiB，超过总 anon 5.60 GiB）；4/6 GiB 不可能。即使 100% 冷，1 GiB 净需 inactive 1.419 GiB（全局 2.31 GiB 理论够但证据 `none/high_refault`），2 GiB 需 2.839 GiB（不够），4/6 GiB 不可能。
- 结论：**当前宿主无特权 ZRAM-only 路线 NO-GO**（限定范围）。不修改宿主 Swap 配置/分配器就无法保证新增匿名页进入 zram0；安全策略允许候选 0；即使全部 anon 冷，理论净 3.948 GiB 仍低于 4.42 GiB 目标。**这不等于所有 Linux 技术路线均不可行。**

### 场景 B：正常 ZRAM 后端环境（假设 ZRAM-only 或 ZRAM 优先且新增匿名页进入 zram0）

- 前提：宿主/VM 的 Swap 配置使新增匿名页实际进入 zram0；当前宿主不满足，需独立 VM 或宿主配置变更。
- 理论模型（不是实测）：候选 `C` 为真正冷且可换出的匿名页；zram 物理成本比 `r = orig_data_size / mem_used_total = 3.3839`；压缩后物理占用 `C/r`；净物理释放 `C × (1 - 1/r) = 0.7045 C`。`orig/compr=3.4581` 仅作压缩比参考。新增页面的边际压缩率记录为 `Δorig/Δused` 与 `Δorig/Δcompr`；不能用历史平均 ratio 代替边际 ratio。
- 当前 `app.slice` 理论上限：若最新 `inactive_anon` 1.127 GiB 全部为冷页，毛 1.127 GiB、压缩成本 0.333 GiB、净 0.794 GiB；但当前证据 `none/high_refault`，安全策略允许候选 0，实际冷页容量未测量。
- 当前全局理论上限：若 `Inactive(anon)` 2.31 GiB 全部为冷页，毛 2.31 GiB、压缩成本 0.683 GiB、净 1.629 GiB；未证明，不能当作实测。
- 若全部 `AnonPages` 5.60 GiB 都冷且全部进入 zram：毛 5.60 GiB、压缩成本 1.656 GiB、净 3.948 GiB。这是“所有匿名页都冷”的极端上界，不是当前证据允许的候选；仍低于 4.42–5.42 GiB 目标。
- 1/2/4/6 GiB 净目标所需候选（`r=3.3839`）：

| 目标净释放 | 所需候选 C | 50% 冷所需 inactive | 100% 冷所需 inactive | 当前全局 Inactive(anon) 2.31 GiB |
|---:|---:|---:|---:|---|
| 1 GiB | 1.419 GiB | 2.839 GiB | 1.419 GiB | 50% 不足；100% 理论够但证据不通过 |
| 2 GiB | 2.839 GiB | 5.678 GiB | 2.839 GiB | 不足（50% 超过总 anon 5.60 GiB；100% 也不足） |
| 4 GiB | 5.678 GiB | 11.356 GiB | 5.678 GiB | 不可能（超过总 anon） |
| 6 GiB | 8.517 GiB | 17.034 GiB | 8.517 GiB | 不可能（超过总 anon） |

- 结论：即使 ZRAM-only 且所有 inactive 都冷，当前全局净上限 1.629 GiB；即使所有 anon 都冷，净上限 3.948 GiB；仍低于 4.42–5.42 GiB 目标。**正常 ZRAM 后端环境也不能让当前工作负载达到原始目标**；真实可回收量必须由独立 VM 实验测量，当前 NOT RUN / BLOCKED，不能编造。

### 场景 C：最宽松上界（仅用于说明，不是容量模型）

- 假设全部 `AnonPages` 5.60 GiB 都是冷页且全部进入 zram：净 3.948 GiB。
- 再假设全部 `Cached` 2.11 GiB 都可释放（忽略 `Cached` 包含 `Shmem` 0.26 GiB 的重叠、忽略缓存破坏和文件页不是匿名页）：最宽松上界 3.948 + 2.11 = **6.056 GiB**。
- 若只算可回收 file cache（`Cached - Shmem ≈ 1.85 GiB`）：上界约 5.793 GiB。
- 当前 8–9 GiB 目标需 4.42–5.42 GiB 净收益；ZRAM-only 匿名页路线即使全部 anon 冷也只有 3.948 GiB，低于 4.42 GiB。把全部 `Cached` 也算进去的 6.056 GiB 不是匿名页 ZRAM 路线，且忽略缓存损失/Shmem 重叠，不能作为产品收益主张。**其他 Linux 技术路线（不同 Swap 配置、内核补丁、不同工作负载、文件缓存/产品范围调整）尚未验证，不能推断全部不可行。**

## 3. 系统配置与产品要求结论

### 3.1 系统配置

- 当前宿主没有应用级安全接口选择 Swap 后端；`swapon`/`swapoff`/优先级、zram sysfs、`zswap`、`vm.swappiness` 均需 root 或并非后端选择；`memory.reclaim` 的 `swappiness` 只平衡 anon/file；`memory.swap.max` 只限总量；`madvise` 不选后端。
- 要让新增匿名页进入 zram0，必须改变宿主 Swap 配置/分配器（root）或使用独立内核 VM；当前隔离环境 BLOCKED（无 qemu/libvirt/可访问容器运行时/其他 VM 运行时/已有镜像，`MemAvailable` 约 2.02 GiB 基线、fresh preflight 约 2.78–3.06 GiB < 8 GiB）。
- 不建议在当前高内存压力宿主上修改 Swap 配置或启动 VM；R14/R15 红线禁止本轮执行。任何宿主配置变更需 Owner 单独明确批准，且不能把 `swappiness=200` 宣传为 ZRAM-only。

### 3.2 产品要求

- 当前产品只能提供：只读 Swap 后端诊断、冷匿名页证据评估（fail-closed）、安全门、实验计划/预检/确定性测试；默认 gate 关闭，不接 GUI/自动规则。
- 不能宣称“一键释放 8 GB”、不能把 `swappiness=200` 宣传为 ZRAM-only、不能把 scope anon 下降记为整机净收益、不能把压缩前数据量当作物理节省、不能把内核自然回收归因于软件、不能把所有匿名页视为冷页、不能把安全策略允许候选 0 当作实际冷页容量 0、不能把未运行实验写成实测收益 0。
- 若产品目标是 8–9 GiB（或 8–9 GB 十进制），当前工作负载和权限下当前无特权 ZRAM-only 路线不可达；需要 Owner 决定是否调整产品范围（例如接受诊断/文件缓存/部分收益，或改变工作负载/目标），而不是继续增加模块或降低验收标准。

## 4. 明确技术决策

1. **当前宿主无特权 ZRAM-only 路线：NO-GO（限定范围）**。源码机制和本机观测证明新增 swap-out 进入磁盘；没有应用级接口强制 zram0；不修改宿主配置无法改变。
2. **安全策略允许冷匿名页候选：0；实际冷页容量：NOT MEASURED**。`app.slice` 证据 `none/high_refault`；理论毛/净上限 `app.slice` 1.127/0.794 GiB、全局 2.31/1.629 GiB，均未证明、不可当作实测。
3. **原始目标：当前无特权 ZRAM-only 路线不可达（限定范围）**。当前占用 13.42 GiB；8–9 GiB 目标需 4.42–5.42 GiB；8–9 GB 十进制目标需 5.04–5.97 GiB；即使全部 anon 冷且 ZRAM-only 净 3.948 GiB，仍低于 4.42 GiB。**不等于所有 Linux 技术路线均不可行。**
4. **根因状态：未完全证实**。per-CPU 缓存是源码支持的最强解释，不是已证实根因；需要独立 VM 中控制 Swap 激活顺序 + 内核 tracing 才能闭合。
5. **R15 总体判定：BLOCKED**。当前没有已获授权、资源充足的独立 Linux 实验环境；真实实验 NOT RUN；不能形成 GO/CONDITIONAL GO/NO-GO 的实验结论。
6. **停止无效研发**：不再增加新模块、重复报告或降低验收标准；保留现有只读诊断、安全门、实验代码与确定性测试；继续暂停发布（不转 Ready、不合并、不 tag、不 Release、不关闭旧 PR、不删除分支）。
7. **下一步仅由 Owner 决策**：
   - 批准隔离 VM 资源（2 vCPU / 2–4 GiB RAM / 512 MiB–1 GiB ZRAM / 1 GiB disk swap / 独立内核，内核版本与配置尽量接近目标系统）并批准 stage 1 真实实验（64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch，3 blocks，control/file/anon 随机平衡，停止条件见 `docs/R14-ISOLATED-EXPERIMENT.md` 与 `docs/R15-SWAP-CAUSAL-VALIDATION.md`）；
   - 或单独批准宿主 Swap/ZRAM 配置/分配器变更（root；R14/R15 红线禁止本轮执行；当前宿主内存压力高，不建议）；
   - 或批准产品范围调整（接受诊断/文件缓存/部分收益，放弃 8–9 GiB/GB 目标）。

## 5. 逐条回答 7 问

### 问题 1：ZRAM 未接收新增匿名页的根因是否已证实？

**未完全证实。** 已证实的是：v7.2.15 `mm/swapfile.c` 的 `swap_alloc_fast()` 只读 per-CPU `percpu_swap_cluster.si/offset`，不检查 `si->prio`、不遍历 `swap_avail_head`；只有 fast path 失败才走 `swap_alloc_slow()` 按优先级 plist 轮转；`alloc_swap_scan_cluster()` 会把成功设备写回 per-CPU 缓存。本机 R14/R13 观测到 `pswpout` 为正、`zram0` 的 `orig/compr/used` 与 `/proc/swaps` 使用量 Δ0、磁盘 swap 与 `app.slice` `memory.swap.current` 同步增长。**per-CPU 缓存是源码支持的最强解释，但不是已证实根因**：未直接读取内核缓存，未证明缓存为何指向 `swapfile2`，未证明 slow path 是否被调用、`zram0` 是否在 `swap_avail_head` 上、slow path 对 zram0 是否失败。需要独立 VM 中控制 Swap 激活顺序并用内核 tracing 验证。

### 问题 2：是否存在不修改宿主系统配置的解决方案？

**当前宿主上没有。** 没有面向普通应用的安全接口可以强制新增匿名页进入 zram0：`swapon`/`swapoff`/优先级、zram sysfs、`zswap`、`vm.swappiness` 均需 root 或并非后端选择；`memory.reclaim` 的 `swappiness` 只平衡 anon/file；`memory.swap.max` 只限总量；`madvise` 不选后端。不修改宿主 Swap 配置/分配器，就无法保证 ZRAM-only。唯一不修改宿主配置的路径是独立内核 VM，但当前宿主隔离环境 BLOCKED（无 qemu/libvirt/可访问容器运行时/其他 VM 运行时/已有镜像，`MemAvailable` 约 2.02 GiB 基线、fresh preflight 约 2.78–3.06 GiB < 8 GiB），且需 Owner 批准资源。

### 问题 3：当前机器真正可低代价回收的容量是多少？

**安全策略允许候选：0；实际冷页容量：NOT MEASURED（未知）。** `app.slice` 3×1 s 采样：`resident_anon=2.832 GiB`、`active_anon_max=2.023 GiB`（LRU 统计，不是严格工作集边界）、`inactive_anon` 最新 1.127 GiB（窗口 1.073–1.949 GiB）、`swapcached=1.559 GiB`（单独报告，不加入 anon）、`unclassified_anon=0.809 GiB`；refault 最高 7,552 页/s、activate 最高 5,677 页/s、PSI 最高 8.31%，判定 `none/high_refault`，`cold_candidate=0`、`candidate_allowed=0`。全局 `AnonPages=5.60 GiB`、`Active(anon)=3.57 GiB`、`Inactive(anon)=2.31 GiB`、`SwapCached=3.63 GiB`。理论毛/净上限 `app.slice` 1.127/0.794 GiB、全局 2.31/1.629 GiB，但均未证明、不可当作实测。没有合法无特权逐页冷度 oracle（MGLRU 无 stats；DAMON/page_idle root-only；pagemap PFN 受限；mincore/process_vm_readv 仅自有/可访问内存）。

### 问题 4：在正常 ZRAM 后端环境中，理论上和实测上分别能节省多少物理内存？

**实测：NOT RUN / BLOCKED（未运行真实实验，无实测收益数据）。** 当前宿主不是 ZRAM-only 环境，真实匿名页换出实验未运行（隔离环境 BLOCKED，R13 预检不通过），安全策略允许候选 0；不能编造实测收益，也不能把未运行写成“实测收益为 0”。**理论**：按当前 zram 物理成本比 `orig/used=3.3839`，净释放 `C × (1 - 1/r) = 0.7045 C`；当前 `app.slice` 理论净上限 0.794 GiB（毛 1.127 GiB），全局理论净上限 1.629 GiB（毛 2.31 GiB）；若全部 `AnonPages` 5.60 GiB 都冷且全部进入 zram，净 3.948 GiB。以上都是条件上限，不是实测；正常 ZRAM 后端环境中的真实可回收量必须由独立 VM 实验测量。

### 问题 5：是否存在足以接近用户原始目标的技术路线？

**当前宿主、当前权限、当前工作负载、当前无特权 ZRAM-only 路线：没有；但当前路线不可行不等于所有 Linux 技术路线均不可行。** 当前占用 13.42 GiB；到 8–9 GiB 需要 4.42–5.42 GiB 净收益；若原目标为 8–9 GB（十进制，7.45–8.38 GiB），需要 5.04–5.97 GiB。安全策略允许候选 0；理论全局净上限 1.629 GiB；即使全部 anon 5.60 GiB 都冷且 ZRAM-only，净 3.948 GiB，仍低于 4.42 GiB。即使再忽略 `Cached` 包含 `Shmem` 0.26 GiB 的重叠、把全部 `Cached` 2.11 GiB 都当作可释放，最宽松上界也只有 6.056 GiB（按可回收 file cache 约 5.793 GiB），但这不是匿名页 ZRAM 路线，且忽略缓存损失/Shmem 重叠。独立 VM、不同 Swap 配置、内核补丁、不同工作负载等路线尚未验证，不能推断全部 Linux 技术路线不可行；要接近目标必须改变工作负载/增加可压缩匿名页/改变目标，或调整产品范围。

### 问题 6：下一步需要 Owner 批准的具体实验或配置操作是什么？

1. **批准隔离 VM 资源**：2 vCPU、2–4 GiB RAM、512 MiB–1 GiB ZRAM、1 GiB 磁盘 swap、独立内核（内核版本与配置尽量接近目标系统 `7.2.15-1-omarchy`）；宿主需 `MemAvailable ≥ 8 GiB`、磁盘可用 ≥ 10 GiB、KVM + `qemu-system-x86_64` 或已有独立内核 VM 运行时、已有 VM 镜像（不下载大型镜像）。当前宿主 BLOCKED，需提供/分配环境。
2. **批准 stage 1 真实匿名页换出实验**：64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch，3 blocks，`control`/`file`/`anon` 随机平衡，0/immediate/30/60/300 s 采样，完整性重读与持续收益分离，停止条件见 `docs/R15-SWAP-CAUSAL-VALIDATION.md`；stage 2/3 仅在上一阶段通过且资源充足时升级。
3. **如要修改宿主 Swap/ZRAM 配置/优先级/分配器（root）**：需单独明确批准；R14/R15 红线禁止本轮执行；当前宿主内存压力高，不建议。不得使用 sudo 密码或在本轮执行。
4. **或批准产品范围调整**：接受只读诊断/文件缓存/部分收益，放弃 8–9 GiB/GB 目标；不继续增加模块或降低验收标准。

### 问题 7：如果没有可行路线，明确说明技术上限，不继续无效研发。

**技术上限（限定当前宿主/当前权限/当前工作负载/当前无特权 ZRAM-only 路线）**：当前宿主无特权 ZRAM-only 路线 NO-GO；安全策略允许冷候选 0；实际冷页容量 NOT MEASURED；理论净上限 `app.slice` 0.794 GiB、全局 1.629 GiB；即使全部 anon 5.60 GiB 都冷且 ZRAM-only，净 3.948 GiB，低于 4.42–5.42 GiB 目标；最宽松上界（再加全部 Cached 2.11 GiB）6.056 GiB 不是匿名页 ZRAM 路线。**R15 总体判定 BLOCKED（无独立实验环境，真实实验 NOT RUN；不能形成 GO/CONDITIONAL GO/NO-GO 实验结论）。停止无效研发**：不再增加新模块、重复报告或降低验收标准；保留现有只读诊断、安全门、实验代码与确定性测试；继续暂停发布（不转 Ready、不合并、不 tag、不 Release、不关闭旧 PR、不删除分支）；等待 Owner 批准隔离 VM 实验或配置/产品范围变更。

## 6. 交付物与验证

- 文档：`docs/R14-SWAP-ROOT-CAUSE.md`、`docs/R14-COLD-CAPACITY.md`、`docs/R14-ISOLATED-EXPERIMENT.md`、`docs/R14-FEASIBILITY-DECISION.md`。
- 代码/脚本：`native/swap_backend.h/.c`、`native/cold_anon.h/.c`、`native/anon_reclaim.h/.c`、`native/reclaim_planner.h/.c`、`native/scheduler.h/.c`、`scripts/r13_swap_diagnosis.py`、`scripts/r13_effect_experiment.py`、`scripts/r14_cold_capacity.py`、`scripts/r14_isolated_experiment.py`。
- 测试：`tests/test_r13_swap_backend.py`、`tests/test_r13_anon_safety.py`、`tests/test_r13_reclaim_planner.py`、`tests/test_r12_anon_reclaim.py`、`tests/test_r14_cold_capacity.py`、`tests/test_r14_isolated_experiment.py`、`tests/test_r13_experiment_plan.py` 等。
- 证据：`docs/evidence/r14/swap-backend-root-cause.json`、`docs/evidence/r14/cold-capacity.json`、`docs/evidence/r14/isolated-preflight.json`、`docs/evidence/r15/environment-preflight.json`、`docs/evidence/r15/cold-capacity-recheck.json`、`docs/evidence/r15/swap-backend-recheck.json`。
- R14 构建产物（历史）：`build/memreduct_zamak-6d75251bbfa6110cd65cbf64313fc83121c0f101681cab1e0026fe9865b01017`；R15 修正后的构建产物见 `docs/R15-TECHNICAL-DECISION.md` 与 `docs/evidence/r15/build-sha256.json`。SHA-256：`c39e3b0b3b9d9ca8285c8366b2f05fdfba320f4d2819474e8014246ae256e042`；大小 2,481,592 B；native fingerprint `d5987ad9c1a1ae5b`；详见 `docs/evidence/r14/build-sha256.json`。全量测试：1394 tests OK（skipped=6, expected failures=1）；`verify_project.py` PASS。
- 发布状态：继续暂停；不转 Ready、不合并、不 tag、不 Release、不关闭旧 PR、不删除分支；已安装 production-release 哈希不变。
