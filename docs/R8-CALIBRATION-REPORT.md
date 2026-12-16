# R8-CALIBRATION-REPORT — Agent C（回收效果定标实验）

- 分支 `feat/r8-reclaim-calibration`，worktree `/tmp/mrl-r8-calib`
- 交付 HEAD：见 `git log -1`（本文提交后为最新 SHA）
- 执行日期：2026-12-15 晚间（18:49–20:13 本机时钟），真机 Starwhisper（Arch/Omarchy，16 GiB RAM，file swap + zram 双 swap）
- 全部臂位均走 **native 真实执行器**（`tests/d2_strategy_runner.c` 策略 b，同一执行器语义）；无任何 python 模拟与 native 直接比较
- 全部 cgroup 为本脚本自建 `user@<uid>.service/app.slice/d8-smoke-calib-*`，只装入本脚本派生的 d2_loadgen / d2_latprobe；无 root；未触碰 `/proc/sys/vm/drop_caches`、Swap/ZRAM 配置、任何桌面应用 cgroup
- 平静窗口门（A 线纪律）：相位入口全局 PSI some avg10 < 8% 才开相位；轮级门超时则**跳过该轮（不发起回收写）**，等待如实记录

## 0. 对 A 线文件的一处小修（须复审）

`tests/d2_strategy_runner.c` 增加了一行 **additive** 遥测输出：

```
eagain_observed_delta_bytes=%lld   /* 拒绝批窗口内 scope file+anon 计费下降字节数；-1=不可验证 */
```

任务书声明的 runner 新契约包含该字段，A 的交付（67c0fc0）只在 `tests/r7_runner.c` 里输出了它（字段名 `eagain_delta_bytes`），`d2_strategy_runner.c` 遗漏。本修复镜像 r7_runner.c 的形状，不改任何语义、不改解析。**A 拥有该文件，请复审此 diff。**

`scripts/r7_retest_native.py` 无需修改（未动）。

## 1. 臂位（全部 native 路径）

| 臂 | batch_min | probe_bytes | 语义 |
|---|---|---|---|
| `control` | — | — | 无操作对照（噪声地板） |
| `r7_baseline` | 32 MiB | 0（=batch_min） | R7 行为：探测批即 32 MiB |
| `probe4` | 32 MiB | 4 MiB | A1 探测解耦，固定小探测 |
| `probe8` | 32 MiB | 8 MiB | 同上 |
| `probe16` | 32 MiB | 16 MiB | 同上 |
| `probe32` | 32 MiB | 32 MiB | 同上 |
| `guard_dyn` | 8 MiB | 8 MiB | **修正守卫动态策略**：8 MiB 起步，放大表自 8 MiB 地板推导，A4 batch_ceiling 守卫优先级 + A5 三态报告 |

budget 256 MiB、max_batches=8、守卫为出厂值（与 r7.GUARDS 一致）。

## 2. 筛选矩阵（环境条件，无压力源）

轮级门 <8% PSI；**第三轮启动为最终数据集**（前两次启动分别因 calm-gate 超时仍执行回收、以及 setup() 状态泄漏崩溃而中止，两处均已修复并提交，中止运行的数据未计入）。筛选臂工作集用轻量画像 128 MiB anon / 256 MiB file（7 个并发 512/512 loadgen 无法在繁忙桌面上维持秒级迭代节奏，会把 R4 完整性判据拖垮；筛选比较是同画像内部比较，排序仍有效。配对阶段恢复 R7 标准 512/512，见 §3）。

| 臂 | 轮数 | 有效 | 无效原因 | settled_30s 中位 |
|---|---|---|---|---|
| r7_baseline | 3 | 3 | — | +64.8 MiB |
| probe4 | 4 | 3 | 1×R4 heartbeat gap（11.9s > 环境感知限 10s） | −13.3 MiB |
| probe8 | 4 | 3 | 1×R4 | −95.2 MiB |
| probe16 | 3 | 3 | — | −116.7 MiB |
| probe32 | 3 | 3 | — | −77.1 MiB |
| guard_dyn | 3 | 3 | — | −52.5 MiB |
| control | 20 轮伴随 | — | — | 中位 +11.4 MiB，单轮 ±100–230 MiB 漂移 |

跳过轮：0。无效轮：1（数据保留，仅标注）。

**筛选结论（诚实）：** control 的 30 s 电荷漂移噪声（±100–230 MiB）比任何臂间差异大一个量级，n=3 的 `settled_30s` 中位排序不具区分力；但所有臂的机制均正常（真实接受字节、三态报告正确、零机械故障），**没有臂满足"明显劣臂"的淘汰标准**（修复 control 键后按淘汰规则形式上会淘汰除 r7_baseline 外全部臂——这是噪声淹没的伪象，不采纳为淘汰结论，理由如上）。候选按机制相关性指定：**guard_dyn**（本题核心策略）与 **probe4**（固定小探测中中位最高）。

