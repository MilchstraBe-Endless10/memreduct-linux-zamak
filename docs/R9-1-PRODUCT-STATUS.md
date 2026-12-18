# 产品状态（R9.1）

- 更新：2026-12-18（R9.1 真实效果闭环）
- 数据来源：R9-1 slab 实测、R8-R7/R8-R8 实测链

## 当前默认一键清理能力（真实可用）

| 能力 | 状态 | 真实证据 |
|---|---|---|
| 文件页优先均衡清理（per-scope，swappiness=0） | **默认引擎**；老化后的冷文件页可全量回收（R8-R8：537 MB→0）；新鲜缓存被内核 workingset 保护拒绝（R9-1 EAGAIN 实证） | R8-R8 §AB + R9-1 §AB |
| scope-slab 估计 | **已降级为 opt-in**（R9-1 判定：估算与真实回收不符，slab Δ=0） | R9-1 §AB |
| PAGEOUT（M1） | opt-in，默认 gate=0；R8-R7 实测整机净收益不成立、切回延迟 +196 ms | R8-R7 |
| 应用协作式释放（malloc_trim 参考后端） | 架构 VERIFIED；真实应用=**BLOCKED**（首次执行需 Owner 批准；当前机器无带官方外部接口的应用） | R9-1 §B |
| 全局 drop_caches=1/2 | gate=0；helper 代码+测试就绪，未安装未执行 | R9 §A |

## GUI（真实数据接口）

- 智能清理面板：真实 planner.plan（诊断模块 SysSummary → 规划器），mock 仅
  作初始占位且带 source=mock 标记（仅测试模式）
- 结果行：请求量 / 实测离开 cgroup 量 / 停止原因 / ZRAM 实占 / MemAvailable
  （带"机器波动≠软件释放量"注记 + "持续收益尚未验证"）
- 高级面板新增：协作式释放状态行（真实 socket 目录探测，无伪造兼容）
- 可回收估算：file/slab 分列（capacity ledger），slab 行随 R9-1 判定降级

## 已知差距 vs Windows Mem Reduct 3.5.2

- 3.5.2 的多区域组合清理（working set/standby list/modified list）在 Linux
  的对应物是页缓存+slab——前者已实现，slab 因 R9-1 实测降级
- 3.5.2 系统托盘即时图表：Zamak 有 tray + 压力行，曲线图未做
- 3.5.2 自动清理规则（定时/阈值）：引擎就绪、默认关闭、无 UI 编辑器
- "Empty working set"（逐进程）：Linux 等价是 per-scope memory.reclaim，
  语义差异已记录；逐进程协作式释放需官方接口
