# R12 — 真实产品效果验收（受控 fixture 实验 + 容量模型 + 8 问回答）

- 日期：2026-12-27
- 分支：`feat/r12-anon-reclaim`（基于 `feat/r11-release` @ `948fe2a`，即暂停中的 v0.3.0-beta.1 发布候选）
- 实验脚本：`scripts/r12_anon_experiment.py`
- 原始数据：`docs/evidence/r12/r12-anon-experiment.json`（三臂全部原始采样，含失败样本）
- 环境：内核 `7.2.15-1-omarchy`；MemTotal 15,810.5 MiB（15.44 GiB / 16.58 GB）；ZRAM zstd 15.4G；swap 64,392.6 MiB（zram0 prio 100 + swapfile + swapfile2）；PSI 可读
- 纪律：受控 fixture（自建 `app-r12-exp-*` scope，384 MiB anon + 128 MiB file），不触碰用户应用；不修改 Swap/ZRAM 配置；不执行特权回收；不重复 PAGEOUT；内核自然回收不归因给软件；保留全部原始数据与失败样本；不把 Cached/MemFree 变化宣传为整机净物理内存释放。

## 1. 实验设计

| 项 | 值 |
|---|---|
| 臂 | `control`（无清理）、`file`（production-release file-first 引擎 `native/balance_reclaim.c`，swappiness=0，32 MiB batch）、`anon`（R12 执行器 `native/anon_reclaim.c`，swappiness=200，32 MiB batch） |
| Fixture | `systemd-run --user --scope -u app-r12-exp-<ts>-<arm>`；Python 进程分配 384 MiB `bytearray`（逐页触碰），写 128 MiB 文件并读回（page cache），对 128 MiB 文件映射 `MADV_COLD`（fixture setup，不是回收动作） |
| 时序 | fixture READY → age 12 s → 采样 `t0` → 执行动作 → 采样 `immediate` / `30` / `60` / `300` s → `VERIFY`（重读 anon buffer 与文件，测延迟并校验 SHA-256）→ 停止 scope |
| 采样 | `/proc/meminfo`、`/proc/pressure/memory`、`/proc/vmstat`、`/sys/block/zram0/mm_stat`、`/proc/swaps`、scope `memory.stat` / `memory.current` / `memory.swap.current` |
| 执行器参数（anon） | budget 256 MiB、batch 32 MiB、max_batches 64、swappiness 200、psi_stop 1200（12%）、psi_rise 800（+8 点）、min_ratio 120（1.20:1）、refault 32 MiB、swap_io 20000 pages/s、min_scope_anon 16 MiB、anon_fraction 50%、batch_pause 50 ms |
| 口径 | `net_physical_estimate = scope anon drop − zram used growth`；MemAvailable 变化单独报告，不归因；内核自然回收（control 臂）单独报告 |
| 运行说明 | control 臂与 file 臂来自 run 1（10:11–10:22 UTC）；anon 臂来自 run 2（10:22–10:28 UTC）。run 1 的 anon 臂因脚本按 `inactive_anon` 计算预算（MGLRU 下 t0 为 0）被跳过，已停止并修正为按 resident anon × 50% 计算后单独重跑；三臂为**顺序**执行，非交织。 |

## 2. 机器内存构成（control t0，2026-12-27）

| 项 | 值 | 项 | 值 |
|---|---|---|---|
| MemTotal | 15,810.5 MiB（15.44 GiB / 16.58 GB） | MemFree | 945.0 MiB |
| MemAvailable | 2,356.1 MiB（2.30 GiB） | Cached | 2,321.8 MiB |
| SwapCached | 3,965.1 MiB | AnonPages | 6,868.3 MiB |
| Active(anon) | 5,324.0 MiB | Inactive(anon) | 1,579.6 MiB |
| Active(file) | 357.9 MiB | Inactive(file) | 1,961.8 MiB |
| Shmem | 19.6 MiB | SReclaimable | 526.7 MiB |
| SUnreclaim | 1,134.3 MiB | PageTables | 364.0 MiB |
| KernelStack | 84.9 MiB | Mapped | 684.8 MiB |
| ZRAM orig / compr / used | 1,013.7 / 293.0 / 299.5 MiB（压缩比 3.46:1） | ZRAM limit / max_used | 0（无硬上限）/ 6,388.6 MiB |
| SwapTotal / SwapFree | 64,392.6 / 35,661.4 MiB（已用 ~28.7 GiB） | zram0 / swapfile / swapfile2 | 15.4G prio 100 used 1.0G / 15.4G used 1.0G / 32G used 26.8G |
| PSI some avg10 / avg60 / avg300 | 3.59 / 8.11 / 6.19 | | |

## 3. 原始结果

### 3.1 control 臂（无清理）

