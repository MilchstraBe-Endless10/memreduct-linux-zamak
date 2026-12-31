/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R12: per-scope anonymous reclaim to ZRAM/swap via cgroup v2 memory.reclaim
 * with swappiness > 0.
 *
 * This is a separate mechanism from the file-first engine
 * (native/balance_reclaim.c, which always writes swappiness=0 and has its own
 * invariants). It is default-off: the scheduler only offers it when
 * mr_sched_config.anon_enabled is explicitly set, and the automatic rules
 * whitelist does not map to it.
 *
 * What it does: writes "<bytes> swappiness=<N>" to one exact delegated
 * cgroup scope's memory.reclaim. The kernel reclaims pages from that scope's
 * LRU, preferring anonymous pages (swappiness=200) and moving them to
 * swap/ZRAM. Physical RAM is freed net of the compressed ZRAM cost; pages
 * stay readable and are faulted back in on access. No process is signalled,
 * frozen, killed or moved; no data is discarded.
 *
 * What it refuses (fail closed):
 *   - a scope directory not owned by the caller;
 *   - swappiness outside 1..200 (0 belongs to the file-first engine; a bare
 *     byte count is never written);
 *   - a scope with less resident anonymous memory than the configured floor;
 *   - a request larger than anon_fraction_percent of the scope's resident
 *     anonymous memory (the kernel's LRU still decides which pages are cold;
 *     inactive_anon is reported as an observation, not used as the only cap,
 *     because MGLRU does not age pages without pressure);
 *   - a ZRAM pool that is unreadable, has no measurable room, is near full,
 *     or whose measured compression ratio is below the configured minimum
 *     (no net physical gain);
 *   - a machine already at/above the PSI ceiling;
 *   - a missing PSI/refault/vmstat reading while the corresponding guard is
 *     armed (unknown is never treated as calm);
 *   - after any batch: EAGAIN / short write / write error / PSI rise /
 *     refault growth / ZRAM cost growth / extra swap-out rate stops the run
 *     stickily; no automatic retry.
 *
 * Honest accounting: requested and accepted bytes are not "freed". The
 * result reports scope anon/file before/after, ZRAM orig/compr/used
 * before/after, MemAvailable before/after, PSI, refault and swap I/O deltas
 * separately. net_physical_estimate_bytes is an observation
 * (anon_drop - zram_used_growth), never a promise.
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
    MR_ANON_STOP_BUDGET_MET = 17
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
    const char *zram_mm_stat_path; /* NULL -> /sys/block/zram0/mm_stat */
    const char *zram_disksize_path;/* NULL -> /sys/block/zram0/disksize */
    const char *meminfo_path;      /* NULL -> /proc/meminfo */
    const char *psi_path;          /* NULL -> /proc/pressure/memory */
    const char *vmstat_path;       /* NULL -> /proc/vmstat */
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
    int64_t zram_orig_before;
    int64_t zram_orig_after;
    int64_t zram_compr_before;
    int64_t zram_compr_after;
    int64_t zram_used_before;
    int64_t zram_used_after;
    int64_t mem_available_before;
    int64_t mem_available_after;
    int64_t psi_before_centi;
    int64_t psi_after_centi;
    int64_t psi_peak_centi;
    int64_t refault_anon_delta_bytes;
    int64_t swap_in_pages;
    int64_t swap_out_pages;
    int64_t swap_out_pages_per_s;
    /* Observation only: (scope anon drop) - (zram used growth). -1 when a
     * needed reading was unavailable. Never a promise of freed memory. */
    int64_t net_physical_estimate_bytes;
};

void mr_anon_config_default(struct mr_anon_config *cfg);

/* Run one bounded anonymous reclaim against an already-open scope directory.
 * Returns 0 when the run was executed (inspect out->status/out->stop), -1 on
 * invalid arguments. Never retries after a stop. */
int mr_anon_reclaim_run(int scope_fd, const struct mr_anon_config *cfg,
                        struct mr_anon_result *out);

const char *mr_anon_stop_name(int64_t stop);
const char *mr_anon_status_name(int64_t status);

/* Test seam: a hook replaces the write(2) call so EAGAIN/short-write/error
 * branches are exercised exactly as the kernel would return them. NULL in
 * production. */
typedef long (*mr_anon_write_hook)(int fd, const char *text,
                                   unsigned long length);
void mr_anon_set_write_hook(mr_anon_write_hook hook);
void mr_anon_test_set_write_errno(int err);

#endif
