# Q18-B Real-Machine Validation (t15)

> Q18 收尾-1：用真实产品路径验证 B 线（q18/b-file-reclaim @ c60853c）的
> 新策略全链——refault 折扣评分选候选 → 分批执行 → 六类停止判定监视。
> 本文所有数字来自真机驱动 `scripts/q18b_realmachine_validate.py` 的实跑
> 日志（`docs/Q18-B-REALMACHINE-RUN-LOG.md`，每个采样带墙钟时间戳），
> 无 mock、无 fixture pin（四个 pin 显式钉回「读主机」）、无 /proc/sys
> 写入、无 drop_caches、无 swap 操作、未触碰任何进程；唯一的内核写入
> 是产品执行器对用户自己 session cgroup 的 memory.reclaim——本验证
> 三轮运行中它一次都没有发生，原因见 §4（这是结论，不是失败）。

## 1. 方法

- **产品路径**：`mr_bal_bridge_policy_plan()` → `policy_run_batch()` →
  `policy_continue()` 循环，全部走 `balance_exec` 真实执行器（写
  `memory.reclaim`，swappiness=0，批内 PSI 停止阈值接策略配置）。
  `plan()` 是本轮首次 evidence fill（swap-in 基线在此建立、首个 delta
  为 0），与生产 GUI 语义一致——driver 第一版的 pre-plan 诊断调用
  消耗了基线窗口，属于 driver 自身 bug，已修（见 §7）。
- **候选来源**：`mr_bal_bridge_scan_scopes()` 扫描
  `/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice`
  下的 7 个 app scope，逐个 `policy_enroll` 后由策略 begin() 自选。
- **采样口径**：MemAvailable、PSI some/full avg10、pswpin/pswpout delta
  （/proc/vmstat 累计差分）、zram mm_stat（orig/compr/used）、session
  cgroup memory.stat（file/anon，cgroup v2 单位为字节）。
- **时间线**：t0 → 30 s 零写对照窗 → 预算门读数 → 等平静窗（PSI<8% 且
  pswpin<200 页/s，最多 600 s）→ 策略轮 → run-end → t+30 → t+300。
- **安全**：12% PSI 中止看门狗（队长红线）先于每批；策略自身
  pressure_baseline(15%)/pressure_peak(+8pp)/swapping(pswpin>0) 判定
  先于看门狗生效。

## 2. 环境与预算门（capacity_ledger 真机数据点）

本机：15.44 GiB RAM（MemTotal 16189928 kB），zram swap 15.4 GiB(zstd)，
session cgroup user@1000.service（当日 resident ~7 GiB）。三档真机读数：

| 时刻 | PSI some avg10 | 门档位 | total_safe | file_safe | zram_room | bottleneck 位 | refuse 位 |
|---|---|---|---|---|---|---|---|
| 10:08:44 | 1212（12.12%） | **refuse** | 0.00 MiB | 934 MiB | 11155 MiB | 0x3 = psi+zram_slots | 0x1 = psi_above_refuse |
| 10:28:24 | 227（2.27%） | **allow** | 1205.14 MiB | 1080 MiB | 11052 MiB | 0x2 = zram_slots | — |
| 10:46:13 | 698（6.98%） | **allow** | 789.35 MiB | 656 MiB | 11033 MiB | 0x2 = zram_slots | — |

**capacity_ledger 在非高压状态的第一个真机数据点**：门档位由 PSI 一票
否决（12.12%→refuse、total_safe 归零）；allow 档下 total_safe 随 PSI
平滑下降（2.27%→1205 MiB、6.98%→789 MiB），瓶颈位始终是 zram_slots
（slots 占用率高但不阻断），file/slab/zram_room 只是候选池。任务卡
预言的「throttle_file_only 或 allow」落点为 **allow**（throttle 带
4-15% 区间内本机三次读数均未触发 throttle 档位上限裁剪）。

## 3. 主机负载背景（诚实记录）

验证窗口内本机持续受外部负载影响：pswpin 速率长期在 2k-60k 页/s
（峰值窗口 10:42:43 PSI some=29.27%），40 项 quiet-check 中无一满足
「PSI<8% 且 pswpin<200 页/s」。对照窗自然漂移三轮分别为 -325.66、
-688.46、+370.71 MiB——零写 30 秒内 MemAvailable 就能摆动数百 MiB，
这是 t13/Q17「峰值不作为 headline」判据的又一次真机印证。

## 4. 策略轮结果：三个真机停止枚举

三轮运行，plan() 三个不同的真机判定，**没有发生任何 memory.reclaim
写入**（停止本身是数据）：

