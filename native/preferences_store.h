/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef MEMREDUCT_PREFERENCES_STORE_H
#define MEMREDUCT_PREFERENCES_STORE_H

#include <stdint.h>

enum mr_preferences_language {
    MR_PREFERENCES_EN = 0,
    MR_PREFERENCES_ZH_CN = 1
};

enum mr_preferences_theme {
    MR_PREFERENCES_LIGHT = 0,
    MR_PREFERENCES_DARK = 1
};

enum mr_preferences_load_status {
    MR_PREFERENCES_ABSENT = 0,
    MR_PREFERENCES_VALID = 1,
    MR_PREFERENCES_CORRUPT = 2,
    MR_PREFERENCES_UNREADABLE = 3,
    MR_PREFERENCES_UNSUPPORTED_SCHEMA = 4,
    MR_PREFERENCES_UNSAFE_OBJECT = 5,
    MR_PREFERENCES_OWNERSHIP_OR_MODE = 6,
    MR_PREFERENCES_PATH_UNAVAILABLE = 7
};

enum mr_preferences_store_status {
    MR_PREFERENCES_COMMITTED_DURABLE = 0,
    MR_PREFERENCES_NO_CHANGE = 1,
    MR_PREFERENCES_FAILED_UNCHANGED = 2,
    MR_PREFERENCES_BLOCKED_RELOAD = 3,
    MR_PREFERENCES_VISIBLE_DURABILITY_UNCERTAIN = 4,
    MR_PREFERENCES_RECOVERY_REQUIRED = 5,
    MR_PREFERENCES_INVALID_ARGUMENT = 6
};

enum mr_preferences_store_stage {
    MR_PREFERENCES_STAGE_NONE = 0,
    MR_PREFERENCES_STAGE_ARGUMENT = 1,
    MR_PREFERENCES_STAGE_CONFIG_ROOT = 2,
    MR_PREFERENCES_STAGE_APP_DIRECTORY = 3,
    MR_PREFERENCES_STAGE_LOCK = 4,
    MR_PREFERENCES_STAGE_RELOAD = 5,
    MR_PREFERENCES_STAGE_TEMP_CREATE = 6,
    MR_PREFERENCES_STAGE_WRITE = 7,
    MR_PREFERENCES_STAGE_FILE_FSYNC = 8,
    MR_PREFERENCES_STAGE_FILE_CLOSE = 9,
    MR_PREFERENCES_STAGE_PRE_RENAME_CHECK = 10,
    MR_PREFERENCES_STAGE_RENAME = 11,
    MR_PREFERENCES_STAGE_DIRECTORY_FSYNC = 12,
    MR_PREFERENCES_STAGE_READBACK = 13,
    MR_PREFERENCES_STAGE_COMPLETE = 14,
    /* Appended for the ADR-0004 section 3 backup-and-recover entry point. */
    MR_PREFERENCES_STAGE_BACKUP = 15
};

enum mr_preferences_store_error {
    MR_PREFERENCES_ERROR_NONE = 0,
    MR_PREFERENCES_ERROR_INVALID_ARGUMENT = 1,
    MR_PREFERENCES_ERROR_PATH = 2,
    MR_PREFERENCES_ERROR_UNSAFE_OBJECT = 3,
    MR_PREFERENCES_ERROR_PERMISSION = 4,
    MR_PREFERENCES_ERROR_FORMAT = 5,
    MR_PREFERENCES_ERROR_NO_SPACE = 6,
    MR_PREFERENCES_ERROR_IO = 7,
    MR_PREFERENCES_ERROR_CONFLICT = 8
};

/* Scalar FFI. Values are en/zh-CN = 0/1 (default zh-CN), light/dark = 0/1,
   and the schema 2 booleans off/on = 0/1 (defaults: off, on).

   F-05 automatic mode (schema 2, sparse like the rest): auto_enabled is 0/1
   and defaults to 0, auto_threshold is a percent in 75..98 and defaults to 90,
   auto_cooldown_min is a whole number of minutes in 5..1440 and defaults to
   30. A value outside its range is rejected with MR_PREFERENCES_INVALID_ARGUMENT
   and nothing is written; a value outside its range in an existing file falls
   back to the default instead of invalidating the whole file. */
int64_t mr_preferences_load(void);
int64_t mr_preferences_language(void);
int64_t mr_preferences_theme(void);
int64_t mr_preferences_always_on_top(void);
int64_t mr_preferences_confirm_clear(void);
int64_t mr_preferences_values_known(void);
int64_t mr_preferences_can_save(void);
int64_t mr_preferences_set_language(int64_t language);
int64_t mr_preferences_set_theme(int64_t theme);
int64_t mr_preferences_set_always_on_top(int64_t always_on_top);
int64_t mr_preferences_set_confirm_clear(int64_t confirm_clear);
int64_t mr_preferences_auto_enabled(void);
int64_t mr_preferences_auto_threshold(void);
int64_t mr_preferences_auto_cooldown_min(void);
int64_t mr_preferences_set_auto_enabled(int64_t auto_enabled);
int64_t mr_preferences_set_auto_threshold(int64_t threshold);
int64_t mr_preferences_set_auto_cooldown_min(int64_t minutes);
/* R10-D rule-only knobs, stored through the same transactional path. Ranges
   mirror auto_rules.h: auto_hysteresis is 5..20 points defaulting to 10;
   auto_interval_enable is 0|1 defaulting to 0; auto_interval_min is 5..1440
   minutes defaulting to 30; auto_psi_guard_centi is 1..10000 centi-percent
   defaulting to 4000; auto_mechanism_mask is 1..15 (a bitset over the four
   known mechanisms) defaulting to 1 (scope-file reclaim only). Setter values
   outside the range are rejected with MR_PREFERENCES_INVALID_ARGUMENT and
   nothing is written; values outside the range in an existing file fall back
   to the default instead of invalidating the whole file. Getters return -1
   when the stored file could not be parsed, like the F-05 getters above. */
