#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Negative self-test for the production UI lane.
#
# WHY THIS EXISTS
# ---------------
# scripts/ci/p2b-production-xvfb.sh claims it cannot go green falsely. That claim
# was only ever checked by hand, once, during the original rewrite (2026-11-26).
# A hand-run check is evidence about one afternoon; it is not a regression test.
# If someone loosens the geometry band, drops the render threshold, or points the
# lane at the wrong binary, nothing in CI notices -- the lane just keeps passing.
#
# This script makes the claim falsifiable on every run: it points the REAL lane at
# targets that are wrong in exactly one way, and asserts the lane rejects each.
#
# HOW IT AVOIDS BECOMING THE PROBLEM IT GUARDS AGAINST
# ----------------------------------------------------
# The failures are produced by the target, never by editing the lane's expectations.
# No environment variable here can widen a band, relax a threshold, or skip a check;
# the lane is invoked with its contract untouched and its real assertions do the
# rejecting. A bypass switch would be the very hole this file exists to close.
#
# COST
# ----
# Scenes A and B exit before any X server starts (a few hundred ms each). Scenes C,
# D and E start a private Xvfb and a real GTK client; E sits out the lane's full
# 60 s window-search deadline. Measured end-to-end on this machine: ~90 s.
#
# WHERE IT RUNS
# -------------
# As its own workflow job, not as an optional lane inside p2b-production-xvfb.sh.
# Reasons: (1) it needs the opposite of what the production lane needs -- a wrong
# binary rather than the real one -- so folding it in would mean two modes in one
# script, which is how lanes grow bypass switches; (2) a separate job gives the
# negative evidence its own artifacts and its own red/green line, so a broken
# self-test cannot be mistaken for a broken product lane; (3) the production lane
# stays a clean statement of the product contract.
#
# USAGE
#   bash scripts/ci/p2b-negative-selftest.sh [--keep]
#   --keep  leave the scratch directory in place for inspection
#
# EXIT
#   0  every scene was rejected with its expected status
#   1  at least one scene was accepted, or was rejected for the wrong reason
#   2  prerequisites missing (the tool is not broken, the runner is)

set -Eeuo pipefail
PS4='+ $LINENO: '
set -x

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
lane="$root/scripts/ci/p2b-production-xvfb.sh"

keep=0
[[ "${1:-}" == "--keep" ]] && keep=1

work="$(mktemp -d "${RUNNER_TEMP:-/tmp}/memreduct-p2b-negative.XXXXXX")"
chmod 0700 "$work"

cleanup() {
  local status="$?"
  trap - EXIT INT TERM
  if (( keep == 0 )); then
    rm -rf -- "$work"
  else
    printf 'Kept scratch directory: %s\n' "$work"
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---------------------------------------------------------------------------
# Prerequisites. A missing compiler or GTK3 header is an environment gap, not a
# product failure, so it is reported as exit 2 and never as a silent skip: a
# self-test that quietly does nothing is worse than no self-test.
# ---------------------------------------------------------------------------
[[ -f "$lane" ]] || { printf 'Missing lane under test: %s\n' "$lane" >&2; exit 2; }
for cmd in cc pkg-config Xvfb xdotool xprop import identify xdpyinfo; do
  command -v "$cmd" >/dev/null || { printf 'Missing prerequisite: %s\n' "$cmd" >&2; exit 2; }
done
pkg-config --exists gtk+-3.0 || {
  printf 'Missing gtk+-3.0 development files; the misfit targets cannot be built.\n' >&2
  exit 2
}
[[ "$(id -u)" != 0 ]] || {
  printf 'The negative self-test must run as an unprivileged user.\n' >&2
  exit 2
}

# ---------------------------------------------------------------------------
# The misfit targets.
#
# Two programs, both deliberately unsuitable as production:
#   ci_target   carries the CI test symbols the lane must reject on sight
#   misfit      a real GTK window that can be told to get one contract wrong:
#               PROBE_BLANK  never draws           -> render check must fail
#               PROBE_WIDTH  wrong toplevel width  -> geometry check must fail
#               PROBE_TITLE  wrong title           -> window lookup must fail
# The draw callback fills the whole allocation with a colour ramp, so shrinking
# the window still yields plenty of colours: only the geometry assertion can
# trip. Getting this wrong the first time made scene D pass for the wrong reason.
# ---------------------------------------------------------------------------
cat >"$work/ci_target.c" <<'CI_TARGET_C'
#include <gtk/gtk.h>
/* The lane greps nm output for this prefix and refuses the binary. */
void mr_gui_test_marker(void) {}
int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    GtkWidget *win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(win), "Mem Reduct");
    gtk_window_set_default_size(GTK_WINDOW(win), 337, 415);
    gtk_widget_show_all(win);
    gtk_main();
    return 0;
}
CI_TARGET_C

cat >"$work/misfit.c" <<'MISFIT_C'
#include <gtk/gtk.h>
#include <stdlib.h>

static gboolean on_draw(GtkWidget *w, cairo_t *cr, gpointer unused) {
    (void)unused;
    GtkAllocation a;
    gtk_widget_get_allocation(w, &a);
    if (getenv("PROBE_BLANK")) {
        cairo_set_source_rgb(cr, 0.12, 0.12, 0.12);
        cairo_paint(cr);
        return FALSE;
    }
    /* Fill the entire allocation, whatever size it is. */
    for (int i = 0; i < 16; i++) {
        cairo_set_source_rgb(cr, i / 16.0, (15 - i) / 16.0, ((i * 5) % 16) / 16.0);
        cairo_rectangle(cr, 0, i * a.height / 16.0, a.width, a.height / 16.0 + 1);
        cairo_fill(cr);
    }
    return FALSE;
}

