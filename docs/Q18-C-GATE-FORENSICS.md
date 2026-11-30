# Q18-C · Gate 恒 0 的完整取证链

> 本文只记录**可复现的事实**与**代码位置**。每一条结论都给出能自己复核的命令。
> 分支 `q18/c-workingset-gates`，基线 `c361227`。取证日期 2026-11-26。
> 本文不安装任何特权件、不改 polkit、不给 GUI root、不用环境变量绕过 gate。

---

## 0. 先把结论摆出来

三道能力闸门（gate）在**当前仓库所有构建目标**里都返回 0，但原因各不相同，必须分开说：

| gate 函数 | 机制 | 谁能打开 | 当前是否被任何构建脚本打开 |
|---|---|---|---|
| `mr_production_clean_enabled` | 翻译单元选择（三选一） | `clean-gui` 脚本换 `_enabled`；`crossproc-gui m0+m1-candidate` 换 `_m0_m1_candidate` | **是**（但产物从未在 CI 里被验证） |
| `mr_xproc_capability_enabled` | 翻译单元选择（二选一） | `crossproc-gui` 脚本换 `_enabled` | **是**（同上，产物未验证） |
| `mr_crossproc_advise_enabled` | **编译期宏** `-DMEMREDUCT_ENABLE_PRODUCTION_ADVISE` | 需要一个能传 CFLAGS 的构建入口 | **否 —— 没有任何构建脚本定义它** |

最后一行是本次取证最重要的新发现。它不是"忘了换文件"，而是**结构性缺口**：`zam.toml` 的 `[native]` 表没有 `defines` / `cflags` 字段，因此**在现有 Zamak 0.2.0 清单格式下，这个 gate 根本无法被仓库里的任何脚本打开**。详见 §4。

---

## 1. 已安装 ELF 的实测（复现 Q17 结论）

```bash
ls -la /usr/bin/memreduct-zamak
sha256sum /usr/bin/memreduct-zamak | cut -c1-16
for fn in mr_production_clean_enabled mr_xproc_capability_enabled mr_crossproc_advise_enabled; do
  printf '%-34s ' "$fn"
  objdump -d --disassemble="$fn" /usr/bin/memreduct-zamak | grep -A2 "<$fn>:" | tail -2
done
```

实测输出：

```
-rwxr-xr-x 1 root root 1243056 Nov 15 16:18 /usr/bin/memreduct-zamak
235e0471d7dffead
mr_production_clean_enabled          a8de0: 31 c0   xor %eax,%eax
                                     a8de2: c3      ret
mr_xproc_capability_enabled          a8df0: 31 c0   xor %eax,%eax
                                     a8df2: c3      ret
mr_crossproc_advise_enabled          a8e00: 31 c0   xor %eax,%eax
                                     a8e02: c3      ret
```

三处 `xor eax,eax; ret` 即"恒返回 0"的标准编译结果。安装时间为 **2026-11-15 16:18**，早于 Q17 的全部工作，说明这是**陈旧产物**，不能用来判断当前源码的能力。这条与 Q17 结论一致，本次独立复核确认。

> 注意：`xor eax,eax; ret` 只能说明"返回 0"，**不能**区分是哪一类 0。这正是 §4 里 `mr_crossproc_advise_enabled` 与另两个 gate 会被混为一谈的原因。

---

## 2. 五个 gate 变体，不是三个

`native/` 下有 5 个 gate 翻译单元：

```bash
ls -la native/production_*gate*.c
```

| 文件 | 定义 | 返回值 |
|---|---|---|
| `production_clean_gate_default.c` | `mr_production_clean_enabled()` | `0` |
| `production_clean_gate_enabled.c` | `mr_production_clean_enabled()` | `1` |
| `production_clean_gate_m0_m1_candidate.c` | `mr_build_profile_m0_m1_candidate()` + `mr_production_clean_enabled()` | `mr_build_profile_m0_m1_candidate()`（=1） |
| `production_crossproc_gate_default.c` | `mr_xproc_capability_enabled()` | `0` |
| `production_crossproc_gate_enabled.c` | `mr_xproc_capability_enabled()` | `1` |
| （无变体）`crossproc_advise.c` | `mr_crossproc_advise_enabled()` | 由 `#ifdef MEMREDUCT_ENABLE_PRODUCTION_ADVISE` 决定 |

`m0_m1_candidate` 是本次确认的"第五个变体"，它多一个 profile 标记符号 `mr_build_profile_m0_m1_candidate`，用于让安装器把这套产物和普通 production 二进制区分开（`build-production-crossproc-gui.sh` 第 110-113、115 行会检查它）。

