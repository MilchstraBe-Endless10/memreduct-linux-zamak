# D2-B R6 · Zamak 0.2.0 工具链研究：能否自己维护编译器？

> Agent C（R6 · Zamak 编译器研究）· 分支 `dev/c-zamak-research` · 基线 `origin/main` = `4438ec9`。
> 只读研究 + `/tmp/zam-pkg-research` 临时目录实验；未改 scripts/tests/.github/native/src；
> 未全局/系统安装任何东西（npm 全部装进临时 prefix）；除 `zam --version` / `zam build`
>（既有先例）外未执行下载包内任何内容。
>
> **总体结论（先答大问题）：** zam 编译器是**明文 Rust 源码、公开仓库、MIT/Apache-2.0
> 双许可**，缓存键算法已在本机从第一性原理逐字节复现。fork+修缓存键**可行**，但
> 0.2.x 每个小版本都在改键格式与并发行为（0.2.3 已修并发写盘竞态），自维护 fork 的
> 长期跟随成本不可忽视；当前项目级 `scripts/zam-build.sh` 门已恢复正确性，建议
> "门为主、上游 issue 为辅、fork 观望"。

---

## 1. npm 包结构

命令：`npm install --prefix /tmp/zam-pkg-research @veyralux/zamak@0.2.0`（临时目录，非全局）。

包结构是**两层**：

| 包 | 内容 | 解包体积 | 文件数 |
| --- | --- | --- | --- |
| `@veyralux/zamak@0.2.0` | 纯 JS 安装器：`bin/zam.js`（2.4 KB，明文、未混淆、带注释）、README、双许可证、THIRD-PARTY-NOTICES | 19,425 B | 6 |
| `zamak-linux-x64@0.2.0`（optionalDependency） | **原生二进制 `bin/zam`**，9.1 MB ELF，无 JS | 9,455,766 B | 6 |

- `bin/zam.js` 明文可读：按 `process.platform-arch` 解析平台包，`spawnSync` 直启原生二进制，
  仅 `zam upgrade` 例外（由 JS 自己跑 `npm install -g @veyralux/zamak@latest`）。
  对 `zamak-linux-x64` 的错误提示里还写着源码安装路径：
  `cargo install --git https://github.com/VeyraLux/Zamak zam --locked` —— **上游自己承认源码构建是受支持路径**。
- 平台包五个：`zamak-{win32-x64,linux-x64,linux-arm64,darwin-arm64,darwin-x64}`。
- npm registry（本机走 npmmirror）dist integrity 可校验；二进制 sha256
  `506eb5696c26959e74b4d088806da0f4e1700134cf09b39c15beafc77fda1e8f`（9,439,912 B）。
- 注册表元数据：0.2.0 发布于 2026-10-24；**当前 latest 是 0.2.3**（2026-12-03），
  0.2.1（10-30）、0.2.2（11-29）介于其间——升级评估必须按 0.2.3 而不是 0.2.1。

## 2. 实际可执行文件

`file bin/zam` → `ELF 64-bit LSB pie executable, x86-64, dynamically linked,
interpreter /lib64/ld-linux-x86-64.so.2, BuildID=8ec1f8be…, **not stripped**`。

- 不是 Node bundle、不是混淆 JS：**Rust（cargo）编译的原生二进制**。
  strings 里可见 `/home/runner/.cargo/registry/src/index.crates.io-…/hashbrown-0.17.1/src/raw.rs`
  等 crates.io 依赖路径，Rust 编译机为 GitHub Actions（`/home/runner`）。
- **未 strip**：`nm -C` 可读到全部符号。模块边界清晰：`zam::compiler`（语言前端/检查器）、
  `zam::native`（C 生成与 gcc/MSVC 驱动）、`zam::project`（构建编排与**缓存**）、
  `zam::lsp`、`zam::mcp`、`zam::registry`。缓存相关符号可直接点名：
  `zam::project::hash`、`zam::project::native_cached`、`zam::project::cached`、
  `zam::project::cache_dir`、`zam::project::header_digest`（含 `walk`）、
  `zam::project::unpack_vendor`、`zam::native::tool`、`zam::native::link_with`、
  `zam::native::compile_source`。
