# 产品现状：能做什么、做不到什么（PRODUCT-STATUS）

状态：汇总验收稿（t5，auditor2）。汇总 t1-t7 的真实结果与本机实测，回答四个问题：现在能做什么 / 和 Windows 原版差多少 / 清理能力到极限了吗 / 产品定位是什么。
基线：worktree `/home/arlune_innersea/.codex/worktrees/q16-clean`，分支 `feat/q17-high-pressure-reclaim`，HEAD `ff17827`（写作时工作树干净）。
写作时刻：2026-11-26 19:44（Asia/Shanghai）。
数据来源：t1 审计（`docs/CAPABILITY-AUDIT.md`，commit 97d510c）、t6 真机实测（`docs/ADR/0009-high-pressure-reclaim.md` 88-154 行）、t7 GUI 接线与冒烟（commit ff17827）、t4 CI 修复（commit cb5fb93）、本机 `/proc/meminfo`、`/proc/swaps`、`/sys/block/zram0/mm_stat`、`/proc/pressure/*`、`/proc/*/smaps_rollup` 实时快照。

诚实声明：任务书「核心事实」快照（used 12.86 GiB、逻辑需求 19.90 GiB、zram 14.14 GiB 占物理 4.44 GiB）取证于更早时段。本文写作时本机已漂移（见 §3.2）：更满、缓存更少、且本机还有任务书没提到的第二块交换设备（磁盘 swapfile，已用 9.96 GiB）。漂移处一律双列对照，不掩盖。

---

## 0. 一句话结论

这个软件今天真实能做的是：在无特权、不碰任何进程的前提下，对「会话 cgroup 的文件页」做 PSI 守卫的批量回收，并把 settled / peak / zram / PSI 四组数字诚实地展示出来——单轮真机实测稳态净增 +257 MiB（t6 实验 C）。它做不到、也不该做「把 16 GiB 的机器点一下变 8 GiB」：按物理上限推导，理想落点在 9.3~11.6 GiB（取决于口径，详见 §3.3），而真实单轮收益只有 0.25 GiB 量级。产品价值必须定位在「消除 PSI 卡顿 + 给前台争取呼吸空间 + 诚实计量」，不是降低数字。

---

## 1. 问题一：这个软件现在到底能做什么？

### 1.1 真实可用的能力（三条路径，全部无特权、全部不碰别的进程）

| 能力 | 真实行为 | 状态 | 证据 |
|---|---|---|---|
| 释放本程序内存（菜单行 0） | `process_madvise(pidfd, MADV_PAGEOUT)` 只动自己的映射 | 已实现，无特权 | `native/self_reclaim.c:100,116`；t1 §3.3 |
| 均衡清理（菜单行 9 / 主菜单 103） | 扫描会话 cgroup → 按预算批量写 `"<bytes> swappiness=0"` 到 `<scope>/memory.reclaim`，只回收文件页；PSI 守卫涨超 8 点即停 | 已实现，无特权 | `native/balance_exec.c:92,176-190`；`src/main.zm:594`（`gate = 1`，不依赖页缓存门控）、`:2596-2651` |
| 深度清理（主菜单 104） | S2/S3 会话 cgroup 文件页 + S4 压力扫描（可与匿名页一起压进 zram），每批 PSI 守卫 + `pswpout` >20000/s 守卫；S1（全机页缓存）被门控挡住 | 部分实现（S2-S4 真，S1 不通） | `native/balance_bridge.c:891-1066`；`src/main.zm:2539-2567`；t1 §3.3 |

GUI 侧（t7，commit ff17827）：均衡清理 Run 完成后冻结面板一次采集；深度清理完成在同一面板显示 end-of-run 读数（明确标注「未做 30 秒稳态等待」）；新增 pulse 面板（modal，按钮 930 关闭），六条诚实纪律全部可见：settled 为头条并带符号、peak 标注「单独不能说明什么」、<64 MiB 显示「本次已无可回收内存」、<0 显示「内存已回落」、zram 正值标注「回收成功的痕迹，不是内存被清空」、PSI≥15% 提示「系统短暂变忙」——所有数字带采集时刻。

### 1.2 实测收益与代价（t6，2026-11-26 18:49-18:56，本机真机；ADR-0009:88-154）

