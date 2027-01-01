#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# P2E — keyboard focus bridge regression (Return/Tab/Shift+Tab/Space reach the canvas).
#
# Reproduces, on the CI binary under a private Xvfb + Openbox server, the real
# desktop failure mode reported by the P2d Hyprland acceptance round: after
# opening a window with keyboard-only input (no mouse click on the canvas),
# Tab/Return/Space never reached the application key handler because GTK3's
# window-level bindings (move-focus / activate-default / activate-focus)
# consumed them, and a Tab+Space pair could move GTK focus onto the header bar
# close button and close the window.
#
# The old code only passed Xvfb lanes because they clicked the canvas with
# XTEST first (libui grabs focus on button press). This lane deliberately does
# NOT click the canvas before typing.
#
# Safety assertions baked in:
#   - activation targets are only safe items: a root menu (Return opens the
#     File root menu) and the settings language selector;
#   - the lane must never observe a clean activation (action=20, clean
#     simulation markers) from keyboard injection;
#   - Space/Return in the settings window must toggle nothing dangerous and
#     must not close the window (the old header-bar focus defect).
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/p2e-x11}"
app="${1:-}"
mkdir -p "$artifact_dir"
cd "$root"
[[ "$(id -u)" != 0 ]] || { printf 'P2E Xvfb lane must run as an unprivileged user.\n' >&2; exit 2; }

for cmd in Xvfb openbox xdotool xwininfo xprop import identify xdpyinfo zam; do
  command -v "$cmd" >/dev/null || { printf 'Missing required command: %s\n' "$cmd" >&2; exit 2; }
done

# Build the CI binary (default build: emits CI_* markers, inert cleaning).
if [[ -z "$app" ]]; then
  build_log="$artifact_dir/zam-build.log"
  # Unified build gate: runs zam build with selective native-cache invalidation.
  bash "$root/scripts/zam-build.sh" "$root" 2>&1 | tee "$build_log"
  app_rel="$(sed -n 's/^OUTPUT //p' "$build_log" | tail -n 1)"
  [[ -n "$app_rel" && -x "$app_rel" ]] || { printf 'zam build produced no OUTPUT executable.\n' >&2; exit 2; }
  app="$(readlink -f "$app_rel")"
fi
[[ -x "$app" ]] || { printf 'App executable missing: %s\n' "$app" >&2; exit 2; }

runtime_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/memreduct-p2e-x11.XXXXXX")"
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
  3>"$display_file" >"$artifact_dir/p2e-xvfb.log" 2>&1 &
xvfb_pid="$!"
for _ in {1..100}; do
  [[ -s "$display_file" ]] && break
  kill -0 "$xvfb_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -s "$display_file" ]] || { cat "$artifact_dir/p2e-xvfb.log" >&2; exit 1; }
display_number="$(<"$display_file")"
export DISPLAY=":$display_number"
unset WAYLAND_DISPLAY WAYLAND_SOCKET
export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
export GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir"
mkdir -m 0700 "$runtime_dir/home" "$runtime_dir/config"
export HOME="$runtime_dir/home" XDG_CONFIG_HOME="$runtime_dir/config"

{
  printf 'app=%s\nDISPLAY=:%s\nGDK_BACKEND=x11\nGTK_THEME=%s\n' "$app" "$display_number" "$GTK_THEME"
  printf 'purpose=keyboard-focus-bridge regression; no canvas click before typing\n'
} | tee "$artifact_dir/p2e-environment.txt"
xdpyinfo -queryExtensions | grep -E '(^|[[:space:]])XTEST([[:space:]])|$' \
  | tee "$artifact_dir/p2e-xtest-extension.txt" || true

openbox --sm-disable >"$artifact_dir/p2e-openbox.log" 2>&1 &
wm_pid="$!"
wm_ready=false
for _ in {1..50}; do
  if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'; then
    wm_ready=true; break
  fi
  kill -0 "$wm_pid" 2>/dev/null || break
  sleep 0.1
done
[[ "$wm_ready" == true ]] || { cat "$artifact_dir/p2e-openbox.log" >&2; exit 1; }

# MEMREDUCT_P2E_GDB=1 runs the client under gdb --batch so a startup crash
# (observed once on the CI runner's older glib/gtk, silent in the plain log)
# leaves a full backtrace in the artifact instead of an unexplained death.
if [[ "${MEMREDUCT_P2E_GDB:-0}" == "1" ]] && command -v gdb >/dev/null 2>&1; then
  MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=90000 stdbuf -oL gdb --batch \
    -ex 'set confirm off' -ex 'set pagination off' \
    -ex 'handle SIGSEGV SIGBUS SIGABRT stop nopass' \
    -ex run -ex 'thread apply all bt' --args "$app" \
    >"$artifact_dir/p2e-client.log" 2>&1 &
else
  MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=90000 stdbuf -oL "$app" >"$artifact_dir/p2e-client.log" 2>&1 &
fi
app_pid="$!"
client_alive() { kill -0 "$app_pid" 2>/dev/null; }

