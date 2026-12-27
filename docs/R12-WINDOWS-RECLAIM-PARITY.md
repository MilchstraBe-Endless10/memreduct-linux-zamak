# R12 — Windows Mem Reduct 3.5.2 效果级研究与 Linux 能力差距

- 日期：2026-12-27
- 上游基准：Henry++ Mem Reduct `v.3.5.2`，commit `2f5c55d15f69a2c88859e036b16c6f4c971e1968`
- 源码取证：`git clone` 上游仓库并 checkout 该 commit（临时目录，未入库）；下文行号均指该 commit 的 `src/main.c` / `src/main.h`
- 范围：只做**效果级**机制研究（哪些动作真正归还物理内存、哪些只是工作集裁剪/缓存释放/写回/压缩/换出），不做 GUI 像素对照
- 说明：`_r_sys_getmemoryinfo` 位于上游外部 `routine` 库（本仓库未 vendor），因此“Windows 侧 used_bytes 的精确公式”标注为**未在本地源码验证**；其余结论均有 `src/main.c` 行号或本机 Linux 实测支撑

## 1. 上游清理动作逐项（`_app_memoryclean`，`src/main.c:291-497`）

| # | 菜单项（`src/main.h:13-20`） | 掩码位 | Windows 调用（行号） | 实际发生的事 | 效果分类 | 默认掩码 / 自动清理 |
|---|---|---|---|---|---|---|
| 1 | Working set | `REDUCT_WORKING_SET 0x01` | `NtSetSystemInformation(SystemMemoryListInformation, MemoryEmptyWorkingSets)`（`:380-389`） | 命令内核清空**所有进程**的工作集：把进程工作集页移到 standby/modified 链表 | **工作集裁剪 → standby**：页仍在物理 RAM，只是从进程工作集变成可复用页；`used` 下降不等于物理 RAM 被释放 | 默认包含；自动清理包含 |
| 2 | System file cache | `REDUCT_SYSTEM_FILE_CACHE 0x02` | `NtSetSystemInformation(SystemFileCacheInformationEx, &sfci)`，`MinimumWorkingSet = MaximumWorkingSet = MAXSIZE_T`（`:391-401`） | 把系统文件缓存上限拉到最大，逼内核丢弃干净文件缓存页 | **缓存释放**：干净文件页被丢弃，属于真实可复用物理内存增加（但重读会变慢） | 默认包含；自动清理包含 |
| 3 | Modified page list* | `REDUCT_MODIFIED_LIST 0x10` | `NtSetSystemInformation(SystemMemoryListInformation, MemoryFlushModifiedList)`（`:403-412`） | 把 modified 链表里的脏页写回 pagefile/磁盘，页转为 standby | **写回**：不是释放；写回本身消耗 I/O，页仍占物理 RAM 直到被复用/清除 | 默认不包含；自动清理默认排除（`REDUCT_MASK_FREEZES`，`:343-344`） |
| 4 | Standby list* | `REDUCT_STANDBY_LIST 0x08` | `NtSetSystemInformation(SystemMemoryListInformation, MemoryPurgeStandbyList)`（`:414-423`） | 清空 standby 链表（干净、已不在任何进程工作集的页） | **真实物理释放**：干净页被丢弃，物理 RAM 归还空闲链表 | 默认不包含；自动清理默认排除（`REDUCT_MASK_FREEZES`） |
| 5 | Standby list (without priority) | `REDUCT_STANDBY_PRIORITY0_LIST 0x04` | `NtSetSystemInformation(SystemMemoryListInformation, MemoryPurgeLowPriorityStandbyList)`（`:425-434`） | 只清优先级 0 的 standby 页 | **真实物理释放**（低优先级部分） | 默认包含；自动清理包含 |
| 6 | Modified file cache | `REDUCT_MODIFIED_FILE_CACHE 0x80` | `_app_flushvolumecache()`（`:436-438`，函数体 `:210-289`）：打开 `MOUNTMGR_DEVICE_NAME`，枚举卷，对每个卷 `NtCreateFile` + `_r_fs_flushfile` | 把各卷的脏文件缓存写回磁盘 | **写回**：不是释放；写回后页变干净，但仍占物理 RAM | 默认包含；自动清理包含 |
| 7 | Registry cache (win8.1+) | `REDUCT_REGISTRY_CACHE 0x40` | `NtSetSystemInformation(SystemRegistryReconciliationInformation, NULL, 0)`（`:440-450`，仅 Win8.1+） | 触发注册表 hive 缓存协调/写回 | **注册表缓存写回/裁剪**：不是通用物理内存释放；Linux 无注册表 | 默认包含；自动清理包含 |
| 8 | Combine memory lists (win10+) | `REDUCT_COMBINE_MEMORY_LISTS 0x20` | `NtSetSystemInformation(SystemCombinePhysicalMemoryInformation, &combine_info_ex, ...)`（`:452-462`，仅 Win10+） | 触发物理页合并（相同内容页去重） | **去重/压缩类**：若存在重复页可减少物理占用；不是通用回收；Linux 对应 KSM 需应用 `MADV_MERGEABLE` opt-in | 默认包含；自动清理包含 |

