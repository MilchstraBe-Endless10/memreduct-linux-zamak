/* R10-C system tray bridge implementation.
 *
 * Contract lives in tray_bridge.h. Implementation notes:
 *
 * - libayatana-appindicator3 is loaded with dlopen at first use. Two soname
 *   candidates cover the packaged library; when none opens, probe answers 0
 *   (library absent) and start answers -1 (bridge unusable), which callers
 *   treat as "tray silently disabled", not an error. When a candidate opens
 *   but lacks a required symbol, probe answers -1 per the header contract.
 * - GTK3 stays link-time exactly like gui_window.c: structurally declared
 *   extern prototypes resolved by the direct GTK link the zamak build
 *   provides. No Gtk headers, no link-time appindicator dependency.
 * - The menu handlers only set one volatile flag each. Handlers run in the
 *   GTK main loop and mr_tray_poll() is called from the 1 s GUI tick, also in
 *   the GTK main loop, so there is no cross-thread access; volatile keeps the
 *   flags from being cached across the FFI call.
 * - Zero CI hooks: no environment probes, no diagnostic strings. This file
 *   compiles unchanged into the production build, which the leak gates in
 *   scripts/ci/build-production-gui.sh verify.
 * - Test builds compile this same file with -DMR_TRAY_TESTING
 *   -DMR_TRAY_TEST_LIB='"<path>"' so dlopen targets a stub library instead of
 *   the real one (see tests/test_tray_bridge.py and tests/tray_stub.c). The
 *   production build defines neither macro, so the test seam and the four
 *   mr_tray_test_* hooks leave no trace in shipped binaries.
 *
 * R10-C attempt 2 additions:
 * - mr_tray_update(percent_hundredths, tier, psi_centi, zh): the Zamak side
 *   owns every threshold (memory.tray_tier, 70 %/90 % semantics, unit-tested
 *   in memory.zm) and passes the resulting tier here; this file never
 *   re-derives a memory threshold, so the icon tier and the tested tier can
 *   not drift apart. Tier changes swap the indicator icon between three
 *   freedesktop icon-theme names — no bundled art: upstream bitmap assets are
 *   not copied, and the icon theme renders the correct warning/danger shapes
 *   on every desktop. The first menu row is an insensitive status line that
 *   carries the percentage and the PSI wording — the tray-side replacement
 *   for the upstream balloon tip, without a notification-daemon dependency
 *   and without any timer of its own (the 1 s GUI tick already samples and
 *   calls update).
 * - PSI wording thresholds (memory some avg10): below 1.00 % ok, below
 *   5.00 % elevated, otherwise high. These are display-engineering choices
 *   for a status line, anchored by tests/test_tray_bridge.py; the reclaim
 *   gates keep their own, stricter PSI logic and are not influenced by this
 *   display.
 * - Clean menu item: sets the same kind of volatile flag (poll answer 3).
 *   main.zm routes it through activate(s, 501.0) — the exact code path of the
 *   in-window Clean menu row — so confirmation, busy guards and the
 *   simulation/production gate apply unchanged. There is no direct-clean path
 *   from the tray.
 * - Bilingual: mr_tray_start takes zh for the menu labels, mr_tray_update
 *   takes zh for the status line and relabels the menu when the UI language
 *   changed since the previous call (the tray outlives a settings language
 *   switch, so the labels must follow). */
#include <dlfcn.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* Structurally declared GTK3/GLib ABI, same idiom as gui_window.c. */
typedef struct _GtkWidget GtkWidget;
typedef struct _GtkMenuShell GtkMenuShell;
typedef struct _GtkMenu GtkMenu;
typedef struct _GtkMenuItem GtkMenuItem;

extern GtkWidget *gtk_menu_new(void);
extern GtkWidget *gtk_menu_item_new_with_label(const char *label);
extern GtkWidget *gtk_separator_menu_item_new(void);
extern void gtk_menu_shell_append(GtkMenuShell *menu_shell, GtkWidget *child);
extern void gtk_widget_show(GtkWidget *widget);
extern void gtk_widget_set_sensitive(GtkWidget *widget, int sensitive);
extern void gtk_menu_item_set_label(GtkMenuItem *menu_item, const char *label);
/* GCallback idiom: the handler type is void (*)(void) and GTK's vararg-style
 * signal invocation simply ignores the extra arguments, exactly like the
 * connects in gui_window.c. */
