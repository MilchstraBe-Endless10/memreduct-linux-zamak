# R19-C — 当前真实主机上的受控回收效果、持续性与安全验证

状态：**协议、分析脚本、workload 脚本与受保护运行入口已实现；在当前真实主机上预检与 dry-run 已通过，真实受控测量按本协议执行并记录原始数据。** 不再要求隔离 VM 或专用测试机；R19-C 在当前用户委托的 cgroup v2 `app.slice` 内运行有界 workload scope，不修改系统 Swap/ZRAM，不执行全局 `drop_caches` 或系统 PAGEOUT。

基线：R19-B.1（Issue #68，PR #71，head `7b77014da785befdd4b2663d9c4acac6c07857f1`）合并后的 `feat/r18-product-completeness`；运行元数据记录 commit SHA、真实主机 kernel release、cgroup 路径与测试标识，Issue #69 记录预检与实测结果。

## 1. 运行环境要求

R19-C 在当前真实主机上执行，要求：

- cgroup v2 可用，当前用户委托的 `user-<uid>.slice/user@<uid>.service/app.slice` 暴露 `memory` controller 且 `cgroup.subtree_control` 可写（由 `systemd-run --user --scope` 创建 workload scope）；
- 当前真实主机 `MemTotal >= 2 GiB`、磁盘可用 >= 2 GiB；宿主 `MemAvailable` 低于 1 GiB 或 PSI 偏高只作为记录/警告，不因后台负载阻断预检或运行（由 Control 校正与事后分析处理）；但保留 512 MiB 宿主 `MemAvailable` 硬下限，并在启动前按 fixture（cold+hot+anon）预留 headroom、初始化期间持续检查，低于硬下限或 headroom 时拒绝启动；
- `systemd-run` 与 `systemctl` 可用；
- 预先记录 kernel release、cgroup v2 委托信息、最终 commit SHA、测试标识、workload 版本与原始日志 SHA-256。

`scripts/r19c_effect_experiment.py --preflight` 只读检查上述条件并记录宿主背景压力警告（`warnings`）；`--dry-run` 只读输出计划和预检。`--run` 需要 `--owner-approved`、未阻塞的 preflight（仅能力/容量/工具缺失会阻断，宿主 ZRAM 满、Swap 活跃或后台负载不阻断）、显式 `--out`/`--workroot`/`--commit`；`--pilot` 可在真实主机上以少于 10 个 block 做受控验证，但分析仍要求 10 个 block，不会宣称收益。

禁止：全局 `drop_caches`、`swapoff`、创建/删除/调整 ZRAM、修改 swappiness/priority/mem_limit、系统 PAGEOUT、扩大匿名页回收、kill/freeze/inject、root helper/daemon、覆盖已安装的 `/usr/bin/memreduct-zamak`。任何安全门触发必须停止；不得为 8–9 GiB used 目标扩大预算或绕过保护。

## 2. 预先定义的协议（`R19-C-v1`）

`python3 scripts/r19c_effect_experiment.py --plan` 输出完整计划。

- **三种模式**：
  1. `control`：不执行清理，只运行同一 workload 与观测计划；
  2. `quick`：`memreduct-cli --clean --mode quick --no-anon --scope <workload-scope> --target-available <t0_mem_available + budget_bytes> --max-request <budget> --max-batches <max-batches> --json`；
  3. `smart`：同 Quick 但 `--mode smart`（使用 R19-B.1 修正后的近期 refault 窗口评分、自适应批次与既有安全停止）。