int64_t mr_preferences_auto_hysteresis(void);
int64_t mr_preferences_auto_interval_enable(void);
int64_t mr_preferences_auto_interval_min(void);
int64_t mr_preferences_auto_psi_guard_centi(void);
int64_t mr_preferences_auto_mechanism_mask(void);
int64_t mr_preferences_set_auto_hysteresis(int64_t points);
int64_t mr_preferences_set_auto_interval_enable(int64_t enabled);
int64_t mr_preferences_set_auto_interval_min(int64_t minutes);
int64_t mr_preferences_set_auto_psi_guard_centi(int64_t centi);
int64_t mr_preferences_set_auto_mechanism_mask(int64_t mask);
/* R18 clean target: tenths of a GiB for the used-memory target. 0 keeps the
   mode default (smart 9.0 GiB, deep 8.0 GiB); 40..160 selects 4.0..16.0 GiB.
   Sparse like the other schema 2 fields, so a default file stays 36 bytes. */
int64_t mr_preferences_clean_target_tenths(void);
int64_t mr_preferences_set_clean_target_tenths(int64_t tenths);
/* Start minimized: hide the main window at launch only when a StatusNotifier
   host is available (the tray "Show window" action restores it). Sparse like
   the other schema 2 fields; default 0 keeps the canonical 36-byte file. */
int64_t mr_preferences_start_minimized(void);
int64_t mr_preferences_set_start_minimized(int64_t start_minimized);
/* Global clean hotkey: persisted opt-in for the desktop portal shortcut
   (resource 131). Sparse like the other schema 2 fields; default 0 keeps the
   canonical 36-byte file. The portal owns the actual key binding; this flag
   only records whether the user enabled the shortcut. */
int64_t mr_preferences_hotkey_clean_enable(void);
int64_t mr_preferences_set_hotkey_clean_enable(int64_t enabled);
/* Automatic update check (Issue #3, resource 121): persisted opt-in for the
   periodic GitHub Releases check. Sparse like the other schema 2 fields;
   default 1 (upstream checkbox checked) keeps the canonical 36-byte file,
   while opting out writes check_updates=0. Manual checks remain available
   when this preference is off. */
int64_t mr_preferences_check_updates(void);
int64_t mr_preferences_set_check_updates(int64_t enabled);
int64_t mr_preferences_reset(void);
/* ADR-0004 section 3: explicit "back up and restore defaults" recovery.
   Only a readable corrupt file or a future-schema file can be recovered: the
   original bytes are first copied exactly to a random unique 0600
   .preferences.bak.* file in the same directory (file fsync plus directory
   fsync, at most 64 KiB), and only then is a defaults transaction attempted.
   Unsafe objects, foreign owners, unreadable or oversized sources are refused
   with MR_PREFERENCES_RECOVERY_REQUIRED and are never followed, chmodded,
   renamed or deleted: they need manual handling outside the app. VALID and
   ABSENT need no recovery and return MR_PREFERENCES_NO_CHANGE; the ordinary
   reset above owns those states. */
int64_t mr_preferences_recover(void);
/* F-05: opted-in activity trace path, or  when not enabled. */
const char *mr_auto_trace_path(void);
int64_t mr_preferences_last_stage(void);
int64_t mr_preferences_last_error(void);
/* rename: 1 definitely succeeded, 0 did not succeed, -1 outcome unknown. */
int64_t mr_preferences_last_rename_succeeded(void);
/* LoadStatus from a safe readback, or -1 when no readback was needed. */
int64_t mr_preferences_last_readback_status(void);

#ifdef MR_PREFERENCES_TESTING
/* Test-only synthetic schema 0 migration (ADR-0004 sections 1.3 and 6): the
   never-shipped `locale=en|zh` / `dark=0|1` fixture format, as a pure function
   with no path or I/O. Production builds do not compile this symbol: schema 0
   is not a supported production format. Returns MR_PREFERENCES_COMMITTED_DURABLE
   and writes language/theme on success, MR_PREFERENCES_INVALID_ARGUMENT and
   touches nothing for any other input. */
int64_t mr_preferences_test_migrate_v0(const char *locale, int64_t dark,
                                       int64_t *language, int64_t *theme);

enum mr_preferences_test_fault {
    MR_PREFERENCES_TEST_NO_FAULT = 0,
    MR_PREFERENCES_TEST_WRITE_EINTR = 1,
    MR_PREFERENCES_TEST_WRITE_SHORT = 2,
    MR_PREFERENCES_TEST_WRITE_FAIL = 3,
    MR_PREFERENCES_TEST_FILE_FSYNC_FAIL = 4,
    MR_PREFERENCES_TEST_RENAME_BEFORE = 5,
    MR_PREFERENCES_TEST_RENAME_AFTER = 6,
    MR_PREFERENCES_TEST_DIR_FSYNC_FAIL = 7,
    MR_PREFERENCES_TEST_OPENAT2_ENOSYS = 8
};

/* Test-only, one-shot fault injection; absent from production builds. */
int64_t mr_preferences_test_inject_fault(int64_t fault);
#endif

#endif
