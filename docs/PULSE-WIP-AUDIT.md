# balance_pulse WIP 审计（Q18-B 交付 6，t13）

日期：2026-11-26　审计人：engineer2　对象：69a7207 wip（balance_pulse.c 871 行改动）

## 结论（先行）

**值得接线，但不是现在。** pulse 是目前唯一实现「memory.high 限流脉冲 +
PSI 守卫 + 全量恢复检查」的完整路径，ADR-0009 实测的 GiB 级瞬时净收益
（+1.06 GiB）全部来自这个机制——memory.reclaim 只能拿到数百 MiB。但接线
是集成决策（涉及 GUI 流程与 pkexec 语义），本任务只审计不动手。

## 事实清单（全部一手取证，2026-11-26 23:20-23:30）

1. **调用者计数：0。** `grep mr_pulse_run_start / mr_pulse_run_poll /
   mr_pulse_bridge_*` 在 src/main.zm 只有 :176-182 的 extern 声明，函数体内
   零调用点。审计结论与 docs/CAPABILITY-AUDIT.md §3.3 一致：编译进产物但
   UI 完全够不着的死代码。**无调用者就不算功能**——面板代码（t7 接的
   pulse_panel）读的是自己的快照字段，不经 pulse 引擎。
2. **无无限循环风险。** 三处循环全部有界：mr_pulse_run_scan 的 scope 遍历
   上限 MR_PULSE_MAX_SCOPES（calloc 一次、free 一次）；run_all 的批循环由
   候选数驱动；settle 窗口循环有 deadline（now_ms() + settle_ms，250ms
   步进）。run_start 是 pthread 状态机：state=1 时拒绝重入（返回 -2），
   state=2 先 join 再起新线程，线程资源被 reap——不会积累。
3. **导出面完整。** .c 实现了 .h 声明的全部符号：scope_ex / scope /
   restore_all / run_scan / run_all_ex / run_all / run_bridge /
   bridge_last_rc / run_start / run_poll。69a7207 之前的「头文件声明了但
   .c 没实现」的中间态已闭合。
4. **计量契约与 Q17 三组数对齐。** run struct 带 peak_gain /
   settled_gain / zram_delta_compressed / zram_delta_used / psi_before /
   psi_after / psi_peak / settle_ms——与 balance_bridge 的诚实计量同构。
5. **一个真实缺口：** pulse 写 memory.high 前未做「同 scope 已在冷却」
   检查（policy 有 cooldown，pulse 没有）；接线时必须把 policy 的冷却表
   传进去，否则一个 scope 可能被连续两次限流。

## 接线需要什么（给集成决策的清单，本任务不做）

1. GUI 侧一个显式入口（Q18-D 的主按钮流程或独立按钮），调用
   mr_pulse_run_start + 1Hz poll——异步骨架已经齐了，不需要新的线程设计。
2. pkexec 评估：pulse 对 user@1000.service 层写 memory.high 需要 root
   （ADR-0009 实测结论）；DSH 自身 delegated scope 不需要。两者 UX 不同，
   必须在 UI 文案里分开。
3. cooldown 接线（见缺口 5）：把 mr_pol_cool_scope 的冷却表作为输入传给
   pulse 引擎，或至少在 run_all 前做一次同表过滤。
4. PSI 守卫复用：pulse 的 MR_PULSE 内部守卫与 policy 的
   psi_baseline/psi_peak 两道闸（本任务新加）语义相同，接线时应统一为一份
   配置，不要两套阈值。
5. 验收协议：pulse 的对照测量必须带零写对照（本机自然漂移 +14~+260 MiB），
   否则会把漂移记成收益——这正是 settled/peak 分离存在的理由。

## 不接线的代价

memory.high 路径继续不可用，产品「重档」（GiB 级）继续缺席；现有
memory.reclaim 路径只覆盖 file 页。这个代价是已知的、已记录的
（docs/PRODUCT-STATUS.md），不构成现在抢跑接线的理由——没有 GUI 流程和
pkexec 决策，接了也是死代码换了个方向。
