# R15 独立实验环境资源确认与启动方案

> **历史归档说明**：本文档记录 R14–R16 时点的探索与环境前置条件；这些旧前置条件已按 Owner 指示废弃，不再阻塞当前验证。当前验证采用当前真实主机受控模式，见 `docs/R19-C-EFFECT-EXPERIMENT.md` 与 `docs/R20-ANON-ZRAM.md`。


日期：2026-12-27（UTC）
状态：**CONDITIONAL GO（初步，限定范围；Owner 已批准宿主 root 变更并已新增 zram1；代表性 fixture 已实现；正式第二阶段因 preflight 失败未执行；完整 A–E 与 3-block/300s 未完成；`R15-EFFECT-RESULTS.json` 未生成）**

## 1. 基线核对

| 项目 | 核对结果 |
|---|---|
| 仓库 | `MilchstraBe-Endless10/memreduct-linux-zamak` |
| R14 Draft PR | #59，base `feat/r13-cold-anon`，head `8c81624987a18589a1c28b9332d02a791661bf9c`，Draft / OPEN / MERGEABLE |
| 远端 HEAD | `origin/feat/r14-zram-path` = `8c81624987a18589a1c28b9332d02a791661bf9c` |
| 祖先关系 | `948fe2a → e553ce4 → 7f0f919 → 8c81624` 成立（R11 → R12 → R13 → R14） |
| 其他 PR | #56 / #57 / #58 仍为 OPEN Draft MERGEABLE，head 未变（`948fe2a` / `e553ce4` / `7f0f919`） |
| R14 CI | 全部通过（PR #59 at `8c81624`；`linux`、`m1-opt-in-candidate`、`xvfb-input-integrity`、`zam-cache-regression`、`Keyboard focus bridge`、`P2C settings window under Xvfb` 均 pass） |
| 工作树 | R14 worktree clean；R15 新 worktree 基于 `8c81624`，分支 `feat/r15-independent-experiment` |
| 发布状态 | 继续暂停；未转 Ready、未合并、未 tag、未 Release、未关闭旧 PR、未删除分支 |

## 2. 资源确认结果

### 2.1 可用机器/环境

- `machine.list` 仅返回当前主设备（`kind=device`，`primary=true`，12 CPU，15 GiB RAM，Omarchy/Linux）；没有可用的 cloud、dock、其他已授权 Linux 实验机器。
- 当前宿主只读预检（`docs/evidence/r15/environment-preflight.json`，`scripts/r14_isolated_experiment.py --preflight`）：
  - `blocked=true`
  - `reasons`: `no_qemu_kvm`、`no_libvirt`、`no_accessible_container_runtime`、`no_other_vm_runtime`、`no_existing_vm_image`、`host_mem_available_below_8gib`
  - `caveats`: `namespaces_share_host_kernel_and_swap`
  - 宿主内核：`7.2.15-1-omarchy`；CPU 12；`MemTotal=16,578,486,272 B`（15.44 GiB）
  - `MemAvailable`：R15 基线约 2.02 GiB；fresh preflight 动态约 2.78–3.06 GiB（`3,283,578,880 B`，14:45:59 UTC），仍远低于 8 GiB 门槛
  - 根盘可用：约 145.8 GB（135.8 GiB）；PSI some avg10 约 0.83%（fresh preflight）
  - `/dev/kvm` 存在；`qemu-system-x86_64`、`qemu-img`、`virsh`、`virt-install`、`podman`、`incus`、`lxc-start`、`multipass`、`vagrant`、`limactl`、`firecracker`、`cloud-hypervisor` 均不存在
  - `docker` 二进制和 `/var/run/docker.sock` 存在，但当前用户不可访问（`no_accessible_container_runtime`）
  - `systemd-nspawn`、`unshare`、`bwrap` 存在，但共享宿主内核和宿主 Swap，**不能**作为独立 Swap 实验环境
  - 已有 VM 镜像数：0

### 2.2 结论

**当前没有已获授权、资源充足的独立 Linux 实验环境。** 宿主 `MemAvailable` 约 2.02 GiB（基线）至 3.06 GiB（fresh），不得直接启动虚拟机或制造额外内存压力；没有 qemu/libvirt/可访问容器运行时/其他独立内核 VM 运行时，也没有已有 VM 镜像。普通容器/命名空间共享宿主内核与 Swap，不能用于验证 Swap 后端选择或 per-CPU cluster。

**初始只读阶段未启动 VM、未安装实验环境、未下载大型镜像、未使用 sudo、未修改宿主 Swap/ZRAM 或内核配置、未执行 swapoff、未执行真实匿名页换出；后续 Owner 批准后通过 pkexec 新增 zram1（见第 8 节）。**

## 3. 第一阶段资源需求（需 Owner 批准）

