/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R9 Agent B: cooperative application memory release — adapter side.
 *
 * The ONLY thing this module does is talk to applications that opted in by
 * listening on their OWN unix socket under
 *   $XDG_RUNTIME_DIR/memreduct-coop/<scope-name>.sock
 * and answering the one-line protocol:
 *   client: "TRIM\n"
 *   app:    "TRIMMED <bytes>\n"   (the app reports what IT returned to the
 *                                  OS from its own process — malloc_trim(0)
 *                                  freed bytes, an official runtime API, ...)
 *   app:    "UNSUPPORTED\n"       (the app chooses to refuse: honest)
 *   app:    "SWAPPED <bytes>\n"   (app says its release went to swap/zram —
 *                                  recorded honestly, NOT counted as physical)
 *
 * What this module deliberately does NOT do: ptrace, code injection, signals,
 * remote GC, killing. An app with no socket is reported UNSUPPORTED by the
 * caller — never faked as compatible.
 */
#ifndef MEMREDUCT_APP_COOP_H
#define MEMREDUCT_APP_COOP_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Outcome categories, kept apart exactly as the task demands. */
enum mr_coop_outcome {
    MR_COOP_RETURNED_PHYSICAL = 0,   /* 1: real physical return, app-reported */
    MR_COOP_LOGICAL_ONLY = 1,        /* 2: app-level accounting only */
    MR_COOP_WENT_TO_SWAP = 2,        /* 3: moved to swap/zram */
    MR_COOP_DROPPED_DISK_CACHE = 3,  /* 4: disk cache deleted */
    MR_COOP_REFUSED = 4,             /* app said UNSUPPORTED */
    MR_COOP_UNREACHABLE = 5,         /* no socket: app does not cooperate */
    MR_COOP_MALFORMED = 6            /* protocol violation */
};

#define MR_COOP_DEFAULT_DIR_ENV "XDG_RUNTIME_DIR"
#define MR_COOP_DIRNAME "memreduct-coop"

/* Ask one app to release memory. Returns the app-reported bytes (>=0) and
 * sets *outcome; negative return means the request itself failed
 * (connect/timeout). `socket_path` may be NULL: the default
 * $XDG_RUNTIME_DIR/memreduct-coop/<scope>.sock is used. */
int64_t mr_coop_request_trim_scoped(const char *socket_path,
                                    const char *scope_name,
                                    int timeout_ms,
                                    enum mr_coop_outcome *outcome);

/* Convenience wrapper used by the scheduler. Returns the app-reported bytes
 * (>= 0) or -1 when the app is unreachable/unsupported. */
int64_t mr_coop_request_trim(const char *scope_name, const char *dir_override);

/* Count of opted-in cooperative apps (socket files present). */
int64_t mr_coop_gui_optin_count(void);

/* 1 when at least one *.sock exists in the coop dir (so the scheduler may
 * offer the cooperative mechanism at all). */
int mr_coop_any_app_listening(void);

#ifdef __cplusplus
}
#endif
#endif /* MEMREDUCT_APP_COOP_H */
