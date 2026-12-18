/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * File-first reclaim backend (Issue #12, balanced-clean, line B).
 *
 * Measured on the target host (kernel 7.2.15-1-omarchy, cgroup v2) with a
 * throwaway child cgroup holding ~600 MiB anon and ~0 MiB file cache:
 *
 *   write "128M swappiness=0"  -> EAGAIN, 0 bytes reclaimed, anon unchanged
 *   write "128M"               -> accepted, 128 MiB reclaimed, ALL from anon
 *   write "128M swappiness=200"-> accepted, 128 MiB reclaimed, ALL from anon
 *
 * That is the whole safety argument for this file. The plain byte count does
 * not mean "reclaim cache": on this kernel it means "take whatever is cheapest",
 * and with no file pages present that is the anonymous working set, pushed to
 * swap. swappiness=0 is what restricts it to file pages, and when no file page
 * qualifies the kernel answers EAGAIN instead of silently taking anon.
 *
 * Consequences enforced here:
 *   - every write carries swappiness=0; there is no code path that writes a
 *     bare byte count, not even as a fallback after a rejection;
 *   - EAGAIN is reported as "no eligible file pages", never retried, never
 *     counted as a partial success;
 *   - a stop condition latches: once set, no further batch is issued.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "balance_reclaim.h"
#include "balance_policy.h"

#define MIB (1024ull * 1024ull)

/* The exact control-file name. Never built from a caller string. */
static const char RECLAIM_FILE[] = "memory.reclaim";

/* The write seam is always compiled in: production installs nothing and the
 * pointer stays NULL, which means the real write(). Only the test build had it
 * before, so balance_exec.c could not be covered at all. */
static mr_bal_write_hook hook_fn;
static long hook_calls;
static char hook_last[128];
static int hook_errno;
static int last_write_errno;

/* ---- action record ---------------------------------------------------- *
 *
 * The observation side of the same seam. The write path above already keeps
 * the one thing the refusal branches needed (the last errno); what the GUI
 * could not show was the rest of the write itself: how long the text was, what
 * the kernel returned, and whether that return was a short write rather than a
 * failure. These are recorded here, at the single point every reclaim write in
 * this tree passes through, so no caller has to reconstruct them and none can
 * report a write the seam never saw.
 *
 * Nothing here decides anything: it only remembers. The classification
 * (EAGAIN / EINVAL / short write / other) is a pure function of the values
 * below, exported as mr_bal_write_class() so the test can assert the same
 * mapping the GUI shows.
 */
static long last_write_length;   /* requested length, bytes */
static long last_write_result;   /* what the seam returned: >=0 bytes or -1 */
static int last_write_attempted; /* 1 once any write went through the seam */

/* Per-write log. The record a user copies has to name every write this round
 * made, not just the last one, so the seam keeps a small ring of them. Sized to
 * the largest round this tree can issue (32 batches plus the probe); older
 * entries are overwritten rather than grown, because an unbounded log inside a
 * process that lives as long as the GUI is a leak with no upper bound.
 *
 * Indexed absolutely: entry i has a stable position for the life of the
 * process, and an entry that has been overwritten reports "not observed"
 * instead of silently returning a later write's data.
 */
#define MR_BAL_WRITE_LOG 64
static char write_log_text[MR_BAL_WRITE_LOG][96];
static long write_log_length[MR_BAL_WRITE_LOG];
static long write_log_result[MR_BAL_WRITE_LOG];
static int write_log_errno[MR_BAL_WRITE_LOG];
/* CLOCK_MONOTONIC milliseconds when each write returned, and the same instant
 * on the wall clock. Both are recorded for the same reason the length and errno
 * are: a reader who wants to line a write up with a sample taken by another
 * process needs to know when it happened, and "shortly before I looked" is not
 * a time. 0 means "not observed". */
static unsigned long long write_log_mono_ms[MR_BAL_WRITE_LOG];
static long long write_log_wall_unix[MR_BAL_WRITE_LOG];
static long write_log_total; /* how many writes the seam has ever seen */

unsigned long long mr_bal_reclaim_mono_ms(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (unsigned long long)ts.tv_sec * 1000ull + (unsigned long long)(ts.tv_nsec / 1000000L);
}

long long mr_bal_reclaim_wall_unix(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_REALTIME, &ts) != 0) return 0;
    return (long long)ts.tv_sec;
}

void mr_bal_set_write_hook(mr_bal_write_hook hook) { hook_fn = hook; }
void mr_bal_test_set_write_errno(int value) { hook_errno = value; }
long mr_bal_test_write_calls(void) { return hook_calls; }
const char *mr_bal_test_last_write(void) { return hook_last; }
void mr_bal_test_clear_last_write(void) { hook_last[0] = '\0'; }

ssize_t mr_bal_write(int fd, const char *text, size_t length);

static ssize_t write_via_hook(int fd, const char *text, size_t length)
{
    return mr_bal_write(fd, text, length);
}

/* One entry, recorded by mr_bal_write() after it has the answer. Kept out of
 * the two branches above so both of them record identically: a hook write and a
 * real write are the same event as far as the record is concerned. */
static void write_log_push(const char *text, long length, long result, int error)
{
    long slot = write_log_total % MR_BAL_WRITE_LOG;
    snprintf(write_log_text[slot], sizeof(write_log_text[slot]), "%.95s", text);
    write_log_length[slot] = length;
    write_log_result[slot] = result;
    write_log_errno[slot] = result < 0 ? error : 0;
    write_log_mono_ms[slot] = mr_bal_reclaim_mono_ms();
    write_log_wall_unix[slot] = mr_bal_reclaim_wall_unix();
    write_log_total++;
}

ssize_t mr_bal_write(int fd, const char *text, size_t length)
{
    hook_calls++;
    snprintf(hook_last, sizeof(hook_last), "%.100s", text);
    if (hook_fn != NULL) {
        long result = hook_fn(fd, text, (unsigned long)length);
        int reported = 0;
        if (result < 0 && hook_errno != 0) {
            reported = hook_errno;
            hook_errno = 0;
            errno = reported;
        }
        /* Record the failure before anything else can overwrite errno. Reading
         * hook_errno a second time here was a bug: it had just been cleared, so
         * an injected EAGAIN was recorded as whatever errno happened to hold. */
        last_write_errno = (result < 0) ? (reported ? reported : errno) : 0;
        last_write_length = (long)length;
        last_write_result = result;
        last_write_attempted = 1;
        write_log_push(text, (long)length, result, last_write_errno);
        return (ssize_t)result;
    }
    ssize_t n = write(fd, text, length);
    last_write_errno = (n < 0) ? errno : 0;
    last_write_length = (long)length;
    last_write_result = (long)n;
    last_write_attempted = 1;
    write_log_push(text, (long)length, (long)n, last_write_errno);
    return n;
}

int mr_bal_write_errno(void) { return last_write_errno; }
void mr_bal_write_errno_clear(void) { last_write_errno = 0; }

/* ---- action record accessors ----------------------------------------- */

/* Requested length of the most recent write, or -1 when the seam has not been
 * used at all. -1 is the "not observed" value the record treats as absence. */
long mr_bal_write_last_length(void)
{
    return last_write_attempted ? last_write_length : -1;
}

/* What the seam returned for the most recent write: bytes written on success,
 * -1 on failure. -1 also when nothing was attempted — callers must pair this
 * with mr_bal_write_attempted() before reading a failure out of it. */
long mr_bal_write_last_result(void)
{
    return last_write_attempted ? last_write_result : -1;
}

/* 1 once at least one write has gone through the seam since the process
 * started. Never cleared by the errno reset: "did we ever write" and "why did
 * the last write fail" are different questions. */
int mr_bal_write_attempted(void) { return last_write_attempted; }

/* How many writes the seam has ever seen. Monotonic; a caller that wants "the
 * writes that happened after I started" takes this before and diffs. */
long mr_bal_write_log_count(void) { return write_log_total; }

/* Is absolute index i still inside the ring? 1 when readable. */
static int write_log_live(long index)
{
    if (index < 0 || index >= write_log_total) return 0;
    return index >= write_log_total - MR_BAL_WRITE_LOG;
}

