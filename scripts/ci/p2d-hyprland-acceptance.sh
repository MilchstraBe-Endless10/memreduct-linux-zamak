#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# P2d · real-Hyprland desktop acceptance driver (interactive desktop lane).
#
# Encodes the exact sequence that was executed by hand on the live Hyprland
# 0.56.2 session on 2026-12-11 (see progress/P2D-HYPRLAND-ACCEPTANCE-20261211.md)
# so the run stays reproducible. It drives the production binary (default zam
# build links native/gui_test.c + native/gui_window_ci.c, so MEMREDUCT_CI=1
# turns the stderr CI_* marker channel on) inside the user's real Hyprland
# session and records evidence for each acceptance item. Safety:
#
#   * it never activates a reclaim path: no 102/103/104 menu targets, no F9/F10,
#     no auto-clean checkbox (auto is only reachable via main-window popup
#     target 205, which this driver never sends);
#   * keyboard input is limited to focus/arrow keys, Escape, F2, and Return on
#     PURE-UI targets only (202 theme, settings page tree, settings close 107);
#   * window close goes through the compositor (hl.dsp.window.close), never
#     through an in-app destructive action;
#   * no root/sudo, no system config writes, no Swap/ZRAM/Polkit contact.
#
# KNOWN DEFECT this run documents (do not "fix" by retrying more often):
# Tab, Enter/Return and Space never reach the Zamak canvas key handler on the
# real Wayland lane (zero CI_KEY/CI_FOCUS/CI_SETTINGS markers; the keys are
# consumed by GTK widget navigation / default activation before the canvas
# controller). Arrow keys, Escape and F2 arrive reliably. Agent A owns the fix
# (dev/a-return-injection-fix); this script records the behavior, max 3
# Return attempts per target, then moves on.
#
# Usage: p2d-hyprland-acceptance.sh [path-to-binary]
# Environment: must run inside the Hyprland session (WAYLAND_DISPLAY +
#   HYPRLAND_INSTANCE_SIGNATURE set). XDG_CONFIG_HOME must point at an
#   isolated config dir (0700) with a 0600 preferences.conf, otherwise the
#   preferences load gate answers load_status=6 and the run is invalid.
#   load_status=0 = fresh file loaded successfully.

set -uo pipefail
# NOTE: -e is intentionally off; every stage records PASS/FAIL and the run
# continues so one swallowed Return does not hide later evidence.

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${P2D_ARTIFACT_DIR:-$root/artifacts/p2d-hyprland}"
app="${1:-$root/build/memreduct-zamak-p2d}"
marker_log="$artifact_dir/markers.log"
shot_dir="$artifact_dir/shots"
report="$artifact_dir/driver-results.txt"
mkdir -m 0700 -p "$artifact_dir" "$shot_dir"
: >"$marker_log"; : >"$report"

say() { printf '%s\n' "$*" | tee -a "$report"; }

for cmd in hyprctl wtype grim magick jq; do
  command -v "$cmd" >/dev/null || { say "FATAL missing command: $cmd"; exit 2; }
done
[[ -n "${WAYLAND_DISPLAY:-}" && -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]] || {
  say "FATAL not inside a Hyprland session"; exit 2; }
[[ -x "$app" ]] || { say "FATAL binary not executable: $app"; exit 2; }
[[ "$(stat -c '%a' "${XDG_CONFIG_HOME:-/nonexistent}")" == 700 ]] || {
  say "FATAL XDG_CONFIG_HOME must be an isolated 0700 directory"; exit 2; }

app_pid=""

cleanup() {
  local status=$?
  trap - EXIT INT TERM
  if [[ -n "$app_pid" ]] && kill -0 "$app_pid" 2>/dev/null; then
    kill -TERM "$app_pid" 2>/dev/null || true
  fi
  exit "$status"
}
trap cleanup EXIT INT TERM

# --- helpers ---------------------------------------------------------------

clients_json() { hyprctl clients -j; }

wait_for_window() { # $1 = title regex (grep -E), $2 = timeout (s)
  local t="${2:-15}" a
  for _ in $(seq 1 $((t * 10))); do
    a="$(clients_json | jq -r '.[].title' | grep -E "$1" | head -1)"
    [[ -n "$a" ]] || { sleep 0.1; continue; }
    clients_json | jq -r --arg t "$1" '
      .[] | select(.title | test($t)) | .address' | head -1
    return 0
  done
  return 1
}

