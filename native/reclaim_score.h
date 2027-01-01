/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R19-B file-first reclaim scoring and batch guards; R20 anonymous
 * candidate scoring.
 *
 * Header-only so the product engine and standalone fixture harnesses share
 * the exact same conservative rules.  Nothing here reads /proc, /sys or a
 * cgroup; every input is a measured value handed in by the caller.  Refault
 * risk uses only a bounded recent counter delta (pages) over its measured
 * window, never the lifetime workingset_refault_file/anon counters.
 * SwapCached is observation-only and never a score input.  Unknown
 * measurements stay negative and are never treated as zero.
 */
#ifndef MEMREDUCT_RECLAIM_SCORE_H
#define MEMREDUCT_RECLAIM_SCORE_H

#include <stdint.h>
#include <string.h>

#define MR_RS_MIB (1024LL * 1024LL)
#define MR_RS_REFAULT_LIMIT_BYTES (32LL * 1024LL * 1024LL)

enum mr_rs_reason {
    MR_RS_OK = 0,
    MR_RS_NO_COLD_PAGES = 1,
    MR_RS_ACTIVE_DOMINATED = 2,
    MR_RS_DIRTY_HIGH = 3,
    MR_RS_WRITEBACK_HIGH = 4,
    MR_RS_REFAULT_HIGH = 5,
    MR_RS_LOCAL_PSI_HIGH = 6,
    MR_RS_TELEMETRY_MISSING = 7,
    MR_RS_LOW_SCORE = 8,
    MR_RS_REFAULT_UNKNOWN = 9
};

enum mr_rs_guard_stop {
    MR_RS_GUARD_NONE = 0,
    MR_RS_GUARD_PRESSURE = 1,
    MR_RS_GUARD_SWAP_IO = 2,
    MR_RS_GUARD_REFAULT = 3,
    MR_RS_GUARD_NO_PROGRESS = 4
};

struct mr_rs_config {
    int64_t min_cold_bytes;
    int64_t dirty_skip_bytes;
    int64_t writeback_skip_bytes;
    int64_t refault_ratio_centi;
    int64_t max_refault_pages_per_s;
    int64_t psi_skip_centi;
    int64_t psi_penalty_centi;
};

struct mr_rs_scope_input {
    int64_t inactive_file;
    int64_t active_file;
    int64_t file_bytes;
    int64_t file_dirty;
    int64_t file_writeback;
    int64_t refault_delta_pages;
    int64_t refault_window_ms;
    int64_t page_size;
    int64_t local_psi;
};

struct mr_rs_scope_score {
    int eligible;
    int64_t score;
    int reason;
};

struct mr_rs_guard_input {
    int64_t psi_before_centi;
    int64_t psi_after_centi;
    int64_t swap_in_pages;
    int64_t swap_out_pages;
    int64_t refault_file_pages;
    int64_t accepted_bytes;
    int64_t page_size;
    int no_progress_streak;
};

struct mr_rs_guard_result {
    int stop;
};

static inline void mr_rs_config_default(struct mr_rs_config *cfg)
{
    if (cfg == NULL) return;
    memset(cfg, 0, sizeof(*cfg));
    cfg->min_cold_bytes = 8LL * MR_RS_MIB;
    cfg->dirty_skip_bytes = 8LL * MR_RS_MIB;
    cfg->writeback_skip_bytes = 8LL * MR_RS_MIB;
    cfg->refault_ratio_centi = 1000;
    cfg->max_refault_pages_per_s = 64;
    cfg->psi_skip_centi = 2000;
    cfg->psi_penalty_centi = 800;
}

