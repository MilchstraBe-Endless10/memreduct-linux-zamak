# R19-D — 真实热页保护与 refault 反馈产品侧验证

状态：**产品侧后批 refault 反馈与绝对近期 refault 下限已实现并通过单元/假 cgroup 夹具与真实主机探针验证；尚未发布新版本，v0.4.0-beta.2 的已发布生产二进制与 tarball 未改变。**

基线：R19-C 机制端点与窗口分析（commit `29d2d54`，PR #89）；产品代码改动 commit `53f5dd9e72b0e6d47306aed128d081ea3913e561`。Issue #69。

## 1. 背景与问题

R19-C 热页 mlock 修订（PR #87）证明：在当前真实主机 MGLRU 下，合成热文件仍可能被计入 `inactive_file`（`active_file=0`），scope `memory.reclaim` 可将其回收；`--mlock-hot` 只用于实验 harness 消除合成热点页的虚假 refault，不是产品保护机制。产品侧必须在不依赖 mlock 的真实文件负载下评估热页保护与 refault 反馈。

原产品逻辑（R19-B.1）：

- 候选评分对每个 scope 采样 `PC_REFAULT_WINDOW_MS = 250ms` 的 `workingset_refault_file` 窗口，用近期 refault 速率相对当前 `file_bytes` 的 10%/s 比例判 `refault_high`；
- 每个 file batch 执行后只按写入动作本身的持续时间（实测常为 1–2ms）读取 `before/after` scope refault 计数器，并以单批 8 MiB 绝对增量门判 `refault`；
- 写入后没有额外的短观测窗，因此动作刚结束、应用稍后访问被驱逐热页产生的延迟 refault 不会被本批反馈捕获；同时，大文件 scope 上较小的相对比例可能掩盖绝对值可观的热页 refault。

## 2. 产品侧修复

1. **近期 refault 绝对下限**（`native/reclaim_score.h`）：`struct mr_rs_config` 新增 `max_refault_pages_per_s`，默认 `64`（与 R19-C scope-local refault 安全门一致）；新增 `mr_rs_recent_refault_high()`：近期 refault 速率满足以下任一条件即判 `refault_high`：
   - 相对当前 `file_bytes` 的比例 `>= 1000`（10%/s，原 R19-B.1 规则）；或
   - 绝对速率 `> max_refault_pages_per_s * page_size`（严格大于 64 pages/s，恰好 64 pages/s 边界仍允许）；
   使用饱和乘法与精确比例除法，避免溢出；缺失/reset/unknown 仍走既有 `refault_unknown` fail-closed 路径。
2. **候选评分使用同一规则**：`mr_rs_scope_score()` 改用 `mr_rs_recent_refault_high()`，大文件 scope 不再仅因比例低而忽略绝对近期 refault；候选审计仍输出原有 `refault_delta_pages`、`refault_window_ms`、`refault_rate_bytes_per_s`、`refault_ratio_centi` 字段。
3. **后批 250ms 观测窗**（`native/product_clean.c`）：file batch 成功执行后，在读取 post-action scope 统计前等待，使从动作开始到 post-action 采样至少覆盖 `PC_REFAULT_WINDOW_MS`（250ms）；使用实际 `before.sampled_ms`/`after.sampled_ms` 窗口和 `after.file` 调用同一 `mr_rs_recent_refault_high()`，命中即设置 stop `refault_high` 并结束后续阶段；单批绝对增量 `>8 MiB` 仍设置 `refault`，计数器 reset/缺失仍 fail-closed。
4. **边界未变**：不降低 foreground/desktop/user-pinned/writing/unknown/self-cgroup 保护；不改 PSI、Swap I/O、ZRAM、取消或身份校验门；不执行全局 `drop_caches`、`swapoff`、ZRAM/Swap 配置修改或系统 PAGEOUT；不安装/覆盖系统文件。

## 3. 测试覆盖

- `tests/test_r19b_reclaim_engine.py`：新增 `score_abs_rate_high`（1 GiB 大文件、32 pages/200ms = 160 pages/s，绝对下限命中 `refault_high`）；原折扣测试改用 8 pages/200ms = 40 pages/s，仍验证相对 refault 的评分折扣；既有 16 pages/250ms（恰好 64 pages/s）允许边界继续由产品夹具测试覆盖。
- `tests/test_r19b_product_fixtures.py`：新增延迟 refault 夹具（写入后 100ms 重写 `workingset_refault_file`）：
  - `1024 pages / 250ms`（远高于绝对下限）→ `stop=refault_high`、`batches=1`（max_batches=2 时阻止第二批）、batch `scope_refault_delta_pages=1024`、batch `duration_ms>=250`；
  - `16 pages / 250ms`（64 pages/s 边界）→ 不判 `refault_high`，允许继续。
- `tests/test_r19d_hot_page_product.py`：8 个测试覆盖 R19-D 探针的 `--plan`、`--owner-approved`/`--out`/`--workroot`/`--commit`/CLI 可执行守卫、preflight 阻断时不创建输出、无 mlock payload、file-only bounded CLI 命令、summary 统计与 counter reset unknown 处理。
- 既有 R19-B.1/R19-C/R20/R21 测试继续通过（见验证记录）。

## 4. 真实主机产品侧验证

工具：`scripts/r19d_hot_page_product.py`（`--plan` 只读；`--run` 需要 `--owner-approved`、`--out`、`--workroot`、`--commit`、未阻塞 preflight）。默认场景：

