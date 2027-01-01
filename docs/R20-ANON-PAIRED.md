# R20 — 匿名页/ZRAM opt-in 路径多 block 配对对照

状态：**配对实验脚本、确定性测试与真实主机 3-block pilot 已执行；宿主净收益结论保持不宣称，未发布新版本，v0.4.0-beta.2 的已发布生产二进制与 tarball 未改变。**

基线：`main` `b9cf16cb5701bb1f76dd718f8b703ae6565465ae`（PR #90 合并后）；实验脚本提交 `c29d15735b4d554d8a6c9471a9eb145703df87e5`。Issue #69 / Issue #73。

## 1. 背景与目标

R20 此前只做了单 scope 的 1 批与 3 批真实匿名页验证（`~/.capy/work/r20-real-2/cli.json`、`~/.capy/work/r20-real-multi-1/cli.json`），没有配对 Control，也没有多 block 的宿主 `MemAvailable` 对照校正统计。R20 多 block 配对对照的目标是：

- 在同一真实主机上，以随机平衡 block 同时运行 Control（不清理）与 Anon（`memreduct-cli --clean --mode smart --allow-anon`），两者使用相同的自有有界 workload scope、相同的匿名 fixture 与相同的 priming/观测时间表；
- 用 Control 校正自然漂移，分别报告 T1、+30s、+60s、+300s 的宿主 `MemAvailable` 差分变化，以及 scope-local 匿名页减少机制端点；
- 保持既有安全边界：只操作普通用户委托 cgroup v2 `app.slice` 下自有有界 `app-*` scope，不修改宿主 Swap/ZRAM 配置，不执行 `swapoff`、`drop_caches`、系统 PAGEOUT、kill/freeze/inject，不新增 root helper/daemon，不安装或覆盖系统文件；
- pilot/少于 10 个配对 block 的运行不宣称宿主净收益；机制端点只表达 scope-local 匿名页减少，不等于整机净收益。

## 2. 实验脚本

`scripts/r20_anon_paired_experiment.py`：

- `--plan`、`--preflight`、`--dry-run`、`--analyze` 均为只读，不启动 workload、不写 cgroup、不触碰 Swap/ZRAM；
- `--run` 需要 `--owner-approved`、`--out`、`--workroot`、`--commit`、可执行 `--cli` 且 preflight 未阻塞；少于 10 blocks 必须显式 `--pilot`，`--pilot` 与 10 blocks 互斥；
- 每个 block 包含 `control` 与 `anon` 两个 arm 各一次，顺序由记录 seed 随机决定；
- 每个 arm 在自有 `app-r20-anon-*` 临时 scope 中启动同一 `scripts/r19c_workload.py` workload：cold 1 MiB、hot 1 MiB（harness mlock，仅用于稳定延迟探针）、anon 96 MiB；hot/cold 文件低于产品 file 候选门槛，避免 file 回收干扰匿名页机制；
- 通过仅写入该临时 scope 的 `memory.high`（默认 80 MiB）并在 `inactive_anon` 达到下限（默认 40 MiB）后立即恢复 `max`，生成稳定的 `inactive_anon`；priming 结果写入 record，失败则本 arm 标记 invalid；不修改宿主任何设置；
- Anon arm 动作：`memreduct-cli --clean --mode smart --allow-anon --scope <workload-scope> --target-available <max(T0 MemAvailable, action-time MemAvailable) + budget> --max-request 64M --max-batches 3 --json`；Control arm 只等待相同动作时长；
- 观测：T0（动作前）、T1（动作后）、+30s、+60s、+300s 采集 host/scope/workload 指标；T0 的 workload 延迟窗口从 priming 完成之后开始，避免把 `memory.high` priming 瞬间的调度尖峰当作基线；窗口带单调时钟起止与样本数，不完整窗口标记 unknown；
- 主要宿主终点：T1/30/60/300s 的 Control 校正 `MemAvailable` 差分均值/中位数/stdev/95% CI；机制端点：T1 Control 校正 `scope_anon_delta`（负值表示减少），要求至少 `min_mechanism_blocks=3` 个有效配对且 95% CI 上界 < 0、均值 ≤ -8 MiB；
- 安全门：scope-local refault（file/anon，>64 pages/s 或 counter reset/缺失）、workload P95/errors、宿主 `MemAvailable` 512 MiB 硬下限在运行时实时检查并停止；宿主背景 PSI/refault/swap/ZRAM/disk-swap 记录并按 Control 校正作描述性报告；
- 输出：`plan.json`、`records.json`、`analysis.json`、`samples.csv`、各 trial 原始 `latency-block-<block>-<arm>.jsonl` 与 `manifest.sha256`。

