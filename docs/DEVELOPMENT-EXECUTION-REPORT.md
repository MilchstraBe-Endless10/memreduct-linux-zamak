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

---

# 第二轮（2026-12-12）：集成与核心功能研发

基线 main `e681cae`；四条新线全部交付 Draft PR 且 CI 全绿。

## A 线（R2）：P3A 清洁重建与恢复入口（PR #27）

- **分支**：`dev/a-p3a-recovery-gui` @ `b7dcacf`（堆叠于 PR #24 的 `accd575`，解决 #21 的 129 ahead/2 behind/mergeable=false：从 main+accd575 干净重建，#21 合并 #27 后可关闭）
- **交付**：恢复事务移植（0600 备份+fsync+inode 校验+回滚）；设置 Reset 模态接线到 `mr_preferences_recover`；失败时保留原文件并显示分类原因（损坏/未来 schema/IO，中英双语）；**未来 schema 专门二次确认**（load_status=4 → 专门确认流，`CI_RECOVER_SECOND_CONFIRMED`）；GUI 自动化测试（`p3a-recovery-gui-xvfb.sh`）+ 真机 Hyprland 测试脚本（`p3a-recovery-gui-hyprland.sh`）；批准材料与 ADR 修订增量（**状态保持 PROPOSED**）。
- **未决产品事项**：默认语言（en+light vs zh-CN+light）保持 OPEN，未自行决定。
- **验证**：zam check/test/build OK（fresh ZAMAK_CACHE_DIR）、全量 unittest OK；CI 全绿（含 p2e-keyboard-focus 车道）。

## B 线（R2）：输入自动化工具链（PR #29）

- **分支**：`dev/b-input-toolchain` @ `f14f994`
- **层级归因（真机实测）**：
  - ydotool：client→socket→ydotoold→uinput→kernel evdev **全部工作**（修正 2026-11-08 的"uinput 层失效"归因）；失效在**合成器层**——用户自己的 `virt-input-guard.lua` 禁用 ydotoold-virtual-device-1..5。**DECISION_REQUIRED**（用户安全守卫，放行与否由产品负责人决定，工具链未改任何系统配置）。
  - wtype Tab 丢失：**通道特异性确定性丢失**（wtype/Hyprland 0/8 vs 同二进制 XTEST/Xvfb 6/6），非应用侧问题。
- **交付**：`input-integrity-lib.sh`（对账引擎：发送 vs CI 标记，verify-and-resend 上限 1 次）、`input-integrity-hyprland.sh`（真机车道，防误标预检 + `--probe-ydotool` + `--self-test`）、`input-integrity-xvfb.sh`（CI 车道，`backend=xvfb-xtxt` 标注）、`uinput-probe.c`、12 项离线测试（含安全契约守卫：键集排除 Enter/Return/F9/F10/Down）、独立 `input-integrity.yml` workflow。
- **验证**：全量 684 OK；Xvfb 车道 3×12 键 0% 丢失；真机 3×3 轮（基线 main 二进制，Tab/Return 丢失为 #24 修复前的预期表现——#24 合并后需复测并预期三键到达）。
- **coordinator 修复**：CI selftest 测试改为就地生成报告（原依赖未提交的 artifacts 文件，`f14f994`）；Weston apt 403 flake 重跑转绿。

## C 线（R2）：Zamak 构建缓存缺陷（PR #28）

- **分支**：`dev/c-zam-cache` @ `7e7049f`
- **根因坐实**（最小复现 `tests/fixtures/zam-cache-repro/`）：zam 0.2.0 对象缓存键 = 仅顶层 .c 自身内容哈希 → 传递 include 变更被忽略：①静默陈旧（改 b.c 后二进制行为不变）②链接失败（PR #24 同构）③输出名对 native 内容不敏感。缓存位于 `ZAMAK_CACHE_DIR`（默认 `~/.zam/cache`）。
- **绕过**（诚实标注非修复）：`scripts/zam-build.sh`——`cc -MM` 传递 include 闭包 → 聚合指纹 → 命中复用/未命中 fresh-cache 全量重建。上游报告文本 `docs/UPSTREAM-ZAMAK-CACHE-ISSUE.md`（公开提交需用户批准）。
- **CI**：新增 `zam-cache-regression` job + 3 项单测；全量 675 OK；CI 绿。

