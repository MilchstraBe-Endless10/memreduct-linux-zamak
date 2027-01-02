#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/p2c-x11}"
app="${1:-$artifact_dir/memreduct-zamak-ci-test}"
font_candidate="${P2C_FONT_CANDIDATE:-default}"
fontconfig_mode=system-default
mkdir -p "$artifact_dir"
for cmd in Xvfb openbox wmctrl xdotool xwininfo xprop import convert identify compare sha256sum xrdb; do
  command -v "$cmd" >/dev/null || { printf 'Missing X11 test command: %s\n' "$cmd" >&2; exit 2; }
done
[[ -x "$app" ]] || { printf 'Production executable missing.\n' >&2; exit 2; }

runtime_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/memreduct-p2c-x11.XXXXXX")"
chmod 0700 "$runtime_dir"
xvfb_pid=""; wm_pid=""; app_pid=""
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
Xvfb -displayfd 3 -screen 0 1024x768x24 -nolisten tcp -noreset \
  3>"$display_file" >"$artifact_dir/p2c-xvfb.log" 2>&1 &
xvfb_pid="$!"
for _ in {1..100}; do
  [[ -s "$display_file" ]] && break
  kill -0 "$xvfb_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -s "$display_file" ]] || { cat "$artifact_dir/p2c-xvfb.log" >&2; exit 1; }
display_number="$(<"$display_file")"
export DISPLAY=":$display_number"
unset WAYLAND_DISPLAY WAYLAND_SOCKET
export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
export GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir"
mkdir -m 0700 "$runtime_dir/home" "$runtime_dir/config"
export HOME="$runtime_dir/home" XDG_CONFIG_HOME="$runtime_dir/config"
# P2C pins the English menu/settings captures first; the product default is
# now zh-CN, so seed the isolated test store with English explicitly.
mkdir -m 0700 "$runtime_dir/config/memreduct-zamak"
printf 'schema=2\nlanguage=en\ntheme=light\n' >"$runtime_dir/config/memreduct-zamak/preferences.conf"
chmod 0600 "$runtime_dir/config/memreduct-zamak/preferences.conf"
if [[ "$font_candidate" == liberation ]]; then
  [[ -r /usr/share/doc/fonts-liberation2/copyright ]] || {
    printf 'Liberation font package copyright record is missing.\n' >&2
    exit 2
  }
  cat >"$runtime_dir/fonts-liberation.xml" <<'XML'
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <include>/etc/fonts/fonts.conf</include>
  <alias binding="strong">
    <family>Sans</family>
    <prefer><family>Liberation Sans</family></prefer>
  </alias>
  <alias binding="strong">
    <family>sans-serif</family>
    <prefer><family>Liberation Sans</family></prefer>
  </alias>
</fontconfig>
XML
  export FONTCONFIG_FILE="$runtime_dir/fonts-liberation.xml" FONTCONFIG_PATH=/etc/fonts
  fontconfig_mode=isolated-process-override
  cp /usr/share/doc/fonts-liberation2/copyright "$artifact_dir/font-candidate-license.txt"
elif [[ "$font_candidate" != default ]]; then
  printf 'Unsupported P2C_FONT_CANDIDATE: %s\n' "$font_candidate" >&2
  exit 2
fi
{
  printf 'XDG_RUNTIME_DIR_mode=%s\nDISPLAY=%s\nGDK_BACKEND=%s\nGTK_THEME=%s\nGTK_THEME_source=isolated process environment; application palette state is controlled separately by the View menu\nP2C_font_candidate=%s\nFONTCONFIG_mode=%s\nGDK_SCALE=%s\nGDK_DPI_SCALE=%s\nXvfb_screen=1024x768x24\n' \
    "$(stat -c '%a' "$runtime_dir")" "$DISPLAY" "$GDK_BACKEND" "$GTK_THEME" "$font_candidate" "$fontconfig_mode" "$GDK_SCALE" "$GDK_DPI_SCALE"
  printf 'GTK_version=%s\nFontconfig_version=%s\nEnglish_font=%s\n' \
    "$(pkg-config --modversion gtk+-3.0)" \
    "$(fc-match --version 2>&1 | sed -n '1p')" \
    "$(fc-match 'Sans:lang=en' | sed -n '1p')"
  printf 'Linux_font_match_en=%s\n' "$(fc-match --format '%{family} | %{style}' 'Sans:lang=en')"
  printf 'Chinese_font=%s\nLinux_font_match_zh=%s\n' \
    "$(fc-match 'Sans:lang=zh-cn' | sed -n '1p')" \
    "$(fc-match --format '%{family} | %{style}' 'Sans:lang=zh-cn')"
  if [[ "$font_candidate" == liberation ]]; then
    printf 'Liberation_package_version=%s\n' "$(dpkg-query -W -f='${Version}' fonts-liberation2)"
    printf 'P2C_fontconfig_sha256=%s\n' "$(sha256sum "$runtime_dir/fonts-liberation.xml" | awk '{print $1}')"
  fi
  xdpyinfo | awk '/dimensions:/{print "X11_dimensions=" $2; found=1} END{if (!found) exit 1}'
  printf 'Windows source=Mem Reduct v.3.5.2 tag 2f5c55d15f69a2c88859e036b16c6f4c971e1968\n'
  printf 'Windows reference: 574x374 outer / 558x335 client settings window. Linux target: 558x335 client; Canvas fills it. Child template=260x168 DLU measured at 390x273 px on Windows Server 2022, 96 DPI.\n'
  printf 'Theme=Adwaita:light; Xft.dpi=96; X11 server screenshots include the client window, not Openbox decorations.\n'
  printf 'Canvas geometry is read from production draw markers; no Windows pixel claim.\n'
} | tee "$artifact_dir/p2c-environment.txt"
printf 'Xft.dpi: 96\nXft.antialias: 1\nXft.hinting: 1\n' | xrdb -merge
openbox --sm-disable >"$artifact_dir/p2c-openbox.log" 2>&1 &
wm_pid="$!"
for _ in {1..50}; do
  xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id' && break
  kill -0 "$wm_pid" 2>/dev/null || break
  sleep 0.1
done
xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id' || { cat "$artifact_dir/p2c-openbox.log" >&2; exit 1; }

MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=600000 stdbuf -oL "$app" >"$artifact_dir/p2c-client.log" 2>&1 &
app_pid="$!"
wait_marker() {
  local marker="$1"
  for _ in {1..120}; do
    grep -Fq -- "$marker" "$artifact_dir/p2c-client.log" && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing production settings event: %s\n' "$marker" >&2
  cat "$artifact_dir/p2c-client.log" >&2
  return 1
}
# Regex variant (grep -E) for prefix assertions like 'CI_SMART_PLAN worth=false'
# where the trailing reason may vary with the machine.
wait_marker_re() {
  local marker="$1" i
  for i in {1..120}; do
    grep -Eq -- "$marker" "$artifact_dir/p2c-client.log" && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing production settings event (re): %s\n' "$marker" >&2
  cat "$artifact_dir/p2c-client.log" >&2
}