const char *mr_bal_write_log_text(long index)
{
    if (!write_log_live(index)) return "";
    return write_log_text[index % MR_BAL_WRITE_LOG];
}

long mr_bal_write_log_length(long index)
{
    if (!write_log_live(index)) return -1;
    return write_log_length[index % MR_BAL_WRITE_LOG];
}

long mr_bal_write_log_result(long index)
{
    if (!write_log_live(index)) return -1;
    return write_log_result[index % MR_BAL_WRITE_LOG];
}

unsigned long long mr_bal_write_log_mono_ms(long index)
{
    if (!write_log_live(index)) return 0;
    return write_log_mono_ms[index % MR_BAL_WRITE_LOG];
}

long long mr_bal_write_log_wall_unix(long index)
{
    if (!write_log_live(index)) return 0;
    return write_log_wall_unix[index % MR_BAL_WRITE_LOG];
}

int mr_bal_write_log_errno(long index)
{
    if (!write_log_live(index)) return 0;
    return write_log_errno[index % MR_BAL_WRITE_LOG];
}

/* The same classification, for an arbitrary logged write. Kept as one function
 * so the ring and the "most recent" answer can never disagree about what an
 * errno means. */
const char *mr_bal_write_log_class(long index)
{
    if (!write_log_live(index)) return "not_observed";
    long length = write_log_length[index % MR_BAL_WRITE_LOG];
    long result = write_log_result[index % MR_BAL_WRITE_LOG];
    int error = write_log_errno[index % MR_BAL_WRITE_LOG];
    if (result >= 0) return result == length ? "accepted" : "short_write";
    switch (error) {
    case EAGAIN: return "eagain";
    case EINVAL: return "einval";
    case ENOMEM: return "enomem";
    case EBUSY: return "ebusy";
    case EPERM: return "eperm";
    case EACCES: return "eacces";
    case ENOENT: return "enoent";
    case EIO: return "eio";
    default: return error == 0 ? "failed_no_errno" : "failed_other";
    }
}

/* Stable classification of the most recent write, from the values recorded
 * above. Returns a fixed name; never NULL. "not_observed" is a real answer,
 * not a placeholder for "unknown": it means this process never reached the
 * seam, so a refusal upstream of the write is the only possible cause. */
const char *mr_bal_write_class(void)
{
    if (!last_write_attempted) return "not_observed";
    if (last_write_result >= 0) {
        /* A short write is not success. reclaim_once treats it as EIO, and the
         * record must agree with the caller that refused. */
        return last_write_result == last_write_length ? "accepted" : "short_write";
    }
    switch (last_write_errno) {
    case EAGAIN: return "eagain";
    case EINVAL: return "einval";
    case ENOMEM: return "enomem";
    case EBUSY: return "ebusy";
    case EPERM: return "eperm";
    case EACCES: return "eacces";
    case ENOENT: return "enoent";
    case EIO: return "eio";
    default: return last_write_errno == 0 ? "failed_no_errno" : "failed_other";
    }
}

/* ---- D2-B PSI decision log (issue #33) -------------------------------- *
 *
 * Every PSI sample a run took, with the source it came from, the value it
 * read, the threshold it was judged against and the batch index it belongs
 * to, so a stop reason can be audited after the fact instead of inferred.
 * Same bounded absolute-indexed ring as the write log above, for the same
 * reason: an unbounded log inside a process that lives as long as the GUI is
 * a leak with no upper bound.
 *
 * "Not observed" is spelled out per field: source/decision "" and
 * value/threshold/batch -1 outside the live window; a sample that could not
 * be READ is recorded with value -1 (unknown), never 0, and a threshold that
 * does not apply to that decision is -1. batch -1 names the round-start
 * baseline, which belongs to no batch.
 */
#define MR_BAL_PSI_LOG 64
#define MR_BAL_PSI_SOURCE_MAX 8     /* "global" / "local" */
#define MR_BAL_PSI_DECISION_MAX 24  /* longest: "round_start_baseline" */

static char psi_log_source[MR_BAL_PSI_LOG][MR_BAL_PSI_SOURCE_MAX];
static long long psi_log_value[MR_BAL_PSI_LOG];
static long long psi_log_threshold[MR_BAL_PSI_LOG];
static long psi_log_batch[MR_BAL_PSI_LOG];
static char psi_log_decision[MR_BAL_PSI_LOG][MR_BAL_PSI_DECISION_MAX];
static long psi_log_total;

static void psi_log_push(const char *source, long long value,
                         long long threshold, long batch,
                         const char *decision)
{
    long slot = psi_log_total % MR_BAL_PSI_LOG;
    snprintf(psi_log_source[slot], sizeof(psi_log_source[slot]), "%.7s", source);
    psi_log_value[slot] = value;
    psi_log_threshold[slot] = threshold;
    psi_log_batch[slot] = batch;
    snprintf(psi_log_decision[slot], sizeof(psi_log_decision[slot]),
             "%.23s", decision);
    psi_log_total++;
}

long mr_bal_psi_log_count(void) { return psi_log_total; }

/* Is absolute index i still inside the ring? 1 when readable. */
static int psi_log_live(long index)
{
    if (index < 0 || index >= psi_log_total) return 0;
    return index >= psi_log_total - MR_BAL_PSI_LOG;
}

const char *mr_bal_psi_log_source(long index)
{
    if (!psi_log_live(index)) return "";
    return psi_log_source[index % MR_BAL_PSI_LOG];
}

long long mr_bal_psi_log_value(long index)
{
    if (!psi_log_live(index)) return -1;
    return psi_log_value[index % MR_BAL_PSI_LOG];
}

long long mr_bal_psi_log_threshold(long index)
{
    if (!psi_log_live(index)) return -1;
    return psi_log_threshold[index % MR_BAL_PSI_LOG];
}

long mr_bal_psi_log_batch(long index)
{
    if (!psi_log_live(index)) return -1;
    return psi_log_batch[index % MR_BAL_PSI_LOG];
}

const char *mr_bal_psi_log_decision(long index)
{
    if (!psi_log_live(index)) return "";
    return psi_log_decision[index % MR_BAL_PSI_LOG];
}

void mr_bal_test_clear_psi_log(void) { psi_log_total = 0; }

/* ---- per-run PSI event log (final issue #33 contract) ------------------
 *
 * Embedded in the run result, unlike the process-lifetime ring above, so a
 * caller (and the harness print) sees exactly the decisions of THIS run:
 * every PSI sample, and the stop/shrink decision taken on one. Bounded by
 * MR_BAL_PSI_EVENTS_MAX: once full, events are dropped — recording must
 * never crash a reclaim round. */
static void psi_event_push(struct mr_bal_run_result *out, uint32_t batch_index,
                           uint8_t source, uint8_t kind, uint32_t value_centi,
                           uint32_t threshold_centi)
{
    if (out->psi_event_count >= MR_BAL_PSI_EVENTS_MAX) return;
    struct mr_bal_psi_event *event =
        &out->psi_events[out->psi_event_count++];
    event->batch_index = batch_index;
    event->source = source;
    event->kind = kind;
    event->value_centi = value_centi;
    event->threshold_centi = threshold_centi;
}

/* Name the sample that fired the run's stop, so "why did it stop" is
 * answerable without replaying the event log. Non-PSI stops record
 * source 0 and leave the sample fields 0; batch_index is always the
 * number of batches attempted when the stop fired (0 = 写前). */
static void psi_stop_record(struct mr_bal_run_result *out,
                            uint32_t batch_index, uint8_t source,
                            uint32_t value_centi, uint32_t threshold_centi)
{
    out->stop_psi_source = source;
    out->stop_psi_value_centi = value_centi;
    out->stop_psi_threshold_centi = threshold_centi;
    out->stop_batch_index = batch_index;
}