## D 线（R2）：内存清理核心专项（PR #26）——本轮最重要产品交付

- **分支**：`dev/d-reclaim-research` @ `07ae7fe`
- **内存构成诊断**（实现+单测，非文档）：anon/file/active-inactive 细分/slab 三细分/PageTables/ZRAM 物理占用/磁盘 swap/MemAvailable/PSI some-full/refault/cgroup memory.stat，含"指标不可互换"注释。
- **真实实验（自建 cgroup + 自建负载；control/A/B 在同一脚本中依次运行，非同时并行；全程保留命令日志）**：
  - **内核超收**：请求 256 MiB 回收 → 内核清空整个 file LRU（scope file 487 MiB→≈0）——产品文案必须写"请求上限"而非精确释放量。
  - **留存 ≈ 0**：活跃 working set 的 file cache 30s 内回填殆尽。
  - **refault 成本**：处理组比对照组高 ≈106 MiB——对活 cache 回收是强制 refault，不是释放。
  - **前台延迟**：热文件读延迟中性（回收瞬时与对照无显著差）。
  - **安全零妥协**：既有安全门零改动、anon 零移动实证、swappiness=0 承诺真机复核成立、负载进程全程存活。
- **策略结论**：File-first（A）为主路径（8 批 vs 27 批）+ 自适应三信号（PSI/refault/产出率）并入执行期守卫（B+C 合并）；GUI 仅对 inactive_file 高占比 scope 提供"冷缓存回收"；瞬时/留存/收益三数字分开报。
- **验证**：全量 708 OK；CI 绿。
- **未决**：三信号守卫接入 GUI 执行链（balance_exec.c 归后续轮）；前台延迟探针仅覆盖热文件读，真实桌面应用需另行授权；机器背景压力波动大（PSI 0.29–20%），建议空闲时段补一轮复测。

## 状态汇总（第二轮）

| 线 | PR | CI | 真机验收 | 进 main | 待批准 |
|---|---|---|---|---|---|
| A P3A 恢复 | #27 | 全绿 | 脚本就绪+键桥真机证据 | 否 | 转 Ready/合并 |
| B 输入工具链 | #29 | 7/7 绿 | ✅（归因实验） | 否 | ydotoold 守卫放行与否 |
| C zam 缓存绕过 | #28 | 全绿 | N/A | 否 | 上游 issue 提交 |
| D 清理核心 | #26 | 全绿 | ✅（自建 cgroup 实验） | 否 | 策略采纳/GUI 范围 |

**建议合并顺序**：#24 → #27（含 #21 内容，合并后关 #21）→ #26 → #28 → #29 → #25（报告最后）。全部合并需用户批准。

**跨轮累计待决**：① ADR-0004 签署；② 默认语言 en+light vs zh-CN+light；③ ydotoold 守卫放行；④ 上游 Zamak issue 提交；⑤ balance_exec 三信号守卫接线；⑥ 空闲时段 D 线复测；⑦ 真实桌面应用延迟探针授权。

---

# 合并记录（2026-12-12，用户逐项授权）

| PR | 内容 | 合并提交 | main CI |
|---|---|---|---|
| #24 | Return/Tab/Space 键桥修复 | `bef1b09` | 2/2 绿 |
| #27 | P3A 恢复入口（#21 的干净重建替代者） | `88ba74c` | 2/2 绿 |
| #26 | D2 清理核心（构成诊断+自适应策略+真实 A/B 实验） | `ab0ca9a` | 绿 |
| #28 | zam 缓存绕过 + zam-cache-regression 车道 | `67d2167` | 3/3 绿 |
| #29 | 输入完整性工具链 + 层级归因 | `73d592c` | 3/3 绿 + input-integrity 绿 |
| #21 | 已被 #27 取代 | CLOSED | — |

**main 终态**：`73d592c`，合并后 build-and-test（linux / zam-cache-regression / p2e-keyboard-focus）与 input-integrity 全部 success。