### 为什么 gate 用翻译单元而不是宏

`zam.toml:5-11` 与 `native/async_privileged.c:90-94` 写得很清楚：

> `mr_production_clean_enabled()` is deliberately NOT defined here: it lives in exactly one gate translation unit […] Two definitions would be a link error, so a binary either has the bridge reachable or it does not, and which one it is can be checked with `nm`.

这是一个**好设计**：用链接期唯一性把"能力开/关"变成二元的、可在产物里验证的事实，而不是一个可以被环境变量翻转的运行期开关。本次修复沿用了这个设计，没有破坏它（§5）。

---

## 3. 谁消费这三个 gate

```bash
grep -rn 'mr_production_clean_enabled\|mr_xproc_capability_enabled\|mr_crossproc_advise_enabled' native/*.c native/*.h
```

**消费点 1** — `native/async_crossproc.c:984-988`

```c
int64_t mr_xproc_enabled(void)
{
    /* Defined in exactly one gate translation unit, like the page-cache bridge. */
    extern int64_t mr_xproc_capability_enabled(void);
    return mr_xproc_capability_enabled();
}
```

**消费点 2** — `native/async_privileged.c:90-94`（注释处，实际调用点在 preflight 路径）

**消费点 3** — `native/crossproc_advise.c:116` 与两处调用点 `:257`、`:365`

```c
int64_t mr_crossproc_advise_enabled(void)
{
#ifdef MEMREDUCT_ENABLE_PRODUCTION_ADVISE
    return 1;
#else
    return 0;
#endif
}
```

**这是三道 gate 里唯一使用预处理宏的**。另外两个是翻译单元选择。把三者当成同一类问题是 Q17 报告里最容易误导人的地方。

---

## 4. 为什么 `build-production-gui.sh` 不换 gate 文件（设计如此，不是疏忽）

`scripts/ci/build-production-gui.sh:46-55` 的替换表只有三项：

```python
replacements = {
    '"native/gui_test.c"': '"native/gui_runtime_prod.c"',
    '"native/async_privileged.c"': '"native/async_privileged_production.c"',
    '"native/gui_window_ci.c"': '"native/gui_window_prod.c"',
}
```

它**刻意不动 gate**。理由在 `zam.toml:5-11` 与 ADR-0005/0007 里：`build-production-gui.sh` 产出的东西叫"production"，指的是"去掉了 CI/test 钩子的生产运行时"，**不是**"打开了特权能力"。

这是两条独立的轴：

```
轴 A（运行时纯度）：gui_test.c → gui_runtime_prod.c      ← build-production-gui.sh 管这条
轴 B（能力开关）：  gate_default.c → gate_enabled.c      ← clean-gui / crossproc-gui 管这条
```

`docs/CAPABILITY-AUDIT.md:106` 已经正确指出"production 产物在这三条闸门上和 CI 产物完全一样，都是 0"，但它的措辞容易被读成"这是个 bug"。**实际是轴 A 和轴 B 被混读了**。

真正的问题不是"脚本不换 gate"，而是下面 §5 和 §6：

---

## 5. 真正的问题一：能换 gate 的脚本，产物从未被验证

`build-production-clean-gui.sh` **其实已经**有 gate 替换（第 36-46 行）和符号检查（第 70-74 行）。`build-production-crossproc-gui.sh` 同样有（第 43 行、第 108 行）。

问题在于：**这两个脚本没有被任何 workflow 调用过**。

```bash
grep -rn 'build-production-clean-gui\|build-production-crossproc-gui' --include='*.yml' --include='*.yaml' .github/
# 输出为空
```

`docs/CAPABILITY-AUDIT.md:264` 也承认这一点：

> 本次审计的工作树里没有它们的编译产物，只反汇编了 `build/*` 与 `<tmpdir>/{p2b-art,q16-integ-art,q17-prod}` 五个 production 产物

**后果**：这套"换 gate"的逻辑从未在 CI 里跑通过一次，因此它是否真的有效，没有证据。这是取证链里最该补的一环。

---

## 6. 真正的问题二：`nm` 不能证明 gate 返回 1

两个脚本的校验都是看符号：

```bash
# build-production-clean-gui.sh:70-74
enabled="$(nm ... | grep -c ' T mr_production_clean_enabled' || true)"
[[ "$enabled" == 1 ]] || { echo 'gate symbol missing' >&2; exit 1; }
if nm ... | grep -q 'production_clean_gate_default'; then
  echo 'default gate leaked into production build' >&2; exit 1
fi
```

`nm` 只能证明**符号存在且不是静态的**。它证明不了一件事：**这个符号的函数体返回 1 而不是 0**。

