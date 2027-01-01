# R22 — v0.4.0-beta.2 发布准备与发布记录

状态：**v0.4.0-beta.2 已发布（2027-01-01；PR #88 已合并到 `main`，产物与说明见第 8 节）；v0.4.0-beta.1 为历史发布。**
日期：2027-01-01；Issue #79；基线：`main` @ `669c4e9b26776c6aa55287bd3e70eb6b20bb83fe`（PR #87 合并提交；v0.4.0-beta.1 基线为 `7cc2f5d`）。

## 1. 发布决定

- 版本号：`0.4.0-beta.1`（本项目自有版本，不复用上游 Windows Mem Reduct 3.5.2 版本号）；`zam.toml` manifest 版本同步为 `0.4.0`（zam 要求三段数字；发布版本仍为 `v0.4.0-beta.1`），因此 production-release 产物在最终树重新构建并重新绑定 manifest。
- Git tag：`v0.4.0-beta.1`（附注 tag，指向发布准备 PR 合并后的 `main` 提交）。
- GitHub Release：`v0.4.0-beta.1`，prerelease；资产为 `memreduct-zamak-0.4.0-beta.1-x86_64.tar.gz` 与 `.sha256`。
- Arch 包配方：`packaging/PKGBUILD.release`，`pkgver=0.4.0beta1`，`pkgrel=1`，绑定本次 tarball SHA-256。
- 发布说明：`docs/release-notes/v0.4.0-beta.1.en.md` 与 `.zh-CN.md`；`CHANGELOG.md` 增加 v0.4.0-beta.1 条目；历史 `v0.3.0-beta.1` 候选保持暂停记录，不创建其 tag/Release。
- 发布准备 PR：`release/v0.4.0-beta.1` → `main`（本发布记录随该 PR 提交）。

## 2. PR 堆叠合并记录

R11 之后的 Draft 堆叠链按顺序转 Ready、改 base 为 `main` 并用 merge commit 合并；每个 head 均通过当时的 CI，随后 PR #85 合并到 `feat/r18-product-completeness`，PR #63 再合入 `main`。

| PR | 标题 | head | merge commit |
|---|---|---|---|
| #56 | R11-FINAL: production-release build, installer wiring, GUI polish, auto-clean acceptance | `948fe2a` | `df963c9da5fb87a2637ca3efb2dc8c95f48eef1c` |
| #57 | R12: per-scope anonymous reclaim prototype, controlled experiment and R12 docs | `e553ce4` | `5d81fdd7a0138e8133e10fce1835108ed44e0dcc` |
| #58 | R13: swap backend diagnosis, cold anon evidence, layered planner and anon safety corrections | `7f0f919` | `140ef8a91709051f48fe6afae9476c6b21960f7d` |
| #59 | R14: ZRAM swap root cause, cold capacity, experiment plan, and feasibility decision | `8c81624` | `3120114c2b3b9973d6d0437fb4b1bd98bdba4531` |
| #60 | docs: R15 independent experiment and conditional-go decision | `a3cdfce` | `9e12a7ce2ee01f64e8849cceaea44e4236e66a65` |
| #61 | R16: zram lifecycle safety, multi-zram budget fix, experiment environment prep | `1a93516` | `8804cce567b7ffa261b3c7f93d578ad7b65fecbf` |
| #62 | R17: unified product clean engine, multi-ZRAM accounting, local GUI/CLI entry | `5741392` | `245ef54cc595df3e5df151affe6e62af523df9a3` |
| #63 | R18: product completeness, unified multi-ZRAM, auto trigger, GUI result fixes | `a4f346e` | `7cc2f5d42f3f20760660ab48b6f024585c926be5` |
| #85 | r19c: retry zero-action target_met with live target | `e0d3c37` | `a4f346e98c34feb86fa9b96c8fc1d2b1c43f8de9`（合入 `feat/r18-product-completeness`） |

- #82（R19-C real-host 模式移除宿主全局阻断）、#83（scope-local refault 5s 累计窗口）、#84（完整结果记录）此前已合并。
- 上述 PR 的 Capy Review 在合并时均因 credits 不足未完成（`There are not enough credits to finish this review. No findings were recorded.`）；没有记录到 review findings，CI 全绿。该基础设施限制如实记录，不声称已完成自动 review。

## 3. 真实主机验证（R19-C / R20）