- 因为第 3 项找到了明文源码，"从二进制定位缓存键函数"这一步被直接升级为**读源码**；
  二进制 strings 与源码常量逐项吻合（`zam-0.2.0-native-c-75`、
  `c11-O2-unroll-MT-Brepro-cgthreads1-pathmap-objects-gnu-windows-lm-v9`、
  `native source`、`.complete`、`vendor files are in folders`、`corrupt cache entry`），
  确认发售二进制与 tag v0.2.0 源码一致。

## 3. 公开源码：**可得，且是明文**

- npm `repository` 字段与 README "Source" 均指向
  <https://github.com/VeyraLux/Zamak>（web_search + `git ls-remote` 双重确认，仓库存在且公开）。
- `git ls-remote` 得到 tag↔commit 对应：

  | tag | commit |
  | --- | --- |
  | v0.1.0 | c969c45b4e52…（annotated，tag 对象 1c79830） |
  | v0.1.1 | 9d534823fc4f… |
  | **v0.2.0** | **e1fdd3eb6cd53cf3c0d47954b2408133fb83215b** |
  | v0.2.1 | 1bea1ec4358c… |
  | v0.2.2 | ae3c6956191d…（轻量 tag） |
  | v0.2.3 | 233deeb672d3…（annotated，tag 对象 bb48de0a） |

- 本机已浅克隆 `--branch v0.2.0` 与 `--branch v0.2.3` 到 `/tmp/zam-pkg-research/zam-src-v0.2.{0,3}`
  （各约 30 MB，含 book/、bench/、editors/、npm/、tests/）。Rust 源码明文、注释完整
  （中英双语注释，如缓存键处的"ponytail: 两段式……"），**无混淆、无闭源成分**。
  官方文档站 <https://zamak.veyralux.org>（The Zamak Book）也公开。
- issue 区 <https://github.com/VeyraLux/Zamak/issues> 存在；本项目草拟的上游缺陷报告
  （`docs/UPSTREAM-ZAMAK-CACHE-ISSUE.md`）状态仍是 "prepared, not sent" ——
  **截至本研究，上游无任何与此缺陷相关的公开 issue/修复**。

## 4. fork+修缓存键的工作量评估：**可行**

源码结构（`zam/src/project.rs`，2,594 行，单文件含全部构建/缓存逻辑）：

键构造点（v0.2.0，行号）：

- 模块（.zmo）键：约 L2060-2070，`hash([VERSION, 生成的C源码, header_text, identity,
  OPTIONS, OS, ARCH])` —— 生成 C 自含，无传递 include 问题。
- **native C 对象键（缺陷所在）**：约 L2196-2204：
  `hash([VERSION, b"native source", 顶层.c内容, header_digest(include目录), settings_text,
  identity, OPTIONS, OS, ARCH])`。传递 `#include` 的内容完全不入键。
- 链接键 `app_key`：约 L2273-2280：`hash([VERSION, object_keys.join("\n"), identity,
  OPTIONS, link_settings])` —— 只依赖对象**键列表**，不依赖对象内容。
- 修复面很窄：对象键需要并入该源文件的传递 include 闭包内容（`cc -MM` 等价物，
  或读源码做 `#include` 扫描——上游已有 `header_digest::walk` 的递归遍历骨架可复用），
  再让 `app_key` 照旧随对象键变化即可自动传导。辅助函数 `hash()`/`native_cached()`/
  `atomic_write()` 均已存在，改动集中在 `build_with` 的键构造与一个新闭包扫描函数。
- 测试结构：`zam/tests/*.rs`（30+ 个按主题分文件的 Rust 集成测试，如 `toolchain.rs`、
  `packages.rs`），加一个"改头文件→对象必须 MISS"的用例即可回归。构建方式是标准 cargo
  workspace（`cargo install --git … zam --locked` 为官方声明路径）。