## 3. 测试覆盖

`tests/test_r20_anon_paired.py`（15 tests）覆盖：

- `--plan`/`--dry-run` 只读、arm/priming/allow-anon 契约与无净收益声明；
- `--run` 的 `--owner-approved`/路径/`--commit`/可执行 CLI/preflight 阻断/block 数规则守卫，拒绝时不创建输出目录；
- `prime_inactive_anon` 的 `memory.high` 写入、`inactive_anon` 阈值、恢复 `max` 以及失败时仍恢复 `max`；
- CLI 分类（`refault_high`/`refault_unknown` fatal、`no_anon` refused、`budget_spent` 有效）；
- 分析器：空记录 `NOT_RUN`、3-block pilot 机制 PASS 但宿主 `INCONCLUSIVE` 且不宣称净收益、10-block 合成信号可支持宿主 PASS、safety stop 导致 `FAIL` 并清除 claim、缺失指标破坏配对；
- 静态断言脚本使用 `--allow-anon` 且不含 `--no-anon`。

## 4. 真实主机 3-block pilot 结果（2027-01-01 本地）

运行命令：

```bash
python3 scripts/r20_anon_paired_experiment.py --run --owner-approved --pilot --blocks 3 \
  --out ~/.capy/work/r20-anon-paired-3block-pilot \
  --workroot ~/.capy/work/r20-anon-paired-3block-pilot-work \
  --commit ecdcd27d783d542f290bf52b73de1df6b53c2c0d \
  --cli <memreduct-cli>
```

