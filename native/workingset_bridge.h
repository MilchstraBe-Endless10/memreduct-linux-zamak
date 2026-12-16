/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * workingset_bridge — unprivileged GUI bridge to the Q18-C workingset helper.
 *
 * WHY A SECOND BRIDGE
 * -------------------
 * async_crossproc.c owns the cross-process PAGEOUT helper (text protocol,
 * argv of decimal numbers). The Q18-C workingset helper is a different
 * contract: one fixed verb (--request), the request as a fixed-size struct on
 * stdin, the reply as a fixed-size struct on stdout, with an exact-protocol
 * gate in both directions. Sharing one bridge would make one protocol's rules
 * leak into the other's, so this module mirrors async_crossproc's *shape*
 * (single flight, no retry, trusted-path checks) while keeping the two
 * contracts apart.
 *
 * SECURITY SHAPE (mirrors async_crossproc.c, one run in flight, no retry):
 *   - The GUI never holds privilege. This module is the only place that
 *     spawns the privileged workingset helper, and it does so through pkexec
 *     with a literal argv: one fixed helper path, the one fixed verb
 *     "--request". No shell, no path from input, no alternate action.
 *   - The helper path is opened component-by-component with O_NOFOLLOW and
 *     every parent directory must be root-owned, not group/other-writable,
 *     before a byte of it is scanned for the protocol marker.
 *   - The installed binary must carry the exact protocol marker string; an
 *     older install is refused as incompatible, never executed.
 *   - The child's stdout is drained into a fixed buffer. The reply struct is
 *     accepted only when the child's exit code and the reply agree, and the
 *     struct's own protocol field must equal MR_WORKINGSET_PROTOCOL_VERSION.
 *   - Nothing retries: an uncertain run stays uncertain. The helper itself
 *     re-derives every identity field from /proc and pkexec's reported uid,
 *     so a wrong digest in the request fails closed (IDENTITY_CHANGED), which
 *     is the safe direction.
 *
 * THE DIGESTS ARE COMPUTED HERE, INDEPENDENTLY
 * --------------------------------------------
 * The bridge re-implements the helper's own FNV-1a mapping scan and exe
 * SHA-256 so selection-time numbers and execution-time re-verification are
 * two independent implementations of one contract. If they drift, the helper
 * refuses with IDENTITY_CHANGED (fail-closed), and tests assert byte-equality
 * against the helper's test entry point.
 */
#ifndef MEMREDUCT_WORKINGSET_BRIDGE_H
#define MEMREDUCT_WORKINGSET_BRIDGE_H

#include <stdint.h>

/* Fixed absolute paths. The helper installs to the first; the Polkit action
 * (R8-R1 A6: a DEDICATED action whose exec.path pins this exact path) pins
 * it. Only a test build may override them. */
#define MR_WSBR_PKEXEC "/usr/bin/pkexec"
#define MR_WSBR_HELPER_PATH "/usr/libexec/memreduct-zamak-workingset-helper"
/* R8-R1 (A6): the workingset helper has its OWN action whose exec.path
 * annotation equals MR_WSBR_HELPER_PATH — the pre-R8 arrangement (reusing
 * the crossproc action, whose exec.path points at a different binary) made
 * pkexec fall through to the generic exec fallback instead of a reviewed
 * action. The bridge verifies the policy file exists at preflight. */
#define MR_WSBR_POLICY_PATH \
    "/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy"

/* Protocol version. Must equal MR_WORKINGSET_PROTOCOL_VERSION (declared in
 * workingset_helper.h); enforced by _Static_assert in the bridge, same pattern
 * as async_crossproc.c. */
#define MR_WSBR_PROTOCOL_VERSION 1

/* R8-R1 (A4): the approved non-zero production reserve, mirrored from the
 * helper's own floor (workingset_helper.h). One constant, two enforcement
 * points: the GUI passes it, the helper refuses anything smaller. */
#define MR_WORKSET_RESERVE_FLOOR_BYTES MR_WORKINGSET_RESERVE_BYTES_MIN

/* Start results. Nonnegative means a child was spawned. */
enum mr_wsbr_start {
    MR_WSBR_START_OK = 0,
    MR_WSBR_START_BUSY = 1,
    MR_WSBR_START_BAD_REQUEST = 2,
    MR_WSBR_START_LAUNCH_FAILED = 3
};

/* Poll results. Negative values are nonterminal. */
enum mr_wsbr_poll {
    MR_WSBR_POLL_IDLE = -2,
    MR_WSBR_POLL_RUNNING = -1,
    MR_WSBR_POLL_ACCEPTED = 0,
    MR_WSBR_POLL_PARTIAL = 1,
    MR_WSBR_POLL_REFUSED = 2,
    MR_WSBR_POLL_WRONG_OWNER = 3,
    MR_WSBR_POLL_TARGET_GONE = 4,
    MR_WSBR_POLL_IDENTITY_CHANGED = 5,
    MR_WSBR_POLL_UNSUPPORTED = 6,
    MR_WSBR_POLL_BUDGET_REFUSED = 7,
    MR_WSBR_POLL_PRESSURE_REFUSED = 8,
    MR_WSBR_POLL_IO_ERROR = 9,
    MR_WSBR_POLL_BAD_REQUEST = 10,
    MR_WSBR_POLL_AUTH_UNATTRIBUTED = 11,
    MR_WSBR_POLL_LAUNCH_FAILED = 12,
    MR_WSBR_POLL_OUTCOME_UNKNOWN = 13,
    MR_WSBR_POLL_REFUSED_LOCAL = 14,
    MR_WSBR_POLL_AUTH_CANCELLED = 15,
    MR_WSBR_POLL_AUTH_FAILED = 16,
    MR_WSBR_POLL_CANCELLED_UNKNOWN = 17
};

