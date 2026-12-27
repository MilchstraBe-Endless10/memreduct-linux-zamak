# R13 需求追溯纠错（任务 F）

- 目的：纠正 R12 文档中与历史证据不一致的状态描述，区分“历史 VERIFIED / 当前版本未复测 / 从未验证 / FAILED / BLOCKED”。
- 依据：只引用仓库内已归档的权威记录，不凭记忆改写。
- 已同步修改：`docs/R12-REQUIREMENTS-TRACEABILITY.md`、`docs/R12-EFFECT-ACCEPTANCE.md`。

## 1. 纠错总表

| # | R12 文档原写法 | 权威证据 | 纠正后的状态 |
|---|---|---|---|
| 1 | 真实系统安装/回滚/重装 **NOT RUN**（需 sudo，等待 Owner 批准） | `docs/R11-INSTALL-PLAN.md` §8 第 1–10 项全部 **VERIFIED**：正式安装 EXIT=0；6 目标 SHA-256 匹配（GUI `eb4b9587…`、helper `00d0debc…`、policy `1f4eced3…`、desktop `9a6ffadd…`、LICENSE `3972dc97…`、THIRD-PARTY `05032acf…`）；回滚输出 `Rollback complete: 6 target(s) restored to their exact pre-install state.`；重装 EXIT=0、新备份 `/var/lib/memreduct-zamak-backup/20261227-142505-586200576`、SHA-256 匹配、GUI 启动正常。`docs/R11-FINAL-ACCEPTANCE.md` §7.1 明确“真实安装/回滚/重装 10 项验收已全部执行（§8.4）”；§8.4 表格 10/10 **VERIFIED**；§8.5 真实 M0 页缓存回收与全局 `drop_caches=2/3` 受控实验完成。 | **VERIFIED（历史 R11 真实系统）**；R12 未重复执行。注：`docs/R11-FINAL-ACCEPTANCE.md` 早期段落（line 17/99）与 §8.4 标题仍写“未执行/第 8–10 项等待 sudo 密码”，属过时文本；以 §7.1、§8.4 表格、§8.5 为准。 |
| 2 | Windows 3.5.2 像素级截图对照 **NOT RUN/BLOCKED**（无 Windows 环境） | `docs/UI_FIDELITY_TEST_PLAN.md` line 119–121：PR #6/#7 已在隔离 GitHub Runner 上运行生产 GUI、采集 Windows v3.5.2 原生截图并生成视觉比较证据；控件几何 184/184 PASS，最大分量偏差 1.5 px；整页 1:1 像素一致性 **NOT PASS**。`docs/RELEASE-READY.md` line 125 同样记录“整页像素级对照 Windows 3.5.2 — NOT PASS”。 | **历史已执行；整页 1:1 像素一致性 NOT PASS**（几何 184/184 PASS，最大偏差 1.5 px）；不是 NOT RUN/BLOCKED。12 项译文差异仍 `DECISION_REQUIRED`。 |
| 3 | PSS 未在 R12 文档中单列 | `docs/Q13_CANDIDATE_REPORT.md`：cold start 3 s PSS 28,249 kB、main window 10 s 28,124 kB、20 s 28,128 kB、settled 40 s 30,101 kB（约 28–31 MB）；RSS 43,320–43,328 kB；用户接受约 28 MB。该测量来自历史构建。 | **历史 VERIFIED（测量）**；**当前 R13 构建未复测 PSS**（不宣称最新构建仍为 28–31 MB）。 |
| 4 | 自动清理编辑器/真实自动执行未区分 | `docs/RELEASE-READY.md` line 100：自动规则编辑器 GUI 车道用当时 HEAD 构建的 CI 二进制（`build/memreduct_zamak-3ba7d4f3…`，SHA-256 `8a8c28ce…`）运行 `scripts/ci/r10-final-xvfb.sh` → **19/19 PASS**（鼠标/键盘循环、canonical 144/122 bytes mode 600、重启恢复、越界回退、默认关闭无 `CI_AUTO_RUN`、无残留进程）；line 101：该车道是本地 Xvfb，不在 GitHub workflow；本轮未在真机开启自动模式执行真实回收。`docs/R11-REAL-MACHINE-ACCEPTANCE.md` line 117：自动模式真实执行未执行。 | **编辑器 GUI 车道 19/19 PASS（历史构建）**；**真实自动执行 NOT VERIFIED**（默认关闭，未在真机自动触发）。 |
| 5 | R12 anon 臂“ZRAM 0 增长、net_est 181.38 MiB”被当作净收益 | `docs/evidence/r12/r12-anon-experiment.json`：anon 臂 zram Δ0、swapfile2 t300 +1.09 GiB（immediate +181.30 MiB）、scope anon −377.22 MiB、MemAvailable +447.75 MiB、net_est 181.38 MiB（scope-local）。R13 只读诊断：disk backend、risk high、`pswpout` 6,103–8,360 页/s。 | **VERIFIED（受控 fixture，scope-local 观测）**；**不是整机净收益，也不是 ZRAM-only**；R13 已移除 `net_physical_estimate_bytes` 并分离字段。 |