const char *mr_bal_psi_event_line(const struct mr_bal_psi_event *event)
{
    static char line[48];
    if (event == NULL) return "";
    /* A missing reading prints as -1: the -1-means-unknown convention of
     * the ring log, rendered for a uint32_t field that cannot hold it. */
    long long value = event->value_centi == MR_BAL_PSI_VALUE_UNKNOWN
                          ? -1 : (long long)event->value_centi;
    snprintf(line, sizeof(line), "%u,%u,%u,%lld,%u",
             (unsigned)event->batch_index, (unsigned)event->source,
             (unsigned)event->kind, value, event->threshold_centi);
    return line;
}

/* One write, always with swappiness=0. Returns 0 on accept, or the errno. */
static int reclaim_once(int scope_fd, uint64_t bytes, uint32_t *saved_errno)
{
    *saved_errno = 0;
    int fd = openat(scope_fd, RECLAIM_FILE, O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) {
        *saved_errno = (uint32_t)errno;
        return -1;
    }
    /* The parameter order matters: the kernel parses "<bytes> <knobs...>".
     * "swappiness=0 128M" is EINVAL, which was also measured. */
    char value[64];
    int length = snprintf(value, sizeof(value), "%llu swappiness=0",
                          (unsigned long long)bytes);
    if (length <= 0 || (size_t)length >= sizeof(value)) {
        (void)close(fd);
        *saved_errno = (uint32_t)EINVAL;
        return -1;
    }
    /* errno is cleared first: a short write leaves errno untouched, and
     * inheriting a stale value from an earlier call made a truncation look
     * like ENOSYS. */
    errno = 0;
    ssize_t written = write_via_hook(fd, value, (size_t)length);
    int saved = errno;
    (void)close(fd);
    if (written != (ssize_t)length) {
        *saved_errno = (uint32_t)(written < 0 ? saved : EIO);
        return -1;
    }
    return 0;
}