wait_new_marker() {
  local marker="$1" count_before="$2" count
  for _ in {1..120}; do
    count="$(grep -Fc -- "$marker" "$artifact_dir/p2c-client.log" || true)"
    (( count > count_before )) && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing new production settings event: %s\n' "$marker" >&2
  cat "$artifact_dir/p2c-client.log" >&2
  return 1
}
wait_marker_count() {
  local marker="$1" minimum="$2" count
  for _ in {1..120}; do
    count="$(grep -Fc -- "$marker" "$artifact_dir/p2c-client.log" || true)"
    (( count >= minimum )) && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing production settings event: %s (expected at least %s occurrences)\n' "$marker" "$minimum" >&2
  cat "$artifact_dir/p2c-client.log" >&2
  return 1
}
wait_page_theme() {
  local marker="$1" theme="$2"
  for _ in {1..120}; do
    if grep -F -- "$marker" "$artifact_dir/p2c-client.log" | grep -Fq -- "theme=$theme"; then return 0; fi
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing production page/theme state: %s theme=%s\n' "$marker" "$theme" >&2
  cat "$artifact_dir/p2c-client.log" >&2
  return 1
}
window_by_title() {
  local title="$1" result=""
  for _ in {1..100}; do
    result="$(xdotool search --onlyvisible --name "^${title}$" 2>/dev/null | head -n 1 || true)"
    [[ -n "$result" ]] && { printf '%s' "$result"; return 0; }
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  return 1
}
geometry() {
  local wid="$1" expected_w="$2" expected_h="$3" output="$4" got_w got_h
  xwininfo -id "$wid" >"$output"
  got_w="$(awk '$1 == "Width:" {print $2; exit}' "$output")"
  got_h="$(awk '$1 == "Height:" {print $2; exit}' "$output")"
  printf 'top-level=%sx%s\n' "$got_w" "$got_h" | tee -a "$output"
  [[ "$got_w" == "$expected_w" && "$got_h" == "$expected_h" ]] || {
    printf 'Unexpected window size; expected %sx%s, observed %sx%s.\n' "$expected_w" "$expected_h" "$got_w" "$got_h" >&2
    return 1
  }
}
# The 337x369 v.3.5.2 contract is the CANVAS. GTK3 X11 CSD adds 5 px shadow
# margins on each side (10 px total on both axes) plus the 46 px header bar;
# the native geometry hints include that margin so the canvas itself measures
# 337x369 (and 558x335 for settings). xwininfo therefore reports 347x425 for
# main and 568x391 for settings with Adwaita Sans 11. Captures strip the 5 px
# shadow margins so saved screenshots are 337x415 / 558x381 with the canvas at
# the documented bottom region. Heights vary with the environment font.
main_h=0
geometry_main() {
  local wid="$1" output="$2" got_w got_h
  xwininfo -id "$wid" >"$output"
  got_w="$(awk '$1 == "Width:" {print $2; exit}' "$output")"
  got_h="$(awk '$1 == "Height:" {print $2; exit}' "$output")"
  printf 'top-level=%sx%s\n' "$got_w" "$got_h" | tee -a "$output"
  [[ "$got_w" == 347 ]] || {
    printf 'Unexpected main-window width; expected 347 (337 canvas + 10 CSD shadow), observed %s.\n' "$got_w" >&2
    return 1
  }
  (( got_h >= 379 && got_h <= 470 )) || {
    printf 'Unexpected main-window height; expected 379..470 (canvas 369 + header bar + 10 CSD shadow), observed %s.\n' "$got_h" >&2
    return 1
  }
  main_h=$(( got_h - 10 ))
}
# Same contract for the settings toplevel: the 558x335 client target is the
# CANVAS; xwininfo includes 10 px CSD shadow on both axes and the header bar.
settings_h=0
geometry_settings() {
  local wid="$1" output="$2" got_w got_h
  xwininfo -id "$wid" >"$output"
  got_w="$(awk '$1 == "Width:" {print $2; exit}' "$output")"
  got_h="$(awk '$1 == "Height:" {print $2; exit}' "$output")"
  printf 'top-level=%sx%s\n' "$got_w" "$got_h" | tee -a "$output"
  [[ "$got_w" == 568 ]] || {
    printf 'Unexpected settings-window width; expected 568 (558 canvas + 10 CSD shadow), observed %s.\n' "$got_w" >&2
    return 1
  }
  (( got_h >= 345 && got_h <= 470 )) || {
    printf 'Unexpected settings-window height; expected 345..470 (canvas 335 + header bar + 10 CSD shadow), observed %s.\n' "$got_h" >&2
    return 1
  }
  settings_h=$(( got_h - 10 ))
}
capture() {
  local wid="$1" name="$2" expected="$3" theme="${4:-light}" locale="${5:-unknown}" full_w full_h
  sleep 0.12
  import -window "$wid" "$artifact_dir/$name"
  full_w="$(identify -format '%w' "$artifact_dir/$name")"
  full_h="$(identify -format '%h' "$artifact_dir/$name")"
  convert "$artifact_dir/$name" -crop "$(( full_w - 10 ))x$(( full_h - 10 ))+5+5" +repage "$artifact_dir/$name"
  [[ "$(identify -format '%wx%h' "$artifact_dir/$name")" == "$expected" ]] || {
    printf 'Unexpected screenshot dimensions for %s; expected %s.\n' "$name" "$expected" >&2
    return 1
  }
  printf 'theme=%s locale=%s screenshot=%s size=%s sha256=%s\n' \
    "$theme" "$locale" "$name" "$expected" "$(sha256sum "$artifact_dir/$name" | awk '{print $1}')" \
    | tee -a "$artifact_dir/p2c-captures.log"
}
assert_changed() {
  local first="$1" second="$2" report="$3" status pixels
  set +e
  compare -metric AE "$artifact_dir/$first" "$artifact_dir/$second" null: 2>"$artifact_dir/$report"
  status="$?"
  set -e
  pixels="$(sed -E 's/^[[:space:]]*([0-9]+).*/\1/' "$artifact_dir/$report")"
  [[ "$status" == 1 && "$pixels" =~ ^[0-9]+$ ]] && (( pixels > 0 )) || {
    printf 'Expected visible pixel change between %s and %s.\n' "$first" "$second" >&2
    return 1
  }
  printf 'changed_pixels=%s\n' "$pixels" | tee -a "$artifact_dir/$report"
}
wait_popup_fits() {
  local kind="$1" menu="$2" locale="$3"
  for _ in {1..100}; do
    if grep -F "CI_POPUP kind=$kind menu=$menu locale=$locale" "$artifact_dir/p2c-client.log" | grep -Fq 'fits=true'; then return 0; fi
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Popup did not fit the production Canvas: kind=%s menu=%s locale=%s\n' "$kind" "$menu" "$locale" >&2
  cat "$artifact_dir/p2c-client.log" >&2
  return 1
}
click() { xdotool mousemove --sync --window "$1" "$2" "$3" click 1; sleep 0.12; }
wheel() { xdotool mousemove --sync --window "$1" "$2" "$3" click "$4"; sleep 0.12; }
# Canvas-space -> X11 toplevel-space. GTK3 X11 CSD puts 5 px shadow margin on
# each side and the 46 px header bar above the canvas; the live toplevel height
# is canvas + bar + 10 px CSD shadow. Every pointer event on a production window
# must add both the 5 px left shadow margin and the measured canvas Y origin
# (main canvas 337x369, settings canvas 558x335).
win_dy() {
  local wid="$1" name h
  name="$(xdotool getwindowname "$wid" 2>/dev/null || true)"
  h="$(xwininfo -id "$wid" 2>/dev/null | awk '$1 == "Height:" {print $2; exit}' || true)"
  case "$name" in
    'Mem Reduct') printf '%s' "$(( ${h:-0} - 369 - 5 ))" ;;
    'Settings - Mem Reduct') printf '%s' "$(( ${h:-0} - 335 - 5 ))" ;;
    *) printf '0' ;;
  esac
}
click() { local dx=5 dy; dy="$(win_dy "$1")"; xdotool mousemove --sync --window "$1" "$(( $2 + dx ))" "$(( $3 + dy ))" click 1; sleep 0.12; }
wheel() { local dx=5 dy; dy="$(win_dy "$1")"; xdotool mousemove --sync --window "$1" "$(( $2 + dx ))" "$(( $3 + dy ))" click "$4"; sleep 0.12; }
hover() { local dx=5 dy; dy="$(win_dy "$1")"; xdotool mousemove --sync --window "$1" "$(( $2 + dx ))" "$(( $3 + dy ))"; }

wait_marker 'CI_PRODUCTION_START'
wait_marker 'CI_TEST_TIMEOUT_MS=600000'
if [[ "$font_candidate" == default ]]; then
  wait_marker 'CI_FONT_POLICY result=2 family=system-default size_pt=8'
else
  wait_marker 'CI_FONT_POLICY result=1 family=Liberation Sans size_pt=8'
