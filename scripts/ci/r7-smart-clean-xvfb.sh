#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# R7 smart clean (Agent D) — the one-click flow under a private Xvfb + Openbox.
#
# Opens the main window, CLICKS the clean button (the one activation this lane
# is allowed to make, because in CI mode the smart flow is bound to a MARKED
# mock snapshot source), and asserts the whole one-click path by markers only:
#
#   - the flow enters the ANALYZING phase from the mock source
#     (CI_SMART_FLOW phase=analyzing source=mock);
#   - the pure planner runs and refuses on the healthy mock machine
#     (CI_SMART_PLAN worth=false reason=plenty_available ...);
#   - the declined result page renders WITHOUT any execution
#     (CI_SMART_RESULT outcome=declined ... reclaimed_nothing=true);
#   - the advanced-info section starts FOLDED, toggles, and folds back
#     (CI_SMART_FOLD state=expanded / state=folded);
#   - NO clean path ran, inert or not: no CI_CLEAN result=, no
#     CI_CLEAN_SIM stage=, no CI_BALANCED_RUN outcome=executed, and the
#     panel never reached phase=executing;
#   - Escape closes the panel (CI_SMART_FLOW phase=closed).
#
# On a real (non-CI) build the same button drives the real diagnostics ->
# planner -> balance_exec path; activating THAT on target hardware is an
# owner-authorized acceptance step, not something CI may do (PENDING-OWNER).
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/r7-smart-clean-x11}"
app="${1:-}"
mkdir -p "$artifact_dir"
cd "$root"
[[ "$(id -u)" != 0 ]] || { printf 'R7 Xvfb lane must run as an unprivileged user.\n' >&2; exit 2; }

for cmd in Xvfb openbox xdotool xwininfo xprop import xdpyinfo zam; do
  command -v "$cmd" >/dev/null || { printf 'Missing required command: %s\n' "$cmd" >&2; exit 2; }
done

# Build the CI binary through the pre-build gate (the zam 0.2.0 native cache
# does not track transitive header changes; scripts/zam-build.sh does).
if [[ -z "$app" ]]; then
  build_log="$artifact_dir/r7-zam-build.log"
  bash scripts/zam-build.sh >"$build_log" 2>&1 || { cat "$build_log" >&2; exit 2; }
  # The builder's state file names the verified output exactly (the OK log
  # line carries a human suffix; parsing it broke the -x check here and
  # silently relied on the ls fallback in the older p3d lane).
  app="$(sed -n 's/^output=//p' build/.zam-build-state | head -n 1)"
  app="${app#./}"
  [[ -n "$app" ]] || app="$(ls -t build/memreduct_zamak-* 2>/dev/null | head -1 || true)"
  [[ -n "$app" && -x "$app" ]] || { printf 'zam build produced no executable.\n' >&2; exit 2; }
  app="$(readlink -f "$app")"
fi
[[ -x "$app" ]] || { printf 'App executable missing: %s\n' "$app" >&2; exit 2; }

runtime_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/memreduct-r7-smart.XXXXXX")"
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
  3>"$display_file" >"$artifact_dir/r7-xvfb.log" 2>&1 &
xvfb_pid="$!"
for _ in {1..100}; do
  [[ -s "$display_file" ]] && break
  kill -0 "$xvfb_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -s "$display_file" ]] || { cat "$artifact_dir/r7-xvfb.log" >&2; exit 1; }
display_number="$(<"$display_file")"
export DISPLAY=":$display_number"
unset WAYLAND_DISPLAY WAYLAND_SOCKET
export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
export GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir"
mkdir -m 0700 "$runtime_dir/home" "$runtime_dir/config" "$runtime_dir/cache"
export HOME="$runtime_dir/home" XDG_CONFIG_HOME="$runtime_dir/config" XDG_CACHE_HOME="$runtime_dir/cache"

{
  printf 'app=%s\nDISPLAY=:%s\nGTK_THEME=%s\n' "$app" "$display_number" "$GTK_THEME"
  printf 'purpose=R7 smart-clean one-click flow; mock snapshot source; no real clean\n'
} | tee "$artifact_dir/r7-environment.txt"
printf 'Xft.dpi: 96\nXft.antialias: 1\nXft.hinting: 1\n' | xrdb -merge

openbox --sm-disable >"$artifact_dir/r7-openbox.log" 2>&1 &
wm_pid="$!"
wm_ready=false
for _ in {1..50}; do
  if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'; then
    wm_ready=true; break
  fi
  kill -0 "$wm_pid" 2>/dev/null || break
  sleep 0.1
