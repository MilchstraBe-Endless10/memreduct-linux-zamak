# R11 真机验收记录（真实 Hyprland 桌面，2026-12-26）

本记录只写本轮在真实桌面会话里实际执行并观察到的事实；未执行的项目单独列出。
原始证据保存在本机 `artifacts/r11-real/`（未入库，含截图与日志；本文件已脱敏，
不包含本机用户名、主机名、私有路径与会话标识）。

## 0. 环境

- 会话：本地 Hyprland 0.56.2（Wayland `wayland-1`，`DISPLAY=:0`），
  `loginctl` 显示 `Active=yes`、`Remote=no`。
- 托盘宿主：Omarchy quickshell，提供 `org.kde.StatusNotifierWatcher` 与
  `org.kde.StatusNotifierHost`（`IsStatusNotifierHostRegistered=true`）。
- Polkit：`polkitd` 运行中，`hyprpolkitagent` 作为认证代理运行中。
- 输入工具：`wtype`（zwp_virtual_keyboard）可用；`ydotool` 存在但本机 Hyprland
  丢弃其虚拟设备事件（既有 `--probe-ydotool` 结论，本轮未改）。
- 二进制（本轮真机验收使用的 R10 构建，SHA-256 记录在案）：
  - production：`artifacts/p2b/memreduct-zamak-production`
    （SHA-256 `8f5238966b4f89555e541ddd40417437ba20af717eedfc847ed3bd1fc8bc29df`）
  - production-clean（m0-installed-release，pagecache gate 启用）：
    `artifacts/p0a/memreduct-zamak-production-clean`
    （SHA-256 `a0da910e02a2448e6233296d25fe411750612dbf810a45bb853685e9d7786a68`）
  - CI 测试二进制：`artifacts/p2b/memreduct-zamak-ci-test`
    （SHA-256 `e031c61b7e28f8426d8c45fa80cac25ebaa26363efa496f97936d1610c243505`）
- 已安装组件（真机验收时系统里已有的旧构建）：`/usr/libexec/memreduct-zamak-helper`
  （root:root 0755，`pagecache` 路径与当前源码一致）、Polkit action
  `io.github.milchstrasse_endless10.memreduct.zamak.pagecache`
  （`allow_active=auth_admin`，`exec.path` 固定为 helper 路径；与仓库
  `packaging/polkit-1/actions/` 中定义逐字节一致）。
- R11-FINAL 的正式 `production-release` 构建与安装器接线见
  `docs/R11-PRODUCTION-RELEASE.md` 与 `docs/R11-INSTALL-PLAN.md`；真机安装/回滚/
  重装等待 Owner 批准后执行，本记录不把它们写成已完成。

## 1. 真实输入（Hyprland + wtype）

### 1.1 `scripts/ci/input-integrity-hyprland.sh`

- 命令：`ARTIFACT_DIR=artifacts/r11-real/input-integrity bash scripts/ci/input-integrity-hyprland.sh artifacts/p2b/memreduct-zamak-ci-test`
- 结果：**PASS** — `sent=36 arrived_first_try=36 arrived_after_resend=0 lost=0
  loss_rate=0.0000 skipped_rounds=0`（3 轮 × 12 键：Right/Left/F2/Tab/Escape，
  全部在真实 Hyprland 会话里由 wtype 注入并到达应用侧标记）。
- 报告：`artifacts/r11-real/input-integrity/input-integrity-report.json`。

### 1.2 `scripts/ci/p3a-recovery-gui-hyprland.sh`

- 命令：`ARTIFACT_DIR=artifacts/r11-real/p3a-recovery-hyprland bash scripts/ci/p3a-recovery-gui-hyprland.sh artifacts/p2b/memreduct-zamak-ci-test`
- 结果：**PASS** — 真实键盘事件（F2、Tab、Return）经键桥到达设置窗
  Reset 确认框：
  - R1：损坏的 `preferences.conf` 被备份（0600 `.preferences.bak.*`）并恢复默认
    （`CI_PREFERENCES_RECOVERED status=0`，恢复后 `schema=1`）；
  - R2：符号链接对象被拒绝（`status=5`），原对象未改动、未生成备份；
  - 全程未出现任何 clean 路径标记。
- 截图：`artifacts/r11-real/p3a-recovery-hyprland/p3a-recovery-hyprland-success.png`、
  `p3a-recovery-hyprland-refused.png`。
- 备注：首次运行因车道自身竞态退出 1（`ps -o comm=` 在 `stdbuf` exec 前读到
  `stdbuf`，`pgrep -P` 尚无子进程，`set -e` 下 `[[ -n "$resolved" ]] && app_pid=...`
  返回 1 直接退出）；第二次运行通过。属车道脚本竞态，不是产品缺陷。
  R11-FINAL 已修复该竞态（`resolve_app_pid()` 轮询解析，失败时给出明确错误并退出 1），
  并新增回归测试 `tests/test_r11_hyprland_lane.py`（4 tests OK）。

## 2. 真实桌面托盘（Hyprland + quickshell StatusNotifierWatcher）

- 在真实会话里以隔离的 `HOME`/`XDG_CONFIG_HOME` 启动 production 二进制。
- 注册：`org.kde.StatusNotifierWatcher.RegisteredStatusNotifierItems` 中出现
  `:1.123113/org/ayatana/NotificationItem/memreduct_linux`。