- 实验脚本 commit `ecdcd27d783d542f290bf52b73de1df6b53c2c0d`；CLI 为 R19-D 产品代码构建（native 与 `main` `b9cf16c` 相同），SHA-256 `a5b812fb5ed9ecae6d30887b3b37745919f9622f223b17def6902f846d673427`。
- 运行耗时约 1812 s；6 个 arm 全部 valid，无 invalid sample、无 anomaly、无 global safety stop；`safety_fail=false`。priming 后 `inactive_anon`：Control `64.09/65.46/64.12 MiB`（均值 64.56 MiB），Anon `62.49/66.56/63.44 MiB`（均值 64.17 MiB），全部恢复 `memory.high=max`。
- Anon arm 三个 block 均 `allow_anon=1`、`anon_policy=opt_in`、3 batches、`stop=budget_spent`；`requested=accepted` 分别 `37,858,304 / 40,275,968 / 38,457,344 B`；`observed_anon_bytes` 分别 `37,691,392 / 40,103,936 / 37,998,592 B`；`scope_anon_delta_bytes` 分别 `-37,691,392 / -40,046,592 / -37,998,592 B`；`scope_swap_delta_bytes` 分别 `+37,707,776 / +40,079,360 / +38,035,456 B`；`scope_refault_anon_pages` 分别 `95 / 139 / 117`。
- 宿主 `MemAvailable` 原始变化（相对 T0，均值/95% CI，MiB）：Control T1 `-5.03 [-115.97, +105.92]`、30s `-49.78 [-267.08, +167.52]`、60s `-33.91 [-472.43, +404.60]`、300s `-231.95 [-1000.49, +536.58]`；Anon T1 `+49.72 [-89.03, +188.46]`、30s `-58.80 [-309.33, +191.73]`、60s `+180.42 [-776.33, +1137.17]`、300s `+271.38 [-1042.26, +1585.02]`。Control 校正后 Anon 的 `MemAvailable` 差分均值（MiB）T1 `+49.72 [-89.03, +188.46]`、30s `-58.80 [-309.33, +191.73]`、60s `+180.42 [-776.33, +1137.17]`、300s `+271.38 [-1042.26, +1585.02]`；所有时间点 95% CI 均跨 0，宿主收益无法与漂移区分。
- 机制端点（Control 校正，T1）：`scope_anon_delta` 均值 `-39,126,357.3 B`（`-37.31 MiB`），95% CI `[-42,330,705.2, -35,922,009.5] B`（`[-40.37, -34.26] MiB`）；`scope_inactive_anon_delta` 均值 `-39,053,994.7 B`（`-37.24 MiB`），CI `[-42,465,414.3, -35,642,575.0] B`；`scope_swap_current_delta` 均值 `+39,115,434.7 B`（`+37.30 MiB`），CI `[+35,894,552.0, +42,336,317.4] B`。`mechanism_verdict=PASS`、`mechanism_supported=true`、`claims.scope_anon_reduction_claimed=true`，仅表示 scope-local 匿名页减少/转入 swap，不是宿主净收益。
- 其他 T1 观测（Control 校正均值）：host `swap_used_delta` `+42,653,013 B`、`zram_orig_delta` `+42,464,597 B`、`zram_used_delta` `+722,261 B`、`zram_compr_delta` `+1,724,288 B`（CI 跨 0）、`pswpout_pages_per_s` `+8363.9`、`psi_some_avg10_delta` `0`、`refault_anon_pages_per_s` `-868.1`（CI 宽）、`workload_p95_ms_delta` `-0.1085 ms`（CI `[-0.7715, +0.5544]`）、`workload_errors_delta` `0`；未观测到 scope refault 安全违规或 workload 错误。
- 判定：`verdict=INCONCLUSIVE`、`reasons=['incomplete_blocks:3/10','pilot_only_no_benefit_claim']`、`complete_blocks=3/10`、`safety_fail=false`、`net_benefit_claimed=false`、`sustained_benefit_claimed=false`、`performance_improvement_claimed=false`。原始输出：`~/.capy/work/r20-anon-paired-3block-pilot`；`manifest.sha256`：plan.json `9a6d10800c276009d430cbd8fc56d7e36b1c42174a05e2a2751e0b42d0776a05`、records.json `a43ead83323de1d98d62dfde6fb93372c9d6d34699d0bf1a415111eb585f8741`、analysis.json `f289801c2ece64aa4bffca65a083a9762fd6ab3aed9d6382da793ca048dd8b23`、samples.csv `cbd340ceb35808a50980360d79afc1af80787dba77e098d21c06438deabd834e`。
- 运行前修正：初版 T0 延迟窗口包含 priming 瞬间，导致 block 0 Control T0 P95 被 priming 尖峰抬高，Control 校正后的 P95 差出现虚假安全违规；已将 T0 延迟窗口起点改为 priming 完成后并重新运行 3-block pilot（最终结果如上）。修正前输出归档在 `~/.capy/work/r20-anon-paired-3block-pilot-prefix`，不用于最终结论。

## 5. 限制与下一步

- 3-block pilot 仅用于验证配对脚本、priming 与机制端点；少于预定义 10 个配对 block，宿主 verdict 为 `INCONCLUSIVE`，不宣称净收益、持续收益或性能改善。
- 宿主 `MemAvailable` 受后台波动影响大（本 pilot 各时间点 Control 校正 95% CI 均跨 0）；需要完整 10-block 配对才可能支持宿主收益判定。
- 机制端点确认 scope-local 匿名页减少约 37.3 MiB（Control 校正 T1，95% CI 不跨 0），同时 scope swap 与宿主 swap/ZRAM 观测相应增加；这不是整机净收益或压缩率/延迟结论。
- 未修改宿主 Swap/ZRAM 配置、未执行 `swapoff`、`drop_caches` 或系统 PAGEOUT；未安装或覆盖系统文件；未发布新版本，v0.4.0-beta.2 已发布生产二进制与 tarball 未改变。
- 下一步：在保持安全门不弱化前提下评估是否执行完整 10-block R20 配对协议；真实系统安装/Polkit 验证仍需用户系统授权；之后继续 UI parity 与历史 Issue 清理。
