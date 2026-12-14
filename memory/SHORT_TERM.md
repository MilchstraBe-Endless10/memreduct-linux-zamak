# SHORT_TERM

当前阶段的短期工作记录。

## 2026-12-12 第二轮 Agent Team（PRs #26–#29 全绿，#25 报告已更新）

- **D 线（PR #26，最重要产品交付）**：内存构成诊断模块（指标不可互换注释
  +单测）+ 真实 A/B 实验（自建 cgroup+自建负载+对照组）：内核超收（请求
  256 MiB → 清空整个 file LRU 487 MiB）、留存≈0（30s 回填）、refault 成本
  +106 MiB、前台延迟中性。策略结论：File-first 主路径（8 批 vs 27 批）+
  PSI/refault/产出率三信号守卫；GUI 仅对 inactive_file 高占比 scope 提供
  冷缓存回收；瞬时/留存/收益三分开报。全量 708 OK。
- **A 线（PR #27）**：#21 清洁重建（堆叠于 #24 accd575）；恢复事务+Reset
  模态接线+失败保留原文件+分类原因文案+未来 schema 专门二次确认
  （CI_RECOVER_SECOND_CONFIRMED）；Xvfb+Hyprland 两测试脚本；ADR 保持
  PROPOSED；默认语言保持 OPEN。
- **B 线（PR #29，f14f994）**：ydotool 层级归因修正——client→daemon→
  uinput→kernel evdev 全通，失效在合成器层：用户自己的
  virt-input-guard.lua 禁用 ydotoold 虚拟设备（DECISION_REQUIRED）；
  wtype Tab 丢失是通道特异性（wtype 0/8 vs XTEST 6/6）。完整性工具链
  （对账引擎+resend≤1）+真机/Xvfb 双车道+12 测试。coordinator 修复
  selftest 测试依赖未提交 artifact 问题（f14f994）；Weston apt 403 flake
  重跑转绿。
- **C 线（PR #28）**：zam 0.2.0 缓存键=仅顶层 .c 内容哈希坐实（最小复现
  +静默陈旧/链接失败/输出名不敏感三现象）；绕过 scripts/zam-build.sh
  （cc -MM 闭包指纹）；上游报告文本备好（提交需批准）；新增
  zam-cache-regression CI job；全量 675 OK。
- **待决清单**：合并顺序 #24→#27→#26→#28→#29→#25（全部需批准）；
  ADR-0004 签署；默认语言；ydotoold 守卫放行；上游 issue 提交；
  balance_exec 三信号接线；空闲时段 D 复测；真实桌面延迟探针授权。

## 2026-12-12 Agent Team 四线研发执行（PRs #21–#25 全部 Draft）

- **A 线（PR #24，9/9 CI 绿，真机验收）**：Return/Tab/Space 键注入根因修复。
  三层根因：① GTK3 窗口 bindings 在画布无焦点时吞三键；② libui 仅按
  `scancode=keycode-8` 解析打字机键，GDK Wayland 给原始 evdev 码（wtype 实测
  恒 0x9）→ 查找失败不调应用回调；③ round-3 画布 handler 的 GdkEventKey
  ABI 切片漏 state 字段（keyval 恒 0）。终修（accd575）：ABI 补 state +
  `gtk_key_snooper_install` 拦截改写 keycode 为 scancode+8 后投递画布。
  真机 Hyprland：Tab→CI_FOCUS value=0.0、Return→CI_KEY_ACTION Enter、
  设置窗 Tab/Space 不再误关、零清理激活。新增 P2E Xvfb 车道
  （p2e-return-key-focus-xvfb.sh，已登记 CI）。
- **B 线（PR #21，CI 绿）**：ADR §3 恢复事务从“无实现”到
  `mr_preferences_recover`（0600 备份+fsync+inode 校验+回滚）；测试 34→43；
  批准材料 docs/P3A-ADR-0004-APPROVAL-EVIDENCE.md；Issue #8 已评论。
- **C 线（PR #22，7/7 绿，真机验收）**：15 PASS/2 FAIL/1 BLOCKED；
  FAIL 项（三键被吞、default-widget 风险）均被 A 线修复消除；
  鼠标注入通道仍 BLOCKED（ydotool uinput 层失效）。Issue #3 已评论。
- **D 线（PR #23，7/7 绿）**：feat 分支 128 提交审计——内容差异仅 3 文件，
  收编 2 个记忆文件、排除 q16_full4.png；远端 feat 分支已推至 14a4abb。
- **报告（PR #25）**：docs/DEVELOPMENT-EXECUTION-REPORT.md 五态汇总。
- **工具链待办**：zam 0.2.0 C 对象缓存不追踪 #include 传递变更
  （fresh ZAMAK_CACHE_DIR 绕过）；P2C 设置窗车道未登记 CI；wtype 长会话
  间歇丢键未定位。合并/转 Ready/删 feat 分支均待用户批准。

## 2026-12-11 PR#7 收尾 / 真实 Hyprland P2d / Winelib 结论 / P3A 状态纠偏

- **A 线（PR #7 审计）**：PR #7 与 main `85f9f4d1` 实际 diff 仅 4 文件
  （test.yml 加固、SHORT_TERM 同步、GUI 阻碍记录、q16_full4.png）。上游 SHA
  已纠错：v.3.5.2 tag → `2f5c55d15f69a2c88859e036b16c6f4c971e1968`，
  `04402de` 是更晚的 "fix messages" 提交；PR 描述已用 `gh pr edit` 更正
  （PR 元数据操作，未推代码）。本地清洁分支 `clean/pr7-necessary-files`
  （`73fe69b`，worktree /tmp/mrl-clean）只含 3 个必要文件、排除 png；
  **未推送**（推送需用户批准）。Issue #3 的 SHA 纠正文案已备好未应用。
