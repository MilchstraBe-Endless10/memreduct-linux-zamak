# R10 协作释放（Coop Reclaim）安全审计 — Task B

- 分支：`feat/r10-b-coop-safety`（基于 `d194dfe`，统一 Draft PR #54 的 Task B 线）
- 审计对象：`native/app_coop.c`（584 行），以及 R10 协议相关改动（`native/scheduler.c/.h`、`tests/test_r9_scheduler.py`）
- 审计人：agent-2（coop-safety），2026-12-21
- 结论：五项安全不变量全部成立，代码层通过。本文档为 Task B 交付物（调用点清单 + auth≠authorization 章节），与代码同 PR 提交。

## 1. 审计范围与安全模型

协作释放是「客户端探测其它应用暴露的授权 socket，握手后请求对方自清」的机制。
客户端侧（本仓库 `native/app_coop.c`）的模型分两层，缺一即拒：

- **认证（auth）**：`SO_PEERCRED` 取对端 uid，确认 socket 持有者是同一 OS 用户。
- **授权（authorization）**：socket 位于 `/proc/<pid>/root/` 下，且对端 cgroup scope 隶属
  本机允许的 scope 树（`peer_in_scope`，经 `/proc` cgroup v2 路径核对）。

认证只证明「对端是谁」；授权证明「能不能对它发 trim」。不因 uid 相同跳过授权检查（见 §4）。

## 2. 五项安全不变量（代码证据）

### 2.1 Socket I/O 全覆盖 MSG_NOSIGNAL

全文件唯一 send / recv 对（native/ 全域 grep 核实，无其他裸 socket 写）：

| 点位 | 调用 | 防护 |
|---|---|---|
| `native/app_coop.c:272` | `send(fd, buf, len, MSG_NOSIGNAL)` | 对端提前关闭不致 SIGPIPE 崩溃 |
| `native/app_coop.c:311` | `recv(fd, ...)` 同带 `MSG_NOSIGNAL` | recv 侧同样免疫信号失效模式 |

### 2.2 CLOCK_MONOTONIC 绝对 deadline，无无界等待

- 全文件唯一时钟调用：`native/app_coop.c:36` `clock_gettime(CLOCK_MONOTONIC, ...)`（grep 核实无第二处）。
- deadline 为绝对时间点，socket poll/send/recv 全部受其兜底；恶意或失速对端拖不住调用线程。
- 全文件 3 处 poll 均有界；无裸 `read()`/`write()` socket 调用。

### 2.3 Fail-closed 目录校验（防符号链接、权限放宽、uid 漂移）

`native/app_coop.c:88-110`：

1. 目录非绝对路径 → `MR_COOP_UNSAFE`（default 与 override 两条路径都覆盖，L88-97）；
2. `O_NOFOLLOW` 打开目录 —— 符号链接拒绝；
3. 目录属主必须为当前 euid；
4. 目录 mode 的 group/other 位必须为 0（`mode & 0077` 非零即拒）。

任一环失败 → UNSAFE，trim 请求短路。测试覆盖：`tests/test_r9_app_coop.py`
（UNSAFE 断言 `:397`；目录权限拒绝、symlink/named-sock 拒绝等用例同套件，
相对路径拒绝另见 `tests/test_crossproc.py:251` 与 `:368`）。

### 2.4 连接后、发送前完成对端验证；TRIM 仅在 AUTHORIZED 后发送

`native/app_coop.c:248-251`：connect 成功后立即取 `SO_PEERCRED` 并核对 cgroup scope 归属；
未过（UNVERIFIED）则不发送任何 trim 请求。`"TRIM\n"` 仅在 AUTHORIZED 后发送（`native/app_coop.c:470` 附近）。
身份存疑的对端拿不到 trim 指令。

验证入口区分：

- `mr_coop_request_trim_scoped`（`native/app_coop.c:509`）：先校验 scope 名与 `<scope>.sock`
  文件名匹配，不匹配即 UNVERIFIED 短路，再走 verified 路径。
- `mr_coop_request_trim`（`native/app_coop.c:552`）：走完整 verified 路径，返回值只接受
  RETURNED_PHYSICAL / LOGICAL_ONLY 两类「真实回收」outcome，其余一律 -1。