补充事实：

- **提权前置**：`_app_memoryclean` 开头 `if (!_r_sys_iselevated())`（`:312`），非提权时 `_r_app_runasadmin()` 重启自身；失败则提示无权限并返回。Windows 原版也不是“随便点都能清”。
- **默认掩码**：`REDUCT_MASK_DEFAULT`（`src/main.h:62-63`）= working set + system file cache + standby priority0 + registry cache + combine memory lists + modified file cache；**不含** standby list 与 modified list。
- **自动清理排除**：`IsAllowStandbyListCleanup` 默认 `FALSE`（`:343-344`），自动清理默认去掉 `REDUCT_MASK_FREEZES`（standby list + modified list）。
- **没有进程级 API**：3.5.2 源码中 `EmptyWorkingSet` / `K32EmptyWorkingSet` / `SetProcessWorkingSetSize` / `psapi` 出现 0 次；`SetSystemFileCacheSize` 出现 0 次（见 `docs/CAPABILITY-AUDIT.md` §0 的逐词计数）。Working set 是**系统级**命令，不是逐进程 trim。
- **“释放了多少”的口径**：`_app_getmemoryinfo`（`:171-178`）调用 `_r_sys_getmemoryinfo(mem_info)` 并返回 `mem_info->physical_memory.used_bytes`；清理前后 `reduct_after = (before > after) ? (before - after) : 0`（`:467-476`），再格式化为 `IDS_STATUS_CLEANED`（“Memory was released with %s result.”）。这是一个**物理内存 used 差值**，不是对“真正归还物理页”的直接测量；当动作只是把工作集页移到 standby 时，`used` 会下降但物理 RAM 并未空闲。`_r_sys_getmemoryinfo` 在外部 routine 库，具体字段公式未在本地源码验证。

## 2. 效果级结论：哪些是“真实归还”，哪些不是

| 类别 | Windows 动作 | 物理 RAM 是否真的减少 | 代价 / 风险 |
|---|---|---|---|
| 真实归还（干净页丢弃） | Standby list purge、Standby priority0 purge、System file cache trim | **是**（干净页被丢弃，物理页回到空闲链表） | 重读变慢（磁盘 I/O）；system file cache 可能影响系统性能 |
| 工作集裁剪（不是归还） | Working set（`MemoryEmptyWorkingSets`） | **否**：页移到 standby/modified，仍占物理 RAM；只是变成可复用 | 进程再次访问时软缺页；`used` 数字下降但物理占用未降 |
| 写回（不是归还） | Modified page list flush、Modified file cache flush、Registry cache | **否**：脏页写回磁盘后变干净/standby，仍占物理 RAM | 磁盘 I/O、延迟；pagefile 写入 |
| 去重/压缩类 | Combine memory lists | **可能**：仅当存在相同内容页时减少物理占用 | 合并/扫描开销；不是通用回收 |
| 换出（Windows 侧） | 系统内存压力下的 pagefile 换出（不是 Mem Reduct 直接调用） | **是**（页写到 pagefile，物理页释放） | 换入延迟；Mem Reduct 3.5.2 没有直接调用 pagefile 换出的动作 |

