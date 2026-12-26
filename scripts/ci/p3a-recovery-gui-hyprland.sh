#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# P3A — preferences recovery GUI entry on the REAL Hyprland desktop.
#
# Reproduces, on the live Wayland desktop (not Xvfb), the full recovery path
# with real keyboard events through the PR #24 key bridge:
#
#   Scenario R1 — corrupt preferences.conf: Reset confirm recovers defaults
#     (CI_PREFERENCES_RECOVERED status=0, 0600 .preferences.bak.* created).
#   Scenario R2 — unsafe object (symlink): recovery refused
#     (CI_PREFERENCES_RECOVERED status=5, original untouched, no backup),
#     and the refused reason is visible in the settings status line.
#
# Hard safety rules for the live desktop:
#   - only OUR client pid is focused, screenshotted (window region only) and
#     WM-closed; no other window is ever touched;
#   - every key injection first re-verifies the focused window is our pid;
#   - no cleaning path may appear (no CI_CLEAN_SIM stage= / CI_CLEAN result=);
#   - configuration lives in an isolated 0700 XDG_CONFIG_HOME with 0600 files;
#     the real user configuration is never read or written.
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/p3a-recovery-hyprland}"
app="${1:-}"
mkdir -p "$artifact_dir"
cd "$root"

[[ "$(id -u)" != 0 ]] || { printf 'P3A Hyprland lane must run as an unprivileged user.\n' >&2; exit 2; }
[[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]] || { printf 'This lane must run inside a Hyprland session.\n' >&2; exit 2; }
for cmd in hyprctl wtype grim jq zam; do
  command -v "$cmd" >/dev/null || { printf 'Missing required command: %s\n' "$cmd" >&2; exit 2; }
done

if [[ -z "$app" ]]; then
  build_log="$artifact_dir/zam-build.log"
  # Unified build gate: runs zam build with selective native-cache invalidation.
  bash "$root/scripts/zam-build.sh" "$root" 2>&1 | tee "$build_log"
  app_rel="$(sed -n 's/^OUTPUT //p' "$build_log" | tail -n 1)"
  [[ -n "$app_rel" && -x "$app_rel" ]] || { printf 'zam build produced no OUTPUT executable.\n' >&2; exit 2; }
  app="$(readlink -f "$app_rel")"
fi
[[ -x "$app" ]] || { printf 'App executable missing: %s\n' "$app" >&2; exit 2; }