static inline const char *mr_rs_reason_name(int reason)
{
    switch (reason) {
    case MR_RS_OK: return "ok";
    case MR_RS_NO_COLD_PAGES: return "no_cold_pages";
    case MR_RS_ACTIVE_DOMINATED: return "active_dominated";
    case MR_RS_DIRTY_HIGH: return "dirty_high";
    case MR_RS_WRITEBACK_HIGH: return "writeback_high";
    case MR_RS_REFAULT_HIGH: return "refault_high";
    case MR_RS_LOCAL_PSI_HIGH: return "local_psi_high";
    case MR_RS_TELEMETRY_MISSING: return "telemetry_missing";
    case MR_RS_LOW_SCORE: return "low_score";
    case MR_RS_REFAULT_UNKNOWN: return "refault_unknown";
    default: return "unknown";
    }
}

static inline const char *mr_rs_guard_name(int stop)
{
    switch (stop) {
    case MR_RS_GUARD_PRESSURE: return "pressure_worse";
    case MR_RS_GUARD_SWAP_IO: return "swap_io";
    case MR_RS_GUARD_REFAULT: return "refault";
    case MR_RS_GUARD_NO_PROGRESS: return "no_progress";
    default: return "none";
    }
}

static inline int64_t mr_rs_ratio_centi(int64_t part, int64_t total)
{
    if (part <= 0 || total <= 0) return 0;
    if (part >= total) return 10000;
    /* Exact floor(part * 10000 / total) without overflowing part * 10000.
     * part < total <= INT64_MAX, so r * 2 and r + 10000 both fit uint64_t. */
    uint64_t p = (uint64_t)part;
    uint64_t t = (uint64_t)total;
    uint64_t q = 0;
    uint64_t r = 0;
    for (int bit = 62; bit >= 0; bit--) {
        r <<= 1;
        q <<= 1;
        if (r >= t) {
            r -= t;
            q++;
        }
        if ((p >> bit) & 1u) {
            r += 10000u;
            if (r >= t) {
                q += r / t;
                r %= t;
            }
        }
    }
    return q > 10000u ? 10000 : (int64_t)q;
}

static inline int64_t mr_rs_sat_mul(int64_t a, int64_t b)
{
    if (a <= 0 || b <= 0) return 0;
    if (a > INT64_MAX / b) return INT64_MAX;
    return a * b;
}

/* Recent refault bytes per second, normalized from the measured window and
 * saturated before overflow. */
static inline int64_t mr_rs_refault_rate_bytes(int64_t delta_pages,
                                               int64_t page_size,
                                               int64_t window_ms)
{
    if (delta_pages <= 0 || page_size <= 0 || window_ms <= 0) return 0;
    int64_t bytes = mr_rs_sat_mul(delta_pages, page_size);
    int64_t scaled = mr_rs_sat_mul(bytes, 1000);
    return scaled / window_ms;
}

/* Recent refault pressure relative to the scope's current file footprint,
 * in hundredths of a percent (10000 = 100% of file_bytes per second). */
static inline int64_t mr_rs_refault_ratio_centi(int64_t delta_pages,
                                                int64_t page_size,
                                                int64_t window_ms,
                                                int64_t file_bytes)
{
    if (delta_pages <= 0 || page_size <= 0 || window_ms <= 0 ||
        file_bytes <= 0)
        return 0;
    int64_t rate = mr_rs_refault_rate_bytes(delta_pages, page_size,
                                            window_ms);
    return mr_rs_ratio_centi(rate, file_bytes);
}

/* Recent refault risk: either a high share of the current file footprint or
 * an absolute rate above the configured pages/s floor.  The absolute floor
 * keeps a large scope from hiding a hot working set behind a small ratio. */
static inline int mr_rs_recent_refault_high(const struct mr_rs_config *cfg,
                                            int64_t delta_pages,
                                            int64_t page_size,
                                            int64_t window_ms,
                                            int64_t file_bytes)
{
    if (cfg == NULL || delta_pages <= 0 || page_size <= 0 ||
        window_ms <= 0) return 0;
    int64_t rate = mr_rs_refault_rate_bytes(delta_pages, page_size,
                                            window_ms);
    if (file_bytes > 0 &&
        mr_rs_ratio_centi(rate, file_bytes) >= cfg->refault_ratio_centi)
        return 1;
    if (cfg->max_refault_pages_per_s > 0 &&
        rate > mr_rs_sat_mul(cfg->max_refault_pages_per_s, page_size))
        return 1;
    return 0;
}