int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    const char *title = getenv("PROBE_TITLE") ? getenv("PROBE_TITLE") : "Mem Reduct";
    int w = getenv("PROBE_WIDTH") ? atoi(getenv("PROBE_WIDTH")) : 337;
    int h = getenv("PROBE_HEIGHT") ? atoi(getenv("PROBE_HEIGHT")) : 415;
    GtkWidget *win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(win), title);
    gtk_window_set_default_size(GTK_WINDOW(win), w, h);
    gtk_window_set_decorated(GTK_WINDOW(win), FALSE);
    GtkWidget *da = gtk_drawing_area_new();
    g_signal_connect(da, "draw", G_CALLBACK(on_draw), NULL);
    gtk_container_add(GTK_CONTAINER(win), da);
    g_signal_connect(win, "destroy", G_CALLBACK(gtk_main_quit), NULL);
    gtk_widget_show_all(win);
    gtk_main();
    return 0;
}
MISFIT_C

gtk_flags="$(pkg-config --cflags --libs gtk+-3.0)"
cc "$work/ci_target.c" -o "$work/ci_target" $gtk_flags
cc "$work/misfit.c" -o "$work/misfit" $gtk_flags
printf 'built ci_target=%s misfit=%s\n' \
  "$(sha256sum "$work/ci_target" | cut -c1-16)" \
  "$(sha256sum "$work/misfit" | cut -c1-16)"

# ---------------------------------------------------------------------------
# Scenes.
#
# Each scene names the exit status it must see AND a message that must appear,
# so a scene cannot pass because the lane fell over for an unrelated reason.
# That distinction is the whole point: "it failed" is not "it caught this".
# ---------------------------------------------------------------------------
pass=0
fail=0
declare -a summary=()

# run_scene <name> <expected_status> <expected_message> [KEY=VALUE ...] -- <target>
run_scene() {
  local name="$1" want_status="$2" want_msg="$3"
  shift 3
  local -a env_pairs=()
  while [[ "${1:-}" != "--" ]]; do env_pairs+=("$1"); shift; done
  shift
  local target="$1"

  local log="$work/$name.log"
  local status=0

  set +e
  env "${env_pairs[@]}" \
      ARTIFACT_DIR="$work/artifacts-$name" \
      bash "$lane" "$target" >"$log" 2>&1
  status=$?
  set -e

  local produced=no
  if grep -qF -- "$want_msg" "$log"; then produced=yes; fi

  if [[ "$status" == "$want_status" && "$produced" == yes ]]; then
    printf 'scene %-10s PASS  exit=%s  evidenced: %s\n' "$name" "$status" "$want_msg"
    summary+=("$name	pass	exit=$status	$want_msg")
    pass=$(( pass + 1 ))
  else
    printf 'scene %-10s FAIL  exit=%s (want %s)  message_seen=%s (want %s)\n' \
      "$name" "$status" "$want_status" "$produced" "$want_msg" >&2
    summary+=("$name	fail	exit=$status	want=$want_status	message_seen=$produced")
    fail=$(( fail + 1 ))
    printf -- '--- %s log tail ---\n' "$name" >&2
    tail -25 "$log" >&2 || true
  fi
}

# A: a CI test build must never be mistaken for the production build.
#    Rejected before any X server exists, by symbol inspection alone.
run_scene ci-binary-as-production 1 \
  'carries CI test symbols; it is not the production build' \
  UNUSED_PLACEHOLDER=1 -- "$work/ci_target"

# B: a missing executable is a setup error, not a product verdict -- exit 2.
run_scene production-missing 2 \
  'Production executable missing' \
  UNUSED_PLACEHOLDER=1 -- "$work/absent-binary"

# C: a window that maps, matches the geometry, and never draws.
run_scene blank-render 1 \
  'distinct colours; the GTK draw callback did not run' \
  PROBE_BLANK=1 -- "$work/misfit"

# D: a window that draws correctly at the wrong width.
run_scene wrong-geometry 1 \
  '!= contract' \
  PROBE_WIDTH=300 -- "$work/misfit"

# E: a window with the wrong title is not the product window at all.
run_scene wrong-title 1 \
  'no viewable' \
  'PROBE_TITLE=Wrong Title' -- "$work/misfit"

# ---------------------------------------------------------------------------
# Report.
# ---------------------------------------------------------------------------
{
  printf '# p2b negative self-test\n'
  printf '# The lane under test: scripts/ci/p2b-production-xvfb.sh\n'
  printf '# Each scene feeds a target that is wrong in exactly one way and asserts\n'
  printf '# that the real lane rejects it for that reason specifically.\n'
  printf 'scene\tresult\texit\tevidence\n'
  for line in "${summary[@]}"; do printf '%s\n' "$line"; done
  printf 'total=%s passed=%s failed=%s\n' "$(( pass + fail ))" "$pass" "$fail"
} | tee "$work/negative-selftest.txt"

if (( fail > 0 )); then
  printf '\n%d of %d negative scenes did not behave as required.\n' \
    "$fail" "$(( pass + fail ))" >&2
  printf 'The production lane can now go green on input it is supposed to reject.\n' >&2
  exit 1
fi

printf '\nAll %d negative scenes were rejected for the stated reason.\n' "$pass"
printf 'The production lane still refuses what it claims to refuse.\n'