**仍 OPEN 的产品事项**：
1. ADR-0004 签署（批准材料 docs/P3A-ADR-0004-APPROVAL-EVIDENCE.md 已在 main）
2. 默认语言 en+light vs zh-CN+light
3. ydotoold virt-input-guard.lua 守卫放行与否
4. 上游 Zamak issue 公开提交（docs/UPSTREAM-ZAMAK-CACHE-ISSUE.md 已在 main）
5. balance_exec.c 三信号守卫 GUI 执行链接线
6. 空闲时段 D2 复测 + 真实桌面应用延迟探针授权
7. 本报告 PR（#25）自身合并

---

# 第三轮（2026-12-12）：执行链接线与车道补全

## E 线（PR #30）：执行链三信号守卫 + 构成诊断面板

- **分支**：`dev/e-executor-guard` @ `71fff06`（agent 在途工作由 coordinator 完成 133/0 测试与构建验证后收尾）
- **交付**：balance_exec 执行链接入 D2 三信号守卫（PSI some/full 阈值、refault 增量上限 32 MiB、批次产出率下限 20%——D2 实测参数），触发即以命名原因停止（STOP_REFAULT/STOP_LOW_YIELD，GUI 按名映射）；**授权语义零改动**（scope/clean 门禁原样）。构成诊断面板（src/composition.zm + settings_ui 集成）：anon/file/active-inactive/slab 细分/ZRAM/swap/MemAvailable/PSI + 可回收性诊断，瞬时/留存/收益三口径分开。
- **验证**：zam test 133/0、全量 discover OK、CI 9/9 绿（含 p2e 与 zam-cache 车道）。

## F 线（PR #31）：P2C 设置窗车道 CI 登记

- **分支**：`dev/f-p2c-lane` @ `cbc216a`
- **交付**：`p2c-settings-xvfb.sh`（此前从未入 CI）登记为 `p2c-settings` job；设置窗关闭从 xdotool kill 改为 wmctrl EWMH `_NET_CLOSE_WINDOW`（与合成器同协议，对症 10s 关闭 flake）；checkbox-136 hover 位置改为**有界纵扫发现**（字体/CSD 头栏几何在 CI 与本地不同，固定坐标会脱靶）。
- **调试轮**：①依赖检查出的 selftest 报告缺失→测试就地生成；②14 分钟软渲染超时→放宽至 34/40。
- **验证**：CI 10/10 绿（含新 p2c 车道）。本地车道 NOT RUN（本机无 wmctrl 且无 root 安装授权）。

## 状态

| PR | CI | 待批准 |
|---|---|---|
| #30 执行链守卫+构成面板 | 9/9 绿 | 转 Ready/合并 |
| #31 P2C 车道登记 | 10/10 绿 | 转 Ready/合并 |

---

# 第四轮（2026-12-12）：非空闲环境测量方法论（Agent G）

## 背景与合并

- **#30/#31 已合并**（`cac8a37` / `1d690b5`），main 合并后 build-and-test 4/4 绿（linux / zam-cache / p2e / p2c 五车道聚齐）。
- 用户纠正「等机器空闲」：这台机器没有空闲时段——失真问题要用方法论解决，不是等待。

## 方法论升级（`scripts/d2_interleaved_experiment.py`，976 行）

- **交织配对 A/B/C**：轮内顺序轮换、N=6，环境漂移两臂均摊（替代"先 A 后 B"顺序设计）
- **自相对指标**：主判据全部来自臂自身 cgroup（memory.stat 前后差、cgroup 内延迟探针），机器全局量只作协变量
- **PSI 分层 + 线性去趋势**：200ms 采样，<2% / 2–10% / >10% 三层，注明非因果模型
- **自建受控压力档位**：low/medium/high——实验自带压力源，结论对机器忙闲不敏感
- **预注册剔除规则 R1–R5**（含环境感知心跳上限：10s + 2s×背景 PSI 百分点）与中位数/IQR 呈现

## 忙碌机器复测结果（artifacts/d2-interleaved-retest-1/，报告 docs/D2-LOADROBUST-RETEST.md）

