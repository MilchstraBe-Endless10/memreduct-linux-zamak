#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# P3A — preferences recovery GUI entry (ADR-0004 section 3) end-to-end lane.
#
# Drives the real CI binary under a private Xvfb + Openbox server with real
# keyboard events (the PR #24 key bridge must deliver Tab/Return/Space to the
# application key model), exercising the settings window's Reset modal as the
# recovery entry point:
#
#   Scenario A — corrupt preferences.conf: confirming Reset runs the
#     mr_preferences_recover transaction (CI_PREFERENCES_RECOVERED status=0),
#     leaves a .preferences.bak.* backup, and restores the canonical defaults
#     (schema=1, language=zh-CN, theme=light).
#   Scenario B — future-schema file (schema=3): the first Reset confirmation
#     must open a DEDICATED second confirmation (CI_RECOVER_SECOND_CONFIRMATION),
#     cancelling it must touch nothing (CI_RECOVER_CANCELLED), and confirming
#     it runs the recovery (CI_PREFERENCES_RECOVERED status=0). No silent
#     overwrite or downgrade is allowed.
#   Scenario C — unsafe object (preferences.conf is a symlink): recovery must
#     refuse with CI_PREFERENCES_RECOVERED status=5, keep the original object
#     untouched, and never create a backup.
#
# Safety assertions baked in:
#   - isolated XDG_CONFIG_HOME (0700) and app dir (0700/0600 files);
#   - the lane must never observe a clean activation (no CI_CLEAN* markers);
#   - nothing here touches the real user configuration.
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/p3a-recovery-xvfb}"
app="${1:-}"
mkdir -p "$artifact_dir"
cd "$root"
[[ "$(id -u)" != 0 ]] || { printf 'P3A recovery lane must run as an unprivileged user.\n' >&2; exit 2; }

for cmd in Xvfb openbox xdotool xprop xdpyinfo import zam; do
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

runtime_dir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/memreduct-p3a-recovery.XXXXXX")"
chmod 0700 "$runtime_dir"
xvfb_pid=""; wm_pid=""; app_pid=""; log="$runtime_dir/client.log"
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
  3>"$display_file" >"$artifact_dir/p3a-recovery-xvfb.log" 2>&1 &
xvfb_pid="$!"
for _ in {1..100}; do
  [[ -s "$display_file" ]] && break
  kill -0 "$xvfb_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -s "$display_file" ]] || { cat "$artifact_dir/p3a-recovery-xvfb.log" >&2; exit 1; }
display_number="$(<"$display_file")"
export DISPLAY=":$display_number"
unset WAYLAND_DISPLAY WAYLAND_SOCKET
export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
export GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir"

openbox --sm-disable >"$artifact_dir/p3a-recovery-openbox.log" 2>&1 &
wm_pid="$!"
wm_ready=false
for _ in {1..50}; do
  if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'; then
    wm_ready=true; break
  fi
  kill -0 "$wm_pid" 2>/dev/null || break
  sleep 0.1
done
[[ "$wm_ready" == true ]] || { cat "$artifact_dir/p3a-recovery-openbox.log" >&2; exit 1; }

window_by_title() {
  local title="$1" result=""
  for _ in {1..100}; do
    result="$(xdotool search --onlyvisible --name "^${title}$" 2>/dev/null | head -n 1 || true)"
    [[ -n "$result" ]] && { printf '%s' "$result"; return 0; }
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'No viewable window titled %s\n' "$title" >&2
  return 1
}

wait_marker() {
  local marker="$1"
  for _ in {1..120}; do
    grep -Fq -- "$marker" "$log" && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing marker: %s\n' "$marker" >&2
  tail -40 "$log" >&2
  return 1
}

marker_count() {
  grep -Fc -- "$1" "$log" || true
}

wait_new_marker() {
  local marker="$1" before="$2" count
  for _ in {1..120}; do
    count="$(marker_count "$marker")"
    (( count > before )) && return 0
    kill -0 "$app_pid" 2>/dev/null || break
    sleep 0.1
  done
  printf 'Missing new marker: %s (had %s occurrences)\n' "$marker" "$before" >&2
  tail -40 "$log" >&2
  return 1
}

assert_no_clean_markers() {
  # Match only real clean-execution markers, not the inert startup banner
  # (CI_CLEAN_SIM enabled=false ... is emitted by every CI-mode launch).
  if grep -Eq 'CI_CLEAN_SIM stage=|CI_CLEAN result=|clean=accepted|CI_PRODUCTION_CLEAN' "$log"; then
    printf 'FAIL: a clean path was observed in a preferences-recovery lane.\n' >&2
    exit 1
  fi
}