| 采样 | scope anon MiB | scope file MiB | inactive_anon MiB | inactive_file MiB | MemAvailable MiB | ZRAM orig/compr/used MiB | PSI avg10 | pswpin Δ pages | pswpout Δ pages | pgmajfault Δ | refault_anon Δ | refault_file Δ |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| t0 | 389.2 | 40.3 | 0.0 | 40.3 | 2,356.1 | 1,013.7 / 293.0 / 299.5 | 3.59 | 0 | 0 | 0 | 0 | 0 |
| immediate | 389.2 | 40.3 | 0.0 | 40.3 | 2,350.2 | 1,013.7 / 293.0 / 299.5 | 3.59 | 198 | 0 | 302 | 218 | 829 |
| 30 s | 389.2 | 0.0 | 250.7 | 0.0 | 2,403.5 | 1,013.7 / 293.0 / 299.5 | 3.69 | 163,736 | 169,242 | 174,018 | 170,638 | 274,713 |
| 60 s | 389.2 | 0.0 | 229.4 | 0.0 | 2,178.3 | 1,013.7 / 293.0 / 299.5 | 4.12 | 361,136 | 337,575 | 386,416 | 374,612 | 813,068 |
| 300 s | 73.5 | 0.0 | 70.4 | 0.0 | 2,337.1 | 1,013.7 / 293.0 / 299.5 | 1.39 | 1,972,210 | 1,957,185 | 1,912,691 | 2,029,013 | 3,291,262 |

- VERIFY：`anon_ms=13,162.0`、`anon_ok=true`；`file_ms=261.3`、`file_ok=true`。
- swap 使用：t0 swapfile 1,032,328 KB / zram0 1,067,344 KB / swapfile2 27,321,028 KB；t300 swapfile 1,032,328 / zram0 1,067,344 / swapfile2 27,440,144（+119,116 KB ≈ 116 MiB）。
- 观察：内核在 30 s 内自然回收了 fixture 的 40.3 MiB 文件页；在 300 s 内自然换出了 fixture 389.2 MiB anon 中的 315.71 MiB（81%）。ZRAM `orig/compr/used` 全程不变；swapfile2 增长。重读 384 MiB anon 耗时 13.16 s（≈29.2 MiB/s），校验和通过。

### 3.2 file 臂（production-release file-first 引擎）

| 采样 | scope anon MiB | scope file MiB | inactive_anon MiB | inactive_file MiB | MemAvailable MiB | ZRAM orig/compr/used MiB | PSI avg10 | pswpin Δ pages | pswpout Δ pages | pgmajfault Δ | refault_anon Δ | refault_file Δ |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| t0 | 381.9 | 0.0 | 316.6 | 0.0 | 3,242.9 | 1,013.7 / 293.0 / 299.5 | 16.12 | 0 | 0 | 0 | 0 | 0 |
| immediate | 381.9 | 0.0 | 316.6 | 0.0 | 3,243.8 | 1,013.7 / 293.0 / 299.5 | 16.12 | 1,576 | 0 | 1,584 | 1,531 | 1,231 |
| 30 s | 358.9 | 0.0 | 343.8 | 0.0 | 2,814.7 | 1,013.7 / 293.0 / 299.5 | 12.77 | 397,728 | 302,359 | 411,234 | 404,753 | 552,070 |
| 60 s | 281.7 | 0.0 | 262.8 | 0.0 | 2,822.8 | 1,013.7 / 293.0 / 299.5 | 2.92 | 656,692 | 459,869 | 680,699 | 670,565 | 1,014,477 |
| 300 s | 8.1 | 0.0 | 2.9 | 0.0 | 2,043.4 | 1,013.3 / 293.0 / 299.5 | 3.02 | 2,052,154 | 1,705,841 | 2,234,817 | 2,210,250 | 3,539,677 |

- 动作：`{"kind":"file_first","skipped":"no inactive_file"}` —— t0 时 scope `inactive_file=0`，file-first 引擎无对象可回收（**失败样本，保留**）。
- VERIFY：`anon_ms=10,054.8`、`anon_ok=true`；`file_ms=257.0`、`file_ok=true`。
- swap 使用：t0 swapfile 1,032,328 / zram0 1,067,344 / swapfile2 27,664,024；t300 swapfile 1,031,828 / zram0 1,066,948 / swapfile2 29,277,192（+1,613,168 KB ≈ 1.54 GiB）。
- 观察：fixture 的 128 MiB 文件页在 12 s age 内已被内核自然回收（t0 `file=0`），file-first 引擎没有可回收对象；300 s 内内核自然换出 fixture anon 373.83 MiB。ZRAM 全程不变；swapfile2 增长。重读 384 MiB anon 耗时 10.05 s（≈38.2 MiB/s），校验和通过。

### 3.3 anon 臂（R12 执行器）

