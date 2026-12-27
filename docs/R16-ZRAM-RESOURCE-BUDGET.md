# R16 ZRAM 多设备资源预算审查与 zram1 生命周期安全整改

日期：2026-12-28（UTC）
状态：**审查完成；已提交最小计算修复与确定性回归测试；zram1 继续冻结为实验配置；未执行任何新的宿主 root 操作；正式实验仍 BLOCKED。**

## 1. 当前 ZRAM / Swap 状态（只读快照）

| 项目 | zram0（系统原有） | zram1（R15 冻结实验配置） |
|---|---:|---:|
| 设备 | `/dev/zram0`，priority 100 | `/dev/zram1`，priority 200 |
| `disksize` | 16,577,986,560 B（约 15.44 GiB） | 1,073,741,824 B（1 GiB） |
| 压缩算法 | `[zstd]` | `[zstd]` |
| `orig_data_size` | 975,462,400 B | 839,602,176 B |
| `compr_data_size` | 296,812,496 B | 302,251,729 B |
| `mem_used_total` | 303,190,016 B | 311,943,168 B |
| `mem_limit` | 0（未设物理上限） | 536,870,912 B（512 MiB） |
| `mem_used_max` | 6,698,958,848 B | 495,132,672 B |
| `failed_reads` / `failed_writes` | 0 / 0 | 0 / 0 |
| 物理成本 `orig/used` | 约 3.22:1 | 约 2.69:1 |
| 压缩比 `orig/compr` | 约 3.29:1 | 约 2.78:1 |
| 扣除 256 MiB reserve 后 room | 不适用（无 `mem_limit`） | `536,870,912 - 311,943,168 - 268,435,456 = -43,507,712 B`（负） |

- 磁盘 Swap：`/swap/swapfile`（priority 0）与 `/swap/swapfile2`（priority 0）未修改；`vm.swappiness=100` 未修改。
- 当前 zram1 使用量随宿主活动波动（R15 记录约 318–404 MB / limit 512 MB）；无论哪个快照，扣除 256 MiB reserve 后 room 均为负，正式第二阶段 preflight 会因 `zram_full` 拒绝。
- **不得**通过降低 256 MiB reserve、扩大 `disksize`/`mem_limit`、修改 zram0/磁盘 Swap 或 `vm.swappiness` 绕过当前门禁。

## 2. 多设备资源预算审查

### 2.1 `native/capacity_ledger.c`：发现并修复真实计算缺陷

**缺陷**：`mr_cap_budget_query()` 原先遍历 `/proc/swaps` 中所有 zram 行时，用最后一个 zram 行覆盖 `zram_size`/`zram_used`，再计算 `zram_slots_used_centi`。当 zram0 与 zram1 共存时，槽位占用率可能反映 zram1，而 `zram_room_bytes` 仍来自 zram0；若 zram0 接近满、zram1 较空（或顺序相反），槽位门控可能错误放行匿名预算。

**最小修复**：

- 遍历所有 zram swap 行，取**最高槽位占用率**作为 `zram_slots_used_centi`（保守门控）；对 `used * 10000` 做溢出保护并封顶 10000。
- `zram_room_bytes` 保持 `zram0 disksize - zram0 mem_used`（来自 zram0 `mm_stat`），**不是**多设备逻辑空闲量之和。
- `zram_high_water_centi`、`zram_net_gain_bytes` 仍基于 zram0 `mm_stat`；没有把 zram1 的逻辑容量或空闲量加进 zram0 预算。
- ABI 未变；`scripts/q18b_realmachine_validate.py`、`scripts/r8_calibration.py` 的 ctypes 结构无需更新。
- `mr_cap_ledger_read()` 仍只读 `/sys/block/zram0/disksize` 与 `mm_stat`；zram1 的物理占用/ratio 不进入该 ledger；`zram_room_bytes`、`zram_high_water_centi`、`zram_net_gain_bytes` 均为 zram0 口径。

**确定性回归测试**（`tests/test_capacity_ledger.py`）：

1. `test_multi_zram_slots_use_highest_occupancy_not_last_row`：zram0 接近满、zram1 较空且排在后面；旧实现会取 zram1 低占用率放行，新实现取最高占用率并门掉 anon 预算。
2. `test_multi_zram_slots_use_highest_occupancy_when_zram1_first`：zram1 接近满且排在 zram0 前面；旧实现会取 zram0 低占用率放行，新实现门掉 anon 预算。
3. `test_zram_room_bytes_stays_zram0_physical_room_not_sum`：确认 `zram_room_bytes` 仍为 zram0 物理 room，不因 zram1 存在而求和。

