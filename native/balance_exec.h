/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * The unprivileged execute path for balanced clean (Issue #12).
 *
 * Discovering that this needs no privilege is the point of this file. On a
 * host where the `memory` controller is delegated to the user session, every
 * `app-*.scope` under the user's own slice has a `memory.reclaim` owned by that
 * user with mode 0200. Measured on the target host: uid 1000 can open it
 * O_WRONLY and write, for its own scopes and for other apps' scopes alike.
 *
 * So the balanced clean does NOT go through pkexec, does NOT need a Polkit
 * action, and does NOT touch the cross-process helper. It opens one exact
 * scope directory by fd, verifies that the scope belongs to the caller's uid,
 * and writes the measured-safe form to it.
 *
 * What that comes with, and what this file therefore refuses:
 *   - writing to another app's scope affects that whole scope, so the caller
 *     must have named that scope explicitly. No path here enumerates and picks.
 *   - the kernel may still take anonymous pages if the caller omits the
 *     parameter, so the parameter is mandatory and non-negotiable.
 *   - a scope can disappear between the plan and the run, so the fd is opened
 *     once and the identity re-checked against it.
 */
#ifndef MEMREDUCT_BALANCE_EXEC_H
#define MEMREDUCT_BALANCE_EXEC_H

#include <stdint.h>

#include "balance_reclaim.h"

enum mr_bal_exec_status {
    MR_BAL_EXEC_OK = 0,
    MR_BAL_EXEC_PARTIAL = 1,
    MR_BAL_EXEC_STOPPED = 2,
    MR_BAL_EXEC_REFUSED = 3,
    MR_BAL_EXEC_NOT_DELEGATED = 4,
    MR_BAL_EXEC_WRONG_OWNER = 5,
    MR_BAL_EXEC_BAD_REQUEST = 6
};

/* Why a run stopped, distinct from the planner's reasons because this layer
 * sees different failures (ownership, delegation) than the policy does. */
enum mr_bal_exec_stop {
    MR_BAL_EXEC_STOP_NONE = 0,
    MR_BAL_EXEC_STOP_NO_COLD_PAGES = 1,
    MR_BAL_EXEC_STOP_STALL = 2,
    MR_BAL_EXEC_STOP_ERROR = 3,
    MR_BAL_EXEC_STOP_BUDGET_MET = 4,
    /* D2 three-signal guard, appended (the GUI maps stops by name, never by
     * number). These fire AFTER a batch: the machine's answer to the work we
     * just did, not a prediction about the next write. */
    MR_BAL_EXEC_STOP_REFAULT = 5,
    MR_BAL_EXEC_STOP_LOW_YIELD = 6,

    /* R10, appended only: mr_bal_exec_run_on_fd drives the reclaim runner
     * (mr_bal_reclaim_run, native/balance_reclaim.h MR_BAL_STOP_*), whose
     * stop enum grew independently. The two enums collide on numbers (reclaim
     * 3/4 are unsupported/error; exec 3/4 are error/budget_met), so run_on_fd
     * now TRANSLATES reclaim stops into this exec vocabulary at the boundary
     * instead of raw-copying them. Before R10 a reclaim error stop (4)
     * surfaced here as budget_met (4) and the GUI announced a successful
     * reclaim for a failed one.
     *
     * Translation contract (mr_bal_exec_translate_reclaim_stop in
     * balance_exec.c):
     *   reclaim 0,1,2,5,6  -> same number, same meaning (the shared prefix
     *                         both enums grew from);
     *   reclaim 3 unsupported -> UNSUPPORTED below (NOT folded into ERROR:
     *                         unsupported is not a kernel error, it is the
     *                         fail-closed refusal of an absent or unwritable
     *                         memory.reclaim, a different answer that wants
     *                         its own name);
     *   reclaim 4 error    -> ERROR (the collision this whole block fixes);
     *   reclaim 7..14      -> GLOBAL_PSI_ABSOLUTE..EAGAIN_UNVERIFIABLE below,
     *                         one new exec value per reclaim value, same
     *                         name, same meaning as the reclaim enum says;
     *   anything else      -> UNKNOWN below, never a guessed meaning.
     *
     * This block is append-only like the rest of the enum: 0..6 keep their
     * meaning exactly, and consumers map stops by name, never by number. */
    MR_BAL_EXEC_STOP_UNSUPPORTED = 7,
    /* Same conditions as the identically named MR_BAL_STOP_* values in
     * native/balance_reclaim.h, reached through run_on_fd: */
    MR_BAL_EXEC_STOP_GLOBAL_PSI_ABSOLUTE = 8,  /* psi_some >= the absolute ceiling */
    MR_BAL_EXEC_STOP_LOCAL_PSI_UNAVAILABLE = 9, /* target's memory.pressure unreadable, fail closed */
    MR_BAL_EXEC_STOP_ZRAM_COST = 10,            /* zram compr growth passed the cost limit */
    MR_BAL_EXEC_STOP_SWAP_IO = 11,              /* pswpin+pswpout rate passed the I/O limit */
    MR_BAL_EXEC_STOP_MEASUREMENT_UNAVAILABLE = 12, /* a counter the run judges itself by went unreadable */
    MR_BAL_EXEC_STOP_EAGAIN_ASK_UNMET = 13,     /* kernel refused, target counters did not drop */
    MR_BAL_EXEC_STOP_EAGAIN_PARTIAL_RECLAIMED = 14, /* kernel refused, partial reclaim measured */
    MR_BAL_EXEC_STOP_EAGAIN_UNVERIFIABLE = 15,  /* kernel refused, counters unreadable: unknown */
    /* A stop value outside the reclaim vocabulary arrived at the boundary.
     * Append-only enums make this possible in principle; the honest answer
     * is a dedicated unknown, never silence and never a guessed meaning. */
    MR_BAL_EXEC_STOP_UNKNOWN = 16
};

/* D2-validated guard defaults (docs/D2_RECLAIM_STRATEGY_AND_DATA_MODEL.md
 * section 2). The bridge installs these when it builds the config; 0 in a
 * caller-built config keeps a signal off. In the header because the bridge
 * and the executor are separate translation units. */
#define MR_BAL_EXEC_REFAULT_LIMIT_BYTES (32ull * 1024ull * 1024ull)
#define MR_BAL_EXEC_MIN_YIELD_CENTI 2000u

struct mr_bal_exec_config {
    uint64_t budget_bytes;
    uint64_t batch_bytes;
    uint32_t max_batches;
    uint32_t psi_stop_centi;
    /* The verified owning uid. A scope owned by anyone else is refused before
     * a single byte is written, even when the file happens to be writable. */
    uint32_t expected_uid;
    /* How long to wait after the last write before reading the steady state,
     * in milliseconds. 0 skips the wait, and then settled_gain_bytes comes
     * back -1 (not measured) rather than 0 (measured nothing). Thirty seconds
     * is the ADR-0009 number: the gain from a reclaim collapses within a
     * minute, so anything shorter is still inside the spike. */
    int64_t settle_ms;
    /* ---- D2 three-signal guard (appended; callers that memset(0) keep the
     * pre-guard behaviour exactly, because 0 disables a signal rather than
     * arming it) ----
     *
     * Parameters validated by the D2 A/B experiments
     * (docs/D2_RECLAIM_STRATEGY_AND_DATA_MODEL.md section 2): ① PSI some
     * absolute ceiling 10% = 1000 centi (already carried by psi_stop_centi,
     * checked after every batch as well as before), ② per-batch
     * workingset_refault/pgrefault delta over 32 MiB means the pages we just
     * dropped are coming straight back, ③ a batch that moved less than 20%
     * of what it requested has no marginal benefit — continuing would only
     * generate EAGAINs and pressure.
     *
     * 0 disables a signal; a disabled signal is a documented gap, never a
     * passed check. Neither value changes what this layer is ALLOWED to
     * reclaim: the scope/ownership/caps gates are untouched. */
    uint64_t refault_limit_bytes;
    uint32_t min_yield_centi;
};

struct mr_bal_exec_result {
    int64_t status;
    int64_t stop_reason;
    uint64_t requested_bytes;
    uint64_t accepted_bytes;
    uint32_t batches_attempted;
    uint32_t batches_accepted;
    uint32_t batches_rejected;
    /* Bytes observed leaving the scope during a batch the kernel rejected.
     * EAGAIN does not mean "nothing was reclaimed"; it means the request was
     * not fully satisfied. Kept separate from accepted_bytes so the GUI can
     * say "X requested, Y accepted, Z reclaimed by a partial answer". */
    uint64_t observed_on_reject_bytes;
    int32_t error_code;
    int64_t scope_current_before;
    int64_t scope_current_after;
    int64_t scope_anon_before;
    int64_t scope_anon_after;
    int64_t scope_file_before;
    int64_t scope_file_after;
    /* ---- honest measurement (Q17 follow-up, 2026-11-26) ----
     *
     * A run reports THREE deltas, never one, because they disagree and only
     * one of them is what the user keeps:
     *
     *   peak_gain_bytes    the best MemAvailable seen just after the writes.
     *                      A transient. Measured on this host: an idle control
     *                      run that writes nothing at all still produces peaks
     *                      of 20-195 MiB, so a peak under ~200 MiB proves
     *                      nothing on its own. Never present it as "freed".
     *   settled_gain_bytes MemAvailable delta after settle_ms. This is the
     *                      number that describes what is left. MAY BE
     *                      NEGATIVE, and must be shown with its sign.
     *   zram_delta_compressed_bytes / zram_delta_used_bytes
     *                      what the run cost in compressed memory. A POSITIVE
     *                      value is a COST (anon pages pushed into zram), not
     *                      a gain, and must never be added to the two above.
     *
     * Units: bytes. An unmeasured field is -1, never 0, so a caller can never
     * mistake "not measured" for "measured zero".
     */
    int64_t available_before;
    int64_t available_after;
    int64_t peak_gain_bytes;
    int64_t settled_gain_bytes;
    int64_t zram_delta_compressed_bytes;
    int64_t zram_delta_used_bytes;
    int64_t psi_before_centi;
    int64_t psi_after_centi;
    int64_t psi_peak_centi;
    int64_t settle_ms;
    /* ---- D2 guard transcript (appended; what the guard SAW, separate from
     * what it DECIDED — the stop_reason above names the decision) ----
     * Unmeasured is -1, never 0, like every other field here. */
    /* workingset_refault/pgrefault delta of the most recent batch, in bytes.
     * -1 when the kernel does not expose a refault counter for the scope
     * (refault unmonitored, never "no refault"). */
    int64_t guard_refault_delta_bytes;
    /* Sum of the per-batch refault deltas over the whole run, or -1 when
     * unmonitored. */
    int64_t guard_refault_total_bytes;
    /* What the most recent batch moved, as a share of what it requested, in
     * hundredths of a percent. -1 when no batch completed to measure. */
    int64_t guard_yield_centi;
};

/* Open one app scope directory read-only. Returns a directory fd, or -1 with
 * errno set. The caller closes it. The name must be a bare scope name: a path
 * separator, a dot-dot, or a leading slash is refused. */
int mr_bal_exec_open_scope(const char *scope_root, const char *scope_name);

/* Is `memory.reclaim` present and writable by this process for this scope?
 * Checks the fd's owner against expected_uid first. Returns an
 * enum mr_bal_exec_status. */
int64_t mr_bal_exec_probe(int scope_fd, uint32_t expected_uid);

/* Run the batches. Same write form as the privileged path
 * ("<bytes> swappiness=0"), same sticky stop, no fallback. */
int mr_bal_exec_run(int scope_fd, const struct mr_bal_exec_config *config,
                    struct mr_bal_exec_result *out);

/* How many app scopes the caller can actually reclaim in. Returns a count and
 * writes up to `cap` scope names into a flat buffer, each NUL-terminated, so
 * Zamak's scalar FFI can read them by index. Only scopes whose control file is
 * present AND owned by expected_uid are listed: anything else would be offered
 * and then refused, which teaches the user nothing. */
#define MR_BAL_SCOPE_NAME_MAX 128u
int64_t mr_bal_exec_list_scopes(const char *scope_root, uint32_t expected_uid,
                                char *names, uint32_t cap);

/* Name of the i-th listed scope, or "" when out of range. */
const char *mr_bal_exec_scope_name(int64_t index);

/* R17: recursive leaf-scope discovery for the product clean path.  Returns
 * relative paths under the user's app.slice (for example
 * "app-graphical.slice/app-Hyprland-gtk-launch-....scope").  The caller's own
 * cgroup and harness/fixture scopes are excluded. */
int64_t mr_bal_exec_list_scopes_tree(const char *scope_root,
                                     uint32_t expected_uid,
                                     char *names, uint32_t cap);
const char *mr_bal_exec_tree_scope_name(int64_t index);
int mr_bal_exec_open_scope_rel(const char *scope_root, const char *rel);

/* A short, human-readable app name derived from an `app-*.scope` name:
 * `app-com.google.Chrome-2701326.scope` becomes `com.google.Chrome`. Returns a
 * static buffer; do not free. */
const char *mr_bal_exec_app_label(const char *scope_name);

/* ---- session target -------------------------------------------------------
 *
 * An app scope is the right unit for "this application", but it is the wrong
 * unit for "free memory": measured on this host, the largest app scope held
 * 107 MiB of file pages while the user session held 1592 MiB. A product whose
 * whole purpose is reclaiming memory must be able to address the larger thing.
 *
 * The session target is the user's own systemd session cgroup, which this uid
 * owns and may write. It is NOT the root cgroup: that one is root-only, and
 * reaching for it would mean privilege the balanced path does not need. */
int mr_bal_exec_open_session(const char *session_path);
int64_t mr_bal_exec_session_probe(int fd, uint32_t expected_uid);
/* Translate a reclaim-runner stop (MR_BAL_STOP_* in native/balance_reclaim.h)
 * into this executor's MR_BAL_EXEC_STOP_* vocabulary. Explicit per-value
 * table — the two enums collide on numbers, so this is never arithmetic.
 * Unknown reclaim values become MR_BAL_EXEC_STOP_UNKNOWN, never a guess.
 * Exported so tests can pin every mapping value-by-value. */
int64_t mr_bal_exec_translate_reclaim_stop(int64_t reclaim_stop);
int64_t mr_bal_exec_run_on_fd(int fd, const struct mr_bal_run_config *config,
                              struct mr_bal_exec_result *out);

/* Where this user's session cgroup is, derived from /proc/self/cgroup by
 * walking up to the `user@UID.service` component. Returns "" when the process
 * is not inside such a session, which is the honest answer for a container. */
const char *mr_bal_exec_session_root(void);

/* File-page bytes charged to the session cgroup, or -1. */
int64_t mr_bal_exec_session_file_bytes(int fd);

const char *mr_bal_exec_status_name(int64_t status);
const char *mr_bal_exec_stop_name(int64_t stop);

#endif /* MEMREDUCT_BALANCE_EXEC_H */
