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

## R9.2 测量方法限制勘误（不修改历史观测值）

以上 R9.1 数据与结论保留原样（`docs/R9-1-SLAB-DATA.json` 未修改），但事后
代码审计确认原 `scripts/r9_1_slab_verify.py` 存在取证缺陷，因此下列历史结论
只能标注为 **测量方法限制（measurement method limitation）**，不能用 R9.2
新代码追认旧结果：

1. **请求紧后快照被覆盖**：原脚本在 `timed_reread`/`checksum_tree` 之后再次
   执行 `s1 = scope_stat(...)`，覆盖了请求紧后的 `s1`。因此历史
   `t_after.memory_current`、`slab_reclaimable`、`file` 实际是**重读后**的
   读数，却被用于 `reclaimed` 差值；历史 `mem_available_kib` 又来自重读前
   的 `meminfo()`，同一份 `t_after` 混用了两个时间点。
2. **完整性校验未真实比对**：原脚本 `integrity.checksum_unchanged` 硬编码为
   `true`，操作前未计算 SHA-256，操作后 `checksum_tree()` 的摘要也未与任何
   基线比较。“15000 文件全在”只代表数量/可读性，不能证明 SHA-256 未变。
3. **write 返回值未记录**：原脚本用 `Path.write_text()` 写 `memory.reclaim`，
   正常路径未记录 `os.write()` 的实际返回值；只有变体试验记录了 `EAGAIN`。
4. **请求字节数口径有误**：原脚本记录 `requested_bytes = cap`，但实际写入
   字符串为 `f"{cap // 1024} swappiness=0"`，即把字节数又除以 1024；历史
   “requested 66 MB”并非实际写给内核的字节数。

受影响的结论（包括但不限于）：`slab_reclaimable Δ=0`、`memory.current Δ≈0.2 MB`、
`file Δ=0`、“完整性 15000 文件全在”以及基于这些数字的“EAGAIN + 内核自回收”
机理描述，均受上述测量方法限制；它们不能作为请求紧后即时结果的准确证据。
R9.1 据此把 scope-slab 降级为 opt-in 的产品处置保持，但本勘误不把该处置
当作已被新脚本复验的结论。R9.2 修复后的脚本改为操作前真实 SHA-256、操作后
重新计算并比较、`before_request` / `immediately_after_request` /
`after_reread` 三份独立快照、真实 write 返回/EAGAIN 记录；未重做 Slab 回收
效果实验，详见 `docs/R9-2-ACCEPTANCE.md`。
