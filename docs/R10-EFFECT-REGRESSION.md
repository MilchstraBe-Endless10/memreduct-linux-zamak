# R10 核心回收效果回归与证据整合

- 日期：2026-12-26
- 范围：R10-E 规划器 A/B 回归 + R8/R9 既有真实回收证据的整合口径；**本轮不重跑**
  真实 PAGEOUT、scope-slab、全局 drop_caches、Swap/ZRAM 操作。
- 纪律：所有「真实增量」只引用已有实测数据；确定性 fixture 回归与真实机器实测分开
  表述；没有证据的收益一律写 **NOT VERIFIED**。

## 1. 一段话

R10 没有新增「更大的回收数字」：默认引擎仍是 R8-R8 验证过的 per-scope 文件页优先
均衡清理（immediate scope_inactive_file 均值 −147 MB，n=3）；PAGEOUT 与 scope-slab
在 R8-R7/R9.1 实测中净收益不成立，保持 opt-in；R10-E 用 9 个确定性场景证明规划器
三条改动（PSI 折扣排序、增益份额切分、结构化拒绝排除）**只以预期方式改变行为**
（6 delta / 3 identical / 0 unexplained，purity 9/9，zero-budget 9/9，两次运行字节
一致）；R10-D 自动规则引擎只决策不执行、默认关闭、无 PAGEOUT 位、全局位映射 −1；
R10-B 协作释放安全不变量全部成立但真实应用仍 BLOCKED；R10-C 托盘与 R10-F 自动规则
UI 是产品面增量，不是新的回收机制。

## 2. R10-E 规划器 A/B（确定性差分回归）

- 脚本：`scripts/r10e_planner_ab.py`
- 臂定义：
  - **arm_a** = `d194dfe`（R9.2 基线）：winner-take-all 预算分配。
  - **arm_b** = `feat/r10-e-effect`：PSI 折扣期望增益排序（`fe57f11`）+ 期望增益
    份额预算切分（`9a0bec5`）+ scope 拒绝结构化排除（`577bfcc`）。
- 原始数据：`docs/evidence/r10e_planner_ab/report.json` 与 `report_rerun.json`
  （两次独立运行，字节级一致）。

| 场景 | arm_a（d194dfe） | arm_b（R10-E） | 分类 |
|---|---|---|---|
| gain_discount | busy 157.3 MB, calm 111.1 MB | calm 157.3 MB, busy 111.1 MB | 采纳顺序翻转（PSI 折扣增益排序） |
| gain_share_tight | busy 67.1 MB（独占） | calm 55.9 MB + busy 11.2 MB（份额切分） | 采纳集变化（切分纳入小份额） |
| mixed_budget | browser 235.9 MB, media 32.5 MB（2 个） | 7 个目标按份额分得 1.9–114.5 MB | 采纳集变化 |
| rank_order_fill | big 235.9 MB, mid 32.5 MB（2 个） | big 172.6 MB, mid 76.7 MB, small 19.2 MB（3 个） | 采纳集变化 |
| refusal_growing | — | — | 无差异 |
| single_calm_big | — | — | 无差异 |
| telemetry_missing | — | — | 无差异 |
| tight_multi | cache_a 78.6 MB, cache_b 55.6 MB（2 个） | cache_a–d 四个 29.8–37.3 MB | 采纳集变化 |
| unknown_risk_peer | unknown 209.7 MB, busy 58.7 MB（2 个） | unknown 148.3 MB, busy 94.0 MB, calm 26.2 MB（3 个） | 采纳集变化 |

- identical_pairs = **3**；delta_pairs = **6**；unexplained_deltas = **0**；
  all_deltas_explainable = **true**。
- purity：两臂各 9/9 场景通过；control：两臂各 9/9 场景通过（零预算不产生释放动作）；
  场景集合相等 = true。
- 逐提交归因：
  1. `fe57f11`（PSI 折扣增益排序）— **VERIFIED**：gain_discount 场景采纳顺序翻转。
  2. `9a0bec5`（增益份额预算切分）— **VERIFIED**：5 个预算类场景采纳集从 2 目标变为
     3–7 目标，小份额目标不再被单个大目标整体挤出。
  3. `577bfcc`（结构化 scope 拒绝排除）— **VERIFIED（保守通过）**：refusal_growing
     两臂输出无差异，结构化输出由 `tests/test_r10e_planner_ab.py` 8/8 覆盖。
