#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# R10-FINAL product-interaction lane (Xvfb + Openbox, CI binary).
#
# Covers the R10-C/R10-D/R10-F product surface that the older lanes do not:
#   - main window startup + live memory refresh (>=2 CI_MEMORY samples);
#   - tray start/update markers, tier thresholds, and the 60-slot history ring
#     growing across samples (menu actions are covered hermetically by
#     tests/test_tray_bridge.py; Xvfb has no StatusNotifier host);
#   - settings -> Advanced: the five auto-rule controls (160-164) cycle and
#     persist through the C setters, both by mouse and by keyboard (Tab/Space);
#   - the preferences file is the canonical schema=2 sparse form;
#   - close settings, normal main-window exit (Alt+F4 -> WM_DELETE_WINDOW),
#     restart with the same config, and verify all five values are restored
#     (the first click after restart advances from the stored value);
#   - an out-of-range stored field falls back to its default without
#     rejecting the valid sibling fields;
#   - no auto-mode run occurs while auto mode is off (default);
#   - no leftover app/Xvfb/Openbox processes after the lane.
#
# This is an Xvfb lane. It does NOT claim Hyprland/Wayland real-desktop
# acceptance; that remains an R11 real-machine step.
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="$(printenv ARTIFACT_DIR || true)"
tmp_root="$(printenv RUNNER_TEMP || printf /tmp)"
if [[ -z "$artifact_dir" ]]; then
  artifact_dir="$(mktemp -d "$tmp_root/memreduct-r10-final-artifacts.XXXXXX")"
else
  mkdir -p "$artifact_dir"
fi
: >"$artifact_dir/r10-final-assertions.txt"

for cmd in Xvfb openbox xdotool xwininfo xprop xdpyinfo xrdb import identify sha256sum stat grep awk sed; do
  command -v "$cmd" >/dev/null || { printf 'Missing R10-FINAL Xvfb command: %s\n' "$cmd" >&2; exit 2; }
done
[[ "$(id -u)" != 0 ]] || { printf 'R10-FINAL Xvfb lane must run unprivileged.\n' >&2; exit 2; }

app="${1:-}"
if [[ -z "$app" ]]; then
  build_log="$artifact_dir/zam-build.log"
  bash "$root/scripts/zam-build.sh" "$root" 2>&1 | tee "$build_log"
  app_rel="$(sed -n 's/^OUTPUT //p' "$build_log" | tail -n 1)"
  [[ -n "$app_rel" && -x "$app_rel" ]] || { printf 'zam build produced no OUTPUT executable.\n' >&2; exit 2; }
  app="$(readlink -f "$app_rel")"
fi
[[ -x "$app" ]] || { printf 'App executable missing: %s\n' "$app" >&2; exit 2; }

runtime_dir="$(mktemp -d "$tmp_root/memreduct-r10-final.XXXXXX")"
chmod 0700 "$runtime_dir"
xvfb_pid=""; wm_pid=""; app_pid=""; log="$runtime_dir/client.log"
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
  3>"$display_file" >"$artifact_dir/r10-final-xvfb.log" 2>&1 &
xvfb_pid="$!"
for _ in {1..100}; do
  [[ -s "$display_file" ]] && break
  kill -0 "$xvfb_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -s "$display_file" ]] || { cat "$artifact_dir/r10-final-xvfb.log" >&2; exit 1; }
display_number="$(<"$display_file")"
export DISPLAY=":$display_number"
unset WAYLAND_DISPLAY WAYLAND_SOCKET
export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
export GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir"
xdpyinfo -queryExtensions | grep -Eq '(^|[[:space:]])XTEST([[:space:]]|$)' || { printf 'Xvfb lacks XTEST.\n' >&2; exit 2; }
printf 'Xft.dpi: 96\nXft.antialias: 1\nXft.hinting: 1\n' | xrdb -merge

openbox --sm-disable >"$artifact_dir/r10-final-openbox.log" 2>&1 &
wm_pid="$!"
wm_ready=false
for _ in {1..50}; do
  if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'; then
    wm_ready=true; break
  fi
  kill -0 "$wm_pid" 2>/dev/null || break
  sleep 0.1
