# 中期记忆 / Roadmap State

## 2026-12-30 R22：R19 遗留收口与发布准备（Issue #79，基线 PR #78 merge `a9b5b28`）

- R19-C 已切换为当前真实主机受控模式：`--preflight` 输出 `blocked=false`、`reasons=[]`、`execution_environment=real_host`，`--dry-run` 通过；真实受控测量按 `docs/R19-C-EFFECT-EXPERIMENT.md` 推进，未触碰宿主 Swap/ZRAM/PAGEOUT/drop_caches。
- R19-A 收口：`pc_finish_v2` 要求 `accepted_bytes > 0` 且 scope 实测观测 > 0 才报 OK；零实测减少保持 PARTIAL（execution accepted 与 measured reduction 分离）；file 写入成功但 `memory.current` 不可读时最终归类 `telemetry_missing`（不伪装为 0），补 fixture 覆盖。
- R19-B 收口：`no_progress` 纳入 `stop_early`，两 scope 零进展 fixture 断言 stop=no_progress、status=PARTIAL；`pc_finish_v2` 不把中止轮报告为 OK。
- R19-C 收口：`analyze` 新增 `evaluate_control_host_io()`，Control 自身 host refault/swap 速率超限时标记 `control_host_io_violation` 并使 block invalid（从收益统计排除），但 treatment 自身可检查的安全限值（绝对 PSI/延迟/错误等）仍独立评估并进入整体 FAIL；补分析测试并同步协议文档。
- 文档：新增 `docs/R22-RELEASE-READINESS.md`（PR #56-#63 堆叠盘点、产物/release notes 状态、发布前检查清单、Owner 决策项）；`docs/PRODUCT-STATUS.md` 统一旧 R8 能力表与 R18-R21 用户委托 per-scope cgroup `memory.reclaim` 口径；`docs/RELEASE-READY.md` 加历史注记；更新 `UNRELEASED.{en,zh-CN}.md`、`docs/R20-ANON-ZRAM.md`。
- 验证：定向 144 tests OK（R19 会计/fixture/引擎/归因/R19-C 分析、R20/R21、R18、发布打包、publication hygiene）；`test_smart_clean_ui` 47 OK（含 `zam test` 202 passed）；`zam check`/`zam test`（202 passed）/`zam build` OK（产物 `16737994e4240fe0123817bdb04c3eeae8dfdf81adc5f3464938e0d6431f00af`）；`verify_project.py` PASS；shell syntax、`git diff --check` OK；最终 head 全量测试/CI 结果见 PR/Issue #79。
- R19-C/R20 真实主机受控测量按 `docs/R19-C-EFFECT-EXPERIMENT.md` 与 R20 安全门推进；未合并 PR #63 或历史堆叠 PR，未创建版本号/tag/Release/安装包；未修改 PR #63。

## 2026-12-30 R21：anon/ZRAM 产品化收尾（Issue #77，基线 PR #76 merge `8ce5cf5`）

- 默认策略改为显式 opt-in：`mr_pc_begin()` 对 `allow_anon < 0` 解析为 0，Quick 始终强制 0；CLI 默认关闭、新增 `--allow-anon`（与 `--no-anon` 互斥，冲突 exit 2）；GUI Smart/Deep 确认页明确 opt-in 文案，由 `product_begin_round()` 在确认路径显式启用，Quick/自动保持 file-only。
- 审计/停止语义：CLI 报告/JSON/文本增加 `anon_policy=opt_in`、`allow_anon` 与可读 `stop_reason`（覆盖 `refault_high`/`refault_unknown`/`no_anon`/`telemetry_missing` 等）；未知遥测继续 -1/失败关闭，冻结 ABI 不变。
- 只读预检：新增 `scripts/check-anon-preflight.sh`（fake root 可测，检查 cgroup v2、Swap、ZRAM 健康/空间并输出 `anon_runtime_ready`，缺失/未知 fail-closed，不写系统）；`scripts/install-arch.sh` production-release preflight 摘要增加 `anon_policy=opt_in anon_default=off anon_runtime_ready=...`，不改变安装 gate/不执行安装。
- 文档/测试：新增 `docs/R21-PRODUCTIZATION.md`、`docs/release-notes/UNRELEASED.{en,zh-CN}.md` 草案（未发布），更新 `docs/PRODUCT-STATUS.md`、`docs/R20-ANON-ZRAM.md` 注记；新增 `tests/test_r21_productization.py` 并扩展 R20 产品 fixture 默认 opt-in 测试与 R11 安装预检断言。
- Review Round 1 修复：Deep 菜单/F10 两步确认 worker 显式 opt-in；CLI 有效策略归一化（Quick 强制关闭）；preflight 校验 mm_stat/io_stat 字段、压缩比、256 MiB reserve 与至少 16 MiB 可用空间，畸形/满池 fail-closed。
- 验证：R21 15 OK、R20 26 OK、R11 11 OK、policy bridge 13 OK、R19/R13/R12/R19b/发布打包/publication hygiene 全 OK；`test_smart_clean_ui` 47 OK；`zam check/test/build` OK（`zam test` 202 passed，最终 head 构建产物 `58e3b388caaf2e6598c4c29923be2f38809bf04cf72c2b968b2d71b507dba6b1`）；`verify_project.py` PASS；shell syntax/diff check OK；最终 head `1eb1f66` 全量 Python 测试 1579 tests OK（skipped=6、expected failures=1、880.127s），PR #78 已合并（merge commit `a9b5b2838f6446897aed340c636e26c6824c2143`），Issue #77 已关闭。
- R19-C（Issue #69）与 R20 真实 anon/ZRAM 效果测量按当前真实主机受控入口推进；未取得原始数据前不宣称净收益，不操作宿主机 Swap/ZRAM/PAGEOUT/drop_caches，不修改 PR #63。

## 2026-12-30 R20：anon/ZRAM fail-closed 路径与收尾（PR #74 已合并；Issue #75 收尾）

- R20（Issue #73）已合并到 `feat/r18-product-completeness`：PR #74，head `28aaeaa90ab620068a8cf6a3c176c9afcb5d761a`，merge commit `c668e9bcb41ed3ab17be2f97bcfa1954400d9190`；Issue #73 已评论并关闭。实现包含近期 `workingset_refault_anon` 250ms 窗口、unknown/重置 fail-closed、ZRAM/磁盘 Swap/PSI/Swap I/O 守卫、候选与结果审计字段，以及 R20 文档/测试。
- R20 合并前验证：定向 86 tests OK；全量 1559 tests OK（skipped=6、expected failures=1、589.609s）；publication hygiene 3 OK；`verify_project.py` PASS；`zam check/test/build` OK（`zam test` 202 passed，build 产物 `a1a444a8dc0a8b473873187d5e73a6bc52759be025baa4cdc4f0cf3073c5562c`）；`git diff --check` OK；远端 CI 6 success/1 skipped/0 failure。
- R20 收尾 Issue #75（分支 `fix/issue-75-r20-handoff`，PR #76）：把 `refault_high`/`refault_unknown` 纳入结果归因拒绝分类，产品 finished-result 对 `refault_high` 归类 `refused`、对 `refault_unknown` 归类 `telemetry_missing`，并在 CLI/GUI 中英文停止原因中显式覆盖；合法空 anon scope（`inactive_anon=active_anon=anon_bytes=0`）归类 `no_anon` 而非 `telemetry_missing`；补齐纯评分、产品 fixture、归因和 UI 回归测试。定向验证 139 tests OK，`test_smart_clean_ui` 47 OK（含 `zam test` 202 passed），`zam check/test/build` OK，`verify_project.py` PASS，publication hygiene 3 OK。
- R19-C（Issue #69）与 R20 真实 anon/ZRAM 效果测量按当前真实主机受控入口推进；未取得原始数据前不宣称净收益，不操作宿主机 Swap/ZRAM、PAGEOUT 或 `/proc/sys/vm/drop_caches`。

## 2026-12-29 R19-C：真实主机受控效果实验协议与预检

- R19-C 协议、分析脚本、workload 与受保护运行入口已加入（Issue #69）：Control/Quick/Smart 至少 10 组配对、T0/T1/+30/+60/+300、对照校正 MemAvailable、PSI/refault/Swap I/O/延迟安全门；缺失/不完整观测归 INCONCLUSIVE/NOT_RUN，不宣称单次实验的持续收益。
- 2026-12-30 按 Owner 指示切换为当前真实主机受控模式：本地只读 meminfo/PSI/磁盘与用户委托 cgroup v2 `app.slice` 检查，`--preflight` 通过、`--dry-run` 通过；`--run` 需 `--owner-approved` 与安全门，`--pilot` 支持小规模验证；不得为 8–9 GiB used 目标扩大预算。

## 2026-12-29 R19-B.1：refault 窗口语义修复与 R19-C 真实主机验证

- R19-A.1（PR #66）与 R19-B（PR #67）已合入 `feat/r18-product-completeness`；Issue #68 修复提交 `a0070f8`（分支 `fix/issue-68-refault-window`）：候选评分改用 250ms 窗口近期 refault 增量，unknown/重置/scope 替换 fail-closed，`active_file<0` 归 telemetry_missing，溢出安全比例运算，JSON/CLI/GUI 候选审计显示窗口与 delta。
- 当前阶段推进 R19-C 真实主机受控验证：按 Issue #69 使用有界 workload scope、显式预算与安全门，不在日常桌面宿主机强制制造 eligible，不以 8–9 GiB used 为目标。
更新时间：2026-11-07；当前真实状态以本节为准，后续各节均为有日期的历史快照。

## 2026-11-07 当前补充：R5 v4 syscall 实际发生但被驻留量限幅；结果界面修正

- 用户授权的自建临时目标操作通过 Polkit，身份/启动时间/UID/scope/token 全部核验一致；唯一一次 `process_madvise(MADV_PAGEOUT)` 返回 0，`call_count=1`，但 helper 当时只观测到 64 KiB 私有驻留页，将 256 MiB 预算限幅为 65,536 bytes。进程 RSS 观察 `3640→3576 KiB`、Swap 不变；advised 字节不等于实际释放量。65,536 页数据检查通过，临时进程和 scope 正常清理。大额度效果仍未验证。
- 再次观察到用户等待 Polkit 时目标页快速换出；helper 依据 live pagemap 正确限幅。未重试，也未操作日常进程、Swap/ZRAM 或 M0。
- `src/main.zm` 的 PAGEOUT 结果标题已改为“内核已接受 helper 实际选定的请求”，避免让人误读为用户预算全额执行。Python/C、Shell、Zamak 0.2.0 与生产 M0+M1 profile 构建通过。更新后的协议 v4 GUI 候选仍仅在本地 AI 输出目录，尚未安装。

## 2026-11-06 当前补充：R5 已安装；真实大额度回收尚未实机验收

- 本地实现提交 `d6f74897fdd30f2a218512176f8ab81af6460e89`，Tree `ade839414e0f2ffc5f1cea7cbd82981ff7c9223c`，基于 `8b251faa81efe613f34d91ce433a52e0878a3bff`。UI 可选 256 MiB、512 MiB 或 1 GiB 每次请求上限；PAGEOUT 按实时 RSS 与 helper 可选映射重新限幅，exact app-scope 模式按 cgroup v2 `anon + file` charge 限幅并向唯一 scope 的 `memory.reclaim` 写入一次。额度是请求上限，不是释放量承诺。
- 安全边界：helper 固定协议 v3、固定操作枚举和目标身份；cgroup 路径由目标重新导出并以目录 FD/`O_NOFOLLOW` 遍历；子 cgroup、成员不一致、超出 scope、身份或快照改变均失败关闭；没有拆分请求或自动重试。PAGEOUT 与 app-scope 权限检查分开。GUI 保留操作影响警告和非因果归属的前后测量。
- 本地证据：治理 34 PASS；Python/C 233 PASS + 1 路径限制 SKIP；Shell syntax PASS；Zamak 0.2.0 check/test/build PASS（82 tests）；Arch helper/native build、生产 no-test-hook GUI build、Xvfb 模拟预算和 app-scope 状态 PASS。生产 GUI 正常模式在私有 Xvfb 启动并经 GTK Close 正常退出 0，GTK/GDK warnings 0。安装前只读 preflight 通过。
- 候选包和 SHA-256 见 `SHORT_TERM.md` 的 R5 当前条目；测试日志/截图位于用户 AI 输出目录对应的 `MemReduct-R5-2026-11-06/` 子目录。原 worktree `artifacts/` 保留。
- **安装状态：**获批后通过一次 `pkexec` 只替换 `/usr/bin/memreduct-zamak` 与 `/usr/libexec/memreduct-zamak-crossproc-helper`。新 SHA 分别为 `a23cbb24ca0037fed4232a2db6eada1ec58844304a7fb5e01027c10abe12dacf` 与 `6762ab9c7c5a6d5a648485a60d465caaa93fa0c65363aa30c8d76c78fe94ab83`，均 `root:root 0755`。M0 helper 与两份 Polkit policy SHA 未变，Crossproc action 可见且 helper protocol marker 为 v3。旧 GUI/helper 已备份；精确安装和回滚脚本及备份路径见 `SHORT_TERM.md` 顶部。
- **仍未验收：**安装后没有启动 GUI 或发起 Crossproc Polkit/helper，也没有执行 PAGEOUT、`memory.reclaim`、M0 页缓存清理或 Swap/ZRAM。真实 Hyprland 流程、实际几百 MiB/1 GiB 回收、RSS/scope/MemAvailable 观察和日常应用响应均未验证。不能宣称已证明实际释放 256 MiB–1 GiB；Windows 整页 1:1 仍 NOT PASS。