无 root、无进程操作、未动 swap、未写 `drop_caches`，只写 `user@1000.service/memory.reclaim`（产品自身的合法路径）。

- 基线：MemAvailable 1.40 GiB，PSI some avg10 6.08。
- 实验 A（批大小对照）：32 MiB 批 PSI 每批 +0.7；512 MiB 批每批 +3，且 MemAvailable 净增反而更小（+83 vs +14 MiB）——大批会打穿批间守卫，批大小保持 32 MiB。
- 实验 B（零写对照，意外收获）：守卫在第 0 批即拦截（PSI 12.06 ≥ 8.0），一个字节没写；5 秒后 MemAvailable 自然漂移 +334 MiB、file +522 MiB。活体证明：单看峰值无法区分「回收成功」与「机器自己波动」。
- 实验 C（完整 session 回收，30 秒 settle）：budget=会话 file 页 1073 MiB，32 MiB × 34 批，写相 2.8s，0 EAGAIN——
  - **peak +457 MiB**（峰值采样，绝不能当结果展示）
  - **settled +257 MiB**（稳态、带符号，用户真正剩下的）
  - **zram delta +3 MiB**（正=成本：本轮主要释放 file 页，几乎没压 anon）
  - **PSI avg10 7.32 → 12.89**（+5.6，未超 +8 守卫阈值，但在持续高压时段已是重负载；PSI 是本轮真正瓶颈，不是批数）
- 顺带修掉的隐性天花板：`max_batches` 固定 32 = 1 GiB 上限，会静默截断本机 1.19-1.81 GiB file 页的 30-56% 且不点名原因；改为 `ceil(budget/batch)`、上限 4096，循环仍按 remaining==0 / EAGAIN / PSI 守卫三老样诚实停止。
- 回归测试：改前 485 OK → 改后 493 OK（+8 条新契约测试），exit 0。

GUI 冒烟（t7）：两次裸 Xvfb（`env -i` 无 WAYLAND_DISPLAY、私有显示号、真实点击）实证面板真实渲染；deep 冒烟 settled = 83,484,672 bytes（79.6 MiB）、时刻戳 2026-11-26T19:21:28+08:00、swap 守卫诚实停止。`zam check / test（87 OK）/ build` 全过。

### 1.3 有没有进程受影响？

没有。产品路径从不终止、暂停或写入任何用户进程（仓库硬红线，AGENTS.md §2）。唯一的间接影响：`memory.reclaim` 让内核回收会话文件页，之后再读那些文件会变慢——UI 警告文案已如实声明「重读变慢；不保证释放量」（`src/main.zm:1682-1683`）。S2/S3 带 `swappiness=0`，不碰匿名页。

### 1.4 生产路径上恒不可用的能力（不是没写，是被门控刻意锁死或未接线）

| 能力 | 为什么不可用 | 证据 |
|---|---|---|
| 全机页缓存清理（drop_caches，root helper） | 门控 `mr_production_clean_enabled()` 在全部 8 个产物里反汇编均为 `xor %eax,%eax; ret`（恒 0），包括 4 个 self-declared "production" 产物——`build-production-gui.sh` 只换 gui_test/async_privileged/gui_window 三项，不换 gate 文件（`zam.toml:28` 装的是 `_default`） | t1 §3.2；`native/production_clean_gate_default.c` |
| 跨进程回收（`process_madvise` 对别人的进程） | `mr_xproc_capability_enabled()` / `mr_crossproc_advise_enabled()` 恒 0，仅测试注入路径可达 | t1 §3.2 |
| `memory.high` 脉冲 | `balance_pulse.c` 编译进产物但没有任何调用者——死代码，UI 完全够不着 | t1 §3.3 |
| 设置页 50 个控件中 49 个 | `linux_enabled` 只有语言下拉框（id=123）一个 true，其余全部渲染禁用 | t1 §4.4 |
| 托盘 / 开机自启 / 最小化启动 / 确认对话 / 更新检查 / Website / About | 禁用态 + 状态栏「尚未实现」 | t1 §4.1 |
| 自动清理 | `src/policy.zm` 写了 `may_reclaim` 但 `main.zm:7-10` 未 import——半成品未接线（且按仓库红线，安全验收前不得默认开启） | t1 §4.6 |