- R19-C 旧完整 10-block（`ccb4069`，8918s）verdict `FAIL`、`complete_blocks=8/10`：Smart 10/10 有效但 T1 CI 下界 < 0；Quick block 9 scope-local refault `284.31>64`、block 6 `target_met` 零动作（宿主 MemAvailable 瞬时 +559 MB）。原始输出：`~/.capy/work/r19c-real-full-10block-out`。
- PR #85 修复 `target_met` 零动作后，按相同协议（10 blocks、seed 20261229、cold/hot/anon 256/16/64 MiB、budget 128 MiB、max_batches 8、scope-local refault 64 pages/s、512 MiB 硬下限）在真实主机重跑，代码提交 `e0d3c37`（经 PR #85 合并为 `a4f346e`）：
  R19-C 完整 10-block 重跑（代码提交 `e0d3c37`，经 PR #85 合并；8046 s）完成，verdict `FAIL`、`complete_blocks=5/10`、`reasons=['incomplete_blocks:5/10','safety_gate_violation']`、`net_benefit_claimed=false`。Quick 7/10 有效 block（T1 对照校正均值 +48,202,313 B，95% CI -38,586,280 至 +134,990,906 B），Smart 6/10 有效 block（T1 对照校正均值 +64,406,187 B，95% CI -568,243 至 +129,380,617 B）；两者均不满足收益判定。记录到 5 次安全停止：block 0 control 在 +300 s 期间宿主 MemAvailable 519,016,448 B 低于 512 MiB 硬下限；block 1 Quick 在 +30 s 期间 scope-local 文件 refault 233.68>64 pages/s；block 5/7/8 Smart 在 +30 s 期间 scope-local 文件 refault 449.31/144.13/149.62>64 pages/s；block 5 Quick 返回 CLI `no_target` 零动作（宿主目标已满足；invalid）。PR #85 的 `target_met` 重试在 Smart block 0 生效：零动作 `target_met` 首次尝试后以实时 target 重试，接受 134,217,728 B、4 批、`budget_spent`。原始记录：`~/.capy/work/r19c-real-full-10block-rerun-out`；manifest SHA-256：plan.json `f863100efd029c630a1fbaf2705fe0fc92b628b32c07ea77c7150e5c76320070`、records.json `c0ae25588abf68b1faa6776fbaea16df0daae206cac0e742bce2889ad3de6b0b`、analysis.json `33be7cc98b72281dcdc447b43e45afd1f45890c980c3fca8c82bad0f79eb1847`、samples.csv `108eb814d41fc2ebc21a619e3234ff1b082d115387c20555e430bd4ff8b96e7a`。
- R20 opt-in anon 多批真实验证：自有 `app-r19c-r20-multi.scope` 96 MiB anon，`--allow-anon --mode smart --max-request 64M --max-batches 3` 执行 3 批，`requested=accepted=33,718,784 B`、`observed_anon=33,542,144 B`、`scope_refault_anon_pages=0`、`stop=budget_spent`；宿主 `disk_swap_used_delta=+32,219,136 B`、`swap_out_pages=8333`、`refault_anon_pages=343`、`psi_peak_centi=7`；原始 JSON：`~/.capy/work/r20-real-multi-1/cli.json`。未修改宿主 Swap/ZRAM 配置，未执行系统 PAGEOUT。
- 两者均不构成净收益结论；发布说明明确不宣称净内存收益、压缩节省或延迟改善。
- R20 多 block 配对 pilot（3 blocks，脚本 commit `ecdcd27`，约 1812 s）：随机平衡 Control/Anon，自有 `app-r20-anon-*` scope、96 MiB anon fixture、scope `memory.high=80 MiB→max` priming；6 个 arm 全部 valid、无安全违规；Anon 各 block 3 批 `stop=budget_spent`，`requested=accepted` 分别 `37,858,304 / 40,275,968 / 38,457,344 B`，`scope_anon_delta_bytes` 分别 `-37,691,392 / -40,046,592 / -37,998,592 B`；Control 校正 T1 scope anon delta 均值 `-37.31 MiB`（95% CI `[-40.37, -34.26]`），机制端点 `PASS`；宿主 T1/30/60/300 校正 `MemAvailable` 均值 `+49.72 / -58.80 / +180.42 / +271.38 MiB`，95% CI 均跨 0；`verdict=INCONCLUSIVE`、`complete_blocks=3/10`、`net_benefit_claimed=false`。原始输出 `~/.capy/work/r20-anon-paired-3block-pilot`；详见 `docs/R20-ANON-PAIRED.md`。


## 4. 发布产物与打包

