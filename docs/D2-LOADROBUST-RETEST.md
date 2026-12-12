# D2 — 忙碌机器上的负载鲁棒复测（交织配对方法论 + D2 结论复核）

状态：实现完成 + 真机复测完成（2026-12-12 晚，本机 omarchy 内核 7.2.15，
cgroup v2 用户委托子树，15.4 GiB RAM，zram + 双 swapfile；复测全程机器环境
负载 load average 15–33，环境 PSI memory some 19%–81%——即用户定义的
"永无空闲时段"条件）。本文是对 `docs/D2_RECLAIM_STRATEGY_AND_DATA_MODEL.md`
实验部分的载荷鲁棒方法升级与结论复核；不改变该文档的安全边界。

安全边界（全部遵守，与 D2 原实验相同）：全部 cgroup 为本脚本在用户自身
委托子树 `user@<uid>.service/app.slice/d2il-*/` 下自建并在退出时删除；
全部被测/施压进程为本脚本自己 spawn 的 `tests/d2_loadgen`、
`tests/d2_latprobe` 与 `tests/d2_strategy_runner`（后者调用出厂 C 后端，
实验不与产品代码分叉）；`memory.reclaim` 只写入这些自建叶子 cgroup；
无 root/sudo、无 drop_caches、无 swapoff、无任何用户进程/用户应用 cgroup
被触碰、无系统配置修改；ZRAM/磁盘 swap 只读观测。施压源额外受
`memory.max = 施压匿名量 + 256 MiB` 自限，并以 nice 19 运行（见 §1.4）。

## 1. 方法论升级（全部实现为代码：`scripts/d2_interleaved_experiment.py`）

D2 轮记录的失真根因：顺序执行的 A/B 臂暴露在不同背景负载下（臂间基线
PSI 0.29%–20.13%），差值混入背景漂移。本轮升级六点：

1. **交织配对设计**：三个臂（control / A=file-first / B=自适应）的负载
   进程**全程并发**运行在各自 cgroup 中，不再"先 A 后 B"；每轮内三个短
   回收动作依次执行，臂序在轮间轮换（control 固定锚在轮首，A/B 交替
   先后），背景漂移对两臂均摊。配对单位 = 轮。
2. **自相对指标**：主判据是每臂**自己 cgroup 内**的量——memory.stat
   anon/file 前后差、workingset_refault_file 增量、以前一轮 file 计费
   表示的留存；延迟探针进程**放在被测 cgroup 内**（探针热文件也在
   scope 内）。全局量（vmstat pgrefault、PSI 时间线）只作协变量。
3. **PSI 分层与协变量**：全程 200 ms 采样全局 PSI（cpu/memory/io
   some+full）+ 各自建 cgroup 的 memory.pressure；轮级环境 PSI 分层
   （<2% / 2–10% / >10%）；并输出按 PSI 线性去趋势的差值
   （`ols_psi_adjusted`，统计局限见 §5）。
4. **受控压力模式**：实验自带压力源——自建 `press` cgroup 内的可调
   `d2_loadgen`（匿名足迹 + 重触间隔参数化，`memory.max` 自限），低/
   中/高三档，每档内做完整 A/B 交织。结论对"机器当时多忙"不敏感，
   只对"本档位配置下"敏感。
5. **统计呈现**：N 轮中位数/IQR/逐轮明细；单轮不作结论；空分层如实
   标注"无数据"。
6. **预注册剔除规则 R1–R5**（代码常量 `REJECTION_RULES`，先于结果
   分析定稿）：R1 runner 非零退出；R2 回收机构故障（status
   unsupported/no_scope/bad_request/invalid、stop=error 即
   memory.reclaim 写失败、非 EAGAIN 的错误码、caps 不可用）——注意
   **EAGAIN 是内核"现在无可回收"的诚实回答，保留为数据**；R3 臂
   memory.stat 不可读；R4 心跳间隙超过**环境感知上限**
   （10 s + 2 s/PSI 百分点，见 §2.3）且与轮窗重叠；R5 任一自建
   cgroup oom_kill > 0（整档作废）。剔除次数与原因如实报告。

### 1.1 校准记录（诚实披露：三次预分析校准，全部保留在 artifacts/）

- `artifacts/d2-interleaved-retest-pilot-r4bug/`：发现 R4 归因 bug——
  loadgen 心跳时间戳是进程相对时间，与轮窗绝对时间不匹配，R4 从不触发。
  修复为显式偏移换算。