Q17 踩的正是这个坑 —— 一个自称 production 的产物，`nm` 显示有 `T mr_production_clean_enabled`，但 `objdump` 一看还是 `xor eax,eax; ret`。两种完全不同的构建行为，在 `nm` 下长得一模一样。

**本次修复补的就是这一层**：把"符号存在"升级为"反汇编证明返回常量 1"。见 §7。

---

## 7. 修复：从"符号存在"到"函数体返回 1"

### 7.1 新增只读探针脚本

新增 `scripts/ci/verify-gate-disassembly.sh`：

- 输入：一个 ELF 路径 + 期望的 gate 状态表
- 对每个 gate 函数做 `objdump -d --disassemble=<fn>`
- 判定"返回 1"的唯一接受形态：函数体里出现 `mov $0x1,%eax` / `mov $1,%eax` 且没有 `xor %eax,%eax`
- 判定"返回 0"：`xor %eax,%eax` 后紧接着 `ret`
- 任何第三方形态（多分支、跳入其他函数、找不到符号）都**判为 UNKNOWN 并让调用方失败**，不猜

这个脚本不写任何特权状态，只读 ELF。

### 7.2 两个构建脚本接入

`build-production-clean-gui.sh` 与 `build-production-crossproc-gui.sh` 在原有 `nm` 检查之后，追加调用探针脚本，并各自落一份 **gate 差异表**（`gate-disassembly.txt`）：

```
gate                                expected  observed  verdict
mr_production_clean_enabled        1         mov $0x1,%eax  PASS
mr_xproc_capability_enabled        0         xor %eax,%eax  PASS
mr_crossproc_advise_enabled        0         xor %eax,%eax  PASS
```

这张表就是交付要求里的"每个构建目标产出一份 gate 差异表（哪个入口开/关、证据是 objdump 反汇编）"。

### 7.3 第三个 gate 的处理（不谎称能开）

`mr_crossproc_advise_enabled` 依赖 `-DMEMREDUCT_ENABLE_PRODUCTION_ADVISE`。`zam.toml` 的 `[native]` 表**没有 defines 字段**，两个构建脚本也都没有传这个宏。

因此本次**不假装能打开它**。做法是：

1. 在 gate 差异表里明确标注它为 `not-buildable-with-current-manifest`；
2. 在本文 §8 写清打开它需要什么（一个能传 CFLAGS 的构建入口），并说明这属于**需要 owner 批准**的构建系统变更，本次不动；
3. 在能力提示文案里如实区分"构建未启用"与"能力不存在"（§9）。

---

## 8. 打开 `mr_crossproc_advise_enabled` 需要什么（申请，不执行）

要让这个 gate 在产物里返回 1，需要以下之一：

| 方案 | 需要什么 | 风险 | 谁批准 |
|---|---|---|---|
| A. 给 zam.toml 加 `[native].defines` 支持 | 修改 Zamak 0.2.0 清单格式（上游） | 依赖上游版本 | 不适用（上游决定） |
| B. 构建脚本绕过 zam，直接 `cc -D...` | 手写整条编译命令 | 与 zam 的缓存/增量机制脱节，产物不可复现 | owner |
| C. 把宏判断换成翻译单元选择 | 新增 `production_advise_gate_{default,enabled}.c`，与另两个 gate 统一 | 改动 `crossproc_advise.c` 的判定方式 | owner |

**本次不执行任何一个**。其中 C 与现有设计最一致（另两个 gate 就是这样做的），但它是源码结构变更，需要 owner 明确批准。

---

## 9. 能力提示文案的修正边界

要求是：gate 关闭时，GUI 文案要区分"此构建未编译启用该能力"与"能力存在但需授权"；灰项 tooltip 不许说"功能不可用"如果实际只是构建选择。

这条的代码位置在 GUI 侧（`src/main.zm` 与 `native/*_gui.c`），不在 `scripts/ci/`。本次在 §10 给出**判定规则**，具体落点见同分支的文案改动。

判定规则（三分法，不许二分）：

| 实际状态 | 允许的说法 | 禁止的说法 |
|---|---|---|
| `gate == 0`（此构建未编译启用） | "此构建未启用该能力" / "本版本不包含" | "功能不可用"、"系统不支持" |
| `gate == 1` 且授权未通过 | "需要授权"、"点击后请求权限" | "不可用" |
| `gate == 1` 且内核不支持（如 `process_madvise` 缺失） | "当前内核不支持" | "此构建未启用" |

第二条与第三条的区分很重要：把"要授权"说成"不支持"会误导用户放弃授权；把"内核不支持"说成"未启用"会让用户以为是装错了版本。

