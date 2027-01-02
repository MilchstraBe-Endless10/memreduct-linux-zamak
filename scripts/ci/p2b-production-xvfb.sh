#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Production UI · isolated real X11 lane.
#
# WHY THIS FILE LOOKS NOTHING LIKE THE OLD ONE
# --------------------------------------------
# The previous version waited for CI_PRODUCTION_START and 27 sibling markers via
# wait_for_marker/wait_for_new_marker (45 call sites). Those markers are emitted by
# mr_runtime_emit(), and the production translation unit stubs that function out:
#
#     native/gui_runtime_prod.c:85
#     void mr_runtime_emit(const char *line) { (void)line; }
#
# The production binary therefore cannot emit any CI_* marker, ever. Waiting for one
# was not a flaky assertion; it was a permanent timeout. Beyond that, the build swaps
# in gui_window_prod.c, which defines MR_GUI_PRODUCTION and (native/gui_window.c:7-16)
# erases the whole diagnostic channel:
#
#     #define getenv(...) NULL
#     #define fprintf(...) ((void)0)
#     #define fputs(...)  ((void)0)
#     #define fflush(...) ((void)0)
#
# So in the shipped binary there is no CI marker, no MEMREDUCT_CI gate, no stderr
# diagnostics, and MEMREDUCT_CI_EXIT_MS cannot make it self-terminate. Any assertion
# written against that channel can only ever time out.
#
# WHAT REPLACES IT
# ----------------
# Liveness is judged only by evidence observable OUTSIDE the process:
#   1. an X11 toplevel named exactly "Mem Reduct" exists, is viewable, and is mapped;
#   2. its server-side geometry matches the product contract;
#   3. the client actually rendered pixels (not a blank/transparent window);
#   4. the process is alive and has drawn via GTK (threads/fds);
#   5. it survives a sustained residency window, then exits 0 on WM_DELETE_WINDOW.
#
# The CI_* marker channel is still sampled, but only as a bonus: if a future build ever
# re-enables emit in production, the markers are recorded and cross-checked. Its absence
# is expected and never fails the job.
#
# WHY THIS CANNOT GO GREEN FALSELY
# --------------------------------
# - A missing window, an unmapped window, a wrong geometry, a blank render, an early
#   exit, or a non-zero exit status all fail the job. Nothing here is skipped.
# - The marker channel is additive only: it cannot satisfy any required check.
# - Interactive verification (34 XTEST interactions, menu/popup assertions, the injected
#   sampling-failure sequence, the mock-authorizer matrix) genuinely CANNOT run against
#   this binary, because every observable those checks consumed was removed with the
#   same stub. Those checks are not deleted and not silently weakened: they are listed
#   as NOT RUN with the specific reason, and the job records that the interaction lane
#   lives in scripts/ci/p2c-settings-xvfb.sh against the CI binary, which does emit.

set -Eeuo pipefail
PS4='+ $LINENO: '
set -x

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/p2b-x11}"
app="${1:-$artifact_dir/memreduct-zamak-production}"
mkdir -p "$artifact_dir"
cd "$root"
[[ "$(id -u)" != 0 ]] || { printf 'P2B Xvfb production lane must run as an unprivileged user.\n' >&2; exit 2; }

# Window title is the only product-visible identity this lane can assert.
readonly window_title='Mem Reduct'
# Product geometry contract. The toplevel is pinned to the 337x369 CLIENT area plus the
# GTK header bar and GTK3 X11 CSD shadow margins (10 px on both axes), so the server-side
# frame is 347x425 on this runner (Xvfb 1024x768x24, GDK_BACKEND=x11, no WM). The height
# is accepted as a narrow band so a font/theme delta in the runner image is visible in
# the artifacts instead of failing on one pixel.
readonly expected_width=347
readonly min_height=425
readonly max_height=470
# Residency window: a successful map is not enough. GTK can map and then wedge or crash;
# the window must still be mapped and still be drawing after this many seconds.
readonly residency_seconds="${P2B_RESIDENCY_SECONDS:-20}"

for cmd in Xvfb xdotool xprop import identify xdpyinfo fc-match; do
  command -v "$cmd" >/dev/null || { printf 'Missing X11 test command: %s\n' "$cmd" >&2; exit 2; }
done
# xwininfo and strace are diagnostic extras: their absence reduces evidence but must not
# decide pass/fail, because neither one carries a contract assertion on its own.
optional_tools=()
for cmd in xwininfo strace; do
  command -v "$cmd" >/dev/null || optional_tools+=("$cmd")