### 2.2 `native/capacity_ledger.c`：`mr_cap_swapped_receipt_bytes()` 的口径限制

- 当前实现为“磁盘 Swap used（kB→B）+ zram0 `mem_used_total`”。
- 它**不包含** zram1 的物理占用；该函数用于报告/校准中的“已换出收据”，不参与 `mr_cap_budget_query()` 的安全门控。
- 本轮不扩展 ABI；在文档中明确该限制。若未来需要多 zram 收据，应新增每设备物理占用字段，不能用不同设备的逻辑空闲量或逻辑 used 混加。

### 2.3 `native/swap_backend.c`：单设备（zram0）诊断边界

- `parse_zram()` 只读 `/sys/block/zram0/{disksize,mm_stat,io_stat,bd_stat,comp_algorithm,backing_dev,compressed_writeback,initstate,mem_limit,queue/*}`。
- `zram_physical_headroom_bytes = limit - used`；`zram_healthy` 要求 `zram_physical_headroom_bytes > cfg->zram_reserve_bytes`（默认 256 MiB）且 `zram_logical_free_bytes > 0`。
- 多 zram 共存时，该模块只反映 zram0，**不会**把 zram1 的容量/占用加进来；这是已记录的单设备诊断边界，不是“多设备总容量”计算。
- 本轮不修改该模块，避免把诊断脚本的既有单设备语义扩大为未经验证的多设备聚合；正式实验使用 `scripts/r13_effect_experiment.py --zram-path /sys/block/zram1` 直接读取目标设备，并在证据中记录目标设备路径与指标。
- 未来若需要多设备诊断，应逐设备读取并分别报告，不得把不同 zram 设备的逻辑空闲量相加宣称为软件可用回收容量。

### 2.4 `native/anon_reclaim.c`：per-device reserve 与 `zram_full`

- 执行器按传入的 `zram_mm_stat_path` / `zram_disksize_path` 单设备计算；默认路径为 `/sys/block/zram0/*`，实验通过 `--zram-path` 或配置指向 zram1。
- `zram_room_reserve_bytes` 默认 **256 MiB**（`test_defaults_are_conservative` 固定校验）；`room_compressed = cap - used`，若 `room_compressed <= reserve` 或 `room_anon < batch`，返回 `zram_full` 拒绝。
- `room_anon = (room_compressed - reserve) * (orig/compr)`，并受 `disksize - orig` 限制；不汇总多个 zram 设备的逻辑空闲量。
- 256 MiB reserve 是**每设备**预留，不是全局多设备预留；在 zram0+zram1 共存时，对 zram1 执行只检查 zram1 的 reserve，zram0 的 reserve 不在同一计算中。该边界已记录，本轮不降低 reserve，也不把多设备 room 相加。
- preflight 对目标设备观测后端；未知后端拒绝。`test_zram_full_is_refused` 固定校验 limit 512 MiB、used 300 MiB 时拒绝。

### 2.5 `native/reclaim_planner.c` 与实验脚本

- `reclaim_planner.c` 使用 `swap->zram_ratio_orig_to_compr` 计算 `compression_cost_bytes`，依赖 `swap->risk`；没有多设备求和逻辑。
- 若 `swap_backend` 只读 zram0，则 planner 看到的 ratio 是 zram0 的 ratio；正式实验必须显式指定目标 zram 设备（`--zram-path /sys/block/zram1`）并在记录中保留该路径，不能把 zram0 的 ratio 当作 zram1 的边际压缩比。
- `scripts/r13_effect_experiment.py` 的 `zram_swap_used_bytes()` 汇总 `/proc/swaps` 中所有 zram 行的 used（用于总 swap 观测），`disk_used_bytes()` 汇总非 zram 行；`zram_ratio()` 使用所选 `--zram-path` 的 `mm_stat`。这两类口径在分析中分开记录，不互相替代。

## 3. zram1 生命周期安全整改（仅 mock/沙箱验证）

### 3.1 旧脚本审计结论

