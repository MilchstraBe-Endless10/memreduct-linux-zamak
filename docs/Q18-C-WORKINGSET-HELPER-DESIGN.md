# Q18-C · workingset helper 设计（只设计，不安装、不实现调用）

> 对应接口：`native/workingset_helper.h`。那是一个**只有声明、没有定义**的头文件。
> 本文说明它为什么这么设计、拒绝做什么、以及在什么条件下会主动停手。
>
> **状态：已实现（本树内未安装、未改 polkit、未接 GUI）。**
> 分支 `q18/c-workingset-gates`，基线 `c361227`，设计 2026-11-26；实现 2026-11-27（HEAD `05a3659` 之后的工作树提交）。

---

## 0. 一句话

把"回收匿名页"这件事从 GUI 手里拿走，交给一个**每次请求起一个进程、跑完就退、只肯做封闭枚举里那几件事、拒绝一切调用方给的路径**的 root-owned helper；并且明确写下它在**什么情况下必须拒绝**，而不是"尽量试试"。

---

## 1. 为什么需要它

现有三个 gate 里，`mr_production_clean_enabled`（页缓存）与 `mr_xproc_capability_enabled`（跨进程）打开后都走 pkexec + 固定 helper。匿名页回收（`process_madvise` + `MADV_PAGEOUT`）是第三条路，目前**只有接口没有实现**，Q18 只要求设计。

设计约束来自项目硬规矩（`AGENTS.md` §2）：
- 不得让整个 UI 使用 root；
- 不得把动态任意命令、文件路径或 shell 参数传给特权 helper；
- 不得承诺零 CPU/I/O/延迟影响。

这三条直接决定了下面 §3 的形态。

---

## 2. 形态：一次一进程，不是守护进程

| 维度 | 选择 | 理由 |
|---|---|---|
| 生命周期 | pkexec 起 → 处理一个请求 → `exit` | 不常驻就没有长期持有的特权；没有 socket、没有队列、没有 state 可被耗尽 |
| 所有权 | `root:root`，`0755`，固定安装路径 | 与 `memreduct_helper.c` 同一套安装纪律，不新增 setcap |
| 调用入口 | 固定 argv 形状，无 shell | 不接受 `sh -c`、不接受管道、不接受 `--exec=` |
| 协议 | `struct mr_workingset_request` 定长结构 + `MR_WORKINGSET_PROTOCOL_VERSION` | 版本不匹配直接拒，与 `MR_XPROC_PROTOCOL_VERSION` 同一模式 |
| 权限来源 | pkexec 交互授权 | **不改 polkit 规则**；每次操作仍需用户当场授权 |

**为什么不用 socket/daemon**：常驻进程会引入"第一请求授权后，后续请求复用该授权"的窗口。一次一进程让每次操作都必须重新过 pkexec，这与"不静默"的要求一致。

---

## 3. 拒绝做什么（设计上的硬边界）

`native/workingset_helper.h` 里每一条都对应这里一条：

| 禁止 | 头文件里的体现 |
|---|---|
| 不接受调用方给的**可执行路径** | `exe_digest[32]` 是摘要，helper 自己比对 `/proc/<pid>/exe`；没有 path 字段 |
| 不接受调用方给的 **cgroup 路径** | `app_scope[64]` 是名字，必须匹配 `^app-[A-Za-z0-9._-]+$`，路径由 helper 自己拼 |
| 不接受**任意 offset/size** | 没有 offset 字段；只有 `max_bytes` 预算 |
| 不接受**任意信号或 action 字符串** | `action` 是闭枚举 `MR_WS_ACTION_PROCESS / SCOPE` |
| 不接受调用方自报的 **uid** | `caller_uid` 只是"声明"，helper 用 pkexec 报的真实 uid 覆盖它 |
| 不能**抬高自己的上限** | `MR_WORKINGSET_MAX_BYTES_HARD` 等是编译期常量 |

`caller_uid` 字段的注释写得很直白：**"the helper never reads uid from the request alone"**。这一点很容易被后来的实现者写错——把请求里的 uid 当权威就是提权漏洞。

---

## 4. 执行前的复核（TOCTOU 防护）

选择 target 和执行之间有时差，进程可能已经换了。helper 必须在**第一次写之前**重新确认一遍：