- 判定：**VERIFIED（确定性差分回归层面）**。真实机器上的持续收益（多轮清理累计释放）
  仍属长期 A/B，**NOT VERIFIED**，不在本轮范围。

## 3. 核心回收真实增量（整合口径）

### 3.1 默认均衡清理（R8-R8，文件页优先）

- 实验：3 对配对 A/B；n=3；保留不利样本 balanced#2。
- **immediate scope_inactive_file**：均值 **−147 MB**，CI **[−278, −16] MB**。
- **MemAvailable**：全时点 CI 跨零（不能宣称长期净增）。
- **refault_file**：全负，CI **[−3.3M, −0.7M]**（回收后重取回没有恶化）。
- **major faults**：≈0；**PSI**：±0.1%。
- 判定：**VERIFIED**（请求后短窗口内 scope 文件页即时下降）；**NOT VERIFIED**
  （MemAvailable 持续净增 / 长期收益）。

### 3.2 单进程 PAGEOUT（R8-R7，M1 workingset helper）

- 真实执行 **4 次**；advised == accepted（67.1 MiB / 6 批，或 4 KiB / 1 批，受
  gate 2 DISK_SWAP_ACTIVE 限制）。
- 3 对交织实验：净收益被系统自身回收淹没（对照组 RSS 同样 1.4 GiB → ~5 MiB）。
- t300 切回延迟：m1 组更慢 **+196 ms**（CI 全负）。
- 判定：**FAILED**（整机净收益不成立）；**维持 opt-in**，默认 gate=0。

### 3.3 scope-slab（R9.1）

- 估算 66 MB vs 实收 **0.2 MB**；slab_reclaimable Δ=0；写入返回 EAGAIN。
- R9.2 勘误：原实验脚本存在取证缺陷（请求紧后快照被重读覆盖、SHA-256 未前后比对、
  write 返回值未记录、请求字节口径错误），相关 Task A 结论标注「测量方法限制」，
  不能用 R9.2 新代码追认；原始数据未改。
- 判定：**FAILED**；scope-slab 降级 **opt-in**（`cfg->slab_enabled=0`）。

### 3.4 自动规则（R10-D）与协作释放（R10-B）

- R10-D：规则引擎 22 例 + 桥接 5 例，ASan/UBSan 全过；默认 `enabled=0`、
  `interval_enable=0`；机制白名单默认仅 file-first；全局页缓存/全局 slab 位映射 −1；
  无 PAGEOUT 位。判定：**VERIFIED（决策/桥接逻辑）**；真实自动模式执行 **NOT VERIFIED**
  （默认关闭，本轮未开启真实自动回收）。
- R10-B：`tests/test_r9_app_coop.py` 10/10（ASan/UBSan）；`tests/test_r9_scheduler.py`
  17/17；五项安全不变量（MSG_NOSIGNAL、CLOCK_MONOTONIC 有界等待、fail-closed 目录、
  SO_PEERCRED + cgroup scope 授权、TRIM 仅 AUTHORIZED 后）全部成立；调度器 coop gate
  默认关闭。判定：**VERIFIED（代码/安全审计）**；真实应用协作 **BLOCKED**（无带官方
  外部接口的应用；首次真实执行需 Owner 批准）。

### 3.5 托盘（R10-C）与自动规则 UI（R10-F）

- R10-C：tier 阈值 70%/90%、60 槽 ring（每 3 s 样本，覆盖最近 3 分钟）、菜单
  show/clean/quit；hermetic 测试 8+；Xvfb 车道断言 `CI_TRAY_START probe=1 started=1`、
  tier 与 percent 一致、`ring_len>=2`。**曲线绘制未实现**；SNI/DBusMenu 只验不实现；
  Xvfb 无托盘宿主，真实桌面托盘 **NOT VERIFIED**。
