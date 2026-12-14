# R7 开发执行报告：智能内存回收能力突破

> 第七轮（Round 7）四线并行开发（Agent A 诊断 / B 引擎 / C 实验 / D GUI）的统一交付报告。
> 分支：`feat/r7-memory-diagnostics`（A, `1496f2e`）、`feat/r7-smart-reclaim-engine`（B, `a533dcd`）、
> `feat/r7-reclaim-benchmarks`（C, `14fd05c3`）、`feat/r7-smart-clean-ui`（D, `5a22d1a`）、
> `feat/r7-integration`（集成验证分支, `8111ee5`）。
> 共享契约：`docs/R7-SHARED-CONTRACT.md`。Windows 对照：`docs/R7-WINDOWS-MATRIX.md`。

## 0. 验证总账（全部真实执行）

| 验证 | 结果 |
|---|---|
| `python3 -m unittest discover -s tests`（集成分支） | **978 OK**（skip=6、xfail=1，均既有基线；R7 净增 90 项） |
| `zam test .`（集成分支） | **179 passed, 0 failed** |
| `zam check .` / `bash scripts/zam-build.sh` | CHECK OK / LINK OK |
| `bash -n scripts/*.sh` | OK |
| D 车 道 `scripts/ci/r7-smart-clean-xvfb.sh` 本机 | **PASS**（Xvfb+Openbox，mock 快照源，零真清理） |
| A/B/C/D 各自分支独立全量 | A 888 OK / B 881 OK / C 32 项实验测试 OK / D 19 项 OK |

## 1. Owner 十问作答（基于实测证据）

### Q1–Q2 · 这台 16 GiB 机器的内存构成是什么样的？多少真正可回收？

**构成（Agent A 实测，`artifacts/r7-diag-report.json` 口径，KiB 原值）**：
MemTotal 15,810 MiB / MemAvailable 2,936 MiB；匿名页 6,740 MiB；**文件缓存 3,252 MiB
（其中 inactive_file 2,835 MiB ≫ active_file 430 MiB——冷页占优）**；Slab 1,610 MiB；
页表 527 MiB；ZRAM orig/compr 3.64/1.07 GiB（压缩比 ≈3.4）；PSI some/full avg10 =
0.53%/0.52%；refault ≈25 MiB/s（有明显换页活动）。

**可安全回收估算**：16 个叶子 scope 合计 memory.current 3.14 GiB，其中按
planner 冷页口径（inactive_file 主导、active 主导 scope 排除、增长中的工作集排除）
**单轮预估在数百 MiB 量级**。实验 C 实测单轮 target_delta 中位 +233.8 MiB
（CI [+149.3, +254.3]）与该估算一致。**不承诺**把估算当已释放；数字分口径呈现
（GUI 头条不用瞬时峰值）。

**归因可信度**：Σscope(3.14 GiB) ≤ user-1000.slice cgroup 计费(7.89 GiB)，
`attribution_consistent = true`（fail-closed 语义：任一叶子不可读即判不一致）。
注意 cgroup 分母含内核计费开销，与 MemAvailable 不可比，两套数字不混用。

### Q3–Q4 · 现状是什么？清一次能释放多少、能保持多久？

现状（不动手时）：本机在 30s 尺度上 MemAvailable 自然涨落中位 −11 MiB、
**MAD 107 MiB、P95 +425 MiB**（实验 A，9 组相邻窗差）。即：不清理时系统自身
波动就远大于多数单轮回收量——这是本轮最重要的诚实基线。

效果（实验 B/C，8 交织配对/策略）：
- B（固定批次+守卫，现网策略）：target_delta 配对差中位 **+190.4 MiB**
  （MAD 66.5，CI [+52.5, +225.3]）；5/8 轮守卫放行、3/8 轮 `global_psi_absolute`
  **写前正确拒绝**；scope 内 refault 仅 0–16 KiB。
- C（动态批次：接受率反馈）：中位 **+233.8 MiB**（MAD 15.4，CI [+149.3, +254.3]），
  **8/8 轮非零接受**；ZRAM delta≈0；in-cgroup p99 延迟 4 ms。
- **保持时间：两策略的 settled_30s 均不超噪声底线（MAD 107 MiB）。「清一次管
  半小时」在本机无证据**——保留量被系统自然换入换出稀释，属于物理规律而非实现缺陷。

### Q5 · 新策略（B 线 planner / C 线动态批次）相对现状是真改善吗？

**量级：不可区分。** B−C 配对差的 95%CI 全部跨零，不能声称 C 回收更多。
**可重复性：真改善。** 8/8 vs 5/8 轮非零接受（效果判定 `not_effective`→`effective`），
机制是小批探测批避开了 PSI 绝对守卫线（固定大批次更易触线被整体拒写）。
**代价：可控。** 守卫全部 fail-closed（计数器不可读→拒绝写），D 实验高压力档
0 次 OOM、0 次越线强写，medium/high 档守卫全拒（requested=0）。
C 是 planner 的 CLI 等价物（等价性假设已标注）；planner 已合入（B 线），
**合入后的真机复测列为 R8 前置事项**。

### Q6 · Windows 3.5.2 能做的，我们做到哪了？

