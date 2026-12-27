# R15 核心回收技术路线最终判定

日期：2026-12-27（UTC）
状态：**BLOCKED（Owner 已批准宿主 root 变更；root 终端命令等待 sudo 密码/超时；完整 A–E 与第二阶段 NOT RUN；已做小规模非 root 观测；不能形成 GO / CONDITIONAL GO / NO-GO 的实验结论）**

## 1. 最终判定

**R15 总体判定：BLOCKED。**

- 当前没有已获授权、资源充足的独立 Linux 实验环境：无 qemu/libvirt/可访问容器运行时/其他独立内核 VM 运行时/已有 VM 镜像；宿主 `MemAvailable` 基线约 2.02 GiB、fresh preflight 约 2.78–3.06 GiB，低于 8 GiB 门槛；仅当前主设备可用，无 cloud/dock 实验机器。
- 因此第一阶段 Swap 后端因果验证与第二阶段小容量真实回收验证均 **NOT RUN**；`R15-EFFECT-RESULTS.json` **未生成**。
- 2026-12-27 后续：Owner 批准宿主 root 变更；root 终端命令等待 sudo 密码超时，未修改宿主 Swap/ZRAM。小规模非 root `MADV_PAGEOUT` 观测（16/32 MiB CPU 0；8 MiB × CPU 0–11）显示 `VmSwap` 已换出、`zram0` 增量 0、磁盘 Swap 净增量为正；这是初步现象，不是完整 A–E/第二阶段实验。
- 没有真实实验数据时，**不得伪造 GO 或 NO-GO 的实验结论**；只能标记 BLOCKED，等待 Owner 批准独立环境资源。
- 当前宿主、当前权限、当前工作负载下的无特权 ZRAM-only 路线在 R14 已判定为 **NO-GO（限定范围）**；但**当前路线不可行不等于所有 Linux 技术路线均不可行**。独立 VM、不同 Swap 配置、内核补丁、不同工作负载等路线尚未验证。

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

- 真实实验 **NOT RUN / BLOCKED**；不得写成“实测收益为 0”。当前没有实测收益数据；`R15-EFFECT-RESULTS.json` 未生成。
- 当前可交付的是：只读诊断、安全策略候选评估、实验计划/预检/确定性测试、资源需求与审批准备。

## 3. 技术路线判定矩阵

| 判定 | 条件 | 当前是否成立 |
|---|---|---|
| GO | 真实实验证明存在有意义的新增回收能力，可继续开发安全的一键清理集成 | 否：真实实验 NOT RUN / BLOCKED |
| CONDITIONAL GO | 机制有效，但需要特定 Swap 配置、工作负载或系统条件；明确列出条件，等待 Owner 决策 | 否：真实实验 NOT RUN / BLOCKED |
| NO-GO | 真实实验表明新增机制收益不足或性能代价不可接受，停止该技术路线 | 否：没有真实实验数据，不能伪造 NO-GO 实验结论 |
| **BLOCKED** | 没有可用独立实验环境，无法执行真实实验 | **是（当前判定）** |

## 4. 当前可确认的限定结论

1. **当前宿主无特权 ZRAM-only 路线：NO-GO（限定范围）**。源码机制和本机观测证明新增 swap-out 进入磁盘；没有应用级接口强制 zram0；不修改宿主配置无法改变。该结论只针对当前宿主/当前权限/当前工作负载/当前无特权路线。
2. **根因未完全证实**：per-CPU 缓存是源码支持的最强解释，但未直接读取内核缓存，未证明缓存为何指向 `swapfile2`、slow path 是否调用、`zram0` 是否在 `swap_avail_head`、slow path 是否失败；需要独立 VM 中控制 Swap 激活顺序 + tracing 验证。
3. **安全策略允许冷候选 0；实际冷页容量 NOT MEASURED**；理论净上限 `app.slice` 0.794 GiB、全局 1.629 GiB；全部 anon 冷且 ZRAM-only 净 3.948 GiB，低于 4.42–5.42 GiB 目标。
4. **当前路线不可行不等于所有 Linux 技术路线均不可行**；独立 VM、不同 Swap 配置、内核补丁、不同工作负载等尚未验证。

## 5. 下一步：等待 Owner 决策

1. **批准独立实验环境资源**：2 vCPU、2–4 GiB RAM、512 MiB–1 GiB ZRAM、1 GiB 磁盘 Swap、独立内核（尽量接近 `7.2.15-1-omarchy`）；宿主 `MemAvailable ≥ 8 GiB`、磁盘 ≥ 10 GiB、KVM + `qemu-system-x86_64` 或已有独立内核 VM 运行时、已有 VM 镜像（不下载大型镜像）。当前宿主 BLOCKED，需提供/分配环境。
2. **批准第一阶段 Swap 后端因果验证**：按 `docs/R15-SWAP-CAUSAL-VALIDATION.md` 执行 A–E 配置；如内核支持且获授权，使用 tracing 观察 `swap_alloc_fast`/`swap_alloc_slow`/per-CPU cluster/设备分配/高优先级跳过或失败原因；不得仅凭全局占用认定函数调用路径。
3. **批准第二阶段小容量真实回收验证**：仅在第一阶段安全通过后，64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch，至少 3 个平衡随机 block，control / production file-first / R14 anon；记录 requested/accepted、scope resident anon/file、MemAvailable、ZRAM orig/compr/mem_used_total、边际压缩率、磁盘 Swap 分配与实际 I/O、PSI、major faults、refault、即时/30/60/300 秒收益、数据完整性、重访问延迟；持续收益采样后再完整性重读；保留失败/无效样本；使用代表性不同压缩率数据，禁止仅用全零页面。
4. **第三阶段扩大容量**：仅在第二阶段满足“新增匿名页进入预期后端、完整性通过、相对 control 有明确净收益、性能代价可接受、无异常 PSI/OOM/持续磁盘换出”且 Owner 再次批准后，使用独立 16 GiB 级环境和代表性应用工作负载验证；不得自动扩大。
5. **或批准宿主 Swap/ZRAM 配置/分配器变更（root）**：需单独明确批准；R14/R15 红线禁止本轮执行；当前宿主内存压力高，不建议。
6. **或批准产品范围调整**：接受只读诊断/文件缓存/部分收益，放弃 8–9 GiB/GB 目标。