done
[[ -x "$app" ]] || { printf 'Production executable missing: %s\n' "$app" >&2; exit 2; }

# ---------------------------------------------------------------------------
# This lane must prove the binary under test is the inert production build.
# If a future change ever made production emit markers again, this check is what
# tells us the "markers are only a bonus" premise still holds.
# ---------------------------------------------------------------------------
assert_production_binary() {
  local symbols marker_hits
  symbols="$artifact_dir/production-symbols.txt"
  nm "$app" >"$symbols" 2>/dev/null || {
    printf 'nm could not read %s; cannot classify the binary under test.\n' "$app" >&2
    return 1
  }
  if grep -Eq 'mr_gui_test_|mr_ci_emit|mr_start_reclaim_mock|mr_(xproc|cand)_test_' "$symbols"; then
    printf 'Binary under test carries CI test symbols; it is not the production build.\n' >&2
    return 1
  fi
  # Presence of the marker literals proves the shared controller still contains them;
  # absence of the emitter behaviour is what the stubbed translation unit guarantees.
  marker_hits="$(strings "$app" | grep -c 'CI_PRODUCTION_START' || true)"
  printf 'binary=%s test_symbols=absent CI_PRODUCTION_START_literals=%s\n' \
    "$app" "$marker_hits" | tee "$artifact_dir/binary-classification.txt"
  if (( marker_hits == 0 )); then
    printf 'Marker literals absent: mr_runtime_emit() is stubbed out; the marker channel is dead by construction.\n' \
      | tee -a "$artifact_dir/binary-classification.txt"
  fi
  return 0
}
assert_production_binary

runtime_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/memreduct-p2b-x11.XXXXXX")"
chmod 0700 "$runtime_dir"
xvfb_pid=""
app_pid=""
wm_pid=""
strace_pid=""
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
  stop_pid "$strace_pid"
  stop_pid "$app_pid"
  stop_pid "$wm_pid"
  stop_pid "$xvfb_pid"
  rm -rf -- "$runtime_dir"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---------------------------------------------------------------------------
# Private X server, on a display number we chose ourselves.
#
# Do NOT go back to "Xvfb -displayfd 3". Measured on this machine: -displayfd
# answered 0 and Xvfb then took over :0, which is the running desktop's Xwayland
# (its /tmp/.X0-lock owner is written with zero padding, which Xvfb's availability
# probe does not recognise). The run then measured the desktop server instead of
# ours, which is exactly how the earlier "X11 reproduction" was faked. Picking the
# number explicitly and then proving ownership is the only way to know what we are
# talking to.
# ---------------------------------------------------------------------------
display_number=""
for candidate in $(seq 77 160); do
  if [[ ! -e "/tmp/.X${candidate}-lock" && ! -e "/tmp/.X11-unix/X${candidate}" ]]; then
    display_number="$candidate"
    break
  fi
done
[[ -n "$display_number" ]] || { printf 'No free X display number in 77..160.\n' >&2; exit 1; }
Xvfb ":$display_number" -screen 0 1024x768x24 -nolisten tcp -noreset \
  >"$artifact_dir/xvfb.log" 2>&1 &
xvfb_pid="$!"
for _ in {1..100}; do
  [[ -e "/tmp/.X11-unix/X${display_number}" ]] && break
  kill -0 "$xvfb_pid" 2>/dev/null || break
  sleep 0.1
done
[[ -e "/tmp/.X11-unix/X${display_number}" ]] || {
  cat "$artifact_dir/xvfb.log" >&2
  printf 'Xvfb did not create the socket for :%s.\n' "$display_number" >&2
  exit 1
}
export DISPLAY=":$display_number"
lock_owner="$(sed -n '1p' "/tmp/.X${display_number}-lock" 2>/dev/null | tr -d ' ')"
[[ "$lock_owner" == "$xvfb_pid" ]] || {
  printf 'Display :%s is owned by PID %s, not by the Xvfb we started (%s).\n' \
    "$display_number" "${lock_owner:-unknown}" "$xvfb_pid" >&2
  exit 1
}
# Third proof, and the one that would have caught the earlier fake: the server we
# just connected to must report the geometry we asked Xvfb for, not the desktop's.
server_dimensions="$(xdpyinfo 2>/dev/null | awk '/dimensions:/{if (!found) {print $2; found=1}} END{if (!found) exit 1}')"
[[ "$server_dimensions" == "1024x768" ]] || {
  printf 'Connected X server reports %s, expected the private Xvfb 1024x768.\n' \
    "${server_dimensions:-nothing}" >&2
  exit 1
}