```
1. pidfd_open(pid)                 → 拿不到 = 目标已消失（TARGET_GONE）
2. /proc/<pid>/stat 第 22 字段     → start_time 必须与请求一致（否则同一 pid 被复用）
3. /proc/<pid>/status 的 Uid       → 必须等于 pkexec 报的 uid（否则 WRONG_OWNER）
4. /proc/<pid>/exe 求 SHA-256      → 必须等于 exe_digest（否则 IDENTITY_CHANGED）
5. 重算 mapping 摘要               → 必须等于 scope_hash/region_digest
6. 上面的 1-5 全过 → 才允许第一次 process_madvise
```

**为什么用 pidfd 而不是只存 pid**：pid 会被内核回收复用。`pidfd_open` 拿到的句柄绑定的是那一次进程实例，pid 复用后句柄不会指向新进程。`start_time` 是第二道保险。

**为什么 exe 要比摘要**：用户在看的是"我批准回收这个程序"，如果那一刻程序被替换（升级、或恶意覆盖），摘要不匹配就必须拒，不能让用户批准的意图被挪用到另一个二进制上。

---

## 5. 预算与限量（helper 侧强制，不靠 GUI 自觉）

| 限制 | 常量 | 凭什么这么定 |
|---|---|---|
| 单次字节上限 | `MR_WORKINGSET_MAX_BYTES_HARD = 1 GiB` | 与 M0+M1 候选文档里 256 MiB / 512 MiB / 1 GiB 的选择一致，1 GiB 是天花板 |
| 批次上限 | `MR_WORKINGSET_MAX_BATCHES = 64` | 有界循环；64 × 64 MiB = 4 GiB 的名义上限，实际被字节上限压住 |
| 单批大小 | `MR_WORKINGSET_BATCH_BYTES = 64 MiB` | 让每批之间有机会检查压力门 |
| 保留水位 | `reserve_bytes`（调用方给，helper 执行） | 低于 MemAvailable 就停，见 §6 |

超出硬上限时返回 **`MR_WS_BUDGET_REFUSED`（7），不是静默截断**。静默截断会让 GUI 显示的数字与实际执行不符——那正是本项目要避免的"数字不诚实"。

---

## 6. 受控模拟边界：什么情况下必须拒绝或保守停止

这是本次交付里最需要写清楚的一节。本机当前就是高压状态，所以这些阈值不是假设：

**实测基线（2026-11-26，本机）**

```
zram0:  DISKSIZE 15.4G   DATA 14.1G   MEM 4.6G     → 数据占用 ≈ 98.3%
free:   total 15Gi  used 14Gi  available 1Gi
PSI:    some avg10=3.83 avg60=6.01 avg300=7.88
        full avg10=2.95 avg60=4.67 avg300=6.25
```

在这样的机器上，"再压一点"可能直接把系统推进更深的卡顿。所以 helper 有三道自停门：

### 门 1 · zram 接近满 → `MR_WS_PRESSURE_ZRAM_NEAR_FULL`

判定：任一 zram swap 设备的 `data / disksize ≥ 90%`（本机 98.3% → 触发）。

**为什么拒绝而不是继续压**：zram 空间见底时，新的匿名页无处可去，内核会转向磁盘 swap 或直接 OOM。此时 `MADV_PAGEOUT` 不是在帮忙，是在加速恶化。

### 门 2 · 磁盘 swap 有实际换入流量 → `MR_WS_PRESSURE_DISK_SWAP_ACTIVE`

判定：非 zram 的 swap 设备上 `pswpin` 持续增长（读数差 > 0）。

**为什么区分磁盘与 zram**：把冷页压进 zram 是本机常态且代价低；把页写进磁盘 swap 是 I/O 等待，会把"消除卡顿"变成"制造卡顿"。两种 swap 混在一起看会得出错误结论。

### 门 3 · PSI 已经高 → `MR_WS_PRESSURE_PSI_HIGH`

判定：`/proc/pressure/memory` 的 `some avg300 > psi_stop_centi`（请求里给，默认建议 1000 = 10%）。

本机 `full avg300=6.25`，距离 10% 不远。**这条门的意义是：系统已经在因内存而停顿时，不要再用一次批量回收去加深它。**

### 门 4 · MemAvailable 会跌破保留水位 → `MR_WS_PRESSURE_MEMAVAIL_FLOOR`

判定：批次之间检查，若 `MemAvailable - 本批已用 < reserve_bytes` 就停，返回 `MR_WS_PARTIAL`。

