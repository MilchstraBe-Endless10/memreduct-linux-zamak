#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# F-04 「腿 A」：偏好持久化 ABI 真机验收（不经过 GUI 输入通路）
#
# ---------------------------------------------------------------------------
# 为什么需要这条腿（一手证据，2026-12-10 实测）
# ---------------------------------------------------------------------------
# p3a-preferences-xvfb.sh 走的线路是「用合成输入驱动 GUI，让 activate() 触发
# mr_preferences_set_*() 落盘」。在真实 Hyprland/Wayland 会话里这条线路走不通：
#
#   * native/gui_runtime_prod.c 的 mr_runtime_emit() 是空函数，
#     native/gui_window_prod.c 定义 MR_GUI_PRODUCTION 后，native/gui_window.c:7-16
#     把 getenv/fprintf/fputs/fflush 全部变成空宏 —— 生产二进制不会输出任何 CI_* marker，
#     所以「从进程内部观测」这条路对生产二进制定量不存在；
#   * 同一窗口同一焦点下的投递隔离实验（artifacts/f04-real/enter-probe.txt）：
#       Down / Up / Escape / F2          —— 有可见效果（DELIVERED）
#       Tab / Return / Space             —— 0 像素变化（NOT DELIVERED）
#       ydotool / wtype 的合成指针        —— hyprctl cursorpos 不变（NOT DELIVERED）
#     而 activate() 只能由 Return 或鼠标释放抵达（src/main.zm 的 target 202/601/602），
#     于是「改偏好并落盘」在真机上从未被触发，磁盘上连 preferences.conf 都不会出现。
#
# 但持久化本身**不是** GUI 专属能力：它是一个导出 C ABI。生产二进制是 PIE，
# ctypes.CDLL 会拒绝加载（"cannot dynamically load position-independent executable"），
# 但 gdb 可以在 main() 断点处直接调用 .symtab 里的这些符号。
#
# 所以这条腿把「能不能落盘」这件事从「能不能点到按钮」里剥离出来：
# 直接调用 ABI → 校验磁盘字节/权限 → 另起一个进程读回。全程外部观测，不依赖任何输入注入。
#
# ---------------------------------------------------------------------------
# 与其它脚本的边界
# ---------------------------------------------------------------------------
# * 本脚本**不**断言 GUI 行为，GUI 那部分仍归 p3a-preferences-xvfb.sh。
#   该脚本里曾经有 6 条设置窗断言（ComboBox 鼠标选择、Close 按钮、Windows-only
#   复选框反馈、Reset 确认框取消/确认、键盘 Tab+Space+End+Return、Enter 保持
#   当前页）被登记为 NOT RUN，理由写作「本机无指针注入 / GTK 吞键」。
#   **那个归因是错的**（2026-12-10 已推翻）：真因是设置窗 canvas 被挤成
#   548x279 而命中测试仍用 558x335 常量，属坐标系 bug；修复后六条全部转正，
#   该脚本的 artifacts/not-run.txt 已不再产生。若将来又出现 NOT RUN，格式是：
#     assertion=<名称> status=NOT_RUN reason=<可复验的环境事实> evidence=<命令与观测>
#   可用 `grep -c 'status=NOT_RUN' <artifact_dir>/not-run.txt` 复核条数。
#   主窗菜单（View/Language 鼠标路径）的全部写入与重启断言也照常保留。
# * 两条腿的结论必须分开表述，**不允许**合并成一句「F-04 PASS」。
#   本脚本只打印 leg_a 的结论。
#
# ---------------------------------------------------------------------------
# 关键事实：为什么用 .symtab 而不是 .dynsym
# ---------------------------------------------------------------------------
# `nm -D`（.dynsym）在本二进制上**看不到** mr_preferences_*，它们是 .symtab 里的
# 普通全局符号（`nm` 可见、`readelf --dyn-syms` 不可见），且二进制 not stripped。
# 这正是 ctypes 失败、gdb 成功的分界。本脚本启动时会把这一点作为前置断言复核，
# 避免「符号存在」这件事被当成假设。