## 2026-11-05 当前补充：生产桥接隔离与 M0+M1 本机候选包

- 本地代码 HEAD `fe5ba4a16d2a2070c60dba11eed868337f15d57f`，Tree `84b01a1aec5170b6ae0a6cf5866ab0c028e2da5e`，父 `b3bc3f5d6200197fe1deb6c48d504bb619a1648e`。生产 GUI bridge 与 CI bridge 分离，安装预检按唯一 profile marker 和两个 gate 拒绝错误 profile。
- M0+M1 候选 GUI SHA `2a3a15584918f3298049a4b705bc8de0d558a455d38a788ca47689c756d9469d`，静态门禁、normal-mode Xvfb 主窗启动/GTK Close 及独立 CI fixture 模拟通过。该证据不包括生产 live picker、Polkit 或真实回收。
- 本机已安装 Crossproc helper 与候选 SHA 不同；候选包含重新构建的 helper/policy、只读安装预检和本机原文件/缺失路径快照。安装/回退未执行，系统文件保持不变。
- 治理 34、Python/C 206 PASS + 1 路径限制 SKIP、20 Shell、Zamak check/test 81/build 均通过。没有推送、Polkit/helper、内存 syscall、页缓存或 Swap/ZRAM 操作。日常 M1.3 清理仍未完成验收，Windows 3.5.2 整页像素 1:1 仍 NOT PASS。

## 2026-11-05 当前补充：M1.3 目标绑定修复及 M0+M1 候选

- 所有者报告此前一轮 `MADV_PAGEOUT` 虽被内核接受 16 MiB 建议，但实际 PID 与该次一次性授权的 PID 不一致。该结果属于目标完整性失败，不能作为日常应用清理通过证据；本地没有重放该操作。
- 基础目标快照绑定位于父提交 `425d87df41364d73627bccd8dac8c1db707da8c4`；本轮新增预算/输入改动提交 `247b51465a9a067b269d595741cfa5cd29ff2ca6`（Tree `54be50458f111cfd5df55355367dab0d33d3def9`）。整合代码把候选快照绑定至 PID、start_time、UID、comm/exe/cmdline/cgroup 指纹和已复核映射摘要；授权前与特权 helper 内再验证，目标失效时拒绝，不切换至同名进程。预算为单次 16/32/64 MiB（默认 16 MiB，helper 64 MiB 硬上限），不保存、不重试，实际建议范围还受复核映射限制。
- 本地 `m0+m1-candidate` 有两个真实生产 gate 且移除了测试 hooks，M0 页缓存和 M1 跨进程路径都进入候选构建。安装模式与只读 preflight 已有源码；preflight 通过，但本轮未安装候选、未执行卸载/回滚验证。
- 主机只读核验发现 page-cache helper 与两份策略匹配候选 SHA，两个 Polkit action 可见；已安装 Crossproc helper 为 root:root 0755，但 SHA 与候选不符。当前候选不得直接连接该旧 helper；先取得精确更新授权并更新/验证 Crossproc helper，且保留 M0 文件。
- Xvfb GUI 测试覆盖鼠标/键盘预算选择、取消及 mock 部分结果，零 helper/零 syscall；此前 Wayland 选择/风险/取消证据属于较旧构建，不能算本修复的 Wayland 端到端验收。当前构建的 Hyprland 输入和身份匹配真实日常回收仍未验收。
- 本轮治理 34 PASS、Python/C 203 项中 202 PASS/1 环境路径限制 skip、Shell 语法 PASS；M0+M1 二进制与 helper 的 SHA、Zamak 日志及截图记录在 `memory/SHORT_TERM.md`。Windows 3.5.2 整页 1:1 仍 NOT PASS。没有远端写入、Polkit 请求、真实清理、Swap/ZRAM 操作。

## 历史快照（2026-11-04 — M1.3 生产 Wayland 选择/取消通过，日常回收仍未授权）

- 在所有者批准的本机 Hyprland 测试中，隔离 XDG profile 的空白 Pinta 进程 PID `1874718`（UID 四元组 1000，start_time `41781042`，exe `/usr/share/dotnet/dotnet`，用户 `app-pinta-m13-test-r2.scope`）通过未启用 `MEMREDUCT_CI`/`MEMREDUCT_TEST` 的生产 M0+M1 候选进入真实候选列表，index 22/32。GUI 显示其身份、790 个私有 region 及映射长度估计，并成功打开 PAGEOUT 风险页。
- 点击 Cancel 后界面明确显示请求未开始，requested/advised bytes、regions、helper calls 均为 0；没有 Polkit、helper、`process_madvise` 或其他进程操作。Mem Reduct 测试窗正常退出 0；Pinta 的精确临时 scope 随后停止且进程退出。证据、PNG 与哈希清单见 `memory/SHORT_TERM.md` 最新条目所列 `continuation-2026-11-04-02/m0-m1-candidate/real-wayland/`。
- 修复 `MR_CAND_SKIP_LIMIT` 未记录 32-row list ceiling 的诊断缺口；不改变候选资格或 helper 安全规则。M1.3 的目标选择/风险/取消可在真实 Wayland 使用，**实际日常应用回收仍未执行，须针对具体目标另行授权**。全页 Windows v3.5.2 1:1 仍 NOT PASS；PR 未推送/改动。

## 2026-11-03 当前补充：M1.2 实测成功；M1.3 模拟 GUI 与只读实时扫描通过，日常进程回收未完成

