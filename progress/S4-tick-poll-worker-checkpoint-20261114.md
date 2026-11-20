# S4 轮询移 tick · Worker 断点（task-mwg58s2e · 2026-11-14 16:34）

状态：调研完成，代码未动笔（一行都没写）。思考额度熔断中断 + 发现并行撞车，需主窗口裁决后接手。

## 落点（与前一轮断点一致）

- worktree：`/home/arlune_innersea/.codex/worktrees/q12-dof/memreduct-linux-zamak`（分支 q12/integration）
- 任务只涉及 `src/main.zm`（C 侧 start/poll API 在 commit 1527543 已就绪，无需动 native/）。

## 调研结论（16:28-16:33 一手验证）

1. 旧阻塞轮询在 `src/main.zm` activate() 的 target==104 分支（当时 ~2359-2375）：
   `while poll_rc == 0 and waited < 600: redraw(); mr_bal_bridge_sleep_ms(100); poll_rc = mr_bal_bridge_pressure_poll()`，
   最长 60s 阻塞事件循环；超时后可能在线程未结束时读 getter —— 与 reviewer 复审描述吻合。
2. tick 是 `app.every(1000, tick)`（main.zm:2949），每秒一跳，`fn tick` 在 :2115。
   struct 字段区 :200-245；activate 深度清理分支 :2320 起；初始化 :2957。

## ⚠ 撞车事实（为什么停下）

- 16:30:36 `git status` 干净；16:33:14 读 struct(:200-232) 尾部还是 `main_close_guard_ready: bool`，无 deep 字段。
- 16:34:22 grep 发现 `deep_pressure_active: bool`(:227)、`deep_entry_avail: i64`(:228)、
  tick 内 :2152-2160 已有 deep_pressure_active 收尾逻辑、:2397-2398 已有置位、:2957 已有初始化、
  :2394 出现新注释 "Hand off to the tick loop"。
- 结论：另一个并行 Worker/会话正在同一 worktree、同一分支上实施同一张卡，且已接近完成。
- 本 Worker 未写任何字节，无冲突编辑残留。

## 下一步（接手者按序）

1. 先问主窗口：撞车是否已知？另一 Worker 是否同一张卡 task-mwg58s2e？若已放弃，检查其改动是否完整。
2. 完整性检查清单：a) activate(104) 第二次按下分支：start_rc==0 时只置 active+entry_avail 后立即返回，
   不再有 while/sleep；b) start 失败路径（start_rc==-2/-1）有状态文案；c) tick 收尾：poll==1 读 getter、
   算 net_mib、写 CI_DEEP_CLEAN emit（test_mode 语义保留）、置 false；poll==0 更新进度文案；
   d) 收尾抽成 `fn deep_pressure_finish(s)`；e) `mr_bal_bridge_sleep_ms` extern 若无人再用可清理（:95）。
3. 验收：zam check + 85 tests + zam build；真机复验执行期间拖窗口事件可处理。

## 检索入口

- memq 检索词：`S4 tick 轮询 撞车 task-mwg58s2e`
- 本文件：`progress/S4-tick-poll-worker-checkpoint-20261114.md`（主工作区）
- 目标 worktree：`/home/arlune_innersea/.codex/worktrees/q12-dof/memreduct-linux-zamak`