本机 `available ≈ 1 GiB`，所以默认 `reserve_bytes` 不能设成 0。

### 停手的表现方式

三种结果必须能被 GUI 区分，不能都显示成"没有可回收的"：

| 状态码 | GUI 该说的话 |
|---|---|
| `MR_WS_PRESSURE_REFUSED` (8) + reason | "系统当前内存压力过高（原因：zram 已满 98%），已停止" |
| `MR_WS_BUDGET_REFUSED` (7) | "请求超过单次上限 1 GiB" |
| `MR_WS_PARTIAL` (9) | "回收了 X，因保留水位不足提前停止" |

把"因压力停手"说成"无事可做"是谎报；这正是 Q17/Q18 反复强调要避免的。

---

## 7. MGLRU 只读年龄估计（可选，探测桩）

**本机实测：`/sys/kernel/mm/mglru` 不存在。** 所以：

- `mr_workingset_mglru_probe()` 必须返回 `MR_WS_MGLRU_UNSUPPORTED (0)`；
- **不得**回退到 debugfs、不得读 `min_ttl_ms`、不得从其他路径推测；
- 不支持时 GUI 就说"本机不提供页年龄估计"，不显示伪造的数字。

接口只给**粗粒度**数据（最强/最旧 generation 的时间戳），刻意不给 per-page 数据：它是给用户看的辅助信息，**不能用来决定回收哪些页**。回收集合永远是用户审阅过的那一批，与年龄估计无关。

---

## 8. 打开第三个 gate 的申请（不执行）

`mr_crossproc_advise_enabled` 依赖 `-DMEMREDUCT_ENABLE_PRODUCTION_ADVISE`，而 `zam.toml` 的 `[native]` 表没有 defines 字段。三个方案与风险见 `docs/Q18-C-GATE-FORENSICS.md` §8。

**本线不执行任何一个**，因为：
- 方案 A 是上游格式变更；
- 方案 B（手写 cc 命令）会让产物不可复现；
- 方案 C（改成翻译单元选择）动 `crossproc_advise.c` 的结构，需要 owner 批准。

---

## 9. 安装这件事（需要一个具体批准）

如果将来要真正启用，需要 owner 就以下每一项单独批准——本文**不执行**：

1. 把 helper 编译产物装到固定路径并 `chown root:root`、`chmod 0755`；
2. 新增/修改 polkit action（本次明确禁止）；
3. 在安装器里登记新的 protocol version 检查；
4. 一次真实设备上的最小权限验证（用 `MR_WS_ACTION_PROCESS`，目标限定为本进程自身）。

在拿到这四项批准之前，本设计保持"只有声明"的状态。

---

## 10. 复核清单（2026-11-29 实测）

```bash
# 头文件自包含、类型正确、无实现 —— PASS
cc -std=c11 -Wall -Wextra -Werror -pedantic -I native -x c - -o <tmpdir>/hdr \
   <<< '#include "workingset_helper.h"
int main(void){struct mr_workingset_request r={0};(void)r;return MR_WORKINGSET_PROTOCOL_VERSION;}'

# 实现编译（测试钩子构建）—— PASS，零警告
cc -std=c11 -Wall -Wextra -Werror -pedantic -DMEMREDUCT_TESTING -shared -fPIC \
   -I native native/workingset_helper.c -o <tmpdir>/check.so

# 生产编译（无任何测试钩子）—— PASS，且产物零测试符号
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fstack-protector-strong \
   -D_FORTIFY_SOURCE=2 -I native native/workingset_main.c native/workingset_helper.c \
   -o <tmpdir>/ws-prod

# 测试套件 —— PASS：35 tests OK (skipped=1，设计内门控的真机自靶测试)
TMPDIR=<短路径> python3 -m unittest tests.test_workingset_helper -v

# crossproc 回归 —— PASS：35 tests OK (skipped=1)
TMPDIR=<短路径> python3 -m unittest tests.test_crossproc

# 构建脚本语法 —— PASS
bash -n scripts/ci/build-production-crossproc-gui.sh

# 确认没有安装、没有 setcap、没有 polkit 改动
git status --short | grep -E 'polkit|install.*sh' || echo "(无安装/polkit 改动)"

# 确认 MGLRU 本机缺失（决定 probe 必须报 UNSUPPORTED）—— 实测返回 0 (UNSUPPORTED)
ls /sys/kernel/mm/mglru 2>&1
```

