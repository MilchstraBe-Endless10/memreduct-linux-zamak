# R8 工作集回收能力地图：七类可回收资源 × Linux 真实机制

> 基础：`docs/CAPABILITY-AUDIT.md`（Windows 3.5.2 逐项审计）、`docs/R7-WINDOWS-MATRIX.md`。
> 本文只做 R8 的「能力地图 + 冷热判断研究」，全部结论以 `文件:行` 或本机实测为证；
> 实测机器：Omarchy，内核 `7.2.15-1-omarchy`，zram + 双磁盘 swapfile（2026-12-15 采样）。
> 状态枚举沿用 R7：已实现 / 部分实现 / 未实现 / Linux 无等价 / 需要额外权限。

---

## 1. B1 能力地图：七类可回收资源

### 1.1 总表

| # | 资源类 | Linux 真实机制 | 本仓库状态 | 权限 | 证据 |
|---|---|---|---|---|---|
| 1 | 文件缓存回收（含干净文件页） | cgroup v2 `memory.reclaim`（scope 级，带 `swappiness=0` 只动文件页）；全局 `/proc/sys/vm/drop_caches`（全机、root、粗粒度） | 已实现：均衡清理（balance_exec 写 `<scope>/memory.reclaim`）、深清理 S1-S4；drop_caches 只在 root helper（页缓存 gate 关闭） | 无（scope 级）/ root（全局） | `native/balance_exec.c:92,176-190`；`native/memreduct_helper.c:32`；CAPABILITY-AUDIT §3.3 |
| 2 | 冷文件映射页（MADV_COLD） | `process_madvise(MADV_COLD)`：清 accessed 位、把页移入 inactive LRU，**不换出**。本机实测：96 MiB 进程映射 MADV_COLD 后 RSS 不变、Swap 不变（§3.4） | 已实现（代码路径完整）：`crossproc_advise.c` 支持 `MR_CROSSPROC_ADVICE_COLD`，scalar 桥 `mr_crossproc_advise()` 默认用 COLD（最不破坏语义） | 跨进程需 CAP_SYS_NICE（helper）；自进程无特权 | `native/crossproc_advise.c:114-121,178`；本机实测 §3.4 |
| 3 | 进程冷匿名页（process_madvise MADV_PAGEOUT） | `process_madvise(MADV_PAGEOUT)`：内核把匿名页压入 swap（本机=zram 优先）。**无系统级"清全部进程工作集"接口** | 已实现（完整链路 + 生产 gate 已实测编译进 m1-opt-in-candidate profile；默认生产构建仍是 default gate=0） | 跨进程必须 CAP_SYS_NICE —— 本机实测非特权跨进程 EPERM（§3.2）；自进程无特权 | `native/workingset_helper.c`（run 循环）；本机实测 §3.2/§3.4 |
| 4 | 可回收 slab（SReclaimable，本机 616 MiB） | **无用户态可寻址的"只回收 slab 对象"接口**。唯一通道：`drop_caches=2/3`（root、全机、不分对象）或 `memory.reclaim`（cgroup 级，slab 与文件页同批，不能单选 slab） | 部分实现：capacity_ledger 把 `SReclaimable × 50%` 计入预算上限（`slab_safe_bytes`），但执行只能落到 cgroup `memory.reclaim` 的混合回收，不承诺动用多少 slab。**无独立等价机制，执行口径必须如实标注** | root（drop_caches）/ 无（cgroup 级混合） | `native/capacity_ledger.c`（slab_reclaim_fraction）；内核文档无 slab 专用接口 |
| 5 | ZRAM 实际物理占用（压缩池） | 池大小 = `mm_stat` 列 3（mem_used_total，本机 1.95 GiB）；"回收"的只有**压缩节省的物理字节**：池缩小=换入。没有"把池里数据再压缩"的接口 | 已实现（只读核算）：capacity_ledger 的 `zram_room_bytes` / `zram_net_gain_bytes` 把 ZRAM 记为**过去回收的回执**，永不计入可释放量 | 只读无特权 | `native/capacity_ledger.c`（mr_cap_swapped_receipt_bytes、zram_net_gain） |
| 6 | 已换出内存（磁盘 swap 33.9 GiB + zram 6.5 GiB 逻辑） | **不是可释放的 RAM**——早已不在物理内存里。换回（pswpin）反而消耗 I/O 与页面失效率 | 已实现（诚实核算）：`mr_cap_swapped_receipt_bytes()` 单独披露，预算分母永不包含它 | 只读无特权 | `native/capacity_ledger.h`（"receipt of past reclaim, never a reclaim target"）；本机账本 §4 |
| 7 | 当前不可安全回收的工作集 | Linux 没有系统工作集对象，也没有"查询哪些页是热工作集"的用户接口（见 §2）。唯一诚实做法：保守分数 + PSI/缺页实测护栏 | 已实现（保守评估）：`anon_cold_bytes = Inactive(anon) × 25%`（上限口径，不是承诺）；执行时四道压力门 + 30/60s settled 观测 | 只读无特权 | `native/capacity_ledger.c`（anon_cold_fraction=2500）；`native/workingset_helper.c`（gates 1-4） |

