/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Capacity ledger and reclaim-budget gate for the executor (Q18 line A).
 * Nothing in this header or its implementation writes anywhere: every input
 * is a read-only sample of /proc, /sys/fs/cgroup or /sys/block/zram0.
 *
 * Why a ledger and not another MemAvailable read: single numbers conflate
 * four different quantities that demand different answers.
 *
 *   1. Slot accounting vs physical occupancy.  /proc/swaps reports logical
 *      swapped-out slots; zram compresses those slots, so 14 GiB of logical
 *      data occupies ~4.6 GiB of physical RAM.  The gap is already-reclaimed
 *      memory, never a reclaim target.
 *   2. Resident vs swapped-out.  AnonPages is resident anon only; pages
 *      already pushed to the disk swapfile are gone from RAM and must not be
 *      counted as releasable again.
 *   3. Billed vs physical.  Summing top-level cgroup memory.current covers
 *      user processes; the remainder of "used" is kernel-side (zram pool,
 *      slab, page tables, stacks).  mr_cap_kernel_gap_bytes() exposes that
 *      remainder so a report can attribute it instead of calling it garbage.
 *   4. Cold estimate vs safely reclaimable.  Active/Inactive file and
 *      SReclaimable are upper bounds, not promises; the budget applies
 *      explicit conservative fractions and gates the result on PSI, the
 *      MemAvailable floor and zram slot occupancy.
 *
 * The gate never treats PSI as the single bottleneck: every simultaneously
 * active constraint is reported in bottleneck_bits (PSI, zram slots, the
 * availability floor, dirty/writeback in flight, missing evidence).
 */
#ifndef MEMREDUCT_CAPACITY_LEDGER_H
#define MEMREDUCT_CAPACITY_LEDGER_H

#include <stddef.h>
#include <stdint.h>

#define MR_CAP_MAX_SWAP_DEVICES 8u
#define MR_CAP_PATH_BYTES 256u

struct mr_cap_swap_dev {
    char name[MR_CAP_PATH_BYTES];
    uint64_t size;      /* kB from /proc/swaps, kept in kB as reported */
    uint64_t used;      /* kB */
    int32_t priority;
    int32_t is_zram;
};

/* Every field is bytes unless the comment says otherwise. A source that could
 * not be read is reported through mr_cap_ledger.missing, never silently
 * zeroed into a favourable conclusion. */
struct mr_cap_ledger {
    /* /proc/meminfo (kB x 1024) */
    uint64_t total;
    uint64_t free_ram;
    uint64_t available;
    uint64_t cached;
    uint64_t shmem;
    uint64_t sreclaimable;
    uint64_t sunreclaim;
    uint64_t active_anon;
    uint64_t inactive_anon;
    uint64_t active_file;
    uint64_t inactive_file;
    uint64_t anon_pages;    /* resident anon only, swapped-out excluded */
    uint64_t dirty;
    uint64_t writeback;
    uint64_t unevictable;
    uint64_t page_tables;
    uint64_t kernel_stack;
    uint64_t swap_total;
    uint64_t swap_free;
    uint64_t swap_cached;

    /* /proc/pressure/memory: totals in microseconds, averages in centi-percent */
    uint64_t psi_some_total_us;
    uint64_t psi_full_total_us;
    uint32_t psi_some_avg10_centi;
    uint32_t psi_some_avg60_centi;
    uint32_t psi_some_avg300_centi;
    uint32_t psi_full_avg10_centi;

    /* /proc/vmstat (raw page counters) */
    uint64_t pswpin;
    uint64_t pswpout;
    uint64_t pgmajfault;

    /* /proc/swaps */
    uint32_t swap_devices;
    struct mr_cap_swap_dev swap[MR_CAP_MAX_SWAP_DEVICES];

    /* /sys/block/zram0 (bytes) */
    uint32_t zram_present;
    uint64_t zram_disksize;
    uint64_t zram_orig_data;
    uint64_t zram_compr_data;
    uint64_t zram_mem_used;

    /* top-level cgroup memory.current (bytes, resident; swap is separate) */
    uint64_t cgroup_system_current;
    uint64_t cgroup_user_current;
    uint64_t cgroup_init_current;

    uint32_t missing;   /* bitwise MR_CAP_MISSING_* */

