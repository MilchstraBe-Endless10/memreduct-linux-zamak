#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# input-integrity-xvfb.sh — CI lane of the input integrity test (Xvfb + XTEST).
#
# This is the same reconcile/resend/report engine as
# input-integrity-hyprland.sh (engine: input-integrity-lib.sh) but on a
# private Xvfb display with xdotool as the transport. It is the part that
# GitHub CI may run: it never touches a real desktop session.
#
# HONESTY BOUNDARY (do not blur)
# ------------------------------
# A passing Xvfb run proves the application's key-event plumbing (GTK key
# handling + CI marker channel + reconcile engine) under XTEST injection.
# It does NOT prove anything about wtype/zwp_virtual_keyboard delivery on a
# real Hyprland compositor — that is the real-machine lane's job. Reports
# from this script are labelled backend=xvfb-xtxt so the two can never be
# conflated.
#
# Exit codes: 0 = integrity within threshold, 1 = integrity failure,
# 2 = environment missing, 3 = blocked.
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/input-integrity-xvfb}"
mkdir -p "$artifact_dir"
# shellcheck source=input-integrity-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/input-integrity-lib.sh"

ROUNDS="${ROUNDS:-3}"
KEYS_PER_ROUND="${KEYS_PER_ROUND:-12}"
INJECT_INTERVAL="${INJECT_INTERVAL:-0.3}"
ROUND_GAP_SECONDS="${ROUND_GAP_SECONDS:-5}"
MARKER_WAIT_ITERATIONS="${MARKER_WAIT_ITERATIONS:-7}"
MAX_LOSS_RATE="${MAX_LOSS_RATE:-0}"
RESEND_CAP=1

# Same safe key mix as the Hyprland lane for comparability (no Enter/Return,
# no F9/F10 — see the Hyprland lane's SAFETY CONTRACT).
readonly KEY_MIX=("Right" "Left" "F2" "Tab" "Escape")

hook_send_key() {
    if [[ "${INDIT_SELFTEST:-0}" == "1" ]]; then hook_selftest_send_key "$1"; return; fi
    xdotool key --clearmodifiers "$1"
}

