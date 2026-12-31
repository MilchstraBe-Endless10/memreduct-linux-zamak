# RELEASE-READY — R11 发布准备基线（历史）

> 注：本文档记录 2026-12-27 的 R11 发布准备基线（`v0.3.0-beta.1` 候选，后暂停未发布），不代表当前发布状态。当前 `v0.4.0-beta.2` 发布记录、产物哈希与验收结果见 `docs/R22-RELEASE-READINESS.md` 与 `docs/release-notes/v0.4.0-beta.2.{en,zh-CN}.md`。

- 日期：2026-12-27
- 状态：**准备完成，等待 Owner 批准**（未转 Ready、未合并、未 tag、未发布 Release、未关闭旧 PR）
- 候选 PR：https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/pull/56（Draft，base `main` @ `6448a35`，head `capy/r11-final-production-release`）
- 代码 HEAD：`7c1532c6472223995bfe376004738caf023705e7`（`feat/r11-release` / `capy/r11-final-production-release`）
- 发布准备提交（本文件、`scripts/package-release.sh`、`packaging/RELEASE-INSTALL.md`、`packaging/PKGBUILD.release`、`docs/release-notes/`、`CHANGELOG.md`、脱敏修正）不修改任何源码、构建配置或 production-release 产物；其 SHA 见 PR #56 最新提交。

## 1. 候选提交与 CI

| 项 | 值 |
|---|---|
| 分支 | `feat/r11-release`（本地）/ `capy/r11-final-production-release`（PR head） |
| 代码 HEAD | `7c1532c`（`docs: record final HEAD and CI in R11 acceptance`，docs-only，代码与 `a2922a0` 相同） |
| 提交链（main..HEAD） | `a996cb6`、`d245537`、`904ffd2`、`8ba09e5`、`30012e7`、`08f1dc1`、`adc23b4`、`6691521`、`a2922a0`、`7c1532c` |
| PR #56 状态 | OPEN Draft，mergeable=true，mergeable_state=clean，approvals=0，reviews=[] |
| CI（`7c1532c`） | **15/15 checks 全绿**（`gh pr checks 56`）；6 个 workflow runs 全部 success：P2A-R4、input-integrity、R8-R1、P2B、build-and-test ×2 |
| CI（`a2922a0`） | 15/15 checks 全绿（10 个 workflow runs success） |
| 发布准备提交 CI | 推送后核对，结果见审批消息与 PR #56 |

## 2. 建议版本号

| 项 | 建议值 | 说明 |
|---|---|---|
| 版本号 | `0.3.0-beta.1` | 本项目自己的版本序列（`zam.toml` 为 `0.2.0`，CHANGELOG 有 `v0.2.0` 原型）；不复用上游 Windows Mem Reduct 3.5.2 版本号 |
| Git tag | `v0.3.0-beta.1` | 附注 tag，指向合并后的 `main` 提交 |
| GitHub Release | `v0.3.0-beta.1`，标记为 prerelease | 首个公开测试版 |
| Arch pkgver | `0.3.0beta1`（`pkgrel=1`） | `packaging/PKGBUILD.release` |
| 发布包文件名 | `memreduct-zamak-0.3.0-beta.1-x86_64.tar.gz` | 自包含 bundle + 可复现 tarball |

说明：`zam.toml` 的 `version = "0.2.0"` **未修改**。它参与构建指纹，改动会改变 production-release 二进制哈希，使已验收产物（`eb4b9587…`）失效；版本号只在发布层（tag、Release、PKGBUILD.release、Release Notes、CHANGELOG）表达。如 Owner 要求 `zam.toml` 同步为 `0.3.0-beta.1`，需要重新构建并重新跑 production-release 预检查与安装验收，不在本轮范围内。

## 3. 发布产物（production-release，已验收）

目录：`artifacts/r11/production-release/`（gitignore，本地产物）

