# R20 — anon/ZRAM 路径 fail-closed 与最近 refault_anon 窗口

基线：`feat/r18-product-completeness` @ `effeb9d2dc93b9a552c13c6ef2d1170c4899307e`（R19-C PR #72 合并后）；Issue #73。

> R21（Issue #77）更新：`allow_anon` 默认改为关闭，需显式 opt-in（CLI `--allow-anon` / GUI Smart/Deep 确认页）；R20 阈值与 fail-closed 行为描述保留为基线记录，见 `docs/R21-PRODUCTIZATION.md`。

## 背景与范围

R19-B.1（PR #71）修复了 file-first 候选把生命周期 `workingset_refault_file` 当近期风险的误用；R19-C（PR #72）合并了效果实验协议与受保护运行入口，现按 Owner 指示改为在当前真实主机的用户委托 cgroup v2 范围内执行受控验证。

R20 只在 Architecture A 边界内做本地、可逆的代码与确定性测试：

- 普通用户、现有 per-scope cgroup v2 `memory.reclaim` 路径；
- 不修改系统 Swap/ZRAM 配置，不执行 `swapoff`，不创建/删除 ZRAM，不写全局 `drop_caches`，不执行系统 PAGEOUT；
- 不新增 root helper/daemon，不杀/冻结/注入进程，不发布或覆盖 `/usr/bin/memreduct-zamak`；
- 真实匿名页/ZRAM 效果验证按真实主机受控入口与显式 opt-in 执行；不修改宿主 Swap/ZRAM 配置，不执行系统 PAGEOUT；未运行前不补造数据；
- 不承诺或强制达到 8–9 GiB used 目标，不把 scope anon 变化或 ZRAM delta 宣称成整机净收益。

## 实现

### 1. 最近 `workingset_refault_anon` 有界窗口

- `pc_scan_scopes()` 在原有的 per-scope 有界窗口（`PC_REFAULT_WINDOW_MS = 250` ms，按 scope 自身实际 `sampled_ms` 归一化）中同时采样 `workingset_refault_anon`：
  - 记录 `refault_anon_before_pages` / `refault_anon_after_pages` / `refault_anon_delta_pages` / `refault_window_ms`；
  - 使用 `mr_ra_counter_delta()` 检测 counter reset/decrease，缺失、reset、截断、scope 消失/替换（`(st_dev, st_ino)` 变化）均置 `-1`（unknown）；
  - 生命周期 `workingset_refault_anon` 仅作为审计快照，不进入风险公式；
  - 不再使用 `swapcached` 作为候选加分（`SwapCached` / `swapcached` 仅保留观测，不进入匿名评分或排序）。
- 执行阶段：`pc_execute_action()` 为匿名批次记录 scope 自身 `workingset_refault_anon` before/after/delta，未知或 reset 时失败关闭（`refault_unknown`）；同时检查 host `workingset_refault_anon` before/after，未知/reset 或超过 32 MiB/批次门时阻断匿名阶段。既有 file 路径的 refault 守卫保持不变。

### 2. 匿名候选评分纯函数

`native/reclaim_score.h` 新增：

- `mr_rs_anon_config_default()`：默认 `min_inactive_anon_bytes = 16 MiB`、`refault_ratio_centi = 1000`（10%/s）、`psi_skip_centi = 1500`、`psi_penalty_centi = 800`；
- `mr_rs_anon_reason_name()`：`ok`、`no_anon`、`active_dominated`、`refault_high`、`local_psi_high`、`telemetry_missing`、`refault_unknown`、`low_score`；
- `mr_rs_anon_scope_score()`：纯函数，无 I/O、无时钟、无环境变量，输入仅为调用方传入的测量值：
  - `inactive_anon` / `active_anon` / `anon_bytes` 缺失（负值或 `anon_bytes <= 0`）→ `telemetry_missing`；
  - `refault_delta_pages < 0`、`refault_window_ms <= 0`、`page_size <= 0` → `refault_unknown`；
  - `inactive_anon < min_inactive_anon_bytes` → `no_anon`；
  - `active_anon > 0 && inactive_anon < active_anon / 8` → `active_dominated`；
  - `local_psi >= psi_skip_centi` → `local_psi_high`；
  - 最近窗口 refault 速率（饱和乘法防溢出）相对当前 `anon_bytes` 的比例 `>= 1000` → `refault_high`；
  - 分数从 `inactive_anon` 开始，扣除 active 惩罚、按最近 refault 比例折扣、`local_psi > 800` 时减半；`<= 0` → `low_score`；
  - `SwapCached` 不参与输入或分数。

