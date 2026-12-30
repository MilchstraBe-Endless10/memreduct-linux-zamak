# R19-C — 隔离环境中的回收效果、持续性与安全验证

状态：**协议、分析脚本、workload 脚本与受保护运行入口已准备；正式实验 NOT RUN（当前日常宿主机不具备隔离环境，按 Issue #69 禁止在此执行高影响实验）。**

基线：R19-B.1（Issue #68，PR #71，head `7b77014da785befdd4b2663d9c4acac6c07857f1`）合并后的 `feat/r18-product-completeness`；正式运行元数据记录当时 commit SHA 与测试镜像标识，Issue #69 记录合并基线与预检结果。

## 1. 实验环境要求

正式高影响实验**只能**在以下环境执行：

- 一次性隔离 VM / 可销毁测试镜像（`systemd-detect-virt --vm` 返回非 `none`，例如 `kvm`），或明确授权的专用测试机；
- 具备独立内核与 swap/ZRAM 状态；`systemd-nspawn`/`unshare`/`bwrap` 等共享宿主内核的 namespace 不能作为隔离环境；
- cgroup v2 delegated user subtree 可用，应用现有、有界、per-scope file reclaim 路径可运行；
- 准备隔离 VM 的宿主机按 `scripts/r14_isolated_experiment.py --preflight` 检查：可用内存 ≥ 8 GiB、磁盘 ≥ 10 GiB、PSI 不处于高压状态、存在可用隔离运行时与镜像；
- 在隔离 VM 内运行 R19-C `--preflight` 时检查 VM 本地条件：`systemd-detect-virt --vm` 非 `none`、cgroup v2 可用、VM MemTotal ≥ 2 GiB、MemAvailable ≥ 1 GiB、磁盘可用 ≥ 2 GiB、PSI some avg10 ≤ 10、`systemd-run`/`systemctl` 可用；
- 预先记录 kernel release、cgroup v2 能力、最终 commit SHA、测试镜像标识、workload 版本与原始日志 SHA-256。

禁止：全局 `drop_caches`、`swapoff`、创建/删除/调整 ZRAM、修改 swappiness/priority/mem_limit、system PAGEOUT、扩大匿名页回收、kill/freeze/inject、root helper/daemon、覆盖已安装的 `/usr/bin/memreduct-zamak`。任何安全门触发必须停止；不得为 8–9 GiB used 目标扩大预算或绕过保护。

## 2. 预先定义的协议（`R19-C-v1`）

`python3 scripts/r19c_effect_experiment.py --plan` 输出完整计划。

- **三种模式**：
  1. `control`：不执行清理，只运行同一 workload 与观测计划；
  2. `quick`：`memreduct-cli --clean --mode quick --no-anon --scope <workload-scope> --target-available <t0_mem_available + budget_bytes> --max-request <budget> --max-batches <max-batches> --json`；
  3. `smart`：同 Quick 但 `--mode smart`（使用 R19-B.1 修正后的近期 refault 窗口评分、自适应批次与既有安全停止）。
- **显式容量适配目标**：`--target-available` 固定为 T0 `MemAvailable + budget_bytes`，避免 Smart 在 2–8 GiB VM 上采用默认 9 GiB used 目标而在任何批次前 `target_met` 退出；不增加预算、不提高负载、不放宽任何保护或停止门。CLI 返回 `refused`/`no_action`/零批次/零 accepted 时标记为无效 trial，不计作已执行 treatment，不参与 Quick/Smart 与 Control 的效果比较。
- **配对设计**：至少 10 个 block；每个 block 三种模式各执行一次，block 内顺序由记录的随机种子洗牌（随机平衡区组设计），block 间顺序独立；所有模式使用相同 fixture 大小、内核、cgroup 限额与观测时长。
- **fixture/workload**（`scripts/r19c_workload.py`）：
  - 冷 file-backed fixture（默认 256 MiB，mmap + `MADV_COLD`），供 file-first 路径观测与回收；
  - 热点小文件（默认 16 MiB），供请求延迟探针随机读取，记录 P50/P95/P99 与错误数；
  - 常驻匿名缓冲（默认 64 MiB）保持不被 R19-C 回收（Quick/Smart 显式 `--no-anon`）；
  - 所有文件仅写入 `--workdir`，不触碰 cgroup/swap/ZRAM；输出 ready/progress/final JSON 与内容 SHA-256 校验；
  - **中性 staging**：实验 harness 把 workload 脚本复制到 `/tmp/r19c-arm-*` 的 `probe.py`，使用路径不含受保护进程 token 的 Python 解释器，并在启动前检查 argv 不含受保护 token；不修改或放宽生产 `protected-process` 规则；
  - **窗口化延迟原始记录**：workload 通过 `--samples-file` 写入逐请求 JSONL（`t` 单调时间戳、`ms`、`ok`），snapshot 按观测窗口过滤并检查新鲜度（`last_monotonic` 必须覆盖窗口末端，否则窗口不完整）；不再使用整个生命周期的 progress 分位数作为窗口延迟。原始 JSONL 复制到结果目录 `latency-block-<block>-<arm>.jsonl`，其 SHA-256 记录在 `records.json` 的 trial 记录中。