extern unsigned long g_signal_connect_data(
    GtkWidget *instance,
    const char *detailed_signal,
    void (*callback)(void),
    void *data,
    void *destroy_data,
    int connect_flags);

/* libayatana-appindicator3 entry points, resolved with dlsym. */
typedef void *(*MrAppIndicatorNew)(const char *id, const char *icon_name, int category);
typedef void (*MrAppIndicatorSetStatus)(void *indicator, int status);
typedef void (*MrAppIndicatorSetMenu)(void *indicator, GtkMenu *menu);
typedef void (*MrAppIndicatorSetTitle)(void *indicator, const char *title);
typedef void (*MrAppIndicatorSetIconFull)(void *indicator, const char *icon_name,
                                          const char *icon_desc);
/* Deprecated two-argument alias kept for very old layouts. */
typedef void (*MrAppIndicatorSetIcon)(void *indicator, const char *icon_name);

/* Values mirror libappindicator's public enums (AppIndicatorCategory,
 * AppIndicatorStatus); the library is dlopened so the enums are not includeable. */
#define MR_APP_INDICATOR_CATEGORY_APPLICATION_STATUS 0
#define MR_APP_INDICATOR_STATUS_ACTIVE 1

#ifdef MR_TRAY_TESTING
/* Test seam: the single candidate is the stub library path baked in at
 * compile time, so tests can exercise probe/start/update/poll without a real
 * indicator host and without touching the production dlopen list. */
static const char *const tray_library_names[] = { MR_TRAY_TEST_LIB };
#else
static const char *const tray_library_names[] = {
    "libayatana-appindicator3.so.1",
    "libayatana-appindicator3.so",
};
#endif

/* Pending menu actions. Single-writer (main-loop handlers), single-reader
 * (the GUI tick in the same thread). */
static volatile int take_show_window;
static volatile int take_clean_request;
static volatile int take_quit_request;

/* Lifecycle cache: -2 = not yet attempted, otherwise the probe/start result. */
static void *tray_library;
static int tray_probe_result = -2;
static int tray_start_result = -2;

static MrAppIndicatorNew fn_app_indicator_new;
static MrAppIndicatorSetStatus fn_app_indicator_set_status;
static MrAppIndicatorSetMenu fn_app_indicator_set_menu;
static MrAppIndicatorSetTitle fn_app_indicator_set_title;   /* optional */
static MrAppIndicatorSetIconFull fn_app_indicator_set_icon_full;
static MrAppIndicatorSetIcon fn_app_indicator_set_icon;     /* optional alias */

/* Live indicator handle and current tier for change detection. The icon
 * starts at the neutral tier-0 name; the first update sample corrects it. */
static void *tray_indicator;
static int tray_current_tier;

/* Menu widgets kept for mr_tray_update relabeling. */
static GtkWidget *tray_status_item;
static GtkWidget *tray_show_item;
static GtkWidget *tray_clean_item;
static GtkWidget *tray_quit_item;
static int tray_menu_zh = -1;

/* Icon-theme names per tier. Tier semantics live on the Zamak side
 * (memory.tray_tier: 0 normal, 1 warning >= 70 %, 2 danger >= 90 %); this
 * table only maps a tier to a name. All three names ship in the freedesktop
 * icon-name lists, so no art is bundled and upstream assets are not copied. */
static const char *const tier_icon_names[] = {
    "utilities-system-monitor",
    "dialog-warning",
    "dialog-error",
};

static char tray_status_label[160];

static void tray_show_activate(void)
{
    take_show_window = 1;
}

static void tray_clean_activate(void)
{
    take_clean_request = 1;
}

static void tray_quit_activate(void)
{
    take_quit_request = 1;
}

