# R12 — 应用级内存归还：官方接口调研与结论

- 日期：2026-12-27
- 范围：真实应用与内存分配器的**官方支持接口**；区分“应用内部可用”与“外部软件可合法调用”
- 红线：不注入代码（ptrace / LD_PRELOAD / gdb call）、不强制关闭标签页、不强制 GC、不使用未经授权的信号、不修改应用数据
- 本机可用工具核对：`chromium`、`firefox`、`node` 存在；`jcmd`/`java` 未安装（`which jcmd java` 无输出）

## 1. 逐项调研

| 目标 | 官方接口 | 谁能调用 | 是否释放物理内存 | 外部软件可合法调用？ | 判定 |
|---|---|---|---|---|---|
| **glibc**（大多数 Linux 原生应用） | `malloc_trim(0)`；`malloc_info()`（只读）；`MALLOC_TRIM_THRESHOLD_` 环境变量 | `malloc_trim` 只能在**进程内部**调用（链接 libc 的代码）；`malloc_info` 只读 | `malloc_trim(0)` 把堆顶空闲页 `madvise(MADV_DONTNEED)` 还给内核；只释放分配器持有的空闲页，不释放应用仍在使用的页 | **否**：没有外部 CLI/D-Bus/信号接口；外部调用需要代码注入（禁止） | **外部 unsupported**；应用自己调用时可作为协作后端（现有 `app_coop.c` 参考后端即 `malloc_trim`） |
| **jemalloc**（部分服务/数据库/工具） | `mallctl("arena.<i>.purge")` / `mallctl("arenas.purge")`；`malloc_stats_print()`（只读）；`MALLOC_CONF` 启动参数 | `mallctl` 只能在进程内部调用；`malloc_stats_print` 只读 | purge 把 arena 的空闲脏页归还内核；不释放仍在使用的页 | **否**：没有外部 purge 接口；`MALLOC_CONF` 是启动时配置，不能对已运行进程生效 | **外部 unsupported**；应用自己调用时可作为协作后端 |
| **JVM**（Java 应用/IDE） | `jcmd <pid> GC.run`（触发 `System.gc()`）；`jcmd <pid> GC.heap_info` / `VM.native_memory`（只读）；`-XX:+UseG1GC` 等启动参数 | `jcmd` 由同用户外部调用（Attach API） | `GC.run` 是**强制 GC**（违反红线）；只读命令不释放；没有官方外部“trim heap”命令 | **否（在红线内）**：唯一能释放堆的命令是强制 GC，禁止 | **unsupported**；本机未安装 JVM，未执行任何 `jcmd` |
| **Electron / Chromium**（VS Code、浏览器、Electron 应用） | CDP `Memory.simulatePressureNotification`（模拟压力通知）；`Memory.forciblyPurgeJavaScriptMemory`（强制 GC）；`Memory.getAllTimeSamplingProfile`（只读）；`--js-flags=--expose-gc`（应用启动参数） | CDP 需要应用开启远程调试端口（通常不开启；开启也属于调试接口）；`forciblyPurgeJavaScriptMemory` 是强制 GC | `simulatePressureNotification` 只是通知，应用可自行决定是否释放（不保证）；`forciblyPurgeJavaScriptMemory` 强制 GC（禁止）；没有官方外部“释放内存”API | **否**：强制 GC 禁止；压力通知不是释放保证；远程调试不是产品接口 | **unsupported** |
| **Firefox** | `about:memory` → “Minimize memory usage”（进程内 UI，触发 GC/CC）；`memory.free_dirty_pages` 等 about:config 项 | 仅进程内 UI/配置；无外部 API | “Minimize memory usage” 是强制 GC/CC 类操作（红线内禁止外部触发）；无外部释放接口 | **否** | **unsupported** |
| **Node.js** | `global.gc()`（需 `--expose-gc`）；`v8.setFlagsFromString('--expose_gc')`（进程内）；`process.memoryUsage()`（只读） | 仅进程内；`--expose-gc` 是启动参数 | `global.gc()` 是强制 GC（禁止）；无外部释放接口 | **否** | **unsupported** |
| **IDE（JetBrains JVM / VS Code Electron）** | 同 JVM / Electron | 同 JVM / Electron | 同 JVM / Electron | **否** | **unsupported** |
| **其他桌面应用** | 无通用官方外部释放接口 | — | — | **否** | **unsupported** |

## 2. 现有协作释放架构（`native/app_coop.c`）

- 已有实现：应用主动 opt-in 的 Unix socket 协议（`$XDG_RUNTIME_DIR/memreduct-coop`），`SO_PEERCRED` + cgroup scope 授权校验；参考后端执行 `malloc_trim`。
- 测试：`tests/test_r9_app_coop.py` 10/10 ASan/UBSan（参考后端 + 伪造/过期/错误 scope socket 拒绝）；`tests/test_r10_auto_rules.py` 覆盖 `coop_enabled=0` 默认关闭。
- 真实应用：**BLOCKED**——本机没有带官方外部释放接口的应用；不伪造支持，不注入代码，不强制 GC。
- 结论：协作释放架构保留为 opt-in 通道（默认关闭），但 R12 不新增真实应用适配器，因为**不存在可合法调用的官方外部接口**。

## 3. 被明确拒绝的方法

| 方法 | 为什么拒绝 |
|---|---|
| `ptrace` / `gdb` 调用 `malloc_trim` / `mallctl` | 代码注入，违反红线；可能破坏应用状态 |
| `LD_PRELOAD` 注入分配器 hook | 代码注入；改变应用行为；不可用于已运行进程 |
| `jcmd GC.run` / CDP `Memory.forciblyPurgeJavaScriptMemory` / `global.gc()` / Firefox “Minimize memory usage” 外部触发 | 强制 GC，违反红线；会造成停顿 |
| 强制关闭标签页 / 杀进程 / `SIGSTOP` 冻结 | 破坏应用与数据；违反红线 |
| `process_madvise(MADV_DONTNEED)` 对匿名页 | 匿名页被清零，数据丢失 |
| `process_madvise(MADV_FREE)` 对他人匿名页 | 外部标记后应用读回可能得到零页，数据完整性风险 |
| 修改应用配置/启动参数（`--expose-gc`、`MALLOC_CONF`） | 需要重启应用；不是对已运行应用的释放；改变应用行为 |

## 4. 结论

1. **应用级外部释放：unsupported**。glibc/jemalloc 的 trim/purge 只能在进程内调用；JVM/Electron/Firefox/Node 的“释放”命令本质是强制 GC 或进程内 UI，均在红线内禁止；没有真实应用提供官方外部“释放内存”接口。
2. **不新增适配器**：没有可行接口就不写假适配器；现有 `app_coop.c` 参考后端保留为 opt-in 协作通道（默认关闭），真实应用 BLOCKED。
3. **R12 的现实路径是内核级 cgroup 匿名页回收**（`native/anon_reclaim.c`）：不需要应用配合，不注入代码、不强制 GC、不杀进程；内核把冷匿名页换出到 ZRAM/swap，应用继续运行、数据完整（受控实验验证校验和）。但它只回收内核 LRU 认为可回收的页，不保证应用内部堆/缓存被释放。