- production-release 构建命令：`bash scripts/ci/build-production-release-gui.sh`（默认产物目录 `artifacts/release/production-release`）；构建内运行 `verify_project.py`、全量 unittest、`zam check .`、`zam test .`、`zam build`，并验证 4-gate disassembly 与 P3A ABI。
- 产物与哈希：
- GUI `memreduct-zamak-production-release`: `1edea555ea881c5ecc0bd02faaed42d93143fa0f7a551c39853a8fc090d71b99`（2,940,304 B）
- helper `memreduct-zamak-helper`: `00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68`
- policy `io.github.milchstrasse_endless10.memreduct.zamak.policy`: `1f4eced31a2c8da2fb9f67f7af3c5c8e518d95f8138ad7441f43396a5394b029`
- `gate-disassembly.txt`: 4/4 PASS（`mr_production_clean_enabled=1`、`mr_xproc_capability_enabled=0`、`mr_crossproc_advise_enabled=0`、`mr_workingset_gui_enabled=0`）；`p3a-abi.log`: `leg_a=PASS`（61 asserts）；`profile.txt`: production-release / pagecache_gate=enabled / crossproc/advise/workingset=disabled / runtime=production-no-test-hooks。
- 安装器预检：`bash scripts/install-arch.sh --check-production-release artifacts/release/production-release/memreduct-zamak-production-release` → 通过，`anon_policy=opt_in anon_default=off anon_runtime_ready=yes no_test_hooks=true`。
- 打包命令：`bash scripts/package-release.sh`（默认版本 `0.4.0-beta.1`，默认读取 `artifacts/release/production-release`）；输出 `artifacts/release-prep/release/memreduct-zamak-0.4.0-beta.1-x86_64.tar.gz`。
- Bundle：`artifacts/release-prep/release/memreduct-zamak-0.4.0-beta.1-x86_64/`（11 个文件）。
- Tarball：`artifacts/release-prep/release/memreduct-zamak-0.4.0-beta.1-x86_64.tar.gz`；SHA-256：`0e2d9053f36b35092062ff37b2ebc50b6fd11d2e5a6df656bb007d7a6b8a317f`；同目录 `.sha256`。
- 解包复验：`SHA256SUMS` 全 OK、`production-release-sha256.txt` 全 OK、安装器预检通过；连续两次运行 tarball SHA-256 相同。
- `packaging/PKGBUILD.release` 的 `sha256sums` 绑定上述 tarball SHA-256。
- `packaging/PKGBUILD.release` 的 `pkgver`、source URL、bundle 目录与 `sha256sums` 已同步；`packaging/RELEASE-INSTALL.md` 的版本、文件名与预检哈希已同步。
- 未执行系统安装或覆盖 `/usr/bin/memreduct-zamak`、helper、Polkit policy 或桌面文件。

## 5. 发布前验证

- 构建内验证：`verify_project.py` PASS；全量 Python unittest `OK (skipped=6, expected failures=1)`；`zam check .` OK；`zam test .` `202 passed`；`zam build` 成功。
- 发布产物验证：4-gate disassembly 4/4 PASS；P3A ABI `leg_a=PASS`（61 asserts）；安装器 `--check-production-release` 通过；`production-release-sha256.txt` 三行匹配；tarball 解包复验 `SHA256SUMS`、`production-release-sha256.txt` 与安装器预检全部通过。
- CI：`main` @ `7cc2f5d` 的 `build-and-test` success；发布准备 PR 的 CI 结果在合并前记录（见 PR 链接）。
- 未执行系统安装/覆盖；`/usr/bin/memreduct-zamak` 保持历史已安装哈希 `eb4b9587…`。

## 6. 边界与未做事项

- 未修改宿主 Swap/ZRAM 配置、未执行 `swapoff`、`drop_caches` 或系统级 PAGEOUT；R19-C/R20 只操作用户委托 `app.slice` 下自有有界 `app-*` scope。
- Architecture B（特权 helper 级 cgroup 回收 / 系统级 ZRAM 或 Swap 配置）仍未实现，不在本发布宣称范围。
- PAGEOUT（M1）、scope-slab、global slab、应用协作回收未启用；与 Windows Mem Reduct 3.5.2 并非功能完全对等，整页像素级对照仍 NOT PASS。
- Issue #44 的真实 Polkit 认证/系统安装链路仍未执行（需系统安装授权）；历史 Issue #1/#3/#8/#10/#11/#12/#13 的逐项核对保留为后续 triage。

## 7. 发布后 R19-C 修订（2027-01-01）