| 产物 | SHA-256 | 大小 |
|---|---|---|
| `memreduct-zamak-production-release`（GUI） | `eb4b9587e61df7119cf52b7c57c83f043252c471ec174ca00b8a1b957103f8f0` | 2,426,896 B |
| `memreduct-zamak-helper`（页缓存 helper） | `00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68` | 16,584 B |
| `io.github.milchstrasse_endless10.memreduct.zamak.policy` | `1f4eced31a2c8da2fb9f67f7af3c5c8e518d95f8138ad7441f43396a5394b029` | 2,906 B |

- `production-release-sha256.txt`：三行与上表一致，`sha256sum -c` 通过。
- `gate-disassembly.txt`：4/4 PASS（`mr_production_clean_enabled=1`、`mr_xproc_capability_enabled=0`、`mr_crossproc_advise_enabled=0`、`mr_workingset_gui_enabled=0`）。
- `p3a-abi.log`：`leg_a=PASS`，61 asserts。
- `profile.txt`：`profile=production-release`、`base_profile=m0-installed-release`、`runtime=production-no-test-hooks`。
- 安装预检查：`bash scripts/install-arch.sh --check-production-release "$PWD/artifacts/r11/production-release/memreduct-zamak-production-release"` → `no_test_hooks=true`，三哈希一致。
- 已安装状态（本机，R11 真机验收后）：`/usr/bin/memreduct-zamak`=`eb4b9587…`、helper=`00d0debc…`、policy=`1f4eced3…`、desktop=`9a6ffadd…`、LICENSE=`3972dc97…`、THIRD-PARTY=`05032acf…`，与产物一致；本轮未重新安装或覆盖。

## 4. 发布包与校验和

打包脚本：`scripts/package-release.sh`（无 root、不写系统路径；校验 manifest → 安装器预检查 → 组装 bundle → 生成 `SHA256SUMS` → 可复现 tarball → 解包复验 `SHA256SUMS`、`production-release-sha256.txt` 与安装器预检查）。

```bash
bash scripts/package-release.sh
# 输出目录：artifacts/release-prep/release/
```

| 项 | 值 |
|---|---|
| Bundle 目录 | `artifacts/release-prep/release/memreduct-zamak-0.3.0-beta.1-x86_64/` |
| Tarball | `artifacts/release-prep/release/memreduct-zamak-0.3.0-beta.1-x86_64.tar.gz` |
| Tarball SHA-256 | `5b8acef4a51948299415e3e69edfabe37cf95212676617a70c7d2c1054267b95` |
| 校验文件 | `memreduct-zamak-0.3.0-beta.1-x86_64.tar.gz.sha256`（同目录） |
| 可复现性 | 连续两次运行 SHA-256 相同；`tar --sort=name --mtime='@0' --owner=0 --group=0 --numeric-owner` + `gzip -n -9`；目录 0755、文件固定 0644/0755 |
| 解包复验 | 解包后 `sha256sum -c SHA256SUMS`、`sha256sum -c production-release-sha256.txt`、`install-arch.sh --check-production-release` 全部通过 |

Bundle 内容（11 个文件）：

| 文件 | 说明 |
|---|---|
| `memreduct-zamak-production-release` | GUI（0755），安装为 `/usr/bin/memreduct-zamak` |
| `memreduct-zamak-helper` | 页缓存 helper（0755），安装为 `/usr/libexec/memreduct-zamak-helper` |
| `io.github.milchstrasse_endless10.memreduct.zamak.policy` | Polkit action（0644） |
| `production-release-sha256.txt` | 三产物 SHA-256 清单（安装器预检查逐行匹配） |
| `memreduct-zamak.desktop` | 桌面入口（来自 `packaging/memreduct-zamak.desktop`） |
| `LICENSE` | GPL-3.0-or-later |
| `THIRD-PARTY-NOTICES.md` | 第三方声明 |
| `INSTALL.md` | 安装/升级/回滚/卸载说明（来自 `packaging/RELEASE-INSTALL.md`，中英双语） |
| `RELEASE-NOTES.en.md` | 英文 Release Notes |
| `RELEASE-NOTES.zh-CN.md` | 中文 Release Notes |
| `SHA256SUMS` | bundle 内全部文件校验和 |

