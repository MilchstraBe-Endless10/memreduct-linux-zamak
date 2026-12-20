# R9.1 验收报告 — 真实回收效果闭环与产品化

- 日期：2026-12-18
- 分支：`feat/r9-1-real-effect-closure`（base=PR #52 HEAD `a973009`）
- Draft PR：见链接（base=`feat/r9-unified-reclaim`）；不自动合并

> **R9.2 测量方法限制勘误**：本报告 Task A 所依据的 R9.1 实验脚本在事后审计中
> 发现取证缺陷（请求紧后快照被重读后读数覆盖、SHA-256 未做前后真实比对、
> write 返回值未记录、请求字节数口径错误）。原数据/数字未改动，但相关 Task A
> 结论受“测量方法限制”，不能作为请求紧后即时结果的准确证据，也不能用 R9.2
> 新代码追认；详见 `docs/R9-1-AB-RESULTS.md` 末尾勘误与 `docs/R9-2-ACCEPTANCE.md`。

## 状态总表

| 任务 | 项 | 状态 |
|---|---|---|
| A | scope-slab 估算与真实可回收量相符性 | **FAILED**（估算 66 MB vs 实收 0.2 MB，EAGAIN 实证） |
| A | memory.reclaim 回收目标 scope 的 slab | **FAILED**（slab_reclaimable Δ=0，两轮一致） |
| A | memory.current 下降 | **FAILED**（0.2 MB，噪声级） |
| A | dentry/inode 重建成本 | **NOT VERIFIED**（无回收发生，无从重建） |
| A | 应用重访问代价 | **NOT VERIFIED**（同上） |
| A | 与文件页重复记账 | **VERIFIED**（无重复：file Δ=0） |
| A | 处置：scope-slab 取消默认候选 | **VERIFIED**（`cfg->slab_enabled=0`，代码+测试同步） |
| B | 真实应用协作释放 | **BLOCKED**（首次真实应用执行需 Owner 批准；本机无带官方外部接口的应用——如实标记，不伪造） |
| B | fixture 协作后端 | **VERIFIED**（R9 已交付，4/4 测试保持绿） |
| C | GUI 完整产品化 | **VERIFIED**（协作状态行接线+构建+Xvfb 冒烟；smart 面板实为真实 planner 链；file/slab 分列已有） |
| C | 一键智能清理 | **VERIFIED**（smart_open→真实 diagnostics→planner.plan→balance 引擎执行链已存在并被构建验证） |
| D | 集成复审 | **VERIFIED**（4 个默认 gate 全 OFF、helper root 检查在、调度器单 (mech,scope)/轮、1114 测试全绿） |
| D | 发现并修复的真实缺陷 | **VERIFIED**：R9 调度器测试对无 zram 遥测的 CI runner 假设错误（执行器 fail-closed 是正确行为，测试已改为容忍+保持不伪造断言） |

## 环境事故（如实记录）

/tmp tmpfs 两次写满（100%，非本项目日志，其他会话的 portal-mon.log 1.6 GB、
qq 系列 ~2 GB）→ zam builder 系列测试 18 errors（ENOSPC）。未删除他者
文件；以 `TMPDIR=$HOME/tmp-r91` 完成全量测试（**1114 OK**）。

## CI

- 本 PR：见 checks（16 项矩阵）
- 首轮 CI 曾红：R9 调度器测试在无 zram 设备的 runner 上失败（执行器
  fail-closed=正确行为）→ 拆分决策逻辑（estimate 模式）与执行断言（容忍
  诚实停止、保持"不伪造"断言）→ 修复提交 `824283a`/`a973009`

## 交付物

- `scripts/r9_1_slab_verify.py`（Task A 实验，四口径分离）
- `docs/R9-1-AB-RESULTS.md` + `docs/R9-1-SLAB-DATA.json`
- `native/scheduler.{c,h}`（slab_enabled 默认 0）、`tests/test_r9_scheduler.py`
- `src/main.zm`（协作状态行）+ `native/app_coop.{c,h}`（mr_coop_gui_optin_count）
- `docs/R9-1-PRODUCT-STATUS.md`
- 本文件

## 最终六问

1. **Slab 到底能增加多少真实回收能力？** 在本机内核状态下：**≈0 可归因
   增量**。slab_reclaimable 的 scope 通道回收被 EAGAIN + 内核自回收淹没
   （估算 66 MB vs 实收 0.2 MB）。全局 drop_caches=2 未批准未测。
2. **应用协作是否比单纯文件页回收更有效？** fixture 层面可行（malloc_trim
   归还真实物理页）；真实应用待批准后验证——当前无法宣称更有效。
3. **多机制调度是否优于 R8？** 调度器语义更完整（机制仲裁+单候选+诚实
   记账），但**默认行为等同 R8**（slab 降级 opt-in 后唯一默认机制就是
   file-first）——"优于"仅在机制间有真实多选时才成立，本轮实测不支持
   宣称。
4. **GUI 是否具备完整一键智能清理体验？** **VERIFIED**——分析(真实
   诊断)→规划(真实 planner)→执行(真实引擎)→结果(四口径+原因)已全链
   真实；本轮补协作状态行。
5. **哪些机制可正式默认启用？** 仅 file-first（文件页优先）。slab 降
   opt-in；全局与协作与 PAGEOUT 均默认关。
6. **与 3.5.2 的实际功能差距？** 托盘曲线图、自动清理规则编辑器、
   per-app 协作释放的真实应用支持（见 PRODUCT-STATUS §差距）。
