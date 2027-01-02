/* R10-C system tray bridge.
 *
 * libayatana-appindicator3 is loaded with dlopen at runtime: the package may
 * be missing on a minimal system, and a link-time dependency would make the
 * binary refuse to start there. GTK3 stays link-time: gui_window.c already
 * declares the GTK entry points it uses with extern prototypes against the
 * direct link the zamak build provides, and the tray bridge only adds
 * GtkMenu/GtkMenuItem entries to that set. Every GTK entry point used here is
 * declared extern and resolved by the direct GTK link, so -Wl,--no-undefined
 * is not required and none is requested.
 *
 * The tray menu actions do not call back into Zamak: the menu handlers only
 * set one volatile flag each, and the 1 s GUI tick in main.zm polls those
 * flags and routes them through the same mr_gui_show_main_window /
 * activate(501.0) / set_settings_open(true) / Help / close_window paths the
 * window itself uses. Zero callbacks crossing the FFI boundary into Zamak
 * code, zero window enumeration from the bridge.
 *
 * Every function answers -1 when the bridge is not usable (no library, no
 * symbol, no menu yet), except the read-only mr_tray_host_available() probe,
 * which answers 0 or 1. */
#ifndef MR_TRAY_BRIDGE_H
#define MR_TRAY_BRIDGE_H

#include <stdint.h>

/* Returns 1 when the shared object and every required symbol resolved, 0 when
 * the library is absent, -1 on a dlopen/dlsym error other than absence. */
int64_t mr_tray_probe(void);

/* Creates the indicator with a menu: an insensitive status row (filled by
 * mr_tray_update), a separator, Show window, Clean now, a separator,
 * Settings..., Website, About, a separator, Quit. Returns 1 on success, -1
 * on failure. Safe to call more than once: the second call is a no-op that
 * reports the cached result. Idempotent, no CI hooks. */
int64_t mr_tray_start(const char *title, const char *icon_name, int64_t zh);

/* FFI convenience wrapper for the Zamak GUI: the .zm side declares only
 * i64-only externs, so the fixed application title and the default icon
 * name are applied here. Same lifecycle and return values as
 * mr_tray_start. */
int64_t mr_tray_start_default(int64_t zh);

/* Refreshes the tray face from one GUI-tick sample. percent_hundredths is
 * the usage percentage times 100 (0..10000, clamped); tier is the icon tier
 * already computed and unit-tested on the Zamak side (0 normal, 1 warning,
 * 2 danger — this file only maps a tier to an icon-theme name and never
 * re-derives a threshold); psi_centi is the PSI memory some avg10 percentage
 * times 100, negative meaning unknown. Updates the status row text and
 * swaps the indicator icon when the tier changed. Returns 1 when the tray is
 * live and the update was applied, -1 when the tray was never started. */
int64_t mr_tray_update(int64_t percent_hundredths, int64_t tier,
                       int64_t psi_centi, int64_t zh);

/* Poll interface for the 1 s GUI tick. Each call consumes at most one pending
 * action: 1 = show window, 2 = quit, 3 = clean now, 4 = settings,
 * 5 = website, 6 = about. Returns 0 when nothing pending. */
int64_t mr_tray_poll(void);

/* Read-only check for Start minimized: 1 only when a session D-Bus address is
 * present and org.kde.StatusNotifierWatcher (or the older freedesktop name)
 * reports IsStatusNotifierHostRegistered=true. Missing bus, failed query or no
 * host answers 0 so the caller keeps the main window visible instead of hiding
 * it with no way to restore. */
int64_t mr_tray_host_available(void);

#endif /* MR_TRAY_BRIDGE_H */