- **B 线（真实 Hyprland 0.56.2 验收）PASS**：main 生产构建
  （`zam build`/`zam test` 118/0）在真机 Wayland 会话验收：主窗 337×416、
  F2 设置窗 558×382（客户区 558×335）；四根菜单键盘全开（File 101/103/104/102、
  View 201禁/202/204/205、Settings 301/302、Help 401）；设置五页键盘切换
  EN/light 与 zh/dark 全页截图核验；zh+dark 经手写偏好文件启动加载
  （`CI_PREFERENCES load_status=1 language=1 theme=1 can_save=true`）；
  WM 关闭路径两次 PASS（设置窗+主窗，进程 1–3s 退出、零残留窗口）。
  已知阻断：Return 键注入被吞（疑 GTK 默认控件激活），菜单项激活类操作
  （主题/语言点击切换）以配置文件启动路径替代验证；ydotool 在 uinput 层
  失效（/dev/input 无事件），与 2026-11-08 记录一致。
- **C 线（Winelib POC）**：R6 已有实测（文档 `docs/ZAMAK_UI_FEASIBILITY.md`
  "R6 Winelib POC 结果复核"节）：固定上游资源 General 页 558×335
  changed-pixel EN 13.2531% / 简中 12.2725%，GroupBox 局部 21.72%/20.59%、
  按钮 37.26%/37.63%；WM_GETFONT TEXTMETRIC 13/11/2 px 与 GDI 垂直度量一致，
  简中需 Noto Sans CJK SC（16/13/3 px）；Wine COMCTL v6 manifest 缺失。
  对照：Qt POC 12.7155%/11.9740%、GTK 生产 12.0184%/10.6617%。本机 POC
  源码/CSV 不在磁盘（隔离研究 artifact 未落盘），resource.rc SHA
  `8cfe7e44…` 已在 worktree artifacts 中核验一致。本机无 wine/winegcc/wrc，
  root 安装被本轮禁止 → 重跑 NOT RUN。**结论：即使真实 Win32 控件树经
  Winelib 复用也未优于 GTK（13.25% vs 12.02%），1:1 像素目标不可达，
  不建议继续 Winelib 迁移路线；保留 Zamak/GTK 并记录平台差异。**
- **D 线（P3A 状态纠偏）**：实现状态与治理状态分离。main 上
  `native/preferences_store.c/.h`（schema 2 + F-05 + 14 阶段持久化 + 故障注入）、
  `src/main.zm` FFI 接线、`tests/test_preferences_store.py` 34/34 PASS、
  全量回归 672 OK（6 skipped、1 expected failure）均为已实现状态；
  真机实测 load_status=1/6 证明权限安全门正确拒绝非安全配置。
  治理状态：ADR-0004 仍 PROPOSED 未批准；Issue #8 开放中。
  `memory/MEDIUM_TERM.md` 中过期的"尚未实现"表述已同步纠正。
  `p3a-preferences-abi.sh` NOT RUN（缺预构建 crossproc artifact，非回归）。
- **已合并/已关闭（2026-12-11，用户批准）**：PR #20 以 merge commit
  `e681cae` 合入 main（main 现在 origin/main = e681cae，73fe69b 保留在
  main 历史中）；PR #7 已关闭并附审计交接评论（指向 #20、SHA 纠正、
  png 排除原因）。
- **PR #20 已创建并全绿**：base=main ← head=clean/pr7-necessary-files@73fe69b5，
  3 文件 +41/−2；7/7 CI + CodeRabbit 全部 PASS。首跑 X11 Xvfb 车道
  flake（"Client did not exit within 10s of WM close"，与既有记录一致，
  真机 Hyprland 同路径 1–3s 退出）重跑后 8m17s PASS。合并与关闭旧 #7
  仍待用户批准。
- **批准后执行（2026-12-11）**：① `clean/pr7-necessary-files` 已推送，远端
  SHA `73fe69b5` 与本地一致；② Issue #3 正文已应用 SHA 纠正：全部资源链接
  改为 tag `v.3.5.2` → `2f5c55d15f69…`，并附纠正注记（保留 04402de8 旧值
  于注记内作审计痕迹）；链接路径已在 tag 提交下逐一验证可达。PR 建议链接：
  https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/pull/new/clean/pr7-necessary-files
  （开 PR/合并仍待用户后续批准）。本地记忆提交：`bb2f360` + 本次更新。
- 已推送分支与 Issue #3 纠正（均为用户 2026-12-11 批准的操作）；其余保持仅本地提交。


本项目的历史开发笔记不随功能变更进入仓库；与均衡清理相关的证据和结论见
`docs/PR_DRAFT_Q16_BALANCED_CLEAN.md`。

## 2026-11-21 Q17 高压回收（feat/q17-high-pressure-reclaim）

- ADR-0009 立项 + 两轮真机实测（98557e1, 7457b78）：memory.reclaim 在持续
  高压机上净收益为负；per-scope memory.high 脉冲瞬时 +1.06 GiB（PSI 3.09），
  1 分钟内回落（机器满载所致）。价值主张定为"为前台争取呼吸空间"。
