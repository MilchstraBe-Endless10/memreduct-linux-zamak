# 产品状态 — Mem Reduct Linux / Zamak Native

## 2026-12-30 R22 收口与真实主机验证补充（Issue #79 / Issue #69）

- R19-A/B/C 历史交接项已修复：零实测减少不再报 OK；`memory.current` 不可读按 `telemetry_missing`；`no_progress` 纳入 early-stop；R19-C 真实主机模式不再因宿主全局 PSI/refault/swap 或 Control 宿主 I/O 超限停止/判 invalid，宿主背景压力只记录并作为 Control 校正后的描述性指标，运行时保留 scope-local refault、workload P95/错误与 MemAvailable 硬下限门。
- R19-C 已切换为当前真实主机受控模式：`--preflight` 仅因能力/容量/工具缺失或 512 MiB 硬下限/fixture headroom 不足阻断，宿主 MemAvailable/PSI 在硬下限以上偏高记入 `warnings`；`--dry-run` 通过；真实受控测量按 `docs/R19-C-EFFECT-EXPERIMENT.md` 执行并记录原始数据，未运行前不宣称净收益。R22 发布准备见 `docs/R22-RELEASE-READINESS.md`，尚未决定版本号、tag、打包或发布。

## 2026-12-30 R21 产品化补充（Issue #77）

- anon/ZRAM 路径改为显式 opt-in，默认关闭：Quick 与自动清理保持 file-only；CLI 需 `--allow-anon`（`--no-anon` 兼容）；GUI Smart/Deep 在确认页明确提示冷匿名页为 opt-in，点击 Execute 后才启用；保留全部 PSI/refault/Swap I/O/ZRAM/disk-swap/identity/取消安全门与冻结 ABI。
- CLI 文本/JSON 增加 `anon_policy=opt_in`、`allow_anon` 与可读停止原因；`scripts/check-anon-preflight.sh` 只读报告 cgroup v2、Swap、ZRAM 健康/空间与 `anon_runtime_ready`，缺失/未知 fail-closed；production-release preflight 摘要增加 `anon_policy=opt_in anon_default=off anon_runtime_ready=...`。
- R19-C 与 R20 真实效果测量已按当前真实主机受控入口执行（Issue #69）：R20 opt-in anon 路径先执行 1 批 12,446,720 B，随后多批验证执行 3 批 `requested=accepted=33,718,784 B`、`observed_anon=33,542,144`、`scope_refault_anon_pages=0`、`stop=budget_spent`（`~/.capy/work/r20-real-multi-1/cli.json`）；R19-C 完整 10-block 已执行（`ccb4069`，8918s），verdict `FAIL`、`complete_blocks=8/10`、`net_benefit_claimed=false`：Smart 10/10 有效但 T1 校正 CI 下界 < 0，Quick block 9 scope-local refault `284.31>64`、block 6 CLI `target_met` 零动作（宿主 MemAvailable 瞬时 +559 MB）；原始输出 `~/.capy/work/r19c-real-full-10block-out`。两者均不宣称净收益；production-release profile/gate 不变，未安装或覆盖系统文件。

- 更新：2026-12-18（R8-R7 实测完成）
- 依据：R8-R5 真机安装/回滚/重装闭环（PR #48 CI 10/10）、R8-R6 能力
  审查与 harness（PR #49 CI 10/10）。

## 当前能力（全部有源码 + 测试 + 真机证据支撑）

| 能力 | 状态 | 说明 |
|---|---|---|
| 默认均衡清理（sync/compact 路径） | 可用，默认 profile **gate=0**（opt-in 安装、默认关闭） | M0 链路；R8-R1..R5 验收 |
| 单进程 PAGEOUT（M1 workingset helper） | 已安装未启用；**真机已执行 4 次** | advised==accepted（6 批 67 MiB 实测）；本机 swap 持续活动下 gate 2 限每轮 1 批后停；R8-R7 §2.3 |
| 用户委托 per-scope cgroup v2 `memory.reclaim` | **已实现**（R18-R21 产品路径；file-only 默认，匿名页需显式 opt-in） | 仅普通用户 delegated subtree；不新增 root helper/daemon，不修改系统 Swap/ZRAM |
| 特权 helper 级 cgroup 回收 / Architecture B 系统级配置 | **未实现**（helper 零副作用拒绝） | 需独立 ADR、威胁模型与 Owner 批准；不得在产品文档宣称 |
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
6. 特权 helper 级 cgroup 回收 / Architecture B 系统级 ZRAM/Swap 配置 → 本树未实现；需独立 ADR +
   威胁模型 + Owner 批准，当前**不建议**。用户委托 per-scope cgroup v2 `memory.reclaim` 已由 R18-R21 实现并默认 file-only。