static int tray_load(void)
{
    if (tray_probe_result != -2) {
        return tray_probe_result;
    }
    int opened_any = 0;
    for (unsigned int index = 0;
         index < sizeof(tray_library_names) / sizeof(tray_library_names[0]); index++) {
        void *handle = dlopen(tray_library_names[index], RTLD_LAZY | RTLD_LOCAL);
        if (handle == NULL) {
            continue;
        }
        opened_any = 1;
        fn_app_indicator_new = NULL;
        fn_app_indicator_set_status = NULL;
        fn_app_indicator_set_menu = NULL;
        fn_app_indicator_set_title = NULL;
        fn_app_indicator_set_icon_full = NULL;
        fn_app_indicator_set_icon = NULL;
        /* ISO C forbids object-pointer-to-function-pointer conversion, so
         * every dlsym result goes through a union. */
        union {
            void *obj;
            MrAppIndicatorNew new_fn;
            MrAppIndicatorSetStatus status_fn;
            MrAppIndicatorSetMenu menu_fn;
            MrAppIndicatorSetTitle title_fn;
            MrAppIndicatorSetIconFull icon_full_fn;
            MrAppIndicatorSetIcon icon_fn;
        } resolved;
        resolved.obj = dlsym(handle, "app_indicator_new");
        fn_app_indicator_new = resolved.new_fn;
        resolved.obj = dlsym(handle, "app_indicator_set_status");
        fn_app_indicator_set_status = resolved.status_fn;
        resolved.obj = dlsym(handle, "app_indicator_set_menu");
        fn_app_indicator_set_menu = resolved.menu_fn;
        resolved.obj = dlsym(handle, "app_indicator_set_title");
        fn_app_indicator_set_title = resolved.title_fn;
        resolved.obj = dlsym(handle, "app_indicator_set_icon_full");
        fn_app_indicator_set_icon_full = resolved.icon_full_fn;
        if (fn_app_indicator_set_icon_full == NULL) {
            /* set_icon_full is the documented setter; very old layouts export
             * only the deprecated set_icon alias. Tier coloring needs one of
             * the two, so a layout with neither counts as unusable rather
             * than silently monochrome. */
            resolved.obj = dlsym(handle, "app_indicator_set_icon");
            fn_app_indicator_set_icon = resolved.icon_fn;
        }
        if (fn_app_indicator_new == NULL || fn_app_indicator_set_status == NULL ||
            fn_app_indicator_set_menu == NULL ||
            (fn_app_indicator_set_icon_full == NULL && fn_app_indicator_set_icon == NULL)) {
            /* Opened but unusable: try the next candidate, and if none
             * qualifies report -1 (dlsym error other than absence). */
            dlclose(handle);
            continue;
        }
        tray_library = handle;
        tray_probe_result = 1;
        break;
    }
    if (tray_probe_result != 1) {
        tray_library = NULL;
        tray_probe_result = opened_any ? -1 : 0;
    }
    return tray_probe_result;
}

/* Builds one status line from the current sample. percent_hundredths < 0
 * means "no sample yet"; psi_centi < 0 means PSI unknown. Kept as one pure
 * writer of tray_status_label so tests can read it back verbatim through
 * mr_tray_test_status_text(). */
