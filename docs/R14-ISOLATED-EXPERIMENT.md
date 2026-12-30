# R14 隔离实验环境与实际回收能力验证方案（D/E 线）

> **历史归档说明**：本文档记录 R14–R16 时点的探索与环境前置条件；这些旧前置条件已按 Owner 指示废弃，不再阻塞当前验证。当前验证采用当前真实主机受控模式，见 `docs/R19-C-EFFECT-EXPERIMENT.md` 与 `docs/R20-ANON-ZRAM.md`。


日期：2026-12-27（UTC）
范围：只读环境预检、实验设计/资源预算/停止条件/确定性测试；不启动 VM，不创建多 GiB fixture，不写 cgroup，不修改宿主 Swap/ZRAM，不执行真实匿名页换出。

## 1. 结论摘要

1. **D 线（隔离实验环境）：当前宿主 BLOCKED**。R14 只读预检（`docs/evidence/r14/isolated-preflight.json`）报告 `blocked=true`，原因：`no_qemu_kvm`、`no_libvirt`、`no_accessible_container_runtime`、`no_other_vm_runtime`、`no_existing_vm_image`、`host_mem_available_below_8gib`。宿主 `MemAvailable=2,165,821,440 B`（约 2.02 GiB），PSI some avg10=8.31%，已有 VM 镜像数 0；`/dev/kvm` 存在但无 `qemu-system-x86_64`/`qemu-img`；`docker` 二进制和 socket 存在但当前用户不可访问；`systemd-nspawn`/`unshare`/`bwrap` 存在但共享宿主内核与 Swap，不能用于验证 Swap 后端选择或 per-CPU swap cluster。
2. **未启动任何 VM，未创建 fixture，未修改宿主配置**。`scripts/r14_isolated_experiment.py --run --owner-approved` 在当前环境仍拒绝执行（`isolated_environment_blocked`），且不启动 VM；`--plan`/`--preflight`/`--dry-run` 只读。
3. **E 线（实际回收能力验证方案）：已就绪但未运行**。三策略（`control`/`file`/`anon`）随机平衡块设计、阶段化预算（stage 1 small 64/32/32/16 MiB；stage 2 medium 192/64/128/32 MiB；stage 3 large 384/128/256/32 MiB）、可比性预检、0/immediate/30/60/300 s 采样、完整性重读与持续收益分离、control-adjusted 统计、无效样本保留、停止条件均已实现并有确定性测试；真实运行必须等待 Owner 批准隔离 VM 资源与实验预算。
4. **当前宿主不满足真实实验条件**：R13 预检不通过（高 PSI/高 swap 活动/冷证据不足），R14 隔离预检 BLOCKED；不得在宿主上强行制造内存压力、修改 Swap 优先级或执行新的 PAGEOUT。当前 R14 只做只读诊断、预检、dry-run 和确定性测试。

## 2. D 线：隔离实验环境

### 2.1 为什么必须使用独立内核环境

- 需要验证的是 **Swap 后端选择**（`swap_alloc_fast`/`swap_alloc_slow`、per-CPU `percpu_swap_cluster`、`swap_avail_head`、`cluster_alloc_swap_entry`）以及冷匿名页回收效果。
- 容器/命名空间（`systemd-nspawn`、`unshare`、`bwrap`）共享宿主内核和宿主 Swap 设备；在容器内无法改变宿主 `swapon`/优先级/zram 配置，也无法隔离 per-CPU 缓存与全局 `swap_avail_head`。因此它们不能作为 Swap 后端实验环境。
- 需要独立 Linux VM（KVM + qemu-system-x86_64，或已有 libvirt/其他具备独立内核的 VM 运行时），在 VM 内控制 zram0、磁盘 swap、Swap 优先级、激活顺序、CPU 绑定和 cgroup，且不触碰宿主 Swap/ZRAM/cgroup。

### 2.2 当前宿主只读预检

证据：`docs/evidence/r14/isolated-preflight.json`（`scripts/r14_isolated_experiment.py --preflight`，只读）。