Arch 包配方：`packaging/PKGBUILD.release`（`pkgver=0.3.0beta1`，`source` 指向 GitHub Release 资产 `v0.3.0-beta.1/memreduct-zamak-0.3.0-beta.1-x86_64.tar.gz`，`sha256sums` 绑定上表 tarball SHA-256，`options=('!strip' '!debug')` 保持安装字节与已验收产物一致，`package()` 安装同样 6 个目标）。`packaging/PKGBUILD`（DRAFT 源码构建配方）保持不动。

> 注意：tarball 尚未上传到 GitHub Release（等待批准）。`PKGBUILD.release` 的 URL 与 `sha256sums` 绑定的是本地构建的可复现 tarball；合并后若重新运行 `scripts/package-release.sh` 且 bundle 输入未变，SHA-256 应保持 `5b8acef4…`，上传前需再次核对；若 SHA 变化，必须同步更新 `PKGBUILD.release` 后再 tag。

新增静态测试 `tests/test_release_packaging.py`（4 tests，CI `linux` job 自动运行）：发布输入存在、`scripts/package-release.sh` 语法、`packaging/PKGBUILD.release` 绑定 tarball 且安装路径/模式与安装器 release 计划一致、Release Notes 版本与限制口径。

## 5. Release Notes

- 中文：`docs/release-notes/v0.3.0-beta.1.zh-CN.md`
- 英文：`docs/release-notes/v0.3.0-beta.1.en.md`

内容覆盖：已支持的真实回收机制（默认 file-first 均衡清理、独立手动 M0 整机页缓存清理）、默认关闭项（自动清理规则、PAGEOUT、scope-slab、全局 slab）、托盘与实时曲线、内存构成诊断、设置持久化与恢复、事务化安装/回滚/卸载、已验证的 Linux 桌面环境（Arch x86_64 + Hyprland 0.56.2/Wayland + Omarchy quickshell + Polkit/hyprpolkitagent）；明确限制（不承诺固定释放量、`Cached`/`MemFree` 变化≠整机净收益、M1 PAGEOUT 默认关闭且净收益 FAILED、scope-slab 未证明有效增益、真实应用协作释放不支持、与 Windows Mem Reduct 3.5.2 非功能完全对等、整页像素对照 NOT PASS）。未使用「一键释放 8 GB」等未经验证宣传。

## 6. 自动清理验收证据

- 单元/集成验收：`TMPDIR=/dev/shm python3 -m unittest tests.test_r11_auto_acceptance -v` → **12 tests OK**，覆盖阈值触发、定时触发、最小间隔、冷却、滞回、重复触发防护、无候选安全停止、关闭后不调度、仅 file-first、全局/协作位不可达、GUI 桥接拒绝、隔离配置持久化。CI `linux` job 运行同一测试集。
- 自动规则编辑器 GUI 车道：用当前 HEAD 构建的 CI 二进制（`build/memreduct_zamak-3ba7d4f3…`，SHA-256 `8a8c28ce…`）运行 `TMPDIR=/dev/shm/r10t ARTIFACT_DIR="$PWD/artifacts/release-prep/auto-editor-lane" bash scripts/ci/r10-final-xvfb.sh <ci-binary>` → **19/19 PASS**（鼠标/键盘循环、canonical 144/122 bytes mode 600、重启恢复、越界回退、默认关闭无 `CI_AUTO_RUN`、无残留进程）。
- 说明：`scripts/ci/r10-final-xvfb.sh` 是本地 Xvfb 车道，不在 GitHub workflow 中；自动执行验收在 CI `linux` job 的 unittest 中。本轮未在真机开启自动模式执行真实回收（默认关闭不变）。
- 默认值核对：`native/auto_rules.c` `enabled=0`/`interval_enable=0`/`mask=1`；`native/scheduler.c` `slab_enabled=0`/`coop_enabled=0`；`mr_sched_gate_global_slab()` 恒 0；默认构建 `production_clean_gate_default` 返回 0，production-release 使用 enabled TU。

