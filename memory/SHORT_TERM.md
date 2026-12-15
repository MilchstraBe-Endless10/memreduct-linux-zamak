## R8 工作集回收能力突破 — Agent B（feat/r8-workingset-reclaim，基线 fb4d63e）

- B1/B3：新增 docs/R8-RECLAIM-MAP.md——七类可回收资源逐项 Linux 真实机制与状态、Windows
  3.5.2 三档 Working Set/Standby 对照（系统级 Working Set 无等价维持原判）、冷热判断研究
  （MGLR enabled 但无非特权年龄通道、MADV_COLD vs PAGEOUT 语义实测、pagemap/page_idle
  权限现状）、三分类（非特权只读评估/需应用配合/需额外权限）、给 D 的 GUI 接口形状与
  给 C 的候选评估接口。
- B2：生产链路逐环核验全通（编译期 TU gate、运行期 arm+pkexec 双 gate、TOCTOU 五步、
  VMA 选择、四压力门、结果回读、取消）。实测 m1-opt-in-candidate profile 反汇编 gate：
  pagecache=0、xproc/advise/workingset=1；GUI SHA 8faaf247f145a489…82101，helper SHA
  fcea49958e9872d5…f0a224。默认生产构建 gate=0 不变。真实修复一处：workingset helper 的
  MGLR 探针路径 /sys/kernel/mm/mglru（不存在）→ /sys/kernel/mm/lru_gen（本机存在、enabled、
  min_ttl_ms=1000），修复后如实报 UNREADABLE（sysfs 无年龄读数，debugfs 纪律禁用）。
- B2 内核实测：非特权跨进程 process_madvise(MADV_PAGEOUT) 对自建 96 MiB 测试子进程
  返回 EPERM（helper 核 TOCTOU 五步全过后第一 syscall 被拒）——CAP_SYS_NICE 是必需权限环，
  证实 pkexec helper 的必要性。特权授权方案列于 R8-RECLAIM-MAP §5（未请求未执行）。
- B4：本机 ZRAM 账本（2026-12-15）：mm_stat orig 6.49 GiB / compr 1.91 GiB（3.32:1）、
  mem_used_max 6.09 GiB=高水位 41.4% disksize；swapfile2 32 GiB 已用 89.9%；zram 槽位 48.2%。
  capacity_ledger 新增两个拒绝条件（append-only ABI）：MR_CAP_BN_ZRAM_HIGH_WATER
  （mm_stat 列5/disksize ≥90%）、MR_CAP_BN_DISK_SWAP_NEAR_FULL（非 zram swap ≥95%），
  触发即拒绝匿名（高级回收）预算、文件/slab 预算保留；新增 zram_max_used ledger 字段与
  两个 budget 字段，ctypes 镜像同步。+6 回归；3 个既有用例按新语义修正（23:05 夹具
  磁盘 swapfile 95% 满现按新门触发）。memory.high 脉冲维持死代码，压力保护零规避。
- B5：隔离实验（fork 子进程 96 MiB touch+校验和）：自页 out 后 RSS 99,344→1,040 KiB、
  smaps Swap 0→98,304 KiB（24,576 页）、zram swap used +99,072 KiB；MADV_COLD 对照组
  RSS 不变（语义差实证）；回切 pswpin +25,041 页、校验和一致、子进程退出 0。未动用户进程、
  Swap/ZRAM 配置、Polkit/sysctl。
- 验证：python3 -m unittest discover 978+ OK（skip=6, xfail=1 基线一致）；zam test 179/179；
  zam check OK；bash scripts/zam-build.sh OK；bash -n scripts 全过；
  build-production-crossproc-gui.sh m1-opt-in-candidate 全链 PASS（含 gate 反汇编核验）。
- 未 push/合并前状态见 git log；未安装任何 helper/policy，未运行 Polkit，未做 drop_caches。

## R7 智能回收 Planner 与执行守卫 — Agent B（feat/r7-smart-reclaim-engine）

