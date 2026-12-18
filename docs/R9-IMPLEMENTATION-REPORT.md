# R9 实施报告 — 多机制智能内存回收引擎与产品集成

- 日期：2026-12-18
- 分支：`feat/r9-unified-reclaim`（base=main @ `0ae2100`，53 提交）
- 统一集成 Draft PR：**#52 → main**（16/16 checks PASS）；取代堆叠链
  #45–#51 与功能 PR #40–#43（处置见 §F）
- 纪律：无 PAGEOUT 执行、无 drop_caches 实跑、无 Swap/ZRAM/PAM/Polkit
  变更、无杀进程、M1 gate=0 不变、未合并任何 PR

## 各线状态

| 线 | 交付 | 状态 |
|---|---|---|
| A 内核回收能力扩展 | helper `slab` action（drop_caches=2，代码+测试，`MEMREDUCT_TESTING` 实写 `2` 验证）；scope-slab 候选（`slab_reclaimable×50%` 并入调度器估计，同一内核通道无新权限面）；drop_caches=2 与 =1 的区别已记录（1=页缓存，2=dentry/inode slab）；能力探测=gate 函数 | **VERIFIED**（代码+测试）；真实全局 slab 回收=**BLOCKED**（待 Owner 单独批准+安装接线） |
| B 应用协作式释放 | `native/app_coop.c|.h` 适配器（TRIM 协议，5 类结果分离：physical/logical/swap/disk-cache/refuse）；参考后端=真实进程 glibc `malloc_trim(0)` over unix socket，4/4 测试过（含 UNSUPPORTED/SWAPPED 不计入物理、不可达=诚实报告） | **VERIFIED** |
| C 统一智能调度器 | `native/scheduler.c|.h`：注册制（5 机制）、按最大安全估计选机制、每机制独立 gate/预算、单轮单 (机制,scope)、低收益停、压力恶化停、冷却、requested≠accepted≠freed 记账、PAGEOUT 不注册；6/6 测试（含活跃集保护、PSI 上限拒绝）；经真实 balance_reclaim 写路径端到端跑通 | **VERIFIED** |
| D GUI 产品化 | 均衡清理结果文本接线 ZRAM 实占 + MemAvailable 观测值 +「机器波动≠软件释放量」+「持续收益尚未验证」；二进制构建+Xvfb 冒烟通过；stop/reject 原因用户文案（`mr_sched_stop_text` zh/en）随调度器交付 | **VERIFIED**（真实接线+构建+冒烟） |
| E 自动化效果回归 | `scripts/r9_effect_regression.py`（复用 R8 测量法，`--mechanism` 参数化 file-first/slab/app-coop/scheduler；基线有效性检查+无效样本保留）；确定性逻辑测试入 CI | **VERIFIED** |
| F 集成与交付 | PR 链实查（#40–#43→main 未 draft；#45–#51 线性堆叠 draft）；本 PR=统一候选（53 提交，全部 R8 修复保留）；ABI/gate/安装事务未动 | **VERIFIED**（16/16） |

## 旧 PR 处置方案（待 Owner 批准本 PR 后执行）

- #40、#41、#42、#43（→main，OPEN 非草稿）：内容已全部包含在本候选中 → 关闭，备注 superseded by #52。
- #45–#51（堆叠 Draft）：线性栈已折叠进本候选 → 逐个关闭，备注 superseded by #52。
- 不删除任何分支。

## 最终验收八问

1. **新增了哪些真正可运行的内存回收机制？**
   ①scope 级 slab 感知估计（同一 `memory.reclaim` 通道，冷估计纳入
   `slab_reclaimable×50%`）；②应用协作式释放适配器+参考后端
   （malloc_trim over socket，真实进程实测）；③统一智能调度器（注册制
   多机制仲裁，真实跑通）；④helper slab 后端（drop_caches=2，代码+测试，
   未安装未执行）。
2. **哪些能归还物理内存而不是转移到 Swap？**
   scope 文件页与 slab（memory.reclaim：页直接回 free/页缓存）；协作式
   malloc_trim（glibc 归还给 OS 的实测字节数）。都**不**经过 Swap；
   SWAPPED 类回复被调度器显式排除在物理口径外。
3. **哪些适合默认一键清理？**
   scope 文件页优先（现引擎默认路径）+ scope slab 估计（本轮新增，同一
   通道同一权限）。全局 drop_caches=1/2 仍需特权+Owner 批准，不适合默认。
4. **哪些需要应用协作？**
   Electron/浏览器/JVM/IDE 的内部缓存：除其自身暴露的官方接口外均不可外部
   触达——适配器只对 opt-in socket 生效，无接口=如实标「不支持」。
5. **相比 R8 新增了什么产品能力？**
   多机制仲裁（slab 纳入候选容量）、协作式释放通道（首个官方接口路径）、
   可读原因文案、结果文本的机器观测上下文（ZRAM 实占/MemAvailable+
   诚实注记）。
6. **GUI 是否已真实接线？**
   是——`bal_policy_result_text` 实际调用 `mr_zram_gui_mem_used` 与
   `mr_mem_available_bytes`，随 zam build 构建并通过 Xvfb 冒烟。
7. **是否形成统一可发布候选？**
   是——PR #52（→main，53 提交，16/16 CI），含 R8 全部有效修复；
   合并等 Owner 批准。
8. **哪些仍缺真实效果证据？**
   全局 slab 回收（BLOCKED：未批准未安装）；协作式释放对真实应用
   （暂无带官方接口的真实应用，fixture 证明架构）；多机制调度的长期
   A/B（框架已备，本轮仅 file-first/slab 通道经实机验证）；任何
   「持续收益」（文本已如实标注未验证）。

## 测试与 CI

- `python3 -m unittest discover -s tests`：**1101+ OK**（新增 11 项：
  调度器 6、协作 4、回归框架 1）
- `zam check .` OK、`zam build .` OK、`bash -n` OK、pub-hygiene OK
- PR #52 CI：**16/16 PASS**
