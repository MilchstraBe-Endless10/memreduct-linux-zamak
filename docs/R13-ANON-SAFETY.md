# R13 匿名页执行器安全整改（任务 B）

- 代码：`native/anon_reclaim.h/.c`、`native/scheduler.h/.c`
- 测试：`tests/test_r13_anon_safety.py`（34 tests）、`tests/test_r12_anon_reclaim.py`（23 tests，回归）
- 性质：默认关闭的 opt-in 执行器；本轮**未运行任何真实匿名页换出实验**，未写真实 cgroup，未修改已安装 production-release。

## 1. R12 执行器的实际缺陷与 R13 修复

| # | R12 缺陷 | 实际风险 | R13 修复 |
|---|---|---|---|
| 1 | 只检查 zram 压缩比/容量，**不检查新 swap 实际落到哪个后端** | `swappiness=200` 可能把匿名页换到磁盘；R12 anon 臂实测 zram Δ0、swapfile2 t300 +1.09 GiB（immediate +181.30 MiB） | 新增 200 ms preflight 窗口：读 zram `mm_stat`/`io_stat`、`/proc/swaps`、`/proc/vmstat`、PSI；`mr_anon_preflight_evaluate` 判定 backend/risk；`UNKNOWN` → `backend_unknown` 拒绝；`HIGH` → `disk_swap_active` / `zram_unhealthy` / `psi_high` 拒绝；`MEDIUM` → 预算减半（默认 50%） |
| 2 | 把 scope anon 下降与 `net_physical_estimate_bytes` 当作净收益 | scope 局部下降被误读为整机物理归还；磁盘 swap 增长被忽略 | 移除 `net_physical_estimate_bytes`；结果分离 `scope_anon_drop_bytes`、`scope_file_drop_bytes`、`zram_orig/compr/used_delta_bytes`、`zram_swap_used_delta_bytes`、`disk_swap_used_delta_bytes`、`mem_available_delta_bytes`；唯一“net”字段改名为 `scope_local_net_observation_bytes`（scope anon 下降 − zram used 增长），注释明确**不是整机净物理收益** |
| 3 | 只在开始时检查 scope 目录/文件 | 运行中 scope 被替换/符号链接/属主变化仍继续写 | 开始与**每批前** `check_scope_identity`：`fstat` 目录 uid + `fstatat(..., AT_SYMLINK_NOFOLLOW)` 检查 `memory.reclaim`/`memory.stat` 为普通文件且 uid 匹配；`write_reclaim` 打开后 `fstat` 再查 uid/类型；变化 → `identity_changed` 粘性停止 |
| 4 | 每批后只检查部分计数器；把实时占用下降当作异常 | swap-in 释放槽位会误判；磁盘后端增长可能未被拦截 | 每批后重采样 scope/zram/swaps/vmstat/PSI；**只把累计 `pswpout`/`pswpin` 回退当作测量失败**；zram/disk 占用按有符号 delta 处理；zram `failed_reads`/`failed_writes` 增长 → `zram_unhealthy` 粘性停止；每批 disk backend → `disk_swap_active` 粘性停止；mixed → 风险降级并取消 `zram_only_claim`；unknown → `backend_unknown` |
| 5 | 缺失 `/proc/swaps` 等遥测时回退不完整 | 未知状态被当作平静 | 缺失 swaps → `swap_measurement`；缺失 meminfo/vmstat/PSI/zram → `measurement_unavailable`；preflight 缺失/非法窗口/计数器回退 → `swap_measurement`；全部 fail-closed |
| 6 | scope 名称/路径校验不足 | 可能写到非 `app.slice` 或越界路径 | `mr_anon_scope_name_valid`：必须以 `app-` 开头、`.scope` 结尾、`app-` 后至少 1 个字符、仅 `[A-Za-z0-9._-]`、禁止 `..`；`mr_anon_scope_path_valid`：必须包含 `/user.slice/user-<uid>.slice/user@<uid>.service/app.slice/` 且无额外 `/`；scheduler `_ex2` 校验 name/path 并以 `O_NOFOLLOW` 打开 |
| 7 | 结果字段混在一起，scheduler 只拿到 `anon_stop` | 无法区分请求/接受/scope 下降/ZRAM/磁盘/MemAvailable | 新增 `struct mr_sched_anon_report` 与 `mr_sched_execute_scope_anon_ex2`；`mr_sched_result` 新增 `anon_backend`、`anon_backend_risk`、`anon_zram_only_claim`、`anon_scope_anon_drop_bytes`、`anon_mem_available_delta_bytes`、`anon_zram_used_delta_bytes`、`anon_disk_swap_used_delta_bytes`；`_ex` 保留为兼容包装 |
| 8 | 默认关闭但缺少“何时可宣称 ZRAM-only”的硬条件 | 可能把压缩比好误报为 ZRAM-only | `zram_only_claim` 仅在 `backend_observed=zram`、`zram_receiving=1`、`disk_swap_receiving=0`、`worst_risk=low`、`zram_healthy=1` 时为 1；否则 0 |

