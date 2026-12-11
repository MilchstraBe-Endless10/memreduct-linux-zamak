# Install / upgrade / uninstall / rollback — Mem Reduct Linux (Zamak)

该文件是 PRD F-07「可重装可卸载，回滚说明完整」的交付物。**先读第 0 节**：哪些步骤在此仓库里真的跑过，哪些没有。

## 0. 证据状态（最重要的一节）

| 步骤 | 状态 | 依据 |
|---|---|---|
| 从源码构建 | **已验证** | `scripts/build-arch.sh` 与 `scripts/ci/build-production-crossproc-gui.sh` 在本机多次全绿 |
| 安装脚本的三条路径清单一致 | **已验证** | `tests/test_install_uninstall_package.py`（集合相等，不是行相等） |
| 卸载不删用户配置 | **已验证** | 同上，`test_uninstall_keeps_user_preferences` |
| 真正的 `sudo scripts/install-arch.sh` | **未验证** | 本机没有可用的免交互 sudo，无法在没有用户在场的情况下执行需要 root 的安装 |
| 真正的 `sudo scripts/uninstall-arch.sh` | **未验证** | 同上 |
| `packaging/PKGBUILD` 构建出包 | **未验证** | 草案；本机没有 Zamak 的 Arch 源，`makepkg` 必然停在依赖检查 |
| 本机已安装实例的状态 | **观察** | 见第 5 节，来自 `ls` 与 `stat`，不是安装脚本的输出 |

未验证不等于失败，也不等于可以宣称通过。上面每一行「未验证」都写了为什么，没有一项是因为懒得跑。

## 1. 从源码构建

```bash
git clone https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak.git
cd memreduct-linux-zamak
bash scripts/build-arch.sh
```

`build-arch.sh` 检查 `zam`（锁 0.2.0）、`cc`、`pkg-config` 与 `gtk+-3.0`，然后依次 `zam check` / `zam test` / `zam build`，最后编译 `build/memreduct-zamak-helper`。任何一步失败都会停在原地，不会留下半个产物。

## 2. 安装（脚本方式）

```bash
sudo bash scripts/install-arch.sh
```

安装器先写入私有 staging 目录再搬到位，中途失败不会留下写了一半的有特权 helper。写到的路径与它的清单严格一致：

```bash
bash scripts/install-arch.sh --manifest      # 只打印路径，不写任何东西、不需要 root
```

带跨进程 helper 的完整安装（多数用户要的是这个）：

```bash
bash scripts/ci/build-production-crossproc-gui.sh m1-opt-in-candidate
sudo bash scripts/install-arch.sh --m0-m1-candidate "$(pwd)/artifacts/p3c-crossproc/memreduct-zamak-production-crossproc-candidate"
```

`--m0-m1-candidate` 会先验证这个候选：必须带 `mr_production_clean_enabled` / `mr_xproc_capability_enabled` / `mr_build_profile_m0_m1_candidate` 三个符号，且**不含**任何关掉的 gate 或测试钩子（`MEMREDUCT_CI` 等）。验证不过就拒绝安装，不是警告。

## 3. 升级

```bash
cd memreduct-linux-zamak && git pull --ff-only
bash scripts/build-arch.sh
sudo bash scripts/install-arch.sh
```

升级是覆盖式安装（`install(1)` 原子替换目标文件）。**用户配置不随升级改变**：`~/.config/memreduct-zamak/preferences.conf` 只是被新版本读取；新版本如果给了新键，缺省值来自内置默认，不会回写，直到用户主动改动。

升级前记下当前版本的指针，回滚要用：

```bash
git rev-parse HEAD > /tmp/memreduct-pre-upgrade.txt
```

## 4. 卸载

```bash
sudo bash scripts/uninstall-arch.sh
bash scripts/uninstall-arch.sh --manifest    # 只打印会删的路径
```