static inline int mr_rs_scope_score(const struct mr_rs_config *cfg,
                                    const struct mr_rs_scope_input *in,
                                    struct mr_rs_scope_score *out)
{
    if (out == NULL) return -1;
    memset(out, 0, sizeof(*out));
    out->reason = MR_RS_TELEMETRY_MISSING;
    if (in == NULL) return 0;
    if (in->inactive_file < 0 || in->active_file < 0 ||
        in->file_bytes < 0 || in->file_dirty < 0 ||
        in->file_writeback < 0) return 0;
    if (in->refault_delta_pages < 0 || in->refault_window_ms <= 0 ||
        in->page_size <= 0) {
        out->reason = MR_RS_REFAULT_UNKNOWN;
        return 0;
    }
    if (in->inactive_file < cfg->min_cold_bytes) {
        out->reason = MR_RS_NO_COLD_PAGES;
        return 0;
    }
    if (in->active_file > 0 && in->inactive_file < in->active_file / 8) {
        out->reason = MR_RS_ACTIVE_DOMINATED;
        return 0;
    }
    if (in->local_psi >= 0 && in->local_psi >= cfg->psi_skip_centi) {
        out->reason = MR_RS_LOCAL_PSI_HIGH;
        return 0;
    }
    if (in->file_dirty >= 0 && in->file_dirty >= cfg->dirty_skip_bytes &&
        (in->file_dirty >= in->inactive_file / 4 ||
         in->file_dirty >= cfg->dirty_skip_bytes * 2)) {
        out->reason = MR_RS_DIRTY_HIGH;
        return 0;
    }
    if (in->file_writeback >= 0 &&
        in->file_writeback >= cfg->writeback_skip_bytes &&
        (in->file_writeback >= in->inactive_file / 8 ||
         in->file_writeback >= cfg->writeback_skip_bytes * 2)) {
        out->reason = MR_RS_WRITEBACK_HIGH;
        return 0;
    }
    int64_t refault_ratio = mr_rs_refault_ratio_centi(
        in->refault_delta_pages, in->page_size, in->refault_window_ms,
        in->file_bytes);
    if (mr_rs_recent_refault_high(cfg, in->refault_delta_pages,
                                  in->page_size, in->refault_window_ms,
                                  in->file_bytes)) {
        out->reason = MR_RS_REFAULT_HIGH;
        return 0;
    }

    int64_t score = in->inactive_file;
    if (in->active_file > 0) {
        int64_t penalty = in->active_file / 4;
        if (penalty > score / 2) penalty = score / 2;
        score -= penalty;
    }
    if (in->file_dirty > 0) {
        int64_t penalty = in->file_dirty * 2;
        if (penalty > score / 4) penalty = score / 4;
        score -= penalty;
    }
    if (in->file_writeback > 0) {
        int64_t penalty = in->file_writeback * 4;
        if (penalty > score / 2) penalty = score / 2;
        score -= penalty;
    }
    if (refault_ratio > 0) {
        int64_t discount = refault_ratio / 2;
        if (discount > 5000) discount = 5000;
        int64_t penalty = (score * discount) / 10000;
        score -= penalty;
    }
    if (in->local_psi > cfg->psi_penalty_centi) score /= 2;
    if (score <= 0) {
        out->score = 0;
        out->reason = MR_RS_LOW_SCORE;
        return 0;
    }
    out->eligible = 1;
    out->score = score;
    out->reason = MR_RS_OK;
    return 1;
}

enum mr_rs_anon_reason {
    MR_RS_ANON_OK = 0,
    MR_RS_ANON_NO_ANON = 1,
    MR_RS_ANON_ACTIVE_DOMINATED = 2,
    MR_RS_ANON_REFAULT_HIGH = 3,
    MR_RS_ANON_LOCAL_PSI_HIGH = 4,
    MR_RS_ANON_TELEMETRY_MISSING = 5,
    MR_RS_ANON_REFAULT_UNKNOWN = 6,
    MR_RS_ANON_LOW_SCORE = 7
};

