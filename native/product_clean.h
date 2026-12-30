/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R17 unified product clean engine.
 *
 * One implementation for the GUI one-click flow and the CLI.  It reads the
 * real machine, discovers the caller's leaf app cgroups (including nested
 * app-graphical.slice scopes), reclaims cold file pages first, then cold
 * anonymous pages through the existing per-scope anon_reclaim executor, and
 * reports measured deltas.  It never signals, freezes or moves a process and
 * never writes a global drop_caches knob.
 */
#ifndef MEMREDUCT_PRODUCT_CLEAN_H
#define MEMREDUCT_PRODUCT_CLEAN_H

#include <stddef.h>
#include <stdint.h>

#include "result_attribution.h"

#define MR_PC_MAX_ZRAM_DEVICES MR_ZRAM_MAX_DEVICES

enum mr_pc_mode {
    MR_PC_QUICK = 0,
    MR_PC_SMART = 1,
    MR_PC_DEEP = 2
};

enum mr_pc_status {
    MR_PC_OK = 0,
    MR_PC_PARTIAL = 1,
    MR_PC_STOPPED = 2,
    MR_PC_REFUSED = 3,
    MR_PC_ERROR = 4
};

enum mr_pc_action_kind {
    MR_PC_ACTION_NONE = 0,
    MR_PC_ACTION_FILE = 1,
    MR_PC_ACTION_ANON = 2
};

/* R18 target semantics.  The R17 field target_bytes was always a
 * MemAvailable target; that meaning is kept for callers that set only
 * target_bytes (legacy CLI --target).  New callers set target_kind
 * explicitly: smart/deep default to USED (MemTotal - MemAvailable) 9/8 GiB,
 * quick defaults to NONE. */
enum mr_pc_target_kind {
    MR_PC_TARGET_NONE = 0,
    MR_PC_TARGET_USED = 1,
    MR_PC_TARGET_AVAILABLE = 2
};

/* Legacy R17/R18 outcome enum.  Kept with its original numeric values and
 * names for existing callers; new code must use mr_ra_exec_outcome /
 * execution_outcome instead. */
enum mr_pc_outcome {
    MR_PC_OUTCOME_NONE = 0,
    MR_PC_OUTCOME_TARGET_MET = 1,
    MR_PC_OUTCOME_PARTIAL_GAIN = 2,
    MR_PC_OUTCOME_NO_MEASURED_GAIN = 3,
    MR_PC_OUTCOME_REFUSED = 4,
    MR_PC_OUTCOME_CANCELLED = 5,
    MR_PC_OUTCOME_ERROR = 6,
    MR_PC_OUTCOME_TELEMETRY_MISSING = 7
};

enum mr_pc_telemetry_bit {
    MR_PC_TELEMETRY_MEMINFO = 1u << 0,
    MR_PC_TELEMETRY_PSI = 1u << 1,
    MR_PC_TELEMETRY_VMSTAT = 1u << 2,
    MR_PC_TELEMETRY_SWAPS = 1u << 3,
    MR_PC_TELEMETRY_ZRAM = 1u << 4,
    MR_PC_TELEMETRY_CGROUP = 1u << 5
};

struct mr_pc_config {
    int mode;                 /* enum mr_pc_mode */
    uint64_t target_bytes;    /* 0 = mode default (smart 9 GiB, deep 8 GiB) */
    uint64_t max_request_bytes; /* 0 = mode default */
    uint32_t max_batches;     /* 0 = mode default */
    uint64_t settle_ms;       /* synchronous observation window */
    int allow_anon;           /* -1 = opt-in default off; 1 = explicit opt-in */
    int include_self;         /* 0 = never reclaim the caller's own cgroup */
    /* R18 appended fields.  target_kind = NONE with target_bytes > 0 keeps
     * the R17 MemAvailable meaning; target_kind = NONE with target_bytes = 0
     * selects the mode default (smart 9 GiB used, deep 8 GiB used, quick
     * none). */
    int target_kind;          /* enum mr_pc_target_kind */
    int reserve_percent;      /* 0 = default; reserved headroom for used target */
};

struct mr_pc_action {
    int kind;                 /* enum mr_pc_action_kind */
    int scope_index;
    char scope_name[256];
    char scope_label[128];
    uint64_t request_bytes;
    uint64_t cold_file_bytes;
    uint64_t anon_bytes;
    uint64_t water_mark_bytes;
    uint64_t batch_bytes;
    uint32_t max_batches;
    int64_t psi_stop_centi;
};