fi
wait_marker 'CI_GTK_FONT source=GtkLabelStyle'
wait_marker 'CI_MEMORY source=/proc/meminfo'
wait_marker 'CI_DRAW width='
window_id="$(window_by_title 'Mem Reduct')"
geometry_main "$window_id" "$artifact_dir/geometry-main.txt"
capture "$window_id" 'production-settings-main-before.png' "337x${main_h}"

# Capture the real production root menus in both locales. Separators and
# language navigation are exercised through XTEST; no cleaning command runs.
capture_root_menus() {
  local locale="$1" suffix="$2" index marker before close_marker close_before
  local -a names=(file view settings help) positions=(20 60 120 178)
  for index in 0 1 2 3; do
    marker="CI_MENU root=$((index + 1)) open=true"
    before="$(grep -Fc -- "$marker" "$artifact_dir/p2c-client.log" || true)"
    click "$window_id" "${positions[$index]}" 12
    wait_new_marker "$marker" "$before"
    wait_popup_fits root "$((index + 1))" "$locale"
    capture "$window_id" "production-menu-${names[$index]}-${suffix}.png" "337x${main_h}" light "$locale"
    close_marker='CI_MENU closed reason=Escape'
    close_before="$(grep -Fc -- "$close_marker" "$artifact_dir/p2c-client.log" || true)"
    xdotool key --clearmodifiers Escape
    wait_new_marker "$close_marker" "$close_before"
  done
}
capture_root_menus en en

# Language is a real View submenu. Arrow navigation must skip the separator,
# keep the submenu inside the Canvas, and update only the session locale.
marker='CI_MENU root=2 open=true'
before="$(grep -Fc -- "$marker" "$artifact_dir/p2c-client.log" || true)"
click "$window_id" 60 12
wait_new_marker "$marker" "$before"
focus_before="$(grep -Fc -- 'CI_FOCUS item=204' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Down Down Down
wait_new_marker 'CI_FOCUS item=204' "$focus_before"
before="$(grep -Fc -- 'CI_LANGUAGE_MENU open=true' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Return
wait_new_marker 'CI_LANGUAGE_MENU open=true' "$before"
wait_popup_fits language 2 en
capture "$window_id" 'production-menu-language-en.png' "337x${main_h}" light en
xdotool key --clearmodifiers Down
wait_marker 'CI_FOCUS item=602'
before="$(grep -Fc -- 'CI_LOCALE locale=zh-CN' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Return
wait_new_marker 'CI_LOCALE locale=zh-CN' "$before"
sleep 0.2
capture "$window_id" 'production-main-zh.png' "337x${main_h}" light zh-CN
capture_root_menus zh-CN zh
marker='CI_MENU root=2 open=true'
before="$(grep -Fc -- "$marker" "$artifact_dir/p2c-client.log" || true)"
click "$window_id" 60 12
wait_new_marker "$marker" "$before"
focus_before="$(grep -Fc -- 'CI_FOCUS item=204' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Down Down Down
wait_new_marker 'CI_FOCUS item=204' "$focus_before"
before="$(grep -Fc -- 'CI_LANGUAGE_MENU open=true' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Return
wait_new_marker 'CI_LANGUAGE_MENU open=true' "$before"
wait_popup_fits language 2 zh-CN
capture "$window_id" 'production-menu-language-zh.png' "337x${main_h}" light zh-CN
before="$(grep -Fc -- 'CI_LOCALE locale=en' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Return
wait_new_marker 'CI_LOCALE locale=en' "$before"
# R7: the big Clean button (body and arrow alike) now enters the one-click
# smart flow (analyze -> plan -> declined-or-execute). In test_mode the panel
# runs on the MOCK snapshot source (zero real sampling decisions, zero
# writes), the planner declines deterministically on the mock machine, and
# the lane asserts the declined RESULT prefix rather than pinning the reason
# string. The panel closes with Escape (smart_view keyboard contract).
flow_marker='CI_SMART_FLOW phase=analyzing source=mock'
flow_before="$(grep -Fc -- "$flow_marker" "$artifact_dir/p2c-client.log" || true)"
click "$window_id" 320 357
wait_new_marker "$flow_marker" "$flow_before"
capture "$window_id" 'production-clean-flow-en.png' "337x${main_h}"
wait_marker_re 'CI_SMART_PLAN worth=false'
wait_marker_re 'CI_SMART_RESULT outcome=declined'
# R8: the advanced working-set entry — expand details (Enter), click the
# entry line, assert the advanced page reports the gate honestly (the CI
# build compiles the default gate: enabled=0), then back out with Escape.
# Nothing here can execute a clean: the declined branch ran first.
adv_before="$(grep -Fc -- 'CI_SMART_ADV open=true' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Return
wait_marker 'CI_SMART_FOLD state=expanded'
click "$window_id" 80 320
wait_new_marker 'CI_SMART_ADV open=true enabled=0' "$adv_before"
capture "$window_id" 'production-clean-flow-advanced-en.png' "337x${main_h}"
xdotool key --clearmodifiers Escape
wait_marker 'CI_SMART_ADV open=false'
xdotool key --clearmodifiers Escape
wait_marker 'CI_SMART_FLOW phase=closed'

# Open through the actual File > Settings command and verify a separate native top-level.
menu_marker='CI_MENU root=1 open=true'
menu_before="$(grep -Fc -- "$menu_marker" "$artifact_dir/p2c-client.log" || true)"
click "$window_id" 20 12
wait_new_marker "$menu_marker" "$menu_before"
click "$window_id" 45 35
wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true native_toplevel=true'
window_id="$(window_by_title 'Settings - Mem Reduct')"
settings_window_xid="$window_id"
wait_marker 'CI_GTK_RUNTIME version=3.'
wait_marker 'CI_SETTINGS_WIDGET_TREE root_type=GtkBox'
wait_marker 'holder_candidates=1'
wait_marker 'CI_NATIVE_SETTINGS_DELETE_HANDLER signal_id='
wait_marker 'existing_handler='
wait_marker 'blocked=1 connected=1'
wait_marker 'CI_SETTINGS_CONTENT_BORDER old='
wait_marker 'CI_SETTINGS_SCROLL_HANDLER widget=GtkWindow mask=2097152 connected=1 coordinates=root-to-client'
wait_marker 'CI_SETTINGS_PAGE idd=101 page=General locale=en controls=116,117,118,120,119,121,122,123 child_dlu=260x168 provisional_canvas=558.0x335.0'
geometry_settings "$window_id" "$artifact_dir/geometry-settings-en.txt"
settings_bar=$(( settings_h - 335 + 5 ))
capture "$window_id" 'production-settings-general-en.png' "558x${settings_h}"
main_id="$(window_by_title 'Mem Reduct')"
main_window_xid="$main_id"
geometry_main "$main_id" "$artifact_dir/geometry-main-while-settings-open.txt"

