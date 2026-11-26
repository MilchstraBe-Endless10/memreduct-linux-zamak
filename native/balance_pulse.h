/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Q17 per-scope memory.reclaim pulse - see balance_pulse.c for the safety
 * contract and docs/ADR/0009 for the measured limits of the mechanism.
 *
 * Everything here is int64 so that a Zamak extern (which can only carry
 * i64/f64/bool/&string) can read the whole measurement without a struct
 * pointer, and so that a ctypes test can mirror the layout as a plain
 * (c_int64 * N) array with no padding surprises. */
#ifndef MR_BALANCE_PULSE_H
#define MR_BALANCE_PULSE_H

#include <stdint.h>

#define MR_PULSE_MAX_SCOPES 32

/* A scope smaller than this is not worth a write. ADR-0009 measured the
 * per-scope return to be indistinguishable from machine noise well below
 * this size, so the write would cost without paying back. */
#define MR_PULSE_MIN_SCOPE_BYTES (64LL * 1024 * 1024)

/* How long after the LAST write the steady state is measured. ADR-0009 saw
 * the instantaneous gain collapse within a minute; 30s is the earliest point
 * at which the number has stopped being a spike. */
#define MR_PULSE_SETTLE_MS 30000

/* Recursion cap when walking the slice for candidate scopes.
 * app.slice / app-graphical.slice / app-*.scope is three levels. */
#define MR_PULSE_MAX_DEPTH 4

/* Sub-window used to catch the transient peak after a write. The peak is
 * recorded but must never be reported as the result on its own: on this
 * machine an idle control run produces a peak of the same magnitude. */
#define MR_PULSE_PEAK_WINDOW_MS 750

enum mr_pulse_rc {
    MR_PULSE_OK = 0,
    MR_PULSE_OK_ABORTED_PSI = 1,
    MR_PULSE_OK_NOTHING_TO_DO = 2,
    MR_PULSE_ERR_ARG = -1,
    MR_PULSE_ERR_READ = -2,
    MR_PULSE_ERR_WRITE = -3,
    MR_PULSE_ERR_RESTORE = -4,
    MR_PULSE_ERR_LIMIT = -5
};

/* One scope's measurement.
 *
 * Three numbers are exposed on purpose, because reporting only the best of
 * them would be a lie:
 *   peak_gain_bytes    - best MemAvailable seen during the peak window. A
 *                        transient. On this machine idle noise alone reaches
 *                        ~195 MiB, so anything below that proves nothing.
 *   settled_gain_bytes - MemAvailable delta MR_PULSE_SETTLE_MS after the
 *                        write. This is the only number that describes what
 *                        the user will actually have. It MAY BE NEGATIVE.
 *   zram_delta_*       - what the write cost in zram. A positive value here
 *                        is a COST (anon pages compressed out of RAM), not a
 *                        gain, and must never be added to the two above.
 *
 * Units: every *_bytes field is bytes. Every *_centi field is PSI avg10
 * multiplied by 100 (850 means 8.50). A field that could not be measured is
 * -1 - never 0, because 0 would read as a real "nothing changed". */
struct mr_pulse_result {
    int64_t before_current;             /* memory.current before the write */
    int64_t reclaim_request_bytes;      /* bytes requested from memory.reclaim */
    int64_t after_current;              /* memory.current after the write */
    int64_t written;                    /* 1 = the reclaim write was accepted */
    int64_t aborted_by_psi;             /* 1 = PSI rose past the guard */
    int64_t peak_gain_bytes;            /* transient, see above */
    int64_t settled_gain_bytes;         /* steady state, -1 if not measured */
    int64_t zram_delta_compressed_bytes;/* >0 = cost */
    int64_t zram_delta_used_bytes;      /* >0 = cost */
    int64_t psi_before_centi;
    int64_t psi_after_centi;
    int64_t psi_peak_centi;
    int64_t settle_ms;                  /* how long the settle wait was */
};

/* Pulse one scope.
 *
 * mr_pulse_scope() is the diagnostic entry point: it measures the peak but
 * not the steady state (settled_gain_bytes comes back -1), so it returns
 * promptly. mr_pulse_scope_ex() lets the caller choose the settle window;
 * pass 0 to skip the steady-state wait entirely. */
int64_t mr_pulse_scope_ex(const char *scope_path, int64_t pulse_ms,
                          int64_t settle_ms, struct mr_pulse_result *out);
int64_t mr_pulse_scope(const char *scope_path, int64_t pulse_ms,
                       struct mr_pulse_result *out);