## 2. 状态枚举（R13 统一口径）

| 状态 | 含义 |
|---|---|
| **VERIFIED（历史真机）** | 在真实系统/真实内核/真实桌面/真实安装上执行过，有归档日志/哈希/截图 |
| **VERIFIED（受控 fixture）** | 在自建隔离 fixture（如 `app-r12-exp-*`/`app-r13-exp-*`）上执行过，有原始 JSON |
| **VERIFIED（只读诊断）** | 只读采样/解析/评估通过，有原始只读 JSON；不改变系统 |
| **VERIFIED（确定性测试）** | ASan/UBSan 单测/构建通过；不代表真实效果 |
| **NOT VERIFIED** | 未在目标环境验证（如真实自动执行、真实用户应用 anon） |
| **NOT RUN** | 明确未执行（如 R13 真实 anon 实验，等待 Owner 批准） |
| **FAILED** | 已执行但目标未成立（如 PAGEOUT 净收益、scope-slab 净收益） |
| **BLOCKED** | 缺少外部条件（如真实应用协作释放无官方接口） |
| **PARTIAL** | 部分满足/部分未验证 |

## 3. R13 任务 A–F 状态

| 任务 | 交付 | 状态 |
|---|---|---|
| A：Swap 后端只读诊断 | `native/swap_backend.h/.c`、`scripts/r13_swap_diagnosis.py`、`docs/evidence/r13/swap-backend-diagnosis.json`、`docs/R13-SWAP-BACKEND-DIAGNOSIS.md`、`tests/test_r13_swap_backend.py`（20 tests） | **VERIFIED（只读诊断 + 确定性测试）**；未直接读取内核 per-CPU 缓存（已标注） |
| B：R12 匿名页执行器安全整改 | `native/anon_reclaim.h/.c`、`native/scheduler.h/.c`、`tests/test_r13_anon_safety.py`（34 tests）、`tests/test_r12_anon_reclaim.py`（23 tests 回归）、`docs/R13-ANON-SAFETY.md` | **VERIFIED（确定性测试）**；真实 anon 换出 **NOT RUN**（等待批准） |
| C：冷匿名页识别 | `native/cold_anon.h/.c`、`tests/test_r13_cold_anon.py`（17 tests）、`docs/R13-COLD-PAGE-DETECTION.md` | **VERIFIED（证据分级 + 确定性测试）**；不是逐页 oracle；当前机器无 sufficient 证据 |
| D：分层回收规划器 | `native/reclaim_planner.h/.c`、`tests/test_r13_reclaim_planner.py`（16 tests）、`docs/R13-RECLAIM-PLANNER.md` | **VERIFIED（纯函数测试）**；默认关闭、不接 GUI/自动规则 |
| E：效果实验方法整改 | `scripts/r13_effect_experiment.py`、`scripts/r12_anon_experiment.py`（`--owner-approved` gate + 14 参数 harness）、`tests/test_r13_experiment_plan.py`（15 tests）、`docs/evidence/r13/effect-preflight.json`、`docs/R13-EFFECT-EXPERIMENT-PLAN.md` | **VERIFIED（方法/脚本/只读预检/dry-run）**；真实实验 **NOT RUN**（等待 Owner 批准） |
| F：需求追溯纠错与集成 | 本文件、R12 文档状态更正、`zam.toml` 源列表、构建/全量回归/Draft PR | **VERIFIED（文档纠错 + 集成）** |