done
[[ "$wm_ready" == true ]] || { cat "$artifact_dir/r10-final-openbox.log" >&2; exit 1; }

ok() {
  printf 'ok %s\n' "$*" | tee -a "$artifact_dir/r10-final-assertions.txt"
}
fail() {
  printf 'FAIL: %s\n' "$*" >&2
  if [[ -f "$log" ]]; then
    cp "$log" "$artifact_dir/r10-final-failure.log" 2>/dev/null || true
    tail -60 "$log" >&2 || true
  fi
  exit 1
}

window_by_title() {
  local title="$1" result=""
  for _ in {1..120}; do
    result="$(xdotool search --onlyvisible --name "^${title}$" 2>/dev/null | head -n 1 || true)"
    [[ -n "$result" ]] && { printf '%s' "$result"; return 0; }
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'No viewable window titled %s\n' "$title" >&2
  return 1
}

marker_count() {
  grep -Fc -- "$1" "$log" || true
}

wait_marker() {
  local marker="$1"
  for _ in {1..150}; do
    grep -Fq -- "$marker" "$log" && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  fail "missing marker: $marker"
}

wait_new_marker() {
  local marker="$1" before="$2" count
  for _ in {1..150}; do
    count="$(marker_count "$marker")"
    (( count > before )) && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  fail "missing new marker: $marker (had $before occurrences)"
}

wait_marker_count() {
  local marker="$1" want="$2" count
  for _ in {1..150}; do
    count="$(marker_count "$marker")"
    (( count >= want )) && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  fail "marker $marker reached only $count occurrences (wanted $want)"
}

start_app() {
  local config_home="$1" home_dir="$2"
  : >"$log"
  export HOME="$home_dir" XDG_CONFIG_HOME="$config_home"
  MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=120000 stdbuf -oL "$app" >"$log" 2>&1 &
  app_pid="$!"
  wait_marker 'CI_PRODUCTION_START'
  wait_marker_count 'CI_MEMORY ' 2
  main_id="$(window_by_title 'Mem Reduct')"
  local main_width main_height
  main_width="$(xwininfo -id "$main_id" | sed -n 's/^  Width: \([0-9][0-9]*\)$/\1/p')"
  main_height="$(xwininfo -id "$main_id" | sed -n 's/^  Height: \([0-9][0-9]*\)$/\1/p')"
  [[ "$main_width" == 347 && "$main_height" == 425 ]] || fail "main toplevel is ${main_width}x${main_height}, expected 347x425 (337x369 canvas + 46 header + 10 CSD shadow)"
  xdotool windowfocus --sync "$main_id"
  sleep 0.2
}

settings_bar_offset=0
settings_canvas_x=5
open_settings() {
  xdotool key --clearmodifiers F2
  wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true'
  settings_id="$(window_by_title 'Settings - Mem Reduct')"
  xdotool windowfocus --sync "$settings_id"
  sleep 0.2
  local toplevel_width toplevel_height
  toplevel_width="$(xwininfo -id "$settings_id" | sed -n 's/^  Width: \([0-9][0-9]*\)$/\1/p')"
  toplevel_height="$(xwininfo -id "$settings_id" | sed -n 's/^  Height: \([0-9][0-9]*\)$/\1/p')"
  [[ "$toplevel_width" == 568 && "$toplevel_height" == 391 ]] || fail "settings toplevel is ${toplevel_width}x${toplevel_height}, expected 568x391 (558x335 canvas + 46 header + 10 CSD shadow)"
  settings_bar_offset="$((toplevel_height - 335 - 5))"
  [[ "$settings_bar_offset" == 51 ]] || fail "settings canvas Y offset is $settings_bar_offset, expected 51 (46 header + 5 CSD shadow)"
  wait_marker 'CI_SETTINGS_PAGE idd=101'
}

# All settings pointer coordinates below are client-canvas coordinates; xdotool
# --window is toplevel-relative, so add the 5 px CSD shadow margin and the
# measured 46 px header bar.
settings_click_canvas() {
  local x="$1" y="$2"
  xdotool mousemove --sync --window "$settings_id" "$(( x + settings_canvas_x ))" "$(( y + settings_bar_offset ))"
  sleep 0.08
  xdotool click 1
  sleep 0.25
}

