/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R19-A result attribution helpers.
 *
 * The product result has three independent layers:
 *   - execution outcome: what the request/round actually did;
 *   - scope observation: before/after changes of the targeted cgroup scopes;
 *   - host observation: concurrent whole-machine and per-ZRAM readings.
 *
 * Scope and host observations are observations, not causal claims.  Without
 * a paired control, natural drift and unrelated workloads cannot be attributed
 * to this round.  Unknown measurements stay -1; they never become zero.
 *
 * Header-only so standalone C harnesses and the product build share the exact
 * same classification and formatting code without another link dependency.
 */
#ifndef MEMREDUCT_RESULT_ATTRIBUTION_H
#define MEMREDUCT_RESULT_ATTRIBUTION_H

#include <inttypes.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "zram_stats.h"

enum mr_ra_exec_outcome {
    MR_RA_EXEC_NONE = 0,
    MR_RA_EXEC_REFUSED = 1,
    MR_RA_EXEC_TELEMETRY_MISSING = 2,
    MR_RA_EXEC_CANCELLED = 3,
    MR_RA_EXEC_ERROR = 4,
    MR_RA_EXEC_NO_REQUEST = 5,
    MR_RA_EXEC_NOT_ACCEPTED = 6,
    MR_RA_EXEC_PARTIAL = 7,
    MR_RA_EXEC_ACCEPTED = 8
};

struct mr_ra_exec_facts {
    int cancelled;
    int refused;
    int error;
    int telemetry_missing;
    uint64_t requested_bytes;
    uint64_t accepted_bytes;
    uint64_t batches;
    uint64_t batches_accepted;
    uint64_t batches_rejected;
    uint64_t partial_observed_bytes;
};

static inline const char *mr_ra_exec_outcome_name(int outcome)
{
    switch (outcome) {
    case MR_RA_EXEC_REFUSED: return "refused";
    case MR_RA_EXEC_TELEMETRY_MISSING: return "telemetry_missing";
    case MR_RA_EXEC_CANCELLED: return "cancelled";
    case MR_RA_EXEC_ERROR: return "error";
    case MR_RA_EXEC_NO_REQUEST: return "no_request";
    case MR_RA_EXEC_NOT_ACCEPTED: return "not_accepted";
    case MR_RA_EXEC_PARTIAL: return "partial";
    case MR_RA_EXEC_ACCEPTED: return "accepted";
    default: return "none";
    }
}

/* Execution outcome only.  Scope and host deltas are deliberately absent:
 * they cannot turn a round into a "net gain" or "partial gain" execution
 * result.  accepted_bytes is the backend's measured reduction (which can be
 * masked by concurrent allocations), so execution acceptance is decided from
 * batch-level facts: accepted batches, rejected batches, and partial
 * observation on a rejected batch. */
static inline int mr_ra_classify_execution(const struct mr_ra_exec_facts *f)
{
    if (f == NULL) return MR_RA_EXEC_NONE;
    if (f->cancelled) return MR_RA_EXEC_CANCELLED;
    if (f->error) return MR_RA_EXEC_ERROR;
    if (f->telemetry_missing) return MR_RA_EXEC_TELEMETRY_MISSING;
    if (f->refused) return MR_RA_EXEC_REFUSED;
    /* A batch attempt is a sent request even when the backend records zero
     * requested bytes for a rejected write.  Only zero attempted batches mean
     * no request was sent. */
    if (f->batches == 0) return MR_RA_EXEC_NO_REQUEST;
    if (f->batches_accepted == 0) return MR_RA_EXEC_NOT_ACCEPTED;
    if (f->batches_accepted < f->batches ||
        f->batches_rejected > 0 || f->partial_observed_bytes > 0)
        return MR_RA_EXEC_PARTIAL;
    return MR_RA_EXEC_ACCEPTED;
}

/* Stop names that mean the round refused to start or was blocked by a
 * policy/guard before any request was sent.  No-work stops (no_target,
 * no_cold_pages, no_anon, no_gain, budget_spent, target_met, none) are not
 * refusals: they classify as no_request when no batch was executed. */
