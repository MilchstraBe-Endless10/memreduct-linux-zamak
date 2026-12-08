#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Production UI · private Weston headless lane (surface creation + lifecycle only).
#
# WHY THIS FILE WAS REWRITTEN
# ---------------------------
# The previous version launched the production binary with MEMREDUCT_CI=1 and
# MEMREDUCT_CI_EXIT_MS=6000, then asserted CI_PRODUCTION_START, CI_DRAW,
# CI_LAYOUT_GROUP, CI_QUIT, CI_APP_RETURNED and CI_SETTINGS_PAGE, and failed the job
# if the process had not exited within 15 seconds.
#
# None of that can work against this binary:
#   * native/gui_runtime_prod.c:85  void mr_runtime_emit(const char *line) { (void)line; }
#     - no CI_* marker is ever written, so all 16 grep assertions miss;
#   * native/gui_window_prod.c defines MR_GUI_PRODUCTION, and native/gui_window.c:7-16
#     erases the whole diagnostic channel (#define getenv(...) NULL, fprintf/fputs/fflush
#     to no-ops) - so MEMREDUCT_CI_EXIT_MS cannot be read and the client never
#     self-terminates. The 15-second lifecycle bound was therefore a guaranteed
#     timeout, not a flake.
#
# WHAT THIS LANE ASSERTS NOW
# --------------------------
# Everything checked here is observable from outside the process:
#   1. the client connects to OUR private Weston socket and creates a wl_surface plus
#      an xdg_toplevel (seen in Weston's own log and the client's wayland debug log);
#   2. it stays connected for a residency window - it does not die or disconnect;
#   3. no Wayland protocol error and no privileged-operation string appears;
#   4. we terminate it ourselves with SIGTERM, because the binary has no bounded-exit
#      timer to honour.
#
# The client's exit status is therefore NOT asserted: we are the ones killing it, so a
# non-zero status carries no product signal. Saying that explicitly is better than
# quietly asserting a status we caused.
#
# WAYLAND_DEBUG=1 is kept because with the CI markers gone it is the only in-process
# evidence of which protocol objects the client created.

set -Eeuo pipefail
PS4='+ $LINENO: '
set -x

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/p2b-wayland}"
app="${1:-$artifact_dir/memreduct-zamak-production}"
mkdir -p "$artifact_dir"

for cmd in weston wayland-info timeout stat grep; do
  command -v "$cmd" >/dev/null || { printf 'Missing Wayland test command: %s\n' "$cmd" >&2; exit 2; }
done
[[ -x "$app" ]] || { printf 'Production executable missing: %s\n' "$app" >&2; exit 2; }

# Same residency idea as the X11 lane: a surface that appears and then disappears or
# wedges must not pass.
readonly residency_seconds="${P2B_RESIDENCY_SECONDS:-15}"

# ---------------------------------------------------------------------------
# Prove we are testing the inert production build, so the "no CI markers" premise
# documented above is checked rather than assumed.
# ---------------------------------------------------------------------------
nm "$app" >"$artifact_dir/production-symbols.txt" 2>/dev/null || {
  printf 'nm could not read %s; cannot classify the binary under test.\n' "$app" >&2
  exit 1
}
if grep -Eq 'mr_gui_test_|mr_ci_emit|mr_start_reclaim_mock|mr_(xproc|cand)_test_' \
     "$artifact_dir/production-symbols.txt"; then
  printf 'Binary under test carries CI test symbols; it is not the production build.\n' >&2
  exit 1
fi
{
  printf 'binary=%s test_symbols=absent\n' "$app"
  printf 'CI_PRODUCTION_START_literals=%s\n' "$(strings "$app" | grep -c 'CI_PRODUCTION_START' || true)"
  printf 'MEMREDUCT_CI_literals=%s (0 means getenv is compiled out of the window unit)\n' \
    "$(strings "$app" | grep -c 'MEMREDUCT_CI' || true)"
} | tee "$artifact_dir/binary-classification.txt"

runtime_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/memreduct-p2b-wayland.XXXXXX")"
chmod 0700 "$runtime_dir"
weston_pid=""
app_pid=""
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
  stop_pid "$weston_pid"
  rm -rf -- "$runtime_dir"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

socket="wayland-memreduct-p2b-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-0}-$$"
[[ "$(stat -c '%a' "$runtime_dir")" == 700 ]] || { printf 'XDG_RUNTIME_DIR mode is not 0700.\n' >&2; exit 1; }
{
  printf 'XDG_RUNTIME_DIR mode=700\nSocket=%s\nBackend=headless\nRenderer=pixman\nDISPLAY=unset\n' "$socket"
  printf 'residency_seconds=%s\n' "$residency_seconds"
  printf 'Weston='; weston --version
} | tee "$artifact_dir/environment.txt"