- v0.4.0-beta.1 发布后，R19-C workload 增加 `--mlock-hot`（锁定合成热点 fixture）并使用 `--age 0` 保留冷 fixture；安全门未放宽。
- 完整 10-block（commit `fce76e596de97dff2f11293e7381ad735970f603`，9064 s）verdict `INCONCLUSIVE`、`complete_blocks=10/10`、无安全违规、无 invalid block；Quick T1 校正均值 +40,939,929.6 B（95% CI -34,069,196.56 至 +115,949,055.76），Smart +62,330,470.4 B（95% CI -66,722,812.11 至 +191,383,752.91），两者 CI 均跨 0；不宣称净收益。
- 原始输出：`~/.capy/work/r19c-mlock-full-out`（manifest：plan.json `11e33421…`、records.json `22de90b6…`、analysis.json `a79800e7…`、samples.csv `49a7aac2…`）。该修订仅影响实验 harness/文档，不改变 v0.4.0-beta.1 已发布的生产二进制与 tarball。

## 8. v0.4.0-beta.2 发布记录

- 版本：`v0.4.0-beta.2`（第二个公开测试版）；`zam.toml` manifest 保持 `0.4.0`；发布说明 `docs/release-notes/v0.4.0-beta.2.{en,zh-CN}.md`。
- PR：`release/v0.4.0-beta.2` → `main`（发布准备 PR #88，已合并为 `e390dbcb583a9259f1e57c669ffdb5a5ef499103`）；`main` 基线 `669c4e9`。
- 产物：与 v0.4.0-beta.1 逐字节相同——GUI `1edea555ea881c5ecc0bd02faaed42d93143fa0f7a551c39853a8fc090d71b99`（2,940,304 B）、helper `00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68`、policy `1f4eced31a2c8da2fb9f67f7af3c5c8e518d95f8138ad7441f43396a5394b029`；原生源码与 manifest 未变；安装器预检与 manifest 在 beta.2 树上复验通过。
- Tarball：`artifacts/release-prep/release/memreduct-zamak-0.4.0-beta.2-x86_64.tar.gz`；SHA-256：`82a8775a7db73c5ffc5f826c7117d0b716ad44102e296551beb850d197886d49`；`packaging/PKGBUILD.release` 绑定该 SHA-256。
- R19-C 结果见第 7 节（完整 10/10、无安全违规、verdict INCONCLUSIVE、不宣称净收益）。

## 9. 发布后 R19-C 机制端点与窗口分析（2027-01-01）

- 在 v0.4.0-beta.2 发布后，R19-C 分析脚本增加独立机制端点（`mechanism_verdict`/`mechanism_supported`/`claims.scope_file_reduction_claimed`），主判定仍以宿主 MemAvailable T1 为准；安全门未放宽，生产二进制与 tarball 未改变。
- 对 `~/.capy/work/r19c-mlock-full-out/records.json` 只读重分析，派生文件 `~/.capy/work/r19c-mlock-full-out-analysis-mechanism.json`（SHA-256 `9ffd99d93a4024cb831e123ec21b39286aceb86fe3873fdc7ec4fb0c37e9dbd2`）；原始 manifest 四项校验全部 OK。宿主 `verdict=INCONCLUSIVE`、`net_benefit_claimed=false` 不变；机制端点 `PASS`：Quick T1 scope file Control 校正均值 `-113.64 MiB`（95% CI `[-145.91, -81.37]`），Smart `-120.16 MiB`（95% CI `[-161.28, -79.04]`）。
- 30/60/300 s 窗口探索见 `docs/R19-C-EFFECT-EXPERIMENT.md` 第 5 节：Control 原始 MemAvailable 漂移均值 T1/30/60/300 为 `-77.71/-421.96/-434.35/-411.11 MiB`，stdev 约 93–260 MiB；仅 Smart 60s 的 95% CI `[+40.33, +437.51] MiB` 不跨 0，属于单一非主终点窗口，不能作为 PASS；不宣称持续收益或净收益。

## 10. 发布后 R19-D 热页保护与 refault 反馈产品侧验证（2027-01-01）