实现过程中的三处真实缺陷与修复（测试全绿前逐个消掉的）：
1. `read_start_time` off-by-one：stat 解析收 19 个 token 取 `fields[18]` 读到的是 field 21，
   正确的 start_time 在 field 22（token 19）。用真机 `/proc/self/stat` 对照校准后修正，
   并把注释里的字段索引推导写清。
2. `scan_maps` 的 `sscanf` 返回值判断错误：两个 `%*` 抑制转换不计入返回值，
   合法行返回 4 而不是 5，原判断永远不成立 → 0 个 range → digest 恒为 FNV offset。
3. `/proc/swaps` 的设备路径是 `/dev/zram0`，sysfs 键是 basename：拼
   `sys/block/%s/mm_stat` 前必须先取 basename，否则 gate 1 永远读不到 mm_stat。
另有一处测试自身缺陷（非产品缺陷）：ctypes backend 签名用
`POINTER(c_void_p)` 解不出 iovec 长度，改为镜像结构体 `POINTER(IovecMirror)`；
pidfd hook 补 `use_errno=True` 让 `set_errno(ESRCH)` 能传进 C。

---

## 11. 诚实边界：已做 / 未做

已做（本树内，全部本地验证）：

- `native/workingset_helper.c`：核心实现（TOCTOU 五步、四压力门、预算强制、
  MGLRU 探测桩、SHA-256/FNV-1a 自包含、测试注入点全在 `#ifdef MEMREDUCT_TESTING` 内）。
- `native/workingset_main.c`：单请求入口（argv 固定形状、stdin 读定长结构、跑完即退）。
- `tests/test_workingset_helper.py`：35 项（ABI 尺寸守卫 + 夹具化全路径覆盖）。
- `scripts/ci/build-production-crossproc-gui.sh`：helper staging 编译与 sha256 记录接线。
- `native/workingset_bridge.c/.h`（Q18-F，2026-11-30）：无特权 GUI 桥，镜像
  async_crossproc 的形状（单飞、不重试、O_NOFOLLOW 信任路径检查），协议换成
  二进制结构 stdin/stdout；桥独立重算 exe SHA-256 与 FNV-1a 映射摘要（与
  helper 的 TOCTOU 第4/5步形成三方独立实现，漂移即 fail-closed）。
- `production_workingset_gate_{default,enabled}.c`（Q18-F）：第四个翻译单元
  能力门 `mr_workingset_gui_enabled`，默认构建恒 0，crossproc 生产脚本换装
  enabled 版并经反汇编判定 PASS。
- `src/main.zm`（Q18-F）：确认面板第三模式按钮「经 helper 的 PAGEOUT」，仅在
  桥已编译且 preflight 通过时可选；选择时钉快照、启动时重验；poll/cancel/
  结果页按模式路由；结果页展示 helper 自己的 MemAvailable/PSI 前后对与
  压力门判定，并保留「建议量不等于释放量」的诚实行。
- `scripts/install-arch.sh`（Q18-F）：登记 workingset helper 的安装目标
  （/usr/local/bin）与协议 marker 检查（拒绝安装不匹配协议的二进制）——
  安装器代码已就位，真实安装仍需 owner 逐项批准后由用户执行。
- `tests/test_workingset_bridge.py`：41 项（摘要三方一致性、信任链、启动
  校验、snapshot 选择/漂移拒绝、夹具 pkexec 端到端、源码纪律）。
- 本文状态行与 §10/§11 更新。

仍未做（每一项都需要 owner 单独批准，见 §9）：

- 没有安装：没有 chown root、没有 setcap、没有写入 /usr*、没有装进系统路径。
- 没有改 polkit、没有新增 polkit action。
- 没有接 GUI：主二进制不知道这个 helper 存在。
- 没有触发对其它进程的真实 `MADV_PAGEOUT`（真机自靶测试在
  `MEMREDUCT_REAL_WORKINGSET_TEST=1` 门控下，本轮未跑）。
- SCOPE 动作的结构校验已实现，但 cgroup `memory.reclaim` 写通道按零写纪律
  未实现：结构合法的 SCOPE 请求返回 `MR_WS_NOT_DELEGATED`。
- `mr_crossproc_advise_enabled` 已按 owner 批准以翻译单元选择打开（§8 方案 C，
  2026-11-27），运行时审批门保持不变。
- 阈值的具体数值是**建议值**，未经真机压力实验校准——因为那需要 §9 的批准。