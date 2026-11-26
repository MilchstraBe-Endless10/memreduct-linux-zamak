# Q18-E 第一份报告：PR14 CI 复核 + 效果三级目标判定（t11 前半）

状态：t11 交付 1（CI 复核）与交付 2（效果三级判定框架+本机判定链）。交付 3-5（四级验证矩阵、效果对照、产物审计）等 t13 落地后补做，汇总于 docs/Q18-E-AUDIT-FINAL.md。
工作目录：worktrees/q18-e，分支 `q18/e-audit-ci`，基线 `c361227`。取证时刻：2026-11-27 00:00-00:05。
数据来源：`gh pr view 14`（实时）、`gh run list`、git show（PR 头 95907ee 与 cb5fb93 两个版本的 CI 文件）、t4 commit message、`worktrees/q18-a/docs/Q18-A-CAPACITY-LEDGER-REPORT.md`（t12，commit 0f5ce46）。

---

## 0. 一句话结论

PR14 当前的两个 FAILURE 不是产品缺陷，是「CI 跑的旧脚本在等生产二进制被刻意拆掉的通道」的必然超时；修复（cb5fb93）已在本仓库但**尚未进入 PR14**。五个负向测试经逐个评估全部真实覆盖失败场景、无 skip/expected-failure/重跑假绿通道，但它们是一次性验证证据、不是 CI 常驻——「守卫自身退化无 CI 级保护」这一缺口如实标注。本机按 t12 账本判定落在效果三级目标的第一级门槛之下（保守预算 0，PSI 回落后上界 0.93 GiB < 1 GiB），当前档位：**第三级「无合适页则如实停止」**。

---

## 1. 交付一：PR14 CI 逐 job 复核

### 1.1 决定性前提：cb5fb93 不在 PR14 里

```
gh pr view 14 --json headRefOid   → 95907eeda99b1a54f8793dc2f3d6737ee9a43ab7
git merge-base --is-ancestor cb5fb93 95907ee → 非（NO）
```

即：t4 修复的两个 lane 脚本 + workflow（cb5fb93，2026-11-26 17:25，改动仅 `scripts/ci/p2b-production-xvfb.sh`、`scripts/ci/p2b-production-wayland.sh`、`.github/workflows/p2b-production-gui.yml` 三个文件）**尚未进入 PR 分支**。PR14 最近四次 run 全部跑在 head `95907ee` 的旧脚本上（`gh run list --branch pr/q16-scoped-reclaim` 实证）。

### 1.2 六个 job 逐个判定（覆盖 / 部分 / 未覆盖 + 证据）

| job（workflow 来源） | CI 结论 | 判定 | 证据 |
|---|---|---|---|
| Production UI (Xvfb / XTEST)（p2b-production-gui.yml → production-x11） | **FAILURE** | **未覆盖**：旧脚本 45 处 `wait_for_marker`（PR 头脚本 :212-296 实见 `CI_PRODUCTION_START` 等）在等生产二进制无法发出的标记——`gui_runtime_prod.c:85` stub 了 `mr_runtime_emit`，`gui_window_prod.c` 定义 MR_GUI_PRODUCTION 后 `gui_window.c:7-16` 把 getenv/fprintf/fputs/fflush 全变空宏。失败是恒定超时，与窗口质量无关 | `git show 95907ee:scripts/ci/p2b-production-xvfb.sh` :134/:212-296；cb5fb93 commit message 根因段；t4 实测（本机真 X11 下窗口 0.19-0.71s map、几何稳定、exit 0） |
| Production UI lifecycle (Weston Headless / Pixman)（p2b-production-gui.yml → production-wayland） | **FAILURE** | **未覆盖**：16 处 marker grep 断言永远不可满足；「15 秒内自行退出」读不到 `MEMREDUCT_CI_EXIT_MS`（同上空宏）必然超时 | `git show 95907ee:scripts/ci/p2b-production-wayland.sh`；cb5fb93 commit message |
| GTK Canvas lifecycle (Weston Headless / Pixman)（p2a-r4-isolated-gui.yml → wayland-headless） | SUCCESS | **覆盖**（对象是 CI 二进制 + 交互契约）：p2a lane 对会 emit 的 CI 二进制跑交互矩阵，这是设计意图——交互契约由 CI 二进制承载（cb5fb93 commit message「not-run.txt」段亦声明此分工） | `git show 95907ee:.github/workflows/p2a-r4-isolated-gui.yml`；run 结论 SUCCESS |
| GTK Canvas input (Xvfb / XTEST)（p2a-r4-isolated-gui.yml → x11） | SUCCESS | 同上，**覆盖** | 同上 |
| linux ×2（test.yml → build-and-test） | SUCCESS ×2 | **覆盖**：单元测试 / shell 语法 / 治理文件 / 非特权 C 安全测试 | `git show 95907ee:.github/workflows/test.yml` |