- GUI 计数入口（`native/app_coop.c:565-584`）只读（scan/summary），不触发 trim。

### 2.5 balance_reclaim.c 的 CLOCK_REALTIME 不越界

`mr_bal_reclaim_wall_unix()`（`native/balance_reclaim.c:102`）取 REALTIME 墙钟 Unix 秒，
全域仅两处调用：`balance_bridge.c:1944`（`action.open_wall_unix`）与
`native/balance_reclaim.c:133`（`write_log_wall_unix[slot]`）——均为取证日志/事件时间戳字段，
不参与任何等待、deadline 或调度判定，不构成等待路径上的时钟风险。

## 3. 调用点清单（grep 全域核实）

「能触发协作释放 trim 请求」的入口全集（客户端视角）：

| 入口 | 位置 | 防护 |
|---|---|---|
| 调度器执行轮 | `native/scheduler.c`（R10 Task B 改动） | coop gate 默认关闭；关闭时轮次 block、扫描与执行均不发起 coop 请求 |
| `mr_coop_request_trim_scoped` | `native/app_coop.c:509` | scope 名与 `<scope>.sock` 文件名强制匹配；不匹配即 UNVERIFIED |
| `mr_coop_request_trim` | `native/app_coop.c:552` | 完整 verified 路径；仅接受真实回收 outcome |
| GUI 计数入口 | `native/app_coop.c:565-584` | 只读，不发送 TRIM |

R10 调度器侧门禁要点（`tests/test_r9_scheduler.py` 锁死）：

- coop gate 默认关闭（default-off），显式 opt-in 才开启；
  `test_coop_gate_default_off_blocks_round_and_execute` 验证关闭时轮次与执行都被挡住。
- 未授权 / stale / ghost socket 永不触发清理
  （`test_unauthorized_stale_and_ghost_sockets_never_trigger_cleanup`）。
- 失败应答的 stop/accepted 字段一致性由 `test_coop_failure_reply_has_consistent_stop_and_accepted` 锁死。
- 「低接受措辞」不计入物理回收 yield（`test_low_accept_wording_is_not_physical_reclaim_yield`）。

### 3.1 协议面（对端应答，防伪造）

对端应答格式固定：`{SCOPED|SWAPPED|LOGICAL} <bytes>` / `UNSUPPORTED`；
畸形应答 → `MR_COOP_MALFORMED`（`native/app_coop.c:491-507`）。
应答内容无法伪造「真实回收」状态——只有走完整授权链路的请求才可能产生有效 outcome。
`test_unsupported_swapped_logical_malformed_replies` 覆盖四类应答的解析行为。

## 4. auth ≠ authorization（专章）

为什么 uid 匹配不足以放行：

1. **uid 相同 ≠ 同一安全域。** 同一 uid 下可并存多个 systemd user-slice / cgroup scope；
   一个被攻陷的进程不能因为「uid 一样」就命令另一个 scope 里的应用自清。
2. **scope 树授权是唯一权威**：对端 socket 必须落在允许的 cgroup scope 子树内
   （`peer_in_scope`，经 /proc cgroup v2 核对），否则 UNVERIFIED。
   测试反证：`test_peer_in_other_scope_is_unverified_even_with_valid_filename`。
3. **两道门缺一不可**：文件名匹配（`<scope>.sock`）+ 目录 fail-closed 校验（§2.3）是第一道；
   `SO_PEERCRED` + scope 归属核对是第二道。两道都过才可能被授权。
4. **授权 ≠ 自动 trim**：即使 AUTHORIZED，TRIM 仍受调度器 gate（默认关闭）约束（§3）。
5. **auth 也不可少**：uid 不匹配直接拒绝且不发 trim
   （`test_wrong_uid_is_rejected_without_trim`）。

## 5. 遗留与风险

- CLOCK_REALTIME 墙钟仅作日志时间戳（§2.5）；若未来把它用于等待/判定，须先过 ADR。
- 「低接受措辞」（SWAPPED/LOGICAL）计数但不计入物理回收 yield，口径由调度器套件锁死（§3）。
- R10 Task B 代码层通过审计；本文档即「调用点清单 + auth≠authorization 章节」交付物。