### 1.2 对照 Windows 3.5.2 的三档 Working Set / Standby（结论，不重复审计）

| Windows 3.5.2 概念 | Windows 机制 | Linux 等价 | 结论 |
|---|---|---|---|
| Working set（菜单 "Working set"，系统级） | `NtSetSystemInformation(MemoryEmptyWorkingSets)`：命令内核清空**所有进程**的工作集 | Linux 无系统工作集对象、无批量清空接口。逐进程 `process_madvise` 是唯一近似，但每次要身份核验+授权，不能一键全机 | **无等价**（R7 已判定，本轮实测再次确认内核权限模型） |
| System Working Set（只读统计组） | `mem_info.system_cache` | Linux 无此指标（GUI 三格已标 "Not available on Linux"） | **无等价**（维持原判定，不伪造） |
| Standby List | `MemoryPurgeStandbyList` | 最接近 = page cache / 干净文件页（`memory.reclaim`、`drop_caches=1`）；语义不同（无优先级链表） | 已有近似实现（scope 级），语义差异如实标注 |
| 进程 Working Set（无独立菜单项，但任务管理器可 trim） | `SetProcessWorkingSetSize` / `EmptyWorkingSet`（进程级） | `process_madvise(MADV_PAGEOUT)`：内核支持完整，权限收敛在 CAP_SYS_NICE | **有内核支持、受权限限制**（本轮已修通整条链路） |

---

## 2. B3 冷热判断研究（同类文献 + 本机实测）

### 2.1 各机制逐项

| 机制 | 本机现状 | 非特权只读可用？ | 结论 |
|---|---|---|---|
| MGLR（多代 LRU） | `/sys/kernel/mm/lru_gen` 存在（目录），`enabled` 文件在、`min_ttl_ms=1000`；`CONFIG_LRU_GEN=y`、`CONFIG_LRU_GEN_ENABLED=y` | sysfs 只有 `enabled`/`min_ttl_ms` 两个标量，**没有世代/年龄读数**。逐代年龄在内核 debug 文件系统（`lru_gen`），root-only 且是测试接口，本项目纪律禁止触碰（`native/workingset_helper.c` `mr_workingset_mglru_probe`） | MGLR 已启用，但**无只读年龄通道** → 探针必须如实报 `MR_WS_MGLRU_UNREADABLE`。本轮修复：探针原来查 `/sys/kernel/mm/mglru`（不存在的路径名），已改为 `/sys/kernel/mm/lru_gen`（tests 同步） |
| workingset / refault | `/proc/vmstat` 暴露 `workingset_refault`（节点聚合）；`pgrefault` 同源 | 是（vmstat 全局，非特权） | 已实现（R7 diagnostics 的 refault 速率）。全局口径，不能归因到单进程 |
| 页访问年龄 | `/proc/<pid>/pagemap`：4.0+ 无特权隐藏 PFN，且**不含 accessed 位**；`page_idle` bitmap root-only（0400）；`smaps` 的 `Referenced:` 是每 VMA 聚合标志，粒度粗、读后复位 | pagemap 无年龄；Referenced 可读但粗 | **无可用的非特权逐页年龄**。唯一诚实信号：smaps 每 VMA 的 `Referenced` + `Private_Dirty`（候选评估已用，见 §2.2）。**禁止把 inactive_file 或低 CPU 当冷页保证**（沿 R7 纪律） |
| MADV_COLD vs MADV_PAGEOUT | 本机实测（自建 96 MiB 测试进程，§3.4）：COLD 后 RSS 99,344→99,344 KiB（不动）；PAGEOUT 后 RSS →1,040 KiB、Swap 0→98,304 KiB | 自进程无特权；跨进程同 PAGEOUT 权限 | 语义差实测确认：COLD=降级不换出，PAGEOUT=实际压入 swap。GUI 文案必须区分两者 |
| cgroup 局部压力 | `memory.pressure`（cgroup v2，leaf scope）可非特权读 | 是（自己的 scope） | R7 balance 桥已用局部 PSI 守卫 |
| 进程映射属性 | `/proc/<pid>/smaps`：每 VMA `Rss/Referenced/Anonymous/Private_Clean/Private_Dirty` | 是（PTRACE_MODE_READ 内，即自己的进程） | 已实现（crossproc_smaps.h，见 §2.2） |