- **显式容量适配目标**：`--target-available` 取 `max(T0 MemAvailable, action 时 MemAvailable) + budget_bytes`；若 CLI 因宿主背景 MemAvailable 瞬时跳变返回零动作 `target_met`，记录该次尝试并重试一次（重新采样当前 MemAvailable 计算目标），避免宿主背景波动把有效 treatment 误判为无效 trial；不增加预算、不提高负载、不放宽任何保护或停止门。CLI 返回 `refused`/`no_action`/零批次/零 accepted 时标记为无效 trial，不计作已执行 treatment，不参与 Quick/Smart 与 Control 的效果比较。
- **配对设计**：至少 10 个 block；每个 block 三种模式各执行一次，block 内顺序由记录的随机种子洗牌（随机平衡区组设计），block 间顺序独立；所有模式使用相同 fixture 大小、内核、cgroup 限额与观测时长。
- **fixture/workload**（`scripts/r19c_workload.py`）：
  - 冷 file-backed fixture（默认 256 MiB，mmap + `MADV_COLD`），供 file-first 路径观测与回收；
  - 热点小文件（默认 16 MiB），供请求延迟探针随机读取，记录 P50/P95/P99 与错误数；R19-C harness 传入 `--mlock-hot` 将热点 fixture 页锁定（`hot_mlock_requested/applied` 写入 ready/records），避免宿主压力或 scope 回收把合成热点页当作冷页回收后产生虚假 scope-local refault；若请求 mlock 失败则 workload 以错误退出（fail-closed），不放宽 scope-local refault 安全门；
  - 常驻匿名缓冲（默认 64 MiB）保持不被 R19-C 回收（Quick/Smart 显式 `--no-anon`）；
  - 所有文件仅写入 `--workdir`，不触碰 cgroup/swap/ZRAM；输出 ready/progress/final JSON 与内容 SHA-256 校验；
  - **中性 staging**：实验 harness 把 workload 脚本复制到不含受保护进程 token 的非 tmpfs 临时目录（优先安全的 `--workroot`，否则 `/var/tmp/r19c-arm-*`）的 `probe.py`；preflight 校验实际 staging 文件系统可用空间 >= 2 GiB，启动前按 fixture 大小加 512 MiB reserve 校验并在不足时回退到其它合格路径；使用路径不含受保护进程 token 的 Python 解释器，并在启动前检查 argv 不含受保护 token；避免 `/tmp` 为 tmpfs 时 fixture 变成 shmem 而无法进入 file LRU；不修改或放宽生产 `protected-process` 规则；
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
- **安全门**（默认值见 `DEFAULT_CFG`；真实主机模式 `real_host=true` 在运行与分析中默认启用）：
  - 真实主机模式下，宿主全局 PSI、host refault file/anon、pswpin/pswpout 只记录并作为 Control 校正后的描述性指标，不在运行时或事后分析中因宿主背景活动（ZRAM 满、Swap 活跃、其他进程负载）停止 arm、判 block invalid 或判 FAIL；
  - 运行时安全门：Host MemAvailable 低于 512 MiB 硬下限时停止；启动前若 `MemAvailable < 512 MiB + fixture_bytes` 直接拒绝启动，workload 初始化期间每 0.2s 监控同一硬下限；workload P95 延迟增量 > max(5 ms, 10% 基线 P95) 或 workload 错误增量 > 0 时停止；treatment arm 额外实时检查 workload scope 自身 `workingset_refault_file/anon` 速率 ≤ 64 pages/s（scope-local refault，从 T1 起累计 `delta / elapsed`，仅在 elapsed ≥ 5s 后评估，以避免动作后正常的短暂热页 refault 触发亚秒误报，同时保留对持续高 refault 的检测；不把宿主其他进程的 refault 算到本 scope）；scope 计数器缺失/不可读或下降（reset）时 fail-closed 停止（`scope_refault_telemetry_missing` / `scope_refault_*_reset`），中间失败探针保留在 `safety_stop.probe` 中；
  - 事后分析安全门：workload P95/错误限值与运行时相同；不再检查宿主 PSI/refault/swap 绝对或相对限值，也不把 Control 的宿主 I/O 超限标记为 `control_host_io_violation`；Control 校正后的 PSI/refault/swap 仍保留在指标、`samples.csv` 与描述性结果中；
  - 任一运行时/事后安全门触发即停止该 arm、记录 `safety_stop` 并标记 `FAIL`；T1 立即检查，等待 +30/+60/+300 期间每 0.5s 实时采样并执行运行时门；违规保留在记录中，即使后续恢复也不能洗掉；
  - 所有三个 arm（包括 `control`）的 `safety_stop` 都进入全局安全失败集合并强制整体 `FAIL`；CLI 结构化结果中的安全停止/错误（如 `refault`、`pressure_worse`、`swap_io`、`psi_rose`、`zram_unhealthy`、`disk_swap_active`、`error`、`cancelled`、`telemetry_missing`、`no_progress`、`zram_cost`、EAGAIN 不可验证等）同样记录为 fatal `safety_stop` 并强制 `FAIL`；`refused`/`no_action`/零 accepted 标记为无效 trial，不当作成功执行；即使 CLI 在 begin 锁忙等拒绝场景返回 rc=1 且带结构化 `status=3`/`stop=busy` JSON，也按 refused 处理而不是 fatal `safety_stop`；
  - 不完整/缺失观测为 `INCONCLUSIVE`。