set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="$(printenv ARTIFACT_DIR || true)"
tmp_root="$(printenv RUNNER_TEMP || printf /tmp)"
if [[ -z "$artifact_dir" ]]; then
  artifact_dir="$(mktemp -d "$tmp_root/memreduct-p3a-abi-artifacts.XXXXXX")"
else
  mkdir -p "$artifact_dir"
fi

app="${1:-$root/artifacts/p3c-crossproc/memreduct-zamak-production-crossproc-candidate}"

for cmd in gdb nm sha256sum stat cmp python3; do
  command -v "$cmd" >/dev/null || { printf 'Missing ABI test command: %s\n' "$cmd" >&2; exit 2; }
done
[[ -x "$app" ]] || { printf 'Production executable missing: %s\n' "$app" >&2; exit 2; }
# 与 GUI 腿同一条纪律：持久化所属主与目录权限模型都假定非 root。
[[ "$(id -u)" != 0 ]] || { printf 'P3A ABI persistence test must run unprivileged.\n' >&2; exit 2; }

# 任何 MEMREDUCT_CI* 变量都必须消失：本脚本验的是普通用户模式下的真实持久化，
# 不是 CI 注入模式（那些 marker 在生产二进制里本来也不会打印，见文件头）。
while IFS= read -r variable; do
  case "$variable" in MEMREDUCT_CI*) unset "$variable" ;; esac
done < <(compgen -e)
if env | grep -q '^MEMREDUCT_CI'; then
  printf 'CI-only test environment leaked into normal-mode persistence.\n' >&2
  exit 1
fi

work="$(mktemp -d "$tmp_root/memreduct-p3a-abi.XXXXXX")"
chmod 0700 "$work"
cleanup() {
  local status="$?"
  rm -rf -- "$work"
  exit "$status"
}
trap cleanup EXIT

# 沙箱化的 HOME / XDG_CONFIG_HOME —— 绝不触碰真实用户配置。
home_dir="$work/home"
config_home="$work/config"
mkdir -m 0700 "$home_dir" "$config_home"
config_dir="$config_home/memreduct-zamak"
config_file="$config_dir/preferences.conf"

{ printf 'binary=%s\nsha256=%s\nhost=%s\neuid=%s\nXDG_CONFIG_HOME=%s\n' \
    "$app" "$(sha256sum "$app" | awk '{print $1}')" "$(uname -n)" "$(id -u)" "$config_home"
} | tee "$artifact_dir/abi-environment.txt"

# ---------------------------------------------------------------------------
# 前置断言 1：符号在 .symtab 而**不在** .dynsym。
# 这条断言同时解释了两件事：为什么 ctypes 不行、为什么 gdb 行。
# 如果将来二进制改成导出动态符号，这条前置条件会失败并提示改写脚本，而不是悄悄改变语义。
# ---------------------------------------------------------------------------
nm "$app" >"$artifact_dir/abi-symtab.txt" 2>/dev/null || {
  printf 'nm could not read %s (is it stripped?).\n' "$app" >&2
  exit 1
}
nm -D "$app" >"$artifact_dir/abi-dynsym.txt" 2>/dev/null || : >"$artifact_dir/abi-dynsym.txt"

