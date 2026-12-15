# R8 执行器修复交付（Agent A · feat/r8-adaptive-reclaim）

> 基线 origin/main=fb4d63e（已 fetch 确认）。本轮文件所有权：native/balance_reclaim.c/.h、
> native/balance_policy.c/.h（本轮核查后未改，见 A1/A4 说明）、执行器测试桥（tests/r7_runner.c、
> tests/d2_strategy_runner.c）、tests/test_r7_exec_guards.py、scripts/r8_probe_calibration.py。
> 不重写回收框架；全部为定位后的最小修复。HEAD 见文末。

## 六项修复状态

### A1 探测批与 batch_min 解耦 — 完成
- `mr_bal_adaptive_config` 追加 `probe_bytes`（append-only，FFI 稳定）：
  native/balance_reclaim.h:190-205。语义：`0`=向后兼容=探测批=batch_min（R7 行为逐字节不变）；
  `>0`=探测批大小；`probe_bytes > batch_min` = bad_request（native/balance_reclaim.c:1063-1070，
  探测批大于收缩底线不是探测，拒绝配置而不是静默容忍）。
- 动态入口首批改用 `probe_size`（native/balance_reclaim.c:1150-1162），写前仍受剩余预算钳制
  （`size = min(batch, remaining)`，A2 修复点），推导出的首批仍是全循环唯一被许可的放大
  （mr_pol_batch_start_probe 表：≥80%→4×min，40-80%→2×min，<40%→min+收紧，策略层未动）。
- 回归：tests/test_r7_exec_guards.py — test_probe_bytes_decoupled_from_batch_min（256KiB 探测批 +
  1MiB 底线，写序 `[0, 256KiB, 4MiB, 4MiB, 4MiB, 3MiB+768KiB]`）、
  test_probe_bytes_mid_acceptance_derives_twice_min（75%→2×min 行）、
  test_probe_larger_than_batch_min_is_bad_request、test_probe_bytes_default_zero_keeps_batch_min、
  test_probe_batch_capped_by_remaining_budget。

### A2 请求量累计错误 — 完成
- 缺陷：native/balance_reclaim.c 旧 1132-1133 行 adaptive 循环先 `requested_bytes += batch`
  再 `size = min(batch, remaining)`，最后一批不足整批时虚报（最多 batch_min-1 字节），
  使内核应答作用于从未请求过的字节。
- 修复：先算实际请求 size 再累计（native/balance_reclaim.c:1267-1275，注释 A2 (R8)）。
- 回归：test_requested_bytes_last_batch_clamped_to_budget（10MiB 预算/4MiB 批 → requested=10MiB
  而非 12MiB）、test_requested_bytes_exact_budget_multiple、
  test_requested_bytes_when_remaining_below_batch_min（remaining < batch_min 整数边界：5MiB 预算
  4MiB 批 → 4+1，requested=5MiB 而非 8MiB）。

### A3 缺失遥测处理 — 完成（含对 R7 行为的有意收紧）
- 复查结论：file_before_ok/file_after_ok 此前只约束探测推导；moved/yield/refault 路径上
  file_after 读失败会被折叠成 `moved = file_before - 0`（虚假满收益）；armed refault guard
  遇到 workingset_refault_file 缺失被静默当"未监控"；累计计数器回退（scope 重建/内核重置）
  被折叠成"无 refault"。
- 修复（fail-closed，与 R7 armed-but-unreadable 成本守卫同一纪律）：
  - 写前：file 计数不可读，或 armed refault guard 的计数不可读 → 停止，
    MR_BAL_STOP_MEASUREMENT_UNAVAILABLE（枚举 11，追加），零写入
    （native/balance_reclaim.c:1215-1233）。
  - 写后：file_after 不可读，或 refault_after < refault_before（累计计数器回退=读数不是读数）
    → 本批已落账但停止提交下一请求（native/balance_reclaim.c:1330-1347）。
  - `scope_refault_file_bytes` 改为 0/-1 返回（native/balance_reclaim.c:551-560）；
    limit==0（guard 未启用）保持文档化的"未监控"降级，不受影响。
  - 不伪造零值、不产生虚假高收益、不继续扩大批次、不再提交新请求。
- 对 R7 语义的收紧：R7 时 memory.stat 不可读走"保守行继续跑"，R8 起停止并报
  measurement_unavailable；对应测试按新契约重写
  （test_dynamic_start_unreadable_counters_fail_closed）。
- 回归：test_refault_counter_reset_fails_closed（计数器重置，本批落账、下一请求被绑定停止）、
  test_refault_guard_blind_source_fails_closed（guard armed + key 缺失 → 零写停止）、
  test_dynamic_start_unreadable_counters_fail_closed（目标不可读 → 零写停止）。
  真机数据点：12 轮校准中 11 轮有效轮无一次误报 measurement_unavailable。