### 1.5 没做成的事（如实记录）

- `balance_pulse.c` 按任务指示一行未加 → memory.high 路径至今未接（t6 明示）。
- 深度清理面板只显示 end-of-run 读数，没有做 30 秒稳态等待（面板已如实标注）（t7）。
- t4 的 Wayland lane 本机无 weston，无法本地实跑，其重写基于源码推理而非实跑（已如实写进 commit cb5fb93）。
- 全机 drop_caches 在当前生产产物中完全够不着——这是刻意门控，不是 bug，但意味着产品现在只能触及会话范围。
- commit `cb5fb93`（t4）与 `ff17827`（t7）未 push；PR #14 未合并、未打 tag（`git branch -r --contains` 均为空，写作时核验）。

---

## 2. 问题二：和 Windows 原版差多少？

权威对照表在 `docs/CAPABILITY-AUDIT.md`（t1，350 行 / 21 章节），此处只给结论与要点。上游基准：Henry++ Mem Reduct v.3.5.2 = commit `2f5c55d`。

### 2.1 八个清理维度（t1 表一）

| Windows 维度 | 本仓库判定 | 说明 |
|---|---|---|
| Working set | 仅近似 | 系统级「清空所有进程工作集」在 Linux 没有对应对象；本仓库落地的是「本进程自清」这一小半，跨进程一档仅 mock |
| System file cache | 部分 | 最接近的是会话 cgroup `memory.reclaim`（已实现、真通）与全机 `drop_caches`（通但生产被门控锁死）；都不是 Windows 那个「系统文件缓存上限」对象 |
| Modified file cache | 不该实现为释放 | Linux sync/syncfs 只把脏页写回，写回本身不释放内存；本仓库无 sync 路径 |
| Modified page list | 不适用 | Linux 无此链表 |
| Standby list / Standby list (priority 0) | 不适用 | Linux 无备用页链表与优先级概念 |
| Registry cache | 不该实现 | Linux 无注册表 |
| Combine memory lists | 不该实现 | Linux 无同名操作 |

即：8 个维度里 5 个是「Linux 无对应概念」（不是缺陷，是操作系统事实），2 个不该实现，真正落地的是前两行的近似——且其中全机那一档当前生产不可用（§1.4）。

### 2.2 统计指标（t1 表二）

Physical memory（MemTotal/MemAvailable）、Pagefile/Swap（标签已改写为两者并陈）已实现；System working set 三格全部诚实显示「Linux 无此指标」（`src/main.zm:1917-1920`）——不拿 Cached/SReclaimable 冒充。

### 2.3 界面完成度（t1 表四）

- 主菜单 14 项：已实现 6（Settings / Balanced clean / Deep clean / Exit / dark theme / Language），未实现 8（Always-on-top / Confirm / UAC skip / 开机自启 / 最小化 / 更新检查×2 / Website / About）。
- 清理下拉 10 行：行 0、行 9 真通；行 1 门控恒禁用；行 8 仅 mock；行 2-7 不适用（状态栏明确写「该 Windows 清理接口没有已批准的 Linux 等价操作」）。
- 设置 5 页全部可达，但能动的只有 1 个语言下拉框；语言与主题切换真落盘（openat2 + fsync + rename + 读回校验，`native/preferences_store.c:156-356`）。

### 2.4 权限模型

这点两边其实等价：Windows 原版 `_app_memoryclean` 开头就判提权，非提权会重启自己进管理员模式（upstream `main.c:312-336`）。Linux 侧 root helper 只接受固定字符串 `"1\n"` 写 `/proc/sys/vm/drop_caches`（`native/memreduct_helper.c:32,42-46`），没有动态命令注入面；且当前生产产物里 GUI 根本走不到 helper（gate 恒 0）。

---

## 3. 问题三：清理能力到极限了吗？

### 3.1 写作时本机快照（2026-11-26 19:44:14，一次连续采集）