/* Why our own pre-checks refused, readable through mr_wsbr_local_refusal(). */
enum mr_wsbr_local_reason {
    MR_WSBR_LOCAL_NONE = 0,
    MR_WSBR_LOCAL_BAD_PID = 1,
    MR_WSBR_LOCAL_BAD_START_TIME = 2,
    MR_WSBR_LOCAL_BAD_BUDGET = 3,
    MR_WSBR_LOCAL_NOT_INSTALLED = 4,
    MR_WSBR_LOCAL_NOT_ENABLED = 5,
    MR_WSBR_LOCAL_BAD_IDENTITY = 6,
    MR_WSBR_LOCAL_HELPER_PROTOCOL = 7,
    MR_WSBR_LOCAL_BAD_DIGEST = 8
};

/* Preflight: is the installed chain present and protocol-compatible right
 * now? Read-only stat + marker scan, nothing executed. */
enum mr_wsbr_preflight {
    MR_WSBR_PREFLIGHT_READY = 0,
    MR_WSBR_PREFLIGHT_NEED_HELPER = 1,
    MR_WSBR_PREFLIGHT_HELPER_PROTOCOL = 2,
    MR_WSBR_PREFLIGHT_NEED_PKEXEC = 3
};

/* Whether this build may reach the privileged path at all. Separate from
 * preflight: a fully installed chain still cannot be used by a build compiled
 * with the capability switched off. */
int64_t mr_wsbr_enabled(void);

int64_t mr_wsbr_preflight(void);

/* Re-derive the identity digests the user reviewed, from the same sources the
 * helper will re-check against. exe_sha256 fills 32 bytes; mapping_digest is
 * the FNV-1a over the eligible ranges. Both return 0 on success, -1 when the
 * source data cannot be read (caller must refuse, never send a guess). */
int64_t mr_wsbr_compute_identity(int64_t pid, uint8_t exe_sha256[32],
                                 uint64_t *mapping_digest);

/* Start one workingset reclaim for exactly this immutable selection.
 * exe_digest is the 32-byte SHA-256 of the resolved exe path; scope_hash and
 * region_digest both take the FNV-1a mapping digest (the helper accepts
 * either field, the bridge sends both as the same value). Returns an
 * mr_wsbr_start value. */
int64_t mr_wsbr_start(int64_t pid, int64_t start_time, int64_t uid,
                      const uint8_t *exe_digest, uint64_t scope_hash,
                      uint64_t region_digest, int64_t max_bytes,
                      int64_t max_batches, int64_t reserve_bytes);

/* Poll the running child. Returns an mr_wsbr_poll value. Safe to call when
 * idle, which answers MR_WSBR_POLL_IDLE. */
int64_t mr_wsbr_poll(void);

/* Ask only the spawned pkexec child to stop. A successful signal request is
 * not proof that authorization or helper execution had not already completed. */
int64_t mr_wsbr_cancel(void);

/* ---------------------------------------------------------------------------
 * Selection snapshot — the scalar GUI contract.
 *
 * Zamak FFI moves scalars, so the 32-byte exe digest never crosses it. At
 * selection time the GUI pins one pid; the bridge derives start_time, uid,
 * the exe SHA-256 and the FNV-1a mapping digest into a static slot. At start
 * time every field is re-derived from /proc and compared against the slot;
 * any drift refuses locally (bad_identity) before pkexec is launched. -1
 * from any reader means no valid snapshot is pinned.
 * ------------------------------------------------------------------------- */
void mr_wsbr_snapshot_clear(void);
int64_t mr_wsbr_snapshot_select(int64_t pid);
int64_t mr_wsbr_snapshot_pid(void);
int64_t mr_wsbr_snapshot_start_time(void);
int64_t mr_wsbr_snapshot_uid(void);
int64_t mr_wsbr_snapshot_mapping_digest(void);
int64_t mr_wsbr_snapshot_start(int64_t max_bytes, int64_t max_batches,
                               int64_t reserve_bytes);

/* Fields of the most recent finished run. All valid only after poll returned
 * a terminal value; before that they read 0 and must not be shown. */
int64_t mr_wsbr_result_status(void);
int64_t mr_wsbr_result_requested_bytes(void);
int64_t mr_wsbr_result_advised_bytes(void);
int64_t mr_wsbr_result_accepted_bytes(void);
int64_t mr_wsbr_result_batches_attempted(void);
int64_t mr_wsbr_result_batches_accepted(void);
int64_t mr_wsbr_result_batches_rejected(void);
int64_t mr_wsbr_result_mem_available_before_kib(void);
int64_t mr_wsbr_result_mem_available_before_valid(void);
int64_t mr_wsbr_result_mem_available_after_kib(void);
int64_t mr_wsbr_result_mem_available_after_valid(void);
int64_t mr_wsbr_result_psi_before_centi(void);
int64_t mr_wsbr_result_psi_after_centi(void);
int64_t mr_wsbr_result_stopped_by_pressure(void);
int64_t mr_wsbr_result_pressure_reason(void);
int64_t mr_wsbr_result_error_code(void);
int64_t mr_wsbr_result_exit_code(void);
int64_t mr_wsbr_result_signal(void);

/* R8-R1 (A4): the approved non-zero production reserve the GUI passes to
 * every workingset start; the helper enforces the same floor itself. */
int64_t mr_workingset_reserve_bytes(void);

#endif /* MEMREDUCT_WORKINGSET_BRIDGE_H */