**会删**：`install-arch.sh --manifest` 列出的每一个文件（二进制、三个 helper、Polkit action、desktop 文件、LICENSE、第三方声明），然后尝试删除空的 `/usr/share/licenses/memreduct-zamak` 与 `/usr/share/doc/memreduct-zamak` 目录。

**不会删**：

- `~/.config/memreduct-zamak/preferences.conf` —— 这是用户的选择，不是产品的文件。卸载后重装会原样读回。
- `~/.config/memreduct-zamak/` 下的其它文件（历史、trace）。

要彻底清干净，得由用户自己删配置目录，脚本不代劳：

```bash
rm -rf ~/.config/memreduct-zamak          # 用户主动执行，脚本不会做这件事
```

## 5. 回滚

### 5.1 回滚到上一个版本

```bash
cd memreduct-linux-zamak
git checkout "$(cat /tmp/memreduct-pre-upgrade.txt)"   # 或 git checkout <tag>
bash scripts/build-arch.sh
sudo bash scripts/install-arch.sh
```

配置无需回滚：设置文件是向前兼容的稀疏格式，旧版本遇到不认识的键会忽略并保留，不会丢用户已经做过的选择。**这一条由解析器行为保证**（未知键被忽略，见 `tests/test_preferences_store.py`），但没有在现场用两个版本交叉实测过。

### 5.2 从「装坏了」回到干净状态

```bash
sudo bash scripts/uninstall-arch.sh     # 先清干净，不走增量覆盖
bash scripts/build-arch.sh
sudo bash scripts/install-arch.sh
```

跨进程 helper 装了一半的情况（例如上一次安装被中断）：步骤同上。安装器每次都会以 root:root / 0755（helper）与 root:root / 0644（Polkit action）重新断言属主和权限，不依赖上一次的结果。

### 5.3 只回滚一个有特权的文件

三个 helper 互不依赖，可以单独替换：

```bash
git checkout <good-commit> -- native/
bash scripts/build-arch.sh
sudo install -m 0755 -o 0 -g 0 build/memreduct-zamak-helper /usr/libexec/memreduct-zamak-helper
```

注意：只替换 helper 而不重启 GUI 时，GUI 侧的内存镜像仍然是旧的，直到下一次授权动作重新拉起进程。

## 6. 故障恢复

| 症状 | 先看什么 | 处理 |
|---|---|---|
| 点「清理」没有授权框弹出 | `/usr/libexec/memreduct-zamak-helper` 是否 root:root 0755；Polkit action 是否在 `/usr/share/polkit-1/actions/` | 重跑 `sudo bash scripts/install-arch.sh` |
| 授权框出现但拒绝 | 用户按了取消 —— GUI 必须显示取消而不是卡住 | 无需处理，取消是正常结局 |
| 卸载后残留 | `bash scripts/uninstall-arch.sh --manifest \| xargs ls -l` | 有残留即是 bug，按上面「装坏了」重来 |
| GUI 起不来 | `ldd /usr/bin/memreduct-zamak` 是否缺 `libgtk-3.so.0` | `sudo pacman -S gtk3` |
| 设置丢了 | `stat -c %s ~/.config/memreduct-zamak/preferences.conf` —— 规范默认文件是 **33 字节** | 33 字节 = 全是默认值；不是 33 字节说明有用户改动，不要手删 |

## 7. PKGBUILD 草案

`packaging/PKGBUILD` 存在但**从未被 `makepkg` 执行过**。它安装的路径来自 `scripts/install-arch.sh --manifest`，与卸载脚本同源，因此包与卸载器的路径集合不会漂移；但依赖声明（尤其 Zamak 0.2.0 是 npm 包、不在 Arch 仓库）尚未解决，草案里把 `makedepends` 整行注释掉而不是写一个错的。

要把它变成可用产物，需要：给 Zamak 一个可复现的源、在干净的 Arch 容器里跑一次 `makepkg -si`、再跑一次卸载并核对路径清单。这三件事目前都没有做。
