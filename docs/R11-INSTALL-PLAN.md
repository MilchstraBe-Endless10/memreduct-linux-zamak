# R11 安装计划（production-release 正式安装 / 回滚 / 重装）

- 日期：2026-12-26
- 适用产物：`artifacts/r11/production-release/`（`scripts/ci/build-production-release-gui.sh` 生成）
- 安装器：`scripts/install-arch.sh`（`--production-release` / `--check-production-release`）
- 回滚器：`scripts/rollback-arch.sh <backup-directory>`
- 状态：**真实安装/回滚/重装 10 项验收已全部执行（VERIFIED，见 §8）；真实 M0 与全局
  drop_caches=2/3 受控实验见 `docs/R11-FINAL-ACCEPTANCE.md` §8.5。** 本计划中的真实
  安装命令需要 sudo，未经批准不得执行。

## 1. 产物目录（自包含）

`artifacts/r11/production-release/` 包含：

| 文件 | 用途 |
|---|---|
| `memreduct-zamak-production-release` | 正式 GUI 二进制（production-clean profile 重命名） |
| `memreduct-zamak-helper` | 页缓存 helper（`pagecache` 子命令，Polkit 授权后由 pkexec 调用） |
| `io.github.milchstrasse_endless10.memreduct.zamak.policy` | pagecache Polkit action（`exec.path` 固定 `/usr/libexec/memreduct-zamak-helper`） |
| `production-release-sha256.txt` | GUI / helper / policy 三行 SHA-256 清单（安装前检查逐行匹配） |
| `gate-disassembly.txt` | gate 反汇编证明（`mr_production_clean_enabled=1`，其余三 gate=0） |
| `p3a-abi.log` | P3A 偏好 ABI 实跑日志（61 asserts） |
| `profile.txt` | profile 摘要（production-release / m0-installed-release / 各 gate 状态） |
| `build-result.txt` | 构建结果标记 |

`scripts/install-arch.sh --production-release <abs gui>` 只接受该目录布局：helper 与
policy 从 GUI 同目录读取，`production-release-sha256.txt` 必须与三者逐字节匹配。

## 2. 安装目标文件清单（6 个）

`bash scripts/install-arch.sh --manifest` 输出（release 模式不追加 crossproc/workingset）：

```
/usr/bin/memreduct-zamak
/usr/libexec/memreduct-zamak-helper
/usr/share/applications/memreduct-zamak.desktop
/usr/share/licenses/memreduct-zamak/LICENSE
/usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md
/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy
```

**不安装**：`memreduct-zamak-crossproc-helper`、`memreduct-zamak-workingset-helper`
及各自的 Polkit policy（实验性权限组件；release 模式 `have_xproc=0`，即使构建树里
存在也不会安装）。

## 3. 安装前检查（预检查入口，不需要 root，不写任何文件）

```bash
bash scripts/install-arch.sh --check-production-release \
  "$PWD/artifacts/r11/production-release/memreduct-zamak-production-release"
```

预检查逐项验证：

1. GUI 是可执行普通文件、非符号链接；helper 与 policy 位于同目录且非符号链接。
2. `nm` / `strings` / `objdump` 可用。
3. gate 反汇编规格：`mr_production_clean_enabled=1,mr_xproc_capability_enabled=0,mr_crossproc_advise_enabled=0,mr_workingset_gui_enabled=0`。
4. 无测试钩子符号/字符串：`mr_gui_test_*`、`mr_ci_emit`、`mr_start_reclaim_mock`、
   `mr_(xproc|cand)_test_*`、`production_*_gate_*`、`MEMREDUCT_CI`、`MEMREDUCT_TEST`、
   `P2C_FONT_CANDIDATE`。
5. 18 个必需功能符号存在（`mr_start_reclaim`、`mr_reclaim_preflight`、`mr_self_reclaim`、
   `mr_bal_bridge_policy_plan`/`run_batch`/`finish`、`mr_tray_start_default`/`mr_tray_poll`、
   `mr_auto_gui_round`/`mr_auto_gui_last_decision`、`mr_preferences_auto_enabled`/
   `mr_preferences_set_auto_hysteresis`、`mr_zram_gui_refresh`、`mr_gui_show_main_window`
   与 4 个 gate 符号）。
6. policy 含 pagecache action 且 `exec.path` 固定为 `/usr/libexec/memreduct-zamak-helper`。
7. helper 不含 `MR_XPROC_PROTOCOL_ABI` / `MR_WORKINGSET_PROTOCOL_ABI` 实验协议标记。
8. `production-release-sha256.txt` 三行与 GUI / helper / policy 实际 SHA-256 匹配。

通过时打印一行：

