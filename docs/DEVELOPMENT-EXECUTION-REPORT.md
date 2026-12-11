# DEVELOPMENT-EXECUTION-REPORT — Agent Team 四线研发执行（2026-12-12）

仓库：MilchstraBe-Endless10/memreduct-linux-zamak · 基线 main `e681cae` · 四条线全部形成提交、测试与 Draft PR。本报告由 coordinator 汇总，区分「已开发完成 / 已测试通过 / 已真实环境验收 / 已进入 main / 尚需产品负责人批准」。

---

## A 线：Return/Tab/Space 键注入根因修复（PR #24）

- **分支/提交**：`dev/a-return-injection-fix` @ `accd575`（rounds 1–4：`b04c718`、`bdf5569`、`17aaabb`、`b080cbc`、`0b074dc`、`412e3e6`、`a8ab037`、`f38f337`、`accd575`）
- **修改前缺陷**：真实 Wayland 桌面上合成 Return/Tab/Space 永远到不了应用键处理器（10+ 次零 `CI_KEY` 标记）；`Tab+Space` 可把 GTK 焦点移到头栏 Close 按钮并误关设置窗；旧 Xvfb 车道因先点击画布而掩盖问题。
- **根因链（三轮收窄，最终实证）**：
  1. GTK3 窗口级 bindings（activate-default/activate-focus/move-focus）在画布不持键盘焦点时消费三键；
  2. libui 仅按 X11 约定 `scancode = hardware_keycode - 8` 解析打字机键（Return/Tab/Space），而 GDK Wayland 传入原始 evdev 码（wtype 虚拟键盘实测恒 `0x9`）→ scancode 查找失败 → 不调用应用回调 → 冒泡被 GtkWindow 吞掉；箭头键/Escape/F 键靠 keyval 匹配幸存；
  3. 第三轮画布级 handler 读取的 `GdkEventKey` ABI 切片漏掉 `state` 字段（keyval 恒读 0、keycode 读指针碎片）——由 `CI_KEY_SNOOPER entry` 仪器化实证后修正。
- **修复**：修正 ABI 切片（补 `state` 字段并注释防回归）；拦截层改为 `gtk_key_snooper_install`（唯一可靠先于 libui 类处理器的钩子）——仅对两个应用 toplevel、仅对 Return/Tab/Space，将事件副本的 `hardware_keycode` 改写为规范 `scancode+8` 后投递画布并吞掉原事件；其他键/其他 toplevel（含真实 GtkDialog 模态）原样放行。未放宽任何应用安全门；无 GTK 默认控件可触发清理（清理按钮为画布自绘，非 GtkButton）。
- **新增测试**：`scripts/ci/p2e-return-key-focus-xvfb.sh`（P2E 车道：纯键盘打开双窗，断言 Tab 到达焦点模型、Return 打开菜单根、设置窗 Space 不关窗、**无 `action=20` 清理激活**）；已在 `.github/workflows/test.yml` 登记为 `p2e-keyboard-focus` job。
- **验证**：`zam check` OK、`zam test` 118/0、全量 `unittest discover` OK（6 skipped、1 expected failure）、P2E 车道本地 PASS（含头栏按钮持焦点用例）。
- **真实环境验收（Hyprland 0.56.2 实测）**：Tab → `CI_KEY name=\t` + `CI_FOCUS value=0.0`；Return → `CI_KEY name=\r` + `CI_KEY_ACTION Enter`（菜单激活）；设置窗 Tab/Space → `CI_SETTINGS_KEY_EVENT` 且窗口保持打开；零清理激活、WM 关闭零残留。
- **CI**：PR #24 全绿（9/9，含新 p2e-keyboard-focus 车道）。
- **状态**：已开发完成 · 已测试通过 · **已真实环境验收** · 未进 main（Draft PR #24 待复审/批准）。
- **顺带发现（工具链，未修）**：zam 0.2.0 C 对象缓存不追踪 `#include` 传递变更（改 `gui_window.c` 而 wrapper 未变→命中陈旧对象→链接错；fresh `ZAMAK_CACHE_DIR` 可绕过）；输出二进制名哈希对 native C 内容不敏感。建议单独提工具链 issue。

## B 线：P3A / ADR-0004 完整收尾（PR #21）

- **分支/提交**：`dev/b-p3a-adr-closure` @ `513b92a`（基于记忆链 `14a4abb`）
- **修改前缺陷**：ADR-0004 §3「备份并恢复默认值」完全未实现——`RECOVERY_REQUIRED` 状态没有任何触发路径；实现与 ADR 条款、测试、产品行为不一致。
- **修复**：新增 `mr_preferences_recover`（精确 0600 备份 + fsync + inode 校验 + 回滚），未放宽任何安全门；ADR-0004 增加「修订记录」小节（状态保持 PROPOSED，未越权签署）；新增 `docs/P3A-ADR-0004-APPROVAL-EVIDENCE.md` 批准材料（条款 → 实现 → 测试 → 真机四级对照表，5 个待签署点）。
- **新增测试**：恢复/迁移相关 9 项（34→43）；`test_preferences_store` 43/43 PASS；全量 681 OK（6 skipped、1 expected failure）；`zam build` OK。
- **GitHub**：Issue #8 已留进展评论（保持 OPEN）；Draft PR #21，CI linux 车道 PASS。
- **状态**：已开发完成 · 已测试通过 · 未进 main · **尚需产品负责人批准**（ADR-0004 签署点）。
- **遗留**：GUI 恢复入口接线依赖 A 线的 `src/main.zm` 单写者（A 线已完成后可做）；「rename 后目录 fsync 失败」分支无独立注入测试（逻辑与已测保存路径同构，已在批准材料声明）；双实例确定性竞争测试未构造（flock 串行化 + 锁内重读结构保证）。