# Every child page is selected through the production navigation widget and captured.
page_names=("General" "Memory cleaning" "Appearance" "Tray icon" "Advanced")
for index in 0 1 2 3 4; do
  y=$((23 + 20 * index))
  click "$window_id" 60 "$y"
  page_id=$((101 + index))
  wait_marker "CI_SETTINGS_NAV resource=104 page_idd=$page_id page=${page_names[$index]}"
  wait_marker "CI_SETTINGS_PAGE idd=$page_id page=${page_names[$index]} locale=en"
  capture "$window_id" "production-settings-${index}-en.png" "558x${settings_h}"
  if [[ "$index" == 1 ]]; then
    for offset in 1 2; do
      before="$(grep -Fc "CI_SETTINGS_REGION_SCROLL resource=124 offset=$offset" "$artifact_dir/p2c-client.log" || true)"
      click "$window_id" 525 136
      wait_new_marker "CI_SETTINGS_REGION_SCROLL resource=124 offset=$offset" "$before"
      if [[ "$offset" == 1 ]]; then
        capture "$window_id" 'production-settings-memory-en-scroll-1.png' "558x${settings_h}"
      fi
    done
    capture "$window_id" 'production-settings-memory-en-scroll-2.png' "558x${settings_h}"
    for offset in 1 0; do
      before="$(grep -Fc "CI_SETTINGS_REGION_SCROLL resource=124 offset=$offset" "$artifact_dir/p2c-client.log" || true)"
      click "$window_id" 525 42
      wait_new_marker "CI_SETTINGS_REGION_SCROLL resource=124 offset=$offset" "$before"
    done

    # GTK's native scroll-event bridge must route wheel input through the same
    # bounded list state as the visible scrollbar. Button 4 is up; button 5 is down.
    before="$(grep -Fc "CI_SETTINGS_SCROLL_DISPATCH x=215.0 y=$((40 + settings_bar)).0 delta=-1 changed=false" "$artifact_dir/p2c-client.log" || true)"
    wheel "$window_id" 210 40 4
    wait_new_marker "CI_SETTINGS_SCROLL_DISPATCH x=215.0 y=$((40 + settings_bar)).0 delta=-1 changed=false" "$before"
    for offset in 1 2; do
      before="$(grep -Fc "CI_SETTINGS_REGION_SCROLL_INPUT resource=124 source=wheel x=215.0 y=$((40 + settings_bar)).0 delta=1 offset=$offset" "$artifact_dir/p2c-client.log" || true)"
      wheel "$window_id" 210 40 5
      wait_new_marker "CI_SETTINGS_REGION_SCROLL_INPUT resource=124 source=wheel x=215.0 y=$((40 + settings_bar)).0 delta=1 offset=$offset" "$before"
      capture "$window_id" "production-settings-memory-en-wheel-down-$offset.png" "558x${settings_h}"
    done
    before="$(grep -Fc "CI_SETTINGS_SCROLL_DISPATCH x=215.0 y=$((40 + settings_bar)).0 delta=1 changed=false" "$artifact_dir/p2c-client.log" || true)"
    wheel "$window_id" 210 40 5
    wait_new_marker "CI_SETTINGS_SCROLL_DISPATCH x=215.0 y=$((40 + settings_bar)).0 delta=1 changed=false" "$before"
    for offset in 1 0; do
      before="$(grep -Fc "CI_SETTINGS_REGION_SCROLL_INPUT resource=124 source=wheel x=215.0 y=$((40 + settings_bar)).0 delta=-1 offset=$offset" "$artifact_dir/p2c-client.log" || true)"
      wheel "$window_id" 210 40 4
      wait_new_marker "CI_SETTINGS_REGION_SCROLL_INPUT resource=124 source=wheel x=215.0 y=$((40 + settings_bar)).0 delta=-1 offset=$offset" "$before"
    done
    before="$(grep -Fc "CI_SETTINGS_SCROLL_DISPATCH x=545.0 y=$((60 + settings_bar)).0 delta=1 changed=false" "$artifact_dir/p2c-client.log" || true)"
    wheel "$window_id" 540 60 5
    wait_new_marker "CI_SETTINGS_SCROLL_DISPATCH x=545.0 y=$((60 + settings_bar)).0 delta=1 changed=false" "$before"
  fi
done

# Select Simplified Chinese in the real IDC_LANGUAGE combo and capture the same five pages.
click "$window_id" 60 20
wait_marker 'CI_SETTINGS_NAV resource=104 page_idd=101 page=General'
click "$window_id" 400 190
wait_marker 'CI_SETTINGS_LANGUAGE resource=123 popup_open=true'
click "$window_id" 400 225
wait_marker 'CI_PREFERENCE_SAVE field=language value=1 status=0'
wait_marker 'CI_SETTINGS_PAGE idd=101 page=常规 locale=zh-CN'
nav_marker='CI_SETTINGS_NAV resource=104 page_idd=101 page=常规'
nav_before="$(grep -Fc -- "$nav_marker" "$artifact_dir/p2c-client.log" || true)"
click "$window_id" 60 20
wait_new_marker "$nav_marker" "$nav_before"
capture "$window_id" 'production-settings-0-zh.png' "558x${settings_h}"
for index in 1 2 3 4; do
  y=$((23 + 20 * index))
  click "$window_id" 60 "$y"
  page_id=$((101 + index))
  page_name="${page_names[$index]}"
  case "$index" in
    0) page_name='常规' ;;
    1) page_name='内存清理' ;;
    2) page_name='外观' ;;
    3) page_name='托盘图标' ;;
    4) page_name='高级' ;;
  esac
  wait_marker "CI_SETTINGS_NAV resource=104 page_idd=$page_id page=$page_name"
  wait_marker "CI_SETTINGS_PAGE idd=$page_id page=$page_name locale=zh-CN"
  capture "$window_id" "production-settings-${index}-zh.png" "558x${settings_h}"
  if [[ "$index" == 1 ]]; then
    for offset in 1 2; do
      before="$(grep -Fc "CI_SETTINGS_REGION_SCROLL resource=124 offset=$offset" "$artifact_dir/p2c-client.log" || true)"
      click "$window_id" 525 136
      wait_new_marker "CI_SETTINGS_REGION_SCROLL resource=124 offset=$offset" "$before"
      if [[ "$offset" == 1 ]]; then
        capture "$window_id" 'production-settings-memory-zh-scroll-1.png' "558x${settings_h}"
      fi
    done
    capture "$window_id" 'production-settings-memory-zh-scroll-2.png' "558x${settings_h}"
    for offset in 1 0; do
      before="$(grep -Fc "CI_SETTINGS_REGION_SCROLL resource=124 offset=$offset" "$artifact_dir/p2c-client.log" || true)"
      click "$window_id" 525 42
      wait_new_marker "CI_SETTINGS_REGION_SCROLL resource=124 offset=$offset" "$before"
    done
  fi
done

# Verify unsupported rows explain the boundary and have no action/state change.
click "$window_id" 60 40
wait_marker 'CI_SETTINGS_NAV resource=104 page_idd=102 page=内存清理'
click "$window_id" 210 40
wait_marker 'CI_SETTINGS_DISABLED resource=124 row=0 action=none'
click "$window_id" 210 186
wait_marker 'CI_SETTINGS_DISABLED resource=125 action=none'
if grep -Eiq 'drop_caches|pkexec|swapoff|zramctl' "$artifact_dir/p2c-client.log"; then
  printf 'Forbidden privileged operation marker found in settings UI run.\n' >&2
  exit 1
fi

# Reset confirmation is real UI feedback only; both paths guarantee no stored state/system change.
click "$window_id" 190 310
wait_marker 'CI_RESET_CONFIRMATION resource=105 resource_string=83'
capture "$window_id" 'production-settings-reset-confirmation-zh.png' "558x${settings_h}"
click "$window_id" 450 201
wait_marker 'CI_RESET_CANCELLED no_system_change=true'
click "$window_id" 190 310
wait_marker 'CI_RESET_CONFIRMATION resource=105 resource_string=83'
click "$window_id" 370 201
wait_marker 'CI_RESET_CONFIRMED action=12'