| 采样 | scope anon MiB | scope file MiB | inactive_anon MiB | inactive_file MiB | MemAvailable MiB | ZRAM orig/compr/used MiB | PSI avg10 | pswpin Δ pages | pswpout Δ pages | pgmajfault Δ | refault_anon Δ | refault_file Δ |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| t0 | 389.2 | 16.2 | 0.0 | 16.2 | 2,445.1 | 1,013.3 / 293.0 / 299.5 | 2.33 | 0 | 0 | 0 | 0 | 0 |
| immediate | 207.8 | 0.0 | 212.7 | 0.0 | 2,551.9 | 1,013.3 / 293.0 / 299.5 | 2.33 | 3,333 | 46,218 | 3,373 | 3,323 | 9 |
| 30 s | 157.1 | 0.0 | 41.5 | 0.0 | 2,545.5 | 1,013.3 / 293.0 / 299.5 | 10.68 | 110,732 | 215,831 | 116,451 | 115,056 | 277,364 |
| 60 s | 143.2 | 0.0 | 85.1 | 0.0 | 2,594.0 | 1,013.3 / 293.0 / 299.5 | 7.19 | 344,877 | 450,767 | 362,391 | 356,213 | 654,629 |
| 300 s | 12.0 | 0.0 | 10.8 | 0.0 | 2,892.9 | 1,013.3 / 293.0 / 299.5 | 1.05 | 1,005,733 | 1,095,503 | 1,068,742 | 1,043,124 | 2,656,212 |

- 动作结果（`r12_anon_harness` 真实写入 scope `memory.reclaim`，无测试钩子）：
  - `status=0 ok`、`stop=17 budget_met`、`requested=201,326,592`（192 MiB）、`accepted=201,326,592`、`attempted=6`、`acc_batches=6`、`rej_batches=0`、`error_code=0`。
  - `anon_before=408,092,672` → `anon_after=217,899,008`（下降 **190,193,664 B = 181.38 MiB**）。
  - `file_before=16,957,440` → `file_after=8,192`（下降 16,949,248 B = 16.16 MiB）。
  - `inactive_anon_before=0` → `inactive_anon_after=223,080,448`（212.75 MiB）。
  - `zram_orig/compr/used` before == after（1,062,543,360 / 307,255,761 / 314,019,840 B，**ZRAM 无增长**）。
  - `mem_before=2,561,511,424` → `mem_after=2,675,879,936`（+114,368,512 B = 109.1 MiB）。
  - `psi_before=233` → `psi_after=233`（2.33%，`psi_peak=233`）；`refault_delta=0`；`swap_in=3,318` 页；`swap_out=46,218` 页；`swap_rate=12,859` 页/s；`net_est=190,193,664` B（181.38 MiB）。
- VERIFY：`anon_ms=10,833.0`、`anon_ok=true`；`file_ms=210.8`、`file_ok=true`。
- swap 使用：t0 swapfile 1,031,828 / zram0 1,066,948 / swapfile2 27,593,480；t300 swapfile 1,031,828 / zram0 1,066,948 / swapfile2 28,735,604（+1,142,124 KB ≈ 1.09 GiB）。
- 观察：6/6 批全部被内核接受，无守卫触发；immediate scope anon 下降 181.38 MiB、file 下降 16.16 MiB、MemAvailable +106.8 MiB；ZRAM 无增长，换出落到磁盘 swapfile2；t30 PSI 升至 10.68（+8.35 点，发生在动作结束之后），t60 7.19，t300 1.05；重读 384 MiB anon 耗时 10.83 s（≈35.5 MiB/s），校验和通过。

### 3.4 三臂对比

**immediate（动作后立即）**

| 臂 | 动作 | scope anon Δ MiB | scope file Δ MiB | ZRAM used Δ MiB | MemAvailable Δ MiB | net_est MiB | PSI avg10 | VERIFY anon_ms | 校验和 |
|---|---|---|---|---|---|---|---|---|---|
| control | 无 | 0.0 | 0.0 | 0.0 | −5.8 | 0.0 | 3.59 | 13,162.0 | anon/file 均 true |
| file | 跳过（无 inactive_file） | 0.0 | 0.0 | 0.0 | +0.85 | 0.0 | 16.12 | 10,054.8 | anon/file 均 true |
| anon | 6/6 批，192 MiB requested/accepted | **−181.38** | −16.16 | 0.0 | **+106.8** | **181.38** | 2.33 | 10,833.0 | anon/file 均 true |

**t300（5 分钟后）**

| 臂 | scope anon Δ MiB | MemAvailable Δ MiB | ZRAM used Δ MiB | PSI avg10 | VERIFY anon_ms |
|---|---|---|---|---|---|
| control | −315.71 | −19.0 | 0.0 | 1.39 | 13,162.0 |
| file | −373.83 | −1,199.48 | 0.0 | 3.02 | 10,054.8 |
| anon | −377.22 | +447.75 | 0.0 | 1.05 | 10,833.0 |

**如实解读**