- **时间点**：
  - T0：action 前稳定基线；
  - T1：action 结束立即采样；
  - T+30s、T+60s、T+300s：从 T1 起算的持续观测；
  - 每个时间窗记录单调时钟起止、采样数与完整性；不完整窗口标记 unknown，不补造。
- **观测**：
  - Host：MemAvailable、MemFree、Cached、AnonPages、SwapCached；PSI some/full avg10/avg60/avg300/total；`pswpin/pswpout`、`workingset_refault_file/anon`；ZRAM orig/compr/used 与 Swap used；缺失/reset 保留 unknown。
  - Scope：memory.stat（file、inactive_file、active_file、file_dirty、file_writeback、workingset_refault_file 窗口 delta）、memory.current、memory.swap.current、memory.events、memory.pressure。
  - 执行：CLI JSON 的 requested/accepted/observed_file、batches、候选审计、stop reason、duration、scope/host 观测字段。
  - Workload：按窗口过滤的 P50/P95/P99 延迟、请求数、错误数、内容校验与原始 JSONL 日志哈希；`records.json` 保留窗口样本与原始日志 SHA-256。
  - 候选资格：对每个 treatment 结果检查 `candidate_audit`/`batch_records`，确认 workload scope 可被选中（或已有针对该 scope 的批次且 accepted > 0）；不可选中的零动作 trial 标记为无效并保留原因，不静默当作有效 treatment。
- **安全门**（默认值见 `DEFAULT_CFG`）：
  - Host PSI some avg10 ≤ 10、full avg10 ≤ 5；相对 T0 的对照校正增量 ≤ 1.0；
  - 对照校正后的 host refault file/anon ≤ 64 pages/s；
  - 对照校正后的 pswpin/pswpout ≤ 2000 pages/s；
  - 对照校正后的 workload P95 延迟增量 ≤ max(5 ms, 10% 对照 P95)；
  - workload 错误增量 ≤ 0；Host MemAvailable 低于 512 MiB 时停止；
  - 任一安全门触发即停止该 arm、记录 `safety_stop` 并标记 `FAIL`；T1 立即检查，等待 +30/+60/+300 期间每 0.5s 实时采样并执行运行时门（PSI、MemAvailable、窗口 P95/错误；treatment arm 额外实时执行原始 host refault file/anon 与 swap I/O 限值作为保守停止门）；违规保留在记录中，即使后续恢复也不能洗掉；
  - 协议中的 host refault/swap 限值是 control-corrected：`control` arm 的实时探针不应用原始 host refault/swap 绝对限值（避免空闲对照窗被宿主机其他进程的 refault 误判 FAIL）；treatment arm 在事后 `analyze` 中按 Control 校正后的差值与阈值判定，`control` arm 自身的 refault/swap 速率也在事后 `analyze` 中按配置限值检查，超限时该 block 标记 invalid（`control_host_io_violation`）并从收益统计排除，但仍独立评估 treatment 自身可检查的安全限值（如绝对 PSI/延迟/错误），保留违规并进入整体 FAIL，不得把不稳定对照当作干净基线；PSI、MemAvailable、窗口 P95/错误对三个 arm 仍实时生效；
  - 所有三个 arm（包括 `control`）的 `safety_stop` 都进入全局安全失败集合并强制整体 `FAIL`；CLI 结构化结果中的安全停止/错误（如 `refault`、`pressure_worse`、`swap_io`、`psi_rose`、`zram_unhealthy`、`disk_swap_active`、`error`、`cancelled`、`telemetry_missing`、`no_progress`、`zram_cost`、EAGAIN 不可验证等）同样记录为 fatal `safety_stop` 并强制 `FAIL`；`refused`/`no_action`/零 accepted 标记为无效 trial，不当作成功执行；即使 CLI 在 begin 锁忙等拒绝场景返回 rc=1 且带结构化 `status=3`/`stop=busy` JSON，也按 refused 处理而不是 fatal `safety_stop`；
  - 不完整/缺失观测为 `INCONCLUSIVE`。