# Nothing from the developer desktop may leak into the client. In particular a
# WAYLAND_DISPLAY left over from the session would silently switch GTK to the
# Wayland backend, which is exactly how an earlier "X11 reproduction" was faked.
unset WAYLAND_DISPLAY WAYLAND_SOCKET
export GDK_BACKEND=x11 GTK_THEME=Adwaita:light GDK_SCALE=1 GDK_DPI_SCALE=1 LANG=C.UTF-8
export GSETTINGS_BACKEND=memory
export XDG_RUNTIME_DIR="$runtime_dir"
mkdir -m 0700 "$runtime_dir/home" "$runtime_dir/config" "$runtime_dir/cache"
export HOME="$runtime_dir/home" XDG_CONFIG_HOME="$runtime_dir/config" XDG_CACHE_HOME="$runtime_dir/cache"

{
  printf 'mode=%s\nDISPLAY=%s\nGDK_BACKEND=%s\nGTK_THEME=%s\nGDK_SCALE=%s\nGDK_DPI_SCALE=%s\n' \
    "$(stat -c '%a' "$runtime_dir")" "$DISPLAY" "$GDK_BACKEND" "$GTK_THEME" "$GDK_SCALE" "$GDK_DPI_SCALE"
  printf 'WAYLAND_DISPLAY=unset (explicitly, so the client cannot select the Wayland backend)\n'
  printf 'Xvfb_screen=1024x768x24 (verified via xdpyinfo: %s)\n' "$server_dimensions"
  printf 'Xvfb_display=:%s Xvfb_lock_owner_pid=%s (== the Xvfb this script started)\n' \
    "$display_number" "$lock_owner"
  printf 'window_title_under_test=%s\nproduction_geometry_band=%sx[%s..%s]\n' \
    "$window_title" "$expected_width" "$min_height" "$max_height"
  printf 'residency_seconds=%s\n' "$residency_seconds"
} | tee "$artifact_dir/environment.txt"
fc-match 'sans-serif:lang=zh-cn' | tee "$artifact_dir/chinese-font.txt"
xdpyinfo -queryExtensions | grep -E '(^|[[:space:]])XTEST([[:space:]]|$)' \
  | tee "$artifact_dir/xtest-extension.txt"
xdpyinfo >"$artifact_dir/xdpyinfo.txt" 2>&1
printf 'extensions=%s dimensions=%s\n' \
  "$(awk '/number of extensions/{print $NF}' "$artifact_dir/xdpyinfo.txt")" \
  "$(awk '/dimensions:/{print $2; exit}' "$artifact_dir/xdpyinfo.txt")" \
  | tee -a "$artifact_dir/environment.txt"
# Record that the screen really is empty before the client starts. Without this a
# stale window from an earlier process could satisfy the search below.
printf 'windows_before_client=%s\n' "$(xdotool search --name '.' 2>/dev/null | wc -l)" \
  | tee -a "$artifact_dir/environment.txt"

# The client needs a session bus address; GTK/glib can stall in a poll loop without one.
if command -v dbus-daemon >/dev/null 2>&1; then
  if dbus-daemon --session --fork --print-address="$runtime_dir/dbus-address" 2>/dev/null; then
    DBUS_SESSION_BUS_ADDRESS="$(cat "$runtime_dir/dbus-address" 2>/dev/null || true)"
    export DBUS_SESSION_BUS_ADDRESS
  fi
fi
printf 'DBUS_SESSION_BUS_ADDRESS=%s\n' "${DBUS_SESSION_BUS_ADDRESS:-unset}" \
  | tee -a "$artifact_dir/environment.txt"

# ---------------------------------------------------------------------------
# Launch. strace is kept: if the client wedges, the tail of the syscall log is the
# only evidence of where, because the binary itself cannot print anything.
# ---------------------------------------------------------------------------
launch_client() {
  MEMREDUCT_CI=1 MEMREDUCT_CI_EXIT_MS=60000 \
    stdbuf -oL "$app" >"$artifact_dir/client.log" 2>&1 &
  app_pid="$!"
}

