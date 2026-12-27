# R11 正式生产版本（production-release）

- 日期：2026-12-26
- 分支：`feat/r11-release`（自 `origin/main` @ `6448a35` 创建）
- 构建脚本：`scripts/ci/build-production-release-gui.sh`
- 产物目录：`artifacts/r11/production-release/`（未入库，SHA-256 记录在本文件与 PR）
- 安装入口：`scripts/install-arch.sh --production-release` / `--check-production-release`
  （见 `docs/R11-INSTALL-PLAN.md`）

## 1. Profile 选择

**复用现有 `production-clean` profile（`m0-installed-release`），未新增 profile。**

理由：该 profile 已经是 R10 验收过的 gate 组合（pagecache gate 启用，crossproc /
advise / workingset gate 关闭），运行时使用 `gui_runtime_prod.c`、
`async_privileged_production.c`、`gui_window_prod.c`（无 CI 钩子），并已包含 R11
要求的全部功能。`build-production-release-gui.sh` 在其上只做发布打包：

1. 调 `scripts/ci/build-production-clean-gui.sh`（干净构建 + 全量测试 + 符号检查）；
2. 把 `memreduct-zamak-production-clean` 重命名为 `memreduct-zamak-production-release`；
3. 把 page-cache helper 与 Polkit policy 复制到产物目录（自包含）；
4. 写 `production-release-sha256.txt`（GUI / helper / policy 三行）；
5. 对 release 二进制重跑 gate 反汇编（`gate-disassembly.txt`）与 P3A ABI
   （`p3a-abi.log`）；
6. 写 `profile.txt` 与 `build-result.txt`。

## 2. 必需功能对照

| 要求 | 实现位置 | 状态 |
|---|---|---|
| 默认 file-first 均衡清理 | 主窗 Clean 按钮 → 均衡清理（默认）面板；`native/balance_*`、`native/scheduler.c`（`MR_SCHED_SCOPE_FILE_FIRST`，仅已纳入应用、仅文件页） | 已包含 |
| 独立手动 M0 全局页缓存清理 | 清理菜单第 2 行 `Manual: clean page cache — ENTIRE MACHINE, all users (needs authorization)`；`mr_start_reclaim` → `pkexec /usr/libexec/memreduct-zamak-helper pagecache` | 已包含（`mr_production_clean_enabled=1`） |
| M0 确认及 Polkit 授权 | 确认框（标题 `Clean page cache — entire machine`，正文说明代价、不承诺释放量）；Polkit action `io.github.milchstrasse_endless10.memreduct.zamak.pagecache`（`exec.path` 固定 helper） | 已包含 |
| 系统托盘 | `native/tray_bridge.c`（StatusNotifierItem + DBusMenu：状态行、Show window、Clean now、Quit；60 槽历史曲线 PNG 图标，tier 同色）；`mr_tray_start_default` / `mr_tray_poll` | 已包含 |
| 实时内存诊断 | 主窗三组指标 + ZRAM 摘要行；设置页内存构成（10 行 + ZRAM/Swap 详情 4 行，只读快照） | 已包含 |
| 自动清理规则编辑器 | 设置页控件 160–164（滞回、定时开关、间隔、PSI 守卫、机制掩码），`native/auto_rules.c` | 已包含（默认关闭） |
| 设置持久化及恢复 | `native/preferences_store.c`（事务写、schema 2、损坏/未来 schema 备份恢复） | 已包含 |
| 完整结果解释和停止原因 | 均衡清理结果面板（请求/接受/稳态观测/停止原因）；M0 结果面板（请求状态 / 目标变化 / 整机观测变化）；调度器停止原因双语文本 | 已包含 |
| 关闭 M1 PAGEOUT | `mr_workingset_gui_enabled=0`；production profile 不编入 workingset helper / policy | 已关闭 |
| 默认 scope-slab 关闭 | `mr_sched_config_default().slab_enabled=0`（仅显式 opt-in） | 已关闭 |
| 全局 Slab 回收关闭 | `mr_sched_gate_global_slab()` 恒 0；不安装 workingset/crossproc 组件 | 已关闭 |
| 未授权应用协作释放关闭 | `coop_enabled=0`；`mr_sched_gate_app_coop()` 仅在已验证 opt-in 端点时为 1 | 已关闭 |
| 默认自动清理关闭 | `mr_auto_rules_default().enabled=0`、`interval_enable=0`、`mechanism_mask=1`（仅 scope-file） | 已关闭 |

## 3. 禁止项核对

| 禁止项 | 检查方式 | 结果 |
|---|---|---|
| CI 钩子 / 测试环境变量旁路 | `production_release_preflight` 扫描 `MEMREDUCT_CI`、`MEMREDUCT_TEST`、`P2C_FONT_CANDIDATE` 字符串；`nm` 检查 `mr_gui_test_*`、`mr_ci_emit`、`mr_start_reclaim_mock`、`mr_(xproc\|cand)_test_*`、`production_*_gate_*` | 无 |
| 模拟数据 | production profile 使用 `gui_runtime_prod.c`（`mr_runtime_emit` 为空实现），不链接 `gui_test.c` | 无 |
| 测试符号 | 同上 `nm` 检查 + `production-symbols.txt` | 无 |
| 实验性权限组件 | release 模式 `have_xproc=0`，只装 6 个目标，不装 crossproc/workingset helper/policy | 未安装 |

## 4. Gate 语义逐项说明