static inline int mr_ra_stop_is_refusal(const char *stop)
{
    if (stop == NULL) return 0;
    return strcmp(stop, "busy") == 0 ||
           strcmp(stop, "not_delegated") == 0 ||
           strcmp(stop, "wrong_owner") == 0 ||
           strcmp(stop, "refused") == 0 ||
           strcmp(stop, "pressure_baseline") == 0 ||
           strcmp(stop, "zram_unhealthy") == 0 ||
           strcmp(stop, "zram_full") == 0 ||
           strcmp(stop, "zram_ratio_low") == 0 ||
           strcmp(stop, "zram_unreadable") == 0 ||
           strcmp(stop, "zram_no_limit") == 0 ||
           strcmp(stop, "psi_high") == 0 ||
           strcmp(stop, "refault_high") == 0 ||
           strcmp(stop, "refault_unknown") == 0 ||
           strcmp(stop, "swapping") == 0 ||
           strcmp(stop, "backend_unknown") == 0 ||
           strcmp(stop, "disk_swap_active") == 0 ||
           strcmp(stop, "bad_swappiness") == 0 ||
           strcmp(stop, "no_scope") == 0;
}

static inline int mr_ra_stop_is_error(const char *stop)
{
    if (stop == NULL) return 0;
    return strcmp(stop, "error") == 0 ||
           strcmp(stop, "scope_open_failed") == 0 ||
           strcmp(stop, "scope_gone") == 0 ||
           strcmp(stop, "scope_permission") == 0 ||
           strcmp(stop, "write_error") == 0 ||
           strcmp(stop, "short_write") == 0 ||
           strcmp(stop, "identity_changed") == 0;
}

/* A delta is known only when both endpoints are known.  Unknown stays -1,
 * but a real -1-byte delta is valid and must not be confused with unknown:
 * callers that format a delta carry the explicit valid flag. */
struct mr_ra_delta {
    int64_t value;
    int valid;
};

static inline struct mr_ra_delta mr_ra_delta_pair(int64_t before, int64_t after)
{
    struct mr_ra_delta d;
    d.value = -1;
    d.valid = 0;
    if (before >= 0 && after >= 0) {
        d.value = after - before;
        d.valid = 1;
    }
    return d;
}

static inline int mr_ra_delta_known(int64_t before, int64_t after, int64_t *delta)
{
    struct mr_ra_delta d = mr_ra_delta_pair(before, after);
    if (delta != NULL) *delta = d.value;
    return d.valid;
}

/* Monotonic kernel/cgroup counters: a lower value means the counter was
 * reset or the object was recreated, so the interval is unknown, not a
 * negative observation. */
static inline int mr_ra_counter_delta(int64_t before, int64_t after, int64_t *delta)
{
    if (delta != NULL) *delta = -1;
    if (before < 0 || after < 0 || after < before) return 0;
    if (delta != NULL) *delta = after - before;
    return 1;
}

static inline void mr_ra_counter_delta_pair(int64_t before, int64_t after,
                                            int64_t *value, int *valid)
{
    int64_t d = -1;
    int ok = mr_ra_counter_delta(before, after, &d);
    if (value != NULL) *value = d;
    if (valid != NULL) *valid = ok;
}

/* Accumulate per-interval host counter deltas.  One unknown interval makes
 * the whole round unknown; known intervals must never hide a missing one. */
struct mr_ra_counter_accum {
    int64_t value;
    int valid;
    int seen;
};

static inline void mr_ra_counter_accum_init(struct mr_ra_counter_accum *a)
{
    if (a == NULL) return;
    a->value = -1;
    a->valid = 1;
    a->seen = 0;
}

static inline void mr_ra_counter_accum_add(struct mr_ra_counter_accum *a, int64_t delta)
{
    if (a == NULL) return;
    if (delta < 0) {
        a->valid = 0;
        a->value = -1;
        return;
    }
    if (!a->valid) return;
    if (!a->seen) {
        a->value = 0;
        a->seen = 1;
    }
    a->value += delta;
}