## 7. Windows Mem Reduct 3.5.2 功能对照摘要

完整对照见 `docs/R10-MEMREDUCT-352-PARITY.md`（R10 基线，部分条目已被 R11 更新，见下）。

| 功能面 | 状态（R11 更新后） |
|---|---|
| 主窗三组统计 | Physical memory / Swap 已实现；System working set 在 Linux 无等价，界面如实标注 |
| 均衡清理（file-first） | 已实现且为默认；R11 真机受控执行 VERIFIED（请求 96 MiB / 接受 95.1 MiB / 3 批 / `pressure_worse` / `idle`；仅已纳入 scope、仅文件页） |
| 独立手动 M0 整机页缓存清理 | 已实现；R11 真机 `drop_caches=1` VERIFIED（`Cached` −2.50 GiB、`MemFree` +2.45 GiB、`MemAvailable` −55,808 kB，不宣称净收益） |
| 自动清理规则引擎 + 设置 UI | 已实现，默认关闭；R11 自动执行验收 12 tests OK + 编辑器 GUI 19/19 PASS |
| 系统托盘 | 已实现；R11 真机 SNI + DBusMenu + 60 槽历史曲线（sparkline）VERIFIED（R10 的「曲线绘制未实现」已更新） |
| 内存构成诊断 / PSI / refault / ZRAM 只读 | 已实现 |
| 设置持久化与恢复 | 已实现（schema 2、0600、损坏/未来 schema 备份恢复）；R11 真机 VERIFIED |
| 事务化安装 / 回滚 / 卸载 | 已实现；R11 真机 10 项验收全部 VERIFIED（含回滚到旧版本、重装） |
| 单进程 PAGEOUT（M1） | 默认关闭；实测净收益 FAILED |
| scope-slab | 默认关闭（opt-in）；R11 真机复测 FAILED（EAGAIN 部分回收） |
| 全局 slab（`drop_caches=2`） | 产品不启用；仅受控实验记录（Slab −70,548 kB） |
| 全局 `drop_caches=3` | 产品不启用；仅受控实验记录 |
| 真实应用协作释放 | 架构 VERIFIED，真实应用 BLOCKED（本版不支持） |
| Shift+Tab 反向导航 | 未实现（键桥限制） |
| 全局热键 / 开机自启 / 最小化启动 / Skip UAC / 更新检查 | 未实现（平台不适用或明确不做） |
| 整页像素级对照 Windows 3.5.2 | NOT PASS |

## 8. 已知限制（发布口径）

1. 不承诺固定释放量；均衡清理只报告请求量、内核接受量与稳态观测。
2. `Cached` / `MemFree` 下降不等于整机净物理内存释放；`MemAvailable` 未必上升。
3. PAGEOUT（M1）默认关闭且净收益 FAILED；scope-slab 默认关闭且真机复测 FAILED；全局 slab 不启用。
4. 真实应用协作释放不支持。
5. 与 Windows Mem Reduct 3.5.2 非功能完全对等；整页像素对照 NOT PASS。
6. 仅在 Arch Linux x86_64 + Hyprland/Wayland（Omarchy）端到端验证；托盘图标可见性取决于桌面 SNI 宿主与栏布局。
7. 版本号 `0.3.0-beta.1` 为本项目自有；`zam.toml` 仍为 `0.2.0`（见 §2）。

## 9. 历史 PR 处置清单（#40–#56）

