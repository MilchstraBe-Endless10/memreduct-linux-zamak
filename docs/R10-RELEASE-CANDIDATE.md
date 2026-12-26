# R10 发布候选清单（Release Candidate）

- 日期：2026-12-26
- 统一发布分支：`feat/r10-release`（自 `feat/r10-f-integration` @ `c92e80a` 切出）
- 目标：`main`（`0ae2100`）；merge-base(main, HEAD) = `0ae2100`
- 统一 Draft PR：**#55**（https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/pull/55，面向 main，Draft，不自动合并）
- 代码 HEAD：`c92e80a28b08ac14471801ddb8b33b58151e3b58`（文档提交在其后）
- 纪律：未合并、未删除分支、未向上游提交、未执行真实 PAGEOUT/slab/drop_caches/
  Swap/ZRAM/Polkit/PAM 操作、未杀用户应用、未覆盖系统安装文件。

## 1. 分支与提交

- 基线：R9.2 / PR #54 head `d194dfe`（`feat/r9-2-scheduler-coop-safety`）。
- 候选包含：R9（`a973009`）→ R9.1（`3958c8d`）→ R9.2（`d194dfe`）→ R10 六线
  （`d194dfe..c92e80a` 共 45 提交）→ 本批文档提交。
- R10 提交映射见 `docs/R10-IMPLEMENTATION-REPORT.md` §3。
- 分支拓扑：`feat/r10-a-engine-opt` @ `577bfcc`、`feat/r10-b-coop-safety` @
  `e7a47f5`、`feat/r10-c-tray` @ `a9d355e`、`feat/r10-d-auto-rules` @ `5c77d49`、
  `feat/r10-e-effect` @ `a28653a` 均为 `feat/r10-f-integration` 的祖先。

## 2. 构建产物与 SHA-256

所有构建均在非 root（uid 1000）、`TMPDIR=/dev/shm/r10t`、Zamak 0.2.0、GCC 16.2.1、
GTK 3.24.52 下完成；未安装、未执行任何特权操作。

### 2.1 默认 production（`scripts/ci/build-production-gui.sh`）

| 产物 | SHA-256 | 大小 |
|---|---|---|
| `artifacts/p2b/memreduct-zamak-production` | `8f5238966b4f89555e541ddd40417437ba20af717eedfc847ed3bd1fc8bc29df` | 2,363,440 |
| `artifacts/p2b/memreduct-zamak-ci-test` | `e031c61b7e28f8426d8c45fa80cac25ebaa26363efa496f97936d1610c243505` | 2,390,800 |
| `artifacts/p2b/memreduct-zamak-helper` | `00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68` | 16,584 |

- 构建结果：`Production GUI (no test hooks), CI GUI, and existing C helper built successfully.`
- 符号/字符串隔离：`nm` 无 `mr_gui_test_|mr_ci_emit|mr_start_reclaim_mock|mr_(xproc|cand)_test_`；
  `strings` 无 `MEMREDUCT_CI|MEMREDUCT_TEST|P2C_FONT_CANDIDATE`。
- Gate 反汇编（`verify-gate-disassembly.sh`，期望 0/0/0/0）：**4/4 PASS**（全部
  `returns_0`）；证据 `r10final_tmp/gate-default.txt`。
- P3A ABI（`p3a-preferences-abi.sh artifacts/p2b/memreduct-zamak-production`）：
  **PASS**（`leg_a_pass=61 leg_a_fail=0 leg_a_not_run=0`；canonical 字节、0600/0700、
  新进程读回、reset 默认字节全部通过）。
- 全量 unittest（构建脚本内）：**1217 tests OK**（skipped=6，expected failures=1，
  516.174 s）；`zam check .` CHECK OK；`zam test .` 192 passed 0 failed。

### 2.2 production-clean（`scripts/ci/build-production-clean-gui.sh`）

| 产物 | SHA-256 | 大小 |
|---|---|---|
| `artifacts/p0a/memreduct-zamak-production-clean` | `a0da910e02a2448e6233296d25fe411750612dbf810a45bb853685e9d7786a68` | 2,363,440 |
| `artifacts/p0a/memreduct-zamak-helper` | `00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68` | 16,584 |

- 构建结果：`Production-clean GUI + helper built successfully.`
- 全量 unittest（构建脚本内）：**1217 tests OK**（skipped=6，expected failures=1，520.604 s）；
  `zam check .` CHECK OK；`zam test .` 192 passed 0 failed。
- Gate 反汇编（期望 1/0/0/0）：**4/4 PASS**（`mr_production_clean_enabled=returns_1`，
  其余 `returns_0`）；证据 `artifacts/p0a/gate-disassembly.txt`。
- P3A ABI：**PASS**（`leg_a_pass=61 leg_a_fail=0 leg_a_not_run=0`）。
- 符号/字符串隔离：无测试符号/测试环境钩子。

### 2.3 m1-opt-in-candidate（`scripts/ci/build-production-crossproc-gui.sh m1-opt-in-candidate`）

| 产物 | SHA-256 | 大小 |
|---|---|---|
| `artifacts/p3c-crossproc/memreduct-zamak-production-crossproc-candidate` | `b25c7bd11493d71a45272d479013bf53b5a3019baa37a153de43e74a39dcc7b5` | 2,363,440 |
| `artifacts/p3c-crossproc/memreduct-zamak-workingset-helper` | `d2809f5fb6562e3e9b77188b7016d7d48fd1674ed41e3e74594bcf25f53c5c71` | 35,112 |