1. **新机制真实执行成功**：anon 臂 6/6 批被内核接受，`stop=budget_met`，无守卫触发；immediate scope anon 下降 181.38 MiB（requested/accepted 192 MiB；差值来自内核实际回收量小于写入接受量及并发换入/换出）。
2. **ZRAM 没有增长**：三臂 ZRAM `orig/compr/used` 全程不变；anon 换出落到磁盘 swapfile2（anon 臂 t300 +1.09 GiB，control +116 MiB，file +1.54 GiB）。`net_physical_estimate = 181.38 MiB`（anon 下降 − ZRAM 增长 0）是真实物理 RAM 减少，但代价是磁盘换入 I/O。
3. **MemAvailable 只有即时信号可归因**：immediate +106.8 MiB（control −5.8，file +0.85）；t30 +100.37；t60 +148.89；t300 +447.75。t300 的 +447.75 被机器噪声主导（control −19.0，file −1,199.48），**不能宣称持续 MemAvailable 净增**。
4. **PSI 警告**：immediate 不变（2.33）；t30 升至 10.68（+8.35 点），t60 7.19，t300 1.05。执行器运行期间 `psi_before=psi_after=psi_peak=233`，`psi_rise_stop_centi=800` 未触发；但 t30 的 PSI 上升说明换出 anon 可能与系统压力尖峰同时出现，守卫是必要的。
5. **refault**：immediate refault_anon +3,323 页（13 MiB）、refault_file +9；t30 +115,056（449 MiB）；t60 +356,213（1.36 GiB）；t300 +1,043,124（3.98 GiB）。执行器运行期间 `refault_delta=0`，32 MiB/batch 的 refault 守卫未触发；但动作后的机器 refault 活动很高。
6. **换入延迟**：三臂 VERIFY 重读 384 MiB anon 分别耗时 13.16 s（control）、10.05 s（file）、10.83 s（anon），≈29–38 MiB/s；文件 128 MiB 重读 211–261 ms。数据完整性全部通过（anon/file 校验和 true），但 anon 换出到磁盘后的重读延迟是秒级——这是“保护应用功能”的真实代价。
7. **内核自然回收很大**：control 臂 300 s 内自然换出 fixture 389.2 MiB anon 中的 315.71 MiB（81%），file 臂 373.83 MiB；anon 臂 t300 为 377.22 MiB。anon 执行器的即时 181.38 MiB 是“把换出提前”，到 t300 时 control 已追到 73.5 MiB（anon 臂 12.0 MiB），增量约 61.5 MiB。**不能把 control 的自然换出算作软件收益**。
8. **file 臂失败样本**：t0 `inactive_file=0`，file-first 引擎跳过。这是真实结果：在本机压力下，内核在 12 s age 内已自然回收 fixture 的文件页，file-first 没有对象可回收；file-first 的真实基线效果引用 R8-R8（immediate scope inactive_file −147 MB，CI [−278, −16]；MemAvailable 无稳定净增）。
9. **实验边界**：受控 fixture（384 MiB anon + 128 MiB file），不是真实用户应用；机器处于高 swap 压力（SwapCached 3.97 GiB、磁盘 swap 已用 28.7 GiB、PSI 2–16%）；三臂顺序执行，非交织；结果只证明方向与量级，不是 16→8–9 GB 的承诺。

## 4. 容量模型（16 GB → 8–9 GB 挑战目标）

### 4.1 当前构成（control t0）

- MemTotal 15,810.5 MiB（15.44 GiB / 16.58 GB）；MemAvailable 2,356.1 MiB（2.30 GiB）；已用 ≈ 13,454.4 MiB（13.14 GiB）。
- 目标口径：
  - **A**：已用 13.14 GiB → 8–9 GiB，需净释放 **4.14–5.14 GiB**。
  - **B**：MemAvailable 2.30 GiB → 8–9 GiB，需净释放 **5.70–6.70 GiB**。
  - **C**：已用 15.44 GiB → 8–9 GiB，需净释放 **6.44–7.44 GiB**。
- 可回收池：
  - 文件缓存 2,321.8 MiB（Active(file) 357.9 + Inactive(file) 1,961.8）；内核本来就在回收（control 40.3 MiB→0 用 30 s；file 臂 128 MiB→0 用 12 s）；R8-R8 全机冷文件页上界约 1.3–1.9 GiB；丢弃 Active(file) 会伤性能。
  - SReclaimable 526.7 MiB；R9-1 实测 slab 回收 0.2 MB（EAGAIN），不可靠。
  - Shmem 19.6 MiB；只有删除文件才释放。
  - AnonPages 6,868.3 MiB（Active(anon) 5,324.0 + Inactive(anon) 1,579.6；SwapCached 3,965.1 MiB）。
  - ZRAM：orig 1,013.7 / compr 293.0 / used 299.5 MiB，压缩比 3.46:1，limit 0，max_used 6,388.6 MiB。
  - Swap：总 64,392.6 MiB，空闲 35,661.4 MiB，已用 ~28.7 GiB（zram0 1.0G + swapfile 1.0G + swapfile2 26.8G）。

### 4.2 公式

- **ZRAM 路径**：换出 X MiB anon 到 ZRAM，ZRAM 实占增长 X/3.46 = 0.289X，净物理释放 = **0.711X**。
- **磁盘路径**：换出 X MiB anon 到磁盘 swap，净物理释放 = **X**（ZRAM 不增长）；换入延迟实测 ≈ 10.8–13.2 s / 384 MiB（≈29–35 MiB/s）。
- **文件路径**：丢弃 X MiB 冷文件页，净释放 = X；内核本来就在回收，且 Active(file) 丢弃会伤性能。
- **净收益** = 冷文件页丢弃 + 冷 anon 换出净收益（ZRAM 0.711X 或磁盘 X）− 活跃工作集换出造成的 refault/延迟代价。