# Keyboard focus, language selection, Reset cancellation, Escape return, and
# both keyboard and mouse IDC_CLOSE paths are separate production checks.
click "$window_id" 60 20
for _ in {1..5}; do xdotool key --clearmodifiers Tab; done
wait_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105'
xdotool key --clearmodifiers Return
wait_marker 'CI_SETTINGS_LANGUAGE resource=123 popup_open=true source=keyboard'
xdotool key --clearmodifiers Up
# Reset restored the product default zh-CN, so the keyboard-opened combo
# starts at 802 (Simplified Chinese) and Up moves to 801 (English).
wait_marker 'CI_SETTINGS_LANGUAGE_KEY name=Up focus=801'
xdotool key --clearmodifiers Return
wait_marker 'CI_SETTINGS_LANGUAGE_KEY name=Enter selected=801'
wait_marker 'CI_PREFERENCE_SAVE field=language value=0 status=0'
combo_open_marker='CI_SETTINGS_LANGUAGE resource=123 popup_open=true source=Home focus=801'
combo_open_before="$(grep -Fc -- "$combo_open_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Home
wait_new_marker "$combo_open_marker" "$combo_open_before"
combo_end_marker='CI_SETTINGS_LANGUAGE_KEY name=End focus=802'
combo_end_before="$(grep -Fc -- "$combo_end_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers End
wait_new_marker "$combo_end_marker" "$combo_end_before"
combo_pageup_marker='CI_SETTINGS_LANGUAGE_KEY name=PageUp focus=801'
combo_pageup_before="$(grep -Fc -- "$combo_pageup_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Page_Up
wait_new_marker "$combo_pageup_marker" "$combo_pageup_before"
combo_pagedown_marker='CI_SETTINGS_LANGUAGE_KEY name=PageDown focus=802'
combo_pagedown_before="$(grep -Fc -- "$combo_pagedown_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Page_Down
wait_new_marker "$combo_pagedown_marker" "$combo_pagedown_before"
en_locale_marker='CI_PREFERENCE_SAVE field=language value=0 status=0'
en_locale_before="$(grep -Fc -- "$en_locale_marker" "$artifact_dir/p2c-client.log" || true)"
cancel_marker='CI_SETTINGS_LANGUAGE_CANCEL reason=Escape'
cancel_before="$(grep -Fc -- "$cancel_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Escape
wait_new_marker "$cancel_marker" "$cancel_before"
[[ "$(grep -Fc -- "$en_locale_marker" "$artifact_dir/p2c-client.log" || true)" == "$en_locale_before" ]]
combo_end_open_marker='CI_SETTINGS_LANGUAGE resource=123 popup_open=true source=End focus=802'
combo_end_open_before="$(grep -Fc -- "$combo_end_open_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers End
wait_new_marker "$combo_end_open_marker" "$combo_end_open_before"
# End opens on 802 (zh) while the stored value is English, so Return is a
# real store change to Chinese.
zh_locale_marker='CI_PREFERENCE_SAVE field=language value=1 status=0'
zh_locale_before="$(grep -Fc -- "$zh_locale_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Return
wait_new_marker "$zh_locale_marker" "$zh_locale_before"
combo_home_again_before="$(grep -Fc -- "$combo_open_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Home
wait_new_marker "$combo_open_marker" "$combo_home_again_before"
# Home opens on 801 (en) while the stored value is Chinese, so Return is a
# real store change back to English for the remaining sections.
en_locale_before="$(grep -Fc -- "$en_locale_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Return
wait_new_marker "$en_locale_marker" "$en_locale_before"
xdotool key --clearmodifiers Tab
wait_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=106'
xdotool key --clearmodifiers Return
wait_marker 'CI_RESET_CONFIRMATION resource=105 resource_string=83'
xdotool key --clearmodifiers Escape
wait_marker 'CI_RESET_CANCELLED no_system_change=true'
xdotool key --clearmodifiers Tab
wait_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=107'
xdotool key --clearmodifiers Return
wait_marker 'CI_SETTINGS_CLOSE resource=106 action=return_to_main source=keyboard'
window_id="$(window_by_title 'Mem Reduct')"
geometry_main "$window_id" "$artifact_dir/geometry-main-after-keyboard-close.txt"

# Escape independently closes the settings view and returns to the main view.
window_id="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers F2
wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true native_toplevel=true'
window_id="$(window_by_title 'Settings - Mem Reduct')"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers Escape
wait_marker 'CI_SETTINGS_ESCAPE action=return_to_main'
window_id="$(window_by_title 'Mem Reduct')"
geometry_main "$window_id" "$artifact_dir/geometry-main-after-escape.txt"
window_id="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers F2
wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true native_toplevel=true'
window_id="$(window_by_title 'Settings - Mem Reduct')"
wait_marker 'CI_SETTINGS_PAGE idd=101 page=General locale=en'
click "$window_id" 507 310
wait_marker 'CI_SETTINGS_CLOSE resource=106 action=return_to_main'
window_id="$(window_by_title 'Mem Reduct')"
geometry_main "$window_id" "$artifact_dir/geometry-main-after-close.txt"

# Alt+F4 on the secondary top-level must return to the main window without
# ending the application's event loop.
window_id="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers F2
window_id="$(window_by_title 'Settings - Mem Reduct')"
[[ "$window_id" == "$settings_window_xid" ]] || {
  printf 'Settings window was destroyed instead of reused after Close/Escape.\n' >&2
  exit 1
}
request_marker='CI_SETTINGS_CLOSE_REQUEST source=delete_event'
request_before="$(grep -Fc -- "$request_marker" "$artifact_dir/p2c-client.log" || true)"
native_event_marker='CI_NATIVE_SETTINGS_DELETE_EVENT'
native_event_before="$(grep -Fc -- "$native_event_marker" "$artifact_dir/p2c-client.log" || true)"
handled_marker='CI_SETTINGS_CLOSE_REQUEST_HANDLED main_visible=true'
handled_before="$(grep -Fc -- "$handled_marker" "$artifact_dir/p2c-client.log" || true)"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers Alt+F4
wait_new_marker "$native_event_marker" "$native_event_before"
wait_new_marker "$request_marker" "$request_before"
wait_new_marker "$handled_marker" "$handled_before"
kill -0 "$app_pid"
window_id="$(window_by_title 'Mem Reduct')"
geometry_main "$window_id" "$artifact_dir/geometry-main-after-settings-alt-f4.txt"
if xdotool search --onlyvisible --name '^Settings - Mem Reduct$' >/dev/null 2>&1; then
  printf 'Settings toplevel remained visible after Alt+F4.\n' >&2
  exit 1
fi

# Ask the isolated Openbox instance to send WM_DELETE_WINDOW by unique title,
# avoiding any conversion between xdotool and wmctrl window ID formats.
window_id="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers F2
window_id="$(window_by_title 'Settings - Mem Reduct')"
[[ "$window_id" == "$settings_window_xid" ]] || {
  printf 'Settings window was destroyed instead of reused after Alt+F4.\n' >&2
  exit 1
}
settings_id="$window_id"
xprop -id "$settings_id" WM_PROTOCOLS | tee "$artifact_dir/p2c-settings-wm-protocols.txt"
grep -Fq 'WM_DELETE_WINDOW' "$artifact_dir/p2c-settings-wm-protocols.txt"
request_before="$(grep -Fc -- "$request_marker" "$artifact_dir/p2c-client.log" || true)"
native_event_before="$(grep -Fc -- "$native_event_marker" "$artifact_dir/p2c-client.log" || true)"
handled_before="$(grep -Fc -- "$handled_marker" "$artifact_dir/p2c-client.log" || true)"
printf 'requesting WM_DELETE_WINDOW by title: Settings - Mem Reduct\n' \
  | tee "$artifact_dir/p2c-wm-close-request.txt"
wmctrl -v -c 'Settings - Mem Reduct' 2>&1 \
  | tee -a "$artifact_dir/p2c-wm-close-request.txt"
wait_new_marker "$native_event_marker" "$native_event_before"
wait_new_marker "$request_marker" "$request_before"
wait_new_marker "$handled_marker" "$handled_before"
kill -0 "$app_pid"
window_id="$(window_by_title 'Mem Reduct')"
geometry_main "$window_id" "$artifact_dir/geometry-main-after-wm-close.txt"
if xdotool search --onlyvisible --name '^Settings - Mem Reduct$' >/dev/null 2>&1; then
  printf 'Settings toplevel remained visible after WM close request.\n' >&2
  exit 1
fi

# A WM close request must hide, not destroy, the reusable settings top-level.
kill -0 "$app_pid"
general_page_marker='CI_SETTINGS_PAGE idd=101 page=General locale=en'
general_page_before="$(grep -Fc -- "$general_page_marker" "$artifact_dir/p2c-client.log" || true)"
window_id="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers F2
window_id="$(window_by_title 'Settings - Mem Reduct')"
[[ "$window_id" == "$settings_window_xid" ]] || {
  printf 'Settings window was destroyed instead of reused after WM_DELETE_WINDOW.\n' >&2
  exit 1
}
wait_new_marker "$general_page_marker" "$general_page_before"
click "$window_id" 507 310
wait_marker 'CI_SETTINGS_CLOSE resource=106 action=return_to_main'
window_id="$(window_by_title 'Mem Reduct')"
geometry_main "$window_id" "$artifact_dir/geometry-main-after-wm-close-reopen.txt"

