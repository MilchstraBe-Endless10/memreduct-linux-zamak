# R22 — Beta/Release 准备与发布链盘点

状态：**准备与盘点文档 — 未决定版本号、未创建 tag/Release/安装包，未合并 PR #63 或历史堆叠 PR。**
日期：2026-12-30；Issue #79；基线：`feat/r18-product-completeness` @ `a9b5b2838f6446897aed340c636e26c6824c2143`（R21 / PR #78 merge commit）。

## 1. R19-C / R20 真实效果验证现状

- 2026-12-30 当前真实主机只读预检 `blocked=false`、`reasons=[]`、`execution_environment=real_host`：cgroup v2 可用，用户委托 `app.slice` 暴露 `cpu memory pids` 且 `memory` 可委托；`systemd-run`/`systemctl` 可用；`MemTotal` 15.44 GiB、`MemAvailable` 约 1.18 GB、磁盘可用约 119 GB、PSI some avg10 = 0.71；宿主 MemAvailable/PSI 偏高只记入 `warnings`，不再阻断预检或运行。
- R19-C `--dry-run` 已通过（`would_run=false`，未启动 workload、未写 cgroup、未修改 swap/ZRAM）；R20 只读 `scripts/check-anon-preflight.sh` 输出 `anon_runtime_ready=yes`、`zram_healthy_devices=1`、`disk_swap=yes`，未修改宿主 Swap/ZRAM；随后 R20 opt-in anon 路径在自有有界 `app-r19c-r20-live.scope` 上真实执行 1 批 12,446,720 B（`stop=budget_spent`、`scope_refault_anon_pages=0`），单批不构成净收益结论。
- **R19-C 与 R20 真实主机受控测量已记录原始数据**：R19-C 完整 10-block（`ccb4069`，8918s）verdict `FAIL`、`complete_blocks=8/10`（Smart 10/10 有效但 T1 CI 下界 < 0；Quick block 9 scope-local refault 超限、block 6 `target_met` 宿主瞬时跳变）；R20 opt-in anon 多批验证执行 3 批 33,718,784 B（`scope_refault_anon_pages=0`）；两者均不宣称净收益、压缩节省或延迟改善。发布前如需协议 PASS，需先分析/修订后重跑 R19-C。

## 2. PR 堆叠盘点（2026-12-30）

当前 `main`：`6448a355c747792a49c4c57d75f81cfa44db83e3`（PR #55 合并）。R11 之后的 PR 仍是一条 Draft 堆叠链，尚未进入 `main`：

| PR | 标题 | base | head | 状态 | 备注 |
|---|---|---|---|---|---|
| #56 | R11-FINAL: production-release build, installer wiring, GUI polish, auto-clean acceptance | `main` | `capy/r11-final-production-release` @ `948fe2a` | OPEN Draft | 历史 release 候选；`docs/RELEASE-READY.md` 记录 R11 验收，未合并 |
| #57 | R12: per-scope anonymous reclaim prototype, controlled experiment and R12 docs | `feat/r11-release` | `feat/r12-anon-reclaim` @ `e553ce4` | OPEN Draft | 堆叠中间层 |
| #58 | R13: swap backend diagnosis, cold anon evidence, layered planner and anon safety corrections | `feat/r12-anon-reclaim` | `feat/r13-cold-anon` @ `7f0f919` | OPEN Draft | 堆叠中间层 |
| #59 | R14: ZRAM swap root cause, cold capacity, experiment plan, and feasibility decision | `feat/r13-cold-anon` | `feat/r14-zram-path` @ `8c81624` | OPEN Draft | 堆叠中间层 |
| #60 | docs: R15 independent experiment and conditional-go decision | `feat/r14-zram-path` | `feat/r15-independent-experiment` @ `a3cdfce` | OPEN Draft | 堆叠中间层 |
| #61 | R16: zram lifecycle safety, multi-zram budget fix, experiment environment prep | `feat/r15-independent-experiment` | `capy/r16-zram-lifecycle-safety` @ `1a93516` | OPEN Draft | 堆叠中间层 |
| #62 | R17: unified product clean engine, multi-ZRAM accounting, local GUI/CLI entry | `feat/r16-experiment-readiness` | `feat/r17-product-clean` @ `5741392` | OPEN Draft | 堆叠中间层 |
| #63 | R18: product completeness, unified multi-ZRAM, auto trigger, GUI result fixes | `feat/r17-product-clean` | `feat/r18-product-completeness` @ `c499b28` | OPEN Draft | 已含 R18-R22（含 PR #78/#80）；head CI 全绿；`mergeStateStatus=CLEAN` |

说明：