## C 线：P2d 真实 Hyprland 验收（PR #22）

- **分支/提交**：`dev/c-hyprland-acceptance` @ `626268c`
- **验收结果**：PASS×15 / FAIL×2 / BLOCKED×1（详见 `progress/P2D-HYPRLAND-ACCEPTANCE-20261211.md`，证据在 `artifacts/p2d-hyprland/`）。
  - PASS：窗口定位/聚焦、四根菜单键盘全开、设置五页切换（EN/light、zh/dark）、语言/主题配置启动加载、WM 关闭生命周期闭环（关→重开→关→进程退出零残留）等。
  - FAIL：Return/Tab/Space 被吞（**已由 A 线 accd575 修复并真机复测通过**）；清理按钮 default-widget 键盘误触风险（A 线确认画布自绘无 GtkButton 默认控件，snooper 吞掉三键后风险消除）。
  - BLOCKED：真实鼠标指针注入（ydotool→uinput 层失效，与 2026-11-08 记录一致；Canvas 自绘控件的真实鼠标点击链路无证据）。
- **GitHub**：Issue #3 已留真机验收评论；Draft PR #22，CI 7/7 PASS。
- **状态**：已开发完成 · 已测试通过 · **已真实环境验收** · 未进 main。
- **遗留**：A 线推送后的设置窗交叉复测已由 coordinator 代为完成（Tab/Return/Space 全部到达键模型）；鼠标注入通道问题待独立 toolchain 任务。

## D 线：P2C 历史工作集成（PR #23）

- **分支/提交**：`integ/p2c-history` @ `71dbfff`
- **结论**：`feat/issue-3-p2c-settings-ui` 领先 main 128 提交，内容差异仅 3 文件；收编 `memory/SHORT_TERM.md` + `memory/MEDIUM_TERM.md`（+60/−2），`q16_full4.png`（624KB 历史截图）有意排除（完整记录保留在 feat 分支 git 历史可回查）。
- **安全检查**：无敏感信息（无密钥/口令/用户私有数据）。
- **验证**：`bash -n scripts/*.sh` PASS；文档改动无测试需要（NOT RUN + 原因）。
- **GitHub**：Draft PR #23，CI 7/7 PASS。远端 feat 分支已快进推送至 `14a4abb`（coordinator 补充操作）。
- **状态**：已开发完成 · 已测试通过 · 未进 main。
- **待用户决策**：合并 #23 后是否删除 `feat/issue-3-p2c-settings-ui` 分支（需用户批准）。

---

## 状态汇总

| 线 | PR | CI | 真实环境验收 | 进 main | 待批准 |
|---|---|---|---|---|---|
| A 键修复 | #24 | 9/9 绿 | ✅ Hyprland 实测 | 否（Draft） | 转 Ready/合并 |
| B P3A/ADR | #21 | linux 绿 | 部分（真机 load/安全门既有证据） | 否（Draft） | ADR-0004 签署 |
| C P2d 验收 | #22 | 7/7 绿 | ✅ Hyprland 实测 | 否（Draft） | 转 Ready/合并 |
| D 记忆集成 | #23 | 7/7 绿 | N/A（文档） | 否（Draft） | 转 Ready/合并 |

**已进入 main**：本轮无（全部为 Draft PR；main 仍为 `e681cae`）。

**建议集成顺序**：#24（A）→ #21（B，含 GUI 恢复接线需在 A 合并后补一轮）→ #22（C，证据性）→ #23（D）。合并均需用户批准。

**尚未解决的实际问题**：
1. ydotool 指针注入在 uinput 层失效（真实鼠标点击链路无自动化证据）——需独立 toolchain 任务（uinput 权限/seatd 方向）。
2. zam 0.2.0 C 对象缓存缺陷（见 A 线）——建议报上游/工具链 issue。
3. P2C 设置窗车道（`p2c-settings-xvfb.sh`）未在任何 workflow 登记——单文件单写者归属未定，待派单。
4. P2E 车道与 P2B 生产 GUI 车道中保留的 gdb 诊断模式（`MEMREDUCT_P2E_GDB=1`）——是否在转 Ready 前精简，交由复审决定。
5. wtype 在长会话/空闲后的间歇性丢键（本轮实测 Escape/F2 偶发未达，数分钟后自行恢复）——影响自动化可靠性，未定位根因。
