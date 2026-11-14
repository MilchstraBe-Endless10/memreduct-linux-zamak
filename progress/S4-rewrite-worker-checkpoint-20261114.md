# S4 停止条件重写 · Worker 断点（task-mwfx7tcm · 2026-11-14 12:49）

状态：调研完成，代码未动笔。思考额度熔断中断，非技术阻塞。恢复后从「下一步」直接继续。

## 已查明的关键事实（一手验证）

1. `native/balance_bridge.c` 不在主工作区（feat/issue-3-p2c-settings-ui），在并行 worktree：
   `/home/arlune_innersea/.codex/worktrees/q12-dof/memreduct-linux-zamak/`（分支 q12/integration，
   HEAD a55c08e「feat: S4 pressure-reclaim stage (3GiB x2 rounds, PSI-guarded)」），工作区干净
   （仅未跟踪 deploy-backup/）。此 worktree 即本任务的改动落点。
2. q12-cof worktree 的 balance_bridge.c 是旧版（无 pressure_run），勿混淆。
3. `mr_bal_bridge_pressure_run()` 位于 balance_bridge.c 约 700-776 行。现状与任务描述吻合：
   - 预算 env `MR_BAL_PRESSURE_BUDGET_BYTES`（默认 3GiB，上限 16G）、rounds env
     `MR_BAL_PRESSURE_ROUNDS`（默认 2，上限 6）→ 要删，硬编码 512MiB 小批次。
   - `MEMREDUCT_CI_DEEP` 在 `mr_ci_deep_requested()`（约 686 行）→ 删除。
   - PSI 守卫用 avg300 基线 + 涨超 20.0 停，且在 1.2s nanosleep 后才查 → 改为批间短窗口
     avg10 增量对比基线 + /proc/vmstat pgswap 换页率；停止后不再发新批次。
   - 同步阻塞：fclose(memory.reclaim) 阻塞至内核完成 + 1.2s settle，每轮两次读 → GUI 卡。
4. 调用链：`src/main.zm` :96 extern 声明 → :2352 S4 阶段同步调用（104 目标深度清理管线）。
   `mr_ci_deep_requested` :95 声明、:2146-2150 CI 触发（test_mode 且 elapsed_ms 2000-2600）。
   main.zm 也要改（extern/CI 触发/同步调用适配）。main.zm 不在原 touches 清单里，需主窗口确认扩权。
5. 后台化参照：native/async_privileged.c 已有 posix_spawn + waitpid(WNOHANG) 轮询模式
   （mr_start_reclaim / mr_poll_reclaim），S4 可照此拆 start/poll 两个桥函数。
6. 测试引用：tests/ 下无 CI_DEEP / pressure_run 直接引用（只有 plan 测试的 PSI fixture 词）。
   tests/test_balance_*.py、balance_reclaim_harness.c 待确认是否需要新增停止条件用例。
7. 闸口未过：board_report(kind=progress, 计划改动清单) 尚未上报——恢复后第一件事就是它。
   （task_context 工具子代理无权限，touches 边界以任务文本描述为准。）

## 下一步（依序）

1. board_report progress 上报计划清单：native/balance_bridge.c（重写 pressure_run +
   删 mr_ci_deep_requested + 新增后台 start/poll 桥）、src/main.zm（:95/:96 声明、:2146 触发、
   :2352 调用点改轮询）——注明 main.zm 需 touches 扩权。
2. 重写 S4：小批次 512MiB 硬编码、批间 avg10 短窗口增量 + pgswap 停止判据、停止不发批、
   异步 spawn/poll、删除 MEMREDUCT_CI_DEEP 与 3GiB/16G/6 轮 env 路径。
3. main.zm 适配 + CI 触发改走新路径（保留 CI_DEEP_CLEAN 观测输出语义）。
4. 编译验证（worktree 内）+ 相关测试跑通 + bash -n/语法检查。
5. board_report kind=complete + send_message 给 parent。

## 检索入口

- memq 检索词：`S4 压力停止条件 balance_bridge task-mwfx7tcm`
- 本文件：`progress/S4-rewrite-worker-checkpoint-20261114.md`
- 目标 worktree：`/home/arlune_innersea/.codex/worktrees/q12-dof/memreduct-linux-zamak`
- git log 检索：`git log --all --oneline --diff-filter=A -- '*balance_bridge*'`