- 维护成本（不低估）：0.2.1 修了 `corrupt cache entry`（MSVC 多线程代码生成非确定性）与
  `CC` 包装脚本身份；0.2.2 修 `package::git_bare`；**0.2.3 修了 `native_cached` 的
  `.sha256` 并发原子化与"整缓存格式变更"**（CHANGELOG："The build cache format changed too,
  so the first build after upgrading compiles everything again"；二进制常量变为
  `zam-0.2.3-native-c-80`，实测同源键从 `d4e558b6…` 变为 `663524308f…`，跨版本无碰撞）。
  fork 若停在 0.2.0，就要自己吸收这些后续修复。
- 结论：**技术可行**（明文源码、许可允许、改动点集中、测试骨架现成）；**是否值得**取决于
  项目对 zam 的依赖深度与 upstream 响应速度——先交上游 issue（已备好文本），fork 作为
  6 个月无响应时的备选，不建议现在就做。

## 5. 缓存键构成（引用 coordinator 的黑盒证据 + 本轮源码/实验升级）

### 5.1 键 = 顶层 .c 内容哈希（复现）

coordinator 夹具（`tests/fixtures/zam-cache-repro/`）已证：改 `b.c`（仅经 `a.c` 的
`#include "b.c"` 到达编译器）→ `OBJECT HIT f51948485684 native/a.c`，二进制行为停留在旧代码。
本轮源码证实根因：对象键第 3 项是 `fs::read(顶层.c)` 的原始字节，第 4 项
`header_digest(include目录)` 只遍历 `[native] include` **配置目录**下的 `.h` 文件
（文件名+内容，按名排序），既不解析 `#include` 指令，也不含源文件自身目录的 `.h`，
更不含被 include 的 `.c`。

本轮补充黑盒证据（同目录头文件不入键）：`projH` 夹具 `a.c` include `native/inc.h`；
构建得键 `d4e558b6535d`；把 `inc.h` 内容整个改掉再建 →
`OBJECT HIT d4e558b6535d native/a.c` + `LINK HIT`（键不变）；用**新缓存目录**对同一源状态
构建得 `OBJECT MISS d4e558b6535d`（同键名）→ 证明头文件内容根本不在键里。

### 5.2 键算法第一性复现（本轮最强证据）

对夹具 `a.c`，Python 逐字节重算出与 zam 实际输出**完全相同**的键
`f51948485684…`（与 coordinator/上游报告的观测一致）：

```
key = sha256( 对每个 part 依次 update(len_le64(u8×8) ++ part) )
part1  = "zam-0.2.0-native-c-75"                       # VERSION 常量
part2  = "native source"                              # native C 对象的域分隔标记
part3  = 顶层 .c 文件原始字节                          # ← 缺陷：传递 include 不在
part4  = header_digest([native]include 目录) 的 hex 字符串
         # = 对 include 目录树内全部 .h 的 (相对路径名, 内容) 序列做同一 hash；
         #   夹具无 include 目录 → 恒为 sha256(空) = e3b0c442…
part5  = "{language:?}\n{flags:?}"，如 "C\n[]"        # 无尾换行（第一轮试算曾多加 \n 而失配）
part6  = identity = "{编译器名}\n{cc --version stdout}"   # 如 "cc\ncc (GCC) 16.2.1 20260810\n…"
         # 按 (编译器名, 文件 stamp) 缓存于 $TMPDIR/zam-tool-<16hex>.txt（本轮已核对实文件）
part7  = OPTIONS = "c11-O2-unroll-MT-Brepro-cgthreads1-pathmap-objects-gnu-windows-lm-v9"
part8  = "linux"；part9 = "x86_64"
```

sidecar 校验值同样是带长度前缀的 `hash(&[内容])`，**不是裸 sha256**（实验中先按裸
sha256 写 sidecar → zam 报 `corrupt cache entry`；换成带长度前缀即恢复 HIT）。