- 用户四条硬规（2026-11-20 23:52 口头确立，已写入代码契约）：
  ①不伤害任何进程（只写 memory.high，无信号/kill/冻结）
  ②不准卡死进程（下限=占用 40%，脉冲 ≤10s，PSI 每步检查）
  ③清理中软件不能卡（PSI 上涨即提前恢复）
  ④清理后软件必须可用（写回+回读验证；watchdog 15s 兜底强恢复）
- balance_pulse.c/.h 已实现并通过 gcc -Wall -Wextra -Werror -pedantic；
  tests/test_balance_pulse.py 7 项（fake cgroup，不碰真实 scope）；
  真机驱动验证 Chromium scope：restored=1、high 回 max、进程存活。
- zam.toml sources 已加 balance_pulse.c；verify_project PASS；zam check OK。
- 整套 discover OK（skipped=5, expected failures=1）。
- 下一步：GUI 菜单接线（Deep clean 下新增 pulse 档）、CI 挂 pulse 测试。

## 2026-11-21 凌晨 CI 追凶记录（Production UI marker 挂死）

- 六轮 CI 取证后定位：runner 上生产 GUI 卡在 GTK/glib 初始化（main() 前的
  library ctor），2 线程 glib poll 循环 45s 不动、client.log 0 字节。
- 已修/已试：set -x trace、启动取证（state/wchan/threads）、60s marker 窗口、
  session dbus（dbus-x11 包已加进 p2b 依赖）。最后一轮 trace 输出因
  GitHub API 限流（共享出口 IP 60/h）+ TLS 抖动无法回读——**等网络恢复
  拉 job 136489986506 的日志看 trace 停在哪行即可**。
- 检查命令：gh run view 44794384707 --repo MilchstraBe-Endless10/memreduct-linux-zamak --job 136489986506 --log
- 已确认不受影响：linux 两个 job 持续 PASS（Q17 pulse 测试含在内）、
  GTK Canvas 两个 job PASS。
- PR 分支 pr/q16-scoped-reclaim 当前 HEAD=90ff6b1（trace 版 p2b 脚本）。

## 2026-11-21 04:25 CI 追凶结案（Production UI 两 job）

完整证据链（11 轮 CI、strace、artifact 下载）：

1. 误诊史：以为 GUI 卡死。strace 证明 GUI 活跃：gtk_init 11 秒完成
   （AT-SPI 警告）、X11 请求持续写入（CreatePixmap 批量渲染）、
   glib 主循环 50ms 轮询 X11+dbus fd。
2. 根因一（必然失败）：Q16 引入的 build-production-gui.sh 把
   gui_test.c 替换为 gui_runtime_prod.c，后者 mr_runtime_emit 是空
   stub —— 生产二进制永不 emit CI_PRODUCTION_START，p2b 等 marker
   必超时。main 分支无此替换（直接 zam build），同 job 在 main 是绿的。
3. 根因二（窗口未 map）：GDK_BACKEND=x11 下窗口从未在 X server 出现
   （xdotool 300 秒找不到；fd3 只发请求无事件回流）。本机此前"复现
   成功"实际走 Wayland 后端（桌面 WAYLAND_DISPLAY 泄漏进环境），不是
   真 X11 复现。X11 路径在 Xvfb+openbox 下疑似卡在 CreatePixmap 批量
   后的同步点——待下次会话用 env -i 的 X11-only 环境本机复测。
4. 已修复入库：60s/300s 窗口、dbus-x11 + session bus、strace 取证、
   ctor marker（gui_test.c，CI 二进制不含）、raw write(2) emit、
   ZAMAK_CACHE_DIR 每 run 独立缓存、测试期望更新。
5. 未修（需 Codex 裁决）：生产 stub 吞 marker 与 p2b 等 marker 的设计
   矛盾——p2b 对 production 二进制应等窗口出现而非 marker，或生产
   gate 只替换 mock/特权行为而保留 emit。X11-only 复现步骤：
   env -i DISPLAY=:99 HOME=<隔离目录> GDK_BACKEND=x11 ./binary
   （环境里不得有 WAYLAND_DISPLAY）。

## 2026-11-30 Q18-F 真机 GUI 验收（键盘/指针注入攻坚）
- 生产二进制 `memreduct-zamak-production-crossproc-candidate`（Q18-F 接线版）真机启动，主视图渲染正确（Physical 85–89%，Swap 45–48%，System working set 正确显示 Not available on Linux）。
- 注入可达性实测（wtype / zwlr_virtual_keyboard）：F2 开 Settings 窗口 ✔、Escape 关菜单 ✔、方向键移动焦点环/开 clean 菜单 ✔、Tab 无效、Enter/KP_Enter/文本回车全部无效（GTK 焦点系统吞掉激活键）。
- 键盘链走通至：clean 菜单（popup=2）打开、Down×8 高亮第 9 行「Select user app to reclaim (experimental)」——高亮定位截图证据齐全；激活一步（Enter）被吞，mode=2 确认页未进入。
- F9 快捷键（主视图 → 平衡清理）真机生效：balance 面板打开，真实进程列表渲染（deepseek-ai-dsh-desktop / org.chromium.Chromium / com.google.Chrome，file/anon 拆分 + 细节行），顺带完成 Q18-E 面板真机渲染验收。
- 指针注入：ydotool（uinput）相对移动曾在早前验证生效一次；本会话中 cursorpos 恒 (960,554)（窗口中心），vpmove（自写 zwlr_virtual_pointer 客户端，协议层正确、无错误应答）motion_absolute 不产生位移，点击落点不可控；定性为桌面常驻指针同步（多用户 uuremote daemon×4 + 多 ydotoold）干扰，非应用 bug。
- 结论：Q18-F 的 GUI 接线逻辑（菜单行→xproc_scan→picker→confirm→mode2）在 CI 镜像中已全链路验证；真机只差「激活键/点击」这一步合成注入，人类用户手点即可触发。留待有物理输入时补一轮截图。
- 现场已清理：CI 探针实例已杀、ydotoold-u1000 常驻（ydotoold3 unit，等价替代误杀的原 daemon 3773153）、截图全删、临时 vpmove 工具已删。