```
Production-release preflight passed: profile=production-release pagecache_gate=enabled crossproc_gate=disabled advise_gate=disabled workingset_gate=disabled no_test_hooks=true gui_sha256=... helper_sha256=... policy_sha256=... install=not_run
```

默认无参 `bash scripts/install-arch.sh` 已改为 **exit 2 拒绝**：默认路径安装的是
`build/memreduct_zamak-*`（含 CI 钩子的构建），不得进入正式安装；正式入口只有
`--production-release`。

## 4. 沙箱安装 / 回滚 / 重装（已验证，不需要 root）

```bash
# 沙箱安装（前缀重定向全部 /usr 目标，不触碰系统）
MEMREDUCT_ZAMAK_INSTALL_PREFIX=/tmp/mr-r11-sandbox \
  bash scripts/install-arch.sh --production-release \
  "$PWD/artifacts/r11/production-release/memreduct-zamak-production-release"

# 备份目录（沙箱内）
ls /tmp/mr-r11-sandbox/var/lib/memreduct-zamak-backup/

# 沙箱回滚（恢复安装前状态）
MEMREDUCT_ZAMAK_INSTALL_PREFIX=/tmp/mr-r11-sandbox \
  bash scripts/rollback-arch.sh /tmp/mr-r11-sandbox/var/lib/memreduct-zamak-backup/<timestamp>

# 沙箱重装
MEMREDUCT_ZAMAK_INSTALL_PREFIX=/tmp/mr-r11-sandbox \
  bash scripts/install-arch.sh --production-release \
  "$PWD/artifacts/r11/production-release/memreduct-zamak-production-release"
```

沙箱往返由 `tests/test_r11_install_release.py`（11 tests）与
`tests/test_install_rollback.py` / `tests/test_install_uninstall_package.py` 覆盖：
只装 6 个目标、不装 crossproc/workingset、安装→回滚→重装往返、篡改 helper/policy
被拒绝、缺功能符号/测试钩子/gate 不符/manifest 不匹配被拒绝。

## 5. 真实安装（等待 Owner 批准后执行）

> 以下命令需要 sudo，**未经 Owner 明确批准不得执行**。安装器在非 root 且无沙箱前缀时
> 直接退出 1，不写任何文件。

```bash
# 5.1 预检查（不需要 root）
bash scripts/install-arch.sh --check-production-release \
  "$PWD/artifacts/r11/production-release/memreduct-zamak-production-release"

# 5.2 正式安装（事务：备份 → 暂存 → 校验 → 提交；任何一步失败自动回滚）
sudo bash scripts/install-arch.sh --production-release \
  "$PWD/artifacts/r11/production-release/memreduct-zamak-production-release"

# 5.3 记录备份目录（安装器输出 /var/lib/memreduct-zamak-backup/<timestamp>）
sudo ls -l /var/lib/memreduct-zamak-backup/
```

安装事务行为：

- 备份目录：`/var/lib/memreduct-zamak-backup/<YYYYMMDD-HHMMSS-NNNNNNNNN>/`（0700 root:root），
  含 `manifest.txt`（existed/absent、逻辑目标路径、owner、mode、sha256）、
  `sha256sums.txt`、`files/`（已存在文件的原始字节）。
- 事务锁：`/var/lib/memreduct-zamak-backup/.install-lock`，并发安装/回滚快速失败。
- 备份自校验：manifest 自验证 + `sha256sum -c` 通过后才开始写入。
- 暂存与提交：所有目标先写入暂存，再逐个提交；提交前校验安装后 GUI/helper/policy
  SHA-256 与 manifest 一致，并执行 `pkaction --action-id
  io.github.milchstrasse_endless10.memreduct.zamak.pagecache`。
- 失败回滚：任何一步失败由 trap 调用同一恢复循环，恢复备份中的原始字节/owner/mode，
  删除安装前不存在的目标。
- 不覆盖用户配置：安装器只写上述 6 个系统路径，不触碰
  `~/.config/memreduct-zamak/preferences.conf` 或任何用户目录。
- 成功消息：`Installed production-release. Run memreduct-zamak as a normal user (never sudo).`

## 6. 真实回滚（等待 Owner 批准后执行）

```bash
sudo bash scripts/rollback-arch.sh /var/lib/memreduct-zamak-backup/<timestamp>
```

回滚器把备份当作不可信数据：校验 manifest 格式与允许目标列表、校验
`sha256sums.txt`、恢复每个字节与 mode 并逐一复核；任何失败非零退出。

## 7. 真实重装（等待 Owner 批准后执行）

```bash
sudo bash scripts/install-arch.sh --production-release \
  "$PWD/artifacts/r11/production-release/memreduct-zamak-production-release"
```

重装会生成新的备份目录（记录重装前的状态，即回滚后的旧版本），同样走完整事务。

## 8. 安装获批后的 10 项验收