focus_win() { # $1 = address (0x...)
  hyprctl dispatch "hl.dsp.focus({ window = \"address:$1\" })" >/dev/null
}

close_win() { # $1 = address (0x...)
  hyprctl dispatch "hl.dsp.window.close({ window = \"address:$1\" })" >/dev/null
}

key() { # focus is volatile on a live desktop: refocus, then inject
  focus_win "$1"; sleep 0.3; wtype -k "$2"; sleep 0.4
}

shot() { # $1 = name, $2 = address (0x...) optional crop
  local name="$1" addr="${2:-}" geo f jqprog
  f="$shot_dir/$name.png"
  if [[ -n "$addr" ]]; then
    jqprog='.[] | select(.address==$a) | "\(.size[0])x\(.size[1])+\(.at[0])+\(.at[1])"'
    geo="$(clients_json | jq -r --arg a "$addr" "$jqprog" | head -1)"
  fi
  if [[ -n "${geo:-}" ]]; then
    grim - | magick - -crop "$geo" +repage "$f"
  else
    grim "$f"
  fi
  say "SHOT $name -> $f"
}

marker_seen() { grep -qa "$1" "$marker_log"; }

# --- stage 0: launch -------------------------------------------------------

say "=== P2d real-Hyprland acceptance $(date -Is) ==="
say "binary=$app"

env MEMREDUCT_CI=1 "$app" >>"$marker_log" 2>&1 &
app_pid=$!
say "app_pid=$app_pid"

win_addr="$(wait_for_window 'Mem Reduct' 20)" || {
  say "FAIL A1 window-appeared: no window within 20s"
  exit 1
}
win_class="$(clients_json | jq -r --arg a "$win_addr" '.[] | select(.address==$a) | .class')"
say "PASS A1 window-appeared addr=$win_addr class=$win_class"
if marker_seen 'CI_PREFERENCES load_status=0'; then
  say "PASS A2 preferences-load (CI_PREFERENCES load_status=0 = fresh file, gate accepted 0700 dir + 0600 conf)"
else
  say "WARN A2 preferences-load marker not exact; log excerpt: $(grep CI_PREFERENCES "$marker_log" | head -1)"
fi
if marker_seen 'CI_DRAW'; then say "PASS A3 draw-loop (CI_DRAW)"; else say "FAIL A3 no CI_DRAW marker"; fi
if marker_seen 'CI_MEMORY source=/proc/meminfo'; then
  say "PASS A4 real-memory-data ($(grep -m1 'CI_MEMORY' "$marker_log" | cut -c1-120)...)"
else
  say "FAIL A4 no CI_MEMORY marker"
fi
shot main-window "$win_addr"

# --- stage 1: keyboard reachability on this lane ----------------------------

key "$win_addr" Tab
if marker_seen 'CI_KEY'; then
  say "PASS B1 tab-reaches-canvas"
else
  say "FAIL B1 tab-reaches-canvas: Tab consumed by GTK before canvas controller (known defect, see header comment)"
fi
key "$win_addr" Down
if marker_seen 'CI_KEY name=Down' && marker_seen 'CI_FOCUS item=101.0'; then
  say "PASS B2 arrows-reach-canvas + file-menu-open (CI_FOCUS item=101.0)"
else
  say "FAIL B2 arrows/menu did not open"
fi
shot menu1-open "$win_addr"

# --- stage 2: menu 2 + Return on 202 (theme, pure UI) ----------------------

key "$win_addr" Right
key "$win_addr" Down   # menu_focus 201 -> 202 (theme)
shot menu2-theme "$win_addr"

return_tries=0
theme_before="$(grep -c 'CI_THEME' "$marker_log" || true)"
while (( return_tries < 3 )); do
  key "$win_addr" Return
  return_tries=$((return_tries + 1))
  marker_seen 'CI_KEY_ACTION Enter' && break
done
theme_after="$(grep -c 'CI_THEME' "$marker_log" || true)"
if (( theme_after > theme_before )); then
  say "PASS D1 return-activates-202 theme toggled after $return_tries try(ies) ($(grep CI_THEME "$marker_log" | tail -1))"
else
  say "FAIL D1 return-activates-202: Return sent ${return_tries}x, zero markers, theme unchanged (known swallowed-Return defect; Agent A owns fix)"
