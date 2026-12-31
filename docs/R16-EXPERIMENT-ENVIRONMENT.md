# R16 独立实验环境可执行准备方案与正式实验执行能力核对

> **历史归档说明**：本文档记录 R14–R16 时点的探索与环境前置条件；这些旧前置条件已按 Owner 指示废弃，不再阻塞当前验证。当前验证采用当前真实主机受控模式，见 `docs/R19-C-EFFECT-EXPERIMENT.md` 与 `docs/R20-ANON-ZRAM.md`。


日期：2026-12-28（UTC）
状态：**正式实验 BLOCKED（无已获授权的独立实验环境；未执行真实回收）；可执行环境准备脚本与测试已交付；未启动 VM、未下载镜像、未修改宿主 Swap/ZRAM、未执行 swapoff。**

## 1. 基线核对

| 项目 | 核对结果 |
|---|---|
| 仓库 | `MilchstraBe-Endless10/memreduct-linux-zamak` |
| R15 Draft PR | #60，base `feat/r14-zram-path`，head `a3cdfceef755aa2dbe2b2a406b8724e403bc0678`，Draft / OPEN |
| R16 工作分支 | 基于 `a3cdfce` 的独立分支；R16 改动以独立 Draft PR 提交（base `feat/r15-independent-experiment`），不改变 PR #60 head |
| 发布状态 | 继续暂停；不转 Ready、不合并、不 tag、不 Release、不关闭旧 PR、不删除分支 |
| 已安装 production-release | 未覆盖；哈希与 R15 记录一致（`/usr/bin/memreduct-zamak`、helper、policy 均未变） |
| 宿主 root 操作 | R16 未执行任何新的宿主 root 操作；zram1 保持冻结配置 |

## 2. 独立实验环境需求

### 2.1 第一阶段（机制与因果验证）

| 资源 | 需求 |
|---|---:|
| vCPU | 2 |
| RAM | 2–4 GiB |
| 内核 | 独立内核；版本/配置尽量接近目标系统 `7.2.15-1-omarchy` |
| ZRAM | 512 MiB–1 GiB，可配置 `disksize`/算法/priority/`mem_limit` |
| 磁盘 Swap | 1 GiB，可配置 priority |
| 运行时 | 已有且获授权的独立物理机/VM；KVM + `qemu-system-x86_64` 或已有独立内核 VM 运行时 |
| 镜像 | 已有 VM 镜像或 Owner 提供；**不下载大型镜像** |
| 宿主最低 `MemAvailable` | 8 GiB（或 Owner 明确批准的等效资源） |
| 宿主最低磁盘可用 | 10 GiB |
| 网络 | 实验期间不需要外部网络；默认关闭或仅宿主本地管理 |
| 权限 | 所有配置变更仅发生在获批准的独立实验环境内；宿主配置不变 |

普通容器/命名空间（`systemd-nspawn`、`unshare`、`bwrap`）共享宿主内核与宿主 Swap，**不能**作为独立 Swap 后端实验环境。

### 2.2 最终容量验证（第三阶段，需再次批准）

- 16 GiB RAM；代表性桌面应用工作负载；可控 ZRAM/磁盘 Swap；可重复工作负载与访问模式；独立性能/完整性测量。
- 只有在完整第二阶段（至少 3 个有效平衡 block、0/immediate/30/60/300 秒、代表性压缩率数据、自然老化与人工 `MADV_COLD` 分离、对照调整后的整机净收益、ZRAM 实际物理成本、磁盘 Swap 实际 I/O、PSI/major faults/refault、重访问延迟、数据完整性）通过且 Owner 再次批准后，才可申请扩大容量。

## 3. 当前宿主只读预检结果

证据：`docs/evidence/r16/environment-preflight.json`（`scripts/r16_experiment_environment.py preflight`，只读）。