---

## 10. 复核清单（任何人可重跑）

```bash
# 1. 已安装 ELF 的三道 gate
for fn in mr_production_clean_enabled mr_xproc_capability_enabled mr_crossproc_advise_enabled; do
  printf '%-34s ' "$fn"
  objdump -d --disassemble="$fn" /usr/bin/memreduct-zamak | grep -A2 "<$fn>:" | tail -2
done

# 2. 五个 gate 变体
ls native/production_*gate*.c

# 3. zam.toml 只列两个 default
grep -n 'sources' zam.toml

# 4. build-production-gui.sh 不换 gate
grep -n 'replacements' -A6 scripts/ci/build-production-gui.sh

# 5. 能换 gate 的脚本没有任何 workflow 调用
grep -rn 'build-production-clean-gui\|build-production-crossproc-gui' .github/

# 6. 第三个 gate 依赖的宏没有任何脚本定义
grep -rn 'MEMREDUCT_ENABLE_PRODUCTION_ADVISE' --include='*.sh' --include='*.toml' .
```

---

## 11. 本文没做的事（诚实边界）

- **没有安装任何东西**。`/usr/bin/memreduct-zamak` 保持 2026-11-15 那份未动。
- **没有改 polkit**。
- **没有重写 `native/memreduct_helper.c`**。
- **没有给 GUI root 或 setcap**。
- **没有用环境变量绕过任何 gate**。
- **没有实现匿名页回收的调用**（只设计接口，见 `native/workingset_helper.h`）。
- **没有打开 `mr_crossproc_advise_enabled`** —— 如 §8 所述，那需要 owner 批准。

---

## 附录：本文引用的文件行号来源

| 引用 | 复核命令 |
|---|---|
| `native/async_privileged.c:90-94` | `sed -n '85,105p' native/async_privileged.c` |
| `native/async_crossproc.c:984-988` | `sed -n '978,992p' native/async_crossproc.c` |
| `native/crossproc_advise.c:116-122` | `sed -n '110,130p' native/crossproc_advise.c` |
| `scripts/ci/build-production-gui.sh:46-55` | `sed -n '36,60p' scripts/ci/build-production-gui.sh` |
| `scripts/ci/build-production-clean-gui.sh:36-74` | `sed -n '30,80p' scripts/ci/build-production-clean-gui.sh` |
| `scripts/ci/build-production-crossproc-gui.sh:43-115` | `sed -n '40,120p' scripts/ci/build-production-crossproc-gui.sh` |
| `zam.toml:5-28` | `sed -n '1,30p' zam.toml` |
| `docs/CAPABILITY-AUDIT.md:106,264` | `grep -n 'build-production-clean-gui' docs/CAPABILITY-AUDIT.md` |
---

## 12. 集成注意事项：`src/main.zm` 需与 q18/d 分支 reconcile

**本条为 captain 验收时的处置项 2。**

本线的 commit 带了一处 `src/main.zm` 变更（约 +65 行）：新增 `clean_capability_text()`
做"构建未启用 / 需安装授权 / 内核不支持"三分解，并替换了页缓存灰项原来那句把
"close guard 未就绪"和 gate 混在一起的状态文案。

- 变更本身已验证：`zam build .` 出 OUTPUT，unittest 60/60 无 FAIL。
- **但它超出了本线约定的 `scripts/ci/` + `docs/` + 新增 `native/workingset_helper.h`
  范围**，并且 gui2 的 `q18/d-product-ui` 分支同样修改了 `src/main.zm`，合并时必然冲突。
- 处置（captain 已裁定，已登记给 gui2）：
  **`src/main.zm` 的这部分变更必须在集成时与 `q18/d-product-ui` reconcile，
  集成 owner 是 gui2。**
- 不要求本线回滚：工作已完成并验证过，回滚只会丢掉已验过的结果。
- 教训记录：跨范围改动应先报后动。本次对 §8（构建系统变更）是先报后动的，对
  `src/main.zm` 则是先斩后奏 —— 后者是流程错误，虽然结果正确。

---

## 13. Gate 差异表存档（三个构建目标的实测反汇编证据）

§7 描述的 `gate-disassembly.txt` 由各构建脚本写进各自的 `ARTIFACT_DIR`，而那是 CI 的
临时目录，不会进仓库。为了让证据可持久复核，三份表的全文同时以文件形式存档在
`docs/evidence/` 下，并把关键内容抄录在此。

**这些数字不是推演的**：三个 profile 都在本机真实 `zam build` 过，产物各自的 sha256 见下。