    /* R8 (B4), append-only: mm_stat column 5 (mem_used_max, bytes) — the
     * high-water mark of the zram pool. The current pool alone under-reports
     * the risk: a pool that peaked near disksize may currently be small, but
     * it has already proven it can grow back to that size. */
    uint64_t zram_max_used;
    /* R18 appended multi-device ZRAM fields.  zram_disksize/orig/compr/
     * mem_used/max_used above stay the zram0 (or first readable) view for
     * existing callers; these aggregate every readable zramN and keep
     * physical occupancy separate from /proc/swaps slot accounting. */
    uint32_t zram_device_count;
    uint32_t zram_healthy_count;
    uint32_t zram_unhealthy_count;
    uint32_t zram_swap_healthy_count;
    uint32_t zram_swap_unhealthy_count;
    uint64_t zram_total_disksize;
    uint64_t zram_total_orig;
    uint64_t zram_total_compr;
    uint64_t zram_total_used;
    uint64_t zram_total_max_used;
    uint64_t zram_swap_size;
    uint64_t zram_swap_used;
    uint64_t zram_room_anon;
    uint64_t zram_room_physical;
    uint64_t zram_room_logical;
    uint32_t zram_unlimited;
};

enum mr_cap_missing {
    MR_CAP_MISSING_MEMINFO  = 1u << 0,
    MR_CAP_MISSING_PSI      = 1u << 1,
    MR_CAP_MISSING_VMSTAT   = 1u << 2,
    MR_CAP_MISSING_SWAPS    = 1u << 3,
    MR_CAP_MISSING_ZRAM     = 1u << 4,
    MR_CAP_MISSING_CGROUPS  = 1u << 5
};

/* Thresholds and haircuts. Defaults are deliberately conservative; tests and
 * callers may override any field. Fractions are centi-percent (10000 = 100%). */
struct mr_cap_config {
    uint32_t psi_refuse_centi;          /* default 1200 = 12% some avg10 */
    uint32_t psi_throttle_centi;        /* default 800 = 8% */
    uint64_t avail_floor_bytes;         /* default 512 MiB */
    uint32_t zram_slots_gate_centi;     /* default 9950 = 99.5% slots used */
    uint32_t file_cold_fraction_centi;  /* default 6000: 60% of cold file est */
    uint32_t slab_reclaim_fraction_centi; /* default 5000: half of SReclaimable */
    uint32_t anon_cold_fraction_centi;  /* default 2500: quarter of Inact(anon) */
    uint64_t throttle_max_bytes;        /* default 256 MiB */
    uint64_t dirty_flag_bytes;          /* default 64 MiB dirty+writeback flag */
    /* R8 (B4), append-only: mm_stat mem_used_max / disksize above which the
     * anonymous (advanced-reclaim) budget is refused. Default 9000 = 90%, the
     * same line the workingset helper's own near-full gate enforces. */
    uint32_t zram_high_water_gate_centi;
};

enum mr_cap_class {
    MR_CAP_REFUSE = 0,
    MR_CAP_THROTTLE_FILE_ONLY = 1,
    MR_CAP_ALLOW = 2
};

/* Every constraint that is active at the same time. A verdict names all of
 * them; PSI alone is never "the" bottleneck. */
enum mr_cap_bottleneck {
    MR_CAP_BN_PSI          = 1u << 0,
    MR_CAP_BN_ZRAM_SLOTS   = 1u << 1,
    MR_CAP_BN_AVAIL_FLOOR  = 1u << 2,
    MR_CAP_BN_DIRTY        = 1u << 3,
    MR_CAP_BN_ZRAM_RATIO   = 1u << 4,  /* compression ratio unknown/absent */
    /* R8 (B4): mm_stat mem_used_max close to disksize — the zram pool has
     * historically run near capacity, so pushing MORE anonymous pages in is
     * refused for the advanced (anon-pageout) path. Append-only ABI. */
    MR_CAP_BN_ZRAM_HIGH_WATER = 1u << 5,
    /* R8 (B4): a non-zram swap device is nearly full, so additional swap-out
     * pressure risks thrash on disk swap with no headroom. Excludes the
     * anonymous budget; file-page reclaim never lands on swap and stays. */
    MR_CAP_BN_DISK_SWAP_NEAR_FULL = 1u << 6,
    /* R8-R1 (B1): /proc/swaps unreadable or corrupt — swap telemetry is
     * UNKNOWN, which is not evidence of safety. Refuses the anonymous
     * budget; file-page reclaim never lands on swap and stays eligible. */
    MR_CAP_BN_SWAP_TELEMETRY = 1u << 7,
    /* R18: at least one zram device is unhealthy/unreadable; the anonymous
     * budget is refused, file-page reclaim stays eligible. */
    MR_CAP_BN_ZRAM_UNHEALTHY = 1u << 8
};

