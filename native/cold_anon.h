/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R13: cold anonymous page evidence (read-only, unprivileged).
 *
 * What this is NOT:
 *   - It is not a per-page coldness oracle.  DAMON's admin interface is
 *     root-only on the target kernel; page_idle is root-only; pagemap PFNs
 *     are restricted; mincore/process_vm_readv need access to the target's
 *     memory.  None of those are used here.
 *   - inactive_anon is not an exact cold capacity.  Under MGLRU it can be 0
 *     for a scope whose pages are actually cold, and it can be large for a
 *     scope that is about to refault.
 *   - Process idle time or RSS/PSS size is not evidence that all of its
 *     memory is cold.
 *
 * What it does: samples the cgroup's own memory.stat counters twice and
 * computes observed deltas (refault/activate/restore/pgscan/pgsteal) plus the
 * inactive_anon fraction.  Only when the evidence is sufficient does it emit
 * an *estimate* (inactive_anon * cold_fraction_percent) and allow a
 * candidate.  Otherwise the estimate is 0 and candidate_allowed is 0.
 */
#ifndef MEMREDUCT_COLD_ANON_H
#define MEMREDUCT_COLD_ANON_H

#include <stdint.h>

enum mr_cold_confidence {
    MR_COLD_UNKNOWN = 0,
    MR_COLD_NONE = 1,
    MR_COLD_WEAK = 2,
    MR_COLD_SUFFICIENT = 3
};

enum mr_cold_reason {
    MR_COLD_REASON_NONE = 0,
    MR_COLD_REASON_MISSING_TELEMETRY = 1,
    MR_COLD_REASON_WINDOW_TOO_SHORT = 2,
    MR_COLD_REASON_COUNTER_RESET = 3,
    MR_COLD_REASON_LOW_INACTIVE = 4,
    MR_COLD_REASON_HIGH_REFAULT = 5,
    MR_COLD_REASON_HIGH_ACTIVATE = 6,
    MR_COLD_REASON_HIGH_PSI = 7,
    MR_COLD_REASON_INSUFFICIENT_EVIDENCE = 8,
    MR_COLD_REASON_SUFFICIENT = 9
};

struct mr_cold_anon_sample {
    int64_t t_ms;
    int valid;
    int64_t anon_bytes;
    int64_t inactive_anon_bytes;
    int64_t active_anon_bytes;
    int64_t swapcached_bytes;
    int64_t refault_anon_pages;
    int64_t activate_anon_pages;
    int64_t restore_anon_pages;
    int64_t pgscan_pages;
    int64_t pgsteal_pages;
    int64_t psi_some_avg10_centi;
};

struct mr_cold_anon_config {
    uint32_t min_window_ms;
    uint32_t min_inactive_fraction_percent;
    uint32_t sufficient_inactive_fraction_percent;
    uint32_t max_refault_pages_per_s;
    uint32_t max_activate_pages_per_s;
    uint32_t max_psi_some_centi;
    uint32_t cold_fraction_percent;
    uint64_t min_candidate_bytes;
};

struct mr_cold_anon_evidence {
    int valid;
    int64_t window_ms;
    int64_t anon_bytes;
    int64_t inactive_anon_bytes;
    int64_t active_anon_bytes;
    int64_t swapcached_bytes;
    int64_t refault_anon_delta_pages;
    int64_t activate_anon_delta_pages;
    int64_t restore_anon_delta_pages;
    int64_t pgscan_delta_pages;
    int64_t pgsteal_delta_pages;
    int64_t refault_anon_pages_per_s;
    int64_t activate_anon_pages_per_s;
    int64_t pgsteal_pages_per_s;
    int64_t psi_some_avg10_centi;
    int inactive_fraction_percent;
    enum mr_cold_confidence confidence;
    enum mr_cold_reason reason;
    int64_t observed_inactive_anon_bytes;
    int64_t estimated_cold_bytes;
    int candidate_allowed;
};