# strace is ATTACHED to the real client pid later, never used as a launcher wrapper.
# Wrapping the command would make $! the strace pid, so every /proc/<pid> sample
# (thread count, X11 socket fds, wchan) would describe strace waiting in do_wait
# instead of the GTK process. That produced threads=1 and x11_socket_fds=0 on a
# perfectly healthy window during development of this script.
attach_strace() {
  if ! command -v strace >/dev/null 2>&1; then
    printf 'strace=unavailable\n' | tee -a "$artifact_dir/environment.txt"
    return 0
  fi
  # -f follows the client's own threads; detach on exit. Failure is not fatal:
  # strace here is forensic evidence, not a contract assertion.
  strace -f -qq -e trace=network,openat,futex,poll,ppoll,writev,write \
    -o "$artifact_dir/client.strace" -p "$app_pid" >/dev/null 2>&1 &
  strace_pid="$!"
  sleep 0.2
  if kill -0 "$strace_pid" 2>/dev/null; then
    printf 'strace=attached_to_client_pid=%s\n' "$app_pid" | tee -a "$artifact_dir/environment.txt"
  else
    printf 'strace=attach_failed (forensic evidence missing, assertions unaffected)\n' \
      | tee -a "$artifact_dir/environment.txt"
    strace_pid=""
  fi
}
client_alive() { kill -0 "$app_pid" 2>/dev/null; }

# Startup forensics: sample the process while it is coming up so a window that never
# maps still leaves a "where was it" record instead of an empty log.
sample_startup() {
  local sample
  : >"$artifact_dir/startup-forensics.txt"
  for sample in 1 2 3 4 5 6 7 8; do
    if [[ "$sample" -le 3 ]]; then sleep 0.3; else sleep 1; fi
    if client_alive; then
      printf 'startup sample %s: alive state=%s threads=%s wchan=%s\n' \
        "$sample" \
        "$(awk '/^State:/{print $2}' "/proc/$app_pid/status" 2>/dev/null)" \
        "$(awk '/^Threads:/{print $2}' "/proc/$app_pid/status" 2>/dev/null)" \
        "$(cat "/proc/$app_pid/wchan" 2>/dev/null)" \
        | tee -a "$artifact_dir/startup-forensics.txt"
    else
      printf 'startup sample %s: process exited early\n' "$sample" \
        | tee -a "$artifact_dir/startup-forensics.txt"
      return 0
    fi
  done
}

# ---------------------------------------------------------------------------
# Window discovery. This is the ONLY liveness signal. A window is accepted only if
# xdotool reports it AND xwininfo confirms Map State: IsViewable for the same id,
# so a half-created or immediately-unmapped toplevel cannot pass.
# ---------------------------------------------------------------------------
window_id=""
# --onlyvisible is xdotool's own IsViewable filter, which is the same predicate
# xwininfo -id <id> | grep 'Map State: IsViewable' applies. Using it directly keeps
# the liveness check identical on machines where xwininfo is not installed.
find_window() {
  local candidate
  window_id=""
  while read -r candidate; do
    [[ -n "$candidate" ]] || continue
    window_id="$candidate"
    return 0
  done < <(xdotool search --onlyvisible --name "^${window_title}\$" 2>/dev/null || true)
  return 1
}

wait_for_window() {
  local deadline_s="$1" elapsed=0
  # 100 ms polling; the deadline is wall-clock so a loaded runner cannot stretch it.
  local polls=$(( deadline_s * 10 ))
  for (( i = 0; i < polls; i++ )); do
    if find_window; then
      elapsed=$(( i * 100 ))
      printf 'window_appeared_after_ms=%s id=%s\n' "$elapsed" "$window_id" \
        | tee -a "$artifact_dir/window-liveness.txt"
      return 0
    fi
    client_alive || { printf 'client exited before any window appeared\n' \
                        | tee -a "$artifact_dir/window-liveness.txt"; return 1; }
    sleep 0.1
  done
  printf 'no viewable %s window within %ss\n' "$window_title" "$deadline_s" \
    | tee -a "$artifact_dir/window-liveness.txt"
  return 1
}

dump_window_evidence() {
  local tag="$1"
  if command -v xwininfo >/dev/null 2>&1; then
    xwininfo -id "$window_id" >"$artifact_dir/xwininfo-$tag.txt" 2>&1 || true
  fi
  xprop -id "$window_id" WM_NAME _NET_WM_NAME WM_CLASS WM_PROTOCOLS WM_STATE \
    >"$artifact_dir/xprop-$tag.txt" 2>&1 || true
  xdotool getwindowgeometry --shell "$window_id" >"$artifact_dir/geometry-$tag.txt" 2>&1 || true
}