done
[[ "$wm_ready" == true ]] || { cat "$artifact_dir/r7-openbox.log" >&2; exit 1; }

MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=60000 stdbuf -oL "$app" >"$artifact_dir/r7-client.log" 2>&1 &
app_pid="$!"
client_alive() { kill -0 "$app_pid" 2>/dev/null; }

wait_marker() {
  local marker="$1"
  for _ in {1..120}; do
    grep -Fq -- "$marker" "$artifact_dir/r7-client.log" && return 0
    client_alive || break
    sleep 0.1
  done
  printf 'Missing marker: %s\n' "$marker" >&2
  cat "$artifact_dir/r7-client.log" >&2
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
# Step 1 — activate the smart flow through the clean button. The hover scan
# (mirroring p0a) makes the click independent of small geometry changes; in
# CI mode the flow is bound to the MARKED mock source, so this activation
# cannot reach a clean path.
# ---------------------------------------------------------------------------
found=""
y=340
while (( y <= 412 )); do
  xdotool mousemove --window "$main_window_id" 165 "$y"
  sleep 0.1
  if grep -q "CI_MOUSE_HOVER target=19" "$artifact_dir/r7-client.log"; then found="$y"; break; fi
  y=$(( y + 2 ))
done
[[ -n "$found" ]] || { printf 'Clean button not reachable by hover scan.\n' >&2; tail -n 20 "$artifact_dir/r7-client.log" >&2; exit 1; }
xdotool click 1
wait_marker 'CI_MOUSE_ACTION target=19'
wait_marker 'CI_SMART_FLOW phase=analyzing source=mock'
import -window "$main_window_id" "$artifact_dir/r7-smart-analyzing.png" 2>/dev/null || true

# ---------------------------------------------------------------------------
# Step 2 — the plan: the mock machine is healthy, so the planner refuses
# deterministically and the declined result page renders without a run.
# ---------------------------------------------------------------------------
wait_marker 'CI_SMART_PLAN worth=false reason=plenty_available'
wait_marker 'CI_SMART_RESULT outcome=declined reason=plenty_available requested=0 accepted=0 reclaimed_nothing=true'
sleep 0.5
import -window "$main_window_id" "$artifact_dir/r7-smart-declined.png" 2>/dev/null || true

# ---------------------------------------------------------------------------
# Step 3 — the advanced-info section: default FOLDED, keyboard-toggleable
# (Enter reaches the fold button through the panel's key bridge).
# ---------------------------------------------------------------------------
grep -q 'CI_SMART_FOLD state=folded' "$artifact_dir/r7-client.log" || {
  printf 'Smart panel did not report its default folded state.\n' >&2
  exit 1
}
xdotool key --clearmodifiers Return
wait_marker 'CI_SMART_FOLD state=expanded'
sleep 0.3
import -window "$main_window_id" "$artifact_dir/r7-smart-expanded.png" 2>/dev/null || true
xdotool key --clearmodifiers Return
wait_marker 'CI_SMART_FOLD state=folded'

# ---------------------------------------------------------------------------
# Step 4 — nothing may have run. The whole point of the declined branch is
# that reasons are shown and NOTHING is executed.
# ---------------------------------------------------------------------------
forbidden=(
  'CI_CLEAN result='
  'CI_CLEAN_SIM stage='
  'CI_BALANCED_RUN outcome=executed'
  'CI_SMART_FLOW phase=executing'
  'CI_SMART_BATCH '
  'CI_SMART_RESULT outcome=executed'
)
for pat in "${forbidden[@]}"; do
  if grep -q -- "$pat" "$artifact_dir/r7-client.log"; then
    printf 'FAIL: the smart lane activated a clean path (%s).\n' "$pat" >&2
    grep -- "$pat" "$artifact_dir/r7-client.log" >&2
    exit 1
  fi
done
printf 'smart flow: analyzing -> plan (worth=false, plenty_available) -> declined result; folded by default; no clean activation\n' \
  | tee "$artifact_dir/r7-verdict.txt"

# Close the panel; the bounded CI timer ends the client.
xdotool key --clearmodifiers Escape
wait_marker 'CI_SMART_FLOW phase=closed'

app_finished=false
for _ in {1..200}; do
  if ! client_alive; then app_finished=true; break; fi
  sleep 0.5
done
[[ "$app_finished" == true ]] || {
  printf 'Client did not exit via the bounded CI test timer.\n' >&2
  exit 1
}
printf 'R7 smart-clean lane PASS\n' | tee "$artifact_dir/r7-result.txt"