| 旧脚本 | 问题 |
|---|---|
| `r15_root_change_zram1.sh` | 仅 `set -u` 无 `set -e`；硬编码 `mknod ... b 252`；无设备身份/冲突校验；重跑未激活 zram1 会 `reset` 并写回 `mem_limit=256 MiB`；失败后继续执行；无状态记录/回滚判断。 |
| `r15_set_zram1_limit.sh` | 固定写 512 MiB；无设备身份/当前值/激活状态校验；无回滚或状态记录。 |

### 3.2 新工具 `scripts/r16_zram_lifecycle.py`

- 子命令：`status`、`preflight-create`、`create`、`set-limit`、`restore-preflight`。
- 所有变更命令必须同时提供 `--execute` 与 `--owner-approved`；默认只读/拒绝。
- **设备身份**：拒绝 `zram0`；校验 `/sys/block/zramN/dev`、`/dev/zramN` 存在；真实根路径下校验块设备类型与 major/minor 一致；支持 `--expected-major-minor` 校验。
- **冲突检测**：已激活但配置不匹配（disksize/algorithm/mem_limit/priority）拒绝；未激活但已有非零 disksize/orig/used 拒绝（避免 reset 未知状态）；priority 与其他 swap 设备冲突拒绝；缺失设备时要求 `hot_add` 控制存在，并校验 `hot_add` 返回 id。
- **幂等**：已激活且配置匹配返回 `already_configured`，不写 sysfs、不重跑 `mkswap`/`swapon`；`set-limit` 目标等于当前值返回 `already_set`。
- **失败处理**：任一步失败立即停止并记录 `failed_step`、`steps`、`partial_state`、`recovery_required=true`、`safe_to_auto_rollback=false`；不自动 `swapoff`、不自动 `reset`、不继续后续步骤。
- **状态记录**：`--state-file` 原子写入 JSON，包含配置、preflight、步骤、最终/部分状态与时间戳。
- **容量/物理占用监测**：`status` 输出每设备 `disksize`、`orig/compr/used/limit/max_used`、`room_after_reserve_bytes`、`physical_ratio_orig_to_used`、`slots_used_centi`、`io_healthy`、`capacity_ok`、`healthy`。
- **安全恢复预检**：`restore-preflight` 只读校验设备身份、激活状态、I/O 健康、`MemAvailable >= used + 512 MiB`、PSI ≤ 10%、可选实验 marker；不执行 `swapoff`。
- **限制**：`set-limit` 默认拒绝增加（`increase_not_authorized`），且硬上限 512 MiB（`limit_exceeds_cap`）；本轮未在宿主执行任何变更命令。

### 3.3 Mock/沙箱测试

`tests/test_r16_zram_lifecycle.py` 共 13 个测试，使用 fake `/proc`、`/sys`、`/dev` 树与 mock runner，覆盖：状态与 room/物理比、zram0 保护、缺失设备节点、major/minor 不匹配、激活配置冲突、未激活脏设备、priority 冲突、execute/owner 门禁、幂等创建、失败停止与 partial state、`hot_add` id 不匹配、`hot_add` 后身份失败、`set-limit` 幂等/拒绝增加/拒绝超上限、恢复预检 headroom/PSI/marker、CLI 只读与拒绝路径。未运行真实 `mkswap`/`swapon`/`swapoff`。

## 4. 当前结论与停止条件

- zram1 当前冻结为 1 GiB、zstd、priority 200、mem_limit 512 MiB；无开机持久化；不得扩大、不得重跑旧 root 脚本、不得直接 `swapoff`。
- 当前 zram1 扣除 256 MiB reserve 后 room 为负，正式第二阶段 preflight 因 `zram_full` 拒绝；不得降低 reserve 或扩大容量绕过。
- 多设备预算结论：`capacity_ledger` 的槽位覆盖缺陷已修复并测试；`zram_room_bytes` 仍为 zram0 专用；`swap_backend`/`anon_reclaim` 为单设备语义，未把不同 zram 设备逻辑空闲量相加；`mr_cap_swapped_receipt_bytes` 不含 zram1 物理占用（仅报告口径，非门控）。
- 停止条件：宿主 `MemAvailable < 512 MiB` 或 PSI some avg10 > 10%；zram failed I/O > 0；磁盘 Swap 增长 > 8 MiB/s 或非预期后端；完整性失败；任何宿主 Swap/ZRAM/cgroup/内核配置意外变化；超出批准预算；未获 Owner 明确批准。
- 恢复需 Owner 单独授权且资源充足；先运行 `restore-preflight`，不得在资源不足时直接 `swapoff`。