### 4.3 本机能否达到 8–9 GB

- 仅靠 ZRAM 达到 A（净释放 4.14–5.14 GiB）：需换出 X = 5.82–7.23 GiB anon，占 AnonPages 6.87 GiB 的 **85–105%**——等于把几乎全部匿名页（含活跃工作集）换出，不安全，且 ZRAM 会吃掉 1.68–2.09 GiB 物理内存。
- 仅靠 ZRAM 达到 B（5.70–6.70 GiB）：需 X = 8.0–9.4 GiB > AnonPages，**不可能**。
- 仅靠磁盘 swap 达到 A：需换出 4.14–5.14 GiB anon 到磁盘；容量上可行（SwapFree 35.7 GiB），但重读 4–5 GiB 需约 2–3 分钟（按 29–35 MiB/s），且本机已有 28.7 GiB 在磁盘 swap 上。
- 组合（冷文件 ~1.5 GiB + 冷 anon 3 GiB 到 ZRAM 净 2.13 GiB）= 3.63 GiB → 已用 9.51 GiB（未到 8–9）。要达到 A，需要冷文件 1.5 GiB + 冷 anon 到 ZRAM 净 2.64–3.64 GiB（X = 3.71–5.12 GiB anon，占 AnonPages 54–75%）；只有这些 anon 大部分是冷页（空闲应用/后台）才可行。本机 control 臂显示内核已在 300 s 内自然换出 fixture 81% 的 anon，冷 anon 池正被内核消耗。
- **结论**：在本机当前构成（AnonPages 6.87 GiB、Cached 2.32 GiB、SUnreclaim 1.13 GiB、PageTables 0.36 GiB、KernelStack 0.08 GiB、Shmem 0.02 GiB、ZRAM used 0.30 GiB、SwapCached 3.97 GiB、磁盘 swap 已用 28.7 GiB）下，**16 → 8–9 GB 不能在不换出活跃工作集、不丢弃热缓存的前提下实现**；现实的一次性净收益受冷 anon 池限制（约 1–3 GiB 量级，ZRAM 路径 ×0.711 或磁盘路径 ×1），加上冷文件页 ~1–2 GiB（内核本来就在回收）。

### 4.4 什么构成/工作负载下可以接近 16 → 8–9 GB

- AnonPages 大（8–10 GiB）且大部分是冷页（空闲应用、后台服务、长时间未触碰的堆）；
- Cached 2–4 GiB 且大部分是冷文件页；
- Shmem / SUnreclaim / PageTables / KernelStack 小（合计 < 1.5 GiB）；
- ZRAM 压缩比 ≥ 3:1、有空间（limit 0 或足够大）、磁盘 swap 有空闲；
- PSI 低（< 5%），没有持续 swap 风暴；
- 用户接受把空闲应用换出到 **ZRAM**（不是磁盘），且不要求被换出应用立即秒回；
- 例：换出 8–9 GiB 冷 anon 到 ZRAM → 净 5.7–6.4 GiB；丢弃 2–3 GiB 冷文件 → 合计 7.7–9.4 GiB → 16 → 7–8.3 GiB。若走磁盘 swap，换出 5–6 GiB 冷 anon + 2–3 GiB 冷文件也能到 7–9 GiB，但换入延迟高。

### 4.5 什么情况下无法实现

- 活跃工作集 > 4–5 GiB（应用正在使用内存；换出会造成 refault/换入风暴和秒级延迟）；
- AnonPages < 5–6 GiB（没有足够匿名页可换；文件缓存单独撑不起 4–7 GiB）；
- ZRAM 压缩比 < 1.20:1（无净收益，执行器拒绝）或 ZRAM 满/不可读；
- PSI 已高（avg10 ≥ 12%，执行器拒绝）或上升 ≥ 8 点（执行器停止）；
- 磁盘 swap I/O 慢、换入延迟不可接受（实测 10.8–13.2 s / 384 MiB）；
- 内存主要是 shmem / slab / page tables（不可回收；shmem 只有删文件才释放）；
- 目标要求丢弃热缓存或换出活跃 anon（违反“保护应用/数据/功能”）；
- 机器已处于持续 swap 压力（SwapCached 3.97 GiB、磁盘 swap 28.7 GiB 已用）——内核本来就在回收，软件边际收益小。

## 5. 失败样本与异常（全部保留）

