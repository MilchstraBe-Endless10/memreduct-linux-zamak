# ADR-0009: 高压内存回收（Q17 提案）

日期：2026-11-20　状态：PROPOSED（待真机数据补齐后定稿）

## 背景与用户目标

用户的目标不是"文件页短暂下降"，而是"点一下，可用内存明显回升（GiB 级）"。
2026-11-20 深夜真机实测（15.4G RAM，MemAvailable 一度低至 ~700 MiB）：

### 实测一：S4 等效分批回收（对 user@1000.service 写 memory.reclaim）

- round 0: 512 MiB 请求 accepted
- round 1: swap-rate guard 正确触发（后台 pswpout ~11217 pages/s，远超 20000 阈值前的波动）
- net: -248 MiB → 第二轮 +240 MiB → 20 秒后跌回 -385 MiB

**结论**：在持续高压机器上，memory.reclaim 回收出的空间立即被活跃分配吃掉，
单次净收益不稳定甚至为负。这不是 bug，是语义：reclaim 释放的是"可回收页"，
而高压机器上冷页早就在被内核持续回收了。

### 实测二：memory.high 限流（高压回收正路）

- `user@1000.service` 层写 memory.high 需要 root（该层非 delegated）——用户态不可达
- DSH 自身 scope（dsh-subprocess-*.scope）是 delegated 的，可写，但只有 18 MiB，
  限自己无意义

**结论**：真正的大额回收需要把「整个 user session」限流到目标值再放开，
逼内核把 session 的冷页挤进 zram（zram 15.4G 容量仅用 5.1G，空间充足），
物理 RAM 释放给前台。这正是历史实测中"单轮 1.3 GiB / 四段 2.88 GiB"的机制。

## 方向（Q17 要做的）

1. **S2/S3 的 session sweep 改为 memory.high 限流脉冲**：对
   `mr_bal_exec_session_root()` 指向的 cgroup 写 `memory.high = 目标值`（如
   current 的 66%），持 8–15 秒，期间周期检查 MemAvailable，然后写回 `max`。
   限流是内核行为：不杀进程、不丢数据、把冷 anon 页压进 zram、热页留下。
2. **特权层**：user@1000.service 层写 memory.high 需要 root——这必须走
   既有 pkexec/helper 通道（与 S1 同一条），而不是绕开它。helper 增加
   "session throttle pulse" 动作，polkit 仍按既有授权。
3. **守卫不变**：PSI 增长、swap-rate、用户取消、每批前检查——全部保留。
   memory.high 脉冲对桌面交互的影响由 PSI 守卫管。
4. **恢复保证**：任何路径退出（含 crash——用一个 watchdog 计时器兜底）都必须
   把 memory.high 写回 max。这一点是安全底线，比收益重要。

## 与 Q16 的关系

Q16（按应用文件页回收）保持原样交付，它是"轻量、精细、无感知"的档位。
Q17 是"重档"：整会话、有短暂延迟代价、但换来 GiB 级回升——是用户真正要的。
两个档位在 UI 上分开命名，不混用文案。

## 2026-11-20 深夜追加实测（高压满载状态，按用户要求当场做）

对每个 scope 依次执行 memory.high 脉冲（限到 current 的 60–75%，持 6–8 秒，
写回 max），全部无 root、无进程被杀、结束后逐一核验 memory.high=max：

| 脉冲目标 | scope 占用变化 | MemAvailable 瞬时净增 |
|---|---|---|
| dsh-subprocess-1034070 (DSH 运行时) | 2575 → 2006 MiB | +585 MiB |
| Chromium ×2（每 scope 6s 脉冲） | — | +491 MiB |
| app.slice 全 scope memory.reclaim 40% | — | +81 MiB |
| **合计** | | **≈ +1.06 GiB 瞬时** |

PSI some avg10 从 2.94 → 3.09（脉冲期间），桌面无可感知卡顿。

**关键负面结果（必须诚实记录）**：脉冲后 1 分钟 MemAvailable 回落到
~40 MiB——低于实验前。原因是机器整体处于极端持续分配状态（zram 13.9G
满载数据、pswpout 数千页/秒、另有 VM/浏览器/多 agent 并发）。脉冲确实把
冷页挤进了 zram、把物理 RAM 还给了前台，但**立刻被持续的分配吃掉**。

## 结论与设计含义

1. memory.high 脉冲**是有效的回收机制**（瞬时 +1 GiB、无特权、无杀进程、
   完全可逆），远优于单写 memory.reclaim（净收益为负）。
2. 但它**不是魔法**：内存紧张的本质是"活跃工作集 > 物理 RAM"。软件能做的是
   把回收时机从"内核被动挤"变成"用户主动按"，把前台需要的页留住、把冷页
   压进 zram——收到的是几秒到几分钟的呼吸空间。
3. **Q17 产品的真实价值主张**（写进 UI 文案）："为当前前台应用争取一段
   突出的内存余量"，并如实展示"X 分钟后回落"的预期。不承诺"保持低位"。
