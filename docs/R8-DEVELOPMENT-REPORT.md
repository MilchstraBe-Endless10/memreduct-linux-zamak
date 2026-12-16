# R8 开发执行报告：深度回收能力突破

> 四线交付：A `feat/r8-adaptive-reclaim` @ `ccf10fb`（PR #40）、B `feat/r8-workingset-reclaim` @ `0509258`（PR #41）、D `feat/r8-clean-ui-finalization` @ `406b49f`（PR #42）、C `feat/r8-reclaim-calibration` @ `3e385d0`（PR #43）。集成验证分支 `feat/r8-integration`（本文件）。基线 fb4d63e。
> 验证：**1037 discover OK / zam test 180-0 / zam check OK / build OK / bash -n OK**；四条 PR CI 全部 CLEAN（含 P2C/P2E/P3D/p2a/input-integrity/d2b）。

## 一、R7 执行器的缺陷是否全部修复？——是，六项全修（A 线）

| 缺陷 | 修复 | 证据 |
|---|---|---|
| A1 探测批=batch_min | 新增独立 `probe_bytes`（0=向后兼容=batch_min；>batch_min 拒绝）。真机定标 4/8/16/32：4-16MiB 零整批拒绝、8MiB 出现部分接受样本、32MiB 承认 R7 复测的 5/8 拒绝 | `docs/R8-EXECUTOR-FIXES.md` 定标表；`scripts/r8_probe_calibration.py` |
| A2 请求量虚报 | `balance_reclaim.c:1249` 先 `size=min(batch,remaining)` 再累计——最后一批最多虚报 batch_min−1 字节的缺陷消除 | 协调者复核；策略 A 路径本来正确 |
| A3 遥测伪造风险 | file before/after 计数器任一不可读→本轮零写停止（枚举 11 measurement_unavailable）；补 4 类异常测试 | `tests/test_r7_exec_guards.py` |
| A4 探测放大覆盖 PSI 缩批 | `batch_ceiling`：缩批同步下调上限；探测推导 `min(next, ceiling)`。回归：高产出+局部 PSI 上升→最终批被压到 1MiB | 协调者复核 `native/balance_reclaim.c:1408-1482` |
| A5 EAGAIN 语义 | 三态枚举 12-14（ask_unmet/partial_reclaimed/unverifiable）+ `eagain_observed_delta_bytes`（-1=不可验证）；停止不自动重试的安全策略不变 | `native/balance_reclaim.h:199`；runner 补镜像输出行（协调者收尾） |
| A6 min-yield 占位 | **保留**：11 有效轮中 <40% 接受出现 0 次（最低 57.47%），无放宽安全门 | A 线定标数据 |

## 二、新动态策略是否比 R7 有实际改善？——接受量有改善，统计显著性与留存改善均未证实（C 线，诚实结论）

- 筛选（7 臂 × 3-4 轮）：无臂明显劣；对照单轮自然漂移 ±100-230 MiB 淹没臂间差——这是本机物理现实，不是测量失败。
- 最优候选 8 交织配对（全部 native 执行器，无 python 模拟混入）。指标归属
  （R8-R1 C2 核对：+16.4 是 **settled_30s** 配对差，不是 target_delta）：
  - guard_dyn vs R7 基线：settled_30s **+16.4 MiB**，95%CI [−303.0, +194.2] 跨零
    （MAD 242.2）；target_delta −18.1 MiB [−49.1, +44.3]；peak −26.1 MiB；
    accepted +8.0 MiB——四项全部跨零
  - probe4 vs R7 基线：settled_30s +31.4 MiB [−87.6, +333.8]；target_delta
    +38.8 MiB [−25.2, +131.7]；peak +67.3 MiB；accepted +34.0 MiB——同样全跨零
  - **接受量**：guard_dyn 中位 152 MiB vs R7 96 MiB（同样的预算下被守卫拒绝的更少）