read_geometry() {
  local file="$artifact_dir/geometry-$1.txt"
  geom_width="$(awk -F= '$1=="WIDTH"{print $2}' "$file" 2>/dev/null)"
  geom_height="$(awk -F= '$1=="HEIGHT"{print $2}' "$file" 2>/dev/null)"
}

# The render check. A mapped X11 window can still be an empty rectangle when the GTK
# draw callback never ran, which is the failure this lane exists to catch. Counting
# distinct colours is the cheapest honest discriminator: a blank fill has 1.
assert_rendered() {
  local png="$artifact_dir/production-main-$1.png" colors
  import -window "$window_id" "$png" 2>/dev/null || {
    printf 'Could not capture window %s.\n' "$window_id" >&2
    return 1
  }
  colors="$(identify -format '%k' "$png" 2>/dev/null || echo 0)"
  printf '%s unique_colors=%s size=%s\n' \
    "$(basename "$png")" "$colors" "$(identify -format '%wx%h' "$png" 2>/dev/null)" \
    | tee -a "$artifact_dir/render-check.txt"
  if (( colors < 8 )); then
    printf 'Window %s rendered %s distinct colours; the GTK draw callback did not run.\n' \
      "$window_id" "$colors" >&2
    return 1
  fi
  return 0
}

collect_markers_bonus() {
  # Expected to find nothing against the stubbed production build. Recorded so the
  # artifacts show we looked, and so a future build that re-enables emit is noticed.
  local hits
  hits="$(grep -cE '^CI_[A-Z_]+' "$artifact_dir/client.log" 2>/dev/null || true)"
  printf 'CI_marker_lines=%s (production build stubs mr_runtime_emit; zero is the expected value)\n' \
    "${hits:-0}" | tee "$artifact_dir/marker-channel.txt"
  if [[ "${hits:-0}" != 0 ]]; then
    grep -E '^CI_[A-Z_]+' "$artifact_dir/client.log" >>"$artifact_dir/marker-channel.txt" || true
    printf 'NOTE: this binary DOES emit markers. Re-check whether the lane can assert them again.\n' \
      | tee -a "$artifact_dir/marker-channel.txt"
  fi
}

# ===========================================================================
# Phase 1 — the window must appear and be genuinely drawn.
# ===========================================================================
launch_client
attach_strace
sample_startup
wait_for_window 60 || {
  cat "$artifact_dir/startup-forensics.txt" >&2 2>/dev/null || true
  cat "$artifact_dir/client.log" >&2 2>/dev/null || true
  exit 1
}
dump_window_evidence "initial"
read_geometry "initial"
assert_rendered "initial"
collect_markers_bonus

# Geometry contract. Reported as a band; a violation is a real failure, not a warning.
geometry_ok=true
if [[ "$geom_width" != "$expected_width" ]]; then
  printf 'toplevel width %s != contract %s\n' "$geom_width" "$expected_width" >&2
  geometry_ok=false
fi
if (( geom_height < min_height || geom_height > max_height )); then
  printf 'toplevel height %s outside contract band [%s..%s]\n' \
    "$geom_height" "$min_height" "$max_height" >&2
  geometry_ok=false
fi
printf 'geometry_contract width=%s height=%s band=%sx[%s..%s] verdict=%s\n' \
  "$geom_width" "$geom_height" "$expected_width" "$min_height" "$max_height" \
  "$([[ "$geometry_ok" == true ]] && echo pass || echo fail)" \
  | tee -a "$artifact_dir/geometry-contract.txt"
[[ "$geometry_ok" == true ]] || exit 1

# X11 window identity: the product sets WM_NAME and advertises WM_DELETE_WINDOW.
grep -Fq "WM_NAME(STRING) = \"$window_title\"" "$artifact_dir/xprop-initial.txt" || {
  printf 'Window %s does not carry WM_NAME "%s".\n' "$window_id" "$window_title" >&2
  cat "$artifact_dir/xprop-initial.txt" >&2
  exit 1
}
grep -q 'WM_DELETE_WINDOW' "$artifact_dir/xprop-initial.txt" || {
  printf 'Window %s does not advertise WM_DELETE_WINDOW.\n' "$window_id" >&2
  exit 1
}