# start_app <expected-load-status> — fresh app instance over the fixture.
start_app() {
  local expected="$1"
  : > "$log"
  MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=90000 stdbuf -oL "$app" >"$log" 2>&1 &
  app_pid="$!"
  wait_marker "CI_PREFERENCES load_status=$expected"
  wait_marker 'CI_PRODUCTION_START'
  main_id="$(window_by_title 'Mem Reduct')"
  xdotool windowfocus --sync "$main_id"
  sleep 0.3
  xdotool key --clearmodifiers F2
  wait_marker 'CI_SETTINGS_WINDOW mode=settings visible=true'
  settings_id="$(window_by_title 'Settings - Mem Reduct')"
  xdotool windowfocus --sync "$settings_id"
  sleep 0.3
}

end_scenario() {
  local name="$1" shot="$2"
  import -window "$settings_id" "$artifact_dir/$shot" 2>/dev/null || true
  assert_no_clean_markers
  stop_pid "$app_pid"
  app_pid=""
  cp "$log" "$artifact_dir/$name-client.log"
}

# ---------------------------------------------------------------------------
# Scenario A — corrupt file: Reset confirm runs the recovery transaction.
# ---------------------------------------------------------------------------
config_dir="$runtime_dir/a-config"
mkdir -m 0700 "$config_dir" "$config_dir/memreduct-zamak"
printf 'not a configuration file at all\n' > "$config_dir/memreduct-zamak/preferences.conf"
chmod 0600 "$config_dir/memreduct-zamak/preferences.conf"
export HOME="$runtime_dir/a-home" XDG_CONFIG_HOME="$config_dir"
mkdir -m 0700 "$HOME"

start_app 2
xdotool key --clearmodifiers Tab      # focus 105 (language combo)
xdotool key --clearmodifiers Tab      # focus 106 (Reset button)
xdotool key --clearmodifiers Return   # open the reset modal
wait_marker 'CI_RESET_CONFIRMATION resource=105 resource_string=83'
xdotool key --clearmodifiers Return   # confirm with focus 701
wait_marker 'CI_RECOVER_CONFIRMED'
wait_marker 'CI_PREFERENCES_RECOVERED status=0'
end_scenario a p3a-recovery-success.png

backup_path="$(find "$config_dir/memreduct-zamak" -maxdepth 1 -name '.preferences.bak.*' | head -1)"
[[ -n "$backup_path" ]] || { printf 'FAIL: no .preferences.bak.* backup after successful recovery\n' >&2; exit 1; }
[[ "$(stat -c '%a' "$backup_path")" == "600" ]] || { printf 'FAIL: backup mode is not 0600\n' >&2; exit 1; }
grep -q '^schema=1$' "$config_dir/memreduct-zamak/preferences.conf" || { printf 'FAIL: recovered file is not canonical defaults\n' >&2; exit 1; }
grep -q '^language=zh-CN$' "$config_dir/memreduct-zamak/preferences.conf" || { printf 'FAIL: recovered language is not the default\n' >&2; exit 1; }
grep -q '^theme=light$' "$config_dir/memreduct-zamak/preferences.conf" || { printf 'FAIL: recovered theme is not the default\n' >&2; exit 1; }
cp "$config_dir/memreduct-zamak/preferences.conf" "$artifact_dir/a-recovered-preferences.conf"
printf 'scenario A PASS: corrupt file backed up (0600) and defaults restored (status=0, backup=%s)\n' "$backup_path" \
  | tee "$artifact_dir/p3a-recovery-a-verdict.txt"

# ---------------------------------------------------------------------------
# Scenario B — future schema: dedicated second confirmation, cancel then
# confirm. The file must be untouched until the SECOND confirmation.
# ---------------------------------------------------------------------------
config_dir="$runtime_dir/b-config"
mkdir -m 0700 "$config_dir" "$config_dir/memreduct-zamak" "$runtime_dir/b-home"
printf 'schema=3\nlanguage=en\ntheme=light\n' > "$config_dir/memreduct-zamak/preferences.conf"
chmod 0600 "$config_dir/memreduct-zamak/preferences.conf"
export HOME="$runtime_dir/b-home" XDG_CONFIG_HOME="$config_dir"