struct mr_rs_anon_config {
    int64_t min_inactive_anon_bytes;
    int64_t refault_ratio_centi;
    int64_t psi_skip_centi;
    int64_t psi_penalty_centi;
};

struct mr_rs_anon_input {
    int64_t inactive_anon;
    int64_t active_anon;
    int64_t anon_bytes;
    int64_t refault_delta_pages;
    int64_t refault_window_ms;
    int64_t page_size;
    int64_t local_psi;
};

struct mr_rs_anon_score {
    int eligible;
    int64_t score;
    int reason;
};

static inline void mr_rs_anon_config_default(struct mr_rs_anon_config *cfg)
{
    if (cfg == NULL) return;
    memset(cfg, 0, sizeof(*cfg));
    cfg->min_inactive_anon_bytes = 16LL * MR_RS_MIB;
    cfg->refault_ratio_centi = 1000;
    cfg->psi_skip_centi = 1500;
    cfg->psi_penalty_centi = 800;
}

static inline const char *mr_rs_anon_reason_name(int reason)
{
    switch (reason) {
    case MR_RS_ANON_OK: return "ok";
    case MR_RS_ANON_NO_ANON: return "no_anon";
    case MR_RS_ANON_ACTIVE_DOMINATED: return "active_dominated";
    case MR_RS_ANON_REFAULT_HIGH: return "refault_high";
    case MR_RS_ANON_LOCAL_PSI_HIGH: return "local_psi_high";
    case MR_RS_ANON_TELEMETRY_MISSING: return "telemetry_missing";
    case MR_RS_ANON_REFAULT_UNKNOWN: return "refault_unknown";
    case MR_RS_ANON_LOW_SCORE: return "low_score";
    default: return "unknown";
    }
}

/* Pure anonymous candidate scoring.  The only refault input is a bounded
 * recent workingset_refault_anon delta over its measured window; lifetime
 * counters and SwapCached are never used as safety or score inputs. */
static inline int mr_rs_anon_scope_score(const struct mr_rs_anon_config *cfg,
                                         const struct mr_rs_anon_input *in,
                                         struct mr_rs_anon_score *out)
{
    if (out == NULL) return -1;
    memset(out, 0, sizeof(*out));
    out->reason = MR_RS_ANON_TELEMETRY_MISSING;
    if (in == NULL) return 0;
    if (in->inactive_anon < 0 || in->active_anon < 0 ||
        in->anon_bytes < 0) return 0;
    if (in->refault_delta_pages < 0 || in->refault_window_ms <= 0 ||
        in->page_size <= 0) {
        out->reason = MR_RS_ANON_REFAULT_UNKNOWN;
        return 0;
    }
    if (in->inactive_anon < cfg->min_inactive_anon_bytes ||
        in->anon_bytes == 0) {
        out->reason = MR_RS_ANON_NO_ANON;
        return 0;
    }
    if (in->active_anon > 0 && in->inactive_anon < in->active_anon / 8) {
        out->reason = MR_RS_ANON_ACTIVE_DOMINATED;
        return 0;
    }
    if (in->local_psi >= 0 && in->local_psi >= cfg->psi_skip_centi) {
        out->reason = MR_RS_ANON_LOCAL_PSI_HIGH;
        return 0;
    }
    int64_t rate = mr_rs_refault_rate_bytes(in->refault_delta_pages,
                                            in->page_size,
                                            in->refault_window_ms);
    int64_t refault_ratio = mr_rs_ratio_centi(rate, in->anon_bytes);
    if (refault_ratio >= cfg->refault_ratio_centi) {
        out->reason = MR_RS_ANON_REFAULT_HIGH;
        return 0;
    }
    int64_t score = in->inactive_anon;
    if (in->active_anon > 0) {
        int64_t penalty = in->active_anon / 8;
        if (penalty > score / 4) penalty = score / 4;
        score -= penalty;
    }
    if (refault_ratio > 0) {
        int64_t discount = refault_ratio / 2;
        if (discount > 5000) discount = 5000;
        int64_t penalty = (score / 10000) * discount +
                          ((score % 10000) * discount) / 10000;
        score -= penalty;
    }
    if (in->local_psi > cfg->psi_penalty_centi) score /= 2;
    if (score <= 0) {
        out->score = 0;
        out->reason = MR_RS_ANON_LOW_SCORE;
        return 0;
    }
    out->eligible = 1;
    out->score = score;
    out->reason = MR_RS_ANON_OK;
    return 1;
}