# The client must be a live GTK process that opened the X connection, not a zombie
# window left behind by a process that already died.
client_alive || { printf 'Client exited while its window was still mapped.\n' >&2; exit 1; }
client_threads="$(awk '/^Threads:/{print $2}' "/proc/$app_pid/status" 2>/dev/null)"
client_state="$(awk '/^State:/{print $2}' "/proc/$app_pid/status" 2>/dev/null)"
# The window must belong to THIS process. _NET_WM_PID is the EWMH hint that carries
# the owning pid, so comparing it to $app_pid proves the mapped toplevel is the one we
# launched, not a leftover from an earlier run or the desktop. (Counting X11 socket
# fds does not work for this: readlink on a socket fd yields "socket:[inode]", so a
# healthy client looks like it holds no X connection at all.)
client_wm_pid="$(xprop -id "$window_id" _NET_WM_PID 2>/dev/null \
  | sed -n 's/.*_NET_WM_PID(CARDINAL) *= *//p' | tr -d ' ')"
{
  printf 'pid=%s threads=%s state=%s\n' "$app_pid" "${client_threads:-0}" "${client_state:-unknown}"
  printf 'window_id=%s window_net_wm_pid=%s\n' "$window_id" "${client_wm_pid:-absent}"
  printf 'maps_lines=%s\n' "$(wc -l <"/proc/$app_pid/maps" 2>/dev/null || echo 0)"
  printf 'cmdline=%s\n' "$(tr '\0' ' ' <"/proc/$app_pid/cmdline" 2>/dev/null)"
} | tee "$artifact_dir/client-process.txt"
# A live GTK3 process with a mapped window runs several threads (main loop plus
# GMainContext/GDBus workers). Read from the real client pid: attach_strace never
# replaces $app_pid.
if [[ "${client_threads:-0}" -lt 2 ]]; then
  printf 'Client has %s thread(s); a live GTK main loop needs more.\n' "${client_threads:-0}" >&2
  exit 1
fi
if [[ -z "${client_wm_pid:-}" || "$client_wm_pid" != "$app_pid" ]]; then
  printf 'Mapped window %s reports _NET_WM_PID=%s but the launched client is pid %s.\n' \
    "$window_id" "${client_wm_pid:-absent}" "$app_pid" >&2
  exit 1
fi

# ===========================================================================
# Phase 2 — residency. A map-then-wedge or map-then-crash must not pass.
# ===========================================================================
for (( tick = 1; tick <= residency_seconds; tick++ )); do
  sleep 1
  if ! client_alive; then
    printf 'Client exited during the %ss residency window (tick %s).\n' \
      "$residency_seconds" "$tick" >&2
    exit 1
  fi
  find_window || {
    printf 'Window %s disappeared during the residency window (tick %s).\n' "$window_id" "$tick" >&2
    exit 1
  }
done
printf 'residency_s=%s survived=true window_still_mapped=true\n' "$residency_seconds" \
  | tee "$artifact_dir/residency.txt"
dump_window_evidence "after-residency"
read_geometry "after-residency"
[[ "$geom_width" == "$expected_width" ]] && (( geom_height >= min_height && geom_height <= max_height )) || {
  printf 'Geometry drifted during residency: %sx%s\n' "$geom_width" "$geom_height" >&2
  exit 1
}
assert_rendered "after-residency"

# ===========================================================================
# Phase 3 — clean shutdown through the WM_DELETE_WINDOW protocol.
#
# The close path is the one thing here that wants a window manager: Alt+F4 is a WM
# keybinding. When a WM is present (CI installs openbox) that path is used, because
# it is what a user actually presses. When it is absent (a minimal box), xdotool
# windowclose sends WM_DELETE_WINDOW straight to the client, which is the same
# protocol message the WM would have delivered. Either way the assertion is the
# same: the WM_DELETE_WINDOW the window advertised in Phase 1 must make it exit 0
# and destroy the window. No path here fabricates a pass by killing the process.
# ===========================================================================
close_via="wm-alt-f4"
if command -v openbox >/dev/null 2>&1; then
  openbox --sm-disable >"$artifact_dir/openbox.log" 2>&1 &
  wm_pid=$!
  wm_ready=false
  for _ in {1..50}; do
    if xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'; then
      wm_ready=true; break
    fi
    kill -0 "$wm_pid" 2>/dev/null || break
    sleep 0.1
  done
  if [[ "$wm_ready" != true ]]; then
    printf 'openbox did not become the WM; delivering WM_DELETE_WINDOW directly.\n' >&2
    stop_pid "$wm_pid"; wm_pid=""
    close_via="wm-delete-clientmessage"
  fi