/* Frozen R18 field list.  struct mr_pc_result keeps this exact layout for
 * old binary callers; struct mr_pc_result_v2 starts with the same fields and
 * appends R19 attribution data. */
#define MR_PC_RESULT_LEGACY_FIELDS \
    int status; \
    int mode; \
    int target_met; \
    uint64_t target_bytes; \
    uint64_t target_gap_bytes; \
    uint64_t requested_bytes; \
    uint64_t accepted_bytes; \
    uint64_t observed_file_bytes; \
    uint64_t observed_anon_bytes; \
    uint64_t batches; \
    uint64_t scopes_scanned; \
    uint64_t scopes_used; \
    uint64_t file_scopes_used; \
    uint64_t anon_scopes_used; \
    int64_t mem_total_before; \
    int64_t mem_available_before; \
    int64_t mem_free_before; \
    int64_t cached_before; \
    int64_t anon_pages_before; \
    int64_t swap_free_before; \
    int64_t mem_available_after; \
    int64_t mem_free_after; \
    int64_t cached_after; \
    int64_t anon_pages_after; \
    int64_t swap_free_after; \
    int64_t mem_available_peak; \
    int64_t mem_available_settled; \
    int64_t mem_available_30s; \
    int64_t mem_available_60s; \
    int64_t mem_available_300s; \
    int64_t mem_available_delta; \
    int64_t mem_available_peak_delta; \
    int64_t mem_available_settled_delta; \
    int64_t settled_30s_delta; \
    int64_t settled_60s_delta; \
    int64_t settled_300s_delta; \
    int64_t zram_orig_before; \
    int64_t zram_compr_before; \
    int64_t zram_used_before; \
    int64_t zram_orig_after; \
    int64_t zram_compr_after; \
    int64_t zram_used_after; \
    int64_t zram_orig_delta; \
    int64_t zram_compr_delta; \
    int64_t zram_used_delta; \
    int64_t disk_swap_used_before; \
    int64_t disk_swap_used_after; \
    int64_t disk_swap_used_delta; \
    int64_t psi_before_centi; \
    int64_t psi_after_centi; \
    int64_t psi_peak_centi; \
    int64_t swap_in_pages; \
    int64_t swap_out_pages; \
    int64_t refault_anon_pages; \
    int64_t refault_file_pages; \
    int64_t duration_ms; \
    int64_t settle_ms_observed; \
    int64_t zram_room_anon_bytes; \
    int64_t zram_ratio_centi; \
    int zram_healthy_devices; \
    int zram_unhealthy_devices; \
    int64_t self_cgroup_skipped; \
    int64_t protected_scopes_skipped; \
    int64_t anon_net_estimate_bytes; \
    int64_t total_net_estimate_bytes; \
    char stop[64]; \
    char message[256]; \
    int target_kind; \
    int outcome; \
    char outcome_name[32]; \
    int telemetry_valid; \
    int64_t mem_used_before; \
    int64_t mem_used_after; \
    int64_t mem_used_settled; \
    int64_t mem_used_30s; \
    int64_t mem_used_60s; \
    int64_t mem_used_300s; \
    int64_t target_gap_before; \
    int64_t target_gap_after; \
    uint64_t partial_observed_bytes; \
    int64_t swap_cached_before; \
    int64_t swap_cached_after; \
    int64_t swap_cached_delta; \
    int64_t scope_swapcached_before; \
    int64_t scope_swapcached_after; \
    int64_t zram_room_physical_bytes; \
    int64_t zram_room_logical_bytes; \
    int zram_unlimited; \
    int64_t zram_swap_used_before; \
    int64_t zram_swap_used_after; \
    int64_t zram_swap_used_delta; \
    int64_t dynamic_budget_bytes; \
    int64_t candidate_file_bytes; \
    int64_t candidate_anon_bytes; \
    int64_t protected_foreground_scopes; \
    int64_t protected_user_scopes; \
    int64_t protected_desktop_scopes; \
    int64_t protected_writing_scopes; \
    int64_t protected_unknown_scopes; \
    int64_t batches_rejected;

struct mr_pc_result {
    MR_PC_RESULT_LEGACY_FIELDS
};