main() {
    local app="${1:-}"

    if [[ "$app" == "--self-test" ]]; then run_selftest_engine "$artifact_dir"; exit $?; fi

    [[ "$(id -u)" != 0 ]] || { printf 'must run unprivileged\n' >&2; exit 2; }
    for cmd in Xvfb openbox xdotool xdotool grep awk python3; do
        command -v "$cmd" >/dev/null 2>&1 || { printf 'Missing command: %s\n' "$cmd" >&2; exit 2; }
    done
    [[ -x "$app" ]] || { printf 'App binary missing; pass the CI-built path as argument 1\n' >&2; exit 2; }

    YDOTOOL_PROBE_JSON="null"
    SKIPPED_ROUNDS=0
    BACKEND_LABEL="xvfb-xtxt"

    local tmp_root runtime_dir home_dir
    tmp_root="${RUNNER_TEMP:-/tmp}"
    runtime_dir="$(mktemp -d "$tmp_root/memreduct-indit-xvfb.XXXXXX")"
    chmod 0700 "$runtime_dir"
    home_dir="$runtime_dir/home"
    mkdir -m 0700 "$home_dir"

    xvfb_pid=""; wm_pid=""; app_pid=""
    stop_pid() {
        local pid="$1" i
        [[ -n "$pid" ]] || return 0
        if kill -0 "$pid" 2>/dev/null; then
            kill -TERM "$pid" 2>/dev/null || true
            for i in {1..40}; do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
            kill -0 "$pid" 2>/dev/null && kill -KILL "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true
        fi
    }
    cleanup() {
        local status="$?"
        trap - EXIT INT TERM
        stop_pid "$app_pid"; stop_pid "$wm_pid"; stop_pid "$xvfb_pid"
        rm -rf "$runtime_dir"
        exit "$status"
    }
    trap cleanup EXIT INT TERM

    # Private display, X11 only (strip any inherited Wayland environment).
    local display_file display_number
    display_file="$runtime_dir/display-number"
    Xvfb -displayfd 3 -screen 0 1024x768x24 -nolisten tcp -noreset 3>"$display_file" >"$artifact_dir/xvfb.log" 2>&1 &
    xvfb_pid="$!"
    for _ in {1..100}; do
        [[ -s "$display_file" ]] && break
        kill -0 "$xvfb_pid" 2>/dev/null || break
        sleep 0.1
    done
    [[ -s "$display_file" ]] || { cat "$artifact_dir/xvfb.log" >&2; exit 3; }
    display_number="$(<"$display_file")"
    export DISPLAY=":$display_number"
    unset WAYLAND_DISPLAY WAYLAND_SOCKET
    export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
    export GSETTINGS_BACKEND=memory XDG_RUNTIME_DIR="$runtime_dir" HOME="$home_dir"

    openbox --sm-disable >"$artifact_dir/openbox.log" 2>&1 &
    wm_pid="$!"
    local wm_ready=false
    for _ in {1..50}; do
        if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'; then wm_ready=true; break; fi
        kill -0 "$wm_pid" 2>/dev/null || break
        sleep 0.1
    done
    [[ "$wm_ready" == true ]] || { cat "$artifact_dir/openbox.log" >&2; exit 3; }

    marker_log="$runtime_dir/app-markers.log"
    : >"$marker_log"
    MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=600000 \
        stdbuf -oL "$app" >"$runtime_dir/app-stdout.log" 2>"$marker_log" &
    app_pid="$!"

    local waited=0 app_ready=false
    while [[ "$waited" -lt 60 ]]; do
        if grep -qE '^CI_(START|LOADER_REACHED|PRODUCTION_START)' "$marker_log" 2>/dev/null; then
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

    # Focus gate: resolve the window id and give it keyboard focus.
    local window_id=""
    for _ in {1..50}; do
        window_id="$(xdotool search --onlyvisible --name '^Mem Reduct' 2>/dev/null | head -1 || true)"
        [[ -n "$window_id" ]] && break
        kill -0 "$app_pid" 2>/dev/null || break
        sleep 0.2
    done
    [[ -n "$window_id" ]] || { printf 'BLOCKED: Mem Reduct window never mapped\n' >&2; exit 3; }

    TOTAL_SENT=0 TOTAL_LOST=0 TOTAL_RESENT=0
    ROUNDS_JSON_LINES=()
    local round report="$artifact_dir/input-integrity-report.json"
    : >"$artifact_dir/rounds.log"
    for ((round = 1; round <= ROUNDS; round++)); do
        xdotool windowfocus --sync "$window_id" >/dev/null 2>&1 || true
        run_integrity_round "$round"
        printf 'round %s sent=%s arrived=%s lost=%s\n' "$round" "${#ROUND_SENT[@]}" "${#ROUND_ARRIVED[@]}" "${#ROUND_LOST[@]}" | tee -a "$artifact_dir/rounds.log"
        if [[ ${#ROUND_LOST[@]} != 0 ]]; then
            printf '  lost keys: %s\n' "${ROUND_LOST[*]}" | tee -a "$artifact_dir/rounds.log"
        fi
        [[ "$round" == "$ROUNDS" ]] || sleep "$ROUND_GAP_SECONDS"
    done

    write_json_report "$report"
    printf 'RESULT sent=%s arrived_first_try=%s arrived_after_resend=%s lost=%s loss_rate=%s\n' \
        "$TOTAL_SENT" "$((TOTAL_SENT - TOTAL_LOST - TOTAL_RESENT))" "$TOTAL_RESENT" "$TOTAL_LOST" "$(loss_rate)"
    printf 'report: %s\n' "$report"
    if awk -v l="$(loss_rate)" -v m="$MAX_LOSS_RATE" 'BEGIN { exit !(l <= m) }'; then
        exit 0
    fi
    exit 1
}

main "$@"