else
  close_via="wm-delete-clientmessage"
fi
printf 'close_path=%s\n' "$close_via" | tee "$artifact_dir/close-path.txt"

if [[ "$close_via" == "wm-alt-f4" ]]; then
  # openbox advertises _NET_SUPPORTING_WM_CHECK before it has finished managing
  # the already-mapped window and grabbing its Alt+F4 binding. Wait for the
  # managed WM_STATE first, then retry the close request if a keypress raced
  # the grab (the client stays alive and the next attempt lands).
  for _ in {1..50}; do
    if xprop -id "$window_id" WM_STATE 2>/dev/null | grep -q 'Normal'; then
      break
    fi
    sleep 0.1
  done
  for _ in 1 2 3; do
    xdotool windowfocus --sync "$window_id" 2>/dev/null || true
    xdotool key --clearmodifiers Alt+F4 2>/dev/null || true
    for _ in {1..20}; do
      client_alive || break 2
      sleep 0.1
    done
  done
else
  # xdotool windowclose is NOT used here on purpose. It issues XDestroyWindow,
  # which tears the window out from under GTK without delivering WM_DELETE_WINDOW:
  # the client logs "GdkWindow ... unexpectedly destroyed" and never exits, so the
  # test would report a hang that the product does not have. Send the real protocol
  # ClientMessage instead - the same message a window manager delivers on Alt+F4.
  python3 - "$window_id" <<'WM_DELETE'
import ctypes, ctypes.util, sys

class XClientMessageEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("l", ctypes.c_long * 5)]

class XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xclient", XClientMessageEvent),
                ("pad", ctypes.c_long * 24)]

lib = ctypes.util.find_library("X11")
if lib is None:
    sys.exit("libX11 not found; cannot deliver WM_DELETE_WINDOW")
xlib = ctypes.CDLL(lib)
xlib.XOpenDisplay.restype = ctypes.c_void_p
xlib.XInternAtom.restype = ctypes.c_ulong
xlib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
xlib.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                            ctypes.c_long, ctypes.POINTER(XEvent)]
xlib.XFlush.argtypes = [ctypes.c_void_p]
xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]

dpy = xlib.XOpenDisplay(None)
if not dpy:
    sys.exit("cannot open DISPLAY to deliver WM_DELETE_WINDOW")
wid = int(sys.argv[1])
ev = XEvent()
ev.xclient.type = 33  # ClientMessage
ev.xclient.send_event = 1
ev.xclient.display = dpy
ev.xclient.window = wid
ev.xclient.message_type = xlib.XInternAtom(dpy, b"WM_PROTOCOLS", 0)
ev.xclient.format = 32
ev.xclient.l[0] = xlib.XInternAtom(dpy, b"WM_DELETE_WINDOW", 0)
ev.xclient.l[1] = 0  # CurrentTime
if not xlib.XSendEvent(dpy, wid, 0, 0, ctypes.byref(ev)):
    xlib.XCloseDisplay(dpy)
    sys.exit("XSendEvent failed")
xlib.XFlush(dpy)
xlib.XCloseDisplay(dpy)
print(f"WM_DELETE_WINDOW ClientMessage delivered to window {wid}")
WM_DELETE
fi
app_finished=false
for _ in {1..100}; do
  if ! client_alive; then app_finished=true; break; fi
  sleep 0.1
done
if [[ "$app_finished" != true ]]; then
  printf 'Client did not exit within 10s of the WM close request.\n' >&2
  cat "$artifact_dir/client.log" >&2 2>/dev/null || true
  exit 1
fi
set +e
wait "$app_pid"
app_status="$?"
set -e
app_pid=""
stop_pid "$strace_pid"
strace_pid=""
printf 'client_exit_status=%s\n' "$app_status" | tee "$artifact_dir/client-exit.txt"
[[ "$app_status" == 0 ]] || exit "$app_status"

if xdotool getwindowname "$window_id" >"$artifact_dir/window-after-close.txt" 2>&1; then
  printf 'X11 window %s still exists after the process exited.\n' "$window_id" >&2
  exit 1
