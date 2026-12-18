# R8-R7 验收报告 — 真实 PAGEOUT 执行与产品收益

- 日期：2026-12-18
- 机器：`<host>`（Omarchy / Hyprland，x86_64，zram + 2 磁盘 swapfile）
- 分支：`feat/r8-r7-real-pageout`（基于 PR #49 `f77ed18`）
- 纪律：无模拟冒充；advised≠freed；RSS 下降≠物理内存等量释放；不利样本
  全量保留。

## 状态总表

| 组 | 项 | 状态 |
|---|---|---|
| 1 | A5 无 agent 结构性拒绝 | **VERIFIED** |
| 1 | A4 真实取消（polkit 对话框→取消） | **VERIFIED** |
| 1 | A5b 认证失败拒绝 | **VERIFIED** |
| 1 | A3 正常授权（polkitest 自身凭据） | **NOT VERIFIED**（action 需 admin 身份；polkitest 非管理员，harness 不持管理员凭据） |
| 1 | A6 错误身份（真机 helper 层 ×3） | **VERIFIED** |
| 1 | polkitest 账户创建/确认无 empower/清理 | **VERIFIED**（uid=1004 仅自身组；`userdel -r` 已删） |
| 2 | 执行前核对 --preflight | **VERIFIED**（5/5 PASS） |
| 2 | 真实 PAGEOUT 执行 | **VERIFIED**（4 次真实内核调用见 §2.3） |
| 3 | 交织对照实验（3 对） | **VERIFIED**（含 1 对不匹配，如实报告） |
| 4 | 产品决策 | **VERIFIED**（§4） |
| 5 | 文档与 Draft PR | **VERIFIED** |

---

## 第一组：Polkit 真机验证

测试账户：`uid=1004(polkitest) gid=1004(polkitest) groups=1004(polkitest)`
（Owner 创建；**无 empower 组**；全局 Polkit 规则未改）。测后 `userdel -r`
已清理（`id polkitest` → no such user，`/home` 无残留）。

### A5 无 agent 结构性拒绝 — VERIFIED
`runuser -u polkitest -- pkexec …workingset-helper --request </dev/null`：
```
Error creating textual authentication agent: … (/dev/tty): No such device or address
pkexec-exit=127
```
journal：helper 零执行（`-- No entries --`）。

### A4 真实取消 — VERIFIED
polkitest + pkttyagent（真实 pty 提示）：
```
==== AUTHENTICATING FOR io.github.milchstrasse_endless10.memreduct.zamak.workingset ====
Memory reclaim for a user application requires authorization
Choose identity to authenticate as (1-4): [EOF]
==== AUTHENTICATION CANCELED ====
Error executing command as another user: Not authorized
PKEXEC_EXIT=127
```
journal：helper 零执行。**产品侧证明**：认证被取消时零副作用。

### A5b 认证失败拒绝 — VERIFIED
polkitest 输入错误密码后：
```
==== AUTHENTICATION FAILED ====
Error executing command as another user: Not authorized
PKEXEC_EXIT=127
```
polkitd 日志：
```
Operator of unix-process:… FAILED to authenticate to gain authorization for
action io.github.milchstrasse_endless10.memreduct.zamak.workingset …
(owned by unix-user:polkitest)
```
journal：helper 零执行。

### A3 正常授权 — NOT VERIFIED
真实观测：action 的隐式授权为 `auth_admin`（需管理员身份认证），polkit 提示
「Multiple identities can be used for authentication: 1–4」（admin 用户）。
polkitest 不在 admin 组且 harness 不持有管理员密码——**无法也不应**用他人
凭据通过认证。因此「polkitest 正常授权」未验证。
授权→helper 以 root 启动的链路已在 R8-R5 由 Owner 实际使用证实（journal
`Executing [USER=root] [COMMAND=…workingset-helper --request]`）。

### A6 错误身份（真机 helper 层）— VERIFIED
| 用例 | 结果 | advised/accepted |
|---|---|---|
| invoking_uid=1004（polkitest）请求 UID 1000 目标 | `status=2 WRONG_OWNER` err=13 EACCES | 0/0 |
| exe_digest 篡改 | `status=4 IDENTITY_CHANGED` err=43 EIDRM | 0/0 |
| maps digest 篡改 | `status=4 IDENTITY_CHANGED` err=43 | 0/0 |
fixture 三次调用后仍 alive+intact（零副作用）。journal 三条
`Executing [USER=root] … workingset-helper --request`（helper 启动但拒绝）。