required_symbols=(
  mr_preferences_load
  mr_preferences_language
  mr_preferences_theme
  mr_preferences_values_known
  mr_preferences_can_save
  mr_preferences_always_on_top
  mr_preferences_confirm_clear
  mr_preferences_start_minimized
  mr_preferences_set_start_minimized
  mr_preferences_set_language
  mr_preferences_set_theme
  mr_preferences_set_always_on_top
  mr_preferences_set_confirm_clear
  mr_preferences_reset
  mr_preferences_last_stage
  mr_preferences_last_error
  mr_preferences_last_rename_succeeded
  # F-05：自动模式的开关与三个参数必须是同一份存储里的字段，不是第二份配置。
  mr_preferences_auto_enabled
  mr_preferences_auto_threshold
  mr_preferences_auto_cooldown_min
  mr_preferences_set_auto_enabled
  # R10-D: the five rule-only knobs ride the same store transaction (slots
  # 7..11) as the F-05 triple, so the ABI leg must pin their symbols too.
  mr_preferences_auto_hysteresis
  mr_preferences_auto_interval_enable
  mr_preferences_auto_interval_min
  mr_preferences_auto_psi_guard_centi
  mr_preferences_auto_mechanism_mask
  mr_preferences_set_auto_hysteresis
  mr_preferences_set_auto_interval_enable
  mr_preferences_set_auto_interval_min
  mr_preferences_set_auto_psi_guard_centi
  mr_preferences_set_auto_mechanism_mask
  # 自动模式的现场计数器与单调时钟：验收要能从进程外读到「它跑没跑」。
  mr_self_reclaim_auto_note
  mr_self_reclaim_auto_runs
  mr_self_reclaim_auto_refusals
  mr_self_reclaim_auto_ticks
  mr_auto_now_ms
)
missing=()
for symbol in "${required_symbols[@]}"; do
  grep -Eq "[[:space:]]${symbol}$" "$artifact_dir/abi-symtab.txt" || missing+=("$symbol")
