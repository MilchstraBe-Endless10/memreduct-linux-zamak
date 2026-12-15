/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * File-first reclaim backend (Issue #12, balanced-clean, line B).
 *
 * Maps the Windows Mem Reduct actions onto what Linux actually offers, and
 * refuses the mappings that do not exist:
 *
 *   Windows working set trim   -> process_madvise(MADV_PAGEOUT) on a pinned
 *                                 target (crossproc_helper.c, unchanged here)
 *   Windows file cache clean   -> cgroup v2 memory.reclaim with swappiness=0
 *                                 against one exact app scope (this file)
 *   Windows standby list clean -> no Linux equivalent. Not emulated.
 *   Windows modified list WB   -> no Linux equivalent (writeback is per-page,
 *                                 not a list we can drop). Not emulated.
 *
 * The global /proc/sys/vm/drop_caches is deliberately NOT one of these. It
 * drops every cache on the machine including other users' and the page cache
 * the kernel is actively using, which is the opposite of "balanced".
 *
 * Two hard rules this file exists to enforce:
 *   1. swappiness=0 support is detected, never assumed. When the kernel
 *      rejects it the answer is "unsupported", never a silent retry with the
 *      plain byte count, because that plain form may push anonymous pages out.
 *   2. Once a run stops, no further batch is issued. The stop is sticky.
 */
#ifndef MEMREDUCT_BALANCE_RECLAIM_H
#define MEMREDUCT_BALANCE_RECLAIM_H

#include <stdint.h>

/* How the kernel answered the swappiness question for this scope. */
enum mr_bal_caps {
    MR_BAL_CAPS_UNKNOWN = 0,
    MR_BAL_CAPS_FILE_ONLY = 1,     /* "N swappiness=0" accepted: file pages only */
    MR_BAL_CAPS_NO_SWAPPINESS = 2, /* kernel/scope rejects the parameter */
    MR_BAL_CAPS_UNAVAILABLE = 3    /* no memory.reclaim at all */
};

/* Why a run stopped. Kept local so this backend stays independent of the
 * planner's enum: the two files are developed and reviewed separately and the
 * integrator joins them, so a shared enum would couple the branches. */
enum mr_bal_stop {
    MR_BAL_STOP_NONE = 0,
    MR_BAL_STOP_NO_COLD_PAGES = 1,
    MR_BAL_STOP_STALL_RISING = 2,
    MR_BAL_STOP_UNSUPPORTED = 3,
    MR_BAL_STOP_ERROR = 4,
    /* D2 strategy B (pressure-adaptive). New values appended only: the
     * planner and GUI map these by name, never by number. */
    MR_BAL_STOP_REFAULT = 5,
    MR_BAL_STOP_LOW_YIELD = 6,
    /* D2-B (issue #33): the two PSI signals must be attributable apart. */
    /* Global /proc/pressure/memory some avg10 >= psi_stop_centi, checked
     * before a write or re-checked after a batch. The machine is objecting;
     * no further batch is issued. The absolute line is never widened by the
     * local signal. */
    MR_BAL_STOP_GLOBAL_PSI_ABSOLUTE = 7,
    /* psi_rise_centi is enabled but the target cgroup's memory.pressure is
     * missing, unreadable, malformed or has no "some" line. Fail closed:
     * the round is refused before any real write (or before the next one,
     * mid-round). A missing reading is NEVER folded into 0. */
    MR_BAL_STOP_LOCAL_PSI_UNAVAILABLE = 8,
    /* R7 smart reclaim: cost guards. Both are STOP-ONLY conditions: they
     * can end a run sooner, never start one, never enlarge a batch, and
     * both fail CLOSED when their reading is missing while armed (a
     * missing reading is unknown, never a zero cost). Values appended
     * only; every consumer maps stops by name, never by number.
     *
     * ZRAM_COST: the round's cumulative zram compr_data_size growth
     * passed zram_cost_limit_bytes. Compression is a COST, not a gain:
     * the pages a swappiness=0 run pushed into zram are RAM spent, and
     * past the limit the run is moving the pressure somewhere worse.
     * The same name also covers the fail-closed refusal when the guard
     * is armed and mm_stat cannot be read.
     * SWAP_IO: the per-batch swap-in+out rate (pswpin+pswpout pages per
     * second, sampled across the batch window) passed
     * swap_io_limit_pages_per_s — the machine is already hauling pages
     * to and from swap, and our next write would be a third competitor
     * for that I/O. Same fail-closed rule on /proc/vmstat reads. */
    MR_BAL_STOP_ZRAM_COST = 9,
    MR_BAL_STOP_SWAP_IO = 10,
    /* R8 executor fixes, appended only (the R7 contract: consumers map
     * stops by name, never by number; existing values 0..10 keep their
     * meaning exactly).
     *
     * MEASUREMENT_UNAVAILABLE: a counter the run needs to judge its own
     * work (the scoped file charge, or workingset_refault_file while the
     * refault guard is armed) became unreadable mid-round or was unreadable
     * before the first batch. Fail closed: no zero is fabricated, no batch
     * is sized on an invisible yield, and no further request is submitted
     * after the one already in flight — the same discipline as the armed
     * but unreadable cost guards.
     *
     * The three EAGAIN states replace nothing: EAGAIN was and still is
     * "the ask was not met in full, stop, never retry". What is new is
     * that the report says which of the three things actually happened,
     * instead of folding all of them into no_cold_pages:
     *   EAGAIN_ASK_UNMET        the request was refused and the target
     *                           counters did not drop by the observed
     *                           threshold — nothing measurable moved;
     *   EAGAIN_PARTIAL_RECLAIMED the request was refused but the target
     *                           file+anon charge still dropped by at least
     *                           MR_BAL_EAGAIN_DELTA_MIN_BYTES across the
     *                           batch window — a partial reclaim happened
     *                           and is reported as one, not as success;
     *   EAGAIN_UNVERIFIABLE     the counters needed to tell the two apart
     *                           could not be read — the honest answer is
     *                           "unknown", never a fabricated either.
     * All three are terminal for the round exactly as no_cold_pages was:
     * the stop is sticky, no automatic retry follows. */
    MR_BAL_STOP_MEASUREMENT_UNAVAILABLE = 11,
    MR_BAL_STOP_EAGAIN_ASK_UNMET = 12,
    MR_BAL_STOP_EAGAIN_PARTIAL_RECLAIMED = 13,
    MR_BAL_STOP_EAGAIN_UNVERIFIABLE = 14
};

enum mr_bal_run_status {
    MR_BAL_RUN_OK = 0,
    MR_BAL_RUN_PARTIAL = 1,       /* some batches accepted, then we stopped */
    MR_BAL_RUN_STOPPED = 2,       /* a stop condition fired before any batch */
    MR_BAL_RUN_UNSUPPORTED = 3,   /* file-first cannot be done safely here */
    MR_BAL_RUN_NO_SCOPE = 4,      /* the scope fd is not a usable cgroup */
    MR_BAL_RUN_BAD_REQUEST = 5    /* caller asked for something unbounded */
};

struct mr_bal_run_config {
    /* Total request budget for this run. Never a promise of freed memory. */
    uint64_t budget_bytes;
    /* Per-batch size. Small batches are the whole point: a single 512 MiB
     * write is one large synchronous reclaim, N small ones can stop early. */
    uint64_t batch_bytes;
    uint32_t max_batches;
    /* Stop when PSI some-rate exceeds this, in hundredths of a percent. */
    uint32_t psi_stop_centi;
    /* Stop when this many bytes of the budget were accepted. */
    int32_t stop_on_budget;
};

/* A missing PSI reading, reported inside the uint32_t event fields below.
 * Deliberately not 0: an unavailable reading is unknown, never "calm". */
#define MR_BAL_PSI_VALUE_UNKNOWN UINT32_MAX

/* One PSI decision of a run. source: 1 global, 2 local.
 * kind: 1 sample, 2 stop-decision, 3 shrink-decision. */
struct mr_bal_psi_event {
    uint32_t batch_index;    /* batch the reading belongs to; 0 = 写前 */
    uint8_t source;
    uint8_t kind;
    uint32_t value_centi;    /* MR_BAL_PSI_VALUE_UNKNOWN = unavailable */
    uint32_t threshold_centi;
};

#define MR_BAL_PSI_EVENTS_MAX 16

struct mr_bal_run_result {
    int64_t status;
    int64_t caps;
    uint64_t requested_bytes;  /* what we asked the kernel to consider */
    uint64_t accepted_bytes;   /* what the kernel answered per batch, summed */
    uint32_t batches_attempted;
    uint32_t batches_accepted;
    uint32_t batches_rejected;
    int32_t error_code;        /* first errno, 0 when none */
    int32_t stopped_early;     /* 1 when a stop condition fired */
    int64_t stop_reason;       /* enum mr_bal_stop value describing the stop */
    /* D2-B telemetry (issue #33), additive at the end for FFI stability.
     * -1 means "not observed": a missing reading is unknown, never 0. */
    int64_t global_psi_last_centi;       /* last global sample, -1 unknown */
    int64_t local_psi_round_start_centi; /* cgroup baseline, -1 unknown */
    int64_t local_psi_last_centi;        /* last cgroup sample, -1 unknown */
    int64_t local_psi_available;         /* 1 when the cgroup file was readable */
    /* D2-B final contract (issue #33): executor-level stop attribution.
     * psi_local_* carry the round's cgroup-local baseline; stop_psi_* name
     * the sample that fired the stop. A missing sample is
     * MR_BAL_PSI_VALUE_UNKNOWN (uint32_t cannot hold -1), never 0. */
    int32_t psi_local_round_start_centi; /* -1 = 未知/不可用 */
    uint8_t psi_local_available;         /* 基线读成功 = 1 */
    uint8_t stop_psi_source;             /* 0 无, 1 global, 2 local */
    uint32_t stop_psi_value_centi;       /* 触发停止时的采样值 */
    uint32_t stop_psi_threshold_centi;   /* 触发停止时被比较的阈值 */
    uint32_t stop_batch_index;           /* 触发停止时的批次序号（0=写前） */
    /* PSI decision log of this run, oldest first: every local sample, the
     * pre-write global sample, and the stop/shrink decisions taken on them.
     * Full after MR_BAL_PSI_EVENTS_MAX entries: further events are dropped
     * (the count stops growing), the run itself never crashes. */
    struct mr_bal_psi_event psi_events[MR_BAL_PSI_EVENTS_MAX];
    uint32_t psi_event_count;
    /* R7 cost-guard telemetry, appended at the end for FFI stability.
     * -1 = not observed, never 0 (the same -1-means-unknown convention as
     * the PSI fields above). */
    int64_t zram_compr_delta_bytes; /* round-cumulative compr growth */
    int64_t swap_io_pages_per_s;    /* peak per-batch swap rate seen */
    int64_t probe_accept_centi;     /* dynamic-start probe acceptance */
    /* R8, appended for FFI stability. Observed reclaim of the LAST
     * rejected (EAGAIN) batch: the scoped file+anon charge drop across
     * that batch window, in bytes. -1 = unverifiable (the counters could
     * not be read); 0 = readable and nothing moved. The stop reason names
     * which of the three EAGAIN states this number belongs to. */
    int64_t eagain_observed_delta_bytes;
};

/* Probe the scope read-only: does memory.reclaim exist, and does it accept the
 * swappiness parameter? The probe writes zero bytes of request (a 0-byte write
 * is the kernel's own no-op) so it does not reclaim anything. */
int64_t mr_bal_caps_probe(int scope_fd, enum mr_bal_caps *out);

/* Fill the default run configuration for a requested byte budget. */
void mr_bal_run_config_for_budget(uint64_t request_bytes,
                                  struct mr_bal_run_config *out);

/* Run the batches. scope_fd must be an O_RDONLY directory fd of the exact
 * cgroup; this function opens memory.reclaim relative to it with O_NOFOLLOW
 * and never constructs a path from a caller string. */
int mr_bal_reclaim_run(int scope_fd, const struct mr_bal_run_config *config,
                       struct mr_bal_run_result *out);

/* Replaceable write seam.
 *
 * Every reclaim write in this tree goes through this pointer rather than
 * calling write() directly. That is what makes the refusal/guard/cancel
 * branches testable without putting pressure on a real desktop: a test
 * installs a counter, drives the pipeline into the branch it cares about, and
 * asserts that the counter did not advance. A test that had to touch the real
 * control file could only ever observe "something happened", never "nothing
 * happened" — and "no further write" is precisely what these branches promise.
 *
 * NULL means the real write(). */
typedef long (*mr_bal_write_hook)(int fd, const char *text, unsigned long length);
void mr_bal_set_write_hook(mr_bal_write_hook hook);
/* The single write entry point for this tree. balance_exec.c uses it too, so
 * every reclaim write is observable through one counter.
 *
 * Returns bytes written on success, or -1 with errno set. Callers that need to
 * classify the failure must read errno immediately, before any other call. */
ssize_t mr_bal_write(int fd, const char *text, size_t length);
/* The errno of the most recent mr_bal_write failure, or 0. Exists because the
 * write itself returns -1 and the caller cannot always read its own errno
 * reliably across an FFI boundary; classifying EAGAIN must not depend on that. */
int mr_bal_write_errno(void);
/* Forget the previous failure. A caller about to make one write that it needs
 * to classify must clear first, or it will read a failure that belongs to an
 * earlier call. */
void mr_bal_write_errno_clear(void);
/* The errno a hook wants classified, or 0 to use whatever errno the hook left.
 * Needed because the hook returns a long and the caller cannot see the errno a
 * foreign function set on its own thread state reliably. */
void mr_bal_test_set_write_errno(int value);
/* How many writes the production path attempted through the hook. */
long mr_bal_test_write_calls(void);
/* The last text handed to the hook, for order assertions. */
const char *mr_bal_test_last_write(void);
void mr_bal_test_clear_last_write(void);

/* ---- action record: the write itself, not only its errno --------------
 *
 * mr_bal_write_errno() answers "why did it fail"; these answer "what did we
 * hand the kernel, and what did it hand back". They are recorded at the same
 * single write entry point every reclaim write in this tree uses, so they can
 * never describe a write the seam did not see.
 *
 * "Not observed" is spelled -1 / 0 / "not_observed" and is a real answer: it
 * means no write reached the seam, which is exactly what a refusal upstream of
 * the write produces.
 */
/* Requested length in bytes of the most recent write, or -1 when none was
 * attempted in this process. */
long mr_bal_write_last_length(void);
/* What the seam returned: bytes written, or -1 on failure. -1 also when
 * nothing was attempted, so pair it with mr_bal_write_attempted(). */
long mr_bal_write_last_result(void);
/* 1 once any write has gone through the seam since process start. */
int mr_bal_write_attempted(void);
/* ---- bounded per-write log ------------------------------------------- *
 *
 * The record a user copies names every write the round made, so the seam keeps
 * a ring of them (MR_BAL_WRITE_LOG=64, more than the 32-batch ceiling plus the
 * probe). Entries are addressed by absolute index, monotonic for the life of
 * the process; an overwritten index answers "not observed" instead of quietly
 * returning a newer write's data.
 */
/* Total writes the seam has ever seen. Monotonic. */
long mr_bal_write_log_count(void);
/* Text / length / result / errno of absolute entry `index`. Text is "" and the
 * numbers are -1 / 0 when the index is outside the live window. */
const char *mr_bal_write_log_text(long index);
long mr_bal_write_log_length(long index);
long mr_bal_write_log_result(long index);

/* When a write returned. Monotonic milliseconds are for lining the write up
 * with a sample another process took; the wall-clock value only says when that
 * was. 0 means not observed. */
unsigned long long mr_bal_write_log_mono_ms(long index);
long long mr_bal_write_log_wall_unix(long index);
unsigned long long mr_bal_reclaim_mono_ms(void);
long long mr_bal_reclaim_wall_unix(void);
int mr_bal_write_log_errno(long index);
/* Stable class of absolute entry `index`, same names as
 * mr_bal_write_class(); "not_observed" outside the live window. */
const char *mr_bal_write_log_class(long index);

/* Stable class of the most recent write: "accepted" | "short_write" |
 * "eagain" | "einval" | "enomem" | "ebusy" | "eperm" | "eacces" | "enoent" |
 * "eio" | "failed_no_errno" | "failed_other" | "not_observed". Never NULL. */
const char *mr_bal_write_class(void);

/* ---- D2-B cgroup-local PSI (issue #33) -------------------------------- *
 *
 * The adaptive rise guard reads the TARGET cgroup's own memory.pressure
 * (some avg10), not the machine-wide file. Returns 0 with *some_centi
 * filled on success; -1 when the file is missing (ENOENT), unreadable
 * (EACCES), malformed, or has no "some" line — *some_centi is never
 * written on failure, and a missing reading is NEVER folded into 0.
 * The "full" line is ignored. */
int mr_bal_local_psi_some_centi(int scope_fd, uint32_t *some_centi);
/* Test seam mirroring mr_bal_local_psi_some_centi (same 0 / -1 contract).
 * NULL restores the real file read. Only the harness replaces it. */
typedef int (*mr_bal_local_psi_reader)(int scope_fd, uint32_t *some_centi);
void mr_bal_test_set_local_psi_reader(mr_bal_local_psi_reader reader);

/* Render one PSI event for the harness/audit print, as
 * "<batch_index>,<source>,<kind>,<value>,<threshold>" with source/kind in
 * the numeric encoding above and value -1 when the reading was
 * unavailable. Backed by a static buffer: not thread-safe, harness use. */
const char *mr_bal_psi_event_line(const struct mr_bal_psi_event *event);

/* ---- D2-B PSI decision log ------------------------------------------- *
 *
 * Every PSI sample a run took, with its source, value, the threshold it was
 * judged against and the batch index it belongs to, so a stop reason can be
 * audited after the fact. Bounded ring like the write log; "not_observed"
 * outside the live window; a missing reading is value -1 (unknown), never 0.
 * Decisions: "round_start_baseline" | "pre_write_check" | "batch_review".
 */
long mr_bal_psi_log_count(void);
const char *mr_bal_psi_log_source(long index);      /* "global" | "local" */
long long mr_bal_psi_log_value(long index);         /* centi, -1 unknown */
long long mr_bal_psi_log_threshold(long index);     /* centi, -1 n/a */
long mr_bal_psi_log_batch(long index);              /* batch index, -1 n/a */
const char *mr_bal_psi_log_decision(long index);
void mr_bal_test_clear_psi_log(void);

const char *mr_bal_stop_name(int64_t stop);
const char *mr_bal_caps_name(int64_t caps);
const char *mr_bal_run_status_name(int64_t status);

/* ---- D2 strategy B: pressure-adaptive run ----------------------------
 *
 * Same kernel seam, same hard rules as mr_bal_reclaim_run() (probe first,
 * swappiness=0 on every write, no retry after a stop, EAGAIN is "ask not
 * met", never a partial success) but the batch schedule and the between-
 * batch review differ:
 *
 *   - batches start small and shrink under pressure; they never grow;
 *   - each batch is judged on what it MOVED (the scoped file-charge delta)
 *     and what it COST (workingset_refault_file delta), not on the byte
 *     count the kernel accepted;
 *   - three stop signals: PSI some-rate ceiling, refault delta over the
 *     limit, and a per-step yield floor (moved/requested).
 */
struct mr_bal_adaptive_config {
    uint64_t budget_bytes;        /* total request budget, not a promise */
    /* R7: 0 now means DYNAMIC — the run opens with a probe batch at
     * batch_min_bytes and derives the real first-batch size from the
     * probe's measured acceptance (mr_pol_batch_start_probe). Callers
     * that always set a positive batch_start see no change. */
    uint64_t batch_start_bytes;   /* first batch size, 0 = probe-derived */
    uint64_t batch_min_bytes;     /* shrink floor; batches never grow */
    uint32_t max_batches;
    uint32_t psi_stop_centi;      /* absolute PSI some ceiling (1/100 %) */
    uint32_t psi_rise_centi;      /* rise over round start: shrink batch */
    uint64_t refault_limit_bytes; /* per-step workingset_refault delta cap */
    uint32_t min_yield_centi;     /* moved/requested floor (1/100 %) */
    /* R7 cost guards, appended at the end for FFI stability. 0 disables a
     * guard, which keeps every existing caller exactly where it was.
     * zram_cost_limit_bytes: cap on the ROUND-CUMULATIVE zram
     *   compr_data_size growth, in bytes.
     * swap_io_limit_pages_per_s: cap on the per-batch swap-in+out rate,
     *   in pages per second. */
    uint64_t zram_cost_limit_bytes;
    uint64_t swap_io_limit_pages_per_s;
    /* R8 (append-only, appended at the end for FFI stability): size of
     * the dynamic-start PROBE batch, in bytes. The R7 retest measured the
     * probe at batch_min (32 MiB) rejecting wholesale 5 of 8 rounds — a
     * first ask that big lands on "no cold pages" before the schedule can
     * learn anything. A probe smaller than the floor decouples that first
     * learning ask from the shrink floor.
     *   0 = use batch_min_bytes (the exact pre-R8 behaviour; every
     *       existing caller keeps its numbers),
     *   >0 = the probe batch size; MUST be <= batch_min_bytes (a probe
     *       larger than the floor is a misconfiguration and the run
     *       refuses with MR_BAL_RUN_BAD_REQUEST). Whatever the value, the
     *       probe is still bounded by the remaining budget at write time,
     *       and the first real batch it derives is still the ONE
     *       sanctioned size-up in the loop. */
    uint64_t probe_bytes;
};

int mr_bal_reclaim_run_adaptive(int scope_fd,
                                const struct mr_bal_adaptive_config *config,
                                struct mr_bal_run_result *out);

/* Replaceable PSI reader for tests. NULL restores the real /proc read. The
 * real reader stays the production default; only the test harness replaces
 * it, and only in the harness process. */
typedef uint32_t (*mr_bal_psi_reader)(void);
void mr_bal_test_set_psi_reader(mr_bal_psi_reader reader);

/* ---- R7 cost-guard sampling seams ------------------------------------- *
 *
 * Same discipline as the local-PSI seam above: NULL restores the real
 * system read; only a test harness replaces the reader. The real readers
 * answer 0 with the value filled, or -1 when the source is missing,
 * unreadable or malformed — a missing reading is NEVER folded into 0.
 *
 * zram: /sys/block/zram0/mm_stat, compr_data_size (second field), bytes.
 * swap: /proc/vmstat, pswpin and pswpout (cumulative pages). */
typedef int (*mr_bal_zram_reader)(int64_t *compr_bytes);
typedef int (*mr_bal_swap_reader)(int64_t *pswpin_pages, int64_t *pswpout_pages);
void mr_bal_test_set_zram_reader(mr_bal_zram_reader reader);
void mr_bal_test_set_swap_reader(mr_bal_swap_reader reader);
/* The real readers, exported for callers that want the raw numbers. */
int mr_bal_zram_compr_bytes(int64_t *compr_bytes);
int mr_bal_swap_pages(int64_t *pswpin_pages, int64_t *pswpout_pages);

/* The machine's PSI memory some-rate (avg10), in hundredths of a percent.
 * One exported source for both backends: balance_exec.c's between-batch guard
 * and this file's adaptive run must read pressure the same way, or a test
 * fixture could show one layer a calm machine and the other a busy one.
 * Returns 0 when /proc/pressure/memory is unreadable — "no pressure
 * observed", the same honest degradation the readers already had. */
uint32_t mr_bal_psi_some_centi(void);

#endif /* MEMREDUCT_BALANCE_RECLAIM_H */