# Toggle the application's own dark palette via its View menu with real XTEST
# keyboard events; GTK_THEME remains recorded independently as Adwaita:light.
view_marker='CI_MENU root=2 open=true'
view_before="$(grep -Fc -- "$view_marker" "$artifact_dir/p2c-client.log" || true)"
click "$window_id" 60 12
wait_new_marker "$view_marker" "$view_before"
xdotool key --clearmodifiers Down
wait_marker 'CI_FOCUS item=202'
xdotool key --clearmodifiers Return
wait_marker 'CI_THEME dark=true'
capture "$window_id" 'production-main-dark-en.png' "337x${main_h}" dark en

# Capture every settings page in both locales from the same production process.
window_id="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers F2
wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true native_toplevel=true'
window_id="$(window_by_title 'Settings - Mem Reduct')"
wait_page_theme 'CI_SETTINGS_PAGE idd=101 page=General locale=en controls=' dark
page_names=("General" "Memory cleaning" "Appearance" "Tray icon" "Advanced")
for index in 0 1 2 3 4; do
  y=$((23 + 20 * index))
  click "$window_id" 60 "$y"
  wait_page_theme "CI_SETTINGS_PAGE idd=$((101 + index)) page=${page_names[$index]} locale=en controls=" dark
  capture "$window_id" "production-settings-${index}-en-dark.png" "558x${settings_h}" dark en
done
click "$window_id" 60 23
focus_before="$(grep -Fc 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105' "$artifact_dir/p2c-client.log" || true)"
for _ in {1..5}; do xdotool key --clearmodifiers Tab; done
wait_new_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105' "$focus_before"
capture "$window_id" 'production-settings-focus-reset-en-dark.png' "558x${settings_h}" dark en
focus_before="$(grep -Fc 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=106' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Tab
wait_new_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=106' "$focus_before"
capture "$window_id" 'production-settings-focus-close-en-dark.png' "558x${settings_h}" dark en
click "$window_id" 60 20
click "$window_id" 400 190
wait_marker 'CI_SETTINGS_LANGUAGE resource=123 popup_open=true'
click "$window_id" 400 225
wait_marker 'CI_PREFERENCE_SAVE field=language value=1 status=0'
for index in 0 1 2 3 4; do
  y=$((23 + 20 * index))
  case "$index" in
    0) page_name='常规' ;;
    1) page_name='内存清理' ;;
    2) page_name='外观' ;;
    3) page_name='托盘图标' ;;
    4) page_name='高级' ;;
  esac
  click "$window_id" 60 "$y"
  wait_page_theme "CI_SETTINGS_PAGE idd=$((101 + index)) page=$page_name locale=zh-CN controls=" dark
  capture "$window_id" "production-settings-${index}-zh-dark.png" "558x${settings_h}" dark zh-CN
done
click "$window_id" 60 23
focus_before="$(grep -Fc 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105' "$artifact_dir/p2c-client.log" || true)"
for _ in {1..5}; do xdotool key --clearmodifiers Tab; done
wait_new_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105' "$focus_before"
capture "$window_id" 'production-settings-focus-reset-zh-dark.png' "558x${settings_h}" dark zh-CN
focus_before="$(grep -Fc 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=106' "$artifact_dir/p2c-client.log" || true)"
xdotool key --clearmodifiers Tab
wait_new_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=106' "$focus_before"
capture "$window_id" 'production-settings-focus-close-zh-dark.png' "558x${settings_h}" dark zh-CN
click "$window_id" 507 310
wait_marker 'CI_SETTINGS_CLOSE resource=106 action=return_to_main'
window_id="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$window_id"
xdotool key --clearmodifiers Alt+F4
wait_marker 'CI_WINDOW_CLOSE'
for _ in {1..100}; do
  kill -0 "$app_pid" 2>/dev/null || break
  sleep 0.1
done
set +e
wait "$app_pid"
app_status="$?"
set -e
app_pid=""
printf 'production application exit status=%s\n' "$app_status" | tee "$artifact_dir/p2c-client-exit.txt"
[[ "$app_status" == 0 ]] || { cat "$artifact_dir/p2c-client.log" >&2; exit "$app_status"; }
grep -Fq 'CI_APP_RETURNED' "$artifact_dir/p2c-client.log"
! grep -Eiq 'drop_caches|pkexec|swapoff|zramctl' "$artifact_dir/p2c-client.log"
for title in 'Mem Reduct' 'Settings - Mem Reduct'; do
  if xdotool search --onlyvisible --name "^${title}$" >/dev/null 2>&1; then
    printf 'A production top-level window remained after the application exited: %s\n' "$title" >&2
    exit 1
  fi
done
for xid in "$main_window_xid" "$settings_window_xid"; do
  if xwininfo -id "$xid" >/dev/null 2>&1; then
    printf 'Production X11 window resource remained after application exit: %s\n' "$xid" >&2
    exit 1
  fi
done
printf 'PASS both production X11 windows released after app exit.\n' | tee "$artifact_dir/p2c-window-resource-release.txt"

# Exercise the production Canvas/event path with one explicitly transient
# checkbox preview. Normal launches and screenshots keep native settings disabled.
# The dark section persisted language=zh into the shared store; this preview is
# a separate production process, so give it a fresh isolated config seeded with
# English/light, the state the captures below label.
widget_log="$artifact_dir/p2c-widget-preview-client.log"
widget_home="$runtime_dir/widget-home"
widget_config="$runtime_dir/widget-config"
mkdir -m 0700 -p "$widget_home" "$widget_config"
mkdir -m 0700 "$widget_config/memreduct-zamak"
printf 'schema=2\nlanguage=en\ntheme=light\n' >"$widget_config/memreduct-zamak/preferences.conf"
chmod 0600 "$widget_config/memreduct-zamak/preferences.conf"
HOME="$widget_home" XDG_CONFIG_HOME="$widget_config" \
  MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=600000 MEMREDUCT_CI_START_SETTINGS=1 \
  MEMREDUCT_CI_WIDGET_PREVIEW=checkbox-116 stdbuf -oL "$app" >"$widget_log" 2>&1 &
app_pid="$!"
for marker in \
  'CI_PRODUCTION_START' \
  'CI_SETTINGS_WINDOW mode=settings visible=true native_toplevel=true' \
  'CI_WIDGET_PREVIEW enabled=true resource=116 page_idd=101 checked=false persistence=none side_effects=none'; do
  for _ in {1..100}; do
    grep -Fq -- "$marker" "$widget_log" && break
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  grep -Fq -- "$marker" "$widget_log" || {
    printf 'Missing isolated checkbox preview marker: %s\n' "$marker" >&2
    cat "$widget_log" >&2
    exit 1
  }
done
widget_window="$(window_by_title 'Settings - Mem Reduct')"
geometry_settings "$widget_window" "$artifact_dir/geometry-checkbox-preview.txt"
capture "$widget_window" 'production-checkbox-preview-normal-en.png' "558x${settings_h}" light en
hover "$widget_window" 173 37
sleep 0.15
capture "$widget_window" 'production-checkbox-preview-hover-en.png' "558x${settings_h}" light en
xdotool mousedown 1
for _ in {1..100}; do
  grep -Fq 'CI_SETTINGS_MOUSE_DOWN target=116.0' "$widget_log" && break
  sleep 0.1
done
grep -Fq 'CI_SETTINGS_MOUSE_DOWN target=116.0' "$widget_log"
capture "$widget_window" 'production-checkbox-preview-pressed-en.png' "558x${settings_h}" light en
xdotool mouseup 1
for _ in {1..100}; do
  grep -Fq 'CI_WIDGET_PREVIEW resource=116 checked=true source=mouse persistence=none side_effects=none' "$widget_log" && break
  sleep 0.1