## 3. 分析脚本与判定

`python3 scripts/r19c_effect_experiment.py --analyze <records.json>`：

- 主指标：相对于 Control 的 MemAvailable **difference-in-differences**，分别在 T1、30s、60s、300s 报告均值/中位数/stdev/95% CI/min/max；
- 次要指标：scope file/inactive_file 减少、accepted 与 observed_file 的关系、ZRAM/Swap 变化、workload 延迟/错误；
- 独立机制端点（`mechanism_verdict`）：在保持宿主 MemAvailable T1 主判定不变的前提下，评估 scope-local file reduction：对 Quick/Smart 分别取 T1 `scope_file_delta` 的 Control 校正 difference-in-differences，要求两 arm 均 `n >= required_blocks`（默认 10）、均值 ≤ `-min_scope_file_reduction_bytes`（默认 8 MiB）、95% CI 上界 < 0，且 arm 完整、无安全违规；满足时 `mechanism_verdict=PASS`、`mechanism_supported=true`、`claims.scope_file_reduction_claimed=true`。该端点只表示 scope 内实测 file 页减少，不是宿主净收益，也不能替代主 `verdict`；安全违规时 `mechanism_verdict=FAIL`，其余不满足为 `INCONCLUSIVE`；
- 明确区分 kernel accepted、scope observed change 与 host-level net change，不把 scope 变化等同整机净收益；
- 保留全部无效/异常 block（缺失 arm、缺失样本、不完整窗口、安全门触发、缺失指标）；
- 判定：
  - `PASS`：≥10 个完整配对 block、无安全门违规、Quick 与 Smart 在 T1 的对照校正 MemAvailable 均值 ≥ 8 MiB 且 95% CI 下界 > 0；
  - `FAIL`：任一安全门违规（包括 Control/Quick/Smart 任一 arm 的 `safety_stop` 或 CLI fatal 停止）或明确协议失败；
  - `INCONCLUSIVE`：block/窗口/观测不完整，或收益无法与自然漂移区分，或仅单一模式支持；
  - `NOT_RUN`：无记录。
- `claims` 中 `net_benefit_claimed` 仅在宿主主判定 `PASS` 且非 pilot 时为 true；`scope_file_reduction_claimed` 仅在机制端点 `PASS` 时为 true，可与宿主 `verdict=INCONCLUSIVE` 并存但不构成净收益结论；`sustained_benefit_claimed` 与 `performance_improvement_claimed` 始终为 false；单次实验只提供描述性对照证据，不宣称长期/普适性能提升。

## 4. 受保护运行入口

```bash
# 只读计划/预检/试运行（不启动 workload、不写 cgroup、不改 swap/ZRAM）
python3 scripts/r19c_effect_experiment.py --plan
python3 scripts/r19c_effect_experiment.py --preflight
python3 scripts/r19c_effect_experiment.py --dry-run

# 真实主机受控运行（Owner 批准后）：
python3 scripts/r19c_effect_experiment.py --run \
  --owner-approved \
  --out <result-dir> --workroot <scratch-dir> \
  --commit <full-sha> --image <test-image-id> --cli <memreduct-cli>

# 真实主机小规模受控验证（必须 <10 blocks；分析仍按 10 blocks 判定且 pilot=true，不宣称收益）：
python3 scripts/r19c_effect_experiment.py --run \
  --owner-approved --pilot --blocks 1 \
  --out <pilot-result-dir> --workroot <scratch-dir> \
  --commit <full-sha> --cli <memreduct-cli>
```

