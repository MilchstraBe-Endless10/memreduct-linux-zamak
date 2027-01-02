/* SPDX-License-Identifier: GPL-3.0-or-later */
/* GitHub Releases update check (Issue #3, resources 121/304/402).
 *
 * The check reads the public repository's Releases Atom feed over HTTPS
 * using GIO's TLS socket client. It performs no download and no installation:
 * an available update is only reported so the user can explicitly open the
 * reviewed release page. The check runs in a background thread; the GUI polls
 * the scalar state from its existing 1 s tick and never blocks on the network.
 *
 * The comparison uses semantic version rules for the release tag, including
 * pre-release ordering (0.4.0-beta.3 < 0.4.0). The caller supplies the
 * current release version so the version constant stays in one place in the
 * application source.
 *
 * Zero production test hooks: the fetch seam below is compiled only with
 * MR_UPDATE_CHECK_TESTING and no environment variable changes behavior.
 */
#ifndef MR_UPDATE_CHECK_H
#define MR_UPDATE_CHECK_H

#include <stdint.h>

#define MR_UPDATE_STATUS_IDLE 0
#define MR_UPDATE_STATUS_CHECKING 1
#define MR_UPDATE_STATUS_UP_TO_DATE 2
#define MR_UPDATE_STATUS_AVAILABLE 3
#define MR_UPDATE_STATUS_ERROR 4

#define MR_UPDATE_ERROR_NONE 0
#define MR_UPDATE_ERROR_NETWORK 1
#define MR_UPDATE_ERROR_HTTP 2
#define MR_UPDATE_ERROR_RESPONSE 3
#define MR_UPDATE_ERROR_TOO_LARGE 4
#define MR_UPDATE_ERROR_VERSION 5
#define MR_UPDATE_ERROR_THREAD 6
#define MR_UPDATE_ERROR_ARGUMENT 7

/* Three-way semantic version comparison. Accepts an optional leading v/V,
 * MAJOR.MINOR.PATCH, optional -prerelease identifiers and optional +build
 * metadata. Returns -1 when left < right, 0 when equal, 1 when left > right,
 * and -2 for invalid input. Build metadata is ignored for precedence. */
int64_t mr_update_check_compare_versions(const char *left, const char *right);

/* Starts an asynchronous check against the public GitHub Releases Atom feed.
 * Returns 1 when the worker started, 0 when a check is already in progress,
 * and -1 for an invalid current_version or thread creation failure. The
 * current_version is validated before any network request. */
int64_t mr_update_check_start(const char *current_version);

/* Current check state (MR_UPDATE_STATUS_*). */
int64_t mr_update_check_status(void);

/* Last error (MR_UPDATE_ERROR_*) when status is MR_UPDATE_STATUS_ERROR. */
int64_t mr_update_check_error(void);

/* Latest release tag and reviewed release URL from the last successful check,
 * or "" before a result. The returned pointer is thread-local storage owned
 * by this bridge and remains valid until the next call on the same thread. */
const char *mr_update_check_latest_tag(void);
const char *mr_update_check_release_url(void);

#ifdef MR_UPDATE_CHECK_TESTING
/* Test-only seam; absent from production builds. reset refuses (returns 0)
 * while a worker is still active; callers wait for a terminal status first. */
int64_t mr_update_check_test_reset(void);
void mr_update_check_test_set_fetch(int64_t http_status, const char *body);
/* Feeds a raw HTTP response (headers + body, including chunked responses)
 * through the production response parser. */
void mr_update_check_test_set_raw_fetch(const char *raw);
#endif

#endif /* MR_UPDATE_CHECK_H */