| Gate 符号 | 语义 | production-release 值 | 说明 |
|---|---|---|---|
| `mr_production_clean_enabled` | M0 页缓存清理（pkexec → helper `pagecache`）是否编入 | **1** | 仅 `build-production-clean-gui.sh` 用 `production_clean_gate_enabled.c` 替换默认 TU；默认构建为 0 |
| `mr_xproc_capability_enabled` | 跨进程能力（实验性 crossproc helper）是否编入 | **0** | 默认 TU；release 不安装 crossproc helper/policy |
| `mr_crossproc_advise_enabled` | 跨进程 advise（实验性）是否编入 | **0** | 默认 TU |
| `mr_workingset_gui_enabled` | M1 PAGEOUT / 工作集回收 GUI 是否编入 | **0** | 默认 TU；production profile 不编入 workingset helper |
| `mr_sched_gate_scope_mechanisms()` | 用户自己的 cgroup scope 机制（file-first / scope-slab） | 1 | 始终开启；scope-slab 仍受 `slab_enabled=0` 限制 |
| `mr_sched_gate_app_coop()` | 协作释放（需已验证 opt-in 端点） | 0（无端点时） | 默认 `coop_enabled=0`，不探测其他进程 socket |
| `mr_sched_gate_global_pagecache()` | 调度器全局页缓存候选 | 镜像 `mr_production_clean_enabled` | 但全局 drop_caches 不是调度器注册候选，自动模式不可达 |
| `mr_sched_gate_global_slab()` | 全局 Slab（drop_caches=2） | **0** | 恒 0，直到 Owner 单独批准安装接线 |
| `slab_enabled`（sched config） | scope-slab 候选 | **0** | 默认关闭，仅显式 opt-in |
| `coop_enabled`（sched config） | 协作释放候选 | **0** | 默认关闭 |

## 5. 构建结果

构建命令：

```bash
ARTIFACT_DIR="$PWD/artifacts/r11/production-release" \
  bash scripts/ci/build-production-release-gui.sh
```

| 产物 | SHA-256 |
|---|---|
| `memreduct-zamak-production-release` | eb4b9587e61df7119cf52b7c57c83f043252c471ec174ca00b8a1b957103f8f0 |
| `memreduct-zamak-helper` | 00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68 |
| `io.github.milchstrasse_endless10.memreduct.zamak.policy` | 1f4eced31a2c8da2fb9f67f7af3c5c8e518d95f8138ad7441f43396a5394b029 |

- `production-release-sha256.txt`：三行与上表一致；安装器预检查逐行匹配。
- `gate-disassembly.txt`：4/4 PASS（pagecache=1，crossproc/advise/workingset=0）。
- `p3a-abi.log`：`leg_a=PASS`，`leg_a_pass=61 leg_a_fail=0 leg_a_not_run=0`。
- `profile.txt`：`profile=production-release`、`base_profile=m0-installed-release`、
  `pagecache_gate=enabled`、`crossproc_gate=disabled`、`advise_gate=disabled`、
  `workingset_gate=disabled`、`runtime=production-no-test-hooks`。
- `production-symbols.txt`：无测试钩子/禁用 gate 符号，4 个 gate 符号均为 `T`。
- 构建内全量 unittest：1248 tests OK（skipped=6，expected failures=1）；`zam test .`：
  196 passed；`zam check .`：CHECK OK。
- 说明：P3A ABI 步骤通过 python3 `subprocess(close_fds=True)` 启动，避免长会话继承
  超过 `FD_SETSIZE` 的 fd 导致 gdb 自身 abort（`bit out of range 0 - FD_SETSIZE on
  fd_set`）；这是调用环境问题，不是产品缺陷。

## 6. 干净构建与增量构建一致性

- `scripts/zam-build.sh` 统一构建门：每次构建前清理项目对象并强制重建（规避 zam 0.2.0
  传递 include 缓存缺陷），干净构建与增量构建输出同一二进制；
  `tests/test_r10_build_cache.py` 覆盖删除/重命名 included `.c`、失败构建清理、
  增量 vs 干净构建符号与行为一致。
- 本报告 §5 的 release 产物由 `build-production-clean-gui.sh` 在私有工作树中
  干净构建得到（`build-tree.*` 构建后删除）。

## 7. 生产符号检查

`production-symbols.txt` 由 `build-production-clean-gui.sh` 生成；`nm` 检查无
`mr_gui_test_*` / `mr_ci_emit` / `mr_start_reclaim_mock` / `mr_(xproc|cand)_test_*`
/ `production_*_gate_*` 符号，`mr_production_clean_enabled` 存在且
`production_clean_gate_default` 不存在。`production_release_preflight` 在安装前
再次检查 18 个必需功能符号与禁止字符串。

## 8. 已知限制

- 托盘历史曲线已实现（`native/tray_bridge.c` 60 槽镜像 ring + 32×32 PNG 图标，
  经 `app_indicator_set_icon_theme_path` 交给 SNI 宿主；库/目录不可用时回退 tier 图标名）。
- 顶栏托盘图标可见性取决于 Omarchy 栏布局（R11 后续已按 Owner 批准在
  `bar.layout.right` 加入 `omarchy.tray` 并 pin `memreduct-linux`，见
  `docs/R11-FINAL-ACCEPTANCE.md` §6）。
- 真实应用协作释放（app_coop）仍 BLOCKED（无带官方接口的应用）。
- 真实 PAGEOUT / scope-slab / 全局 drop_caches=2/3 未执行，默认关闭。