- **留存（30/60/300s）**：环境漂移主导，改善未证实也未被推翻（n=8 晚间环境噪声）。C 已给出消除方法（深夜重跑、配对内差分、更多轮），列为 R9 议题。
- **结论**：修正后的动态策略在「预算内接受率」上真实更好（这是 A2/A4 修复的直接体现），但"回收更多物理内存"和"保持更久"在本机噪声下都拿不出统计显著证据。不宣称突破数字。
- ZRAM 拒绝门（B 线 1<<5/1<<6）联动验证：不误伤文件页回收。

## 三、文件缓存之外的工作集回收能力实现到什么程度？（B 线）

**已实现并有端到端实证**：
- 进程冷匿名页回收：`process_madvise(MADV_PAGEOUT)` 全链路修通（gate→授权→身份→VMA 选择→执行→回读）。自建测试进程实测 **RSS 99344→1040 KiB**，数据校验和一致，ZRAM 增量入账。
- 能力地图（`docs/R8-RECLAIM-MAP.md`）：Working Set≈MADV_COLD/PAGEOUT（需 CAP_SYS_NICE，EPERM 已实证）、Standby List≈page cache（已有）、System Working Set/EmptyWorkingSets≈**Linux 无等价**、可回收 slab=只读核算（无安全回收机制）、ZRAM/已换出=**过去回执，永不计入可释放量**。
- 冷热判断：MGLR/映射属性只读采样并入候选评估；不拿 inactive_file 冒充冷页。
- 成本账本：ZRAM 高水位/磁盘 swap 接近满 → 高级回收拒绝（`MR_CAP_BN_ZRAM_HIGH_WATER`/`DISK_SWAP_NEAR_FULL`）。
- **默认生产构建 gate=0 不变**；高级能力在独立 `m1-opt-in-candidate` profile（gate 反汇编 4/4 实证），启用需显式选择 + Polkit 授权。

## 四、距离 GiB 级回收还差什么？（具体技术障碍）

1. **物理上限**：本机文件缓存 3.2 GiB 中 inactive_file 2.8 GiB 是文件页回收的天花板；回收后 MemAvailable 增量会被内核立即重新填充（20 分钟尺度），这是 LRU 设计使然。GiB 级"清完保持"在 Linux 上没有机制支撑——除非持续压力。
2. **匿名页回收的权限墙**：process_madvise 需要 CAP_SYS_NICE + 目标协作（或 pidfd+权限）；对普通桌面应用做匿名页回收需要特权 helper + 明确授权方案（B 已起草，待 Owner 批准试点）。没有它，工作集回收只能覆盖自建/授权进程。
3. **ZRAM 反噬**：本机 33.9 GiB 磁盘 swap + 6.5 GiB ZRAM 逻辑换出已存在——把匿名页压进 ZRAM 换来的是**压缩池占用**而非物理 RAM 净释放；池高水位时高级回收必须拒绝。物理收益被压缩比（≈3.4）摊薄。
4. **噪声地板**：±100-230 MiB 的单轮环境漂移意味着 <250 MiB 级别的策略差异在单机实验里需要 ≥30 轮才能显著——策略改善的验证成本急剧上升。
5. **无可回收 slab 机制**：SReclaimable 1.6 GiB 中可安全回收的部分（如 dentry/inode cache）需要 trip/rr 专属 sysctl（受红线保护），当前只做只读核算。

## 交付清单

- 四条线补丁：PR #40-#43（全 CLEAN，未合并，待 Owner 审查）
- 可运行生产候选：`build/memreduct_zamak-3bb1acc8…`（sha b417bb44…）+ m1-opt-in-candidate profile（gate 4/4）
- 生产入口能力表：`docs/R8-RECLAIM-MAP.md` §7；剩余 Windows 差距：R8-MAP + R7-MATRIX 交叉（System Working Set 清理、托盘、自动清理仍无/未实现）
- 本机可回收候选容量及限制：文件页 ≤2.8 GiB（inactive_file，一次性）、匿名页=需特权+ZRAM 账本许可、slab=无机制
- 脱敏原始数据：`artifacts/r8-probe-calibration/`、`artifacts/r8-calibration/`（不入库，报告内嵌关键数字）
- 杂项：`docs/index.html`（zam API 文档产物）与 `nb.log`（误目录残渣）保留未提交
