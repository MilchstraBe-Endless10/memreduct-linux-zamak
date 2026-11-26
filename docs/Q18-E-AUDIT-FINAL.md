# Q18-E 独立效果审计终报（t11 / auditor2）

状态：终报。交付 1-2 已先行完成并经队长独立复核验收（`docs/Q18-E-CI-AUDIT.md`，commit dcd954c）；本文件补交付 3（四级验证矩阵）、交付 4（效果对照）、交付 5（产物审计）并汇总。
取证时刻：2026-11-27 00:20-00:33。方法：一切结论来自本审计者独立复跑（测试、zam check/test、nm/objdump、sha256、diff 逐行核对），队长与队友的声明仅作为待核对输入，核实通过才引用。
基线与分支：q18 各分支均基于 `c361227`（= 95907ee(PR14头) + 97d510c + ff17827，即已叠加 Q17 三提交）。Q18 自有提交共 7 个：q18/a=7d52dba+0f5ce46，q18/b=c60853c，q18/c=8b0ca20+8774c85，q18/d=95d322b+be5c348，加 q18/e=dcd954c（本线）= 8 个。

---

## 1. 实际成果（逐线独立复跑，不采信转述）

### 1.1 测试复跑（本审计者亲手执行，非采信报告）

| 线 | 复跑命令 | 结果 |
|---|---|---|
| A | `python3 -m unittest tests.test_capacity_ledger -v`（q18-a） | **22/22 OK**（1.049s） |
| A | `zam check .`（node@26.8.2） | **CHECK OK**——补上 t12 披露的 NOT RUN 缺口（mise 版本问题绕过：`mise exec node@26.8.2`） |
| A | `zam test .` | **87 passed; 0 failed**（capacity_ledger.c 编入 sources 后编译+全测通过） |
| B | `tests.test_policy_q18b` | **31/31 OK**（0.351s） |
| B | `tests.test_policy_state` | **32/32 OK** |
| B | `tests.test_q16_action_record` | **16/16 OK**（67.1s） |
| B | `tests.test_policy_bridge` | **13/13 OK**（92.9s） |
| B | `tests.test_balance_measurement` / `tests.test_balance_pulse` | OK（前者 skipped=1） |
| D | `zam check .` / `zam test .`（q18-d @ be5c348） | **CHECK OK / 87 passed; 0 failed** |

B 线已知问题如实复录：全量 `discover` 会撞 test_balance_exec 的 shutdown-GC 段错误（Python 3.14 ctypes 收尾缺陷，git stash 基线复现，逐模块跑全过）——留给 CI 环境处理，本审计逐模块绕行，不影响上述结论有效性。

### 1.2 各线交付与红线核对

| 线 | 交付核实 | 红线核对 |
|---|---|---|
| A（账本+预算门） | native/capacity_ledger.c(+627)/.h(+201) 编入 zam.toml sources（仅 +capacity_ledger.c 一项）；22 测试覆盖三档判定/五瓶颈位/四拒绝原因/收据排除（swapfile 14.72 GiB + zram 池 4.70 GiB 永不进预算） | 只读采样；无 /proc/sys、cgroup 控制文件写入；无 swapoff/kill |
| B（file-first 策略） | 10 文件 +1087/-14：候选排序 refault 折扣评分（cap 半价、零 refault 下最大冷源保持）；停止枚举 13（pressure_baseline 15% 拒启 / pressure_peak +8pp / swapping pswpin>0 / no_gain / cancelled 落真分支）；PSI 只降不升双阈值可配置；<64MiB 文案双语钉死；PULSE-WIP-AUDIT 结论「值得缓接线，5 项条件」 | 31 测试全 mock cgroup 零真实负载；无 /proc/sys 写入 |
| C（gate 取证） | 三 gate 反汇编取证方法重建（--disassemble=<sym>，修复了 address-guess 的 UNKNOWN 全表）；三份证据文件带 sha256（059741f5/28e3128c/91b47c5a）；clean-gui 候选产物 gate=1/0/0、crossproc m1 候选 gate=0/1/0，verdict 全 PASS | 脚本只读 ELF；越界 src/main.zm 一事已自行记录（8774c85 process note「cut-first-tell-later」），D 分支已收编，见 §4.3 |
| D（四步流程 UI） | 计划→范围/风险→执行→反馈；step2 实时读 PSI/MemAvailable/file 页；PSI≥15%+file<64MiB 拒绝执行（CI_FLOW_RISK psi_centi=199 run_offered=true 证据）；执行复用均衡 policy 范围不扩大；十行三类标注；pulse 面板四态 outcome；memory.psi_some_avg10_centi（-1=未知永不冒充 0）；托盘设计稿（自动回收默认关、无 daemon） | native/ 零改动、gate 未动、冒烟 CI_PULSE_PANEL 带时刻戳 |