| 项目 | 结果 |
|---|---|
| `blocked` | `true` |
| `reasons` | `no_qemu_kvm`、`no_libvirt`、`no_accessible_container_runtime`、`no_other_vm_runtime`、`no_existing_vm_image`、`host_mem_available_below_8gib` |
| `caveats` | `namespaces_share_host_kernel_and_swap` |
| 内核 | `7.2.15-1-omarchy` |
| CPU 数 | 12 |
| `MemTotal` | 16,578,486,272 B（15.44 GiB） |
| `MemAvailable` | 2,165,821,440 B（2.02 GiB） |
| 根盘可用 | 146,978,574,336 B（136.9 GiB） |
| PSI some avg10 / avg60 / avg300 | 8.31 / 7.81 / 6.38 |
| PSI full avg10 / avg60 / avg300 | 6.43 / 6.19 / 5.02 |
| `/dev/kvm` | 存在 |
| `qemu-system-x86_64` / `qemu-img` | 不存在 |
| `virsh` / `virt-install` | 不存在 |
| `docker` 二进制 / socket | 存在 / 存在，但当前用户不可访问（`no_accessible_container_runtime`） |
| `podman` / `incus` / `lxc-start` | 不存在 |
| `systemd-nspawn` / `unshare` / `bwrap` | 存在，但共享宿主内核与 Swap（仅 caveat，不可用） |
| 已有 VM 镜像数 | 0 |

> 预检只读取 `/proc/meminfo`、`/proc/pressure/memory`、`statvfs`、`shutil.which`、`/dev/kvm`、`/var/run/docker.sock` 和常见镜像目录的文件名计数；不记录用户名、主机名或私有挂载路径，不启动 VM，不写任何文件（`--out` 仅写证据 JSON）。

### 2.3 隔离 VM 资源预算（建议，需 Owner 批准）

| 资源 | 预算 |
|---|---:|
| VM vCPU | 2 |
| VM RAM | 2048 MiB |
| VM 磁盘 | 4 GiB |
| VM zram | 512 MiB |
| VM 磁盘 swap | 1024 MiB |
| 匿名页 fixture | 64 MiB（stage 1；后续阶段见 E 线） |
| 文件页 fixture | 32 MiB（stage 1） |
| 宿主最低 `MemAvailable` | 8192 MiB |
| 宿主最低磁盘可用 | 10 GiB |
| 宿主运行时要求 | KVM + `qemu-system-x86_64`，或已有独立内核的隔离 VM/容器运行时；不下载大型镜像 |

说明：当前宿主 `MemAvailable` 约 2.02 GiB，远低于 8 GiB 门槛；即使有 qemu，也不应在本机启动 2 GiB VM。资源分配（CPU/RAM/磁盘）和真实匿名页换出实验均需 Owner 明确批准；宿主 Swap/ZRAM 配置修改不在本计划内，且 R14 红线禁止。

### 2.4 预检项与停止条件

预检项：

1. 隔离运行时存在且可用（KVM + qemu 或已有独立内核 VM 运行时）；
2. 已有 VM 镜像可用（不下载大型镜像）；
3. 宿主 `MemAvailable ≥ 8 GiB`、根盘可用 ≥ 10 GiB；
4. 宿主内存压力不高（PSI some avg10 ≤ 10%）；
5. 不需要修改宿主 Swap/ZRAM 配置。

停止条件（任一触发即停止实验并保留现场）：

- 宿主 `MemAvailable < 512 MiB` 或 PSI some avg10 > 10%；
- VM 内 zram `failed_reads`/`failed_writes` > 0 或 zram 不健康；
- 磁盘 swap 增长 > 8 MiB/s 或出现非预期磁盘后端；
- 数据完整性校验失败；
- 任何宿主 Swap/ZRAM/cgroup 配置变化；
- 超出资源预算或 VM 启动失败。

### 2.5 无副作用验证

