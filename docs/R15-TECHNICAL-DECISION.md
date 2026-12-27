# R15 核心回收技术路线最终判定

日期：2026-12-27（UTC）；2026-12-28 更新
状态：**CONDITIONAL GO（初步，限定范围；需 root 级高优先级 zram + 冷匿名页；完整 3-block/300s 与代表性工作负载未完成；`R15-EFFECT-RESULTS.json` 未生成）**

## 1. 最终判定

**R15 总体判定：CONDITIONAL GO（初步，限定范围）。**

- 2026-12-27 Owner 批准 R15 方案并明确批准宿主 root 变更；已通过 pkexec 在本机新增 `/dev/zram1`（1 GiB、zstd、priority 200；mem_limit 初始 256 MiB，后调为 512 MiB），未修改现有 zram0/磁盘 Swap。
- 第一阶段（宿主初步，不是完整 A–E）：12 个 CPU 的 8 MiB `MADV_PAGEOUT` 全部进入 zram1；zram0 增量 0；磁盘 Swap 净增量约 0 或略负。root gdb 读取 `swap_avail_head` 顺序为 zram1(-200) → swapfile2(0) → zram0(-100) → swapfile(0)，未按 `avail_list.prio` 排序；`swap_active_head` 正常排序。per-CPU `percpu_swap_cluster` 未能读取（vmalloc 地址不可访问），因此不能把 per-CPU cache 写成已证实根因。
- 第二阶段初步（1 block、30s、stage 1 小容量 64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch；不是完整 3-block/300s）：
  - 非冷匿名页 fixture（`R15_COLD_ANON` 未启用）：control/file/anon 三臂 valid；anon 臂 requested/accepted 16,777,216 B，但 `anon_drop=0`、`file_drop=16,777,216 B`；`status ok` 不代表 anon 回收成功。该 run 有外部 probe 生成器污染 zram 指标（`zram_orig_delta=4,071,424 B` 来自 probe，不是 reclaim 效果）；scope anon/file 指标仍有效。详见 `docs/evidence/r15/phase2-preliminary.json`。
  - 冷匿名页 fixture（`R15_COLD_ANON=1`，fixture 对 anon buffer 调用 `MADV_COLD`）：第二次 run 中 control valid、anon valid、file invalid（`pswpout_rate_ok`）；anon 臂 requested/accepted 33,554,432 B，`anon_drop=24,809,472 B`、`file_drop=8,781,824 B`、`zram_orig_delta=25,718,784 B`、`zram_used_delta=192,512 B`、`disk_swap_used_delta=0`、verify ok；adjusted immediate `scope_anon_delta=-24,809,472 B`、`scope_file_delta=-8,781,824 B`。第一次 run 中 control/file invalid、anon valid（`anon_drop=26,578,944 B`、`file_drop=7,127,040 B`）。详见 `docs/evidence/r15/phase2-cold-anon-preliminary1.json` 与 `phase2-cold-anon-preliminary2.json`。
- 结论：R14 anon 回收机制在“冷匿名页 + root 级高优先级 zram1”条件下显示初步回收能力；在 active/非冷 anon fixture 下未回收 anon（回收了 file）。因此只能给出 **CONDITIONAL GO（初步）**，不能给出 GO；完整 3-block/300s、代表性数据压缩率、16 GiB 级代表性工作负载、A–E 因果验证与 per-CPU cache/tracing 均未完成。`R15-EFFECT-RESULTS.json` 未生成。
- 当前宿主无特权 ZRAM-only 路线仍为 **NO-GO（限定范围）**；当前路线不可行不等于所有 Linux 技术路线不可行。

## 2. R14 结论修正

### 2.1 目标口径：GB 与 GiB 必须区分

