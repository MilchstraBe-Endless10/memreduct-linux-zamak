## GUI 全链路自动化尝试记录：卡在指针注入层（非产品缺陷）

2026-11-08 22:53–23:01 在本机真实 Hyprland 会话对**已安装生产 GUI**（`/usr/bin/memreduct-zamak`）做全链路自动化尝试。

**已达成**：
- GUI 在真实 Hyprland 启动正常，`hyprctl clients` 报 class=`memreduct-zamak`、size 337×416（client 337×369 + CSD 阴影）。
- 界面数据真实：Physical memory 89.827%/94.998%、Pagefile-Swap 64–70%、System working set 正确显示 `Not available on Linux`（无空格子）。
- `ydotoold` 经 systemd 用户服务承载后可运行，虚拟设备 `ydotoold-virtual-device-1` 被 Hyprland 识别，`hyprctl cursorpos` 能反映指针位移（闭环校准到 ±3px 命中目标 960,746）。
- AT-SPI 无障碍桥（`GTK_MODULES=atk-bridge`）可让 `memreduct-zamak` 出现在无障碍树，但只暴露 GTK 标题栏的 Minimize/Restore/Close——**Clean memory 是 Zamak Canvas 自绘控件**（`src/main.zm:298-315` 自己处理 `s.hover`/`s.pressed` 命中，不在 GTK 控件树内、不进 Tab 焦点链），所以 AT-SPI `do_action` 与键盘 Tab/Space 都够不到它。

**未达成（环境限制，非代码缺陷）**：
- 指针虽能移动，但应用收不到 motion/button 事件：悬停按钮位置前后两张截图 **逐字节相同**（md5 `e1d0b5b1…`，24111 bytes），说明 hover 重绘未触发 → 事件没送达 surface。
- 结论：**本 DSH 会话的 Wayland 指针注入路径不可靠**（ydotoold 虚拟设备被合成器识别但事件未达客户端）。这不是 GUI bug，也不是 polkit 问题。

**对验收的影响与建议**：
- M0-A（pagecache 真实写入）已由 CLI→pkexec→helper 路径达成 TRUE RECLAIM VERIFIED，与指针注入无关。
- Issue #13 对 GUI 全链路的定义本身包含「**用户自愿在真实 Hyprland 操作并提供截图/事件验证**」。真实指针点击是唯一能触发 Canvas 自绘控件的路径；若由我在自动化会话里做，需要一条可靠的事件注入通道（例如真实 `libei`/`xdg-desktop-portal RemoteDesktop`，或改用 X11/XWayland 会话跑 GUI 单点验证）。
- 后续可做（无需改产品码）：①给 Zamak Canvas 按钮加一个**测试专用**键盘快捷键或命令行触发入口（与真实点击同一回调），使 CI/自动化可走完整链路；②或在 Xvfb/XWayland 会话中用 XTEST 真实点击（P2B 已有 XTEST 基础设施，可作为 GUI 链路证据的隔离环境补充）。