fi
shot after-theme "$win_addr"

key "$win_addr" Escape  # close popup

# --- stage 3: F2 settings window --------------------------------------------

key "$win_addr" F2
settings_addr="$(wait_for_window 'Settings - Mem Reduct' 10)" || settings_addr=""
if [[ -n "$settings_addr" ]]; then
  say "PASS E1 settings-window-open addr=$settings_addr"
else
  say "FAIL E1 settings-window-open: no settings surface in hyprctl clients"
fi
shot settings-window "$settings_addr"

if [[ -n "$settings_addr" ]]; then
  key "$settings_addr" Right
  key "$settings_addr" Right   # page 0 -> 2 via tree focus
  key "$settings_addr" Left    # back to page 1
  if marker_seen 'CI_SETTINGS_KEY name=Right' && marker_seen 'CI_SETTINGS_KEY name=Left'; then
    say "PASS E2 settings-page-switch-via-arrows ($(grep -c 'CI_SETTINGS_KEY name=' "$marker_log") markers)"
  else
    say "FAIL E2 settings page switching did not produce CI_SETTINGS_KEY markers"
  fi
  shot settings-pages "$settings_addr"
  # Escape closes settings via action_close (behavior verified live; its
  # CI_SETTINGS_ESCAPE marker rides the stdout buffer and may flush late).
  key "$settings_addr" Escape
  sleep 0.6
  if clients_json | jq -e --arg a "$settings_addr" '.[] | select(.address==$a)' >/dev/null; then
    say "FAIL E3 settings-escape-close still mapped"
  else
    say "PASS E3 settings-escape-close (canvas action_close path)"
  fi
fi

# --- stage 4: lifecycle: WM-close settings, F2 reopen ------------------------

settings_addr="$(wait_for_window 'Settings - Mem Reduct' 2)" || settings_addr=""
if [[ -z "$settings_addr" ]]; then
  key "$win_addr" F2
  settings_addr="$(wait_for_window 'Settings - Mem Reduct' 10)" || settings_addr=""
fi
if [[ -n "$settings_addr" ]]; then
  close_win "$settings_addr"; sleep 0.8
  if clients_json | jq -e --arg a "$settings_addr" '.[] | select(.address==$a)' >/dev/null; then
    say "FAIL F1 settings-wm-close still mapped"
  else
    say "PASS F1 settings-wm-close (hl.dsp.window.close address: prefix)"
  fi
  key "$win_addr" F2
  settings_addr2="$(wait_for_window 'Settings - Mem Reduct' 10)" || settings_addr2=""
  if [[ -n "$settings_addr2" ]]; then
    say "PASS F2 settings-reopen-after-wm-close addr=$settings_addr2"
    close_win "$settings_addr2"; sleep 0.6
  else
    say "FAIL F2 settings did not reopen via F2"
  fi
fi

# --- stage 5: WM-close main window -> process exit, zero residue -------------

close_win "$win_addr"; sleep 2
if kill -0 "$app_pid" 2>/dev/null; then
  say "FAIL G1 process still alive 2s after main-window WM close"
  kill -TERM "$app_pid" 2>/dev/null || true
else
  say "PASS G1 process-exited-after-wm-close"
fi
residue="$(clients_json | jq -r '[.[] | select(.class | test("memreduct"; "i"))] | length')"
[[ "$residue" == 0 ]] && say "PASS G2 zero-residual-windows" || say "FAIL G2 residual windows: $residue"
if marker_seen 'CI_APP_RETURNED'; then say "PASS G3 CI_APP_RETURNED"; else say "NOTE G3 no CI_APP_RETURNED marker"; fi

# --- stage 6: pointer lane probe (no injection performed) --------------------

if pgrep -x ydotoold >/dev/null 2>&1; then
  say "NOTE H1 ydotoold is running, but the 2026-11-08 record (progress/GUI-CHAIN-AUTOMATION-BLOCKED-20261108.md) showed virtual-pointer events reach hyprctl cursorpos yet never reach the client surface (hover redraw frames byte-identical); no pointer injection attempted this run. Mouse path UNVERIFIED on this lane."
else
  say "BLOCKED H1 pointer-input lane: no ydotoold running; wtype is keyboard-only. Mouse path UNVERIFIED."
fi

say "=== end of driver run ==="