### 2.2 分类结论

| 类别 | 机制 | 状态 |
|---|---|---|
| **外部进程可安全用（非特权只读评估）** | `/proc/<pid>/{maps,smaps}` 属性评估：eligible 过滤（r + private + 非 `[...]` 特名，`[anon:<label>]` 算私有匿名）、`private_resident_bytes` 每进程上界、身份指纹（PID/start_time/uid/exe SHA-256/cmdline/cgroup） | **已实现**：`native/crossproc_smaps.h` + `native/crossproc_candidates.c`（`mr_cand_scan`，32 项上限）；本轮修复 MGLR 探针路径使 MGLR 状态如实上报 |
| **需应用配合** | 自进程 `madvise(MADV_COLD/PAGEOUT)`（"释放本程序内存"菜单项）；应用可自管 `MADV_DONTNEED` 等 | 已实现：`native/self_reclaim.c` |
| **需额外权限** | 跨进程 `process_madvise`（CAP_SYS_NICE，本机实测 EPERM 证实，§3.2）；`drop_caches`（root helper，gate 关）；`page_idle` 年龄（root）；MGLR 逐代年龄（root debugfs，纪律禁用） | 跨进程链路已修通：workingset helper（pkexec 每次交互授权 + TOCTOU 五步 + 四压力门），**默认生产构建 gate=0，仅 m1-opt-in-candidate / m0+m1 profile 编入** |

### 2.3 已实现的非特权只读候选评估（本轮核定）

- mmap 属性：`mr_xproc_smaps_scan` 解析每 VMA `Private_Clean/Private_Dirty` → `private_resident_bytes` 求和，作为 PAGEOUT 预算上界；eligibility 与特权 helper 用同一过滤器（`crossproc_smaps.h` 头注释）。
- MGLR 年龄只读采样：**内核不提供非特权通道**（§2.1 第一行）。探针在本轮修复后如实报 `UNREADABLE`（lru_gen 存在但 sysfs 无年龄读数）。这是"没有等价机制"的诚实结论，不做伪采样。
- 冷页保证红线：候选列表只提供"私有驻留上界"，从不宣称其中多少是冷的；冷度证据只有执行后的实测（Swap 增量、refault、settled RSS）。

---

## 3. B2 链路逐环状态（生产构建链）

### 3.1 逐环核对