enum mr_cap_refuse_reason {
    MR_CAP_RR_PSI_HIGH      = 1u << 0,
    MR_CAP_RR_MISSING       = 1u << 1,  /* evidence missing -> cannot verify safety */
    MR_CAP_RR_AVAIL_FLOOR   = 1u << 2,
    MR_CAP_RR_NOTHING       = 1u << 3   /* no candidate at all */
};

struct mr_cap_budget {
    int32_t cls;                    /* enum mr_cap_class */
    uint32_t bottleneck_bits;
    uint32_t refuse_reason_bits;

    /* Candidate classes, computed before gating so a report can show what
     * would exist under better conditions vs what is allowed now. */
    uint64_t file_cold_bytes;       /* Act(file)+Inact(file)-dirty-writeback */
    uint64_t file_safe_bytes;       /* after file_cold_fraction */
    uint64_t slab_safe_bytes;       /* SReclaimable after slab fraction */
    uint64_t anon_cold_bytes;       /* Inactive(anon) after anon fraction */
    uint64_t zram_room_bytes;       /* disksize - mem_used */
    uint64_t zram_net_gain_bytes;   /* physical RAM actually freed by squash */

    uint64_t total_safe_bytes;      /* gated: 0 on refuse, capped on throttle */
    uint32_t psi_some_centi;        /* echo of the input used for the verdict */
    uint32_t zram_slots_used_centi; /* percent x100 of zram swap slots used */
    uint64_t avail_floor_bytes;     /* floor applied (echo of config) */

    /* R8 (B4), append-only. zram_high_water_centi: mem_used_max / disksize
     * (0 when disksize is unknown). disk_swap_full_centi: the highest
     * used/size ratio among NON-zram swap devices (0 when there are none). */
    uint32_t zram_high_water_centi;
    uint32_t disk_swap_full_centi;
    /* R18 appended: conservative single-device anonymous room (never a sum
     * of logical free space across devices) and unhealthy device count. */
    uint64_t zram_room_anon_bytes;
    uint32_t zram_unhealthy_devices;
};

/* Read-only sweep of every ledger source under `root` (NULL = "/"). Returns 0
 * on success; the ledger records which sources were missing. */
int mr_cap_ledger_read(const char *root, struct mr_cap_ledger *out);

/* Per-scope cgroup reader for the executor: dir/memory.current (resident),
 * dir/memory.swap.current (swapped out) and dir/memory.stat anon/file (bytes).
 * Any unread field stays 0; return 0 iff memory.current was readable. */
int mr_cap_cgroup_scope_stat(const char *dir, uint64_t *current,
                             uint64_t *swap_out, uint64_t *anon, uint64_t *file);

void mr_cap_config_default(struct mr_cap_config *cfg);

/* Pure budget logic: no I/O. Deterministic given ledger + config. */
int mr_cap_budget_query(const struct mr_cap_ledger *led,
                        const struct mr_cap_config *cfg,
                        struct mr_cap_budget *out);

/* Accounting helpers used by reports. Both are pure. */
/* used(total - available) minus the three top-level cgroup currents: the
 * kernel-side remainder (zram pool, slab, page tables, stacks, percpu). */
uint64_t mr_cap_kernel_gap_bytes(const struct mr_cap_ledger *led);
/* Logical swap already reclaimed: non-zram swap used + zram physical pool.
 * This is the receipt of past reclaim; the budget must never include it. */
uint64_t mr_cap_swapped_receipt_bytes(const struct mr_cap_ledger *led);

const char *mr_cap_class_name(int cls);
const char *mr_cap_bottleneck_name(uint32_t bit);
const char *mr_cap_refuse_reason_name(uint32_t bit);
const char *mr_cap_missing_name(uint32_t bit);

#endif /* MEMREDUCT_CAPACITY_LEDGER_H */