- 当前基线：`MemTotal=15.44 GiB`、`MemAvailable=2.02 GiB`，按现有占用口径为 **13.42 GiB**（`15.44 - 2.02`）。
- 若目标为 **8–9 GiB**：需要净收益 **4.42–5.42 GiB**（`13.42 - 9` 到 `13.42 - 8`）。
- 若原始目标为 **8–9 GB（十进制）**：8 GB = 7.45 GiB、9 GB = 8.38 GiB；从 13.42 GiB 需要净收益 **5.04–5.97 GiB**。
- **不得直接套用 7–8 GiB**；R14 文档中的 7–8 GiB 已修正为上述口径。
- fresh preflight 的 `MemAvailable` 是动态值（约 2.78–3.06 GiB）；目标算术使用 Owner 提供的基线 2.02 GiB / 13.42 GiB，不随瞬时值改变。

### 2.2 ZRAM 物理成本与边际压缩率

- ZRAM 物理成本优先使用 `orig_data_size / mem_used_total`（本机 `orig/used=3.3839`），不再用 `orig/compr` 作为物理成本；`orig/compr=3.4581` 仅作压缩比参考。
- 净物理释放公式：`C × (1 - 1/r)`，其中 `r = orig/used = 3.3839`，`1 - 1/r = 0.7045`。
- 新增页面的边际压缩率记录为 `Δorig/Δused`（物理成本口径）和 `Δorig/Δcompr`（压缩口径）；没有正增量时记录为 0/不可用，不能用历史平均 ratio 代替边际 ratio。
- 代码已增加 `zram_marginal_ratio_orig_to_used`、`zram_marginal_ratio_orig_to_compr`，并将容量模型的物理成本比改为 `orig/used`。

### 2.3 冷容量语义

- **安全策略允许的冷候选为 0，不等于实际冷页容量为 0。** R14 `app.slice` 证据 `none/high_refault`，`cold_candidate=0`、`candidate_allowed=0` 是 fail-closed 的安全策略结果；**实际冷页容量 NOT MEASURED（未知）**。
- `active_anon`/`inactive_anon` 是 LRU 统计，**不是严格的工作集边界**；`active_anon_max` 只是窗口最大值，不是严格工作集下界；`unclassified_anon` 也不是严格分类。
- 理论毛/净上限（`orig/used=3.3839`，不是实测）：
  - `app.slice`：毛 1.127 GiB，压缩成本 0.333 GiB，净 0.794 GiB；
  - 全局 `Inactive(anon)`：毛 2.31 GiB，压缩成本 0.683 GiB，净 1.629 GiB；
  - 全部 `AnonPages` 5.60 GiB 都冷且进入 zram：毛 5.60 GiB，压缩成本 1.656 GiB，净 3.948 GiB。
- 即使全部 anon 都冷且 ZRAM-only，理论净 3.948 GiB 仍低于 8–9 GiB 目标所需的 4.42–5.42 GiB；这是条件上限，不是实测。其他路线（不同 Swap 配置、内核补丁、不同工作负载、文件缓存/产品范围调整）尚未验证，不能推断全部 Linux 技术路线不可行。

### 2.4 未运行实验的标记

- 完整真实实验（A–E 因果验证、3-block/300s 第二阶段、16 GiB 级代表性工作负载）仍 **NOT RUN**；已有初步真实实验（见第 1、8、9 节），不得写成“实测收益为 0”。`R15-EFFECT-RESULTS.json` 未生成。
- 当前可交付的是：只读诊断、安全策略候选评估、实验计划/预检/确定性测试、宿主 root 变更后的初步验证与第二阶段初步结果、资源需求与审批准备。

## 3. 技术路线判定矩阵

| 判定 | 条件 | 当前是否成立 |
|---|---|---|
| GO | 真实实验证明存在有意义的新增回收能力，可继续开发安全的一键清理集成 | 否：仅 1-block 30s 初步；完整 3-block/300s、代表性工作负载与产品集成未完成 |
| CONDITIONAL GO | 机制有效，但需要特定 Swap 配置、工作负载或系统条件；明确列出条件，等待 Owner 决策 | **是（初步）**：冷匿名页 + root 级高优先级 zram1 下 anon 臂回收 anon；条件见下 |
| NO-GO | 真实实验表明新增机制收益不足或性能代价不可接受，停止该技术路线 | 否：冷匿名页初步阳性；但当前宿主无特权 ZRAM-only 路线为 NO-GO（限定范围） |
| BLOCKED | 没有可用独立实验环境，无法执行真实实验 | 否（已有初步真实实验）；完整实验仍待 Owner 批准/资源 |

