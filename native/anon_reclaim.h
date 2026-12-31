/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R12/R13: per-scope anonymous reclaim via cgroup v2 memory.reclaim with
 * swappiness > 0.
 *
 * R13 safety corrections (see docs/R13-ANON-SAFETY.md):
 *   - swappiness=200 is NOT "ZRAM-only".  swappiness only balances anonymous
 *     vs file reclaim; the kernel's swap allocator chooses the swap backend.
 *     The result classifies the backend actually observed (zram/disk/mixed/
 *     unknown) from zram and /proc/swaps deltas; it never assumes ZRAM.
 *   - The scope's anon drop is NOT whole-machine net physical gain.  The
 *     result separates requested, accepted, scope anon/file drop,
 *     MemAvailable delta, ZRAM deltas and disk-swap deltas.  The only "net"
 *     field is scope_local_net_observation_bytes (scope anon drop minus ZRAM
 *     used growth) and it is explicitly a scope-local observation, not a
 *     whole-machine net gain.
 *   - Missing telemetry, counter resets, an unknown swap backend, or high
 *     disk-swap activity fail closed before any write.  A preflight window
 *     measures pswpout rate and zram/disk swap deltas; HIGH risk refuses.
 *   - Every batch re-checks scope identity/ownership and re-samples; any
 *     guard stops stickily.  A stop cannot undo pages already swapped out:
 *     they remain in swap until faulted back in.
 *   - Default-off: the scheduler only offers this when anon_enabled is
 *     explicitly set; automatic rules never map to it; no GUI entry.
 *
 * What it does: writes "<bytes> swappiness=<N>" to one exact delegated
 * cgroup scope's memory.reclaim.  The kernel reclaims pages from that scope's
 * LRU, preferring anonymous pages (swappiness=200) and moving them to swap
 * (ZRAM or disk, chosen by the kernel).  No process is signalled, frozen,
 * killed or moved; no data is discarded.
 *
 * What it refuses (fail closed):
 *   - a scope directory/file not owned by the caller, or a symlink;
 *   - a scope name/path outside the caller's app.slice scope pattern;
 *   - swappiness outside 1..200 (0 belongs to the file-first engine; a bare
 *     byte count is never written);
 *   - a scope with less resident anonymous memory than the configured floor;
 *   - a request larger than anon_fraction_percent of the scope's resident
 *     anonymous memory;
 *   - a ZRAM pool that is unreadable, has no measurable room, is near full,
 *     or whose measured compression ratio is below the configured minimum;
 *   - a machine already at/above the PSI ceiling;
 *   - a missing PSI/refault/vmstat/swaps/meminfo reading while the
 *     corresponding guard is armed (unknown is never treated as calm);
 *   - a preflight window whose swap backend is unknown, whose disk swap is
 *     already highly active, or whose observed backend is disk;
 *   - after any batch: identity change / EAGAIN / short write / write error /
 *     PSI rise / refault growth / ZRAM cost growth / extra swap-out rate /
 *     disk backend / unknown backend stops the run stickily; no retry.
 */
#ifndef MEMREDUCT_ANON_RECLAIM_H
#define MEMREDUCT_ANON_RECLAIM_H

#include <stdint.h>

enum mr_anon_status {
    MR_ANON_OK = 0,
    MR_ANON_PARTIAL = 1,
    MR_ANON_STOPPED = 2,
    MR_ANON_REFUSED = 3,
    MR_ANON_BAD_REQUEST = 4
};

enum mr_anon_stop {
    MR_ANON_STOP_NONE = 0,
    MR_ANON_STOP_BAD_SWAPPINESS = 1,
    MR_ANON_STOP_NO_SCOPE = 2,
    MR_ANON_STOP_NO_ANON = 3,
    MR_ANON_STOP_ZRAM_UNREADABLE = 4,
    MR_ANON_STOP_ZRAM_NO_LIMIT = 5,
    MR_ANON_STOP_ZRAM_FULL = 6,
    MR_ANON_STOP_ZRAM_RATIO_LOW = 7,
    MR_ANON_STOP_PSI_HIGH = 8,
    MR_ANON_STOP_MEASUREMENT_UNAVAILABLE = 9,
    MR_ANON_STOP_EAGAIN = 10,
    MR_ANON_STOP_SHORT_WRITE = 11,
    MR_ANON_STOP_WRITE_ERROR = 12,
    MR_ANON_STOP_PSI_ROSE = 13,
    MR_ANON_STOP_REFAULT = 14,
    MR_ANON_STOP_ZRAM_COST = 15,
    MR_ANON_STOP_SWAP_IO = 16,
    MR_ANON_STOP_BUDGET_MET = 17,
    MR_ANON_STOP_DISK_SWAP_ACTIVE = 18,
    MR_ANON_STOP_BACKEND_UNKNOWN = 19,
    MR_ANON_STOP_IDENTITY_CHANGED = 20,
    MR_ANON_STOP_SWAP_MEASUREMENT = 21,
    MR_ANON_STOP_ZRAM_UNHEALTHY = 22
};