## 2. 新增 stop code 与配置

`enum mr_anon_stop` 新增：

| 值 | 名称 | 含义 |
|---|---|---|
| 18 | `disk_swap_active` | preflight 或每批观测到磁盘后端 / `pswpout` 超限 / 高风险 |
| 19 | `backend_unknown` | preflight 或每批无法判定后端（无活动、遥测不足） |
| 20 | `identity_changed` | scope 目录/文件属主或类型变化、被替换为符号链接 |
| 21 | `swap_measurement` | `/proc/swaps` 或 preflight 遥测缺失/非法/计数器回退 |
| 22 | `zram_unhealthy` | zram `failed_reads`/`failed_writes` 增长，或 preflight 判定 zram 不健康（压缩比低/容量不足/失败 I/O 由 `zram_ratio_low`/`zram_full`/`zram_unreadable` 另行拒绝） |

`struct mr_anon_config` 新增默认值：

- `disk_swap_activity_limit_pages_per_s = 2000`（`pswpout` 速率上限；> 2000 → HIGH，> 1000 → MEDIUM）
- `preflight_window_ms = 200`
- `medium_risk_budget_percent = 50`
- `swaps_path = "/proc/swaps"`

`struct mr_sched_config` 新增对应字段：`anon_disk_swap_activity_limit_pages_per_s`、`anon_preflight_window_ms`、`anon_medium_risk_budget_percent`（默认 2000/200/50）。

## 3. 风险判定（preflight 与每批）

`mr_anon_preflight_evaluate`（纯函数，可测试）：

- 窗口 ≤ 0 → `invalid_window`，返回 -1；
- `pswpout_delta < 0` 或 `pswpin_delta < 0` → `counter_reset`，返回 -1；
- zram/disk 占用 delta 为负是合法观测（swap-in 释放），不当作回退；
- `backend`：zram 与 disk 都增长 → `mixed`；仅 zram → `zram`；仅 disk → `disk`；都无 → `none`（risk `unknown`，`no_swap_activity_observed`）；
- `high`：PSI ≥ `psi_stop_centi`（`psi_high`）；`pswpout` > 2000 页/s（`disk_swap_active`）；disk backend（`disk_backend_observed`）；zram 不健康（`zram_unhealthy`，含 failed I/O）；
- `medium`：mixed（`mixed_backend_observed`）；`pswpout` 在 1000–2000 页/s（`disk_swap_activity_elevated`）；
- `low`：zram backend + 健康 + 低活动（`zram_backend_observed`）。

`mr_anon_reclaim_run` 的 preflight 处理：

- `risk=unknown` → 拒绝 `backend_unknown`，0 次写入；
- `risk=high` → 按 reason 拒绝 `psi_high` / `zram_unhealthy` / `disk_swap_active`，0 次写入；
- `risk=medium` → `request = request * medium_risk_budget_percent / 100`（默认减半），再按 batch 执行；
- 每批后：`psi_after >= psi_stop` → `psi_high`；`psi_after >= psi_before + psi_rise` → `psi_rose`；refault 增长超限 → `refault`；zram 压缩成本异常 → `zram_cost`；额外 swap-out 速率超限 → `swap_io`；batch disk → `disk_swap_active`；batch unknown → `backend_unknown`；任何 stop 立即 break，不重试。

## 4. 结果字段（诚实核算）

`struct mr_anon_result` 关键字段：