if ! env -u DISPLAY -u WAYLAND_DISPLAY -u WAYLAND_SOCKET XDG_RUNTIME_DIR="$runtime_dir" \
    weston --backend=headless --help >"$artifact_dir/weston-headless-help.log" 2>&1; then
  cat "$artifact_dir/weston-headless-help.log" >&2
  printf 'Installed Weston does not accept the headless backend.\n' >&2
  exit 1
fi
for option in --backend --renderer --no-config --socket --log --width --height --scale; do
  grep -Fq -- "$option" "$artifact_dir/weston-headless-help.log" || {
    printf 'Installed Weston help is missing required option %s.\n' "$option" >&2; exit 1;
  }
done

env -u DISPLAY -u WAYLAND_DISPLAY -u WAYLAND_SOCKET XDG_RUNTIME_DIR="$runtime_dir" \
  weston --backend=headless --renderer=pixman --no-config --socket="$socket" --idle-time=0 \
    --width=800 --height=600 --scale=1 --log="$artifact_dir/weston.log" \
    >"$artifact_dir/weston-bootstrap.log" 2>&1 &
weston_pid="$!"
for _ in {1..100}; do
  [[ -S "$runtime_dir/$socket" ]] && break
  kill -0 "$weston_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -S "$runtime_dir/$socket" ]] || {
  cat "$artifact_dir/weston-bootstrap.log" "$artifact_dir/weston.log" >&2 2>/dev/null || true
  printf 'Weston did not create its private Wayland socket.\n' >&2; exit 1;
}
stat -c 'Socket type=%F mode=%a owner=%U' "$runtime_dir/$socket" | tee "$artifact_dir/socket.txt"
# Confirm the compositor really advertises what we need before blaming the client.
env -u DISPLAY -u WAYLAND_SOCKET XDG_RUNTIME_DIR="$runtime_dir" WAYLAND_DISPLAY="$socket" \
  GDK_BACKEND=wayland GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 \
  timeout --signal=TERM --kill-after=2s 10s wayland-info >"$artifact_dir/wayland-info.log" 2>&1
grep -q 'wl_compositor' "$artifact_dir/wayland-info.log" || {
  printf 'Private Weston does not advertise wl_compositor.\n' >&2; exit 1;
}
for globals in wl_compositor xdg_wm_base; do
  if grep -q "$globals" "$artifact_dir/wayland-info.log"; then
    printf 'global=%s present\n' "$globals" | tee -a "$artifact_dir/environment.txt"
  else
    printf 'global=%s missing (client cannot create a toplevel)\n' "$globals" \
      | tee -a "$artifact_dir/environment.txt"
    exit 1
  fi
done

# The client attribution below reads the kernel unix-socket table (ss).
# Require it up front so the lane fails at setup, not mid-client.
command -v ss >/dev/null 2>&1 || {
  printf 'ss (iproute2) is required to attribute the client to the private socket.\n' >&2
  exit 1
}

