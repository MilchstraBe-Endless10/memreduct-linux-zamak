# R8-R7 验收报告 — 真实 PAGEOUT 执行与产品收益

- 日期：2026-12-17（进行中）
- 分支：`feat/r8-r7-real-pageout`（基于 PR #49 HEAD `f77ed18`）
- 纪律：真实 PAGEOUT 等 Owner 明确批准后才执行；无模拟冒充；advised≠freed；
  RSS 下降≠物理内存等量释放。

## 状态总表

| 组 | 项 | 状态 |
|---|---|---|
| 1 | polkitest 测试账户 + 认证/取消/拒绝/错误身份/helper 实测 | **BLOCKED**（等 Owner `sudo useradd -m -s /bin/bash polkitest`） |
| 2 | 执行前核对（preflight） | **VERIFIED**（`--preflight` 5/5 PASS，见 §2.1） |
| 2 | 真实 PAGEOUT 执行 + 测量 | **BLOCKED**（等 Owner 明确批准） |
| 3 | 交织对照实验 | **BLOCKED**（依赖第二组） |
| 4 | 产品决策 | **PENDING**（依赖二、三组数据） |

## 2.1 执行前核对 — VERIFIED（可重复，无特权）

`python3 scripts/r6_pageout_experiment.py --preflight`（不触 pkexec）：

```
PASS fixture-uid-matches-invoker: target uid=1000 invoking uid=1000
PASS scope-contains-only-fixture: cgroup=…/app.slice/mrl-r6-fixture-….scope pids=[<fixture>] foreign=[]
PASS request-identity-recomputed: pid=<fixture> start_time=… exe=/usr/bin/python3.14 exe_digest=… maps_digest=0x…
PASS budget-within-ceiling: requested=536870912 helper ceiling=536870912 hard cap=2147483648
PASS fixture-integrity-baseline: intact
checksum: <sha256>
```

逐条对应任务书：fixture 属实验进程（uid 一致 + scope 内无外部进程）；
PID/UID/启动时间/exe 现场重推导；数据完整性基线校验；预算 = helper
ceiling 512 MiB；身份校验将在真实调用时由 root helper 独立重做一遍。

## 2.2 真实 PAGEOUT 结果 — （待批准后回填）

将记录：advised / accepted / RSS / PSS / SwapPss / ZRAM mm_stat / PSI
some avg300 / major faults / fixture 校验和 / 进程存活。异常即停、不重试、
不扩预算。

## 3 交织对照结果 — （待批准后回填）

0/30/60/300 s 采样 + 切回延迟代理 + majflt + PSI + Swap I/O（pswpin/out
增量）；效应量、95% bootstrap CI、全部样本（含不利样本）。

## 4 产品决策 — PENDING

（依据实测数据回填：opt-in 与否、指定应用开放、卡顿场景、默认均衡调整、
应用级清理选择、新回收机制必要性。）

## 5 交付物

- `docs/R8-R7-ACCEPTANCE.md`（本文件）
- `docs/PRODUCT-STATUS.md`
- `docs/CLEAN_CHAIN_CAPABILITY_MATRIX.md` 增补
- 独立 Draft PR（本分支）；不自动合并、不启用默认 M1
