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

## 2. B 组：真实安装 — VERIFIED（Owner 2026-12-17 13:39 执行）

Owner 实际运行：`sudo rm /usr/local/bin/…workingset-helper` + `sudo bash scripts/install-arch.sh`
输出（原文）：`Installed. Run memreduct-zamak as a normal user (never sudo).` + 备份目录
`/var/lib/memreduct-zamak-backup/20261217-133937-152497785` + rollback 提示——事务**已提交**。

安装后实测核对（全部 11 目标）：
- GUI `/usr/bin/memreduct-zamak`：`235e0471…` → **`950c69b7…`**（0:0 755）✓
- workingset helper：新增 **`d2809f5f…`**（0:0 755）✓；workingset policy：新增 **`fb1fcc1f…`**（0:0 644）✓
- 其余 7 目标 SHA/owner/mode 与快照逐字节一致 ✓
- 旧残留 `/usr/local/bin/…workingset-helper`：已删除（Owner）✓
- 备份根 `0:0 0700` ✓（时间戳子目录 0700，非 root 不可读——权限正确）
- `pkaction --action-id …workingset --verbose`：已注册，exec.path 注解 = `/usr/libexec/memreduct-zamak-workingset-helper`，implicit any/inactive/active 全部 **auth_admin**（无 yes）✓

## 3. C 组：Polkit 真机验收 — 部分 VERIFIED，C.3 待 Owner 再点一次取消

1. **GUI 启动 VERIFIED**：普通用户启动 `/usr/bin/memreduct-zamak`（pid 1605641，/proc/exe 取证），运行 4s 无异常，正常退出。绝不 sudo。
2. **对话框出现 VERIFIED**：`pkexec /usr/libexec/memreduct-zamak-workingset-helper`（无参数——不可能执行任何回收）弹出真实认证对话框；journal `pam_unix(polkit-1:session): session opened for user root`（13:43:50 与 13:44:28 两次，每次都要求密码——auth_admin 无 keep 生效）。
3. **取消安全退出 — NOT VERIFIED（待 Owner 配合）**：两次实测 Owner 都输入了密码授权；需要再触发一次并点「取消」，预期 pkexec exit 126 且 helper 不运行（pkexec 规范 + journal 无 Executing 行）。
4. **认证成功 → helper 启动 VERIFIED**：13:43:50 与 13:44:28 两次 journal `pkexec[…]: arlune_innersea: Executing command [USER=root] [COMMAND=/usr/libexec/memreduct-zamak-workingset-helper]`；helper 因无请求参数打印 usage 并退出（exit 2）——**无请求时不做任何事的 fail-closed 行为正确**。
5. **权限与执行路径 VERIFIED**：journal `[USER=root]` + `[COMMAND=/usr/libexec/…]` 与 policy exec.path 注解一致；helper 进程属主 root（pkexec 直启，无 setuid 复制）。
6. **未授权不绕过 VERIFIED（静态+动态）**：action 三态全部 auth_admin 且无 keep（每请求必挑战，`pkaction -v` 实测）；两次连续运行均重新要求密码；helper 侧四 UID+保护审计+root 拒绝（R8-R1 A5 单元回归）。

**未对任何真实桌面应用执行 PAGEOUT**（只到授权链与 helper 启动层）。

## 4. D 组：真实回滚 — BLOCKED（命令已就绪，等 Owner 在终端执行）

真实备份时间戳已确定（`20261217-133937-152497785`），命令（请 Owner 执行）：

```bash
sudo bash /tmp/mrl-r8r4/scripts/rollback-arch.sh /var/lib/memreduct-zamak-backup/20261217-133937-152497785
```

回滚前快照已存：`docs/R8-R5-PRE-ROLLBACK-SNAPSHOT.txt`。验收点：8 个原有文件 SHA/owner/mode 与安装前快照逐字节一致；workingset helper/policy（原本不存在）被删除；`pkaction` 中 workingset 消失；无残留；rollback 输出留存。回滚失败 → 停止一切后续安装。

## 5. E 组：正式重装 — BLOCKED（依赖 D，回滚验收通过后执行）

```bash
sudo bash /tmp/mrl-r8r4/scripts/install-arch.sh
```
完成后重新核对全部目标 SHA/owner/mode + GUI 冒烟 + workingset action 重新注册。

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