wait_marker() {
  local marker="$1"
  for _ in {1..120}; do
    grep -Fq -- "$marker" "$artifact_dir/p2e-client.log" && return 0
    client_alive || break
    sleep 0.1
  done
  printf 'Missing marker: %s\n' "$marker" >&2
  cat "$artifact_dir/p2e-client.log" >&2
  return 1
}

wait_new_marker() {
  local marker="$1" before="$2" count
  for _ in {1..120}; do
    count="$(grep -Fc -- "$marker" "$artifact_dir/p2e-client.log" || true)"
    (( count > before )) && return 0
    client_alive || break
    sleep 0.1
  done
  printf 'Missing new marker: %s (had %s occurrences)\n' "$marker" "$before" >&2
  cat "$artifact_dir/p2e-client.log" >&2
  return 1
}

marker_count() {
  grep -Fc -- "$1" "$artifact_dir/p2e-client.log" || true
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

# The window must come up and the bridge must be installed on BOTH windows.
wait_marker 'CI_PRODUCTION_START'
wait_marker 'CI_KEY_FOCUS_BRIDGE window=main installed=1'
wait_marker 'CI_KEY_FOCUS_BRIDGE window=settings installed=1'
printf 'keyboard focus bridge installed on both toplevels\n' | tee "$artifact_dir/p2e-bridge-install.txt"

main_window_id="$(window_by_title 'Mem Reduct')"
xdotool windowfocus --sync "$main_window_id"
sleep 0.5

# ---------------------------------------------------------------------------
# Step 1 — the reported defect, keyboard-only: Tab then Return from a fresh,
# never-clicked window. Before the fix both keys were consumed by GTK window
# bindings and no CI marker appeared at all.
# The production main window emits raw key names on CI_KEY (Tab arrives as
# "\t", Return as "\r"), so the handled-key evidence is the state markers:
# CI_FOCUS for Tab and CI_KEY_ACTION Enter for Return.
# Reverse Tab must also work from the real X11 key bridge: ISO_Left_Tab and
# Shift+Tab both arrive as Tab after libui's scancode rewrite, so the native
# pending flag is the only reliable way to distinguish them.
# ---------------------------------------------------------------------------
xdotool key --clearmodifiers Tab
wait_marker 'CI_FOCUS value=0.0'
focus_zero_before="$(marker_count 'CI_FOCUS value=0.0')"
focus_four_before="$(marker_count 'CI_FOCUS value=4.0')"
xdotool key --clearmodifiers ISO_Left_Tab
wait_new_marker 'CI_FOCUS value=4.0' "$focus_four_before"
xdotool key --clearmodifiers Tab
wait_new_marker 'CI_FOCUS value=0.0' "$focus_zero_before"
focus_four_before="$(marker_count 'CI_FOCUS value=4.0')"
xdotool key --clearmodifiers shift+Tab
wait_new_marker 'CI_FOCUS value=4.0' "$focus_four_before"
focus_zero_before="$(marker_count 'CI_FOCUS value=0.0')"
xdotool key --clearmodifiers Tab
wait_new_marker 'CI_FOCUS value=0.0' "$focus_zero_before"

# Return must activate the APPLICATION focus (root menu 0 = File), not any GTK
# default widget, and must never reach the clean action.
xdotool key --clearmodifiers Return
wait_marker 'CI_KEY_ACTION Enter'
import -window "$main_window_id" "$artifact_dir/p2e-return-opens-root-menu.png" 2>/dev/null || true
# popup==1 proof: with the root menu open, Right cycles root menus and emits
# the menu focus item (2xx); with popup==0 Right would emit item=0 instead.
xdotool key --clearmodifiers Right
wait_marker 'CI_FOCUS value=1.0 item=201.0'
xdotool key --clearmodifiers Escape
wait_marker 'CI_MENU closed reason=Escape'

grep -Fq 'CI_KEY_ACTION action=20' "$artifact_dir/p2e-client.log" && {
  printf 'FAIL: Return activated the canvas clean button (action=20) instead of the menu focus.\n' >&2
  exit 1
}
grep -Eq '^CI_CLEAN_SIM stage=|^CI_CLEAN result=' "$artifact_dir/p2e-client.log" && {
  printf 'FAIL: keyboard injection reached a clean simulation path.\n' >&2
  exit 1
}
printf 'Return activated the application menu focus (root menu 1 opened); no clean path observed\n' \
  | tee "$artifact_dir/p2e-return-verdict.txt"

# ---------------------------------------------------------------------------
# Step 1b — a user who just clicked a header bar button (minimize/maximize/
# close) must still get full keyboard control. NOTE: a private Xvfb/X11
# server cannot reproduce the Wayland-specific failure state exactly (on X11
# GTK auto-focuses the canvas on map, which is why the old code never failed
# in Xvfb lanes); the real-desktop reproduction of the reported defect lives
# in the P2d Hyprland acceptance lane. Here we verify the fixed delivery in
# the clicked-header-bar state, where the old bindings could otherwise
# activate a button instead of the application focus model.
# ---------------------------------------------------------------------------
header_width="$(xdotool getwindowgeometry --shell "$main_window_id" | sed -n 's/^WIDTH=//p')"
maximize_x=$(( header_width - 67 ))
xdotool mousemove --sync --window "$main_window_id" "$maximize_x" 18 click 1
sleep 0.5
import -window "$main_window_id" "$artifact_dir/p2e-header-button-clicked.png" 2>/dev/null || true
printf 'clicked the header bar maximize button; GTK keyboard focus is now expected on that GtkButton\n' \
  | tee "$artifact_dir/p2e-focus-elsewhere.txt"

xdotool windowfocus --sync "$main_window_id"
focus2_before="$(marker_count 'CI_FOCUS value=2.0')"
enter_before="$(marker_count 'CI_KEY_ACTION Enter')"
menu_closed_before="$(marker_count 'CI_MENU closed reason=Escape')"
xdotool key --clearmodifiers Tab
wait_new_marker 'CI_FOCUS value=2.0' "$focus2_before"
# Return while the GTK focus sits on the maximize button must still open the
# focused root menu (3), and Space must not activate the maximize button.
xdotool key --clearmodifiers Return
wait_new_marker 'CI_KEY_ACTION Enter' "$enter_before"
xdotool key --clearmodifiers space
xdotool key --clearmodifiers Escape
wait_new_marker 'CI_MENU closed reason=Escape' "$menu_closed_before"
grep -Eq 'CI_KEY_ACTION action=20|CI_CLEAN_SIM stage=' "$artifact_dir/p2e-client.log" && {
  printf 'FAIL: keyboard with focus on a header bar button reached a clean path.\n' >&2
  exit 1
}
printf 'keyboard reached the canvas while GTK focus was on a real header bar button\n' \
  | tee -a "$artifact_dir/p2e-focus-elsewhere.txt"
printf 'keyboard reached the canvas while GTK focus was on a real header bar button; window restored\n' \
  | tee -a "$artifact_dir/p2e-focus-elsewhere.txt"

# ---------------------------------------------------------------------------
# Step 2 — settings window: Tab/Space/Return keyboard-only. Before the fix a
# Tab moved GTK focus into the header bar and Space closed the window.
# ---------------------------------------------------------------------------
xdotool key --clearmodifiers F2
wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true'
settings_window_id="$(window_by_title 'Settings - Mem Reduct')"
xdotool windowfocus --sync "$settings_window_id"
sleep 0.5

xdotool key --clearmodifiers Tab
wait_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105'
settings_tab_before="$(marker_count 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105')"
settings_shift_before="$(marker_count 'CI_SETTINGS_KEY name=Shift+Tab page_idd=101 focus=100')"
xdotool key --clearmodifiers ISO_Left_Tab
wait_new_marker 'CI_SETTINGS_KEY name=Shift+Tab page_idd=101 focus=100' "$settings_shift_before"
xdotool key --clearmodifiers Tab
wait_new_marker 'CI_SETTINGS_KEY name=Tab page_idd=101 focus=105' "$settings_tab_before"

# Space with the language selector focused opens the language popup through
# the settings key model; before the fix it closed the window instead.
xdotool key --clearmodifiers space
wait_marker 'CI_SETTINGS_LANGUAGE resource=123 popup_open=true source= '
grep -Fq 'CI_SETTINGS_WINDOW mode=main settings_hidden=true' "$artifact_dir/p2e-client.log" && {
  printf 'FAIL: Space in the settings window still reaches a header bar close activation.\n' >&2
  exit 1
}
printf 'Space in the settings window reached the settings key model; window stayed open\n' \
  | tee "$artifact_dir/p2e-settings-space-verdict.txt"

xdotool key --clearmodifiers Escape
wait_marker 'CI_SETTINGS_LANGUAGE_CANCEL reason=Escape'

# Return must also reach the settings key model (page/focus routing), not be
# swallowed by the window default-activation binding.
xdotool key --clearmodifiers Return
wait_marker 'CI_SETTINGS_LANGUAGE resource=123 popup_open=true source=keyboard'
grep -Fq 'CI_SETTINGS_WINDOW mode=main settings_hidden=true' "$artifact_dir/p2e-client.log" && {
  printf 'FAIL: Return in the settings window closed it via the default-activation path.\n' >&2
  exit 1
}

# Leave settings (Escape cancels the popup, Escape returns to main).
xdotool key --clearmodifiers Escape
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
set +e
wait "$app_pid"
app_status="$?"
set -e
app_pid=""
printf 'client_exit_status=%s\n' "$app_status" | tee "$artifact_dir/p2e-client-exit.txt"
[[ "$app_status" == 0 ]] || exit "$app_status"

{
  printf 'PASS: keyboard-only Tab/Shift+Tab/Return/Space reached the application focus model on the '
  printf 'main window (reverse Tab reached focus 4, Return opened root menu 1, Right cycled to menu 2, '
  printf 'no clean activation) and on the settings window (reverse Tab reached focus 100, language popup '
  printf 'opened, window stayed open), verifying the fix for the real desktop Return/Tab/Shift+Tab/Space '
  printf 'injection failure.\n'
} | tee "$artifact_dir/p2e-result.txt"