**结论**：Windows Mem Reduct 3.5.2 的“一键清理”里，真正直接归还物理 RAM 的主要是 **standby list purge + system file cache trim + combine memory lists（条件性）**；最显眼的 Working set 动作是**工作集裁剪到 standby**，不是物理释放。它的“released”数字是 `used_bytes` 前后差，不能直接当作“物理 RAM 净归还”。

## 3. Linux 对应机制与能力差距

| Windows 动作 | Linux 最接近的机制 | 本仓库状态 | 差距 / 说明 |
|---|---|---|---|
| Working set（系统级清空所有进程工作集） | 无系统级等价接口。逐进程 `process_madvise(MADV_PAGEOUT)`（需 `CAP_SYS_NICE`）或 per-scope `memory.reclaim` | PAGEOUT（M1）已实现但默认关闭；R8-R7 实测净收益 FAILED、切回延迟 +196 ms；per-scope `memory.reclaim` 已实现 | Linux 没有“一键清空所有进程工作集”的接口；跨进程 PAGEOUT 需特权 helper + 授权；R12 不重复 PAGEOUT 实验 |
| System file cache | 全局 `/proc/sys/vm/drop_caches=1`（root helper，M0）或 per-scope `memory.reclaim swappiness=0`（file-first） | 已实现；R11 真机 M0 与 file-first 均 VERIFIED | 语义不同：drop_caches 是全机所有干净缓存，不是“系统文件缓存上限”；file-first 只作用于选定 scope |
| Standby list purge | 全局 `drop_caches=1`（M0）或 per-scope `memory.reclaim swappiness=0` | 已实现（M0 手动；file-first 默认） | Linux 没有 standby 优先级链表；`drop_caches=1` 清的是 page cache，不是 standby list |
| Standby priority0 purge | 无优先级 standby 概念；`drop_caches=1` 近似 | 无独立机制 | 语义不同，不伪造 |
| Modified page list flush | `sync` / `syncfs` 写回；无“清空 modified 链表”接口 | 未实现（也不应作为“释放”实现） | 写回不是释放；本仓库没有 sync 路径 |
| Modified file cache flush | `sync` / `syncfs` | 未实现 | 同上 |
| Registry cache | Linux 无注册表 | 不适用 | — |
| Combine memory lists | KSM（`/sys/kernel/mm/ksm/run`，需 root 开启 + 应用 `MADV_MERGEABLE` opt-in） | 未实现；本机 `ksm/run=0` | 不能对任意应用外部标记 `MADV_MERGEABLE`；不是通用机制 |
| Pagefile 换出（系统压力） | swap/ZRAM：`memory.reclaim swappiness>0`（R12 新机制）或 `process_madvise(MADV_PAGEOUT)`（M1） | R12 新增 per-scope anon reclaim（默认关闭，opt-in）；M1 默认关闭 | Linux 的 ZRAM 是压缩换出：物理收益 = anon 下降 − ZRAM 实占增长；磁盘 swap 换出是真实物理释放但换入 I/O 更慢 |

## 4. 对 R12 核心目标的含义

1. **Windows 原版也不是“16 GB → 8–9 GB”的保证**：它的默认掩码里包含工作集裁剪与写回，`used` 数字会下降，但其中一部分只是 standby/写回，不是物理归还；真正归还依赖 standby purge / file cache trim / combine。
2. **Linux 的独特机会是匿名页压缩换出**：Windows 的 pagefile 是磁盘换出，Mem Reduct 3.5.2 不直接调用；Linux 的 ZRAM 把冷匿名页压缩进物理 RAM（本机实测压缩比约 3.46:1），净物理收益 = anon 下降 − ZRAM 实占增长。这是 R12 新机制（`native/anon_reclaim.c`）的物理基础。
3. **Linux 的短板**：没有系统级“清空所有进程工作集”接口；跨进程 PAGEOUT 需特权且实测净收益失败；没有 standby 优先级链表；KSM 需应用 opt-in。因此 Linux 版不能宣称与 Windows 3.5.2 功能完全对等，也不能把 `Cached`/`MemFree` 下降宣传为整机净物理释放。
4. **R12 不重复**：不做 GUI 像素对照；不重复 PAGEOUT 失败实验；不把冷页识别（MADV_COLD）当作释放；不把工作集裁剪/写回当作物理归还。
