# 能力审计：Windows Mem Reduct 3.5.2 vs 本仓库当前实现

状态：能力审计稿。本文件只记录「代码和二进制里实际是什么」，不做产品结论，不代替验收。
审计对象：worktree `/home/arlune_innersea/.codex/worktrees/q16-clean`，分支 `feat/q17-high-pressure-reclaim`，HEAD `95907ee`。
审计时刻：2026-11-26。
上游基准：Henry++ Mem Reduct tag `v.3.5.2` = commit `2f5c55d15f69a2c88859e036b16c6f4c971e1968`。

---

## 0. 先说三件纠正过的事实

任务书里提到的三处措辞，实测与上游源码不符。审计的第一个价值是把这个掰正，否则表会一路错下去。

| 任务书措辞 | 实测 | 证据 |
|---|---|---|
| Windows 用 `SetSystemFileCacheSize` 清系统文件缓存 | 3.5.2 源码里 **`SetSystemFileCacheSize` 出现 0 次**。实际走 `NtSetSystemInformation(SystemFileCacheInformationEx, &sfci, ...)`，并把 `sfci.MinimumWorkingSet` 与 `MaximumWorkingSet` 双双设成 `MAXSIZE_T` | `grep -c SetSystemFileCacheSize memreduct/src/main.c` = 0；`src/main.c:392-401`（注释在 391，`NtSetSystemInformation` 在 397） |
| Windows 用 `EmptyWorkingSet` 清工作集 | 3.5.2 里 **进程级 `EmptyWorkingSet` / `K32EmptyWorkingSet` / `SetProcessWorkingSetSize` / `psapi` 全部出现 0 次**（按词边界计数）。实际发的是系统级命令 `MemoryEmptyWorkingSets`（`SystemMemoryListInformation`），作用是让内核清空全系统所有进程的工作集。注意：朴素 `grep -c EmptyWorkingSet` 会得 2，那是 `MemoryEmptyWorkingSets` 的子串命中，不是进程级 API | `grep -coE '\bEmptyWorkingSet\b' memreduct/src/main.c` = 0；`grep -coE 'MemoryEmptyWorkingSets'` = 2（`:383`、`:388`）；`grep -cE 'psapi\|K32EmptyWorkingSet\|SetProcessWorkingSetSize'` = 0 |
| `SystemWorkingSet` 是一项清理动作 | 3.5.2 里它是**只读统计组**：主窗口第三组的标题 `IDS_GROUP_3 = "System working set"`，数据取 `mem_info.system_cache`；清理菜单里没有对应项 | `src/resource.rc:251`；`src/main.c:729-736`；`src/main.c:2072-2079` 清理子菜单只有 8 项 |

另一处：任务书写「main 分支只有 4 个 native 文件」。实测本地 `main` 有 2 个（`async_privileged.c`、`memreduct_helper.c`），`origin/main` 有 3 个（多一个 `gui_test.c`）。两个数字都不是 4。

---

## 1. 表一：Windows 3.5.2 的八个清理维度

上游事实来源：`src/main.h:47-54` 定义 8 个掩码位；`src/main.h:13-20` 定义 8 个显示名；`src/main.c:2072-2085` 构建清理子菜单与版本门控；`src/main.c:291-497` 是唯一的执行函数 `_app_memoryclean`（8 个动作块在 `:381-462`）。

状态词含义按本文件定义：
- 已实现 = 有真实内核/系统调用可达，且没有被门控挡死
- 仅mock = 只在测试注入路径下有效，产品路径不通
- 未实现 = 代码里没有这条路径
- 不适用 = Linux 无对应概念，不该做