static inline int64_t mr_ra_counter_accum_result(const struct mr_ra_counter_accum *a)
{
    if (a == NULL || !a->valid || !a->seen) return -1;
    return a->value;
}

static inline int mr_ra_scope_observed_change(int valid, int64_t file_delta,
                                              int64_t anon_delta,
                                              int64_t swap_delta)
{
    if (!valid) return 0;
    if (file_delta != -1 && file_delta != 0) return 1;
    if (anon_delta != -1 && anon_delta != 0) return 1;
    if (swap_delta != -1 && swap_delta != 0) return 1;
    return 0;
}

static inline int mr_ra_host_observed_change(int valid, int64_t mem_available_delta,
                                             int64_t swap_cached_delta)
{
    if (!valid) return 0;
    if (mem_available_delta != -1 && mem_available_delta != 0) return 1;
    if (swap_cached_delta != -1 && swap_cached_delta != 0) return 1;
    return 0;
}

/* No paired control exists in the product path, so no causal attribution is
 * possible.  Kept as a function so callers/tests cannot accidentally turn a
 * concurrent observation into a software net-gain claim. */
static inline int mr_ra_causal_attribution_possible(void)
{
    return 0;
}

struct mr_ra_zram_dev_obs {
    char name[MR_ZRAM_NAME_MAX];
    int readable;
    int healthy;
    int degraded;
    int in_swaps;
    int priority;
    int64_t disksize;
    int64_t limit;
    int64_t used_before;
    int64_t used_after;
    int64_t used_delta;
    int used_delta_valid;
    int64_t orig_before;
    int64_t orig_after;
    int64_t orig_delta;
    int orig_delta_valid;
    int64_t compr_before;
    int64_t compr_after;
    int64_t compr_delta;
    int compr_delta_valid;
    int64_t failed_reads_before;
    int64_t failed_reads_after;
    int64_t failed_reads_delta;
    int failed_reads_delta_valid;
    int64_t failed_writes_before;
    int64_t failed_writes_after;
    int64_t failed_writes_delta;
    int failed_writes_delta_valid;
    int64_t swap_used_before_kb;
    int64_t swap_used_after_kb;
    int64_t swap_used_delta_kb;
    int swap_used_delta_valid;
    int64_t ratio_centi;
    char algorithm[32];
};

static inline void mr_ra_zram_dev_obs_init(struct mr_ra_zram_dev_obs *o)
{
    if (o == NULL) return;
    memset(o, 0, sizeof *o);
    o->priority = -1;
    o->disksize = -1;
    o->limit = -1;
    o->used_before = o->used_after = o->used_delta = -1;
    o->used_delta_valid = 0;
    o->orig_before = o->orig_after = o->orig_delta = -1;
    o->orig_delta_valid = 0;
    o->compr_before = o->compr_after = o->compr_delta = -1;
    o->compr_delta_valid = 0;
    o->failed_reads_before = o->failed_reads_after = o->failed_reads_delta = -1;
    o->failed_reads_delta_valid = 0;
    o->failed_writes_before = o->failed_writes_after = o->failed_writes_delta = -1;
    o->failed_writes_delta_valid = 0;
    o->swap_used_before_kb = o->swap_used_after_kb = o->swap_used_delta_kb = -1;
    o->swap_used_delta_valid = 0;
    o->ratio_centi = -1;
}

static inline void mr_ra_copy_str(char *dst, size_t cap, const char *src)
{
    if (dst == NULL || cap == 0) return;
    if (src == NULL) { dst[0] = '\0'; return; }
    size_t n = strlen(src);
    if (n >= cap) n = cap - 1;
    memcpy(dst, src, n);
    dst[n] = '\0';
}

/* Per-device before/after/delta.  A missing or unreadable side leaves its
 * fields and every delta at -1; nothing is summed across devices here. */