### 1.3 cb5fb93 新断言结构复核（修复在等待合入，先审代码）

新 X11 lane 的必需断言全部进程外、六项（cb5fb93 commit message + 新脚本实现核对）：

1. 窗口存在且 viewable（xdotool 搜索归属校验）
2. `_NET_WM_PID` 等于被测进程 pid（:439-444 区域）
3. 几何契约 337×[369..460] band（:69-72 常量、:402-421 断言；415 = GTK header bar toplevel，369 = client 区——修复了旧脚本硬编码 369 导致的本机实测矛盾）
4. 非空白渲染（:358 assert_rendered）
5. residency 存活（:77 `P2B_RESIDENCY_SECONDS:-20`）
6. WM_DELETE_WINDOW 后 exit 0 + 窗口销毁

假绿通道全量扫描（对 cb5fb93 三个文件跑 `continue-on-error | || true | if: always | expected failure | skip`）：
- 无 continue-on-error；无 expected-failure；脚本头明写 "Nothing here is skipped"（新 xvfb :45）。
- 命中的 `|| true` 全部是清理/采样路径（kill、wait、strings 计数展示），不在断言链上。
- `if: always()` 仅两处，都是 artifact 上传步骤（:97、:153）——保留证据，正确。
- marker 通道降级为「纯记录」：仍采样 strings 计数（:108）但不满足任何必需断言。

### 1.4 五个负向测试逐个评估（t4 的防假绿证据）

来源：cb5fb93 commit message :64-70。性质：**一次性本地验证，未进 CI**（commit 文件清单无测试文件；仓库内亦无对应常驻脚本——`grep negative|fake.green` 于 scripts/ci 与 tests 仅命中无关项）。

| # | 负向注入 | 期望 | 评估 |
|---|---|---|---|
| 1 | 用 CI 二进制冒充 production | exit 1（test symbols 检测） | 真覆盖「拿错二进制」假绿；对应的 `assert_production_binary`（:95-117）已常驻 CI，检测本身每次 run 都执行 |
| 2 | 可执行文件缺失 | exit 2 | 真覆盖；`[[ -x "$app" ]] || exit 2`（:88）常驻 |
| 3 | 几何契约收紧到 999 | exit 1（337≠999） | 真覆盖「几何断言放水」；band 断言常驻（:402-421），999 注入验证的是断言真的会拒 |
| 4 | 渲染门槛抬到真实色数之上 | exit 1 | 真覆盖「渲染断言放水」；assert_rendered 常驻 |
| 5 | 窗口标题改掉 | exit 1（找不到窗口） | 真覆盖「窗口归属放水」；标题+`_NET_WM_PID` 双重归属校验常驻 |

结论：**无假绿路径**。断言本体每次 run 都在；负向注入证明断言真的会拒——但只发生过一次（t4 本地），CI 不会周期性重演。如实标注的缺口：断言机器自身退化（例如 assert_rendered 被人调松）没有 CI 级回归保护——守卫无守卫。建议（交付 5 之后再细化）：把五个负向注入固化成 `scripts/ci/p2b-negative-selftest.sh`（本地或 CI 定期跑，与主 lane 分离）。

### 1.5 未验证项（不许美化）

- Wayland lane 的 cb5fb93 重写**本机无 weston 未实跑**，仅语法与二进制分类校验；重写基于源码推理。其首次真验证只能发生在 runner 上——这正是「cb5fb93 必须尽快进入 PR14」的理由之一：现在的 FAILURE 不提供任何信息，合入修复后 Wayland lane 的成败才是有效信号。
- openbox 变体（旧脚本装 openbox）在 t4 本机缺失未验证；新脚本去 WM 直连 Xvfb，降低了一层环境依赖，但 runner 实测仍待合入后观察。

### 1.6 给 owner 的 CI 行动建议（即时可做，属 CI 影响面）

1. 把 cb5fb93（或其 rebase 版）并入 PR14 的头——否则两个 p2b job 恒红，PR14 无法达到可合并状态；这是纯 CI 文件改动，不触碰 PR 的 scoped 产品代码。
2. 合入后重跑：预期 production-x11 转绿（t4 本机证据充分）；production-wayland 首次获得真实信号，若仍红则按 not-run.txt 与 runner 日志二次定位。

---

## 2. 交付二：效果三级目标判定框架 + 本机判定链

### 2.1 框架（按 t11 任务卡原文固化）

| 级 | 触发条件 | 目标姿态 |
|---|---|---|
| 一 | 候选 ≥ 1 GiB | 争取「持续可用余量明显改善」（MemAvailable 口径，t+300 观察） |
| 二 | 候选 4-7 GiB | 仅当容量账本证明确有足够冷驻留页且安全约束允许时争取；**不设保底** |
| 三 | 无合适页 | 如实停止，不制造收益叙事 |

