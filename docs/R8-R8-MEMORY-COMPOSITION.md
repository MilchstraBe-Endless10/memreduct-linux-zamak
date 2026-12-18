# R8-R8 内存构成诊断（Agent A）— 实机数据

- 日期：2026-12-18；只读采样；meminfo 单位 kB、memory.stat 单位字节

## 整机总量（与系统上任意应用无关的存量）

| 项 | 值 MiB |
|---|---|
| MemTotal | 15810.48 |
| MemAvailable | 2701.32 |
| AnonPages | 6375.41 |
| Active(anon) | 2962.2 |
| Inactive(anon) | 3443.0 |
| Active(file) | 827.19 |
| Inactive(file) | 2193.17 |
| Cached | 3095.56 |
| Shmem(tmpfs) | 87.71 |
| Slab | 1668.96 |
| SReclaimable | 627.58 |
| SUnreclaim | 1041.38 |
| PageTables | 552.09 |
| KernelStack | 87.29 |

## ZRAM（字节单位已修正）

- disksize 16.58 GB；orig 5798.14 GB；压缩后 1660.56 GB；实占 1695.04 GB；**ratio 3.49**

## 磁盘 Swap

| 设备 | 类型 | 已用 GB | 总量 GB |
|---|---|---|---|
| /swap/swapfile | file | 7.09 | 16.19 |
| /dev/zram0 | partition | 5.78 | 16.19 |
| /swap/swapfile2 | file | 22.75 | 33.55 |

## 应用归因（仅 leaf scope，父 slice 不重复计入）

- leaf scope 数：57
- leaf anon：**4.65 GB**
- leaf file：2.26 GB（其中 inactive_file 1.55 GB、active_file 0.71 GB）
- leaf memory.current 合计：7.91 GB
- app.slice 父层 memory.current（仅参照，不入合计）：8.05 GB

## 内核自持内存（不可归因给任何应用）

Slab 1668.96 MiB（SReclaimable 627.58 + SUnreclaim 1041.38）、PageTables 552.09、KernelStack 87.29、Shmem 87.71 MiB（tmpfs：只有删除文件才释放）。

## 可安全回收估计（存量口径）

| 来源 | 估计 | 内核本会怎样 |
|---|---|---|
| leaf scope inactive_file | **1.55 GB** | 内存压力下内核本来就会逐出（先于 swap 匿名页，swappiness=0 时唯一对象）|
| SReclaimable × 50%（保守折半）| 0.33 GB | 内核在分配压力下本可回收 |
| **合计上限估计** | **≈ 1.88 GB** | — |

**注意**：这是「可发起回收请求」的量，不是用户可感知的 MemAvailable 增量；
回收产出率由引擎的 min_yield/NO_GAIN 门实测反馈（见 AB 报告）。

## 10 秒窗口增量（存量 vs 增量分离）


- app_attribution_kib.leaf_anon: -0.09 GB
- app_attribution_kib.leaf_file: -0.233 GB
- app_attribution_kib.leaf_inactive_file: -0.067 GB
- app_attribution_kib.leaf_active_file: -0.165 GB
- app_attribution_kib.leaf_memory_current: -0.326 GB
- app_attribution_kib.app_slice_parent_memory_current: -0.305 GB
- 每窗口 leaf_inactive_file 增量：-0.07 GB（机内文件页波动本身就有数百 MB/10s —— **单点 MemAvailable 对比不可作为软件收益证据**）