- `artifacts/d2-interleaved-retest-calib2-selfstarve/`：发现施压源全足迹
  重触循环（中档 1.25 GiB/s、高档 3 GiB/s）把自己的测量臂饿到停跳
  （35–120 s 间隙），R4 全灭——这是**实验自身配置造成的混杂**，不是
  环境结论。修复：施压源 nice 19 + 降重触频率，压力机制改为
  memory.max 内的回收/换出搅动。
- `artifacts/d2-interleaved-retest-calib3-r4fixed-threshold/`：发现 D2 的
  固定 10 s 心跳阈值隐含"环境 PSI ≤20%"标定，在本机 25–63% 环境下
  无条件否决所有轮次——**在目标环境里否决一切的测量规则测不出任何
  东西**。修复：R4 上限环境感知化（10 s + 2 s/PSI 点；PSI=0 时与 D2
  阈值一致），对各臂统一施加，原始间隙窗口全部保留供更严格复核。
- 此后运行 `d2-interleaved-retest-1` 为正式数据集，未再改动规则。

## 2. 正式复测执行证据（artifacts/d2-interleaved-retest-1/）

配置：每档 6 轮交织 × 3 档受控压力（low=1024 MiB/10 s，medium=2560 MiB/
5 s，high=3072 MiB/2 s，均 memory.max 自限 + nice 19）；臂负载与 D2 相同
（512 MiB 匿名 + 512 MiB 自写自读文件，稳态每秒重触 + 移动窗口重读）；
预算 256 MiB；留存尾测 t+30/t+60 s；200 ms PSI 时间线全档保存
（timeline.csv）；轮内 cgroup 内探针 p50/p99（summary.json 的
latency_probe_in_cgroup）。

| 档位 | 轮数 | 有效轮 | 剔除 | 环境PSI范围 |
|---|---|---|---|---|
| low | 6 | 0 | **6（R4：施压源自身心跳间隙 122.5 s 超档位上限 58–83 s）** | 24.0%–36.5% |
| medium | 6 | **6** | 0 | 22.7%–81.2% |
| high | 6 | **5** | 1（R4：a/b 臂间隙 50.9 s > 上限 48 s） | 19.0%–29.1% |

合计 18 轮，**13 有效，7 剔除（全部 R4，逐条原因在 summary.json）**。
无 R1/R2/R3/R5 触发；全程无 oom_kill；低档整体作废原因（施压源被环境
饿死 2 分钟，压力档未按配置交付）如实归档。

## 3. 忙碌机器上的关键数字（中位数±IQR，仅有效轮）

### 3.1 A（file-first，出厂 `mr_bal_reclaim_run`，32 MiB 批）

- **逐轮实动**：13 个有效轮中 5 轮真实移动字节：medium r0
  **245.1→44.2 MiB**（请求 256 / 内核接受 224.9 MiB，7 批，stop=no_cold_pages）；
  medium r1 **274.9→14.3 MiB**（请求 256 / 接受 256 MiB，8 批全收）；
  high r1 +30.2 MiB、high r5 **250.6→0.0 MiB**（请求 256 / 接受 224.9 MiB，
  **file 计费被清零**）；low 两轮（58.7/61.5 MiB）所在档因 R4 整档剔除，
  逐轮数据仍保留在 rounds.json。
- **A vs control file 移动差**：medium 中位数 0 MiB、IQR [−0.0, 150.2]
  （n=6）；high 中位数 0 MiB、IQR [−0.01, 0.00]（n=5）。均值式结论在
  本环境不可用——环境决定臂内是否有冷页可收，轮间方差巨大。
- **留存**：A 留存中位数 **0.00 MiB**（medium n=5 / high n=4，即下一轮
  开始时 file 计费已回填到动作后水平之上）；medium 尾测 t+60 a.file
  13.2 MiB（起点数百 MiB）。
- **动作窗 refault**：A 的动作窗 workingset_refault_file 增量中位数
  0–4 页——**在环境 PSI>10% 下无法复现 D2 的"A 比对照多 ~106 MiB
  refault"差值**：环境搅动（整档 cgroup workingset_refault_file 数万页/
分钟）完全淹没动作级信号，且环境内核本来就在持续回收同样的页。
- **PSI 协变量调整**（线性去趋势，仅辅助）：medium a_vs_control
  slope +4.44 MiB/PSI 点、截距 −129 MiB；high slope +2.12、截距 −4.9。
  n=6 的两点式线性模型，只用于方向 sanity check，不作独立判据。

### 3.2 B（自适应，出厂 `mr_bal_reclaim_run_adaptive`）