| Windows 能力 | Windows 语义 | Linux 现状 | 本仓库状态 | 证据 |
|---|---|---|---|---|
| Working set（`REDUCT_WORKING_SET=0x01`，菜单 `IDM_CLEAN_WORKINGSET=183`，标题 "Working set"） | 发 `NtSetSystemInformation(SystemMemoryListInformation, MemoryEmptyWorkingSets)`，命令内核把所有进程的工作集页清出。系统级，不是单进程 | Linux 没有「系统工作集」这个对象。等价物只有两条互不相同的东西：进程自清（`madvise(MADV_PAGEOUT)` 自己的映射）和跨进程清（`process_madvise`，需要 `CAP_SYS_NICE`）。内核没有「一键清所有进程工作集」的接口 | 只能近似：已实现「本进程自清」（无特权），跨进程一档仅mock（见下） | Windows：`src/main.c:380-389`。本仓库：`native/self_reclaim.c:100,116`（`syscall(__NR_process_madvise, pidfd, batch, len, MADV_PAGEOUT, 0)`）；`native/crossproc_advise.c:114-121` 的 `mr_crossproc_advise_enabled()`；二进制反汇编恒 0（见 §3） |
| System file cache（`=0x02`，`IDM_CLEAN_SYSTEMFILECACHE=184`，标题 "System file cache"） | 构造 `SYSTEM_FILECACHE_INFORMATION`，min/max 都写 `MAXSIZE_T`，经 `NtSetSystemInformation(SystemFileCacheInformationEx)` 下发。语义是把系统文件缓存的上限拉满，逼内核把干净文件页丢掉 | Linux 侧最接近的是 `cgroup v2 memory.reclaim`（按 cgroup 回收）和全局 `/proc/sys/vm/drop_caches`（全机、粗粒度）。两者都不是「系统文件缓存上限」 | 部分已实现：全局一档真能走通（经 root helper），但它清的是全机所有用户、所有类型的干净缓存，不是 Windows 那个「系统文件缓存」对象；按 cgroup 那一档是另一条路（见 Balanced clean 行） | Windows：`src/main.c:391-401`。本仓库：`native/memreduct_helper.c:32,42-46`（只写 `"1\n"` 到 `/proc/sys/vm/drop_caches`）；`native/balance_exec.c:92,176-190`（写 `<scope>/memory.reclaim`） |
| Modified file cache（`=0x80`，`IDM_CLEAN_MODIFIEDFILECACHE=185`，标题 "Modified file cache"） | 调 `_app_flushvolumecache()`：打开 `MOUNTMGR_DEVICE_NAME`，查挂载点，对各卷发 flush，迫使脏文件缓存写回 | Linux 的 `sync` / `syncfs` 做的是「把脏页写回」，写回本身不释放内存，只是让页变成干净页。语义相近但结果不是「释放」 | 不该实现为「释放」。本项目也没有任何 sync 路径 | Windows：`src/main.c:210-289`（函数体）、`src/main.c:436-438`（调用点）。本仓库：`grep -rn "sync(" native/*.c` 无写回调用 |
| Modified page list（`=0x10`，`IDM_CLEAN_MODIFIEDLIST=186`，标题 "Modified page list*"） | `NtSetSystemInformation(SystemMemoryListInformation, MemoryFlushModifiedList)`，清「已修改页链表」 | Linux 没有这张链表。最接近的是回写队列（dirty/writeback），但没有「把这张链表刷空」的可调用接口 | 不适用 | Windows：`src/main.c:403-412`。本仓库清理菜单第 3 行 `index==2` 落进 `else` 分支，状态文案「该 Windows 清理接口没有已批准的 Linux 等价操作」：`src/main.zm:2786-2788` |
| Standby list（`=0x08`，`IDM_CLEAN_STANDBYLIST=187`，标题 "Standby list*"） | `MemoryPurgeStandbyList`，清备用页链表。带 `*` 表示默认不在自动清理里（见 `REDUCT_MASK_FREEZES`） | Linux 的 page cache / LRU 不是 standby list；`drop_caches` 的 `1` 只丢干净页、`2` 丢可回收 slab、`3` 两者都丢。没有「按优先级备用链表」概念 | 不适用（可近似为 drop_caches，但语义不同） | Windows：`src/main.c:414-423`、`src/main.h:67`（`REDUCT_MASK_FREEZES`）。本仓库菜单第 4 行 `index==3` 同落 `else` |
| Standby list (without priority)（`=0x04`，`IDM_CLEAN_STANDBYLISTPRIORITY0=188`，标题 "Standby list (without priority)"） | `MemoryPurgeLowPriorityStandbyList`，只清优先级 0 的备用页 | Linux 无优先级备用链表 | 不适用 | Windows：`src/main.c:425-434`。本仓库菜单第 5 行 `index==4` 同落 `else` |
| Registry cache（`=0x40`，`IDM_CLEAN_REGISTRYCACHE=189`，标题 "Registry cache (win8.1+)"） | `NtSetSystemInformation(SystemRegistryReconciliationInformation, NULL, 0)`，且只在 Win8.1+ 才执行 | Linux 没有注册表 | 不该实现 | Windows：`src/main.c:440-450`、`src/main.c:2281-2287`（低版本禁用）。本仓库菜单第 7 行 `index==6` 标题直接写「注册表缓存（Windows）」，同落 `else`：`src/main.zm:1654` |
| Combine memory lists（`=0x20`，`IDM_CLEAN_COMBINEMEMORYLISTS=190`，标题 "Combine memory lists (win10+)"） | `NtSetSystemInformation(SystemCombinePhysicalMemoryInformation, &combine_info_ex, ...)`，只在 Win10+ 执行 | Linux 无同名操作 | 不该实现 | Windows：`src/main.c:452-462`。本仓库菜单第 8 行 `index==7` 同落 `else` |

补充两条容易被漏掉的上游事实：

| 项 | 内容 | 证据 |
|---|---|---|
| 权限前置 | `_app_memoryclean` 开头先判 `_r_sys_iselevated()`，非提权就调 `_r_app_runasadmin()` 重启自己；失败则弹「无权限」并 `return`。也就是说 Windows 原版本来就不是「随便点都能清」 | `src/main.c:312-336` |
| 区域勾选子菜单 | 非提权时 `IDM_*_CHK` 八项全部 `_r_menu_enableitem(..., FALSE, FALSE)`；`IDM_REGISTRYCACHE_CHK` 在 <8.1、`IDM_COMBINEMEMORYLISTS_CHK` 在 <10 也禁用 | `src/main.c:2266-2287` |

---

## 2. 表二：Windows 3.5.2 的统计指标