/* R14/R15: multi-window capacity model.  All fields are estimates or bounds,
 * not a per-page coldness oracle.  Accounting is deliberately non-additive:
 *   resident_anon_bytes is the latest cgroup anon counter;
 *   active_anon_max_bytes is the max active_anon across windows; it is an
 *     LRU statistic, NOT a strict working-set boundary;
 *   cold_candidate_bytes is the conservative min estimated_cold across
 *     windows, and is 0 unless every window is SUFFICIENT; it is a
 *     policy-allowed candidate, NOT measured actual cold capacity;
 *   unclassified_anon_bytes = max(0, resident - active_anon_max -
 *     cold_candidate); it is not claimed as cold;
 *   swapcached_bytes is reported separately and never added to anon;
 *   compression_cost_bytes = cold_candidate / zram_ratio_orig_to_used
 *     (physical cost; orig_data_size / mem_used_total);
 *   cold_candidate_net_bytes = cold_candidate * (1 - 1/ratio) (theoretical
 *     net physical freed if the candidate were swapped to zram);
 *   theoretical_gross_ceiling_bytes = latest inactive_anon (upper bound if
 *     every inactive page were cold, which is not claimed);
 *   theoretical_net_ceiling_bytes = gross ceiling * (1 - 1/ratio).
 */
struct mr_cold_anon_capacity {
    int valid;
    size_t windows;
    size_t sufficient_windows;
    int all_windows_sufficient;
    int candidate_allowed;
    enum mr_cold_confidence confidence;
    enum mr_cold_reason reason;
    int64_t resident_anon_bytes;
    int64_t active_anon_max_bytes;
    int64_t inactive_anon_latest_bytes;
    int64_t inactive_anon_min_bytes;
    int64_t inactive_anon_max_bytes;
    int64_t swapcached_bytes;
    int64_t cold_candidate_bytes;
    int64_t cold_candidate_low_bytes;
    int64_t cold_candidate_high_bytes;
    int64_t unclassified_anon_bytes;
    int64_t accounting_residual_bytes;
    int64_t compression_cost_bytes;
    int64_t cold_candidate_net_bytes;
    int64_t theoretical_gross_ceiling_bytes;
    int64_t theoretical_net_ceiling_bytes;
    double zram_ratio_orig_to_used;
    int inactive_fraction_min_percent;
    int inactive_fraction_max_percent;
    int64_t refault_pages_per_s_max;
    int64_t activate_pages_per_s_max;
    int64_t psi_some_avg10_centi_max;
    char note[160];
};

void mr_cold_anon_config_default(struct mr_cold_anon_config *cfg);

/* Read one sample from a cgroup directory (memory.stat) and PSI file. */
int mr_cold_anon_read_sample(const char *cgroup_dir, const char *psi_path,
                             struct mr_cold_anon_sample *out);

/* Pure evaluation of two samples.  Deterministic; no I/O. */
int mr_cold_anon_evaluate(const struct mr_cold_anon_sample *before,
                          const struct mr_cold_anon_sample *after,
                          const struct mr_cold_anon_config *cfg,
                          struct mr_cold_anon_evidence *out);

/* Read two samples separated by window_ms and evaluate. */
int mr_cold_anon_sample(const char *cgroup_dir, const char *psi_path,
                        uint32_t window_ms,
                        const struct mr_cold_anon_config *cfg,
                        struct mr_cold_anon_evidence *out);

/* Aggregate already-evaluated windows into a conservative capacity model.
 * Pure/deterministic; no I/O.  Returns 0 when all windows are valid, -1 when
 * any window is invalid/missing (out is still zeroed and fail-closed). */
int mr_cold_anon_capacity_evaluate(
    const struct mr_cold_anon_evidence *windows, size_t n,
    const struct mr_cold_anon_config *cfg,
    double zram_ratio_orig_to_used,
    struct mr_cold_anon_capacity *out);

const char *mr_cold_confidence_name(enum mr_cold_confidence confidence);
const char *mr_cold_reason_name(enum mr_cold_reason reason);

#endif
