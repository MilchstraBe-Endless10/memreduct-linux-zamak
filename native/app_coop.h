/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R9 Agent B / R9.2: cooperative application memory release — adapter side.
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
 * R9.2 identity rules (a filename is NEVER trusted as authorization):
 *  - the coop directory must be a real directory owned by the target uid with
 *    no group/other permissions (0700);
 *  - scope names must be a single safe path component (no '/', no ".", "..",
 *    no hidden name) so no arbitrary path can be constructed;
 *  - the endpoint must be a real Unix socket (S_IFSOCK, not a symlink or a
 *    regular file);
 *  - after connect() the peer is identified with SO_PEERCRED and its
 *    /proc/<pid>/cgroup membership must belong to the expected user app scope;
 *  - probes connect and verify identity but NEVER send TRIM; only a verified
 *    endpoint receives the TRIM request;
 *  - a leftover socket file (no listener), a non-socket entry, a wrong owner,
 *    a wrong peer uid or a peer in another scope is reported as stale/unsafe/
 *    unverified — never as opted in.
 *
 * What this module deliberately does NOT do: ptrace, code injection, signals,
 * remote GC, killing. An app with no verified socket is reported UNSUPPORTED
 * by the caller — never faked as compatible.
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
    MR_COOP_MALFORMED = 6,           /* protocol violation */
    MR_COOP_UNVERIFIED = 7           /* endpoint identity not verified */
};

/* Endpoint classification, from weakest to strongest evidence. */
enum mr_coop_state {
    MR_COOP_STATE_NONE = 0,          /* no entry at the expected name */
    MR_COOP_STATE_NOT_SOCKET = 1,    /* entry exists but is not a Unix socket */
    MR_COOP_STATE_UNSAFE = 2,        /* bad name, owner, type or insecure dir */
    MR_COOP_STATE_STALE = 3,         /* socket file exists, no listener */
    MR_COOP_STATE_UNVERIFIED = 4,    /* listener exists, identity not proven */
    MR_COOP_STATE_AUTHORIZED = 5     /* listener + uid + cgroup scope proven */
};

struct mr_coop_summary {
    int64_t directory_secure; /* 1 when coop dir exists and passes checks */
    int64_t entries;          /* non-dot directory entries */
    int64_t sock_named;       /* entries ending in ".sock" */
    int64_t real_sockets;     /* entries that lstat as S_IFSOCK */
    int64_t listening;        /* real sockets with a connectable listener */
    int64_t authorized;       /* listeners whose uid + scope were proven */
    int64_t unverified;       /* listeners whose peer identity did not match */
    int64_t stale;            /* socket files with no listener */
    int64_t not_socket;       /* .sock-named entries that are not sockets */
    int64_t unsafe;           /* bad scope name / owner / directory */
};

#define MR_COOP_DEFAULT_DIR_ENV "XDG_RUNTIME_DIR"
#define MR_COOP_DIRNAME "memreduct-coop"
#define MR_COOP_MAX_SCOPE_NAME 127

/* Validate that scope_name is a safe single path component and cannot escape
 * the coop directory. */
int mr_coop_scope_name_valid(const char *scope_name);

/* Probe one endpoint: connect, verify directory/socket/peer credentials and
 * /proc/<pid>/cgroup scope membership, then close WITHOUT sending any bytes.
 * Never sends TRIM and never triggers a reclaim. */
enum mr_coop_state mr_coop_probe_scope(const char *scope_name,
                                       const char *dir_override,
                                       uint64_t expected_uid,
                                       const char *proc_root);

/* Classify every entry in the coop directory. Only real sockets are probed;
 * only verified listeners count as authorized. Returns 0 and fills out. */
int mr_coop_scan(const char *dir_override,
                 uint64_t expected_uid,
                 const char *proc_root,
                 struct mr_coop_summary *out);

/* 1 when at least one authorized cooperative endpoint exists. */
int mr_coop_any_app_authorized(const char *dir_override,
                               uint64_t expected_uid,
                               const char *proc_root);

/* Ask one verified app to release memory. The endpoint identity is checked
 * BEFORE the TRIM request is written. Returns the app-reported bytes (>=0)
 * and sets *outcome; negative return means the request failed or was
 * refused/unverified. */
int64_t mr_coop_request_trim_verified(const char *scope_name,
                                      const char *dir_override,
                                      uint64_t expected_uid,
                                      const char *proc_root,
                                      int timeout_ms,
                                      enum mr_coop_outcome *outcome);

/* Compatibility wrapper for explicit socket paths. The path must lie in a
 * secure directory and its basename must be exactly <scope_name>.sock; the
 * peer still has to pass SO_PEERCRED + cgroup scope verification. */
int64_t mr_coop_request_trim_scoped(const char *socket_path,
                                    const char *scope_name,
                                    int timeout_ms,
                                    enum mr_coop_outcome *outcome);

/* Convenience wrapper used by callers without an explicit identity context
 * (expected uid = geteuid(), proc root = /proc). Returns app-reported bytes
 * (>= 0) for physical/logical replies, or -1 otherwise. */
int64_t mr_coop_request_trim(const char *scope_name, const char *dir_override);

/* GUI status: authorized opt-in count (verified listeners only) and rejected
 * endpoint count (stale/unverified/unsafe/non-socket entries). */
int64_t mr_coop_gui_optin_count(void);
int64_t mr_coop_gui_rejected_count(void);

/* 1 when at least one authorized endpoint exists under the default coop dir
 * for the current user (never a filename-only count). */
int mr_coop_any_app_listening(void);

#ifdef __cplusplus
}
#endif
#endif /* MEMREDUCT_APP_COOP_H */