4. 实现：对每个大占用 scope（≥64 MiB）做 60% 限流脉冲 8 秒 + PSI 守卫 +
   全量恢复检查；crash 兜底 watchdog。这是 Q17 的实现蓝图。

## 下一步

- [ ] 在已装版 + root 授权下实测 memory.high 脉冲的真实净收益（3 次采样）
- [ ] helper 增加 throttle 动作 + polkit
- [ ] S2/S3 改造 + watchdog
- [ ] 真机验收：MemAvailable 净增 ≥ 1 GiB，PSI avg10 峰值 < 20

## 2026-11-26 追加：balance 路径净收益实测与三组诚实计量（Q17 follow-up，t6）

日期：2026-11-26 18:49-18:56（本机真机，15.44 GiB RAM，无 root、无进程操作、
未动 swap、未写 drop_caches——只写 `user@1000.service/memory.reclaim`，即产品
自身的合法路径）。

### 基线（18:49:29）

- MemAvailable 1472788 kB ≈ 1.40 GiB；PSI some avg10 6.08（avg300 7.23）
- `/sys/block/zram0/mm_stat`（字节）：orig 15100121088 / compr 4804032231 /
  used 4909215744（≈ 14.07 GiB 原始数据压进 4.57 GiB 物理，压缩比 ~3.1:1）
- 会话 cgroup memory.stat：anon 5.0 GiB / file 1.33 GiB

### 实验 A：批大小对照（同一 scope，先小后大）

| 档位 | 请求 | 结果 |
|---|---|---|
| A1：32 MiB × 1 批 | 32 MiB，0.1s，全收 | MemAvailable +83 MiB，PSI 4.35→5.05（每批 +0.7） |
| A2：512 MiB × 4 批 | 2048 MiB，2.0s，全收（无 EAGAIN） | MemAvailable 仅 +14 MiB，PSI 3.86→6.79（每批 +3） |

**结论**：大批并不更有效（内核全收但净收益反而小——高峰期工作集在持续分配），
却让「批间 PSI 守卫」的检查粒度粗到半 GiB。批大小保持 32 MiB。

### 实验 B：无写对照（意外的黄金数据）

守卫在第 0 批即拦截（当时 PSI 12.06 ≥ 8.0），**一个字节都没写**；5 秒后
MemAvailable 自然变化 +334 MiB、file +522 MiB。

**结论**：这就是 `balance_exec.h` 里「空转对照也会产生 20-195 MiB 尖峰」的活体
证据——单看峰值完全无法区分「回收成功」与「机器自己波动」，peak/settled 分离
的三组计量是必要的，不是过度设计。

### 实验 C：完整 session 回收（产品参数 + 30s settle）

budget=会话 file 页（1073 MiB），batch 32 MiB × 34 批，写相 2.8s，0 EAGAIN，
30 秒 settle 窗口持续采样：

- **peak_gain_bytes：+457 MiB**（峰值采样——绝不能当结果展示）
- **settled_gain_bytes：+257 MiB**（稳态，带符号——这是用户真正剩下的）
- **zram_delta_compressed：+3 MiB / used：+3 MiB**（正=成本：本轮回收主要
  释放 file 页，几乎没把 anon 压进 zram，成本可忽略）
- PSI avg10 7.32→12.89（+5.6，相对增长未超 +8 守卫阈值，但在持续高压时段
  已是重负载；PSI 是本轮的真正瓶颈，不是批数）
- mm_stat（字节）：orig 14423→14394 MiB / compr 4588→4591 MiB /
  used 4691→4694 MiB

### 设计决定（mr_bal_run_config_for_budget）

1. **batch_bytes 保持 32 MiB 不随 scope 分档**（实验 A：512 MiB 批 PSI 每批
   +3，守卫粒度塌掉；32 MiB 批 +0.7）。
2. **max_batches 从固定 32 改为 ceil(budget/batch_bytes)，上限 4096**。
   固定 32 批 = 1 GiB 隐性上限：本机 session file 页实测 1.19-1.81 GiB
   （ADR 早期记录 2.3 GiB），会**静默截断 30-56% 的预算**且 stop reason
   不点名天花板。循环仍按老三样诚实停止：remaining==0 / EAGAIN / PSI 守卫，
   三者任一先到。4096 上限只挡病态预算；真正的限制器是内核，不是循环长度。
3. run_on_fd（无 settle 字段的入口）的 settled_gain_bytes 保持 -1：立即可读的
   差值是瞬时尖峰，把它标成 settled 正是三组计量要防止的「把峰值当结果」。
   run_on_fd 的调用方 mr_bal_bridge_session_run（deep clean S2/S3 走这里）
   已补 publish_measurements，其计量经同一组 getter 对外。

### 对 t6 三件事的回应

1. 三组计量在 balance_exec/balance_bridge 已由前任实现并接通（峰值净增 /
   30s 稳态净增 / zram 压缩字节增量），本轮补齐了两处缺口：run_on_fd 的
   settled 语义矛盾、session_run 不发布计量。
2. budget/batch 分档决策：实测后**不分档批大小，只放开批数**，证据如上。
3. 真机数字已落盘（本节）。验收数字：485→(见 commit message) 全绿。