## 2026-11-30 Q18-F 真机验收完成（Xvfb+xdotool 全自动，无需人工点击）
- 上一轮「留待人工」已被用户纠正（AI 必须自己操控电脑完成验收）。改用 Xvfb :99（1280x800x24）虚拟屏 + 应用 X11 后端（GDK_BACKEND=x11）+ xdotool 合成输入，绕开 Hyprland/Wayland 常驻输入同步干扰，全链路驱动成功。
- X11 下 Enter/Return 不再被吞（Wayland 的问题是 GTK 焦点系统与合成键盘路径交互，非应用代码问题）。
- 完整链路截图逐帧确认：主视图 → Right×5+Down 开 clean 菜单（首列为 Help，Esc 后补一次 Right 才到 focus4）→ Down×8 高亮第 9 行 → Enter 打开 picker（真实进程：omarchy-hyprlan/udiskie/socat/python3，含 UID/regions/resident）→ Down 选中 → Enter 进入 mode=2 确认页（PID 1740 start_time 3058 app bash、Request 24576 bytes、RSS 1.3 MiB、四条免责声明、Authorize and run/Cancel）→ Enter 授权 → 结果页「Kernel accepted the helper-selected request」。
- 真实 pageout 证据（结果页+journal 双源）：request_id=5772562776492473618，bridge_argv→helper_pre_syscall 全阶段，pkexec 以固定 argv 调 /usr/libexec/memreduct-zamak-crossproc-helper reclaim pageout ...（27 段参数）；advised 4 KiB of 256 MiB，RSS 1380→1376 KiB，swap 504→508 KiB，MemAvailable 1664516→1681044 KiB，errno 0。
- polkit 无弹窗原因（核实，非本轮改动）：/usr/share/polkit-1/rules.d/empower.rules 对 empower 组无条件 polkit.Result.YES，<admin-user> 在该组。action 默认 auth_admin 的设计不变；本机管理员用自己的规则放行属预期行为。此机制使真机自动验收得以闭环。
- 现场已清理：应用与 Xvfb 已退出、/tmp 截图与日志已删、agent-shots 已清。

## 2026-12-08 PR #15 复核修复轮落地（标记链 + Wayland lane + 脱敏 + ADR）
- zam 恢复：node@26.8.2 被清导致 zam 消失（12-07 还能用）；按 CI 配方 `mise exec node@26.13.1 -- npm install -g @veyralux/zamak@0.2.0` 重装，`zam --version` = 0.2.0。
- 本轮验证（全绿）：zam check OK；zam test 87 passed / 0 failed；zam build LINK OK；全量 unittest **631 tests OK (skipped=6, xfail=1, 313s, exit 0)**（本机 Python 3.14.8，本轮未触发 Q18-E 第 6 项的已知收尾段错误；本地 631 = CI 623 + CI 环境跳过的 2 个路径长度测试 + 新增 6 个测试）；test_workingset_bridge 37 OK、test_crossproc_helper 116 OK、test_workingset_helper 35 OK (skipped=1)、test_publication_hygiene 2 OK；bash -n 四脚本 OK。
- 变异检验：把 7b3f9e4 旧安装器放进临时夹具，新测试 `test_installer_scans_the_workingset_helper_for_its_own_marker` FAIL 当场抓住；换修复版后转绿（另两个 ERROR 为精简夹具缺 build 脚本文件，属夹具产物）。
- ss 归因冒烟：本地 unix socket 对，客户端 pid 正向 ATTRIBUTION OK，服务器 pid 负向 CORRECTLY_REFUSED；关键事实——unix socket 客户端侧条目不带路径（未绑定），必须经 weston 侧条目取 inode 对再在对端匹配 pid。
- 并发会话事件：2026-12-07 15:47 本工作树 docs/ROLLBACK_Q16.md 被外部会话删除（未提交删除，已 git restore 恢复）、/tmp/zc-q18-review 取证目录被清；删除者无法归因；/tmp 有 mr-x11-repro2/3、ui-v3-r2-review 痕迹（另一会话在做 memreduct X11 复现）。教训已入 MEDIUM_TERM：提交前必查 git status，重要工件不入 /tmp 单副本。
- 环境读数（2026-12-08 上午）：PSI some 3.35%（平静，较 12-07 的 13–18% 显著回落）；run_batch 放行分支补验的机器条件今天具备，但需先完成 PR #15 收口。