- 请求/接受：`requested_bytes`、`accepted_bytes`、`batches_attempted/accepted/rejected`、`error_code`；
- scope 局部：`scope_anon_before/after/drop_bytes`、`scope_file_before/after/drop_bytes`、`scope_inactive_anon_before/after`；
- ZRAM：`zram_orig/compr/used_before/after/delta_bytes`、`zram_swap_used_before/after/delta_bytes`；
- 磁盘：`disk_swap_used_before/after/delta_bytes`；
- 整机观测：`mem_available_before/after/delta_bytes`、`psi_before/after/peak_centi`、`refault_anon_delta_bytes`、`swap_in_pages`、`swap_out_pages`、`swap_out_pages_per_s`；
- preflight：`preflight_pswpout_pages_per_s`、`preflight_disk_swap_delta_bytes`、`preflight_zram_delta_bytes`、`preflight_window_ms`；
- 后端：`backend_observed`、`backend_risk`、`zram_receiving`、`disk_swap_receiving`、`zram_only_claim`；
- 唯一“net”：`scope_local_net_observation_bytes = scope_anon_drop_bytes - zram_used_delta_bytes`（缺失时为 -1；**不是整机净收益**）。

## 5. 默认关闭与边界

- `mr_sched_config_default` 中 `anon_enabled = 0`；自动规则掩码没有 anon 位；GUI 没有 anon 入口；R13 未接 GUI/自动规则。
- 停止不能撤销已经换出的页：已换出页留在 swap，直到被访问换入；`disk_swap_active` 停止只阻止后续批次。
- 不杀进程、不冻结、不注入、不强制 GC、不移动进程、不修改系统 swap/ZRAM 配置。
- 不宣称“整机净收益”或“ZRAM-only”，除非结果字段明确满足条件。

## 6. 测试覆盖

`tests/test_r13_anon_safety.py`（34 tests，ASan/UBSan，fake cgroup/proc/sys）：

- preflight 纯函数：zram LOW、disk HIGH、mixed MEDIUM、高 `pswpout` HIGH、PSI HIGH、zram unhealthy HIGH、无活动 UNKNOWN、计数器回退、非法窗口、负 disk/zram 占用 delta 不误判；
- 写入前拒绝：disk backend、高 swap 速率、zram unhealthy、unknown backend、PSI high、缺失 swaps/meminfo、zram failed writes、`memory.reclaim` 为符号链接；
- MEDIUM 预算减半（128 MiB → 64 MiB，2 批）；
- 分离字段与 `scope_local_net` 计算；
- 每批 disk backend 粘性停止、每批 mixed 降级并取消 `zram_only_claim`、每批 disk 占用下降不误停、每批 zram failed write 粘性停止；
- identity 变化（`memory.reclaim` 被替换为符号链接）粘性停止；
- scope name/path 校验（含 `app-.scope`、`..`、错误 slice、错误 uid）；
- scheduler `_ex2` 拒绝非法 name/关闭 anon；`_ex2` 与 `mr_sched_round_with_state` 携带 R13 字段。

`tests/test_r12_anon_reclaim.py`（23 tests）保持通过，覆盖原有写格式、拒绝项、粘性停止与 scheduler 集成。

## 7. 构建与验证

- `bash scripts/zam-build.sh .` 编译全部 native 源（含 `swap_backend.c`、`cold_anon.c`、`reclaim_planner.c`）：
  - 产物 `build/memreduct_zamak-4e01564bf5f3d49d7b6fbf608419f2a0e3022f11f5f6c7318b9f1b05a10fab74`；
  - SHA-256 `9811fe394a438217c49751d8edf4cafcfb2f4751dc6a069f870dbfe0612868cc`（2,477,376 B）；
  - `nm` 确认 `mr_swap_backend_read`、`mr_swap_backend_assess`、`mr_cold_anon_evaluate`、`mr_reclaim_plan`、`mr_anon_preflight_evaluate`、`mr_sched_execute_scope_anon_ex2` 符号存在。
- `python3 scripts/verify_project.py` → PASS。
- `python3 -m unittest tests.test_r13_anon_safety tests.test_r12_anon_reclaim` → 57 tests OK。
- 本轮未运行真实 anon 换出实验；真实实验需独立计划 + Owner 批准（见 `docs/R13-EFFECT-EXPERIMENT-PLAN.md`）。