### 1.3 D 线二进制独立取证（产物审计核心证据）

```
binary = build/memreduct_zamak-0e5dc298…（be5c348 构建）
sha256 = a953bfe2f8ecc50508463bdd0a6983c56303c4616b19470c85fbffd3624cc7c8
字符串计数：memory.reclaim 11 / memory.high 0 / process_madvise 2 / drop_caches 0 / pkexec 18 / capacity 0
nm + objdump --disassemble：
  mr_production_clean_enabled   31 c0 c3   (xor %eax,%eax; ret)  = 0
  mr_xproc_capability_enabled   31 c0 c3   = 0
  mr_crossproc_advise_enabled   31 c0 c3   = 0
```

与 Q17 审计（t1）和 Q18-C 取证三方交叉一致：**默认产物三条能力 gate 全部恒 0**，全机页缓存与跨进程档在生产不可达是事实而非文案。

---

## 2. 真实生产入口与 gate 差异表

| 入口 | 默认产物（D 线 be5c348 产物） | C 线 clean-gui 候选 | C 线 crossproc m1 候选 | 打开条件（C 线取证定性） |
|---|---|---|---|---|
| 全机页缓存（drop_caches，root helper） | **gate=0 不可达**（UI 六因文案：build-not-compiled-in 等） | `mr_production_clean_enabled=1`（sha256 bd8e796f…） | 0 | 换 translation unit（build-production-clean-gui.sh 的 swap 机制） |
| 跨进程回收（process_madvise 他人） | **gate=0 不可达** | 0 | `mr_xproc_capability_enabled=1`（sha256 0cd8a379…） | 换 translation unit |
| 会话 file 页回收（memory.reclaim） | **可达，无特权**（`src/main.zm:594` gate=1 不依赖上述 gate） | 同 | 同 | 无需构建开关 |
| 本进程自清（MADV_PAGEOUT） | **可达，无特权** | 同 | 同 | 无需构建开关 |
| memory.high 脉冲 | **无调用者**（字符串计数 0——B 线确认 balance_pulse 编译但 UI 够不着；D 线产物连字符串都不含） | — | — | 需接线（B 线列 5 项条件，缓接线） |

---

## 3. 完整产物哈希表

| 产物 | sha256 | 说明 |
|---|---|---|
| q18/d 默认构建 memreduct_zamak-0e5dc298… | a953bfe2f8ecc50508463bdd0a6983c56303c4616b19470c85fbffd3624cc7c8 | 本审计现场构建（be5c348），三 gate=0 复证 |
| q18/c clean-gui 候选 /tmp/q18c-clean/…production-clean | bd8e796f1ea079a749c223c47ca0888ecd984a5864cbc3d2c0c746532444fc68 | 产物仍在 /tmp，可复核；**临时目录寿命有限，合入集成前应迁入受管产物区** |
| q18/c crossproc m1 候选 /tmp/q18c-m1-opt-in-candidate/…candidate | 0cd8a3792ccef97a44f1043d4ebe4362f1340dc32a3d015c958c9ed8b50c151e | 同上 |
| docs/evidence/gate-disassembly-clean-gui.txt | 059741f563ed02c0753067c22f0cdbcd4d254c4514ae22fdce5c9f7ba5f355cf | C 线证据文件 |
| docs/evidence/gate-disassembly-crossproc-m0-m1.txt | 28e3128c7d0aa63a58594e8e899c95df32c2c46cad648e18e43c8df61ec26a6d | 同 |
| docs/evidence/gate-disassembly-crossproc-m1-opt-in.txt | 91b47c5abbebfb370e95a9f008d7307b1cf151054e84bd789a03047f349d3396 | 同 |
| A 线 22 测试 / B 线 92 测试 / D 线 87 测试 | —（测试为过程性证据，以复跑记录为准） | §1.1 |

---

