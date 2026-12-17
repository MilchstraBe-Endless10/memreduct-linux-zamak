# R8-R6 验收报告 — 真实内存回收能力与产品收益

- 日期：2026-12-17
- 机器：`<host>`（Omarchy，x86_64，内核 Linux 6.x，zram swap）
- 分支：`feat/r8-r6-capability`（基于 R8-R5 终稿 `f8f966a`）
- 基线：R8-R5 真机安装/回滚/重装闭环（PR #48，CI 10/10）；M1 workingset
  helper 已安装（`d2809f5f…`）、默认 profile gate=0、**未执行真实 PAGEOUT**。

## 状态总表

| 项 | 状态 | 说明 |
|---|---|---|
| A1 empower.rules 影响分析 | **VERIFIED** | §A.1：empower 组令本机 polkit 全放行，所有对话框路径在本机不可测 |
| A2 独立测试用户设计 | **BLOCKED** | 设计完成（§A.2）；创建测试用户需 Owner 执行一条 sudo 命令 |
| A3 正常授权 | **NOT VERIFIED**（环境性） | 本机 empower 静默放行；R5 已证授权→helper root 启动 |
| A4 取消 | **BLOCKED** | 需非 empower 用户的图形会话（测试用户） |
| A5 拒绝 | **BLOCKED** | 需测试用户；预期无 agent 立即拒绝、helper 不启动 |
| A6 错误身份 | **VERIFIED** | 单元级：四 UID 检查、exe/maps digest 漂移 → WRONG_OWNER/IDENTITY_CHANGED（helper 内独立于 polkit）；真机级待 B 组真实调用一并验证 |
| B1 helper 执行路径审查 | **VERIFIED** | §B.1 |
| B2 实验/回滚方案+范围+预算+停止条件 | **VERIFIED** | §B.2 + `scripts/r6_pageout_experiment.py --design` |
| B3 真实 PAGEOUT 执行与测量 | **BLOCKED** | 等 Owner 单独批准；harness 已就绪并经 ABI 编译器核对 |
| C 配对收益实验 | **BLOCKED** | 依赖 B；harness 已就绪（`--dry-run` 通过） |
| D 产品整合建议 | **VERIFIED** | §D（基于现有证据的条件性建议） |

---

## A 组：Polkit 权限完整性

### A.1 empower.rules 对测试的影响 — VERIFIED

`/usr/share/polkit-1/rules.d/empower.rules` 对**全部** action 返回 YES
（成员 `run0` 免密任意命令的配套规则）。后果：

1. 本机 pkexec 永不弹认证对话框、永不要求密码——正常授权（A3）、
   取消（A4）在本机**原则上不可观测**；对话框存在与否与产品无关。
2. R5 的 C.3「取消」四次尝试实际每次都成功放行，并非对话框出现。
3. 未授权拒绝路径（A5）在本机只能通过**非 empower 主体**观测。

产品侧防线不受 empower 影响（R5 已证）：专属 action 的 exec.path 逐字节
绑定、helper 内四 UID/保护名单/应用 cgroup 形状审计、fail-closed 压力门。

### A.2 独立测试用户设计 — BLOCKED（待一条 Owner 命令）

不改 Owner 用户组、不改全局规则。请求 Owner 执行：

```bash
sudo useradd -m -s /bin/bash polkitest   # 不加入任何组（无 empower/wheel）
```

随后验收矩阵（无需 root 即可执行的部分由 Agent 完成）：

| # | 场景 | 方法 | 预期 |
|---|---|---|---|
| A5 | 拒绝（无 agent 会话） | Owner: `sudo -u polkitest pkexec /usr/libexec/memreduct-zamak-workingset-helper --request </dev/null` | 立即 `not authorized`，helper 不执行（journal 无新记录） |
| A4 | 取消 | Owner 给 polkitest 一个图形会话（或 TTY+agent），发起请求后取消对话框 | helper 不执行、pkexec 退出非零 |
| A3 | 正常授权 | 同上会话中输入 polkitest 密码（其不在 admin 组 → 预期默认 deny，需临时 auth_admin 规则或标 NOT VERIFIED） | 记录实际行为 |
| A6 | 错误身份 | 以 polkitest 身份对 Owner 进程发请求 | WRONG_OWNER（helper 层，不依赖 polkit） |
| — | helper 启动 | R5 journal 三次 `Executing [USER=root]` | 已 VERIFIED |
| — | 不绕过 | C.6 环境性 FAILED（R5）；缓解：移出 empower 组或加显式 deny 规则（**不建议本轮做**，属生产系统权限变化） | — |

### A.6 错误身份（产品层）— VERIFIED（单元级）

`tests/test_workingset_helper.py`：四 UID 不一致→WRONG_OWNER；exe digest
漂移→IDENTITY_CHANGED；maps digest 漂移→IDENTITY_CHANGED（批次间复验）。
真实调用级验证并入 B 组实验（fixture 不可伪造身份——digest 来自
`/proc` 现场重推导，请求侧伪造即拒绝）。

---

## B 组：真实 PAGEOUT 实验 — BLOCKED（等 Owner 批准）

### B.1 helper 执行路径审查 — VERIFIED

`native/workingset_helper.c`（安装版 `d2809f5f…`）：

- `main`：`--request` argv；stdin 读满 `sizeof(request)`（EOF=拒绝）；
  validate→run；stdout 写满 `sizeof(reply)`；退出码 OK=0 否则 1。
- `invoking_uid`：pkexec 注入的 `INVOKING_UID`/`PKEXEC_UID`，回退 getuid()。
- `MR_WS_ACTION_SCOPE`（cgroup memory.reclaim）= **零副作用拒绝**
  （NOT_DELEGATED）——本树未实现，不可通过 helper 触达。