| Windows 指标 | Windows 语义 | Linux 现状 | 本仓库状态 | 证据 |
|---|---|---|---|---|
| Physical memory（`IDS_GROUP_1`，usage/available/total） | `mem_info.physical_memory`，由 `_r_sys_getmemoryinfo` 填。该结构体定义在上游 `routine` 库，本次未拉取 | `/proc/meminfo` 的 `MemTotal` / `MemAvailable`。usage 用 total−available 估算 | 已实现 | Windows：`src/main.c:171-178`、`src/main.c:729-736`、`src/resource.rc:249`。本仓库：`src/memory.zm:47-65`。结构体字段：未查证（上游 routine 库未取） |
| Pagefile（`IDS_GROUP_2`） | `mem_info.page_file` | `SwapTotal` / `SwapFree`。语义不同：Windows pagefile 与 Linux swap 不是一回事，且本机是 zram 不是磁盘 swap | 已实现（标签已改） | Windows：`src/main.c:731-734`。本仓库：`src/main.zm:1913` 标签写成 "Pagefile / Swap" / "交换空间" |
| System working set（`IDS_GROUP_3`） | `mem_info.system_cache` | Linux 没有全系统工作集这个量。`Cached` / `SReclaimable` 是别的对象，不能冒充 | 已实现"明确不可用" | 本仓库：`src/main.zm:1917-1920`，三格都写 "Not available on Linux" / "Linux 无此指标" |

---

## 3. 表三：本仓库二进制与源码的真实能力面

取证方法：对二进制跑 `grep -aoE` 数字符串出现次数，再用 `nm` + `objdump` 反汇编门控函数确认返回值。

### 3.1 字符串出现次数（同一套命令跑全部产物）

| 产物 | `memory.reclaim` | `memory.high` | `process_madvise` | `drop_caches` | `pkexec` |
|---|---|---|---|---|---|
| `build/memreduct_zamak-cff4209…`（最新，11-21 03:59） | 11 | 1 | 2 | 0 | 18 |
| `build/memreduct_zamak-34bb25c…` | 11 | 1 | 2 | 0 | 18 |
| `build/memreduct_zamak-7308910…` | 11 | 1 | 2 | 0 | 18 |
| `build/memreduct_zamak-00752cb…` | 11 | 0 | 2 | 0 | 18 |
| `build/memreduct_zamak-b7c074e…` | 11 | 0 | 2 | 0 | 18 |
| `/usr/bin/memreduct-zamak`（已安装） | 10 | 0 | 2 | 0 | 18 |
| `/usr/libexec/memreduct-zamak-helper`（已安装的 root helper） | 0 | 0 | 0 | 1 | 1 |

两个必须点明的结论：

第一，GUI 二进制里 `drop_caches` 是 0，helper 里才是 1。这说明写 `/proc/sys/vm/drop_caches` 的能力只存在于那个 root helper，GUI 侧只有字符串 `pkexec` 用来拉起它。这与设计意图一致。

第二，`memory.reclaim` 在 GUI 里有 10~11 处，`memory.high` 只有 0~1 处，且那一处来自 `balance_pulse.c`（见 3.3）。

### 3.2 门控函数：全部编译成恒 0

反汇编三个门控函数，全部是 `xor %eax,%eax; ret`（即 return 0）：

| 产物 | `mr_production_clean_enabled` | `mr_xproc_capability_enabled` | `mr_crossproc_advise_enabled` |
|---|---|---|---|
| `build/memreduct_zamak-cff4209…` | `xor eax,eax; ret` | `xor eax,eax; ret` | `xor eax,eax; ret` |
| `/tmp/p2b-art/memreduct-zamak-production` | `xor eax,eax; ret` | `xor eax,eax; ret` | `xor eax,eax; ret` |
| `/tmp/q16-integ-art/memreduct-zamak-production` | `xor eax,eax; ret` | `xor eax,eax; ret` | `xor eax,eax; ret` |
| `/tmp/q17-prod/memreduct-zamak-production` | `xor eax,eax; ret` | `xor eax,eax; ret` | `xor eax,eax; ret` |
| `/usr/bin/memreduct-zamak` | `xor eax,eax; ret` | `xor eax,eax; ret` | `xor eax,eax; ret` |

源码侧对应关系：

- `native/production_clean_gate_default.c`：`int64_t mr_production_clean_enabled(void) { return 0; }`
- `native/production_crossproc_gate_default.c`：`int64_t mr_xproc_capability_enabled(void) { return 0; }`
- `native/crossproc_advise.c:114-121`：`mr_crossproc_advise_enabled()` 在无 `MEMREDUCT_ENABLE_PRODUCTION_ADVISE` 时返回 0

`zam.toml:28` 的 `sources` 列表里装的就是这两个 `_default` 文件，所以任何用仓库自带 manifest 构建出来的二进制，这三条闸门都是死的。

注意一个容易骗人的细节：`scripts/ci/build-production-gui.sh` 只替换 `gui_test.c → gui_runtime_prod.c`、`async_privileged.c → async_privileged_production.c`、`gui_window_ci.c → gui_window_prod.c` 三项，**不替换两个 gate 文件**。所以「production」产物在这三条闸门上和 CI 产物完全一样，都是 0。要打开 `mr_production_clean_enabled` 得用另外两个脚本（`build-production-clean-gui.sh` / `build-production-crossproc-gui.sh`），而本次审计范围内没有它们的产出物可测。