- 产品代码（commit `53f5dd9e72b0e6d47306aed128d081ea3913e561`）：近期 refault 规则新增绝对下限 `max_refault_pages_per_s=64`（严格大于 64 pages/s 判 `refault_high`，与原有相对 10%/s 规则并行）；每个成功 file batch 后等待至少 250ms 再读取 post-action scope 统计，按实际窗口调用 `mr_rs_recent_refault_high()`，命中设置 `stop=refault_high` 并结束后续阶段；单批 >8 MiB `refault`、reset/unknown fail-closed 与全部安全门未放宽。
- 新增 `scripts/r19d_hot_page_product.py` 与 `tests/test_r19d_hot_page_product.py`（8 tests），更新 `tests/test_r19b_product_fixtures.py`（延迟 refault/64 pages/s 边界）与 `tests/test_r19b_reclaim_engine.py`（大文件绝对速率）；R19-B.1/R19-C/R19-D 相关测试通过。
- 真实主机验证（cold 32 MiB / hot 32 MiB、probe 64 KiB/1ms、quick、budget 128 MiB、无 mlock）：修复后 CLI `batches=3`、`accepted=38,709,248 B`、`stop=refault_high`、`cli_scope_refault_file_pages=425`；基线 CLI `batches=3`、`accepted=38,709,248 B`、`stop=none`、`cli_scope_refault_file_pages=0`；post 窗口两者均观测到 1344 pages 延迟 refault。证据：`~/.capy/work/r19d-hotprod-after/final-quick-cold32-hot32`（result.json SHA-256 `4c208a2b5155058644d066d63099cdb8d65c8d047fb9b04e9c44adf46c04e294`）与 `~/.capy/work/r19d-hotprod-before/final-quick-cold32-hot32`（`7705eabb2480ebc1b3603a10bc94bd14ec4cffda026920c7fa4d73169f085bab`）；详见 `docs/R19-D-HOT-PAGE-PROTECTION.md`。
- 本改动尚未发布：v0.4.0-beta.2 已发布生产二进制、tarball 与 SHA-256 均未改变；未修改宿主 Swap/ZRAM，未执行系统 PAGEOUT/全局 `drop_caches`，未安装或覆盖系统文件。

## 11. 发布后 R20 多 block 配对 pilot（2027-01-01）

- 新增 `scripts/r20_anon_paired_experiment.py` 与 `tests/test_r20_anon_paired.py`（15 tests）：只读 plan/preflight/dry-run/analyze；run 需 `--owner-approved`/`--out`/`--workroot`/`--commit`/可执行 CLI 与未阻塞 preflight，少于 10 blocks 必须 `--pilot`；随机平衡 Control/Anon 配对，每个 arm 使用自有有界 `app-r20-anon-*` scope、96 MiB anon fixture、仅写该 scope 的 `memory.high=80 MiB→max` priming（T0 延迟窗口从 priming 完成后开始）；Anon 动作 `--clean --mode smart --allow-anon --max-request 64M --max-batches 3 --json`。
- 真实主机 3-block pilot（脚本 commit `ecdcd27d783d542f290bf52b73de1df6b53c2c0d`，约 1812 s；CLI SHA-256 `a5b812fb5ed9ecae6d30887b3b37745919f9622f223b17def6902f846d673427`）：6 个 arm 全部 valid、无 invalid sample/anomaly/global safety stop；priming inactive_anon 均值 Control 64.56 / Anon 64.17 MiB；Anon 各 block 3 批 `stop=budget_spent`，`requested=accepted` 分别 `37,858,304 / 40,275,968 / 38,457,344 B`，`observed_anon_bytes` 分别 `37,691,392 / 40,103,936 / 37,998,592 B`，`scope_anon_delta_bytes` 分别 `-37,691,392 / -40,046,592 / -37,998,592 B`；Control 校正 T1 scope anon delta 均值 `-37.31 MiB`（95% CI `[-40.37, -34.26]`），机制端点 `PASS`；宿主 T1/30/60/300 校正 `MemAvailable` 均值 `+49.72 / -58.80 / +180.42 / +271.38 MiB`，95% CI 均跨 0；`verdict=INCONCLUSIVE`、`complete_blocks=3/10`、`safety_fail=false`、`net_benefit_claimed=false`。原始输出 `~/.capy/work/r20-anon-paired-3block-pilot`；manifest SHA-256：plan.json `9a6d10800c276009d430cbd8fc56d7e36b1c42174a05e2a2751e0b42d0776a05`、records.json `a43ead83323de1d98d62dfde6fb93372c9d6d34699d0bf1a415111eb585f8741`、analysis.json `f289801c2ece64aa4bffca65a083a9762fd6ab3aed9d6382da793ca048dd8b23`、samples.csv `cbd340ceb35808a50980360d79afc1af80787dba77e098d21c06438deabd834e`。
- 修正：初版 T0 延迟窗口包含 priming 瞬间，造成 block 0 的 Control 校正 P95 虚假安全违规；已将 T0 窗口起点改为 priming 完成后并重跑最终 3-block pilot；修正前输出归档在 `~/.capy/work/r20-anon-paired-3block-pilot-prefix`，不用于最终结论。
- 不宣称净收益、持续收益、压缩率或延迟改善；未修改宿主 Swap/ZRAM、未执行系统 PAGEOUT/全局 `drop_caches`、未安装或覆盖系统文件；未发布新版本，v0.4.0-beta.2 生产二进制与 tarball 未改变。