enum mr_anon_backend {
    MR_ANON_BACKEND_UNKNOWN = 0,
    MR_ANON_BACKEND_ZRAM = 1,
    MR_ANON_BACKEND_DISK = 2,
    MR_ANON_BACKEND_MIXED = 3,
    MR_ANON_BACKEND_NONE = 4
};

enum mr_anon_backend_risk {
    MR_ANON_RISK_UNKNOWN = 0,
    MR_ANON_RISK_LOW = 1,
    MR_ANON_RISK_MEDIUM = 2,
    MR_ANON_RISK_HIGH = 3
};

struct mr_anon_config {
    uint64_t budget_bytes;        /* total request ceiling */
    uint64_t batch_bytes;         /* per-write request (default 32 MiB) */
    uint32_t max_batches;         /* hard loop bound */
    int32_t swappiness;           /* 1..200; 0 is refused (file-first only) */
    uint32_t psi_stop_centi;      /* absolute PSI some avg10 ceiling */
    uint32_t psi_rise_stop_centi; /* stop if PSI rises this much over baseline */
    uint32_t min_compression_ratio_centi; /* e.g. 120 = 1.20:1 minimum */
    uint64_t zram_room_reserve_bytes;     /* compressed room kept unused */
    uint64_t refault_limit_bytes; /* stop if scope refault_anon grows this much */
    uint32_t swap_io_limit_pages_per_s;   /* extra swap-out rate ceiling */
    uint64_t min_scope_anon_bytes;        /* refuse below this resident anon */
    uint32_t anon_fraction_percent;       /* cap = anon * this / 100; 0 -> 50 */
    uint32_t batch_pause_ms;      /* pause between batches */
    uint32_t disk_swap_activity_limit_pages_per_s; /* preflight pswpout ceiling */
    uint32_t preflight_window_ms; /* preflight sampling window (default 200) */
    uint32_t min_preflight_window_ms; /* reject too-short windows (100) */
    uint32_t medium_risk_budget_percent; /* budget kept on MEDIUM risk (50) */
    const char *zram_mm_stat_path; /* NULL -> /sys/block/zram0/mm_stat */
    const char *zram_disksize_path;/* NULL -> /sys/block/zram0/disksize */
    const char *meminfo_path;      /* NULL -> /proc/meminfo */
    const char *psi_path;          /* NULL -> /proc/pressure/memory */
    const char *vmstat_path;       /* NULL -> /proc/vmstat */
    const char *swaps_path;        /* NULL -> /proc/swaps */
    /* R17 product mode.  Default 0 keeps the R13 fail-closed contract for
     * every existing caller and test.  When set, an idle preflight (no swap
     * activity observed in the window) is treated as LOW risk only when a
     * healthy ZRAM pool has room; the first batch then observes the actual
     * backend and stops if it is disk/mixed/unhealthy. */
    int allow_idle_preflight;
    /* R17: cap the request by inactive_anon (the cold estimate) instead of
     * the whole resident anon charge.  Default 0 preserves the old cap. */
    int use_inactive_anon_cap;
    /* R18: when set, read every zramN under this sysfs root (multi-device).
     * NULL keeps the explicit single-device path fields above for fixtures. */
    const char *zram_sys_root;
};

struct mr_anon_preflight {
    int valid;
    int64_t window_ms;
    int64_t pswpout_delta_pages;
    int64_t pswpin_delta_pages;
    int64_t zram_orig_delta_bytes;
    int64_t zram_used_delta_bytes;
    int64_t zram_swap_used_delta_bytes;
    int64_t disk_swap_used_delta_bytes;
    int64_t scope_swap_current_delta_bytes;
    int64_t psi_some_avg10_centi;
    int zram_healthy;
    int64_t zram_failed_writes_delta;
    int zram_unhealthy_grew;
    int backend_observed; /* enum mr_anon_backend */
    int risk;             /* enum mr_anon_backend_risk */
    int64_t pswpout_pages_per_s;
    char reason[128];
};