### A4 探测放大不得覆盖 PSI 缩批 — 完成
- 缺陷确认：局部 PSI 缩批块与探测推导块在同一迭代先后执行，探测推导无条件重赋 `batch`，
  高接受率探测可把刚被压力限制缩小的批次放大回 4×min。
- 修复：`batch_ceiling`（native/balance_reclaim.c:1162）——任何安全守卫收缩批次时同步下调
  上限（缩批块，native/balance_reclaim.c:1406-1416）；探测推导 `next = min(next, ceiling)`
  （native/balance_reclaim.c:1440-1446）。统一后的"下一批决策优先级"：安全守卫产生的限制
  约束最终批次，探测结果永不覆盖压力限制；探测批之后 batch 只会缩小。
- 回归：test_probe_amplification_capped_by_local_psi_shrink —「100% 探测接受 + 探测批期间局部
  PSI +10%」组合：最终批 = 1MiB（受缩批上限约束），对照组（平静局部 PSI）同一探测推导出
  4MiB——差异即回归信号。harness 侧新增 r7_runner 可选 local-psi-list 脚本读序。

### A5 EAGAIN 三态 — 完成
- 语义（枚举只追加，0-10 不动，R7 契约保持）：EAGAIN=请求未完全满足，停止且不自动重试
  的安全策略不变；变化在报告，不再把三种事实折叠成 no_cold_pages：
  - 12 `eagain_ask_unmet`：计数器可读、file+anon 未下降（<1 页）；
  - 13 `eagain_partial_reclaimed`：批窗口内 file+anon 实际下降 ≥ MR_BAL_EAGAIN_DELTA_MIN_BYTES
    （=1 页，4096 字节；更小的下降与计数器漂移不可区分，不得声称部分回收）；
  - 14 `eagain_unverifiable`：分类所需的计数器读不到 → 诚实回答"未知"。
- 结果结构体追加 `eagain_observed_delta_bytes`（-1=不可验证；正值=观测到的 file+anon 下降字节数），
  native/balance_reclaim.h:150-158；分类器 native/balance_reclaim.c:526-549；
  strategy A 与 adaptive 两条循环都改（native/balance_reclaim.c:855-871、1325-1345）。
- 回归：test_eagain_stops_and_reports_ask_unmet、test_eagain_with_observed_drop_reports_partial_reclaimed
  （ADR-0008 实测现实的 fixture 化：EAGAIN 仍丢了 4MiB file）、
  test_eagain_with_unreadable_counters_reports_unverifiable（eagain-gone：scope 在批窗口内消失）。
  真机证据：校准 11 有效轮中 6 轮以 eagain_partial_reclaimed 收尾，均携带真实观测 delta。
- 既有测试更新（记录在案）：test_balance_reclaim.py / test_d2_adaptive_policy.py /
  test_d2_local_psi_harness.py 的 EAGAIN 期望从 no_cold_pages 改为 eagain_ask_unmet。

### A6 min-yield 底线翻倍占位策略 — 裁定：保留，不调整
- 依据 A1 定标（11 有效轮，见下表）：探测收益 <40% 出现 **0 次**；最低观测 57.47%（8MiB 探测，
  一次）。健康填充下翻倍占位从未触发，成本为零；触发场景只可能是病态填充，而那正是
  fail-safe 该收紧的方向。不放松安全门；整机 PSI 10% 硬停止线未动。
- 保留为占位的原因：本轮只覆盖"新鲜干净 file cache"负载；碎片化/重 refault 负载下的探测
  收益分布待 C 线扫参后复审。若 C 线数据显示 <40% 探测收益在正常负载下常见，再议调整。

## probe_bytes 定标表（真机，自建 cgroup，d2_loadgen 填充）

设置：batch_min=32MiB 固定，budget=256MiB，R7 工厂 guards
（psi_stop=10%、psi_rise=3%、refault=32MiB、min-yield=20%），探测批为唯一变量。
填充：d2_loadgen 256MiB anon + 512MiB file；稳定门（≥60% 填充落地 + 2×1s 漂移 ≤2%）
+ 15s 静置 + 平静窗口门（全局 PSI some avg10 <8% 等待，平均等待 13s）。

| 探测批 | 有效轮 | 探测接受率（centi） | 探测整批拒绝 | 首个真实批（放大行为） | 结局 |
|--------|--------|---------------------|--------------|------------------------|------|
| 4 MiB  | 3/3 | 10000 / 10000 / 10000 | 0/3 | 128MiB ×3（4× 行） | 1 跑满 256MiB；2 次 eagain_partial_reclaimed（携带真实 delta） |
| 8 MiB  | 3/3 | 5747 / 10000 / 10000  | 0/3 | 64MiB（2× 行）/ 128MiB ×2 | 同上 |
| 16 MiB | 3/3 | 10000 / 10000 / 10000 | 0/3 | 128MiB ×3 | 同上 |
| 32 MiB | 2/3 | 10000 / 10000         | 0/2 | 128MiB ×2 | 1 轮因填充未落地被全局 PSI 门正确拒绝（数据无效，如实记为 fixture 失败） |