### 3.3 各条清理路径的真实可达性

| 路径 | 源码位置 | 真实可用？ | 判定依据 |
|---|---|---|---|
| 本进程自清（Trim this app's memory） | `native/self_reclaim.c:100,116` → `src/main.zm:2689-2695` | 是，无特权 | 真发 `process_madvise(pidfd, …, MADV_PAGEOUT)`，只动自己的映射。菜单第 0 行不看任何门控：`src/main.zm:1660` 的 `enabled = i == 0 or …` |
| 全局页缓存（Clean page cache — ENTIRE MACHINE） | `native/async_privileged.c:30-45` → `native/memreduct_helper.c:32`；UI 在 `src/main.zm:2696-2706` | 否（当前产物）。门控恒 0，菜单第 1 行永远 disabled | `mr_production_clean_enabled()` = 0；菜单启用条件 `s.clean_simulation or (s.clean_production and …)`，而 `clean_production = not clean_simulation and mr_production_clean_enabled() != 0`（`src/main.zm:3126`）恒 false |
| 深清理阶段 1（全局页缓存） | `src/main.zm:2539-2548` | 否，同一门控 | `if mr_production_clean_enabled() == 1:`（:2539）后面才 `mr_start_reclaim(0)`（:2541） |
| 深清理阶段 2–4（会话 cgroup 文件页 + 压力扫描） | `native/balance_bridge.c:891-1066`（`mr_deep_stage_session` :891、`mr_deep_stage_pressure` :924、`mr_deep_worker` :1069）→ `src/main.zm:2559-2567` | 是，无特权 | 直接写 `<session-root>/memory.reclaim`；S2/S3 带 `swappiness=0` 只动文件页，S4 不带（可能与匿名页一起压进 zram） |
| 均衡清理（Balanced clean） | `native/balance_exec.c:92,176-190` → `src/main.zm:2596-2651,2707-2773` | 是，无特权 | 写 `<scope>/memory.reclaim`，值为 `"<bytes> swappiness=0"`；菜单第 10 行启用条件是 `bal_entry_state(s) == 2`（:1665），而 `src/main.zm:594` 把 gate 硬写 `let gate = 1`（注释说这条路径不依赖页缓存门控） |
| 跨进程回收（Select user app to reclaim） | `native/crossproc_advise.c`（条件编译 stub）→ `src/main.zm:2774-2785` | 否 | `mr_xproc_capability_enabled()` = 0，所以 `xproc_available(s)` 只可能在 `s.xproc_simulation`（测试注入）时为真 |
| `memory.high` 脉冲 | `native/balance_pulse.c:134` `mr_pulse_scope`、`:245` `mr_pulse_run_all` | 否，且没有调用者 | `grep -rn "mr_pulse_scope\|mr_pulse_run_all\|balance_pulse" native/*.c native/*.h src/*.zm` 除定义文件自身外只命中 `balance_pulse.h` 和 `zam.toml:28`。`native/balance_bridge.c` 里 `grep -n pulse` 无输出。这是编译进去但 UI 完全够不着的死代码 |

### 3.4 数字诚实性（这部分是优点，要记）

| 机制 | 做法 | 证据 |
|---|---|---|
| self reclaim 不报「释放 N 字节」 | 头文件明写 `bytes_paged_out` 是内核接受的长度，不是留在外面的量 | `native/self_reclaim.h:8-11` |
| 深清理报「MemAvailable 观测差」而非请求量 | 每阶段独立记 `stage_positive`（`:914`、`:1030`、`:1044`、`:1061`），末值取 `end_avail - baseline_avail`（`:1149-1152`） | `native/balance_bridge.c:765-790`、`:1149-1153` |
| EAGAIN 不当失败 | 内核「少给」记成 `eagain_batches`，不记 error | `native/balance_bridge.c:1019-1032` |
| PSI 守卫 | S4 每批前查 `avg10` 涨幅 > 8 点就停；`pswpout` 速率 > 20000/s 也停 | `native/balance_bridge.c:945-995` |
| 页缓存警告文本不承诺数量 | 「重读变慢；不保证释放量」 | `src/main.zm:1682-1683` |

---

## 4. 表四：UI 现状

### 4.1 主窗口菜单

菜单行数来自 `src/ui_geometry.zm:153-158`：File 5 行、View 5 行、Settings 4 行、Help 3 行。