static inline int mr_ra_zram_device_delta(const struct mr_zram_dev *before,
                                          const struct mr_zram_dev *after,
                                          struct mr_ra_zram_dev_obs *out)
{
    if (out == NULL) return 0;
    mr_ra_zram_dev_obs_init(out);
    if (before == NULL && after == NULL) return 0;
    const struct mr_zram_dev *src_after =
        (after != NULL && after->readable) ? after : NULL;
    const struct mr_zram_dev *src_before =
        (before != NULL && before->readable) ? before : NULL;
    const struct mr_zram_dev *src = src_after != NULL ? src_after : src_before;
    if (src != NULL) {
        mr_ra_copy_str(out->name, sizeof out->name, src->name);
        out->healthy = src->healthy;
        out->degraded = src->degraded;
        out->in_swaps = src->in_swaps;
        out->priority = src->in_swaps ? src->priority : -1;
        out->disksize = src->disksize;
        out->limit = src->limit;
        out->ratio_centi = src->ratio_centi > 0 ? src->ratio_centi : -1;
        mr_ra_copy_str(out->algorithm, sizeof out->algorithm, src->algorithm);
    } else if (after != NULL) {
        mr_ra_copy_str(out->name, sizeof out->name, after->name);
    } else if (before != NULL) {
        mr_ra_copy_str(out->name, sizeof out->name, before->name);
    }
    out->readable = src_after != NULL ? 1 : 0;
    if (src_before != NULL) {
        out->used_before = src_before->used;
        out->orig_before = src_before->orig;
        out->compr_before = src_before->compr;
        out->failed_reads_before = src_before->failed_reads;
        out->failed_writes_before = src_before->failed_writes;
        out->swap_used_before_kb = src_before->swap_used_kb;
    }
    if (src_after != NULL) {
        out->used_after = src_after->used;
        out->orig_after = src_after->orig;
        out->compr_after = src_after->compr;
        out->failed_reads_after = src_after->failed_reads;
        out->failed_writes_after = src_after->failed_writes;
        out->swap_used_after_kb = src_after->swap_used_kb;
    }
    if (src_before != NULL && src_after != NULL) {
        struct mr_ra_delta d;
        d = mr_ra_delta_pair(src_before->used, src_after->used);
        out->used_delta = d.value;
        out->used_delta_valid = d.valid;
        d = mr_ra_delta_pair(src_before->orig, src_after->orig);
        out->orig_delta = d.value;
        out->orig_delta_valid = d.valid;
        d = mr_ra_delta_pair(src_before->compr, src_after->compr);
        out->compr_delta = d.value;
        out->compr_delta_valid = d.valid;
        mr_ra_counter_delta_pair(src_before->failed_reads,
                                 src_after->failed_reads,
                                 &out->failed_reads_delta,
                                 &out->failed_reads_delta_valid);
        mr_ra_counter_delta_pair(src_before->failed_writes,
                                 src_after->failed_writes,
                                 &out->failed_writes_delta,
                                 &out->failed_writes_delta_valid);
        d = mr_ra_delta_pair(src_before->swap_used_kb, src_after->swap_used_kb);
        out->swap_used_delta_kb = d.value;
        out->swap_used_delta_valid = d.valid;
    }
    return out->readable;
}

struct mr_ra_writer {
    char *buf;
    size_t cap;
    size_t len;
    int overflow;
};

static inline void mr_ra_writer_init(struct mr_ra_writer *w, char *buf, size_t cap)
{
    if (w == NULL) return;
    w->buf = buf;
    w->cap = cap;
    w->len = 0;
    w->overflow = 0;
    if (buf != NULL && cap > 0) buf[0] = '\0';
}

static inline void mr_ra_writer_append(struct mr_ra_writer *w, const char *text)
{
    if (w == NULL || text == NULL) return;
    size_t n = strlen(text);
    if (w->buf != NULL) {
        if (w->len + n >= w->cap) {
            w->overflow = 1;
            return;
        }
        memcpy(w->buf + w->len, text, n);
        w->len += n;
        w->buf[w->len] = '\0';
    } else {
        w->len += n;
    }
}

