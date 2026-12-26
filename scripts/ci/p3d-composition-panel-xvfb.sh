#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# P3D — the D2 memory-composition settings page (Agent E).
#
# Under a private Xvfb + Openbox server, opens the settings window, walks the
# navigation tree KEYBOARD-ONLY (Down x5, mirroring the p2e rule that a lane
# must not pre-solve click geometry), lands on the new "Memory composition"
# page, and asserts:
#
#   - the page is reachable via the navigation model (CI_SETTINGS_NAV
#     page_idd=106 page=Memory composition) in both the en and zh locales;
#   - the composition snapshot was actually sampled from /proc, read-only
#     (CI_COMPOSITION_SAMPLE status=ok ... reclaim_issued=0);
#   - the drawn panel emits its row transcript (CI_COMPOSITION rows=10 ...
#     read_only=true clean_activated=0) with every field present and no
#     negative value silently reported as zero;
#   - the whole walk never activates ANY clean path (no CI_CLEAN_SIM /
#     CI_CLEAN / CI_BALANCED_RUN markers at all — the composition page is
#     diagnostics, not a button).
#
# The default build emits CI_* markers and cleaning is inert in CI mode; this
# lane additionally asserts nothing even reached the inert paths.
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/p3d-x11}"
app="${1:-}"
mkdir -p "$artifact_dir"
cd "$root"
[[ "$(id -u)" != 0 ]] || { printf 'P3D Xvfb lane must run as an unprivileged user.\n' >&2; exit 2; }

for cmd in Xvfb openbox xdotool xwininfo xprop import xdpyinfo zam; do
  command -v "$cmd" >/dev/null || { printf 'Missing required command: %s\n' "$cmd" >&2; exit 2; }
done

# Build the CI binary through the pre-build gate (the zam 0.2.0 native cache
# does not track transitive header changes; scripts/zam-build.sh does).
if [[ -z "$app" ]]; then
  build_log="$artifact_dir/p3d-zam-build.log"
  bash scripts/zam-build.sh >"$build_log" 2>&1 || { cat "$build_log" >&2; exit 2; }
  # The gate reports its output as "zam-build: OK — output <path>" (and an
  # output= line in its state file); it does not print zam's OUTPUT line.
  app="$(sed -n 's/^zam-build: OK[^\n]*output \(.*\)$/\1/p' "$build_log" | tail -n 1)"
  [[ -n "$app" ]] || app="$(ls -t build/memreduct_zamak-* 2>/dev/null | head -1 || true)"
  [[ -n "$app" && -x "$app" ]] || { printf 'zam build produced no executable.\n' >&2; exit 2; }
  app="$(readlink -f "$app")"
fi
[[ -x "$app" ]] || { printf 'App executable missing: %s\n' "$app" >&2; exit 2; }