见 `docs/R7-WINDOWS-MATRIX.md`（逐行证据）。汇总：已实现 9 / 部分实现 2 /
未实现 2（自动清理=有意保留、历史图表 GUI）/ Linux 无等价 2（系统工作集、
working set 清理）/ 需要重新设计 1（8 项区域勾选 → 冷页预算制）。
关键口径：Windows 的 `MemoryEmptyWorkingSets`（系统级清工作集）在 Linux **无等价
且设计上回避**——planner 的 `active_dominated` 排除规则方向与之相反（保护热页）。

### Q7–Q8 · 安全边界守住了吗？授权链动了吗？

- 全部四线的回收路径仍受既有授权门禁约束：**授权链、102/103/104、F9/F10、
  clean 按钮激活语义零改动**；D 的一键流程在 `worth_cleaning=false` 时只展示
  理由不执行；车道用 mock 快照源，零真清理。
- 新守卫默认 0=禁用，现网行为逐字节不变（`mr_bal_exec_run` 产品路径零改动）。
- 全程未碰真实桌面应用 cgroup、未改 Swap/ZRAM、未装 root 级服务、未跑
  真实 `drop_caches`（实验自建 cgroup 纪律沿 D2B）。
- fail-closed 语义全覆盖：zram 基线不可读→轮拒绝（0 写）；中途不可读→停止并命名；
  planner 计数器 -1 → 保守取 min+加严。

### Q9–Q10 · 真机用户点下去会发生什么？还有什么没做？

点「智能清理」后：采样（~1s）→ planner 决策（rationale 逐 scope 展示）→
内存充裕时（≥40% available）**展示「无需清理」理由而不动手**（lane 实测
`CI_SMART_RESULT outcome=declined`）→ 需要清理时经既有授权路径分批执行 →
结果页呈现 requested/accepted/settled_30s/settled_60s/refault/ZRAM 成本/停止原因，
30/60s 后台采样写遥测 JSON。高级信息默认折叠，普通用户不接触术语。

未做/待决：① planner 合入后 C 策略真机复测（R8 前置）；② 历史曲线 GUI
（CLI 数据面已就绪）；③ 自动清理默认关（安全策略验收前不激活）；④ 「<40%
加严」的 min-yield 翻倍是占位实现，待 C 数据定标；⑤ 真机 Hyprland 端到端
验收标注 PENDING-OWNER（真清理激活需 Owner 单独授权）。

## 2. 每线交付摘要

| 线 | 分支 @ HEAD | 核心交付 | 测试 |
|---|---|---|---|
| A 诊断 | `feat/r7-memory-diagnostics` @ `1496f2e` | `src/diagnostics.zm`（702 行，SysSnapshot 22 字段+ScopeSnapshot，fail-closed 归因）+ `scripts/memory_diagnostics.py`（--json/--watch/--report） | 46+13 模块、888 全量 |
| B 引擎 | `feat/r7-smart-reclaim-engine` @ `a533dcd` | `src/planner.zm`（worth 门/目标排除/预算分配/rationale）+ 守卫 9/10（zram_cost/swap_io，fail-closed）+ 动态批次探测 | 18+21+17 新增、881 全量、zam 150 |
| C 实验 | `feat/r7-reclaim-benchmarks` @ `14fd05c3` | `scripts/r7_experiment.py`（A/B/C/D 四类，交织配对）+ `docs/R7-BENCHMARK-REPORT.md` | 32 项、全量 OK |
| D GUI | `feat/r7-smart-clean-ui` @ `5a22d1a` | `src/smart_clean_ui.zm`（778 行）+ main.zm 接线 + Windows 矩阵 + Xvfb 车道 | 19 项、车道 PASS |

## 3. Coordinator 裁定记录

1. **zram 成本守卫取绝对字节上限**（轮累计口径），非「接受量比例」——契约张力已闭环。
2. **fail-closed 与超限共用 stop 名**：可接受，`zram_compr_delta_bytes == -1` 判读不可观测。
3. **`batch_start_bytes==0` 从无效值改为动态入口**：审查通过——门禁无放宽，
   放大有界（≤4×min，探测唯一一次，其后只缩不增），`batch_min` 仍是硬底。
4. **B 触碰 `native/balance_reclaim.h/.c`**：任务书授权枚举追加，adaptive 循环接线
   同文件必要，追认通过（balance_exec 产品路径零改动已核实）。

## 4. 已知风险

- 单机单时段实验（环境 PSI 均值 2.9%），量级结论不可外推到其他负载画像。
- C 的 8/8 优势基于小批探测避开守卫线，若未来守卫阈值收紧，优势分布会变。
- `app_name_from_scope` 启发式对十六进制实例后缀保留全名；权威身份是 `scope_path`。
- zam 端 page_size 固定 4096（x86-64/ARM64 成立），非 4K 页内核速率有偏差（已注释）。

## 5. 建议的合并顺序与后续

PR 建议顺序：A → B → C → D（依赖方向与契约一致；D 已含 A+B）。
合并后由 coordinator 在 main 上复跑全量 + 车道，然后关闭本集成验证分支。
R8 前置：planner 真机复测、min-yield 定标、真机 Hyprland 端到端（需 Owner 授权激活）。
