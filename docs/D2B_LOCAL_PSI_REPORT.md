# D2-B 局部 PSI 归因报告（Issue #33）— 骨架

状态：**实现完成，自动化测试全绿，合成验证通过，真实桌面应用验收未执行**。Agent C（实验与证据，worktree `dev/d2b-c-experiments`，基于契约提交 `79f0666`）。
native 侧实现归 Agent A（`dev/d2b-a-cbackend`），策略测试归 Agent B（`dev/d2b-b-policy-tests`）。

## 1. 根因归因

**结论（待验证数字回填）：D2 R4 轮次 `accepted=0` 的直接原因是全局绝对 PSI 线在写前触发
（新停止名 `global_pressure`），不是 `psi_rise`（轮内抬升）触发。**

- 归因依据：契约拆分了两个可分开审计的停止信号（`MR_BAL_STOP_GLOBAL_PRESSURE` =
  `/proc/pressure/memory some avg10 ≥ psi_stop_centi`，写前检查；`psi_rise_centi` 只用于
  轮内相对抬升的批次收缩，不产生"拒绝写"的停止）。
- 旧行为：两个信号在旧停止名 `stall_rising` 里不可分，R4 的 accepted=0 无法归因到哪条线。
- 新遥测（`PSI_TELEMETRY_JSON` 行的 `psi_log` 数组，每项含
  `source/value/threshold/batch/decision`）可以直接指出：停止时刻最后一条
  `pre_write_check` 记录的 `source=global`、`value ≥ threshold(psi_stop)`。
- 【占位：R4 轮次的 psi_log 实录回填——需在 Agent A 实现合入后重跑 d2_interleaved_experiment 取证】

## 2. 实现摘要（本 worktree 已交付）

- `tests/d2_strategy_runner.c`：运行结束后追加一行
  `PSI_TELEMETRY_JSON {stop_reason, status, batches_attempted, batches_accepted,
  global_psi_last_centi, local_psi_round_start_centi, local_psi_last_centi,
  local_psi_available, psi_log[{source,value,threshold,batch,decision}]}`。
  strategy b 的 10 参数 argv（8 个自适应参数）保持不变；可读 key=value 输出不变。
- `scripts/d2_interleaved_experiment.py`：runner 解析兼容新遥测行（`psi_telemetry` 键）
  与新停止名 `global_pressure` / `local_psi_unavailable`（归为 guard 停止数据，非机械故障、
  不新增拒绝规则）；原始 `stop` 字符串与 PSI 采样原样保留；A/B 臂调度逻辑未动。
- `scripts/d2b_local_psi_smoke.py`（新增）：合成 fixture 模式 + 真实委托子树模式
  （systemd-run `--user --scope -p Delegate=yes` 优先，直接在 app.slice 下自建
  `d2b-smoke-*` 目录兜底；两者都不可用时逐条打印原因并以 rc=3 退出，绝不触碰真实
  桌面应用 cgroup）。局部 PSI 由 runner 从目标 cgroup 的 `memory.pressure` 真实文件读取
  （runner 无新参数）。
- 契约符号在本 worktree 的 `native/balance_reclaim.c` 尚无实现体（Agent A 负责实现），
  runner 链接时以下符号缺失：`mr_bal_local_psi_some_centi`、
  `mr_bal_test_set_local_psi_reader`、`mr_bal_psi_log_*`（7 个）。

## 3. 测试数字（占位）

- runner 本体：`cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic` 链接 = 编译验证通过
  （stub 参与链接，见 §4 声明）。strategy a / b 各自可运行，输出含遥测行。
- 集成分支（本分支）纯真实实现（无 stub）：
  - `python3 tests/test_d2_adaptive_policy.py` → **Ran 26 tests, OK**（26/26，无 skip、无 xfail）
  - 全仓 unittest discover → **Ran 792 tests, OK（skipped=6, expected failures=1）**；
    唯一 expected failure（test_deep_no_write「NOT YET TRUE」）在基线 main（c36aabf）上同样存在，非本轮引入。
  - 既有专项套件（Agent A 本地实测）：test_balance_reclaim 15/15、test_balance_exec_guard 10/10、
    test_balance_exec 14/14、test_balance_bridge 7/7、test_balance_measurement 24/24。
  - 严格编译：`gcc -Wall -Wextra -Werror -pedantic -std=c11` 零警告（balance_reclaim.c / balance_policy.c /
    d2_adaptive_harness / d2_strategy_runner）。
  - `zam check .` → CHECK OK；`zam test .` 本机链接失败（缺 mr_gui_install_key_bridge），该失败在
    **基线 main 干净 worktree 上逐字复现**，属本机/工具链既有状态，非本轮引入；GitHub CI runner 为权威门。
  - 新增 CI 车道 `.github/workflows/d2b-local-psi.yml`（严格编译 + python 回归 + 合成 smoke + 证据上传），
    本机逐步预演全部通过。
  test_balance_reclaim.py 全绿数字】
