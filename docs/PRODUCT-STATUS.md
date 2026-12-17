# 产品状态 — Mem Reduct Linux / Zamak Native

- 更新：2026-12-17（R8-R7 开工时点）
- 依据：R8-R5 真机安装/回滚/重装闭环（PR #48 CI 10/10）、R8-R6 能力
  审查与 harness（PR #49 CI 10/10）。

## 当前能力（全部有源码 + 测试 + 真机证据支撑）

| 能力 | 状态 | 说明 |
|---|---|---|
| 默认均衡清理（sync/compact 路径） | 可用，默认 profile **gate=0**（opt-in 安装、默认关闭） | M0 链路；R8-R1..R5 验收 |
| 单进程 PAGEOUT（M1 workingset helper） | 已安装未启用；**真机收益未测** | 特权 helper + 专属 Polkit action；执行路径全审（R8-R6 §B.1） |
| cgroup 级 memory.reclaim | **未实现**（helper 零副作用拒绝） | 不得在产品文档宣称 |
| 安装/回滚/重装 | 真机闭环 VERIFIED | 事务化安装器 + 逐文件 SHA 复验 + 备份目录 |
| Polkit 认证链 | 授权→helper root 启动 VERIFIED；对话框/取消路径**环境性不可测**（empower 组全放行） | 处置建议见 R5 报告 §3.6 |

## 实验中的能力（待 Owner 批准执行）

- 真实 PAGEOUT 单进程实验（`scripts/r6_pageout_experiment.py`，preflight 5/5）。
- 交织配对收益实验（`scripts/r6_product_experiment.py`）。

## 产品决策待办（依实测数据）

1. M1 是否继续 opt-in → 当前建议：**维持 opt-in，暂不开放**。
2. 是否对指定应用开放 → 待收益/延迟数据。
3. 卡顿场景 → 冷页被前台重触（major fault + zram 解压）。
4. 默认均衡清理是否调整 → 待数据。
5. 应用级清理选择 → 待数据（GUI 已有 per-app 选择的交互基础）。
6. 新回收机制（如 cgroup memory.reclaim）→ 本树未实现；需独立 ADR +
   威胁模型 + Owner 批准，当前**不建议**。
