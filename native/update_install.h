/* SPDX-License-Identifier: GPL-3.0-or-later */
/* User-confirmed update download, verification and user-level install.
 *
 * This bridge is only started after an explicit click on "Install" in the
 * update confirmation modal. It downloads the public GitHub Release asset
 * tarball and its published .sha256 file over HTTPS, verifies the tarball
 * digest, checks the embedded release manifest and SHA256SUMS binding, and
 * atomically installs only the GUI binary to
 * $HOME/.local/bin/memreduct-zamak. It never uses root/sudo/pkexec, never
 * writes system directories, never runs the downloaded binary and never
 * replaces the running process. An existing user binary is preserved as
 * memreduct-zamak.backup and restored if the atomic rename fails.
 *
 * Zero production test hooks: fetch/install-root/redirect seams below are
 * compiled only with MR_UPDATE_INSTALL_TESTING and no environment variable
 * changes production behavior.
 */
#ifndef MR_UPDATE_INSTALL_H
#define MR_UPDATE_INSTALL_H

#include <stddef.h>
#include <stdint.h>

#define MR_UPDATE_INSTALL_STATUS_IDLE 0
#define MR_UPDATE_INSTALL_STATUS_DOWNLOADING_CHECKSUM 1
#define MR_UPDATE_INSTALL_STATUS_DOWNLOADING_ARCHIVE 2
#define MR_UPDATE_INSTALL_STATUS_VERIFYING 3
#define MR_UPDATE_INSTALL_STATUS_INSTALLING 4
#define MR_UPDATE_INSTALL_STATUS_INSTALLED 5
#define MR_UPDATE_INSTALL_STATUS_ERROR 6

#define MR_UPDATE_INSTALL_ERROR_NONE 0
#define MR_UPDATE_INSTALL_ERROR_NETWORK 1
#define MR_UPDATE_INSTALL_ERROR_HTTP 2
#define MR_UPDATE_INSTALL_ERROR_CHECKSUM_FORMAT 3
#define MR_UPDATE_INSTALL_ERROR_CHECKSUM_MISMATCH 4
#define MR_UPDATE_INSTALL_ERROR_ARCHIVE 5
#define MR_UPDATE_INSTALL_ERROR_MANIFEST 6
#define MR_UPDATE_INSTALL_ERROR_TARGET 7
#define MR_UPDATE_INSTALL_ERROR_IO 8
#define MR_UPDATE_INSTALL_ERROR_THREAD 9
#define MR_UPDATE_INSTALL_ERROR_ARGUMENT 10
#define MR_UPDATE_INSTALL_ERROR_RESPONSE 11
#define MR_UPDATE_INSTALL_ERROR_TOO_LARGE 12

/* Starts the asynchronous user-confirmed install for a newer release tag.
 * Returns 1 when the worker started, 0 when an install is already active,
 * and -1 when the tag/version is invalid, the tag is not newer than
 * current_version, or the worker thread could not be created. */
int64_t mr_update_install_start(const char *tag, const char *current_version);

/* Current install state (MR_UPDATE_INSTALL_STATUS_*). */
int64_t mr_update_install_status(void);

/* Last error (MR_UPDATE_INSTALL_ERROR_*) when status is ERROR. */
int64_t mr_update_install_error(void);

/* Installed user-level path and verified tarball SHA-256 from the last
 * successful install, or "" before success. Returned pointers are
 * thread-local snapshots owned by this bridge. */
const char *mr_update_install_installed_path(void);
const char *mr_update_install_sha256(void);

/* 1 when the previous user binary was preserved as memreduct-zamak.backup
 * by the last successful install, 0 otherwise. */
int64_t mr_update_install_backup_present(void);

#ifdef MR_UPDATE_INSTALL_TESTING
/* Test-only seams; absent from production builds. reset refuses (returns 0)
 * while a worker is still active. */
int64_t mr_update_install_test_reset(void);
void mr_update_install_test_set_checksum_fetch(int64_t http_status,
                                               const char *body);
void mr_update_install_test_set_archive_fetch(int64_t http_status,
                                              const void *body,
                                              size_t body_length);
void mr_update_install_test_set_install_root(const char *root);
void mr_update_install_test_fail_after_backup(int64_t enabled);
/* Exercises the production redirect allowlist parser. Returns 0 and fills
 * host/path on success, -1 when the Location is refused. */
int64_t mr_update_install_test_resolve_redirect(const char *location,
                                                char *host_out,
                                                size_t host_capacity,
                                                char *path_out,
                                                size_t path_capacity);
#endif

#endif /* MR_UPDATE_INSTALL_H */
