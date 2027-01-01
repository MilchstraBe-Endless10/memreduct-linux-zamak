/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Global clean hotkey bridge (Issue #3).
 *
 * The Linux backend is the XDG Desktop Portal GlobalShortcuts interface. It
 * is the only supported way to obtain a session-global shortcut on the
 * Wayland/Hyprland target without modifying compositor configuration or
 * pretending an X11 key grab works globally. When the portal or its
 * GlobalShortcuts interface is unavailable, probe answers 0 and the caller
 * keeps resource 131/132 disabled with an honest explanation.
 *
 * The portal owns the actual key binding. The application asks for the
 * upstream default Ctrl+F1 as preferred_trigger and reports the trigger
 * description returned by the portal; it never claims a binding the portal
 * did not confirm. All calls run on the GUI thread and asynchronous GDBus
 * callbacks are drained by the regular GLib/GTK main loop. mr_hotkey_poll()
 * is called from the 1 s GUI tick and returns at most one queued event.
 */
#ifndef MR_HOTKEY_BRIDGE_H
#define MR_HOTKEY_BRIDGE_H

#include <stdint.h>

#define MR_HOTKEY_EVENT_NONE 0
#define MR_HOTKEY_EVENT_ACTIVATED 1
#define MR_HOTKEY_EVENT_BOUND 2
#define MR_HOTKEY_EVENT_FAILED 3

#define MR_HOTKEY_STATUS_NONE 0
#define MR_HOTKEY_STATUS_UNAVAILABLE 1
#define MR_HOTKEY_STATUS_PORTAL_ERROR 2
#define MR_HOTKEY_STATUS_CANCELLED 3
#define MR_HOTKEY_STATUS_UNBOUND 4
#define MR_HOTKEY_STATUS_ACTIVE 5
#define MR_HOTKEY_STATUS_DISABLED 6

#define MR_HOTKEY_DEFAULT_TRIGGER "CTRL+F1"
#define MR_HOTKEY_DISPLAY_TRIGGER "Ctrl+F1"

/* Returns 1 when the session bus exposes org.freedesktop.portal.Desktop with
 * the GlobalShortcuts interface, 0 otherwise. The result is cached after the
 * first probe. */
int64_t mr_hotkey_probe(void);

/* Requests or releases the clean-memory shortcut. enabled must be 0 or 1;
 * any other value returns -1 without side effects. Enabling answers 1 when
 * the portal request started (or the shortcut is already active) and 0 when
 * the portal is unavailable. The asynchronous result arrives through
 * mr_hotkey_poll(): MR_HOTKEY_EVENT_BOUND on success or
 * MR_HOTKEY_EVENT_FAILED on cancellation, an unbound shortcut or a portal
 * error. Disabling closes the portal session and answers 1. zh selects the
 * shortcut description language shown in the portal dialog. */
int64_t mr_hotkey_set_enabled(int64_t enabled, int64_t zh);

/* Drains one queued event (MR_HOTKEY_EVENT_*). Returns 0 when none is pending. */
int64_t mr_hotkey_poll(void);

/* 1 while a confirmed portal binding is active, 0 otherwise. */
int64_t mr_hotkey_active(void);

/* Last portal outcome (MR_HOTKEY_STATUS_*), for honest status text. */
int64_t mr_hotkey_status(void);

/* Human-readable trigger returned by the portal, or the upstream display
 * default "Ctrl+F1" before a binding is confirmed. Never NULL. */
const char *mr_hotkey_trigger(void);

#ifdef MR_HOTKEY_TESTING
/* Test-only state reset; absent from production builds. */
void mr_hotkey_test_reset(void);
#endif

#endif /* MR_HOTKEY_BRIDGE_H */