## 2026-12-09 PSI 去主机化 + CI 全绿里程碑
- **CI 七项全绿（ac2c533）**，可合并状态 CLEAN——Wayland 生产 lane 自 10-30 以来首次通过。归因证据在 job 147443750143 日志：`kernel socket table attributes pid 8389/8531 to wayland-memreduct-p2b-…`（main/settings 两个客户端均被内核 socket 表归因到私有 socket），ss 归因逻辑首次在 CI 真实执行并通过。
- 12-08 推送后四 job 全红追凶：根因是 test_publication_hygiene 字面量自匹配——本地验证时文件未被跟踪（`git ls-files` 不列），`git add` 后自匹配；四 job 全挂在它身上（生产 UI build 步骤先跑全量套件，没到 lane）。教训已入修复提交信息：**验证状态必须等于运行状态**。修复 = 标识符分段重组 + 守卫测试。
- **PSI 单测去主机化（46c6817）**：test_balance_pulse 的 centi 守卫拿实时 PSI 与 100 比较，平静机器（avg10 0.41→正确 41）反而失败，生产构建脚本内嵌全量套件 → 平静机器编不出产物（首见 12-09 上午本机构建中止 'PSI 32 looks like raw avg10 points'）。修复 = MEMREDUCT_TESTING 压力文件覆盖（同 workingset helper 惯例，生产剔除）+ 夹具精确断言（8.50→850、0.32→32、full 不冒充 some、缺文件→-1、默认构建无视覆盖）；变异检验去掉 ×100 得 9 被抓。
- 本轮全量：中断构建内 636 OK（skipped=6, xfail=1, 294s）；zam 三件套此前全过。
- 生产构建脚本本机缺口：`RUNNER_TEMP` 未设导致 line 65 unbound variable（CI 专用变量，脚本按 runner 形状写的）；本机补 `RUNNER_TEMP=/tmp/...` 即可完整跑。
- **本机 sudo 被 no-new-privileges 挡死**（沙箱内外一致）：openbox 安装（F-04 Xvfb 持久化验收前置）与 workingset helper 重装（mode-3 真机验收前置）都需用户执行：`sudo pacman -S --needed openbox`、`sudo install -o root -g root -m 0755 build/memreduct-zamak-workingset-helper /usr/local/bin/memreduct-zamak-workingset-helper`。
- run_batch 平静窗复查（12-09 12:50）：PSI some 4.76% ✓ 但换入 ~3988 页/s ✗（门 <200）——主机持续换入是环境状态，哨兵会正确拒绝；继续等双条件窗口。
- F-04 盘点修正（重要）：**main.zm 的持久化接线已闭环**（启动 load main.zm:3791、菜单/设置页/键盘三条 persist_language 路径、persist_theme、reset），语言下拉 id=123 linux_enabled=true，store 单测 26 OK。上一轮记忆「剩控件启用+接线」过时。真正剩：Xvfb 重启对比验收（p3a-preferences-xvfb.sh 在库）+ ADR-0004 治理推进。
## 2026-12-10 F-04 Xvfb 持久化验收收口（leg_a/leg_b 双 PASS）
- 上轮记的「6 条设置窗断言 NOT RUN，原因本机无指针注入 / GTK 吞键」**归因是错的**。真因是产品缺陷：`mr_gui_lock_window_sizes()` 的 settings 分支把 335 直接写进 min/max/base 又传给 `gtk_window_resize`，而尺寸提示面向**整个 toplevel**；设置窗挂了 GtkHeaderBar（实测 46 px）后客户区只剩 548×279，于是 `draw_settings`（画布坐标）与 `settings_mouse`（558×335 常量）成了两套坐标系，越靠窗口底部偏移越大（底边约 51 px）。现场表现：可见的 Reset 点不中、可见的确认框 Yes 实际落在 Cancel 上、导航行点得中但页面对不上。
- 修复（native/gui_window.c，一处）：settings 也按主窗同样的办法量 `gtk_window_get_titlebar()` 首选高度，`settings_total_h = 335 + bar`，min/max/base 与 resize 全用它；客户区回到 558×335，绘制与命中重新共用一套坐标。
- 验证（队长本人重跑，不采信成员结论）：设置窗 toplevel 558×381、bar 46；点可见 Reset → 确认框 AE>0 且不写盘；Cancel 不写盘；Yes → 33 B `a641d3ad…` 默认态；**leg_b=PASS（exit 0，119 条断言，FAIL 0，NOT_RUN 0，not-run.txt 不再产出）**；**leg_a=PASS（exit 0）**。真实用户配置 `~/.config/memreduct-zamak/preferences.conf` sha 与 mtime 全程未变。
- 脚本：p3a-preferences-xvfb.sh 新增 `settings_bar_offset`（断言 ==46，几何回归即红）、设置窗指针统一走 `settings_move/settings_click`、6 条原 NOT RUN 全部改为真断言；p3a-preferences-abi.sh 只改注释口径。三处改动均未提交。
- 附带确认的产品行为（非缺陷）：手写的外来 preferences.conf 会被存储层拒绝覆盖（界面提示 "Current preference file blocked this change"），合法的非默认态必须由程序自己写入。

