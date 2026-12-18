# R8-R1 整改报告（Issue #44）

- 分支：`feat/r8-r1-remediation`（worktree `/tmp/mrl-r8r1`，基于 `feat/r8-integration` @ `8aee631c6c1570dffdef7f3df7b7a4c30c40a73c`）
- 执行日期：2026-12-16，本机 Starwhisper（Arch/Omarchy，Wayland）
- 状态标记：**FIXED**（生产代码已改）/ **TESTED**（有自动化回归或实机证据）/ **NOT VERIFIED**（无真实环境证据）

---

## A. Workingset helper 安全门

### A1 批次间身份重验证 — FIXED / TESTED
每批 `process_madvise` 前全量重验：`/proc/<pid>/stat` start_time 与首轮一致、real/effective/saved/fs 四 UID、exe symlink digest、live maps digest（与 ctx.maps_digest 比对）、protection audit。任一变化/不可读/目标退出 → 停止全部后续写，旧地址范围永不复用。
- 证据：`native/workingset_helper.c`（身份重验块）；回归 `tests/test_workingset_helper.py` 负向测试（改 exe/改 UID/退出后拒绝），47 OK。
- 竞态说明：pidfd 无法消除 execve 竞态本身，但重验读取（stat+exe+maps 同一快照语义）+ digest 比对使地址失效必然触发拒绝；残留窗口见"已知限制"。

### A2 MemAvailable fail-closed — FIXED / TESTED
首批前与每批前均要求有效读取；缺失/格式损坏/中途消失 → 返回明确 `measurement-unavailable` 状态（枚举），零写停止后续批次。不把遥测缺失伪装为 0 KiB。
- 证据：`native/workingset_helper.c` MemAvailable 检查；回归测试覆盖缺失/损坏/中途消失三态。

### A3 压力遥测 fail-closed — FIXED / TESTED
- `/proc/swaps` 不可读/损坏行 → strict parse（未知 type 返回 -1），拒绝依赖 swap 状态的门；
- `WS_SWAP_NONE` 仅在确认文件为空时置位（区分"确认无 swap"与"遥测不可用"）；
- ZRAM `mm_stat` 字段 <5 → MISSING_ZRAM，且 `zram_max_used==0` 不得通过高水位门；
- PSI 不可读/UINT64_MAX → 拒绝；`pswpin` 不可读 → 拒绝。
- 证据：`native/workingset_helper.c` `evaluate_pressure_gates` 全 fail-closed；`native/capacity_ledger.c` 同步（B 组）。12 个新负向测试证明拒绝发生在任何写操作之前（`tests/test_workingset_helper.py`）。

### A4 reserve 强制 — FIXED / TESTED
`validate_request` 拒绝 `reserve < MR_WORKINGSET_RESERVE_BYTES_MIN`（512 MiB）；GUI `src/main.zm` 改传 `mr_workingset_reserve_bytes()`。调用方传 0 无法绕过余量保护。低于 floor / reserve 不可用边界各有测试。

### A5 UID 与目标约束 — FIXED / TESTED
特权 helper 内核验四 UID；root 目标拒绝；复用 `crossproc_protection.h` 的 `audit_target_protection` 与 `audit_target_cgroup_user_app`（应用作用域约束），不再依赖 GUI 候选列表。
- 证据：`native/workingset_helper.c` + 负向测试（root/祖先目录/其他 UID/僵尸/无 regions 各分支）。

### A6 Polkit 安装链专属 action — FIXED / TESTED（安装路径一致性）/ NOT VERIFIED（真机 pkexec 全链）
- 专属 action：`packaging/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy`，`exec.path` 固定 `/usr/libexec/memreduct-zamak-workingset-helper`；`allow_active=auth_admin`（无任何 `yes`）。
- 路径三角一致性：policy exec.path == `MR_WSBR_HELPER_PATH`（bridge.h）== install-arch.sh `ws_helper_target`；uninstall 覆盖该 policy。
- preflight 双检：`native/workingset_bridge.c` `mr_wsbr_preflight` 打开专属 policy 并校验注释里的 exec.path 与将 spawn 的 helper 路径逐字节一致；不一致 → `HELPER_PROTOCOL` 拒绝。
- install-arch.sh 安装后验证：owner 0:0、mode 644、`cmp -s` 与源一致、`pkaction --action-id "$ws_action_id"` 可查询。
- 回归：`tests/test_workingset_policy.py`（5 OK：action id、exec.path 三角、fail-closed 默认、安装器一致性检查、XML 良构）+ `tests/test_crossproc_helper.py` InstallSurfaceTest（fixture 增补 workingset policy，116 OK）。
- **NOT VERIFIED**：真实 GUI → pkexec → 专属 action → helper → 目标进程全链。原因：真机验证需 `sudo bash scripts/install-arch.sh` 安装系统文件（`/usr/libexec/…`、`/usr/share/polkit-1/actions/…`），用户长期规则禁止未经批准安装系统文件；Polkit 认证对话框亦须用户在系统界面完成。待批准后执行：`sudo bash scripts/install-arch.sh && pkaction --action-id io.github.milchstrasse_endless10.memreduct.zamak.workingset -v`，再由 GUI 发起一次真实请求（不执行内存回收动作本身可先验证到授权阶段）。

### A7 预算一致性 — FIXED / TESTED
`xproc_wsbr_budget_ceiling()` = 8 × 64 MiB = 512 MiB，`xproc_budget` mode==2 钳位到 ceiling；UI 结果页显示 `cap: helper batch ceiling (8×64 MiB)`，不再虚报 1 GiB 可执行预算。
- 证据：`native/workingset_bridge.c`、`src/main.zm`；测试覆盖 limit/unreadable 分支。