struct mr_pc_result_v2 {
    union {
        struct mr_pc_result legacy;
        struct { MR_PC_RESULT_LEGACY_FIELDS };
    };
    /* R19-A appended attribution fields.  Unknown measurements are -1. */
    int scope_observation_valid;
    int64_t scope_file_before_bytes;
    int64_t scope_file_after_bytes;
    int64_t scope_file_delta_bytes;
    int64_t scope_anon_before_bytes;
    int64_t scope_anon_after_bytes;
    int64_t scope_anon_delta_bytes;
    int64_t scope_swap_before_bytes;
    int64_t scope_swap_after_bytes;
    int64_t scope_swap_delta_bytes;
    int64_t scope_refault_file_pages;
    int64_t scope_refault_anon_pages;
    char scope_observation_source[128];
    char scope_observation_window[64];
    int host_observation_valid;
    int64_t host_mem_free_delta;
    char host_observation_source[160];
    char host_observation_window[64];
    char host_counter_window[64];
    int host_counter_samples;
    int causal_attribution_possible;
    int zram_device_count;
    struct mr_ra_zram_dev_obs zram_devices[MR_PC_MAX_ZRAM_DEVICES];
    int execution_outcome;
    char execution_outcome_name[32];
};

#undef MR_PC_RESULT_LEGACY_FIELDS

void mr_pc_config_default(struct mr_pc_config *cfg);

/* Synchronous run (CLI): begin -> loop -> finish, including settle_ms.
 * The legacy entry points write only the R18 struct mr_pc_result layout;
 * callers that need R19 fields use the _v2 entry points below. */
int mr_pc_run(const struct mr_pc_config *cfg, struct mr_pc_result *out);
int mr_pc_run_enrolled(const struct mr_pc_config *cfg,
                       const char *const *names, int count,
                       struct mr_pc_result *out);
int mr_pc_run_v2(const struct mr_pc_config *cfg, struct mr_pc_result_v2 *out);
int mr_pc_run_enrolled_v2(const struct mr_pc_config *cfg,
                          const char *const *names, int count,
                          struct mr_pc_result_v2 *out);

/* Step API (GUI): one batch per call, no sleeping except the bounded
 * anon preflight window. */
int mr_pc_begin(const struct mr_pc_config *cfg);
/* Restrict the round to explicitly enrolled scope paths (the GUI's
 * confirmation set).  Call after mr_pc_begin() and before the first
 * mr_pc_next_action().  A non-empty enrollment list that matches nothing
 * refuses the round rather than falling back to every discovered scope. */
void mr_pc_enroll_clear(void);
int mr_pc_enroll_scope(const char *rel);
int mr_pc_begin_enrolled(const struct mr_pc_config *cfg,
                         const char *const *names, int count);
int mr_pc_next_action(struct mr_pc_action *out);
int mr_pc_execute_action(const struct mr_pc_action *action);
int mr_pc_should_continue(void);
int mr_pc_finish(struct mr_pc_result *out);
int mr_pc_finish_v2(struct mr_pc_result_v2 *out);
void mr_pc_cancel(void);
int mr_pc_busy(void);
const struct mr_pc_result *mr_pc_last(void);
const struct mr_pc_result_v2 *mr_pc_last_v2(void);

/* Human-readable stop name for the current/last result. */
const char *mr_pc_stop_name(const struct mr_pc_result *r);
const char *mr_pc_stop_name_v2(const struct mr_pc_result_v2 *r);
/* Legacy R17/R18 outcome name (enum mr_pc_outcome).  Deprecated; new code
 * should use mr_pc_execution_outcome_name(). */
const char *mr_pc_outcome_name(const struct mr_pc_result *r);
const char *mr_pc_outcome_name_v2(const struct mr_pc_result_v2 *r);
/* R19-A: execution-only outcome name (enum mr_ra_exec_outcome). */
const char *mr_pc_execution_outcome_name(const struct mr_pc_result_v2 *r);
const char *mr_pc_target_kind_name(int kind);

/* R18: page size used for page-count conversions (sysconf(_SC_PAGESIZE)). */
int64_t mr_pc_page_size(void);

/* R19-B: per-batch execution transcript and candidate audit.  These are
 * separate from struct mr_pc_result_v2 so the R19-A ABI stays frozen. */