| 菜单项（target 码） | 上游对应 | 本仓库行为 | 状态 | 证据 |
|---|---|---|---|---|
| Settings…（101） | `IDM_SETTINGS=155` | 打开设置窗口 | 已实现 | `src/main.zm:1544-1545`、`:2652-2653` |
| Balanced clean（103） | 无（本项目新增） | 扫描 cgroup → 纳入合格 scope → 跑 policy 批量写 `memory.reclaim` | 已实现（无特权） | `src/main.zm:1550-1552`、`:2596-2651` |
| Deep clean（104） | 无（本项目新增） | 首次点击只显示范围声明，二次点击执行；S1 被门控挡住，S2-S4 后台线程 | 部分实现（S1 不通） | `src/main.zm:1553-1555`、`:2518-2595` |
| Exit（102） | `IDM_EXIT=156` | `ui.quit()` | 已实现 | `src/main.zm:1558-1559`、`:2654-2656` |
| Always on top（201） | `IDM_ALWAYSONTOP_CHK=157` | 画成禁用态；点击只在状态栏写「此原版设置尚未实现」 | 未实现 | `src/main.zm:1561`（`enabled=false`）、`:2657-2659` |
| Use dark theme（202） | `IDM_USEDARKTHEME=159` | 切换并落盘 | 已实现 | `src/main.zm:1562-1565`、`:2660-2664` → `persist_theme` |
| Confirm memory cleaning start（203） | `IDM_REDUCTCONFIRMATION_CHK=161` | 画成禁用态，勾选状态写死为 `true`（用 disabled 色） | 未实现 | `src/main.zm:1566-1568`、`:2657-2659` |
| Language → English / 简体中文（204 → 601/602） | 动态 locale 子菜单 | 二级菜单，切换并落盘 | 已实现 | `src/main.zm:1571-1573`、`1591-1600`、`:2665-2669`、`:2676-2685` |
| Load on system startup（301） | `IDM_LOADONSTARTUP_CHK=158` | 禁用态 | 未实现 | `src/main.zm:1575`、`:2670-2672` |
| Start minimized（302） | `IDM_STARTMINIMIZED_CHK=160` | 禁用态 | 未实现 | `src/main.zm:1576-1577` |
| Skip UAC prompt warning（303） | `IDM_SKIPUACWARNING_CHK=162` | 禁用态。Linux 不该有这一项（Polkit 不能跳过），保留是为了让差异可见 | 不该实现 | `src/main.zm:1578-1579` |
| Periodically check for updates（304） | `IDM_CHECKUPDATES_CHK=163` | 禁用态，勾选写死 true | 未实现 | `src/main.zm:1580-1582` |
| Website（401） | `IDM_WEBSITE=164` | 禁用态 | 未实现 | `src/main.zm:1584`、`:2673-2675` |
| Check for updates（402） | `IDM_CHECKUPDATES=165` | 禁用态 | 未实现 | `src/main.zm:1586` |
| About（403，F1） | `IDM_ABOUT=166` | 禁用态 | 未实现 | `src/main.zm:1588-1589` |

### 4.2 清理下拉菜单（10 行）

行数常量 `CLEAN_MENU_ROWS = 10`：`src/ui_geometry.zm:193`。启用条件集中在 `src/main.zm:1660-1665`。

| 行 | 名称（简中） | 启用条件 | 点击后真实行为 | 状态 |
|---|---|---|---|---|
| 0 | 释放本程序内存（无需授权） | 恒 true | `mr_self_reclaim()` → `process_madvise(MADV_PAGEOUT)` 只动自己 | 已实现 |
| 1 | 清理页缓存 — 全机、所有用户（需系统授权） | `clean_simulation or (clean_production and 关窗保护就绪)` | 门控恒 0 → 永远禁用。测试模式下走进 mock 阶段机 | 未实现（生产）/ 仅mock（测试） |
| 2 | 已修改页列表 | 恒 false | 落 `else`，状态栏写「该 Windows 清理接口没有已批准的 Linux 等价操作」 | 不适用 |
| 3 | 备用列表 | 恒 false | 同上 | 不适用 |
| 4 | 无优先级备用列表 | 恒 false | 同上 | 不适用 |
| 5 | 已修改文件缓存 | 恒 false | 同上 | 不适用 |
| 6 | 注册表缓存（Windows） | 恒 false | 同上 | 不适用 |
| 7 | 合并内存列表（Windows） | 恒 false | 同上 | 不适用 |
| 8 | 选择用户应用回收（实验） | `xproc_available(s)` = 模拟 或（关窗保护 且 门控=1） | 生产永远禁用（门控恒 0） | 未实现（生产）/ 仅mock（测试） |
| 9 | 均衡清理 — 仅已纳入应用、仅文件页 | `bal_entry_state(s) == 2` | 真写 `memory.reclaim` | 已实现（无特权） |

### 4.3 底部「清理内存」按钮（19 = 按钮体，20 = 下拉箭头）

两者都只做一件事：打开上面那个清理菜单（`src/main.zm:2478-2484`）。按钮本身不直接执行任何清理。这个行为是刻意的，代码注释写明理由：页缓存是全机动作，不能让一个通用按钮替用户做主。

| 元素 | 行为 | 状态 | 证据 |
|---|---|---|---|
| 按钮体（19） | `open_clean_menu(s, "button-body")` | 已实现（只是开菜单） | `src/main.zm:2477-2483` |
| 下拉箭头（20） | `open_clean_menu(s, "arrow")` | 已实现 | `src/main.zm:2477-2478` |
| 确认面板「确认」（710） | 走 `mr_start_reclaim(0)` / 模拟入口 | 生产走不通（门控） | `src/main.zm:2485-2502` |