- 执行：low 6/6 剔除（R4 loadgen 自饿，如实报告）、medium 6/6 有效、high 5/6 有效
- **与 D2 一致**：File-first 毫秒级 ✓；超收现象 ✓（high r5 请求 256 → file 250.6→0.0 MiB，更强）；留存≈0 ✓（A 中位数 0.00 MiB）
- **不一致（如实报告）**：D2 的 ~106 MiB refault 臂差在环境 churn 下未能归因复现
- **机制层更新**：B 守卫 psi_rise 信号在繁忙主机上每轮立即停滞——接线时应改 cgroup 局部 PSI 或绝对阈值（不放宽安全门）
- 局限不隐藏：18 轮全落 >10% 层；PSI 去趋势粗糙；low 档在本机不可交付

## 验证

- 新增 40 个分析 fixture 测试；全量 discover **782 OK**（skipped=6, expected failures=1）
- Draft PR #32，CI 9/9 绿

## 第四轮收官

- **#32 已合并**（`c36aabf`），main = `c36aabf`，合并后 build-and-test 4/4 绿。
- 非空闲环境测量方法论进入仓库主干：后续一切回收实验以交织配对/自相对
  指标/受控压力档位为默认方法；B 守卫接线时改用 cgroup 局部 PSI 或绝对
  阈值（机制层待办，见 docs/D2-LOADROBUST-RETEST.md §5）。

---

# 第五轮（2026-12-13）：Issue #33 D2-B 局部 PSI 守卫

## 组织与交付

- **PR #34（Draft，待批准合并）**，分支 `dev/d2b-cgroup-local-psi` @ `424ef5f`（基线 main `c36aabf`）。
- Agent A（C 后端：局部 PSI reader、global/local 停止分离、16 槽 PSI 决策日志、fail-closed 零写入）+ Agent B（纯决策核 + 测试）+ Agent C（smoke 工具 + 证据），coordinator 单写者集成。
- **本轮发现并处理的事故**：中途一批"集成"提交把 16 个 `.agent-teams/` 本机档案（1953 行，含用户名/本机路径）带进公开仓库——hygiene 测试当场抓住；已从分支移除并加入 `.gitignore`（`74062a8`、`424ef5f`），未进 main，PR 净 diff 无泄漏。另：agents 未用指定 /tmp worktree 而是直接在主工作树工作，导致一次我的记忆提交误落交付分支（已移回 feat 分支）。

## 归因修正（Issue #33 核心）

最终 runner 重跑取证（环境 PSI 47–49%）：2 轮均 `stop=global_psi_absolute, attempted=0`，psi_log 实录 `local 761/787 基线（真实可读，非 0 非 -1）` + `global 4579/4850 ≥ 1000 写前触发`——**R4 的 B 臂零产出由整机绝对线写前触发，不是 psi_rise**。局部守卫可用时正常武装、不挡道。

## 行为变更

- psi_rise 改读目标 cgroup `memory.pressure` some avg10；只缩批不扩大。
- 局部 PSI 启用但不可读/畸形/缺 some 行 → `local_psi_unavailable`，在任何写入（含零字节探测）前拒绝整轮；缺失严格 -1 哨兵，绝不冒充 0。
- 四种停止原因可区分：global_psi_absolute / local_psi_unavailable / refault / low_yield；遥测记录来源、采样值、阈值、批次序号。
- 整机 10% 硬停止线未放宽；swappiness=0、capability/scope 检查、EAGAIN 不重试、批次只减不增等红线全部不变。

## 验证

- 全量 discover **832 OK**（skipped=6, expected failures=1 与基线一致）；守卫专项 66 项全绿；严格编译 -Werror -pedantic 零警告；`zam check` OK；`zam test` NOT RUN（基线 c36aabf 同样失败，非本轮引入；GitHub CI 为权威门）。
- 真实委托子树 smoke：真实现编译（无 stub）、局部 memory.pressure 实读、EAGAIN→no_cold_pages、遥测 9 键齐全。
- 新 CI 车道 `d2b-local-psi` 首跑绿；**PR #34 CI 11/11 全绿**。
- 真实桌面应用验收：未执行（Issue #33 不要求，不做真实回收）。
- 集成修正记录（B 测试三处缺陷：helper 忽略 local_avail、优先级断言与契约相反、跨层调用参数顺序）见 docs/D2B_LOCAL_PSI_REPORT.md §3.1。

## 第五轮收官

