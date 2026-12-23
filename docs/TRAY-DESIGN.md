> ⚠ **本文档已被 [R10-TRAY.md](./R10-TRAY.md) 取代**（R10-C 已按最终实现落地：
> 「立即清理」走菜单行同入口、3 个 connect 全为 activate、SNI/DBusMenu 只验不实现、
> 实验环境无托盘宿主时图标不显示属环境限制）。本文档仅作历史留档，不再作为实现依据。

# 托盘设计稿（Q18-D，t14）

状态：设计稿，未实现。任务卡允许「设计稿或实现均可」；本稿选择设计稿，
理由：托盘依赖 StatusNotifier/AppIndicator 桌面协议，且设置页控件由
`IDD_SETTINGS_*` 资源模板驱动（`src/settings_resources.zm`），在资源层
未扩容前硬塞控件会破坏原版布局保护（AGENTS.md 第 1 节硬约束）。

## 一、托盘行为设计

| 项 | 设计 | Linux 对应 |
|---|---|---|
| 图标 | 系统托盘图标，内存占用百分比染色（上游 warning 70% / danger 90%），颜色档位沿用上游语义 | StatusNotifierItem icon，由桌面（GNOME/KDE/Hyprland 托盘桥）渲染 |
| 左键单击 | 显示/隐藏主窗口（上游默认） | 同 |
| 中键单击 | 触发主按钮四步流程（计划→范围/风险→执行→反馈），不直通清理 | 同；流程保证先看风险再执行 |
| 菜单 | 上游托盘菜单同构：打开主窗口 / 立即清理（走四步流程）/ 退出 | StatusNotifierMenu (DBusMenu) |
| 气泡提示 | 清理结果通知（上游 balloon tips） | 桌面通知 daemon（org.freedesktop.Notifications）；内容复用结果四态分类文案，不带夸大措辞 |

## 二、自动回收（autoreduct）——设计为「只留设置 UI，默认关闭」

上游的 autoreduct（按阈值/间隔自动清理）在本项目 **暂不启用**：

1. 自动清理没有用户在环，风险门（PSI 高压+文件页不足→拒绝执行）无法
   逐次确认；ADR-0009 实测增益 1 分钟内回落，自动触发只会制造无谓的
   内核写入。
2. 不引入常驻 daemon：产品定位是「用户点击后真实执行」，不是监控工具
   （AGENTS.md 禁止事项与 Q18 指令红线）。

设置页落点（实现时）：
- 位置：设置 → Tray 页（`IDD_SETTINGS_TRAY`），在「Balloon tips」框之后
  增加一个 frame：「Automatic memory cleaning (not available on Linux yet)」
  /「自动内存清理（Linux 暂未提供）」。
- 控件：一个 checkbox（上游 IDM 设置资源对应项），**默认未勾选**；
  勾选后仍显示「Linux build does not implement automatic cleaning; the
  setting is stored but inert」/「Linux 构建未实现自动清理；该设置仅保存、
  不生效」的固定说明行。
- 无任何隐藏激活路径： preferences 存储 bit 保留，但代码里不存在读取该
  bit 后触发清理的路径；CI 冒烟断言 `CI_AUTOREDUCT armed=false` 永真。

## 三、实现顺序（后续任务）

1. `settings_resources.zm` 扩 Tray 页控件表（新 ControlSpec，不动已有 ID）。
2. 托盘桥：新增 native/ 之外的 Zamak 侧 StatusNotifier 客户端（或先用
   桌面通知 daemon 兜底），图标染色读取 `memory.percent_hundredths`。
3. 菜单动作只派发 `flow_open`，不新增执行路径。