#define MR_PC_MAX_BATCH_RECORDS 64
#define MR_PC_MAX_CANDIDATE_AUDIT 64
/* Worst-case escaped JSON for all 64 records plus fixed keys/values stays
 * below this cap; bridge and CLI serializers use the same constant. */
#define MR_PC_JSON_CAP (1024u * 1024u)

struct mr_pc_batch_record {
    int kind;                 /* enum mr_pc_action_kind */
    int scope_index;
    char scope_name[256];
    char scope_label[128];
    int64_t requested_bytes;
    int64_t accepted_bytes;
    int64_t observed_file_bytes;
    int64_t observed_anon_bytes;
    int64_t duration_ms;
    int64_t psi_before_centi;
    int64_t psi_after_centi;
    int64_t scope_inactive_file_before;
    int64_t scope_inactive_file_after;
    int64_t scope_active_file_before;
    int64_t scope_active_file_after;
    int64_t scope_dirty_before;
    int64_t scope_dirty_after;
    int64_t scope_writeback_before;
    int64_t scope_writeback_after;
    int64_t scope_events_high_before;
    int64_t scope_events_high_after;
    int64_t scope_events_max_before;
    int64_t scope_events_max_after;
    int64_t scope_events_oom_before;
    int64_t scope_events_oom_after;
    int64_t scope_events_oom_kill_before;
    int64_t scope_events_oom_kill_after;
    int64_t scope_refault_file_before;
    int64_t scope_refault_file_after;
    int64_t scope_refault_delta_pages;
    int64_t scope_local_psi_before;
    int64_t scope_local_psi_after;
    int64_t swap_in_pages;
    int64_t swap_out_pages;
    int64_t host_refault_file_pages;
    int64_t zram_used_delta_bytes;
    int64_t batch_cap_before;
    int64_t batch_cap_after;
    int64_t candidate_score;
    int no_progress_streak;
    char candidate_reason[64];
    char stop[64];
};

struct mr_pc_candidate_audit {
    char scope_name[256];
    char scope_label[128];
    int eligible;
    char reason[32];
    int64_t score;
    int64_t inactive_file;
    int64_t active_file;
    int64_t file_bytes;
    int64_t file_dirty;
    int64_t file_writeback;
    int64_t events_high;
    int64_t events_max;
    int64_t events_oom;
    int64_t events_oom_kill;
    int64_t refault_file_pages;
    int64_t local_psi;
    /* R19-B.1: recent refault window.  Unknown values are -1; the lifetime
     * counter above is kept only as an audit snapshot, never as risk input. */
    int64_t refault_before_pages;
    int64_t refault_after_pages;
    int64_t refault_delta_pages;
    int64_t refault_window_ms;
    int64_t refault_rate_bytes_per_s;
    int64_t refault_ratio_centi;
    /* R20: anonymous candidate audit and bounded recent refault_anon window.
     * Unknown values are -1; SwapCached is observation only and never a
     * score input. */
    char phase[16];
    int64_t inactive_anon;
    int64_t active_anon;
    int64_t anon_bytes;
    int64_t refault_anon_pages;
    int64_t refault_anon_before_pages;
    int64_t refault_anon_after_pages;
    int64_t refault_anon_delta_pages;
    int64_t refault_anon_window_ms;
    int64_t refault_anon_rate_bytes_per_s;
    int64_t refault_anon_ratio_centi;
};

int mr_pc_batch_count(void);
int mr_pc_batch_get(int index, struct mr_pc_batch_record *out);
const char *mr_pc_candidate_reason(void);
int64_t mr_pc_candidate_score(void);
int mr_pc_candidate_count(void);
int mr_pc_candidate_get(int index, struct mr_pc_candidate_audit *out);
int mr_pc_batches_json(char *buf, size_t cap);
int mr_pc_candidates_json(char *buf, size_t cap);
int mr_pc_candidates_text(char *buf, size_t cap);

/* R19-B B0 environment metadata: kernel release is cached from uname();
 * cgroup_v2_capable is 1 when the unified hierarchy is visible, 0 when it is
 * explicitly absent, and -1 when it cannot be determined. */
const char *mr_pc_kernel_release(void);
int mr_pc_cgroup_v2_capable(void);

#endif /* MEMREDUCT_PRODUCT_CLEAN_H */