fi
grep -Fq 'BadWindow' "$artifact_dir/window-after-close.txt" || {
  printf 'Could not confirm the X11 window was destroyed with the process.\n' >&2
  cat "$artifact_dir/window-after-close.txt" >&2
  exit 1
}
printf 'window_destroyed_with_client=true\n' | tee -a "$artifact_dir/client-exit.txt"

# ===========================================================================
# What this lane did NOT verify, and why. Recorded so nobody reads a green X11
# lane as proof of the interaction contract.
# ===========================================================================
cat >"$artifact_dir/not-run.txt" <<'NOT_RUN'
Checks carried over from the previous version of this script that CANNOT run
against the inert production binary, with the specific reason for each.

Root cause affecting every item below: the production build replaces gui_test.c
with gui_runtime_prod.c, where mr_runtime_emit() is an empty function, and compiles
gui_window.c with MR_GUI_PRODUCTION, which erases getenv/fprintf/fputs/fflush. The
binary therefore emits no CI_* marker and no stderr diagnostic of any kind.

NOT RUN — menu / popup interaction
  CI_MENU root=N open=true, CI_POPUP kind=root|language|clean, CI_LANGUAGE_MENU
  These assertions observed the emit channel only. There is no process-external
  signal that identifies which popup menu is open, so no substitute is possible
  here without adding instrumentation to the production binary (out of scope:
  scripts/ci and .github only).
  The same menu contract is exercised against the CI binary by
  scripts/ci/p2c-settings-xvfb.sh, which does emit.

NOT RUN — layout and locale assertions
  CI_LAYOUT_GROUP index=0..2 locale=en|zh-CN with title_y/rule_y/row0..2, CI_LOCALE,
  CI_DRAW width=325.0 height=357.0, CI_WINDOW_SIZE_POLICY, CI_MAIN_BACKGROUND,
  CI_MAIN_CONTENT_INSET, CI_THEME.
  All were string assertions on the emit channel. The window geometry contract above
  partially covers the same ground from outside, but text layout cannot be verified
  this way.

NOT RUN — group selection / collapse
  CI_GROUP_SELECT, CI_GROUP_COLLAPSE.
  Interaction result was only observable via emit.

NOT RUN — injected sampling-failure sequence
  CI_SAMPLE_FAILURE_TRIGGER consumed=1, CI_MEMORY_ERROR, CI_MEMORY_INVALIDATED,
  CI_DRAW_SAMPLE state=unavailable, plus the before/after screenshot pixel diff.
  The injection trigger itself was read through an environment variable, and
  MR_GUI_PRODUCTION erases getenv() entirely, so the trigger cannot be delivered
  to this binary at all. This is a build-level removal, not a test weakness.

NOT RUN — mock authorizer / clean simulation matrix
  Seven scenarios (success, authorization-cancelled, authorization-failed,
  helper-failed, helper-unsupported, uncertain, authorization-signalled) driven
  through MEMREDUCT_CI_CLEAN_SIMULATION and MEMREDUCT_CI_MOCK_*, with
  CI_CLEAN_SIM stage=* assertions.
  Same reason: every MEMREDUCT_CI_* environment read is compiled out of the
  production binary, so the mock bridge can never be activated in it.

NOT RUN — keyboard focus traversal
  CI_FOCUS item=*, CI_CLEAN_CONFIRM_FOCUS choice=cancel.
  Focus changes were only surfaced through emit.

Still covered from outside the process by this lane, and therefore asserted:
  the window exists, is viewable, carries the product title, advertises
  WM_DELETE_WINDOW, matches the geometry contract, actually rendered pixels,
  stayed mapped for the whole residency window, and exited 0 when asked to close.
NOT_RUN
printf 'not_run_sections=%s\n' "$(grep -c '^NOT RUN' "$artifact_dir/not-run.txt")" \
  | tee -a "$artifact_dir/not-run.txt"

{
  printf 'PASS: production UI window mapped under a private real X11 server, rendered, '
  printf 'survived %ss residency and exited 0 on WM close.\n' "$residency_seconds"
  printf 'Marker channel is stubbed out by construction and was sampled as a bonus only.\n'
  printf 'Interaction/layout/failure-injection checks are listed as NOT RUN in not-run.txt '
  printf 'and are exercised against the CI binary by scripts/ci/p2c-settings-xvfb.sh.\n'
} | tee "$artifact_dir/result.txt"

sha256sum "$artifact_dir"/*.png 2>/dev/null | sed "s#$artifact_dir/##" \
  >"$artifact_dir/screenshots-sha256.txt" || true