open_advanced_page() {
  # Nav row 4 center: canvas (50, 100).
  settings_click_canvas 50 100
  wait_marker 'CI_SETTINGS_PAGE idd=105'
}

settings_click_control() {
  local x="$1" y="$2"
  settings_click_canvas "$x" "$y"
}

close_settings_escape() {
  xdotool key --clearmodifiers Escape
  for _ in {1..100}; do
    if ! xdotool search --onlyvisible --name '^Settings - Mem Reduct$' >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.1
  done
  fail "settings window did not close on Escape"
}

close_app_normally() {
  local pid="$app_pid" status=0
  xdotool windowactivate --sync "$main_id" 2>/dev/null || true
  xdotool key --clearmodifiers Alt+F4
  for _ in {1..120}; do
    if ! kill -0 "$pid" 2>/dev/null; then break; fi
    sleep 0.1
  done
  if kill -0 "$pid" 2>/dev/null; then
    fail "application did not exit on Alt+F4 (WM_DELETE_WINDOW)"
  fi
  wait "$pid" 2>/dev/null || status="$?"
  app_pid=""
  [[ "$status" == 0 ]] || fail "application exited with status $status on normal close"
  ok "normal_exit status=0"
}

assert_no_auto_run() {
  if grep -Eq '^CI_AUTO_RUN ' "$log"; then
    fail "auto mode ran while disabled by default"
  fi
  ok "auto_mode_default_off no_CI_AUTO_RUN"
}

# ---------------------------------------------------------------------------
# Scenario 1 — startup, tray, auto-rule editing (mouse + keyboard), restart.
# ---------------------------------------------------------------------------
config_home="$runtime_dir/config-1"
home_dir="$runtime_dir/home-1"
mkdir -m 0700 "$config_home" "$home_dir"
config_dir="$config_home/memreduct-zamak"
config_file="$config_dir/preferences.conf"

start_app "$config_home" "$home_dir"
ok "main_window_started title=Mem Reduct"
ok "memory_refresh_samples>=2"

# Tray: probe/start marker, tier/ring update when the appindicator library is
# present. Xvfb has no StatusNotifier host, so menu actions are hermetic tests.
tray_start_line="$(grep -m1 '^CI_TRAY_START ' "$log" || true)"
[[ -n "$tray_start_line" ]] || fail "missing CI_TRAY_START marker"
tray_probe="$(sed -n 's/.*probe=\(-\{0,1\}[0-9][0-9]*\).*/\1/p' <<<"$tray_start_line")"
tray_started="$(sed -n 's/.*started=\(-\{0,1\}[0-9][0-9]*\).*/\1/p' <<<"$tray_start_line")"
if [[ "$tray_probe" == 1 ]]; then
  [[ "$tray_started" == 1 ]] || fail "tray probe=1 but started=$tray_started"
  wait_marker_count 'CI_TRAY_UPDATE ' 2
  tray_update="$(grep '^CI_TRAY_UPDATE ' "$log" | tail -n 1)"
  percent="$(sed -n 's/.*percent_hundredths=\([0-9][0-9]*\).*/\1/p' <<<"$tray_update")"
  tier="$(sed -n 's/.*tier=\([0-9][0-9]*\).*/\1/p' <<<"$tray_update")"
  applied="$(sed -n 's/.*applied=\(-\{0,1\}[0-9][0-9]*\).*/\1/p' <<<"$tray_update")"
  ring_len="$(sed -n 's/.*ring_len=\([0-9][0-9]*\).*/\1/p' <<<"$tray_update")"
  [[ "$applied" == 1 ]] || fail "tray update not applied: $tray_update"
  [[ -n "$percent" && -n "$tier" && -n "$ring_len" ]] || fail "malformed CI_TRAY_UPDATE: $tray_update"
  if (( percent < 7000 )); then expected_tier=0
  elif (( percent < 9000 )); then expected_tier=1
  else expected_tier=2; fi
  [[ "$tier" == "$expected_tier" ]] || fail "tray tier $tier != expected $expected_tier for percent $percent"
  (( ring_len >= 2 )) || fail "tray history ring did not grow (ring_len=$ring_len)"
  ok "tray_started probe=1 started=1"
  ok "tray_icon_tier percent_hundredths=$percent tier=$tier"
  ok "tray_history_ring ring_len=$ring_len capacity=60"