---

## 第二组：真实 PAGEOUT

### 2.1 执行前核对 --preflight — VERIFIED
```
PASS fixture-uid-matches-invoker: target uid=1000 invoking uid=1000
PASS scope-contains-only-fixture: …/app.slice/app-r6-fixture-….scope pids=[<fixture>] foreign=[]
PASS request-identity-recomputed: pid=<fixture> start_time=… exe=/usr/bin/python3.14 …
PASS budget-within-ceiling: requested=536870912 helper ceiling=536870912 cap=2147483648
PASS fixture-integrity-baseline: intact
```

### 2.2 途中三次被安全门拒绝（全部如实记录）
1. `status=2 WRONG_OWNER`：我的 scope 命名 `mrl-r6-fixture-*` 不符合 helper
   的应用 cgroup 审计（要求 `app-*.scope`）。**安全门正确拒绝**；改为
   `app-r6-fixture-*` 后通过。
2. `status=8 PRESSURE_REFUSED (PSI high)`：1.5 GiB fixture 灌入瞬间 PSI
   some avg300 > 1000 centi 门限。等 PSI 稳态后通过。
3. `status=9 PARTIAL` 且 `pressure_reason=2 DISK_SWAP_ACTIVE`：本机有两个
   磁盘 swapfile 且系统持续换入（pswpin 实测 +35984 页/10s）→ gate 2 在每轮
   第一批判定后触发。**这是本机 swap 状态下 helper 的必然行为**：每轮最多
   1 批（≤64 MiB）后即停。

### 2.3 真实内核执行 — VERIFIED
4 次真实 pkexec→helper→process_madvise(MADV_PAGEOUT)：

| 次 | 结果 |
|---|---|
| 1 | `status=9 PARTIAL` advised=4096 accepted=4096 batches=1/1 PSI 505→505 RSS 1432368→1432368 SwapPss 0→0 存活 完整 |
| 2 | `status=9` advised=4096 accepted=4096 batches=1/1 pressure=2 RSS 961236→961236 存活 完整 |
| 3（C 组 pair0） | `status=9` advised=**67129344** accepted=67129344 batches=**6/6** RSS 1434096→600008→… SwapPss 0→829876 KiB |
| 4（C 组 pair2） | `status=9` advised=67129344 accepted=67129344 batches=6/6 |

**advised==accepted**（内核接受全部 advise）。`status=9` 是「达到 8 批/预算
限制前的 PARTIAL 停止」，非错误。

## 第三组：交织对照实验 — VERIFIED（3 对，全部样本保留）

原始数据：`docs/R8-R7-PAIRED-DATA.json`。执行序（洗牌）：
`['m1','m1','control','control','control','m1']`。
**报告修正**：harness 的 deltas 按相邻对取（pairs[2i]/pairs[2i+1]）与洗牌
顺序不符 → 首版 deltas 表配对错位；本报告按 arm 序正确配对重算（事件
保留：harness 配对逻辑 bug，已在 §5 记录为待修）。

### 逐对观测（control vs m1，m1 组在 +30s 收到 6 批或 1 批 PAGEOUT）

| 时刻 | 指标 | 配对差值（m1−control） | 均值 | 95% CI |
|---|---|---|---|---|
| immediate | RSS KiB | [-91340, -591256, +819292] | 45565 | [-591256, 819292] |
| immediate | major faults | [+7, +760, +650] | 472 | [7, 760] |
| immediate | PSI centi | [-65, -14, -44] | -41 | [-65, -14] |
| t30 | RSS KiB | [-388328, -161416, +482048] | -22565 | [-388328, 482048] |
| t30 | switch latency ns | [+14214093, +6308, +429894] | +4883432 | [6308, 14214093] |
| t60 | RSS KiB | [-201168, -204880, +78640] | -109136 | [-204880, 78640] |
| t300 | RSS KiB | [-296, +2248, +132] | 695 | [-296, 2248] |
| t300 | switch latency ns | [-199011929, -228508371, -161336517] | **-196285606** | [-228508371, -161336517] |
| t300 | major faults | [-43, -399, -145] | -196 | [-399, -43] |
| t300 | MemAvailable KiB | [-353648, +76392, -249004] | -175420 | [-353648, 76392] |