**CONDITIONAL GO 的明确条件：**

1. **Swap 后端**：需要 root 级高优先级 zram 设备（priority 高于磁盘 Swap；当前 zram1 priority 200、mem_limit 512 MiB）。当前无特权 ZRAM-only 路线不能保证新增 swap-out 进入 zram0。
2. **冷匿名页**：anon 页必须是冷/可回收的；active/非冷 anon fixture 下 anon 臂 `anon_drop=0`、`file_drop=16 MiB`，未回收 anon。
3. **数据代表性**：当前 fixture 数据高度可压缩（`zram_used_delta` 很小）；代表性可压缩/中等/低可压缩数据尚未测试，物理成本可能更高。
4. **规模与统计**：仅 64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch、1 block、30s；完整 3-block/300s 与 16 GiB 级代表性工作负载未完成。
5. **因果验证**：A–E 配置、per-CPU `percpu_swap_cluster` 读取/tracing、`swap_avail_head` 顺序异常的根因未完成；不能把当前观察写成已证实内核 bug。
6. **产品化**：root 级 zram1 是宿主配置变更，不是产品功能；安全的一键清理集成尚未实现，需 Owner 决策。

## 4. 当前可确认的限定结论

1. **当前宿主无特权 ZRAM-only 路线：NO-GO（限定范围）**。源码机制和本机观测证明新增 swap-out 进入磁盘；没有应用级接口强制 zram0；不修改宿主配置无法改变。该结论只针对当前宿主/当前权限/当前工作负载/当前无特权路线。
2. **根因未完全证实**：`swap_avail_head` 顺序异常（zram0 在 swapfile2 之后）是新增 swap-out 进入磁盘的关键因素；per-CPU 缓存尚未直接读取（vmalloc 地址不可访问），不能写成已证实根因；需要 tracing 或进一步验证。
3. **安全策略允许冷候选 0；实际冷页容量 NOT MEASURED**；理论净上限 `app.slice` 0.794 GiB、全局 1.629 GiB；全部 anon 冷且 ZRAM-only 净 3.948 GiB，低于 4.42–5.42 GiB 目标。
4. **冷匿名页 + root 级 zram1 初步阳性**：anon 臂在冷匿名页 fixture 下回收约 24–27 MiB anon（1-block 30s 初步）；非冷 anon fixture 下回收 file 而非 anon。该结果不能推广为所有工作负载或产品收益。
5. **当前路线不可行不等于所有 Linux 技术路线均不可行**；独立 VM、不同 Swap 配置、内核补丁、不同工作负载等尚未验证。

## 5. 下一步：等待 Owner 决策

1. **接受或拒绝 CONDITIONAL GO 条件**：是否继续“root 级高优先级 zram + 冷匿名页”路线；是否保留当前宿主 zram1（当前启用，mem_limit 512 MiB）。
2. **批准完整第二阶段**：stage 1 的 3 个平衡随机 block、300s 采样、control / production file-first / R14 anon；保留失败/无效样本；测试代表性不同压缩率数据；完成后生成 `R15-EFFECT-RESULTS.json`。
3. **批准第一阶段 A–E 与 tracing**：在独立 VM 或获授权的宿主 tracing 中验证 per-CPU cache、`swap_avail_head` 顺序异常与设备分配路径；不得仅凭全局占用认定函数调用路径。
4. **第三阶段扩大容量**：仅在完整第二阶段满足“新增匿名页进入预期后端、完整性通过、相对 control 有明确净收益、性能代价可接受、无异常 PSI/OOM/持续磁盘换出”且 Owner 再次批准后，使用独立 16 GiB 级环境和代表性应用工作负载验证；不得自动扩大。
5. **或批准独立实验环境资源**：2 vCPU、2–4 GiB RAM、512 MiB–1 GiB ZRAM、1 GiB 磁盘 Swap、独立内核；宿主 `MemAvailable ≥ 8 GiB`、磁盘 ≥ 10 GiB、KVM + `qemu-system-x86_64` 或已有独立内核 VM 运行时、已有 VM 镜像（不下载大型镜像）。
6. **或批准产品范围调整**：接受只读诊断/文件缓存/部分收益，放弃 8–9 GiB/GB 目标。

