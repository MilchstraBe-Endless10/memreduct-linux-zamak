# R8-M1-INSTALL-PLAN（M1 opt-in candidate 安装计划）

- 依据：R8-R3 复审任务 E；安装器：`scripts/install-arch.sh`（R8-R3 事务版，850b194+R3 提交）
- 执行前提：**Owner 明确批准后**才运行 `sudo bash scripts/install-arch.sh`（R8-R3 权限边界：本轮未执行任何系统安装）
- 基线：`feat/r8-integration` @ `8aee631c`；R1 @ `850b194`；R3 分支 `feat/r8-r3-hardening`

## 1. 安装目标（--manifest 输出，共 10 项）

| # | 目标路径 | 权限/属主 | 本机现状（安装前实测） | 新内容 SHA-256 |
|---|---|---|---|---|
| 1 | `/usr/bin/memreduct-zamak` | 0755 root:root | 已装 `235e0471d7dffead…`（旧 GUI） | `950c69b7a8a447b0…`（默认 GUI，见 §7） |
| 2 | `/usr/libexec/memreduct-zamak-helper` | 0755 root:root | 已装 `b0652c8a…`（与仓库一致） | `b0652c8ac3ae70576e39b71fbdcd047a7c57f23873fec2e45b1b691b34c45a5e` |
| 3 | `/usr/share/applications/memreduct-zamak.desktop` | 0644 root:root | 已装 `9a6ffadd…`（一致） | `9a6ffaddfb67cb57…`（不变） |
| 4 | `/usr/share/licenses/memreduct-zamak/LICENSE` | 0644 root:root | 已装 `3972dc97…`（一致） | `3972dc9744f6499f…`（不变） |
| 5 | `/usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md` | 0644 root:root | 已装 `05032acf…`（一致） | `05032acf641558a9…`（不变） |
| 6 | `/usr/share/polkit-1/actions/io.github.…zamak.policy`（action: **…zamak.pagecache**） | 0644 root:root | 已装 `1f4eced3…`（一致） | `1f4eced31a2c8da2…`（不变） |
| 7 | `/usr/libexec/memreduct-zamak-crossproc-helper` | 0755 root:root | 已装 `bfc8fbd9…`（一致） | `bfc8fbd997d0020e75a4fe22b57d2f545d09f1f49d21954270b4ca4623bfc905` |
| 8 | `/usr/share/polkit-1/actions/io.github.…zamak.crossproc.policy` | 0644 root:root | 已装 `c02d7f49…`（一致） | `c02d7f49ea9606f5…`（不变） |
| 9 | `/usr/libexec/memreduct-zamak-workingset-helper` | 0755 root:root | **未安装** | `d2809f5fb6562e3e9b77188b7016d7d48fd1674ed41e3e74594bcf25f53c5c71` |
| 10 | `/usr/share/polkit-1/actions/io.github.…zamak.workingset.policy` | 0644 root:root | **未安装** | `fb1fcc1f2f40cc77…`（完整 SHA 由安装时备份记录核对） |

M1 实际增量 = #1（GUI 换新）+ #9/#10（workingset 专属 action 链）。其余 7 项安装前后逐字节相同（事务器会备份并复验）。

## 2. Polkit action

- 专属 action：`io.github.milchstrasse_endless10.memreduct.zamak.workingset`
  - `exec.path` = `/usr/libexec/memreduct-zamak-workingset-helper`（preflight 逐字节校验）
  - defaults：`allow_any=no / allow_active=auth_admin / allow_inactive=no`（无任何 `yes`）
- crossproc 专属 action（已装，不改动）：`io.github.milchstrasse_endless10.memreduct.zamak.crossproc`
- 页面缓存 M0 action（已装，不改动）：`io.github.milchstrasse_endless10.memreduct.zamak.pagecache`（R5 勘误：曾误写为无后缀 `…zamak`）
- 安装后验证：`pkaction --action-id <id> -v` 各自可查询，且 `exec.path` 注解与 §1 表一致。

## 3. 备份与回滚

```bash
# 安装（需要 root；安装前会打印 backup 目录）
sudo bash scripts/install-arch.sh
#  → 备份目录（root:root 0700）：/var/lib/memreduct-zamak-backup/<UTC时间戳>/
#     manifest.txt（existed|target|owner|mode|sha256）、sha256sums.txt、files/

# 独立回滚（不是 uninstall；恢复安装前精确状态）
sudo bash scripts/rollback-arch.sh /var/lib/memreduct-zamak-backup/<时间戳>

# 查看某次备份内容
sudo cat /var/lib/memreduct-zamak-backup/<时间戳>/manifest.txt
sudo cat /var/lib/memreduct-zamak-backup/<时间戳>/sha256sums.txt

# 完全移除（另一条路径，不用于回滚）
sudo bash scripts/uninstall-arch.sh
```