### 5.3 传递 include 不入键 = 缺陷本质

由 5.1/5.2 直接成立。上游 0.2.3 复核：`header_digest` 与键构造**逐行未变**
（diff v0.2.0 L2373-2400 vs v0.2.3 L2619+）；且用 0.2.3 官方 npm 二进制跑同一 projH 夹具：
改 `inc.h` → `OBJECT HIT 663524308fcf native/a.c`。**缺陷在 0.2.3 仍存在，未修复。**

### 5.4 -ffile-prefix-map：路径只影响编译产物，不影响键

- 源码（`zam/src/native.rs::compile_source`）：工作目录 = 缓存内 scratch 目录
  `.native-<pid>-<n>`，映射 `-ffile-prefix-map=<scratch>=.`；每个 `[native] include` 目录
  依序映射 `-ffile-prefix-map=<dir>=I<n>`（MSVC 用 `/d2pathmap:<mapped>=Z:` 与
  `/d1trimfile:`）。源码注释明说目的：让 `__FILE__`/DWARF 里的路径确定化，保证
  "同键 ⇒ 同字节"，并发写同一键时不会互相报 corrupt。
- 本轮 strace 复核（`strace -f -e execve zam build`）：
  `-ffile-prefix-map=/tmp/.../cache-strace/.native-3136652-1=.` 与
  `-ffile-prefix-map=.../projA/native=I0`，与 coordinator 既有 strace 证据一致。
- **键不含任何路径**：两个不同深度的路径
  （`/tmp/zam-pkg-research/exp/projA` vs `/tmp/zam-pkg-research/exp/pathB/deeply/nested/…/behavior`，
  长度差 200+ 字符）各自新缓存构建，对象键逐字相同
  （`f51948485684 / a20bd9089313 / 68e72e7b325a`，链接键同 `78cd909d23ad`）。
  只读旁证：`/tmp/zam-research/.cache`（16:53 自建）与 `/tmp/timing-test/build/.zam-cache`
  的 18:04 批次 .obj/.zmo 键名完全一致（`1300eaef…`、`2322d917…` 等）。
  键里的机器特定因素只有 identity（编译器名+版本）：同 gcc 版本的两台机器键一致；
  gcc 版本不同则键不同（这是**设计意图**，防止不同编译器共用对象）。

### 5.5 链接缓存键：只看对象键列表，不看对象内容（本轮最小实验）

源码：`app_key = hash([VERSION, object_keys.join("\n"), identity, OPTIONS,
link_settings(库/库路径/链接参数/cpp)])`。设计并执行最小实验（cacheA，夹具全 HIT 热缓存）：

1. 把 `f51948485684….obj` 内容整换为等长随机字节，sidecar 同步重写为合法带前缀哈希；
2. 重建 → `OBJECT HIT`（sidecar 校验通过，zam 不重新编译）+ `LINK HIT 78cd909d23ad`
   → **链接键不受对象内容影响**，且 .exe 直接复用，二进制 sha 与污染前一致
   （`05e1122475e4…`）；
3. 只删 `.exe`/`.exe.sha256`（键名不变）→ `LINK MISS` → 重链消费的正是缓存里那份
   垃圾对象字节，ld 报 `module1.o: file format not recognized`（垃圾没进产物是因为
   ld 拒收，不是 zam 有校验）。

结论：**同键不同对象内容可以让链接结果改变**（垃圾对象直接进链接），链接层对对象内容
零交叉校验；对象层的防线只有 sidecar 哈希自校验。这与 coordinator 的 v9 实验
（对象键不变→二进制不变；指纹变化但失效 0 文件时 LINK MISS 同名重建、输出 sha 不变）互相印证。
对项目的含义：`scripts/zam-build.sh` 选择性失效时**必须连 .obj 与 .exe 一起清**，
单清 .exe 会把污染对象重新链接进"新"产物。

## 6. ZAMAK_CACHE_DIR 机制