- 自有 `systemd-run --user --scope` 有界 workload scope；`cold_mib=32`、`hot_mib=32`、`anon_mib=64`；
- 热点文件**不 mlock**（`hot_mlock_requested=false`、`hot_mlock_applied=false`）；探针每 1ms 随机读 64 KiB 热点文件，持续访问真实热页；
- `memreduct-cli --clean --mode quick --no-anon --scope <scope> --target-available <MemAvailable+128MiB> --max-request 128MiB --max-batches 8 --json`；
- T0（动作前）、T1（动作结束）、post（T1+10s）采集 host/scope/workload 观测与原始 `memory.stat`；原始延迟 JSONL 与 `result.json` 写入输出目录并生成 `manifest.sha256`。

### 4.1 结果（2027-01-01 本地）

**修复后 CLI（commit `53f5dd9`，CLI SHA-256 `a5b812fb5ed9ecae6d30887b3b37745919f9622f223b17def6902f846d673427`）**：

- 输出：`~/.capy/work/r19d-hotprod-after/final-quick-cold32-hot32/`；
- `batches=3`、`accepted_bytes=38,709,248`、`stop=refault_high`、`cli_scope_refault_file_pages=425`；
- scope refault：T0 `0` → T1 `425` → post `1344` pages（T1 delta `425`，post delta `1344`）；
- scope file：T0 `67,129,344 B` → T1 `29,884,416 B` → post `33,972,224 B`；
- workload：errors `0`，P95 T0 `0.0393 ms` → T1 `0.0410 ms` → post `0.0350 ms`；
- `result.json` SHA-256 `4c208a2b5155058644d066d63099cdb8d65c8d047fb9b04e9c44adf46c04e294`；`latency.jsonl` SHA-256 `85d09d248043948c29b1897b9084a99e1d804de369d833750276b16199e1f8fa`。

**基线 CLI（修复前，commit `29d2d54` 代码基线，CLI SHA-256 `493a39a95b643fc33335b9d9b5e582cb7b4e7767d0b74ebc1df655f36a9ac174`）**：

- 输出：`~/.capy/work/r19d-hotprod-before/final-quick-cold32-hot32/`；
- `batches=3`、`accepted_bytes=38,709,248`、`stop=none`、`cli_scope_refault_file_pages=0`；
- scope refault：T0 `0` → T1 `0` → post `1344` pages（基线在动作后窗口内未捕获延迟 refault，CLI 报告 0）；
- scope file：T0 `67,125,248 B` → T1 `28,098,560 B` → post `33,988,608 B`；
- workload：errors `0`，P95 T0 `0.0320 ms` → T1 `0.0345 ms` → post `0.0349 ms`；
- `result.json` SHA-256 `7705eabb2480ebc1b3603a10bc94bd14ec4cffda026920c7fa4d73169f085bab`；`latency.jsonl` SHA-256 `0fec20ee5b0693616db2c18f61ff2c3d382ed8f27dda2ca5d25fc6f3c7e17ba8`。

**结论与补充观察**：

- 修复后 CLI 在相同真实负载下捕获到 T1 前的 scope-local refault（425 pages）并以 `refault_high` 停止后续动作，基线在相同窗口报告 `stop=none` 与 0；两者 post 窗口都观测到约 1344 pages 的延迟 refault，说明 250ms 后批观测窗能覆盖即时 refault，但不能替代更长窗口的外部监控。
- 在另一次同配置真实主机探针中，修复后 CLI 于第 2 批后以 `refault_high` 停止（`accepted_bytes=22,439,936`、`batches=2`、T1 scope refault 534 pages），基线跑满 3 批（`accepted_bytes=38,696,960`、`batches=3`、stop `none`）；批次停止点受宿主/探针时序影响，但修复后运行均能报告 refault 反馈，基线均未报告。
- 真实主机运行存在宿主背景波动；原始 JSON 与延迟文件均已保留，不据此宣称净内存收益、长期收益或延迟改善。

## 5. 使用方式

```bash
# 只读计划（不启动 workload、不写 cgroup）
python3 scripts/r19d_hot_page_product.py --plan

# 真实主机受控验证（Owner 批准后）
python3 scripts/r19d_hot_page_product.py --run \
  --owner-approved \
  --out <result-dir> --workroot <scratch-dir> --commit <full-sha> \
  --cli <memreduct-cli>
```

默认 `--arm quick`；可传 `--arm smart`。脚本只操作自有有界 workload scope，不修改宿主 Swap/ZRAM、不执行系统 PAGEOUT/全局 `drop_caches`、不安装或覆盖系统文件。

## 6. 限制与下一步

- 250ms 后批观测窗只能捕获短窗口内的 refault；更慢的热页回访仍需外部监控或更长观测，不能保证完全避免首次热页驱逐。
- 绝对下限 `64 pages/s` 与 R19-C scope-local refault 安全门一致，使候选评分更保守；真实桌面应用可能因此更常被 `refault_high` 跳过，这是有意优先保护热工作集的取舍。
- 本轮未发布新版本；v0.4.0-beta.2 已发布生产二进制与 tarball 未改变，真实系统安装/Polkit 验证仍待用户系统授权。
- 下一步：在保持安全门不弱化的前提下评估 R20 多 block 配对对照、协议修订（窗口/噪声控制）及真实应用 scope 的长期 refault 反馈记录。