static void tray_format_status(int64_t percent_hundredths, int64_t psi_centi, int zh)
{
    if (percent_hundredths < 0 && psi_centi < 0) {
        /* Nothing measured at all (the initial placeholder): the bare dash is
         * the whole row — no PSI suffix until a real sample arrives. Once
         * updates flow, psi_centi < 0 keeps rendering as "压力未知". */
        snprintf(tray_status_label, sizeof(tray_status_label), zh ? "内存 —" : "Memory —");
        return;
    }
    if (percent_hundredths < 0) {
        snprintf(tray_status_label, sizeof(tray_status_label), zh ? "内存 —" : "Memory —");
    } else {
        int pct = percent_hundredths > 10000 ? 10000
                : percent_hundredths < 0 ? 0 : (int)percent_hundredths;
        snprintf(tray_status_label, sizeof(tray_status_label),
                 zh ? "内存 %d.%d%%" : "Memory %d.%d%%", pct / 100, (pct % 100) / 10);
    }
    size_t used = strlen(tray_status_label);
    if (psi_centi < 0) {
        snprintf(tray_status_label + used, sizeof(tray_status_label) - used,
                 zh ? " · 压力未知" : " · PSI unknown");
        return;
    }
    int psi = (int)psi_centi;
    const char *word;
    if (psi < 100) {
        word = zh ? "平稳" : "ok";
    } else if (psi < 500) {
        word = zh ? "偏高" : "elevated";
    } else {
        word = zh ? "过高" : "high";
    }
    snprintf(tray_status_label + used, sizeof(tray_status_label) - used,
             zh ? " · 压力 %d.%d%% %s" : " · PSI %d.%d%% %s",
             psi / 100, (psi % 100) / 10, word);
}

static void tray_set_tier_icon(int tier)
{
    const char *name = tier_icon_names[tier];
    if (fn_app_indicator_set_icon_full != NULL) {
        fn_app_indicator_set_icon_full(tray_indicator, name, "Memory usage");
    } else {
        fn_app_indicator_set_icon(tray_indicator, name);
    }
}

int64_t mr_tray_probe(void)
{
    return tray_load();
}

int64_t mr_tray_start(const char *title, const char *icon_name, int64_t zh)
{
    if (tray_start_result != -2) {
        return tray_start_result;
    }
    if (tray_load() != 1) {
        tray_start_result = -1;
        return -1;
    }
    int is_zh = zh != 0;
    tray_menu_zh = is_zh;

    GtkMenu *menu = (GtkMenu *)gtk_menu_new();
    if (menu == NULL) {
        tray_start_result = -1;
        return -1;
    }

    tray_format_status(-1, -1, is_zh);
    tray_status_item = gtk_menu_item_new_with_label(tray_status_label);
    tray_show_item = gtk_menu_item_new_with_label(is_zh ? "显示主窗口" : "Show window");
    tray_clean_item = gtk_menu_item_new_with_label(is_zh ? "立即清理" : "Clean now");
    tray_quit_item = gtk_menu_item_new_with_label(is_zh ? "退出" : "Quit");
    if (tray_status_item == NULL || tray_show_item == NULL || tray_clean_item == NULL ||
        tray_quit_item == NULL) {
        tray_start_result = -1;
        return -1;
    }
    /* The status row is information, not an action: insensitive stops it
     * from stealing clicks while keeping the text readable. */
    gtk_widget_set_sensitive(tray_status_item, 0);
    gtk_menu_shell_append((GtkMenuShell *)menu, tray_status_item);
    gtk_menu_shell_append((GtkMenuShell *)menu, gtk_separator_menu_item_new());
    gtk_menu_shell_append((GtkMenuShell *)menu, tray_show_item);
    gtk_menu_shell_append((GtkMenuShell *)menu, tray_clean_item);
    gtk_menu_shell_append((GtkMenuShell *)menu, gtk_separator_menu_item_new());
    gtk_menu_shell_append((GtkMenuShell *)menu, tray_quit_item);
    gtk_widget_show(tray_status_item);
    gtk_widget_show(tray_show_item);
    gtk_widget_show(tray_clean_item);
    gtk_widget_show(tray_quit_item);
    g_signal_connect_data(tray_show_item, "activate", tray_show_activate, NULL, NULL, 0);
    g_signal_connect_data(tray_clean_item, "activate", tray_clean_activate, NULL, NULL, 0);
    g_signal_connect_data(tray_quit_item, "activate", tray_quit_activate, NULL, NULL, 0);

    tray_indicator = fn_app_indicator_new("memreduct-linux",
                                          icon_name != NULL ? icon_name : tier_icon_names[0],
                                          MR_APP_INDICATOR_CATEGORY_APPLICATION_STATUS);
    if (tray_indicator == NULL) {
        tray_start_result = -1;
        return -1;
    }
    fn_app_indicator_set_status(tray_indicator, MR_APP_INDICATOR_STATUS_ACTIVE);
    fn_app_indicator_set_menu(tray_indicator, menu);
    if (fn_app_indicator_set_title != NULL) {
        fn_app_indicator_set_title(tray_indicator, title != NULL ? title : "Mem Reduct Linux");
    }
    tray_current_tier = 0;
    tray_set_tier_icon(0);
    tray_start_result = 1;
    return 1;
}