- 新增 src/planner.zm（R7 契约 §2 纯决策核）：plan(SysSummary, [ScopeSummary], Config) → Plan
  （worth_cleaning / strategy=file_first_scoped / round_budget / per-scope budgets+est_refault_risk /
  batch_start / batch_min / max_batches / predicted_accept_bytes / predicted_refault_pages /
  rationale[]）。目标选择按契约 §2.1：身份不可确认 / 遥测缺失 / 无冷页 / delta_60s 增长超阈 /
  active 主导 逐条排除，全部写 rationale 行。预测与实测结构分离：Plan 无 actual_* 字段可回填。
  不 import diagnostics（快照摘要由调用方按契约 §1 参数传入）。
- native/balance_reclaim.h/.c + balance_policy.h/.c 追加（既有值零改动）：
  enum mr_bal_stop 末尾追加 9=MR_BAL_STOP_ZRAM_COST / 10=MR_BAL_STOP_SWAP_IO，mr_bal_stop_name
  同步 "zram_cost"/"swap_io"；mr_bal_adaptive_config 末尾追加 zram_cost_limit_bytes /
  swap_io_limit_pages_per_s（默认 0=禁用，现网行为不变）；mr_bal_run_result 末尾追加
  zram_compr_delta_bytes / swap_io_pages_per_s / probe_accept_centi（-1=未观测）。
  采样缝与局部 PSI 同纪律：mr_bal_test_set_zram_reader（真读 /sys/block/zram0/mm_stat 第2字段）
  与 mr_bal_test_set_swap_reader（真读 /proc/vmstat pswpin/pswpout），读不到=守卫不可用=fail-closed
  停止并命名，缺失绝不冒充 0。纯判定核在 balance_policy.c：mr_pol_zram_cost_review /
  mr_pol_swap_io_review / mr_pol_batch_start_probe（守卫只停不改宽，轮累计 compr 增量 >
  上限即停；swap 窗口速率 > 每秒页数上限即停，≤1ms 窗口按 1ms 保守计）。
- 动态批次：batch_start_bytes=0 = 动态入口，首轮探测批（=batch_min），按实测接受率
  （file 增量/请求量，诚实口径）推算正式 batch_start：≥80%→4×min；40–80%→2×min；
  <40%→min 并加严（有效 min-yield 底线自下一批起翻倍，上限 100%；禁用的底线保持禁用）。
  计数器不可读 → 接受率未知 → 保守取 min+加严，不冒充 100%。探测是全循环唯一一次
  放大批次，其后只缩不增；EAGAIN 不重试等既有语义零改动。
- 新增 tests/r7_runner.c（独立 runner，不碰 d2_strategy_runner.c 的 argv 契约）+
  tests/test_r7_exec_guards.py 18 项 + tests/test_r7_planner.py 21 项（含 zam test . planner
  门与 C 纯函数 ctypes 表）。zam 侧 planner 17 项。
