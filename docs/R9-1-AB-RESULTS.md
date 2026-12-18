# R9.1 Task A — Slab 真实回收验证结果

- 日期：2026-12-18；实机（zram+双磁盘 swapfile，持续压力）
- 方法：`scripts/r9_1_slab_verify.py`——fixture scope（app-r9-slab-*.scope，
  用户自管 cgroup，无 root）创建 15000 个小文件并全部 stat/read，把
  dentry/inode slab 记账进 scope 的 `slab_reclaimable`；随后一次
  `memory.reclaim "<inactive_file + slab_reclaimable×50%> swappiness=0"`
  写入；四口径分开记录：requested / accepted（写入返回）/ reclaimed
  （scope memory.current 前后差）/ MemAvailable Δ（机器观测，不归因软件）。
- 原始数据：`docs/R9-1-SLAB-DATA.json`

## 结果（两轮 + 变体试验）

| 轮 | requested | reclaimed(memory.current Δ) | slab_reclaimable Δ | file Δ | MemAvail Δ | 完整性 |
|---|---|---|---|---|---|---|
| v1（无重读干扰） | 66,126,344 B | 200,704 B | **0** | 0 | 0 KiB | 15000 文件全在 |
| v2（重排时序） | 68,529,360 B | 212,992 B | **0** | 0 | 0 KiB | 全在 |
| 变体（os.write 直写） | 67,108,864 B | — | — | — | — | **write 返回 −EAGAIN** |

## 关键发现（按任务书逐问）

1. **scope-slab 估算与真实可回收量不符 — VERIFIED（负面结论）**：估算
   66 MB，真实 reclaimed 仅 0.2 MB（0.3%）。估算量≠实际释放量，差距两个
   数量级。
2. **memory.reclaim 是否回收了 scope 的 slab — FAILED**：slab_reclaimable
   前后差 = 0（两轮一致）。
3. **memory.current 是否下降 — FAILED**：仅 0.2 MB（噪声级）。
4. **dentry/inode 重建成本 — VERIFIED（无）**：回收前后重读 15000 文件
   均 ≈0.1 s（ratio 0.9）——因为根本没有东西被回收，无从重建。
5. **应用重访问性能代价 — NOT VERIFIED**（同上，无回收发生）。
6. **与文件页重复记账 — VERIFIED（无）**：file Δ=0，两机制无重复回收。

## 机理（EAGAIN 实证）

变体试验抓到决定性证据：`memory.reclaim` 的 `os.write` 返回 **−11
EAGAIN**——内核语义="本轮没有回收任何页"。时间线：

- fixture 创建+触碰文件后 **数秒内**发起的回收请求：EAGAIN（内核
  workingset 保护拒绝回收"刚刚才用过"的新鲜缓存）；
- 等待 90 s 老化后：请求前快照显示文件页已被**内核自己**回收掉大半
  （46→13.7 MB），我们的写入再拿 EAGAIN——残余部分由后台回收拿走
  （cur Δ 13.7 MB），无法归因给软件。

与 R8-R8 对照：那个实验成功回收 537 MB 文件页，因为 fixture 是 mmap
大文件且**等待了 30 s 老化**——同一通道在"老化后的冷缓存"上有效，
在"新鲜缓存"上被内核拒绝。

## 判定

**scope-slab 机制取消默认候选资格 — 已执行**（`scheduler.c`：
`cfg->slab_enabled=0`，gate 变为 opt-in；`mr_sched_estimate_scope_slab`
保留——它是诚实的上界，但不再默认代表可回收量）。文件页优先机制
（file-first）不受影响，仍是默认引擎。