## 3. 分析脚本与判定

`python3 scripts/r19c_effect_experiment.py --analyze <records.json>`：

- 主指标：相对于 Control 的 MemAvailable **difference-in-differences**，分别在 T1、30s、60s、300s 报告均值/中位数/stdev/95% CI/min/max；
- 次要指标：scope file/inactive_file 减少、accepted 与 observed_file 的关系、ZRAM/Swap 变化、workload 延迟/错误；
- 明确区分 kernel accepted、scope observed change 与 host-level net change，不把 scope 变化等同整机净收益；
- 保留全部无效/异常 block（缺失 arm、缺失样本、不完整窗口、安全门触发、缺失指标）；
- 判定：
  - `PASS`：≥10 个完整配对 block、无安全门违规、Quick 与 Smart 在 T1 的对照校正 MemAvailable 均值 ≥ 8 MiB 且 95% CI 下界 > 0；
  - `FAIL`：任一安全门违规（包括 Control/Quick/Smart 任一 arm 的 `safety_stop` 或 CLI fatal 停止）或明确协议失败；
  - `INCONCLUSIVE`：block/窗口/观测不完整，或收益无法与自然漂移区分，或仅单一模式支持；
  - `NOT_RUN`：无记录。
- `claims` 中 `sustained_benefit_claimed` 与 `performance_improvement_claimed` 始终为 false；单次实验只提供描述性对照证据，不宣称长期/普适性能提升。

## 4. 受保护运行入口

```bash
# 只读计划/预检/试运行（不启动 workload、不写 cgroup、不改 swap/ZRAM）
python3 scripts/r19c_effect_experiment.py --plan
python3 scripts/r19c_effect_experiment.py --preflight
python3 scripts/r19c_effect_experiment.py --dry-run

# 仅隔离 VM/专用测试机，且获得 Owner 明确批准后：
python3 scripts/r19c_effect_experiment.py --run \
  --owner-approved --inside-isolated-vm \
  --out <result-dir> --workroot <scratch-dir> \
  --commit <full-sha> --image <test-image-id> --cli <memreduct-cli>
```

`--run` 在任何写入前拒绝：未传 `--owner-approved`、未传 `--inside-isolated-vm`、`systemd-detect-virt --vm` 未检测到 VM、或 `r14_isolated_experiment.preflight()` 仍为 blocked。当前日常宿主机上因此始终拒绝执行。

输出目录包含 `plan.json`、`records.json`、`analysis.json`、`samples.csv`、`manifest.sha256`（对上述四个核心文件逐文件 SHA-256）以及各 trial 的原始 `latency-block-<block>-<arm>.jsonl`；原始延迟文件的 SHA-256 写入 `records.json`，因此受 `manifest.sha256` 间接覆盖。

## 5. 当前预检证据（日常宿主机，只读）

- 时间：2026-12-29（本地）；基线：R19-B.1 PR #71 head `7b77014da785befdd4b2663d9c4acac6c07857f1`；
- `r14_isolated_experiment.py --preflight`：`blocked=true`；
- R19-C `--preflight` 原因：`not_isolated_vm`（`systemd-detect-virt --vm` 未检测到 VM），以及宿主预检的 `no_qemu_kvm`、`no_libvirt`、`no_accessible_container_runtime`、`no_other_vm_runtime`、`no_existing_vm_image`、`host_mem_available_below_8gib`；
- 只读观测：`MemAvailable = 1,897,132,032 B`（低于 8 GiB 门槛）；PSI some avg10 = 0.11；
- 无可用 cloud/dock 额外机器；namespaces 共享宿主内核与内存，不能作为隔离实验环境；
- 因此 R19-C 正式实验：**NOT RUN / BLOCKED**；未生成 Control/Quick/Smart 原始 CSV/JSON，未宣称任何净收益或结论。

## 6. 下一步

1. 提供一次性隔离 VM 镜像或明确授权的专用测试机（满足第 1 节要求），在 Issue #69 记录环境标识与审批；
2. 在隔离环境运行 `--preflight` → `--dry-run` → `--run --owner-approved --inside-isolated-vm`；
3. 用 `--analyze` 产出完整对照表、置信区间、安全门与异常分析，并在 Issue #69 附原始 JSON/CSV 与 SHA-256 清单；
4. 只有完整 PASS 且无安全门违规时，才作为 R20 评估依据；若 INCONCLUSIVE/FAIL，按 Issue #69 结论保持不进入 R20 高影响实验。
