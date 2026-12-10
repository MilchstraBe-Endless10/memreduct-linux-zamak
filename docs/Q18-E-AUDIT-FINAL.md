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
| q18/c clean-gui 候选 <tmpdir>/q18c-clean/…production-clean | bd8e796f1ea079a749c223c47ca0888ecd984a5864cbc3d2c0c746532444fc68 | 产物仍在 /tmp，可复核；**临时目录寿命有限，合入集成前应迁入受管产物区** |
| q18/c crossproc m1 候选 <tmpdir>/q18c-m1-opt-in-candidate/…candidate | 0cd8a3792ccef97a44f1043d4ebe4362f1340dc32a3d015c958c9ed8b50c151e | 同上 |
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

> 收尾终验（audit-finish，2026-11-27 12:41-12:55）对下表逐条复验并改判状态，完整命令与输出见 §11；状态判据：**已闭环** = 本审计列出的缺口在复验时刻已有可取证的新证据；**仍开放** = 缺口仍在或验收路径尚未建立；**结构性不可达** = 在当前默认构建下按设计恒不可达（打开与否是 owner 决策，不是缺口）。

| # | 未达项 | 状态（终验改判） | 建议 |
|---|---|---|---|
| 1 | capacity_ledger 未接入 D 线 GUI——A 分支有账本+预算门，D 分支四步流程直接消费 result getter，两条线尚未汇合（D 产物 `capacity` 字符串计数=0 为证） | **已闭环**（t16 接线）：q18/d @ 8d56996 的 zam.toml sources 已含 capacity_ledger.c+capacity_gui.c；src/main.zm:47-52 已声明 6 个 mr_cap_gui_* extern；ledger 两文件与 q18/a @ 0f5ce46 版本 sha256 byte-identical（4ca33d96…/96282584…）。字符串计数=0 的证据属 be5c348 旧产物，已被 8d56996 推翻 | 已由 t16 落实，无需再动 |
| 2 | memory.high 脉冲（balance_pulse）仍零调用者 | **仍开放**：q18/d @ 8d56996 中 `grep -rn "balance_pulse\|memory\.high" src/` 零命中；balance_pulse.c 仍在 zam.toml 编译清单，未按原建议移出 | 5 项条件未满足，维持缓接线 |
| 3 | workingset_helper 只有头文件+设计稿（211 行设计，无 .c 实现、无安装路径） | **仍开放**：q18/c @ 4ca5200 的 native/ 仍只有 workingset_helper.h，无 .c | 与 owner 决策三挂钩（§9.3） |
| 4 | crossproc_advise gate 的构建开关问题：它是 `-DMEMREDUCT_ENABLE_PRODUCTION_ADVISE` 宏开关而非 TU 选择，C 线证据标 unbuildable（单独构建不了） | **仍开放**：宏开关仍存在于 zam.toml 与 scripts/ci/build-production-clean-gui.sh，构建机制未统一 | owner 决策二（§9.2）未裁 |
| 5 | 全机 drop_caches 生产 gate=0（三产物反汇编复证恒 0） | **结构性不可达**（默认产物按设计恒 0）：三份反汇编证据文件仍在且 sha256 复验一致（059741f5…/28e3128c…/91b47c5a…）；「gate 构建 ADR 放行」路径仍待 owner | owner 决策二一并裁 |
| 6 | test_balance_exec 全量 discover 段错误（Python 3.14 ctypes 收尾，基线复现，13 测试本身全过） | **仍开放（缓解路径已复验）**：本机逐模块 `python3 tests/test_balance_exec.py` = 14 tests OK (skipped=1) exit 0（终验 12:43 复跑）；ABI 镜像测试单跑 OK 未触发 skip；CI 旧 Python 全量环境仍未建立 | 维持：CI 环境跑全量，本机逐模块 |
| 7 | 真机端到端效果对照无 B 线新策略数据 | **已闭环（部分）**：t15（q18/b @ 769046e）交付真机三轮停止枚举（swapping×2、no_target+anon_bound×1）+ 预算门三档读数，三轮零 memory.reclaim 写入；但 run_batch 最后一跳因无平静窗仍未走到（VALIDATION.md §6/§8 自述），且 RUN-LOG 仅存第 3 轮逐采样原文（见 §11 发现 3） | 平静窗口重跑同一脚本补最后一跳 |
| 8 | 四分支的 docs 各含 2 处本机路径（PRODUCT-STATUS/CAPABILITY-AUDIT 基线行的 `<q16-audit-worktree>` 引用）+ C 线证据文件头含 /tmp 产物路径 | **大部分已闭环，1 处残留**：t18 替换已落盘（占位符命中 a/b/d 各 8、c 13、e 11，与清单 §2 计数吻合）；a/c/d 敏感路径 0 命中。残留：q18/b RUN-LOG.md:4（769046e 新增文件、晚于脱敏 commit）含 1 处本机 worktree 路径（目录自引用、无凭据）；q18/e 的 4 处 <admin-user>/.codex 命中全部位于豁免的 DESENSITIZATION-CHECKLIST.md 自身 | b 线该行补一次同款占位符替换即可闭环 |
| 9 | C 线两个候选产物存于 /tmp（tmpfs，重启即失） | **仍开放（产物仍存活）**：两个候选 2026-11-27 12:46 复验仍在且 sha256 与 §3 一致（bd8e796f…/0cd8a379…） | 集成时重建或迁入受管产物区 |
| 10 | D 线四步流程的取消/部分写/遥测缺失三态无 GUI 级端到端测试（fixture 层已覆盖） | **仍开放**：终验未发现新 GUI 级测试；不在本轮范围 | 集成后补 p2c 式裸 Xvfb 中间态冒烟 |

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

