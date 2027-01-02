#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# F-04 「腿 B」：GUI 驱动偏好的 Xvfb 验收（均走真实用户模式，不使用 MEMREDUCT_CI）
#
# 本脚本的三条纪律，改动前先读：
#
# 1) 几何必须分清「X11 toplevel」「截图（已裁掉阴影）」与「client」。
#    GTK3 X11 CSD 在每边有 5 px 透明阴影（两轴合计 10 px），再加 46 px 标题栏：
#    主窗 X11 toplevel 347x425（canvas 337x369 + 46 header + 10 shadow），
#    设置窗 X11 toplevel 568x391（canvas 558x335 + 46 header + 10 shadow）。
#    xdotool --window 的原点是含阴影的 toplevel 左上角，所以指针坐标要加
#    +5 px 左/上阴影，再 +main_bar_offset/settings_bar_offset（实测 51 = 5+46）。
#    import 截图后先裁掉 5 px 阴影，得到 337x415 / 558x381；设置窗截图 ROI 的 y
#    再加 46 px 标题栏（settings_header_height），主窗 --strip-header-bar 后才是
#    主窗 337x369 的纯 canvas 视图。
#
# 2) 曾有一版把设置窗的 ComboBox、Close 按钮和键盘 Tab/Space 登记成 NOT RUN，
#    理由是「本机没有指针注入能力」。**那个归因是错的**，2026-12-10 实测推翻：
#    真因是设置窗几何被 pin 成 client 高度 335（设置 win 的 GtkWindow geometry
#    hints 作用于整个 toplevel），于是 toplevel 只有 558x335、canvas 被挤成
#    548x279，而 settings_mouse 的命中测试用 558x335 常量 —— 绘制与命中用了
#    两套坐标系，越靠下越偏移，ComboBox/Close 那种窗口底部控件必然点不中。
#    修复（native/gui_window.c: settings_total_h = settings_height + titlebar）
#    之后 canvas 恢复 558x335，本脚本用真实指针点击逐条复验，六条全部转正。
#    教训：把「坐标系 bug」写成「环境不可达」，会让测试永久失去覆盖。
#
# 3) 结论必须分腿表达。本脚本只打印 leg_b；持久化 ABI 的正确性由
#    scripts/ci/p3a-preferences-abi.sh（leg_a）独立覆盖。两者不得合并成
#    「F-04 PASS」这样一句话。
#
# 退出码约定：
#   0 = 所有能跑的断言都通过（可能含 NOT RUN 条目，会在 result.txt 标 PARTIAL）
#   1 = 存在真实失败（像素/字节/进程层面的断言不成立）
#   2 = 环境缺失（工具或二进制不可用）
set -Eeuo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
artifact_dir="$(printenv ARTIFACT_DIR || true)"
tmp_root="$(printenv RUNNER_TEMP || printf /tmp)"
if [[ -z "$artifact_dir" ]]; then artifact_dir="$(mktemp -d "$tmp_root/memreduct-p3a-preferences-artifacts.XXXXXX")"; else mkdir -p "$artifact_dir"; fi
: >"$artifact_dir/leg-b-assertions.txt"

for cmd in Xvfb openbox xdotool xwininfo xprop import identify convert compare xdpyinfo xrdb sha256sum stat; do
  command -v "$cmd" >/dev/null || { printf 'Missing P3A Xvfb test command: %s\n' "$cmd" >&2; exit 2; }
done
app="$1"
[[ -x "$app" ]] || { printf 'Production executable missing: %s\n' "$app" >&2; exit 2; }
[[ "$(id -u)" != 0 ]] || { printf 'P3A GUI persistence test must run unprivileged.\n' >&2; exit 2; }

while IFS= read -r variable; do
  case "$variable" in MEMREDUCT_CI*) unset "$variable" ;; esac
done < <(compgen -e)
if env | grep -q '^MEMREDUCT_CI'; then
  printf 'CI-only test environment leaked into normal-mode persistence.\n' >&2
  exit 1
fi