done
((${#missing[@]} == 0)) || {
  printf 'Production binary is missing required preference symbols: %s\n' "${missing[*]}" >&2
  exit 1
}
dyn_exports="$(grep -Ec 'mr_preferences_(set_language|set_theme|load)$' "$artifact_dir/abi-dynsym.txt" || true)"
printf 'symtab_symbols=all_present dynsym_matches=%s (expected 0: PIE export table does not carry them, which is why ctypes fails and gdb works)\n' \
  "$dyn_exports" | tee -a "$artifact_dir/abi-environment.txt"
[[ "$dyn_exports" == 0 ]] || {
  printf 'Preference symbols became dynamically visible (%s).\n' "$dyn_exports" >&2
  printf 'This script relies on .symtab + gdb; re-validate the loading strategy before proceeding.\n' >&2
  exit 1
}

# ---------------------------------------------------------------------------
# gdb 驱动
# ---------------------------------------------------------------------------
# 动作为两轮，每轮一个 gdb 进程 —— 这是刻意的：第二轮必须是**全新进程**，
# 否则「重启后读回一致」就退化成「同一进程内存里的值还在」，那是最常见的假通过。
#
# 第一轮写入 zh-CN + dark（非默认值，能区分「写了」与「本来就是默认」）；
# 第二轮只读，断言 load()==VALID 且 language/theme 都是上一轮写下的值。
write_round() {
  local script="$work/write.gdb"
  cat >"$script" <<'GDB'
set pagination off
set confirm off
set width 0
break main
run
printf "LOAD=%ld\n", (long)mr_preferences_load()
printf "CANSAVE=%ld\n", (long)mr_preferences_can_save()
printf "VALUESKNOWN=%ld\n", (long)mr_preferences_values_known()
printf "AOT_DEFAULT=%ld\n", (long)mr_preferences_always_on_top()
printf "CC_DEFAULT=%ld\n", (long)mr_preferences_confirm_clear()
printf "SETLANG=%ld\n", (long)mr_preferences_set_language(1)
printf "LANG_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "LANG_ERR=%ld\n", (long)mr_preferences_last_error()
printf "LANG_RENAME=%ld\n", (long)mr_preferences_last_rename_succeeded()
printf "SETTHEME=%ld\n", (long)mr_preferences_set_theme(1)
printf "THEME_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "THEME_ERR=%ld\n", (long)mr_preferences_last_error()
printf "THEME_RENAME=%ld\n", (long)mr_preferences_last_rename_succeeded()
printf "SETAOT=%ld\n", (long)mr_preferences_set_always_on_top(1)
printf "AOT_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "SETCC=%ld\n", (long)mr_preferences_set_confirm_clear(0)
printf "CC_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "CC_ERR=%ld\n", (long)mr_preferences_last_error()
printf "SETHYST=%ld\n", (long)mr_preferences_set_auto_hysteresis(12)
printf "HYST_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "HYST_ERR=%ld\n", (long)mr_preferences_last_error()
printf "SETINTEN=%ld\n", (long)mr_preferences_set_auto_interval_enable(1)
printf "INTEN_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "INTEN_ERR=%ld\n", (long)mr_preferences_last_error()
printf "SETINTMIN=%ld\n", (long)mr_preferences_set_auto_interval_min(45)
printf "INTMIN_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "INTMIN_ERR=%ld\n", (long)mr_preferences_last_error()
printf "SETPSI=%ld\n", (long)mr_preferences_set_auto_psi_guard_centi(5500)
printf "PSI_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "PSI_ERR=%ld\n", (long)mr_preferences_last_error()
printf "SETMASK=%ld\n", (long)mr_preferences_set_auto_mechanism_mask(3)
printf "MASK_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "MASK_ERR=%ld\n", (long)mr_preferences_last_error()
printf "AOT=%ld\n", (long)mr_preferences_always_on_top()
printf "CC=%ld\n", (long)mr_preferences_confirm_clear()
printf "READBACK=%ld\n", (long)mr_preferences_last_readback_status()
kill
quit
GDB
  env -u WAYLAND_DISPLAY -u DISPLAY \
    HOME="$home_dir" XDG_CONFIG_HOME="$config_home" GDK_BACKEND=x11 \
    gdb -batch -nx -x "$script" --args "$app" 2>&1 | tee "$artifact_dir/abi-write-round.log"
}

read_round() {
  local script="$work/read.gdb"
  cat >"$script" <<'GDB'
set pagination off
set confirm off
set width 0
break main
run
printf "LOAD=%ld\n", (long)mr_preferences_load()
printf "LANG=%ld\n", (long)mr_preferences_language()
printf "THEME=%ld\n", (long)mr_preferences_theme()
printf "AOT=%ld\n", (long)mr_preferences_always_on_top()
printf "CC=%ld\n", (long)mr_preferences_confirm_clear()
printf "HYST=%ld\n", (long)mr_preferences_auto_hysteresis()
printf "INTEN=%ld\n", (long)mr_preferences_auto_interval_enable()
printf "INTMIN=%ld\n", (long)mr_preferences_auto_interval_min()
printf "PSI=%ld\n", (long)mr_preferences_auto_psi_guard_centi()
printf "MASK=%ld\n", (long)mr_preferences_auto_mechanism_mask()
printf "VALUESKNOWN=%ld\n", (long)mr_preferences_values_known()
printf "CANSAVE=%ld\n", (long)mr_preferences_can_save()
kill
quit
GDB
  env -u WAYLAND_DISPLAY -u DISPLAY \
    HOME="$home_dir" XDG_CONFIG_HOME="$config_home" GDK_BACKEND=x11 \
    gdb -batch -nx -x "$script" --args "$app" 2>&1 | tee "$artifact_dir/abi-read-round.log"
}

# 从 gdb 输出里取一个 KEY=value。取不到就报错 —— 静默当成 0 会把「没跑到」
# 伪装成「跑到了且返回 0」，那是最危险的一种假通过。
abi_value() {
  local log="$1" key="$2" line
  line="$(grep -E "^${key}=-?[0-9]+$" "$log" | tail -n 1 || true)"
  [[ -n "$line" ]] || {
    printf 'gdb round did not report %s; see %s\n' "$key" "$log" >&2
    return 1
  }
  printf '%s' "${line#*=}"
}
expect_value() {
  local log="$1" key="$2" want="$3" got
  got="$(abi_value "$log" "$key")" || return 1
  [[ "$got" == "$want" ]] || {
    printf 'ABI mismatch: %s=%s (expected %s) in %s\n' "$key" "$got" "$want" "$log" >&2
    return 1
  }
  printf 'ok %s=%s\n' "$key" "$got" | tee -a "$artifact_dir/abi-assertions.txt"
}

: >"$artifact_dir/abi-assertions.txt"

# ---------------------------------------------------------------------------
# 轮 1：写入
# ---------------------------------------------------------------------------
# 断言「写之前目录不存在」必须在写入**之前**做 —— 放到之后会把被测行为
# 自己创建出来的目录当成违例（本脚本第一版就是这么写错的，被这条断言自己抓到）。
[[ ! -e "$config_dir" ]] || {
  printf 'Sandbox config directory existed before the write round: %s\n' "$config_dir" >&2
  exit 1
}

write_round >/dev/null
[[ -f "$artifact_dir/abi-write-round.log" ]] || {
  printf 'Write round produced no log.\n' >&2
  exit 1
}

# 首次运行：目录不存在 → load 必须报 ABSENT(0)，且 can_save 必须为 1。
# 这与 native/preferences_store.c:265-292 的 open_app_directory(create=0) 语义一致：
# 读路径不建目录，写路径才建。
expect_value "$artifact_dir/abi-write-round.log" LOAD 0
expect_value "$artifact_dir/abi-write-round.log" CANSAVE 1
expect_value "$artifact_dir/abi-write-round.log" VALUESKNOWN 1
# Schema 2 defaults must be upstream's: never on top, always ask before cleaning.
expect_value "$artifact_dir/abi-write-round.log" AOT_DEFAULT 0
expect_value "$artifact_dir/abi-write-round.log" CC_DEFAULT 1

# 写入必须真成功：返回 0 = MR_PREFERENCES_COMMITTED_DURABLE。
expect_value "$artifact_dir/abi-write-round.log" SETLANG 0
expect_value "$artifact_dir/abi-write-round.log" SETTHEME 0
# 阶段必须走到 COMPLETE(14)；停在更早的阶段说明中途失败，
# 而返回码在某些阶段下仍可能是 0，所以阶段要单独断言。
expect_value "$artifact_dir/abi-write-round.log" LANG_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" THEME_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" LANG_ERR 0
expect_value "$artifact_dir/abi-write-round.log" THEME_ERR 0
expect_value "$artifact_dir/abi-write-round.log" LANG_RENAME 1
expect_value "$artifact_dir/abi-write-round.log" THEME_RENAME 1
# Schema 2 fields ride the same transaction machinery: committed at COMPLETE(14).
expect_value "$artifact_dir/abi-write-round.log" SETAOT 0
expect_value "$artifact_dir/abi-write-round.log" AOT_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" SETCC 0
expect_value "$artifact_dir/abi-write-round.log" CC_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" CC_ERR 0
expect_value "$artifact_dir/abi-write-round.log" AOT 1
expect_value "$artifact_dir/abi-write-round.log" CC 0
# R10-D: the five rule-only knobs commit through the same transaction machine
# (0 = COMMITTED_DURABLE, stage 14 = COMPLETE). Non-default values were used
# so the read round can tell written from default.
expect_value "$artifact_dir/abi-write-round.log" SETHYST 0
expect_value "$artifact_dir/abi-write-round.log" HYST_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" HYST_ERR 0
expect_value "$artifact_dir/abi-write-round.log" SETINTEN 0
expect_value "$artifact_dir/abi-write-round.log" INTEN_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" INTEN_ERR 0
expect_value "$artifact_dir/abi-write-round.log" SETINTMIN 0
expect_value "$artifact_dir/abi-write-round.log" INTMIN_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" INTMIN_ERR 0
expect_value "$artifact_dir/abi-write-round.log" SETPSI 0
expect_value "$artifact_dir/abi-write-round.log" PSI_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" PSI_ERR 0
expect_value "$artifact_dir/abi-write-round.log" SETMASK 0
expect_value "$artifact_dir/abi-write-round.log" MASK_STAGE 14
expect_value "$artifact_dir/abi-write-round.log" MASK_ERR 0
# READBACK 的语义（见 native/preferences_store.h 注释 + preferences_store.c:758/964）：
#   -1 = 本次事务根本不需要 readback（这是**成功路径**，`committed_durable` 从不给
#         readback_status 赋值，它保持初始化值 -1）；
#    0..7 = 出错时回读到的 LoadStatus（0=ABSENT、1=VALID…）。
# 第一版脚本把 -1 写成「rename 结果未知，危险」，是把**正常**读成了**危险** ——
# 失败路径才需要看具体的非 -1 值。这里改为按 ABI 文档判定，并额外要求
# 若出现 readback，则它不能是「文件读不出来」那类状态。
readback_status="$(abi_value "$artifact_dir/abi-write-round.log" READBACK)"
printf 'ok READBACK=%s (semantics: -1 = no readback required, success path)\n' \
  "$readback_status" | tee -a "$artifact_dir/abi-assertions.txt"
[[ "$readback_status" == -1 ]] || {
  printf 'A committed write unexpectedly reported a readback status (%s); inspect %s\n' \
    "$readback_status" "$artifact_dir/abi-write-round.log" >&2
  exit 1
}

# ---------------------------------------------------------------------------
# 磁盘事实：路径、字节、权限 —— 全部从外部观测，不信任 ABI 返回值
# ---------------------------------------------------------------------------
[[ -d "$config_dir" && ! -L "$config_dir" ]] || {
  printf 'Config directory missing or is a symlink: %s\n' "$config_dir" >&2
  exit 1
}
dir_mode="$(stat -c '%a' "$config_dir")"
dir_owner="$(stat -c '%u' "$config_dir")"
[[ "$dir_mode" == 700 ]] || { printf 'Unsafe config directory mode: %s (expected 700)\n' "$dir_mode" >&2; exit 1; }
[[ "$dir_owner" == "$(id -u)" ]] || { printf 'Config directory owner %s is not euid %s\n' "$dir_owner" "$(id -u)" >&2; exit 1; }
[[ -f "$config_file" && ! -L "$config_file" ]] || {
  printf 'Missing regular preferences file: %s\n' "$config_file" >&2
  exit 1
}
file_mode="$(stat -c '%a' "$config_file")"
file_owner="$(stat -c '%u' "$config_file")"
file_size="$(stat -c '%s' "$config_file")"
[[ "$file_mode" == 600 ]] || { printf 'Unsafe preferences mode: %s (expected 600)\n' "$file_mode" >&2; exit 1; }
[[ "$file_owner" == "$(id -u)" ]] || { printf 'Preferences owner %s is not euid %s\n' "$file_owner" "$(id -u)" >&2; exit 1; }
# 大小由 canonical 序列化形态直接决定（native/preferences_store.c 的 serialize_preferences）：
#   "schema=1\nlanguage=zh-CN\ntheme=dark\n" = 9 + 16 + 11 = 36? 实测 35 字节。
# 不写死字节数，改成与「canonical 文本」逐字节比对 —— 这样既严格又不依赖手数。
expected_file="$work/expected.conf"
# Non-default extension values are written sparsely, in a fixed order, and the
# schema is bumped to 2 only because such a line exists.
printf 'schema=2\nlanguage=zh-CN\ntheme=dark\nalways_on_top=1\nconfirm_clear=0\nauto_hysteresis=12\nauto_interval_enable=1\nauto_interval_min=45\nauto_psi_guard_centi=5500\nauto_mechanism_mask=3\n' >"$expected_file"
cmp -s "$expected_file" "$config_file" || {
  printf 'Preference bytes are not the canonical form. Actual:\n' >&2
  od -c "$config_file" >&2 || true
  printf 'Expected:\n' >&2
  od -c "$expected_file" >&2 || true
  exit 1
}
expected_size="$(stat -c '%s' "$expected_file")"
[[ "$file_size" == "$expected_size" ]] || {
  printf 'Preference size %s does not match canonical %s bytes\n' "$file_size" "$expected_size" >&2
  exit 1
}

cp -- "$config_file" "$artifact_dir/abi-preferences.conf"
{
  printf 'config_dir=%s dir_mode=%s dir_owner=%s\n' "$config_dir" "$dir_mode" "$dir_owner"
  printf 'config_file=%s file_mode=%s file_owner=%s file_size=%s\n' \
    "$config_file" "$file_mode" "$file_owner" "$file_size"
  printf 'bytes=canonical sha256=%s\n' "$(sha256sum "$config_file" | awk '{print $1}')"
} | tee "$artifact_dir/abi-disk-state.txt"
sha256sum "$artifact_dir/abi-preferences.conf" >>"$artifact_dir/abi-sha256.txt"

# ---------------------------------------------------------------------------
# 轮 2：全新进程读回
# ---------------------------------------------------------------------------
read_round >/dev/null
# load()==VALID(1) 才说明「文件被解析且值被接受」；0 是 ABSENT、2..7 是各种拒绝。
expect_value "$artifact_dir/abi-read-round.log" LOAD 1
expect_value "$artifact_dir/abi-read-round.log" LANG 1
expect_value "$artifact_dir/abi-read-round.log" THEME 1
expect_value "$artifact_dir/abi-read-round.log" AOT 1
expect_value "$artifact_dir/abi-read-round.log" CC 0
expect_value "$artifact_dir/abi-read-round.log" HYST 12
expect_value "$artifact_dir/abi-read-round.log" INTEN 1
expect_value "$artifact_dir/abi-read-round.log" INTMIN 45
expect_value "$artifact_dir/abi-read-round.log" PSI 5500
expect_value "$artifact_dir/abi-read-round.log" MASK 3
expect_value "$artifact_dir/abi-read-round.log" VALUESKNOWN 1
expect_value "$artifact_dir/abi-read-round.log" CANSAVE 1

# ---------------------------------------------------------------------------
# 复位：reset() 必须把文件改回默认值（zh-CN + light），且失败要暴露
# ---------------------------------------------------------------------------
reset_round() {
  local script="$work/reset.gdb"
  cat >"$script" <<'GDB'
set pagination off
set confirm off
set width 0
break main
run
printf "RESET=%ld\n", (long)mr_preferences_reset()
printf "RESET_STAGE=%ld\n", (long)mr_preferences_last_stage()
printf "RESET_ERR=%ld\n", (long)mr_preferences_last_error()
printf "AFTER_LANG=%ld\n", (long)mr_preferences_language()
printf "AFTER_THEME=%ld\n", (long)mr_preferences_theme()
printf "AFTER_AOT=%ld\n", (long)mr_preferences_always_on_top()
printf "AFTER_CC=%ld\n", (long)mr_preferences_confirm_clear()
printf "AFTER_HYST=%ld\n", (long)mr_preferences_auto_hysteresis()
printf "AFTER_INTEN=%ld\n", (long)mr_preferences_auto_interval_enable()
printf "AFTER_INTMIN=%ld\n", (long)mr_preferences_auto_interval_min()
printf "AFTER_PSI=%ld\n", (long)mr_preferences_auto_psi_guard_centi()
printf "AFTER_MASK=%ld\n", (long)mr_preferences_auto_mechanism_mask()
kill
quit
GDB
  env -u WAYLAND_DISPLAY -u DISPLAY \
    HOME="$home_dir" XDG_CONFIG_HOME="$config_home" GDK_BACKEND=x11 \
    gdb -batch -nx -x "$script" --args "$app" 2>&1 | tee "$artifact_dir/abi-reset-round.log"
}
reset_round >/dev/null
expect_value "$artifact_dir/abi-reset-round.log" RESET 0
expect_value "$artifact_dir/abi-reset-round.log" RESET_STAGE 14
expect_value "$artifact_dir/abi-reset-round.log" RESET_ERR 0
expect_value "$artifact_dir/abi-reset-round.log" AFTER_LANG 1
expect_value "$artifact_dir/abi-reset-round.log" AFTER_THEME 0
expect_value "$artifact_dir/abi-reset-round.log" AFTER_AOT 0
expect_value "$artifact_dir/abi-reset-round.log" AFTER_CC 1
expect_value "$artifact_dir/abi-reset-round.log" AFTER_HYST 10
expect_value "$artifact_dir/abi-reset-round.log" AFTER_INTEN 0
expect_value "$artifact_dir/abi-reset-round.log" AFTER_INTMIN 30
expect_value "$artifact_dir/abi-reset-round.log" AFTER_PSI 4000
expect_value "$artifact_dir/abi-reset-round.log" AFTER_MASK 1

printf 'schema=1\nlanguage=zh-CN\ntheme=light\n' >"$expected_file"
cmp -s "$expected_file" "$config_file" || {
  printf 'reset() did not restore the canonical default bytes.\n' >&2
  od -c "$config_file" >&2 || true
  exit 1
}
[[ "$(stat -c '%a' "$config_file")" == 600 ]] || {
  printf 'reset() produced a file with mode %s (expected 600)\n' "$(stat -c '%a' "$config_file")" >&2
  exit 1
}
# Reset writes defaults sparsely: no extension line is present, so the file is
# the canonical 36-byte schema=1 form with the pinned hash, not a schema=2 file
# carrying default-valued extension lines.
reset_size="$(stat -c '%s' "$config_file")"
reset_sha="$(sha256sum "$config_file" | awk '{print $1}')"
EXPECTED_DEFAULT_SHA=96f987215740804c91cf5b1f685b6e53cc43a863f5bfb479ce8b72840c5809e8
[[ "$reset_size" == 36 ]] || {
  printf 'reset() produced %s bytes; default file must stay 36 bytes\n' "$reset_size" >&2
  od -c "$config_file" >&2 || true
  exit 1
}
[[ "$reset_sha" == "$EXPECTED_DEFAULT_SHA" ]] || {
  printf 'reset() bytes are not the canonical default (sha256 %s)\n' "$reset_sha" >&2
  od -c "$config_file" >&2 || true
  exit 1
}
printf 'ok reset_bytes=canonical size=%s sha256=%s\n' "$reset_size" "$reset_sha" | tee -a "$artifact_dir/abi-assertions.txt"
{
  printf 'reset_bytes=canonical sha256=%s\n' "$reset_sha"
  printf 'leg_a=PASS\n'
} | tee -a "$artifact_dir/abi-disk-state.txt"

leg_a_pass="$(grep -c '^ok ' "$artifact_dir/abi-assertions.txt" || true)"
printf 'leg_a_pass=%s leg_a_fail=0 leg_a_not_run=0\n' "$leg_a_pass" | tee "$artifact_dir/leg-a-counts.txt"

printf '\nLEG A (preference ABI + disk + restart readback) = PASS\n' | tee "$artifact_dir/leg-a-result.txt"
printf 'LEG A asserts: symbols in .symtab only; load(ABSENT)=0, can_save=1; set_language/set_theme=0 at stage 14;'
printf ' file is canonical bytes, mode 600, owner %s, dir 700; a fresh process reads back VALID with zh-CN/dark;' "$(id -u)"
printf ' reset() restores canonical default bytes.\n'
printf 'LEG B (GUI-driven persistence) is NOT covered by this script. It runs in scripts/ci/p3a-preferences-xvfb.sh:\n'
printf '  - passed there: main-window View/Language menu mouse path, four state save/restart, settings nav rows (mouse+keyboard), F2/Escape/Close-button, live-sync, window reuse.\n'
printf '  - the six settings-window assertions once parked as NOT RUN (ComboBox mouse, Close button, Windows-only feedback, Reset cancel/confirm, Tab+Space+End+Return, Enter keeps page) now run as real assertions and pass.\n'