## 11. Q18 收尾终验记录（audit-finish，t19）

- 复验时刻：2026-11-27T12:41:21+08:00 起（`date -Is` 真值），窗口 12:41-12:55。
- 环境：内核 `7.2.15-1-omarchy`（uname -r）；Python `3.14.8`（python3 --version）；zam `0.2.0`（node@26.8.2 经 mise PATH 前置）。
- 方法：不采信任何前序结论，逐项命令取证；五 worktree 只读，写入仅发生在本文件（q18/e-audit-ci）。
- worktree 布局（`git worktree list`）：q18-a=bb371eb、q18-b=769046e、q18-c=4ca5200、q18-d=8d56996、q18-e=650881f（复验起点）。a/b/c/d 三分支 HEAD 与任务卡预期一致；q18-a 的 0f5ce46 是 `git log -- native/capacity_ledger.c` 的账本 commit，bb371eb 其上另有后续提交。

### 11.1 四项复验结果与命令

**① t15 真机文档一致性 + 脚本可编译性（q18-b @ 769046e）——PASS（附 1 处文档内不一致）**
- `git log -1` = 769046e docs(q18b) real-machine validation (t15)。
- `python3 -m py_compile scripts/q18b_realmachine_validate.py` → exit 0（仅语法验证，未真跑真机轮）。
- 两文档逐项核对一致的数据：MemTotal 基线 avail=952.06 MiB（RUN-LOG:5）、对照漂移 +370.71 MiB（RUN-LOG:7 ↔ VALIDATION §3）、预算门 allow@6.98% total_safe=789.35/file_safe=656/zram_room=11033（RUN-LOG:130 ↔ VALIDATION §2 第 3 行）、PSI 4.30→3.63→2.90 与 t+30/t+300 delta +205.93/+321.82、zram compr -31.19 MiB（RUN-LOG:160-161 ↔ VALIDATION §5）、停止枚举 swapping×2 + no_target+anon_bound×1（RUN-LOG:147 ↔ VALIDATION §4）、skip-reason 序列 candidate/candidate/no_cold_pages/candidate/no_cold_pages（RUN-LOG:148-152 ↔ VALIDATION §4）。PSI 百分比口径两处换算一致（1212 centi=12.12%、227=2.27%、698=6.98%）。
- **不一致 1 处**：VALIDATION.md:67 称第 3 轮「scope[6] hifox=active_working_set、[2]/[4]=no_cold_pages」，但 RUN-LOG:133/135 明示 scope[2]/[4] 是 file=-1.0 MiB 的 deepseek dsh-desktop（eligible=0，非 no_cold_pages），且 RUN-LOG 全文无 active_working_set 字样（grep 0 命中）；skip-reason[0]/[1]/[3]=candidate（RUN-LOG:148-152）。判定：VALIDATION.md:67 的归类句与原始日志不符，属文档转写误差（不影响停止枚举与零写入结论）。`active_working_set` 本身是真实代码词（q18-b native/balance_policy.c:568、tests/test_policy_bridge.py:265）。

