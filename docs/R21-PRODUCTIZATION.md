# R21 — anon/ZRAM 产品化：默认 opt-in、审计语义与安装预检

基线：`feat/r18-product-completeness` @ `8ce5cf5648dd118886a02061b3e25286449f2e6d`（PR #76 / Issue #75 合并后）；Issue #77。

## 目标与边界

R21 在 **Architecture A：普通用户 GUI + 现有内核能力** 边界内，把 R20 的 anon/ZRAM 路径接入可审计、默认关闭的产品流程：

- 默认不执行匿名页回收；Quick、自动清理始终 file-only；CLI 需显式 `--allow-anon`；GUI 的 Smart/Deep 在确认页明确提示并只有点击 Execute 才启用 opt-in 冷匿名页回收。
- 保留既有 per-scope cgroup v2 `memory.reclaim`、file-first、PSI/refault/Swap I/O/ZRAM/disk-swap/identity/取消等全部安全门，不放宽任何阈值。
- 不改冻结的 `mr_pc_result` / `mr_pc_result_v2` ABI；新增信息放在 CLI 报告/文本与 preflight 输出。
- 不创建/删除/调整 ZRAM，不执行 `swapoff`、全局 `drop_caches`、系统 PAGEOUT，不新增 root daemon/helper，不安装或覆盖 `/usr/bin/memreduct-zamak`。
- R19-C 与 R20 效果验证按当前真实主机受控入口执行（`docs/R19-C-EFFECT-EXPERIMENT.md`）；R19-C 真实主机模式不再因宿主全局 PSI/refault/swap 背景压力阻断，宿主压力只记录并作为 Control 校正后的描述性指标；未取得实测数据前不宣称净收益。

## 实现

### 1. 默认策略与显式 opt-in

- `native/product_clean.c`：`mr_pc_begin()` 将 `allow_anon < 0`（未指定）解析为 `0`；`MR_PC_QUICK` 始终强制 `0`。只有显式 `allow_anon = 1` 且模式不是 Quick 才会评估匿名候选。
- `native/balance_bridge.c`：`product_begin_round()` 对 GUI Smart/Deep 确认路径显式设置 `cfg.allow_anon = 1`，Quick/自动路径为 `0`；Deep 菜单/F10 两步确认路径（`mr_deep_worker()`）同样携带该显式同意；GUI 确认页文案明确标注 “opt-in cold anon after Execute / 点击执行即启用”。
- `native/memreduct_cli.c`：
  - 新增 `--allow-anon`（显式启用有界匿名页回收）；默认关闭；保留 `--no-anon` 兼容；同时给出两者返回用法错误（exit 2）；Quick 模式始终归一化为关闭。
  - 报告/JSON/文本增加 `anon_policy: "opt_in"`、有效的 `allow_anon` 与可读 `stop_reason`；文本结果增加 `anon policy: opt-in (enabled=...)` 与 `stop reason: ...`。
- `src/main.zm`：Smart 菜单与确认页文案更新为 opt-in cold anon；Quick 保持 file-only。

### 2. 审计、停止原因与 unknown 语义

- R20 的 `refault_high` / `refault_unknown` / 空 anon `no_anon` / `telemetry_missing` 继续通过候选审计 JSON/文本与 GUI 结果卡展示；CLI 文本/JSON 新增对应可读停止原因，避免新 token 落入未知文案。
- `refault_unknown` 保持 `telemetry_missing` 失败关闭，`refault_high` 保持 `refused`；所有未知遥测继续输出 `-1`/unavailable，不补零。
- 候选审计仍包含 `phase=anon`、`refault_anon_before/after/delta/window/rate/ratio` 与 `anon_refault_high` / `anon_refault_unknown` 汇总。

### 3. 只读 anon/ZRAM 安装前预检

- 新增 `scripts/check-anon-preflight.sh`：只读检查 `/sys/fs/cgroup/cgroup.controllers`、`/proc/swaps`、`/sys/block/zram*` 的 `disksize`/`mm_stat`/`io_stat`，按原生 `mr_zram_pool_room()` 语义校验 5 个 mm_stat 字段、4 个 io_stat 字段、压缩比阈值、256 MiB 物理 reserve 与至少 16 MiB 可用匿名页空间，输出 `anon_policy=opt_in`、`anon_default=off`、`cgroup_v2`、`swap_*`、`disk_swap`、`zram_*`、`zram_room_*`、`anon_runtime_ready` 与 `install=not_run`。
- 任何缺失/畸形/不可读字段输出 `unknown` 且保持 `anon_runtime_ready` 失败关闭；ZRAM 满/无可用空间输出 `no`；不写 sysfs/procfs/swap/cgroup。
- `scripts/install-arch.sh` 的 `--production-release` preflight 摘要增加 `anon_policy=opt_in anon_default=off anon_runtime_ready=...`，只报告运行时就绪状态，不修改安装 gate 默认值，不执行安装。

### 4. 测试与文档

- 新增 `tests/test_r21_productization.py`：preflight 脚本 fake root 正常/不健康/缺失场景；CLI `--allow-anon`/`--no-anon` 冲突与帮助文案；默认策略、桥接、GUI 文案、报告字段的静态断言。
- 扩展 `tests/test_r20_anon_zram.py` 产品 fixture：`allow_anon=-1` 默认不进入匿名阶段，显式 `allow_anon=1` 仍可选择匿名候选。
- 更新 `tests/test_install_rollback.py` 沙箱复制新 preflight 脚本，`tests/test_r11_install_release.py` 断言新摘要字段。
- 新增本文档与 `docs/release-notes/UNRELEASED.en.md` / `UNRELEASED.zh-CN.md` 草案（明确未发布）；同步 `memory/SHORT_TERM.md` / `memory/MEDIUM_TERM.md`。

## 验证

当前分支验证记录见 PR 与 Issue #77；最终结果绑定 PR head。验证命令包括定向 unittest、`python3 scripts/verify_project.py`、`bash -n scripts/*.sh`、`zam check .`、`zam test .`、`zam build .`、`git diff --check`，以及最终 head 全量 `python3 -m unittest discover -s tests` 和远端 CI。

## 当前验证边界

- R19-C 与 R20 的真实效果测量按当前真实主机受控入口与显式 opt-in 执行；R19-C 不再要求用户先降低后台负载，宿主背景压力仅记录并作为 Control 校正后的描述性指标；在取得完整协议原始数据前不宣称净收益、ZRAM 压缩率或延迟改善。
- 未操作宿主 Swap/ZRAM、未执行 `drop_caches`、未安装或覆盖系统文件；所有高影响测量均受安全门与有界预算约束。
- 未修改 PR #63；R22 beta/release 决定不在本 Issue 范围。