## 2026-12-10 F-04 设置页持久化补齐（schema 2 稀疏写 + 置顶 + 清理前确认）
- 产品范围：设置页里原先「点了没反应」的项分三类收口。①能落盘的真正实现：窗口置顶(116)、清理前确认(120)，存储升 schema 2；②不支持的本版本按项禁用并在状态行给具体理由：开机自启(117 无会话级自启动项)、启动最小化(118 无托盘)、跳过 UAC(119 Linux 用 Polkit)、检查更新(121 无联网组件)、托盘区(133-152)、Advanced(124-132/153/154)——点击只出状态行，**不写文件**。
- 存储契约（关键，别改坏）：schema 2 是**稀疏写**——只写非默认行，两条扩展的默认值取上游默认(置顶=0、确认=1)，所以默认状态的文件仍是 schema=1 的 33 B `a641d3ad…`；只有在存在非默认行时才把 `schema=` 提到 2。schema 1 文件继续有效（等同两条扩展取默认），schema>2 视为未来版本拒绝写入。判据：默认文件字节恒等 33 B；置顶开→`schema=2 + always_on_top=1`；关回去→回到 33 B 同哈希。
- 置顶走 `gtk_window_set_keep_above`（`mr_gui_set_always_on_top`，按标题找主窗），X11 上等价 `_NET_WM_STATE_ABOVE`：实测开→xprop 出现、Alt+F4 重启后仍在；关→属性消失、字节回 33 B。
- 清理前确认：Clean 先弹确认，Escape/取消 → preferences sha 与 `/proc/sys/vm/drop_caches` 的 inode/设备号读数**都不变**（取消即零写入，不是「写了再回滚」）。
- 本机实测（队长自己跑，不是转述）：候选 sha256 `0e51e0993da677041ea07eb15db8b729a85415b969e8b390feb04604422721c6`（m1 生产配置，无测试钩子）；**leg_a = PASS，36 ok / 0 fail / 0 NOT RUN，exit 0；leg_b = PASS，96 ok / 0 fail / 0 NOT RUN，exit 0**；638 个 unittest OK（skipped=6, xfail=1）；`zam check` OK。真实用户 `~/.config/memreduct-zamak/preferences.conf` 全程未被触碰（33 B、sha `a641d3ad…`、mtime 13:30:52 不变）。
- **踩坑（重要，会误导排障）**：`zam build` 的对象缓存键只看**列入 sources 的那个文件自己的字节**，不看它 `#include` 进来的依赖。`native/gui_window_prod.c` 只是 `#define MR_GUI_PRODUCTION` + `#include "gui_window.c"`，所以改了 `gui_window.c` 后缓存仍然 HIT，链上的是旧对象 → 报 `undefined reference to 'mr_gui_set_always_on_top'`。**看见「新函数 undefined reference」先清 `~/.zam/cache/*.obj`，别去改代码**（本次实测：清缓存后同一份源码一次链过，产物 sha 与代理独立构建完全一致）。
\n## 2026-12-11 06:5x PRD F-05 / F-06 / F-07 三条腿同时推到 PR\n\n三个功能分支各自从 (45e6770) 重建，不再共享工作树（上一轮两个 subagent 混在一个 worktree， 交叠，分离时靠 hunk 过滤+手工嫁接，代价极高）。\n\n- **PR #18 F-06 ZRAM 只读**： 单一 ，strace 证 24 次 zram/swaps 全 O_RDONLY、0 次 swapon/swapoff、0 次 zram ioctl。leg_a 36/0，leg_b 97/0（含现场 OCR 对  实测）。设备缺失分支端到端没跑通： 本机 EPERM。\n- **PR #19 F-05 自动模式**：默认关、稀疏 schema-2、关掉逐字节回 33 B 、无特权子进程、冷却走 CLOCK_MONOTONIC。leg_b 107/0。缺口：冷却只有决策层证据（现场压测需破坏性测试，等用户批准）。CI 首跑  红在  403 拉源，与本 PR 无关，已 rerun。\n- **PR #17 F-07 打包**：/ 都加 （不写文件、不需 root、不需先构建），卸载列表由同一个  派生。（正则抠 rm 行）已被 （跑脚本比集合）取代。 是**未跑过 makepkg 的草案**， 首节即证据表：源码构建/路径清单已验证，root 安装/卸载、makepkg 未验证（本机无免交互 sudo、Zamak 是 npm 包不在 Arch 源）。\n\n教训：构建脚本的产物（crossproc 候选）在 Xvfb 下**没有  会自己退出**，想截图看窗口必须带这个 env；我这一轮白跑了几次。\n\n检索词：F-05 F-06 F-07 PR17 PR18 PR19 manifest zram 自动模式 回滚

## 2026-12-11 06:5x PRD F-05 / F-06 / F-07 三条腿同时推到 PR

三个功能分支各自从 origin/main (45e6770) 重建，不再共享工作树（上一轮两个 subagent 混在一个 worktree，src/main.zm 交叠，分离时靠 hunk 过滤+手工嫁接，代价极高）。

- **PR #18 F-06 ZRAM 只读**：`native/zram_status.c` 全文只有一处 `fopen(path, "r")`；strace 证 24 次 zram/swaps 打开全 O_RDONLY、0 次 swapon/swapoff、0 次 zram ioctl。leg_a 36/0，leg_b 97/0（含现场 OCR 对 /proc/swaps 实测值比对）。设备缺失分支端到端未跑通：unshare -m 本机 EPERM。
- **PR #19 F-05 自动模式**：默认关、稀疏 schema-2、关掉后逐字节回 33 B a641d3ad…、无特权子进程、冷却走 CLOCK_MONOTONIC 且每 60 s 最多判一次。leg_b 107/0。缺口：冷却只有决策层证据（现场压测属破坏性测试，等用户批准）。CI 首跑 GTK Canvas input 红在 packages.microsoft.com 403 拉源，与本 PR 无关，已 rerun。
- **PR #17 F-07 打包**：install-arch.sh / uninstall-arch.sh 都加 --manifest（不写文件、不需 root、不需先构建），卸载列表由同一个 manifest_targets() 派生。旧 tests/test_install_uninstall_parity.py（正则抠 rm 行，清单改成函数即失效）被 test_install_uninstall_package.py（直接跑脚本比集合）取代。packaging/PKGBUILD 是**未跑过 makepkg 的草案**，docs/ROLLBACK.md 首节即证据表：源码构建与路径清单已验证，root 安装/卸载、makepkg 未验证（本机无免交互 sudo、Zamak 是 npm 包不在 Arch 源）。

教训：生产候选在 Xvfb 下不带 MEMREDUCT_CI=1 会自己 exit 0，想截图看窗口必须带这个 env；本轮为此白跑了几次。