## 6. 本轮交付与验证

- 文档：`docs/R15-EXPERIMENT-ENVIRONMENT.md`、`docs/R15-SWAP-CAUSAL-VALIDATION.md`、`docs/R15-TECHNICAL-DECISION.md`；修正 `docs/R14-COLD-CAPACITY.md`、`docs/R14-FEASIBILITY-DECISION.md`、`docs/R14-SWAP-ROOT-CAUSE.md`、`docs/R14-ISOLATED-EXPERIMENT.md`。
- 证据：`docs/evidence/r15/environment-preflight.json`、`docs/evidence/r15/cold-capacity-recheck.json`、`docs/evidence/r15/swap-backend-recheck.json`；`docs/evidence/r14/*` 保留 R14 历史快照。
- 代码修正：`native/cold_anon.h/.c`（`active_anon_max_bytes`、`zram_ratio_orig_to_used`、策略候选/实际冷容量语义）、`native/swap_backend.h/.c`（边际压缩率字段）、`scripts/r14_cold_capacity.py`（`orig/used` 物理成本比）、`scripts/r13_swap_diagnosis.py`（边际压缩率输出）、`scripts/r13_effect_experiment.py`（边际压缩率记录）、相关测试。
- 未生成 `R15-EFFECT-RESULTS.json`（真实实验 NOT RUN / BLOCKED）。
- 发布状态：继续暂停；不转 Ready、不合并、不 tag、不 Release、不关闭旧 PR、不删除分支；已安装 production-release 哈希不变。
- 构建产物：`build/memreduct_zamak-6ca641d986373f8145f8dd4fdb28db8a806df08794d3c93bb1b82bcbd06f8f3e`；SHA-256：`f2f9e9147ec93f88556ac87606eea0d613329e693018456c2c0dfa43aa9eed8f`；大小 2,481,592 B；native fingerprint `8826dc3b4bc213cb`；`verify_project.py` PASS；定向测试 217 tests OK（skipped=2）；全量测试 1395 tests OK（skipped=6, expected failures=1，574.635s）；详见 `docs/evidence/r15/build-sha256.json`。


## 7. 2026-12-27 后续更新：Owner 批准与 root 执行状态

- Owner 于 2026-12-27T15:49:55Z 批准 R15 方案，并于 2026-12-27T16:20:53Z 明确批准宿主 root 变更（Swap/ZRAM/分配器）。
- 已尝试通过终端运行只读 per-CPU swap cache 诊断和可逆 zram1 变更脚本；终端等待 sudo 密码超时，未修改宿主 Swap/ZRAM/内核配置。
- 小规模非 root `MADV_PAGEOUT` 观测（16/32 MiB CPU 0；8 MiB × CPU 0–11）：`VmSwap` 确认页面已换出，`zram0` `orig_data_size` 增量均为 0，磁盘 Swap 净增量为正；详见 `docs/evidence/r15/host-madv-pageout-preliminary.json`。
- 该观测不是完整 A–E 因果验证或第二阶段回收实验；per-CPU swap cache 与 `swap_avail_head` 尚未读取；宿主 PSI some avg10 在会话中约 2.9%–17.1% 波动。
- 下一步：Owner 在终端输入 sudo 密码运行 `r15_root_change_zram1.sh`，或提供独立环境；在 root 执行前不宣称已修改宿主配置。


## 8. 2026-12-27 后续：zram1 验证与 swap_avail_head 顺序异常

- 已通过 Owner 授权的 root 变更新增 `/dev/zram1`（1 GiB、zstd、priority 200、mem_limit 256 MiB），未修改现有 zram0/磁盘 Swap。
- 12 个 CPU 的 8 MiB `MADV_PAGEOUT` 测试全部进入 zram1（zram1 `orig_data_size` 增量约 7.8–9.3 MB/CPU；zram0 增量 0；磁盘 Swap 净增量约 0 或略负）；详见 `docs/evidence/r15/host-zram1-preliminary.json`。
- root gdb 读取 `swap_avail_head` 顺序为 zram1(-200) → swapfile2(0) → zram0(-100) → swapfile(0)，而 `swap_active_head` 为 zram1(-200) → zram0(-100) → swapfile(0) → swapfile2(0)；`swap_avail_head` 未按 `avail_list.prio` 排序，zram0 排在 swapfile2 之后；详见 `docs/evidence/r15/host-swap-avail-head.json`。
- 该观察提示 slow path 的 `swap_avail_head` 顺序是关键因素，R14 的 per-CPU cache 假设需要修正/补充；per-CPU cache 内存未能通过 `/proc/kcore` 读取（vmalloc 地址不可访问），需要 tracing 或进一步验证。
- 当前 R15 判定仍为 **BLOCKED**（完整 A–E 因果验证与第二阶段随机平衡块实验未完成；`R15-EFFECT-RESULTS.json` 未生成）；但已获得可复现的初步证据：新增高优先级 zram1 可接收新增 swap-out，且 `swap_avail_head` 顺序异常。