struct mr_anon_result {
    int64_t status;               /* enum mr_anon_status */
    int64_t stop;                 /* enum mr_anon_stop */
    uint64_t requested_bytes;     /* bytes asked of memory.reclaim */
    uint64_t accepted_bytes;      /* bytes the kernel accepted (not freed) */
    uint32_t batches_attempted;
    uint32_t batches_accepted;
    uint32_t batches_rejected;
    int32_t error_code;           /* errno of the last failed write, 0 if none */
    int64_t scope_anon_before;
    int64_t scope_anon_after;
    int64_t scope_file_before;
    int64_t scope_file_after;
    int64_t scope_inactive_anon_before;
    int64_t scope_inactive_anon_after;
    int64_t scope_anon_drop_bytes;   /* before - after (scope-local) */
    int64_t scope_file_drop_bytes;   /* before - after (scope-local) */
    int64_t zram_orig_before;
    int64_t zram_orig_after;
    int64_t zram_compr_before;
    int64_t zram_compr_after;
    int64_t zram_used_before;
    int64_t zram_used_after;
    int64_t zram_orig_delta_bytes;
    int64_t zram_compr_delta_bytes;
    int64_t zram_used_delta_bytes;
    int64_t zram_swap_used_before;   /* /proc/swaps zram used slots */
    int64_t zram_swap_used_after;
    int64_t zram_swap_used_delta_bytes;
    int64_t disk_swap_used_before;   /* /proc/swaps disk devices used */
    int64_t disk_swap_used_after;
    int64_t disk_swap_used_delta_bytes;
    int64_t scope_swap_current_before; /* scope memory.swap.current */
    int64_t scope_swap_current_after;
    int64_t scope_swap_current_delta_bytes;
    int64_t mem_available_before;
    int64_t mem_available_after;
    int64_t mem_available_delta_bytes; /* after - before (observation) */
    int64_t psi_before_centi;
    int64_t psi_after_centi;
    int64_t psi_peak_centi;
    int64_t refault_anon_delta_bytes;
    int64_t swap_in_pages;
    int64_t swap_out_pages;
    int64_t swap_out_pages_per_s;
    /* Scope-local observation only: scope anon drop minus ZRAM used growth.
     * NOT a whole-machine net physical gain; MemAvailable and disk-swap
     * deltas are reported separately. -1 when a needed reading is missing. */
    int64_t scope_local_net_observation_bytes;
    int64_t preflight_pswpout_pages_per_s;
    int64_t preflight_disk_swap_delta_bytes;
    int64_t preflight_zram_delta_bytes;
    int64_t preflight_scope_swap_delta_bytes;
    int64_t preflight_window_ms;
    int backend_observed;         /* enum mr_anon_backend */
    int backend_risk;             /* enum mr_anon_backend_risk */
    int zram_receiving;
    int disk_swap_receiving;
    int scope_swap_observed;      /* scope memory.swap.current grew */
    int zram_only_observed;       /* observation only; not a causal guarantee */
    /* R17 multi-device accounting.  Aggregate over every readable ZRAM
     * device; healthy_room is the room on healthy devices only. */
    int64_t zram_failed_writes_delta;
    int zram_unhealthy_grew;
    int64_t zram_healthy_room_bytes;
    int zram_healthy_devices;
    int zram_unhealthy_devices;
};

void mr_anon_config_default(struct mr_anon_config *cfg);

/* Pure preflight evaluation: fills rates/backend/risk/reason from the raw
 * deltas in pf.  Deterministic; no I/O. */
int mr_anon_preflight_evaluate(struct mr_anon_preflight *pf,
                               const struct mr_anon_config *cfg);

/* Run one bounded anonymous reclaim against an already-open scope directory.
 * Returns 0 when the run was executed (inspect out->status/out->stop), -1 on
 * invalid arguments. Never retries after a stop. */
int mr_anon_reclaim_run(int scope_fd, const struct mr_anon_config *cfg,
                        struct mr_anon_result *out);

/* Scope name/path safety helpers. */
int mr_anon_scope_name_valid(const char *name);
int mr_anon_scope_path_valid(const char *path, unsigned long uid);

const char *mr_anon_stop_name(int64_t stop);
const char *mr_anon_status_name(int64_t status);
const char *mr_anon_backend_name(int backend);
const char *mr_anon_risk_name(int risk);

/* Test seams. NULL in production. */
typedef long (*mr_anon_write_hook)(int fd, const char *text,
                                   unsigned long length);
void mr_anon_set_write_hook(mr_anon_write_hook hook);
void mr_anon_test_set_write_errno(int err);
typedef void (*mr_anon_preflight_hook)(struct mr_anon_preflight *out);
void mr_anon_set_preflight_hook(mr_anon_preflight_hook hook);

#endif
