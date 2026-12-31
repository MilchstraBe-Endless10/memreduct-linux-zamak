# R15 zram1 安全生命周期与恢复方案

日期：2026-12-27（UTC）
状态：**当前实验配置冻结；仅记录与审计，不执行新的 root 操作；不扩大容量；不添加开机自动创建配置。**

## 1. 当前设备状态（2026-12-27T18:24Z 快照）

| 项目 | 值 |
|---|---|
| 设备 | `/dev/zram1`（block 252:1，`/sys/block/zram1`） |
| 逻辑容量 `disksize` | 1,073,741,824 B（1 GiB） |
| 压缩算法 | `zstd`（`comp_algorithm` 当前选中 `[zstd]`） |
| Swap priority | 200（`/proc/swaps`） |
| `mem_limit` | 536,870,912 B（512 MiB，来自 `mm_stat` 第 4 字段；`mem_limit` sysfs 当前不可读） |
| `orig_data_size` | 1,022,869,504 B（约 975.5 MiB） |
| `compr_data_size` | 394,379,823 B（约 376.1 MiB） |
| `mem_used_total` | 404,250,624 B（约 385.5 MiB） |
| `mem_used_max` | 435,380,224 B（约 415.2 MiB） |
| `same_pages` | 1,014 |
| `pages_compacted` | 171,891 |
| `huge_pages` / `huge_pages_since` | 21,893 / 131,205 |
| `io_stat` | failed_reads=0, failed_writes=0, invalid_io=0, notify_free=3,822,793 |
| 物理成本 `orig/used` | 约 2.53:1（1,022,869,504 / 404,250,624） |
| 压缩比 `orig/compr` | 约 2.59:1（1,022,869,504 / 394,379,823） |
| 压缩后剩余 room | `mem_limit - used` = 132,620,288 B（约 126.5 MiB） |
| 保留后 room | 132,620,288 - 268,435,456 = -135,815,168 B（不足 256 MiB reserve） |
| 现有 zram0 | 未修改；`/dev/zram0` priority 100，`mm_stat` 约 975.5 MB orig / 303 MB used |
| 磁盘 Swap | 未修改；`/swap/swapfile` priority 0，`/swap/swapfile2` priority 0 |
| `vm.swappiness` | 100（未修改） |
| 开机持久化 | 未添加；`/etc/systemd`、`/etc/udev`、`/etc/modules-load.d`、`/etc/tmpfiles.d`、`/etc/default` 中未发现 zram1/zram-control/mem_limit 配置 |

> `zramctl` 的 DATA/COMPR/TOTAL 与 `mm_stat` 的 orig/compr/used 口径不同；本文件以 `mm_stat` 为准。`/proc/swaps` 的 Used 与 `mm_stat` used 也不一致，不能混用。
>
> 使用量会随宿主换入/换出波动：2026-12-27T18:26Z 快照 `used=313,806,848 B`、`room_after_reserve=-45,371,392 B`，仍低于 256 MiB reserve；无论哪个快照，当前都不满足正式第二阶段容量条件。

## 2. 配置来源与批准

- Owner 于 2026-12-27T15:49:55Z 批准 R15 方案，并于 2026-12-27T16:20:53Z 明确批准宿主 root 变更（Swap/ZRAM/分配器）。
- 通过 `pkexec` polkit 认证执行 root 脚本，新增 `/dev/zram1`；未修改现有 zram0、磁盘 Swap、`vm.swappiness` 或其他内核参数。
- 初始 `mem_limit` 为 268,435,456 B（256 MiB）；随后通过 `r15_set_zram1_limit.sh` 调为 536,870,912 B（512 MiB）。
- 当前配置为运行时配置，重启后消失；没有开机自动创建配置。

## 3. 此前 root 变更脚本审计

### 3.1 `r15_root_change_zram1.sh`

| 审计项 | 发现 |
|---|---|
| 幂等性 | 仅当 `/proc/swaps` 已含 `/dev/zram1 ` 时直接退出；若 zram1 存在但未激活，会 `reset` 并重新设置，且把 `mem_limit` 写回 256 MiB（与当前 512 MiB 不一致）。 |
| 失败处理 | 仅 `set -u`，没有 `set -e`；`hot_add`、`mknod`、`reset`、`disksize`、`comp_algorithm`、`mem_limit`、`mkswap`、`swapon` 失败后仍继续；没有回滚或失败清理。 |
| 设备身份验证 | 硬编码 `mknod ... b 252 "$id"`；没有校验 `/sys/block/zram$id` 的 major/minor、设备是否已被占用、是否与 zram0 冲突；`hot_add` 返回 id 不是 1 时，后续 `/proc/swaps` 检查仍只匹配 `/dev/zram1`。 |
| 配置校验 | 没有读回校验 `disksize`、`comp_algorithm`、`mem_limit`、`priority`、`swapon` 状态；没有检查 zram0/磁盘 Swap 未变。 |
| 安全边界 | 没有 `swapoff`；但若在资源不足时重跑，`reset` 可能影响未激活的 zram1；没有检查 `MemAvailable`/PSI。 |
| 结论 | 作为一次性实验脚本可接受，但不具备生产级幂等/失败处理/设备身份验证；不得在未获 Owner 单独授权时重跑。 |