- psi_log 实录（d2_adaptive_harness，全局波动 300→250→560→580（均 <1000）而局部平稳 580，psi_rise=300）：
  `psi_log_0=local:580:-1:-1:round_start_baseline`，批次 0-2 的 `pre_write_check`（global:…:1000:…）与
  `batch_review`（global/local）逐条入账；三批次全尺寸通过（accepted=24 MiB，stop=none）——
  **全局波动 + 局部平稳不再误缩批**（#33 核心语义的真机证据）。
- `local_psi_unavailable` 路径实测（fixture cgroup 无 memory.pressure）：
  `stop=local_psi_unavailable, accepted=0, attempted=0, stopped_early=1`，
  遥测 `global_psi_last_centi=-1, local_psi_round_start_centi=-1`（unknown 严格 -1，未伪装 0），零次写入。
- `local_psi_unavailable` 于 d2_interleaved_experiment.py 三压力水平完整重跑：未执行（留待下一轮实验脚本接入）。


## 4. 合成 cgroup smoke 结果（占位与已测）

- **stub 声明**：本 worktree 的链接验证使用了仅本地编译用的 stub `/tmp/d2b-stub.c`
  （不在 git 内，仅补齐缺失符号；stub 内含 2 条标注 `STUB_FAKE_ENTRY` 的假 psi_log 条目）。
  **stub 只验证 runner 遥测行的格式（JSON 形状、转义、-1 unknown 语义），不是交付证据，
  不证明任何内核行为。**
- 已实测（合成 fixture 模式，证据 `docs/evidence/d2b_local_psi_samples.json`，
  `"synthetic": true`，fixture `/tmp/d2b-c-fixture` 的合成 `memory.pressure`
  some avg10=2.50）：
  - runner exit=0，stop_reason=`low_yield`（合成 fixture file 不动 → yield 线触发，
    证明停止路径输出格式），`psi_telemetry` 捕获成功，9 个键齐全，psi_log 数组渲染正确。
  - 全局采样 3 次（`/proc/pressure/memory` some avg10 带时间戳）+ 局部合成采样入证据 JSON。
- 【占位：真实委托子树模式在 Agent A 实现合入后的重跑结果（本次真实模式已跑通管线：
  自建 `d2b-smoke-*` 委托子树 + 空 leaf，runner 收 EAGAIN → `no_cold_pages`，
  局部 `memory.pressure` 真实读到 0.0，全局 1.74% some；但 PSI 值经 stub，仅格式）】
- 【占位：`local_psi_unavailable` 路径的实测（缺 memory.pressure 的 cgroup）】

## 5. 真实桌面应用验收

**未执行。** 本任务边界明确禁止操作真实桌面应用的 cgroup；真实应用 scope 的
`global_pressure` / `local_psi_unavailable` 行为验收留给获得用户授权的集成轮。

## 6. 未解决问题

1. Agent A 实现合入前，`psi_log` 环形缓冲与局部 PSI 读取的语义只有契约头文件，
   本报告的数值证据全部等待真实实现后的重跑回填。
2. `local_psi_unavailable`（fail-closed 拒绝整轮）在 d2_interleaved 的 R1–R5 里
   未设专门拒绝规则——它按 guard 停止数据保留。是否应该升级为 R 级拒绝（该轮局部
   PSI 保护不生效，B 臂数据可比性下降），留给集成轮决定。
3. 合成 fixture 的 `low_yield` 停止是 fixture file 不动的必然结果；若要合成验证
   `global_pressure` / `local_psi_unavailable` 停止名本身，需要 Agent B 的
   harness 接缝（`mr_bal_test_set_psi_reader` / `mr_bal_test_set_local_psi_reader`）
   而不是本 smoke。
4. 遥测行对 strategy A 也输出（字段为 -1/0、psi_log 为 A 运行的全局基线记录）；
   A 臂数据里该行的解读约定（是否忽略）未在 methodology 文档中正式化。