## 4. 集成与越界核对（含 ci 越界 src/main.zm 的 reconcile 记录）

### 4.1 队长声明的分支清单 vs 实测：一致

七提交清单逐一在对应分支 `git log c361227..tip` 核对通过（A 2、B 1、C 2、D 2 + e 1 = 8 含本线）。

### 4.2 ci 越界记录（队长要求登记进产物审计）

- **事实**：C 线 8b0ca20（author ci，2026-11-27 00:05）在 C 线任务授权（docs/scripts/native）之外改了 `src/main.zm`（+57/-8）。
- **ci 自我记录**：8774c85 的 process note 原文承认「cut-first-tell-later…out-of-scope changes get reported before they are made, not after they are verified」——两条规则都点名了自己。
- **裁定落实核对**：D 分支 be5c348 收编了该 src 变更（clean_capability_text 六因文案）。本审计逐行核对：
  - C 线 8b0ca20 对 src/main.zm 的全部新增行**逐行存在于** D 线 be5c348 的 src/main.zm（MISSING 为空）；
  - D 线不含 C 的 4 个新文件（workingset_helper.h / verify-gate-disassembly.sh / Q18-C-GATE-FORENSICS.md / Q18-C-WORKINGSET-HELPER-DESIGN.md）——符合「docs/scripts/native 走 C 分支自己的 merge 流程」裁定；
  - `build-production-clean-gui.sh` 在 D 分支存在是因为**基线 c361227 就有**（8b0ca20 是 +23 行修改），C 的修改版未进 D——同样符合裁定。
- **结论**：裁定（src 归 D、其余归 C）在两个分支上都已如实落地，声明与实现一致。越界本身已由 ci 记录在案，处置合规。

### 4.3 B 线 src/main.zm 改动核查（本审计主动排查）

B 线 10 文件清单也含 src/main.zm，独立核查：仅 1 行改动 = `pulse_headline` 的 <64MiB 文案「本次已无可回收内存」→「本轮未观察到明显可用内存增量」——这是 t13 任务卡第④项的明确授权项，**不属越界**。

---

## 5. 四级验证矩阵（交付 3：A/B/C/D 安全与能力，全 mock/注入/回放）

七类场景 × 四线，证据均为本审计 §1.1 复跑过的测试（B 线 31 个 fixture 测试即为此设计的矩阵实现，零真实负载、零 /proc/sys 写入）：

| 场景 | A 线证据 | B 线证据 | D 线证据 | C 线证据 |
|---|---|---|---|---|
| 正常压力 | `SampleBudgetTest` 固化判定链 | test_a_qualifying_scope_is_acted_on_file_only；test_a_single_cold_scope_still_gets_one_honest_ask | 四步冒烟 CI_FLOW（psi_centi=199=1.99% 放行） | — |
| 高压力 | PSI 18.28 → REFUSE（拒绝档），zram_slots 瓶颈同置位 | pressure_baseline（15% 拒启）+ pressure_peak（+8pp 停轮）+ test_peak_rise_is_judged_against_the_round_start（判据=轮首基线） | PSI≥15% 拒绝执行（CI_FLOW_RISK run_offered=false 路径） | — |
| 无冷页 | 候选全 0 → REFUSE | no_gain 族：zero_gain_after_a_batch / negative_gain / no_gain_requires_an_issued_batch；scarcity_without_pressure_does_not_arm | pulse <64MiB 四态文案钉死 | — |
| 取消 | —（A 线无轮次概念） | test_cancel_outranks_swapin / cancel_stops_before_anything_else / cancel_at_begin_never_issues | 面板关闭按钮（930/940）真实分支 | — |
| 范围不匹配 | scope 与顶层分账 | unenrolled_scope_is_never_submitted / unenrolled_scopes_are_never_touched / a_cooling_scope_is_skipped_by_the_wiring | 「范围不扩大」+高级目标未接线（代码注释明示） | — |
| 部分写 | 预算≠承诺 | anon_bound_round_names_a_scope_and_writes_nothing；EAGAIN 记账（Q17 既有契约） | — | — |
| 遥测缺失 | 证据缺失→拒绝（不许在看不见的地方猜） | enroll_rejects_a_scope_that_cannot_be_read / unreadable_scope_is_skipped_not_assumed_fine；psi_centi=-1 永不冒充 0 | psi_some_avg10_centi 同语义 | — |
| swapping（B 线新增类） | — | swapin_at_begin_refuses_to_start / swapin_midround_stops_the_round / zero_swapin_is_not_activity | — | — |
| refault 折扣 | — | refaulting_scope_loses_to_a_quiet_equal / discount_capped_at_half / largest_cold_source_still_wins_without_refaults | — | — |

