#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# input-integrity-hyprland.sh — Agent B (input toolchain) real-machine lane.
#
# WHAT IT MEASURES
# ----------------
# Synthetic-key delivery integrity on a REAL Hyprland session: each key sent
# with wtype (zwp_virtual_keyboard) must produce the application-side CI
# marker (CI_KEY / CI_SETTINGS_KEY_EVENT via gui_test.c, MEMREDUCT_CI=1).
# Missing markers trigger one capped resend; final misses are reported as
# lost with per-key and per-round patterns (engine: input-integrity-lib.sh).
#
# SAFETY CONTRACT (do not weaken)
# -------------------------------
# - Only safe keys are sent: Right/Left (focus ring), F2 (open settings),
#   Tab (focus), Escape (close menu/settings). Enter/Return are EXCLUDED:
#   on the main window they can reach the clean action (F9/F10 likewise
#   forbidden — no memory-reclaim path may be activated by a test).
# - Keys are sent only while the app window is confirmed focused; if focus
#   cannot be verified or restored, the round is SKIPPED, never sent blind.
# - No root, no system configuration changes. If the compositor ignores
#   synthetic input (e.g. a user guard disables virtual devices), the
#   failure is REPORTED with layer attribution, not silently worked around.
#
# MODES
# -----
#   input-integrity-hyprland.sh [app]              run the real-machine test
#   input-integrity-hyprland.sh --self-test        offline engine check
#   input-integrity-hyprland.sh --probe-ydotool    ydotool layer attribution
#   (PROBE_YDOTOOL=1 in front of a normal run appends the ydotool probe
#    section to the JSON report)
#
# Exit codes: 0 = integrity within threshold, 1 = integrity failure,
# 2 = environment missing, 3 = blocked (cannot observe honestly).
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/input-integrity-hyprland}"
mkdir -p "$artifact_dir"
# shellcheck source=input-integrity-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/input-integrity-lib.sh"

ROUNDS="${ROUNDS:-3}"
KEYS_PER_ROUND="${KEYS_PER_ROUND:-12}"
INJECT_INTERVAL="${INJECT_INTERVAL:-0.8}"
ROUND_GAP_SECONDS="${ROUND_GAP_SECONDS:-20}"
MARKER_WAIT_ITERATIONS="${MARKER_WAIT_ITERATIONS:-7}"
MAX_LOSS_RATE="${MAX_LOSS_RATE:-0}"
RESEND_CAP=1

# Safe key mix only — see SAFETY CONTRACT above.
readonly KEY_MIX=("Right" "Left" "F2" "Tab" "Escape")
readonly FOCUS_TITLE="Mem Reduct"

hook_send_key() {
    # One wtype invocation = press + release on the SAME virtual keyboard
    # instance (`-kKEY`; this wtype has no -r, -P/-p are press/release).
    if [[ "${INDIT_SELFTEST:-0}" == "1" ]]; then hook_selftest_send_key "$1"; return; fi
    wtype -k "$1"
}

check_app_focused() {
    hyprctl activewindow 2>/dev/null | grep -qF "$FOCUS_TITLE"
}

try_refocus() {
    # Best effort: this build's Hyprland exposes a lua-shimmed IPC that
    # rejects standard `dispatch focuswindow` syntax, so refocus may be
    # unavailable; the caller then skips the round (never sends blind).
    hyprctl dispatch focuswindow "title:$FOCUS_TITLE" >/dev/null 2>&1 || true
    return 0
}

