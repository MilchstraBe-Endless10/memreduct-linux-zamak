# D2 — 内存清理核心：策略对比实验与诊断数据模型

状态：实现完成 + 真机实验两轮（2026-12-12，本机：omarchy 内核 7.2.15，cgroup v2，
用户委托 cgroup，15.4 GiB RAM，zram + 双 swapfile，实验期间机器后台高负载）。
本文档同时是 `scripts/mem_composition.py` 输出的数据模型规范。

安全边界（全部遵守）：实验只发生在 `systemd-run --user` 自建 scope
（`app.slice/d2exp-*.scope`）与自建负载进程上；全部 memory.reclaim 写入
仅限这些 scope；无 root/sudo、无 drop_caches、无 swapoff、无任何用户进程被
触碰；ZRAM/磁盘 swap 只读观测。

## 1. 第一部分：内存构成诊断模块（已实现为代码）

`scripts/mem_composition.py`（只读，纯函数解析 + `snapshot()`）与
`tests/test_mem_composition.py`（fixture 单测，36 项中的 20 项）。

### 1.1 指标清单与语义（不可互换）

| 指标 | 来源 | 单位 | 语义 |
|---|---|---|---|
| MemTotal/MemFree/MemAvailable/Cached | /proc/meminfo | bytes | 整机估计；MemAvailable 是"还能分配多少"的估计，不是可回收堆 |
| Active/Inactive (anon\|file) | /proc/meminfo | bytes | LRU 半区；list 标记 ≠ 冷页承诺 |
| Slab / SReclaimable / SUnreclaim | /proc/meminfo | bytes | 内核对象缓存；SReclaimable 只有全局 drop_caches 能回收（产品拒绝） |
| PageTables | /proc/meminfo | bytes | 内核页表内存；无用户态回收原语 |
| AnonPages / SwapTotal / SwapFree / SwapCached | /proc/meminfo | bytes | 匿名页与 swap 状态 |
| pgactivate/pgdeactivate/pgrefault_*、workingset_*、pswpin/out | /proc/vmstat | pages（解析后同时给 bytes） | refault = 被回收又回到的页 = 回收成本的直接证据 |
| PSI some/full × memory/cpu/io | /proc/pressure/* | %（avg10/60/300）+ µs total | 用户体验信号，不是内存量 |
| zram mm_stat（orig/compr/mem_used_total/compr_ratio） | /sys/block/zram0 | bytes | **zram 上的 swap 仍是物理 RAM**（压缩后）；"压缩比"是成本换算，不是释放量 |
| 磁盘 swap 各设备 | /proc/swaps | bytes | file/partition 与 zram 分开报告，绝不相加 |
| cgroup memory.current / memory.stat（anon/file/inactive_file/active_file/slab/sock/pagetables/kernel/workingset_*/pg*） | cgroup v2 | bytes（页面计数器为 pages） | scope 计费；**回收前后 scope 内差值是唯一诚实的"移动了多少"度量** |

**不可互换警告**（进入每次 JSON 输出的 `semantic_warning` 字段）：
RSS ≠ PSS ≠ memory.current ≠ MemAvailable。RSS 多算共享页；PSS 是单进程；
memory.current 是一个 cgroup 的计费；MemAvailable 是整机估计。禁止相加、
禁止把 MemAvailable 单次上涨说成"已释放物理内存"。

### 1.2 可回收性诊断（数据模型的一部分）

`diagnose_reclaimability(snapshot)` 输出 `d2.diagnosis.v1`：每个成分带
`bytes`、`scale`、`reason`：

- `safe_file_first`：cgroup_inactive_file — 文件优先回收的主目标（注释说明 list 标记只是冷度估计）
- `partial_risk`：cgroup_active_file — 可能正在被使用，回收有 refault 风险
- `cost_not_benefit`：cgroup_anon（swappiness=0 按设计不碰，只能换出）、zram_physical、disk_swap_used
- `not_reclaimable`：cgroup_sock/slab/pagetables/kernel、system_sreclaimable（需全局 drop_caches，产品拒绝）、system_mem_available（是估计不是页堆）