# ---------------------------------------------------------------------------
# One client run, measured the same way in both lanes.
# ---------------------------------------------------------------------------
run_client() {
  local tag="$1"; shift
  local log="$artifact_dir/$tag.log"

  env -u DISPLAY -u WAYLAND_SOCKET XDG_RUNTIME_DIR="$runtime_dir" WAYLAND_DISPLAY="$socket" \
    GDK_BACKEND=wayland GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 \
    WAYLAND_DEBUG=1 stdbuf -oL "$app" "$@" >"$log" 2>&1 &
  app_pid="$!"

  # Per-second liveness sampling: this replaces the CI_APP_RETURNED marker, which the
  # production binary cannot emit. A client that dies mid-run shows up here.
  local tick survived=0
  : >"$artifact_dir/$tag-liveness.txt"
  for (( tick = 0; tick < residency_seconds; tick++ )); do
    sleep 1
    if kill -0 "$app_pid" 2>/dev/null; then
      printf 't=%ss alive threads=%s state=%s\n' "$tick" \
        "$(awk '/^Threads:/{print $2}' "/proc/$app_pid/status" 2>/dev/null)" \
        "$(awk '/^State:/{print $2}' "/proc/$app_pid/status" 2>/dev/null)" \
        | tee -a "$artifact_dir/$tag-liveness.txt"
      survived="$tick"
    else
      printf 't=%ss client exited on its own (pid no longer alive)\n' "$tick" \
        | tee -a "$artifact_dir/$tag-liveness.txt"
      break
    fi
  done

  if ! kill -0 "$app_pid" 2>/dev/null; then
    cat "$log" >&2
    printf '%s: client did not survive the %ss residency window.\n' "$tag" "$residency_seconds" >&2
    return 1
  fi
  printf '%s_residency_s=%s survived=true\n' "$tag" "$survived" | tee -a "$artifact_dir/$tag-liveness.txt"

  # Out-of-process attribution (replaces the old client-log grep): the
  # client's WAYLAND_DEBUG trace names neither the socket nor the compositor,
  # so its own log can never prove where it connected. The kernel's
  # unix-socket table must show an ESTABLISHED connection whose bound path is
  # OUR private socket, and the far end of that pair must be held by this
  # client's pid. The server-side entry carries the path plus the inode pair;
  # the client-side entry of the same pair carries those inodes in reverse
  # and names the client process.
  local socket_ok=0 socket_table path_inode peer_inode
  socket_table="$(ss -xp state established 2>/dev/null || true)"
  while read -r path_inode peer_inode; do
    if grep -Eq "\* ${peer_inode} +\* ${path_inode} .*pid=${app_pid}," <<<"$socket_table"; then
      socket_ok=1
      break
    fi
  done < <(awk -v path="$runtime_dir/$socket" \
    '$1 == "u_str" && $4 == path {print $5, $7}' <<<"$socket_table")
  if ((socket_ok)); then
    printf '%s: kernel socket table attributes pid %s to %s\n' "$tag" "$app_pid" "$socket" \
      | tee -a "$artifact_dir/$tag-objects.txt"
  else
    printf '%s: the kernel socket table does not attribute pid %s to the private socket %s.\n' \
      "$tag" "$app_pid" "$socket" | tee -a "$artifact_dir/$tag-objects.txt" >&2
  fi

  # The binary has no bounded-exit timer (MEMREDUCT_CI_EXIT_MS is compiled out), so the
  # lane ends the client itself. The resulting exit status is 143 by our own signal and
  # is deliberately NOT asserted as a product signal.
  kill -TERM "$app_pid" 2>/dev/null || true
  local waited=0
  while kill -0 "$app_pid" 2>/dev/null && (( waited < 50 )); do sleep 0.1; waited=$((waited+1)); done
  if kill -0 "$app_pid" 2>/dev/null; then
    kill -KILL "$app_pid" 2>/dev/null || true
    printf '%s_terminated_by=lanes SIGKILL after SIGTERM was ignored\n' "$tag" \
      | tee -a "$artifact_dir/$tag-liveness.txt"
  else
    printf '%s_terminated_by=lane SIGTERM (client has no bounded-exit timer)\n' "$tag" \
      | tee -a "$artifact_dir/$tag-liveness.txt"
  fi
  set +e
  wait "$app_pid"
  local status="$?"
  set -e
  app_pid=""
  printf '%s_signal_exit_status=%s (caused by this lane, not asserted as a product result)\n' \
    "$tag" "$status" | tee -a "$artifact_dir/$tag-liveness.txt"
  ((socket_ok)) || {
    printf '%s: private-socket attribution failed.\n' "$tag" >&2
    return 1
  }
  return 0
}

# The protocol-level evidence: the objects the client created on OUR socket.
assert_wayland_objects() {
  local tag="$1" log="$artifact_dir/$1.log" missing=""
  for needle in 'wl_compositor' 'wl_surface' 'xdg_toplevel'; do
    if grep -Fq "$needle" "$log"; then
      printf '%s: %s present\n' "$tag" "$needle" | tee -a "$artifact_dir/$tag-objects.txt"
    else
      printf '%s: %s MISSING\n' "$tag" "$needle" | tee -a "$artifact_dir/$tag-objects.txt"
      missing="$missing $needle"
    fi
  done
  [[ -z "$missing" ]] || {
    printf '%s never created:%s\n' "$tag" "$missing" >&2
    return 1
  }
  # A client that connected to a different compositor would never be
  # attributed to OUR socket. That attribution is done from the kernel's
  # unix-socket table inside run_client, not from grepping the client log:
  # the WAYLAND_DEBUG protocol trace carries no socket path, so the old
  # client-log grep could never pass for a client that does not echo its
  # own environment.
  grep -Fq "$socket" "$artifact_dir/weston.log" || {
    printf 'Weston log does not mention its own socket %s.\n' "$socket" >&2
    return 1
  }
  return 0
}