- `free -w`：total 15.44 GiB / used 14.45 GiB / available 0.99 GiB。本机 procps 4.0.7 的 used = total − available（16189928 − 1038096 = 15151832 kB，逐字节吻合）——所以「已用」里天然包含 zram 压缩数据与全部内核内存。
- 文件页：Active(file)+Inactive(file) = 1.45 GiB（内含脏页仅 ~10 MB）；SReclaimable 0.25 GiB。合计约 1.69 GiB 理论可回收缓存。
- 匿名页 AnonPages 6.30 GiB（RAM 驻留）。
- 交换：双设备——`/dev/zram0`（priority 100，优先）用量 15.17 GiB，**98.3% 满**；`/swap/swapfile`（priority 0，磁盘）用量 **9.96 GiB**。合计 Swap 已用 25.13 GiB。
- zram mm_stat（字节）：orig 13.78 GiB / compr 4.50 GiB / mem_used_total 4.59 GiB，压缩比 3.06:1；mem_limit 未设。
- PSI memory some avg300 2.93（本分钟平静）；但 19:27 时 avg10 曾到 13.04、load 20.27——机器波动剧烈，这正是 t7 面板「peak 单独不能当结果」的现实注脚。
- 逻辑匿名需求（RAM 驻留 + 已换出）≈ 6.30 + 25.13 = **31.4 GiB**，对着 15.44 GiB 物理 RAM。

### 3.2 任务书快照 vs 写作时实测（漂移必须摆在明面上）

| 项 | 任务书快照 | 写作时实测 | 方向 |
|---|---|---|---|
| used | 12.86 GiB | 14.45 GiB | 更满 |
| 可清缓存 | 2.29 GiB（2.05+0.24） | 1.69 GiB（1.45+0.25） | 更少 |
| zram 数据→物理 | 14.14 GiB → 4.44 GiB | 13.78 GiB → 4.59 GiB | 逻辑余量仅 ~1.66 GiB |
| 磁盘 swapfile | 未提及（2026-11-19 记录时仅 231 MB） | 9.96 GiB | 大幅增长 |
| 逻辑匿名需求 | 19.90 GiB | ≈31.4 GiB | 大幅增长 |

swapfile 是本机第二交换设备（磁盘，priority 0）。快照的推导只算了 zram，漏了它；它现在承载着 9.96 GiB 的换出页。这改变叙事：本机的「回收」其实已经大体发生过——zram 98% 满 + 磁盘 swapfile 近 10 GiB，就是内核早已把冷匿名页请出 RAM 的痕迹。

### 3.3 物理上限推导

方法沿用任务书口径：极限落点 = 当前 used − 可清缓存 − zram 净赚。

- zram 净赚 = 逻辑余量 × (1 − 1/压缩比)。
  - 快照口径：(15.44 − 14.14) × (1 − 1/3.18) ≈ **0.89 GiB**。任务书写「净赚约 1.24 GiB、落点 9.3 GiB」，其推导过程未随快照给出，按上述口径无法复现（0.89 ≠ 1.24）；本文如实按可核方法重算。用任务书自己的 1.24 则得 12.86 − 2.29 − 1.24 = 9.33 GiB。
  - 写作时口径：(15.44 − 13.78) × (1 − 1/3.06) ≈ **1.12 GiB**。
- 快照口径落点：12.86 − 2.29 − 0.89 ≈ **9.7 GiB**（按任务书 1.24 则 9.3）。
- 写作时口径落点：14.45 − 1.69 − 1.12 ≈ **11.6 GiB**。

三个口径（9.3 / 9.7 / 11.6）全部显著高于 8 GiB——**「16G→8G」在所有口径下都不可达**，且机器越忙（写作时比快照更满）落点越差。结构原因：31.4 GiB 逻辑匿名需求对 15.44 GiB 物理 RAM，清缓存不碰匿名页；匿名页的去处（zram 近满 + 磁盘 swapfile）已经兑现完毕；剩下的「已用」是活的匿名工作集 + 内核 + zram 压缩数据本身（4.59 GiB——那是回收成功的收据，不是垃圾）。

还要给两个约束降温：上面三个数都是「理想化收益上限」（假设全部干净页立刻弃置、不被重缺页吃回、PSI 不设限）。真实世界：t6 实验 C 的完整回收 settled 只有 +257 MiB；实验 B 证明机器 5 秒内自然漂移 ±334 MiB；实验 A 证明大批量回收净收益反而更小。**真实单轮收益比理想上限低一个数量级，真正的限制器是 PSI，不是批数。**