### 4.4 设置窗口：5 页全部可达，但控件几乎全禁用

| 检查项 | 结论 | 证据 |
|---|---|---|
| 页数 | 5 页：General / Memory cleaning / Appearance / Tray icon / Advanced | `src/settings_ui.zm:87-93` |
| 导航项数 | `for i in 0..5` | `src/settings_ui.zm:575-587` |
| 导航命中 | `return 1040.0 + f64(i)` | `src/settings_ui.zm:671-672` |
| 导航处理 | `if target >= 1040.0 and target <= 1044.0: s.page = i64(target - 1040.0)` | `src/settings_ui.zm`（`target == 105.0` 分支之前的那段） |
| 测试覆盖 | `for page in 0..5` 逐页断言 | `src/settings_ui.zm:1347-1348` |
| 可交互控件数 | 50 个 resource 里，`linux_enabled=true` 只有 1 个（id=123，语言下拉框） | `grep -cE "return item\(.*, true\)" src/settings_resources.zm` = 1；该项在 `:191`。总条目 `grep -cE "return item\("` = 50 |
| 复选框 | 18 个复选框全部走 `checkbox_enabled(s, id, resource.linux_enabled)`，而 `linux_enabled` 全为 false，因此全部渲染为禁用态（资源表里 `"checkbox"` 类条目有 20 个，页面上实际绘制 18 个） | `grep -cE "^    checkbox\(s, p" src/settings_ui.zm` = 18；`grep -cE '"checkbox"' src/settings_resources.zm` = 20。调用点在 `src/settings_ui.zm:433-438`、`:477`、`:480`、`:484`、`:489-493`、`:525-531`；判定在 `src/settings_resources.zm:28,175` |
| 例：自动清理阈值复选框 | `id==125` 的 `linux_enabled` 为 false，且自带断言 `assert(... and not lookup(1, 125).linux_enabled)` | `src/settings_resources.zm:405` |
| 例：语言下拉框 | `id==123` 是唯一 `linux_enabled=true`，断言同步 | `src/settings_resources.zm:404` |

也就是说：设置 5 页都能翻到，但能动的只有一个语言下拉框。其余全是「按上游尺寸画出来、禁用、点不动」。这一点与上游「有条件可用」的差距是主要的，不是布局差距。

### 4.5 语言与主题持久化：真的通

| 能力 | 实现链 | 状态 | 证据 |
|---|---|---|---|
| 语言切换后落盘 | 菜单 601/602 → `persist_language(0/1)` → `mr_preferences_set_language` → `apply_stored_preferences` | 已实现 | `src/main.zm:2676-2685`、`:430-433`、`:409-428` |
| 主题切换后落盘 | 菜单 202 → `persist_theme` → `mr_preferences_set_theme` → `apply_stored_preferences` | 已实现 | `src/main.zm:2660-2664`、`:435-438` |
| 设置页里切语言 | `settings_mouse` 收 action 10/11 → `persist_language` | 已实现 | `src/main.zm:3035-3038`（鼠标）与 `:3054-3061`（键盘）两处 `action == 10/11` 分支 |
| 启动时读回 | `mr_preferences_load()`，status 0/1 才应用 | 已实现 | `src/main.zm:3101-3108` |
| 落盘本身 | `openat2` + `O_NOFOLLOW` + 临时文件 + `fsync` + `renameat` + 目录 fsync + 读回校验 | 已实现（1059 行实现） | `native/preferences_store.c:156-176`（`safe_openat`，`syscall(SYS_openat2)` 在 :170）、`:179-198`（`sync_fd`）、`:216-230`（`rename_config`）、`:320/:356`（目录 fsync） |
| 异常状态反馈 | 8 种 load 状态、7 种 store 状态各有独立文案 | 已实现 | `src/main.zm:386-394`（load）、`:396-404`（store） |

注意一处历史文档与现状不一致：`docs/UI_INTERACTION_MATRIX.md` 里「Use dark theme」标为「当前只对本次会话有效」、「Language」标为「仅会话状态，不保存」。这两个结论在 HEAD `95907ee` 上已经不成立，因为持久化已经接线。这是本次审计顺带发现的一处文档漂移。

### 4.6 逐项核实「已知未实现」的三项

| 项 | 核实结论 | 证据 |
|---|---|---|
| P3A 偏好持久化 | 与任务描述相反：持久化已经实现且工作。语言/主题两条都真落盘 | §4.5 |
| 托盘 | 确认未实现。整个代码库里没有任何 `StatusNotifierItem` / `GtkStatusIcon` / `Shell_NotifyIcon` 对应物的实现；只有设置第 4 页把上游托盘控件的尺寸和文案照抄出来了 | `grep -rniE "tray\|statusnotifier\|StatusIcon" src/*.zm native/*.c native/*.h` 只命中 `settings_resources.zm` 的控件描述与 `page_title` 的第 4 页标题；`native/gui_window.c` 只有 `g_timeout_add` |
| 自动清理 | 确认未实现，而且是「有半成品但没接线」：`src/policy.zm` 写了 `may_reclaim(...)` 与两个测试函数，但 `src/main.zm:7-10` 的 `use` 只有 `std/ui`、`memory`、`ui_geometry`、`settings_ui`，没有 `policy`；`grep -nE "may_reclaim" src/main.zm` 无输出 | `src/policy.zm:1-22`；`src/main.zm:7-10` |

