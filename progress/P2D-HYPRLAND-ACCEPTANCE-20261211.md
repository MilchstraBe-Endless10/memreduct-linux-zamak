# P2d · 真实 Hyprland 0.56.2 桌面交互验收（Agent C）

- 日期：2026-12-11 22:39–23:59（+08:00）
- 执行环境：本机真实 Hyprland 会话（Hyprland 0.56.2，branch v0.56.2，commit efb50993780079460b0cbed1363e2166a2de1d9f，Wayland）
- 被测二进制：`zam build .` 默认构建（链接 `native/gui_test.c` + `native/gui_window_ci.c`，`MEMREDUCT_CI=1` 时 CI_* 标记通道可用；安全能力门为 default gate：production_clean/crossproc/advise/workingset 全部禁用）
- worktree：`/tmp/mrl-agentC`，分支 `dev/c-hyprland-acceptance`，基线 `main` `e681cae`
- 隔离配置：`XDG_CONFIG_HOME=/tmp/mrl-agentC-config`（目录 0700，`preferences.conf` 0600；`load_status=0` fresh load，安全门放行；未触碰用户真实 `~/.config`）
- 驱动脚本：`scripts/ci/p2d-hyprland-acceptance.sh`（本报告对应清单的完整可复现编码；末轮完整运行即其输出）
- 证据目录：`artifacts/p2d-hyprland/`（`markers.log` 标记全量日志、`shots/` 裁剪截图、`driver-results.txt`）
- 安全边界：全程零真实清理动作（未发送 102/103/104、F9/F10、清理按钮、自动清理开关；自动清理仅经主窗弹窗 target 205 可达，本轮从未发送）；无 root/sudo；未改系统配置；未碰 Swap/ZRAM/Polkit。

## 一、验收项逐条结果

| # | 验收项 | 结果 | 证据 |
|---|--------|------|------|
| A1 | 生产二进制在真实 Hyprland 启动并出窗 | **PASS** | `hyprctl clients` class=`memreduct-zamak-p2d`，title="Mem Reduct"，337×416；`shots/main-window.png` |
| A2 | 隔离配置安全门 + 偏好加载 | **PASS** | `CI_PREFERENCES load_status=0 language=0 theme=0 can_save=true`（0=fresh；6=拒绝未出现） |
| A3 | 绘制循环 | **PASS** | `CI_DRAW` + 每秒 `CI_LAYOUT_GROUP` ×3 组 |
| A4 | 界面数据真实性 | **PASS** | `CI_MEMORY source=/proc/meminfo MemTotal=16189928 MemAvailable=… CachedPageCache=… SReclaimableSlab=… SwapTotal=65938024 SwapFree=…`；System working set 正确显示 `Not available on Linux`；ZRAM 行真实（`/sys/block/zram0/mm_stat` 数值随时间漂移，非缓存假数据） |
| B1 | Tab 到达画布键盘处理器 | **FAIL（已知缺陷）** | 聚焦主窗后 `wtype -k Tab` 多次：零 `CI_KEY`/`CI_FOCUS` 标记。Tab 在 Zamak key controller 之前被 GTK 消费 |
| B2 | 方向键到达画布 + File 菜单打开 | **PASS** | `CI_KEY name=Down` + `CI_FOCUS item=101.0`；`shots/menu1-open.png`（File 菜单含 Settings… F2 / Balanced clean F9 / Deep clean F10 / Exit，全部未激活） |
| C1 | 四根菜单切换（←→） | **PASS** | `CI_KEY name=Right` + `CI_FOCUS value=1.0 item=201.0`；`shots/menu2-theme.png`（View 菜单：Always on top / Use dark theme / Confirm memory cleaning start / Language / Automatic cleanup (no elevation)） |
| D1 | Return 激活菜单焦点项（安全项 202 主题） | **FAIL（已知缺陷，Agent A 修复中）** | 焦点确认在 202（截图高亮）后 Return 注入 3 次（上限）：零 `CI_KEY`/`CI_KEY_ACTION Enter`/`CI_THEME` 标记，菜单保持打开、主题未变。Return 在 GTK 层被消费，从未到达应用 |
| D2 | Escape 关闭弹窗 | **PASS** | 菜单可由 Escape 关闭（行为级；主窗 Escape 路径标记经 stdout 缓冲可能延迟落盘） |
| E1 | F2 打开设置窗（独立 surface） | **PASS** | `CI_SETTINGS_WINDOW mode=settings visible=true native_toplevel=true close_handler=true resource=IDD_SETTINGS_*:260x168_dlu shell=558x335_provisional`；`shots/settings-window.png`（五页树 + General 复选框 + Language combo + Reset/Close，高保真） |
| E2 | 设置窗五页方向键切换 | **PASS** | `CI_SETTINGS_KEY name=Right page_idd=102 focus=101` → `103/102` → `CI_SETTINGS_KEY name=Left page_idd=102 focus=101`（上轮 Xvfb 车道已验证全部五页，本轮真实桌面复测 1↔3 页往返） |
| E3 | Escape 关闭设置窗（canvas action_close 路径） | **PASS** | 受控复测：`CI_SETTINGS_KEY_EVENT name=Escape` 到达 → 设置窗从 `hyprctl clients` 消失（`settings_ui.zm` L938 `CI_SETTINGS_ESCAPE`+`action_close`；该标记走 stdout 有缓冲延迟，行为以窗口消失为准） |
| F1 | WM 级关闭设置窗 | **PASS** | `hl.dsp.window.close({ window = "address:0x…" })` 后 surface 从 clients 消失，主窗存活 |
| F2 | F2 重开设置窗 | **PASS** | WM 关闭后再次 F2 → 新设置 surface（addr=0x564513405000） |
| G1 | WM 关闭主窗 → 进程退出 | **PASS** | `hl.dsp.window.close` 主窗后 2s 内进程退出（`kill -0` = NO），`CI_APP_RETURNED` |
| G2 | 零残留窗口 | **PASS** | clients 中 class 匹配 `memreduct`（不区分大小写）= 0 |
| G3 | 进程退出标记 | **PASS** | `CI_APP_RETURNED` |
| H1 | 鼠标指针输入路径 | **BLOCKED** | 本机 `ydotoold` 在运行，但 2026-11-08 记录（`GUI-CHAIN-AUTOMATION-BLOCKED-20261108.md`）已证明虚拟指针事件只到 `hyprctl cursorpos`、不到达 client surface（hover 重绘帧逐字节相同）。本轮克制起见未重复注入；真实鼠标路径在本车道 UNVERIFIED |
| I1 | Space 切换设置窗普通复选框（116 置顶 / 120 确认清理，非自动清理） | **FAIL（同 B1/D1 消费类）** | `wtype -k space` 后零 `CI_SETTINGS_TOGGLE`/`CI_PREFERENCE_SAVE` 标记。附加发现：Tab（被 GTK 导航消费、焦点落入头栏按钮）之后按 Space 会触发头栏 Close 按钮的 activate，设置窗被 GTK 层关闭、零 CI 标记——与 Agent A 的「焦点落在 GtkButton」假设一致 |