/* Read one key from memory.stat, or -1. */
static int read_scope_stat(int scope_fd, const char *key, uint64_t *out)
{
    int fd = openat(scope_fd, "memory.stat", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    char text[4096];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    size_t key_length = strlen(key);
    for (char *line = text; *line != '\0';) {
        char *line_end = strchr(line, '\n');
        if (line_end == NULL) line_end = line + strlen(line);
        if ((size_t)(line_end - line) > key_length &&
            strncmp(line, key, key_length) == 0 && line[key_length] == ' ') {
            uint64_t value = 0;
            int digits = 0;
            for (char *p = line + key_length + 1; *p >= '0' && *p <= '9'; p++) {
                value = value * 10u + (uint64_t)(*p - '0');
                digits++;
            }
            if (digits > 0) {
                *out = value;
                return 0;
            }
            return -1;
        }
        if (*line_end == '\0') break;
        line = line_end + 1;
    }
    return -1;
}

/* ---- R8 executor fixes: charge sampling and EAGAIN classification ------
 *
 * The scoped "charge" is file + anon from memory.stat — the two counters
 * a swappiness=0 reclaim can actually move. One struct, read at the two
 * ends of a batch window, is what the EAGAIN report needs: EAGAIN means
 * "the ask was not met in full" and says nothing about whether something
 * DID move (measured on this host: a 32 MiB swappiness=0 request answered
 * EAGAIN while the scope still lost 4 MiB of file pages). The three R8
 * stop states below report which of the three things actually happened,
 * and none of them fabricates a reading: ok=0 means unknown, and the
 * caller answers "unverifiable", never 0 and never a confident either.
 */
struct mr_bal_charge_sample {
    int ok;       /* 1 when BOTH keys were read */
    uint64_t file;
    uint64_t anon;
};

static void read_charge_sample(int scope_fd, struct mr_bal_charge_sample *s)
{
    s->ok = read_scope_stat(scope_fd, "file", &s->file) == 0 &&
            read_scope_stat(scope_fd, "anon", &s->anon) == 0;
}

struct mr_bal_charge_delta {
    int ok;        /* 1 when both endpoint samples were readable */
    int64_t bytes; /* positive = charge dropped (reclaim observed) */
};

static struct mr_bal_charge_delta charge_delta(
    const struct mr_bal_charge_sample *before,
    const struct mr_bal_charge_sample *after)
{
    struct mr_bal_charge_delta d;
    d.ok = before->ok && after->ok;
    d.bytes = d.ok ? (int64_t)before->file - (int64_t)after->file +
                           (int64_t)before->anon - (int64_t)after->anon
                   : 0;
    return d;
}

/* A real page moved, or the number is noise. One page is the smallest
 * unit the kernel works in; a drop smaller than this across a batch
 * window is indistinguishable from counter drift, so it does not claim
 * a partial reclaim. */
#define MR_BAL_EAGAIN_DELTA_MIN_BYTES 4096ull

/* Which EAGAIN stop the observed delta deserves. The safety policy is
 * unchanged from R7 — EAGAIN stops the round and is never retried — this
 * only names the honest subset: partial reclaim observed, nothing
 * measurable, or unverifiable. */
static int64_t eagain_stop_for(const struct mr_bal_charge_delta *delta)
{
    if (!delta->ok) return MR_BAL_STOP_EAGAIN_UNVERIFIABLE;
    if (delta->bytes >= (int64_t)MR_BAL_EAGAIN_DELTA_MIN_BYTES)
        return MR_BAL_STOP_EAGAIN_PARTIAL_RECLAIMED;
    return MR_BAL_STOP_EAGAIN_ASK_UNMET;
}

/* Refault counter of the scope, in bytes. Returns 0 with *out filled, or
 * -1 when the kernel does not expose workingset_refault_file or the read
 * failed. The old void-wrapper folded every absence into 0, which read
 * as "no refault observed" — the exact fabrication the R8 telemetry rule
 * forbids while the refault guard is armed. The caller decides: limit 0
 * (guard disabled) treats -1 as "refault unmonitored", limit > 0 fails
 * closed on it. */
static int scope_refault_file_bytes(int scope_fd, uint64_t *out)
{
    uint64_t pages = 0;
    if (read_scope_stat(scope_fd, "workingset_refault_file", &pages) != 0)
        return -1;
    *out = pages * 4096ull;
    return 0;
}

int64_t mr_bal_caps_probe(int scope_fd, enum mr_bal_caps *out)
{
    if (out == NULL) return -1;
    *out = MR_BAL_CAPS_UNKNOWN;
    if (scope_fd < 0) {
        *out = MR_BAL_CAPS_UNAVAILABLE;
        return 0;
    }
    /* Existence first: no control file at all is a different answer from a
     * control file that will not take the parameter. */
    int fd = openat(scope_fd, RECLAIM_FILE, O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) {
        if (errno == ENOENT) *out = MR_BAL_CAPS_UNAVAILABLE;
        else *out = MR_BAL_CAPS_UNKNOWN;
        return 0;
    }
    (void)close(fd);

    /* A zero-byte request is the kernel's own no-op: it reclaims nothing and
     * still parses the parameter list. It therefore answers "does this kernel
     * understand swappiness=0" without touching a single page. */
    uint32_t probe_errno = 0;
    if (reclaim_once(scope_fd, 0, &probe_errno) == 0) {
        *out = MR_BAL_CAPS_FILE_ONLY;
        return 0;
    }
    /* EINVAL means the parameter list was not understood. EAGAIN on a zero
     * request would be odd; anything else is inconclusive rather than a
     * licence to fall back to the bare byte count. */
    *out = probe_errno == (uint32_t)EINVAL ? MR_BAL_CAPS_NO_SWAPPINESS
                                           : MR_BAL_CAPS_UNKNOWN;
    return 0;
}

void mr_bal_run_config_for_budget(uint64_t request_bytes,
                                  struct mr_bal_run_config *out)
{
    if (out == NULL) return;
    memset(out, 0, sizeof(*out));
    if (request_bytes == 0) return;
    out->budget_bytes = request_bytes;
    /* Small batches, deliberately. Each one is a separate synchronous reclaim,
     * so the loop can stop between them instead of inside a 512 MiB call.
     * Live control on this host (2026-11-26): a 512 MiB batch moved PSI some
     * avg10 by +3 points per batch while a 32 MiB batch moved it +0.7, so the
     * stop check between batches would see the machine object up to half a
     * GiB too late. The batch size stays at 32 MiB at every scope size; what
     * scales is only how many of them the budget may need. */
    out->batch_bytes = 32ull * MIB;
    if (out->batch_bytes > out->budget_bytes) out->batch_bytes = out->budget_bytes;
    /* Cover the whole budget at 32 MiB granularity. A fixed 32 was measured
     * to truncate real runs: the session cgroup holds 1.19-1.81 GiB of file
     * pages (2.3 GiB in the ADR-0009 measurement), so 32 x 32 MiB silently
     * stopped a session sweep at 1 GiB - 30-56% of what it was asked to
     * reclaim - with no stop reason naming the ceiling. The loop still stops
     * the honest way: remaining == 0, EAGAIN, or the PSI guard, whichever
     * comes first. The absolute cap only bounds pathological budgets; the
     * kernel, not the loop length, is the real limiter. */
    uint64_t need = (out->budget_bytes + out->batch_bytes - 1) / out->batch_bytes;
    if (need > 4096ull) need = 4096ull;
    out->max_batches = (uint32_t)need;
    out->psi_stop_centi = 0; /* caller may set; 0 disables the PSI stop */
    out->stop_on_budget = 1;
}

/* Read the live PSI some-rate for the whole machine, in hundredths of a
 * percent over the kernel's own 10-second average. Used as a stop signal
 * between batches: if reclaim is making the stall worse, stop. */
static uint32_t read_psi_some_centi(void)
{
    int fd = open("/proc/pressure/memory", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    char text[256];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return 0;
    text[got] = '\0';
    const char *avg = strstr(text, "avg10=");
    if (avg == NULL) return 0;
    avg += 6;
    uint32_t whole = 0, frac = 0;
    while (*avg >= '0' && *avg <= '9') { whole = whole * 10u + (uint32_t)(*avg - '0'); avg++; }
    if (*avg == '.') {
        avg++;
        int digits = 0;
        while (*avg >= '0' && *avg <= '9' && digits < 2) {
            frac = frac * 10u + (uint32_t)(*avg - '0');
            avg++;
            digits++;
        }
        while (digits < 2) { frac *= 10u; digits++; }
    }
    return whole * 100u + frac;
}

/* ---- D2-B cgroup-local PSI (issue #33) -------------------------------- *
 *
 * The adaptive rise guard must read the TARGET cgroup's own memory.pressure,
 * not the machine-wide file: issue #33 splits the two signals apart, and the
 * local file is the one that says whether this scope's reclaim is pushing
 * THIS cgroup's own stall rate up.
 *
 * Availability is part of the answer. The exported reader returns 0 with the
 * value filled only when the file opened, read and parsed cleanly; every
 * other shape (missing file ENOENT, permission EACCES, empty read, no "some"
 * line, malformed avg10) is reported as -1 "unavailable", and *some_centi
 * is never written on a failure. Folding a missing reading into 0 would read
 * as "calm, keep going" — the exact opposite of fail closed.
 */

static mr_bal_local_psi_reader local_psi_reader_override;

void mr_bal_test_set_local_psi_reader(mr_bal_local_psi_reader reader)
{
    local_psi_reader_override = reader;
}

/* Parse the "some" line's avg10 out of a memory.pressure buffer, in
 * hundredths of a percent. Same two-decimal arithmetic as
 * read_psi_some_centi(), but the line is LOCATED first: the cgroup file is
 * "some ..." then "full ...", and a file that only carries a full/total line
 * must not be mistaken for a some reading.
 *
 * Strict on purpose, mirroring the fail-closed rule above: no some line, no
 * avg10= inside it, a non-numeric value, "avg10=1.2.3", a third decimal, a
 * value too long for the arithmetic, or a line cut off before its newline
 * are all "unreadable". Returns 1 with *out filled, 0 otherwise. */
static int parse_local_psi_some(const char *text, uint32_t *out)
{
    for (const char *line = text; *line != '\0';) {
        const char *line_end = strchr(line, '\n');
        if (line_end == NULL) {
            /* PSI files newline-terminate every line; a line that runs to
             * the end of the buffer was truncated by the read. */
            return 0;
        }
        if (line_end - line >= 6 && strncmp(line, "some ", 5) == 0) {
            /* Only this line: the full line's avg10 must never be read. */
            const char *avg = NULL;
            for (const char *p = line + 5; p + 6 <= line_end; p++) {
                if (strncmp(p, "avg10=", 6) == 0) {
                    avg = p + 6;
                    break;
                }
            }
            if (avg == NULL) return 0;
            uint32_t whole = 0, frac = 0;
            int digits = 0;
            while (*avg >= '0' && *avg <= '9' && digits < 4) {
                whole = whole * 10u + (uint32_t)(*avg - '0');
                avg++;
                digits++;
            }
            if (digits == 0) return 0;
            if (*avg == '.') {
                avg++;
                int frac_digits = 0;
                while (*avg >= '0' && *avg <= '9' && frac_digits < 2) {
                    frac = frac * 10u + (uint32_t)(*avg - '0');
                    avg++;
                    frac_digits++;
                }
                while (frac_digits < 2) {
                    frac *= 10u;
                    frac_digits++;
                }
            }
            /* The value must end at a separator: "1.2.3" and "1.234" leave
             * a stray character here and are rejected. */
            if (*avg != ' ' && *avg != '\n') return 0;
            *out = whole * 100u + frac;
            return 1;
        }
        line = line_end + 1;
    }
    return 0; /* no "some" line: unavailable, never 0 */
}

int mr_bal_local_psi_some_centi(int scope_fd, uint32_t *some_centi)
{
    if (local_psi_reader_override != NULL)
        return local_psi_reader_override(scope_fd, some_centi);
    if (scope_fd < 0 || some_centi == NULL) return -1;
    /* Same open discipline as every control file in this tree: opened
     * relative to the caller's directory fd, never following a symlink, so
     * a planted memory.pressure cannot redirect the read. */
    int fd = openat(scope_fd, "memory.pressure",
                    O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    char text[512];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    /* The internal parser answers 1/0; the exported contract is 0/-1 with
     * *some_centi untouched on every failure path. */
    return parse_local_psi_some(text, some_centi) == 1 ? 0 : -1;
}

int mr_bal_reclaim_run(int scope_fd, const struct mr_bal_run_config *config,
                       struct mr_bal_run_result *out)
{
    if (config == NULL || out == NULL) return -1;
    memset(out, 0, sizeof(*out));
    out->status = MR_BAL_RUN_BAD_REQUEST;
    out->caps = MR_BAL_CAPS_UNKNOWN;
    /* D2-B telemetry: not observed is -1, never 0. Strategy A does not read
     * the cgroup-local file, so its local fields stay "unknown" here. */
    out->global_psi_last_centi = -1;
    out->local_psi_round_start_centi = -1;
    out->local_psi_last_centi = -1;
    out->psi_local_round_start_centi = -1;
    /* R7 cost telemetry: not observed is -1, never 0. */
    out->zram_compr_delta_bytes = -1;
    out->swap_io_pages_per_s = -1;
    out->probe_accept_centi = -1;
    out->eagain_observed_delta_bytes = -1;
    if (scope_fd < 0 || config->budget_bytes == 0 || config->batch_bytes == 0 ||
        config->batch_bytes > config->budget_bytes || config->max_batches == 0) {
        return 0;
    }

    enum mr_bal_caps caps = MR_BAL_CAPS_UNKNOWN;
    if (mr_bal_caps_probe(scope_fd, &caps) != 0) return -1;
    out->caps = caps;

    if (caps != MR_BAL_CAPS_FILE_ONLY) {
        /* No file-only path on this kernel. The alternative would be a bare
         * byte count, which was measured to reclaim anonymous pages; refusing
         * is the only answer consistent with the product boundary. */
        out->status = MR_BAL_RUN_UNSUPPORTED;
        out->error_code = caps == MR_BAL_CAPS_NO_SWAPPINESS ? EINVAL : ENOSYS;
        out->stop_reason = MR_BAL_STOP_UNSUPPORTED;
        out->stopped_early = 1;
        return 0;
    }

    uint64_t remaining = config->budget_bytes;
    int stopped = 0;
    int64_t stop_reason = MR_BAL_STOP_NONE;
    uint64_t file_before = 0;
    (void)read_scope_stat(scope_fd, "file", &file_before);

    for (uint32_t batch = 0; batch < config->max_batches && remaining > 0; batch++) {
        if (stopped) break;
        uint64_t size = remaining < config->batch_bytes ? remaining : config->batch_bytes;

        /* Stop conditions are checked BEFORE the write, so a batch is never
         * issued once the machine has started objecting. */
        if (config->psi_stop_centi > 0) {
            uint32_t psi = read_psi_some_centi();
            out->global_psi_last_centi = psi;
            if (psi >= config->psi_stop_centi) {
                out->stop_psi_source = 1;
                out->stop_psi_value_centi = psi;
                out->stop_psi_threshold_centi = config->psi_stop_centi;
                out->stop_batch_index = out->batches_attempted;
                stopped = 1;
                stop_reason = MR_BAL_STOP_STALL_RISING;
                break;
            }
        }
        /* Nothing left to take: asking again would only return EAGAIN and
         * would look like progress in a batch counter. The same sample
         * feeds the EAGAIN classifier below, so both ends of the batch
         * window are one read pair. */
        struct mr_bal_charge_sample charge_before;
        read_charge_sample(scope_fd, &charge_before);
        if (charge_before.ok && charge_before.file == 0) {
            out->stop_batch_index = out->batches_attempted;
            stopped = 1;
            stop_reason = MR_BAL_STOP_NO_COLD_PAGES;
            break;
        }

        out->batches_attempted++;
        out->requested_bytes += size;
        uint32_t batch_errno = 0;
        if (reclaim_once(scope_fd, size, &batch_errno) == 0) {
            out->batches_accepted++;
            out->accepted_bytes += size;
            remaining -= size;
            if (config->stop_on_budget && remaining == 0) break;
            continue;
        }

        out->batches_rejected++;
        /* Record the first errno only; later ones are consequences. */
        if (out->error_code == 0) out->error_code = (int32_t)batch_errno;
        if (batch_errno == (uint32_t)EAGAIN) {
            /* Measured meaning: the request was not satisfied in full. It does
             * NOT mean nothing was reclaimed: a 32 MiB swappiness=0 request on
             * this host returned EAGAIN while the scope still lost 4 MiB of
             * file pages (see docs/ADR/0008 and the live run in
             * docs/Q12_SAME_HOST_CONTROL.md). R8 names the three states apart
             * instead of folding all of them into no_cold_pages: the observed
             * file+anon delta across the batch window decides between "ask
             * unmet", "partial reclaim observed" and "unverifiable". The
             * policy is unchanged: stop, never retry. */
            struct mr_bal_charge_sample charge_after;
            read_charge_sample(scope_fd, &charge_after);
            struct mr_bal_charge_delta delta =
                charge_delta(&charge_before, &charge_after);
            out->eagain_observed_delta_bytes = delta.ok ? delta.bytes : -1;
            stopped = 1;
            stop_reason = eagain_stop_for(&delta);
            out->stop_batch_index = out->batches_attempted;
            break;
        }
        /* Any other errno is a hard stop: EBUSY, EIO, EPERM all mean the
         * kernel is not co-operating and more writes will not help. */
        stopped = 1;
        stop_reason = MR_BAL_STOP_STALL_RISING;
        out->stop_batch_index = out->batches_attempted;
        break;
    }

    out->stopped_early = stopped;
    out->stop_reason = stop_reason;
    if (out->batches_accepted == 0) {
        /* Nothing was accepted. "stopped" is the honest status when a stop
         * condition fired; "partial" would imply some of the budget landed. */
        out->status = MR_BAL_RUN_STOPPED;
    } else if (stopped) {
        out->status = MR_BAL_RUN_PARTIAL;
    } else {
        out->status = MR_BAL_RUN_OK;
    }
    return 0;
}

const char *mr_bal_stop_name(int64_t stop)
{
    switch (stop) {
    case MR_BAL_STOP_NONE: return "none";
    case MR_BAL_STOP_NO_COLD_PAGES: return "no_cold_pages";
    case MR_BAL_STOP_STALL_RISING: return "stall_rising";
    case MR_BAL_STOP_UNSUPPORTED: return "unsupported";
    case MR_BAL_STOP_ERROR: return "error";
    case MR_BAL_STOP_REFAULT: return "refault";
    case MR_BAL_STOP_LOW_YIELD: return "low_yield";
    case MR_BAL_STOP_GLOBAL_PSI_ABSOLUTE: return "global_psi_absolute";
    case MR_BAL_STOP_LOCAL_PSI_UNAVAILABLE: return "local_psi_unavailable";
    case MR_BAL_STOP_ZRAM_COST: return "zram_cost";
    case MR_BAL_STOP_SWAP_IO: return "swap_io";
    case MR_BAL_STOP_MEASUREMENT_UNAVAILABLE: return "measurement_unavailable";
    case MR_BAL_STOP_EAGAIN_ASK_UNMET: return "eagain_ask_unmet";
    case MR_BAL_STOP_EAGAIN_PARTIAL_RECLAIMED:
        return "eagain_partial_reclaimed";
    case MR_BAL_STOP_EAGAIN_UNVERIFIABLE: return "eagain_unverifiable";
    default: return "invalid";
    }
}

const char *mr_bal_caps_name(int64_t caps)
{
    switch (caps) {
    case MR_BAL_CAPS_UNKNOWN: return "unknown";
    case MR_BAL_CAPS_FILE_ONLY: return "file_only";
    case MR_BAL_CAPS_NO_SWAPPINESS: return "no_swappiness_parameter";
    case MR_BAL_CAPS_UNAVAILABLE: return "unavailable";
    default: return "invalid";
    }
}

/* ---- D2 strategy B: pressure-adaptive run ----------------------------
 *
 * The review logic (which stop wins, how a batch shrinks) lives as a pure
 * function in balance_policy.c: mr_pol_adaptive_review(). The two files are
 * deliberately independent (see the header note on the stop enum), so this
 * loop implements the same precedence with the same names and a cross-
 * consistency test in tests/test_d2_adaptive_policy.py asserts both agree
 * on identical inputs. If you change one, change both and the test.
 *
 * Precedence, mirroring the Q14/Q18-B one (cheapest, most irreversible
 * first): global pressure ceiling, then refault, then yield, then shrink-
 * and-continue. Since issue #33 the pressure layer is two attributable
 * signals: the machine-wide absolute ceiling (GLOBAL_PRESSURE, checked
 * before every write) and the target cgroup's own rise over the round
 * baseline (a shrink signal only, never a stop — and fail closed when the
 * cgroup file cannot be read). No branch here ever enlarges a batch.
 */

static mr_bal_psi_reader psi_reader_override;

void mr_bal_test_set_psi_reader(mr_bal_psi_reader reader)
{
    psi_reader_override = reader;
}

static uint32_t psi_some_centi(void)
{
    if (psi_reader_override != NULL) return psi_reader_override();
    return read_psi_some_centi();
}

/* Exported so balance_exec.c's batch guard reads the same source (and honours
 * the same test override) as the adaptive run above. */
uint32_t mr_bal_psi_some_centi(void)
{
    return psi_some_centi();
}

/* ---- R7 cost-guard readers -------------------------------------------- *
 *
 * The two cost signals, read the same way the local-PSI seam reads its
 * file: opened once, parsed strictly, and UNAVAILABLE on any failure —
 * a missing reading is never folded into 0, because "cost unknown" and
 * "cost zero" are opposite answers and only one of them is honest.
 * An override installed by the test harness takes precedence, exactly
 * like the PSI and local-PSI seams. */

static mr_bal_zram_reader zram_reader_override;
static mr_bal_swap_reader swap_reader_override;

void mr_bal_test_set_zram_reader(mr_bal_zram_reader reader)
{
    zram_reader_override = reader;
}

void mr_bal_test_set_swap_reader(mr_bal_swap_reader reader)
{
    swap_reader_override = reader;
}

/* /sys/block/zram0/mm_stat: "orig_data_size compr_data_size
 * mem_used_total ..." — the second field is the compressed store, in
 * bytes. That is the number a reclaim run COSTS when file pressure
 * pushes anon into zram; the first and third are different calibres and
 * are deliberately not exported here. */
int mr_bal_zram_compr_bytes(int64_t *compr_bytes)
{
    if (zram_reader_override != NULL)
        return zram_reader_override(compr_bytes);
    if (compr_bytes == NULL) return -1;
    int fd = open("/sys/block/zram0/mm_stat", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    char text[512];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    long long orig = 0, compr = 0, used = 0;
    if (sscanf(text, "%lld %lld %lld", &orig, &compr, &used) != 3) return -1;
    if (compr < 0) return -1;
    *compr_bytes = (int64_t)compr;
    return 0;
}

/* /proc/vmstat: pswpin and pswpout, cumulative page counts. Both must be
 * present or the answer is "unavailable": half a swap reading is not a
 * reading. */
int mr_bal_swap_pages(int64_t *pswpin_pages, int64_t *pswpout_pages)
{
    if (swap_reader_override != NULL)
        return swap_reader_override(pswpin_pages, pswpout_pages);
    if (pswpin_pages == NULL || pswpout_pages == NULL) return -1;
    int fd = open("/proc/vmstat", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    char text[8192];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    int have_in = 0, have_out = 0;
    long long in = 0, out = 0;
    for (char *line = text; *line != '\0';) {
        char *nl = strchr(line, '\n');
        if (nl == NULL) nl = line + strlen(line);
        if (strncmp(line, "pswpin ", 7) == 0) {
            in = strtoll(line + 7, NULL, 10);
            have_in = 1;
        } else if (strncmp(line, "pswpout ", 8) == 0) {
            out = strtoll(line + 8, NULL, 10);
            have_out = 1;
        }
        if (*nl == '\0') break;
        line = nl + 1;
    }
    if (!have_in || !have_out || in < 0 || out < 0) return -1;
    *pswpin_pages = (int64_t)in;
    *pswpout_pages = (int64_t)out;
    return 0;
}

int mr_bal_reclaim_run_adaptive(int scope_fd,
                                const struct mr_bal_adaptive_config *config,
                                struct mr_bal_run_result *out)
{
    if (config == NULL || out == NULL) return -1;
    memset(out, 0, sizeof(*out));
    out->status = MR_BAL_RUN_BAD_REQUEST;
    out->caps = MR_BAL_CAPS_UNKNOWN;
    out->global_psi_last_centi = -1;
    out->local_psi_round_start_centi = -1;
    out->local_psi_last_centi = -1;
    out->psi_local_round_start_centi = -1;
    /* R7 cost telemetry: not observed is -1, never 0. */
    out->zram_compr_delta_bytes = -1;
    out->swap_io_pages_per_s = -1;
    out->probe_accept_centi = -1;
    out->eagain_observed_delta_bytes = -1;
    /* batch_start_bytes == 0 is now the DYNAMIC entry: the first batch is
     * a probe and the first real batch size is derived from the probe's
     * measured acceptance (mr_pol_batch_start_probe). A positive value
     * keeps the exact pre-R7 behaviour. */
    if (scope_fd < 0 || config->budget_bytes == 0 ||
        config->batch_min_bytes == 0 || config->max_batches == 0 ||
        (config->batch_start_bytes != 0 &&
         config->batch_min_bytes > config->batch_start_bytes) ||
        /* R8 A1: a probe larger than the shrink floor is not a probe —
         * the caller meant to learn from a SMALL first ask. Refuse the
         * configuration rather than silently honouring it. */
        config->probe_bytes > config->batch_min_bytes) {
        return 0;
    }

    /* Round-start LOCAL baseline, taken BEFORE the capability probe (final
     * issue #33 contract): a rise guard armed on an unreadable, malformed
     * or some-less target memory.pressure refuses the whole round with
     * ZERO writes of any kind — not even the probe's zero-byte one. A
     * missing reading is unknown, never calm, so the only safe answer is
     * no write at all. */
    uint32_t local_baseline = 0;
    if (config->psi_rise_centi > 0) {
        uint32_t local = 0;
        int ok = mr_bal_local_psi_some_centi(scope_fd, &local);
        psi_log_push("local", ok == 0 ? (long long)local : -1, -1, -1,
                     "round_start_baseline");
        if (ok != 0) {
            psi_event_push(out, 0, 2, 2, MR_BAL_PSI_VALUE_UNKNOWN,
                           config->psi_rise_centi);
            psi_stop_record(out, 0, 2, MR_BAL_PSI_VALUE_UNKNOWN,
                            config->psi_rise_centi);
            out->status = MR_BAL_RUN_STOPPED;
            out->stopped_early = 1;
            out->stop_reason = MR_BAL_STOP_LOCAL_PSI_UNAVAILABLE;
            return 0;
        }
        psi_event_push(out, 0, 2, 1, local, config->psi_rise_centi);
        local_baseline = local;
        out->local_psi_round_start_centi = (int64_t)local;
        out->local_psi_last_centi = (int64_t)local;
        out->local_psi_available = 1;
        out->psi_local_round_start_centi = (int32_t)local;
        out->psi_local_available = 1;
    }

    /* R7 cost-guard baselines, under the same discipline as the local-PSI
     * baseline above: taken BEFORE the capability probe, so a guard that
     * is armed but cannot see refuses the whole round with ZERO writes
     * of any kind — not even the probe's zero-byte one. A missing
     * baseline reading is unknown, never a zero cost. */
    int64_t zram_base = -1;
    if (config->zram_cost_limit_bytes > 0) {
        if (mr_bal_zram_compr_bytes(&zram_base) != 0) {
            out->status = MR_BAL_RUN_STOPPED;
            out->stopped_early = 1;
            out->stop_reason = MR_BAL_STOP_ZRAM_COST;
            out->stop_batch_index = 0;
            return 0;
        }
        out->zram_compr_delta_bytes = 0;
    }
    int64_t swap_in_base = -1, swap_out_base = -1;
    if (config->swap_io_limit_pages_per_s > 0) {
        if (mr_bal_swap_pages(&swap_in_base, &swap_out_base) != 0) {
            out->status = MR_BAL_RUN_STOPPED;
            out->stopped_early = 1;
            out->stop_reason = MR_BAL_STOP_SWAP_IO;
            out->stop_batch_index = 0;
            return 0;
        }
        out->swap_io_pages_per_s = 0;
    }

    /* The capability gate is the SAME one strategy A passes: no file-only
     * path, no run. Never widened, never bypassed. */
    enum mr_bal_caps caps = MR_BAL_CAPS_UNKNOWN;
    if (mr_bal_caps_probe(scope_fd, &caps) != 0) return -1;
    out->caps = caps;
    if (caps != MR_BAL_CAPS_FILE_ONLY) {
        out->status = MR_BAL_RUN_UNSUPPORTED;
        out->error_code = caps == MR_BAL_CAPS_NO_SWAPPINESS ? EINVAL : ENOSYS;
        out->stop_reason = MR_BAL_STOP_UNSUPPORTED;
        out->stopped_early = 1;
        return 0;
    }

    uint64_t remaining = config->budget_bytes;
    /* Dynamic start: the probe batch opens DECOUPLED from the floor (R8
     * A1: probe_bytes, default 0 = the pre-R8 probe-at-batch_min); the
     * derivation after the probe is the ONE sanctioned size-up in the
     * loop, and every later change is a shrink (floored at batch_min).
     * batch_ceiling is the A4 rule in one variable: any safety guard
     * that shrinks the next batch also lowers the ceiling, and no probe
     * result can ever raise the batch above it again. */
    uint64_t probe_size = config->probe_bytes > 0 ? config->probe_bytes
                                                  : config->batch_min_bytes;
    uint64_t batch = config->batch_start_bytes > 0
                         ? config->batch_start_bytes
                         : probe_size;
    uint64_t batch_ceiling = UINT64_MAX;
    int dynamic_start = config->batch_start_bytes == 0;
    int probe_done = 0;
    int32_t tightened = 0;
    int stopped = 0;
    int64_t stop_reason = MR_BAL_STOP_NONE;

    for (uint32_t i = 0; i < config->max_batches && remaining > 0; i++) {
        if (stopped) break;

        /* Stop BEFORE writing: once the machine is objecting, the next
         * batch is not issued (same shape as strategy A's PSI guard). The
         * absolute global ceiling stays first in precedence and is never
         * widened by the local signal: this stop is attributable apart, as
         * MR_BAL_STOP_GLOBAL_PSI_ABSOLUTE. */
        if (config->psi_stop_centi > 0) {
            uint32_t psi_now = psi_some_centi();
            out->global_psi_last_centi = psi_now;
            psi_log_push("global", (long long)psi_now,
                         (long long)config->psi_stop_centi, (long)i,
                         "pre_write_check");
            psi_event_push(out, (uint32_t)i, 1, 1, psi_now,
                           config->psi_stop_centi);
            if (psi_now >= config->psi_stop_centi) {
                psi_event_push(out, (uint32_t)i, 1, 2, psi_now,
                               config->psi_stop_centi);
                psi_stop_record(out, (uint32_t)i, 1, psi_now,
                                config->psi_stop_centi);
                stopped = 1;
                stop_reason = MR_BAL_STOP_GLOBAL_PSI_ABSOLUTE;
                break;
            }
        }

        struct mr_bal_charge_sample charge_before;
        read_charge_sample(scope_fd, &charge_before);
        uint64_t file_before = charge_before.file;
        int file_before_ok = charge_before.ok;
        uint64_t refault_before = 0;
        int refault_before_ok =
            scope_refault_file_bytes(scope_fd, &refault_before) == 0;

        /* A3 (R8): telemetry that the run's own judgement depends on must
         * be readable BEFORE the next write. The scoped file charge is
         * what every yield number and the probe acceptance are made of;
         * workingset_refault_file is what the armed refault guard judges.
         * Either missing is fail closed: no zero is fabricated, no batch
         * is sized on an invisible yield, no further request is written —
         * the round stops under its own name, exactly like an armed cost
         * guard whose source went dark. */
        if (!file_before_ok ||
            (config->refault_limit_bytes > 0 && !refault_before_ok)) {
            stopped = 1;
            stop_reason = MR_BAL_STOP_MEASUREMENT_UNAVAILABLE;
            out->stop_batch_index = out->batches_attempted;
            break;
        }

        /* R7 cost-guard window: the swap rate is measured across the
         * batch (before the write .. after the post-write reads), so the
         * pre-write sample and the window clock are taken here. The zram
         * guard needs no pre-write sample: it judges the ROUND-CUMULATIVE
         * growth from the round baseline. */
        /* Effective min-yield floor: a <40% probe tightened the round
         * from the NEXT batch on (doubling the floor, capped at 100%).
         * A disabled floor (0) stays disabled — 0 is the documented
         * gap, never a passed check. Only ever stops a run SOONER. */
        uint32_t min_yield_effective = config->min_yield_centi;
        if (tightened && min_yield_effective > 0) {
            min_yield_effective = config->min_yield_centi > 5000u
                                      ? 10000u
                                      : config->min_yield_centi * 2u;
        }

        int64_t swap_in_before = -1, swap_out_before = -1;
        if (config->swap_io_limit_pages_per_s > 0)
            (void)mr_bal_swap_pages(&swap_in_before, &swap_out_before);
        unsigned long long cost_t0 = mr_bal_reclaim_mono_ms();

        out->batches_attempted++;
        /* A2 (R8): the request is what the WRITE asked for, clamped to
         * the remaining budget — not the unclamped batch size. The last
         * batch of a round is routinely smaller than the schedule asks
         * for; charging the full batch there over-reported the round by
         * up to batch_min-1 bytes and made the kernel's answer
         * (accepted/rejected) apply to bytes never requested. */
        uint64_t size = batch < remaining ? batch : remaining;
        out->requested_bytes += size;
        uint32_t batch_errno = 0;
        unsigned long long t0 = mr_bal_reclaim_mono_ms();
        int rc = reclaim_once(scope_fd, size, &batch_errno);
        unsigned long long step_ms = mr_bal_reclaim_mono_ms() - t0;

        /* What actually moved, regardless of how the write answered: the
         * scoped file-charge delta. Reclaim makes the charge DROP, so the
         * moved amount is before - after; a growing charge moved nothing. */
        uint64_t file_after = 0, refault_after = 0;
        int file_after_ok =
            read_scope_stat(scope_fd, "file", &file_after) == 0;
        int refault_after_ok =
            scope_refault_file_bytes(scope_fd, &refault_after) == 0;
        unsigned long long cost_ms = mr_bal_reclaim_mono_ms() - cost_t0;
        uint64_t moved = file_before < file_after ? 0 : file_before - file_after;
        uint64_t refault = refault_after < refault_before
                               ? 0 : refault_after - refault_before;

        if (rc != 0) {
            out->batches_rejected++;
            if (out->error_code == 0) out->error_code = (int32_t)batch_errno;
            /* EAGAIN (R8 A5): the ask was not met in full — never a
             * partial success, and no retry follows (the R7 safety policy
             * is untouched). What changed is the REPORT: the observed
             * file+anon delta across the batch window decides which of
             * the three honest subsets happened — partial reclaim
             * observed, nothing measurable moved, or unverifiable —
             * instead of folding all three into no_cold_pages. Any other
             * errno stays a hard stop. */
            if (batch_errno == (uint32_t)EAGAIN) {
                struct mr_bal_charge_sample charge_after;
                read_charge_sample(scope_fd, &charge_after);
                struct mr_bal_charge_delta delta =
                    charge_delta(&charge_before, &charge_after);
                out->eagain_observed_delta_bytes = delta.ok ? delta.bytes : -1;
                stopped = 1;
                stop_reason = eagain_stop_for(&delta);
            } else {
                stopped = 1;
                stop_reason = MR_BAL_STOP_ERROR;
            }
            psi_stop_record(out, out->batches_attempted, 0, 0, 0);
            break;
        }

        out->batches_accepted++;
        out->accepted_bytes += size;
        remaining -= size;

        /* A3 (R8): the POST-write readings are just as load-bearing. A
         * missing file counter would fabricate a fake "moved" (a real
         * before against a defaulted 0 after reads as a FULL yield), and
         * a CUMULATIVE counter that went backwards (workingset_refault_file
         * lower than earlier in the round) is not a reading at all: the
         * scope was rebuilt or the kernel reset the counter, and the
         * refault guard must not silently treat that as "no refault".
         * Fail closed; this batch already landed, so the stop binds the
         * next one. */
        if (!file_after_ok ||
            (config->refault_limit_bytes > 0 &&
             (!refault_after_ok || refault_after < refault_before))) {
            stopped = 1;
            stop_reason = MR_BAL_STOP_MEASUREMENT_UNAVAILABLE;
            out->stop_batch_index = out->batches_attempted;
            break;
        }

        /* Review the step. A batch that took longer than the clock can
         * express (never, in practice) or one that moved nothing yields
         * zero cost-adjusted progress; the review decides whether the next
         * batch is issued at all. */
        if (config->psi_stop_centi > 0 || config->refault_limit_bytes > 0 ||
            config->min_yield_centi > 0 || config->psi_rise_centi > 0 ||
            config->zram_cost_limit_bytes > 0 ||
            config->swap_io_limit_pages_per_s > 0) {
            uint32_t psi_now = psi_some_centi();
            out->global_psi_last_centi = psi_now;
            psi_log_push("global", (long long)psi_now,
                         config->psi_stop_centi > 0
                             ? (long long)config->psi_stop_centi : -1,
                         (long)i, "batch_review");
            psi_event_push(out, (uint32_t)i + 1u, 1, 1, psi_now,
                           config->psi_stop_centi);
            /* Same precedence as mr_pol_adaptive_review(): the absolute
             * global ceiling first, then refault, then yield. A stop here
             * skips the local read entirely: no decision beyond the stop
             * is taken. */
            if (config->psi_stop_centi > 0 && psi_now >= config->psi_stop_centi) {
                psi_event_push(out, (uint32_t)i + 1u, 1, 2, psi_now,
                               config->psi_stop_centi);
                psi_stop_record(out, (uint32_t)i + 1u, 1, psi_now,
                                config->psi_stop_centi);
                stopped = 1;
                stop_reason = MR_BAL_STOP_GLOBAL_PSI_ABSOLUTE;
            } else if (config->refault_limit_bytes > 0 &&
                       refault > config->refault_limit_bytes) {
                psi_stop_record(out, (uint32_t)i + 1u, 0, 0, 0);
                stopped = 1;
                stop_reason = MR_BAL_STOP_REFAULT;
            } else if (config->min_yield_centi > 0 &&
                       moved * 10000ull < size * (uint64_t)min_yield_effective) {
                psi_stop_record(out, (uint32_t)i + 1u, 0, 0, 0);
                stopped = 1;
                stop_reason = MR_BAL_STOP_LOW_YIELD;
            }
        /* ---- R7 cost guards. STOP-ONLY: each can end the run sooner,
         * never start one, never enlarge a batch, never widen an
         * existing gate. They sit AFTER the PSI/refault/yield stops
         * (those judge the work; these judge the cost) and BEFORE the
         * local rise shrink. Armed but unreadable fails CLOSED under
         * the guard's own name — the R5 local-PSI discipline. */
        if (!stopped && config->zram_cost_limit_bytes > 0) {
            int64_t compr_now = -1;
            int64_t delta = -1;
            if (mr_bal_zram_compr_bytes(&compr_now) == 0 && zram_base >= 0)
                delta = compr_now - zram_base;
            int verdict = mr_pol_zram_cost_review(
                delta, config->zram_cost_limit_bytes);
            if (delta >= 0)
                out->zram_compr_delta_bytes = delta;
            if (verdict != MR_POL_GUARD_OK) {
                psi_stop_record(out, (uint32_t)i + 1u, 0, 0, 0);
                stopped = 1;
                stop_reason = MR_BAL_STOP_ZRAM_COST;
            }
        }
        if (!stopped && config->swap_io_limit_pages_per_s > 0) {
            int64_t pin = -1, pout = -1;
            int64_t delta = -1;
            if (swap_in_before >= 0 && swap_out_before >= 0 &&
                mr_bal_swap_pages(&pin, &pout) == 0)
                delta = (pin - swap_in_before) + (pout - swap_out_before);
            int verdict = mr_pol_swap_io_review(
                delta, (int64_t)cost_ms,
                config->swap_io_limit_pages_per_s);
            if (delta >= 0) {
                int64_t ms = cost_ms == 0 ? 1 : (int64_t)cost_ms;
                int64_t rate = delta * 1000 / ms;
                if (rate > out->swap_io_pages_per_s)
                    out->swap_io_pages_per_s = rate;
            }
            if (verdict != MR_POL_GUARD_OK) {
                psi_stop_record(out, (uint32_t)i + 1u, 0, 0, 0);
                stopped = 1;
                stop_reason = MR_BAL_STOP_SWAP_IO;
            }
        }
            /* LOCAL rise (issue #33): judged on the target cgroup's own
             * memory.pressure against the round-start baseline, never on
             * the machine-wide file. Two outcomes and neither stops the
             * round by itself:
             *   - the read failed: fail closed — the stop latches here so
             *     the NEXT write is refused, but this batch already landed;
             *   - the read succeeded and rose by at least psi_rise_centi:
             *     shrink the next batch. Shrinking, never stopping, is the
             *     whole separation: a local rise is a throttle, not an
             *     objection from the machine. */
            if (!stopped && config->psi_rise_centi > 0) {
                uint32_t local_now = 0;
                int ok = mr_bal_local_psi_some_centi(scope_fd, &local_now);
                out->local_psi_last_centi =
                    ok == 0 ? (int64_t)local_now : -1;
                out->local_psi_available = ok == 0 ? 1 : 0;
                psi_log_push("local", ok == 0 ? (long long)local_now : -1,
                             (long long)config->psi_rise_centi, (long)i,
                             "batch_review");
                if (ok != 0) {
                    psi_event_push(out, (uint32_t)i + 1u, 2, 2,
                                   MR_BAL_PSI_VALUE_UNKNOWN,
                                   config->psi_rise_centi);
                    psi_stop_record(out, (uint32_t)i + 1u, 2,
                                    MR_BAL_PSI_VALUE_UNKNOWN,
                                    config->psi_rise_centi);
                    stopped = 1;
                    stop_reason = MR_BAL_STOP_LOCAL_PSI_UNAVAILABLE;
                } else {
                    psi_event_push(out, (uint32_t)i + 1u, 2, 1, local_now,
                                   config->psi_rise_centi);
                    if (local_now > local_baseline &&
                           local_now - local_baseline >= config->psi_rise_centi) {
                        psi_event_push(out, (uint32_t)i + 1u, 2, 3, local_now,
                                       config->psi_rise_centi);
                        batch = batch / 2ull;
                        if (batch < config->batch_min_bytes)
                            batch = config->batch_min_bytes;
                        /* A4 (R8): the shrink also lowers the CEILING.
                         * The probe derivation below runs after this
                         * block in the same iteration; without the
                         * ceiling a high-acceptance probe would overwrite
                         * the shrunken batch with 4x min and the pressure
                         * limit would constrain nothing. A safety guard's
                         * limit bounds the final batch; probe results
                         * never override pressure. */
                        batch_ceiling = batch;
                    }
                }
            }
        }

        /* ---- R7 dynamic start, judged LAST so the probe batch is
         * reviewed against the floor it started with and the tightening
         * binds only the batches that follow. The FIRST batch is the
         * probe; its measured acceptance (the honest file-charge delta,
         * the same measure the yield guard uses) sizes the first real
         * batch — the one sanctioned size-up in the loop; every later
         * change is a shrink. Acceptance unknown (unreadable counters)
         * takes the conservative <40% row: floor size, round runs
         * strict. */
        if (dynamic_start && !probe_done) {
            probe_done = 1;
            uint64_t next = batch;
            int32_t probe_tightened = 0;
            if (file_before_ok && file_after_ok &&
                mr_pol_batch_start_probe(size, moved, config->batch_min_bytes,
                                         &next, &probe_tightened) == 0) {
                /* A4 (R8): the probe may size UP to its table's row, but
                 * never past the ceiling any safety guard has set this
                 * round — a local-PSI shrink that fired on the probe
                 * batch itself included. Batches still never grow after
                 * this one derivation. */
                if (next > batch_ceiling) next = batch_ceiling;
                batch = next;
                tightened = probe_tightened;
                uint64_t capped = moved < size ? moved : size;
                out->probe_accept_centi =
                    (int64_t)(capped * 10000ull / size);
            } else {
                batch = config->batch_min_bytes;
                tightened = 1;
                out->probe_accept_centi = -1;
            }
        }
        (void)step_ms; /* recorded via the write seam timestamps */
    }

    out->stopped_early = stopped;
    out->stop_reason = stop_reason;
    if (out->batches_accepted == 0) {
        out->status = MR_BAL_RUN_STOPPED;
    } else if (stopped) {
        out->status = MR_BAL_RUN_PARTIAL;
    } else {
        out->status = MR_BAL_RUN_OK;
    }
    return 0;
}

const char *mr_bal_run_status_name(int64_t status)
{
    switch (status) {
    case MR_BAL_RUN_OK: return "ok";
    case MR_BAL_RUN_PARTIAL: return "partial";
    case MR_BAL_RUN_STOPPED: return "stopped";
    case MR_BAL_RUN_UNSUPPORTED: return "unsupported";
    case MR_BAL_RUN_NO_SCOPE: return "no_scope";
    case MR_BAL_RUN_BAD_REQUEST: return "bad_request";
    default: return "invalid";
    }
}