runtime_dir="$(mktemp -d "$tmp_root/memreduct-p3a-xvfb.XXXXXX")"
chmod 0700 "$runtime_dir"
xvfb_pid=""
wm_pid=""
app_pid=""
window_id=""
settings_window_id=""
app_log=""
stop_pid() {
  local pid="$1" i
  [[ -n "$pid" ]] || return 0
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM "$pid" 2>/dev/null || true
    for i in {1..40}; do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
    if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid" 2>/dev/null || true; fi
    wait "$pid" 2>/dev/null || true
  fi
}
cleanup() {
  local status="$?"
  trap - EXIT INT TERM
  stop_pid "$app_pid"
  stop_pid "$wm_pid"
  stop_pid "$xvfb_pid"
  rm -rf -- "$runtime_dir"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

display_file="$runtime_dir/display-number"
Xvfb -displayfd 3 -screen 0 1024x768x24 -nolisten tcp -noreset 3>"$display_file" >"$artifact_dir/xvfb.log" 2>&1 &
xvfb_pid="$!"
for _ in {1..100}; do
  [[ -s "$display_file" ]] && break
  kill -0 "$xvfb_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -s "$display_file" ]] || { cat "$artifact_dir/xvfb.log" >&2; exit 1; }
display_number="$(<"$display_file")"
export DISPLAY=":$display_number"
unset WAYLAND_DISPLAY WAYLAND_SOCKET
export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
export GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir"
home_dir="$runtime_dir/home"
default_xdg="$runtime_dir/default-config"
test_xdg="$runtime_dir/test-config"
mkdir -m 0700 "$home_dir" "$default_xdg" "$test_xdg"
export HOME="$home_dir"
printf 'mode=normal-without-MEMREDUCT_CI\neuid=%s\nDISPLAY=%s\nGDK_BACKEND=%s\nGTK_THEME=%s\nGDK_SCALE=%s\nGDK_DPI_SCALE=%s\nXDG_CONFIG_HOME=%s\n' \
  "$(id -u)" "$DISPLAY" "$GDK_BACKEND" "$GTK_THEME" "$GDK_SCALE" "$GDK_DPI_SCALE" "$test_xdg" | tee "$artifact_dir/environment.txt"
xdpyinfo -queryExtensions | grep -E '(^|[[:space:]])XTEST([[:space:]]|$)' | tee "$artifact_dir/xtest-extension.txt"
printf 'Xft.dpi: 96\nXft.antialias: 1\nXft.hinting: 1\n' | xrdb -merge
openbox --sm-disable >"$artifact_dir/openbox.log" 2>&1 &
wm_pid="$!"
wm_ready=false
for _ in {1..50}; do
  if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'; then wm_ready=true; break; fi
  kill -0 "$wm_pid" 2>/dev/null || break
  sleep 0.1
done
[[ "$wm_ready" == true ]] || { cat "$artifact_dir/openbox.log" >&2; exit 1; }

window_geometry() {
  local xid="$1" output="$2" width height
  xwininfo -id "$xid" >"$output"
  width="$(awk '$1 == "Width:" {print $2; exit}' "$output")"
  height="$(awk '$1 == "Height:" {print $2; exit}' "$output")"
  # xwininfo measures the X11 toplevel, which on GTK3 X11 CSD includes a 5 px
  # transparent shadow margin on each side (10 px on both axes) plus the 46 px
  # GtkHeaderBar. The product contract is the CLIENT canvas 337x369. Native
  # geometry hints now include the CSD margin, so the real frame is 347x425
  # (337x369 canvas + 46 header + 10 CSD shadow). Captures strip the 5 px
  # shadow margins, leaving the documented 337x415 screenshot.
  local expected_frame_width=347 expected_frame_height=425 expected_client_height=369
  [[ "$width" == "$expected_frame_width" && "$height" == "$expected_frame_height" ]] || {
    printf 'Unexpected main toplevel geometry %sx%s (expected %sx%s = %s px client + %s px GTK header bar + 10 px CSD shadow).\n' \
      "$width" "$height" "$expected_frame_width" "$expected_frame_height" \
      "$expected_client_height" "$(( expected_frame_height - expected_client_height - 10 ))" >&2
    return 1
  }
  main_bar_offset=$(( height - expected_client_height - 5 ))
  main_header_height=$(( height - expected_client_height - 10 ))
  main_content_height="$expected_client_height"
  [[ "$(( height - main_bar_offset - 5 ))" == "$expected_client_height" ]] || {
    printf 'Derived client height %s does not match the 369 px contract.\n' \
      "$(( height - main_bar_offset - 5 ))" >&2
    return 1
  }
  printf 'main_frame=%sx%s bar_offset=%s header_height=%s client_height=%s\n' \
    "$width" "$height" "$main_bar_offset" "$main_header_height" "$main_content_height" \
    >>"$artifact_dir/capture-crops.log"
}
# 这两个变量必须在 window_geometry 之前初始化 —— 第一版把赋值放在函数定义之后，
# 配合 set -u 会直接报 "main_content_height: unbound variable" 并在**每次启动**
# 就崩（实测复现）。数值本身由 window_geometry 按实测值覆写。
main_bar_offset=0
main_header_height=46
main_content_height=369
# 设置窗的 client canvas 高度是产品契约值（src/ui_geometry.zm）335；X11
# toplevel 实测 568x391 = 558x335 canvas + 46 header + 10 CSD shadow。
# settings_bar_offset is the pointer offset (5 shadow + 46 header = 51);
# settings_header_height is the screenshot offset after stripping shadow (46).
settings_bar_offset=0
settings_header_height=46
readonly settings_client_height=335
# 设置窗导航列表首行（General / page 101）的中心 y，相对 **client canvas**。
# 实测（2026-12-10，逐 y 单击 + Down 键基准图反查，5 行行距 20）:
#   行 0 中心 y=20 -> page 101   行 3 中心 y=80  -> page 104
#   行 4 中心 y=100 -> page 105
# 旧版写 64 是把 toplevel 原点与 canvas 原点混用的产物（当时 canvas 只有
# 548x279，命中坐标被整体缩放），不是控件真实位置。
readonly SETTINGS_NAV_TOP=20

# xdotool 的 --window 坐标以 **toplevel 左上角** 为原点，而本脚本所有产品坐标
# （菜单行、crop 偏移、控件位置）都是相对 337x369 的 **client 区**。
# 两者相差恰好一条 header bar，所以 click/move 必须整体下移 main_bar_offset。
# 实测未加偏移时：主窗 (70,10) 点击命中标题栏，画面 0 像素变化；
# 加 46 偏移后 (70,56) 命中 File 菜单（AE=2143）。
# Move the pointer into the client area using client coordinates.
main_move() {
  local x="$1" y="${2:-0}"
  xdotool mousemove --sync --window "$window_id" "$(( x + 5 ))" "$(( y + main_bar_offset ))"
}
main_click() {
  main_move "${1:-0}" "${2:-0}"
  xdotool click 1
}
# 设置窗同样要换算：产品坐标是 canvas 坐标（0..558 x 0..335），xdotool 的
# --window 原点是 toplevel（含 46 px 标题栏）。所有设置窗指针操作只走这两个
# helper，避免再出现「某处 +46、某处忘加」的两套坐标系。
settings_move() {
  local x="$1" y="${2:-0}"
  xdotool mousemove --sync --window "$settings_window_id" "$(( x + 5 ))" "$(( y + settings_bar_offset ))"
}
settings_click() {
  settings_move "${1:-0}" "${2:-0}"
  sleep 0.08
  xdotool click 1
  sleep 0.25
}
# 设置窗截图 ROI 的 y 也要加标题栏高度，否则裁到的是上一行的内容。
settings_crop_y() {
  printf '%s' "$(( $1 + settings_header_height ))"
}
wait_main_window() {
  for _ in {1..100}; do
    window_id="$(xdotool search --onlyvisible --name '^Mem Reduct$' 2>/dev/null | head -n 1 || true)"
    [[ -n "$window_id" ]] && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Main window did not appear.\n' >&2
  [[ -n "$app_log" && -f "$app_log" ]] && cat "$app_log" >&2
  return 1
}
start_app() {
  local label="$1" config_home="$2"
  app_log="$artifact_dir/$label.log"
  env -u DBUS_SESSION_BUS_ADDRESS HOME="$home_dir" XDG_CONFIG_HOME="$config_home" GDK_BACKEND=x11 GTK_THEME=Adwaita:light \
    GDK_SCALE=1 GDK_DPI_SCALE=1 GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir" \
    stdbuf -oL "$app" >"$app_log" 2>&1 &
  app_pid="$!"
  wait_main_window
  window_geometry "$window_id" "$artifact_dir/$label-geometry.txt"
  if grep -Eq 'Gtk-(WARNING|CRITICAL)' "$app_log"; then
    printf 'GTK warning/critical in normal-mode run %s.\n' "$label" >&2
    cat "$app_log" >&2
    return 1
  fi
}
capture_window() {
  # 参数：xid 文件名 期望尺寸 [--strip-header-bar]
  #
  # 原写法只接受 3 个参数并断言 `337x369`，错在把「toplevel 截图尺寸」当成
  # 「client 区尺寸」：import -window 抓的是含 5 px CSD 阴影和 46 px 标题栏的
  # X11 toplevel（347x425 / 568x391）。本脚本统一先裁掉四周 5 px 阴影，因此
  # 保存的主窗截图是 337x415（46 header + 337x369 canvas），设置窗是 558x381
  # （46 header + 558x335 canvas）。第一版修补在函数内部自动裁剪顶部差值会悄悄
  # 改变测量对象，而下游 crop 偏移都假定原点固定，因此必须显式表达。
  #
  # 现在的做法：期望尺寸由调用方显式给出（去阴影后的整窗 337x415 / 558x381，
  # client 视图 337x369），需要 client 视图时显式加 --strip-header-bar，并且裁剪
  # 高度必须等于实测 bar 高度，不等就失败 —— 不做「差不多就行」的自动适配。
  local xid="$1" name="$2" expected="$3" strip="${4:-}" actual want_w want_h full_w full_h
  import -window "$xid" "$artifact_dir/$name"
  full_w="$(identify -format '%w' "$artifact_dir/$name")"
  full_h="$(identify -format '%h' "$artifact_dir/$name")"
  convert "$artifact_dir/$name" -crop "$(( full_w - 10 ))x$(( full_h - 10 ))+5+5" +repage "$artifact_dir/$name"
  actual="$(identify -format '%wx%h' "$artifact_dir/$name")"
  if [[ "$strip" == "--strip-header-bar" ]]; then
    want_w="${expected%x*}"
    want_h="${expected#*x}"
    [[ "$actual" == "${want_w}x$(( want_h + main_header_height ))" ]] || {
      printf 'Capture %s is %s; cannot strip exactly %s px of header bar to reach %s.\n' \
        "$name" "$actual" "$main_header_height" "$expected" >&2
      return 1
    }
    convert "$artifact_dir/$name" -crop "${expected}+0+${main_header_height}" +repage \
      "$artifact_dir/$name"
    actual="$(identify -format '%wx%h' "$artifact_dir/$name")"
    printf 'capture_stripped=%s frame=%s bar_height=%s\n' \
      "$name" "${want_w}x$(( want_h + main_header_height ))" "$main_header_height" \
      >>"$artifact_dir/capture-crops.log"
  fi
  [[ "$actual" == "$expected" ]] || {
    printf 'Unexpected capture dimensions for %s: %s (expected %s).\n' "$name" "$actual" "$expected" >&2
    return 1
  }
}
pixels_same() {
  local left="$1" right="$2" report="$3" status metric
  set +e
  compare -metric AE "$left" "$right" null: 2>"$artifact_dir/$report"
  status="$?"
  set -e
  metric="$(sed -nE 's/^[[:space:]]*([0-9]+).*/\1/p' "$artifact_dir/$report" | head -n 1)"
  [[ "$status" == 0 && "$metric" == 0 ]]
}
assert_same() {
  local left="$1" right="$2" report="$3"
  if ! pixels_same "$left" "$right" "$report"; then
    printf 'Expected identical menu state crops; see %s\n' "$artifact_dir/$report" >&2
    cat "$artifact_dir/$report" >&2
    return 1
  fi
  printf 'changed_pixels=0\n' | tee -a "$artifact_dir/$report"
  ok "pixels_identical report=$report"
}
assert_changed() {
  local left="$1" right="$2" report="$3" status metric
  set +e
  compare -metric AE "$left" "$right" null: 2>"$artifact_dir/$report"
  status="$?"
  set -e
  metric="$(sed -nE 's/^[[:space:]]*([0-9]+).*/\1/p' "$artifact_dir/$report" | head -n 1)"
  [[ "$status" == 1 && "$metric" =~ ^[0-9]+$ ]] && (( metric > 0 )) || {
    printf 'Expected visible menu/modal pixel change: %s vs %s.\n' "$left" "$right" >&2
    cat "$artifact_dir/$report" >&2
    return 1
  }
  printf 'changed_pixels=%s\n' "$metric" | tee -a "$artifact_dir/$report"
  ok "pixels_changed=$metric report=$report"
}

# PRD F-06：ZRAM 只读行 —— 屏幕上的数字必须等于这台机器此刻的数字
#
# 期望值由 scripts/ci/zram-row-check.py 现场从 /proc/swaps 与
# /sys/block/<dev>/{disksize,comp_algorithm,mm_stat} 算出来，再对窗口里那块
# ROI 做 OCR 逐项比对。**不写死任何一个数**：本机 zram 用量每次开机都不同，
# 写死的期望值要么长期红、要么被后人改成「大致对」的弱断言 —— 后者更坏，
# 因为它看起来是绿的。
#
# 这一段同时是「没有写操作」的现场证据：只以 "r" 打开上面这些文件，不写
# /sys/block/zram*、不调 swapon/swapoff/zramctl、不碰用户 swapfile。
# 拿不到证据时登记 NOT RUN（无 zram 设备 / 无 tesseract），既不判 PASS 也不判 FAIL。
assert_zram_readonly_row() {
  local capture="$1" status
  set +e
  python3 "$root/scripts/ci/zram-row-check.py" "$capture" "$artifact_dir"
  status=$?
  set -e
  case "$status" in
    0) ok "zram_row_shows_measured_values capture=$capture" ;;
    3) not_run zram_readonly_row no_zram_device "$artifact_dir/zram-row-ocr.txt" ;;
    4) not_run zram_readonly_row tesseract_unavailable "$artifact_dir/zram-row-ocr.txt" ;;
    *)
      printf 'ZRAM row on screen does not match a live /proc/swaps+mm_stat read (status=%s).\n' "$status" >&2
      [[ -f "$artifact_dir/zram-row-ocr.txt" ]] && cat "$artifact_dir/zram-row-ocr.txt" >&2
      return 1
      ;;
  esac
}
# ---------------------------------------------------------------------------
# NOT RUN 机制
# ---------------------------------------------------------------------------
# 用途：某些断言在本机环境下**根本无法被触发**，既不能判 PASS（没观测到证据），
# 也不该判 FAIL（没有失败证据，是通路问题）。这类断言必须显式登记，
# 不许删、不许改成恒真、不许混算成 PASS。
#
# ★ 2026-12-10 重要更正：曾经登记在这个机制下的 6 条设置窗断言**全部作废并
#   转正**（ComboBox 鼠标选择、Close 按钮、复选框反馈、Reset 确认框取消/确认、
#   键盘 Tab+Space+End+Return、Enter 保持当前页）。其中 116「Always on top」
#   在 F-04 之后不再是 Windows-only：它是真的会落盘并跨重启生效的开关；117
#   「Load on system startup」也已成为显式用户级 XDG autostart 开关（仅用户点击
#   才写入/删除 $XDG_CONFIG_HOME/autostart/memreduct-zamak.desktop，不写偏好
#   文件）；118「Start minimized」现在也会持久化到稀疏 schema-2 偏好，并在
#   启动时仅当 StatusNotifier 宿主可用才隐藏窗口；121「Periodically check for
#   updates」已作为稀疏 schema-2 偏好启用（见更新检查改动）；真正被产品有意
#   禁用的是 119，点击只回状态栏，不写任何文件。
#   它们当时「点不到」的真因不是本机缺少指针注入、也不是 GTK 吞键，而是设置窗
#   几何被 pin 成 client 高度 335，canvas 实际只有 548x279，而命中测试仍按
#   558x335 计算 —— 绘制与命中两套坐标系。修复 native/gui_window.c 之后
#   canvas 恢复 558x335，真实鼠标/键盘全部可达。
#
#   教训（写在这里防止再犯）：把「坐标系 bug」记成「环境不可达」，会让测试
#   永久失去覆盖；NOT RUN 的 reason 必须是**可复验的环境事实**，不是推测。
#   「同一窗口里导航行点得中、靠窗口底部的控件点不中」这种空间分布本身就是
#   坐标系 bug 的指纹，当时却被当成了「部分控件失效」的证据。
not_run_count=0
not_run() {
  local name="$1" reason="$2" evidence="$3"
  not_run_count=$((not_run_count + 1))
  printf 'assertion=%s status=NOT_RUN reason=%s evidence=%s\n' \
    "$name" "$reason" "$evidence" | tee -a "$artifact_dir/not-run.txt"
}
# 一行字所在条带的「墨量」。1.0 = 纯背景，小于 1 = 有像素不是背景色。
# 用来回答「这行字到底画出来了没有」—— 文字内容靠单元测试，位置与可见性
# 只能靠像素，两件事分开验。
status_band_ink() {
  convert "$1" -crop '320x9+8+330' +repage -colorspace Gray -format '%[fx:mean]' info: 2>/dev/null
}