### 3.2 `r15_set_zram1_limit.sh`

| 审计项 | 发现 |
|---|---|
| 幂等性 | 写入固定值 536,870,912，重复执行结果相同；但没有检查当前值或设备身份。 |
| 失败处理 | `set -euo pipefail`；写入失败会退出，但没有回滚或告警。 |
| 设备身份验证 | 硬编码 `/sys/block/zram1/mem_limit`；没有验证 zram1 是预期设备、是否处于 active 状态。 |
| 结论 | 仅用于一次性调限；不得在未获 Owner 单独授权时重跑。 |

### 3.3 只读诊断脚本

- `r15_read_percpu_swap_runtime.sh` / `.gdb` 为只读 `/proc/kcore` 读取；不修改宿主配置。
- 读取未持 `swap_avail_lock`；per-CPU `percpu_swap_cluster` 的 vmalloc 地址无法通过 `/proc/kcore` 访问；因此 per-CPU cache 仍未直接验证。

## 4. 冻结配置与监控

- 保留当前 zram1：1 GiB、zstd、priority 200、mem_limit 512 MiB。
- **不得**扩大 `disksize` 或提高 `mem_limit`；**不得**修改 zram0、磁盘 Swap、`vm.swappiness` 或其他内核参数；**不得**添加开机自动创建配置。
- 任何进一步 root 操作（包括修改 mem_limit、swapoff、hot_remove、重跑 root 脚本）均需 Owner 单独授权。
- 监控项：`/proc/swaps`、`/sys/block/zram1/mm_stat`、`/sys/block/zram1/io_stat`、`/proc/pressure/memory`、`/proc/meminfo`、`/proc/vmstat`。
- 当前 zram1 已接近 `mem_limit`：`used=404 MB`，`limit=512 MB`，扣除 256 MiB reserve 后 room 为负；正式第二阶段 preflight 会因 `zram_full` 拒绝。**不得**通过降低 reserve 或扩大 mem_limit 绕过。

## 5. 停止条件

出现任一情况立即停止实验并保留现场，不自动恢复/不自动 swapoff：

- 宿主 `MemAvailable < 512 MiB` 或 PSI some avg10 > 10%；
- zram1 `failed_reads`/`failed_writes` > 0 或 zram 不健康；
- 磁盘 Swap 增长 > 8 MiB/s 或出现非预期磁盘后端；
- 数据完整性校验失败；
- 任何宿主 Swap/ZRAM/cgroup/内核配置意外变化；
- 超出批准预算或出现 OOM/功能损失；
- 未获 Owner 明确批准或批准范围不明确。

## 6. 恢复条件与恢复方案（需 Owner 单独授权，当前不执行）

### 6.1 恢复前提

- 仅在 Owner 明确授权后执行；不得在资源不足时直接 `swapoff`。
- 先确认没有实验 fixture、probe 或回收任务在运行；确认 `MemAvailable` 足以容纳 zram1 中尚未换入的页面并留出安全余量（至少 `zram1 used + 512 MiB`，且 PSI 稳定）；确认磁盘 Swap 有足够空间。
- 先只读核对设备身份：`/sys/block/zram1`、`/dev/zram1`（252:1）、`/proc/swaps` priority 200、`disksize=1 GiB`、`comp_algorithm=zstd`、`mm_stat` limit=512 MiB；确认 zram0 与磁盘 Swap 未变。

### 6.2 建议恢复步骤（未执行）

1. 停止所有实验/监控写入，保存当前 `mm_stat`、`io_stat`、`/proc/swaps`、`/proc/meminfo`、PSI 快照。
2. 若 `MemAvailable` 不足或 PSI 高：不执行 `swapoff`，等待资源恢复或由 Owner 决定；不得强制。
3. 仅在资源充足且 Owner 授权后，执行 `swapoff /dev/zram1`；若失败（例如 ENOMEM），立即停止，不重试、不强制。
4. `swapoff` 成功后，确认 `/proc/swaps` 不再含 `/dev/zram1`，再按 Owner 授权决定是否 `echo 1 > /sys/block/zram1/reset` 或通过 `/sys/class/zram-control/hot_remove` 移除设备；移除前再次确认设备身份。
5. 恢复后核对 zram0、磁盘 Swap、`vm.swappiness` 未变；记录恢复结果。

### 6.3 重启行为

- 当前 zram1 为运行时设备，重启后消失；zram0 与磁盘 Swap 由系统原有配置管理。
- 没有开机自动创建配置；重启后不会自动恢复 zram1。

## 7. 当前结论

- zram1 当前可作为实验配置保留，但已接近 `mem_limit`，不具备继续正式第二阶段实验的容量条件；不得扩大。
- 长期使用条件：需要系统级、可审计的 ZRAM 配置与恢复机制、代表性数据下的物理成本预算、冲突检测与安全停止；当前实验脚本不满足生产级要求。
- 本轮不执行任何新的 root 操作；恢复方案仅作为待批准文档。