汇总字段：`safely_reclaimable_bytes` / `not_reclaimable_bytes` / `primitive`。
GUI 直接渲染每个成分的"能/不能 + 原因"。

## 2. 第二部分：两个可比策略（均已实现并真机跑通）

- **策略 A — File-first 按应用 scope 回收**：`mr_bal_reclaim_run()`
  （既有后端，未改动），固定 32 MiB 批次、`<bytes> swappiness=0`。
- **策略 B — 压力自适应批次/预算**：新增 `mr_bal_reclaim_run_adaptive()`
  （native/balance_reclaim.c）+ 纯决策核 `mr_pol_adaptive_review()`
  （native/balance_policy.c）。批次从 8 MiB 起步，PSI 较轮次起点上涨
  ≥3pp 即减半（下限 1 MiB，只缩不涨）；停止信号三路：
  ① PSI some 绝对上限（本轮实验 10%），② 单步 workingset_refault_file
  增量超限（32 MiB），③ 单步产出率低于请求的 20%。
  两个文件按项目惯例相互独立，`tests/test_d2_adaptive_policy.py` 的
  CrossConsistencyTest 保证两层判定一致；既有安全门（caps probe、
  swappiness=0 强制、EAGAIN=停止不重试、stop 粘滞）全部保持原语义，
  `tests/test_balance_reclaim.py` 15 项原样通过。

### 2.1 实验设计

`scripts/d2_reclaim_experiment.py`；负载 `tests/d2_loadgen.c`（自建
512 MiB 匿名页 + 自写自读 512 MiB 文件产生 page cache，稳态期每秒重触
匿名页 + 移动窗口重读文件 10%）；前台延迟探针 `tests/d2_latprobe.c`
（scope 外，stat+open+read 4 KiB，5 秒窗口 p50/p99/max）；回收执行走
`tests/d2_strategy_runner.c` → 真实出厂 C 后端（不允许实验代码与产品代码
分叉）。采样：全程 1–2 s，动作窗口 0.5 s；基线 → 请求量 → 内核接受量
（errno/字节数）→ scope anon/file 实际变化 → t+30/60/120 s 留存 → PSI →
refault 增量 → ZRAM mm_stat/磁盘 swap 成本 → 延迟探针 → 负载进程存活
（心跳间隙 ≤10 s）。原始数据：`artifacts/d2-full-run-1/`、
`artifacts/d2-full-run-2/`（compare.json + 每臂 run.json/samples.csv/
runner.txt/loadgen.jsonl/lat.jsonl；artifacts/ 按仓库惯例不入库）。

## 3. 关键数字（full-run-2，2026-12-12 12:47–12:55）

| | control | A（file-first 32 MiB 批） | B（自适应 8→1 MiB 批） |
|---|---|---|---|
| 基线 PSI mem some avg10 | 0.45% | 0.29% | 4.19% |
| 请求 / 内核接受 | — | 256 MiB / **256 MiB（8 批全收）** | 216 MiB / **208 MiB（26 批收，第 27 批 EAGAIN）** |
| 回收耗时 | — | 8 ms | 18 ms |
| scope file 计费变化 | 423.7 MiB → 465.1 MiB（自涨，无回收） | 487.1 MiB（runner 观测 file_before）→ 瞬时归零，**anon 全程不动** | 222.2 MiB → 4096 bytes（**清空**，anon 全程不动） |
| 留存 t+30/60/120 | 528/472/488 MiB（live working set 自己回填） | 467.9/466.5/385.3 MiB（30 s 内回填殆尽） | 498/118.7/23.4 MiB（回填后被机器背景压力清掉） |
| refault_file 增量 t+120 | +140,624 页（≈537 MiB，机器自身 churn） | +168,383 页（比对照多 ≈106 MiB） | +408,949 页（含机器背景 PSI 升至 21.3% 的时段，无法全归因本动作） |
| 前台延迟 p50/p99（µs） | 1447/3083（动作窗）/ 2950（post） | post 3052（与对照无差） | post 3153（与对照无差） |
| 负载进程存活 | max gap 1.1 s ✓ | 1.4 s ✓ | 8.1 s ✓（均 ≤10 s 限制） |
| ZRAM/磁盘 swap | 全程只读采样（samples.csv），三臂 anon 未被策略触碰，无强制换出 | | |