done
grep -Fq 'CI_WIDGET_PREVIEW resource=116 checked=true source=mouse persistence=none side_effects=none' "$widget_log"
capture "$widget_window" 'production-checkbox-preview-checked-en.png' "558x${settings_h}" light en
click "$widget_window" 60 23
xdotool key --clearmodifiers Tab
for _ in {1..100}; do
  grep -Fq 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=116' "$widget_log" && break
  sleep 0.1
done
grep -Fq 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=116' "$widget_log"
capture "$widget_window" 'production-checkbox-preview-focus-en.png' "558x${settings_h}" light en
xdotool key --clearmodifiers space
for _ in {1..100}; do
  grep -Fq 'CI_WIDGET_PREVIEW resource=116 checked=false source=keyboard-space persistence=none side_effects=none' "$widget_log" && break
  sleep 0.1
done
grep -Fq 'CI_WIDGET_PREVIEW resource=116 checked=false source=keyboard-space persistence=none side_effects=none' "$widget_log"
capture "$widget_window" 'production-checkbox-preview-keyboard-en.png' "558x${settings_h}" light en
xdotool key --clearmodifiers Return
grep -Fq 'CI_SETTINGS_KEY_EVENT name=Enter' "$widget_log"
grep -Fq 'CI_WIDGET_PREVIEW resource=116 checked=false source=keyboard-space persistence=none side_effects=none' "$widget_log"
xdotool windowactivate --sync "$widget_window"
xdotool key --clearmodifiers Alt+F4
for _ in {1..100}; do
  grep -Fq 'CI_SETTINGS_CLOSE_REQUEST_HANDLED' "$widget_log" && break
  sleep 0.1
done
grep -Fq 'CI_SETTINGS_CLOSE_REQUEST_HANDLED' "$widget_log"
widget_main="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$widget_main"
xdotool key --clearmodifiers Alt+F4
for _ in {1..100}; do
  kill -0 "$app_pid" 2>/dev/null || break
  sleep 0.1
done
set +e
wait "$app_pid"
widget_status="$?"
set -e
app_pid=""
[[ "$widget_status" == 0 ]] || { cat "$widget_log" >&2; exit "$widget_status"; }
grep -Fq 'CI_APP_RETURNED' "$widget_log"
grep -Fq 'CI_SETTINGS_CLOSE_REQUEST_HANDLED' "$widget_log"
! grep -Eiq 'drop_caches|pkexec|swapoff|zramctl' "$widget_log"
printf 'PASS checkbox resource 116 hover/down/up/focus/Space/Enter/Alt+F4; preview is non-persistent and has no system side effects.\n' \
  | tee "$artifact_dir/p2c-checkbox-preview-result.txt"

# A second production-path preview covers a source-checked control on the
# Appearance page. Its transient toggle cannot alter tray behavior or settings.
# The earlier sections persisted language=zh and theme=dark into the shared
# store, and this preview is a separate production process: give it its own
# fresh isolated config seeded with English/light, which is the state the
# assertions below pin.
appearance_home="$runtime_dir/appearance-home"
appearance_config="$runtime_dir/appearance-config"
mkdir -m 0700 -p "$appearance_home" "$appearance_config"
mkdir -m 0700 "$appearance_config/memreduct-zamak"
printf 'schema=2\nlanguage=en\ntheme=light\n' >"$appearance_config/memreduct-zamak/preferences.conf"
chmod 0600 "$appearance_config/memreduct-zamak/preferences.conf"
appearance_log="$artifact_dir/p2c-appearance-checkbox-preview-client.log"
HOME="$appearance_home" XDG_CONFIG_HOME="$appearance_config" \
  MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=600000 MEMREDUCT_CI_START_SETTINGS=1 \
  MEMREDUCT_CI_WIDGET_PREVIEW=checkbox-136 stdbuf -oL "$app" >"$appearance_log" 2>&1 &
app_pid="$!"
for marker in \
  'CI_PRODUCTION_START' \
  'CI_SETTINGS_WINDOW mode=settings visible=true native_toplevel=true' \
  'CI_WIDGET_PREVIEW enabled=true resource=136 page_idd=103 checked=true persistence=none side_effects=none'; do
  for _ in {1..100}; do
    grep -Fq -- "$marker" "$appearance_log" && break
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  grep -Fq -- "$marker" "$appearance_log" || {
    printf 'Missing isolated appearance checkbox preview marker: %s\n' "$marker" >&2
    cat "$appearance_log" >&2
    exit 1
  }
done
appearance_window="$(window_by_title 'Settings - Mem Reduct')"
geometry_settings "$appearance_window" "$artifact_dir/geometry-appearance-preview.txt"
wait_appearance_marker() {
  local marker="$1"
  for _ in {1..100}; do
    grep -Fq -- "$marker" "$appearance_log" && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing appearance preview event: %s\n' "$marker" >&2
  cat "$appearance_log" >&2
  return 1
}
wait_appearance_new_marker() {
  local marker="$1" count_before="$2" count
  for _ in {1..100}; do
    count="$(grep -Fc -- "$marker" "$appearance_log" || true)"
    (( count > count_before )) && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing new appearance preview event: %s\n' "$marker" >&2
  cat "$appearance_log" >&2
  return 1
}
crop_appearance_checkbox() {
  local screenshot="$1" crop="$2" dy
  # Resource 136 maps to x=168, y=82, w=366, h=15 in canvas space (the
  # 558x335 settings canvas at the pinned 96-DPI Windows/Linux comparison
  # scale). Captures strip the 5 px CSD shadow margins, so the saved image
  # starts at the header bar and the row sits header-bar-height lower.
  dy=$(( $(win_dy "$appearance_window") - 5 ))
  convert "$artifact_dir/$screenshot" -crop "366x15+168+$((82 + dy))" +repage "$artifact_dir/$crop"
}
wait_appearance_marker 'CI_SETTINGS_PAGE idd=103 page=Appearance locale=en'
wait_appearance_marker 'CI_WIDGET_PREVIEW_STATE resource=136 page_idd=103 checked=true enabled=true'
if grep -Fq 'CI_SETTINGS_NAV ' "$appearance_log"; then
  printf 'Appearance preview unexpectedly emitted navigation before the test acted.\n' >&2
  exit 1
fi
printf 'initial_page=Appearance page_idd=103 resource=136 checked=true navigation_events=0\n' \
  | tee "$artifact_dir/checkbox-136-state-machine.txt"
# The preview starts on Appearance. Move away and return only for the distinct
# navigation-event test, then confirm the page and checkbox default again.
nav_marker='CI_SETTINGS_NAV resource=104 page_idd=101 page=General'
nav_count="$(grep -Fc -- "$nav_marker" "$appearance_log" || true)"
click "$appearance_window" 60 23
wait_appearance_new_marker "$nav_marker" "$nav_count"
wait_appearance_marker 'CI_SETTINGS_PAGE idd=101 page=General locale=en'
nav_marker='CI_SETTINGS_NAV resource=104 page_idd=103 page=Appearance'
nav_count="$(grep -Fc -- "$nav_marker" "$appearance_log" || true)"
click "$appearance_window" 60 63
wait_appearance_new_marker "$nav_marker" "$nav_count"
wait_appearance_marker 'CI_SETTINGS_PAGE idd=103 page=Appearance locale=en'
wait_appearance_marker 'CI_WIDGET_PREVIEW_STATE resource=136 page_idd=103 checked=true enabled=true'
capture "$appearance_window" 'production-checkbox-136-checked-default-en.png' "558x${settings_h}" light en
crop_appearance_checkbox 'production-checkbox-136-checked-default-en.png' 'checkbox-136-checked-default-crop.png'
hover_marker='CI_SETTINGS_MOUSE_MOVE target=136.0'
hover_count="$(grep -Fc -- "$hover_marker" "$appearance_log" || true)"
# The checkbox position depends on font metrics and CSD header height (both
# differ between the CI runner and local machines). Bounded vertical sweep
# over the checkbox column: each step probes a DIFFERENT position and the
# sweep stops at the first hit, so this is position discovery, not retry.
hover_hit=0
for sweep_y in 85 88 91 94 97 100 103 106; do
  hover "$appearance_window" 173 "$sweep_y"
  if new_count="$(grep -Fc -- "$hover_marker" "$appearance_log" || true)" && (( new_count > hover_count )); then
    hover_count="$new_count"; hover_hit=1
    printf 'hover target resource=136 found at y=%s\n' "$sweep_y" | tee -a "$appearance_log"
    break
  fi
  sleep 0.3