static inline int64_t mr_rs_next_batch_cap(int64_t current_cap,
                                           int64_t requested,
                                           int64_t accepted,
                                           int64_t observed_file,
                                           int64_t min_cap,
                                           int64_t max_cap)
{
    if (min_cap < 1) min_cap = 1;
    if (max_cap < min_cap) max_cap = min_cap;
    if (current_cap < min_cap) current_cap = min_cap;
    if (current_cap > max_cap) current_cap = max_cap;
    if (requested <= 0) return current_cap;
    int64_t accepted_centi = mr_rs_ratio_centi(accepted, requested);
    int64_t yield_centi = mr_rs_ratio_centi(observed_file, requested);
    if (accepted <= 0 || observed_file <= 0) {
        int64_t next = current_cap / 2;
        if (next < min_cap) next = min_cap;
        return next;
    }
    if (yield_centi >= 6000 && accepted_centi >= 7500) {
        int64_t next = current_cap + current_cap / 2;
        if (next > max_cap) next = max_cap;
        return next;
    }
    if (yield_centi < 2500 || accepted_centi < 5000) {
        int64_t next = current_cap / 2;
        if (next < min_cap) next = min_cap;
        return next;
    }
    return current_cap;
}

static inline int mr_rs_no_progress_step(int streak, int64_t observed_file,
                                         int *new_streak)
{
    int next = streak < 0 ? 0 : streak;
    if (observed_file > 0) next = 0;
    else next++;
    if (new_streak != NULL) *new_streak = next;
    return next >= 2 ? 1 : 0;
}

static inline int mr_rs_guard_eval(const struct mr_rs_guard_input *in,
                                   struct mr_rs_guard_result *out)
{
    if (out == NULL) return 0;
    out->stop = MR_RS_GUARD_NONE;
    if (in == NULL) return 0;
    if (in->psi_after_centi >= 2500 ||
        (in->psi_before_centi >= 0 && in->psi_after_centi >= 0 &&
         in->psi_after_centi >= in->psi_before_centi + 800)) {
        out->stop = MR_RS_GUARD_PRESSURE;
        return 1;
    }
    if (in->accepted_bytes > 0 && in->page_size > 0) {
        int64_t req_pages = in->accepted_bytes / in->page_size;
        int64_t limit = req_pages * 2 + 1000;
        if (in->swap_out_pages >= 0 && in->swap_out_pages > limit) {
            out->stop = MR_RS_GUARD_SWAP_IO;
            return 1;
        }
        if (in->swap_in_pages >= 0 && in->swap_in_pages > limit) {
            out->stop = MR_RS_GUARD_SWAP_IO;
            return 1;
        }
    }
    if (in->refault_file_pages > 0 && in->page_size > 0) {
        int64_t limit_pages = MR_RS_REFAULT_LIMIT_BYTES / in->page_size;
        if (limit_pages < 1) limit_pages = 1;
        if (in->refault_file_pages > limit_pages) {
            out->stop = MR_RS_GUARD_REFAULT;
            return 1;
        }
    }
    if (in->no_progress_streak >= 2) {
        out->stop = MR_RS_GUARD_NO_PROGRESS;
        return 1;
    }
    return 0;
}

#endif /* MEMREDUCT_RECLAIM_SCORE_H */