## 6. 本轮交付与验证

- 文档：`docs/R15-EXPERIMENT-ENVIRONMENT.md`、`docs/R15-SWAP-CAUSAL-VALIDATION.md`、`docs/R15-TECHNICAL-DECISION.md`；修正 `docs/R14-COLD-CAPACITY.md`、`docs/R14-FEASIBILITY-DECISION.md`、`docs/R14-SWAP-ROOT-CAUSE.md`、`docs/R14-ISOLATED-EXPERIMENT.md`。
- 证据：`docs/evidence/r15/environment-preflight.json`、`cold-capacity-recheck.json`、`swap-backend-recheck.json`、`host-madv-pageout-preliminary.json`、`host-zram1-preliminary.json`、`host-swap-avail-head.json`、`phase2-preliminary.json`、`phase2-cold-anon-preliminary1.json`、`phase2-cold-anon-preliminary2.json`；`docs/evidence/r14/*` 保留 R14 历史快照。
- 代码修正：`native/cold_anon.h/.c`（`active_anon_max_bytes`、`zram_ratio_orig_to_used`、策略候选/实际冷容量语义）、`native/swap_backend.h/.c`（边际压缩率字段）、`scripts/r14_cold_capacity.py`（`orig/used` 物理成本比）、`scripts/r13_swap_diagnosis.py`（边际压缩率输出）、`scripts/r13_effect_experiment.py`（边际压缩率记录、`--zram-path`、`cold_anon` meta）、`scripts/r12_anon_experiment.py`（可选 zram 路径、`R15_COLD_ANON` fixture 冷匿名页）、`tests/r12_anon_harness.c`（可选 zram 路径、`R15_PREFLIGHT_WINDOW_MS`）、相关测试。
- 未生成 `R15-EFFECT-RESULTS.json`（完整第二阶段未完成）。
- 发布状态：继续暂停；不转 Ready、不合并、不 tag、不 Release、不关闭旧 PR、不删除分支；已安装 production-release 哈希不变。
- 构建产物：`build/memreduct_zamak-6ca641d986373f8145f8dd4fdb28db8a806df08794d3c93bb1b82bcbd06f8f3e`；SHA-256：`f2f9e9147ec93f88556ac87606eea0d613329e693018456c2c0dfa43aa9eed8f`；大小 2,481,592 B；native fingerprint `8826dc3b4bc213cb`；`verify_project.py` PASS；定向测试 100 tests OK（harness/文档改动后）；全量测试 1395 tests OK（skipped=6, expected failures=1，574.635s；在 harness 改动前运行）；详见 `docs/evidence/r15/build-sha256.json`。

## 7. 2026-12-27 后续更新：Owner 批准与 root 执行状态

- Owner 于 2026-12-27T15:49:55Z 批准 R15 方案，并于 2026-12-27T16:20:53Z 明确批准宿主 root 变更（Swap/ZRAM/分配器）。
- 已尝试通过终端运行只读 per-CPU swap cache 诊断和可逆 zram1 变更脚本；终端等待 sudo 密码超时，当时未修改宿主 Swap/ZRAM/内核配置。
- 小规模非 root `MADV_PAGEOUT` 观测（16/32 MiB CPU 0；8 MiB × CPU 0–11）：`VmSwap` 确认页面已换出，`zram0` `orig_data_size` 增量均为 0，磁盘 Swap 净增量为正；详见 `docs/evidence/r15/host-madv-pageout-preliminary.json`。
- 该观测不是完整 A–E 因果验证或第二阶段回收实验；per-CPU swap cache 与 `swap_avail_head` 当时尚未读取；宿主 PSI some avg10 在会话中约 2.9%–17.1% 波动。
- 后续改用 pkexec polkit 认证完成 root 变更（见第 8 节）；不再依赖 sudo 密码。