- R10-F：设置 → Advanced 控件 160–164 鼠标/键盘循环、立即落盘、重启恢复、越界字段
  回退默认且保留合法兄弟字段；新车道 `scripts/ci/r10-final-xvfb.sh` **19/19 PASS**；
  默认运行无 `CI_AUTO_RUN`。判定：**VERIFIED**。

## 4. 内存构成快照（R8-R8 实测，作为「可回收上限」口径）

| 指标 | 值 |
|---|---|
| MemTotal | 15810.48 MiB |
| MemAvailable | 2701.32 MiB |
| Anon | 6375.41 MiB |
| Active(file) | 827.19 MiB |
| Inactive(file) | 2193.17 MiB |
| Cached | 3095.56 MiB |
| Shmem | 87.71 MiB |
| Slab | 1668.96 MiB（SReclaimable 627.58，SUnreclaim 1041.38） |
| PageTables | 552.09 MiB |
| KernelStack | 87.29 MiB |
| ZRAM ratio | 3.49 |
| leaf scope 数 | 57 |
| leaf anon | 4.65 GB |
| leaf file | 2.26 GB（inactive 1.55 GB，active 0.71 GB） |
| leaf memory.current | 7.91 GB |
| 可回收估计 | ~1.88 GB |

口径：inactive_file 本身以数百 MB/10 s 自然波动；Shmem 只有删除文件才释放；
SUnreclaim/PageTables/KernelStack 不可回收；不存在 7–8 GB 可回收空间。软件可宣称的
只是「请求后短窗口内选定 scope 文件页的即时下降」，不是 MemAvailable 的长期增量。

## 5. 全量测试环境归因（诚实记录）

- 长路径 TMPDIR（工作区磁盘）下全量 unittest 出现 **54 failures + 2 errors**，全部为
  环境问题：AF_UNIX 路径过长、install sandbox 目录 group-writable、路径边界。
- 改用短 TMPDIR（`/dev/shm/r10t`，0700）后，失败集中的 241 个测试全部 OK；最终全量
  结果见 `docs/R10-FINAL-ACCEPTANCE.md`（同一 HEAD、同一 TMPDIR）。
- 该环境要求不是产品缺陷；CI runner 的 `/tmp` 路径较短，不受影响。

## 6. 判定汇总

| 项 | 判定 |
|---|---|
| R10-E 规划器行为变更（确定性差分） | **VERIFIED** |
| R10-E 真实机器持续收益 | **NOT VERIFIED**（长期 A/B，不在本轮） |
| R8-R8 文件页即时回收 | **VERIFIED**（−147 MB 均值，CI [−278, −16]） |
| R8-R8 MemAvailable 持续净增 | **NOT VERIFIED**（CI 跨零） |
| R8-R7 PAGEOUT 整机净收益 | **FAILED**（维持 opt-in） |
| R9.1 scope-slab 估算相符性 | **FAILED**（降级 opt-in） |
| R10-D 自动规则决策/桥接 | **VERIFIED**（默认关闭） |
| R10-D 真实自动执行效果 | **NOT VERIFIED** |
| R10-B 协作安全不变量 | **VERIFIED** |
| R10-B 真实应用协作 | **BLOCKED**（需 Owner 批准） |
| R10-C 托盘 tier/ring/菜单 | **VERIFIED**（hermetic + Xvfb 标记） |
| R10-C 历史曲线绘制 / 真实桌面托盘 | **NOT VERIFIED / 未实现** |
| R10-F 自动规则 UI 循环/持久化/恢复 | **VERIFIED**（19/19） |
| 全局 drop_caches | **未执行 / opt-in**（gate=0） |

## 7. 复现命令

```bash
python3 scripts/r10e_planner_ab.py
python3 -m unittest tests.test_r10e_planner_ab -v
python3 -m unittest tests.test_r10_auto_rules tests.test_r9_app_coop tests.test_r9_scheduler -v
python3 -m unittest tests.test_tray_bridge tests.test_r10f_auto_settings -v
TMPDIR=/dev/shm/r10t bash scripts/ci/r10-final-xvfb.sh <ci-binary>
```

真实 PAGEOUT / slab / drop_caches 实验**不在**复现命令内：它们需要 Owner 单独批准，
且 R8-R7/R9.1 的结论已经明确（净收益不成立 / 估算不符）。
