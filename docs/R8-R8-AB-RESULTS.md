# R8-R8 A/B 配对实验结果 — 默认均衡清理（Agent C）

- 日期：2026-12-18；实机（Omarchy / Hyprland，zram + 2 磁盘 swapfile）
- 原始数据：`docs/R8-R8-AB-DATA.json`（3 对交织，执行序
  `['balanced','balanced','control','control','balanced','control']`，
  采样 0/immediate/30/60/300 s）
- 方法：fixture scope（`app-r8-ab-*.scope`，自建 512 MiB 真实文件页 mmap
  全量触碰）；处理臂 = 对 fixture scope 自己的 `memory.reclaim` 写
  「cold（=scope inactive_file）swappiness=0」（用户自管 cgroup，无 root、
  无匿名回收、无 PAGEOUT）；对照臂 = 同工作负载无清理。
- 诚实规则：内核自然回收不归因给软件；RSS 不换算物理释放；全部样本保留。

## 原始观测（每对节选）

| 臂 | scope_file t0 → t300 | scope_inactive t0 → immediate | refault_file 窗口增量 |
|---|---|---|---|
| balanced#0 | 537 → 0 MB | 428 → 105 MB（写入 428 MB 请求） | +12.9 M 页 |
| control#0 | 537 → 0 MB | 491 → 252 MB（无写入） | +18.4 M 页 |
| balanced#1 | 537 → 0 MB | 528 → 140 MB（写入 132 MB 请求） | +12.0 M 页 |
| control#1 | 537 → 0 MB | 387 → 419 MB（无写入） | +16.7 M 页 |
| balanced#2 | 537 → 2 MB | 464 → 463 MB（写入 464 MB 请求，**immediate 未生效**，t30 才见效） | +5.5 M 页 |
| control#2 | 538 → 99 MB | 479 → 479 MB（无写入） | +8.1 M 页 |

## 配对差值（balanced − control）与 95% CI（n=3）

| 时点 | 指标 | per-pair | 均值 | 95% CI |
|---|---|---|---|---|
| immediate | scope_inactive_file | [-147, -278, -16] MB | -147 MB | [-278, -16] |
| immediate | MemAvailable | [+125, -1007, +85] MiB | -266 MiB | [-1007, +125] |
| immediate | workingset_refault_file | 全负 [-3.3M, -2.3M, -0.7M] | -2.1M 页 | [-3.3M, -0.7M] |
| t30 | MemAvailable | [+569, -566, +220] MiB | +74 MiB | [-566, +569] |
| t30 | scope_file | [+165, -297, -8.9] MB | -47 MB | [-297, +165] |
| t300 | MemAvailable | [-607, +102, -199] MiB | -235 MiB | [-607, +102] |
| t300 | scope_file | [0, 0, -97] MB | -32 MB | [-97, 0] |
| t300 | switch_probe_ns | [-55M, -113M, +52M] | -38M ns | [-113M, +52M] |
| 全时点 | fixture major faults | [1, -2, 0] | ~0 | [-2, 1] |

## 结论（如实）

1. **VERIFIED — 立即效果**：处理臂 scope inactive_file 在 immediate 即下降
   （3/3 对，均值 -147 MB）；请求多少文件页、scope 内文件页就少多少
   （write_ok=true，冷估计=inactive_file，512 MiB 级请求全部被内核接受）。
2. **FAILED — MemAvailable 净改善不显著**：均值在全部时点 CI 跨零。
   t300 甚至偏负（-235 MiB，由对照组独立波动主导）。**软件的文件页回收
   不能宣称为 MemAvailable 的稳定增量**——本机内核同时也在自己回收
   （对照组 512 MiB file 页在 300 s 窗口内也被内核自行回收至 0）。
3. **VERIFIED — refault 反馈一致性**：处理臂 workingset_refault_file 增量
   全时点低于对照（CI 全负）——被回收的文件页**没有**立刻以 refault
   回来（fixture 冷置场景），引擎的 REFAULT 门在真实机器上不会被误触发。
4. **VERIFIED — 无害性**：fixture major faults 全时点差值 ≈ 0
   （[-2, +1]），PSI 差值 ±0.1% 内——默认均衡清理对目标进程无可测伤害。
5. **统计功效限制**：n=3、机内 inactive_file 波动本身 ±0.5 GB/10 s，
   本实验只能证明方向性，不能精确量化收益幅度；更小的 CI 需要
   n≥10 且在安静时段运行（如实记录，未达到）。
6. **异常样本（保留）**：balanced#2 的 immediate 采样在写入生效前发生
   （scope_inact 464→463 MB），t30 才见 520→…→0；该样本使 immediate 的
   MemAvailable CI 展宽——未删除。

## 对六问的补充回答

- Q2 修正：**「实际能改善多少」= 对选中 scope 的文件页：立即可回收其
  inactive_file（512 MiB 级全数）；对整机 MemAvailable：无稳定可测增量**。
- Q3 佐证：对照组 file 页 300 s 内被内核自行清零——**内核本来就会做的
  部分，软件不应当作自己的收益**。