### 3.4 那么到极限了吗？

没有到极限，但剩余空间小且代价递增：机器范围理论剩 ~1.69 GiB 缓存 + ~1.12 GiB zram 余量；产品当前够得着的只有会话 file 页（实测 1.07-1.81 GiB 波动），全机 drop_caches 档被门控锁死（§1.4）。每往前压一步，PSI 代价上升（32 MiB 批 +0.7/批起步），zram 满后继续回收匿名页只会把它们挤上磁盘 swapfile——那不是净赚，是拿磁盘延迟换 RAM。

---

## 4. 问题四：用户想「16G 满了点一下变 8G」，正确的产品定位是什么？

### 4.1 为什么这个期望不可达

§3 已给出数字推导。一句话版本：机器的逻辑需求（31.4 GiB）远超物理 RAM（15.44 GiB），差额早已被压缩进 zram（98% 满）并溢出到磁盘 swapfile（9.96 GiB）。「已用 14.45 GiB」里 4.59 GiB 是 zram 压缩数据本身——点任何清理按钮都动不了它，它不是垃圾，它是已经完成的回收。

### 4.2 本机内存为什么满（归因，19:30 实测）

按 `/proc/*/smaps_rollup` 的 Anonymous 字段分组汇总（覆盖同 UID 可读进程；root 与其他用户的进程只有 RSS 可见，匿名页不可读，如实标注）：

| 分组 | RAM 匿名页 | 已换出（逻辑） | 备注 |
|---|---|---|---|
| DSH 自身及子进程（桌面 + runtime + 并行 agent） | 2.70 GiB | 5.24 GiB | 第一大户；含本会话自己的测量开销 |
| ChatGPT / Codex（桌面 + renderer + codex app-server） | 1.20 GiB | 1.74 GiB | 快照时代记 578 MB，现已增长 |
| openbot | 0.47 GiB | 0.79 GiB | |
| QQ | 0.05 GiB | 1.08 GiB | 绝大部分已换出 |
| 其他同 UID 长尾（hermes / WebKit / quickshell 等数十进程） | 0.76 GiB | 7.52 GiB | |
| 可读部分合计 | ≈5.05 GiB | ≈16.0 GiB | |
| Windows VM（qemu，root 所有，smaps 不可读） | —（RSS 323 MB） | — | ballooning 生效中；快照时代记 520 MB |
| 其他用户桌面（Elysia / yizhu，smaps 不可读，RSS 合计 ~0.6 GiB） | — | — | |
| 全机合计（/proc 口径） | AnonPages 6.30 GiB | Swap 已用 25.13 GiB | 逻辑需求 ≈31.4 GiB |

结论：内存满不是因为「有垃圾没清」，而是因为活跃工作集（DSH 并行会话 2.7 GiB、ChatGPT 1.2 GiB、浏览器、VM……）本身就超过物理 RAM。这些页是活的，清理器动不了它们——动了就是踩「不终止/暂停用户进程」红线。

### 4.3 可执行的产品定位

**不是降数字，是消除 PSI 卡顿 + 给前台争取呼吸空间 + 诚实计量。**拆成三条可兑现的承诺（全部已有实现或已实测）：

1. **在 PSI 守卫下做安全的文件页回收**：单轮 settled 净增 +257 MiB（实测）、PSI 涨超阈值立即停（实验 B 第 0 批拦截证明守卫真实生效）。用途是系统短暂高压时给前台让路，不是永久「释放 8G」。
2. **把每一次回收的收益与代价诚实标出来**（t7 面板已实现）：settled 带符号做头条、peak 标注不可单独采信、zram 正值=回收成功的痕迹、PSI 代价、采集时刻。顺带把 free 的口径讲清楚：used 含 4.59 GiB zram 实体。
3. **永不碰进程 / 不动 swap 配置 / 不默认开 drop_caches**（仓库红线 + 全部实测遵守）。自动清理在安全策略验收前保持关闭。