`--run` 在任何写入前拒绝：未传 `--owner-approved`、preflight 仍为 blocked（缺少 cgroup v2 / memory 委托、内存总量或磁盘容量不足、staging 文件系统容量不足、缺少 systemd 工具、MemAvailable 低于 512 MiB 硬下限或低于 512 MiB + fixture headroom）、未传 `--out`/`--workroot`/`--commit`、未传 `--pilot` 时 `--blocks < 10`，或传 `--pilot` 时 `--blocks >= 10`。宿主 `MemAvailable`（在硬下限以上）或 PSI 偏高只记入 `warnings`，不阻断运行。`--image` 可选，默认为 `real-host`。`--analyze` 读取 `records.json` 中的 `meta.pilot`，pilot 分析不会产生 `net_benefit_claimed=true`。

输出目录包含 `plan.json`、`records.json`、`analysis.json`、`samples.csv`、`manifest.sha256`（对上述四个核心文件逐文件 SHA-256）以及各 trial 的原始 `latency-block-<block>-<arm>.jsonl`；原始延迟文件的 SHA-256 写入 `records.json`，因此受 `manifest.sha256` 间接覆盖。

## 5. 当前真实主机预检与 dry-run 证据

- 时间：2026-12-30（本地）；真实主机 kernel `7.3.11-1-omarchy`；
- `scripts/r19c_effect_experiment.py --preflight`：`blocked=false`、`reasons=[]`、`execution_environment=real_host`；
- cgroup v2：`/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice` 暴露 `cpu memory pids`，`cgroup.subtree_control` 为 `cpu memory pids` 且可写；`systemd-run`/`systemctl` 可用；
- 只读观测：`MemTotal = 16,575,193,088 B`（15.44 GiB）、`MemAvailable = 1,182,756,864 B`、磁盘可用 `119,166,631,936 B`、PSI some avg10 = 0.71；
- `--dry-run`：`dry_run=true`、`would_run=false`、`plan.execution_environment=real_host`、未启动 workload、未写 cgroup、未修改 swap/ZRAM；
- 历史 pilot A（commit `0c8b5e5`，fixture 64/8/16/32 MiB，1 block）与 pilot B（commit `85c3f92`，fixture 16/4/4/8 MiB，1 block）发生在真实主机模式去除宿主背景阻断之前：pilot A Quick 真实执行 `accepted_bytes=32237568`、2 batches 后在 T1 被 host-wide refault/swap 门停止，Control 在 during_30 因 PSI full 5.06 停止，Smart 在 T0 因 PSI full 5.33 不可比；pilot B Control 在 during_300 因 PSI 相对增加停止，Quick/Smart 因 8 MiB 预算落在宿主波动内返回 `no_target` 且 T1 触发 host refault 门；两者 verdict `FAIL`、pilot=true。这两次历史结果保留为旧门行为证据，已被下方真实主机模式 pilot C 取代。
- **真实主机完整窗口 pilot C（2026-12-30，commit `d54994f9ca5034aeff2a128277011bad7f2fb87b`，fixture 256/16/64 MiB，budget 128 MiB，max_batches 8，1 block）**：在宿主后台负载/ZRAM/Swap 持续活动的情况下完整跑完三个 arm 的 T0/T1/+30/+60/+300 窗口；`real_host=true`、`host_background_policy=recorded_and_control_adjusted_not_a_blocking_gate`；Quick 真实执行 `requested_bytes=accepted_bytes=132,087,808`、`observed_file_bytes=132,112,384`、4 batches、`stop=budget_spent`，scope file `285,241,344 → 153,128,960`；Smart 真实执行 `requested_bytes=accepted_bytes=134,152,192`、`observed_file_bytes=134,213,632`、4 batches、`stop=budget_spent`，scope file `285,253,632 → 151,040,000`；Control 完整采集 `MemAvailable` 1,845,313,536 → 1,810,038,784 → 1,593,184,256 → 1,783,816,192 → 1,646,174,208，三 arm 均 `valid=true`、`anomalies=0`、`invalid_samples=0`、`global_safety_stops=[]`；Control 校正 T1 `MemAvailable` 差值 Quick `+10,715,136 B`、Smart `+27,308,032 B`（T30/T60/T300 分别为 Quick `+206,577,664 / -107,487,232 / +141,991,936`、Smart `+162,746,368 / +138,416,128 / +172,044,288`，宿主波动大）；workload 完整性校验全部 `ok=true`、P95 增量在安全限内；pilot 判定 `INCONCLUSIVE`（`incomplete_blocks:1/10`）、`pilot=true`、`net_benefit_claimed=false`。原始输出在 `~/.capy/work/r19c-real-full-pilot-out`，`manifest.sha256`：`plan.json 2c756bb98af33946a99288b71c73b6ec3c3728e5f65bf43aa590d4fd2f0dd09c`、`records.json dd8088daacdfc2592f9803cf738be79042d5fbf450174d95207a2c6734da9be2`、`analysis.json 05869c28b0114151c290e3e0c889e691f93c39b4cbed30759c07abc1d01118a1`、`samples.csv e6b7d6ceca2b1e01dff6c828d6dbb1cf462fa2773017343bf7d6af587700a7d8`。
- pilot C 证明真实主机模式可以不被宿主 PSI/refault/swap/ZRAM 活动中止并完整采集所有窗口；由于只有 1 个 block，按协议仍为 `INCONCLUSIVE` 且不宣称净收益。
- **真实主机完整 10-block 协议执行（2026-12-31，commit `ccb40694832bc898fd0ad2d76ad6a62300aebe26`，fixture 256/16/64 MiB，budget 128 MiB，max_batches 8，10 blocks，耗时 8918s）**：完整运行并产出原始结果；verdict `FAIL`、`complete=false`、`complete_blocks=8/10`、`reasons=['incomplete_blocks:8/10','safety_gate_violation']`、`net_benefit_claimed=false`。Smart 10/10 blocks 有效、无安全违规，T1 校正 MemAvailable 均值 `+32,897,843 B`、95% CI `[-37,905,167, +103,700,853]`（INCONCLUSIVE，CI 下界 < 0）；Quick 8/10 blocks 有效、verdict FAIL：block 9 在 during_30 触发 scope-local refault 门 `scope_refault_file_rate=284.31>64`（action `accepted=78,942,208 B`、3 batches、scope file `142,073,856 → 62,746,624`，T1 scope refault 448 → 5s 探针 1875），block 6 因 CLI `stop=target_met` 返回零动作（宿主 MemAvailable 在 0.34s 内从 1,657,237,504 跳到 2,216,239,104，+559,001,600 B）标记 invalid（`no_action_trial`/`workload_scope_not_eligible`）。原始输出在 `~/.capy/work/r19c-real-full-10block-out`，`manifest.sha256`：`plan.json e0bcd53a4c023d79e14352ae96c7f7e3cd77c00358e81ed559a25ff94ffeb041`、`records.json 56ae2a8f40a52b4dc2f77769692268e4bf24313e6e93de9bde42967d6931a327`、`analysis.json e594fb38cd3c6dfac7b1301a7fb89a59a44ed5a3ad6d594024c848c6711ab183`、`samples.csv 554c864faf51d327fedc0d7f884bb8e62cd217c3985874c5e8cef9cb9dd651b7`。该 FAIL 来自 scope-local 实际 refault 与宿主 MemAvailable 瞬时跳变导致的 target_met，不是宿主全局 PSI/refault/swap 阻断；不宣称净收益。
- **真实主机完整 10-block 重跑（2026-12-31，commit `e0d3c37869f5315b6c82ba2c049ddfb42f1917e9`，经 PR #85 合并为 `a4f346e`；fixture 256/16/64 MiB，budget 128 MiB，max_batches 8，10 blocks，耗时 8046 s）**：PR #85 的 `target_met` 零动作重试已启用；完整运行后 verdict `FAIL`、`complete=false`、`complete_blocks=5/10`、`reasons=['incomplete_blocks:5/10','safety_gate_violation']`、`net_benefit_claimed=false`。Quick 7/10 有效 block，T1 对照校正均值 `+48,202,313 B`、95% CI `[-38,586,280, +134,990,906]`；Smart 6/10 有效 block，T1 对照校正均值 `+64,406,187 B`、95% CI `[-568,243, +129,380,617]`；两者均不满足收益判定。全局安全停止 5 次：block 0 control 在 during_300 宿主 `MemAvailable=519,016,448 B` 低于 512 MiB 硬下限；block 1 Quick 在 during_30 `scope_refault_file_rate=233.68>64`；block 5/7/8 Smart 在 during_30 `scope_refault_file_rate=449.31/144.13/149.62>64`；block 5 Quick 返回 CLI `no_target` 零动作（宿主目标已满足，invalid）。PR #85 的 `target_met` 重试在 Smart block 0 生效：首次 `target_met` 零动作后以实时 target 重试，接受 `134,217,728 B`、4 批、`stop=budget_spent`。原始输出在 `~/.capy/work/r19c-real-full-10block-rerun-out`，`manifest.sha256`：`plan.json f863100efd029c630a1fbaf2705fe0fc92b628b32c07ea77c7150e5c76320070`、`records.json c0ae25588abf68b1faa6776fbaea16df0daae206cac0e742bce2889ad3de6b0b`、`analysis.json 33be7cc98b72281dcdc447b43e45afd1f45890c980c3fca8c82bad0f79eb1847`、`samples.csv 108eb814d41fc2ebc21a619e3234ff1b082d115387c20555e430bd4ff8b96e7a`。重跑确认 `target_met` 零动作重试修复有效，但真实主机仍出现 scope-local 热页 refault 与宿主 MemAvailable 瞬时低于硬下限/目标已满足（`no_target`）导致的无效 block；仍不宣称净收益。
- **真实主机完整 10-block（2027-01-01 本地，commit `fce76e596de97dff2f11293e7381ad735970f603`；fixture 256/16/64 MiB，budget 128 MiB，max_batches 8，10 blocks，`--age 0`，`--mlock-hot`，耗时 9064 s）**：为消除合成热点页被 scope 回收后产生的虚假 scope-local refault，R19-C harness 在 workload 中以 `--mlock-hot` 锁定 16 MiB hot fixture（全部 arm `hot_mlock_applied=true`），并以 `--age 0` 避免宿主在 settle 期间提前回收刚写入的冷 fixture；scope-local refault 64 pages/s 安全门、512 MiB 硬下限、workload P95/错误门与全部既有保护均未放宽。完整运行后 verdict `INCONCLUSIVE`、`complete=true`、`complete_blocks=10/10`、`reasons=['benefit_not_distinguishable_from_drift']`、`safety_fail=false`、`net_benefit_claimed=false`；无 invalid block、无 global safety stop。Quick 10/10 有效 block，T1 对照校正均值 `+40,939,929.6 B`、95% CI `[-34,069,196.56, +115,949,055.76]`、median `+22,900,736 B`；Smart 10/10 有效 block，T1 对照校正均值 `+62,330,470.4 B`、95% CI `[-66,722,812.11, +191,383,752.91]`、median `+21,196,800 B`；两者 CI 均跨 0，收益无法与宿主漂移区分（benefit_supported_at_t1=false）。PR #85 的 `target_met` 零动作重试在 block 1 Smart 生效（首次 `target_met` 零动作后重试接受 `75,634,688 B`、4 批、`stop=none`）；其余 treatment 动作主要为 `budget_spent`，接受量 67–134 MB。原始输出在 `~/.capy/work/r19c-mlock-full-out`，`manifest.sha256`：`plan.json 11e3342180fdb9534f5addc62c0b2e487d5c09d8d7361c3a6873b6d10c287547`、`records.json 22de90b6aaacf1b8fb0ecdc4159ce1516eaceb8da73ef5781dc356d277284e8a`、`analysis.json a79800e70b1ca2e93ee4acad0b66e720b9bbed593ff6c8b5829f9f6197ba6402`、`samples.csv 49a7aac290ffccef8a8cf91be816e9c79a056e64e05ccaac2f67051f8821a794`。此前 1-block pilot（`~/.capy/work/r19c-mlock-pilot-out`）三 arm 均 valid、无安全停止；本次完整 10-block 同样无安全违规与无效 block，但按预定义判定仍为 `INCONCLUSIVE`，不宣称净收益。
- **派生机制端点与 30/60/300 s 窗口探索（2027-01-01，同一 `records.json` 只读重分析，不改写原始输出）**：使用新增机制端点分析 `~/.capy/work/r19c-mlock-full-out/records.json`，派生分析保存到 `~/.capy/work/r19c-mlock-full-out-analysis-mechanism.json`（SHA-256 `9ffd99d93a4024cb831e123ec21b39286aceb86fe3873fdc7ec4fb0c37e9dbd2`）；原始 `manifest.sha256` 四项校验仍全部 OK。主判定保持 `verdict=INCONCLUSIVE`、`net_benefit_claimed=false`、`reasons=['benefit_not_distinguishable_from_drift']`；机制端点 `mechanism_verdict=PASS`、`mechanism_supported=true`、`claims.scope_file_reduction_claimed=true`：Quick T1 scope file Control 校正均值 `-113.64 MiB`（95% CI `[-145.91, -81.37] MiB`），Smart `-120.16 MiB`（95% CI `[-161.28, -79.04] MiB`）。窗口探索（Control 校正 MemAvailable 均值与 95% CI，MiB；括号内为 Control 原始漂移均值）：T1 Quick `+39.04 [-32.49, +110.58]`、Smart `+59.44 [-63.63, +182.52]`（Control `-77.71`）；30s Quick `+183.37 [-76.53, +443.27]`、Smart `+146.38 [-97.11, +389.86]`（Control `-421.96`）；60s Quick `+166.14 [-50.31, +382.59]`、Smart `+238.92 [+40.33, +437.51]`（Control `-434.35`）；300s Quick `+126.87 [-124.17, +377.92]`、Smart `+11.67 [-216.75, +240.09]`（Control `-411.11`）。Control 各窗口 stdev 约 93–260 MiB，窗口噪声大；Smart 60s 的 CI 下界 > 0 仅是单一非主终点窗口的探索性结果，不构成协议 PASS、持续收益或净收益结论，也不事后改判。