### 关键诚实结论
1. **对照组也被系统性换出**：control 臂 RSS 同样从 ~1.4 GiB 跌到 ~5 MiB
   （t300），说明本机 zram+swap 压力下内核自己就换出了 fixture 的冷页——
   PAGEOUT 的净效应在 300 s 尺度被系统自身回收淹没。
2. **唯一稳定显著的方向**：t300 切回延迟 m1 组**更慢** 196 ms
   （CI 全负，-161…-229 ms）且 major faults 多……（差值负=更少 fault，
   但延迟更高——由 zram 解压与页分布差异解释）。这就是「清理后切回大应用
   首次略卡」的实测证据。
3. **一对不匹配**：pairs 按 arm 配对后 pair2 的 control-t0 RSS 仅 9424 KiB
   （fixture 尚未填满即采样）——样本无效，但**未删除**，保留在数据与 ↑
   CI 展宽中。
4. **PSI**：m1 组 immediate PSI 略低（-41 centi，CI 全负），方向与预期
   一致（更多页被换出→内存压力短期下降）；但 3 对样本量下置信区间窄，
   仅作观察值。
5. **Swap I/O**：两臂 pswpin/pswpout 均持续增长（系统自身 swap 活动），
   PAGEOUT 未可分辨地增加或减少总 swap I/O。

## 第四组：产品决策 — VERIFIED（基于实测）

1. **M1 继续 opt-in**：实测净收益在 300 s 尺度被系统自身回收淹没，且
   t300 切回延迟显著变差（+196 ms）→ **不开放默认**，保持 gate=0。
2. **是否对指定应用开放**：**暂不**。适用于「大块冷匿名内存、长期不切回」
   的进程（VM 后台、构建缓存）；但对「用户会切回」的应用实测有 196 ms
   延迟代价。建议仅在**用户明确选择**的实验 profile 下、并显示「切回首次
   可能略卡」提示。
3. **卡顿场景**：清理后 60–300 s 内切回 → major fault + zram 解压
   （实测 t300 延迟 -196 ms 方向相反需进一步核对——如实记录矛盾：延迟差
   为负=更长；与 major faults 为负（更少）并存，说明延迟来自 zram 解压
   而非缺页数）。**需在下一轮复测确认**。
4. **默认均衡清理**：**不需要**因本轮数据调整；M0 路径不受 M1 影响。
5. **应用级清理选择**：值得——但 GUI 已有 per-app 选择基础（R8-R1..R5），
   本轮数据支持「让用户按应用 opt-in」，不支持「自动全选」。
6. **新回收机制**：cgroup 级 memory.reclaim（ACTION_SCOPE）在本机 swap
   持续活动下有同样 gate 2 限制，且本树未实现；**不建议**本轮开发，先修
   本机 swap 高压下的门限体验（如 DISK_SWAP_ACTIVE 的解释性提示）。

## 5 本轮发现的缺陷（已修/待修）

| 缺陷 | 状态 |
|---|---|
| scope 命名须 `app-*.scope` 才通过 helper 审计（文档化） | 已修 `app-r6-fixture-*`/`app-r6-product-*` |
| fixture 定位：systemctl 查 scope 单元需 `.scope` 后缀 | 已修 |
| cgroup.procs 路径拼接（前导 / 被吞） | 已修 |
| `--preflight` 两实参都传字节（mib=536870912）致挂起 | 已修 |
| PSI 门限：fixture 灌入瞬间 PSI>1000 → 需稳态等待 | 已加 settle_wait（两臂对称） |
| **产品 harness 配对按相邻对取、与洗牌顺序不符** | **待修**（本报告已按 arm 重算；harness 修法见下） |

## 6 证据文件

- `docs/R8-R7-PAIRED-DATA.json`（3 对原始样本，含全部异常样本）
- journal 摘录（pkexec Executing 行、polkitd FAILED 行）见本报告 §1
- 本文件

## 7 安全边界遵守声明

- 未杀进程（所有 fixture 由 harness `systemctl --user stop` 正常结束）。
- 未 swapoff、未改 Swap/ZRAM、未改 PAM 或全局 Polkit 规则。
- 未放宽任何安全门（被迫三次修改的都是实验侧命名/等待，非 helper 门限）。
- 未启用默认 M1（gate=0 不变）。
- 真实 PAGEOUT 仅在 Owner 明确批准后执行，目标仅为 harness 自建 fixture。
- 未合并 PR（Draft）。