static inline void mr_ra_writer_appendf(struct mr_ra_writer *w, const char *fmt, ...)
{
    if (w == NULL || fmt == NULL) return;
    char tmp[1024];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(tmp, sizeof tmp, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= sizeof tmp) {
        w->overflow = 1;
        return;
    }
    mr_ra_writer_append(w, tmp);
}

static inline void mr_ra_json_escape(const char *src, char *dst, size_t cap)
{
    if (dst == NULL || cap == 0) return;
    size_t out = 0;
    if (src != NULL) {
        for (const char *p = src; *p != '\0' && out + 1 < cap; p++) {
            unsigned char c = (unsigned char)*p;
            if (c == '"' || c == '\\') {
                if (out + 2 >= cap) break;
                dst[out++] = '\\';
                dst[out++] = (char)c;
            } else if (c < 0x20) {
                if (out + 6 >= cap) break;
                int n = snprintf(dst + out, cap - out, "\\u%04x", c);
                if (n < 0) break;
                out += (size_t)n;
            } else {
                dst[out++] = (char)c;
            }
        }
    }
    dst[out] = '\0';
}

static inline void mr_ra_mib_text(int64_t bytes, char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return;
    if (bytes < 0) { mr_ra_copy_str(buf, cap, "unknown"); return; }
    if (bytes >= 1073741824LL)
        snprintf(buf, cap, "%.1f GiB", (double)bytes / 1073741824.0);
    else
        snprintf(buf, cap, "%.1f MiB", (double)bytes / 1048576.0);
}

static inline void mr_ra_delta_text_valid(int64_t bytes, int valid,
                                          char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return;
    if (!valid) { mr_ra_copy_str(buf, cap, "unknown"); return; }
    if (bytes == 0) { mr_ra_copy_str(buf, cap, "+0.0 MiB"); return; }
    uint64_t mag = bytes < 0 ? (uint64_t)(-(bytes + 1)) + 1 : (uint64_t)bytes;
    const char *sign = bytes < 0 ? "-" : "+";
    if (mag < 1024)
        snprintf(buf, cap, "%s%" PRIu64 " B", sign, mag);
    else if (mag < 1048576)
        snprintf(buf, cap, "%s%.1f KiB", sign, (double)mag / 1024.0);
    else if (mag < 1073741824ULL)
        snprintf(buf, cap, "%s%.1f MiB", sign, (double)mag / 1048576.0);
    else
        snprintf(buf, cap, "%s%.1f GiB", sign, (double)mag / 1073741824.0);
}

static inline void mr_ra_delta_text(int64_t bytes, char *buf, size_t cap)
{
    mr_ra_delta_text_valid(bytes, bytes != -1, buf, cap);
}