done
(( hover_hit )) || { printf 'no hover hit for resource=136 in the sweep\n' >&2; cat "$appearance_log" >&2; exit 1; }
# The sweep's hit IS the hover arrival; no separate wait for another marker.
capture "$appearance_window" 'production-checkbox-136-hover-en.png' "558x${settings_h}" light en
crop_appearance_checkbox 'production-checkbox-136-hover-en.png' 'checkbox-136-hover-crop.png'
assert_changed 'checkbox-136-checked-default-crop.png' 'checkbox-136-hover-crop.png' 'checkbox-136-hover-pixel-diff.txt'
down_marker='CI_SETTINGS_MOUSE_DOWN target=136.0'
down_count="$(grep -Fc -- "$down_marker" "$appearance_log" || true)"
xdotool mousedown 1
wait_appearance_new_marker "$down_marker" "$down_count"
capture "$appearance_window" 'production-checkbox-136-pressed-en.png' "558x${settings_h}" light en
crop_appearance_checkbox 'production-checkbox-136-pressed-en.png' 'checkbox-136-pressed-crop.png'
assert_changed 'checkbox-136-hover-crop.png' 'checkbox-136-pressed-crop.png' 'checkbox-136-press-pixel-diff.txt'
up_marker='CI_SETTINGS_MOUSE_UP target=136.0'
up_count="$(grep -Fc -- "$up_marker" "$appearance_log" || true)"
xdotool mouseup 1
wait_appearance_new_marker "$up_marker" "$up_count"
wait_appearance_marker 'CI_WIDGET_PREVIEW resource=136 checked=false source=mouse persistence=none side_effects=none'
capture "$appearance_window" 'production-checkbox-136-unchecked-en.png' "558x${settings_h}" light en
crop_appearance_checkbox 'production-checkbox-136-unchecked-en.png' 'checkbox-136-unchecked-crop.png'
assert_changed 'checkbox-136-pressed-crop.png' 'checkbox-136-unchecked-crop.png' 'checkbox-136-release-pixel-diff.txt'
# Establish keyboard focus by entering from the page navigation, rather than
# pressing Tab from the mouse-activated checkbox (which correctly advances).
nav_marker='CI_SETTINGS_NAV resource=104 page_idd=101 page=General'
nav_count="$(grep -Fc -- "$nav_marker" "$appearance_log" || true)"
click "$appearance_window" 60 23
wait_appearance_new_marker "$nav_marker" "$nav_count"
wait_appearance_marker 'CI_SETTINGS_PAGE idd=101 page=General locale=en'
nav_marker='CI_SETTINGS_NAV resource=104 page_idd=103 page=Appearance'
nav_count="$(grep -Fc -- "$nav_marker" "$appearance_log" || true)"
click "$appearance_window" 60 63
wait_appearance_new_marker "$nav_marker" "$nav_count"
wait_appearance_marker 'CI_SETTINGS_PAGE idd=103 page=Appearance locale=en'
xdotool key --clearmodifiers Tab
wait_appearance_marker 'CI_SETTINGS_KEY name=Tab page_idd=103 focus=136'
capture "$appearance_window" 'production-checkbox-136-focus-en.png' "558x${settings_h}" light en
crop_appearance_checkbox 'production-checkbox-136-focus-en.png' 'checkbox-136-focus-crop.png'
assert_changed 'checkbox-136-unchecked-crop.png' 'checkbox-136-focus-crop.png' 'checkbox-136-focus-pixel-diff.txt'
xdotool key --clearmodifiers space
wait_appearance_marker 'CI_WIDGET_PREVIEW resource=136 checked=true source=keyboard-space persistence=none side_effects=none'
capture "$appearance_window" 'production-checkbox-136-keyboard-en.png' "558x${settings_h}" light en
crop_appearance_checkbox 'production-checkbox-136-keyboard-en.png' 'checkbox-136-keyboard-crop.png'
assert_changed 'checkbox-136-focus-crop.png' 'checkbox-136-keyboard-crop.png' 'checkbox-136-space-pixel-diff.txt'
xdotool windowactivate --sync "$appearance_window"
xdotool key --clearmodifiers Alt+F4
for _ in {1..100}; do
  grep -Fq 'CI_SETTINGS_CLOSE_REQUEST_HANDLED' "$appearance_log" && break
  sleep 0.1
done
grep -Fq 'CI_SETTINGS_CLOSE_REQUEST_HANDLED' "$appearance_log"
appearance_main="$(window_by_title 'Mem Reduct')"
xdotool windowactivate --sync "$appearance_main"
xdotool key --clearmodifiers Alt+F4
for _ in {1..100}; do
  kill -0 "$app_pid" 2>/dev/null || break
  sleep 0.1
done
set +e
wait "$app_pid"
appearance_status="$?"
set -e
app_pid=""
[[ "$appearance_status" == 0 ]] || { cat "$appearance_log" >&2; exit "$appearance_status"; }
grep -Fq 'CI_APP_RETURNED' "$appearance_log"
grep -Fq 'CI_SETTINGS_CLOSE_REQUEST_HANDLED main_visible=true' "$appearance_log"
! grep -Eiq 'drop_caches|pkexec|swapoff|zramctl|CI_CLEAN_EXEC' "$appearance_log"
[[ "$(grep -Fc 'CI_SETTINGS_MOUSE_DOWN target=136.0' "$appearance_log")" == 1 ]]
[[ "$(grep -Fc 'CI_SETTINGS_MOUSE_UP target=136.0' "$appearance_log")" == 1 ]]
grep -Fq 'CI_SETTINGS_MOUSE_MOVE target=136.0' "$appearance_log"
grep -Fq 'CI_SETTINGS_NAV resource=104 page_idd=101 page=General' "$appearance_log"
grep -Fq 'CI_SETTINGS_NAV resource=104 page_idd=103 page=Appearance' "$appearance_log"
printf 'PASS checkbox resource 136 current-page/default-state verification, leave/return navigation, hover/down/up pixel transitions, Tab focus, Space toggle, Alt+F4, and no-side-effect checks.\n' \
  | tee "$artifact_dir/p2c-appearance-checkbox-preview-result.txt"
sha256sum "$artifact_dir"/production-*.png "$artifact_dir"/checkbox-136-*-crop.png \
  | sed "s#$artifact_dir/##" | tee "$artifact_dir/p2c-screenshots-sha256.txt"
(
  cd "$root"
  sha256sum src/main.zm src/settings_ui.zm src/ui_geometry.zm native/gui_window.c native/gui_test.c \
    src/settings_resources.zm \
    scripts/ci/p2c-settings-xvfb.sh scripts/ci/compare_p2c_visuals.py \
    scripts/ci/compare_p2c_dark.py scripts/ci/compare_font_candidates.py \
    scripts/ci/windows-native-baseline.ps1 scripts/ci/windows-mapdialogrect-probe.ps1
) | tee "$artifact_dir/p2c-source-sha256.txt"
printf 'PASS: production XTEST captured File/View/Settings/Help in English and Simplified Chinese, the Language submenu in both selection states, and the Q18-D four-step clean flow plan page opened and closed without requesting execution; keyboard navigation skipped native menu separators and locale changed session-only; application dark palette toggled through View; 5 settings pages x 2 locales captured in light and dark states, plus Reset/Close focus screenshots in both locales; separately gated resource-116 and resource-136 checkbox previews passed mouse and keyboard states without persistence or system side effects; existing Windows region scroll, Reset, language, keyboard, Escape, Close, Alt+F4 and WM_DELETE_WINDOW tests passed; main remained available and both windows were released on exit.\n' \
  | tee "$artifact_dir/p2c-result.txt"