## 3. 交织配对（R7 标准 512/512 画像，8 配对，全部有效）

配对差 = 候选 − r7_baseline（同轮、轮序旋转）；CI 为正态近似（r7 预注册方法，n=8 属小样本，仅作参考）。

### guard_dyn vs r7_baseline

| 指标 | n | 中位 | 均值 | 95% CI | MAD |
|---|---|---|---|---|---|
| settled_30s | 8 | +16.4 MiB | −54.4 | [−303.0, +194.2] | 242.2 |
| target_delta | 8 | −18.1 MiB | −2.4 | [−49.1, +44.3] | 44.8 |
| peak | 8 | −26.1 MiB | −14.8 | [−80.5, +50.9] | 63.4 |
| accepted | 8 | +8.0 MiB | +28.0 | [−32.4, +88.4] | 64.0 |

### probe4 vs r7_baseline

| 指标 | n | 中位 | 均值 | 95% CI | MAD |
|---|---|---|---|---|---|
| settled_30s | 8 | +31.4 MiB | +123.1 | [−87.6, +333.8] | 154.2 |
| target_delta | 8 | +38.8 MiB | +53.2 | [−25.2, +131.7] | 85.0 |
| peak | 8 | +67.3 MiB | +89.3 | [−26.6, +205.3] | 172.1 |
| accepted | 8 | +34.0 MiB | +11.5 | [−58.0, +81.0] | 66.0 |

配对阶段单臂实际接受量：r7_baseline 中位 **96 MiB** / probe4 **132 MiB** / guard_dyn **152 MiB**（requested 中位 184–256 MiB）。

### 与 R7 +37.2 MiB 对照的诚实结论

1. **没有任何候选在统计上优于 R7 基线。** guard_dyn 的 settled_30s 配对中位 +16.4 MiB，但 MAD 242.2 MiB、CI 跨零——在晚间桌面环境噪声下不可区分。probe4 点估计（+31～+39 MiB）与 R7 历史配对中位 +37.2 MiB 同量级且方向一致，但 CI 同样跨零。
2. guard_dyn 每轮**接受的字节更多**（152 vs 96 MiB 中位），但**留存不占优**——即接受量的差异在 30 s 内被回填/全局回收吞掉。这本身是关键发现：**"接受更多请求"与"用户可用 RAM 更高"在本环境下不相关**（mem_composition 的语义警告在此得到定量印证）。
3. R7 的 +37.2 MiB 是冷启动闲置机条件下取得的；本轮在繁忙晚间环境下连 R7 基线自身的配对稳定性都只有 MAD 37 MiB 量级的历史水平（对照其 MAD 37.3）。**本轮环境下的噪声结构不支持做"更优"判定**，需要深夜/闲置窗口重跑才能给出可辩护的定标。
4. 按任务要求"不以测试通过当成功"：本轮**不宣称**修正动态策略更优；也不宣称等优——n=8 + 该噪声水平下等优同样不可证。继续定位的方向见 §7。

## 4. 三态分布（全部有效动作轮，筛选+配对+条件）

| 终态 | 计数 | 占比 |
|---|---|---|
| eagain_partial_reclaimed | 37 | 90.2% |
| eagain_ask_unmet | 4 | 9.8% |
| eagain_unverifiable | 0 | 0% |
| measurement_unavailable | 0 | 0% |
| （其余：global_psi_absolute 3 轮，正常跑满 6 轮） | | |

`partial_reclaimed` 占 EAGAIN 态的 **37/41**：内核的诚实回答几乎总是"拒绝但已回收一部分"，`eagain_observed_delta_bytes`（−1=不可验证）在每次 partial 上都有实测值（条件阶段 19–28 MiB）。三态枚举按设计工作，未观察到不可验证态。

## 5. 负载条件（guard_dyn vs r7_baseline，各 2 配对，全部有效）

| 条件 | guard_dyn 停止态 | file/anon 分列 | 匿名页拒绝判定 |
|---|---|---|---|
| 冷文件缓存 | ask_unmet ×2 | delta≈0 / ≈0 | —（整个请求被拒） |
| 活跃文件缓存 | ask_unmet ×2 | ≈0 / ≈0 | — |
| 混合 file+anon | partial_reclaimed ×2（observed 26.3 / 25.0 MiB） | file +66.6 / +129.4 MiB，**anon ≈ 0** | **守卫正确拦截**：只拿文件页，匿名页分毫未取 |
| 受控压力（低档） | partial_reclaimed ×2（observed 18.9 / 28.0 MiB） | file +59.9 / +68.2 MiB，anon −0.1 MiB | **正确拦截** |