static inline void mr_ra_zram_devices_json_emit(const struct mr_ra_zram_dev_obs *devs,
                                                int count, struct mr_ra_writer *w)
{
    mr_ra_writer_append(w, "[");
    if (devs != NULL) {
        for (int i = 0; i < count; i++) {
            const struct mr_ra_zram_dev_obs *d = &devs[i];
            char name[MR_ZRAM_NAME_MAX * 6 + 1];
            char alg[sizeof d->algorithm * 6 + 1];
            mr_ra_json_escape(d->name, name, sizeof name);
            mr_ra_json_escape(d->algorithm, alg, sizeof alg);
            if (i > 0) mr_ra_writer_append(w, ",");
            mr_ra_writer_append(w, "{");
            mr_ra_writer_appendf(w, "\"name\":\"%s\",", name);
            mr_ra_writer_appendf(w,
                "\"readable\":%d,\"healthy\":%d,\"degraded\":%d,"
                "\"in_swaps\":%d,\"priority\":%d,",
                d->readable, d->healthy, d->degraded, d->in_swaps, d->priority);
            mr_ra_writer_appendf(w,
                "\"disksize\":%" PRId64 ",\"limit\":%" PRId64 ","
                "\"used_before\":%" PRId64 ",\"used_after\":%" PRId64
                ",\"used_delta\":%" PRId64 ",\"used_delta_valid\":%d,",
                d->disksize, d->limit, d->used_before, d->used_after,
                d->used_delta, d->used_delta_valid);
            mr_ra_writer_appendf(w,
                "\"orig_before\":%" PRId64 ",\"orig_after\":%" PRId64
                ",\"orig_delta\":%" PRId64 ",\"orig_delta_valid\":%d,"
                "\"compr_before\":%" PRId64 ",\"compr_after\":%" PRId64
                ",\"compr_delta\":%" PRId64 ",\"compr_delta_valid\":%d,",
                d->orig_before, d->orig_after, d->orig_delta,
                d->orig_delta_valid, d->compr_before, d->compr_after,
                d->compr_delta, d->compr_delta_valid);
            mr_ra_writer_appendf(w,
                "\"failed_reads_before\":%" PRId64
                ",\"failed_reads_after\":%" PRId64
                ",\"failed_reads_delta\":%" PRId64
                ",\"failed_reads_delta_valid\":%d,"
                "\"failed_writes_before\":%" PRId64
                ",\"failed_writes_after\":%" PRId64
                ",\"failed_writes_delta\":%" PRId64
                ",\"failed_writes_delta_valid\":%d,",
                d->failed_reads_before, d->failed_reads_after,
                d->failed_reads_delta, d->failed_reads_delta_valid,
                d->failed_writes_before, d->failed_writes_after,
                d->failed_writes_delta, d->failed_writes_delta_valid);
            mr_ra_writer_appendf(w,
                "\"swap_used_before_kb\":%" PRId64
                ",\"swap_used_after_kb\":%" PRId64
                ",\"swap_used_delta_kb\":%" PRId64
                ",\"swap_used_delta_valid\":%d,"
                "\"ratio_centi\":%" PRId64 ",\"algorithm\":\"%s\"}",
                d->swap_used_before_kb, d->swap_used_after_kb,
                d->swap_used_delta_kb, d->swap_used_delta_valid,
                d->ratio_centi, alg);
        }
    }
    mr_ra_writer_append(w, "]");
}

static inline size_t mr_ra_zram_devices_json_required(
    const struct mr_ra_zram_dev_obs *devs, int count)
{
    struct mr_ra_writer w;
    mr_ra_writer_init(&w, NULL, 0);
    mr_ra_zram_devices_json_emit(devs, count, &w);
    if (w.overflow) return 0;
    return w.len + 1;
}

static inline int mr_ra_zram_devices_json(const struct mr_ra_zram_dev_obs *devs,
                                          int count, char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return -1;
    buf[0] = '\0';
    size_t need = mr_ra_zram_devices_json_required(devs, count);
    if (need == 0 || cap < need) return -1;
    struct mr_ra_writer w;
    mr_ra_writer_init(&w, buf, cap);
    mr_ra_zram_devices_json_emit(devs, count, &w);
    if (w.overflow || w.len + 1 > cap) {
        buf[0] = '\0';
        return -1;
    }
    return 0;
}