- 所有 PR 的 `mergeStateStatus` 均为 `CLEAN`，但都是 Draft；本轮**不合并、不转 Ready、不改 base**，合并策略需 Owner 决定。
- 由于 #57-#63 是链式 base，不能把 #63 直接合并到 `main` 而不处理上游堆叠；可选方案包括按顺序合并堆叠链、或由 Owner 决定重定向/压缩发布分支。无论哪种方案，合并前必须在最终 head 重新确认 CI 与 Review。
- 历史 Issue #44（R8-R1 安全整改）与 #33（D2-B PSI 信号）仍 OPEN；从 `docs/PRODUCT-STATUS.md`、R8/R10 报告与现有代码看很可能已被后续 PR 覆盖，但关闭前需逐项核对验收证据，不在本轮盲目关闭。
- Issue #64（R19-A 结果归因）的残余会计问题由本轮 R22（Issue #79）修复；PR 合并后评论并关闭。

## 3. Release Notes 与产物现状

- 历史已发布口径仍以 `docs/release-notes/v0.3.0-beta.1.{en,zh-CN}.md` 与 `docs/RELEASE-READY.md` 为准；该文档记录的是 R11 时点的 production-release 产物（GUI `eb4b9587…`、helper `00d0debc…`、policy `1f4eced3…`、tarball SHA `5b8acef4…`），**不包含 R18-R22 变更**。
- 当前未发布草案：`docs/release-notes/UNRELEASED.{en,zh-CN}.md`（R21 产品化 + R22 收口；明确不创建版本号/tag/Release/安装包）。
- `packaging/PKGBUILD.release` 仍绑定 v0.3.0-beta.1 的本地可复现 tarball 与 SHA-256；在 R18-R22 合入并重新执行 production-release 构建、打包与验收前，不得直接沿用旧哈希发布。
- `zam.toml` 版本仍为 `0.2.0`（参与构建指纹；如需改为新版本号，必须重新构建并重新验收 production-release 产物）。
- 本轮未执行：版本号决定、tag、GitHub Release、安装包生成、`/usr/bin/memreduct-zamak` 覆盖、系统安装或宿主 Swap/ZRAM 修改。

## 4. 发布前检查清单（建议，待 Owner 决策后执行）

1. 决定发布策略：版本号（是否延续 `0.3.0-beta.1` 或新 beta/rc）、tag、Release 资产与 PR 堆叠合并方式。
2. 处理 PR #56-#63 堆叠：按选定策略合并到 `main`，确保最终 head 的 CI/Review 全绿；不删除历史分支。
3. 在最终 `main` 重新构建 production-release profile，核对 4-gate disassembly（`mr_production_clean_enabled=1`、跨进程/advise/workingset gate 默认关闭）、`--check-production-release` 与已安装状态边界。
4. 重跑发布前验证：全量 Python 测试、`verify_project.py`、`bash -n scripts/*.sh scripts/ci/*.sh`、`zam check .`、`zam test .`、`zam build .`、`git diff --check`，并绑定最终 commit SHA。
5. 更新 `CHANGELOG.md`、正式版本 release notes（中英文）、`packaging/PKGBUILD.release` 的版本/tarball SHA-256；执行 `scripts/package-release.sh` 并解包复验 `SHA256SUMS` 与 `production-release-sha256.txt`。
6. 若发布口径需要真实效果结论：按当前真实主机受控入口完成 Issue #69 / R20 测量并记录原始数据；未完成时发布说明必须明确不宣称净收益。
7. 复核 `docs/PRODUCT-STATUS.md`、`docs/RELEASE-READY.md`、`docs/R22-RELEASE-READINESS.md` 的口径一致，关闭已核对的历史 Issue（#44/#33/#64），保留 #69 直到真实主机测量完成。

## 5. 需 Owner 决策 / 阻塞项

- 版本号、tag、GitHub Release 与公开发布批准（当前未决定）。
- PR #56-#63 堆叠的合并/重定向策略与是否合并 PR #63（当前 Draft/OPEN，未合并）。
- 是否在 beta 发布前完成 R19-C/R20 当前真实主机受控测量（预检与 dry-run 已通过，按受控入口推进）。
- 是否将用户委托 per-scope 路径之外的 Architecture B（特权 helper / 系统级 ZRAM/Swap 配置）产品化（需独立 ADR/威胁模型，当前不做）。
- 旧内核缺少 `file_dirty`/`file_writeback`/`refault` 时是否维持 fail-closed 跳过文件候选（当前保守行为，非本轮缺陷）。

## 6. 本轮已完成的收口（Issue #79）

- R19-A：零实测减少不再报 `OK`；`memory.current` 不可读按 `telemetry_missing` 失败关闭。
- R19-B：`no_progress` 纳入 early-stop 分类，两 scope 零进展 fixture 报告 `PARTIAL`。
- R19-C：真实主机模式不再因宿主全局 PSI/refault/swap 或 Control 宿主 I/O 超限停止/判 block invalid；宿主背景压力只记录并作为 Control 校正后的描述性指标，运行时保留 scope-local refault、workload P95/错误与 MemAvailable 硬下限门。
- 文档：统一 `docs/PRODUCT-STATUS.md` 旧 R8 能力表与 R18-R21 用户委托 cgroup 路径口径；更新未发布中英文 release notes 与 memory 交接；新增本文档。
