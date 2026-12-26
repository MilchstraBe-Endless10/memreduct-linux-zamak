# R9.2 验收报告 — 调度器 P0 修复、协作接口真实性、Slab 取证修复与统一候选

- 日期：2026-12-20
- 工作分支：`feat/r9-2-scheduler-coop-safety`（从 PR #53 HEAD `3958c8d` 起）
- 提交 SHA 链：`3958c8d5b4b3d7d61c8ecfd88b96613744e601a4` → 实现提交
  `92eadc57efec66c8a03766b9c12a96b6b7db3f9f` → 本报告更新提交（`git log -1`）
- Draft PR：https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/pull/54
  （#54，head `d7997aa900b717287f39cdc326f1a9035816d3b6`，base=`feat/r9-1-real-effect-closure`，Draft/OPEN，不自动合并）
- 基线核对（GitHub 独立核对，2026-12-20）：

| 项 | 值 |
|---|---|
| main | `0ae2100c386fa8e11906e5897fdd8ccedefdbde1`（`docs(memory): r8 A/B delivered, C/D running`） |
| PR #52 HEAD | `a9730093fa9f75cb05a1538b7c860df1b17fa293`，base=`main`，Draft/OPEN，16 checks PASS |
| PR #53 HEAD | `3958c8d5b4b3d7d61c8ecfd88b96613744e601a4`，base=`feat/r9-unified-reclaim`，Draft/OPEN，10 checks PASS |
| merge-base(main, #52) | `0ae2100c386fa8e11906e5897fdd8ccedefdbde1`（main 落后 #52 56 个提交；本工作分支未含 main 独有提交） |
| merge-base(#52, #53) | `a9730093fa9f75cb05a1538b7c860df1b17fa293`（#53 比 #52 领先 1 个提交、落后 0） |
| 本轮工作分支 | `feat/r9-2-scheduler-coop-safety`（未合并、未关闭/删除任何既有 PR/分支） |

## 1. P0 — 调度器空指针修复（`native/scheduler.c|.h`）

### 问题
旧实现在“没有 file-first 候选但存在协作 socket”时执行
`mr_sched_execute_app_coop(NULL, cfg, 0, &accepted)`，随后在
`mr_sched_execute_app_coop` 内解引用 `s->name`。

### 修复
1. **消除 NULL 解引用**：`mr_sched_execute_app_coop(const struct mr_sched_scope *s,
   const struct mr_sched_config *cfg, uint64_t expected_uid, int64_t request_bytes,
   int64_t *out_accepted)` 首行 `if (!s || !s->name[0] || !cfg) return -1;`，且
   `s->name` 先过 `mr_coop_scope_name_valid()`。`execute_scope_*` 同样显式拒绝
   NULL/非法 scope；`mr_sched_read_scope` 全程初始化结构体。
2. **显式单目标选择**：`mr_sched_round_with_state` 只在已枚举的 app scope 中
   逐个调用 `mr_coop_probe_scope()`（目录权限 + socket 类型 + `SO_PEERCRED` +
   `/proc/<pid>/cgroup` 归属），第一个 `MR_COOP_STATE_AUTHORIZED` 的 scope 被选中；
   记录 `out->scope`；不广播、不遍历其他应用。
3. **未找到有效目标 fail-closed**：无授权目标时返回 `status=2`
   （`NO_CANDIDATE`，若全部处于冷却则 `COOLDOWN`），不产生任何 TRIM/写操作。
4. **不扩大目标到其他应用**：仅对枚举出的 scope 对应的 `<scope>.sock` 探测；
   其他 scope 的 socket（即使已授权）不会被选中。
5. **真实端到端回归**：`tests/test_r9_scheduler.py`
   `test_no_file_first_candidate_with_real_socket_selects_one_scope` 使用两个
   真实 Unix socket 服务端、0 个 file-first 候选，断言只选中 `app-a.scope`
   且只对它发送 1 次 TRIM；`app-b.scope` 计数为 0。另有
   `test_stale_and_unauthorized_sockets_never_trigger_cleanup` 证明残留/未授权
   socket 不会触发任何 TRIM。
6. **ASan/UBSan 覆盖**：调度器与 `app_coop` 两组测试均以
   `-fsanitize=address,undefined -fno-omit-frame-pointer` 编译运行（GCC 16.2.1），
   `ASAN_OPTIONS=detect_leaks=1:halt_on_error=1`，`UBSAN_OPTIONS=halt_on_error=1`。
7. **其他 NULL/未初始化读取排查**（已修）：
   - `mr_sched_scopes`：`memset(scopes,0)` + `mr_sched_read_scope` 整体清零
     （`memory.stat` 缺字段时不再读栈垃圾）；
   - scope 枚举只取 `.scope` 叶子，跳过 `.slice` 父目录（防止重复计入）；
   - `mr_sched_round_with_state(NULL cfg/ev/out/state)` 全部安全处理；
   - `scope_execute` 增加 `request_bytes <= 0` 拒绝和路径长度检查；
   - `struct mr_bal_run_result res` 使用前 `memset`；
   - `mr_sched_round` 的进程内默认冷却表加 `pthread_mutex_t` 保护；
   - `struct mr_sched_config` 新字段有默认值（`proc_root` 可空回退 `/proc`）。

## 2. P0 — 协作端点身份与状态验证（`native/app_coop.c|.h`、`src/main.zm`）

实现状态机 `enum mr_coop_state`（`NONE / NOT_SOCKET / UNSAFE / STALE /
UNVERIFIED / AUTHORIZED`）：

| 检查 | 行为 |
|---|---|
| 目录项 vs 真实 socket vs 监听 vs 授权 | `mr_coop_scan()` 分开统计 `entries / sock_named / real_sockets / listening / authorized / unverified / stale / not_socket / unsafe` |
| 残留 socket 文件 | `connect` 返回 `ECONNREFUSED`/`ENOENT` → `STALE`，绝不计入活跃/已授权 |
| 安全目录权限 | coop 目录必须 `O_NOFOLLOW` 打开、真实目录、属主等于期望 UID、组/其他权限为 0（0700）；否则 `UNSAFE` |
| 文件类型 | `fstatat(AT_SYMLINK_NOFOLLOW)` 必须 `S_IFSOCK`；普通文件/符号链接 → `NOT_SOCKET` |
| 端点身份（防检查-连接切换） | 经已打开的目录 fd 连接，连接后以 `getsockopt(SO_PEERCRED)` 为准：`cred.uid == expected_uid`，且 `/proc/<pid>/cgroup` 必须位于 `/user.slice/user-<uid>.slice/user@<uid>.service/app.slice/<scope>`（或其子路径） |
| 路径穿越/任意 scope | `mr_coop_scope_name_valid()` 只允许单段安全字符（拒绝 `/`、`.`、`..`、隐藏名、控制字符、超长名）；`*_scoped(path)` 还要求 basename 精确等于 `<scope>.sock` |
| 探测不发 TRIM | `mr_coop_probe_scope()`/`mr_coop_scan()` 只连接+验证身份+关闭 fd，不写任何字节；TRIM 仅在 `mr_coop_request_trim_verified()` 验证通过后发送 |
| 未确认身份 | 返回 `MR_COOP_UNVERIFIED`/`MR_COOP_UNREACHABLE`，`app_returned=0`、`accepted=0`，不会显示为 opted in |
| GUI 状态 | `mr_coop_gui_optin_count()` 只计 `authorized`；新增 `mr_coop_gui_rejected_count()` 计 `unverified+stale+unsafe+not_socket`；`src/main.zm` 文案改为 “verified app(s) opted in”，有被拒端点时显示 “unsupported/unverified (N endpoint(s) rejected; not opted in)” |
| 调度器 gate | `mr_sched_gate_app_coop()` 改为 `mr_coop_any_app_authorized()`（只认已授权端点） |

回归测试（`tests/test_r9_app_coop.py`，ASan+UBSan，10 项）：正常授权端点
（probe 后 TRIM 计数 0，request 后 1）、残留 socket、普通文件/符号链接、
错误 UID、同文件名但 cgroup 属其他 scope（获取 UNVERIFIED 且 TRIM 计数 0）、
路径穿越/任意 scope、目录 0755、GUI 不把文件名计入 opted in、
`UNSUPPORTED/SWAPPED/LOGICAL/MALFORMED` 真实回复分类。全部 10 项通过。

## 3. P1 — Slab 实验取证准确性（`scripts/r9_1_slab_verify.py`）

| 要求 | 修复 |
|---|---|
| 操作前真实 SHA256 | `checksum_tree()` 对整棵 fixture 树（相对路径+文件类型+大小+内容）算 SHA-256；`measure()` 在写请求**前**调用并保存 |
| 操作后重新计算并比较 | 重读之后再次 `checksum_tree()`，`compare_integrity()` 比较前后摘要与文件数；`tamper_detected = not checksum_unchanged` |
| 禁止写死 `checksum_unchanged=True` | 已删除硬编码；结果来自真实比对 |
| 请求前 / 请求紧后 / 重读后三快照 | `snapshots = {before_request, immediately_after_request, after_reread}` 各自独立保存 |
| 不用重读后 `memory.current` 冒充请求后 | `reclaimed.*` 一律 `basis: before_request - immediately_after_request`；重读后的差值单独放 `post_reread_delta` |
| 记录真实 write 返回/EAGAIN | `write_reclaim()` 用 `os.open()+os.write()` 记录 `write_return / write_errno / write_error / write_ok / request_text`；EAGAIN 记录为数据不抛出；EAGAIN 时 verdict 为 `FAILED: write returned EAGAIN` |
| 保留原始数据不改历史观测值 | `docs/R9-1-SLAB-DATA.json` 未修改（`git diff 3958c8d -- docs/R9-1-SLAB-DATA.json` 为空） |
| 历史结论标注“测量方法限制” | `docs/R9-1-AB-RESULTS.md` 末尾新增 R9.2 勘误、`docs/R9-1-ACCEPTANCE.md` 顶部加注；不追认旧结果 |
| fixture 破坏检测 + 采样顺序自动测试 | 新增 `tests/test_r9_slab_verify.py`（11 项）：修改/删除/新增/非普通文件/同大小路径移动均可检出；`sampling_order` 严格等于 `settle → checksum_before → snapshot_before_request → write_request → snapshot_immediately_after_request → reread_after_request → checksum_after → snapshot_after_reread`；`reclaimed` 取 immediate 而非 reread；write 返回值与 EAGAIN 记录 |
| 不重做 Slab 回收实验 | 未执行任何真实 Slab/PAGEOUT 实验 |

未覆盖的边界：`memory.reclaim` 的请求文本改为真实的字节数
（旧代码误把 `requested_bytes` 除以 1024 写入；但 R9.2 未重跑真实实验）。

## 4. P1 — 调度器回收收益语义（`native/scheduler.c|.h`）

1. **`min_yield_percent` → `min_accept_percent`**：字段与注释、默认文案全部
   改为“请求接受率（accepted/requested）”；停止枚举
   `MR_SCHED_STOP_LOW_YIELD` → `MR_SCHED_STOP_LOW_ACCEPT`；`mr_sched_stop_text`
   中/英明确写“请求接受率……不是物理回收收益 / request acceptance, not physical
   reclaim”，不再出现“yield/实际收益”。
2. **cooldown 真实跨轮保存**：新增 `struct mr_sched_state`，
   `mr_sched_round_with_state()` 使用调用方状态，`mr_sched_round()` 使用
   进程内静态状态（带互斥锁）。成功轮（scope 或 coop，`r >= 0`）写入
   `now_ms + cooldown_ms`；下一轮读取并跳过冷却中的 scope；全部冷却时
   `stop = MR_SCHED_STOP_COOLDOWN`。测试 `test_cooldown_persists_across_rounds`
   对两种状态入口都验证第二轮 `mech=0, stop=6` 且 TRIM 计数仍为 1。
3. **PSI 恶化检测操作后真实采样**：`sample_after()` 操作后真实读
   `%s/pressure/memory` 的 `some avg10`（centi）与 `%s/meminfo` 的
   `MemAvailable`；`psi_after >= psi_stop_centi` 或
   `psi_after >= psi_before + psi_rise_stop_centi` 时 `status=1,
   stop=PRESSURE_WORSE`。读不到时 `*_valid=0`、`mem_after=-1`，不伪造 0 或
   before 值。测试 `test_post_psi_worsening_stops_with_real_sample`（100→1000
   触发停止）与 `test_missing_proc_telemetry_is_not_fabricated`（无 proc 文件时
   `mem_after=-1, valid=0, psi_after=0, valid=0`）。
4. **`mem_available_after` 不再只是复制 before**：仅由 `sample_after()` 的真实
   采样填充（`mem_available_after_valid=1`），失败/未采样为 `-1, valid=0`。
5. **失败时 accepted 与 stop reason 一致**：
   - scope 执行器在 `res.accepted_bytes == 0` 且
     `rc != 0 || status ∈ {UNSUPPORTED, NO_SCOPE, BAD_REQUEST, STOPPED}` 时返回
     `-1`（不再把 0 字节拒绝当成成功轮，修复了旧代码 `r == 0` 被当作成功的问题）；
   - `mr_sched_round_with_state` 对 scope 失败输出 `status=2, stop=NO_CANDIDATE,
     accepted_bytes=0, app_returned_bytes=0`；
   - coop 失败（UNREACHABLE/UNVERIFIED/REFUSED/MALFORMED/SWAPPED）输出
     `status=2, stop=APP_UNSUPPORTED, accepted_bytes=0, app_returned_bytes=0`；
   - `mem_after` 在失败路径保持 `-1/valid=0`，不复制 before。
   测试 `test_scope_execution_failure_has_consistent_fields`、
   `test_coop_failure_reply_has_consistent_stop_and_accepted`。
6. 未新增无法验证的控制项。

## 5. 安全边界核对

| 边界 | 状态 |
|---|---|
| 不执行新的真实 PAGEOUT | 未执行 |
| 不执行全局 drop_caches | 未执行；`mr_sched_gate_global_slab()` 恒 0 |
| 不改 Swap/ZRAM | 未改 |
| 不杀用户应用 | 未杀 |
| 不改系统配置 | 未改 |
| M1 与全局 Slab gate 保持关闭 | 默认 production profile 构建 gate 反汇编：`mr_production_clean_enabled=0, mr_xproc_capability_enabled=0, mr_crossproc_advise_enabled=0, mr_workingset_gui_enabled=0`（4/4 PASS）；`mr_sched_gate_global_slab()` 恒 0 |
| 无官方接口的真实应用继续 unsupported | coop 只在验证通过的授权端点工作；其余为 UNVERIFIED/UNSUPPORTED |
| 不将 accepted/requested 作为物理释放量 | `min_accept_percent` 更名与文案已改；测试断言 stop 文案不含“实际收益/yield” |
| 不向上游提交任务 | 未提交 |

## 6. 本地验证命令与结果

| 检查 | 结果 |
|---|---|
| `python3 scripts/verify_project.py` | PASS（34 required files；默认构建与跨进程候选构建各复跑一次） |
| `for f in scripts/*.sh scripts/ci/*.sh; do bash -n "$f"; done` | PASS |
| `python3 -m unittest discover -s tests -v` | **1140 tests，OK (skipped=6, expected failures=1)**（默认 production 构建与 `m1-opt-in-candidate` 构建各跑一次，均 OK；`/tmp` 为满的 7.8G tmpfs，改用 `/dev/shm/r92t` 短路径 TMPDIR） |
| `tests/test_r9_scheduler.py`（ASan+UBSan） | 16/16 OK |
| `tests/test_r9_app_coop.py`（ASan+UBSan） | 10/10 OK |
| `tests/test_r9_slab_verify.py` | 11/11 OK |
| `zam check .` | CHECK OK |
| `zam test .` | 180 passed, 0 failed |
| `bash scripts/zam-build.sh .` | OK，输出 `build/memreduct_zamak-057b6767…`，sha `d29bca37…` |
| Xvfb + Openbox 冒烟（CI 二进制 `MEMREDUCT_CI=1`） | `CI_PRODUCTION_START` 出现，窗口 `Mem Reduct` 337×415 `IsViewable`，截图 `337x415 sRGB` 成功；测试后无遗留 Xvfb/openbox/app 进程 |
| 生产 GUI 构建（`scripts/ci/build-production-gui.sh`，未装系统） | 成功：`memreduct-zamak-production`、`memreduct-zamak-ci-test`、`memreduct-zamak-helper`；无测试符号/测试环境钩子泄漏 |
| 默认构建 4 gate 反汇编（`scripts/ci/verify-gate-disassembly.sh`） | 4/4 PASS（全部 returns_0） |
| `m1-opt-in-candidate` 构建（`scripts/ci/build-production-crossproc-gui.sh m1-opt-in-candidate`） | 成功（`/dev/shm/r92a/crossproc/`）：`memreduct-zamak-production-crossproc-candidate` sha `ef9c0ba6…`，大小 2250752；4 gate 期望=0/1/1/1 实测 PASS；workingset helper sha `d2809f5f…`；未安装、未执行 |

注：全量测试曾被 `/tmp`（7.8G tmpfs，满 100%）与 `TMPDIR` 过长导致
`test_crossproc` 的路径长度边界测试失败；改用 `/dev/shm/r92t`（短路径）
后 1140 OK。这是环境限制，不是产品缺陷。

## 7. 产物与源码 SHA-256（本地构建记录）

`/dev/shm/r92a/p2b/source-and-binary-sha256.txt`（默认构建）关键项：

```
c2c1da51a3780db463e1db1849ffcd8376ba7ca24a20c0c2f631e406a9353808  native/scheduler.c
23bd64ff23d5d56cfaa5992412726e6041e088c0e0c2af8e6387155a22c208ef  native/scheduler.h
3c556dee73c5f83cc4dc6cf8993f1381eff7a8a97bf27400e8f05a0158e2943f  native/app_coop.c
ca0f84231976cd858653f3b0d9873aa8ea448a82c4a7efa551a351a33819a24f  native/app_coop.h
a2a20b4c96160b1dfe95a247e9773ed51d1230ac4a3bc79b5e3f8041cf8aa29d  src/main.zm
8fe40e7fced83596ae84c5e390c7ee2e0fca40ce12fb6859cb3550644e917270  memreduct-zamak-production
d29bca37b8821b697b3b21b527fc709564b83d295dc5f3315433525b5f7cec5d  memreduct-zamak-ci-test
00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68  memreduct-zamak-helper
```

`m1-opt-in-candidate` 构建：

```
ef9c0ba634ccc44de0576a4a16940282c841d076b5da4c4e30e8471e849ff488  memreduct-zamak-production-crossproc-candidate
d2809f5fb6562e3e9b77188b7016d7d48fd1674ed41e3e74594bcf25f53c5c71  memreduct-zamak-workingset-helper
```

其余改动源码 SHA-256：

```
103cecd4db222d08c7b6bb10a883a699218ce0b465f9c2b36ea7181e6ad941b4  scripts/r9_1_slab_verify.py
ea60fb4a70a0439782ce78141eb8dc29916cf6d99878db5b1f06a1dff7ef4b92  tests/test_r9_app_coop.py
a2a99357e40ef388a60c22254c874df3cc0fda539e37450ccba4867d081f58a0  tests/test_r9_scheduler.py
724163817f1fc14cdd271dc4954e1fea32998774d453f133e167c56128aae0dc  tests/test_r9_slab_verify.py
```

## 8. 合并前文件树（相对 `3958c8d`）

本次提交改动文件（仅这 13 个，均为仓库受控文件；不含 `/dev/shm` 构建产物、
`build/`、`artifacts/`、`__pycache__`）：

```
docs/R9-1-AB-RESULTS.md         # R9.2 测量方法限制勘误
docs/R9-1-ACCEPTANCE.md         # 顶部勘误注记
docs/R9-2-ACCEPTANCE.md         # 本文件
native/app_coop.c               # 身份/权限/scope 验证、probe 与 TRIM 分离
native/app_coop.h
native/scheduler.c              # NULL 修复、单目标 coop、冷却、真实 PSI 采样、语义更名
native/scheduler.h
scripts/r9_1_slab_verify.py     # 真实 SHA256、三快照、真实 write 返回
src/main.zm                     # GUI 协作状态行改为 verified/rejected
tests/test_r9_app_coop.py       # 恶意/残留/错误 UID/穿越/正常授权
tests/test_r9_scheduler.py      # ASan/UBSan、真实 socket 空指针回归、冷却/PSI/失败一致性
tests/test_r9_slab_verify.py    # 新增：tamper 检测与采样顺序
```

关键产物：
- 统一 CI 构建：`build/memreduct_zamak-057b67673940dfb579de314bfe9456dab76f86281d7df04cf62d2df7c0adcc19`
- 默认 production 三件套（`/dev/shm/r92a/p2b/`，见 §7 SHA）
- `m1-opt-in-candidate` 候选（`/dev/shm/r92a/crossproc/`，见 §7 SHA）

## 9. CI 结果

见 Draft PR checks（推送后由 GitHub Actions 运行）。本地未模拟 GitHub
runner；CI 通过后才可作为合并前证据。

## 10. 版本控制动作

- 未自动合并、关闭或删除任何既有 PR/分支；未强推、未删除远端分支。
- 新分支 `feat/r9-2-scheduler-coop-safety`，Draft PR base 为
  `feat/r9-1-real-effect-closure`（#53 的 head）。
- 面向 main 的统一候选（合并顺序，需 Owner 批准）：#52 → main，
  #53 → #52，本 PR → #53；三个 PR 均为 Draft，等审查/批准后由用户决定合并。