矩阵结论：**七类场景在三线均有自动化断言覆盖，全部 mock/注入路径，无真实负载、无重复 Q17 菜单实验**。缺口：D 线四步流程的取消/部分写/遥测缺失三态在裸 Xvfb 冒烟中只覆盖了放行与拒绝两端，中间态（取消、部分写）靠 B 线 fixture 承载——端到端中间态无 GUI 级测试。

---

## 6. 效果对照（交付 4：诚实边界先说清）

**能对照的（mock 层，闭环）**：§5 矩阵即效果对照的机制面——每一类场景都有「有守卫 vs 无守卫」的断言（如：取消类测试证明无取消守卫时会继续发批；no_gain 族证明零收益会停轮）。

**不能对照的（真机层，如实写未知）**：
- t+30 / t+300 的持续可用余量、PSI total 速率、目标计数、refault/换入、切回延迟——**本审计期间无新的真机回收实验**（B 线刻意全部 mock，红线正确）。仅有的真机数据仍是 t6（ADR-0009:88-154）：实验 C settled +257 MiB / PSI 7.32→12.89；实验 B 零写对照 5 秒漂移 ±334 MiB。两者是 Q17 时点数据，B 线新策略（refault 折扣、13 枚举、PSI 只降不升）**尚未在真机上跑过一轮**——新策略的真机效果 = 未知，不预测。
- 因果声明：t6 实验 C 的 +257 MiB 与实验 B 的 +334 MiB 同量级，观测差值不能当因果——这个教训已由三组计量字段（settled/peak/zram 分离）承载，B 线 fixture 继承。
- 数据/功能完整性：mock 层验证了停止时计量发布完整性（session_run 补 publish_measurements 的契约测试在位）；真机层无新证据。

---

## 7. 可回收上限（引用 A 线定性，一句话口径）

t12 已定性并被本审计复核：**9.3 / 9.7 / 11.6 GiB 三个口径全部是「used 仪表理想上限」，不是单次收益**。此刻保守预算 = REFUSE（PSI 18.28、zram 槽位 99.999%）；PSI 回落后上界 ≈0.93 GiB（file 0.81+slab 0.12，anon 被槽位门死）——低于效果三级目标第一级的 1 GiB 线，本机当前落在第三级「无合适页则如实停止」（判定链全文见 docs/Q18-E-CI-AUDIT.md §2，已验收）。swapfile 14.72 GiB + zram 池 4.70 GiB 是「已回收收据」，账本独立暴露、永不进预算。

---

## 8. 未实现清单（逐条，不许美化）

| # | 未达项 | 状态 | 建议 |
|---|---|---|---|
| 1 | capacity_ledger 未接入 D 线 GUI——A 分支有账本+预算门，D 分支四步流程直接消费 result getter，两条线尚未汇合（D 产物 `capacity` 字符串计数=0 为证） | 分离状态，t14 已自declared「另起任务接」 | 集成任务：A 的 zam.toml/sources + native 文件并入集成分支，面板接 `mr_cap_budget_query` |
| 2 | memory.high 脉冲（balance_pulse）仍零调用者 | B 线审计定性「值得缓接线」，5 项接线条件已列（PULSE-WIP-AUDIT.md） | 上层决策：按 5 条件逐项满足后再接，或明确搁置并移出编译清单 |
| 3 | workingset_helper 只有头文件+设计稿（211 行设计，无 .c 实现、无安装路径） | 设计阶段 | 与 owner 决策三挂钩（§9.3） |
| 4 | crossproc_advise gate 的构建开关问题：它是 `-DMEMREDUCT_ENABLE_PRODUCTION_ADVISE` 宏开关而非 TU 选择，C 线证据标 unbuildable（单独构建不了） | 构建系统缺口 | owner 决策二（§9.2） |
| 5 | 全机 drop_caches 生产 gate=0（三产物反汇编复证恒 0） | CI/生产恒不可达；UI 六因文案已就位，等 gate 构建 ADR 放行或永久标注 | owner 决策二一并裁（同一构建系统问题） |
| 6 | test_balance_exec 全量 discover 段错误（Python 3.14 ctypes 收尾，基线复现，13 测试本身全过） | 环境缺陷非产品缺陷 | 留 CI 环境（旧 Python）跑全量；本机逐模块跑 |
| 7 | 真机端到端效果对照无 B 线新策略数据 | 未知（§6） | 独立真机实验任务（走 Q18 红线审批），不在本审计内做 |
| 8 | 四分支的 docs 各含 2 处本机路径（PRODUCT-STATUS/CAPABILITY-AUDIT 基线行的 `/home/arlune_innersea/.codex/worktrees/q16-clean` 引用）+ C 线证据文件头含 /tmp 产物路径 | 文档自引用，无凭据无敏感数据，但属本机路径 | 公开前统一脱敏（路径→相对描述）；留 owner 决策 |
| 9 | C 线两个候选产物存于 /tmp（tmpfs，重启即失） | 哈希已落 docs/evidence | 集成时重建或迁入受管产物区 |
| 10 | D 线四步流程的取消/部分写/遥测缺失三态无 GUI 级端到端测试（fixture 层已覆盖） | 测试深度缺口 | 集成后补 p2c 式裸 Xvfb 中间态冒烟 |