## 二、被吞键的精确现象（供 Agent A 根因定位）

- 被吞键类：**Tab、Enter/Return、Space**（主窗与设置窗一致）；正常到达类：**方向键、Escape、F2**。
- 判据：每次注入前后对比 stderr 标记通道增量。被吞键连最低层的 `CI_KEY name=…` / `CI_SETTINGS_KEY_EVENT name=…` 都不出现 → 消费点在 Zamak key controller 之前（GTK 内部控件导航/默认激活）。
- 实锤的 GTK 按钮激活路径：设置窗按一次 Tab（零标记但焦点进入 GTK 导航链）→ Space → 窗口经头栏 Close 按钮被关闭（零标记）。主窗「清理内存」按钮若在同一导航链或为 default widget，键盘 Return 存在误触真实清理的理论路径（本轮未验证、未触发）；该风险的消除在 Agent A 的修复范围内。
- Return 注入严格 ≤3 次/目标：202 主题项 3 次全吞，随即转向其他验收项。

## 三、A 线交叉验证状态

- 本轮开始时 `git fetch origin dev/a-return-injection-fix` → `couldn't find remote ref`：**A 的修复分支截至本轮结束尚未推送**，交叉验证未执行（不阻塞本报告；A 推送后可另行构建其分支复测 D1/I1）。
- 本分支未合并 A 的任何代码。

## 四、Hyprland 实测 vs CI 模拟 的边界声明

- **Hyprland 实测（本报告）**：surface 创建/映射/焦点、真实 /proc/meminfo 与 zram/mm_stat 数据渲染、菜单打开与四根菜单切换、设置窗五页方向键切换、Escape/WM 两路关闭、F2 重开、进程退出与零残留、Return/Tab/Space 被吞现象。
- **CI/Xvfb 模拟（此前各轮，非本轮）**：全部五页设置逐页视觉对比（P2C）、XTEST 点击归因（P2B）、清理模拟链路（P3x/Q12）。本轮未做任何清理动作，**真实缓存回收的效果未在本轮验收范围内**。

## 五、发现并修复的缺陷

- 产品/工具链缺陷：Return/Tab/Space 被吞 = **已记录、未修复**（`src/main.zm` 按键处理与 `native/gui_test.c` 归 Agent A 所有，本任务文件所有权不含之；避免双写者冲突）。
- 本轮实际修复：验收驱动脚本自身两处缺陷——(1) 嵌套 `$()`+转义引号触发 bash 解析错误（jq 程序改经变量传递）；(2) `magick -crop` 几何格式错误（改为 `WxH+X+Y`）。均在 `scripts/ci/p2d-hyprland-acceptance.sh` 内，`bash -n` 通过并整跑验证。

## 六、测试与构建结果

- `zam build .`：LINK OK（`build/memreduct_zamak-f9fbfc3ec49d…`，1.66 MB）。
- `zam check .`：CHECK OK memreduct_zamak。
- `bash -n scripts/ci/p2d-hyprland-acceptance.sh`：OK。
- `python3 -m unittest discover -s tests -v`：见交付文本（本轮未改任何产品代码，仅新增脚本/报告/测试；结果随附）。
- 驱动脚本完整运行：22 项判定（15 PASS / 2 FAIL 已知缺陷 / 1 BLOCKED / 其余 NOTE），末轮输出见 `artifacts/p2d-hyprland/driver-results.txt`。

## 七、风险与未解决问题

1. Return/Tab/Space 被吞未修复（Agent A）：键盘用户在真实 Wayland 会话无法用 Return 激活菜单项/主题切换/设置关闭（Escape 与方向键可用）。
2. 主窗「清理内存」按钮若可经 GTK default-widget/导航链激活，存在键盘误触真实清理的理论风险——需 Agent A 确认 default widget 状态并消除。
3. 鼠标指针路径在真实桌面不可用（虚拟指针事件不到达 client），Canvas 自绘控件的点击链路仍无真实桌面证据。
4. 本机无 Xvfb，Xvfb/XTEST 车道依赖 CI。