- 验证：python3 -m unittest tests.test_r7_planner tests.test_r7_exec_guards
  tests.test_balance_exec_guard tests.test_balance_exec → 63 OK(1 既有 skip)；
  全量 discover 881 OK（skip=7、xfail=1 既有）；zam test 150/150；zam check / zam build OK；
  bash -n scripts/*.sh OK。分支已推送 origin/feat/r7-smart-reclaim-engine，由 coordinator
  统一集成；未建 PR、未合并。

## R5 / D2-B 局部 PSI 守卫 — Agent B 决策核与测试（dev/d2b-policy-tests，a1bd3790）

- Issue #33：`mr_pol_adaptive_review` 优先级改为 a 整机绝对停止
  STOP_PRESSURE（仅 psi_now>=psi_stop）> b refault > c low-yield >
  d STOP_LOCAL_UNAVAILABLE（新枚举 5，守卫启用但局部采样 -1 时
  fail-closed，不当 0、不用整机差值替代）> e 局部上升缩批（半批、
  batch_min 下限）> f CONTINUE；整机相对波动不再缩批任何批次。
- `struct mr_pol_adaptive_step` 末尾追加 `psi_local_round_start_centi` /
  `psi_local_now_centi`（-1=不可用）；`mr_pol_adapt_name` 新增
  "stop_local_unavailable"。
- 新增 tests/test_d2_local_psi_policy.py 17 项全绿；
  tests/test_d2_adaptive_policy.py 更新为 #33 语义（19 项全绿，含
  PENDING-INTEGRATION 注记：run 级用例暂留 pre-#33 执行器行为）；
  tests/test_d2_local_psi_cross.py 就绪（纯层场景表已跑，harness 驱动类
  PENDING-INTEGRATION 待 A 的 11 参 harness 合入）。
- 回归：test_balance_plan+test_balance_pulse 56 项 OK；zam check OK。
  zam test/build 在干净基线 c36aabf 即失败
  （mr_gui_install_key_bridge 链接错误，预存在、与本改动无关）。
- 分支已推送 origin/dev/d2b-policy-tests（a1bd3790c1fe746d4ddf2eb02893d2
  2318a86a47），不建 PR，由 coordinator 统一集成。

# SHORT_TERM

当前阶段的短期工作记录。

本项目的历史开发笔记不随功能变更进入仓库；与均衡清理相关的证据和结论见
`docs/PR_DRAFT_Q16_BALANCED_CLEAN.md`。

## 2026-12-12 D2 第二轮：内存清理核心策略对比实验（dev/d-reclaim-research）

- 实现 `scripts/mem_composition.py`（只读构成诊断：meminfo/vmstat/PSI/
  zram mm_stat//proc/swaps/cgroup memory.stat + 可回收性诊断
  `diagnose_reclaimability`，语义不可互换警告进入每份输出）+
  `tests/test_mem_composition.py` 20 项 fixture 单测。
- 策略 B（压力自适应批次）落地：`balance_reclaim.c` 新增
  `mr_bal_reclaim_run_adaptive`（批次 8→1 MiB 只缩不涨；PSI 上限/
  单步 refault 增量/单步产出率三信号停止，新 stop 名 refault、
  low_yield），`balance_policy.c` 新增纯决策核 `mr_pol_adaptive_review`。
  既有安全门语义零改动（test_balance_reclaim.py 15 项原样通过）。
  `tests/d2_adaptive_harness.c` + `tests/test_d2_adaptive_policy.py`
  16 项（含两层判定一致性测试）。
- 真机对比实验（自建 systemd-run --user scope + 自建负载，无 root，
  无全局操作）：`scripts/d2_reclaim_experiment.py` + `tests/d2_loadgen.c`
  /`d2_latprobe.c`/`d2_strategy_runner.c`（回收走真实出厂后端）。
  两轮原始数据在 worktree `artifacts/d2-full-run-{1,2}/`（gitignored）。
- 关键结果（run-2）：A 臂请求 256 MiB/接受 256 MiB/8 ms，B 臂 216/208 MiB/
  18 ms，两臂 anon 零移动（swappiness=0 承诺真机复核成立）；内核存在
  超收（请求 256 MiB 时清空整个 file LRU）；留存≈0（活跃 working set
  30 s 回填），A 臂 refault 比对照高约 106 MiB；前台延迟三臂无差。
  结论与 Q17 同向：忙机上对活跃 cache 回收净收益≤0；产品建议 A 为主
  路径、B 的三信号作执行期守卫。详见
  `docs/D2_RECLAIM_STRATEGY_AND_DATA_MODEL.md`。
- 验证：unittest discover 708 OK（skip=6, xfail=1 既有）；bash -n 20 文件
  OK；zam check OK / zam test 118 passed / zam build OK（fresh
  ZAMAK_CACHE_DIR）。/tmp tmpfs 满，编译临时目录用 TMPDIR 重定向（未动
  其他 agent 的 /tmp 文件）。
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
  progress/GUI-CHAIN-AUTOMATION-BLOCKED-20261108.md。（q16_full4.png 仅保留在 feat 分支历史，不进 main）。
- 验证：zam check OK、zam test 118/0、python 672 OK、bash -n 全过、
  PR checks 8/8 pass（X11 lane 首跑 10s 关闭超时为偶发，重跑 pass）。
  f963b2f 触发的 CI 中 X11 lane 又红一次：apt update 对 packages.microsoft.com
  403（外部源网络问题，run 48761543870 日志 classification=repository/network
  connection failure），重跑 failed jobs 后全绿，与代码无关。
  PR #7 状态 MERGEABLE/CLEAN，等待 ChatGPT/用户决定合并或关闭。
  2026-12-11 后续：8d82c04 的 CI 7/7 pass；补写了 PR #7 描述
  （此前 100+ commit 无 body，不满足可审查性），含 PASS/NOT PASS 边界、
  12 项简中 DECISION_REQUIRED 与复审重点；PR 仍 Draft，合并需用户批准。

- **第五轮（2026-12-13）Issue #33 D2-B 局部 PSI**：A（C 后端
  dev/d2b-cgroup-local-psi）+ B（策略核 dev/d2b-policy-tests）并行开工，
  契约由 coordinator 统一定义（新 stop 名 global_psi_absolute /
  local_psi_unavailable；psi_rise 改读 scope memory.pressure some avg10；
  缺失 fail-closed 零写入；事件遥测 16 槽）。C（合成 cgroup smoke）集成后
  派发。本轮允许完成开发/推送/Draft PR，禁止合并 main。

- **R7 Agent C（本轮）四类真实效果实验**：worktree feat/r7-reclaim-benchmarks
  （基线 99c3ccf + merge origin/feat/r7-memory-diagnostics 1496f2e）。
  新 scripts/r7_experiment.py（A 无操作对照/B 固定批次守卫/C 接受率动态
  批次/D 三档受压；复用 d2il 纯分析 + Agent A 解析器；d7-smoke-* cgroup
  纪律，零残留）+ tests/test_r7_experiment.py 32 项全绿 + 报告
  docs/R7-BENCHMARK-REPORT.md。真实实验全部完成（A 10 窗口/B 8 轮/
  C 8 轮/D 3×2，0 剔除）：B 有条件有效（5/8 轮守卫放行、+190 MiB 中位、
  3/8 轮 global_psi_absolute 正确拒写）；C 判定 effective（8/8 非零接受、
  +233.8 MiB）；B/C 量级 CI 跨零不可区分；30s 保持量两者均不超 A 噪声
  底线（±100–400 MiB 自然涨落）；D 中高档守卫全部正确拒绝、0 OOM。
  C 为 planner 的 CLI 等价物（等价性假设），planner 合入后须复测。
  验证：unittest discover OK、zam check/test 146 OK、zam build LINK OK。
- **R7 合并完成 + 真机复测完成（Owner 批准）**：PR #36/#37/#38/#39 全部 MERGED
  （合并前修两缺陷：d2b 车道 d2_adaptive_harness 链接行补 balance_policy.c；
  planner/smart-clean 测试 zam 缺失时 skip；P2C 车道更新为 clean 按钮→智能面板
  新契约 mock 源+Escape 关闭——flow_open 成死代码待清理）。main@c648a75 起
  978 OK、zam 179/0、build OK。真机复测（native batch_start=0 动态入口，
  scripts/r7_retest_native.py，8 交织配对自建 cgroup）：配对差中位 +37.2MiB
  CI[+7.9,+111.2] 不跨零=真机有效；但 5/8 非零接受、量级低于 C 模拟
  （根因：native 探测批=batch_min=32MiB 偏大，常落 no_cold_pages 整批拒；
  C 模拟 8MiB 小批起步）。探测批与 batch_min 解耦列为 R8 议题（coordinator-only
  native 契约变更，需 Owner 批准）。30s 保持仍不超噪声。docs/R7-RETEST-NATIVE.md。
- **第八轮启动（Agent Team 四线，2 并发槽）**：任务书来自 Owner（十节）：A 执行器
  六缺陷修复（probe 解耦/累计序/遥测 fail-closed/PSI 优先级/EAGAIN 三态/min-yield
  定标）、B 工作集突破（复用 crossproc/workingset 链路，MADV_PAGEOUT 端到端，
  ZRAM 账本）、C 定标实验（4/8/16/32MiB 探测筛选）、D GUI 闭环（死代码清理+高级
  入口）。worktree：/tmp/mrl-r8-{adaptive,workset,calib,ui}，基线 fb4d63e。
  杂项判定：docs/index.html=zam API 文档产物、nb.log=误目录残渣，均保留不提交。
  A 拥有 native/balance_* 修改权（本轮特例）；C 不得碰 native；先 A+B。
- **R8 Agent D（本轮，feat/r8-clean-ui-finalization @ d8d3f4a）GUI 与一键清理闭环**：
  worktree /tmp/mrl-r8-ui，merge origin/main(583f1b5)+B(40cf72e)+A(67c0fc0) 零冲突。
  ①智能面板停止原因映射补 R8 执行器枚举（measurement_unavailable/eagain 三态，
  未知名兜底"未知停止原因"），planner 拒因（plenty_available/no_eligible_scope）
  给独立文案；②智能面板新增确认页（复用 flow_refresh_risk 风险证据读，同 gate）
  与执行页取消按钮（当前批完成即停，stop=cancelled）；③高级工作集入口（终态页
  第 11 行，默认隐藏在 Details 行下）：范围/风险（回切延迟、ZRAM 占用）/授权
  （pkexec+Polkit）标注页，链路就绪时移交既有 xproc picker+choose_xproc_mode(2)，
  默认构建如实显示"此构建未启用"不灰死（CI_SMART_ADV 标记）；④wsbr 结果页
  四数分列：requested(helper 回读)/advised/accepted/settled MemAvailable，禁合并；
  ⑤死代码清理（逐个调用链核实，零调用者）：flow_open/flow_advance_to_scope/
  flow_execute/draw_flow_panel/flow_view/flow_step 字段/hit+activate flow 分支/
  ui_geometry flow_primary_rect/flow_close_rect；flow_refresh_risk、flow_row_y、
  flow_advanced_rect 保留（智能面板引用）。⑥p2c 车道新增高级入口块；修 p3d 既有
  缺陷：语言持久化现发 CI_LOCALE source=IDC_LANGUAGE_123（此前仅 reset 路径发，
  车道期望已存在）。
  验证：tests.test_smart_clean_ui 33/33 OK；unittest discover 1010 OK(skip6,xfail1)；
  zam check OK、zam test 179/0；zam-build OK；p2c-settings-xvfb PASS（wmctrl 1.07-7
  用户级真包装入 ~/.local/opt/wmctrl 后本机完整跑通，含新 ADV 块）；p3d 修 locale
  标记后仍 FAIL 于 CI_SETTINGS_KEY name=Shift+Tab focus=100——本机 ISO_Left_Tab
  到达 settings key 处理时 name 为空（p3d-client.log 行 697），fb4d63e 上代码路径
  与 HEAD 相同=既有环境性失败，修它需动 native 键名映射（D 无所有权），报协调者；
  m1-opt-in-candidate profile 构建一次：gate 反汇编 4/4 PASS
  （mr_workingset_gui_enabled=1），GUI 76430044…、helper fcea4995…。
  未决：wsbr 四列结果页真实截图需候选构建+真机 Polkit（本环境无法诚实获得，
  依赖 CI/实机验收）；探测接受率尚未过桥（A 侧），智能面板暂无 probe 展示位。