full-run-1（12:38 起）为重复验证：A 臂请求 128 MiB/接受 96 MiB、
B 臂请求 104/96 MiB，结论同向；其中 A 臂基线 PSI 20.13% 且负载进程出现
14.2 s 心跳间隙 —— 该间隙发生在动作窗口之外（回收仅 8 ms），归因于机器
背景压力（对照臂同窗也有 8.8 s 间隙），但该轮仍完整保留作为"高背景压力
下不启动回收"的反例证据。

## 4. 策略结论（区分瞬时回收 / 持续留存 / 用户体验收益）

1. **瞬时回收**：两条策略都真实发生且极快（8–18 ms），内核按 swappiness=0
   只动 file 计费，**anon 一页未动**（设计承诺在真机复核成立）。注意内核
   存在超收：请求 256 MiB 时把 scope 的 file LRU 全部清掉（487→0 MiB），
   产品文案必须说"请求上限"而非"精确释放量"。
2. **持续留存**：≈0。负载的文件页是活跃 working set（移动窗口重读），
   30 s 内回填殆尽；对照臂自己也在 ±10% 漂移。这直接证明：对"还活着"
   的 cache，回收不是释放，是强制 refault（A 臂 refault 增量比对照高
   ≈106 MiB）。
3. **用户体验收益**：在本机当时的负载下不可测 —— 前台探针三臂全持平
   （p99 ≈3 ms 量级，探针的热文件不在被回收 scope 内，且 scope 级回收
   8–18 ms 本身不构成可感延迟）。与 Q17 结论一致：忙机上净收益为负或零。
4. **胜出条件**：**A 胜在效率与可控性**（每字节成本最低、8 批打满预算；
   B 用 27 批才达到同量且无额外收益）。**B 的三信号停止机制在单测中全部
   触发正确、真机未触发是因为 scope 级回收本身 PSI 成本 <1pp**（与
   2026-11-26 实测 +0.7pp/32 MiB 批一致）。产品化建议：以 A 为主路径，
   B 的 PSI/refault/产出率三信号作为 A 的执行期守卫合入（而非独立策略）；
   对活跃 working set 不建议回收（refault 证据明确），产品应只对
   inactive_file 占比高的 scope 提供"冷缓存回收"并如实标注瞬时/留存/收益
   三个数字。

## 5. 数据模型摘要（GUI 消费）

- `d2.composition.v1`（snapshot）：meminfo/vmstat/psi_*/swap_devices/zram
  /cgroup{memory_current,memory_stat,memory_events,memory_pressure} +
  `page_size` + `semantic_warning` + `warnings[]`（缺失文件记 null 加
  warning，不用 0 冒充测量）。
- `d2.diagnosis.v1`：components[]（component/bytes/scale/reason）+
  safely_reclaimable_bytes + not_reclaimable_bytes + primitive。
- `d2.experiment.v1`（每臂 run.json）：baseline/runner（requested/
  accepted/stop/duration_ms/file_before/moved/refault 各项含 readable
  标志）/post_action/deltas{file_moved_bytes,anon_moved_bytes,
  refault_file_pages}/retention{t+30s,t+60s,t+120s}/latency_proxy
  {baseline,action,post 的 p50/p99}/load_liveness{max_gap_ms,...}。
- `d2.compare.v1`：runs[] 汇总。

## 6. 未完成 / 后续

- 策略 B 的三信号守卫尚未接回 GUI 执行链（balance_exec.c 不在本轮文件域）；
  接线时直接调用 `mr_bal_reclaim_run_adaptive` 或按 §4 建议合入 A 的执行期。
- 前台延迟探针目前只覆盖 scope 外热文件读；真实前台应用（浏览器等）的
  响应延迟需要单独授权的实验。
- 机器背景压力造成的臂间基线差（0.29%–20.13%）无法完全消除；两轮数据
  同向，但如需发表级结论应在空闲时段重复。