- `blocked=true`
- `reasons`: `no_qemu_kvm`、`no_libvirt`、`no_accessible_container_runtime`、`no_other_vm_runtime`、`no_existing_vm_image`、`host_mem_available_below_8gib`
- `caveats`: `namespaces_share_host_kernel_and_swap`
- 宿主内核 `7.2.15-1-omarchy`；12 CPU；`MemTotal=16,578,486,272 B`（15.44 GiB）；预检时 `MemAvailable=2,277,163,008 B`（约 2.12 GiB），远低于 8 GiB 门槛；根盘可用约 144.2 GB；PSI some avg10 约 4.02%。
- `/dev/kvm` 存在，但 `qemu-system-x86_64`、`qemu-img`、`virsh`、`virt-install`、`podman`、`incus`、`lxc-start`、`multipass`、`vagrant`、`limactl`、`firecracker`、`cloud-hypervisor` 均不存在；`docker` 二进制和 socket 存在但当前用户不可访问；已有 VM 镜像数 0。
- **结论：当前没有已获授权、资源充足的独立 Linux 实验环境。** 不得在当前高压力宿主启动大型 VM、下载大型镜像或产生未批准费用。

## 4. 可执行准备方案与脚本

### 4.1 `scripts/r16_experiment_environment.py`

| 子命令 | 行为 |
|---|---|
| `plan` | 只读输出第一阶段/第三阶段资源、准备步骤、预检项、停止条件、Owner 批准项。 |
| `preflight` | 只读检查当前宿主运行时、镜像、内存、磁盘、PSI；输出 `blocked`/`reasons`/`caveats`。 |
| `prepare` | 仅在 `--execute --owner-approved --inside-isolated-vm` 同时满足时运行；检查独立环境内核/cgroup v2/PSI/zram-control/工具/内存/磁盘；创建受管工作目录（`evidence/`、`fixtures/`、`state/`）与 `environment-manifest.json`；可选 `--configure-zram` 委托生命周期工具创建专用 zram。 |
| `cleanup` | 仅清理带 `managed_by=r16_experiment_environment` manifest 且路径匹配的受管工作目录；需 `--execute --owner-approved`。 |

安全边界：

- 默认只读；`prepare` 缺少 `--execute`/`--owner-approved`/`--inside-isolated-vm` 时在创建工作目录前拒绝。
- 不启动 VM、不下载镜像、不修改宿主 Swap/ZRAM/cgroup/内核配置。
- 测试 `tests/test_r16_experiment_environment.py` 共 8 个，使用 fixture root 与临时工作目录；覆盖 plan 预算、只读 preflight、execute/owner/inside 门禁、manifest/checks、低内存/缺 cgroup 拒绝、`--configure-zram` 委托与失败保留、cleanup 门禁、CLI 拒绝路径。

### 4.2 独立环境内准备步骤（获批准后）

1. Owner 批准独立环境、资源预算与实验范围，记录批准。
2. 使用已有且获授权的独立 VM/物理机或已有镜像；不下载大型镜像；不在当前宿主启动大型 VM。
3. 在独立环境内运行：

```bash
python3 scripts/r16_experiment_environment.py prepare \
  --workdir <isolated-workdir> \
  --execute --owner-approved --inside-isolated-vm
```

4. 在独立环境内配置专用 zram（示例；仅在独立环境内、Owner 批准后）：

```bash
python3 scripts/r16_zram_lifecycle.py --device zram1 \
  create --execute --owner-approved \
  --disksize 1073741824 --algorithm zstd --priority 200 \
  --mem-limit 536870912 --state-file <isolated-workdir>/state/zram-state.json
```

5. 在独立环境内配置 1 GiB 磁盘 Swap（示例；仅在独立环境内、Owner 批准后；不在宿主执行）：

```bash
fallocate -l 1G <isolated-workdir>/disk-swapfile
chmod 600 <isolated-workdir>/disk-swapfile
mkswap <isolated-workdir>/disk-swapfile
swapon -p 0 <isolated-workdir>/disk-swapfile
```

6. 记录内核版本/配置、zram/磁盘 Swap 设备、priority、容量、工具版本与镜像/配置哈希；运行只读 preflight 与 R15/R16 fixture/effect harness；保留无效样本；任一停止条件触发即停止。
7. 实验结束后仅清理受管工作目录，并销毁/停止独立环境；不修改宿主。

## 5. 正式实验执行能力核对（D 线）

### 5.1 代码能力核对

