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

const char *mr_cold_confidence_name(enum mr_cold_confidence confidence);
const char *mr_cold_reason_name(enum mr_cold_reason reason);

#endif