## 8. 2026-12-27 后续：zram1 验证与 swap_avail_head 顺序异常

- 已通过 Owner 授权的 root 变更新增 `/dev/zram1`（1 GiB、zstd、priority 200、mem_limit 初始 256 MiB，后调为 512 MiB），未修改现有 zram0/磁盘 Swap。
- 12 个 CPU 的 8 MiB `MADV_PAGEOUT` 测试全部进入 zram1（zram1 `orig_data_size` 增量约 7.8–9.3 MB/CPU；zram0 增量 0；磁盘 Swap 净增量约 0 或略负）；详见 `docs/evidence/r15/host-zram1-preliminary.json`。
- root gdb 读取 `swap_avail_head` 顺序为 zram1(-200) → swapfile2(0) → zram0(-100) → swapfile(0)，而 `swap_active_head` 为 zram1(-200) → zram0(-100) → swapfile(0) → swapfile2(0)；`swap_avail_head` 未按 `avail_list.prio` 排序，zram0 排在 swapfile2 之后；详见 `docs/evidence/r15/host-swap-avail-head.json`。
- 该观察提示 slow path 的 `swap_avail_head` 顺序是关键因素，R14 的 per-CPU cache 假设需要修正/补充；per-CPU cache 内存未能通过 `/proc/kcore` 读取（vmalloc 地址不可访问），需要 tracing 或进一步验证。
- 当前 zram1 保持启用；宿主 PSI some avg10 在测试后约 0.01–2.4%，zram1 物理使用约 165 MB（`mm_stat` used），`MemAvailable` 约 2.35 GiB。

## 9. 2026-12-28 更新：第二阶段初步结果与判定修订

- 非冷匿名页 fixture（`docs/evidence/r15/phase2-preliminary.json`）：1 block、30s、stage 1；control/file/anon 三臂 valid。anon 臂 requested/accepted 16,777,216 B，`anon_drop=0`、`file_drop=16,777,216 B`、`zram_orig_delta=4,071,424 B`（来自外部 probe 生成器，不是 reclaim 效果）、`disk_swap_used_delta=0`；verify ok。结论：该 fixture 下 anon 臂实际回收 file，未回收 anon。
- 冷匿名页 fixture（`docs/evidence/r15/phase2-cold-anon-preliminary1.json`、`phase2-cold-anon-preliminary2.json`）：fixture 在 READY 前对 anon buffer 调用 `MADV_COLD`。第一次 run：control/file invalid（`pswpout_rate_ok`）、anon valid，`anon_drop=26,578,944 B`、`file_drop=7,127,040 B`。第二次 run：control valid、anon valid、file invalid（`pswpout_rate_ok`）；anon 臂 requested/accepted 33,554,432 B，`anon_drop=24,809,472 B`、`file_drop=8,781,824 B`、`zram_orig_delta=25,718,784 B`、`zram_used_delta=192,512 B`、`disk_swap_used_delta=0`、verify ok；adjusted immediate `scope_anon_delta=-24,809,472 B`、`scope_file_delta=-8,781,824 B`。
- 外部低速率 probe 生成器（1 MiB/1s `MADV_PAGEOUT`）用于让 preflight 看到 swap 活动；其 zram/disk 增量不是 reclaim 效果，30s 的 zram/disk 指标受污染；scope anon/file 指标是回收效果指标。
- 判定修订：由 **BLOCKED** 改为 **CONDITIONAL GO（初步，限定范围）**；条件见第 3 节。完整 3-block/300s、代表性压缩率数据、16 GiB 级代表性工作负载、A–E 因果验证与 per-CPU tracing 仍未完成；`R15-EFFECT-RESULTS.json` 未生成。
- 保留的无效/失败样本：非冷 run 的 probe 污染、冷匿名页第一次 run 的 control/file invalid、第二次 run 的 file invalid；均未静默丢弃。