- 结论 1：本轮条件下探测批整批拒绝（no-cold-pages 型）为 **0/11**，与 R7 复测的 5/8 形成对照；
  差异原因未定（本轮为新鲜写入的干净 file cache，冷页确定性高），不得外推为"32MiB 探测
  也够用"。
- 结论 2：接受率表（4×/2×/1× 行）在真机上按预期放大；4-16MiB 探测批均能产出足够学习信号。
- 结论 3（对 C 的输入）：4MiB 与 8MiB 探测批在健康填充下无产出差异；**建议 C 线以 8MiB 为
  默认探测批**（信号量是 4MiB 的两倍、且已有 57% 部分接受样本证明其报告灵敏度），4MiB 留作
  低填充场景候选。
- 数据质量注记：负载 gen 在 round 期间持续 steady 重读，target_delta 含并发再填充，只能
  用于方向判断；逐轮原始数据 schema=r8.probe.calibration.v1
  （artifacts/r8-probe-calibration/probe-calibration.json，不入库）。

## 测试数字

- `python3 -m unittest tests.test_r7_exec_guards -v`：31 tests OK（含新增 13 项回归）。
- `python3 -m unittest tests.test_r7_planner tests.test_r7_exec_guards tests.test_balance_exec -v`：全绿
  （39+ 项，合并运行）。
- `python3 -m unittest discover -s tests`：991 tests，OK（skip=6，expected failures=1，均为环境
  条件跳过/既存 xfail，与本轮无关）。
- `zam check .`：CHECK OK。`zam test .`：179 passed; 0 failed（首跑遇 zam 缓存条目损坏，
  清理损坏条目后复跑通过，见提交前验证记录）。
- `bash scripts/zam-build.sh`：生产构建 OK（sha 0bb8be4efa0b74bf…，fingerprint 4894efb9cbfd3a3f…）。
- `bash -n scripts/*.sh`：OK（含新增 r8_probe_calibration.py 的 py_compile）。

## 给 C 的执行器语义说明

- 新默认探测批：`probe_bytes` 缺省 0 = batch_min（32MiB，现行为）。C 线实验请显式传
  probe_bytes（建议起点 8MiB）——bad_request 上限：probe_bytes ≤ batch_min。
- 首批（探测）仍受剩余预算钳制；探测后首批 = 接受率表行值 ∩ batch_ceiling；
  任何安全守卫（局部 PSI 缩批、成本守卫、measurement fail-closed）设置的限制约束最终批次，
  探测结果永不放大压力限制缩小的批次。
- 停止语义：EAGAIN 三态（12/13/14）+ measurement_unavailable（11）为新增终态名；
  no_cold_pages（1）现在只表示"写前判定 file==0"这一条路径（strategy A 的写前零检查）
  与既有 0-10 语义。全部停止都停止且不自动重试。
- 平台事实：EAGAIN 在本机可伴随真实部分回收（本轮 6/11 轮），三态必须如实上报，不得
  合并成"释放 N MB"。

## 给 D 的展示字段变化（balance_reclaim.h 契约同步）

- `struct mr_bal_run_result` 追加：`int64_t eagain_observed_delta_bytes`
  （-1=不可验证；≥0=最后一次被拒批窗口内观测到的 file+anon 下降字节数）。
- `struct mr_bal_adaptive_config` 追加：`uint64_t probe_bytes`。
- `enum mr_bal_stop` 追加（11-14）：measurement_unavailable / eagain_ask_unmet /
  eagain_partial_reclaimed / eagain_unverifiable——均需用户文案映射；eagain_partial_reclaimed
  应展示"请求未完全满足，但观测到部分回收（N 字节）"并展示 delta，禁止并入
  "释放 N MB"合并口径。unknown stop 兜底文案继续需要。
- D 线从 origin/feat/r8-adaptive-reclaim（67c0fc0 起）读取，append-only，无既有字段改动。

## Git

- 分支 feat/r8-adaptive-reclaim（worktree /tmp/mrl-r8-adaptive），基线 fb4d63e。
- 提交 67c0fc0（A1-A5 生产修复 + 回归 + 定标驱动），已推送 origin 同名分支
  （远端 SHA 以 push 输出为准，本轮 push 成功）。
- 已知风险：探测批小于 batch_min 时 rounds 内 batch 尺寸更碎，批数上限（max_batches）成为
  实际约束的频率上升——C 线定标时注意 max_batches 与预算的配合；min-yield 翻倍占位保留，
  待 C 线碎片化负载数据复审。