| 资源 | 需求 |
|---|---:|
| vCPU | 2 |
| RAM | 2–4 GiB |
| ZRAM | 512 MiB–1 GiB |
| 磁盘 Swap | 1 GiB |
| 内核 | 独立内核；版本与配置尽量接近目标系统 `7.2.15-1-omarchy` |
| 宿主最低 `MemAvailable` | 8 GiB（或 Owner 明确批准的等效资源） |
| 宿主最低磁盘可用 | 10 GiB |
| 运行时 | KVM + `qemu-system-x86_64`，或已有独立内核的 VM 运行时；不使用共享宿主内核的普通容器 |
| 镜像 | 已有 VM 镜像或 Owner 提供的镜像；不下载大型镜像 |
| 网络 | 实验期间不需要外部网络；默认关闭或仅宿主本地管理 |
| 权限 | 所有配置变更仅发生在获批准的独立实验 VM 内；宿主配置不变 |

## 4. 启动方案（仅在 Owner 批准后执行）

1. **Owner 批准**：确认独立环境资源（CPU/RAM/磁盘/ZRAM/磁盘 Swap/内核/镜像）与实验预算；记录批准范围。
2. **准备环境**：使用已有 VM 镜像或 Owner 提供的镜像，创建 2 vCPU、2–4 GiB RAM、512 MiB–1 GiB ZRAM、1 GiB 磁盘 Swap 的独立 Linux VM；不修改宿主 Swap/ZRAM；不下载大型镜像；记录镜像/内核/配置哈希。
3. **环境核对**：在 VM 内核对内核版本与配置（尽量接近 `7.2.15-1-omarchy`）、zram/swap 设备、cgroup v2、PSI、可用 tracing 机制（若内核支持且获授权）；确认宿主无配置变化。
4. **第一阶段**：按 `docs/R15-SWAP-CAUSAL-VALIDATION.md` 执行 A–E Swap 后端因果验证；所有配置变更仅在 VM 内；记录证据；不凭全局占用推断函数调用路径。
5. **第二阶段**：仅在第一阶段安全通过且 Owner 批准后，执行 64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch 的小容量真实回收验证；至少 3 个平衡随机 block；保留失败/无效样本。
6. **第三阶段**：仅在第二阶段满足扩大容量条件且 Owner 再次批准后，使用独立 16 GiB 级环境和代表性应用工作负载验证；不得自动扩大规模。
7. **停止/清理**：任一停止条件触发即停止并保留现场；实验结束后销毁/清理 VM，不修改宿主。

## 5. 停止条件

- 宿主 `MemAvailable < 512 MiB` 或 PSI some avg10 > 10%；
- VM 内 zram `failed_reads`/`failed_writes` > 0 或 zram 不健康；
- 磁盘 swap 增长 > 8 MiB/s 或出现非预期磁盘后端；
- 数据完整性校验失败；
- 任何宿主 Swap/ZRAM/cgroup/内核配置变化；
- 超出批准的资源预算或 VM 启动失败；
- 未获 Owner 批准或批准范围不明确。

## 6. 审批状态与交付

- **初始状态：BLOCKED**；后续 Owner 批准宿主 root 变更并完成初步实验（见第 7–9 节）；当前判定为 CONDITIONAL GO（初步）。
- 本轮交付：本文件、`docs/R15-SWAP-CAUSAL-VALIDATION.md`、`docs/R15-TECHNICAL-DECISION.md`、`docs/evidence/r15/environment-preflight.json`、必要代码修正与测试。
- `R15-EFFECT-RESULTS.json` **未生成**：完整 3-block/300s 第二阶段未完成；已有初步真实实验（见第 8–9 节）。


## 7. Owner 批准与 root 执行状态（2026-12-27 后续更新）

- Owner 于 2026-12-27T15:49:55Z 回复“批准”；随后于 2026-12-27T16:20:53Z 明确选择“批准宿主 root 变更”（修改本机 Swap/ZRAM/分配器；需要 root，风险高）。
- 已尝试通过终端运行只读 per-CPU swap cache 诊断和可逆的 zram1 变更脚本；终端等待 sudo 密码超时，当时未修改宿主 Swap/ZRAM/内核配置；后续改用 pkexec 完成 root 变更（见第 8 节）。
- 在等待 root 期间执行了小规模非 root `MADV_PAGEOUT` 观测（16/32 MiB CPU 0；8 MiB × CPU 0–11）：`VmSwap` 确认页面已换出，`zram0` `orig_data_size` 增量均为 0，磁盘 Swap 净增量为正；详见 `docs/evidence/r15/host-madv-pageout-preliminary.json`。
- 该观测是初步现象，不是完整 A–E 因果验证或第二阶段回收实验；per-CPU swap cache 与 `swap_avail_head` 尚未读取；宿主 PSI some avg10 在会话中约 2.9%–17.1% 波动。
- 后续：通过 pkexec polkit 认证执行 root 脚本，新增 zram1（见第 8 节）；不再依赖 sudo 密码。


## 8. 2026-12-27 后续：zram1 验证与 swap_avail_head 顺序异常