capture_state() {
  local prefix="$1" full
  main_click 70 10
  sleep 0.15
  main_move 10 300
  sleep 0.15
  full="$artifact_dir/$prefix-view-full.png"
  capture_window "$window_id" "$prefix-view-full.png" '337x369' --strip-header-bar
  convert "$full" -crop 256x99+44+24 +repage "$artifact_dir/$prefix-view-menu.png"
  convert "$full" -crop 110x48+225+99 +repage "$artifact_dir/$prefix-language-base.png"
  main_click 82 110
  sleep 0.15
  main_move 10 300
  sleep 0.15
  capture_window "$window_id" "$prefix-language-full.png" '337x369' --strip-header-bar
  convert "$artifact_dir/$prefix-language-full.png" -crop 110x48+225+99 +repage "$artifact_dir/$prefix-language-menu.png"
  assert_changed "$artifact_dir/$prefix-language-base.png" "$artifact_dir/$prefix-language-menu.png" "$prefix-language-popup-pixels.txt"
  xdotool key --clearmodifiers Escape
  sleep 0.1
}
assert_config() {
  local language="$1" theme="$2" label="$3" always_on_top="${4:-}" confirm_clear="${5:-}" start_minimized="${6:-}"
  local expected mode owner
  expected="$runtime_dir/expected-$label.conf"
  # Schema 2 is sparse: the schema line is only bumped when at least one
  # extension line exists, and only non-default lines are ever written.
  if [[ "${always_on_top:-0}" == 1 || "${confirm_clear:-1}" == 0 || "${start_minimized:-0}" == 1 ]]; then
    {
      printf 'schema=2\nlanguage=%s\ntheme=%s\n' "$language" "$theme"
      if [[ "${always_on_top:-0}" == 1 ]]; then printf 'always_on_top=1\n'; fi
      if [[ "${confirm_clear:-1}" == 0 ]]; then printf 'confirm_clear=0\n'; fi
      if [[ "${start_minimized:-0}" == 1 ]]; then printf 'start_minimized=1\n'; fi
    } >"$expected"
  else
    printf 'schema=1\nlanguage=%s\ntheme=%s\n' "$language" "$theme" >"$expected"
  fi
  [[ -f "$config_file" && ! -L "$config_file" ]] || {
    printf 'Missing regular preferences file: %s\n' "$config_file" >&2
    return 1
  }
  if ! cmp -s "$expected" "$config_file"; then
    printf 'Preference bytes do not match %s/%s (%s):\n' "$language" "$theme" "$label" >&2
    cat "$config_file" >&2 || true
    return 1
  fi
  mode="$(stat -c '%a' "$config_file")"
  owner="$(stat -c '%u' "$config_file")"
  [[ "$mode" == 600 && "$owner" == "$(id -u)" ]] || {
    printf 'Unsafe preference metadata: mode=%s owner=%s\n' "$mode" "$owner" >&2
    return 1
  }
  [[ "$(stat -c '%a' "$config_dir")" == 700 && "$(stat -c '%u' "$config_dir")" == "$(id -u)" ]]
  printf 'state=%s/%s bytes=canonical mode=%s owner=%s\n' "$language" "$theme" "$mode" "$owner" | tee -a "$artifact_dir/preferences-state-matrix.txt"
}
ok() {
  printf 'ok %s\n' "$*" | tee -a "$artifact_dir/leg-b-assertions.txt"
}
# Window-manager level evidence for "always on top": GTK's keep-above maps to
# EWMH _NET_WM_STATE_ABOVE, which openbox maintains for us. Poll instead of
# sampling once, because the WM round-trip is asynchronous.
main_window_above() {
  local state
  state="$(xprop -id "$window_id" _NET_WM_STATE 2>/dev/null || true)"
  [[ "$state" == *"_NET_WM_STATE_ABOVE"* ]]
}
wait_main_above() {
  local want="$1" i state
  for i in {1..40}; do
    state="$(xprop -id "$window_id" _NET_WM_STATE 2>/dev/null || true)"
    if [[ "$want" == true && "$state" == *"_NET_WM_STATE_ABOVE"* ]]; then return 0; fi
    if [[ "$want" == false && "$state" != *"_NET_WM_STATE_ABOVE"* ]]; then return 0; fi
    sleep 0.05
  done
  printf 'Main window _NET_WM_STATE did not become above=%s (last: %s)\n' "$want" "$state" >&2
  return 1
}
assert_keep_above() {
  local want="$1" label="$2"
  wait_main_above "$want" || return 1
  ok "keep_above=$want label=$label xprop=\"$(xprop -id "$window_id" _NET_WM_STATE 2>/dev/null | sed 's/^[^=]*= //')\""
}
close_app() {
  local status process_state exited=false
  xdotool windowfocus --sync "$window_id"
  xdotool key --clearmodifiers Alt+F4
  for _ in {1..100}; do
    if ! kill -0 "$app_pid" 2>/dev/null; then
      exited=true
      break
    fi
    process_state="$(awk '{print $3}' "/proc/$app_pid/stat" 2>/dev/null || true)"
    if [[ "$process_state" == Z ]]; then
      exited=true
      break
    fi
    sleep 0.1
  done
  if [[ "$exited" != true ]]; then
    printf 'Application did not exit after Alt+F4.\n' >&2
    ps -o pid,state,stat,cmd -p "$app_pid" >&2 || true
    cat "$app_log" >&2
    return 1
  fi
  set +e
  wait "$app_pid"
  status="$?"
  set -e
  app_pid=""
  window_id=""
  [[ "$status" == 0 ]] || {
    printf 'Application exited with %s, expected 0.\n' "$status" >&2
    cat "$app_log" >&2
    return "$status"
  }
}
restart_and_compare() {
  local state="$1" language="$2" theme="$3" before_view="$4" before_language="$5"
  close_app
  start_app "restart-$state" "$test_xdg"
  assert_config "$language" "$theme" "restart-$state"
  capture_state "restart-$state"
  assert_same "$before_view" "$artifact_dir/restart-$state-view-menu.png" "restart-$state-view-identical.txt"
  assert_same "$before_language" "$artifact_dir/restart-$state-language-menu.png" "restart-$state-language-identical.txt"
}
select_theme() {
  main_click 70 10
  sleep 0.1
  main_click 70 59
  sleep 0.15
}
cancel_theme_selection() {
  local before after
  before="$(sha256sum "$config_file" | awk '{print $1}')"
  main_click 70 10
  sleep 0.1
  capture_window "$window_id" theme-cancel-popup.png '337x369' --strip-header-bar
  xdotool key --clearmodifiers Escape
  main_move 10 300
  sleep 0.15
  capture_window "$window_id" theme-cancel-closed.png '337x369' --strip-header-bar
  after="$(sha256sum "$config_file" | awk '{print $1}')"
  [[ "$before" == "$after" ]] || {
    printf 'Cancelling the View/theme menu changed persisted preferences.\n' >&2
    return 1
  }
  assert_changed "$artifact_dir/theme-cancel-popup.png" \
    "$artifact_dir/theme-cancel-closed.png" theme-cancel-popup-dismissed.txt
  printf 'theme_menu_cancelled=true preferences_unchanged=true\n' \
    | tee -a "$artifact_dir/preferences-state-matrix.txt"
}
select_language() {
  local language="$1" y
  main_click 70 10
  sleep 0.1
  main_click 82 110
  sleep 0.1
  y=134
  [[ "$language" == en ]] && y=112
  main_click 238 "$y"
  sleep 0.25
}
open_settings() {
  xdotool windowfocus --sync "$window_id"
  xdotool key --clearmodifiers F2
  for _ in {1..100}; do
    settings_window_id="$(xdotool search --onlyvisible --name '^Settings - Mem Reduct$' 2>/dev/null | head -n 1 || true)"
    [[ -n "$settings_window_id" ]] && break
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  [[ -n "$settings_window_id" ]] || { printf 'Settings window did not appear.\n' >&2; cat "$app_log" >&2; return 1; }
  xwininfo -id "$settings_window_id" >"$artifact_dir/settings-geometry.txt"
  # 设置窗与主窗同一套几何模型：X11 geometry hints 必须包含 CSD 阴影（10 px）
  # 和标题栏（实测 46 px），否则 canvas 会被挤成 548x325，而命中测试仍用
  # 558x335 常量 —— 绘制/命中两套坐标系，越靠窗口底部偏移越大。
  # 现在断言 X11 toplevel 568x391、canvas 558x335、指针偏移 51（5 阴影 + 46 标题栏）
  # 与去阴影后的标题栏偏移 46，四者缺一即失败。
  local width height
  width="$(awk '$1 == "Width:" {print $2; exit}' "$artifact_dir/settings-geometry.txt")"
  height="$(awk '$1 == "Height:" {print $2; exit}' "$artifact_dir/settings-geometry.txt")"
  [[ "$width" == 568 && "$height" == 391 ]] || {
    printf 'Unexpected settings toplevel size: %sx%s (expected 568x391 = 558x335 canvas + 46 titlebar + 10 CSD shadow).\n' \
      "$width" "$height" >&2
    return 1
  }
  settings_bar_offset=$(( height - settings_client_height - 5 ))
  settings_header_height=$(( height - settings_client_height - 10 ))
  [[ "$settings_bar_offset" == 51 && "$settings_header_height" == 46 ]] || {
    printf 'Unexpected settings offsets: pointer=%s header=%s (expected 51/46).\n' \
      "$settings_bar_offset" "$settings_header_height" >&2
    return 1
  }
  printf 'settings_frame=%sx%s settings_canvas=558x%s settings_bar_offset=%s settings_header_height=%s (measured)\n' \
    "$width" "$height" "$settings_client_height" "$settings_bar_offset" "$settings_header_height" \
    >>"$artifact_dir/capture-crops.log"
}
capture_settings_nav_page() {
  local page="$1" method="$2" image crop nav x y
  x=50
  # 导航行矩形在 canvas 坐标系里是 y=10+20*row、高 20（settings_nav_item_rect），
  # 所以第 row 行的中心是 y=20+20*row。xdotool --window 的原点是 toplevel，
  # 必须 +settings_bar_offset；这条换算以前写成了「首行 y=64」，是把 canvas
  # 原点当成 toplevel 原点留下的假坐标。
  y=$((SETTINGS_NAV_TOP + page * 20))
  if [[ "$method" == mouse ]]; then
    settings_click "$x" "$y"
    sleep 0.15
  fi
  settings_move 540 320
  sleep 0.1
  image="$artifact_dir/settings-$method-page-$((101 + page)).png"
  crop="$artifact_dir/settings-$method-page-$((101 + page))-content.png"
  nav="$artifact_dir/settings-$method-page-$((101 + page))-navigation.png"
  capture_window "$settings_window_id" "settings-$method-page-$((101 + page)).png" '558x381'
  # ROI 的 x/w 用 canvas 坐标，y 要 +settings_bar_offset（截图含标题栏）。
  convert "$image" -crop "390x273+156+$(settings_crop_y 10)" +repage "$crop"
  # 导航区裁剪覆盖 5 行（y=10..110, 行距 20）并留出上下各 10 px 余量。
  convert "$image" -crop "132x120+12+$(settings_crop_y $((SETTINGS_NAV_TOP - 10)))" +repage "$nav"
  printf 'method=%s expected_page_idd=%s navigation_row=%s image=%s\n' \
    "$method" "$((101 + page))" "$page" "$(basename "$image")" \
    | tee -a "$artifact_dir/settings-page-navigation.txt"
}
assert_settings_navigation_pages() {
  local page earlier
  # Mouse-select all five actual production pages. Each content panel and the
  # selected navigation row must produce a distinct rendered state.
  for page in 0 1 2 3 4; do
    capture_settings_nav_page "$page" mouse
  done
  for page in 1 2 3 4; do
    for earlier in $(seq 0 $((page - 1))); do
      assert_changed \
        "$artifact_dir/settings-mouse-page-$((101 + earlier))-content.png" \
        "$artifact_dir/settings-mouse-page-$((101 + page))-content.png" \
        "settings-page-content-$((101 + earlier))-$((101 + page)).txt"
      assert_changed \
        "$artifact_dir/settings-mouse-page-$((101 + earlier))-navigation.png" \
        "$artifact_dir/settings-mouse-page-$((101 + page))-navigation.png" \
        "settings-page-selection-$((101 + earlier))-$((101 + page)).txt"
    done
  done

  # Keyboard navigation must reach the same five pages as mouse navigation.
  # 同一处测量对象错误：这里也硬编码了 y=20，与 capture_settings_nav_page
  # 里的 20/40/60/80/100 同源。必须共用 SETTINGS_NAV_TOP，否则键盘基准图
  # 与鼠标图量的不是同一页。
  settings_click 50 "$SETTINGS_NAV_TOP"
  settings_move 540 320
  capture_window "$settings_window_id" settings-keyboard-page-101.png '558x381'
  assert_same "$artifact_dir/settings-mouse-page-101.png" \
    "$artifact_dir/settings-keyboard-page-101.png" settings-page-keyboard-101.txt
  for page in 1 2 3 4; do
    xdotool key --clearmodifiers Down
    sleep 0.1
    capture_window "$settings_window_id" \
      "settings-keyboard-page-$((101 + page)).png" '558x381'
    assert_same "$artifact_dir/settings-mouse-page-$((101 + page)).png" \
      "$artifact_dir/settings-keyboard-page-$((101 + page)).png" \
      "settings-page-keyboard-$((101 + page)).txt"
  done
  # Return 必须保持当前页（page 105）不变。2026-12-10 复验：焦点停在导航行
  # （100..104）时 Return 不改页；旧版把它写成 NOT RUN 是几何 bug 的连带误判
  # —— 当时点击根本没落到导航行上，焦点不在 104，观测不成立。
  xdotool key --clearmodifiers Return
  sleep 0.15
  capture_window "$settings_window_id" settings-keyboard-enter-page-105.png '558x381'
  assert_same "$artifact_dir/settings-mouse-page-105.png" \
    "$artifact_dir/settings-keyboard-enter-page-105.png" settings-page-enter-105.txt
}
assert_settings_window_returns_to_main() {
  local reason="$1" closed_id visible_settings main_visible
  closed_id="$settings_window_id"
  for _ in {1..100}; do
    visible_settings="$(xdotool search --onlyvisible --name '^Settings - Mem Reduct$' 2>/dev/null || true)"
    if ! grep -Fxq -- "$closed_id" <<<"$visible_settings"; then
      main_visible="$(xdotool search --onlyvisible --name '^Mem Reduct$' 2>/dev/null || true)"
      [[ -n "$main_visible" ]] || {
        printf 'Main window was not visible after Settings closed by %s.\n' "$reason" >&2
        return 1
      }
      [[ -n "$app_pid" ]] && kill -0 "$app_pid" 2>/dev/null || {
        printf 'Application exited when Settings closed by %s.\n' "$reason" >&2
        return 1
      }
      settings_window_id=""
      printf 'settings_close_method=%s settings_xid=%s main_visible=true process_alive=true\n' \
        "$reason" "$closed_id" | tee -a "$artifact_dir/settings-lifecycle.txt"
      return 0
    fi
    sleep 0.1
  done
  printf 'Settings stayed visible after close method %s.\n' "$reason" >&2
  return 1
}
capture_live_settings_sync() {
  local name="$1"
  xdotool windowraise "$settings_window_id"
  xdotool windowfocus --sync "$settings_window_id"
  sleep 0.15
  capture_window "$settings_window_id" "$name.png" '558x381'
  convert "$artifact_dir/$name.png" -crop "390x273+156+$(settings_crop_y 10)" +repage \
    "$artifact_dir/$name-content.png"
}
exercise_autostart_toggle_is_user_level() {
  local before after autostart_file="$test_xdg/autostart/memreduct-zamak.desktop"
  before="$(sha256sum "$config_file" | awk '{print $1}')"
  [[ ! -e "$autostart_file" ]] || {
    printf 'P3A precondition: autostart entry already exists: %s\n' "$autostart_file" >&2
    return 1
  }
  capture_window "$settings_window_id" settings-autostart-before.png '558x381'
  convert "$artifact_dir/settings-autostart-before.png" \
    -crop "390x36+156+$(settings_crop_y 282)" +repage "$artifact_dir/settings-autostart-before-status.png"
  # Resource 117 is "Load on system startup". The product may only write the
  # explicit user-level XDG entry after this click; it must never touch the
  # preferences file or a system-wide path.
  settings_click 300 57
  sleep 0.25
  capture_window "$settings_window_id" settings-autostart-enabled.png '558x381'
  convert "$artifact_dir/settings-autostart-enabled.png" \
    -crop "390x36+156+$(settings_crop_y 282)" +repage "$artifact_dir/settings-autostart-enabled-status.png"
  assert_changed "$artifact_dir/settings-autostart-before-status.png" \
    "$artifact_dir/settings-autostart-enabled-status.png" \
    settings-autostart-enabled-status-feedback.txt
  [[ -f "$autostart_file" && ! -L "$autostart_file" ]] || {
    printf 'Enabling resource 117 did not create the user autostart entry: %s\n' "$autostart_file" >&2
    return 1
  }
  [[ "$(stat -c '%u' "$autostart_file")" == "$(id -u)" ]] || {
    printf 'Autostart entry is not owned by the current user.\n' >&2
    return 1
  }
  grep -Fq '[Desktop Entry]' "$autostart_file" || {
    printf 'Autostart entry is missing [Desktop Entry].\n' >&2
    return 1
  }
  grep -Fq 'Exec="' "$autostart_file" || {
    printf 'Autostart entry has no quoted Exec path.\n' >&2
    return 1
  }
  grep -Fq 'X-GNOME-Autostart-enabled=true' "$autostart_file" || {
    printf 'Autostart entry is not enabled.\n' >&2
    return 1
  }
  after="$(sha256sum "$config_file" | awk '{print $1}')"
  [[ "$before" == "$after" ]] || {
    printf 'Toggling resource 117 changed persisted preferences.\n' >&2
    return 1
  }
  settings_click 300 57
  sleep 0.25
  [[ ! -e "$autostart_file" ]] || {
    printf 'Disabling resource 117 did not remove the user autostart entry.\n' >&2
    return 1
  }
  ok "autostart_item=117 enabled_file_created=true config_unchanged=true disabled_file_removed=true sha256=$after"
  printf 'resource=117 autostart=true scope=user-xdg config_unchanged=true disabled_file_removed=true\n' \
    | tee -a "$artifact_dir/preferences-state-matrix.txt"
}
exercise_always_on_top_persists() {
  local before_sha
  open_settings
  settings_click 50 "$SETTINGS_NAV_TOP"
  capture_window "$settings_window_id" settings-always-on-top-before.png '558x381'
  assert_keep_above false always-on-top-initial
  # 116 is "Always on top". Clicking it must (1) apply at once at the WM level
  # and (2) land in the sparse schema-2 file, then survive a restart.
  settings_click 300 38
  sleep 0.25
  assert_config en light always-on-top-on 1
  capture_window "$settings_window_id" settings-always-on-top-after.png '558x381'
  assert_changed "$artifact_dir/settings-always-on-top-before.png" \
    "$artifact_dir/settings-always-on-top-after.png" settings-always-on-top-checkmark.txt
  close_settings
  # Assert the WM hint on the visible main window: openbox only guarantees
  # state changes it actually processed, and the dialog just hid/unhid it.
  assert_keep_above true always-on-top-click
  close_app
  start_app always-on-top-restart "$test_xdg"
  assert_config en light always-on-top-restart 1
  assert_keep_above true always-on-top-restart
  before_sha="$(sha256sum "$config_file" | awk '{print $1}')"
  # Toggle it back off: the file must return to the canonical 33-byte schema=1
  # form (sparse write) and the WM hint must clear, so later stages start clean.
  open_settings
  settings_click 50 "$SETTINGS_NAV_TOP"
  settings_click 300 38
  sleep 0.25
  assert_config en light always-on-top-off
  [[ "$(stat -c '%s' "$config_file")" == 33 ]] || {
    printf 'Turning always_on_top back off left a non-canonical %s-byte file.\n' "$(stat -c '%s' "$config_file")" >&2
    return 1
  }
  assert_keep_above false always-on-top-off
  ok "always_on_top_off_bytes=33 previous_sha256=$before_sha now_sha256=$(sha256sum "$config_file" | awk '{print $1}')"
  close_settings
}
exercise_start_minimized_persists_without_tray_host() {
  local visible
  open_settings
  settings_click 50 "$SETTINGS_NAV_TOP"
  assert_config en light start-minimized-before
  # 118 is "Start minimized". Clicking it only persists the setting; it must
  # not hide the currently open window.
  settings_click 300 77
  sleep 0.25
  assert_config en light start-minimized-on 0 1 1
  close_settings
  close_app
  # P3A runs with DBUS_SESSION_BUS_ADDRESS unset, so no StatusNotifier host
  # exists. The setting must survive the restart, but the main window must
  # stay visible instead of becoming unreachable.
  start_app start-minimized-restart "$test_xdg"
  assert_config en light start-minimized-restart 0 1 1
  visible="$(xdotool search --onlyvisible --name '^Mem Reduct$' 2>/dev/null | head -n 1 || true)"
  [[ -n "$visible" ]] || {
    printf 'Start minimized hid the main window without a tray host.\n' >&2
    cat "$app_log" >&2
    return 1
  }
  ok "start_minimized_persisted_no_tray_host_window_visible=true"
  printf 'resource=118 start_minimized=true persisted=true no_tray_host_fallback=visible\n' \
    | tee -a "$artifact_dir/preferences-state-matrix.txt"
  open_settings
  settings_click 50 "$SETTINGS_NAV_TOP"
  settings_click 300 77
  sleep 0.25
  assert_config en light start-minimized-off
  [[ "$(stat -c '%s' "$config_file")" == 33 ]] || {
    printf 'Turning start_minimized back off left a non-canonical %s-byte file.\n' \
      "$(stat -c '%s' "$config_file")" >&2
    return 1
  }
  ok "start_minimized_off_bytes=33"
  close_settings
}
exercise_confirmation_cancel_writes_nothing() {
  local before_sha before_drop after_sha after_drop
  close_settings
  xdotool windowfocus --sync "$window_id"
  xdotool key --clearmodifiers Escape
  sleep 0.2
  before_sha="$(sha256sum "$config_file" | awk '{print $1}')"
  # The kernel sysctl is world-readable but not readable as non-root on this
  # host, so a byte value simply may not exist. Keep whatever identity the
  # kernel offers (content, or inode identity + mtime) and require it unchanged
  # afterwards — that proves "the file was not written", not just "not by us".
  drop_state() {
    if [[ -r /proc/sys/vm/drop_caches ]]; then
      printf 'content:%s' "$(tr -d '\n' </proc/sys/vm/drop_caches)"
    else
      stat -c 'inode:%i:%s:%Y' /proc/sys/vm/drop_caches 2>/dev/null || printf 'absent'
    fi
  }
  before_drop="$(drop_state)"
  capture_window "$window_id" clean-confirm-before.png '337x369' --strip-header-bar
  # Keyboard path: Right walks the canvas focus to the Clean button (focus 4),
  # Down opens the action menu at row 0, Down moves to row 1 ("Clean"), Return
  # activates it. With confirm_clear=true this must only OPEN the confirmation.
  xdotool key --clearmodifiers Right Right Right Right Right
  sleep 0.15
  xdotool key --clearmodifiers Down
  sleep 0.15
  xdotool key --clearmodifiers Down
  sleep 0.15
  xdotool key --clearmodifiers Return
  sleep 0.4
  capture_window "$window_id" clean-confirm-panel.png '337x369' --strip-header-bar
  assert_changed "$artifact_dir/clean-confirm-before.png" "$artifact_dir/clean-confirm-panel.png" clean-confirm-opened.txt
  # Escape is target 711: cancel the confirmation. Nothing may be written to
  # disk and the kernel drop_caches sysctl must be untouched.
  xdotool key --clearmodifiers Escape
  sleep 0.4
  capture_window "$window_id" clean-confirm-cancelled.png '337x369' --strip-header-bar
  assert_changed "$artifact_dir/clean-confirm-panel.png" "$artifact_dir/clean-confirm-cancelled.png" clean-confirm-cancelled.txt
  after_sha="$(sha256sum "$config_file" | awk '{print $1}')"
  after_drop="$(drop_state)"
  [[ "$before_sha" == "$after_sha" ]] || {
    printf 'Cancelling the clean confirmation changed the preference file.\n' >&2
    return 1
  }
  [[ "$before_drop" == "$after_drop" ]] || {
    printf 'Cancelling the clean confirmation touched drop_caches (%s -> %s).\n' "$before_drop" "$after_drop" >&2
    return 1
  }
  ok "clean_confirm cancel=true preferences_unchanged=true drop_caches_identity=$after_drop sha256=$after_sha"
  printf 'clean_confirm_open=true clean_confirm_cancel=zero-write drop_caches_untouched=true\n' \
    | tee -a "$artifact_dir/preferences-state-matrix.txt"
}
exercise_settings_live_sync() {
  open_settings
  capture_live_settings_sync settings-live-sync-en-light

  # Change the real main-window preference while Settings remains open. Its
  # rendered palette and language must follow the shared application state.
  xdotool windowfocus --sync "$window_id"
  select_theme
  assert_config en dark settings-live-theme-dark
  capture_live_settings_sync settings-live-sync-en-dark
  assert_changed "$artifact_dir/settings-live-sync-en-light-content.png" \
    "$artifact_dir/settings-live-sync-en-dark-content.png" settings-live-theme-redraw.txt

  xdotool windowfocus --sync "$window_id"
  select_language zh-CN
  assert_config zh-CN dark settings-live-locale-zh
  capture_live_settings_sync settings-live-sync-zh-dark
  assert_changed "$artifact_dir/settings-live-sync-en-dark-content.png" \
    "$artifact_dir/settings-live-sync-zh-dark-content.png" settings-live-locale-redraw.txt

  xdotool windowfocus --sync "$window_id"
  select_language en
  assert_config en dark settings-live-locale-en
  xdotool windowfocus --sync "$window_id"
  select_theme
  assert_config en light settings-live-theme-light
  capture_live_settings_sync settings-live-sync-en-light-restored
  assert_same "$artifact_dir/settings-live-sync-en-light-content.png" \
    "$artifact_dir/settings-live-sync-en-light-restored-content.png" \
    settings-live-theme-locale-restored.txt
  printf 'live_settings_sync=English/Light->English/Dark->简体中文/Dark->English/Light restored=true\n' \
    | tee -a "$artifact_dir/settings-lifecycle.txt"
  close_settings
}
exercise_settings_lifecycle() {
  local retained_id
  open_settings
  retained_id="$settings_window_id"
  exercise_autostart_toggle_is_user_level
  assert_settings_navigation_pages

  # Escape closes only Settings; reopening must restore the same native window.
  xdotool key --clearmodifiers Escape
  assert_settings_window_returns_to_main Escape
  open_settings
  [[ "$settings_window_id" == "$retained_id" ]] || {
    printf 'Escape/reopen did not reuse the Settings window. before=%s after=%s\n' \
      "$retained_id" "$settings_window_id" >&2
    return 1
  }
  printf 'settings_reopened=true method=Escape reused_xid=%s\n' "$settings_window_id" \
    | tee -a "$artifact_dir/settings-lifecycle.txt"

  # Alt+F4 goes through the window manager's normal close protocol. Do not use
  # xdotool `windowclose`: it destroys the X resource and bypasses GTK teardown.
  xdotool windowfocus --sync "$settings_window_id"
  xdotool key --clearmodifiers Alt+F4
  assert_settings_window_returns_to_main Alt+F4
  open_settings
  [[ "$settings_window_id" == "$retained_id" ]] || {
    printf 'Alt+F4/reopen did not reuse the Settings window. before=%s after=%s\n' \
      "$retained_id" "$settings_window_id" >&2
    return 1
  }
  close_settings
}
settings_language_combo_coords() {
  # Mirror settings_page_rect/settings_child_rect plus resource 123 bounds.
  # The settings client is fixed at 558x335; page reference and DLU scaling
  # therefore reduce directly to the same values used by the geometry module.
  python3 - <<'PY'
page_x = 156.0
page_y = 10.0
page_width = 390.0
page_height = 273.0
page_dlu_width = 260.0
page_dlu_height = 168.0
combo_x_dlu, combo_y_dlu, combo_width_dlu, combo_height_dlu = 128.0, 104.0, 124.0, 12.0
combo_x = page_x + combo_x_dlu * page_width / page_dlu_width
combo_y = page_y + combo_y_dlu * page_height / page_dlu_height
combo_width = combo_width_dlu * page_width / page_dlu_width
combo_height = combo_height_dlu * page_height / page_dlu_height
print(round(combo_x + combo_width / 2), round(combo_y + combo_height / 2),
      round(combo_y + combo_height + 9), round(combo_y + combo_height + 27),
      round(combo_x), round(combo_y + combo_height), round(combo_width), 36)
PY
}
capture_reset_roi() {
  local xid="$1" name="$2"
  capture_window "$xid" "$name-full.png" '558x381'
  convert "$artifact_dir/$name-full.png" -crop "378x117+168+$(settings_crop_y 117)" +repage \
    "$artifact_dir/$name-roi.png"
}
close_settings() {
  local closed_id="$settings_window_id" visible_settings main_visible
  # If the dialog already went away (for example a preceding Reset confirm put
  # the app back on the main view), there is nothing to click and the main
  # window is already the visible top-level. Treat that as success instead of
  # clicking a stale xid forever.
  if ! xdotool search --onlyvisible --name '^Settings - Mem Reduct$' 2>/dev/null | grep -Fxq -- "$closed_id"; then
    main_visible="$(xdotool search --onlyvisible --name '^Mem Reduct$' 2>/dev/null || true)"
    if [[ -n "$main_visible" ]]; then
      printf 'settings_hidden=true settings_xid=%s already_closed=true main_visible=true\n' \
        "$closed_id" | tee -a "$artifact_dir/settings-lifecycle.txt"
      settings_window_id=""
      return 0
    fi
    printf 'Settings window gone and main window missing; cannot continue.\n' >&2
    return 1
  fi
  # Escape 关闭（默认路径）。Close 按钮的鼠标点击另有专门断言
  # （exercise_settings_combo_mouse 之后的 client (508,310) 点击），两条路径
  # 都要保留：Escape 覆盖键盘撤离，Close 覆盖控件命中。
  xdotool windowfocus --sync "$settings_window_id" 2>/dev/null || true
  sleep 0.12
  xdotool key --clearmodifiers Escape
  for _ in {1..100}; do
    visible_settings="$(xdotool search --onlyvisible --name '^Settings - Mem Reduct$' 2>/dev/null || true)"
    if ! grep -Fxq -- "$closed_id" <<<"$visible_settings"; then
      main_visible="$(xdotool search --onlyvisible --name '^Mem Reduct$' 2>/dev/null || true)"
      [[ -n "$main_visible" ]] || { printf 'Main window was not visible after closing Settings.\n' >&2; return 1; }
      settings_window_id=""
      printf 'settings_hidden=true settings_xid=%s main_visible=true\n' "$closed_id" | tee -a "$artifact_dir/settings-lifecycle.txt"
      return 0
    fi
    sleep 0.1
  done
  # Evidence before failing: the click may have missed, or the window may have
  # been renamed by the header bar. Record what X actually sees.
  {
    printf '=== close_settings failed, xdotool search dump ===\n'
    xdotool search --name 'Settings' 2>&1 || true
    printf '=== onlyvisible Settings ===\n'
    xdotool search --onlyvisible --name 'Settings' 2>&1 || true
    printf '=== all toplevel windows with names ===\n'
    for w in $(xdotool search --name '.' 2>/dev/null); do
      printf '%s name=%s\n' "$w" "$(xdotool getwindowname "$w" 2>/dev/null || echo '?')"
    done
    printf '=== target xid=%s ===\n' "$closed_id"
    xwininfo -id "$closed_id" 2>&1 | head -20 || true
  } >"$artifact_dir/settings-close-failure.txt" 2>&1
  printf 'Settings Close did not hide its native window. See %s\n' \
    "$artifact_dir/settings-close-failure.txt" >&2
  return 1
}
copy_state_record() {
  local label="$1"
  if [[ -f "$config_file" ]]; then
    cp -- "$config_file" "$artifact_dir/$label-preferences.conf"
    sha256sum "$artifact_dir/$label-preferences.conf" >>"$artifact_dir/preferences-sha256.txt"
  fi
  if [[ -f "$lock_file" ]]; then cp -- "$lock_file" "$artifact_dir/$label-preferences.lock"; fi
}