`native/product_clean.c` 的匿名阶段改用该纯函数评估每个 scope，不再使用旧的 `swapcached / 8` 加分和分散阈值；未知/高 refault 不再静默通过，候选审计记录 `phase = "anon"` 与原因。

### 3. 候选审计与冻结 ABI

- `struct mr_pc_candidate_audit` 末尾追加（未改动冻结的 `struct mr_pc_result` / `struct mr_pc_result_v2` 布局）：
  - `phase[16]`（`"file"` / `"anon"`）；
  - `inactive_anon`、`active_anon`、`anon_bytes`；
  - `refault_anon_pages`、`refault_anon_before_pages`、`refault_anon_after_pages`、`refault_anon_delta_pages`、`refault_anon_window_ms`、`refault_anon_rate_bytes_per_s`、`refault_anon_ratio_centi`。
- `mr_pc_candidates_json()` 输出新字段并保留既有 file 候选字段；`mr_pc_candidates_text()` 输出 `phase=anon`、最近 `refault_anon` before/after/delta/window 与 `anon_refault_high` / `anon_refault_unknown` 计数；GUI/CLI 既有候选 JSON 消费路径不变。
- 匿名候选选择仍使用既有 `pending_candidate_reason` / `pending_candidate_score`（选中时为 `ok` 与对应分数）；未知/高 refault 且无可用候选时设置匿名阻断原因与 stop（`refault_unknown` / `refault_high` / `telemetry_missing`），零批次拒绝。

### 4. 执行器 `anon_reclaim.c` fail-closed

- 每批 `workingset_refault_anon` 检查：
  - 写入前检查该批 before 样本：字段缺失或相对上一已观测值 decrease → `MR_ANON_STOP_MEASUREMENT_UNAVAILABLE`，不执行写入；
  - 写入后检查 `sa < sb`（counter reset/decrease）或字段缺失 → `MR_ANON_STOP_MEASUREMENT_UNAVAILABLE`，不再把负 delta 当 0 静默通过；
  - 超过 `refault_limit_bytes` → `MR_ANON_STOP_REFAULT`（阈值比较改为先除 page size，避免乘法溢出）；
- 最终 `refault_anon_delta_bytes`：
  - 维护初始→各批 after→最终读取的单调链；仅当链完整、最终值不小于最后观测值与初始值且乘法不溢出时计算；
  - reset、缺失、中间采样失败或最终值低于最后观测值时保持 `-1`（unknown），不报告伪造的负值或 0；最终 reset 被检测到时将 `BUDGET_MET`/`NONE` 降级为 `MR_ANON_STOP_MEASUREMENT_UNAVAILABLE`（部分执行状态）；
- 保持既有 PSI/Swap I/O/ZRAM/disk swap/identity/backend/预算停止门与写入钩子语义不变。

## 确定性测试

新增/扩展：

- `tests/test_r20_anon_zram.py`：
  - 纯函数 harness：默认阈值、理由名称、inactive/active 评分、`no_anon`、`active_dominated`、最近 refault 阈值边界（6500 低 / 6554 高 pages/s）、未知 delta/window/page_size、telemetry missing、local PSI 拒绝/减半、极大 refault 饱和无溢出、极大 score 折扣无溢出、零 delta 边界；静态断言匿名评分段无 I/O/时钟/环境变量/`swapcached`；
  - 产品级 fake `/proc`、`/sys`、cgroup harness（wrap `openat`/`read`/`fopen`/`opendir`）：最近 refault_anon 窗口低 delta 选中匿名候选且审计 JSON/CLI 字段完整；高 refault 拒绝（`refault_high`）；reset 或字段缺失拒绝（`refault_unknown`）；active dominated、local PSI high、低于下限、SwapCached 不加分；
  - 静态断言 `product_clean.c` 匿名阶段使用 `s->refault_anon_delta_pages`、`s->refault_window_ms`、`mr_rs_anon_scope_score`、`mr_rs_anon_reason_name`，且 JSON/CLI 暴露新字段；`anon_reclaim.c` 含 reset/decrease 与最终 unknown 检查。