| 环节 | 状态 | 证据 |
|---|---|---|
| 编译期 gate | 通。zam.toml 默认四个 gate 全 0；`scripts/ci/build-production-crossproc-gui.sh` 按 profile 换 TU。**本轮实测 m1-opt-in-candidate**：`mr_production_clean_enabled=0`、`mr_xproc_capability_enabled=1`、`mr_crossproc_advise_enabled=1`、`mr_workingset_gui_enabled=1`，反汇编核验 PASS | artifacts/r8-crossproc/gate-disassembly.txt；产物 SHA-256 GUI `8faaf247f145a489…82101`，helper `fcea49958e9872d5…f0a224` |
| 运行期授权 | 通。写路径双 gate：TU gate（上）+ `mr_crossproc_arm_approval()`（arm 一次性消费，`crossproc_advise.c:mr_crossproc_advise_run`）；helper 路径每 run pkexec 交互授权（`mr_wsbr_start` → posix_spawn pkexec，字面 argv） | `native/crossproc_advise.c`；`native/workingset_bridge.c` |
| 目标身份确认 | 通。选定时 `mr_wsbr_snapshot_select` 钉住 PID/start_time/uid/exe SHA-256/mapping FNV 摘要；启动时重推导比对；helper 侧再五步复核（pidfd→start_time→uid→exe digest→maps digest），任何不一致 fail-closed | `native/workingset_bridge.c`（selection snapshot）；`native/workingset_helper.c`（toctou_verify） |
| 内存区域选择 | 通。eligible = 可读 + private（非 shared）+ 非 `[vdso]/[vvar]/[stack]` 特名（`[anon:<label>]` 计入，属真实私有匿名）；M1 线特权 helper 另有 pagemap bit 56 逐页独占校验；Q18-C helper 按批（64 MiB/批）推进整个 eligible 集合 | `native/crossproc_smaps.h:36`；`native/crossproc_helper.c:1180`；`native/workingset_helper.c`（batch loop） |
| 内核能力支持 | 通。`__NR_process_madvise=440` 可用；**本机实测：非特权跨进程调用返回 EPERM（error_code=1）**，即 CAP_SYS_NICE 是必需权限环——这正是 pkexec helper 存在的原因。zram near-full 检查（mm_stat orig/disksize ≥90%）实测不触发（当前 70%） | §3.2 实测；`native/workingset_helper.c`（evaluate_pressure_gates） |
| Swap/ZRAM 容量检查 | 通。四道门：G1 zram orig/disksize≥90%；G2 磁盘 swap-in 增长（helper 自己测基线差）；G3 PSI some avg300>10%；G4 MemAvailable 底线（reserve_bytes+本批）。capacity_ledger 本轮新增两个 R8 拒绝条件（§4） | `native/workingset_helper.c:826-851`；`native/capacity_ledger.c` |
| 实际执行结果回读 | 通。reply 固定结构：requested/advised/accepted 分离（内核接受的长度≠释放承诺）、batches ok/rej/att、MemAvailable 前后、PSI 前后、pressure reason；GUI 侧分类 126/127 授权取消等 | `native/workingset_helper.h`（reply）；`native/workingset_bridge.c`（wsbr_classify_reply） |
| 取消与错误处理 | 通。`mr_wsbr_cancel` SIGTERM；errno 分类 EPERM/EACCES→no_permission、ESRCH/EBADF→target_gone、EINVAL→bad_request、ENOSYS→unavailable；部分覆盖报 PARTIAL 不重试 | `native/crossproc_advise.c`（classify_errno）；`native/workingset_bridge.c`（cancel） |

### 3.2 本机实测：非特权跨进程 EPERM（内核权限环证据）

自建 96 MiB 测试进程（fork + touch + 校验和），未装 hook 的 helper 核（`mr_workingset_run`，
真实 /proc、真实 syscall）对它执行：

```
PHASE1 rc=10(MR_WS_IO_ERROR) status=10 error_code=1(EPERM)
       advised=0 accepted=0 batches(ok/rej/att)=0/1/1 pressure=0
```

含义：TOCTOU 五步全部通过（身份核验链完好），第一个 `process_madvise(pidfd, …, MADV_PAGEOUT)`
被内核以 EPERM 拒绝——非特权调用者**没有** CAP_SYS_NICE。结论与 man 2 process_madvise 一致。
生产化要求不变：helper 必须经 pkexec 以 root（CAP_SYS_NICE）运行，授权方案见 §5。

### 3.3 修复清单（本轮真实改动）