| PR | 标题 | 分支 | 状态 | 处置建议 |
|---|---|---|---|---|
| #40 | r8(A): executor fixes — probe decoupling, accounting, fail-closed telemetry, EAGAIN three-state | `feat/r8-adaptive-reclaim` | MERGED（2026-12-26T13:13Z） | 无需动作 |
| #41 | r8(B): working-set reclaim — capability map, process_madvise chain, ZRAM ledger gates, M1 candidate profile | `feat/r8-workingset-reclaim` | MERGED（2026-12-26T13:13Z） | 无需动作 |
| #42 | r8(D): GUI closure — dead code removal, advanced wsbr entry, four-column result page | `feat/r8-clean-ui-finalization` | MERGED（2026-12-26T13:13Z） | 无需动作 |
| #43 | r8(C): reclaim calibration — seven-arm screening, paired rounds, honest verdict | `feat/r8-reclaim-calibration` | MERGED（2026-12-26T13:13Z） | 无需动作 |
| #45 | R8-R1 remediation: fail-closed safety gates + dedicated workingset Polkit action (Issue #44) | `feat/r8-r1-remediation` | OPEN Draft | 被 #56 完整覆盖（head 是 `origin/main` 祖先）；合并后关闭，保留分支 |
| #46 | R8-R3: helper short-return honesty + transactional installer (review fixes) | `feat/r8-r3-hardening` | OPEN Draft | 同上 |
| #47 | R8-R4: complete the install transaction — post-install verification failures now restore | `feat/r8-r4-transaction` | OPEN Draft | 同上 |
| #48 | R8-R5: pre-install acceptance VERIFIED; B–E BLOCKED pending install authorization | `feat/r8-r5-acceptance` | OPEN Draft | 独有提交 `5561a11`（SHORT_TERM 脱敏，main 已含 `<user>` 行）与 `f8f966a`（r6 脚本/测试，main 已有更新版本，`test_r6_experiments.py` 相同）已被 main/#56 覆盖；合并后关闭，保留分支 |
| #49 | R8-R6: reclaim capability evidence — polkit integrity analysis, PAGEOUT experiment harnesses, product recommendations | `feat/r8-r6-capability` | OPEN Draft | 被 #56 完整覆盖；合并后关闭，保留分支 |
| #50 | R8-R7: real PAGEOUT execution and product benefit validation | `feat/r8-r7-real-pageout` | OPEN Draft | 同上 |
| #51 | R8-R8: default balanced-clean core — memory composition diagnostics, engine audit, paired A/B, product decisions | `feat/r8-r8-balance-core` | OPEN Draft | 同上 |
| #52 | R9 unified integration candidate: multi-mechanism reclaim engine + product integration | `feat/r9-unified-reclaim` | MERGED（2026-12-26T13:13Z，以 Draft 合并） | 无需动作 |
| #53 | R9.1: real-effect closure — slab verification (honest negative), cooperative status in GUI, integration re-audit | `feat/r9-1-real-effect-closure` | OPEN Draft | 被 #56 完整覆盖；合并后关闭，保留分支 |
| #54 | R9.2: scheduler NULL-safety, verified cooperative endpoints, honest reclaim semantics, slab forensic fix | `feat/r9-2-scheduler-coop-safety` | OPEN Draft | 同上 |
| #55 | R10: unified release candidate — engine optimization, coop safety, tray, auto rules, effect regression, integration | `feat/r10-release` | MERGED（2026-12-26T13:13Z，merge commit `6448a35`） | 无需动作 |
| #56 | R11-FINAL: production-release build, installer wiring, GUI polish, auto-clean acceptance | `capy/r11-final-production-release` | OPEN Draft（本候选） | 批准后转 Ready → 合并 → tag/Release |

- #44 是 Issue，不是 PR。
- 当前无 GitHub Release，远端无任何 tag（`git ls-remote --tags origin` 为空；本地仅有 preserve/backup tag）。
- 所有历史分支保留，不删除。

## 10. 合并、tag 与 GitHub Release 方案（待批准）

