# R8-R5 真机安装/授权/回滚/重装验收报告

- 分支：`feat/r8-r5-acceptance`（基于 `feat/r8-r4-transaction` @ `eb47c1e`，即 R1+R3+R4 全部修复的顶端）
- 日期：2026-12-16；机器：Starwhisper（Omarchy，x86_64，内核 7.2.15-1-omarchy，zam 0.2.0）
- 远端状态（已刷新）：`main` @ `0ae2100`（任务书所写 99c3ccf 已过期，如实记录）；PR #45/#46/#47 全部 OPEN 未合并
- 状态定义：**VERIFIED**（本机实测证据）/ **FAILED** / **NOT VERIFIED** / **BLOCKED**（等 Owner 授权，见 §5）

---

## 1. A 组：安装前检查 — 全部 VERIFIED

| 项 | 结果 | 证据 |
|---|---|---|
| A1 系统版本/架构 | VERIFIED | Omarchy x86_64，内核 7.2.15-1-omarchy，zam 0.2.0（`zam --version`） |
| A2 安装目标清点 | VERIFIED | 11 项目标逐一核对（含 uninstall manifest 的 /usr/local/bin 遗留项），见 `docs/R8-R5-PRE-INSTALL-SNAPSHOT.txt` |
| A3 现有文件 SHA/owner/mode | VERIFIED | 8 个已存在文件：`235e0471…`(GUI,0:0,755)、`b0652c8a…`(M0)、`bfc8fbd9…`(crossproc)、`9a6ffadd…`(desktop)、`1f4eced3…`(M0 policy)、`c02d7f49…`(crossproc policy)、`3972dc97…`(LICENSE)、`05032acf…`(notices)——除 GUI 外全部与 R4 构建逐字节一致；GUI 已过期（→ 将换新为 `950c69b7…`） |
| A4 Polkit action | VERIFIED | `pkaction` 实际注册：`.zamak.pagecache`、`.zamak.crossproc`；`.zamak.workingset` 未注册（policy 未装，符合预期）。勘误：M0 action 真实 id 是 `…zamak.pagecache`，R3 报告写成 `…zamak`（笔误），install-arch.sh 代码不受影响 |
| A5 备份目录 | VERIFIED | `/var/lib/memreduct-zamak-backup` 不存在（首次事务安装，符合预期）；rollback 对不存在备份正确拒绝（实测 `rollback-arch.sh …/no-such-backup` → exit 2 + 明确 FAIL） |
| A6 回滚脚本预检 | VERIFIED | 缺失/损坏备份的拒绝路径已实测（exit 2）；对"本次备份"的识别将在 D 组真机验证 |
| A7 安装前快照 | VERIFIED | `docs/R8-R5-PRE-INSTALL-SNAPSHOT.txt`（11 目标 SHA/owner/mode + pkaction 列表 + 备份根状态） |

### ⚠ 安装前新发现（需随授权一并处理）

`/usr/local/bin/memreduct-zamak-workingset-helper` 存在 **12 月 9 日的旧版残留**（root:root 0755，26536 字节，协议 ABI=1，无测试标记）。这是 A6 改路径（/usr/local/bin → /usr/libexec）之前的安装遗留：
- 风险：低——它不注册任何 Polkit action；专属 action 的 exec.path 指向 /usr/libexec；pkexec 通用 fallback 直调它仍需 admin 认证。
- 处置建议：随真机安装授权一并执行 `sudo rm /usr/local/bin/memreduct-zamak-workingset-helper`（该路径在 uninstall manifest 中仅作为遗留清理列出，本次安装计划不写它）。

## 2. B 组：真实安装 — BLOCKED

等 Owner 执行明确授权后运行（命令已备好，install-arch.sh 为事务版，含备份/自动恢复/装后全量复验）：

```bash
cd /tmp/mrl-r8r4 && sudo bash scripts/install-arch.sh
# 预期：备份目录 /var/lib/memreduct-zamak-backup/<时间戳>/（root:root 0700）
# GUI 235e0471→950c69b7；新增 workingset helper d2809f5f… + workingset policy
# 其余 7 目标不变；装后打印 backup 位置与 rollback 命令
```

将逐项记录：每目标安装前后 SHA/owner/mode、GUI 与 helper 实际路径、`pkaction --action-id … -v` 查询结果、事务最终状态（committed/回滚）。任何验证失败立即停止。

## 3. C 组：Polkit 真机验收 — BLOCKED（依赖 B）

计划（获授权后执行，不降低任何权限门槛）：
1. GUI 正常启动（普通用户 `memreduct-zamak`，绝不 sudo）；
2. 触发需要权限的操作 → Polkit 认证对话框出现（**对话框由 Owner 在系统界面完成**）；
3. 取消认证 → GUI 显示授权取消，helper 未启动（实测辅助：journal + 结果页状态）；
4. 认证成功 → helper 以 root 在 `/usr/libexec/memreduct-zamak-workingset-helper` 启动（ps/journal 取证）；
5. helper 执行路径与权限核对（/proc/<pid> 取证或 journal 回执）；
6. 未授权请求不绕过：以非授权会话发起 → 拒绝（预期 NOT-DELEGATED/授权拒绝）。

**不对真实桌面应用执行 PAGEOUT**：验收只到授权链与 helper 启动层；如需 pageout 演练，仅对测试自建 cgroup 内的 fixture 进程执行。

## 4. D 组：真实回滚 — BLOCKED（依赖 B/C）

```bash
sudo bash scripts/rollback-arch.sh /var/lib/memreduct-zamak-backup/<时间戳>
```

验收点：8 个原有文件 SHA/owner/mode 与快照逐字节一致；workingset helper/policy（原不存在）被删除；polkit 注册状态恢复（workingset 不再可查）；无残留 helper；rollback 自身 sha 校验输出留存。回滚失败 → 停止一切后续安装并保留现场。

## 5. E 组：正式重装 — BLOCKED（依赖 D）

再次 `sudo bash scripts/install-arch.sh`，确认 GUI/helper/policy 全部正常（装后复验全绿 + GUI 冒烟）。

## 6. 汇总

| 组 | 状态 |
|---|---|
| A 安装前检查 | **VERIFIED**（含 1 项新发现：/usr/local/bin 旧残留，处置建议已列） |
| B 真实安装 | **BLOCKED**（等 Owner 授权） |
| C Polkit 真机 | **BLOCKED**（依赖 B；对话框由 Owner 完成） |
| D 真实回滚 | **BLOCKED**（依赖 B） |
| E 正式重装 | **BLOCKED**（依赖 D） |

FAILED：无。NOT VERIFIED：无（本轮所有可安全执行项都已实际执行）。

## 7. 请求 Owner 授权（一次性，含三条命令）

```bash
# 1) 清理旧残留（在快照中已记录，恢复路径不需要它）
sudo rm /usr/local/bin/memreduct-zamak-workingset-helper
# 2) 真实安装（事务版：自动备份/失败自动恢复/装后全量复验）
cd /tmp/mrl-r8r4 && sudo bash scripts/install-arch.sh
# 3) 真机回滚演练（安装验证通过后）
sudo bash scripts/rollback-arch.sh /var/lib/memreduct-zamak-backup/<打印出的时间戳>
```

批准后我将依次执行 B/C/D/E 并以实测证据更新本报告；C 组的 Polkit 对话框需要您在屏幕上亲自完成（取消一次 + 授权一次）。