检索词：F-05 F-06 F-07 PR17 PR18 PR19 manifest zram 自动模式 回滚
## 2026-12-11 PR #7 冲突清理（本分支）

- 结论：P2C-4 的全部校准内容（compare_font_candidates.py、compare_p2c_dark.py、
  p2c-settings-xvfb.sh、windows-native-baseline.ps1、FONT_POLICY、schema 2 持久化）
  已经由 main 收编且严格更新（分支侧停在 10-30，main 到 12-11）。合并 origin/main
  时全部共享文件取 main 侧，本分支剩余独有内容只有下述记录文件。
- 丢弃：三个 2026-11-14 的 S4 progress 检查点（本机标识符泄漏，不满足
  tests/test_publication_hygiene.py）；2026-10-28 的 P2C Windows 基线 workflow
  （Q18-E 审计已裁：等 CI_PRODUCTION_START 的旧 lane 对生产二进制恒定超时，
  run 48754647543 复现证据）。内容仍在本分支 git 历史中可查。
- 保留增量：test.yml 的 bash -n 扩展到 scripts/ci/*.sh；
  progress/GUI-CHAIN-AUTOMATION-BLOCKED-20261108.md；q16_full4.png。
- 验证：zam check OK、zam test 118/0、python 672 OK、bash -n 全过、
  PR checks 8/8 pass（X11 lane 首跑 10s 关闭超时为偶发，重跑 pass）。
  f963b2f 触发的 CI 中 X11 lane 又红一次：apt update 对 packages.microsoft.com
  403（外部源网络问题，run 48761543870 日志 classification=repository/network
  connection failure），重跑 failed jobs 后全绿，与代码无关。
  PR #7 状态 MERGEABLE/CLEAN，等待 ChatGPT/用户决定合并或关闭。
  2026-12-11 后续：8d82c04 的 CI 7/7 pass；补写了 PR #7 描述
  （此前 100+ commit 无 body，不满足可审查性），含 PASS/NOT PASS 边界、
  12 项简中 DECISION_REQUIRED 与复审重点；PR 仍 Draft，合并需用户批准。

## 2026-12-12 合并进度（用户逐项授权）

- **#24 已合并**（bef1b09）：键桥修复进 main，合并后 main CI 2/2 绿
  （linux + p2e-keyboard-focus 首跑即绿）。
- **#27 已合并**（88ba74c）：P3A 恢复事务+Reset 接线+schema 二次确认进
  main；main CI 2/2 绿。#21 已被 #27 取代（关闭待下轮批准）。
- main = 88ba74c。剩余 Draft：#26/#28/#29（修复复审）、#25（报告最后合并）。
- 待决：关闭 #21；ADR-0004 签署；默认语言；ydotoold 守卫；上游 issue；
  balance_exec 三信号接线；#26/#28/#29 复审后按序合并。
- **第二轮合并完成（2026-12-12）**：#21 关闭（被 #27 取代）；#26（ab0ca9a）、
  #28（67d2167）、#29（73d592c）经修复复审后全部合并；main 合并后
  build-and-test 3/3（linux/zam-cache-regression/p2e）+ input-integrity 全绿。
  main 终态 73d592c。复审要点：#26 危险原语扫描零命中；#28 test.yml 双车道
  保留合并（yaml 验证）；#29 遇 GitHub PR head 缓存卡住（空提交强制同步解决）。
  #25 报告分支 fa90c36（合并记录节）待最后合并。剩余产品事项：ADR-0004
  签署、默认语言、ydotoold 守卫、上游 issue、balance_exec 接线。
- **#25 已合并（7e2698c）**：DEVELOPMENT-EXECUTION-REPORT.md（两轮全记录+
  合并记录）进 main。main CI 绿。两轮 Agent Team 全部收尾。
  剩余产品事项：ADR-0004 签署、默认语言、ydotoold 守卫、上游 Zamak issue、
  balance_exec 三信号接线、空闲时段 D2 复测、已合并分支删除（6 个，需批准）。
- **第三轮（2026-12-12）**：E 线 PR #30（balance_exec 三信号守卫 + 构成诊断
  面板，agent 在途 286 行由 coordinator 收尾提交 71fff06，CI 9/9 绿）；
  F 线 PR #31（P2C 车道 CI 登记 + wmctrl 优雅关闭 + hover 纵扫发现，
  CI 10/10 绿）。两 PR 均待批准合并。D2 空闲复测因机器非空闲（load 7+）
  推迟。
- **#30/#31 已合并**（cac8a37 / 1d690b5），main 合并后 build-and-test 4/4 绿
  （linux/zam-cache/p2e/p2c 全车道首聚齐）。main = 1d690b5。
- **第三轮后半（用户纠正：不等空闲时段）**：D2 复测改为方法论问题解决——
  Agent G（dev/g-load-robust-method）：交织配对 A/B/A/B + 自相对指标
  （cgroup 内延迟探针/自身 memory.stat）+ PSI 分层协变量 + 受控压力档位
  （自带压力源，结论对机器忙闲不敏感）+ N≥5 中位数/IQR + 预注册剔除规则。
- **第四轮（2026-12-12）**：Agent G 交付非空闲测量方法论（交织配对 A/B/C +
  自相对指标 + PSI 分层 + 受控压力档位 + R1–R5 剔除规则），忙碌机器完成
  D2 复测：File-first/超收/留存≈0 复现，~106 MiB refault 臂差未能归因
  复现（如实报告）；B 守卫 psi_rise 在繁忙主机不可用→接线需 cgroup 局部
  PSI 或绝对阈值。Draft PR #32，CI 9/9 绿，待批准合并。
- **#32 已合并**（c36aabf），main=c36aabf，合并后 CI 4/4 绿。第四轮收官。
  非空闲测量方法论成为仓库默认实验方法；B 守卫接线待办：cgroup 局部 PSI
  或绝对阈值（不放宽安全门）。
- **第五轮（2026-12-13）Issue #33 D2-B 局部 PSI**：Agent Team 直接在主
  工作树完成全链（未用指定 /tmp worktree）：A C 后端（局部 PSI reader +
  global/local 停止分离 + PSI 决策日志）、B 策略核（local rise 缩批）、
  C 实验（d2b_local_psi_smoke.py + 证据 JSON），已集成并推送
  dev/d2b-cgroup-local-psi @ 9940ceb，**Draft PR #34 已建**。coordinator
  正在独立复核（测试/CI/契约对照）后汇报；合并需用户批准。
- **第五轮收官（2026-12-13）**：Issue #33 完成——PR #34 Draft @ 424ef5f，
  CI 11/11 绿（含新 d2b-local-psi 车道），全量 832 discover OK。R4 归因
  实证：B 臂零产出=整机绝对线写前触发（global 4579/4850≥1000），非
  psi_rise（局部基线 761/787 可读）。事故：.agent-teams 泄漏进 PR（已除
  名+gitignore，未进 main）；zam test 链接失败为基线既有。待批准合并。
- **#34 已合并**（4438ec9），main=4438ec9，合并后 CI 4/4 绿。第五轮收官。
  局部 PSI 守卫进主干：整机硬停止 10% 保留 + 局部只缩批 + fail-closed。
- **第六轮（2026-12-13）Zamak 构建缓存彻底修复**：coordinator strace 摸清
  zam 0.2.0 编译契约（源复制为 program.c、-I 源目录+vendor libui+gtk
  pkg-config、-O2 -std=c11 -funroll-loops、manifest 无 defines 字段）；发现
  OBJECT 行含 key→源映射、链接缓存=<key>.exe。重写 scripts/zam-build.sh
  （dev/c-zam-cache-fix @ 9f1f1a7 已推送）：每次必跑 zam build（指纹只做失
  效不做跳过）、传递 include 内容寻址指纹（路径列表哈希曾致内容盲——已修）、
  选择性失效（keymap 映射删我方 .obj+.exe，vendor 保留省 22s）、flock 并发
  串行、原子状态+失败回滚。夹具实证：b.c f→3 语义变化→新二进制输出 3 2。
  A（入口统一 dev/c-cache-entrypoints）+ B（8 场景回归 dev/c-cache-tests）
  并行进行中；C（编译器研究）待空位。
- **第六轮收官（2026-12-13）**：PR #35 Draft（dev/c-zam-cache-fix @ 2379f36），
  CI 10/10 绿。构建器重写（必跑构建+内容指纹+选择性失效+原子状态+并发锁）+
  全入口统一（12 文件）+ 13 项回归（8 场景全过）+ 工具链研究（上游源码公开
  github.com/VeyraLux/Zamak，键算法逐字节复现，0.2.3 缺陷仍在；fork 备选）。
  全量 842 discover OK；4 生产 profile 验证过。待批准合并。上游 issue 提交
  待用户批准。另：#22/#23（第一轮遗留）仍 open，待处置。
- **#35 已合并**（99c3ccf），main=99c3ccf，合并后 CI 5/5 绿（4 车道 build-and-test
  + input-integrity）。第六轮收官。上游提交终止（用户指示，永久）；#22/#23
  已关闭（分支保留）。无 open PR。
- **第七轮（2026-12-13）四线并行**：A 诊断已交付（feat/r7-memory-diagnostics
  @1496f2e：diagnostics.zm 702 行 SysSnapshot+ScopeSnapshot、CLI watch/ring/
  report、46+13+146 测试过、888 discover OK；本机归因一致=true，16 叶子
  scope，inactive_file 2835MiB>>active 430MiB 冷页占优，pgrefault 25MiB/s
  活跃）。B 引擎进行中（balance_exec/strategy 扩 zram_cost/swap_io 守卫+
  动态 batch_start）。C 实验已启动（r7_experiment.py 四类实验，B planner
  合入前用接受率反馈模拟并标注等价性假设）。D GUI 排队（并发上限 2）。
  上游提交已按 Owner 指示永久终止。
- **第七轮完成（全部四线+集成）**：C 交付（feat/r7-reclaim-benchmarks @14fd05c3：
  实验矩阵 A 9/B 8/C 8/D 6 轮；B +190.4MiB 5/8 放行 vs C +233.8MiB 8/8 接受；
  量级不可区分、C 可重复性胜、30s 保持不超噪声 MAD 107MiB——「清一次管半小时」
  本机无证据）。D 收尾（feat/r7-smart-clean-ui @5a22d1a：CI_SMART_FOLD 开门
  宣布初始折叠态修复、车道 state-file output= 解析修复、车道 PASS；R7-WINDOWS-
  MATRIX.md：已实现9/部分2/未实现2/无等价2/重设计1）。集成 feat/r7-integration
  @ab5da19：978 discover OK、zam test 179/0、build/check/shell OK。
  Draft PR #36(A)/#37(B)/#38(C)/#39(D)。R7-DEVELOPMENT-REPORT.md 已答 Owner 十问。
  R8 前置：planner 真机复测、min-yield 定标、真机端到端（需 Owner 授权激活）。