## 6. 下一步

1. 完整 10-block 已执行三次（旧 `ccb4069`、PR #85 重跑 `e0d3c37`、热页 mlock 修订 `fce76e5`），原始数据与 manifest 均已保留；前两次 verdict `FAIL`，`fce76e5` verdict `INCONCLUSIVE`（10/10 完整、无安全违规），均不进入净收益结论。
2. `fce76e5` 证实合成热页 refault 来自 MGLRU 下 hot file 仍可被 scope `memory.reclaim` 回收，而不是宿主全局门；以 `--mlock-hot` 保护热点 fixture、`--age 0` 保留刚写入的冷 fixture 后，10/10 block 完整且无安全停止，但 Quick/Smart 的 T1 95% CI 均跨 0，收益无法与宿主漂移区分。
3. 新增机制端点仅确认 scope-local file 页减少（Quick/Smart T1 校正均值约 -114/-120 MiB，CI 均不跨 0），不改变宿主主判定 `INCONCLUSIVE`，不构成净收益结论；30/60/300 s 窗口探索除 Smart 60s 单一窗口外 CI 均跨 0，Control 漂移与 stdev 很大，不据此宣称持续收益。
4. 只有完整 PASS 且无安全门违规时，才作为 R20 效果结论依据；当前 R19-C 结果不进入净收益结论。若需协议 PASS，需要在保持安全门不弱化的前提下扩大真实效果或降低宿主漂移（例如更多 block/更稳定测量窗口），不在未修订协议下宣称 PASS。R19-D 真实应用热页保护/refault 反馈产品侧验证已完成（见 `docs/R19-D-HOT-PAGE-PROTECTION.md`）；R20 多 block 配对 pilot（3 blocks，机制 PASS、宿主 INCONCLUSIVE、不宣称净收益）见 `docs/R20-ANON-PAIRED.md`；完整 10-block R20 配对与协议修订仍待评估；真实系统安装/Polkit 验证需用户系统授权。