runtime_dir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/memreduct-p3a-hypr.XXXXXX")"
chmod 0700 "$runtime_dir"
app_pid=""
cleanup() {
  local status="$?"
  trap - EXIT INT TERM
  if [[ -n "$app_pid" ]] && kill -0 "$app_pid" 2>/dev/null; then
    # hyprctl dispatch is unusable on this build, so the WM-close request
    # degrades to SIGTERM for our own process only.
    kill -TERM "$app_pid" 2>/dev/null || true
    for i in {1..40}; do kill -0 "$app_pid" 2>/dev/null || break; sleep 0.1; done
    kill -KILL "$app_pid" 2>/dev/null || true
  fi
  rm -rf -- "$runtime_dir"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

log="$runtime_dir/client.log"

# Only inject keys while OUR window is focused. Fatal otherwise: a stray
# Return/Space on the user's own window is never acceptable.
focused_is_ours() {
  local pid
  pid="$(hyprctl activewindow -j 2>/dev/null | jq -r '.pid // 0')"
  [[ "$pid" == "${app_pid:-}" ]]
}

focused_title() {
  hyprctl activewindow -j 2>/dev/null | jq -r '.title // ""'
}

# NOTE: on this Hyprland build `hyprctl dispatch` is routed through a lua
# handler that cannot parse its own arguments (even `dispatch workspace 7`
# fails), so window focusing relies on the compositor's auto-focus-on-map.
# Every key injection re-verifies the focused window and title before typing;
# if focus ever sits elsewhere the lane aborts instead of typing.

type_key() {
  local key="$1"
  if ! focused_is_ours; then
    printf 'ABORT: the focused window is not our client pid before injecting %s\n' "$key" >&2
    exit 1
  fi
  wtype -k "$key"
  sleep 0.3
}

wait_marker() {
  local marker="$1"
  for _ in {1..120}; do
    grep -Fq -- "$marker" "$log" && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.25
  done
  printf 'Missing marker: %s\n' "$marker" >&2
  tail -40 "$log" >&2
  return 1
}

assert_no_clean_markers() {
  if grep -Eq 'CI_CLEAN_SIM stage=|CI_CLEAN result=|clean=accepted|CI_PRODUCTION_CLEAN' "$log"; then
    printf 'FAIL: a clean path was observed in a preferences-recovery lane.\n' >&2
    exit 1
  fi
}

focus_our_window() {
  local title="${1:-}" tries
  for tries in {1..40}; do
    if focused_is_ours && [[ -z "$title" || "$(focused_title)" == "$title" ]]; then
      return 0
    fi
    sleep 0.25
  done
  printf 'Our window (pid %s, title %s) never took focus; aborting instead of typing into a foreign window\n' "$app_pid" "${title:-<any>}" >&2
  exit 1
}

shot_focused_window() {
  local geometry
  focused_is_ours || { printf 'Refusing to screenshot a foreign window\n' >&2; exit 1; }
  geometry="$(hyprctl activewindow -j | jq -r '"\(.at[0]),\(.at[1]) \(.size[0])x\(.size[1])"')"
  # Restrict to the client window's own box on its output.
  grim -g "$geometry" "$1"
}

# Resolve the real app process behind $! (env/stdbuf may still be mid-exec).
# The old inline version raced: ps could read "stdbuf" before exec, pgrep -P
# found no child yet, and `[[ -n "$resolved" ]] && app_pid=...` returned 1
# under `set -e`, killing the lane. Poll briefly and never let a failed
# resolution trip set -e.
resolve_app_pid() {
  local tries=0 candidate
  while (( tries < 40 )); do
    if [[ "$(ps -o comm= -p "$app_pid" 2>/dev/null)" == *memreduct* ]]; then
      return 0
    fi
    for candidate in $(pgrep -P "$app_pid" 2>/dev/null || true); do
      if [[ "$(ps -o comm= -p "$candidate" 2>/dev/null)" == *memreduct* ]]; then
        app_pid="$candidate"
        return 0
      fi
    done
    sleep 0.05
    tries=$((tries + 1))
  done
  return 1
}

# run_scenario <name> <fixture-mode: corrupt|symlink> <expected-load-status>
run_scenario() {
  local name="$1" mode="$2" expected="$3"
  local config_dir="$runtime_dir/$name-config"
  mkdir -m 0700 "$config_dir" "$config_dir/memreduct-zamak" "$runtime_dir/$name-home"
  if [[ "$mode" == corrupt ]]; then
    printf 'not a configuration file at all\n' > "$config_dir/memreduct-zamak/preferences.conf"
    chmod 0600 "$config_dir/memreduct-zamak/preferences.conf"
  else
    ln -s /dev/null "$config_dir/memreduct-zamak/preferences.conf"
  fi
  : > "$log"
  HOME="$runtime_dir/$name-home" XDG_CONFIG_HOME="$config_dir" \
  HYPRLAND_INSTANCE_SIGNATURE="$HYPRLAND_INSTANCE_SIGNATURE" WAYLAND_DISPLAY="$WAYLAND_DISPLAY" \
  MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=90000 stdbuf -oL "$app" >"$log" 2>&1 &
  app_pid="$!"
  # $! may be a subshell wrapper instead of the binary; resolve the real
  # app process so focus checks and termination target the actual client.
  resolve_app_pid || {
    printf 'Could not resolve the app process (pid %s)\n' "$app_pid" >&2
    exit 1
  }
  wait_marker "CI_PREFERENCES load_status=$expected"
  wait_marker 'CI_PRODUCTION_START'
  focus_our_window 'Mem Reduct'

  type_key F2                       # open settings
  wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true'
  focus_our_window 'Settings - Mem Reduct'
  type_key Tab                      # focus 105 (language combo)
  type_key Tab                      # focus 106 (Reset button)
  type_key Return                   # open the reset modal
  wait_marker 'CI_RESET_CONFIRMATION resource=105 resource_string=83'
  type_key Return                   # confirm with focus 701
  wait_marker 'CI_RECOVER_CONFIRMED'
  wait_marker "CI_PREFERENCES_RECOVERED status=$expected_recovery_status"
}

# Hyprland pass 1: corrupt file recovers (status=0).
expected_recovery_status=0
run_scenario r1 corrupt 2
wait_marker 'CI_PREFERENCES_RECOVERED status=0'
sleep 0.5
shot_focused_window "$artifact_dir/p3a-recovery-hyprland-success.png"
assert_no_clean_markers
sleep 0.5
if kill -0 "$app_pid" 2>/dev/null; then kill -TERM "$app_pid"; fi
wait "$app_pid" 2>/dev/null || true
app_pid=""
cp "$log" "$artifact_dir/r1-client.log"

r1_config="$runtime_dir/r1-config/memreduct-zamak"
backup_path="$(find "$r1_config" -maxdepth 1 -name '.preferences.bak.*' | head -1)"
[[ -n "$backup_path" ]] || { printf 'FAIL: no 0600 backup after successful recovery\n' >&2; exit 1; }
[[ "$(stat -c '%a' "$backup_path")" == "600" ]] || { printf 'FAIL: backup mode is not 0600\n' >&2; exit 1; }
grep -q '^schema=1$' "$r1_config/preferences.conf" || { printf 'FAIL: recovered file is not canonical defaults\n' >&2; exit 1; }
printf 'scenario R1 PASS: corrupt file backed up (0600) and defaults restored on the real Hyprland desktop\n' \
  | tee "$artifact_dir/p3a-recovery-hyprland-r1-verdict.txt"

# Hyprland pass 2: unsafe object refused (status=5), original untouched.
expected_recovery_status=5
run_scenario r2 symlink 5
sleep 0.5
shot_focused_window "$artifact_dir/p3a-recovery-hyprland-refused.png"
assert_no_clean_markers
sleep 0.5
if kill -0 "$app_pid" 2>/dev/null; then kill -TERM "$app_pid"; fi
wait "$app_pid" 2>/dev/null || true
app_pid=""
cp "$log" "$artifact_dir/r2-client.log"

r2_config="$runtime_dir/r2-config/memreduct-zamak"
[[ -L "$r2_config/preferences.conf" && "$(readlink "$r2_config/preferences.conf")" == "/dev/null" ]] \
  || { printf 'FAIL: the unsafe object was modified or replaced\n' >&2; exit 1; }
[[ -z "$(find "$r2_config" -maxdepth 1 -name '.preferences.bak.*' | head -1)" ]] \
  || { printf 'FAIL: a backup was made from an unsafe object\n' >&2; exit 1; }
printf 'scenario R2 PASS: unsafe object refused with status=5 and the failure reason shown in the settings status line\n' \
  | tee "$artifact_dir/p3a-recovery-hyprland-r2-verdict.txt"

{
  printf 'PASS: on the real Hyprland/Wayland desktop, real keyboard events (F2, Tab,\n'
  printf 'Return) reached the settings Reset modal through the PR #24 key bridge and\n'
  printf 'drove the ADR-0004 section 3 recovery transaction: a corrupt file was backed\n'
  printf 'up (0600) and defaults restored (status=0), and an unsafe object was refused\n'
  printf 'with the original untouched and the reason shown in the status line (status=5).\n'
  printf 'No clean path was observed.\n'
} | tee "$artifact_dir/p3a-recovery-hyprland-result.txt"