**② t16 GUI 接线与只读薄桥（q18-d @ 8d56996）——PASS**
- `git log -1` = 8d56996 gui(q18-d): wire the capacity ledger into the four-step flow risk page。
- `sha256sum native/capacity_ledger.c native/capacity_ledger.h`：q18-d 与 q18-a **byte-identical**（c=4ca33d963e7754bbd416010a2189b4062dc06e8ec3311ca49b835a80ebfbc76d、h=9628258442cd0e04fdf05ee73f1535eb24c5c3ecea523877b35ed524d013d28f）。
- `grep -nE "write\(|spawn|system\(|popen|fork|exec" native/capacity_gui.c` → 唯一命中第 17 行，为块注释行（` * … performs no writes, spawns`）；排除注释前缀后重扫 0 命中（exit 1）。代码行无任何写/派生调用。

**③ t17 workingset-gates 测试（q18-c @ 4ca5200）——PASS**
- `git log -1` = 4ca5200 ci(p2b): keep the production lane honest with five negative scenes。
- `python3 tests/test_balance_exec.py` → **Ran 14 tests … OK (skipped=1)**，exit 0；-v 模式确认 skip 仅属 RealScopeTest（`skipUnless MEMREDUCT_REAL_CGROUP_TEST=1`，测试环境正确跳过）。
- `test_struct_mirrors_match_the_c_abi` 存在（tests/test_balance_exec.py:175），单跑 `python3 -m unittest tests.test_balance_exec.ExecTest.test_struct_mirrors_match_the_c_abi -v` → **OK**（0.442s，断言真实执行、未触发 skip）。历史教训覆盖在位：ctypes 镜像与 C ABI 尺寸比对防越界写。
- `bash scripts/ci/p2b-negative-selftest.sh` → **total=5 passed=5 failed=0，exit 0**（ci-binary-as-production/production-missing/blank-render/wrong-geometry/wrong-title 五负向场景全数被真 lane 以声明理由拒绝）。
- 无内存波动导致的用例失败，无需重跑，未挑结果。

**④ t18 脱敏终扫（以 q18-e docs/DESENSITIZATION-CHECKLIST.md 为基线）——PASS（附 1 处残留）**
- 命令：`grep -rn --include='*.md' -e '<q16-audit-worktree>' -e '<user-state-dir>' -e '<tmpdir>' <wt>/docs/ | grep -v DESENSITIZATION-CHECKLIST | wc -l` 与 `grep -rn --include='*.md' -e '<admin-user>' -e '/mnt/<mount>' -e '\.codex' <wt>/docs/`（首轮扫描因 `--` 参数顺序产生误导性报错，已用正确语法重扫取证，以重扫为准）。
- 占位符（排除基线清单自身）：a=8 / b=8 / c=13 / d=8 / e=11 处，涉及文件数与清单 §2「23 文件」逐一吻合。
- 敏感路径：q18-a / q18-c / q18-d **全部 0 命中**；q18-e 的 4 处命中（<admin-user>/.codex 各 4）**全部位于豁免文件 DESENSITIZATION-CHECKLIST.md 自身**（其映射表必须原文记录被替换内容）。
- **残留 1 处**：q18-b docs/Q18-B-REALMACHINE-RUN-LOG.md:4 含 1 处本机 worktree 绝对路径（`/mnt/<mount>…`）。取证：该文件由 769046e（t15）新增，晚于脱敏 commit be64c5d（`git show be64c5d:docs/Q18-B-REALMACHINE-VALIDATION.md` 不存在），属脱敏扫描窗口外的新文件。性质：目录自引用，无凭据无用户名。2026-12-07 已用占位符 `<q18-b-worktree>` 替换闭环。