else
  [[ "$tray_started" == -1 ]] || fail "tray probe=$tray_probe but started=$tray_started"
  ok "tray_library_absent probe=$tray_probe started=$tray_started (environment)"
fi

open_settings
open_advanced_page
ok "settings_advanced_page idd=105"

# Mouse: click each control once; each click cycles to the next legal value.
settings_click_control 250 76
wait_marker 'CI_SETTINGS_TOGGLE resource=160 auto_hysteresis=15 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_hysteresis value=15 status=0'
settings_click_control 250 96
wait_marker 'CI_SETTINGS_TOGGLE resource=161 auto_interval_enable=1 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_interval_enable value=1 status=0'
settings_click_control 250 115
wait_marker 'CI_SETTINGS_TOGGLE resource=162 auto_interval_min=60 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_interval_min value=60 status=0'
settings_click_control 250 135
wait_marker 'CI_SETTINGS_TOGGLE resource=163 auto_psi_guard_centi=5000 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_psi_guard_centi value=5000 status=0'
settings_click_control 250 154
wait_marker 'CI_SETTINGS_TOGGLE resource=164 auto_mechanism_mask=3 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_mechanism_mask value=3 status=0'
ok "auto_controls_mouse 160=15 161=1 162=60 163=5000 164=3"

expected_mouse="$runtime_dir/expected-mouse.conf"
printf 'schema=2\nlanguage=zh-CN\ntheme=light\nauto_hysteresis=15\nauto_interval_enable=1\nauto_interval_min=60\nauto_psi_guard_centi=5000\nauto_mechanism_mask=3\n' >"$expected_mouse"
cmp -s "$expected_mouse" "$config_file" || {
  printf 'Actual preferences:\n' >&2; cat "$config_file" >&2
  fail "mouse-driven preferences bytes are not canonical"
}
[[ "$(stat -c '%a' "$config_file")" == 600 ]] || fail "preferences mode is not 0600"
ok "preferences_canonical_mouse bytes=$(stat -c '%s' "$config_file") mode=600"

# Keyboard: focus is on 164 after the last click. Tab -> 106 -> 107 -> 160.
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers space
wait_marker 'CI_SETTINGS_TOGGLE resource=160 auto_hysteresis=20 source=Space'
wait_marker 'CI_PREFERENCE_SAVE field=auto_hysteresis value=20 status=0'
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers space
wait_marker 'CI_SETTINGS_TOGGLE resource=161 auto_interval_enable=0 source=Space'
wait_marker 'CI_PREFERENCE_SAVE field=auto_interval_enable value=0 status=0'
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers space
wait_marker 'CI_SETTINGS_TOGGLE resource=162 auto_interval_min=120 source=Space'
wait_marker 'CI_PREFERENCE_SAVE field=auto_interval_min value=120 status=0'
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers space
wait_marker 'CI_SETTINGS_TOGGLE resource=163 auto_psi_guard_centi=2500 source=Space'
wait_marker 'CI_PREFERENCE_SAVE field=auto_psi_guard_centi value=2500 status=0'
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers space
wait_marker 'CI_SETTINGS_TOGGLE resource=164 auto_mechanism_mask=7 source=Space'
wait_marker 'CI_PREFERENCE_SAVE field=auto_mechanism_mask value=7 status=0'
ok "auto_controls_keyboard 160=20 161=0 162=120 163=2500 164=7"

expected_keyboard="$runtime_dir/expected-keyboard.conf"
printf 'schema=2\nlanguage=zh-CN\ntheme=light\nauto_hysteresis=20\nauto_interval_min=120\nauto_psi_guard_centi=2500\nauto_mechanism_mask=7\n' >"$expected_keyboard"
cmp -s "$expected_keyboard" "$config_file" || {
  printf 'Actual preferences:\n' >&2; cat "$config_file" >&2
  fail "keyboard-driven preferences bytes are not canonical"
}
cp "$config_file" "$artifact_dir/r10-final-preferences-before-restart.conf"
ok "preferences_canonical_keyboard bytes=$(stat -c '%s' "$config_file")"