assert_no_protocol_error() {
  local tag="$1" log="$artifact_dir/$1.log"
  if grep -Eiq 'protocol error|wl_display@[^ ]+\.error' "$log"; then
    printf '%s: Wayland protocol error detected.\n' "$tag" >&2
    grep -Ei 'protocol error|wl_display@[^ ]+\.error' "$log" >&2 || true
    return 1
  fi
  printf '%s: no Wayland protocol error\n' "$tag" | tee -a "$artifact_dir/$tag-objects.txt"
  if grep -Eiq 'drop_caches|pkexec|polkit|swapoff|zramctl' "$log"; then
    printf '%s: privileged-operation string found in the client log.\n' "$tag" >&2
    return 1
  fi
  printf '%s: no privileged-operation string\n' "$tag" | tee -a "$artifact_dir/$tag-objects.txt"
  return 0
}

# ---------------------------------------------------------------------------
# Lane 1 — main window surface.
# ---------------------------------------------------------------------------
run_client main-client
assert_wayland_objects main-client
assert_no_protocol_error main-client

# ---------------------------------------------------------------------------
# Lane 2 — settings surface. The production build reads no environment variable
# (getenv is compiled out), so MEMREDUCT_CI_START_SETTINGS has no effect here. The
# settings window is created as a sibling surface by the same process; this lane runs
# the client again and verifies surface creation and residency, not that the settings
# page was opened. Saying which one is proven matters more than the extra assertion.
# ---------------------------------------------------------------------------
run_client settings-client
assert_wayland_objects settings-client
assert_no_protocol_error settings-client

{
  printf 'lane=settings window_opened_by_env=NOT POSSIBLE (getenv compiled out of production)\n'
  printf 'asserted=surface creation and residency of a second client run\n'
} | tee "$artifact_dir/settings-lane-scope.txt"

# ---------------------------------------------------------------------------
# What this lane did NOT verify, and why.
# ---------------------------------------------------------------------------
cat >"$artifact_dir/not-run.txt" <<'NOT_RUN'
Checks carried over from the previous version of this script that CANNOT run against
the inert production binary, with the specific reason for each.

Root cause: the production build swaps gui_test.c for gui_runtime_prod.c, where
mr_runtime_emit() is an empty function, and compiles gui_window.c with
MR_GUI_PRODUCTION, which erases getenv/fprintf/fputs/fflush.
The binary emits no CI_* marker and reads no MEMREDUCT_CI_* variable.

NOT RUN — bounded self-exit
  MEMREDUCT_CI_EXIT_MS=6000 plus the 15-second lifecycle bound, asserting the client
  exits 0 by itself. The variable is compiled out, so the client never self-terminates.
  The lane now terminates it with SIGTERM and does not assert the resulting status.

NOT RUN — marker assertions
  CI_PRODUCTION_START, CI_WINDOW_SIZE_POLICY, CI_MAIN_CONTENT_INSET, CI_DRAW
  (including the 325.0x357.0 canvas), CI_MEMORY source=/proc/meminfo,
  CI_LAYOUT_GROUP index=0..2 with title_y/rule_y/row0..2, CI_QUIT source=...,
  CI_APP_RETURNED. All were greps on the emit channel.

NOT RUN — settings deep assertions
  CI_SETTINGS_WINDOW mode=settings, CI_SETTINGS_PAGE idd=101 with controls=116..123 and
  provisional_canvas=558.0x335.0. Same channel; additionally the env variable that
  opened the settings shell is unreadable by this binary.

Covered from outside the process and therefore still asserted:
  the client connected to our private socket, created wl_surface and xdg_toplevel, kept
  running for the full residency window, produced no protocol error and no privileged
  operation string, and was terminated by the lane rather than on its own.
NOT_RUN
printf 'not_run_sections=%s\n' "$(grep -c '^NOT RUN' "$artifact_dir/not-run.txt")" \
  | tee -a "$artifact_dir/not-run.txt"

{
  printf 'PASS: production UI connected to a private Weston (headless/pixman), created a\n'
  printf 'wl_surface and xdg_toplevel on that socket, stayed alive %ss, and showed no\n' "$residency_seconds"
  printf 'protocol error. The client was terminated by this lane; its exit status is not\n'
  printf 'claimed as a product result. Marker, layout and settings-page assertions are\n'
  printf 'listed as NOT RUN in not-run.txt.\n'
} | tee "$artifact_dir/result.txt"