判定的权威输入是 t12 的容量账本（`mr_cap_budget_query`：REFUSE / THROTTLE_FILE_ONLY / ALLOW 三档 + 五瓶颈位 + 四拒绝原因），判据字段是门控后的 `total_safe_bytes`，不是原始估计。

### 2.2 本机判定链（引用 Q18-A-CAPACITY-LEDGER-REPORT.md，逐条带出处）

1. **原始候选**：file 冷页估计 1.36 GiB（Active(file)+Inactive(file)−dirty−writeback = 1,421,512 kB；注：Act/Inact 拆分为重构值，A 线报告 §4 已标注）——名义上越过第一级的 1 GiB 线。
2. **保守折扣后**：file ×60% ≈ 0.81 GiB + slab ×50% ≈ 0.12 GiB = **0.93 GiB**——跌回 1 GiB 线之下。
3. **门控判定**：23:05 采样上 `mr_cap_budget_query` = **REFUSE**（拒绝原因 psi_above_refuse：PSI some avg10 18.28 ≥ 12%；同时置位 zram_slots 瓶颈：槽位占用 99.999% ≥ 99.5%）。此刻 `total_safe_bytes` = 0，**当前不存在可执行预算**。
4. **条件上界**：若 PSI 回落 < 8%，预算上界 0.93 GiB（anon 不并入——zram 近满）。0.93 < 1.0，**第一级门槛不满足**；4-7 GiB 更不可能（第二级遥不可及）。
5. **现实校验**：t6 实验 C 完整回收 settled 仅 +257 MiB；实验 B 证明零写对照 5 秒自然漂移 ±334 MiB。三个「理想上限」口径（9.3 / 9.7 / 11.6 GiB）已被 t12 §1 定性为「used 仪表还能降多少的上界」，不是单次收益，不得进 UI 文案。
6. **判定**：**本机当前落在第三级「无合适页则如实停止」**。即便 PSI 回复平静，条件上界 0.93 GiB 仍低于第一级门槛——诚实的产品姿态是：提供第三级行为（如实告知「本次已无可回收内存」），把第一级留给「file 页确实堆积且 PSI 平静」的真实场景（t6 实测基线 MemAvailable 1.40 GiB、file 1.07-1.81 GiB 波动说明该场景会间歇出现）。

### 2.3 判定的两个诚实边界

- 第一级「≥1 GiB 候选」若按**原始估计**口径读，1.36 GiB 名义达标；按**保守折扣后可执行预算**口径读则不达标。本框架统一采用后者（账本 `total_safe_bytes` 语义），理由：允许拿 60% 折扣前的数字申报达标，等于绕开安全折扣——那是这套账本要防的的第一件事。
- zram 净赚上界（A 线算得 ≈7.2 GiB 理论值）被槽位门（99.999% ≥ 99.5%）门死，不进预算也不改变档位判定；它只说明「继续压 anon」这条路在本机已无空间，与 swapfile 已承载 9.96-14.72 GiB 的事实互证（t5 §3.2 / A 线 §1.1）。

---

## 3. 与既有交付的一致性核对

- t5 PRODUCT-STATUS §3.3 三个落点及其定性：t12 §5 已确认，本文件沿用。
- t12 的 22/22 测试与双口径闭合（used−cgroup=6.11 GiB、残差 ~3 MiB）：本文件直接引用，未复跑（审计者独立复跑留到交付 5 的产物审计一起做，届时给出复跑证据）。
- t14 四步流程的拒绝条件（PSI≥15% + file<64MiB）与本框架第三级行为一致：四步流程的 step2 就是在执行「无合适页如实停止」。

---

## 4. 遗留与下一步

| 项 | 状态 |
|---|---|
| 交付 3：四级验证矩阵（正常/高压力/无冷页、取消、范围不匹配、部分写、遥测缺失，全 mock/注入/回放） | **等 t13 落地** |
| 交付 4：效果对照（t+30/300、PSI total、refault、切回延迟；区分观测差值与因果） | **等 t13 落地** |
| 交付 5：产物哈希表 / gate 差异表 / 改动清单 / 历史清理检查 / Q18 分支与 PR14 关系建议 | **等 t14 依赖链全绿后做**（t14 已完成，t12 已完成，唯缺 t13） |
| cb5fb93 进 PR14 | 建议 owner 即时决策（§1.6） |
| 负向测试固化成常驻脚本 | 建议列入 Q18 收尾清单（§1.4） |

本报告只新增 docs 下文件，未改任何代码；commit 到 `q18/e-audit-ci`，不 push。
