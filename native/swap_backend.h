/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R13: read-only swap backend diagnosis.
 *
 * Answers the question R12 left open: where do newly swapped-out anonymous
 * pages actually go?  The module only reads /proc and /sys (and optionally a
 * cgroup directory); it never writes a swap/ZRAM setting, never calls
 * swapon/swapoff and never changes a priority.
 *
 * Key facts it makes explicit:
 *   - ZRAM logical capacity (disksize) is not the same as used swap slots,
 *     compressed data, or physical RAM used by the zram device.
 *   - A healthy compression ratio does NOT prove new anonymous pages will
 *     enter ZRAM: memory.reclaim's swappiness only balances anon vs file
 *     reclaim; the kernel's swap allocator chooses the backend.
 *   - The observed backend is classified from deltas between two snapshots
 *     (zram orig/used growth vs disk swap used growth), never assumed.
 *   - Missing or inconsistent telemetry is fail-closed: risk is UNKNOWN and
 *     no ZRAM-only claim is made.
 */
#ifndef MEMREDUCT_SWAP_BACKEND_H
#define MEMREDUCT_SWAP_BACKEND_H

#include <stddef.h>
#include <stdint.h>
#include "zram_stats.h"

#define MR_SWAP_MAX_DEVICES 16

enum mr_swap_kind {
    MR_SWAP_KIND_UNKNOWN = 0,
    MR_SWAP_KIND_ZRAM = 1,
    MR_SWAP_KIND_DISK = 2
};

enum mr_swap_backend_observed {
    MR_SWAP_BACKEND_UNKNOWN = 0,
    MR_SWAP_BACKEND_ZRAM = 1,
    MR_SWAP_BACKEND_DISK = 2,
    MR_SWAP_BACKEND_MIXED = 3,
    MR_SWAP_BACKEND_NONE = 4
};

enum mr_swap_risk {
    MR_SWAP_RISK_UNKNOWN = 0,
    MR_SWAP_RISK_LOW = 1,
    MR_SWAP_RISK_MEDIUM = 2,
    MR_SWAP_RISK_HIGH = 3
};

struct mr_swap_device {
    char name[128];
    char type[16];
    enum mr_swap_kind kind;
    uint64_t size_bytes;
    uint64_t used_bytes;
    int32_t priority;
};

struct mr_zram_info {
    int present;
    int readable;
    int initstate;
    int compressed_writeback;
    int mem_limit_readable;
    uint64_t disksize_bytes;
    uint64_t orig_bytes;
    uint64_t compr_bytes;
    uint64_t used_bytes;
    uint64_t limit_bytes;
    uint64_t max_used_bytes;
    uint64_t same_pages;
    uint64_t pages_compacted;
    uint64_t huge_pages;
    uint64_t huge_pages_since;
    uint64_t failed_reads;
    uint64_t failed_writes;
    uint64_t invalid_io;
    uint64_t notify_free;
    uint64_t bd_count;
    uint64_t bd_reads;
    uint64_t bd_writes;
    int rotational;
    uint64_t discard_max_bytes;
    char comp_algorithm[32];
    char backing_dev[128];
};

struct mr_swap_backend {
    int64_t t_ms;
    struct mr_swap_device devices[MR_SWAP_MAX_DEVICES];
    size_t device_count;
    int swaps_readable;
    uint64_t zram_swap_size_bytes;
    uint64_t zram_swap_used_bytes;
    uint64_t disk_swap_size_bytes;
    uint64_t disk_swap_used_bytes;
    uint64_t total_swap_size_bytes;
    uint64_t total_swap_used_bytes;
    uint64_t total_swap_free_bytes;
    int meminfo_readable;
    uint64_t mem_total_bytes;
    uint64_t mem_available_bytes;
    uint64_t swap_total_bytes;
    uint64_t swap_free_bytes;
    uint64_t swap_cached_bytes;
    uint64_t anon_pages_bytes;
    uint64_t cached_bytes;
    uint64_t shmem_bytes;
    uint64_t sreclaimable_bytes;
    uint64_t sunreclaim_bytes;
    uint64_t page_tables_bytes;
    int vmstat_readable;
    uint64_t pswpin_pages;
    uint64_t pswpout_pages;
    uint64_t pgmajfault;
    uint64_t workingset_refault_anon;
    uint64_t workingset_refault_file;
    uint64_t workingset_activate_anon;
    uint64_t workingset_restore_anon;
    uint64_t pgsteal_anon;
    uint64_t pgscan_anon;
    int psi_readable;
    int64_t psi_some_avg10_centi;
    int64_t psi_some_avg60_centi;
    int64_t psi_some_avg300_centi;
    int64_t psi_full_avg10_centi;
    struct mr_zram_info zram;
    int cgroup_readable;
    uint64_t cg_swap_current_bytes;
    uint64_t cg_swap_max_bytes;
    int cg_swap_max_unlimited;
    uint64_t cg_swap_events_high;
    uint64_t cg_swap_events_max;
    uint64_t cg_swap_events_fail;
    uint64_t cg_anon_bytes;
    uint64_t cg_inactive_anon_bytes;
    uint64_t cg_active_anon_bytes;
    uint64_t cg_swapcached_bytes;
    uint64_t cg_workingset_refault_anon;
    uint64_t cg_workingset_activate_anon;
    uint64_t cg_workingset_restore_anon;
    uint64_t cg_pgscan;
    uint64_t cg_pgsteal;
    uint64_t zram_logical_free_bytes;
    uint64_t zram_physical_used_bytes;
    uint64_t zram_physical_headroom_bytes;
    int zram_limit_unlimited;
    double zram_ratio_orig_to_compr;
    double zram_ratio_orig_to_used;
    uint64_t disk_swap_free_bytes;
    int fail_closed;
    char reason[160];
    /* R18 appended: every readable zramN, so totals/health are multi-device. */
    struct mr_zram_pool pool;
};