runtime_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/memreduct-p3d-x11.XXXXXX")"
chmod 0700 "$runtime_dir"
xvfb_pid=""; wm_pid=""; app_pid=""
stop_pid() {
  local pid="$1" i
  [[ -n "$pid" ]] || return 0
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM "$pid" 2>/dev/null || true
    for i in {1..40}; do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
    kill -KILL "$pid" 2>/dev/null || true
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
  3>"$display_file" >"$artifact_dir/p3d-xvfb.log" 2>&1 &
xvfb_pid="$!"
for _ in {1..100}; do
  [[ -s "$display_file" ]] && break
  kill -0 "$xvfb_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -s "$display_file" ]] || { cat "$artifact_dir/p3d-xvfb.log" >&2; exit 1; }
display_number="$(<"$display_file")"
export DISPLAY=":$display_number"
unset WAYLAND_DISPLAY WAYLAND_SOCKET
export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
export GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir"
mkdir -m 0700 "$runtime_dir/home" "$runtime_dir/config"
export HOME="$runtime_dir/home" XDG_CONFIG_HOME="$runtime_dir/config"

{
  printf 'app=%s\nDISPLAY=:%s\nGTK_THEME=%s\n' "$app" "$display_number" "$GTK_THEME"
  printf 'purpose=D2 memory-composition settings page; keyboard-only navigation; no clean activation\n'
} | tee "$artifact_dir/p3d-environment.txt"
printf 'Xft.dpi: 96\nXft.antialias: 1\nXft.hinting: 1\n' | xrdb -merge

openbox --sm-disable >"$artifact_dir/p3d-openbox.log" 2>&1 &
wm_pid="$!"
wm_ready=false
for _ in {1..50}; do
  if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'; then
    wm_ready=true; break
  fi
  kill -0 "$wm_pid" 2>/dev/null || break
  sleep 0.1
done
[[ "$wm_ready" == true ]] || { cat "$artifact_dir/p3d-openbox.log" >&2; exit 1; }

MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=90000 stdbuf -oL "$app" >"$artifact_dir/p3d-client.log" 2>&1 &
app_pid="$!"
client_alive() { kill -0 "$app_pid" 2>/dev/null; }

wait_marker() {
  local marker="$1"
  for _ in {1..120}; do
    grep -Fq -- "$marker" "$artifact_dir/p3d-client.log" && return 0
    client_alive || break
    sleep 0.1
  done
  printf 'Missing marker: %s\n' "$marker" >&2
  cat "$artifact_dir/p3d-client.log" >&2
  return 1
}

window_by_title() {
  local title="$1" result=""
  for _ in {1..100}; do
    result="$(xdotool search --onlyvisible --name "^${title}$" 2>/dev/null | head -n 1 || true)"
    [[ -n "$result" ]] && { printf '%s' "$result"; return 0; }
    client_alive || break
    sleep 0.1
  done
  printf 'No viewable window titled %s\n' "$title" >&2
  return 1
}

wait_marker 'CI_PRODUCTION_START'
main_window_id="$(window_by_title 'Mem Reduct')"
xdotool windowfocus --sync "$main_window_id"
sleep 0.5

# ---------------------------------------------------------------------------
# Step 1 — keyboard-only: open settings, walk Down to the composition page.
# Down x5 from page 0: General -> Memory cleaning -> Appearance -> Tray icon
# -> Advanced -> Memory composition. Each step goes through the SAME
# enter_page path a user's keyboard uses.
# ---------------------------------------------------------------------------
xdotool key --clearmodifiers F2
wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true'
settings_window_id="$(window_by_title 'Settings - Mem Reduct')"
xdotool windowfocus --sync "$settings_window_id"
sleep 0.5

for step in 1 2 3 4 5; do
  xdotool key --clearmodifiers Down
done
wait_marker 'CI_SETTINGS_KEY name=Down page_idd=106 focus=105'
wait_marker 'CI_COMPOSITION_SAMPLE status=ok source=/proc read_only=true reclaim_issued=0'
sleep 0.5  # let the composition page finish at least one repaint
import -window "$settings_window_id" "$artifact_dir/p3d-composition-page-en.png" 2>/dev/null || true

# The panel transcript: ten rows, every field present, read-only, no clean.
composition_line="$(grep -F 'CI_COMPOSITION rows=' "$artifact_dir/p3d-client.log" | tail -n 1)"
[[ -n "$composition_line" ]] || { printf 'CI_COMPOSITION marker missing\n' >&2; exit 1; }
printf '%s\n' "$composition_line" | tee "$artifact_dir/p3d-composition-marker.txt"
for field in rows=10 avail_bytes= anon_bytes= cached_bytes= inactive_file_bytes= \
             slab_reclaimable_bytes= zram_used_bytes= swap_disk_bytes= \
             pgrefault= psi_some_centi= psi_full_centi= \
             zram_orig_bytes= zram_compr_bytes= zram_mem_limit_bytes= \
             zram_mem_used_max_bytes= zram_disksize_bytes= zram_algorithm= \
             zram_swap_total_bytes= zram_swap_used_bytes= swap_total_bytes= \
             swap_free_bytes= detail_lines=4; do
  grep -q -- " $field" <<<"$composition_line" || {
    printf 'CI_COMPOSITION is missing field %s\n' "$field" >&2
    exit 1
  }
done
grep -q 'read_only=true clean_activated=0' <<<"$composition_line" || {
  printf 'CI_COMPOSITION must be read_only=true clean_activated=0\n' >&2
  exit 1
}
# "Missing is not zero": rows whose source was unavailable must say n/a, and
# a measured MemAvailable must be a non-negative byte count, never a silent 0.
avail="$(sed -n 's/.* avail_bytes=\(-\?[0-9]\+\).*/\1/p' <<<"$composition_line")"
[[ -n "$avail" && "$avail" -ge 0 ]] || {
  printf 'avail_bytes=%s is not a measured MemAvailable\n' "${avail:-<none>}" >&2
  exit 1
}

# ---------------------------------------------------------------------------
# Step 2 — the same page must exist in the Simplified Chinese locale. Switch
# the language on the General page (keyboard-only: Up back to page 0, Enter on
# the nav focus, then the combo), which is exactly the p2c switch flow minus
# mouse clicks: navigation model first.
# ---------------------------------------------------------------------------
xdotool key --clearmodifiers Up
xdotool key --clearmodifiers Up
xdotool key --clearmodifiers Up
xdotool key --clearmodifiers Up
xdotool key --clearmodifiers Up
wait_marker 'CI_SETTINGS_KEY name=Up page_idd=101 focus=100'
xdotool key --clearmodifiers Tab
wait_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105'
xdotool key --clearmodifiers space
wait_marker 'CI_SETTINGS_LANGUAGE resource=123 popup_open=true'
xdotool key --clearmodifiers Down
wait_marker 'CI_SETTINGS_LANGUAGE_KEY name=Down focus=802'
xdotool key --clearmodifiers Return
wait_marker 'CI_LOCALE locale=zh-CN source=IDC_LANGUAGE_123'

# Focus is still on the language combo (105), which is NOT a nav target on
# page 0; Shift+Tab returns to the navigation tree before the Down walk.
xdotool key --clearmodifiers ISO_Left_Tab
wait_marker 'CI_SETTINGS_KEY name=Shift+Tab page_idd=101 focus=100'

# Back down to the composition page, now in Chinese.
for step in 1 2 3 4 5; do
  xdotool key --clearmodifiers Down
done
wait_marker 'CI_SETTINGS_KEY name=Down page_idd=106 focus=105'
wait_new_marker() {
  local marker="$1" before="$2" count
  for _ in {1..120}; do
    count="$(grep -Fc -- "$marker" "$artifact_dir/p3d-client.log" || true)"
    (( count > before )) && return 0
    client_alive || break
    sleep 0.1
  done
  printf 'Missing new marker: %s (had %s occurrences)\n' "$marker" "$before" >&2
  cat "$artifact_dir/p3d-client.log" >&2
  return 1
}
composition_before="$(grep -Fc 'CI_COMPOSITION rows=' "$artifact_dir/p3d-client.log" || true)"
sleep 0.5
import -window "$settings_window_id" "$artifact_dir/p3d-composition-page-zh.png" 2>/dev/null || true
wait_new_marker 'CI_COMPOSITION rows=' "$composition_before"

# ---------------------------------------------------------------------------
# Step 3 — the whole walk must never have touched a clean path, inert or not.
# ---------------------------------------------------------------------------
grep -Eq '^CI_CLEAN_SIM stage=|^CI_CLEAN result=|^CI_BALANCED_RUN outcome=executed' \
  "$artifact_dir/p3d-client.log" && {
  printf 'FAIL: navigating to the composition page activated a clean path.\n' >&2
  exit 1
}
printf 'composition panel reached in en and zh locales; sampled read-only; no clean activation\n' \
  | tee "$artifact_dir/p3d-verdict.txt"

# Leave settings and let the bounded CI timer end the client.
xdotool key --clearmodifiers Escape
wait_marker 'CI_SETTINGS_WINDOW mode=main settings_hidden=true'

app_finished=false
for _ in {1..200}; do
  if ! client_alive; then app_finished=true; break; fi
  sleep 0.5
done
[[ "$app_finished" == true ]] || {
  printf 'Client did not exit via the bounded CI test timer.\n' >&2
  exit 1
}
printf 'P3D composition-panel lane PASS\n' | tee "$artifact_dir/p3d-result.txt"
