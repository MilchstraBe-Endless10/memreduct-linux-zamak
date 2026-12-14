# R7 共享数据契约（shared memory-diagnosis contract）

> Coordinator 定义，四个 agent 依赖。改动须 coordinator 批准并同步各线。
> 所有解析函数为纯函数（文本→结构体），样本采集只读 O_RDONLY。

## 1. 诊断数据模型（Agent A 所有；B/C/D 消费）

来源：scripts/mem_composition.py + src/composition.zm（已在库，单机口径）。
本轮扩展为「多机剖面 + cgroup 归因 + 时间维度」。

### 1.1 系统剖面 struct `SysSnapshot`（Python dict 与 C/zm 同构）

```
timestamp_unix        int   采样时刻（time.time()）
memtotal_kib          int   /proc/meminfo MemTotal
memavailable_kib      int   MemAvailable
anon_kib              int   AnonPages
cached_file_kib       int   Cached - Shmem（纯 page cache）
shmem_kib             int   Shmem
active_file_kib       int   Active(file)
inactive_file_kib     int   Inactive(file)
active_anon_kib       int   Active(anon)
inactive_anon_kib     int   Inactive(anon)
slab_kib              int   Slab
sreclaimable_kib      int   SReclaimable
page_tables_kib       int   PageTables
kernel_stack_kib      int   KernelStack
psi_some_avg10_centi  int   /proc/pressure/memory some avg10（厘百分比 ×100）
psi_full_avg10_centi  int   full avg10
zram_used_orig_kib    int   mm_stat orig_data_used
zram_used_compr_kib   int   mm_stat compr_data_size
swap_total_kib        int   /proc/swaps 汇总
swap_used_kib         int   同上
pgactivate_kib_per_s  int   vmstat pgactivate/pgdeactivate 每秒速率（采样窗口内）
pgrefault_kib_per_s   int   vmstat workingset_refault 每秒速率
```

不允许的字段一律 -1（unknown），绝不写 0 冒充。

### 1.2 cgroup 归因 struct `ScopeSnapshot`（每个用户 scope 一条）

```
scope_path            str   如 /sys/fs/cgroup/.../app.slice/<scope>.scope
app_name              str   从 scope 名提取（chromium-....scope → chromium）
memory_current_bytes  int   memory.current
anon_bytes            int   memory.stat anon
file_bytes            int   file
inactive_file_bytes   int   inactive_file
active_file_bytes     int   active_file
sock_bytes            int   sock
slab_bytes            int   slab（该 scope 计入的）
zram_cost_bytes       int   memory.stat zswap 相关（kernel 支持才有；否则 -1）
psi_some_avg10_centi  int   memory.pressure some avg10（不可读=-1）
delta_10s_bytes       int   最近 10s memory.current 差（需 ≥2 样本）
delta_60s_bytes       int   同理 60s
delta_300s_bytes      int   同理 300s
```

### 1.3 防重复计算（铁律）

- 只枚举 **叶子 scope**（systemd 用户单元 `<name>....scope` 与 `app@*.service/app.slice` 下的单元）；`user.slice`/`user-1000.slice`/`session.slice` 等祖先一律不聚合。
- 整机 MemAvailable/AnonPages 是独立口径，**永不**与 scope 之和互换或相加。
- 输出报告必须带一行校验：`sum(scope.memory.current) <= user.slice memory.current`，违例时标记 attribution_inconsistent=true。

### 1.4 时间维度

内存内环形样本（每 1s，≥600 条）+ JSONL 持久化（诊断报告用）。
排名输出：存量排名（memory.current desc）、增量排名（delta_60s desc）。

## 2. Planner 接口（Agent B 所有；A 供数据，D 供按钮）

```
plan(snapshot: SysSnapshot, scopes: [ScopeSnapshot], config) -> ReclaimPlan
```

`ReclaimPlan`（纯数据，零副作用）：
```
worth_cleaning        bool   不值得时 reasons[] 说明
strategy              enum   file_first_scoped（本轮唯一生产策略）
round_budget_bytes    int
per_scope_budgets     [{scope_path, budget_bytes, est_refault_risk}]
batch_start_bytes     int    动态（非固定 32MiB）
batch_min_bytes       int
max_batches           int
predicted_accept_bytes int   预测值（必须与执行结果 accepted 分开记录）
predicted_refault_pages int
rationale             [str]  每条决策依据一行（GUI 可展示）
```

### 2.1 目标选择规则（B 实现，A 数据支撑）

优先：inactive_file 占比高、近期 CPU 低、refault 风险低、身份可确认（-owned scope）。
排除：工作集快速增长（delta_60s 超阈值）、active_file 主导、归因不明、权限/身份不可确认。
**预测与实测分离**：predicted_* 永不回填 actual_*。

### 2.2 动态批次执行（B 实现，复用 balance_exec 三信号守卫）

批次预算动态：首轮 batch_start 探测 → 按内核实际接受率/局部 PSI/refault
调整下一批 → 停止条件同 R5（global_psi_absolute / local_psi_unavailable /
refault / low_yield）+ 新增 zram_delta_cost 与 swap_io 守卫。

## 3. 实验框架接口（Agent C 所有；B 供策略实现路径）

沿用 scripts/d2_interleaved_experiment.py 方法论（受控压力/交织配对/自相对指标/R1–R5 剔除）。四类实验 A/B/C/D 见任务书。统一指标口径表见任务书三（requested/accepted/target_delta/peak/settled_30s/settled_60s/refault_delta/zram_delta/swap_io/psi_delta/latency）。C 的脚本直接 import scripts/mem_composition.py 与 B 的 planner 模块（经 CLI 调用，避免 Python↔C 绑定）。

## 4. GUI 数据消费（Agent D 所有；A 的 SysSnapshot 为绑定源）

面板数据绑定 SysSnapshot + ScopeSnapshot 排名；Clean 按钮 → Planner CLI →
balance_exec → 结果页（settled_30s/60s 与 stop reasons 从执行遥测 JSON 读）。
D 不自己解析 /proc——一切数据走 A 的模块（C 二进制）或 zam 侧 composition.zm。

## 5. 文件所有权（冲突矩阵）

| 文件 | A | B | C | D |
|---|---|---|---|---|
| src/diagnostics.zm（新） | ✅ | | | |
| native/memory_diagnostics.c/.h（新） | ✅ | | | |
| scripts/memory_diagnostics.py（新） | ✅ | | | |
| src/planner.zm（新） | | ✅ | | |
| native/balance_exec.c（守卫扩展） | | ✅ | | |
| native/balance_policy.c（新 verdict） | | ✅ | | |
| src/composition.zm（面板扩展） | | | | ✅ |
| src/main.zm（按钮接线） | | | | ✅ |
| scripts/r7_experiment.py（新） | | | ✅ | |
| tests/test_r7_*（新文件） | ✅B归因 | ✅B | ✅C | ✅D |
| zam.toml（加 sources） | coordinator 统一 | 同 | 同 | 同 |

共享头 native/balance_reclaim.h（stop 枚举）只由 coordinator 改。
.zm 模块边界：A 的 diagnostics.zm 不 import main；D 通过 main 接线。