# ---------------------------------------------------------------------------
# --probe-ydotool: attribute the ydotool mouse/keyboard failure to a layer.
# Chain under test: client -> socket -> ydotoold -> /dev/uinput -> kernel
# evdev -> libinput -> compositor. 2026-12-12 findings this probe encodes:
# the client/daemon/kernel layers work (events DO reach the daemon's evdev
# node), the compositor layer drops them (cursor never moves; Hyprland log
# shows "device removed" churn for the virtual devices).
# ---------------------------------------------------------------------------
run_ydotool_probe() {
    local out="$1"
    local socket="${YDOTOOL_SOCKET:-}"
    if [[ -z "$socket" ]]; then
        local candidate
        for candidate in "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/.ydotool_socket" /tmp/.ydotool_socket; do
            [[ -S "$candidate" ]] && { socket="$candidate"; break; }
        done
    fi
    local daemon_running="false"
    pgrep -x ydotoold >/dev/null 2>&1 && daemon_running="true"
    local cursor_before cursor_after delta="none"
    cursor_before="$(hyprctl cursorpos 2>/dev/null || printf 'unavailable')"
    if [[ -n "$socket" && -S "$socket" ]] && command -v ydotool >/dev/null 2>&1; then
        YDOTOOL_SOCKET="$socket" ydotool mousemove -x 24 -y 12 2>/dev/null || true
        sleep 0.8
        cursor_after="$(hyprctl cursorpos 2>/dev/null || printf 'unavailable')"
        [[ "$cursor_before" == "$cursor_after" ]] && delta="none" || delta="moved"
    else
        cursor_after="not-probed"
    fi
    # Kernel-layer evidence: do events reach the daemons' uinput evdev
    # nodes? All ydotoold virtual nodes are watched (the socket may be
    # served by any of them); a buffered hexdump loses everything on
    # SIGTERM, hence stdbuf -oL.
    local kernel_events="unavailable"
    if [[ -r /proc/bus/input/devices ]] && grep -q 'ydotoold virtual device' /proc/bus/input/devices; then
        local node dump total=0 nodes=""
        local dumps=("")
        for node in $(grep -A6 'ydotoold virtual device' /proc/bus/input/devices | grep -oE 'event[0-9]+' | sort -u); do
            [[ -r "/dev/input/$node" ]] || continue
            dump="$(mktemp)"
            timeout 3 stdbuf -oL hexdump -C "/dev/input/$node" >"$dump" 2>/dev/null &
            nodes+="$node "
            dumps+=("$dump")
        done
        sleep 0.5
        [[ -n "$socket" ]] && YDOTOOL_SOCKET="$socket" ydotool mousemove -x 12 -y 6 2>/dev/null || true
        sleep 1.2
        local d
        for d in "${dumps[@]}"; do
            [[ -n "$d" && -s "$d" ]] || continue
            total=$((total + $(stat -c %s "$d")))
            rm -f "$d"
        done
        kernel_events="nodes=${nodes% } bytes_dumped=$total"
    fi
    # Compositor-disable suspect: user Hyprland config files that disable
    # ydotoold virtual devices (e.g. a multi-user virt-input guard).
    local guard_hits=0
    if [[ -d "$HOME/.config/hypr" ]]; then
        guard_hits="$(grep -rls 'ydotoold-virtual-device' "$HOME/.config/hypr" 2>/dev/null | wc -l || true)"
    fi
    {
        printf '{'
        printf '"socket": "%s", ' "$socket"
        printf '"daemon_running": %s, ' "$daemon_running"
        printf '"cursor_before": "%s", ' "$cursor_before"
        printf '"cursor_after": "%s", ' "$cursor_after"
        printf '"cursor_delta": "%s", ' "$delta"
        printf '"kernel_evdev": "%s", ' "$kernel_events"
        printf '"hypr_config_guard_files_mentioning_ydotoold": %s' "$guard_hits"
        printf '}'
    } | python3 -c "import json,sys; print(json.dumps(json.load(sys.stdin)))" >"$out" 2>/dev/null \
        || printf '{"error": "probe json serialization failed"}' >"$out"
}

usage() {
    printf 'usage: %s [app-binary] | --self-test | --probe-ydotool\n' "$0" >&2
    exit 2
}