源码 `zam/src/project.rs`：

- 解析：`ZAMAK_CACHE_DIR` 环境变量优先，缺省 `$HOME/.zam/cache`（Windows USERPROFILE）。
- 布局（本轮 cacheA 实测 + 源码）：
  - `<key>.obj` + `<key>.obj.sha256`：native C 对象及校验；
  - `<key>.zmo`：编译后的模块（Zamak 模块对象，本项目的 src/*.zm 编译产物）；
  - `<key>.exe` + `<key>.exe.sha256`：链接产物（Linux 上后缀实为无后缀名，键仍是 `.exe` 扩展名）；
  - `vendor/<folder>-<16hex>/`：`unpack_vendor` 把内嵌归档（libui-ng / SQLite / Mbed TLS，
    `include_bytes!` 打进二进制）解压到内容寻址目录（digest= 归档+extra 的 hash），以
    `.complete` 空文件为完成标记，先写 `dir.tmp-<pid>` 再 rename，rename 失败视作
    并发对手已解压完成。实测 `/tmp/timing-test/build/.zam-cache/vendor/libui-ng-0b242095e612aee0/`。
  - 写入全部经 `atomic_write`：`.zam-<pid>-<n>.tmp` → write → fsync → `hard_link(temp, path)`；
    目标已存在时读旧内容比对，相同即成功，不同则报 `corrupt cache entry`。
- **并发安全性：无锁文件**。全文件检索无任何 lock/flock/fcntl；并发正确性完全靠
  "临时文件+硬链接原子落盘"。源码推导出一个真实竞态：`native_cached` 先写
  `.sha256` 再写 `.obj`，两步之间读者会读到"旧内容+新校验"→ 报 corrupt cache entry；
  另外进程 A 崩在两步之间会留下"新校验+旧内容"的持久不一致。
  **上游 0.2.3 CHANGELOG 已确认并修复此竞态**（"native_cached claims .sha256 atomically and
  reuses intact entries written concurrently by another process"）——即 0.2.0 在并发下
  会偶发 corrupt，属已知上游缺陷。项目侧含义：CI 或本机并发跑两个共享同一
  ZAMAK_CACHE_DIR 的 zam build 在 0.2.0 上有偶发失败风险；zam-build.sh 的单写者纪律
  是正确对策。
- 工具链身份缓存（独立于 ZAMAK_CACHE_DIR）：`$TMPDIR/zam-tool-<16hex>.txt`
  （编译器解析结果与 `cc --version` 输出，按文件 stamp 失效）。

## 7. 结论与建议

**可行路径评估：**

1. **推荐：项目级门已够（当前路线）。** `scripts/zam-build.sh` 的指纹+选择性失效已恢复
   正确性（coordinator 夹具实证通过），且不锁死 zam 版本。代价是深 include 编辑退化为
   全量重编（本项目 native 全量 ~12 s，可接受）。
2. **并行推进：上游 issue。** 报告文本已备好（`docs/UPSTREAM-ZAMAK-CACHE-ISSUE.md`），
   本轮把证据强度升级到"0.2.3 复现 + 键算法逐字节复现 + 头文件不入键的黑盒证明"，
   提交前可再加一句"0.2.3 仍未修复（本报告夹具可复现）"。发 issue 是公开动作，等用户批准。
3. **fork：技术可行，暂不启动。** 触发条件建议定为：issue 提交后 ~2 个 minor 版本
   （约 2-3 个月）无修复计划。届时 fork 基线应选 0.2.3 而非 0.2.0（并发竞态已修），
   改动集中在 `project.rs` 键构造 + include 闭包扫描 + 一条 Rust 测试。

**zam 升级到 0.2.x 新版本的回归注意事项：**

- **键格式随版本漂移**：0.2.0 `zam-0.2.0-native-c-75` → 0.2.3 `zam-0.2.3-native-c-80`，
  同源键完全不同（实测 `d4e558b6…` vs `663524308f…`）。旧缓存条目不会误命中，
  但升级后首次构建全量重编（上游 CHANGELOG 明说）。CI 若依赖暖缓存提速，首次跑会慢一档。
- **OBJECT/LINK/TIMING 行稳定性**：本轮 0.2.0 与 0.2.3 实测输出格式一致
  （`OBJECT HIT/MISS <12hex> <来源>`、`LINK HIT/MISS <12hex>`、`TIMING check_ms=… total_ms=…`、
  `OUTPUT <路径>`）；0.2.3 CHANGELOG 无格式变更记录。zam-build.sh 的行解析暂时安全，
  升级时仍建议对 `_12hex_` 正则做一次回归。
- **并发行为变更**：0.2.3 修了 `.sha256` 并发原子化——若升级，CI 并发共享缓存的风险下降；
  0.2.1 修了 `CC` 包装脚本身份（包装器与裸 gcc 不再共键）——本机若用 CC 包装（如 tsan），
  0.2.0 下有错误共享风险，升级反而更安全。
- **zam-build.sh 假设复检点**：升级后必跑 (a) 夹具 repro（tests/fixtures/zam-cache-repro）
  确认缺陷模式未变；(b) 新旧缓存混用（升级前后各建一次）确认无 corrupt;
  (c) `vendor/libui-ng-*` 目录名（0.2.0 为 `libui-ng-0b242095e612aee0`）是否随 digest 变化——
  变化属正常，zam 会自建新目录。
- **不动点**：zam 0.2.x 对本项目 `zam.toml`（`[native] sources` 列表）语义无变更记录；
  `zam check` 不需要 C 编译器（升级期间 CI 最稳的闸门仍是 check+python 单测）。

## 附：本轮实验清单与产物位置

| 实验 | 位置 | 结果 |
| --- | --- | --- |
| npm 包解包（0.2.0 / 0.2.3） | `/tmp/zam-pkg-research/node_modules`、`/tmp/zam-pkg-research/zam023` | 两层包结构、二进制未 strip |
| 源码浅克隆 v0.2.0 / v0.2.3 | `/tmp/zam-pkg-research/zam-src-v0.2.{0,3}` | 明文 Rust，键算法可读 |
| 键第一性复现 | `/tmp/zam-pkg-research/exp/projA` + Python 脚本（文中内联） | 逐字节匹配 `f51948485684` |
| 路径无关性 | `exp/projA` vs `exp/pathB/deeply/.../behavior`（独立新缓存） | 键逐字相同 |
| 同目录头文件不入键 | `exp/projH` / `cacheH` / `cacheH2` | 改 .h → OBJECT HIT 同键 |
| 0.2.3 复现缺陷 | `exp/projH023` / `cache023`（官方 0.2.3 二进制） | 改 .h → OBJECT HIT 同键 |
| 链接键内容盲性 | `exp/cacheA`（污染 .obj + 合法 sidecar；删 .exe 触发 LINK MISS） | LINK HIT 复用旧 exe；LINK MISS 把垃圾对象喂给 ld |
| strace 取证 | `exp/cache-strace` | `.native-<pid>-<n>=.`、`<src>=I0` 与源码/协调者证据一致 |
| sidecar 哈希格式 | `exp/cacheA` | 带长度前缀 hash，非裸 sha256 |

临时目录 `/tmp/zam-pkg-research` 与 `exp/` 按任务约定保留（可留），未触碰
`/tmp/timing-test`、`/tmp/zam-research` 的既有缓存（只读比对）。

**不确定性声明：** (1) 0.2.2 未做二进制级行为验证（仅源码/CHANGELOG 差分，键常量推断同 0.2.0 系列）；
(2) 并发 corrupt 竞态是源码推导 + 上游 CHANGELOG 自认，未做并发压测实跑（避免对共享缓存制造垃圾条目）；
(3) identity 缓存文件的 stamp 字段含 inode/尺寸/mtime，同机重装编译器会使 identity 短暂失效
一次（无正确性风险，只有一次全量重编）。