## 4. 8 个问题的文档索引

1. R12 为什么实际使用磁盘 Swap → `docs/R13-SWAP-BACKEND-DIAGNOSIS.md` §1–§2
2. 当前 ZRAM 还有多少真实可用容量 → `docs/R13-SWAP-BACKEND-DIAGNOSIS.md` §1.3
3. 是否存在可信的冷匿名页识别机制 → `docs/R13-COLD-PAGE-DETECTION.md` §1–§4
4. 当前机器究竟有多少可低代价回收的内存 → `docs/R13-RECLAIM-PLANNER.md` §3
5. R13 修复了哪些实际执行器缺陷 → `docs/R13-ANON-SAFETY.md` §1–§4
6. 哪些新机制值得下一轮真实实验 → `docs/R13-EFFECT-EXPERIMENT-PLAN.md` §4
7. 是否能在不破坏应用/数据/功能下接近 16 GB→8–9 GB → `docs/R13-RECLAIM-PLANNER.md` §3.4、`docs/R13-SWAP-BACKEND-DIAGNOSIS.md` §1、`docs/R13-EFFECT-EXPERIMENT-PLAN.md` §4
8. 哪些结论仍缺乏实证 → 本文件 §5

## 5. 仍缺乏实证的结论

1. **内核 per-CPU swap cluster 缓存固定在 swapfile2**：有观测与源码支持，但未直接读取内核缓存；属于“有证据支持的最可能原因”。
2. **zram0 的真实物理可用量**：`mem_limit` 为 root-only，`zram_limit_unlimited=1`；逻辑空闲 14.45 GiB 不等于新匿名页会进入 zram0。
3. **冷匿名页池规模**：`inactive_anon` 在 MGLRU 下波动/可能为 0；当前预检为 `none/high_refault`，没有 sufficient 证据；没有逐页 oracle。
4. **真实用户应用上的 anon 回收效果**：R12/R13 都未对真实用户应用执行；数据完整性、换入延迟、PSI/refault 影响未知。
5. **持续收益**：R12 单次实验 t300 被内核自然回收/噪声主导；R13 方法要求多 block、control-adjusted、CI，且单次实验不宣称持续收益；真实实验尚未运行。
6. **16 GB → 8–9 GB**：当前机器可低代价回收的文件页候选约 0.43 GiB（35 个 app.slice scope 的 inactive_file 估算），anon 0（证据不足 + 磁盘 swap 高风险），ZRAM 0（未观测到接收）；不换出活跃工作集/不丢弃热缓存无法达到 8–9 GB；该目标未达成。
7. **最新构建的 PSS**：历史 28–31 MB，R13 构建未复测。
8. **真实自动执行**：自动规则默认关；编辑器 GUI 车道 19/19 PASS 是历史构建的本地 Xvfb 车道；真实自动执行 NOT VERIFIED。
9. **真实系统安装/回滚/重装**：R11 已 VERIFIED（历史）；R13 未重复执行，已安装 production-release 哈希保持不变（`/usr/bin/memreduct-zamak` `eb4b9587…`、helper `00d0debc…`、policy `1f4eced3…`）。

## 6. 发布状态

- 继续暂停发布：PR #56（`feat/r11-release` → main，Draft）与 PR #57（`feat/r12-anon-reclaim` → `feat/r11-release`，Draft）保持 OPEN/Draft；不转 Ready、不合并、不 tag、不 Release、不关闭旧 PR、不删除分支。
- R13 在独立分支 `feat/r13-cold-anon`（基于 `e553ce4`）的 Draft PR 中交付；不修改已安装 production-release。