- `tests/test_r13_anon_safety.py` 新增 fake cgroup/proc/sys 用例：
  - 每批 `workingset_refault_anon` reset（100 → 50）停止且最终 delta 为 `-1`；
  - decrease（100 → 99）停止且最终 delta 为 `-1`；
  - 字段缺失停止且最终 delta 为 `-1`；
  - 既有 PSI、Swap I/O、ZRAM cost、disk backend、identity change、budget 等门全部保持通过。

当前本地定向结果（实现提交前）：

```text
python3 -m unittest tests.test_r20_anon_zram tests.test_r13_anon_safety \
  tests.test_r12_anon_reclaim tests.test_r19b_reclaim_engine \
  tests.test_r19b_product_fixtures tests.test_publication_hygiene
Ran 117 tests in 40.741s
OK
```

`python3 scripts/verify_project.py`：`PASS: 34 required project and governance files present; GPL and manifest sanity checked`。

最终 head 的全量 Python 测试、`zam check/test/build`、`git diff --check` 与远端 CI 结果记录在 PR 与 Issue #73；任何后续修改都会重新运行并绑定最终 commit SHA。

## 当前验证状态与剩余风险

- **当前真实主机 anon/ZRAM 运行时预检**：`scripts/check-anon-preflight.sh` 只读输出 `anon_policy=opt_in anon_default=off cgroup_v2=yes swap_status=readable swap_devices=3 disk_swap=yes zram_devices=1 zram_healthy_devices=1 zram_unhealthy_devices=0 zram_unknown_devices=0 zram_swap_devices=1 zram_room_logical_bytes=460726272 zram_room_anon_bytes=460726272 zram_room_physical_bytes=0 anon_runtime_ready=yes install=not_run`；说明运行时路径可用，未修改 Swap/ZRAM，也未执行系统 PAGEOUT。
- **R20 真实匿名页/ZRAM 受控执行**：在当前真实主机上创建有界 `app-r19c-r20-live.scope`（64 MiB 匿名缓冲），仅对该自有 scope 写入并重置 `memory.high=48 MiB → max` 以让内核把新鲜匿名页降级为 `inactive_anon`（约 49.8 MiB，未修改宿主 Swap/ZRAM 配置），随后执行 `memreduct-cli --clean --mode smart --allow-anon --scope app-r19c-r20-live.scope --target-available <MemAvailable+32MiB> --max-request 32M --max-batches 1 --json`。真实结果：`status=1`、`stop=budget_spent`、`anon_policy=opt_in`、`allow_anon=1`，候选审计命中该 scope（`phase=anon`、`reason=ok`、`eligible=1`、`inactive_anon=49,786,880`），1 个匿名批次 `requested_bytes=accepted_bytes=12,446,720`、`observed_anon_bytes=12,668,928`、`scope_anon_delta=-12,668,928`、`scope_swap_delta=+12,668,928`、`scope_refault_anon_pages=0`；宿主观测 `mem_available_delta=+15,233,024`、`zram_orig_delta=+12,529,664`、`zram_compr_delta=+96,974`、`zram_used_delta=+196,608`、`disk_swap_used_delta=-106,496`、`swap_in_pages=56`、`swap_out_pages=3093`、`refault_anon_pages=273`、`psi_peak_centi=28`；未修改宿主 Swap/ZRAM 配置、未执行系统 PAGEOUT。该结果验证了真实匿名页回收执行路径与审计字段，但仅为单批、单 scope 的受控测量，不宣称整机净收益、长期收益或压缩率结论；原始 JSON 保存在本机 `~/.capy/work/r20-real-2/cli.json`。
- **R20 多批真实匿名页验证**：在有界 `app-r19c-r20-multi.scope`（96 MiB 匿名缓冲，仅该 scope `memory.high=64 MiB → max`，生成约 66.7 MiB `inactive_anon`）执行 `memreduct-cli --clean --mode smart --allow-anon --target-available <MemAvailable+64 MiB> --max-request 64M --max-batches 3 --json`：真实执行 3 个匿名批次，`requested=accepted=33,718,784 B`、`observed_anon_bytes=33,542,144`、`scope_anon_delta=-33,542,144`、`scope_swap_delta=+33,542,144`、`scope_refault_anon_pages=0`、`stop=budget_spent`；宿主 `disk_swap_used_delta=+32,219,136`、`zram_orig_delta=+1,445,888`、`zram_compr_delta=-11,633`、`zram_used_delta=+45,056`、`swap_out_pages=8333`、`refault_anon_pages=343`、`psi_peak_centi=7`；未修改宿主 Swap/ZRAM 配置、未执行系统 PAGEOUT；原始 JSON 在 `~/.capy/work/r20-real-multi-1/cli.json`。该多批结果验证了真实匿名页回收与磁盘 Swap 活跃场景下的有界执行，但不构成整机净收益结论。
- **R20 多 block 配对 pilot（3 blocks，2027-01-01）**：新增 `scripts/r20_anon_paired_experiment.py` 与 `tests/test_r20_anon_paired.py`（15 tests），以随机平衡 block 配对 Control 与 Anon（`--allow-anon`）；每 arm 使用自有有界 `app-r20-anon-*` scope、96 MiB anon fixture、priming `memory.high=80 MiB→max`（实测 inactive_anon 均值 Control 64.56 / Anon 64.17 MiB），T0/T1/+30/+60/+300 采样；脚本 commit `ecdcd27`，CLI SHA-256 `a5b812fb5ed9ecae6d30887b3b37745919f9622f223b17def6902f846d673427`。3-block pilot（约 1812 s）6 个 arm 全部 valid、无安全违规；Anon 各 block 3 批 `stop=budget_spent`，`requested=accepted` 分别 `37,858,304 / 40,275,968 / 38,457,344 B`，`scope_anon_delta_bytes` 分别 `-37,691,392 / -40,046,592 / -37,998,592 B`；Control 校正 T1 scope anon delta 均值 `-37.31 MiB`（95% CI `[-40.37, -34.26]`），机制端点 `PASS`；宿主 T1/30/60/300 校正 `MemAvailable` 均值 `+49.72 / -58.80 / +180.42 / +271.38 MiB`，95% CI 均跨 0；`verdict=INCONCLUSIVE`、`complete_blocks=3/10`、`net_benefit_claimed=false`。原始输出 `~/.capy/work/r20-anon-paired-3block-pilot`；详见 `docs/R20-ANON-PAIRED.md`。不宣称净收益、持续收益或性能改善。
- **R19-C 效果实验**：完整 10-block 真机协议已执行（commit `ccb4069`，2026-12-31，耗时 8918s），verdict `FAIL`、`complete_blocks=8/10`、`net_benefit_claimed=false`：Smart 10/10 有效但 T1 校正 CI 下界 < 0（INCONCLUSIVE）；Quick block 9 scope-local refault 超限（`284.31>64`）、block 6 CLI `target_met` 零动作（宿主 MemAvailable 瞬时 +559 MB）。原始输出在 `~/.capy/work/r19c-real-full-10block-out`；不宣称净收益。
- 匿名路径仍依赖内核/驱动对 `memory.stat`、`workingset_refault_anon`、`memory.pressure`、ZRAM 与 swap 的正确暴露；字段缺失或异常时 fail-closed 拒绝，但这会降低可回收机会。
- 最近窗口阈值（10%/s）、active 惩罚（1/8）、local PSI 门（15/8）与批次 32 MiB 上限为保守默认值；R20 3-block 配对 pilot 已验证 scope-local 匿名页减少机制端点，但宿主净收益仍为 `INCONCLUSIVE`，后续需完整 10-block 配对或更多受保护入口数据评估，不应用本阶段结果宣称效果。
- 历史交接项已由 R22（Issue #79）收口：file 路径零实测减少不再报告 OK（要求 `accepted_bytes > 0` 且 scope 观测 > 0；`memory.current` 不可读按 `telemetry_missing` 失败关闭）、`no_progress` 纳入 early-stop 分类；R19-C 后续真实主机模式不再因宿主全局 PSI/refault/swap 或 Control 宿主 I/O 超限停止/判 invalid，宿主背景压力只记录并作为 Control 校正后的描述性指标。旧内核缺 `file_dirty`/`file_writeback`/`refault` 时仍 fail-closed 跳过文件候选（保守行为，非缺陷）。