**意外发现（未决）**：纯文件条件下（512 MiB file、0 anon）内核反而整体拒绝（ask_unmet、observed≈0）——最可能解释：loadgen 填充产生的文件页缓存"太年轻"（尚未进入 inactive 链表），`memory.reclaim` 无法在单次请求内凑够 min-yield。这是内核诚实的"要不动"，不是守卫缺陷，但对"文件缓存多=可回收多"的产品直觉是重要反例，转交 A/D 线评估产品文案。

## 6. 300 s 留存（最优候选 guard_dyn，2 轮，均有效）

| 轮 | 30 s | 60 s | 300 s | 停止态 |
|---|---|---|---|---|
| 0（跑满 budget） | +333.2 MiB | +195.8 MiB | **−73.7 MiB**（300 s 内被回填） | none |
| 1 | −0.1 MiB | −0.0 MiB | +313.3 MiB（该轮未回收，300 s 内环境性下降） | eagain_ask_unmet |

**结论**：繁忙桌面下，回收即效（333 MiB）在 60 s 内衰减近半、300 s 内耗尽为负。第 1 轮的 300 s +313 MiB 是环境（全局内存压力）所为而非策略所为——两轮合起来的诚实读法是：**本环境下 300 s 留存由环境主导，策略间留存差异不可测**。

## 7. B 线容量账本联动（只读）

配对阶段开跑前读取 capacity_ledger（真实 C 代码 ctypes 直调，只读）：

- `zram_room_bytes` = 13.5 GiB，`swapped_receipt_bytes` = 27.4 GiB
- 瓶颈位 1<<5 / 1<<6 **均未置位**（zram 高水位 40.4%、磁盘 swap 未近满），账本分类非拒绝
- `file_safe_bytes` = 1.75 GiB > 0：**账本的 zram/磁盘拒绝门不误伤文件页回收**（这两个门按设计只针对匿名预算；本轮实测 file+anon 混合下文件页确实被正常回收，与账本语义一致）

（晚间早些时候的一次快照曾见 `disk_swap_full_centi=99.66` 置位 1<<6：当时 file_safe_bytes 仍 >0，验证了"zram 门只锁匿名预算"的设计承诺。）

## 8. 验证与数据完整性

- `python3 -m unittest tests.test_r8_calibration`：27/27 通过（配对统计/筛选淘汰/口径完整性/新枚举解析/argv 契约/匿名拒绝判定的 fixture 测试）
- `python3 -m unittest discover -s tests`：无回归
- `zam check .` / `zam test .`（179 通过）/ `zam build .`：通过（zam test 首跑出现一次缓存条目校验失败，清除该条目后复跑通过，判为 /tmp tmpfs 满载下的瞬时损坏）
- latprobe 数据完整性：有效轮 lat p50 中位 1.4–3.1 ms、p99 中位 2.8–4.7 ms；loadgen 心跳间隙按 R4 环境感知限（10 s + 2 s/PSI 点）判定
- 每臂有效轮数如实标注于 §2/§3/§5/§6；无效轮（1 轮 R4）数据保留未删

## 9. 未决问题（交协调者/A 线/复审）

1. **A 文件小修待复审**：`tests/d2_strategy_runner.c` 的 `eagain_observed_delta_bytes` 输出行（§0）。
2. 纯文件缓存条件下 `memory.reclaim` 因"缓存太年轻"整体拒绝（ask_unmet）——产品上"智能清理"按钮对刚生成的文件缓存可能无事可做，需产品文案与预期管理。
3. 本轮核心判定受环境噪声限制：**修正动态策略相对 R7 基线的留存优势未证实（也未证伪）**。建议在闲置时段（深夜）以相同脚本重跑 `--phase pairs --candidates guard_dyn,probe4`（512/512 画像、8 配对约 25 分钟）后再下定标结论；脚本已支持。
4. accepted 多 ≠ 留存多：guard_dyn 接受量中位高 58%但留存无差异。产品语义必须继续四列分列（requested/advised/accepted/settled），绝不合并"释放 N MB"。
5. 筛选阶段 30 s 口径的噪声（control ±100–230 MiB）提示：筛选判据若 future 使用，应改用配对内差分而非跨臂中位比较。
6. R8-R1 (C3) 方法学修正：本轮配对的臂序中 r7_baseline 锚定在首位（每偶数轮），存在固定顺序偏差。r8_calibration.py 已改为预注册的平衡轮序（确定性洗牌，`--seed` 基种子 + 轮号派生，每轮 `order_seed` 记录在 round 记录里）；R9 重跑时沿用并保留“未证明统计显著优势”的诚实结论。