main() {
    local app="${1:-}"

    if [[ "$app" == "--self-test" ]]; then run_selftest_engine "$artifact_dir"; exit $?; fi

    if [[ "$app" == "--probe-ydotool" ]]; then
        local probe_file; probe_file="$(mktemp)"
        run_ydotool_probe "$probe_file"
        cat "$probe_file"; printf '\n'
        rm -f "$probe_file"
        exit 0
    fi

    # --- preflight (real machine only; never mislabel an Xvfb run) ---
    [[ "$(id -u)" != 0 ]] || { printf 'must run unprivileged\n' >&2; exit 2; }
    [[ -n "${WAYLAND_DISPLAY:-}" ]] || { printf 'WAYLAND_DISPLAY not set: refusing to mislabel this run as Hyprland\n' >&2; exit 2; }
    [[ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]] || { printf 'HYPRLAND_INSTANCE_SIGNATURE not set: this is not a Hyprland session\n' >&2; exit 2; }
    for cmd in wtype hyprctl grep awk python3; do
        command -v "$cmd" >/dev/null 2>&1 || { printf 'Missing command: %s\n' "$cmd" >&2; exit 2; }
    done
    if [[ -z "$app" ]]; then
        app="$(find "$root/build" -maxdepth 1 -type f -executable -name 'memreduct*' 2>/dev/null | head -1 || true)"
    fi
    [[ -x "$app" ]] || { printf 'App binary missing: build first (zam build . with fresh ZAMAK_CACHE_DIR) or pass a path\n' >&2; exit 2; }

    YDOTOOL_PROBE_JSON="null"
    if [[ -n "${PROBE_YDOTOOL:-}" ]]; then
        local probe_file; probe_file="$(mktemp)"
        run_ydotool_probe "$probe_file"
        YDOTOOL_PROBE_JSON="$(cat "$probe_file")"
        rm -f "$probe_file"
    fi

    # --- launch the app under CI markers with an isolated HOME ---
    # runtime_dir/home_dir/app_pid/marker_log are deliberately GLOBAL:
    # the EXIT-trap cleanup must see them even when set -e unwinds main.
    runtime_dir="$(mktemp -d)"
    chmod 0700 "$runtime_dir"
    home_dir="$runtime_dir/home"
    mkdir -m 0700 "$home_dir"
    app_pid=""
    cleanup() {
        local status="$?"
        trap - EXIT INT TERM
        if [[ -n "${app_pid:-}" ]]; then
            kill -TERM "$app_pid" 2>/dev/null || true
            wait "$app_pid" 2>/dev/null || true
        fi
        rm -rf "${runtime_dir:-}"
        exit "$status"
    }
    trap cleanup EXIT INT TERM

    marker_log="$runtime_dir/app-markers.log"
    : >"$marker_log"
    # Isolate only HOME (preferences); the app must reach the REAL session
    # compositor, so the session WAYLAND_DISPLAY/XDG_RUNTIME_DIR stay intact.
    env HOME="$home_dir" \
        MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=600000 \
        stdbuf -oL "$app" >"$runtime_dir/app-stdout.log" 2>"$marker_log" &
    app_pid="$!"

    # Gate the first round on the app's own loader/start evidence.
    local waited=0 app_ready=false
    while [[ "$waited" -lt 60 ]]; do
        if grep -qE '^CI_(PRODUCTION_START|START)$' "$marker_log" 2>/dev/null; then
            app_ready=true; break
        fi
        kill -0 "$app_pid" 2>/dev/null || break
        sleep 0.5
        waited=$((waited + 1))
    done
    if [[ "$app_ready" != true ]]; then
        printf 'BLOCKED: app never reached its CI loader/start marker (log tail):\n' >&2
        tail -5 "$marker_log" >&2 || true
        exit 3
    fi

    TOTAL_SENT=0 TOTAL_LOST=0 TOTAL_RESENT=0 SKIPPED_ROUNDS=0
    ROUNDS_JSON_LINES=()
    BACKEND_LABEL="hyprland-wtype"
    local round report="$artifact_dir/input-integrity-report.json"
    : >"$artifact_dir/rounds.log"
    for ((round = 1; round <= ROUNDS; round++)); do
        # Focus gate: never send keys into a foreign window.
        if ! check_app_focused; then
            try_refocus
            sleep 1
            if ! check_app_focused; then
                printf 'round %s SKIPPED: %s window not focused (refocus unavailable)\n' "$round" "$FOCUS_TITLE" | tee -a "$artifact_dir/rounds.log"
                SKIPPED_ROUNDS=$((SKIPPED_ROUNDS + 1))
                sleep "$ROUND_GAP_SECONDS"
                continue
            fi
        fi
        run_integrity_round "$round"
        printf 'round %s sent=%s arrived=%s lost=%s\n' "$round" "${#ROUND_SENT[@]}" "${#ROUND_ARRIVED[@]}" "${#ROUND_LOST[@]}" | tee -a "$artifact_dir/rounds.log"
        if [[ ${#ROUND_LOST[@]} != 0 ]]; then
            printf '  lost keys: %s\n' "${ROUND_LOST[*]}" | tee -a "$artifact_dir/rounds.log"
        fi
        [[ "$round" == "$ROUNDS" ]] || sleep "$ROUND_GAP_SECONDS"
    done

    write_json_report "$report"
    printf 'RESULT sent=%s arrived_first_try=%s arrived_after_resend=%s lost=%s loss_rate=%s skipped_rounds=%s\n' \
        "$TOTAL_SENT" "$((TOTAL_SENT - TOTAL_LOST - TOTAL_RESENT))" "$TOTAL_RESENT" "$TOTAL_LOST" "$(loss_rate)" "$SKIPPED_ROUNDS"
    printf 'report: %s\n' "$report"
    if awk -v l="$(loss_rate)" -v m="$MAX_LOSS_RATE" 'BEGIN { exit !(l <= m) }'; then
        exit 0
    fi
    exit 1
}

main "$@"
