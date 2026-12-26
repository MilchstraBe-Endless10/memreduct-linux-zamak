/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * workingset_helper — INTERFACE DESIGN ONLY. Nothing here is implemented,
 * installed, or called. See docs/Q18-C-WORKINGSET-HELPER-DESIGN.md.
 *
 * WHY THIS FILE EXISTS
 * --------------------
 * Q18 asks for the design of a fixed, root-owned, short-lived, least-privilege
 * helper for anonymous-page reclaim, without installing it. This header is the
 * contract a future implementation must satisfy; the .c that implements it does
 * not exist in this tree on purpose (see ADR-0007's "unknown state" warning).
 *
 * WHAT IT MUST NOT BECOME
 * -----------------------
 *   - It must not accept a command, an executable path, a cgroup path, or an
 *     offset supplied by the GUI. Every identifier is verified by the helper
 *     before use, and the set of actions is a closed enum.
 *   - It must not run as a long-lived daemon holding privileges. One request,
 *     one process, then exit.
 *   - It must not become a general "reclaim anything" tool: the target must be
 *     one of the caller's own processes or the caller's own app scope.
 *
 * The GUI keeps no privilege. It asks pkexec to run this helper, the user
 * authorises interactively, and the helper re-derives everything it needs from
 * the kernel rather than trusting the caller's strings.
 */
#ifndef MEMREDUCT_WORKINGSET_HELPER_H
#define MEMREDUCT_WORKINGSET_HELPER_H

#include <stdint.h>

/* Protocol version. Bumped whenever the request or reply layout changes; the
 * installer and the GUI must agree on it exactly, the same way
 * MR_XPROC_PROTOCOL_VERSION gates the cross-process helper today. */
#define MR_WORKINGSET_PROTOCOL_VERSION 1

/* Embedded protocol marker. The installer and the GUI preflight scan the
 * helper binary for this exact string before staging or launching it, the
 * same way MR_XPROC_PROTOCOL_MARKER gates the cross-process helper. The
 * protocol channel itself is binary (one request struct in, one reply struct
 * out), so the marker must live in .rodata instead of riding on stdout. */
#define MR_WORKINGSET_PROTOCOL_STRINGIFY_INNER(value) #value
#define MR_WORKINGSET_PROTOCOL_STRINGIFY(value) MR_WORKINGSET_PROTOCOL_STRINGIFY_INNER(value)
#define MR_WORKINGSET_PROTOCOL_MARKER \
    "MR_WORKINGSET_PROTOCOL_ABI=" MR_WORKINGSET_PROTOCOL_STRINGIFY(MR_WORKINGSET_PROTOCOL_VERSION) ";"

/* Everything the helper can be asked to do. A closed enum: no strings, no
 * flags, no "mode" integers that mean something different per caller. */
enum mr_workingset_action {
    /* Reclaim anonymous pages of ONE process by pidfd + MADV_PAGEOUT.
     * The helper re-validates identity before touching anything. */
    MR_WS_ACTION_PROCESS = 1,
    /* Ask the kernel to reclaim a whole app scope through its cgroup v2
     * memory.reclaim control. The helper proves scope ownership first. */
    MR_WS_ACTION_SCOPE = 2,
};

/* Outcome codes. Every failure the helper can report has its own value so the
 * GUI can say what actually happened instead of "failed". */
enum mr_workingset_status {
    MR_WS_OK = 0,
    MR_WS_BAD_REQUEST = 1,          /* structurally invalid, nothing was done */
    MR_WS_WRONG_OWNER = 2,          /* target does not belong to the caller */
    MR_WS_TARGET_GONE = 3,          /* pid/start-time no longer matches */
    MR_WS_IDENTITY_CHANGED = 4,     /* exe or scope changed since selection */
    MR_WS_NOT_DELEGATED = 5,        /* memory.reclaim not delegated to the proxy */
    MR_WS_UNSUPPORTED_KERNEL = 6,   /* process_madvise or MADV_PAGEOUT absent */
    MR_WS_BUDGET_REFUSED = 7,       /* request exceeded the hard ceiling */
    MR_WS_PRESSURE_REFUSED = 8,     /* see §"pressure gate" in the design doc */
    MR_WS_PARTIAL = 9,              /* some batches accepted, then stopped */
    MR_WS_IO_ERROR = 10,            /* a syscall failed mid-run */
    /* R8-R1 (A2/A3): fail-closed telemetry. The run refused to write, or
     * stopped mid-run, because safety evidence was missing/unreadable —
     * never reinterpreted as 0 or "no pressure". */
    MR_WS_MEASUREMENT_UNAVAILABLE = 11, /* zero writes: required evidence
                                         * (MemAvailable / swap / PSI / vmstat)
                                         * was unreadable or corrupt */
    /* R8-R3 (A): a process_madvise call returned LESS than the batch asked
     * for (short), or zero. The kernel processed only part of (or none of)
     * the submitted region. The un-processed remainder is NOT retried (the
     * no-auto-retry safety principle stands) and NOT silently skipped: the
     * run stops and reports this state. The shortfall is always visible as
     * advised_bytes - accepted_bytes. */
    MR_WS_SHORT_RETURN = 12,
};

/* ---------------------------------------------------------------------------
 * The request.
 *
 * The caller fills this in, but the helper treats every field as a CLAIM to be
 * re-verified, never as an instruction to be trusted. The comment on each field
 * says how it is checked.
 * ------------------------------------------------------------------------- */
struct mr_workingset_request {
    uint32_t protocol;      /* must equal MR_WORKINGSET_PROTOCOL_VERSION */
    uint32_t action;        /* enum mr_workingset_action */

    /* --- target identity ------------------------------------------------- */
    int64_t  pid;           /* PROC: opened via pidfd_open; must still be alive
                             *       and still be owned by caller_uid */
    int64_t  start_time;    /* PROC: /proc/<pid>/stat field 22 must match, so a
                             *       recycled pid is refused */
    uint32_t caller_uid;    /* PROC/SCOPE: must equal the uid pkexec reports for
                             *       the invoking user; the helper never reads
                             *       uid from the request alone */

    /* PROC only: the executable the user reviewed. Compared against
     * /proc/<pid>/exe after opening the pidfd. */
    uint8_t  exe_digest[32];   /* SHA-256 of the resolved exe path */
    uint8_t  exe_digest_valid; /* 0 = not supplied; helper then refuses PROC mode
                                *     rather than skipping the check */

    /* PROC only: the mapping digest the GUI showed the user, so a process that
     * re-mapped between selection and execution is refused instead of quietly
     * reclaiming a different set of pages. */
    uint64_t scope_hash;    /* digest over the eligible mapping ranges */
    uint64_t region_digest;

    /* SCOPE only: which app scope. The helper derives the cgroup path itself
     * from its own proc root and validates the name shape; it never accepts a
     * path from the caller. */
    char     app_scope[64]; /* must match ^app-[A-Za-z0-9._-]+$ and resolve to a
                             * scope owned by caller_uid */

    /* --- budget ---------------------------------------------------------- */
    uint64_t max_bytes;     /* hard ceiling. Clamped to
                             * MR_WORKINGSET_MAX_BYTES_HARD; a larger request is
                             * refused with MR_WS_BUDGET_REFUSED, not silently
                             * reduced */
    uint32_t max_batches;   /* bounded loop count, clamped to
                             * MR_WORKINGSET_MAX_BATCHES */
    uint32_t reserve_bytes; /* the helper stops early if MemAvailable would drop
                             * below this. Enforced inside the helper, not by
                             * the GUI */
};

/* ---------------------------------------------------------------------------
 * The reply.
 *
 * Reports what the kernel accepted, not what was hoped for. advised_bytes and
 * accepted_bytes are separated because MADV_PAGEOUT returning success means the
 * call was accepted, NOT that the pages were reclaimed -- the GUI must not
 * present the difference as reclaimed RAM.
 * ------------------------------------------------------------------------- */
struct mr_workingset_reply {
    uint32_t status;            /* enum mr_workingset_status */
    uint32_t protocol;
    int64_t  error_code;        /* errno of the first failure, 0 if none */

    uint64_t requested_bytes;   /* echoed back after clamping */
    uint64_t advised_bytes;     /* pages handed to MADV_PAGEOUT */
    uint64_t accepted_bytes;    /* what the syscall reported as accepted */

    uint32_t batches_attempted;
    uint32_t batches_accepted;
    uint32_t batches_rejected;

    /* Before/after snapshots taken by the helper itself, so the GUI never has
     * to trust its own sampling for an attribution claim. */
    uint64_t mem_available_before_kib;
    uint64_t mem_available_after_kib;
    uint64_t psi_some_avg300_before_centi;
    uint64_t psi_some_avg300_after_centi;

    /* 1 when this run was refused or stopped by a pressure gate; the GUI must
     * surface the reason rather than showing a zero result as "nothing to do". */
    uint8_t  stopped_by_pressure;
    uint8_t  pressure_reason;   /* see enum mr_workingset_pressure_reason */
    /* R8-R1 (A2): per-snapshot validity. 0 means the reading FAILED and the
     * numeric field is meaningless — the GUI must show "unavailable", never
     * "0 KiB". Repurposed from the former reserved[6] block (same bytes,
     * same struct size, ABI layout unchanged). */
    uint8_t  mem_available_before_valid;
    uint8_t  mem_available_after_valid;
    uint8_t  psi_before_valid;
    uint8_t  psi_after_valid;
    uint8_t  reserved[2];
};

/* Why a run stopped early. Kept as an enum so the GUI text can be specific. */
enum mr_workingset_pressure_reason {
    MR_WS_PRESSURE_NONE = 0,
    MR_WS_PRESSURE_ZRAM_NEAR_FULL = 1,   /* swap device >= threshold */
    MR_WS_PRESSURE_DISK_SWAP_ACTIVE = 2, /* measurable swap-in traffic on a
                                          * non-zram device */
    MR_WS_PRESSURE_PSI_HIGH = 3,         /* some avg300 above threshold */
    MR_WS_PRESSURE_MEMAVAIL_FLOOR = 4,   /* reserve_bytes would be breached */
    /* R8-R1 (A3): telemetry that a safety gate DEPENDS ON was unreadable or
     * corrupt. Refusal, never a skip. */
    MR_WS_PRESSURE_TELEMETRY_UNAVAILABLE = 5,
};

/* ---------------------------------------------------------------------------
 * Hard limits. Compile-time constants on purpose: the helper must not let a
 * caller raise its own ceiling.
 * ------------------------------------------------------------------------- */
#define MR_WORKINGSET_MAX_BYTES_HARD   (1024ULL * 1024ULL * 1024ULL)  /* 1 GiB */
#define MR_WORKINGSET_MAX_BATCHES      64u
#define MR_WORKINGSET_BATCH_BYTES      (64ULL * 1024ULL * 1024ULL)    /* 64 MiB */
/* R8-R1 (A7): the effective per-run ceiling of the wsbr bridge is the GUI's
 * own batch schedule (8 batches x 64 MiB = 512 MiB). A budget above this can
 * never execute — the GUI must not offer or display one as if it could. */
#define MR_WORKINGSET_RUN_CEILING_BYTES (8u * MR_WORKINGSET_BATCH_BYTES)
/* R8-R1 (A4): the production floor reserve. The GUI must pass a non-zero
 * reserve; the helper refuses a zero reserve rather than letting the caller
 * waive the system's own headroom. 512 MiB on the 16 GiB-class targets this
 * product addresses (>= 3.1% of RAM), and it is a FLOOR the helper enforces
 * itself from its own MemAvailable reads — the caller cannot waive it. */
#define MR_WORKINGSET_RESERVE_BYTES_MIN (512ULL * 1024ULL * 1024ULL)
/* Bridge-side alias (the bridge includes this header via the helper header
 * or defines its own mirror — kept as the same value by _Static_assert). */
#ifndef MR_WORKSET_RESERVE_FLOOR_BYTES
#define MR_WORKSET_RESERVE_FLOOR_BYTES MR_WORKINGSET_RESERVE_BYTES_MIN
#endif

/* ---------------------------------------------------------------------------
 * MGLRU read-only age estimate — OPTIONAL, PROBE-ONLY
 *
 * Lived experience: pre-5.19 kernels or kernels with MGLRU disabled have no
 * /sys/kernel/mm/lru_gen, so the interface must report "unsupported" rather
 * than guessing. Where the directory DOES exist (measured on this machine:
 * kernel 7.2.15-omarchy, CONFIG_LRU_GEN=y, min_ttl_ms=1000), sysfs exposes
 * only `enabled` and `min_ttl_ms` — no per-generation age readout — so the
 * probe answers UNREADABLE even though the path exists. It is declared here so
 * a future kernel that exposes a read-only generations channel can be used
 * without changing the request layout.
 *
 * This is an ESTIMATE for the GUI to display next to a candidate. It must never
 * be used to widen what the helper will touch: the reclaim set stays the one the
 * user reviewed, whether or not an age estimate is available.
 * ------------------------------------------------------------------------- */
enum mr_workingset_mglru_state {
    MR_WS_MGLRU_UNSUPPORTED = 0,   /* path absent -> say so, do not infer */
    MR_WS_MGLRU_AVAILABLE = 1,     /* generations readable */
    MR_WS_MGLRU_UNREADABLE = 2,    /* present but not readable by this user */
};

struct mr_workingset_mglru_age {
    uint32_t state;          /* enum mr_workingset_mglru_state */
    uint32_t generation;     /* newest generation observed, 0 if unknown */
    uint64_t oldest_ts_ms;   /* oldest bucket timestamp, 0 if unknown */
    uint64_t newest_ts_ms;   /* newest bucket timestamp, 0 if unknown */
    /* Deliberately no per-page data: this is a coarse display aid, not an
     * interface for selecting pages. */
};

/* ---------------------------------------------------------------------------
 * Functions a future implementation must provide.
 *
 * Declared, not defined. Adding a definition of any of these to this tree would
 * be the "implementation" Q18 explicitly defers, and would also require the
 * install and polkit work that is out of scope here.
 * ------------------------------------------------------------------------- */

/* Read the MGLRU age estimate. Pure read; safe to call unprivileged. Implementers
 * must return MR_WS_MGLRU_UNSUPPORTED when /sys/kernel/mm/lru_gen is absent, and
 * must not fall back to debugfs or any other source. */
int mr_workingset_mglru_probe(struct mr_workingset_mglru_age *out);

/* Validate a request WITHOUT performing it. The helper must call this first and
 * refuse on any mismatch; a request that fails validation must cause zero
 * writes. Exposed separately so a "check only" mode can exist without a second
 * code path that could drift from the real one. */
int mr_workingset_validate(const struct mr_workingset_request *req,
                           uint32_t invoking_uid,
                           struct mr_workingset_reply *reply);

/* Run one request. Must:
 *   - re-open the target from its own identifiers (pidfd_open, /proc/<pid>/stat),
 *     never from anything the caller passed as a path;
 *   - re-check uid, start_time, exe digest and scope hash immediately before the
 *     first write;
 *   - honour max_bytes / max_batches / reserve_bytes as ceilings it cannot raise;
 *   - stop and report MR_WS_PRESSURE_REFUSED when a pressure gate trips, rather
 *     than making the symptom worse;
 *   - exit after one request.
 */
int mr_workingset_run(const struct mr_workingset_request *req,
                      uint32_t invoking_uid,
                      struct mr_workingset_reply *reply);

#endif /* MEMREDUCT_WORKINGSET_HELPER_H */