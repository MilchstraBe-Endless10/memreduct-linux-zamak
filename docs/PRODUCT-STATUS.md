# 产品状态 — Mem Reduct Linux / Zamak Native

- 更新：2026-12-18（R8-R7 实测完成）
- 依据：R8-R5 真机安装/回滚/重装闭环（PR #48 CI 10/10）、R8-R6 能力
  审查与 harness（PR #49 CI 10/10）。

## 当前能力（全部有源码 + 测试 + 真机证据支撑）

| 能力 | 状态 | 说明 |
|---|---|---|
| 默认均衡清理（sync/compact 路径） | 可用，默认 profile **gate=0**（opt-in 安装、默认关闭） | M0 链路；R8-R1..R5 验收 |
| 单进程 PAGEOUT（M1 workingset helper） | 已安装未启用；**真机已执行 4 次** | advised==accepted（6 批 67 MiB 实测）；本机 swap 持续活动下 gate 2 限每轮 1 批后停；R8-R7 §2.3 |
| cgroup 级 memory.reclaim | **未实现**（helper 零副作用拒绝） | 不得在产品文档宣称 |
| 安装/回滚/重装 | 真机闭环 VERIFIED | 事务化安装器 + 逐文件 SHA 复验 + 备份目录 |
| Polkit 认证链 | 授权→helper root 启动 VERIFIED；对话框/取消路径**环境性不可测**（empower 组全放行） | 处置建议见 R5 报告 §3.6 |

## 实测结论（R8-R7，Owner 批准后执行）

- 真实 PAGEOUT **已执行**：advised==accepted（67129344 B，6 批）或 4096 B
  （1 批，受 gate 2 DISK_SWAP_ACTIVE 限制）；fixture 存活且校验完整。
- **配对实验（3 对）净收益被系统自身回收淹没**：对照组 RSS 同样 1.4 GiB→
  ~5 MiB（zram+swap 压力）；t300 切回延迟 m1 组更慢 196 ms（CI 全负）。
- polkit 真机：拒绝/取消/认证失败/错误身份全部 VERIFIED（零副作用）；
  正常授权（非管理员自身凭据）NOT VERIFIED（action 需 admin）。

## 产品决策待办（依实测数据）

1. M1 是否继续 opt-in → **维持 opt-in，暂不开放**（实测净收益不成立，切回延迟变差）。
2. 是否对指定应用开放 → 待收益/延迟数据。
3. 卡顿场景 → **已实测**：清理后 60–300 s 切回，延迟 +196 ms（zram 解压主导）。
4. 默认均衡清理是否调整 → 待数据。
5. 应用级清理选择 → **值得做，按应用 opt-in**（不支持自动全选）。
6. 新回收机制（如 cgroup memory.reclaim）→ 本树未实现；需独立 ADR +
   威胁模型 + Owner 批准，当前**不建议**。