- M1.2 的真实受控测试结果来自所有者发布的 [Issue #12 验收记录](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/issues/12#issuecomment-6599614790)：一次 authenticated `MADV_PAGEOUT`，对项目创建的 1 MiB 临时子进程映射，helper 报告 1 MiB advised，resident pages 256/256→0/256，目标存活且数据完整，临时资源已清理。此值不是净释放 RAM；单次授权已耗尽。此处不是本轮重跑或独立二进制审计。
- M1.3 本地实现位于 `feat/issue-12-m1-3-manual-reclaim`：UI/候选枚举基础提交 `3bd2a7f1b3bcb975bac3d31302fc146e61475bee`，模拟结果诚实标注修正 `e32c2ba3b802a6b90c696a2af127d04a5fcf033e`，GTK titlebar 生命周期修正 `74574a93c4059946ddc446e7787efa0a8a0e9adc`。
- 隔离 Xvfb GUI 用固定候选夹具通过鼠标/键盘选择、确认取消、模拟授权/helper 部分结果、关闭与退出；`call_count=0`、没有进程列表扫描、syscall 或系统写入。另以临时非 root harness 对真实 `/proc` 做只读扫描：512 项 scanned、32 项 bounded candidates，opt-in helper preflight 返回 ready。随后在 Xvfb 中运行既有 opt-in GUI 候选（SHA `c8777d78f86899e27f338a7df0c750a6d6d9a5173a33080a5270a4d23bf53bb3`，`MEMREDUCT_CI=1`、live scan 非 simulation）：32 项 live picker 打开、选中一行后 Escape 取消，退出正常且无 GTK warning；没有确认目标、启动 helper/Polkit 或 syscall。以上分开验证 fixture UI、live scanner/preflight 和 live rows selection/cancel；仍不验证真实 Hyprland 或真实日常应用回收。
- Python 190 passed / 1 个既有超长路径 skip；Zamak 0.2.0 check、80/80 tests、build；治理 34 项、Shell 20 项、默认 GUI 与 cross-process opt-in GUI 构建均通过。两个运行构建和 Xvfb evidence SHA/日志见 `memory/SHORT_TERM.md` 指向的 AI 产出目录。
- 同次 Xvfb 日志仍观测到主 Canvas `327×359`，对照当前 provisional `337×369` 请求少 `10×10`；本轮未修此几何差异，也不据此声称视觉/1:1 通过。
- 默认 GUI 的跨进程与页缓存特权 gate 仍关闭；本地 opt-in 候选仅启用跨进程 gate，页缓存 gate 关闭。没有运行 Polkit、helper 或真实日常目标。实际目标测试仍须针对具体目标另行授权；M1.3 未完成，ADR-0007 仍 PROPOSED。Windows 整页 1:1 仍 NOT PASS；无远端 push/PR 修改。
- M1.2 orchestration `SystemExit(0)` 误报的脚本源码没有在本工作树或检查的 `p3c-integrate` 工作树中找到。没有对不相关的未提交 runner 代码作猜测性修改。

## 2026-11-02 当前补充：Issue #12 M1.1 凭据与进程保护复审修正

- 本地隔离分支 `feat/issue-12-crossproc-helper`，代码提交 `8f236dcd77325c171ff2e76771e1f948710d4ce6`（Tree `ba31f0fc6910284fb3ffdb897bc7fc75f7353b36`，父 `1c4565f6e5f4808fe4f2cf376b0508ac93dcc416`）。pkexec root-target 凭据模型按 `ruid=0/euid=0` 验证；仍要求有效 `CAP_SYS_NICE`。`PKEXEC_UID` 仅作为请求者声明，helper 另从目标 `/proc/<pid>/status` 核验 UID 四元组并要求与声明一致；同时核验完整 exe、cgroup、PID/start_time、pidfd 和祖先关系，身份不可验证或不属于该用户的受支持应用 scope 时拒绝。
- 候选枚举与 root helper 共用保护规则；安装脚本准备了源/已安装 policy 字节一致、专属 action ID、固定 `exec.path` 与 `pkaction` 识别检查。回归通过：治理 34 项、Python 186 项（1 项超长路径环境限制 skip）、Zamak 0.2.0 76/76、check/build、Arch 原生构建、Shell 语法与 diff 检查。
- **本地 M1.1 修改尚未推送；未安装 helper/Policy，未运行真实 pkexec 或 `process_madvise`。** 本机 `pkaction` 目前没有专属 action，符合未安装状态。安全复审后的安装仍是单独门槛；Issue #12 的一次性真实 MADV_PAGEOUT 授权不在本轮使用。

## 2026-10-31 当前补充：P3A 偏好持久化与清理模拟本地候选

- 本地集成分支 `codex/memred-parallel-integrator` 的代码提交为 `ba85775ecfe3b1be072e34eb2ee0f0304201eb76`（Tree `f4e84ef30525f377554be659a7cce3ea8c8795ad`，父 `d51cbf7b6572c7b386b1d77eb1cc418a015f432f`），尚未推送。偏好存储沿用已并入本地候选的 C 安全存储层；主窗现调用它实现 English/简中和亮/暗保存、启动恢复及事务式 Reset。正常模式 Xvfb 验证四种组合与重启恢复通过。当前默认值为 English + Light；ADR 产品默认仍需所有者确认。
- 仅 `MEMREDUCT_CI=1` 下连接固定测试授权器和测试 helper 的 Clean 模拟闭环；正常生产启动保持 Clean 禁用。没有触发 Polkit、root helper、`sync`、`drop_caches` 或系统写操作。
- 本地治理、安全、Zamak、shell 和生产 GUI/helper 构建回归通过；详细来源、输出目录及 SHA 见 `memory/SHORT_TERM.md` 最新条目。所有结论为本地候选，不代表 PR #7/远端 CI 已更新。
- 当前仍需处理的产品验收：实际 Hyprland 键鼠交互、Windows v3.5.2 整页 1:1 还原，以及经独立安全/产品批准后的 Polkit、安装边界和目标主机特权测试。P2C 的 12 项简中来源差异继续 `DECISION_REQUIRED`。

## 2026-10-31 当前补充：并行 P2C 产品代码候选

- 本地隔离集成树从 `db50fd15bc8254240f70c476c0aa5a3cab954a68` 并入 UI、清理核心、视觉三条代理工作线；Integrator 另负责 `src/main.zm` 与 CI/test 集成，代码合入点 `90a3acf348b1bfe13a4aa04ac15959d9ecb3044a`。代理提交分别为 UI `10b3c21e3bb120f185958e37f5de4b77968d637e`、核心 `bc3ce482dd2192e4fb2c780816678e03718ed9aa`、视觉 `6f8147f7f101e14a56cfbaae3a53252d2af1e888`，Integrator 代码提交 `d6394996828189c6cb30a896070cb64b8974da52`；随后 `1d74922437558c96b76b069aae4afe27ce333316` 增加可见的 mock 授权/helper 中间态反馈。实际并行代理为三条，没有第四名 CI Agent 同时开发；各合并和 follow-up 只作用于本地 `codex/memred-parallel-integrator`。
- UI 工作线修复 Reset 确认对话框键盘焦点；视觉线将 Tray ComboBox 关闭高度差从 1.5 px 降到 0.125 px（依据既有 Windows screenshot-backed 几何 artifact，未生成当前截图，也未声明整页 1:1）。
- 核心线增加固定 pagecache 异步桥状态枚举及 fake-pkexec 测试，只在临时普通文件上模拟 helper。Integrator 在主窗加入 CI 专用确认→mock 授权→mock helper 状态机、取消/忙碌/结果反馈和无因果归属的 MemAvailable 前后观察断言；仅测试环境打开，生产 Clean 按钮保持禁用且不调用桥。ADR-0005 仍 `PROPOSED`。
- UI 复核发现 Reset、Close 和确认框选项缺少 Space 激活，并且 GTK 小写 `space` 事件未处理；提交 `4e826f3619a1caef41775bafea8a62cb08f44946` 与 `1ba589b86d53fa0909febcce4871fb939d23c715` 补齐并新增回归测试。当前代码 HEAD `1ba589b86d53fa0909febcce4871fb939d23c715`，Tree `afa501db8b91f98908209ebeb33274afc627ac6c`。
- 最终代码验证 PASS：治理 34；C/Python 安全 15/15；Zamak 0.2.0 75/75、check/build；生产 GUI/helper build；Shell 语法；Canvas 探针源码未变且既有 12/12 artifact 可核对；`git diff --check`。最终 GUI SHA-256 `6a8c42745de6dbe081f445b74f1219c89443df0cce143a5b650fbb55e7e91886`，构建日志和二进制位于 AI 输出目录 `报告与研究/MemReduct-Parallel-Delivery-2026-10-31/integrator-final-1ba589b/`。
- 实际 Wayland 运行：以当前 `wayland-1` 会话、普通用户和 7 秒测试 timer 运行 exact-source GUI 两次，均正常退出 0、无 GTK warning/critical/error。一次为 Main，另一次同时打开 Settings/Appearance (IDD 103)，resource 136 checked preview 只读且无持久化/副作用。截图 337×369 和 558×335，hash 分别 `7b170ecd3b5e861be171253e5da2d8e481595ce410915e1ae207c250e90700e9`、`0dde7b2ee89174316ee9b61259abf45829623248cd4d6045cc3965e2d3005783`，在 `integrator-final-1ba589b/real-wayland/`。这验证启动/绘制/采样/定时关闭，不代表五页键鼠、主题语言配对或 1:1。
- 未运行：缺少 Xvfb/Openbox/Weston/PowerShell，故本地 GUI XTEST、Weston 生命周期、Windows DLU/截图/新比较未运行；没有新的 GitHub CI。PR #7 远端仍 HEAD `db05ecd8ca2d49130f21a86cb5f233d378e914ad`、Base main、OPEN/Draft；main `83dbf58fb039645f08e08bc89170adcdaa7997be`，没有 push/Ready/Merge。像素 1:1 NOT PASS，95/120 同源文字仍超 2 px，12 项中文来源差异 `DECISION_REQUIRED`。
- 集成后的 CI/测试工具单独审查未发现可安全复现的根因，未改代码；治理 34、Shell 12、diff check PASS。Xvfb/Openbox/Weston/PowerShell 缺失，GUI 与 Windows 自动实验仍 NOT RUN。
- 下一门槛：获得推送授权后以新 HEAD 运行全部 GitHub workflows；Xvfb 流程必须验证真实 Reset 与 CI mock Clean 事件，Windows runner 必须复验 MapDialogRect/DLU 与比较链路。生产清理还需独立产品/安全审批、安装/卸载方案、真实 Polkit 生命周期审查和单独授权的目标主机验收。

## 历史快照（2026-10-31 — P2C-R8 三项 CI 阻塞本地修复）

- PR #7 远端仍 OPEN / Draft、Base `main@83dbf58fb039645f08e08bc89170adcdaa7997be`、Head `db05ecd8ca2d49130f21a86cb5f233d378e914ad`；没有推送或新 HEAD Actions。隔离工作树本地代码提交 `bbe588ccd24bef7828dda34066f0743b24caf350`、Tree `61dea19a945f59f9a207bf568c731ce2877b76c5`、父 `b2827621a1045ba1ebcd81e84cd81f7fc41c7c2a`。
- P2B 将基于秒数的故障注入改为仅 CI 可用的 0600 一次性私有触发文件；在故障前验证真实采样与渲染后截图，再触发并验证错误、旧值失效、不可用重绘、前后像素变化和无成功重采样。测试状态在受控故障后锁存至进程退出。
- P2C resource 136 修正为验证 Appearance 初始状态和资源 ID；导航事件测试先离开再返回，并断言原勾选状态保留。Checkbox 136 增加 hover/down/up、Tab/Space 状态截图、控件局部差异和无副作用断言。
- Windows `MapDialogRect` 现使用独立 C# helper 复现外部 HWND 调用；另在受控 `CreateDialogIndirectParamW` 对话框上按实际页字体脸名、8pt 资源字号验证 RECT/PID/类/DPI/映射，并与 52 字母 GDI 宽度及原版页面实测像素矩形交叉核对。PowerShell/Windows API 未在本机执行，外部 HWND 的 `0xC0000005` 根因仍等待 Windows Runner 证据；DLU 错误未降为 SKIP。
- 本机 PASS：治理 34 项、安全 14 项、Shell 12 项、Zamak 0.2.0 check/test/build（69/69）、production GUI/helper build、Arch build、工作流 YAML 解析及 `git diff --check`。Xvfb、Weston、PowerShell 不可用，实际 XTEST、Windows DLU 和新截图比较未运行。
- 活动 PR #6 审计工作树未触碰。原有未跟踪 `artifacts/` 保留（21 个文件清单摘要 SHA-256 `d906a5f4606cb83a1cb3eb6f4b1ab79adfaed6ceab78805610fba5d65984e6b5`）。像素 1:1 仍 NOT PASS；无特权清理、Polkit、Swap/ZRAM、活动 Hyprland 输入均未执行。

## 历史快照（2026-10-30；PR #7 db05ecd 新 HEAD 的 CI 状态）

- PR #7 OPEN / Draft、Base `main@83dbf58fb039645f08e08bc89170adcdaa7997be`、Head `db05ecd8ca2d49130f21a86cb5f233d378e914ad`；新 HEAD `mergeable=true`，未合并、未改 Base/main。
- Build [41029656984](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/41029656984) PASS；P2A [41029657044](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/41029657044) Xvfb/Weston PASS、探针 12/12；P2B [41029656992](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/41029656992) Weston PASS、Xvfb FAIL；P2C [41029656981](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/41029656981) Windows/Linux capture FAIL、visual compare SKIPPED。
- P2B 失败为过早的 15 秒采样注入与截图时序冲突；P2C Linux 的 resource 136 预览页面已在启动时选中，脚本错误等待重复导航事件；Windows Win32 校准调用 `MapDialogRect` 时访问冲突。当前本地候选 `b2827621a1045ba1ebcd81e84cd81f7fc41c7c2a`（父 db05、Tree `f404eb9aa74e6fc9d056d8a635836066d35c2fec`）仅修改三份 CI 脚本，尚未推送；Windows 假设需 hosted run 验证。
- 本地治理 34 项、安全测试 13/13、Zamak 68/68 与 build、两个修改 Shell 的语法、diff check 均 PASS。主机缺 Xvfb/Weston/PowerShell，故本地未执行实际 GUI/Windows 修复复验；无新 HEAD Actions。
- 视觉 1:1 仍 NOT PASS；Hyprland 键鼠、内存清理、Polkit、Swap/ZRAM 仍未验收。候选脚本提交需要独立复审与新的推送授权。

## 历史快照（2026-10-30；PR #7 Head faa3426）— R8 指定提交 CI 修复状态

- PR #7 远端 OPEN / Draft、Base main，HEAD faa3426a6b17f50b088c86ab56e7d7cae689af5e，main 83dbf58fb039645f08e08bc89170adcdaa7997be，未合并。指定 R8 提交已推送，main-base Build / P2A PASS，P2B Xvfb 与 P2C Linux/Windows 图形验证失败，详见 SHORT_TERM 和对应 Actions。
- 失败在 CI harness/Win32 采集胶水：P2B 旧日志正则未包含新 collapsed=false 字段；P2C xdotool 键名 Space 无效；PowerShell 传递 [ref] RECT 给 MapDialogRect 引发访问冲突。修复已本地提交 9b5895026ae1c48a301aaf285e3cffab8f17a446（父 FAA），未推送。远端仍 FAA，不能称修复后 CI 通过。
- 所有本地治理、安全、Shell、Zamak 68/68 与生产 GUI/helper 构建 PASS；本机无 Xvfb 和 PowerShell，故新 XTEST/Windows 采集仍待新 HEAD hosted runs。比较 Job skipped；整页像素 1:1 仍 NOT PASS；活动 Hyprland 输入、真实清理、Polkit、Swap/ZRAM 均未执行。

## 历史快照（2026-10-30；P2C-R8 指定提交推送前）— 控件源码候选

- R8 代码已形成未推送本地提交 `3c41879d7589472fd64b7f8563268d60bc0b99bb`（Tree `c0cdd138aa1633dc46893e11e13edb60a64338e7`，父 `307cd889d9878ec01cf72937f84f67ee8252f50f`）。PR #7 远端仍 OPEN / Draft、Base `main`、HEAD `019a7f1e0755570c2c3a0b1202a6c764540f14e2`；main `83dbf58fb039645f08e08bc89170adcdaa7997be`；没有远端写入或新 CI。
- `src/settings_resources.zm` 把固定 v3.5.2 `resource.rc` / `resource.h` / `main.c` / Manifest 的 ID、类、样式、DLU、只读初值和可用状态映射到生产设置 Canvas；GroupBox/AutoCheckbox/ComboBox 的绘制状态和输入逻辑在 `src/settings_ui.zm`，GTK 3 scroll bridge 在 `native/gui_window.c`。功能限制仍 fail-closed：语言为会话内切换，其余未实现设置 disabled；无持久化或真实清理。
- 本地治理 34、C/Python 13/13、Zamak 68/68、Shell 12/12、生产 GUI/helper build、Arch/native build、Canvas probe 12/12 均 PASS。电脑没有 Xvfb、Weston、Wine/winegcc/wrc，故 exact-source GUI screenshots/XTEST/Weston 和 Winelib A/B NOT RUN；未触碰活动 Hyprland，也没有本地新 GitHub CI。
- 历史单页 General 英文亮色截图的 GroupBox 修正前/后 full-page changed-pixel 是 `9.3388% / 7.6649%`；after 图 SHA 对应更早 `settings_ui.zm`，不含最终 ComboBox 箭头模板。该模板只有 Zamak 回归，不能称真实截图像素收敛。
- 字体未变更；同源 95/120 文本超 2 px，12 项简中来源差异仍 `DECISION_REQUIRED`。P2C 几何 184/184、其他 raster/navigation/tree/scroll 项为旧 checkpoint 历史结果；本轮未用新源图复验。全页 1:1 `NOT PASS`。Winelib 历史 R6 General 数值仅作背景，不构成 R8 同条件 A/B，也不能单独批准迁移。

## 2026-10-29 当前补充：Winelib 实测、前端修复与内存核心并行

- **Git 状态：**隔离分支 `codex/p2c-main-integration-r1`；本地代码提交 `640fb5df044475df827308388c3da5be25d4ffad`、Tree `f30cac1ce113016dfef58eca46417549253d2be2`、父 `f8bd6cc876b3cbb4623d6dbe6f5d4b94a348c05d`。文档提交 `84dcd46af45d0f30f7b64d25256054fefe569388`、Tree `f732194385b63a7faf2a142ab72bb45b8450d6c0`、父为上述代码 HEAD。跟踪文件无未提交修改；开始时已存在的未跟踪 `artifacts/` 目录保留且未暂存。远端 main `83dbf58fb039645f08e08bc89170adcdaa7997be`、PR #7 OPEN/Draft、Base main、Head `019a7f1e0755570c2c3a0b1202a6c764540f14e2` 未改，没有新 GitHub CI。
- **前端缺口：**设置页 `184/184` 矩形、最大分量 `1.5 px` 只验证位置外框；同源文本 `95/120` 仍超过 2 px。有效配对浅色页 changed-pixel `5.0741%–14.8853%`，深色 `5.4004%–12.6625%`，整页 1:1 NOT PASS。主窗 `337×369` 是 GTK 客户区候选；Hyprland 装饰外框尚未测量，Windows DLU 换算仍 provisional。简中 12 项资源差异保持 `DECISION_REQUIRED`。
- **第三方前端结论：**R6 已完成固定上游资源的 Winelib General 页小样，复用了 Win32 `.rc`/标准控件树；558×335 changed-pixel 为 English `13.2531%`、简中 `12.2725%`，GroupBox 约 `20.6%–21.7%`、按钮约 `37.3%–37.6%` 仍不同。英文 ascent/descent `11/2 px` 与 Windows GDI 垂直度量相同，但 CJK fallback、字形和控件栅格不同。因此 Winelib 是最值得继续做的原资源前端路线，不是已经实现 1:1 的生产迁移。Qt 6 Widgets + `QProxyStyle` 可作原生前端备选，但现有 POC 未通过整页像素指标；GTK CSS/Pango 不能替代 GDI。Windows 专有字体不得打包。
- **实际前端修复：**本地代码提交修复主窗切换主题/语言后已打开设置窗口不重绘的问题，并新增 Zamak 状态回归。内存核心独立并行：严格 `/proc/meminfo` 解析、Cached 与 SReclaimable 分离、固定 pagecache helper 与故障注入均在父提交；GUI 不调用 helper，真实清理/Polkit/Swap-ZRAM/root GUI/自动模式仍禁用，ADR-0005 为 PROPOSED。
- **本机验证：**治理 34 项、C/Python 12/12、Zamak 44/44、生产 GUI/helper 构建、Canvas 探针 12/12、Shell 语法及 `git diff --check` PASS。另以 `GDK_BACKEND=wayland` 在当前 Wayland/Hyprland 环境变量下限时启动当前本机产物：Main 与 English/Light General 设置窗捕获成功、7 秒正常退出、无 GTK warning/critical/error；没有 Hyprland IPC 或键鼠输入。Xvfb、Weston、Wine/winegcc/wrc 未安装，故隔离 GUI/Winelib 未重跑；本地候选没有 GitHub Actions 结果。
- **下一步：**在具备隔离 Wine/Winelib 与真实双语 Windows 基线的环境中，将上游五页、菜单、交互状态逐页编译/捕获；优先定位 GroupBox、按钮、字体 fallback 与 COMCTL v6。生产迁移需经过同页面、同文案、同状态、同 DPI 的五页复验和安全接口审查；内存核心可继续由独立 C ABI/固定枚举边界推进，无需等待前端定型。

## 2026-10-28 当前补充：第三方 UI 路线与内存核心并行

- PR #7 远端仍 OPEN / Draft、Base `main`、HEAD `019a7f1e0755570c2c3a0b1202a6c764540f14e2`；当前调查候选在本地 `codex/p2c-main-integration-r1`，未推送。`main` 和 PR 未修改。
- 不把几何通过称作 1:1：设置页 `184/184` 最大 `1.5 px` 只说明控件矩形；P2C 有效暗色 changed-pixel 仍 `5.4004%–12.6625%`。120 条同源设置文本中 25 条宽高差≤2 px、95 条>2 px；12 个简中来源差异待产品决策。主窗的 20.943604% 差异样本有状态/数据错配，非验收数据。
- Qt 6.12 离屏 `QWindowsStyle` 与 `QProxyStyle` 实测解析为 Liberation Sans，字体度量仍不同于 GDI；当前配对 POC 整页 changed-pixel English/简中为 `12.7155%/11.9740%`，GTK 对应图为 `12.0184%/10.6617%`，且控件状态不完全相同。ROI 统计显示 Qt 的 group box 局部有收益、导航与按钮没有；不足以批准迁移。下一步若继续 Qt，应完成相同状态、五页和菜单的独立 POC；若 1:1 是硬门槛，另行做 Wine/Winelib 单页可行性试验，不直接替换生产。
- 内存核心与 UI 同时推进：ADR-0005 保持 PROPOSED，helper 仅接受固定 `pagecache`，拒绝 metadata/all，固定生产目标并保留临时文件故障注入；尚无 GUI 接线、Polkit 验收或真实内核写入，不能称为可清理内存的产品能力。
- 当前本机生产构建及主项目 43/43、安全 11/11、Canvas 探针 12/12通过；治理 34 项、Shell 12/12 与 Arch build 通过。Xvfb/Openbox/Weston/Wine 缺失，本机隔离交互与 Winelib NOT RUN；用户活动 Hyprland 未连接/操作。所有现有 P2C CI 与 PR 远端证据仍只适用于已发布 PR HEAD。

## 当前阶段（2026-10-28；PR #7 main-base CI 已验收）

**集成状态。** `main@83dbf58fb039645f08e08bc89170adcdaa7997be`。PR #7 OPEN / Draft、未合并，Base=`main`，Head=`019a7f1e0755570c2c3a0b1202a6c764540f14e2`，Tree=`5cd9e6fe978570bc63fc626e5bccaccf5a43cc5f`；该双亲提交的父节点顺序为旧 PR #7 Head `b7ea31e6aea121b0b606866704f52ac0ddfe8be8`、main `83dbf58fb039645f08e08bc89170adcdaa7997be`。Base 更新没有改代码、main 或提交历史；PR 仍 Draft，未合并，GitHub 报 `mergeable=true`。

**main-base 验收。** 同一 PR Head 的四条新检查全部成功：[Build 40653975796](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/40653975796)、[P2A GUI 40653976301](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/40653976301)、[P2B production GUI 40653975764](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/40653975764)、[P2C Windows/Linux 40653975755](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/40653975755)。P2A Xvfb/Weston 和独立 Canvas 探针 12/12 PASS；P2B 生产 Xvfb/Weston 生命周期 PASS，设置页步骤按分支条件由 P2C 专用工作流覆盖；P2C 的 Windows 来源、Linux 生产截图、10 页视觉比较和字体候选实验 PASS。检查覆盖的 APT 安装退出码均为 0，必需 jobs 与 artifacts 已完成。

**视觉状态和边界。** P2C 当前证据为几何 184/184、控件栅格 36/36、导航 10/10、树线 102/102、滚动 2/2、深色语义配对 20/20；10 组页面较 P2C-2 均改善，但整页 1:1 仍 NOT PASS。12 项简中来源差异为 `DECISION_REQUIRED`。PR #7 的 8 条历史 Review threads 已逐条回复并 Resolved，当前 unresolved threads 为 0。详细差异数据见 [P2C 比较 artifact 12801450123](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/40653975755/artifacts/12801450123)。2026-10-28 的早期 Wayland 启动检查未取得窗口截图且未操作键鼠；当时记录的窗口尺寸放大假设已被下方 R2/R3 复验取代。托盘与部分清理窗口受限；实际内存清理、Polkit、Swap/ZRAM 和 root GUI 未验收。ADR-0004 仍 PROPOSED；本阶段不扩展至 P3A 实现。

**历史 R2/R3 Wayland 复验（2026-10-28，未推送，现由下方 R6 候选更新）。** 在 `codex/p2c-main-integration-r1@16eae08…` 上完成最终 GUI 构建，并在真实 Wayland 会话以普通用户短时启动；Main 与 General 两个窗口截图成功，退出码 0，无 GTK warning/critical。GTK 报告 scale factor 1，main client/Canvas `337×369` / `325×357`，settings client `558×335`。主机会话环境 `GDK_SCALE=2`，但以 `GDK_SCALE=1` 和 `2` 的独立进程试验均得到 GTK scale factor 1 和相同尺寸，故不能把用户所见“大窗口”归因为该变量；之前的翻倍推断已撤回。应用所有者截图没有 compositor 外框，完整可见外框仍未测量。该候选另修正快捷键文本宽度的 10/8 pt 不匹配；Zamak 主项目 37/37、Canvas probe 12/12、治理/安全/构建通过。Xvfb/Openbox/Weston 未安装，本机实际键鼠、Alt+F4、折叠点击与五页切换未验收，且未有对应 GitHub CI；截图只证明 Wayland 启动和绘制，不证明整页 1:1。详情与 PNG SHA 在 SHORT_TERM 与 P2B report 的 R2/R3 addendum。

**R6 当前本地候选（2026-10-28，未推送）。** 代码提交 `5101be104500e61a41d102747216c5ff407b7595`（Tree `36b5f2428a7663842d124b668101fc2dc17d5ac9`，parent `16eae08d95cd3f8ca19ccad205ae1cce3bcc4901`）关闭了首屏误显示 File 焦点框的缺陷，并保留 Tab/方向键/Enter 路径；详细源码、CI 调整及构建结果见该提交与 SHORT_TERM。R6 本地全套 Zamak 41/41、独立 Canvas 12/12、治理 33/33、安全 3/3、Shell 4/4、生产 GUI 构建通过。真实 Wayland 限时运行/捕获退出 0、scale factor 1、client `337×369`、Canvas `325×357`，无 GTK warning/critical。主窗同尺寸对照 20.943604% changed-pixel 仅为非语义等价参考（动态内存值、Linux 不支持的系统工作集、必须禁用的清理按钮、GDI/GTK 字体栅格不同）；整页 1:1 仍 NOT PASS。Xvfb/Openbox/Weston 当前未安装，因此本地 GUI 输入、五设置页现场切换和 Weston 未运行。该候选没有新 GitHub CI；远端 PR #7 仍 OPEN / Draft、Base main、HEAD `019a7f1e0755570c2c3a0b1202a6c764540f14e2`，main `83dbf58fb039645f08e08bc89170adcdaa7997be` 未修改，未推送、未 Ready、未合并。README、P2B 视觉报告、UI 交互矩阵和短/中期记忆已同步更新，仅在本地。

### 当前阶段表

| 阶段 | 状态 |
|---|---|
| P0/P1/P2A/P2B | PR #2/#4/#5/#6 已进入 main。 |
| P2C 设置页 | PR #7 OPEN / Draft，Base main；main-base 四条 CI PASS，等待独立复审；未 Ready、未合并。 |
| P3A 偏好持久化 | ADR-0004 为 PROPOSED；生产实现尚未开始。 |
| P3+ 清理、自动策略、Swap/ZRAM、发布 | 未验收，不在当前范围。 |

## 历史快照（2026-10-28；PR #7 集成提交推送与 Base 更新前）

**主线状态。** main@83dbf58fb039645f08e08bc89170adcdaa7997be 为 PR #9 的 Merge Commit，Tree a10f22817479a9e91052420f40921e8446fd3a24，双亲依序为 c0f616e5b0f3c7511cedcfe7d0b4536e8d54f0f2 与 de19d6aa7bb9eb7cf82fd253b6b6d4e4cff200aa；PR #9 仅合并两份项目记忆，合并后 Push Build 40642082611 SUCCESS。PR #2、#4、#5、#6、#9 已合并。PR #4 独立 Canvas 探针和 PR #6 生产 GUI 能力在 main 均须继续保留。

**P2C 集成状态。** PR #7 仍 OPEN/Draft，远端 head `b7ea31e6aea121b0b606866704f52ac0ddfe8be8`，base 分支 `feat/issue-3-p2b-main-window` 当前远端 HEAD 为 `483ac837cd51d3293baf6c3d8b72309dd02f2ff9`；该分支是 main 的祖先。PR API `base_sha=911a3d0b99b05f15bd0109dca475b0b5174e7888` 与 PR7 旧 head 的共同祖先一致，GitHub 仍报 `mergeable=false`。本地候选从旧 PR7 HEAD 合入 `main@83dbf58…`；原始 merge-tree Tree `73ab4bed3a3a9c0d09f0c4b63caf996a007ab030` / exit 1 标出 4 个内容冲突：P2B workflow 和三份记忆；test workflow 自动合并，APT 脚本两侧 blob 相同。候选净差异及本地验证见 SHORT_TERM；未推送或改 PR 状态；8 条历史 Review 线程保持 outdated/unresolved。

**阶段边界。** P2C-4R1 归档结论继续有效：几何 184/184、最大偏差 1.5 px、导航 10/10、树线 102/102、控件栅格 36/36；整页 Windows 3.5.2 / GTK 1:1 NOT PASS，真实 Wayland/Hyprland 输入 NOT RUN，托盘与部分清理窗口 BLOCKED，12 项原版简中资源差异 DECISION_REQUIRED。ADR-0004 仍 PROPOSED，不属于本轮实现范围；实际清理、Polkit、Swap/ZRAM 与 root GUI 仍未验收。

### 当前阶段表

| 阶段 | 状态 |
|---|---|
| P0/P1/P2A/P2B | PR #2/#4/#5/#6 已进入 main。 |
| P2C 设置页 | PR #7 保持 OPEN/Draft；本地三方集成候选已完成静态和构建验证，等待所有者复核后决定是否更新远端分支。 |
| P3A 偏好持久化 | ADR-0004 为 PROPOSED；无实现授权。 |
| P3+ 清理、自动策略、Swap/ZRAM、发布 | 未验收，不在本轮范围。 |

### 集成验收门槛

- 本地候选须通过治理、C/Python 安全、Shell、Zamak 0.2.0 check/test/build、Arch 构建（如环境可用）、独立 probe 与 git diff --check；每项按真实结果标记。
- 新的精确集成 HEAD 必须另跑 main-base Build、P2A GUI、P2B GUI 与 P2C Windows/Xvfb/compare Actions；旧 HEAD 的成功结果不能替代。
- 推送本地候选至 PR #7 分支前须先向用户提交 tree/commit、父节点、文件清单、冲突处理与测试结果，等待对远端写入的确认；不得强推。PR #7 保持 Draft，不自动改 Base、Ready 或合并。

## 历史快照（2026-10-28；PR #6 合并前的 main-base 验收）

### 当时的当前阶段

**P1 / P2A 基础已集成。** PR #2、#4、#5 均已合入 `main`; 当前 main 为 `b78785af233dbae7a80085fd7a9f45f30ae42711`。PR #4 的 12 项独立 Canvas 探针和隔离 Xvfb/Weston CI 已在 main。

**P2B 生产窗口仍在 Draft PR #6，尚未合入 main。** 本状态快照核验时，Base 为 `main@b78785af233dbae7a80085fd7a9f45f30ae42711`，Head `36d548d3dedcefffc37dceab13be887a1473187f`（父提交 `3b73868287c9ed13d3e8fc25f3b9d6fbe06cdc5a`）；GitHub 报告 `mergeable=true`。该 Head 的 main-base [Build 40632783618](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/40632783618)、[P2A GUI 40632783623](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/40632783623) 和 [P2B GUI 40632783657](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/40632783657) 均 PASS，build job 与两套 GUI 的 Xvfb/Weston jobs 均完成。**这些检查对应记忆修正前的 `36d548d…`；本次文档提交后的新 Head 必须独立复验，不能沿用这些 PASS。** 2026-10-28 的 ChatGPT Review 指出 `SHORT_TERM.md`、`MEDIUM_TERM.md` 顶部仍记录旧 Base 与“main-base CI 未运行”；本次修改将旧状态保留为带日期的历史快照，并回应两条状态评论。PR 仍 Draft，尚未合并。

**P2C 仍在 Draft PR #7。** Head `b7ea31e6aea121b0b606866704f52ac0ddfe8be8`，Base 分支指向 PR #6，独立集成冲突尚未解决；本轮未修改 #7。GitHub API 报告 `mergeable=false`，返回的 Base SHA 仍为旧 #6 Head `911a3d0b99b05f15bd0109dca475b0b5174e7888`，需后续核实状态刷新。P2C-4R1 几何 184/184 PASS、最大分量偏差 1.5 px，但整页 Windows 1:1 NOT PASS，真实 Wayland/Hyprland 输入 NOT RUN，托盘及清理确认/结果仍受限。

### 历史快照（2026-10-28；PR #6 Base 改为 main 前）

> 以下保留此前“尚未改 Base”的准确状态、旧 Base CI 证据和当时的冲突判断；仅描述该时点，当前状态以上方为准。

- PR #6 尚未改 Base；Base 为 `docs/issue-3-p2a-ui-spec`，Head 为双亲集成提交 `3b73868287c9ed13d3e8fc25f3b9d6fbe06cdc5a`。该时点只验证了旧 Base 上的 GUI/Build Push 与 PR CI，main-base PR CI 尚未运行。
- 当时 PR #7 以旧 PR #6 Head 为 Base，GitHub 报告 `mergeable=false/dirty`；相对前移后的 PR #6 的差异及冲突需重新核验。以上为历史判断，不作为当前冲突数量的结论。
- 该阶段旧 Base Head `3b738682…` 的 GUI Push/PR `40627628308` / `40627633632`、Build Push/PR `40627628264` / `40627633638` 均 SUCCESS；Xvfb/XTEST、Weston 生命周期、APT 诊断、主项目 13/13 与独立探针 12/12 通过。这些旧 Base/旧 Head 证据保留为历史结果，不替代 `36d548d…` 的 main-base 检查，也不替代本次文档提交的新 Head 检查。

### 已具备的代码

- Zamak 0.2.0 原型与生产 GUI 候选位于未合并的 #6/#7 分支；勿与 main 当前能力混写。
- `/proc/meminfo` 采样、内存策略原型及 C helper 仍受既有安全验收边界约束。
- main 上的独立探针只验证 GTK Canvas 交互和隔离生命周期，不代表生产 GUI 的功能或真实 Wayland 输入。

### 当前阻塞与边界

- PR #6 的四个文档冲突已在双亲集成提交中解决，净差异为 16 文件、零删除；PR #4 独立探针保留。PR #6 仍 OPEN/Draft、未合并。两条记忆状态 Review 由本次文档修改回应，推送后仍待 ChatGPT 独立复审；修改后的新 HEAD 必须另行完成 CI 验证。
- PR #7 仍以 PR #6 分支为 Base，存在独立集成冲突，且本轮没有修改授权。不能采用 #7 旧 Tree 覆盖当前基线；后续需独立核对祖先、三方合并、PR #4 探针与 P2B CI 保留情况，并重新跑 CI。
- Windows Mem Reduct 3.5.2 整页 1:1 像素一致性尚未通过；真实 Wayland/Hyprland 鼠标与键盘输入未验收。托盘与清理确认/结果受限；真实内存清理、Polkit、Swap/ZRAM 和 root GUI 均不属于已验收能力。
- 12 项简体中文来源差异仍为 `DECISION_REQUIRED`；不得通过规格合并批准具体译文。
- 未完成的内存清理、自动清理、Polkit、Swap/ZRAM、root GUI 与活动 Hyprland 操作继续禁止。

### 阶段表

| 阶段 | 交付 | 状态/依赖 |
|---|---|---|
| P0 | 正式文档、记忆、仓库、安全最小基线 | 已完成 |
| P1 | Zamak 0.2.0 编译与原生构建修复 | PR #2 已合入 main |
| P2A 测试 | 独立 GUI 探针及隔离 CI | PR #4 已合入 main；12/12 探针测试通过，限于探针边界 |
| P2A 规格 | Windows 3.5.2 源码规格与交互矩阵 | PR #5 已合入 main |
| P2B | 生产主窗口候选 | PR #6 OPEN / Draft；未计入 main |
| P2C | 五页设置 UI 与视觉校准 | PR #7 OPEN / Draft；1:1、真实 Wayland 输入及部分托盘/清理场景未验收 |
| P3A | 无特权语言/主题偏好持久化 | 设计稿待复审与批准；未开始实现 |
| P3+ | 清理/自动策略/ZRAM/发布 | 未开始；须按安全审查、测试和用户批准推进 |

### 决策与下一步

- 已有 ADR-0001 至 ADR-0003 继续有效；ADR-0004 持久化设计仍为 PROPOSED。
- PR #6 的 main-base CI 已在 `36d548d…` 通过；本轮仅修正两份状态记忆，推送后须确认新 Head 的三条 main-base workflow 全部完成，再交 ChatGPT 复审两条评论。PR #6 标记 Ready、合并，及处理 PR #7 均须另行明确授权；不得自动推进至 PR #7 或 P3A 生产实现。

## 历史快照：PR #6 P2B 阶段记忆（原记录日期 2026-10-25）

> 下列内容保留 PR #6 分支的当时状态与证据；其中 Draft/阻塞状态不代表当前 GitHub 状态。

## 当前阶段
**P1：Zamak 编译验收** — 本机 Zamak 0.2.0 check/test/build、Arch 原生构建、Hyprland GUI 基础验收及 Draft PR Actions 均通过。PR #2 仍 OPEN / Draft，等待 ChatGPT 复审和用户合并决定。

**P2A：源码规格与隔离 UI 测试** — 源码规格位于独立 Draft PR #5；CI 测试位于 PR #4。PR #5 R7 修正 head `d89d74fde433da1863b4de0223f974c824fb590e`，checks 2/2 PASS；R6 几何说明、最终 CI 证据与候选实现门槛已修正。PR #4 最终 head `1bca068d4efc27b04aa74a9111cd65cb5cd9bfd1` 的 GUI PR run `40192531809`、build PR run `40192531948` 均通过，push runs 分别为 `40192528601`、`40192528611`；保留原 9 项事件路由测试并新增 3 项探针测试，12/12 PASS。Windows 原生截图、真实 DLU→物理像素转换、Hyprland 输入和 2 px 对照仍 BLOCKED / NOT RUN。`IDD_MAIN=224×214 DLU` 是主窗模板；每个 `IDD_SETTINGS_* =260×168 DLU` 仅是设置子页模板，不是含导航和底部按钮的完整外框。

**P2B-1：生产主窗口候选** — 独立 Draft PR #6（base 为 PR #5 修正规格分支），代码 tested head `a6df90389a69fc9cad12272c2daa2f273c834385`。PR GUI run `40199653180`、build-and-test `40199653440` 和对应 push runs `40199649320` / `40199649284` 全通过。生产 Xvfb/XTEST 截图、菜单、双语、内存采样、close 与私有 Weston 生命周期已有证据；控件状态见 P2B-1 report。仍是集中参数化的未校准估算窗口，不是像素验收。

## 已具备的代码
- `src/main.zm`: Zamak Canvas 生产主窗口候选、四菜单、双语、禁用清理状态和真实 `/proc/meminfo` 定时采样；不等于完整功能集。
- `src/ui_geometry.zm`: 集中管理从官方 DLU 模板换算的候选尺寸参数，等待 Windows 字体/DPI 校准。
- `src/memory.zm`: `/proc/meminfo` 读取解析。
- `src/policy.zm`: 阈值与 30 分钟冷却原型。
- `native/async_privileged.c`: 异步 pkexec 调用桥。
- `native/memreduct_helper.c`: 三种特权缓存模式白名单。
- C 安全测试 3 项在本轮本机和 GitHub CI 均通过。

## 当前阻塞
- 等待 ChatGPT 复审 PR #6 的生产 UI、实际截图和诊断；所有 PR 均保持 Draft，不自动合并。
- Windows v3.5.2 原生截图、实测 DLU→像素换算、2 px 对照和 Hyprland 实际输入仍未完成；Weston 日志中的 GTK seat critical / SIGTERM cleanup BUG 保留为待解释诊断。
- 设置页、托盘、Polkit 授权端到端、安装/卸载、真实缓存清理、Swap/ZRAM 写入均未执行或实现。

## PR #7 P2C/P3A 分支历史归档（来源 head b7ea31e6；历史快照）

> 本节原样保留 PR #7 分支在本次 main 集成前的阶段状态和证据。其内部的 OPEN/Draft、base/head、阶段结论只描述记录日期，不覆盖上方当前状态。

更新时间：2026-10-27；仅已见到的证据，未经推测。

## P2C 阶段正式归档：P2C-4R1

PR #7 保持 OPEN / Draft；P2C-4R1 已复审基线 HEAD `556a727c100aad4af1a25c48c10513c4dd42c5c7`，base #6 `911a3d0b99b05f15bd0109dca475b0b5174e7888`。生产 UI checkpoint `6502342489e1e0a6dfc1877f826f89cab1ed0a9b`；图形采集/比较源码 checkpoint `37d07453d60c4d1046f5aad6577c9425c271180a`。P2C review 接受该阶段的证据范围，但整页 1:1 未通过、Wayland 输入未运行、tray/清理弹窗仍 blocked。

已复审基线 runs：P2C `40456081269` 3/3、P2B `40456081264` 2/2、PR build `40456081238`、push `40456075786` 均 PASS。随后文档回归 head `b1f2fd95333a26af1c3ea51e6fea4a245db640c9` 的 P2C `40461922846` 3/3、P2B `40461922577` 2/2、PR build `40461922736`、push `40461917796` 均 PASS，PR checks 7/7。新一轮 Windows/Linux/visual artifacts 为 `12714602648` / `12714528369` / `12714648221`，P2B X11/Weston 为 `12715275894` / `12714144687`；artifact digest 及源/PNG manifest 见 `docs/P2C-4_FONT_THEME_MENU_REPORT.md`。随后纯文档提交不改产品或测试代码。

四个隔离 Windows 3.5.2 进程实验 4/4 PASS；20/20 页面语义状态、4/4 Settings WM_CLOSE/reopen 通过，200/200 控件可见、196/200 启用。没有复现混合亮暗，旧错配图来源未知。几何 184/184（最大 1.5 px）、导航 10/10、树线 102/102、栅格 36/36 PASS；中间滚动 2/2 是 compare-only。有效深色配对 changed-pixel 为 English 5.9434%–12.6625%、简中 5.4004%–12.4014%；整页 1:1 `NOT PASS`。12 项中文来源差异为 `DECISION_REQUIRED`。

Weston 13 Headless/Pixman 客户端退出 0；Wayland 输入 `NOT RUN`。保留 GDK seat critical、无 `wl_seat` 与 compositor teardown BUG，根因未知。没有真实清理、Polkit、Swap/ZRAM、root GUI、Hyprland IPC 或主机桌面输入。

从生产 UI checkpoint 到图形源码 checkpoint 包括 `windows-native-baseline.ps1`、`compare_p2c_dark.py` 与 P2B/P2C workflow 变更；后续 head 增量仅为报告、矩阵和记忆。详见报告中的逐文件类别，不把非 UI 改动笼统写成纯文档。

## P3A-pre：无特权偏好持久化设计

只设计 English/简体中文与应用亮/暗主题持久化，默认建议 `zh-CN + light`。Zamak 0.2.0 `std/fs` 文档未提供安全原子写所需的 no-follow、mode、锁和 fsync 接口；ADR-0004 草案建议固定 XDG 路径、版本化 key/value 与窄 C 用户态存储桥接。尚未实现、不属于稳定产品决策。跟踪 Issue [#8](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/issues/8)；不含清理、Polkit、自动清理、Swap/ZRAM 或其他设置。

## PR 集成审计

`docs/PR_INTEGRATION_READINESS.md` 记录 #2/#4/#5/#6/#7 当前 SHA、CI、Review、文件边界、PR #4 能力保留方案和模拟合并结果。只读 merge-tree 检查发现 #4 与 #5/#6/#7 的 `memory/SESSION_LOG.md`、`memory/SHORT_TERM.md` 有真实 sibling 冲突，须保留双方历史。五个 PR 全部 OPEN/Draft，当前不执行合并或 base 修改。

2026-10-27 后续复核：PR #7 远端 HEAD 为 `663a9d3e627ccb2d9bcb884cd708f140006f58a5`，精确 HEAD checks 7/7 PASS。该快照的 P2B Weston 首次尝试超时、失败 artifact 保留；仅重跑失败 job 后生命周期 job 通过，超时根因未知。该更新不改变 P2C 归档结论或 P3A ADR 状态；P3A 仍待架构复审，不开始实现。
## P2C-4 前序 exact-head CI 复核（历史 snapshot）

PR #7 OPEN / Draft，base `911a3d0b99b05f15bd0109dca475b0b5174e7888`；完整截图/比较 evidence head `4f84fb9a9e247a5987a11cd435e5da4b05f78a53`。P2C run `40425954672` Windows 原版 + 生产 Xvfb/XTEST + 比较 3/3 PASS；P2B run `40425954460` 生产 Xvfb/XTEST + Weston Headless/Pixman 2/2 PASS；PR build `40425954317`、push build `40425944842` PASS，PR checks 7/7。Artifacts、digests、PNG/source SHA 与逐项指标见 `docs/P2C-4_FONT_THEME_MENU_REPORT.md`。生产 UI 源码 checkpoint `6502342489e1e0a6dfc1877f826f89cab1ed0a9b`；本轮未改生产字体、字号、控件绘制或视觉阈值。

184/184 resource geometry（最大 1.5 px）、nav 10/10、tree 102/102、raster 36/36、scroll 2/2 PASS；light changed-pixel 5.0741%–14.8853%，dark 5.9434%–73.2932%，整页 1:1 NOT PASS。深色图像是在 GTK `Adwaita:light` runner 上切换应用 Canvas palette 的结果，不代表 GTK 桌面原生暗色主题。132 行文字度量记录中，120 个同源项目有 9 项宽高差≤2 px、111 项仍有差异；12 项来源/语言差异仍 `DECISION_REQUIRED`。隔离 Liberation Sans 候选未进生产：English 64/66 改善、1 退化、1 不变；简中 12/54 改善、12 退化、30 不变。

本 head 的 APT update/install 均退出码 0：P2C Xvfb 101 MB / 13 秒，P2B Xvfb 101 MB / 7 秒，Weston 79.6 MB / 25 秒，Pillow 503 kB / 小于 1 秒。早前慢速下载的根因仍未确认。Weston 主窗/设置窗客户端均退出 0；保留 `gdk_seat_get_keyboard` critical、未公告 `wl_seat` 与 SIGTERM teardown `BUG: finalizing a layer with views still on it.` 诊断，客户端生命周期 PASS 不等于 compositor clean shutdown。P2B 重复五页步骤条件跳过，由同 head P2C 覆盖。Windows tray、缺安全采集路径的清理弹窗/确认结果仍 BLOCKED；Wayland 输入 NOT RUN。没有真实清理、特权操作或活动桌面输入。

### 前一个完整截图/对照 artifact snapshot（105d71d）

2026-10-27 的前一完整截图/对照审计为 head `105d71d567d7ba096e8b928c072ceb4af15bfe6f`，P2C/P2B/build/push runs 为 `40416882722`、`40416882708`、`40416882739`、`40416873128`。此条目保留其逐文件审计历史；最新 exact-head 结果以上一节为准。

## 当前阶段

本次 P2C-4 evidence audit 时间：2026-10-27；测试对应提交 `748a61e62c597793e0acedb3f83bccb12f950285` 的 P2C/P2B/build/push runs 均成功。产品源码 checkpoint 未变；随后仅同步报告、交互矩阵和记忆。后续文档 head 仍须在 PR 页面核对各自 checks，不能把此 evidence SHA 冒称为后续 head。
**P1：Zamak 编译验收** — 本机 Zamak 0.2.0 check/test/build、Arch 原生构建、Hyprland GUI 基础验收及 Draft PR Actions 均通过。PR #2 仍 OPEN / Draft，等待 ChatGPT 复审和用户合并决定。

**P2A：源码规格与隔离 UI 测试** — 源码规格位于独立 Draft PR #5；CI 测试位于 PR #4。PR #5 R7 修正 head `d89d74fde433da1863b4de0223f974c824fb590e`，checks 2/2 PASS；R6 几何说明、最终 CI 证据与候选实现门槛已修正。PR #4 最终 head `1bca068d4efc27b04aa74a9111cd65cb5cd9bfd1` 的 GUI PR run `40192531809`、build PR run `40192531948` 均通过，push runs 分别为 `40192528601`、`40192528611`；保留原 9 项事件路由测试并新增 3 项探针测试，12/12 PASS。P2C Windows-hosted run 后续取得 v3.5.2 主窗及五个设置页的双语 Native 截图和设置窗实测尺寸；完整菜单/托盘/清理对话框/深色主题截图、Hyprland 输入、全套几何对照和 2 px 验收仍 BLOCKED / NOT RUN。`IDD_MAIN=224×214 DLU` 是主窗模板；每个 `IDD_SETTINGS_* =260×168 DLU` 仅是设置子页模板，不是含导航和底部按钮的完整外框。

**P2B-1：生产主窗口候选** — 独立 Draft PR #6（base 为 PR #5 修正规格分支），代码 tested head `a6df90389a69fc9cad12272c2daa2f273c834385`。PR GUI run `40199653180`、build-and-test `40199653440` 和对应 push runs `40199649320` / `40199649284` 全通过。生产 Xvfb/XTEST 截图、菜单、双语、内存采样、close 与私有 Weston 生命周期已有证据；控件状态见 P2B-1 report。仍是集中参数化的未校准估算窗口，不是像素验收。

**P2B-2：主窗口结构和采样可靠性** — PR #6 已推送最终 Draft head `911a3d0b99b05f15bd0109dca475b0b5174e7888`，base 为 PR #5 `d89d74fde433da1863b4de0223f974c824fb590e`。最新 ChatGPT 的 P2B-2 scoped review 认可三组纵向布局、菜单边界、采样失效和隔离 GUI 证据；Windows 原生截图/2px 和 Hyprland 输入仍未验收。

**P2C-1：五页设置界面** — Draft PR #7，base `feat/issue-3-p2b-main-window` / `911a3d0b99b05f15bd0109dca475b0b5174e7888`。生产源码测试 checkpoint `d4f1ca97ac42bc1516a484163b9d4536ea9194b2`；完整 Actions 在文档 head `b473700f0513e91fc6f171fa2b0a8fc3abd3f7df` 全部 PASS（之后仅报告/记忆内容需再同步）。最近修复移除 libui-ng GTK 内容 holder 的 12 px border；Xvfb 实测设置 Canvas 558×335，与隔离 Windows v3.5.2 runner 实测 client area 558×335（Windows outer 574×374，96 DPI / 100%）一致。生产设置窗五页、English/简体中文、资源控件映射及禁用状态详见 `docs/P2C-1_SETTINGS_UI_REPORT.md`。PR GUI run `40269534094` 的 Xvfb/XTEST 与 Weston Headless/Pixman 作业均 PASS，Artifacts：X11 `12627279867`、Wayland `12627990285`；PR build run `40269534153` PASS；PR Windows provenance/native screenshot run `40269534205` PASS，artifact `12627309561`。Windows-hosted runner 采集主窗及五页×两种语言；release/tag/资产哈希、setup PGP 签名、binary version 均核验。本机对代码 checkpoint `d4f1ca9` 的 Zamak 0.2.0 `check/build`、22/22 test、33 项 project verify、3 项 C tests、Arch build、shell syntax 与 `git diff --check` PASS。Windows/Linux 截图客户区几何在指定环境匹配，但没有裁剪叠图和像素差异计算，1:1 / 2 px 仍 NOT RUN；深色主题、菜单/托盘/清理对话框仍未采集。设置持久化、托盘/SNI、自动清理、通知和特权功能未实现或禁用。

**P2C-3：原版视觉差异收敛（进行中）** — PR #7 OPEN/Draft，Base `feat/issue-3-p2b-main-window` / `911a3d0b99b05f15bd0109dca475b0b5174e7888`。本轮生产源码 SHA `60be390eb0ff6c18564f35abcd23d36406c6d3f8` 已由 exact-source CI 验证；本段为报告/记忆同步，不改生产源码。Windows native + production Xvfb + comparison run `40319586672` 全部 PASS；artifacts Windows `12648157361`、X11 `12648453073`、comparison `12648552362`。184/184 几何 ≤2 px PASS（最大分量 1.5 px），包括此前缺失的 12 个中间滚动行；导航 selection 10/10、树状点线 102/102、raster 样本 36/36 PASS。五页双语较 P2C-2 的像素差异率 10/10 改善，当前 5.0420%–14.8853%，仍非整体像素等价。Windows 热键采集修正后实际得到 Ctrl+F1。

字体：Windows LOGFONT `MS Shell Dlg 2` alias、注册表替代 `Tahoma`、8.25 pt、13 px 高、ascent/descent 11/2；不能证明实际字体文件。Linux 8 pt Sans → DejaVu Sans / Noto Sans CJK SC，ascent/descent 10/3；English 文本宽度比中位数 1.1469。12 项简中来源差异待产品决策。Production GUI lifecycle run `40319586679` 的 Weston PASS；Xvfb 最终状态记于短期记忆。暗色 Linux 对照、托盘/清理子菜单和清理对话框仍缺；不操作活动桌面或特权接口。

**P2C-3R1：Actions APT 稳定性补强（2026-10-26）** — CI-only commit `406491b70594d202f3d2bb4efa667f2e0886c552` 上 P2C run `40336249517`、P2B GUI run `40336249521`、PR build `40336249519`、push build `40336242138` 全部 PASS；P2C 3/3 job、P2B GUI 2/2、PR checks 7 PASS / 0 FAIL。P2C artifact：Windows `12657162841`、Linux X11 `12656813101`、comparison `12656279296`；APT artifacts `12656977979` / `12656638843`。生产 GUI source checkpoint 仍 `60be390eb0ff6c18564f35abcd23d36406c6d3f8`，未更改。

R3 中 Xvfb bulk APT 依赖在 Ubuntu Azure 镜像下载 108 MB 用时 31:18（57.7 kB/s）；未观察到 DNS、包锁或包缺失，attempt 1 被取消、attempt 2 最终通过。新增有硬时限、网络 timeout/retry、完整输出/退出码、runner/APT 源/版本记录和故障分类的脚本；P2C、P2B GUI 与 Pillow compare 共用。此次新脚本的依赖安装耗时 6–27 秒，诊断 artifacts 均有完整状态。P2B workflow 去掉 P2C branch push trigger；P2B main-window XTEST/Weston 继续通过，重复的设置页 XTEST 在 P2B run 中跳过，由同 head P2C Xvfb 完整覆盖。运行中的证据任务不取消。

本轮仍有观察到的风险：`build-and-test` 的旧式 `Install system tools` 在 push 和 PR run 分别用时 7:42 / 8:43（均通过），该 job 上限 15 分钟且本轮没有改 `test.yml`。UI 几何/raster 阈值与 184/184、10/10、102/102、36/36 样本保持；1:1 NOT PASS；12 项简中来源差异仍 `DECISION_REQUIRED`。

**P2C-4：字体/控件栅格/深色主题与菜单证据（本轮范围完成，2026-10-27）** — PR #7 OPEN / Draft，Base `911a3d0b99b05f15bd0109dca475b0b5174e7888`，本轮生产源码/工作流 HEAD `6502342489e1e0a6dfc1877f826f89cab1ed0a9b`。P2C Windows native + Linux Xvfb/XTEST + comparator run `40373093546` 三个 job PASS；P2B Xvfb 与 Weston Headless/Pixman run `40373092535` 两个 job PASS；PR build/governance/safety `40373092652` 与 push build `40373081011` PASS。Artifacts：Windows `12673463315`、Linux `12674390489`、comparison `12673073193`；P2B X11 `12674265667`、Weston `12673517780`。

暗色 10 组双语页面在固定 558×335 客户区全部完成采集、Overlay/Difference/Heatmap 对照；全页 changed pixels 为 5.9434%–73.2932%，全部 `PIXEL_IDENTITY_NOT_PASS`。Win32 控件几何 184/184、导航 10/10、树线 102/102、栅格样本 36/36 PASS，最大几何偏差 1.5 px；这些局部 PASS 不等于全页一致。GTK runner 是 Adwaita light，暗色由 app Canvas palette 单独切换。Windows 原生字体仍是未解析物理文件的 `MS Shell Dlg 2` alias；Linux 默认 DejaVu Sans + Noto Sans CJK SC。Liberation Sans 仅隔离候选，英文 64/66 样本改善、中文 12/54 改善且 12/54 退化，全页英文改善小、中文基本不变；未更改生产字体/字号，无字体文件进入仓库。Linux 四菜单双语和安全清理 dropdown 通过 XTEST；Windows tray/安全清理 popup/确认结果对话框仍 BLOCKED。12 项简中来源差异保持 `DECISION_REQUIRED`；整体 1:1 NOT PASS。完整指标及 artifact SHA 在 P2C-4 报告。

**P2C-4 CI checkpoint 复核（2026-10-27）** — P2C/P2B 验收 run 对应分支提交 `dc1e112ba27bb1b89bcdd4b3c55ddf1465695e10`；后续文档/记忆同步不改生产代码和视觉阈值。P2C run `40382203136` 3/3 PASS，artifacts Windows `12679133143`、Linux `12677879049`、比较 `12679860675`；几何 184/184、raster 36/36、导航 10/10、树线 102/102、中段滚动 2/2 均 PASS，完整像素 1:1 仍 NOT PASS。P2B run `40382203135` 首次 Xvfb APT attempt 1 在下载 `fonts-noto-cjk` 61.2 MB 时超时 `124`；无 DNS/锁/缺包证据，网络/镜像原因未确认。仅重跑失败 job 后 attempt 2 的 P2B Xvfb 与 Weston 均 PASS，artifacts `12681997882` / `12681398424`。P2B 重复的设置页步骤按条件 SKIPPED，由同 head P2C run 覆盖。Build/governance/safety run `40382203131` PASS；APT 诊断、artifact digest 和 SHA manifest 见 `docs/P2C-4_FONT_THEME_MENU_REPORT.md`。

下方保留的旧 P2C-4 条目记录早期 APT 超时阶段，是历史快照；不代表当前状态。

### P2C-4 早期进度快照（历史记录；由上方完成状态覆盖）

旧 HEAD `eea82a8c2cafb16b25acf3d319e084335548356d` 上的 Windows 截图成功，但当时的 P2C Linux APT 安装超时、P2B Weston 失败。超时日志显示 `fonts-noto-cjk` 包未完成下载，根因未确认。后续工作流修复及 `6502342` exact-head CI 已完成；旧快照保留供问题追溯。

**17:44 UTC 状态更正：** P2C run `40363399854` 已结束 FAILURE，Xvfb APT install exit `124`（38 分钟超时），比较 job SKIPPED。APT log 指向尚未完成的 `fonts-noto-cjk` 61.2 MB 下载，底层网络/镜像根因未确认；诊断 artifact `12672670397`。P2B run `40363344884` 在当时仍处于依赖安装，不取消且不提前判定。共享 PR concurrency group 的 workflow 修正尚未提交/验证。

**17:50 UTC 更新：** P2B run `40363344884` 的隔离生产 Xvfb/XTEST job 已 PASS（APT 约 35 分钟）；设置页重复 step按条件 SKIPPED。Weston job 仍处于 APT 安装中，无 Wayland 结论。以上测试是推送头 `eea82a8...`，不含本地暗色调色板改动。

**17:52 UTC 终态：** P2B run `40363344884` 整体 FAILURE：Xvfb/XTEST job PASS；Weston job APT 38 分钟超时。APT artifacts `12673795414`（Xvfb，exit 0）与 `12672539453`（Weston，exit 124）；两边均涉及 `fonts-noto-cjk` 61.2 MB package，Xvfb 最终在约 35 分钟后完成，Wayland 未完成。并发造成慢速的因果关系未证实。工作树已从英文生命周期 Wayland job 去掉该 CJK 字体依赖，并将 P2B/P2C 同 PR workflow concurrency key 合并（`cancel-in-progress:false`）；新 head CI 待跑。

Windows isolated runner 为 Server 2022 build 20348、1024×768、96 DPI/100%；原版设置窗外框 574×374、客户区 558×335。132 项 GDI 文本记录均为逻辑 face `MS Shell Dlg 2` / 8.25pt / weight 400，GDI ascent/descent 中位数 11/2px；注册表映射 Tahoma 不等于已证实实际字体文件。Windows artifact 的 41/41 PNG SHA 已匹配 result 清单。四个英文主菜单截图及五页双语 light/dark 已采集；托盘、清理弹出菜单和必须触发清理才出现的确认/结果窗仍 BLOCKED。Liberation Fonts 只在 CI 候选进程评估，不打包字体、不改生产默认；12 项中文来源差异继续 `DECISION_REQUIRED`。

本机非 GUI 验证：Zamak 0.2.0 check/test/build PASS，30/30 Zamak tests；33 项治理检查、C/Python safety 3/3、Shell syntax、`scripts/build-arch.sh`、`git diff --check` PASS。无本机 GUI/Xvfb/Wayland/Hyprland 交互。生产视觉改善、暗色 10 组 Linux 配对、184 项/栅格回归及最终 exact-head CI 待作业完成；全像素 1:1 仍不可宣称。
**P2C-2：真实截图校准（已完成该轮证据，未通过整体像素等价）** — PR #7 源码 HEAD `20c8fbc8fc80c481965fecbde17aa507eb7247fe`。Windows native + production Xvfb + comparison run `40294897392` PASS；artifacts：Windows `12636924611`、Linux X11 `12638110426`、overlay/heatmap/geometry/SHA manifest `12637747957`。导航选中矩形 10/10 与 Windows 截图完全同位（所有偏差 0 px），树状点线 102/102 精确像素通过。通用几何 172 PASS（≤2 px），12 `NOT_COMPARABLE_NATIVE_STATE`，0 FAIL；页面/控件 raster 12/12 PASS。changed pixels 为 6.8528%–16.8042%，不代表像素等价。相同 HEAD 的生产 Xvfb/XTEST + private Weston/Pixman run `40294897349` PASS，artifacts `12638002197` / `12637667843`。build-and-test push run `40294892563` 与 PR run `40294897341` 均 PASS；本机无 GUI/桌面操作或特权内存动作。

### P2C-2 历史验收状态（2026-10-26，source head `1d1d6562cb27ddb63fb38a2bf71756b5e88d63ee`）

PR #7 的 Xvfb/XTEST + Weston run `40284909745` 两项通过，Windows native baseline `40284909821` 的 Windows job 通过，build/test `40284909782` 通过。对应 artifacts：X11 `12633129180`、Wayland `12633864035`、Windows `12633108874`。Windows/Linux artifacts 的本地对照由 bundled Pillow 12.3.0 运行：172 geometry PASS、10 control-raster PASS、8 source swatch PASS；12 个中间滚动行标记 `NOT_COMPARABLE_NATIVE_STATE`。像素 changed range 7.9548%–18.6990%，因此 1:1 仍未通过。Hosted PR run `40284909821` 与 push duplicate `40284904057` 的 Xvfb 作业均在 25 分钟 timeout 后取消，比较 job 被跳过；workflow 已改为只由 PR 事件触发，并将 Xvfb / comparison timeout 调至 45 / 20 分钟，待新 head Actions 验证。截图 SHA、Win32 控件映射和 GTK 日志在设置报告。本机 Zamak 28/28、33 项治理检查、C safety 3/3、Shell、Arch build 与 diff 检查通过；未启动本机 GUI或操作活动桌面。

## 已具备的代码
- `src/main.zm`: Zamak Canvas 生产主窗口候选、四菜单、双语、禁用清理状态和真实 `/proc/meminfo` 定时采样；不等于完整功能集。
- `src/ui_geometry.zm`: 集中管理从官方 DLU 模板换算的候选尺寸参数，等待 Windows 字体/DPI 校准。
- `src/memory.zm`: `/proc/meminfo` 读取解析。
- `src/policy.zm`: 阈值与 30 分钟冷却原型。
- `native/async_privileged.c`: 异步 pkexec 调用桥。
- `native/memreduct_helper.c`: 三种特权缓存模式白名单。
- C 安全测试 3 项在本轮本机和 GitHub CI 均通过。

## 当前阻塞
- 等待 ChatGPT 复审 PR #6/#7 的生产主窗和五页设置 UI、截图与诊断；PR #7 保持 OPEN / Draft，不合并。
- Windows v3.5.2 主窗及五页双语 light/dark Native 截图已在隔离 Windows Server 2022 runner 取得；Linux 五页双语 light/dark Xvfb 截图、菜单与无副作用清理 dropdown 也有 hosted evidence。184 项资源几何、滚动、导航和控件栅格样本已通过；整页像素等价仍未通过。Windows tray 与不能无副作用采集的清理弹窗/确认/结果仍 BLOCKED；Wayland 只有隔离客户端生命周期，真实 Wayland 输入 NOT RUN。Weston 的 GTK seat critical 和 SIGTERM teardown layer diagnostic 保留，因果未证实。
- 五页设置界面已实现导航和显示；设置持久化、托盘/SNI、Polkit 授权端到端、真实缓存清理、Swap/ZRAM 写入均未执行或实现。除语言、Reset 确认和 Close 外的设置控件保持禁用。

## 阶段表
| 阶段 | 交付 | 状态/依赖 |
|---|---|---|
| P0 | 正式文档、记忆、仓库、安全最小基线 | 完成；PUBLIC 仓库已创建，`main` SHA 已核验 |
| P1 | Zamak `check/test/build` 通过，Linux GUI 在目标桌面打开 | 本机、GUI 与 CI 验收通过；Draft PR 等待复审 |
| P2A | 固定 Windows 3.5.2 UI/UX 规格、交互矩阵、Linux 能力映射及隔离测试 | 源码规格 PR #5 OPEN / Draft，PR #4 隔离 X11/Wayland CI PASS。Windows 源图缺失，像素验收 BLOCKED |
| P2B | 主窗口 UI 高保真实现 | 首个待校准生产候选已在 Draft PR #6；待代码/截图复审；最终像素验收仍等真实 Windows 截图 |
| P2C-1 | 五页设置窗口、双语页面、Reset/Close 与生产 UI 隔离验收 | Draft PR #7；production Xvfb/XTEST、Weston lifecycle、Windows native baseline、Win32 resource geometry 和 overlays 均有隔离 CI 证据；设置 Canvas 与 Windows client 均 558×335；像素级 1:1 未通过 |
| P2C-2 | 基于 Windows 3.5.2 截图校准五页设置界面 | PR #7 同一功能分支 HEAD `20c8fbc8fc80c481965fecbde17aa507eb7247fe`；172 geometry、10/10 双语导航 selection bounds、102 树线像素、12/12 raster PASS；当时 12 个中间滚动状态不可比较；像素差异 6.8528%–16.8042%，故仍不等价；PR / push build-and-test runs `40294897341` / `40294892563` PASS |
| P2C-3 | 字体/控件光栅/中滚动态及来源语言差异收敛 | 最终文档 head `7f1f75a` 下 PR runs `40323243037`、`40323243043`、`40323243029` 全部 PASS；当前 artifacts `12650430810` / `12650680581` / `12649498772`。源码 `60be390` 对比 184 geometry、导航 10、树点线 102、raster 样本 36 均 PASS；10/10 全页率改善但 1:1 NOT PASS；12 项语言差异待产品决策。独立 push 旧 run `40319576201` 启动前 FAIL（具体原因无证据）；后续 PR Xvfb 均 PASS。暗色 Linux/托盘/清理对话框未覆盖 |
| P2 | 可信指标显示/日志/只读探测，安全反馈 | 未开始；依赖 P1 与阶段审查 |
| P3 | 手动一键缓存清理验收、特权隔离与回滚测试 | 未开始；依赖 P2 |
| P4 | 有条件的自动策略、配置持久化、冷却与可观察性 | 未开始；依赖 P3 安全评审 |
| P5 | ZRAM 只读分析和可选管理，避免同现有 Swap 冲突 | 未开始；需 ADR 和用户批准 |
| P6 | Arch PKGBUILD/Release、真实场景对比基准、公开测试版 | 未开始；依赖各前置条件 |

## P2C-4R1 最终收口（2026-10-27）
- 四组独立 Windows v3.5.2 主题/语言切换流程完成；20/20 设置页的语言、暗色菜单勾选、导航选择及实际页面资源 ID 相符；4/4 设置窗 WM_CLOSE 后重开成功。未复现简中混合亮暗控件。旧错配图的产生环节仍未知，不能定为原版缺陷。
- 前一完整图形 evidence HEAD `716a1caaadeb780d32e8b9604961c333a752825d` 的 P2C/P2B/push-build runs `40453430941` / `40453430924` / `40453423515` 全部 PASS；Artifacts：P2C Windows/Linux/compare `12711301420` / `12711351794` / `12711536604`，P2B X11/Weston `12711018044` / `12711281579`。P2B 重复设置页步骤条件跳过，由同 HEAD 的 P2C Xvfb 实测覆盖；Wayland 仅生命周期 PASS，无输入 PASS。生产 GUI checkpoint `6502342489e1e0a6dfc1877f826f89cab1ed0a9b` 未改。
- 回归维持 184/184 几何（最大分量 1.5 px）、导航 10/10、树线 102/102、控件 raster 36/36、中间滚动 2/2；深色语义配对变化率 5.4004%–12.6625%，整体像素 1:1 NOT PASS。12 项中文来源差异仍 `DECISION_REQUIRED`。生产 GUI checkpoint `6502342489e1e0a6dfc1877f826f89cab1ed0a9b` 未改。
- PR #7 仍 OPEN / Draft，交 ChatGPT 复审；不合并、不开始特权清理开发。报告、artifact digest 与 PNG SHA 清单见 `docs/P2C-4_FONT_THEME_MENU_REPORT.md`。

## 决策和后续
- ADR-0001: 采用 Zamak 原生架构。
- ADR-0002: 独立最小权限 helper + 手动缓存回收优先。
- ADR-0003: GitHub + 三层记忆 + 双 AI 审核制。
- 下一行动：P2C-4R1 证据已闭环，等待 ChatGPT 对 PR #7 的独立复审及用户对 12 项原版简中来源差异的产品决策；本次不合并 PR，也不开始特权清理开发。真实 Windows/Linux 全页像素 1:1 验收仍未通过。


## P3A-PRE-R1 文档架构复核（2026-10-27）
- 当前复审对象 PR #7 基线 `629fc3f88ee91d0cc3582d6be1789991fc3f72b6`，仍 OPEN / Draft，base #6 `911a3d0b99b05f15bd0109dca475b0b5174e7888`。ChatGPT review `5663699910` 接受 P2C-EXIT/集成审计，ADR-0004 仅条件接受且仍 PROPOSED；没有 P3A 实现授权。
- ADR 修正覆盖：预 rename 失败保持旧目标；rename 成功后新名已可见；目录 fsync 失败为 `VISIBLE_DURABILITY_UNCERTAIN`，安全回读协调 UI；普通保存锁内重读并拒绝覆盖损坏、不可读、future schema 或不安全配置；Reset/未来 schema 降级需要不同确认和备份；XDG/HOME 根 symlink 目录以已校验 dirfd 为锚，app/叶节点 no-follow；稳定 `preferences.lock` 校验 UID/mode/nlink，释放不 unlink。
- 推荐默认 `zh-CN + light` 仍待所有者确认。范围仍只有语言、应用主题；12 项上游简中来源差异保持 `DECISION_REQUIRED`。
- 最新集成快照和五 PR 状态/检查链接、#4 probe 保留和 memory 冲突规则、PR #6 内存失败重绘 evidence 与拟回复已更新到 `docs/PR_INTEGRATION_READINESS.md`。当前 PR #6 thread `discussion_r4371210356` 仍 unresolved/non-outdated；现有 exact-head Xvfb 证据已核验，但本轮未回复或关闭线程。

## 2026-11-30 阶段表对齐现实（以当前代码与真机证据为准）
- 阶段表下方的「P2–P6 未开始」行已过时，实际进度：P3 核心（特权隔离回收）已由 Q16–Q18 完成并真机验证；P1/P2A/P2B/P2C 保持原状（UI 高保真像素 1:1 仍 NOT PASS，等真实 Windows 截图与 12 项简中来源差异决策）。
- Q18 六线状态（全部远端已推）：
  - A 容量账本（capacity_ledger + 五维预算门 refuse/throttle/allow）：完成，22 项测试。
  - B 文件回收守卫（换入哨兵/PSI/冷页枚举）：完成；真机四轮拒绝零写入为正面证据；run_batch 最后一跳（放行分支）待平静窗补验。
  - C gate 取证 + advise gate：完成；方案 C（翻译单元对）2026-11-27 owner 批准落地，生产候选反汇编 returns_1；NOT gate 需真机 peace-window 验证一次 advise 路线。
  - D 产品 UI（回收选项/预算门显示/确认流）：完成，真机 Xvfb+xdotool 全链路验收（menu→picker→mode2→authorize→结果页），PAGEOUT errno 0。
  - E 审计：完成（Q18-E-AUDIT-FINAL.md，§9 十项未达/§10 两路径）；三项 owner 决策 ①②③ 已于 2026-11-27/30 全部落地核验。
  - F workingset GUI 接线：完成（b1910b1+64ff46c），helper 已装（sha256 一致），真机验收闭环。
- 集成：q18/full-integration（64ff46c + b 线合并 + 8ac496a installer SOH 修复）→ Draft PR #15。安装器曾带 0x01 字节致 workingset 协议检查恒失败，已修复并补测试夹具。
- 待办排序：PR #15 复审/合并 → 脱敏（§9 #8）→ run_batch 平静窗补验 → P4（设置持久化 F-04 / 自动模式 F-05 默认关）→ 托盘/SNI → PKGBUILD/release（P6）。
- MEDIUM_TERM 阶段表原行保留作历史，不再更新；后续进度以本节与 SHORT_TERM 为准。

## 2026-12-08 补充：PR #15 独立复核、两项真缺陷修复与需求差距盘点
- 复核（基准 7b3f9e4，`git ls-remote` 核验远端）：交接报告硬事实基本属实；PR #15 已发独立复核评论（2026-12-07T04:03Z，COMMENTED）。
- 修复一（workingset 标记链）：`MR_WORKINGSET_PROTOCOL_ABI=1;` 此前没有生产者——安装器 grep 错对象（crossproc helper）、真实 helper 二进制不含标记、GUI preflight 恒 HELPER_PROTOCOL，mode-3 按钮真机不可选。修复：helper 内嵌标记（外部链接 const 保 .rodata）、bridge/安装器改用共享宏并查正确对象、build-arch.sh 补编 helper、生产脚本编译进 build/ 并断言标记、安装器补 ws 目标属主/模式校验；新增 TestRealHelperArtifact（真实产物必须过 preflight）与安装器负向用例（变异检验证实旧版本被当场抓住）。上文「F 线真机验收闭环」修正为：mode-2（crossproc helper）闭环，mode-3（workingset helper）真机从未执行过。
- 修复二（Wayland lane 归因）：「客户端日志含私有 socket 名」断言不可满足（WAYLAND_DEBUG 协议追踪无 socket 路径，PR #14/#15 同病，10-30 起恒红）；改为 `ss -xp state established` 内核级归因（weston 侧路径条目取 inode 对，客户端 pid 在对端条目匹配），本地 socket 对冒烟正向 OK + 负向控制 CORRECTLY_REFUSED。
- 脱敏收尾：q18b_realmachine_validate.py 默认改仓库相对；RUN-LOG:4 / SHORT_TERM:77 / Q18-E-AUDIT-FINAL 三处占位符替换；新增 tests/test_publication_hygiene.py 防回归（DESENSITIZATION-CHECKLIST.md 豁免，测试自己抓出并修掉了第 150 行残留）。
- ADR-0007 机制段修正为翻译单元选择（2026-11-27 owner 批准的机制），整体状态仍 PROPOSED。
- run_batch 11-30 探测读数补记（此前未入档）：PSI some 13.2%、换入 770 MB/min（当时 node×4 + ChatGPT 各占 0.5–1.4 GB）；放行分支仍是零证据。
- 需求差距（对照 PRD F-01..F-07，详见 SHORT_TERM 2026-12-08）：回收链（F-02/F-03）已闭环；F-04 持久化底层完备但 GUI 未接线（设置页 50 控件 49 禁用）；F-05 半成品未接线（默认关，符合红线）；F-06 仅结果页只读 zram 数字，无状态页；F-07 无 PKGBUILD/卸载验收；托盘全缺（TRAY-DESIGN.md 仅设计稿）。P4 开工前提：ADR-0004 批准。
- 环境事件（如实记录）：2026-12-07 15:47 有并发会话（/tmp 痕迹 mr-x11-repro2/3、ui-v3-r2-review）删除本工作树 docs/ROLLBACK_Q16.md（未提交删除，已 git restore 恢复）并清掉 /tmp/zc-q18-review 取证目录；删除者无法归因。zam 随 node@26.8.2 被清而消失，已按 CI 配方重装（@veyralux/zamak@0.2.0，node@26.13.1）。

## 2026-12-12 P3A 恢复入口接线完成（A 线第二轮）
- F-04 持久化的 GUI 恢复入口已接线：设置窗 Reset 确认现在按 LoadStatus 路由——普通 reset（VALID/ABSENT）或 mr_preferences_recover 恢复事务（损坏/不安全等），未来 schema 有专门二次确认，失败保留原文件并显示中英文原因。ADR-0004 仍 PROPOSED，批准材料（docs/P3A-ADR-0004-APPROVAL-EVIDENCE.md §6）已更新待复审。
- 交付线：dev/a-p3a-recovery-gui（基于 PR #24 的 accd575）替代 PR #21 的内容；#21 混乱历史（129 ahead/2 behind）由新 Draft PR 绕开，合并后可关闭。
- 语言默认之争（en+light vs zh-CN+light）维持 OPEN，代码默认未动。
- 已知：本机 hyprctl dispatch 经 lua 且损坏（环境限制）；zam C 缓存缺陷复现（需 fresh ZAMAK_CACHE_DIR）。