int64_t mr_tray_start_default(int64_t zh)
{
    return mr_tray_start("Mem Reduct Linux", tier_icon_names[0], zh);
}

int64_t mr_tray_update(int64_t percent_hundredths, int64_t tier, int64_t psi_centi, int64_t zh)
{
    if (tray_start_result != 1 || tray_indicator == NULL) {
        return -1;
    }
    int is_zh = zh != 0;
    if (is_zh != tray_menu_zh) {
        /* Language switch: the tray outlives settings dialogs, so relabel
         * everything that carries text. */
        tray_menu_zh = is_zh;
        tray_format_status(percent_hundredths, psi_centi, is_zh);
        gtk_menu_item_set_label((GtkMenuItem *)tray_status_item, tray_status_label);
        gtk_menu_item_set_label((GtkMenuItem *)tray_show_item,
                                is_zh ? "显示主窗口" : "Show window");
        gtk_menu_item_set_label((GtkMenuItem *)tray_clean_item,
                                is_zh ? "立即清理" : "Clean now");
        gtk_menu_item_set_label((GtkMenuItem *)tray_quit_item, is_zh ? "退出" : "Quit");
    } else {
        tray_format_status(percent_hundredths, psi_centi, is_zh);
        gtk_menu_item_set_label((GtkMenuItem *)tray_status_item, tray_status_label);
    }
    int clamped_tier = tier < 0 ? 0 : tier > 2 ? 2 : (int)tier;
    if (clamped_tier != tray_current_tier) {
        tray_current_tier = clamped_tier;
        tray_set_tier_icon(clamped_tier);
    }
    return 1;
}

int64_t mr_tray_poll(void)
{
    if (take_show_window) {
        take_show_window = 0;
        return 1;
    }
    if (take_quit_request) {
        take_quit_request = 0;
        return 2;
    }
    if (take_clean_request) {
        take_clean_request = 0;
        return 3;
    }
    return 0;
}

#ifdef MR_TRAY_TESTING
/* Test-only hooks (tests/test_tray_bridge.py): they expose internal state
 * that production code reaches only through GTK signals and the indicator
 * library. Compiled only under -DMR_TRAY_TESTING; the production build
 * contains none of these symbols. */
int64_t mr_tray_test_activate_show(void)
{
    tray_show_activate();
    return 0;
}

int64_t mr_tray_test_activate_clean(void)
{
    tray_clean_activate();
    return 0;
}

int64_t mr_tray_test_activate_quit(void)
{
    tray_quit_activate();
    return 0;
}

const char *mr_tray_test_status_text(void)
{
    return tray_status_label;
}

/* Full lifecycle reset between test cases: closes the stub handle, clears
 * every cached result, flag and menu pointer so the next probe/start runs
 * from the same state a fresh process would have. */
void mr_tray_test_reset(void)
{
    if (tray_library != NULL) {
        dlclose(tray_library);
    }
    tray_library = NULL;
    tray_probe_result = -2;
    tray_start_result = -2;
    tray_indicator = NULL;
    tray_current_tier = 0;
    tray_menu_zh = -1;
    tray_status_label[0] = '\0';
    take_show_window = 0;
    take_clean_request = 0;
    take_quit_request = 0;
    fn_app_indicator_new = NULL;
    fn_app_indicator_set_status = NULL;
    fn_app_indicator_set_menu = NULL;
    fn_app_indicator_set_title = NULL;
    fn_app_indicator_set_icon_full = NULL;
    fn_app_indicator_set_icon = NULL;
    tray_status_item = NULL;
    tray_show_item = NULL;
    tray_clean_item = NULL;
    tray_quit_item = NULL;
}
#endif