## B. Capacity ledger — FIXED / TESTED
- B1 `mr_cap_budget_query()` 对 `/proc/swaps` 不可读 fail-closed（不把未知 swap 状态当安全）；新增 `MR_CAP_BN_SWAP_TELEMETRY`（1<<7）拒绝原因 + gate_anon 语义。
- B2 `parse_mm_stat()` 字段 <5 / 格式损坏 / 读取失败 → 拒绝放行，不把高水位默认为 0。
- B3 独立负向测试：swaps 不可读但 ZRAM 可读、mm_stat 缺字段/损坏、MemAvailable 缺失/损坏/中途消失、PSI 不可用——每种验证拒绝原因与零写保证。
- 证据：`tests/test_capacity_ledger.py` 31 OK（新增 4 个负向测试）。

## C. GUI 与实验报告

### C1 "Settled MemAvailable" 归属 — FIXED / TESTED
结果页文案改为 "immediate before→after, **NOT settled**"；新增 FFI 访问器 `mr_wsbr_result_mem_available_before_valid/after_valid`（复用 reserved[6] 中的 4 个槽位为 valid 标志 + reserved[2]，ABI 尺寸不变、不 bump protocol）。无效时该行显示 unavailable 而非 0 KiB。
- 证据：`src/main.zm`、`native/workingset_bridge.h/.c`；`tests/test_smart_clean_ui.py` 35 OK。

### C2 校准报告指标归属 — FIXED
`docs/R8-DEVELOPMENT-REPORT.md` 修正：+16.4 MiB [−303.0, +194.2] 为 **settled_30s** 配对差（非 target_delta）；列出 guard_dyn 与 probe4 各四项指标（settled_30s / target_delta / peak / accepted）完整数值与区间——**两组全部跨零**。`docs/R8-CALIBRATION-REPORT.md` §3 表格本体核对一致（+16.4 一直标注 settled_30s，无矛盾）。

### C3 轮序平衡 — FIXED / TESTED
`scripts/r8_calibration.py` 配对阶段改为预注册平衡轮序：确定性洗牌（`--seed` 基种子 + 轮号派生 per-round 种子），每轮 `order_seed` 写入 round 记录；R7 baseline 不再固定首位。`docs/R8-CALIBRATION-REPORT.md` §"结论"第 6 条补方法学修正。本轮历史数据不改写（诚实结论保留：未证明统计显著优势）。
- 证据：`tests/test_r8_calibration.py` 27 OK。

### C4 M1 opt-in gate 四项证据 + SHA-256 绑定 — FIXED / TESTED
`bash scripts/ci/build-production-crossproc-gui.sh m1-opt-in-candidate` 本机执行：
- 四 gate 反汇编（`artifacts/p3c-crossproc/gate-disassembly.txt`）：
  `mr_production_clean_enabled`→0、`mr_xproc_capability_enabled`→1、`mr_crossproc_advise_enabled`→1、`mr_workingset_gui_enabled`→1，**4/4 PASS**
- 产物 SHA-256：
  - candidate GUI `memreduct-zamak-production-crossproc-candidate`: `560768683d671bed68777dd56fdcd948c591637fc53aab895357814be6414d6f`
  - workingset helper: `baacd5648c9e65711733ef47ad939cb588b9284009c8db038353499d5449257d`（与 `scripts/build-arch.sh` 产物逐字节一致，可复现）

### C5 独立 CI job — FIXED（已提交，首次运行结果见 PR checks）
`.github/workflows/r8r1-optin-candidate.yml`：独立 job 构建 m1-opt-in-candidate、重读四 gate 反汇编证据、上传 SHA-256 绑定的产物；并显式断言**默认构建** `zam.toml` 只引用 `production_workingset_gate_default.c`（gate=0）——默认构建与 opt-in candidate 分开报告。

## D. 验收

- 全量回归（本机）：`python3 -m unittest discover -s tests` → **1060 OK**（skipped=6、expected failures=1，均为既有基线）。
- `zam check .` / `zam test .` → **180 passed; 0 failed**（在 build-production-crossproc-gui.sh 与独立运行中各一次通过）。
- `bash -n scripts/*.sh scripts/ci/*.sh` → 全部通过（build 脚本内部亦执行）。
- `zam build .`（build-arch.sh）→ `zam-build: OK`，GUI 产物 `build/memreduct_zamak-fb92a26dfdcda…`（sha 240430da3bd1f6e7…）。
- 真实特权链：**NOT VERIFIED**（见 A6，等用户批准系统安装）。
- zam 上游缺陷记录：fresh `ZAMAK_CACHE_DIR` + 过滤器 → 确定性 "corrupt cache entry"（`tests/test_r7_planner.py` 因此改用默认缓存，与 test_smart_clean_ui 同一规避）；/tmp 高水位（≥94%）时默认缓存偶现同类问题，重跑即恢复。

## 已知限制（诚实披露）
- A1 的重验不能消除 execve 与 maps 读取之间的全部内核竞态；保证是"检测到即拒绝"，不是"不可能命中"。
- 校准实验的留存结论仍受晚间环境噪声限制，R9 需深夜重跑（C3 已修轮序偏差并记录种子）。
- 真实 Polkit 链与 uninstall 真机行为在用户批准安装前保持 NOT VERIFIED。