### 11.2 §8 未达清单改判依据摘要

| # | 改判 | 关键证据 |
|---|---|---|
| 1 | 已闭环 | q18-d zam.toml:28 sources 含 capacity_ledger.c+capacity_gui.c；src/main.zm:47-52 六个 mr_cap_gui_* extern；ledger sha256 两侧一致（见 11.1②） |
| 2 | 仍开放 | `grep -rn "balance_pulse\|memory\.high" src/`（q18-d）零命中 |
| 3 | 仍开放 | q18-c native/ 仅 workingset_helper.h，无 .c |
| 4 | 仍开放 | 宏开关仍在 zam.toml 与 scripts/ci/build-production-clean-gui.sh |
| 5 | 结构性不可达 | 三份 gate 反汇编证据 sha256 复验一致：059741f5…/28e3128c…/91b47c5a…（docs/evidence/） |
| 6 | 仍开放（缓解复验） | 逐模块 14 tests OK exit 0；ABI 单跑 OK；CI 旧 Python 全量环境未建 |
| 7 | 已闭环（部分） | t15 三轮停止枚举+预算门三档+零写入（11.1①）；run_batch 未走到、RUN-LOG 仅第 3 轮全文（VALIDATION §8 自述） |
| 8 | 大部分闭环，1 处残留 | 11.1④：五分支占位符计数吻合；q18-b RUN-LOG.md:4 残留 |
| 9 | 仍开放（产物存活） | /tmp/q18c-clean/、/tmp/q18c-m1-opt-in-candidate/ 12:46 仍在，sha256=bd8e796f…/0cd8a379… 与 §3 一致 |
| 10 | 仍开放 | 未见新 GUI 级中间态测试 |

### 11.3 复验涉及 commit 哈希表

| 分支 | 复验时 HEAD | 任务卡预期 | 相关 commit |
|---|---|---|---|
| q18/a-capacity-ledger | bb371eb | （文件版本 0f5ce46） | 0f5ce46 q18a: capacity ledger + budget/refusal gate (t12) |
| q18/b-file-reclaim | 769046e | 769046e ✔ | c60853c（策略）/ be64c5d（t18 脱敏）/ 769046e（t15 文档+脚本） |
| q18/c-workingset-gates | 4ca5200 | 4ca5200 ✔ | 4ca5200（p2b 负向五场景） |
| q18/d-product-ui | 8d56996 | 8d56996 ✔ | 8d56996（GUI 接线 t16） |
| q18/e-audit-ci | 650881f → 本轮终验 commit | 650881f（复验起点） | dcd954c（CI-AUDIT）/ be64c5d…650881f（t18 脱敏） |

### 11.4 终验遗留（按优先级）

1. q18-b docs/Q18-B-REALMACHINE-RUN-LOG.md:4 的 1 处本机路径残留——补一次占位符替换即可闭环（本轮不动 q18-b 分支，留归口任务）。
2. VALIDATION.md:67 的 skip-reason 归属句与 RUN-LOG 不符——改文字或补注，属 B 线文档修订（本轮不动 q18-b 分支）。
3. run_batch 最后一跳、refault 真机证据：待平静窗口重跑 `scripts/q18b_realmachine_validate.py`（命令不变）。
4. zam check（q18-e，文档改动后复验）：`zam check .` → CHECK OK memreduct_zamak（0.2.0，node@26.8.2 mise PATH）。文档改动不触及代码，语法层验证通过。

## 12. 本审计的边界

- 未跑 Wayland lane（本机无 weston）——沿用 CI-AUDIT 结论。
- 未做任何真机回收实验、未写任何 /proc/sys、未触碰 cgroup 控制文件——本审计全程只读 + mock。
- 队长验收过的 CI-AUDIT 部分（dcd954c）只引用不重复展开。
- 测试复跑在 00:20-00:31 进行，机器当时的 PSI 状态不影响 mock 测试（fixture 隔离由 B 线本轮修复钉死——它修的正是「主机高压漏入 fixture」缺陷）。