config_dir="$default_xdg/memreduct-zamak"
config_file="$config_dir/preferences.conf"
lock_file="$config_dir/preferences.lock"
start_app fresh-default "$default_xdg"
capture_state fresh-default
[[ ! -e "$config_file" ]] || { printf 'Missing-config startup created preferences.conf without a user action.\n' >&2; exit 1; }
close_app

config_dir="$test_xdg/memreduct-zamak"
config_file="$config_dir/preferences.conf"
lock_file="$config_dir/preferences.lock"
mkdir -m 0700 "$config_dir"
printf 'schema=1\nlanguage=en\ntheme=light\n' >"$config_file"
chmod 0600 "$config_file"
assert_config en light seed

start_app en-light-first "$test_xdg"
assert_config en light en-light-first
cancel_theme_selection
capture_state en-light-before
copy_state_record en-light-first
restart_and_compare en-light en light "$artifact_dir/en-light-before-view-menu.png" "$artifact_dir/en-light-before-language-menu.png"

select_theme
assert_config en dark en-dark-save
capture_state en-dark-before
assert_changed "$artifact_dir/en-light-before-view-menu.png" "$artifact_dir/en-dark-before-view-menu.png" en-dark-visible.txt
copy_state_record en-dark
restart_and_compare en-dark en dark "$artifact_dir/en-dark-before-view-menu.png" "$artifact_dir/en-dark-before-language-menu.png"