struct mr_swap_backend_config {
    uint32_t min_window_ms; /* 100: reject too-short sampling windows */
    uint32_t min_compression_ratio_centi; /* 120 = 1.20:1 */
    uint32_t disk_swap_activity_limit_pages_per_s; /* 2000 */
    uint32_t psi_stop_centi; /* 1200 = 12% some avg10 */
    uint64_t zram_reserve_bytes; /* 256 MiB */
};

struct mr_swap_backend_assessment {
    int valid;
    int fail_closed;
    int64_t window_ms;
    int64_t pswpout_delta_pages;
    int64_t pswpin_delta_pages;
    int64_t pswpout_pages_per_s;
    int64_t pswpin_pages_per_s;
    int64_t zram_orig_delta_bytes;
    int64_t zram_compr_delta_bytes;
    int64_t zram_used_delta_bytes;
    int64_t zram_swap_used_delta_bytes;
    int64_t disk_swap_used_delta_bytes;
    int64_t mem_available_delta_bytes;
    int64_t psi_some_avg10_centi;
    int zram_receiving;
    int disk_swap_receiving;
    enum mr_swap_backend_observed backend_observed;
    enum mr_swap_risk risk;
    int zram_healthy;
    int zram_only_observed; /* observation only; not a causal guarantee */
    int cgroup_observed;
    int64_t cg_swap_current_delta_bytes;
    int64_t zram_logical_free_bytes;
    int64_t zram_physical_used_bytes;
    int64_t zram_physical_headroom_bytes;
    int zram_limit_unlimited;
    double zram_ratio_orig_to_compr;
    double zram_ratio_orig_to_used;
    /* Marginal ratio of newly added pages in this window: delta orig /
     * delta used (physical cost) and delta orig / delta compr (compression).
     * 0.0 when the corresponding positive delta is unavailable. */
    double zram_marginal_ratio_orig_to_used;
    double zram_marginal_ratio_orig_to_compr;
    char reason[160];
};

void mr_swap_backend_config_default(struct mr_swap_backend_config *cfg);

/* Read one snapshot.  proc_root/sys_root default to /proc and /sys when NULL.
 * cgroup_dir may be NULL (cgroup fields stay zero).  Returns 0 on a complete
 * required-telemetry snapshot, -1 when required telemetry is missing (out is
 * still filled as far as possible and out->fail_closed is set). */
int mr_swap_backend_read(struct mr_swap_backend *out, const char *proc_root,
                         const char *sys_root, const char *cgroup_dir);

/* Compare two snapshots and classify the observed backend + risk.  Returns 0
 * when the assessment is valid (risk may still be HIGH), -1 when fail-closed
 * (risk UNKNOWN). */
int mr_swap_backend_assess(const struct mr_swap_backend *before,
                           const struct mr_swap_backend *after,
                           const struct mr_swap_backend_config *cfg,
                           struct mr_swap_backend_assessment *out);

const char *mr_swap_kind_name(enum mr_swap_kind kind);
const char *mr_swap_backend_name(enum mr_swap_backend_observed backend);
const char *mr_swap_risk_name(enum mr_swap_risk risk);

#endif