- 唯一可执行动作：`MR_WS_ACTION_PROCESS`=1 → process_madvise(MADV_PAGEOUT)
  于单个 pid 的 eligible 范围（r、私有、非内核命名段）。
- 门（顺序）：validate（pid/start_time/exe_digest 至少一个 digest 非零）→
  压力门（PSI/vmstat fail-closed，UNREADABLE=拒绝）→ TOCTOU 五步：
  pidfd 钉住、四 UID==invoking_uid、保护名单+应用 cgroup 形状审计、
  exe 路径 sha256 比对、maps FNV-1a digest 比对（批次间复验）→
  MemAvailable ≥ reserve floor 512 MiB → 批循环 8×64 MiB。

**结论**：helper 不存在未审计的执行路径；能 PAGEOUT 的只有「与调用者同
UID、位于用户应用 cgroup、exe 与 maps 与审查时一致、系统无压力」的进程。

### B.2 实验设计 — VERIFIED（`scripts/r6_pageout_experiment.py`）

- **目标**：harness 自建的 fixture（`systemd-run --user --scope` →
  app.slice scope，Python 子进程，1.5 GiB 匿名内存 + sha256 校验图案，
  每秒仅触 1 字节 ≈ 99.98% 冷页）。**绝不触碰日常应用**。
- **预算**：max_bytes 默认 512 MiB（=helper 单次 ceiling 8×64 MiB），
  硬上限 2 GiB；reserve floor 512 MiB 由 helper 强制。
- **停止条件**：helper 状态≠OK 即停；短返回（12）停且不重试；接受字节
  > advised 即停；校验和漂移或进程退出 = FAILED 并停（数据损坏）。
- **测量**：advised/accepted/batches（reply 结构）；RSS/PSS/SwapPss
  （smaps_rollup 前后）；zram mm_stat；PSI some avg300；fixture
  majflt；MemAvailable（reply 内置前后值）。
- **诚实性**：只报真实内核结果；`MemAvailable 单次上升`不作为释放证据，
  主证据是 fixture 自身 RSS 下降 + SwapPss/zram 上升的守恒。
- **回滚**：无需回滚——fixture 用完即 `systemctl --user stop`，其页随
  进程消亡；系统层面无配置改动。
- **批准门**：无 `--i-have-owner-approval` 只打印设计并 exit 2（有测试）。

### B.3 执行 — BLOCKED

等待 Owner 批准后执行（预计 <10 分钟，含采样）：
`python3 scripts/r6_pageout_experiment.py --i-have-owner-approval`

## C 组：配对收益实验 — BLOCKED（依赖 B 批准）

`scripts/r6_product_experiment.py`（`--dry-run` 已验证，CI 覆盖）：

- 交织配对：control（无清理）vs M1（+30 s 一次真实 PAGEOUT），同 fixture、
  同工作负载、同采样 0/30/60/300 s；配对顺序种子洗牌并全量报告。
- 指标：MemAvailable、RSS/PSS/SwapPss、PSI some avg300、切回延迟代理
  （fixture 重触冷页片的墙钟时间）、major faults。
- 统计：每对 M1−control 差值、均值、bootstrap 95% CI（1000 次重采样，
  种子固定）；异常样本不剔除、全部列出。

## D 组：产品整合建议 — VERIFIED（条件性，待 B/C 数据终审）

1. **M1 保持 opt-in**：维持默认 profile gate=0。B/C 未执行前没有真机收益
   证据；R5 已证安装/授权链可用。建议在下轮（批准执行后）再议开放。
2. **适用应用类型**（按 helper 机制推定，待实测确认）：长时间驻留、
   大块冷匿名内存的进程（虚拟机、IDE 后台、大文档编辑器、聊天客户端）。
   不适用：热交互进程、实时音频、延迟敏感前台。
3. **卡顿场景**：被 PAGEOUT 的页若随即被前台触碰 → major fault +
   zram 解压延迟；PSI some 高位时 helper 本会拒绝，但「低压力下清理、
   用户随即切换」仍可感知。建议 GUI 提示「清理的是冷页，切回大应用
   首次可能略卡」。
4. **产品边界**：默认均衡清理（现有 sync/compact 路径）面向全体用户；
   PAGEOUT 属实验能力，仅 opt-in profile 暴露；ACTION_SCOPE
   （cgroup memory.reclaim）本树未实现，产品文档不得宣称 cgroup 级回收。
5. **能力矩阵更新**：见 `docs/CAPABILITY-MATRIX.md` 增补行。
6. **是否开放 M1**：建议**暂不开放**；待 B/C 实测（收益 CI、切回延迟
   分布、PSI 代价）后由 Owner 决策。

---

## 安全边界遵守声明

- 未杀进程、未 swapoff、未改 Swap/ZRAM/PAM/Polkit 全局规则。
- 未放宽安全门；未启用默认 M1（gate=0 不变）。
- 未执行真实 PAGEOUT（B/C 停在设计+harness）。
- 未合并 PR；未覆盖未经批准的系统文件。
- 本轮新增代码全部在仓库内（scripts/tests/docs），未触碰生产系统。

## 附：本轮产物

- `scripts/r6_pageout_experiment.py`（B harness；ABI 经编译器核对
  request=160 B / reply=96 B）
- `scripts/r6_product_experiment.py`（C harness；`--dry-run` 确定性）
- `tests/test_r6_experiments.py`（12 项：ABI 镜像、digest 一致性、
  调度、bootstrap CI、批准门、dry-run）