- **#34 已合并**（`4438ec9`），main = `4438ec9`，合并后 build-and-test 4/4 绿
  + d2b-local-psi 车道在 PR 上验证过；D2-B 局部 PSI 守卫进入主干。
- 默认方法链补全：整机 PSI 绝对硬停止（10%）+ 目标 cgroup 局部 PSI 只缩批
  + fail-closed 不可读拒绝 + PSI 决策日志逐条可审计。

---

# 第六轮（2026-12-13）：Zamak 0.2.0 构建缓存彻底修复

**PR #35（Draft，待批准合并）**，分支 `dev/c-zam-cache-fix`，基线 main `4438ec9`。

## 根因（源码级证实）

Agent C 定位上游公开源码（github.com/VeyraLux/Zamak，Rust，MIT/Apache-2.0，v0.2.0=e1fdd3eb），**逐字节复现缓存键算法**：对象键 = 顶层 .c 内容哈希（传递 #include 不入键、路径经 -ffile-prefix-map 归一化不入键）；链接缓存键 = 对象键列表（**不含对象内容**）。0.2.1–0.2.3 连续改键行为，0.2.3 修并发竞态但**缓存缺陷实测仍在**。→ 项目级门是正确层级；fork 备选（基线 0.2.3），升级回归点已记录。

## 构建器重写（coordinator，scripts/zam-build.sh）

- **每次必跑 zam build**（指纹只做失效判定，绝不跳过 .zm 构建——旧版最大问题）
- 依赖扫描用 zam 真实有效参数（strace：每源目录 -I + vendor libui -I + gtk+-3.0 pkg-config；manifest 无 defines 字段）
- 指纹 = sources + 传递 include **内容**哈希 + 归一化 inc-args + cc 身份 + zam 版本 + 全 zam.toml（旧版只哈希路径列表——内容盲，本轮最关键修复）
- 状态：原子 rename、成功且验证（存在/可执行/sha256）才落账、失败恢复隔离旧产物、flock 串行化
- **选择性失效**：keymap（成功构建时从 OBJECT 行采样的 key→源映射）删我方 .obj + 全部 .exe；vendor 对象存活省 ~22s；.zmo 内容键天然有效
- 无 [native] 的纯 .zm 项目（canvas_probe）同样可构建

## 入口统一（Agent A，12 文件）

build-arch / build-production-{gui,crossproc,clean} / build-canvas-probe / p3a×2 / p2e / test.yml / input-integrity.yml / PR 模板。仓库内原始 zam build 仅存于 builder 与复现夹具。gate 语义零改动（nm/反汇编断言过）。

## 回归测试（Agent B，13 项）

8 必过场景 + 并发冒烟 + 上游缺陷对照，全绿。复现夹具未动。关键场景实证：b.c f→3 → 失效 4 文件 → 新二进制运行输出 "3 2"。

## 验证

- 全量 discover **842 OK**；zam check OK；bash -n 全过；verify_project.py PASS
- 生产 profile：default（tip 复跑 rc=0）、crossproc 7m22s、clean 7m45s、canvas-probe 12/12
- 耗时：冷 ~29–49s / 热 ~17s / C 修改 ~21s（vendor 存活）/ 头文件 ~23s / .zm ~17s（native 零 MISS）
- **CI 10/10 绿**（PR #35 全车道含 d2b-local-psi）
- 红线：未 root、未装系统文件、未动生产 gate 语义、未真实回收

## 未决

- 上游 issue 公开提交待用户批准（C 建议附 0.2.3 未修复证据）
- fork 自维护编译器：暂缓，条件触发（~2 个 minor 无响应）

## 第六轮收官

- **#35 已合并**（`99c3ccf`），main = `99c3ccf`，合并后 build-and-test 4/4 绿 +
  input-integrity success。缓存正确、增量正常、各生产 profile 可验证的构建系统
  进入主干。
- 上游事项按产品负责人指示**全部终止**：不向上游提交任何内容；上游源码研究
  （docs/D2B-ZAMAK-TOOLCHAIN.md）仅作为内部技术档案保留。
- 遗留 PR 处置：#22 关闭（P2d 验收结论已记录，车道脚本未审查、保留分支待
  复活）；#23 关闭（记忆记录已被后续提交取代）。当前无 open PR。