| # | 修复 | 文件 | 理由 |
|---|---|---|---|
| 1 | MGLR 探针路径 `kernel/mm/mglru` → `kernel/mm/lru_gen`（本机实测 lru_gen 目录存在且 MGLR enabled）；注释同步。修复前探针把"路径名写错"误报成"MGLR 不支持" | `native/workingset_helper.c`（mr_workingset_mglru_probe）、`native/workingset_helper.h`、`tests/test_workingset_helper.py` | B3：MGLR 状态必须如实上报（enabled ≠ 有年龄通道，如实报 UNREADABLE） |
| 2 | capacity_ledger 增补 `zram_max_used`（mm_stat 列 5）+ 两个 R8 拒绝条件（§4）；append-only ABI | `native/capacity_ledger.{c,h}`、`tests/test_capacity_ledger.py`（+6 测试，3 处既有用例按新语义修正） | B4 |

### 3.4 B5 隔离实验（自建测试进程端到端，未动任何用户应用）

设置：fork 子进程 → mmap 96 MiB 匿名私有 → 全页 touch → 校验和 → 按父进程指令自执行
`madvise(MADV_COLD)` / `madvise(MADV_PAGEOUT)`（与 helper 发出的同一条 MADV_PAGEOUT，无特权路径）
→ 重读全页（强制换入）→ 复核校验和。父进程采样 smaps_rollup、/proc/swaps、mm_stat、/proc/vmstat。

| 阶段 | 结果 |
|---|---|
| MADV_COLD | RSS 99,344→99,344 KiB，Swap 0→0 —— COLD 只降级不换出（语义证据） |
| MADV_PAGEOUT | RSS 99,344→**1,040 KiB**（-98,304 KiB = 96 MiB 整）；smaps Swap 0→**98,304 KiB**（24,576 页全换出）；zram swap used 12,499,456→12,598,528 KiB（**+99,072 KiB**）；mm_stat.orig 窗口内 +10,152,432 B（系统级并发换入换出抵消，见 §4 注）；pswpout 窗口 +25,397 页（≈99.2 MiB） |
| 数据完整性 | 换入后校验和一致：integrity_ok=1，子进程退出码 0 |
| 回切行为 | 校验和重读触发换入：pswpin +25,041 页（≈97.8 MiB 回 RAM），数据零损坏 |

结论：MADV_PAGEOUT 端到端机制、ZRAM 增量记账、数据完整性、回切全部真实验证通过；
跨进程权限环（EPERM）单独证实（§3.2）。系统级计数器是多租户口径（本机 PSI some 7-17%，
桌面同时在换页），单进程归因以 smaps_rollup Swap 增量为准。

---

## 4. B4 本机 ZRAM 成本账本（2026-12-15 实测快照）

### 4.1 现状

| 来源 | 数值 |
|---|---|
| `/proc/swaps` | `/swap/swapfile` file 15.44 GiB 用 5.13 GiB（33.2%）；`/dev/zram0` 15.44 GiB 用 7.49 GiB（48.2% 槽位，priority 100）；`/swap/swapfile2` file 32 GiB 用 28.77 GiB（**89.9%**） |
| `mm_stat` | orig 6,493,164 KiB / compr 1,959,928 KiB / mem_used 1,999,068 KiB / mem_used_max 6,386,140 KiB；disksize 15,440.4 MiB |
| 压缩比 | orig/mem_used = **3.32:1**（每 100 MiB 逻辑数据占 30.1 MiB 物理池） |
| meminfo | MemTotal 15.82 GiB、MemAvailable 2.20 GiB、AnonPages 6.31 GiB（常驻）、SwapTotal 62.9 GiB、SwapFree 21.5 GiB、SReclaimable 616 MiB |
| MGLR | enabled，min_ttl_ms=1000 |

### 4.2 换出 100 MiB 候选匿名页的真实账本