- 条目属性（`org.kde.StatusNotifierItem.GetAll`）：`Id=memreduct-linux`、
  `Category=ApplicationStatus`、`Status=Active`、`IconName=dialog-warning`
  （tier 1 警告图标）、`Title=Mem Reduct Linux`、
  `Menu=/org/ayatana/NotificationItem/memreduct_linux/Menu`。
- DBusMenu 布局（`com.canonical.dbusmenu.GetLayout`）：
  - 状态行（不可点击）：`Memory 86.6% · PSI 2.8% elevated`，随采样实时变化
    （本轮观察到 85.5% / 85.9% / 76.9% / 84.5% / 86.6%，PSI 措辞在
    `high`/`elevated` 间切换）；
  - 分隔线；`Show window`；`Clean now`；分隔线；`Quit`。
- `Show window`（DBusMenu `Event` id 4）：活动窗口从另一个应用窗口切换为
  Mem Reduct——真实合成器上完成聚焦/提升。
- `Quit`（DBusMenu `Event` id 7）：进程退出、窗口消失、watcher 条目移除。
- 说明：本机 Omarchy 栏布局 `bar.layout.tray = []`（未放置 tray 控件），因此图标
  已注册到 watcher 但不会画在顶栏；托盘菜单本身通过 watcher/DBusMenu 正常工作。
  这是桌面栏配置限制，不是应用缺陷；最小配置建议与恢复方法见
  `docs/R11-FINAL-ACCEPTANCE.md` §6。R11 后续已按 Owner 批准在
  `bar.layout.right` 加入 `omarchy.tray` 并 pin `memreduct-linux`，顶栏已显示
  历史曲线图标（见 `docs/R11-FINAL-ACCEPTANCE.md` §3.5/§6）。
- 证据：`artifacts/r11-real/tray/`（`watcher-items.txt`、`item-properties.txt`、
  `menu-layout.txt`、`show-window.txt`、`desktop-with-tray.png`、`bar-top.png`）。

## 3. 真实 Polkit 授权 + 真实页缓存回收（production-clean 二进制）

- 在真实会话里以隔离的 `HOME`/`XDG_CONFIG_HOME` 启动
  `artifacts/p0a/memreduct-zamak-production-clean`。
- 经托盘 `Clean now`（DBusMenu `Event` id 5）进入确认框：
  “Clean page cache / Drops clean page cache only. / Re-reads slower; no amount
  guaranteed.”，`Run`（默认焦点）/ `Cancel`。
- 用真实键盘 `Return`（wtype）确认 → GUI 调起
  `pkexec /usr/libexec/memreduct-zamak-helper pagecache` → 真实桌面上弹出
  hyprpolkitagent 认证对话框 → Owner 输入密码完成授权。
- 系统日志（`journalctl`，PID 已省略）：
  - `pkexec: pam_unix(polkit-1:session): session opened for user root(uid=0) by <user>(uid=1000)`
  - `pkexec: <user>: Executing command [USER=root] [COMMAND=/usr/libexec/memreduct-zamak-helper pagecache]`
  - `kernel: memreduct-zamak: drop_caches: 1`
- GUI 状态行显示：`Kernel accepted the page cache reclaim request`。
- 内存观测：清理前 `MemAvailable 2,698,104 kB`、`Cached 2,744,140 kB`；
  清理后 `MemAvailable 2,439,888 kB`、`Cached 1,720,396 kB`——`Cached`
  下降约 1.0 GB（`drop_caches=1` 的直接效果）；`MemAvailable` 受同机其他进程并发
  分配影响（本机有 cgroup 内存管理进程在运行），**不据此宣称整机净物理内存释放**。
  R11-FINAL 的 M0 结果面板把请求状态、目标变化（Cached）与整机观测变化
  （MemAvailable）分开展示，并明确标注“观测变化不是软件释放量”。
- 证据：`artifacts/r11-real/clean/`（`confirm-dialog.png`、`gui-result.png`、
  `journal-polkit-dropcaches.txt`、`meminfo-after.txt`）。

## 4. 本轮未执行 / 仍受限

1. **真机安装/回滚/重装**：未执行。R11-FINAL 已完成正式 `production-release`
   构建、安装器 `--production-release` / `--check-production-release` 接线与沙箱
   安装/回滚/重装测试；真实系统安装需要 sudo，等待 Owner 明确批准后按
   `docs/R11-INSTALL-PLAN.md` 执行 10 项验收。
2. **真实应用协作释放（app_coop TRIM）**：仍 BLOCKED——没有带官方外部接口的应用。
3. **自动模式真实执行**：未执行（默认关闭；每次自动清理都会弹 Polkit 认证）。
   R11-FINAL 用受控 fixture + 隔离配置完成了自动清理规则验收
   （`tests/test_r11_auto_acceptance.py`，12 tests OK），不制造整机高内存压力。
4. **真实 PAGEOUT / scope-slab / 全局 drop_caches=2/3**：未执行；本轮只经产品路径
   执行了 `drop_caches=1`（页缓存）。如需再次执行真实全局 M0 回收，单独申请批准。
5. **顶栏托盘图标可见性**：本机栏布局未放 tray 控件（`tray: []`），图标注册与菜单
   已验证，但未画在顶栏；把 tray 控件加入栏布局后才会显示（未经批准不改栏布局）。
6. **托盘历史曲线绘制**：R11 后续已实现（`native/tray_bridge.c` 60 槽镜像 ring +
   32×32 PNG 图标，tier 同色；真实桌面顶栏已显示）；见 `docs/R11-FINAL-ACCEPTANCE.md` §3.5。