- 已通过 Owner 授权的 root 变更新增 `/dev/zram1`（1 GiB、zstd、priority 200、mem_limit 初始 256 MiB，后调为 512 MiB），未修改现有 zram0/磁盘 Swap。
- 12 个 CPU 的 8 MiB `MADV_PAGEOUT` 测试全部进入 zram1（zram1 `orig_data_size` 增量约 7.8–9.3 MB/CPU；zram0 增量 0；磁盘 Swap 净增量约 0 或略负）；详见 `docs/evidence/r15/host-zram1-preliminary.json`。
- root gdb 读取 `swap_avail_head` 顺序为 zram1(-200) → swapfile2(0) → zram0(-100) → swapfile(0)，而 `swap_active_head` 为 zram1(-200) → zram0(-100) → swapfile(0) → swapfile2(0)；`swap_avail_head` 未按 `avail_list.prio` 排序，zram0 排在 swapfile2 之后；详见 `docs/evidence/r15/host-swap-avail-head.json`。
- 该观察提示 slow path 的 `swap_avail_head` 顺序是关键因素，R14 的 per-CPU cache 假设需要修正/补充；per-CPU cache 内存未能通过 `/proc/kcore` 读取（vmalloc 地址不可访问），需要 tracing 或进一步验证。
- 当前 zram1 保持启用；宿主 PSI some avg10 在测试后约 0.01–2.4%，zram1 物理使用约 165 MB（`mm_stat` used），`MemAvailable` 约 2.35 GiB。


## 9. 2026-12-28 更新：第二阶段初步结果与当前判定

- 非冷匿名页 fixture：1 block、30s、stage 1；control/file/anon 三臂 valid；anon 臂 requested/accepted 16,777,216 B，`anon_drop=0`、`file_drop=16,777,216 B`；外部 probe 生成器污染 zram 指标；详见 `docs/evidence/r15/phase2-preliminary.json`。
- 冷匿名页 fixture（`R15_COLD_ANON=1`）：第一次 run control/file invalid、anon valid（`anon_drop=26,578,944 B`、`file_drop=7,127,040 B`）；第二次 run control valid、anon valid、file invalid（`pswpout_rate_ok`），anon 臂 requested/accepted 33,554,432 B，`anon_drop=24,809,472 B`、`file_drop=8,781,824 B`、`zram_orig_delta=25,718,784 B`、`zram_used_delta=192,512 B`、`disk_swap_used_delta=0`、verify ok；详见 `docs/evidence/r15/phase2-cold-anon-preliminary1.json` 与 `phase2-cold-anon-preliminary2.json`。
- 当前判定：**CONDITIONAL GO（初步，限定范围）**；条件为 root 级高优先级 zram1 + 冷匿名页；完整 3-block/300s、代表性压缩率数据、16 GiB 级代表性工作负载、A–E 因果验证与 per-CPU tracing 未完成；`R15-EFFECT-RESULTS.json` 未生成。
- 当前宿主：zram1 启用（1 GiB、zstd、priority 200、mem_limit 512 MiB）；现有 zram0/磁盘 Swap 未修改；宿主 PSI some avg10 约 0.01–2.4%，`MemAvailable` 约 2.35 GiB。


## 10. 2026-12-28 R15-FINAL 收尾：代表性 fixture 与正式预检失败

- 代表性 fixture 已实现：`scripts/r12_anon_experiment.py` 支持 `high/medium/low/mixed` 数据分布、`none/madv-cold/natural-age` 冷页模式、`active_fraction` 活跃/冷混合工作集、`fixture_seed`；`VERIFY` 保留完整性校验；`scripts/r13_effect_experiment.py` 新增对应 CLI 与 `--max-attempts`（默认 1，不自动重试）。
- 离线分布分析：`docs/evidence/r15/fixture-distribution-analysis.json`；high/medium/low/mixed 的离线 zstd-3 比值约 3711.8/1.99/1.00/1.99:1，仅作设计检查，不是 zram 边际压缩比。
- 正式第二阶段 **未执行**：只读 preflight 失败，`docs/evidence/r15/preflight-formal-phase2.json` 记录 `decision=do_not_run`、`reasons=[pswpout_rate_ok, cold_evidence_none, zram_full]`；zram1 `used=397,582,336 B`、`limit=536,870,912 B`、reserve 256 MiB，`room_after_reserve=-129,146,880 B`；未放宽安全门，未运行真实回收实验，`R15-EFFECT-RESULTS.json` 未生成。
- 当前 zram1：1 GiB、zstd、priority 200、mem_limit 512 MiB；无开机持久化；接近 `mem_limit`，不得扩大；生命周期与恢复方案见 `docs/R15-ZRAM1-LIFECYCLE.md`。
- 根因状态：`ROOT CAUSE UNCONFIRMED`；见 `docs/R15-ROOT-CAUSE-AUDIT.md`。产品化仅设计，不启用；见 `docs/R15-PRODUCTIZATION-FEASIBILITY.md`。