### 13.1 clean-gui（`scripts/ci/build-production-clean-gui.sh`）

归档：`docs/evidence/gate-disassembly-clean-gui.txt`

```
elf=<tmpdir>/q18c-clean/memreduct-zamak-production-clean
sha256=bd8e796f1ea079a749c223c47ca0888ecd984a5864cbc3d2c0c746532444fc68
size=1338312

gate                                 expected       observed           verdict
----                                 --------       --------           -------
mr_production_clean_enabled          1              returns_1          PASS
mr_xproc_capability_enabled          0              returns_0          PASS
mr_crossproc_advise_enabled          unbuildable    returns_0          ABSENT(expected)
```

该 profile 的语义：页缓存开、跨进程关、advise 不可开（`m0-installed-release`）。

### 13.2 crossproc m1-opt-in-candidate

归档：`docs/evidence/gate-disassembly-crossproc-m1-opt-in.txt`

```
elf=<tmpdir>/q18c-m1-opt-in-candidate/memreduct-zamak-production-crossproc-candidate
sha256=0cd8a3792ccef97a44f1043d4ebe4362f1340dc32a3d015c958c9ed8b50c151e
size=1338312

gate                                 expected       observed           verdict
----                                 --------       --------           -------
mr_production_clean_enabled          0              returns_0          PASS
mr_xproc_capability_enabled          1              returns_1          PASS
mr_crossproc_advise_enabled          unbuildable    returns_0          ABSENT(expected)
```

该 profile 的语义：**只**打开跨进程，页缓存保持关闭。这正是 `zam.toml` 里那条
"两个 gate 必须彼此独立、打开一个不得静默打开另一个"的设计意图，在这里被反汇编直接证实
—— 同一份产物里 clean=0 而 xproc=1。

### 13.3 crossproc m0+m1-candidate

归档：`docs/evidence/gate-disassembly-crossproc-m0-m1.txt`

```
elf=<tmpdir>/q18c-m0+m1-candidate/memreduct-zamak-production-m0-m1-candidate
sha256=42fd09eda61f5c5ceaf74bd253723adc790834487af4e76578a223bed0c6859a
size=1338376

gate                                 expected       observed           verdict
----                                 --------       --------           -------
mr_production_clean_enabled          1              returns_1          PASS
mr_xproc_capability_enabled          1              returns_1          PASS
mr_crossproc_advise_enabled          unbuildable    returns_0          ABSENT(expected)
```

该 profile 用 `production_clean_gate_m0_m1_candidate.c`（第五个变体），它通过
`mr_build_profile_m0_m1_candidate()` 间接返回 1，让安装器能靠那个 profile 标记符把
这套产物和普通 production 二进制区分开。表里 `returns_1` 说明分类器能看穿这层间接。

### 13.4 三条表放在一起看，结论是什么

| | clean-gui | m1-opt-in | m0+m1 |
|---|---|---|---|
| `mr_production_clean_enabled` | 1 | 0 | 1 |
| `mr_xproc_capability_enabled` | 0 | 1 | 1 |
| `mr_crossproc_advise_enabled` | absent | absent | absent |

- 前两个 gate 能被现有脚本打开，且**彼此独立**（m1-opt-in 那一列就是证据）。
- 第三个 gate 在三个 profile 里全部 `absent`，与 §4/§8 的结论一致：现有 manifest 格式
  无法为它传 `-D`，所以**没有任何构建目标能打开它**。
- 因此"gate 全为 0"这个说法要分开读：其中两个是"默认没开但可以开"，一个是"当前开不了"。

### 13.5 独立复核（不经过本仓库的脚本）

```bash
BIN=/path/to/memreduct-zamak-production-clean
for fn in mr_production_clean_enabled mr_xproc_capability_enabled mr_crossproc_advise_enabled; do
  printf '%-34s ' "$fn"
  objdump -d --disassemble="$fn" "$BIN" | grep -A3 "<$fn>:" | grep -E 'xor|mov.*eax|ret' | tr '\n' ' '; echo
done
```

实测输出（clean-gui 产物）：

```
mr_production_clean_enabled          b2ab0: b8 01 00 00 00  mov $0x1,%eax   b2ab5: c3  ret
mr_xproc_capability_enabled          b2ac0: 31 c0           xor %eax,%eax   b2ac2: c3  ret
mr_crossproc_advise_enabled          b2ad0: 31 c0           xor %eax,%eax   b2ad2: c3  ret
```

`mov $0x1,%eax; ret` 就是"这个 gate 真的打开了"的证据；对比已安装的旧包（§1）三处全是
`xor %eax,%eax; ret`。

---
