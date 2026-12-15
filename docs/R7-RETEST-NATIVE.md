# R7 真机复测：native 动态批次入口（batch_start=0）

> Owner 已授权的真机复测（2026-12-15）。背景：Agent C 的实验 C 是 planner 的
> **CLI 等价物**（python 接受率循环驱动固定批次 runner 调用）；PR #37 合并后，
> native 动态入口（`batch_start_bytes == 0`）已可用，本复测用**真实合并代码路径**
> 重跑同样的环境条件交织配对设计。
> 驱动：`scripts/r7_retest_native.py`（import `r7_experiment.py`，只换 C 臂执行函数，
> 对照臂/轮序轮换/稳定判据/结算窗口/计量字段全部沿用实验 C 代码，保证可比）。
> 原始数据：`artifacts/r7-retest-native/`（不入库，本页内嵌关键数字）。

## 设计

- 臂：control（无操作）vs native-dynamic（`d2_strategy_runner <scope> b 256MiB 0 32MiB 8`
  + 出厂守卫：全局 PSI 绝对 10%、局部 PSI 升 3%、refault 32MiB、min-yield 20%）
- 8 轮交织配对，环境条件（无外加压力源），每臂 settle 30s
- native 动态语义（`native/balance_reclaim.c`，PR #37）：首批=batch_min(32 MiB) 探测批，
  接受率 ≥80% → 4×min(128 MiB)、40–80% → 2×min(64 MiB)、<40% → min+加严（占位）

## 结果（8/8 轮完成，0 OOM，0 轮剔除）

| 指标 | control | native-dynamic |
|---|---|---|
| target_delta（逐轮 MiB） | 0,0,−0.25,0,0,0,0,0 | −0.22, 50.8, −0.24, 141.9, 196.8, 23.6, −8.3, 71.7 |
| 配对差 | — | 中位 **+37.2 MiB**（MAD 37.3），95%CI **[+7.9, +111.2]** |
| 非零接受轮 | — | 5/8 |
| stop 归因 | — | 成功轮：正常完成或 no_cold_pages；拒绝轮：`no_cold_pages`（探测批无冷页可收） |

## 诚实结论

1. **合并后的 native 动态入口真机有效**：配对差 95%CI 不跨零（+7.9 ~ +111.2 MiB），
   相对同会话对照超出噪声。
2. **可重复性低于 C 的模拟（5/8 vs 8/8 非零接受）**，量级中位也低于模拟
   （+37 vs +234 MiB）。根因是真实语义差异：native 探测批 = batch_min = 32 MiB
   （首批偏大，更容易落在「无冷页」上被整批拒绝），而 C 的模拟从 8 MiB 小批探测
   起步。「no_cold_pages」是正确的守卫行为（范围内确无冷页），不是故障。
3. **改良方向（待定标，不自行扩预算）**：把 native 探测批与 batch_min 解耦
   （探测批 < batch_min，如 8 MiB）需要改 `native/balance_reclaim.c` 的动态表——
   属共享头文件契约的 coordinator-only 变更，列为 R8 议题，需 Owner 批准后进行。
4. **30s 保持量再次剧烈正负摆动**（−355 ~ +266 MiB），与实验 A/C 的噪声底线结论
   一致：「清一次管半小时」仍无证据。
5. min-yield「<40% 加严」占位实现本轮未被触发（没有出现 <40% 但非零的接受轮），
   定标数据仍不足。

## 安全

全程自建 cgroup（d7-smoke-*），未触碰真实桌面应用 cgroup；未修改 Swap/ZRAM、
未运行 `drop_caches`、未激活任何默认定时器；复测结束后 cgroup 全部清理（脚本 finally 块）。