- 构建结果：`Built profile=m1-opt-in-candidate without test hooks; no install or reclaim request was run.`
- 全量 unittest（构建脚本内）：**1217 tests OK**（skipped=6，expected failures=1，536.226 s）；
  `zam check .` CHECK OK；`zam test .` 192 passed 0 failed。
- Gate 反汇编（期望 0/1/1/1）：**4/4 PASS**（`mr_production_clean_enabled=returns_0`，
  `mr_xproc_capability_enabled=returns_1`，`mr_crossproc_advise_enabled=returns_1`，
  `mr_workingset_gui_enabled=returns_1`）；证据 `artifacts/p3c-crossproc/gate-disassembly.txt`。
- P3A ABI：**PASS**（`leg_a_pass=61 leg_a_fail=0 leg_a_not_run=0`）。
- 符号/字符串隔离：无测试符号/测试环境钩子；未安装、未执行。

### 2.4 统一 CI 构建（`scripts/zam-build.sh .`）

- 输出：`build/memreduct_zamak-9d1754e261021cb92a2aa042301890df555fa6c73591217996ab99ff17410864`
- SHA-256：`e031c61b7e28f8426d8c45fa80cac25ebaa26363efa496f97936d1610c243505`
- 与 `artifacts/p2b/memreduct-zamak-ci-test` 字节一致（同一构建门产物）。

## 3. 测试与验收摘要

| 检查 | 结果 |
|---|---|
| 全量 unittest（短 TMPDIR） | **1217 tests OK**（skipped=6，expected failures=1，516.174 s） |
| `zam check .` | CHECK OK |
| `zam test .` | 192 passed, 0 failed |
| `bash -n scripts/*.sh scripts/ci/*.sh` | PASS（39 scripts） |
| `python3 scripts/verify_project.py` | PASS（34 required files） |
| ASan/UBSan `test_r9_scheduler` / `test_r9_app_coop` / `test_r10_auto_rules` | 见 `docs/R10-FINAL-ACCEPTANCE.md` |
| 安装/回滚 `test_install_rollback.py` | 见 `docs/R10-FINAL-ACCEPTANCE.md` |
| 发布卫生 `test_publication_hygiene.py` | 见 `docs/R10-FINAL-ACCEPTANCE.md` |
| 新 Xvfb 交互车道 `r10-final-xvfb.sh` | **19/19 PASS** |
| `p3a-preferences-xvfb.sh`（production 二进制） | **PASS**（108 ok，0 NOT RUN，0 FAIL） |
| `p2b-production-xvfb.sh`（production 二进制） | **PASS**（337×415、927 色、20 s 驻留、WM close exit 0） |
| `r7-smart-clean-xvfb.sh` | **PASS** |
| `p2e-return-key-focus-xvfb.sh` | **PASS** |
| `p3a-recovery-gui-xvfb.sh` | **PASS** |
| `input-integrity-xvfb.sh` | **PASS**（36/36 到达，0 丢失） |
| `p3b` / `p3c` / `p3d` | **FAILED / 过时或已知限制**（见 `docs/R10-FINAL-ACCEPTANCE.md` §4） |
| `p2c-settings-xvfb.sh` | 本机 **NOT RUN**（缺 wmctrl）；CI **PASS**（head `1d87f0d`） |
| 统一 Draft PR CI | **PASS**（PR #55，head `1d87f0d`，16/16 checks；7 个 workflow run 全部 success） |

## 4. Gate 反汇编汇总

| 构建 | 期望（clean/xproc/advise/workingset） | 实测 | 判定 |
|---|---|---|---|
| 默认 production | 0/0/0/0 | 0/0/0/0 | **PASS** |
| production-clean | 1/0/0/0 | 1/0/0/0 | **PASS** |
| m1-opt-in-candidate | 0/1/1/1 | 0/1/1/1 | **PASS** |
| m0+m1-candidate（可选） | 1/1/1/1 | 未构建（本轮不要求） | NOT RUN |

## 5. P3A ABI 汇总

| 二进制 | 结果 |
|---|---|
| 默认 production | **PASS**（61 asserts，0 fail，0 not run） |
| production-clean | **PASS**（61 asserts，0 fail，0 not run） |
| m1-opt-in-candidate | **PASS**（61 asserts，0 fail，0 not run） |

## 6. 合并顺序与批准

- 本 Draft PR 直接面向 `main`，包含 R9 → R9.1 → R9.2 → R10 全部候选提交；
  合并前需 Owner 审查与批准，**不自动合并**。
- 既有 PR #52（R9）、#53（R9.1）、#54（R9.2）保持 OPEN/Draft；不关闭、不删除分支。
- 合并前建议：确认 CI 全绿、`docs/R10-FINAL-ACCEPTANCE.md` 的 R11 批准项已由 Owner
  逐项确认；真实 PAGEOUT/slab/全局 drop_caches 不在本 RC 默认能力内。

## 7. 已知限制

见 `docs/R10-FINAL-ACCEPTANCE.md` §4 与 `docs/R10-MEMREDUCT-352-PARITY.md` §9。