1. **file 臂跳过**：t0 `inactive_file=0`，file-first 引擎无对象可回收（`skipped: no inactive_file`）。原因：内核在 12 s age 内已自然回收 fixture 的 128 MiB 文件页。
2. **run 1 anon 臂跳过**：脚本按 `inactive_anon` 计算预算，MGLRU 下 t0 `inactive_anon=0`，预算为 0；已停止并修正为 resident anon × 50% 后单独重跑（run 2）。run 1 的 control/file 数据保留，run 2 的 anon 数据保留；三臂顺序执行，非交织。
3. **ZRAM 无增长**：三臂 ZRAM `orig/compr/used` 全程不变；换出落到磁盘 swapfile2。`net_physical_estimate` 按 anon 下降 − ZRAM 增长计算（181.38 MiB），但换入延迟是磁盘级（10.8 s / 384 MiB）。
4. **t30 PSI 上升**：anon 臂 t30 PSI 10.68（+8.35 点），发生在动作结束之后；执行器运行期间 PSI 未变（2.33）。
5. **t300 MemAvailable 噪声**：control −19.0、file −1,199.48、anon +447.75 MiB；t300 的 MemAvailable 变化不能归因给软件。
6. **机器高 swap 压力**：SwapCached 3.97 GiB、磁盘 swap 已用 28.7 GiB、PSI 2–16%；control 臂自然换出 315.71 MiB anon，说明内核本来就在做匿名页换出。

## 6. 8 个问题的回答

### 1) 当前软件究竟满足了原始需求中的哪些条款？

- **F-01 中文原生 GUI + 真实内存数据**：满足（R11 真机 Hyprland 输入/托盘/设置恢复 VERIFIED；真实 `/proc/meminfo`、ZRAM、PSI 数据）；Windows 3.5.2 视觉对照历史已执行（隔离 GitHub Runner 采集截图并生成比较证据），控件几何 184/184 PASS、最大偏差 1.5 px，但整页 1:1 像素一致性 **NOT PASS**（`docs/RELEASE-READY.md`、`docs/UI_FIDELITY_TEST_PLAN.md`）；12 项译文差异仍 `DECISION_REQUIRED`。
- **F-02 手动回收**：部分满足。M0 全局页缓存回收（`drop_caches=1`）真机 VERIFIED；per-scope file-first 均衡清理真机 VERIFIED（R8-R8 immediate scope inactive_file −147 MB，CI [−278, −16]）；PAGEOUT（M1）真机执行 VERIFIED 但净收益 **FAILED**（保持 opt-in 默认关）；R12 anon 回收执行器真实执行 VERIFIED（受控 fixture，6/6 批，immediate anon −181.38 MiB），但默认关、opt-in、未接入 GUI 一键入口、未在真实用户应用上执行。
- **F-03 透明恢复影响说明与错误信息**：满足（取消授权/认证失败/错误身份零副作用；结果三段式 + `causal_attribution=none`；R12 停止原因双语文案）。
- **F-04 可恢复设置与操作历史**：满足（事务写 schema 2、损坏/未来 schema 备份恢复；R11 真机验证）。
- **F-05 可选自动执行和冷却保护**：工程满足（默认关、冷却/滞回/PSI 守卫、受控 fixture 12 tests）；真实自动执行 **NOT VERIFIED**。
- **F-06 ZRAM 只读状态**：满足（只读展示；不 swapoff；不修改 ZRAM 配置）。
- **F-07 Arch 安装/卸载/发布包**：工程满足（production-release 构建、安装器预检查、沙箱安装→回滚→重装 VERIFIED）；真实系统安装/回滚/重装 **VERIFIED**（R11 §8 第 1–10 项；`docs/R11-INSTALL-PLAN.md` §8、`docs/R11-FINAL-ACCEPTANCE.md` §7.1/§8.4/§8.5）；发布仍暂停。
- **非功能/约束**：GPL-3.0-or-later + Henry++ 署名、GUI 禁 root、系统写操作白名单、不主动杀进程、不承诺系统速度完全无影响、drop_caches 非日常优化、256/512 MiB/1 GiB 是请求上限不是承诺、精确 app scope 校验、内存差异是观测值不是因果测量、区分页缓存回收与匿名内存压缩——均已满足；低常驻资源未量化（NOT VERIFIED）。

### 2) 哪些核心要求仍未达到？

- **核心目标“一键真实降低物理内存（16 GB → 约 8–9 GB）”未达到**：production-release 默认一键只做 file-first（只动文件页）；M0 只动页缓存；PAGEOUT 净收益 FAILED；R12 anon 原型默认关、未接入 GUI 一键入口、只在 384 MiB fixture 上验证，未在真实用户应用上执行；16 → 8–9 GB 未在真实工作负载上实现。
- 真实用户应用上的匿名页回收未验证（数据完整性/延迟/PSI 影响未知）。
- 真实系统安装/回滚/重装已在 R11 完成并 VERIFIED（R11 §8 第 1–10 项）；R12 未重复执行。
- 真实自动执行未验证（自动规则默认关）。
- 真实应用协作释放 BLOCKED（无带官方外部接口的应用；不注入/不强制 GC）。
- Windows 3.5.2 视觉对照历史已执行，但整页 1:1 像素一致性 NOT PASS（几何 184/184 PASS，最大偏差 1.5 px）；12 项译文差异 `DECISION_REQUIRED`。
- 低常驻资源未量化。
- R12 anon 未接入 GUI 一键入口/自动规则（`anon_enabled=0` 默认关）。

### 3) 是否存在尚未开发的真实物理内存回收机制？