| 项 | 数值 | 说明 |
|---|---|---|
| 物理 RAM 立即收益 | ≈100 MiB | 常驻页换出，RSS 等量下降（B5 实测 96 MiB→1.0 MiB） |
| ZRAM 池物理增量 | ≈+30 MiB（3.32:1） | 压缩后仍占 RAM 池；净物理收益 ≈70 MiB，不是 100 MiB |
| 槽位消耗 | 100 MiB 逻辑槽位 | zram 槽位 48.2%，headroom 充足 |
| 磁盘换页代价 | 有磁盘 swap 且已重度使用 | swapfile2 89.9% 满。zram 优先（priority 100）；zram 满后新换出落磁盘（机械/SSD 延迟量级差 10²-10⁴×） |
| 缺页/回切延迟 | pswpin 现场实测 ≈97.8 MiB 回切成功 | 被换出页再次访问时按页 4 KiB 缺页回切；工作集误判会表现为应用卡顿，PSI/缺页率守卫只能止损不能消除 |
| 已换出内存 | 33.9 GiB（磁盘）+ 6.5 GiB（zram 逻辑）**不得重复计入**可释放 RAM | `mr_cap_swapped_receipt_bytes()` 单列 |

### 4.3 拒绝条件（已写进 capacity_ledger / 评估路径，append-only ABI）

| 条件 | 阈值 | 行为 | 证据 |
|---|---|---|---|
| ZRAM 池高水位接近耗尽 | `mm_stat` 列 5（mem_used_max）/ disksize ≥ 90% | 匿名（高级回收）预算拒绝：`MR_CAP_BN_ZRAM_HIGH_WATER`，`gate_anon=1`（文件页回收不动 swap，保留） | `native/capacity_ledger.c`（本轮）；helper G1 同线（orig/disksize≥90%） |
| 磁盘 swap 风险高 | 任一非 zram swap 设备 used/size ≥ 95% | 同上：`MR_CAP_BN_DISK_SWAP_NEAR_FULL`，匿名预算拒绝 | `native/capacity_ledger.c`（本轮） |
| 运行期磁盘 swap 活跃 | helper 自测 pswpin 基线增长 | 中止并报 `MR_WS_PRESSURE_DISK_SWAP_ACTIVE`（已有，未改动） | `native/workingset_helper.c` G2 |
| 整机 PSI 硬停止线 | some avg300 > 10% | `MR_WS_PRESSURE_PSI_HIGH`（已有，未改动，不放宽） | `native/workingset_helper.c` G3 |
| MemAvailable 底线 | < reserve_bytes + 本批 | `MR_WS_PRESSURE_MEMAVAIL_FLOOR`（已有） | `native/workingset_helper.c` G4 |

本机当前判定：high-water 6,386,140/15,440,352 KiB = **41.4%**（<90%）、磁盘 swap 最满 89.9%（<95%）
→ 高级回收当前**未被**拒绝条件挡住，但 swapfile2 的 89.9% 说明全机内存压力真实存在；
memory.high 脉冲路径维持死代码状态（无调用者），压力保护零规避。

注：mm_stat.orig 窗口增量（B5 实验期间 +10.1 MiB）远小于窗口总换出（≈99 MiB），
说明桌面负载同时在从 zram 换入——池是流动的，单窗口增量不能归因单次回收，
这就是容量账本用"回执+高水位"而不用瞬时差值的原因。

---

## 5. 特权授权方案（真实跨进程回收需要的批准项，未执行、未安装）

| 项 | 内容 |
|---|---|
| 测试目标 | 自建临时进程（fork + 96 MiB touch + 校验和循环），UID 1000，专属 `app-*.scope`，运行结束后即退 |
| 身份 | PID + start_time + UID + exe SHA-256 + mapping FNV 摘要五元组，选定时与 helper 内各核验一次 |
| 区域 | 仅该子进程 eligible 私有映射（r + private + 非特名），PAGEOUT 批 ≤64 MiB/批、≤64 批、单次 ≤1 GiB 硬顶 |
| 预算 | 建议 96 MiB 单次；reserve_bytes=512 MiB MemAvailable 底线 |
| 途径 | 两条任选：(a) 已修通的 m1-opt-in-candidate 生产 GUI + 已安装的 `memreduct-zamak-workingset-helper`（SHA `fcea4995…`）+ Polkit action，用户在系统弹窗认证；(b) 复现 B5 实验，把 helper 二进制经 pkexec 直接对测试 PID 执行（INVOKING_UID=1000） |
| 风险 | 测试进程页被换出后回切延迟（无共享状态、无用户数据）；不触 Swap/ZRAM 配置、不触其他进程 |
| 当前状态 | 未请求、未执行（本机无免密 sudo，pkexec 需用户在桌面弹窗完成认证）。B5 的非特权自页out路径已覆盖机制验证 |