start_app 4
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers Tab      # focus 106 (Reset button)
xdotool key --clearmodifiers Return
wait_marker 'CI_RESET_CONFIRMATION resource=105 resource_string=83'
xdotool key --clearmodifiers Return
# The first confirmation must NOT recover: the dedicated second one appears.
wait_marker 'CI_RECOVER_SECOND_CONFIRMATION reason=future-schema source=keyboard'
if grep -Fq 'CI_PREFERENCES_RECOVERED' "$log"; then
  printf 'FAIL: recovery ran without the dedicated second confirmation\n' >&2
  exit 1
fi
cp "$config_dir/memreduct-zamak/preferences.conf" "$artifact_dir/b-future-schema-before-cancel.conf"
xdotool key --clearmodifiers Escape   # cancel the second confirmation
wait_marker 'CI_RECOVER_CANCELLED no_system_change=true source=keyboard'
cmp "$config_dir/memreduct-zamak/preferences.conf" "$artifact_dir/b-future-schema-before-cancel.conf" \
  || { printf 'FAIL: future-schema file changed by a cancelled recovery\n' >&2; exit 1; }
# Focus returned to 106; re-enter the modal and confirm twice.
reset_before="$(marker_count 'CI_RESET_CONFIRMATION resource=105 resource_string=83')"
xdotool key --clearmodifiers Return   # open modal 1 again
wait_new_marker 'CI_RESET_CONFIRMATION resource=105 resource_string=83' "$reset_before"
second_before="$(marker_count 'CI_RECOVER_SECOND_CONFIRMATION reason=future-schema source=keyboard')"
xdotool key --clearmodifiers Return   # first confirmation -> second modal
wait_new_marker 'CI_RECOVER_SECOND_CONFIRMATION reason=future-schema source=keyboard' "$second_before"
xdotool key --clearmodifiers Return   # second confirmation -> recover
wait_marker 'CI_PREFERENCES_RECOVERED status=0'
end_scenario b p3a-recovery-future-schema.png
grep -q '^schema=1$' "$config_dir/memreduct-zamak/preferences.conf" \
  || { printf 'FAIL: future-schema file not replaced by canonical defaults after confirmation\n' >&2; exit 1; }
cp "$config_dir/memreduct-zamak/preferences.conf" "$artifact_dir/b-recovered-preferences.conf"
printf 'scenario B PASS: future schema required and used the dedicated second confirmation; cancel touched nothing; confirm recovered defaults\n' \
  | tee "$artifact_dir/p3a-recovery-b-verdict.txt"

# ---------------------------------------------------------------------------
# Scenario C — unsafe object (symlink): recovery refused, original untouched.
# ---------------------------------------------------------------------------
config_dir="$runtime_dir/c-config"
mkdir -m 0700 "$config_dir" "$config_dir/memreduct-zamak" "$runtime_dir/c-home"
ln -s /dev/null "$config_dir/memreduct-zamak/preferences.conf"
export HOME="$runtime_dir/c-home" XDG_CONFIG_HOME="$config_dir"

start_app 5
xdotool key --clearmodifiers Tab
xdotool key --clearmodifiers Tab      # focus 106 (Reset button)
xdotool key --clearmodifiers Return
wait_marker 'CI_RESET_CONFIRMATION resource=105 resource_string=83'
xdotool key --clearmodifiers Return
wait_marker 'CI_RECOVER_CONFIRMED'
wait_marker 'CI_PREFERENCES_RECOVERED status=5'
end_scenario c p3a-recovery-refused.png
[[ -L "$config_dir/memreduct-zamak/preferences.conf" ]] \
  || { printf 'FAIL: the unsafe object was modified or replaced\n' >&2; exit 1; }
[[ "$(readlink "$config_dir/memreduct-zamak/preferences.conf")" == "/dev/null" ]] \
  || { printf 'FAIL: the symlink target changed\n' >&2; exit 1; }
backup_count="$(find "$config_dir/memreduct-zamak" -maxdepth 1 -name '.preferences.bak.*' | wc -l)"
[[ "$backup_count" -eq 0 ]] || { printf 'FAIL: a backup was made from an unsafe object\n' >&2; exit 1; }
printf 'scenario C PASS: unsafe object refused with status=5; symlink untouched; no backup\n' \
  | tee "$artifact_dir/p3a-recovery-c-verdict.txt"

{
  printf 'PASS: the settings Reset confirmation drives the ADR-0004 section 3 recovery\n'
  printf 'transaction over real keyboard events: corrupt file recovered with a 0600\n'
  printf 'backup (status=0), future schema gated by the dedicated second confirmation\n'
  printf '(cancel touches nothing, confirm recovers), and an unsafe object refused\n'
  printf 'with the original untouched (status=5). No clean path was observed.\n'
} | tee "$artifact_dir/p3a-recovery-result.txt"
