# R19-B.1 — 有界窗口 refault 风险与候选 fail-closed

基线：`feat/r18-product-completeness` @ `147760bc19b2e52308b013c4027eabe34978a47c`（PR #67 / Issue #68）。

## 问题

R19-B 在候选评分中把 cgroup v2 `workingset_refault_file` 的**生命周期累计计数**乘以 page size，再除以当前 `file_bytes`。该字段是“此前被驱逐文件页重新进入工作集的累计次数”，不是当前驻留字节数；长期运行的应用即使近期稳定，也会因历史计数被永久判为 `refault_high`。最终 GUI 记录中 45 个候选、0 个 eligible、11 个 `refault_high` 即暴露了该语义错误。

## 修复

- **有界窗口**：`pc_scan_scopes()` 对每个可读 scope 采样两次 `memory.stat`，在每次采样完成时记录 per-scope 单调时间戳（`sampled_ms`）；等待至最后一个初始样本后 `PC_REFAULT_WINDOW_MS = 250` ms 再做第二轮采样，并记录该 scope 自身的实际 `refault_window_ms`（≥250 ms，包含非对称读取/调度延迟）。近期 refault 速率按该 scope 的实际窗口归一化，而不是全扫描共享窗口。
- **scope 身份**：每次采样对打开的 scope 目录 `fstat` 记录 `(st_dev, st_ino)`；两次采样之间 scope 消失、重建或被替换（inode 不同）时 delta 为 unknown（`-1`）。
- **未知即失败关闭**：计数器下降/重置、scope 重建/消失、字段缺失、采样窗口无效或 `memory.stat` 截断时，`refault_delta_pages = -1`，候选理由为 `refault_unknown`，不得当作 0。
- **近期风险公式**：`rate_bytes_per_s = refault_delta_pages * page_size * 1000 / refault_window_ms`（饱和乘法防溢出），再与当前 `file_bytes` 做比例比较；默认 `refault_ratio_centi = 1000`（10%/s）判 `refault_high`，评分折扣使用同一近期比例。生命周期计数只作为审计快照保留，不再进入风险输入。
- **数值边界**：`mr_rs_ratio_centi()` 改为逐位精确除法，避免 `part * 10000` 的 int64 溢出；极大 delta 饱和后仍按 fail-closed 高压力处理。
- **`active_file` 缺失**：`active_file < 0` 归为 `telemetry_missing`，不再被当作 0 活跃页参与评分。
- **执行阶段守卫**：保留每批 before/after scope refault 检查与 8 MiB 增量门；before/after 计数器重置、缺失或 scope 身份变化时 `scope_refault_delta_pages = -1` 并以 stop `refault` 失败关闭。批次记录保留 before/after/delta（未知为 `-1`）。
- **候选审计**：`struct mr_pc_candidate_audit` 末尾追加 `refault_before_pages`、`refault_after_pages`、`refault_delta_pages`、`refault_window_ms`、`refault_rate_bytes_per_s`、`refault_ratio_centi`；JSON、CLI 文本与 GUI 详细信息均展示窗口、delta 与理由。候选理由区分 `refault_high`、`refault_unknown`、`telemetry_missing`。
- **ABI/边界**：未改动冻结的 `struct mr_pc_result` / `struct mr_pc_result_v2` 布局；未降低 foreground/desktop/writing/user-pinned/unknown/self-cgroup 保护，未放宽 PSI、Swap I/O、refault 或取消门。未执行任何真实高影响回收、全局 drop_caches、swapoff、ZRAM 配置修改或 root helper 操作。

## 测试覆盖

`tests/test_r19b_reclaim_engine.py` 与 `tests/test_r19b_product_fixtures.py` 新增/更新：

1. 高生命周期 refault、低近期 delta：不因历史计数被拒绝，候选 `ok` 并可选中。
2. 近期 delta 高：按阈值判 `refault_high`。
3. 计数器 reset/decrease：`refault_unknown` + eligible 0。
4. 两次采样间 scope 消失或被替换：`refault_unknown` + eligible 0；某 scope 首次读取被非对称延迟时，按该 scope 实际窗口归一化并正确判 `refault_high`。
5. 缺失 `workingset_refault_file`：`refault_unknown` + eligible 0。
6. `active_file=-1`：`telemetry_missing` + eligible 0。
7. 极大计数（INT64_MAX 附近）与比例运算：无溢出，结果有界。
8. JSON 候选审计字段、CLI 文本摘要、GUI 详细信息候选审计文本均包含窗口/delta/理由。
9. 执行阶段 refault 计数器 reset：stop `refault`、batch delta `-1`。
10. 既有 R19-A 归因/ABI、R19 执行会计、取消、PSI/Swap I/O 门与 GUI 遥测回归。

验证命令与最终结果记录在 PR 及 `memory/SHORT_TERM.md`；R19-C 效果验证按 Issue #69 的当前真实主机受控模式推进。

后续 R19-D（`docs/R19-D-HOT-PAGE-PROTECTION.md`）在保留本文件相对比例规则的同时追加绝对近期 refault 下限（默认 `max_refault_pages_per_s=64`，严格大于 64 pages/s 判 `refault_high`），并在每个 file batch 后等待至少 250ms 再读取 post-action scope 统计；候选评分与后批反馈共用 `mr_rs_recent_refault_high()`，安全门未放宽。