| 要求 | 核对结果 |
|---|---|
| control / file / anon 三臂 | `scripts/r13_effect_experiment.py` 的 `make_plan()` 每个 block 包含 `control`、`file`、`anon`；`analyze()` 按臂聚合。 |
| 至少 3 个有效平衡 block | `--blocks` 默认 3；`make_plan()` 对每个 block 随机排列三臂并保持平衡；`analyze()` 保留无效样本并报告 `n_blocks`/`invalid_count`。 |
| 0 / immediate / 30 / 60 / 300 秒 | `make_plan()` 固定 `samples_s=[0,30,60,300]`，`verify_after_last_sample=true`；记录 `t0`、`immediate`、`30`、`60`、`300`。 |
| 代表性压缩率数据 | `scripts/r12_anon_experiment.py` 的 `LOADGEN` 支持 `distribution=high/medium/low/mixed`、`fixture_seed`；`scripts/r13_effect_experiment.py` 支持 `--distribution`、`--fixture-seed`；`scripts/r15_fixture_analysis.py` 提供离线设计检查（不是 zram 实测）。 |
| 自然老化与人工 `MADV_COLD` 分离 | `--cold-mode none/madv-cold/natural-age`；`READY` 记录 `cold_mode`、`active_bytes`、`cold_bytes`、`madv_cold_applied`；`meta`/`plan` 记录配置。 |
| 对照调整后的整机净收益 | `analyze()` 计算 control-adjusted 指标与置信区间；保留无效样本；不把单次实验写成持续收益或性能提升。 |
| ZRAM 实际物理成本 | 记录 `zram_orig_delta`、`zram_compr_delta`、`zram_used_delta`、`zram_physical_delta`、边际 `orig/used` 与 `orig/compr`；`--zram-path` 可指向 zram1。 |
| 磁盘 Swap 实际 I/O | 记录 `disk_swap_used_delta`、`disk_swap_bytes_per_s`、`pswpout`/`pswpin`、`major_faults_delta`。 |
| PSI / major faults / refault | 记录 `psi_some_avg10`、`major_faults_delta`、`refault_anon_delta`、`workingset_activate_anon` 等。 |
| 重访问延迟 | `VERIFY` 返回 `anon_ms`/`file_ms`；`analyze()` 汇总 `verify` 完整性/延迟。 |
| 数据完整性 | `LOADGEN` 的 `VERIFY` 对完整 anon buffer 与完整文件计算 SHA-256 并返回 `anon_ok`/`file_ok`；`analyze()` 汇总 `integrity_ok_all`。 |
| 不自动重试 | `--max-attempts` 默认 1；`retry_policy` 明确“no automatic retry; invalid samples are retained”；`--max-attempts < 1` 拒绝。 |
| 阶段门禁 | `--stage > 1` 需要 `--previous-stage-passed`；真实运行需要 `--owner-approved`；未批准拒绝。 |

### 5.2 当前正式预检结果

证据：`docs/evidence/r16/formal-preflight.json`（只读；`scripts/r13_effect_experiment.py --preflight --stage 1 --zram-path /sys/block/zram1 --window-ms 1000`）。

- `decision=do_not_run`；`real_experiment_run=false`；`read_only=true`。
- 当前 reasons：`cold_evidence_none`、`zram_full`。
- zram1：`used=311,943,168 B`、`limit=536,870,912 B`、reserve `268,435,456 B`、`room_after_reserve=-43,507,712 B`、`zram_full=true`；`failed_reads=0`、`failed_writes=0`。
- 预检时 comparability 的 `psi_ok`/`pswpout_rate_ok` 通过，但 `cold_evidence_none` 与 `zram_full` 仍拒绝；R15 记录的另一时点曾因 `psi_ok`/`pswpout_rate_ok` 拒绝，说明宿主活动会波动，但无论哪个快照都不满足正式条件。
- **未放宽任何安全门，未运行真实回收，`R15-EFFECT-RESULTS.json` 未生成。**
- 正式实验仍 **BLOCKED**：唯一剩余阻塞项是缺少已获授权、资源充足的独立实验环境，以及 Owner 对正式第二阶段执行的明确授权。

## 6. 下一次真实实验：命令、预算与停止条件

仅在独立实验环境已获批准、`prepare` 完成、zram1 与磁盘 Swap 在独立环境内配置完成、且 Owner 明确批准正式第二阶段后执行。以下为命令模板（不在当前宿主执行）：