---

## 5. 表五：分支与文件数

| 项 | 实测 | 证据 |
|---|---|---|
| 当前分支 | `feat/q17-high-pressure-reclaim` | `git status --short --branch` |
| 当前 HEAD | `95907ee docs: close the production UI forensics with the full evidence chain` | `git log --oneline -3` |
| 当前分支 `native/` 文件数 | 48（28 个 `.c` + 20 个 `.h`） | `ls native/ \| wc -l`；`ls native/*.c \| wc -l` = 28 |
| 本地 `main` 的 `native/` 文件数 | 2（`async_privileged.c`、`memreduct_helper.c`） | `git ls-tree -r --name-only main native/` |
| `origin/main` 的 `native/` 文件数 | 3（多 `gui_test.c`） | `git ls-tree -r --name-only origin/main native/` |
| 本地 `main` 与 `origin/main` 是否同一提交 | 否（`080417e` vs `83dbf58`） | `git rev-parse main origin/main` |
| HEAD 是否已并入 `main` | 否 | `git merge-base --is-ancestor HEAD main` 返回非 0 |
| HEAD 是否已并入 `origin/main` | 否 | `git merge-base --is-ancestor HEAD origin/main` 返回非 0 |
| HEAD 领先 `main` 多少提交 | 79 | `git log --oneline main..HEAD \| wc -l` |
| 相对 `main` 的 native 差异规模 | 48 文件变更、16870 行新增、40 行删除 | `git diff --stat origin/main HEAD -- native/` 末行 |

另一条容易忽略的事实：`native/balance_pulse.c` 虽然在 `zam.toml:28` 的 `sources` 里，但它的三个导出函数（`mr_pulse_scope`、`mr_pulse_run_all`、`mr_pulse_restore_all`）没有任何外部调用者。它是「编译进去但 UI 够不着」的死代码。这也解释了为什么二进制里 `memory.high` 只有 1 处、而 `memory.reclaim` 有 11 处。

---

## 6. 能力差距清单（按影响排序）

| # | 差距 | 影响 | 现状 |
|---|---|---|---|
| 1 | 全局页缓存清理在当前所有产物里都走不通 | 这是唯一一条「全机」级别的清理动作，现在恒禁用 | 门控 `mr_production_clean_enabled()` 恒 0（§3.2） |
| 2 | 跨进程回收（`process_madvise` 对别人的进程）在生产里不可用 | Windows 的 Working set 一项实际只落地了「自清」这一小半 | `mr_xproc_capability_enabled()` 与 `mr_crossproc_advise_enabled()` 恒 0（§3.2） |
| 3 | `memory.high` 脉冲是死代码 | 理论上能把匿名页压进 zram 的路径 UI 完全够不着 | 无调用者（§3.3） |
| 4 | 设置页 50 个控件里 49 个禁用 | 用户打开设置基本没什么可调 | `linux_enabled` 只有 1 个 true（§4.4） |
| 5 | 托盘 / 自动清理 / 开机自启 / 关于 / 网站 / 更新 全部未实现 | 上游原版的桌面常驻体验缺失 | §4.1、§4.6 |
| 6 | 8 个 Windows 清理维度里，5 个在 Linux 上根本没有对应概念 | 不能靠「多做点」解决，只能明说不可用 | §1 |
| 7 | `docs/UI_INTERACTION_MATRIX.md` 里对暗色主题与语言持久化的描述已过期 | 文档与代码不一致，会误导后续判断 | §4.5 |

---

## 7. 本次审计没能查证的部分

以下项目已明确标为未查证，不做推断：

| 项 | 原因 |
|---|---|
| `R_MEMORY_INFO` 结构体（`physical_memory` / `page_file` / `system_cache` 三组的字段定义与计算方式） | 定义在上游 `routine` 库（henrypp/routine），本次只取了 memreduct 主仓库的 5 个文件 |
| `_r_app_runasadmin()` 的具体重启实现 | 同上，在 routine 库 |
| Windows 托盘图标的绘制与菜单构建完整实现 | 只确认了 `IDM_TRAY_*` 常量与 `_r_tray_setinfoformat` 调用点，未逐行核托盘窗口过程 |
| `build-production-clean-gui.sh` / `build-production-crossproc-gui.sh` 两个脚本的实际产出物 | 本次审计的工作树里没有它们的编译产物，只反汇编了 `build/*` 与 `/tmp/{p2b-art,q16-integ-art,q17-prod}` 五个 production 产物 |
| 真实 Wayland 会话下 `process_madvise` / `memory.reclaim` 的实测效果 | 本任务是能力面审计，不含现场压力测试。硬件与实测数据另有记录 |
| `memory.high` 脉冲这条路最终会不会接进 UI | 审计期间工作区里有一份**别人未提交**的 `native/balance_pulse.h` 改动（见下），已经声明了 `mr_pulse_run_bridge()` 等一整组桥接接口与 `MR_PULSE_SETTLE_MS` 等常量。但 `native/balance_pulse.c` 在 HEAD 与工作区里都没有实现这些符号，`src/*.zm` 也没有引用它们。这是"设计已经写了、代码还没写"的中间态，不能当成已实现，也不能当成永久放弃 |