| 轮次 | 时刻 | begin() 判定 | 为什么（证据） |
|---|---|---|---|
| 1 | 10:08:47 | `refuse stop=swapping verdict=idle` | pswpin delta>0：机器正把页拉回来。同窗 5 分钟 pswpin +5,788,513 页（约 22 GiB）、pswpout +5,845,992 页 |
| 2 | 10:28:26 | `refuse stop=swapping verdict=idle` | 同上；quiet-check 600 s 内 pswpin 从未低于 1190 页/s |
| 3 | 10:46:15 | `refuse stop=no_target verdict=anon_bound` | swap-in 静了但 file 侧候选不达水线（RUN-LOG scope[2]/[4] 为 file=-1.0 MiB 的 dsh-desktop、eligible=0，skip reason[2]/[4]=no_cold_pages，scope[6] hifox file 仅 13 MiB 不达候选水线），瓶颈在 anon 侧——file-first 契约：不碰 anon，宁可不动 |

对第 3 轮 skip-reason 名单（begin 后采样）：
`candidate / candidate / no_cold_pages / candidate / no_cold_pages`。

**对比 t6 旧策略**（ADR-0009 附录，PSI 6.08 起、settled +257 MiB、
peak +457 MiB、zram +3 MiB、批内 PSI 7.32→12.89）：旧路径在同等 PSI
下照常写 memory.reclaim；新策略三轮全部拒绝。这不是保守性回退，而是
t13 新增守卫按设计工作：swap-in 停止（「机器正在拉页」）和 no_target
（file-first 不越界）在 t6 时代都不存在。

## 5. 停止后的环境轨迹（策略拒绝 ≠ 机器恶化）

第 3 轮拒绝后（无任何写入）：t+30 avail +205.93 MiB（PSI 4.30→3.63）、
t+300 avail +321.82 MiB（PSI→2.90）、zram compr **-31.19 MiB**（外部
负载自己把换出页换回来了）。零写入条件下 MemAvailable 自行回升——
再次证明「数字下降」与「本工具做了什么」必须分开归因，这正是本产品
诚实计量的核心论点。

## 6. refault 折扣的真机观测

三轮扫描中 eligible scope 的 file 页数与 workingset_refault 率都随外部
负载大幅波动（如 chromium-2700177 file=150.4→20.8→97.6 MiB）。由于
三轮 begin() 均未放行，refault 折扣没有走到「实际砍掉候选」那一步——
该验证项如实记为**未完成**：需要 file 候选可达水线且 swap-in 静止的
窗口（本日外部负载下未出现）。fixture 层的折扣行为已有 31 个测试覆盖
（test_policy_q18b）。

## 7. Driver 修正记录（也属于验证结论）

1. pre-plan 调用 `policy_scope_reason` 会消耗 swap-in 首基线（返回 0）
   窗口，使 begin() 看到生产路径看不到的 1-2 s 换入量 → 已移到
   begin() 之后。
2. cgroup v2 memory.stat 单位是字节（driver 首版误当页换算，显示
   1387072.0M 这种假数）→ 已修。
3. budget_bytes 在 session_run 内被忽略（按 cgroup 实际 file 页为
   ceiling）——产品代码注释里写明的既有设计，非本次改动。

## 8. 结论

- 六类停止判定在真机工作且拒绝有据：swapping×2、no_target×1。
- 预算门三档读数齐：refuse@12.12% / allow@2.27% / allow@6.98%，
  PSI 一票否决、zram_slots 为持续瓶颈位。
- t13「PSI 高只降不升」「swap-in 即停」「file-first 不碰 anon」三条
  规则全部在真机按设计生效。
- 分批执行路径（run_batch）本轮未走到：条件是 file 候选达水线 +
  swap-in 静止，在本次验证窗口（外部重负载）未出现。这不推翻策略，
  但「全链最后一跳」的真机验证仍缺——留给下一次平静窗口重跑
  `scripts/q18b_realmachine_validate.py`（命令不变，日志自动落
  Q18-B-REALMACHINE-RUN-LOG.md）。
- 全量回归：25 模块 524 tests 全部 OK（skipped=10、expected
  failures=1），本轮 test_balance_exec 未再触发 shutdown-GC 段错误。

### 第四轮（2026-11-30 13:10–13:25，平静窗）

机器第一次满足「平静窗」预条件（启动时 PSI some 3.45、非换入高峰）。策略链完整走完 7 个 scope
enroll（openbot/chromium×3/chrome/hifox/kiro），随后 **refuse stop=no_trigger verdict=idle**——
所有 scope skip reason 均为 candidate（够格但无触发条件），零写入。这是第四种、也是迄今最安静的
拒绝：机器平静到没有值得回收的触发点时，产品选择不动。

settled 观测（t+300，对 t0）：avail +429.05 MiB；30 秒零写对照漂移 +235.10 MiB——
净观测增益须按「+429 − 235」口径读，且本轮零产品写入，增益全部来自系统自身行为。

四轮汇总：swapping×2 / no_target+anon_bound×1 / no_trigger×1 —— 四次拒绝四个不同枚举，
全部是策略自身的判定，run_batch 最后跳至今未真实执行的原因始终一致：**触发条件与安全条件
从未同时满足**。这正是 file-first 契约的设计行为（宁可不动），也是 §9 未达项「真机触发证据」
的现状：守卫侧证据已四次落盘，执行侧证据仍缺一个「有冷页 + 机器平静」同时成立的窗口。