```bash
# 自然老化主实验（代表性混合数据；3 个平衡随机 block；300s）
TMPDIR=<tmp> python3 scripts/r13_effect_experiment.py \
  --run --owner-approved --stage 1 --blocks 3 --seed <seed> \
  --distribution mixed --cold-mode natural-age --active-fraction 0.25 \
  --fixture-seed <fixture-seed> --max-attempts 1 \
  --zram-path /sys/block/zram1 --out <out-natural-age.json>

# 人工 MADV_COLD 机制对照（与自然老化分开报告）
TMPDIR=<tmp> python3 scripts/r13_effect_experiment.py \
  --run --owner-approved --stage 1 --blocks 3 --seed <seed> \
  --distribution mixed --cold-mode madv-cold --active-fraction 0.25 \
  --fixture-seed <fixture-seed> --max-attempts 1 \
  --zram-path /sys/block/zram1 --out <out-madv-cold.json>
```

预算（第一阶段）：2 vCPU、2–4 GiB RAM、512 MiB–1 GiB ZRAM、1 GiB 磁盘 Swap；fixture 64 MiB anon / 32 MiB file / 32 MiB budget / 16 MiB batch；3 个平衡随机 block；采样 0/immediate/30/60/300 秒；`max_attempts=1`，不自动重试，无效样本保留。代表性压缩率数据至少覆盖 `mixed`，并可在独立环境内追加 `high`/`medium`/`low` 分布；不得用高度可压缩合成数据的 133.6:1 推算真实应用。

停止条件（任一触发即停止并保留现场，不自动重试/不自动回滚/不自动 `swapoff`）：

- 宿主 `MemAvailable < 512 MiB` 或 PSI some avg10 > 10%；
- zram `failed_reads`/`failed_writes` > 0 或 zram 不健康；
- 磁盘 Swap 增长 > 8 MiB/s 或出现非预期磁盘后端；
- 数据完整性校验失败；
- 任何宿主 Swap/ZRAM/cgroup/内核配置意外变化；
- 超出批准预算或出现 OOM/功能损失；
- 未获 Owner 明确批准或批准范围不明确。

第三阶段（16 GiB RAM、代表性桌面应用工作负载、独立性能/完整性测量）仅在第二阶段通过且 Owner 再次批准后申请；不得自动扩大。

## 7. Owner 需提供的资源

1. 已获授权的独立物理机/VM（或已有镜像的独立 VM 运行时），具备独立内核、2 vCPU、2–4 GiB RAM、512 MiB–1 GiB 可配置 ZRAM、1 GiB 磁盘 Swap、可运行现有 Python/C harness；不下载大型镜像。
2. 若由当前宿主承载 VM：宿主 `MemAvailable ≥ 8 GiB`、磁盘可用 ≥ 10 GiB、KVM + `qemu-system-x86_64` 或已有独立内核 VM 运行时、已有 VM 镜像；当前宿主不满足，不得启动大型 VM。
3. 对正式第二阶段执行的明确授权（包括实验范围、预算、停止条件）；若未来进入第三阶段，需再次提供 16 GiB 级环境与代表性工作负载并再次批准。
4. 任何宿主 Swap/ZRAM 配置变更都不在本计划内；如未来需要，必须单独授权并先通过生命周期安全工具与恢复预检。

## 8. 结论

- 可执行准备脚本、生命周期安全工具、测试与文档已交付；当前宿主只读预检确认无可用独立环境。
- 正式实验 **BLOCKED**；唯一剩余阻塞项是独立实验环境与 Owner 明确授权；在获得之前不继续增加外围模块、不执行真实回收、不扩大 zram1、不降低安全门。
- 获得独立环境后，先提交明确实验授权申请；批准后按第 6 节命令与预算执行；只有第二阶段通过才申请扩大容量。

## 9. 构建与测试（R16）

- 构建命令：`TMPDIR=<tmp> bash scripts/zam-build.sh .`
- 产物：`build/memreduct_zamak-9b794a58ffa2917b3e660cb034e4a70f6272bbfd7238bb73326ebc1c6e637d24`
- SHA-256：`29c653ab7d67edaa8a592e562e691da116f4b94f7a7ee70660b9dcd5d8b4f7da`
- 大小：2,481,592 B；native fingerprint `3d121711f48998a8`
- `scripts/verify_project.py`：PASS
- 定向测试：173 tests OK（R16 + 相关 R12/R13/R14/capacity/hygiene）
- 全量测试：1429 tests OK（skipped=6, expected failures=1，589.674s）
- 证据：`docs/evidence/r16/build-sha256.json`
- 已安装 production-release 哈希未变：`/usr/bin/memreduct-zamak` `eb4b9587...`，helper `00d0debc...`，policy `1f4eced3...`；未覆盖、未合并、未发布。
