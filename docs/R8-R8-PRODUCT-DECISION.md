# R8-R8 产品决策 — 默认均衡清理与智能内存管理（Agent D+E）

- 日期：2026-12-18
- 输入：内存构成诊断（实机）、回收引擎审计、A/B 配对实验（实机）、
  R8-R5..R7 验收链。

## 六个必答问题（基于实机数据）

### 1. 这台机器到底有多少内存可以安全回收？

**存量口径（当前快照）**：leaf scope inactive_file ≈ **0.96–1.55 GB**
（两次采样波动）+ SReclaimable 保守折半 ≈ 0.33 GB → **可发起回收请求的
上限估计 ≈ 1.3–1.9 GB**（MemTotal 15.44 GiB 的 8–12%）。

**但必须诚实**：
- 机内 inactive_file 本身以 **数百 MB/10 s** 的幅度自然波动——内核一直在
  自己回收。软件的可宣称收益只能是「请求后短窗口内 scope file 页的即时
  下降」（A/B 实测：512 MiB file 页被完整回收，scope_file → 0），
  不是 MemAvailable 的长期增量。
- Shmem 1.67 GB 只有删除文件才释放，SUnreclaim 1.02 GiB 不可回收，
  PageTables 552 MiB 属内核记账。**不存在 7–8 GB 的可回收空间**——
  磁盘 swap 上已有的 28 GB 是已换出的历史，读回来反而更慢。

### 2. 默认均衡清理实际能改善多少？

见 `docs/R8-R8-AB-RESULTS.md` 实测。核心：**文件页回收本身高效且完整**
（inactive_file 即回收源，swappiness=0），但对 MemAvailable 的净改善
被内核自然回收与系统持续 swap 活动部分掩盖。引擎的低收益停止门
（min_yield）在真实机器上是必要的保护。

### 3. 哪些内存是 Linux 内核本来就会自动回收的？

- **全部 inactive_file**（本文采样 1.78–2.47 GiB 波动）——内核在
  watermark 压力下自己逐出；
- SReclaimable 的大部分（dentry/inode cache 压力下自动裁剪）；
- ZRAM 内的压缩页（换出路径自动管理）。
软件的价值**不是**「比内核多回收」，而是「在用户主动要求时、把回收
集中在明确选定的应用 scope 上、并把结果与理由如实反馈」。

### 4. 哪些情况清理反而有害？

- 目标 scope 的 active_file 占比高（活跃使用中）→ refault 风暴
  （引擎已有 `inactive < active/8` 拒绝门 + refault 预算门）；
- 冷却期内重复清理同一 scope（引擎 cooldown 门）；
- 系统压力恶化时继续回收（PSI 门 fail-closed）；
- 匿名页回收（本引擎结构性不存在；PAGEOUT 限于独立 opt-in 且
  R8-R7 实测有 196 ms 切回延迟代价）；
- **tmpfs/Shmem**：清理不会释放，除非文件被删——UI 不应把它列为
  「可回收」。

### 5. 还缺哪些真正有价值的功能？

- **回收结果的诚实解释**（为什么只有 X MiB、哪些 scope 被拒绝、原因）
  ——比数字本身更有价值；
- per-scope 应用级选择（R8-R7 已建议，GUI 基础已具备）；
- 内存构成实时视图（Agent A 模块的数据可直接驱动）；
- swap/ZRAM 健康展示（ratio、占用）——只读信息，无风险。

### 6. 下一轮应该优化什么？

- 把 Agent A 诊断模块的整机/归因数据接入 GUI（替换任何「已释放 X GB」
  式的单点 MemAvailable 断言）；
- 把引擎的 stop/reject 理由透传到 UI（现在是枚举值，需要用户可读文案）；
- A/B harness 配对逻辑与效力分析自动化（本轮按 arm 重算修正了错位）；
- **不要**再重复：PAGEOUT 收益验证（R8-R7 已完成，结论不利）、
  安装/回滚链（R8-R5 已闭环）。

## Agent D：GUI 智能清理体验设计

在现有 GUI（balance_gui/bridge 链）上增加，不新增常驻后台：

1. **实时内存构成**：读 Agent A 诊断（单次采样 <1s，按需刷新，非轮询）
   ——整机条 + 各 leaf scope 排名。
2. **应用占用排名**：leaf scope memory.current 降序 Top N + anon/file
   分色（匿名不可安全回收、文件可，颜色区分）。
3. **可回收估算**：Σ inactive_file × cold_fraction，标注「估算」。
4. **压力等级**：PSI some avg300 映射 4 档（<2 低 / 2–5 中 / 5–10 高 /
   >10 极高——极高档清理按钮给出警告）。
5. **清理前预计动作**：选中 scope + 估算量 + swappiness=0 文件页优先
   的说明（一行）。
6. **清理后实际观测**：round 结束后展示 scope_file 前后差、batches、
   stop 原因（枚举→用户可读文案）。
7. **清理无效时解释**：NO_TRIGGER（无可回收对象）/ COOLDOWN（刚回收过
   又回热）/ REFAULT（页面立刻被要回）/ LOW_YIELD（内核已经在回收，收益
   不足）/ PRESSURE（系统正在恶化，拒绝操作）——**绝不用一个模糊的
   「已释放 X GB」掩盖失败**。

禁止：为凑数字把 Shmem/SUnreclaim 计入「可回收」；把 advised/freed 混用；
后台定时清理（Deep clean 仅手动）。

## Agent E：接口契约与 3.5.2 对照

- 单写者执行：本轮全部共享文件（docs/、scripts/、native/）由单一集成者
  提交，无并发写。
- 新增接口：`scripts/r8_memory_composition.py`（只读诊断，JSON 输出），
  GUI 未来可经 std/ui 调用同一数据层（本层不含特权操作）。
- Windows Mem Reduct 3.5.2 对照表更新：
  | 3.5.2 功能 | Zamak Native 对应 | 状态 |
  |---|---|---|
  | 内存清理（多区域组合） | 默认均衡清理（per-scope 文件页优先） | 已实现+实测 |
  | 自动清理（定时/阈值触发） | 触发前置+PSI 守卫+滞回（默认不启用定时） | 引擎就绪，默认关 |
  | «空白工作集»（Empty working set, 进程级） | per-scope memory.reclaim 文件页（Linux 等价语义不同，已记录） | 已实现 |
  | 内存压缩（Windows 特有） | ZRAM 由内核管理，软件只读展示 | 只读 |
  | 启动项/服务管理 | 超范围（不做） | — |
  | tray 图表 | 现有 tray + 压力等级（D 设计） | 部分 |
- 最终产品建议：**默认均衡清理保持手动触发为默认**；自动模式保持默认关
  （与 R8 系列既定边界一致）；GUI 按 D 设计迭代；下一轮做解释性 UI。