- `--plan`：只输出计划 JSON，不读设备状态、不启动 VM。
- `--preflight`：只读探测；`--out` 只写证据 JSON。
- `--dry-run`：输出计划 + 预检 + `would_run=false`；不启动 VM、不创建 fixture、不写 cgroup。
- `--run`：没有 `--owner-approved` 时直接返回 2；即使有 `--owner-approved`，当前预检 `blocked=true` 时仍返回 2 并输出 `isolated_environment_blocked`，不启动 VM。
- 确定性测试 `tests/test_r14_isolated_experiment.py` 验证上述行为，并断言 `--run --owner-approved` 不输出 `started`。

## 3. E 线：实际回收能力验证方案

### 3.1 三策略随机平衡块设计

实现：`scripts/r13_effect_experiment.py`（R14 扩展阶段/指标/校验）。

- 策略（arms）：`control`（不执行回收，仅观察自然回收）、`file`（文件页回收对照）、`anon`（匿名页回收实验）。
- 每个 block 恰好包含 `control`、`file`、`anon` 各一次；block 内顺序由固定 seed 随机打乱并记录在计划中；默认 3 个 block（共 9 个 arm 运行）。
- 每个 arm 使用独立的临时 user scope（`app-r13-exp-*`），不触碰用户应用 cgroup；fixture 在 arm 结束后停止并清理。
- 所有 arm 使用同一内核/配置/VM 镜像；随机化平衡顺序用于减少时间漂移和顺序偏差。

### 3.2 阶段化预算与升级规则

| 阶段 | 标签 | 匿名 fixture | 文件 fixture | 回收预算 | 批大小 |
|---:|---|---:|---:|---:|---:|
| 1 | small | 64 MiB | 32 MiB | 32 MiB | 16 MiB |
| 2 | medium | 192 MiB | 64 MiB | 128 MiB | 32 MiB |
| 3 | large | 384 MiB | 128 MiB | 256 MiB | 32 MiB |

升级规则：从 stage 1（small）开始；只有 stage N 通过安全检查且资源充足，才允许 stage N+1；每次真实运行都需要 Owner 明确批准。CLI 强制：`--run` 需要 `--owner-approved`；`--stage > 1` 还需要 `--previous-stage-passed`，否则返回 2。

### 3.3 预检与可比性

每个 arm 在动作前做 1 s 预检窗口，检查：

- `MemAvailable ≥ 512 MiB`；
- PSI some avg10 ≤ 10%；
- `pswpout` 速率 ≤ 2,000 页/s；
- zram 健康：`compr > 0`、`orig/compr ≥ 1.2`、`failed_reads=0`、`failed_writes=0`；物理成本优先记录 `orig/used`，并记录新增页面边际压缩率 `Δorig/Δused`/`Δorig/Δcompr`；
- 磁盘 swap 增长 ≤ 8 MiB/s；
- 冷匿名页证据：`inactive_anon/anon ≥ 40%`、refault ≤ 64 页/s、activate ≤ 32 页/s、PSI ≤ 5%、候选 ≥ 16 MiB；只有 `confidence=sufficient` 才允许 anon 候选。

不满足可比性的 arm **保留为无效样本**并记录原因，不静默丢弃；`analyze()` 将无效 arm 及其 block 标记为 invalid，不纳入有效聚合。

### 3.4 指标

R14 在原有指标上新增：

- `scope_swap_current_delta`：目标 scope `memory.swap.current` 变化，用于确认 scope 自身 swap 增长；
- `major_faults_delta`：目标 scope `pgmajfault` 变化，用于观察 refault/主缺页代价；
- `zram_physical_delta`：zram `used` 变化（压缩后物理占用）；
- `zram_logical_delta`：zram `orig` 变化（压缩前逻辑量）；
- `zram_compr_delta`：zram `compr` 变化（压缩后数据量）。

同时保留：`scope_anon_delta`、`scope_file_delta`、`mem_available_delta`、`zram_orig_delta`、`zram_used_delta`、`zram_swap_used_delta`、`disk_swap_used_delta`、`psi_some_avg10`、`pswpout_delta`、`pswpin_delta`、`refault_anon_delta`。