---

## 6. 交付接口（给 D / 给 C）

### 6.1 给 D 的 GUI 接口形状（高级回收入口）

高级回收 = 匿名页 PAGEOUT（跨进程），只经 workingset bridge 暴露，默认构建不可达：

```zam
# 已有 FFI（src/main.zm:315-342，Q18-F），gate 关闭时全部拒绝：
mr_wsbr_enabled() -> i64            # 0=本构建未编入（默认产物）；1=candidate profile
mr_wsbr_preflight() -> i64          # READY / NEED_HELPER / HELPER_PROTOCOL / NEED_PKEXEC
mr_wsbr_snapshot_clear() / _select(pid) -> i64          # 钉住目标五元组
mr_wsbr_snapshot_pid/_start_time/_uid/_mapping_digest() -> i64
mr_wsbr_snapshot_start(max_bytes, max_batches, reserve_bytes) -> i64
                                    # 启动（pkexec 弹窗在系统侧，GUI 不索要口令）
mr_wsbr_poll() -> i64               # RUNNING / ACCEPTED / PARTIAL / *_REFUSED / CANCELLED / …
mr_wsbr_cancel() -> i64
mr_wsbr_result_advised/_accepted_bytes / mem_available_before/_after_kib /
    psi_before/_after_centi / stopped_by_pressure / pressure_reason -> i64
```

展示纪律：入口挂在既有跨进程菜单行（实验标注 + 风险页），结果页区分 requested/advised/
accepted/MemAvailable 差/settled，绝不合并成"释放 N MB"。默认（default）profile 下入口
disabled 且标注"高级回收候选构建未启用"。

### 6.2 给 C 的候选评估接口

```c
/* 非特权只读候选枚举（已实现，32 项上限，app-* scope + 同 UID 过滤）： */
int  mr_cand_scan(struct mr_cand_list *out);
int  mr_cand_at(const struct mr_cand_list *, uint32_t idx, struct mr_cand_entry *);
/* entry: pid/start_time/uid/exe 指纹/cmdline/cgroup/private_resident_bytes(上界口径) */

/* 容量账本（只读 + 纯判定，R8 新增两个拒绝条件）： */
int  mr_cap_ledger_read(const char *root, struct mr_cap_ledger *);
int  mr_cap_budget_query(const struct mr_cap_ledger *, const struct mr_cap_config *,
                         struct mr_cap_budget *);
/* R8 新增: budget.zram_high_water_centi / disk_swap_full_centi;
   bottleneck: MR_CAP_BN_ZRAM_HIGH_WATER(1<<5) / MR_CAP_BN_DISK_SWAP_NEAR_FULL(1<<6)
   ——任一触发 => 匿名(高级回收)预算为 0，文件/slab 预算保留 */

/* MGLR 年龄探针（R8 修复路径后如实报告）： */
int  mr_workingset_mglru_probe(struct mr_workingset_mglru_age *);
/* 本机返回 UNREADABLE：lru_gen 存在但 sysfs 无年龄读数；不得伪造冷度 */
```

---

## 7. 本轮验证记录

- `python3 -m unittest discover -s tests`：基线 978 OK（skip=6, xfail=1）；改动后全量重跑 OK（新增 6 项 capacity_ledger 回归 + mglru 测试修正）。
- `zam check .` / `zam test .` / `zam build .`：build-production-crossproc-gui.sh 内全链 PASS（该脚本 set -e 顺序执行 verify_project、unittest、zam check、zam test、zam-build、gate 反汇编核验）。
- 生产 profile gate 实测：m1-opt-in-candidate，GUI SHA-256 `8faaf247f145a489348a3eae087af09a479c5ec1cd44a6a60650b99e73582101`；helper SHA-256 `fcea49958e9872d5da70b8b7c12226746128c0dea852506116c759f085f0a224`。
- `bash scripts/zam-build.sh`：OK（输出同上 GUI 产物）。
- B5 隔离实验：§3.4；EPERM 内核权限环证据 §3.2。
