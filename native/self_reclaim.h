/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef MEMREDUCT_SELF_RECLAIM_H
#define MEMREDUCT_SELF_RECLAIM_H

#include <stdint.h>

/* Outcome of an unprivileged workingset reclaim for this process only.
 * OK means at least one batch was accepted; it never means "freed N bytes",
 * because bytes_paged_out is the length the kernel accepted, not a measurement
 * of what stayed out. */
enum mr_self_reclaim_status {
    MR_SELF_RECLAIM_OK = 0,
    MR_SELF_RECLAIM_UNSUPPORTED = 1,
    MR_SELF_RECLAIM_PIDFD_FAILED = 2,
    MR_SELF_RECLAIM_MAPS_FAILED = 3,
    MR_SELF_RECLAIM_FAILED = 4
};

struct mr_self_reclaim_result {
    int64_t status;
    uint64_t bytes_paged_out;
    uint64_t failed_batches;
    int error_code;
};

/* Ask the kernel to page out this process's own private mappings. Cannot touch
 * any other process; that needs CAP_SYS_NICE and a privileged helper. */
struct mr_self_reclaim_result mr_self_reclaim_run(void);

/* Scalar wrappers for the Zamak extern bridge. Call mr_self_reclaim() first,
 * then read the other three; they describe that same run. */
int64_t mr_self_reclaim(void);
int64_t mr_self_reclaim_bytes(void);
int64_t mr_self_reclaim_failed_batches(void);
int64_t mr_self_reclaim_error(void);

/* F-05 counters. mr_self_reclaim_auto_note(1) records that the automatic mode
 * actually ran the unprivileged reclaim; (0) records a moment where it decided
 * not to. They are monotonic for the life of the process and are meant to be
 * read from outside (the acceptance harness checks they stay at 0 while the
 * feature is off). */
int64_t mr_self_reclaim_auto_note(int64_t ran);
int64_t mr_self_reclaim_auto_runs(void);
int64_t mr_self_reclaim_auto_refusals(void);
/* 自动判定真正跑过几次（开关打开且节流已过）。生产构建没有 CI_* 标记，
   这个计数器 + 留痕文件是「它到底跑了没有」的现场证据。 */
int64_t mr_self_reclaim_auto_ticks(void);
void mr_self_reclaim_auto_tick_note(void);

/* CLOCK_MONOTONIC milliseconds. Cooldowns must not be measured against the
 * wall clock: a time step would either freeze the automatic tick or fire it. */
int64_t mr_auto_now_ms(void);

#endif