同时要向用户讲明（§4.2 数据支撑）：真想让机器「变 8G」，手段是给吃内存的进程减负——DSH 并行会话、ChatGPT、浏览器标签、VM——那是任务管理器的活，不是内存清理器的活。产品可以在「为什么满」上给出诚实的归因视图，但不假装自己能关掉它们。

---

## 5. 接下来该做什么（按优先级，影响面已标注）

| # | 事项 | 影响面 | 依据 |
|---|---|---|---|
| 1 | 把「消除卡顿」做成第一入口：主窗口显式一键（现状均衡清理藏在下拉第 9 行），面板已是现成的 | 用户可感知 | t7 ff17827；t1 §4.3 |
| 2 | 「为什么满」归因视图：只读展示 top 匿名进程 + zram/swapfile 占用解释（§4.2 表就是原型） | 用户可感知 | 本文 §3-4 实测 |
| 3 | PSI / MemAvailable 常驻显示（native 已有全部读数，UI 目前只画 usage%）；附「已用含 zram 压缩数据」的口径说明 | 用户可感知 | t6 计量链路；t7 文案纪律 |
| 4 | 托盘图标 + 开机自启（上游常驻体验的核心缺口） | 用户可感知 | t1 §4.1、§4.6 |
| 5 | 从设置页 49 个禁用控件里放出清理相关少数几个（先做清理间隔/阈值，绑定安全策略验收） | 用户可感知（若放行） | t1 §4.4；AGENTS.md §2 自动清理红线 |
| 6 | 生产 gate 决策：全机 drop_caches 档走正式 ADR + 安全验收后放行，或永久标注「不适用」并从菜单摘除；跨进程档同理 | 仅内部质量（决策本身）→ 用户可感知（若放行） | t1 §3.2、§6 差距 #1/#2 |
| 7 | `balance_pulse`（memory.high）死代码处置：接进 UI 或移出编译清单，二选一，不留「编译了却够不着」的状态 | 仅内部质量 | t1 §3.3、§6 差距 #3；t6 明示未加一行 |
| 8 | 文档漂移修复：`UI_INTERACTION_MATRIX.md` 主题/语言持久化两行已过期；本文件需随每次实测更新（数字会漂） | 仅内部质量 | t1 §4.5、附录 B |
| 9 | push `cb5fb93` / `ff17827`、收口 PR #14；Wayland lane 本地无 weston 无法实跑——找 runner 或在 CI 里标 known-gap | 仅 CI | t4 未验证项；§1.5 |
| 10 | 深度清理补 30 秒稳态等待（或把 end-of-run 与 settled 的区别常驻在面板文案里） | 仅内部质量 → 用户可感知 | t7 §1.5 如实标注 |

---

## 6. 证据索引

- 能力对照与二进制取证：`docs/CAPABILITY-AUDIT.md`（commit 97d510c，350 行）。
- 真机实测与设计决定：`docs/ADR/0009-high-pressure-reclaim.md` 88-154 行（2026-11-26 追加段）。
- GUI 接线与面板：commit `ff17827`（t7）；冒烟 settled=83,484,672 B @ 2026-11-26T19:21:28+08:00。
- CI 修复与负向防假绿：commit `cb5fb93`（t4）；五个负向测试（冒充→1 / 缺失→2 / 几何→1 / 渲染→1 / 标题→1）。
- 关键源码位置：`native/balance_exec.c:92,176-190`；`native/balance_bridge.c:891-1066`；`native/self_reclaim.c:100,116`；`native/memreduct_helper.c:32,42-46`；`src/main.zm:594,1660-1665,2539-2567,2596-2651`；`zam.toml:28`。
- 本机快照命令（写作时原样可复跑）：`free -w`；`grep -E '^(MemTotal|MemAvailable|Active\(file\)|Inactive\(file\)|SReclaimable|AnonPages)' /proc/meminfo`；`cat /proc/swaps`；`cat /sys/block/zram0/mm_stat`；`cat /proc/pressure/memory`；进程匿名页按 `/proc/<pid>/smaps_rollup` 的 `Anonymous:` 分组汇总。
- 推送状态：`git branch -r --contains cb5fb93` / `git branch -r --contains ff17827` 均为空（2026-11-26 19:44 核验）。