select_language zh-CN
assert_config zh-CN dark zh-dark-save
capture_state zh-dark-before
assert_changed "$artifact_dir/en-dark-before-view-menu.png" "$artifact_dir/zh-dark-before-view-menu.png" zh-locale-visible-in-view.txt
assert_changed "$artifact_dir/en-dark-before-language-menu.png" "$artifact_dir/zh-dark-before-language-menu.png" zh-language-check-visible.txt
copy_state_record zh-dark
restart_and_compare zh-dark zh-CN dark "$artifact_dir/zh-dark-before-view-menu.png" "$artifact_dir/zh-dark-before-language-menu.png"

select_theme
assert_config zh-CN light zh-light-save
capture_state zh-light-before
assert_changed "$artifact_dir/zh-dark-before-view-menu.png" "$artifact_dir/zh-light-before-view-menu.png" zh-light-theme-visible.txt
copy_state_record zh-light
restart_and_compare zh-light zh-CN light "$artifact_dir/zh-light-before-view-menu.png" "$artifact_dir/zh-light-before-language-menu.png"

select_language en
assert_config en light en-light-save
capture_state en-light-final-before
assert_same "$artifact_dir/en-light-before-view-menu.png" "$artifact_dir/en-light-final-before-view-menu.png" en-light-cycle-view-identical.txt
assert_same "$artifact_dir/en-light-before-language-menu.png" "$artifact_dir/en-light-final-before-language-menu.png" en-light-cycle-language-identical.txt
copy_state_record en-light-final
restart_and_compare en-light-final en light "$artifact_dir/en-light-final-before-view-menu.png" "$artifact_dir/en-light-final-before-language-menu.png"