## 4. 安装失败处理

1. **预检失败**（目录缺/符号链接/属主或权限漂移/policy action 不匹配）：发生在任何写入之前，系统无变化。
2. **备份自检失败**：删除半成品备份 + staging，退出 1，系统无变化。
3. **安装中途失败**（磁盘满/权限/注入测试）：EXIT trap 自动恢复全部被替换文件（逐字节 SHA 校验）并删除新出现的文件；恢复失败则打印 `FAIL restore incomplete` 与手动回滚命令，退出 1。
4. **装后复验失败**（SHA/属主/权限/policy 注解/pkaction 查询）：同样触发恢复。
5. **回滚自身失败**：`rollback-arch.sh` 逐条报告失败目标并以非零退出，绝不静默继续；备份目录损坏（SHA 不符/缺 manifest/权限非 0700）时拒绝执行（exit 2）。

## 5. 隔离测试身份

- 沙盒：`MEMREDUCT_ZAMAK_INSTALL_PREFIX=<tmp>/sandbox` + mock `pkexec`/`pkaction`（`PATH` 前置）。
  - 全部 /usr 目标重定向前缀下；属主期望 = 当前测试用户；无需 root。
  - 回滚沙盒用同一环境变量（`rollback-arch.sh` 同样接受）。
- 中断注入：`MEMREDUCT_ZAMAK_TEST_FAIL_AT_TARGET=<prefix>/usr/share/applications/memreduct-zamak.desktop`（在计划中恰好一步注入失败，验证 trap 恢复）。
- 目标进程身份：全部回收动作只允许指向测试自建的 cgroup（`user@<uid>.service/app.slice/…`）内的本工具派生进程；helper 四 UID + 保护进程审计 + root 拒绝（R8-R1 A5）保持生效。
- 真实 PAGEOUT 约束：真机验收只允许对测试 fixture 进程执行，且必须由 Owner 单独批准（本 R3 轮未执行）。

## 6. 测试预算与压力停止条件

- 每轮沙盒安装/回滚测试 ≤ 5 次/分支；超出说明机制不稳定，停止实验转缺陷修复。
- 真机安装演练（若获批准）：最多 1 次安装 + 1 次回滚 + 1 次重装；连续两次失败即停止并保留现场报告。
- 运行时压力停止条件（任何回收请求）：
  - MemAvailable < reserve(512 MiB) + 单批 → 拒绝；
  - PSI some avg300 > 阈值 / swap-in 活跃 / zram 高水位 → 压力门拒绝（fail-closed）；
  - process_madvise 短/零/负返回 → 立即停止、不重试（R8-R3 A，状态 `short-return`）；
  - 同一请求第二次遇到 EAGAIN/短返回 → 本次会话不再自动发起（无自动重试原则）。

## 7. 产物与 gate 核对（R8-R3 D，本机实测 2026-12-16）

| 产物 | SHA-256 | 核对 |
|---|---|---|
| 默认生产 GUI `build/memreduct_zamak-39163540…` | `950c69b7a8a447b0711b03bc5c67daf5bf7c7b3df15c701f87e1b95bfba95c06` | `mr_production_clean_enabled`=0、`mr_workingset_gui_enabled`=0（反汇编 `xor eax,eax; ret`）；无 `mr_build_profile_m0_m1_candidate` 符号 → **默认构建不启用 M1** |
| M1 opt-in candidate GUI `artifacts/p3c-crossproc/memreduct-zamak-production-crossproc-candidate` | `8a2883bcad37e6276f84db421ab365c1c0355dca7a1b066a5c06a03c4d95966b` | 4/4 gate 反汇编 PASS：clean=0、xproc_cap=1、advise=1、workingset_gui=1 |
| M0 helper | `b0652c8ac3ae70576e39b71fbdcd047a7c57f23873fec2e45b1b691b34c45a5e` | 与本机已装版本一致 |
| Crossproc helper | `bfc8fbd997d0020e75a4fe22b57d2f545d09f1f49d21954270b4ca4623bfc905` | 与本机已装版本一致；协议 marker `MR_XPROC_PROTOCOL_ABI=4;` |
| Workingset helper | `d2809f5fb6562e3e9b77188b7016d7d48fd1674ed41e3e74594bcf25f53c5c71` | 协议 marker `MR_WORKINGSET_PROTOCOL_ABI=1;`；candidate 内副本 SHA 一致 |

验证命令记录：`zam check .` OK；`zam test .` 180/0；`python3 -m unittest discover -s tests` → 1074 OK（skip 6 / expected-fail 1）；`bash -n` 全通过。