口径：

- `zram_logical_delta` 是压缩前逻辑量，**不是物理节省**；物理占用看 `zram_physical_delta`/`zram_used_delta`；
- `scope_anon_delta` 下降不等于整机净物理收益；必须结合 `MemAvailable`、zram 物理占用、磁盘 swap、refault/major fault 和 control-adjusted 差值；
- `scope_swap_current_delta` 只说明 scope swap 占用变化，不单独证明后端是 zram；后端选择仍需 zram/disk 设备增量与 `swap_backend` 证据；
- 不把内核自然回收（control 臂）归因于软件；control-adjusted 差值用于扣除同一 block 的自然变化。

### 3.5 采样、完整性与统计

- 采样点：`t0`、`immediate`、`30 s`、`60 s`、`300 s`（`--settle` 可限制持续采样时长；默认 300 s）。
- 完整性重读（SHA-256 校验 fixture 内容）在最后一个持续采样之后执行，与持续收益采样**分开报告**；`verify` 输出 `integrity_ok_count`、`integrity_ok_all`、`anon_ms_max`、`file_ms_max` 等。
- 统计：每个 block 计算 `arm - control` 的 control-adjusted 差值；跨 block 汇总 mean/median/stdev/sem/95% CI（t 分布临界值）；无效样本保留在 `invalid_samples` 中。
- 单次实验只作描述性分析，**不宣称持续收益或性能改善**；`claims.sustained_benefit=false`、`claims.performance_improvement=false`。

### 3.6 当前状态与 Owner 批准门槛

- R14 未运行真实实验；当前宿主 R13 预检不通过（高 PSI、高 swap 活动、冷证据 `none/high_refault`），且 D 线隔离环境 BLOCKED。
- 真实实验需要 Owner 批准：
  1. 分配隔离 VM（CPU/RAM/磁盘）或提供已有独立内核 VM 环境；
  2. 批准 stage 1 的真实匿名页换出实验预算与停止条件；
  3. 如要改变宿主 Swap/ZRAM 配置（不在本计划内），需单独明确批准；R14 红线禁止本轮执行。
- 在获得批准前，只允许 `--plan`/`--preflight`/`--dry-run`/`--analyze` 和确定性测试；不得在宿主上执行 `--run`、创建多 GiB fixture、写 cgroup 或触发真实 PAGEOUT。

## 4. 交付物

- `scripts/r14_isolated_experiment.py`：隔离环境计划/预检/dry-run；`--run --owner-approved` 在 BLOCKED 环境仍拒绝且不启动 VM。
- `scripts/r13_effect_experiment.py`：三策略随机平衡块、阶段化预算、升级规则、新指标、完整性/延迟汇总、`--run` 批准门槛。
- `tests/test_r14_isolated_experiment.py`：隔离预检/拒绝行为、stage 1/2 预算、stage 2 需 `--previous-stage-passed`、新指标与完整性测试。
- `docs/evidence/r14/isolated-preflight.json`：只读预检证据。
- `docs/R14-ISOLATED-EXPERIMENT.md`：本文件。

> R15 说明：第一阶段资源范围为 2 vCPU、2–4 GiB RAM、512 MiB–1 GiB ZRAM、1 GiB 磁盘 Swap、独立内核；当前宿主仍 BLOCKED。详见 `docs/R15-EXPERIMENT-ENVIRONMENT.md` 与 `docs/R15-SWAP-CAUSAL-VALIDATION.md`。

## 5. 结论

- 当前宿主没有可用的独立内核隔离环境，且内存压力高；**D 线 BLOCKED**，不能在本机强行启动 VM 或制造内存压力。
- E 线实验方法、预算、停止条件、指标和确定性测试已就绪；**真实回收能力实验未运行、未批准**。下一步必须由 Owner 决定是否分配隔离 VM 资源并批准 stage 1 实验；在此之前不继续无效研发、不修改宿主 Swap/ZRAM、不执行真实 PAGEOUT。
