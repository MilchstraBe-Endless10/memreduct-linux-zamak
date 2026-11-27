# Q18 五分支 docs 本机路径脱敏清单（t18，审计基线）

- 执行：kernelA（t18），2026-11-27
- 范围：worktrees/q18-{a,b,c,d,e} 的 docs/*.md；只动路径，不动数字与结论
- 扫描判据：`grep -rn "/home/\|/mnt/Server" docs/ --include="*.md"`（本清单文件自身豁免）
- 结果：五分支该 grep 全部零命中（见 §3 复核）
- 红线遵守：无 push；无代码文件改动；无文档删除

## 1. 占位符映射（全分支统一）

| 原路径 | 占位符 | 性质 |
|---|---|---|
| `/home/arlune_innersea/.codex/worktrees/q16-clean` | `<q16-audit-worktree>` | 本机 worktree 自引用（auditor2 未达项#8 主点；PRODUCT-STATUS/CAPABILITY-AUDIT 基线行） |
| `/home/<user>/.local/state/memreduct/balanced-last.txt` | `<user-state-dir>/memreduct/balanced-last.txt` | 状态文件路径（原文已含 `<user>` 占位但 `/home/` 前缀仍命中扫描判据） |
| `/tmp/hdr`、`/tmp/g.log`、`/tmp/p2b-art/`、`/tmp/q16-integ-art/`、`/tmp/q17-prod/`、`/tmp/q18c-*` | `<tmpdir>/…` | 取证/编译临时产物路径，均为方法描述，非敏感数据 |

## 2. 逐文件替换对照（23 文件 / 48 处替换：a/b/d 各 8，c 13，e 11）

### q18-a（q18/a-capacity-ledger）— 4 文件
| 文件:行 | 前 → 后 |
|---|---|
| CAPABILITY-AUDIT.md:4 | `审计对象：worktree /home/arlune_innersea/.codex/worktrees/q16-clean` → `审计对象：worktree <q16-audit-worktree>` |
| CAPABILITY-AUDIT.md:264 | `只反汇编了 build/* 与 /tmp/{p2b-art,q16-integ-art,q17-prod}` → `…与 <tmpdir>/{p2b-art,q16-integ-art,q17-prod}` |
| CAPABILITY-AUDIT.md:93-95 | 表内 `/tmp/p2b-art/`、`/tmp/q16-integ-art/`、`/tmp/q17-prod/` → `<tmpdir>/…` |
| PRODUCT-STATUS.md:4 | `基线：worktree /home/arlune_innersea/.codex/worktrees/q16-clean` → `基线：worktree <q16-audit-worktree>` |
| Q16_A_ACTION_RECORD.md:161 | `可复制：/home/<user>/.local/state/memreduct/balanced-last.txt …` → `可复制：<user-state-dir>/memreduct/balanced-last.txt …` |
| Q16_GUI_CLICK_RECIPE.md:21 | `nohup <binary> > /tmp/g.log 2>&1 &` → `nohup <binary> > <tmpdir>/g.log 2>&1 &` |

### q18-b（q18/b-file-reclaim）— 4 文件
与 q18-a 完全相同的 4 文件 6 类替换（同一上游文件，行号一致）。

### q18-c（q18/c-workingset-gates）— 6 文件
q18-a 的 4 文件之外，另含 C 线证据 2 文件：
| 文件:行 | 前 → 后 |
|---|---|
| Q18-C-GATE-FORENSICS.md:158 | `只反汇编了 build/* 与 /tmp/{p2b-art,q16-integ-art,q17-prod} 五个 production 产物` → `…与 <tmpdir>/{p2b-art,q16-integ-art,q17-prod} 五个 production 产物` |
| Q18-C-GATE-FORENSICS.md:342 | `elf=/tmp/q18c-clean/memreduct-zamak-production-clean` → `elf=<tmpdir>/q18c-clean/memreduct-zamak-production-clean` |
| Q18-C-GATE-FORENSICS.md:360 | `elf=/tmp/q18c-m1-opt-in-candidate/…` → `elf=<tmpdir>/q18c-m1-opt-in-candidate/…` |
| Q18-C-GATE-FORENSICS.md:380 | `elf=/tmp/q18c-m0+m1-candidate/…` → `elf=<tmpdir>/q18c-m0+m1-candidate/…` |
| Q18-C-WORKINGSET-HELPER-DESIGN.md:186 | `-o /tmp/hdr \` → `-o <tmpdir>/hdr \` |

### q18-d（q18/d-product-ui）— 4 文件
与 q18-a 完全相同。

### q18-e（q18/e-audit-ci）— 5 文件
q18-a 的 4 文件之外，另含审计终报 1 文件：
| 文件:行 | 前 → 后 |
|---|---|
| Q18-E-AUDIT-FINAL.md:148 | `…基线行的 /home/arlune_innersea/.codex/worktrees/q16-clean 引用）+ C 线证据文件头含 /tmp 产物路径` → `…基线行的 <q16-audit-worktree> 引用）+ C 线证据文件头含 /tmp 产物路径` |
| Q18-E-AUDIT-FINAL.md:155 | `…(a) /tmp/q18c-clean/`(后缀截断引用) → `<tmpdir>/q18c-clean/`；`/tmp/q18c-m1-opt-in-candidate/` → `<tmpdir>/q18c-m1-opt-in-candidate/` |

注：Q18-E-AUDIT-FINAL.md:148 行内的「/tmp 产物路径」字样是问题描述文字（无具体路径），保留不动。

## 3. 复核（提交后跑）

```
grep -rn "/home/\|/mnt/Server" worktrees/q18-*/docs/ --include="*.md" | grep -v DESENSITIZATION-CHECKLIST
# 期望：无输出
```

## 4. 每分支 commit

各分支一个独立 commit：`docs: desensitize local paths for publication`，SHA 见各分支 `git log -1`（t18 报告随卡附）。