1. **转 Ready**：`gh pr ready 56`（Draft → Ready for review）。
2. **合并前核对**：PR #56 最新 head CI 15/15 全绿、mergeable=clean、无未解决 review 意见、`gh pr view 56` 确认 head SHA。
3. **合并**：使用 merge commit（与 PR #55 的 `6448a35 Merge pull request #55 …` 一致），并绑定 head：
   `gh pr merge 56 --merge --match-head-commit <最终 head SHA>`。
4. **合并后验证**：`git fetch origin main`；确认 `origin/main` 包含合并提交；等待 `main` 上 CI 全绿；在 `main` 检出上运行 `python3 scripts/verify_project.py`、`python3 -m unittest tests.test_publication_hygiene tests.test_install_uninstall_package tests.test_install_rollback tests.test_r11_install_release tests.test_r11_auto_acceptance`；重新运行 `bash scripts/package-release.sh` 确认 tarball SHA-256 仍为 `5b8acef4…`（若变化则停止并更新 `PKGBUILD.release`）。
5. **Tag**：在合并提交上创建附注 tag `v0.3.0-beta.1` 并推送 `origin v0.3.0-beta.1`。
6. **GitHub Release**：创建 `v0.3.0-beta.1`（prerelease=true），标题 `Mem Reduct Zamak v0.3.0-beta.1 — first public beta`，正文使用英文 Release Notes 并链接中文版；上传资产 `memreduct-zamak-0.3.0-beta.1-x86_64.tar.gz` 与 `memreduct-zamak-0.3.0-beta.1-x86_64.tar.gz.sha256`。
7. **关闭被覆盖的历史 PR**：#45、#46、#47、#48、#49、#50、#51、#53、#54 各留一条说明（被 #56 / main 完整覆盖，保留分支），然后关闭；不删除分支。
8. **失败即停**：任一步失败立即停止后续发布动作，保留现场并回报 Owner。

## 11. 安全与脱敏检查

- `python3 -m unittest tests.test_publication_hygiene -v` → **3/3 OK**（新增本机主机名 pattern 与长度断言；扫描全部 tracked 文件）。
- 本轮修正：`docs/R8-CALIBRATION-REPORT.md`、`docs/R8-R1-REMEDIATION-REPORT.md` 主机名 → `<host>`；`docs/Q12_CHECKPOINT_2026-11-13.md`、`docs/Q12_LEDGER_INDEX.md` 会话/记忆 ID → 占位符。`git grep` 确认无残留。
- 发布包与新增文档扫描：无本机用户名、主机名、私有挂载路径、会话 ID、凭据、私有实验日志；路径统一使用 `/path/to/...` 或仓库相对路径。
- 本轮未使用 sudo，未读取、复述或传递任何密码；未执行新的 PAGEOUT / 全局 `drop_caches` 实验；未修改 Swap/ZRAM、PAM 或 Polkit 系统规则；未杀用户应用；未覆盖已安装的 production-release。
- `artifacts/` 被 gitignore；tarball 为本地构建产物，是否作为 GitHub Release 资产上传由 Owner 批准。

## 12. 审批检查点（需要 Owner 明确批准）

以下动作在 Owner 明确批准前**不会执行**：

1. PR #56 Draft → Ready for review。
2. 合并 PR #56 到 `main`（merge commit，绑定 head SHA）。
3. 合并后在 `main` 上验证并创建/推送 tag `v0.3.0-beta.1`。
4. 创建 GitHub Release `v0.3.0-beta.1`（prerelease）并上传 tarball 与 `.sha256` 资产。
5. 关闭被 #56 完整覆盖的历史 PR（#45、#46、#47、#48、#49、#50、#51、#53、#54），保留全部分支。

请 Owner 确认：版本号 `0.3.0-beta.1` / tag `v0.3.0-beta.1`、发布包内容与 SHA-256、中英文 Release Notes、合并方式（merge commit）、以及是否批准上述 1–5 步。任一步失败将立即停止后续动作。
