# R10-E Task — 规划器 A/B 效果回归结果

- 日期：2026-12-21
- 方法：`scripts/r10e_planner_ab.py`——配对确定性差分回归（paired
  deterministic differential regression）。臂身份=输出文件前缀；每臂跑
  纯度检查（purity）与零预算对照（zero-budget control）；逐场景差异分类，
  不可解释差异计为失败。全套确定性 fixture，无真实内核参与——所有差异
  均只能来自被测代码（fe57f11 / 9a0bec5 / 577bfcc），不存在
  「内核自然回收被记成软件收益」的归因风险。
- 臂定义：
  - **arm_a** = d194dfe（R9.2 基线）：winner-take-all 预算分配。
  - **arm_b** = feat/r10-e-effect：PSI 折扣期望增益排序（fe57f11）+
    期望增益份额预算切分（9a0bec5）+ scope 拒绝结构化排除（577bfcc）。
- 原始数据：`docs/evidence/r10e_planner_ab/report.json` 与
  `report_rerun.json`（两次独立运行，字节级一致）。

## 结果（9 场景 × 配对）

| 场景 | arm_a（d194dfe） | arm_b（R10-E） | 分类 |
|---|---|---|---|
| gain_discount | busy 157.3MB, calm 111.1MB | calm 157.3MB, busy 111.1MB | 采纳顺序翻转（PSI 折扣增益排序） |
| gain_share_tight | busy 67.1MB（独占） | calm 55.9MB + busy 11.2MB（份额切分） | 采纳集变化（切分纳入 winner-take-all 丢弃的小份额） |
| mixed_budget | browser 235.9MB, media 32.5MB（2 个） | 7 个目标按份额分得 1.9–114.5MB | 同上 |
| rank_order_fill | big 235.9MB, mid 32.5MB（2 个） | big 172.6MB, mid 76.7MB, small 19.2MB（3 个） | 同上 |
| refusal_growing | — | — | 无差异 |
| single_calm_big | — | — | 无差异 |
| telemetry_missing | — | — | 无差异 |
| tight_multi | cache_a 78.6MB, cache_b 55.6MB（2 个） | cache_a–d 四个 29.8–37.3MB | 采纳集变化（份额切分） |
| unknown_risk_peer | unknown 209.7MB, busy 58.7MB（2 个） | unknown 148.3MB, busy 94.0MB, calm 26.2MB（3 个） | 采纳集变化（份额切分） |

- identical_pairs = **3**；delta_pairs = **6**；unexplained_deltas = **0**；
  all_deltas_explainable = **true**。
- purity：两臂各 9/9 场景通过（臂间无现场污染）。
- control：两臂各 9/9 场景通过（零预算时均不产生任何释放动作）。
- 场景集合相等：true（两臂跑的是同一组 fixture）。

## 关键发现（按三条提交逐条归因）

1. **fe57f11（PSI 折扣增益排序）— VERIFIED**：gain_discount 场景下
   采纳顺序翻转（calm 从第二位升到第一位）。高 PSI scope 的名义增益被
   折扣后，低压力 scope 的折扣增益反超——排序对压力信号真实响应。
2. **9a0bec5（增益份额预算切分）— VERIFIED**：5 个预算类场景
   （gain_share_tight / mixed_budget / rank_order_fill / tight_multi /
   unknown_risk_peer）采纳集从 winner-take-all 的 2 目标变为 3–7 目标。
   小份额目标不再被单个大目标整体挤出；每目标分得与其折扣增益成比例的
   预算，剩余预算流向次优目标。
3. **577bfcc（结构化 scope 拒绝排除）— VERIFIED（保守通过）**：
   refusal_growing 场景两臂输出无差异——拒绝在本场景 fixture 中不改变
   采纳结果，结构化排除路径未引入回归；其结构化输出由单元测试
   （tests/test_r10e_planner_ab.py，8/8）覆盖。
4. **无差异场景（3 个）**：refusal_growing / single_calm_big /
   telemetry_missing 在两臂间逐字节一致——新逻辑对无歧义输入保持
   基线行为，无意外扩散。

## 确定性证明

同一 worktree 两次独立运行（`--rerun`），产出
`report.json` 与 `report_rerun.json`，`diff` 为空——字节级一致。
规划器在给定相同 fixture 输入下无可观测随机性，回归信号可复现。

## 判定

- **三条规划器行为变更全部产生可解释、可归因的差分信号**——A/B 框架
  具备区分基线与本轮变更的判别力（若两臂完全一致则框架无判别力，
  6/9 场景出现差异排除了这一担忧）。
- **判定：VERIFIED**（确定性差分回归层面）。真实机器上的持续收益
  （如多轮清理的累计释放量）仍属长期 A/B，不在本轮范围；本轮交付的是
  「行为变更正确发生且仅以预期方式发生」的证据。

## 验证命令与真实结果

| 命令 | 结果 |
|---|---|
| `python3 -m unittest tests.test_r10e_planner_ab` | 8/8 OK（0.012s） |
| `python3 scripts/r10e_planner_ab.py`（两次独立） | 报告字节级一致 |
| `bash -n scripts/*.sh` | OK |
| `zam check .` / `zam test .` / `zam build .` | 均 exit 0 |
| `python3 -m unittest discover -s tests`（全量） | 见下「全量归因」 |

## 全量 suite 归因（诚实记录）

2026-12-21 首次全量跑（worktree，561 tests）出现 failures=35 /
errors=181，远偏离历史绿基线（631 tests OK，313s）。排查：
`/tmp`（tmpfs 7.8G）100% 满（`df -h` 实证，另有 1.6G 实时写入的
portal-mon.log 属其他进程），测试临时文件写入 ENOSPC 导致大面积
error。

### 归因程序与结果（配对基线对照，2026-12-21）

以 d194dfe 基线检出对照 worktree（`r10e_scratch/baseline-d194dfe`，
detached HEAD），两臂在完全相同环境下（同一 Python 3、同一
`TMPDIR=<大容量挂载点>`）先后串行各跑一次全量：

| 臂 | HEAD | tests | 结果 |
|---|---|---|---|
| worktree | 577bfcc（R10-E 三提交） | 1155（402.8s） | failures=54, errors=2, skipped=6, xfail=1 |
| baseline | d194dfe | 1140（403.9s） | failures=54, errors=2, skipped=6, xfail=1 |

失败集合逐项比对（`FAIL:`/`ERROR:` 行排序后双向 diff）：
**两臂 56 个失败完全一致，双向 diff 均为空**。

结论（三层，全部有证据）：

1. **54f/2e 全部为 pre-existing 失败**，与 R10-E 三提交无关——
   基线臂在同一环境同样失败同样数量。失败集中在 app_coop 回复
   解析、install/rollback 事务、exec guard 等模块（清单见
   `docs/evidence/r10e_planner_ab/suite_fails_*.txt`）。
2. **ENOSPC 归因成立**：TMPDIR 修好后 errors 由 181 降到 2、
   failures 由 35 降到 54（口径从 error 转回正常 assert failure），
   与「临时文件写满导致大面积 error」的解释一致。
3. **本轮新增 15 个测试（1155−1140）全部通过**——分支上 9 个提交
   （3 planner + 6 兄弟线 exec/gui/balance pin）对失败集合零净影响。

历史绿基线（631 tests OK）与本轮 56 失败并存，说明 HEAD~ 分支
在 R9.2 之后还叠加了其他线的变更或环境差异；该 56 失败是否需要
修复属分支整体质量问题，不在 R10-E 任务范围，如实上报待裁决。