# ---------------------------------------------------------------------------
# F-04: the two settings items that are now genuinely wired, driven end to end
# through real pointer/keyboard input in normal mode (no MEMREDUCT_CI).
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# F-05：可选自动执行 + 冷却保护 —— 生产构建（无 MEMREDUCT_CI、无 CI_* 标记）
#
# 这一块刻意不读任何 CI 标记：PRD 的验收谈的是「用户按下开关之后会发生什么」，
# 而打着测试钩子的二进制测不到那段。所以证据全部来自进程外：
#   ① 默认关：磁盘上的 preferences.conf 里根本没有 auto_enabled 这个键
#      （存储侧默认值就是 0，界面显示「关」不算证据）。
#   ② 开关真的落盘且可回滚：View 菜单那一行用真实鼠标点一下，文件多出
#      auto_enabled=1 并升级到 schema=2；再点一下必须逐字节回到同一份
#      33 字节 schema=1 文件（sha256 相同）。
#   ③ 关掉之后真的不再动：C 侧计数器通过一个 opt-in 留痕文件暴露给外部
#      （<配置目录>/auto-mode.trace，文件不存在就一个字节都不写）。关着的
#      时候这个文件必须是 0 字节；开着的时候最多写「每次状态变化一行」。
#      关掉之后再等若干秒，行数不许再涨 —— 这是「停用」的可观测定义。
# 提权：整个过程中这个进程树里不许出现 pkexec/polkit 代理/helper；polkitd
# 这类系统常驻守护只允许「跑之前就在、跑完还是同几个 pid」。
# ---------------------------------------------------------------------------
exercise_auto_mode_toggle_and_stop() {
  local trace off_sha off_bytes on_bytes on_sha off_again_sha
  local lines_before lines_after decision_first
  close_settings
  xdotool windowfocus --sync "$window_id"
  xdotool key --clearmodifiers Escape
  sleep 0.3

  # ① 默认关：文件是 canonical 33 字节 schema=1，且**没有** auto_enabled 键。
  off_bytes="$(stat -c '%s' "$config_file")"
  off_sha="$(sha256sum "$config_file" | awk '{print $1}')"
  [[ "$off_bytes" == 33 ]] || {
    printf 'F-05 precondition: expected the canonical 33-byte schema=1 file, got %s bytes.\n' "$off_bytes" >&2
    return 1
  }
  grep -q '^schema=1$' "$config_file" || { printf 'F-05 precondition: expected schema=1.\n' >&2; return 1; }
  if grep -q '^auto_enabled' "$config_file"; then
    printf 'F-05: the default preferences file already carries auto_enabled; automatic mode is not opt-in.\n' >&2
    return 1
  fi
  ok "auto_mode_default_off bytes=$off_bytes key_absent=true sha256=$off_sha"

  # ② 关着的时候，留痕文件必须一个字节都不写（3 秒内监测）。
  trace="$config_dir/auto-mode.trace"
  : >"$trace"
  sleep 3
  [[ "$(stat -c '%s' "$trace")" == 0 ]] || {
    printf 'F-05: the disabled mode wrote %s bytes of activity; a disabled tick must not run at all.\n' \
      "$(stat -c '%s' "$trace")" >&2
    return 1
  }
  ok "auto_mode_disabled_activity_bytes=0 window=3s file=auto-mode.trace"

  # ②b 常驻状态行在「关」的时候也必须画出来：它说的是开关状态、上次执行
  #     时间，以及「不请求提权」——三条都要求用户在界面上看得到，而不是只
  #     存在于设置文件里。先量这一行所在条带的墨量（纯背景条带 mean≈1）。
  local off_band_ink
  capture_window "$window_id" auto-status-off.png '337x369' --strip-header-bar
  off_band_ink="$(status_band_ink "$artifact_dir/auto-status-off.png")"
  awk -v m="$off_band_ink" 'BEGIN { exit !(m < 0.995) }' || {
    printf 'F-05: the standing status line drew nothing while the mode was off (mean=%s).\n' "$off_band_ink" >&2
    return 1
  }
  ok "auto_mode_status_line_visible state=off gray_mean=$off_band_ink band=320x9+8+330"

  # ③ 走真实鼠标路径打开开关：View 菜单最后一行（Language 之下，canvas y=132）。
  #    菜单行起点 24+2，前四行 22px + 分隔符 7px，第 6 行 121..143，取中心 132；
  #    main_click 的 y 是画布坐标，函数内部再加 46 的标题栏偏移。
  main_click 70 10
  sleep 0.2
  capture_window "$window_id" auto-menu-before.png '337x369' --strip-header-bar
  main_click 66 132
  sleep 0.4
  grep -q '^auto_enabled=1$' "$config_file" || {
    printf 'F-05: clicking the View-menu auto row did not persist auto_enabled=1.\n' >&2
    cat "$config_file" >&2
    return 1
  }
  grep -q '^schema=2$' "$config_file" || { printf 'F-05: enabling did not upgrade to schema=2.\n' >&2; return 1; }
  on_bytes="$(stat -c '%s' "$config_file")"
  on_sha="$(sha256sum "$config_file" | awk '{print $1}')"
  cp -- "$config_file" "$artifact_dir/auto-mode-enabled-preferences.conf"
  ok "auto_mode_enable_written key=auto_enabled value=1 schema=2 bytes=$on_bytes sha256=$on_sha"

  # ④ 开着的时候 tick 真的跑了：留痕文件出现计数器行，且勾选画出来了。
  sleep 3.5
  [[ -s "$trace" ]] || {
    printf 'F-05: the enabled mode produced no activity trace, so the tick never ran.\n' >&2
    return 1
  }
  lines_after="$(wc -l <"$trace")"
  decision_first="$(head -n 1 "$trace" | sed -n 's/^decision=\([a-z-]*\).*/\1/p')"
  if grep -vq 'never_elevates=true' "$trace"; then
    printf 'F-05: an activity line failed to record never_elevates=true.\n' >&2
    cat "$trace" >&2
    return 1
  fi
  # 60 秒节流：3.5 秒内最多一次真正判定，ticks 只能停在 1。
  if awk -F'ticks=' '{split($2, a, " "); if (a[1] + 0 > 1) bad = 1} END {exit bad ? 1 : 0}' "$trace"; then
    ok "auto_mode_tick_once ticks_max=1 lines=$lines_after decision=$decision_first within=3.5s"
  else
    printf 'F-05: the automatic tick ran more than once inside the 60 s interval.\n' >&2
    cat "$trace" >&2
    return 1
  fi
  capture_window "$window_id" auto-status-on.png '337x369' --strip-header-bar
  convert "$artifact_dir/auto-status-on.png" -crop '320x9+8+330' +repage \
    "$artifact_dir/auto-status-on-band.png"
  convert "$artifact_dir/auto-status-off.png" -crop '320x9+8+330' +repage \
    "$artifact_dir/auto-status-off-band.png"
  assert_changed "$artifact_dir/auto-status-off-band.png" "$artifact_dir/auto-status-on-band.png" \
    auto-status-line-states.txt
  capture_window "$window_id" auto-menu-after.png '337x369' --strip-header-bar
  # 勾选画在菜单行上，所以「打开过菜单」这两张图必须不同。
  assert_changed "$artifact_dir/auto-menu-before.png" "$artifact_dir/auto-menu-after.png" \
    auto-menu-checkmark.txt

  # ⑤ 再点一下关回去：文件必须逐字节回到 33 字节 schema=1 原文。
  main_click 70 10
  sleep 0.2
  main_click 66 132
  sleep 0.4
  off_again_sha="$(sha256sum "$config_file" | awk '{print $1}')"
  [[ "$(stat -c '%s' "$config_file")" == 33 ]] || {
    printf 'F-05: disabling left a %s-byte file instead of the canonical 33-byte one.\n' \
      "$(stat -c '%s' "$config_file")" >&2
    cat "$config_file" >&2
    return 1
  }
  [[ "$off_again_sha" == "$off_sha" ]] || {
    printf 'F-05: disabling did not restore the original bytes: %s != %s\n' "$off_again_sha" "$off_sha" >&2
    cat "$config_file" >&2
    return 1
  }
  ok "auto_mode_disable_restored bytes=33 sha256=$off_again_sha rollback_exact=true"

  # ⑥ 停用之后 tick 整体停下：再等 3 秒，留痕文件不许再长一行。
  lines_before="$(wc -l <"$trace")"
  sleep 3
  lines_after="$(wc -l <"$trace")"
  [[ "$lines_before" == "$lines_after" ]] || {
    printf 'F-05: the tick kept running after the mode was switched off (%s -> %s lines).\n' \
      "$lines_before" "$lines_after" >&2
    return 1
  }
  ok "auto_mode_disabled_tick_stopped lines_before=$lines_before lines_after=$lines_after window=3s"

  # ⑦ 提权面：整个过程里这个进程树不许出现 pkexec/polkit 代理/helper。
  if pgrep -a -P "$app_pid" 'pkexec|polkit|memreduct-zamak-helper' >/dev/null 2>&1; then
    printf 'F-05: a privileged child appeared under the GUI process.\n' >&2
    pgrep -a -P "$app_pid" >&2
    return 1
  fi
  ok "auto_mode_no_privileged_child app_pid=$app_pid patterns=pkexec,polkit,memreduct-zamak-helper"

  # ⑧ 关掉之后重启：仍然是「没有这个键」的默认关状态。
  close_app
  start_app auto-mode-restart "$test_xdg"
  [[ "$(stat -c '%s' "$config_file")" == 33 ]] || {
    printf 'F-05: after a restart the preferences file is %s bytes, not 33.\n' \
      "$(stat -c '%s' "$config_file")" >&2
    return 1
  }
  if grep -q '^auto_enabled' "$config_file"; then
    printf 'F-05: after a restart the file carries auto_enabled although the mode was off.\n' >&2
    cat "$config_file" >&2
    return 1
  fi
  : >"$trace"
  sleep 2
  [[ "$(stat -c '%s' "$trace")" == 0 ]] || {
    printf 'F-05: a restarted, still-disabled app wrote activity.\n' >&2
    return 1
  }
  ok "auto_mode_off_survives_restart bytes=33 activity_bytes=0"
  printf 'auto_mode=default-off; enable wrote schema=2 auto_enabled=1 (%s bytes); disable restored %s bytes sha256=%s; ticks bounded by 60s; no privileged child\n' \
    "$on_bytes" "$off_bytes" "$off_sha" | tee -a "$artifact_dir/preferences-state-matrix.txt"
}