/* Kept for API compatibility. A memory.reclaim write leaves no kernel state
 * behind, so there is nothing to restore; this always returns 0 and exists
 * only so old callers keep linking. It never reports a fake restore. */
int64_t mr_pulse_restore_all(void);

/* Aggregated run over every eligible cgroup in the caller's app.slice. */
struct mr_pulse_run {
    int64_t scopes_considered;
    int64_t scopes_skipped_small;
    int64_t scopes_pulsed;
    int64_t scopes_written;
    int64_t restore_failures;
    int64_t psi_aborts;
    int64_t scan_errors;
    int64_t before_available;
    int64_t after_available;            /* immediately after the last write */
    int64_t peak_available;             /* best seen during the run */
    int64_t settled_available;          /* after the settle wait, -1 if skipped */
    int64_t peak_gain_bytes;
    int64_t settled_gain_bytes;         /* may be negative; -1 if not measured */
    int64_t zram_delta_compressed_bytes;
    int64_t zram_delta_used_bytes;
    int64_t psi_before_centi;
    int64_t psi_after_centi;
    int64_t psi_peak_centi;
    int64_t settle_ms;
    int64_t duration_ms;
};

#define MR_PULSE_RUN_FIELDS 20

int64_t mr_pulse_run_all_ex(struct mr_pulse_run *out, int64_t settle_ms,
                            int64_t min_scope_bytes);
int64_t mr_pulse_run_all(struct mr_pulse_run *out);

/* Same pass, but over an arbitrary cgroup root instead of the caller's
 * app.slice. Exists so the nesting/dedup logic can be tested against a fake
 * tree in a tmpdir; production callers use mr_pulse_run_all(). */
int64_t mr_pulse_run_scan(const char *root, struct mr_pulse_run *out,
                          int64_t settle_ms, int64_t min_scope_bytes);

/* ---- Scalar bridge for src/ ----
 *
 * A Zamak extern can only carry i64/f64/bool/&string, so the GUI cannot pass
 * struct mr_pulse_run* across the boundary. mr_pulse_run_bridge() runs one
 * full pass and keeps the result; each getter then reads one field of that
 * snapshot. Every getter returns -1 when no run has happened yet, and every
 * measurement that was not taken is -1 too.
 *
 * mr_pulse_run_bridge() blocks for the duration of the run (tens of seconds by
 * default, because of the settle wait) and must NOT be called from a UI
 * thread. A GUI must use start/poll instead, which is the same work on a
 * detached thread.
 *
 *   mr_pulse_run_start()  0  = started
 *                        -1  = could not create the thread
 *                        -2  = a run is already in flight, this call refused
 *                        -3  = this platform has no app.slice to scan
 *   mr_pulse_run_poll()   1  = finished (the getters are now valid)
 *                         0  = still running
 *                        -1  = no run has ever been started
 *
 * poll() never blocks and is safe to call at any rate. */
int64_t mr_pulse_run_bridge(void);
int64_t mr_pulse_run_start(void);
int64_t mr_pulse_run_poll(void);

int64_t mr_pulse_bridge_scopes_considered(void);
int64_t mr_pulse_bridge_scopes_skipped_small(void);
int64_t mr_pulse_bridge_scopes_pulsed(void);
int64_t mr_pulse_bridge_scopes_restored(void);
int64_t mr_pulse_bridge_restore_failures(void);
int64_t mr_pulse_bridge_psi_aborts(void);
int64_t mr_pulse_bridge_scan_errors(void);
int64_t mr_pulse_bridge_available_before(void);
int64_t mr_pulse_bridge_available_after(void);
int64_t mr_pulse_bridge_peak_gain_bytes(void);
int64_t mr_pulse_bridge_settled_gain_bytes(void);
int64_t mr_pulse_bridge_zram_compressed_delta_bytes(void);
int64_t mr_pulse_bridge_zram_used_delta_bytes(void);
int64_t mr_pulse_bridge_psi_before_centi(void);
int64_t mr_pulse_bridge_psi_after_centi(void);
int64_t mr_pulse_bridge_psi_peak_centi(void);
int64_t mr_pulse_bridge_settle_ms(void);
int64_t mr_pulse_bridge_duration_ms(void);
/* Raw rc of the last bridge run (0 / negative). Distinct from the getters so
 * a caller can tell "run failed" from "run produced a negative gain". */
int64_t mr_pulse_bridge_last_rc(void);

#endif