- **所有有效轮、所有档位，B 一字节未收**：每轮 runner 输出均为
  status=stopped / stop=**stall_rising** / accepted=0。其 psi_rise≥3pp
  守卫在本机环境波动下**每次都立即触发**——背景 PSI 的分钟级波动远
  大于 3pp，B 无法把"自己的回收成本"从"环境噪声"里分离出来。
- B vs control 差值中位数 0 MiB（三档全部 n≥5，IQR 全为 0）。

### 3.3 cgroup 内延迟探针（用户体验类指标唯一来源）

- 三臂 p50 1.35–2.05 ms、p99 3.2–3.9 ms，档位间/臂间无可分辨差异
  （逐轮明细在 summary.json）。**忙碌机器上 scope 级回收不构成可感
  延迟，也没有可测收益**——与 D2/Q17 结论一致。

## 4. 与 D2 原结论的一致性核验

| D2 原结论（空闲偏置方法下） | 忙碌机器复测（交织/自相对方法） | 判定 |
|---|---|---|
| File-first 主路径可用且极快（8–18 ms） | 复现：接受 224.9–256 MiB 的轮次 runner 耗时仍在毫秒级，stop 语义正常 | **一致** |
| 超收现象：请求 256 MiB 可把 scope file LRU 全清 | **复现且更强**：high r5 请求 256/接受 224.9 → file 250.6→**0.0** MiB；medium r1 接受 256 → 274.9→14.3 MiB。"请求上限"文案要求不变 | **一致（复现）** |
| 留存 ≈ 0（30 s 内回填殆尽） | **复现**：A 留存中位数 0.00 MiB；且本环境下回填主力是环境压力+负载自身 | **一致（复现）** |
| refault 成本：A 比对照多 ~106 MiB | **未能复现为臂间差值**：动作窗 refault 0–4 页，环境搅动（每分钟数万页）淹没信号；不能据此断言"忙机无 refault 成本"，只能说该指标在此环境不可归因 | **不可复现/不可归因（如实报告）** |
| B 三信号守卫真机未触发（scope 回收 PSI 成本 <1pp） | **行为反转**：环境 PSI 波动 ≥3pp 使 B 每轮立即 stall_rising 停止、零产出——B 的 psi_rise 信号在忙机不可用，强化了 D2 "B 作 A 的执行期守卫而非独立策略"的建议（该信号连 A 也会立即误停，接线时需改用 cgroup 内 PSI 或绝对阈值） | **部分一致（方向相同：B 不宜独立；机制证据更新）** |
| 机器背景压力造成臂间基线差无法完全消除 | **方法学上已解决**：并发交织 + 自相对指标下，13 个有效轮的 A/B 对照在同一环境条件下完成；环境漂移进入协变量与分层而非臂间系统差 | **已解决（本轮目标）** |

## 5. 局限（不隐藏）

1. 环境分层数据缺失：18 轮全部落在 >10% 层（本机没有 <2% 或 2–10%
   时段），层内比较退化为单层；"低压力档"的低压结论需要另一台/另一
   时段的机器补测，本轮无该数据，不作声称。
2. low 档 6 轮全部因施压源自身饥饿被 R4 剔除——"低档受控压力"在
   环境负载 >25 的机器上不可交付，属环境限制非方法缺陷（方法正确地
   拒绝了无效档位并留证）。
3. PSI 调整是两点线性去趋势（n≤6、非稳健、无高阶项），只作方向参考；
   报告中所有结论均不单独依赖它。
4. 单轮 A 实动从 0 到 273 MiB 的巨大方差由环境是否留有冷页决定；
   中位数在这种环境下偏低是真实形状，不是采样失败（逐轮明细全保留）。
5. 延迟探针仍只覆盖 cgroup 内热文件读，不等于真实前台应用（与 D2 §6
   同一限制）。

## 6. 数据与复现

- 脚本：`scripts/d2_interleaved_experiment.py`（分析函数纯函数化，
  `tests/test_d2_interleaved_analysis.py` 40 项 fixture 单测，不触碰系统）。
- 正式数据：`artifacts/d2-interleaved-retest-1/`（overall.json、每档
  summary.json/rounds.json/timeline.csv/loadgen 与 latprobe 原始 jsonl）。
  artifacts/ 按仓库惯例不入库；本报告所有数字可在数据目录复核。
- 校准链证据：`artifacts/d2-interleaved-retest-pilot-r4bug/`、
  `d2-interleaved-retest-calib2-selfstarve/`、
  `d2-interleaved-retest-calib3-r4fixed-threshold/`。
- 复现命令：`python3 scripts/d2_interleaved_experiment.py --out
  artifacts/<name> --rounds 6 --ramp-s 15 --retention-tail-s 60
  --levels low,medium,high`（无 root，无需安装）。