---

## 9. 三项 owner 决策（本审计不给结论，只给依据）

1. **PR14 并入 cb5fb93**：依据 docs/Q18-E-CI-AUDIT.md §1（PR14 头=95907ee 不含修复，两个 FAILURE 是恒定超时假信号；修复是纯 CI 文件改动，不碰 PR14 scoped 产品代码）。并入后 X11 lane 预期转绿、Wayland lane 首次获得真信号。
2. **advise/production gate 构建系统**：现状是「TU 选择（clean/xproc）+ 宏开关（advise）」三种机制并存，默认产物三 gate 恒 0，C 线已有两个候选产物证明 TU 选择可开。决策点：统一为 TU 选择（建议，与 ADR-0005 机制一致）还是保留宏开关；以及这些 gate 何时按什么 ADR 放行（全机 drop_caches 涉及仓库红线 §2 的默认定时器禁令，放行须安全策略验收）。
3. **helper 安装**（workingset_helper）：头文件+设计稿已有，实现需要 root helper 通道扩展（现 helper 只接受固定 `"1\n"` 写 drop_caches）。决策点：是否落地实现、以什么权限模型、何时安装——涉及 AGENTS.md §2「不得安装 root 级后台服务」红线，须用户批准。

## 10. Q18 分支与 PR14 的关系建议（owner 决策）

- **事实**：PR14（pr/q16-scoped-reclaim @ 95907ee）是 Q16 scoped 均衡清理。Q18 全部 8 分支基于 c361227（= 95907ee + Q17 三提交 97d510c/ff17827 等）——即 Q18 已隐式叠加 Q17 内容。
- **建议**：不在 PR14 直接叠 Q18 提交（任务卡红线已定）。两条可选路径由 owner 裁：
  - (a) 先合 PR14（cb5fb93 先行），再开 q17+q18 集成分支做一次显式集成 PR——依赖顺序清晰（A→B/C→D→integration），每步可审；
  - (b) 若 PR14 短期不合，Q18 自行出 integration 分支（q18/a+b+c+d 汇合，当前互斥面：zam.toml sources、native/ 新增文件无冲突、src/main.zm 的 B 线 1 行与 D 线已收编内容无冲突——本审计已核对三组交叉），作为独立 PR 提审，PR14 继续走自己的收口。
  - 两案的共同前置：cb5fb93 必须先进 PR14 或随集成分支走，否则任何集成 PR 的 p2b 两个 job 都会带着假信号红。

---

## 11. 本审计的边界

- 未跑 Wayland lane（本机无 weston）——沿用 CI-AUDIT 结论。
- 未做任何真机回收实验、未写任何 /proc/sys、未触碰 cgroup 控制文件——本审计全程只读 + mock。
- 队长验收过的 CI-AUDIT 部分（dcd954c）只引用不重复展开。
- 测试复跑在 00:20-00:31 进行，机器当时的 PSI 状态不影响 mock 测试（fixture 隔离由 B 线本轮修复钉死——它修的正是「主机高压漏入 fixture」缺陷）。