- 已核对：cgroup v2 `memory.reclaim` + `swappiness>0`（**R12 已实现**，per-scope anon → ZRAM/swap，默认关）；`memory.high` 限流脉冲（**候选，未实现**：session 层 `memory.high` 属主 root，需新授权模型；per-scope 版本可无特权但需恢复 watchdog 与 GUI 设计；ADR-0009 实测 +1.06 GiB 瞬时、1 分钟回落 ~40 MiB）；DAMON/DAMOS（sysfs 仅 root；`pageout` 与已失败 PAGEOUT 同源，`cold` 只是冷标记，`DAMON_RECLAIM` 是内核持续策略而非一键动作——**淘汰**）；MGLRU（已启用，内核使能器，不是独立回收接口）；MADV_COLD（冷标记，R8 实测 RSS/Swap 不变——**淘汰**）；MADV_PAGEOUT（已失败，不重复）；MADV_FREE/MADV_DONTNEED（数据风险——**拒绝**）；zswap（运行时 `enabled=N`，需改内核参数——**淘汰**）；KSM（`run=0`，需 root + 应用 `MADV_MERGEABLE`——**淘汰**）；应用级外部释放（glibc/jemalloc 只能进程内调用；JVM/Electron/Firefox/Node 的释放命令是强制 GC 或进程内 UI——**unsupported**）。
- **结论**：没有发现其他“无需新特权/系统配置、可外部合法调用、能新增物理释放”的机制；唯一新增并已实现的是 per-scope anon reclaim；第二候选是 `memory.high` 脉冲（需授权设计，未实现）。

### 4) 新机制相比当前 production-release 增加了多少实际收益？

- **即时（immediate）**：anon 臂 scope anon −181.38 MiB、scope file −16.16 MiB、MemAvailable +106.8 MiB、ZRAM 0、`net_physical_estimate` 181.38 MiB；6/6 批、192 MiB requested/accepted、`stop=budget_met`、无守卫触发。control 臂 immediate 0；file 臂因 `inactive_file=0` 跳过（0）。
- **t300**：anon 臂 scope anon −377.22 MiB vs control −315.71 MiB（增量约 61.5 MiB）；MemAvailable +447.75 vs control −19.0（噪声主导，不能归因）；ZRAM 三臂均 0 增长。
- **相对 production-release 的增量**：production-release 的 file-first 只能回收文件页（R8-R8：immediate scope inactive_file −147 MB；MemAvailable 无稳定净增）；R12 anon 增加了**匿名页回收**能力——在 384 MiB fixture 上即时多回收 181.38 MiB anon（+16.16 MiB file），这是 file-first 做不到的。但收益受冷 anon 池限制，且本机换出落到磁盘 swap（ZRAM 未增长），代价是 10.8 s / 384 MiB 的换入延迟；t300 时内核自然换出已追上大部分（control 315.71 MiB），持续增量仅约 61.5 MiB。
- **不能宣称**：一键释放 8 GB、MemAvailable 持续净增、ZRAM 压缩节省（本机 ZRAM 未增长）。

### 5) 在什么内存构成和工作负载下可以接近 16 GB 降至 8–9 GB？

- 见 §4.4：AnonPages 8–10 GiB 且大部分冷（空闲应用/后台）、Cached 2–4 GiB 且大部分冷、Shmem/SUnreclaim/PageTables/KernelStack 合计 < 1.5 GiB、ZRAM 压缩比 ≥ 3:1 且有空间、磁盘 swap 有空闲、PSI < 5%、工作负载空闲/后台、用户接受把空闲应用换出到 ZRAM（不是磁盘）且不要求秒回。例：换出 8–9 GiB 冷 anon 到 ZRAM（净 5.7–6.4 GiB）+ 丢弃 2–3 GiB 冷文件 → 7.7–9.4 GiB → 16 → 7–8.3 GiB。
- 本机当前（AnonPages 6.87 GiB、Cached 2.32 GiB、SUnreclaim 1.13 GiB、PageTables 0.36 GiB、SwapCached 3.97 GiB、磁盘 swap 28.7 GiB 已用）不满足：冷 anon 池不够，且内核已在自然换出。

### 6) 在什么情况下无法实现该目标？

- 见 §4.5：活跃工作集 > 4–5 GiB；AnonPages < 5–6 GiB；ZRAM 压缩比 < 1.20:1 或满/不可读；PSI ≥ 12% avg10 或上升 ≥ 8 点；磁盘 swap I/O 慢、换入延迟不可接受；内存主要是 shmem/slab/page tables；目标要求丢弃热缓存或换出活跃 anon（违反保护要求）；机器已处于持续 swap 压力（内核本来就在回收，软件边际收益小）。

### 7) 是否能够保护应用、数据及功能？