exercise_always_on_top_persists
exercise_start_minimized_persists_without_tray_host
exercise_confirmation_cancel_writes_nothing
exercise_auto_mode_toggle_and_stop

# ---------------------------------------------------------------------------
# resource 123（General 页 Language ComboBox）+ 设置窗 Close 按钮
#
# 这两条曾被登记为 NOT RUN，理由是「本机没有指针注入能力」。归因是错的：
# 真因是设置窗几何被 pin 成 client 高度 335，canvas 被挤成 548x279，而命中
# 测试仍用 558x335 常量 —— ComboBox（client y≈179..200）与 Close（y≈299..322）
# 正好落在偏移量最大的窗口底部，点击必然落到别的控件/空白上。
# 旧证据（x=348,y=150..210 全 AE=0；Close 16 点全 still_visible）是真的，
# 但「导航行能点中」不是对照，而是同一个 bug 的另一种表现：导航行在窗口顶部，
# 偏移小到仍能命中。修复后 canvas 恢复 558x335，两条都用真实鼠标复验通过。
# ---------------------------------------------------------------------------

# 真断言块：资源 123 下拉用**真实鼠标**选择；「取消」不得落盘。
exercise_settings_combo_mouse() {
  # Exercise resource 123's General-page ComboBox independently of the main
  # View-menu language command: dismissing must not write, choosing must persist.
  open_settings
  close_settings
  open_settings
  # 归零页面与焦点（focus=100）：保证下拉在 General 页，且后续键盘起点确定。
  settings_click 50 "$SETTINGS_NAV_TOP"
  read -r settings_combo_x settings_combo_y settings_english_row_y settings_chinese_row_y \
    settings_combo_popup_x settings_combo_popup_y settings_combo_popup_w settings_combo_popup_h \
    < <(settings_language_combo_coords | tee "$artifact_dir/resource-123-click-coordinates.txt")
  local popup_crop_y
  popup_crop_y="$(settings_crop_y "$settings_combo_popup_y")"
  combo_sha_before="$(sha256sum "$config_file" | awk '{print $1}')"
  capture_window "$settings_window_id" settings-language-combo-before.png '558x381'
  convert "$artifact_dir/settings-language-combo-before.png" \
    -crop "${settings_combo_popup_w}x${settings_combo_popup_h}+${settings_combo_popup_x}+${popup_crop_y}" +repage \
    "$artifact_dir/settings-language-combo-popup-before.roi.png"
  settings_click "$settings_combo_x" "$settings_combo_y"
  sleep 0.2
  capture_window "$settings_window_id" settings-language-combo-popup.png '558x381'
  convert "$artifact_dir/settings-language-combo-popup.png" \
    -crop "${settings_combo_popup_w}x${settings_combo_popup_h}+${settings_combo_popup_x}+${popup_crop_y}" +repage \
    "$artifact_dir/settings-language-combo-popup-open.roi.png"
  assert_changed "$artifact_dir/settings-language-combo-popup-before.roi.png" \
    "$artifact_dir/settings-language-combo-popup-open.roi.png" settings-language-combo-popup.txt
  # 下拉已确认展开，此时 Escape 只会取消下拉（settings_ui.zm key(): language_open 分支），
  # 不会关设置窗 —— 若未确认展开就按 Escape，会顺手关掉整个对话框。
  xdotool key --clearmodifiers Escape
  sleep 0.2
  capture_window "$settings_window_id" settings-language-combo-escape.png '558x381'
  convert "$artifact_dir/settings-language-combo-escape.png" \
    -crop "${settings_combo_popup_w}x${settings_combo_popup_h}+${settings_combo_popup_x}+${popup_crop_y}" +repage \
    "$artifact_dir/settings-language-combo-escape.roi.png"
  assert_changed "$artifact_dir/settings-language-combo-popup-open.roi.png" \
    "$artifact_dir/settings-language-combo-escape.roi.png" settings-language-combo-escape.txt
  [[ "$(sha256sum "$config_file" | awk '{print $1}')" == "$combo_sha_before" ]] || {
    printf 'Cancelling resource 123 language popup changed persisted settings.\n' >&2
    exit 1
  }
  settings_click "$settings_combo_x" "$settings_combo_y"
  sleep 0.15
  settings_click "$settings_combo_x" "$settings_chinese_row_y"
  sleep 0.3
  assert_config zh-CN light settings-combo-mouse-zh
  capture_window "$settings_window_id" settings-language-combo-zh.png '558x381'
  close_settings
  capture_state settings-combo-zh
  assert_changed "$artifact_dir/en-light-final-before-view-menu.png" \
    "$artifact_dir/settings-combo-zh-view-menu.png" settings-combo-main-locale.txt
  close_app
  start_app settings-combo-restart-zh "$test_xdg"
  assert_config zh-CN light settings-combo-restart-zh
  capture_state settings-combo-restart-zh
  assert_same "$artifact_dir/settings-combo-zh-view-menu.png" \
    "$artifact_dir/settings-combo-restart-zh-view-menu.png" settings-combo-restart-view.txt
  assert_same "$artifact_dir/settings-combo-zh-language-menu.png" \
    "$artifact_dir/settings-combo-restart-zh-language-menu.png" settings-combo-restart-language.txt
  open_settings
  settings_click 50 "$SETTINGS_NAV_TOP"
  settings_click "$settings_combo_x" "$settings_combo_y"
  sleep 0.15
  settings_click "$settings_combo_x" "$settings_english_row_y"
  sleep 0.3
  assert_config en light settings-combo-mouse-en
  close_settings
  capture_state settings-combo-en-restored
  assert_same "$artifact_dir/en-light-final-before-view-menu.png" \
    "$artifact_dir/settings-combo-en-restored-view-menu.png" settings-combo-en-restored-view.txt
  close_app
  start_app settings-combo-restart-en "$test_xdg"
  assert_config en light settings-combo-restart-en
  capture_state settings-combo-restart-en
  assert_same "$artifact_dir/en-light-final-before-view-menu.png" \
    "$artifact_dir/settings-combo-restart-en-view-menu.png" settings-combo-restart-en-view.txt
  close_app
  start_app settings-combo-reset-base "$test_xdg"
  assert_config en light settings-combo-reset-base
}
exercise_settings_combo_mouse

# resource 106（Close 按钮）：真实鼠标点击必须隐藏设置窗、主窗仍在、进程存活。
open_settings
settings_click 508 310
assert_settings_window_returns_to_main Close
printf 'settings_close_button=mouse client_xy=508,310\n' \
  | tee -a "$artifact_dir/settings-lifecycle.txt"


# ---------------------------------------------------------------------------
# 设置窗键盘路径：Tab 到 resource 123、Space 展开、End/Home + Return 选择
#
# 旧版把这一整块写成 NOT RUN，理由是「GTK 在自绘 canvas 之前就消费了
# Tab/Return/Space」。实测纠正：键盘事件一直收得到（旧版 Tab 后 body AE=42
# 正是焦点框在动），真正没发生的是**焦点从未按预期落位** —— 因为点击导航行
# 没命中，焦点停在 100 附近而不是被点中行。
# 修复后实测：有时序 Tab → 105（ComboBox）→ space 展开（AE≈1963，与鼠标
# 展开同值）→ End → Return 写成 zh-CN；Home + Return 写回 en。
# ---------------------------------------------------------------------------
exercise_settings_combo_keyboard() {
  # Real normal-mode keyboard path: Tab reaches resource 123, Space opens it,
  # Escape cancels without writing, then End+Enter selects Simplified Chinese.
  open_settings
  # 键盘起点归零：点 General 首行，焦点回到 100（与鼠标用例同一基准）。
  settings_click 50 "$SETTINGS_NAV_TOP"
  combo_sha_before="$(sha256sum "$config_file" | awk '{print $1}')"
  capture_window "$settings_window_id" settings-keyboard-combo-before.png '558x381'
  xdotool key --clearmodifiers Tab
  xdotool key --clearmodifiers space
  sleep 0.2
  capture_window "$settings_window_id" settings-keyboard-combo-popup.png '558x381'
  # ComboBox 下拉矩形按 canvas 坐标推导，截图要 +settings_bar_offset。
  convert "$artifact_dir/settings-keyboard-combo-before.png" \
    -crop "${settings_combo_popup_w}x${settings_combo_popup_h}+${settings_combo_popup_x}+$(settings_crop_y "$settings_combo_popup_y")" +repage \
    "$artifact_dir/settings-keyboard-combo-before.roi.png"
  convert "$artifact_dir/settings-keyboard-combo-popup.png" \
    -crop "${settings_combo_popup_w}x${settings_combo_popup_h}+${settings_combo_popup_x}+$(settings_crop_y "$settings_combo_popup_y")" +repage \
    "$artifact_dir/settings-keyboard-combo-popup.roi.png"
  assert_changed "$artifact_dir/settings-keyboard-combo-before.roi.png" \
    "$artifact_dir/settings-keyboard-combo-popup.roi.png" settings-keyboard-combo-open.txt
  xdotool key --clearmodifiers Escape
  sleep 0.2
  capture_window "$settings_window_id" settings-keyboard-combo-escape.png '558x381'
  convert "$artifact_dir/settings-keyboard-combo-escape.png" \
    -crop "${settings_combo_popup_w}x${settings_combo_popup_h}+${settings_combo_popup_x}+$(settings_crop_y "$settings_combo_popup_y")" +repage \
    "$artifact_dir/settings-keyboard-combo-escape.roi.png"
  assert_changed "$artifact_dir/settings-keyboard-combo-popup.roi.png" \
    "$artifact_dir/settings-keyboard-combo-escape.roi.png" settings-keyboard-combo-escape.txt
  [[ "$(sha256sum "$config_file" | awk '{print $1}')" == "$combo_sha_before" ]] || {
    printf 'Keyboard Escape on resource 123 changed persisted settings.\n' >&2
    exit 1
  }
  xdotool key --clearmodifiers space
  xdotool key --clearmodifiers End
  xdotool key --clearmodifiers Return
  sleep 0.3
  assert_config zh-CN light settings-combo-keyboard-zh
  close_settings
  capture_state settings-keyboard-zh
  close_app
  start_app settings-keyboard-restart-zh "$test_xdg"
  assert_config zh-CN light settings-keyboard-restart-zh
  capture_state settings-keyboard-restart-zh
  assert_same "$artifact_dir/settings-keyboard-zh-view-menu.png" \
    "$artifact_dir/settings-keyboard-restart-zh-view-menu.png" settings-keyboard-restart-zh-view.txt
  open_settings
  settings_click 50 "$SETTINGS_NAV_TOP"
  xdotool key --clearmodifiers Tab
  xdotool key --clearmodifiers space
  xdotool key --clearmodifiers Home
  xdotool key --clearmodifiers Return
  sleep 0.3
  assert_config en light settings-combo-keyboard-en
  close_settings
  capture_state settings-keyboard-en-restored
  assert_same "$artifact_dir/en-light-final-before-view-menu.png" \
    "$artifact_dir/settings-keyboard-en-restored-view-menu.png" settings-keyboard-en-restored-view.txt
  close_app
  start_app settings-keyboard-reset-base "$test_xdg"
  assert_config en light settings-keyboard-reset-base
}
exercise_settings_combo_keyboard