1. 旧版本完整备份：安装前记录 `/usr/bin/memreduct-zamak`、`/usr/libexec/memreduct-zamak-helper`、
   `/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy`
   的 SHA-256/owner/mode，并确认安装器生成的备份目录内容与之一致。
   **VERIFIED**：备份 `/var/lib/memreduct-zamak-backup/20261227-140718-634911520`，manifest 6 条 `existed`，`files/` 6 文件 SHA-256 与安装前一致（`artifacts/r11-real/install-acceptance/01-pre-install-state.txt`、`04-backup-contents.txt`）。
2. 正式安装：执行 §5.2，退出码 0，输出成功消息。
   **VERIFIED**：EXIT=0，输出成功消息（`03-install.txt`）。
3. 已安装文件 SHA-256 核对：6 个目标逐一 `sha256sum`，与
   `production-release-sha256.txt` / 构建产物一致。
   **VERIFIED**：GUI `eb4b9587…`、helper `00d0debc…`、policy `1f4eced3…`、desktop `9a6ffadd…`、LICENSE `3972dc97…`、THIRD-PARTY `05032acf…`（`05-installed-sha256.txt`）。
4. GUI 启动：以普通用户（非 sudo）启动 `memreduct-zamak`，主窗正常显示。
   **VERIFIED**：隔离 `HOME`/`XDG_*` 下启动，主窗 337×416 正常显示（`screens/01-main-window.png`）。
5. Hyprland 输入及托盘验证：真实键盘事件到达；StatusNotifierItem 注册到 quickshell
   watcher，DBusMenu `Show window` / `Quit` 可用（顶栏图标可见性取决于栏布局，见
   `docs/R11-FINAL-ACCEPTANCE.md` §6）。
   **VERIFIED**：F2/Tab/Space/End/Return/Escape 到达；SNI `memreduct-linux` + sparkline 图标；`Show window` 聚焦主窗、`Quit` 退出进程（`05-tray-sni.txt`）。
6. 设置持久化验证：修改设置 → 关闭 → 重启 → 值恢复；损坏文件走恢复路径。
   **VERIFIED**：键盘改 `zh-CN` 落盘 0600 `preferences.conf`，重启后中文界面恢复；损坏文件备份为 0600 `.preferences.bak.*` 并恢复默认（`06-preferences-zh.conf`、`screens/05-main-zh-after-restart.png`、`screens/09-settings-recovered.png`）。
7. 受控 file-first 清理验证：均衡清理只对已纳入应用、仅文件页；不触发 M0/M1/全局 Slab。
   **VERIFIED**：telemetry 请求 96 MiB / 接受 95.1 MiB / 3 批 / `pressure_worse` / `idle`；仅对已纳入 scope 写 `memory.reclaim` `swappiness=0`；无 helper/pkexec 进程（`11-smart-clean-last.json`、`screens/14-smart-settled.png`）。
8. 安装事务回滚：`sudo bash scripts/rollback-arch.sh <backup>` 恢复旧版本，SHA-256 与
   安装前一致。**VERIFIED**：`Rollback complete: 6 target(s) restored to their exact pre-install state.`；6 目标 SHA-256 与安装前一致（`13-rollback.txt`）。
9. 旧版本恢复验证：回滚后旧版本 GUI 可启动、组件完整。**VERIFIED**：旧版本 GUI（`950c69b7…`）启动并显示主窗；旧构建早于托盘桥接，无 SNI 图标属预期（`screens/15-old-version-main.png`）。
10. 正式版本重新安装：再次执行 §5.2，SHA-256 与验收产物一致，GUI 可启动。**VERIFIED**：EXIT=0，新备份 `/var/lib/memreduct-zamak-backup/20261227-142505-586200576`；6 目标 SHA-256 与 `production-release-sha256.txt` 一致；重装后 GUI 启动正常并注册 sparkline SNI（`14-reinstall.txt`、`15-reinstall-gui.txt`、`screens/16-reinstalled-main.png`）。

真实全局 M0 页缓存回收如需再次执行，单独申请批准；不默认执行 PAGEOUT / 全局 Slab /
其他实验性回收。

## 9. 剩余风险

- 真实安装会替换系统里 12-17 的旧构建（helper 与 policy 一并替换）；回滚依赖备份目录
  完整保留，验收完成前不要删除 `/var/lib/memreduct-zamak-backup/`。
- 安装后首次 M0 清理会再次弹出 Polkit 认证（`allow_active=auth_admin`），需要 Owner
  在场输入密码；不批准则 M0 行保持可用但不会执行。
- 顶栏托盘图标可见性取决于 Omarchy 栏布局（本机 `bar.layout.tray = []`），与安装无关。
- 自动模式默认关闭；开启后每次触发仍走同一 file-first 路径，不触碰 M0/M1/全局 Slab。