- **数据**：能。三臂 VERIFY 校验和全部通过（anon_ok=true、file_ok=true）；不杀进程、不冻结、不注入、不强制 GC、不丢弃匿名页数据；匿名页换出后按需换入，文件页是干净缓存可重读。
- **应用可用性**：能。无进程被信号/冻结/杀死/迁移；scope 只写自己的 `memory.reclaim`；执行器拒绝非本人 scope、swappiness 越界、anon 低于 floor、ZRAM 不可读/满/压缩比低、PSI 超限、测量缺失；粘性停止（EAGAIN/short write/write error/PSI 上升/refault 增长/ZRAM 成本增长/额外 swap-out 速率）。
- **功能/性能**：**不能完全保证**。换出 anon 到磁盘后重读 384 MiB 需 10.8 s（control 13.2 s、file 10.1 s，≈29–38 MiB/s）；被换出的应用再次访问其工作集会经历秒级卡顿。执行器的 PSI/refault/swap I/O/ZRAM 成本守卫能限制伤害，但不能保证零延迟影响；因此 anon 机制默认关闭、opt-in，不应作用于活跃工作集。文件页回收（file-first）对 fixture 的 major faults ≈0、PSI ±0.1%（R8-R8），代价较小。

### 8) 是否具备重新申请产品发布审批的条件？

- **不具备。发布保持 PAUSED**（PR #56 保持 Draft，未转 Ready、未合并、未 tag、未 Release、未关闭旧 PR）。
- 原因：16 → 8–9 GB 未达到；production-release 默认一键只做 file-first；R12 anon 是默认关闭的 opt-in 原型，未接入 GUI 一键入口，未在真实用户应用上验证；真实自动执行 NOT VERIFIED；真实应用协作 BLOCKED；Windows 3.5.2 整页 1:1 像素对照 NOT PASS（历史已执行）；低常驻资源未量化。
- 重新申请前需要：真实用户应用上的 anon 回收验证（数据完整性 + 换入延迟 + PSI/refault）；GUI/授权设计（opt-in 入口、默认关、明确影响说明）；对 16 → 8–9 GB 目标的产品决策（基于 §4 容量模型，可能需要调整目标或明确适用条件）；Owner 批准。

## 7. 结论

- R12 找到了并实现了唯一无需新特权/系统配置的新物理回收路径：per-scope `memory.reclaim` + `swappiness>0`（匿名页 → ZRAM/swap），默认关闭、opt-in；受控 fixture 实验真实执行成功（6/6 批，immediate anon −181.38 MiB，net_est 181.38 MiB，数据完整）。
- 但本机 ZRAM 未增长（换出落到磁盘 swap），换入延迟 10.8 s / 384 MiB；t300 内核自然换出已追上大部分（control −315.71 MiB vs anon −377.22 MiB），持续增量约 61.5 MiB；MemAvailable 只有 immediate +106.8 MiB 可归因，t300 被噪声主导。
- 16 → 8–9 GB 在本机当前构成下不能在不换出活跃工作集/不丢弃热缓存的前提下实现；只有在冷 anon 池大、ZRAM 比例高、PSI 低、工作负载空闲的条件下才可能接近。
- 发布保持暂停；R12 代码/测试/构建/实验数据在独立分支 `feat/r12-anon-reclaim` 的 Draft PR 中，不影响已安装 production-release。

## 8. 构建与测试结果

| 项 | 命令 | 结果 |
|---|---|---|
| 构建 | `bash scripts/zam-build.sh .` | OK；输出 `build/memreduct_zamak-b63501964efc4e5d89e1f6901fe739fe38a3071e9120506753e257174f20e87c`，SHA-256 `5698e4a3b299a055fbc1881b516b95d2397d776144103a4d0b152ee17c376f04` |
| 符号 | `nm -C <binary>` | `mr_anon_reclaim_run`、`mr_sched_estimate_scope_anon`、`mr_sched_execute_scope_anon`、`mr_sched_execute_scope_anon_ex`、`mr_production_clean_enabled` 均为 `T` |
| 项目校验 | `python3 scripts/verify_project.py` | PASS（34 required files） |
| 单元测试 | `python3 -m unittest tests.test_r12_anon_reclaim tests.test_r9_scheduler tests.test_r10_auto_rules tests.test_r11_auto_acceptance tests.test_balance_reclaim tests.test_publication_hygiene` | **97 tests OK**（skipped=2） |
| 脚本语法 | `python3 -m py_compile scripts/r12_anon_experiment.py` | OK |
| 卫生检查 | 新文档/JSON/源码扫描本机账号、挂载前缀、主机名 | OK（无命中） |
| 遗留检查 | `systemctl --user list-units 'app-r12-*'` + `ps` | 无遗留 fixture scope/进程 |

- 构建产物是 R12 分支的本地构建，未安装、未替换已安装 production-release（`/usr/bin/memreduct-zamak` 等保持 R11 哈希不变）。
- 测试覆盖：`tests/test_r12_anon_reclaim.py` 23 tests（ASan/UBSan C harness：默认值、写入格式、swappiness=0/201 拒绝、小 anon、ZRAM 不可读/低压缩比/满、PSI 高、测量缺失、EAGAIN/short/EPERM、PSI 上升、refault、ZRAM 成本、swap-out 速率、scheduler 默认关闭/仅显式启用/文件优先/守卫拒绝映射）；`tests/test_r9_scheduler.py`、`tests/test_r10_auto_rules.py`、`tests/test_r11_auto_acceptance.py`、`tests/test_balance_reclaim.py` 回归通过；`tests/test_publication_hygiene.py` 3/3 通过。