assert_no_auto_run
close_settings_escape
ok "settings_closed_escape main_visible=true"
close_app_normally

# Restart with the same config: the first click on each control must advance
# from the stored value (20/0/120/2500/7), proving the values were restored.
start_app "$config_home" "$home_dir"
ok "restart_main_window_started"
open_settings
open_advanced_page
settings_click_control 250 76
wait_marker 'CI_SETTINGS_TOGGLE resource=160 auto_hysteresis=5 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_hysteresis value=5 status=0'
settings_click_control 250 96
wait_marker 'CI_SETTINGS_TOGGLE resource=161 auto_interval_enable=1 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_interval_enable value=1 status=0'
settings_click_control 250 115
wait_marker 'CI_SETTINGS_TOGGLE resource=162 auto_interval_min=5 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_interval_min value=5 status=0'
settings_click_control 250 135
wait_marker 'CI_SETTINGS_TOGGLE resource=163 auto_psi_guard_centi=1000 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_psi_guard_centi value=1000 status=0'
settings_click_control 250 154
wait_marker 'CI_SETTINGS_TOGGLE resource=164 auto_mechanism_mask=15 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_mechanism_mask value=15 status=0'
ok "restart_restored 160=20->5 161=0->1 162=120->5 163=2500->1000 164=7->15"
close_settings_escape
close_app_normally

# ---------------------------------------------------------------------------
# Scenario 2 — out-of-range stored field falls back to its default; valid
# sibling fields are preserved.
# ---------------------------------------------------------------------------
config_home2="$runtime_dir/config-2"
home_dir2="$runtime_dir/home-2"
mkdir -m 0700 "$config_home2" "$home_dir2" "$config_home2/memreduct-zamak"
config_file2="$config_home2/memreduct-zamak/preferences.conf"
printf 'schema=2\nlanguage=en\ntheme=light\nauto_hysteresis=99\nauto_interval_enable=1\nauto_interval_min=45\nauto_psi_guard_centi=5500\nauto_mechanism_mask=3\n' >"$config_file2"
chmod 0600 "$config_file2"
start_app "$config_home2" "$home_dir2"
open_settings
open_advanced_page
settings_click_control 250 76
wait_marker 'CI_SETTINGS_TOGGLE resource=160 auto_hysteresis=15 persistence=immediate'
wait_marker 'CI_PREFERENCE_SAVE field=auto_hysteresis value=15 status=0'
grep -q '^auto_hysteresis=15$' "$config_file2" || fail "out-of-range fallback did not persist 15"
grep -q '^auto_interval_enable=1$' "$config_file2" || fail "valid sibling auto_interval_enable lost"
grep -q '^auto_interval_min=45$' "$config_file2" || fail "valid sibling auto_interval_min lost"
grep -q '^auto_psi_guard_centi=5500$' "$config_file2" || fail "valid sibling auto_psi_guard_centi lost"
grep -q '^auto_mechanism_mask=3$' "$config_file2" || fail "valid sibling auto_mechanism_mask lost"
ok "invalid_field_fallback auto_hysteresis=99->default10->click15 siblings_preserved=true"
close_settings_escape
close_app_normally

# ---------------------------------------------------------------------------
# No leftover processes from this lane.
# ---------------------------------------------------------------------------
leftover_pids=""
for proc_dir in /proc/[0-9]*; do
  pid="${proc_dir#/proc/}"
  [[ "$pid" == "$$" ]] && continue
  exe="$(readlink "$proc_dir/exe" 2>/dev/null || true)"
  [[ "$exe" == "$app" ]] && leftover_pids="$leftover_pids $pid"
done
[[ -z "$leftover_pids" ]] || fail "leftover application process after lane:$leftover_pids"
ok "no_leftover_app_process"

printf 'R10-FINAL Xvfb lane PASS (assertions=%s)\n' "$(grep -c '^ok ' "$artifact_dir/r10-final-assertions.txt")" \
  | tee "$artifact_dir/r10-final-result.txt"