### 7.1 审计期间工作区的并发改动（必须声明）

审计开始时 `git status` 并非干净。以下四个文件存在他人未提交的改动，**均非本次审计所为**，本次只新增了 `docs/CAPABILITY-AUDIT.md`：

```
 M .github/workflows/p2b-production-gui.yml     |  37 ++-
 M native/balance_pulse.h                       | 137 +++-
 M scripts/ci/p2b-production-wayland.sh         | 326 +++++--
 M scripts/ci/p2b-production-xvfb.sh            | 1220 +++++++++++-----------
```

这带来一条判据边界：本文件里关于 `balance_pulse` 的所有判断，都建立在「`balance_pulse.c` 未改动、`src/` 未引用」这个可核实的事实上；但 `balance_pulse.h` 的头文件声明在审计过程中变了。若后续有人把 `.c` 实现补上并把桥接接进 UI，§3.3 表格里「`memory.high` 脉冲：无调用者」这一行就会过期，届时应按新证据重判，而不是引用本文件。

---

## 附录 A：取证命令原文

上游（`/tmp` 临时目录，raw.githubusercontent.com 直取，均 HTTP 200）：

```
curl -sS -o mr_main.c  https://raw.githubusercontent.com/henrypp/memreduct/2f5c55d15f69a2c88859e036b16c6f4c971e1968/src/main.c       # 76522 B
curl -sS -o mr_main.h  .../src/main.h       # 2519 B
curl -sS -o mr_resource.rc .../src/resource.rc  # 11525 B
curl -sS -o mr_resource.h  .../src/resource.h   # 6276 B
```

本仓库二进制取证：

```
B=build/memreduct_zamak-cff42091829180b112212831d8db37edb63247fe3c0231978ab07a78724c620c
for pat in memory.reclaim memory.high process_madvise drop_caches pkexec; do
  printf '%-18s %s\n' "$pat" "$(grep -aoE -- "$pat" "$B" | wc -l)"
done
# memory.reclaim 11 / memory.high 1 / process_madvise 2 / drop_caches 0 / pkexec 18

nm "$B" | grep -E 'mr_production_clean_enabled|mr_xproc_capability_enabled|mr_crossproc_advise_enabled'
# 00000000000ae1c0 T mr_production_clean_enabled
# 00000000000ae1d0 T mr_xproc_capability_enabled
# 00000000000ae1e0 T mr_crossproc_advise_enabled

objdump -d --start-address=0xae1b0 --stop-address=0xae1f0 "$B"
# ae1c0: 31 c0   xor %eax,%eax
# ae1c2: c3      ret
# ae1d0: 31 c0   xor %eax,%eax
# ae1d2: c3      ret
# ae1e0: 31 c0   xor %eax,%eax
# ae1e2: c3      ret
```

已安装产物与 helper：

```
B=/usr/bin/memreduct-zamak
for pat in memory.reclaim memory.high process_madvise drop_caches pkexec; do
  printf '  %-18s %s\n' "$pat" "$(grep -aoE -- "$pat" $B | wc -l)"
done
# memory.reclaim 10 / memory.high 0 / process_madvise 2 / drop_caches 0 / pkexec 18

for pat in drop_caches pagecache memory.reclaim pkexec; do
  printf '  %-16s %s\n' "$pat" "$(grep -aoE -- "$pat" /usr/libexec/memreduct-zamak-helper | wc -l)"
done
# drop_caches 1 / pagecache 2 / memory.reclaim 0 / pkexec 1
```

上游关键行定位：

```
grep -nE "MemoryEmptyWorkingSets|SystemFileCacheInformationEx|MemoryFlushModifiedList|MemoryPurgeStandbyList|MemoryPurgeLowPriorityStandbyList|SystemCombinePhysicalMemoryInformation|SystemRegistryReconciliationInformation" mr_main.c
# 383, 397, 406-408, 417-419, 428-430, 445, 457

grep -c SetSystemFileCacheSize mr_main.c   # 0
grep -c EmptyWorkingSet mr_main.c          # 0
```

---

## 附录 B：本文件与既有文档的关系

| 文档 | 关系 |
|---|---|
| `docs/UI_LINUX_COMPATIBILITY.md` | 那份是「映射设计」，本份是「实测现状」。两者对 8 个清理维度的状态判定一致，但本份补充了二进制反汇编证据 |
| `docs/UI_INTERACTION_MATRIX.md` | 该文档中暗色主题与语言持久化两行已过期（§4.5） |
| `docs/CLEAN_CHAIN_CAPABILITY_MATRIX.md` | 基线是 `q12/integration`（2026-11-15），本份基线是 `feat/q17-high-pressure-reclaim`（2026-11-26），能力面已不同，不互为替代 |
| `docs/UPSTREAM_UI_BASELINE.md` | 上游 SHA 与资源清单的一致性已由该文档确认，本份直接沿用 |