exercise_settings_live_sync
exercise_settings_lifecycle
assert_config en light settings-keyboard-reset-after-lifecycle
close_app
start_app settings-reset-base "$test_xdg"
assert_config en light settings-reset-base

default_state=""
for candidate in en-light en-dark zh-dark zh-light; do
  candidate_view="$artifact_dir/$candidate-before-view-menu.png"
  candidate_language="$artifact_dir/$candidate-before-language-menu.png"
  if [[ "$candidate" == en-light ]]; then
    candidate_view="$artifact_dir/en-light-before-view-menu.png"
    candidate_language="$artifact_dir/en-light-before-language-menu.png"
  fi
  if pixels_same "$artifact_dir/fresh-default-view-menu.png" "$candidate_view" "default-$candidate-view-match.txt" &&
     pixels_same "$artifact_dir/fresh-default-language-menu.png" "$candidate_language" "default-$candidate-language-match.txt"; then
    [[ -z "$default_state" ]] || { printf 'Fresh default ambiguously matched multiple states.\n' >&2; exit 1; }
    default_state="$candidate"
  fi
done
[[ -n "$default_state" ]] || { printf 'Fresh default did not match any of four language/theme state pairs.\n' >&2; exit 1; }
printf 'fresh_default_state=%s\n' "$default_state" | tee "$artifact_dir/default-state.txt"
default_theme="$(printf '%s' "$default_state" | cut -d- -f2)"
case "$default_state" in
  en-*) default_language=en ;;
  zh-*) default_language=zh-CN ;;
  *) printf 'Invalid default-state key: %s\n' "$default_state" >&2; exit 1 ;;
esac

reset_state="en-light"
[[ "$default_state" == en-light ]] && reset_state="zh-dark"
if [[ "$reset_state" == zh-dark ]]; then
  select_language zh-CN
  assert_config zh-CN light reset-prepare-zh
  select_theme
  assert_config zh-CN dark reset-prepare-zh-dark
fi
case "$reset_state" in
  en-light) reset_language=en; reset_theme=light ;;
  zh-dark) reset_language=zh-CN; reset_theme=dark ;;
esac
capture_state reset-$reset_state-before
reset_sha="$(sha256sum "$config_file" | awk '{print $1}')"
# ---------------------------------------------------------------------------
# Reset 流程（打开确认框 / 取消 / 再确认 / 落盘默认值）—— 真实鼠标驱动
#
# 这条曾是 NOT RUN，理由是「Tab/Return 被 GTK 消费」。真因同样是那个几何 bug：
# Tab+Tab 走不到 Reset 按钮，Return 自然什么都没发生。修复后用鼠标点击复验：
# Reset 矩形中心 client (190,310)；确认框按钮 client Yes(382,205) / Cancel(481,205)，
# 三点都实测有效（取消后 ROI 与点之前逐字节相同、字节不变；确认后落盘默认值）。
# 断言代码本体与原 NOT RUN 时完全一致，只是输入方式从键盘换成鼠标。
# ---------------------------------------------------------------------------
exercise_settings_reset_flow() {
  local reset_language="$1" reset_theme="$2" reset_sha="$3" default_language="$4" default_theme="$5"
  open_settings
  settings_click 50 "$SETTINGS_NAV_TOP"
  capture_reset_roi "$settings_window_id" reset-cancel-before
  settings_click 190 310
  sleep 0.25
  capture_reset_roi "$settings_window_id" reset-cancel-open
  assert_changed "$artifact_dir/reset-cancel-before-roi.png" "$artifact_dir/reset-cancel-open-roi.png" reset-confirm-visible.txt
  assert_config "$reset_language" "$reset_theme" reset-cancel-open
  [[ "$(sha256sum "$config_file" | awk '{print $1}')" == "$reset_sha" ]] || { printf 'Opening Reset changed preferences before confirmation.\n' >&2; exit 1; }
  # Cancel：确认框必须原样消失，且一个字节都不能落盘。
  settings_click 481 205
  settings_move 540 330
  sleep 0.25
  capture_reset_roi "$settings_window_id" reset-cancel-after
  assert_same "$artifact_dir/reset-cancel-before-roi.png" "$artifact_dir/reset-cancel-after-roi.png" reset-cancel-dismissed.txt
  assert_config "$reset_language" "$reset_theme" reset-cancelled
  [[ "$(sha256sum "$config_file" | awk '{print $1}')" == "$reset_sha" ]] || { printf 'Cancelling Reset changed preferences.\n' >&2; exit 1; }

  # 再打开一次，这次确认（Yes）必须落盘默认值。
  settings_click 190 310
  sleep 0.25
  capture_reset_roi "$settings_window_id" reset-confirm-open
  assert_changed "$artifact_dir/reset-cancel-before-roi.png" "$artifact_dir/reset-confirm-open-roi.png" reset-confirm-visible-again.txt
  assert_config "$reset_language" "$reset_theme" reset-confirm-before-write
  settings_click 382 205
  settings_move 540 330
  sleep 0.4
  assert_config "$default_language" "$default_theme" reset-confirmed
  [[ "$(sha256sum "$config_file" | awk '{print $1}')" != "$reset_sha" ]] || { printf 'Confirmed Reset did not change the non-default bytes.\n' >&2; exit 1; }
  copy_state_record reset-confirmed
  retained_settings_window_id="$settings_window_id"
  close_settings
  capture_state reset-default-live
  assert_same "$artifact_dir/fresh-default-view-menu.png" "$artifact_dir/reset-default-live-view-menu.png" reset-default-live-view.txt
  assert_same "$artifact_dir/fresh-default-language-menu.png" "$artifact_dir/reset-default-live-language-menu.png" reset-default-live-language.txt
  open_settings
  [[ "$settings_window_id" == "$retained_settings_window_id" ]] || {
    printf 'Reopening Settings did not reuse the retained native window. previous=%s reopened=%s\n' \
      "$retained_settings_window_id" "$settings_window_id" >&2
    exit 1
  }
  printf 'settings_reopened=true reused_xid=%s\n' "$settings_window_id" | tee -a "$artifact_dir/settings-lifecycle.txt"
  close_settings
}
exercise_settings_reset_flow "$reset_language" "$reset_theme" "$reset_sha" "$default_language" "$default_theme"
# Reset 的交互与落盘现在都由 GUI 腿直接覆盖；leg A（p3a-preferences-abi.sh 的
# mr_preferences_reset()）仍然独立覆盖 ABI 语义。两条腿结论分开写，绝不合并。
close_app

start_app reset-default-restart "$test_xdg"
# Reset 现在真的执行了（旧版 NOT RUN 时这里还能断言「重启后仍是 reset 前那一态」）。
# 语义变成：确认重置 → 落盘默认值 → 重启后仍是**默认态**，且与全新默认渲染逐字节相同。
assert_config "$default_language" "$default_theme" reset-default-restart
capture_state reset-default-restarted
assert_same "$artifact_dir/fresh-default-view-menu.png" "$artifact_dir/reset-default-restarted-view-menu.png" reset-default-restart-view.txt
assert_same "$artifact_dir/fresh-default-language-menu.png" "$artifact_dir/reset-default-restarted-language-menu.png" reset-default-restart-language.txt
# F-06：ZRAM 只读行（复用上面这张 337x369 client 截图，不额外抓一次）
assert_zram_readonly_row "$artifact_dir/reset-default-restarted-view-full.png"
if grep -Eiq 'drop_caches|pkexec|polkit|swapoff|zramctl|mr_start_reclaim|memreduct-zamak-helper' "$artifact_dir"/fresh-default.log "$artifact_dir"/en-light-first.log "$artifact_dir"/restart-*.log; then
  printf 'Normal-mode GUI logs mention a privileged operation.\n' >&2
  exit 1
fi
close_app
sha256sum "$artifact_dir"/*.png | sed "s#$artifact_dir/##" >"$artifact_dir/screenshots-sha256.txt"

# ---------------------------------------------------------------------------
# 结论分腿打印 —— 不允许合并成一句「F-04 PASS」
# ---------------------------------------------------------------------------
leg_b_pass="$(grep -c '^ok ' "$artifact_dir/leg-b-assertions.txt" 2>/dev/null || true)"
printf 'leg_b_pass=%s leg_b_fail=0 leg_b_not_run=%s\n' "$leg_b_pass" "$not_run_count" \
  | tee "$artifact_dir/leg-b-counts.txt"

printf '\n===== LEG B (GUI-driven persistence, this lane) =====\n'
printf 'leg_b_passed: main-window View/Language menu mouse path writes and restarts for four states;'
printf ' settings navigation rows via mouse/keyboard; settings open/close via F2/Escape/Close-button;'
printf ' settings live-sync redraw; settings window reuse; settings ComboBox mouse+keyboard language select;'
printf ' disabled-item status feedback with unchanged bytes; Always-on-top click->schema2 bytes->restart keeps _NET_WM_STATE_ABOVE->toggle-off back to 33 bytes; Start-minimized click->sparse schema2->restart without tray host keeps main visible->toggle-off back to 33 bytes;'
printf ' clean confirmation opened and cancelled with zero writes (preferences sha + drop_caches unchanged); Reset confirm dialog cancel+confirm.\n'
if (( not_run_count > 0 )); then
  printf 'leg_b_not_run=%s (see %s)\n' "$not_run_count" "$artifact_dir/not-run.txt"
  sed 's/^/  /' "$artifact_dir/not-run.txt"
  # 只剩 NOT RUN 时不能报 PASS；但也不该因为环境限制判 FAIL。
  # 用独立标记，让 CI 与人工都能一眼区分「绿」「红」「环境受限」三者。
  printf 'leg_b=PARTIAL (passed assertions are real passes; %s assertions NOT RUN - no evidence obtainable on this lane)\n' \
    "$not_run_count" | tee "$artifact_dir/result.txt"
else
  printf 'leg_b=PASS\n' | tee "$artifact_dir/result.txt"
fi
printf 'PASS(real): normal-mode XDG save/restart for all four language/theme pairs; View/theme menu cancel preserved bytes; schema-2 always_on_top persisted across restart; schema-2 start_minimized persisted with no-tray-host fallback; clean confirmation cancel wrote nothing.'
printf ' MEMREDUCT_CI was unset throughout; no real user/system config or privileged operation was used.\n'
printf 'LEG A (preference ABI) is a separate script: scripts/ci/p3a-preferences-abi.sh.\n'