static inline void mr_ra_zram_devices_text_emit(const struct mr_ra_zram_dev_obs *devs,
                                                int count, struct mr_ra_writer *w)
{
    if (devs == NULL || count <= 0) {
        mr_ra_writer_append(w, "none");
        return;
    }
    for (int i = 0; i < count; i++) {
        const struct mr_ra_zram_dev_obs *d = &devs[i];
        if (i > 0) mr_ra_writer_append(w, "; ");
        if (!d->readable) {
            mr_ra_writer_appendf(w, "%s unreadable", d->name);
            continue;
        }
        char before[32], after[32], delta[32], ratio[32];
        mr_ra_mib_text(d->used_before, before, sizeof before);
        mr_ra_mib_text(d->used_after, after, sizeof after);
        mr_ra_delta_text_valid(d->used_delta, d->used_delta_valid, delta, sizeof delta);
        if (d->ratio_centi > 0)
            snprintf(ratio, sizeof ratio, "%.1f:1", (double)d->ratio_centi / 100.0);
        else
            mr_ra_copy_str(ratio, sizeof ratio, "unknown");
        const char *operational = d->healthy ? "healthy" : "unhealthy";
        mr_ra_writer_appendf(w,
            "%s used %s -> %s (%s) ratio %s operational %s degraded %s",
            d->name, before, after, delta, ratio, operational,
            d->degraded ? "yes" : "no");
        if (d->failed_writes_before >= 0)
            mr_ra_writer_appendf(w, " failed_writes %" PRId64,
                                 d->failed_writes_before);
        else if (d->failed_writes_after >= 0)
            mr_ra_writer_appendf(w, " failed_writes %" PRId64,
                                 d->failed_writes_after);
        else
            mr_ra_writer_append(w, " failed_writes unknown");
        if (d->failed_writes_delta_valid)
            mr_ra_writer_appendf(w, " new_failed_writes %" PRId64,
                                 d->failed_writes_delta);
        else
            mr_ra_writer_append(w, " new_failed_writes unknown");
    }
}

static inline void mr_ra_zram_devices_text_compact_emit(
    const struct mr_ra_zram_dev_obs *devs, int count, int max_devices,
    struct mr_ra_writer *w)
{
    if (devs == NULL || count <= 0) {
        mr_ra_writer_append(w, "none");
        return;
    }
    int limit = count;
    if (max_devices > 0 && limit > max_devices) limit = max_devices;
    for (int i = 0; i < limit; i++) {
        const struct mr_ra_zram_dev_obs *d = &devs[i];
        if (i > 0) mr_ra_writer_append(w, "; ");
        if (!d->readable) {
            mr_ra_writer_appendf(w, "%s unreadable", d->name);
            continue;
        }
        char delta[32];
        mr_ra_delta_text_valid(d->used_delta, d->used_delta_valid,
                               delta, sizeof delta);
        const char *operational = d->healthy ? "healthy" : "unhealthy";
        mr_ra_writer_appendf(w, "%s %s operational %s degraded %s",
                             d->name, delta, operational,
                             d->degraded ? "yes" : "no");
        if (d->failed_writes_before >= 0)
            mr_ra_writer_appendf(w, " failed_writes %" PRId64,
                                 d->failed_writes_before);
        else if (d->failed_writes_after >= 0)
            mr_ra_writer_appendf(w, " failed_writes %" PRId64,
                                 d->failed_writes_after);
        else
            mr_ra_writer_append(w, " failed_writes unknown");
        if (d->failed_writes_delta_valid)
            mr_ra_writer_appendf(w, " new_failed_writes %" PRId64,
                                 d->failed_writes_delta);
        else
            mr_ra_writer_append(w, " new_failed_writes unknown");
    }
}

static inline int mr_ra_zram_devices_text_compact(
    const struct mr_ra_zram_dev_obs *devs, int count, int max_devices,
    char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return -1;
    buf[0] = '\0';
    struct mr_ra_writer w;
    mr_ra_writer_init(&w, buf, cap);
    mr_ra_zram_devices_text_compact_emit(devs, count, max_devices, &w);
    if (w.overflow || w.len + 1 > cap) {
        buf[0] = '\0';
        return -1;
    }
    return 0;
}

static inline int mr_ra_zram_devices_text(const struct mr_ra_zram_dev_obs *devs,
                                          int count, char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return -1;
    buf[0] = '\0';
    struct mr_ra_writer w;
    mr_ra_writer_init(&w, buf, cap);
    mr_ra_zram_devices_text_emit(devs, count, &w);
    if (w.overflow || w.len + 1 > cap) {
        buf[0] = '\0';
        return -1;
    }
    return 0;
}

#endif /* MEMREDUCT_RESULT_ATTRIBUTION_H */
