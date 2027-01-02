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
 *   flags from being cached across the FFI call. Show window, Clean now,
 *   Settings, Website, About and Quit each have their own flag and poll code.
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
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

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

/* GIO is already linked transitively by GTK3; declare the few D-Bus entry
 * points used for the read-only tray-host probe structurally, matching the
 * header-free bridge idiom above. */
typedef struct _GDBusConnection GDBusConnection;
typedef struct _GVariant GVariant;
extern GDBusConnection *g_dbus_connection_new_for_address_sync(
    const char *address,
    int flags,
    void *observer,
    void *cancellable,
    void **error);
extern int g_dbus_connection_close_sync(GDBusConnection *connection,
                                        void *cancellable,
                                        void **error);
extern GVariant *g_dbus_connection_call_sync(
    GDBusConnection *connection,
    const char *bus_name,
    const char *object_path,
    const char *interface_name,
    const char *method_name,
    GVariant *parameters,
    const void *reply_type,
    int flags,
    int timeout_msec,
    void *cancellable,
    void **error);
extern GVariant *g_variant_new(const char *format_string, ...);
extern GVariant *g_variant_get_child_value(GVariant *value, size_t index);
extern GVariant *g_variant_get_variant(GVariant *value);
extern int g_variant_get_boolean(GVariant *value);
extern void g_variant_unref(GVariant *value);
extern void g_object_unref(void *object);

/* libayatana-appindicator3 entry points, resolved with dlsym. */
typedef void *(*MrAppIndicatorNew)(const char *id, const char *icon_name, int category);
typedef void (*MrAppIndicatorSetStatus)(void *indicator, int status);
typedef void (*MrAppIndicatorSetMenu)(void *indicator, GtkMenu *menu);
typedef void (*MrAppIndicatorSetTitle)(void *indicator, const char *title);
typedef void (*MrAppIndicatorSetIconFull)(void *indicator, const char *icon_name,
                                          const char *icon_desc);
/* Deprecated two-argument alias kept for very old layouts. */
typedef void (*MrAppIndicatorSetIcon)(void *indicator, const char *icon_name);
/* Optional: adds a directory to the host's icon lookup path. The sparkline
 * icon is written there as a PNG and referenced by name. */
typedef void (*MrAppIndicatorSetIconThemePath)(void *indicator, const char *icon_theme_path);

/* Values mirror libappindicator's public enums (AppIndicatorCategory,
 * AppIndicatorStatus); the library is dlopened so the enums are not includeable. */
#define MR_APP_INDICATOR_CATEGORY_APPLICATION_STATUS 0
#define MR_APP_INDICATOR_STATUS_ACTIVE 1

/* G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT (1<<0) |
   G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION (1<<3). */
#define MR_GDBUS_CONNECTION_FLAGS_CLIENT_BUS 9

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
static volatile int take_settings_request;
static volatile int take_website_request;
static volatile int take_about_request;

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
static MrAppIndicatorSetIconThemePath fn_app_indicator_set_icon_theme_path; /* optional */

/* Live indicator handle and current tier for change detection. The icon
 * starts at the neutral tier-0 name; the first update sample corrects it. */
static void *tray_indicator;
static int tray_current_tier;

/* Menu widgets kept for mr_tray_update relabeling. */
static GtkWidget *tray_status_item;
static GtkWidget *tray_show_item;
static GtkWidget *tray_clean_item;
static GtkWidget *tray_settings_item;
static GtkWidget *tray_website_item;
static GtkWidget *tray_about_item;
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

/* R11: tray history sparkline. The Zamak ring (src/tray.zm) is the tested
 * data source; this mirror is fed by the same mr_tray_update call so the
 * drawn curve and the ring length can never disagree. The icon is a 32x32
 * RGBA PNG written into a private runtime directory and referenced through
 * app_indicator_set_icon_theme_path; when the library or directory is not
 * available the tier icon names stay in use. */
#define MR_TRAY_HISTORY_CAPACITY 60
#define MR_TRAY_SPARK_SIZE 32
#define MR_TRAY_SPARK_MARGIN 2

static int tray_history[MR_TRAY_HISTORY_CAPACITY];
static int tray_history_len;
static int tray_history_head;
static char tray_icon_dir[512];
static int tray_icon_dir_ready;
static int tray_icon_seq;
static char tray_icon_last_path[640];

static void tray_history_push(int value)
{
    if (tray_history_len < MR_TRAY_HISTORY_CAPACITY) {
        tray_history[tray_history_len++] = value;
    } else {
        tray_history[tray_history_head] = value;
    }
    tray_history_head = (tray_history_head + 1) % MR_TRAY_HISTORY_CAPACITY;
}

static int tray_history_at(int index)
{
    return tray_history[(tray_history_head + index) % tray_history_len];
}

static uint32_t png_crc_update(uint32_t crc, const unsigned char *data, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
        }
    }
    return crc;
}

static uint32_t png_adler32(const unsigned char *data, size_t len)
{
    uint32_t a = 1;
    uint32_t b = 0;
    for (size_t i = 0; i < len; i++) {
        a = (a + data[i]) % 65521u;
        b = (b + a) % 65521u;
    }
    return (b << 16) | a;
}

static int png_write_chunk(FILE *out, const char type[4], const unsigned char *data, uint32_t len)
{
    unsigned char header[8];
    header[0] = (unsigned char)(len >> 24);
    header[1] = (unsigned char)(len >> 16);
    header[2] = (unsigned char)(len >> 8);
    header[3] = (unsigned char)len;
    memcpy(header + 4, type, 4);
    if (fwrite(header, 1, 8, out) != 8) {
        return -1;
    }
    if (len > 0 && fwrite(data, 1, len, out) != len) {
        return -1;
    }
    uint32_t crc = png_crc_update(0xFFFFFFFFu, (const unsigned char *)type, 4);
    if (len > 0) {
        crc = png_crc_update(crc, data, len);
    }
    crc ^= 0xFFFFFFFFu;
    unsigned char trailer[4] = {
        (unsigned char)(crc >> 24), (unsigned char)(crc >> 16),
        (unsigned char)(crc >> 8), (unsigned char)crc,
    };
    return fwrite(trailer, 1, 4, out) == 4 ? 0 : -1;
}

/* Minimal PNG writer: 8-bit RGBA, filter 0, one stored deflate block. The
 * image is 32x32, so the raw scanlines fit one block and no zlib link is
 * needed (the bridge keeps its no-extra-link-dependency shape). */
static int tray_write_sparkline_png(const char *path, const unsigned char *rgba)
{
    FILE *out = fopen(path, "wb");
    if (out == NULL) {
        return -1;
    }
    static const unsigned char signature[8] = { 0x89, 'P', 'N', 'G', 0x0d, 0x0a, 0x1a, 0x0a };
    int ok = fwrite(signature, 1, 8, out) == 8 ? 0 : -1;
    unsigned char ihdr[13] = {
        0, 0, 0, MR_TRAY_SPARK_SIZE,
        0, 0, 0, MR_TRAY_SPARK_SIZE,
        8, 6, 0, 0, 0,
    };
    if (ok == 0) {
        ok = png_write_chunk(out, "IHDR", ihdr, 13);
    }
    unsigned char raw[MR_TRAY_SPARK_SIZE * (1 + MR_TRAY_SPARK_SIZE * 4)];
    size_t raw_len = 0;
    for (int y = 0; y < MR_TRAY_SPARK_SIZE; y++) {
        raw[raw_len++] = 0;
        memcpy(raw + raw_len, rgba + (size_t)y * MR_TRAY_SPARK_SIZE * 4u,
               MR_TRAY_SPARK_SIZE * 4u);
        raw_len += MR_TRAY_SPARK_SIZE * 4u;
    }
    unsigned char idat[2 + 5 + sizeof(raw) + 4];
    size_t idat_len = 0;
    idat[idat_len++] = 0x78;
    idat[idat_len++] = 0x01;
    idat[idat_len++] = 0x01; /* BFINAL=1, BTYPE=00 (stored) */
    idat[idat_len++] = (unsigned char)(raw_len & 0xffu);
    idat[idat_len++] = (unsigned char)((raw_len >> 8) & 0xffu);
    idat[idat_len++] = (unsigned char)(~raw_len & 0xffu);
    idat[idat_len++] = (unsigned char)((~raw_len >> 8) & 0xffu);
    memcpy(idat + idat_len, raw, raw_len);
    idat_len += raw_len;
    uint32_t adler = png_adler32(raw, raw_len);
    idat[idat_len++] = (unsigned char)(adler >> 24);
    idat[idat_len++] = (unsigned char)(adler >> 16);
    idat[idat_len++] = (unsigned char)(adler >> 8);
    idat[idat_len++] = (unsigned char)adler;
    if (ok == 0) {
        ok = png_write_chunk(out, "IDAT", idat, (uint32_t)idat_len);
    }
    if (ok == 0) {
        ok = png_write_chunk(out, "IEND", NULL, 0);
    }
    if (fclose(out) != 0) {
        ok = -1;
    }
    if (ok != 0) {
        remove(path);
    }
    return ok;
}

static void spark_plot(unsigned char *rgba, int x, int y, const unsigned char color[4])
{
    if (x < 0 || x >= MR_TRAY_SPARK_SIZE || y < 0 || y >= MR_TRAY_SPARK_SIZE) {
        return;
    }
    unsigned char *pixel = rgba + ((size_t)y * MR_TRAY_SPARK_SIZE + (size_t)x) * 4u;
    pixel[0] = color[0];
    pixel[1] = color[1];
    pixel[2] = color[2];
    pixel[3] = color[3];
}

static void spark_line(unsigned char *rgba, int x0, int y0, int x1, int y1,
                       const unsigned char color[4])
{
    if (x1 < x0) {
        int swap = x0;
        x0 = x1;
        x1 = swap;
        swap = y0;
        y0 = y1;
        y1 = swap;
    }
    int dx = x1 - x0;
    if (dx == 0) {
        int lo = y0 < y1 ? y0 : y1;
        int hi = y0 < y1 ? y1 : y0;
        for (int y = lo; y <= hi; y++) {
            spark_plot(rgba, x0, y, color);
            spark_plot(rgba, x0, y + 1, color);
        }
        return;
    }
    for (int x = x0; x <= x1; x++) {
        int y = y0 + ((y1 - y0) * (x - x0)) / dx;
        spark_plot(rgba, x, y, color);
        spark_plot(rgba, x, y + 1, color);
    }
}

/* Draws the 60-slot history across the icon width: sample 0 (oldest) at the
 * left, the newest sample at its fixed slot, so the curve grows left to right
 * until the three-minute window is full. The line uses the same tier colour
 * as the icon tier (green < 70 %, orange 70-89.99 %, red >= 90 %). */
static void tray_build_sparkline(unsigned char *rgba, const int *samples, int count, int tier)
{
    memset(rgba, 0, MR_TRAY_SPARK_SIZE * MR_TRAY_SPARK_SIZE * 4u);
    static const unsigned char tier_colors[3][4] = {
        { 0x3f, 0xb9, 0x50, 0xff },
        { 0xff, 0x98, 0x00, 0xff },
        { 0xf4, 0x43, 0x36, 0xff },
    };
    const unsigned char *color = tier_colors[tier < 0 ? 0 : tier > 2 ? 2 : tier];
    if (count <= 0) {
        return;
    }
    const int plot_left = MR_TRAY_SPARK_MARGIN;
    const int plot_right = MR_TRAY_SPARK_SIZE - 1 - MR_TRAY_SPARK_MARGIN;
    const int plot_top = MR_TRAY_SPARK_MARGIN;
    const int plot_bottom = MR_TRAY_SPARK_SIZE - 1 - MR_TRAY_SPARK_MARGIN;
    const int plot_width = plot_right - plot_left;
    const int plot_height = plot_bottom - plot_top;
    int prev_x = plot_left;
    int prev_y = plot_bottom;
    for (int i = 0; i < count; i++) {
        int value = samples[i];
        if (value < 0) {
            value = 0;
        }
        if (value > 10000) {
            value = 10000;
        }
        int x = plot_left + (i * plot_width) / (MR_TRAY_HISTORY_CAPACITY - 1);
        int y = plot_bottom - (value * plot_height) / 10000;
        if (i > 0) {
            spark_line(rgba, prev_x, prev_y, x, y, color);
        }
        prev_x = x;
        prev_y = y;
    }
    spark_plot(rgba, prev_x, prev_y, color);
    spark_plot(rgba, prev_x + 1, prev_y, color);
    spark_plot(rgba, prev_x, prev_y + 1, color);
    spark_plot(rgba, prev_x + 1, prev_y + 1, color);
}

static void tray_prepare_icon_dir(void)
{
    if (tray_icon_dir_ready) {
        return;
    }
    tray_icon_dir_ready = 1;
    tray_icon_dir[0] = '\0';
    if (fn_app_indicator_set_icon_theme_path == NULL || tray_indicator == NULL) {
        return;
    }
    const char *runtime = getenv("XDG_RUNTIME_DIR");
    int written;
    if (runtime != NULL && runtime[0] != '\0') {
        written = snprintf(tray_icon_dir, sizeof(tray_icon_dir),
                           "%s/memreduct-zamak-tray", runtime);
    } else {
        written = snprintf(tray_icon_dir, sizeof(tray_icon_dir),
                           "/tmp/memreduct-zamak-tray-%u", (unsigned int)getuid());
    }
    if (written <= 0 || (size_t)written >= sizeof(tray_icon_dir)) {
        tray_icon_dir[0] = '\0';
        return;
    }
    if (mkdir(tray_icon_dir, 0700) != 0 && errno != EEXIST) {
        tray_icon_dir[0] = '\0';
        return;
    }
    struct stat info;
    if (stat(tray_icon_dir, &info) != 0 || !S_ISDIR(info.st_mode)) {
        tray_icon_dir[0] = '\0';
        return;
    }
    fn_app_indicator_set_icon_theme_path(tray_indicator, tray_icon_dir);
}

static int tray_sparkline_available(void)
{
    return tray_icon_dir[0] != '\0' && fn_app_indicator_set_icon_theme_path != NULL &&
           tray_indicator != NULL;
}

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

static void tray_settings_activate(void)
{
    take_settings_request = 1;
}

static void tray_website_activate(void)
{
    take_website_request = 1;
}

static void tray_about_activate(void)
{
    take_about_request = 1;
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
        fn_app_indicator_set_icon_theme_path = NULL;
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
            MrAppIndicatorSetIconThemePath icon_theme_path_fn;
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
        resolved.obj = dlsym(handle, "app_indicator_set_icon_theme_path");
        fn_app_indicator_set_icon_theme_path = resolved.icon_theme_path_fn;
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
    tray_settings_item = gtk_menu_item_new_with_label(is_zh ? "设置..." : "Settings...");
    tray_website_item = gtk_menu_item_new_with_label(is_zh ? "项目网站" : "Website");
    tray_about_item = gtk_menu_item_new_with_label(is_zh ? "关于" : "About");
    tray_quit_item = gtk_menu_item_new_with_label(is_zh ? "退出" : "Quit");
    if (tray_status_item == NULL || tray_show_item == NULL || tray_clean_item == NULL ||
        tray_settings_item == NULL || tray_website_item == NULL ||
        tray_about_item == NULL || tray_quit_item == NULL) {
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
    gtk_menu_shell_append((GtkMenuShell *)menu, tray_settings_item);
    gtk_menu_shell_append((GtkMenuShell *)menu, tray_website_item);
    gtk_menu_shell_append((GtkMenuShell *)menu, tray_about_item);
    gtk_menu_shell_append((GtkMenuShell *)menu, gtk_separator_menu_item_new());
    gtk_menu_shell_append((GtkMenuShell *)menu, tray_quit_item);
    gtk_widget_show(tray_status_item);
    gtk_widget_show(tray_show_item);
    gtk_widget_show(tray_clean_item);
    gtk_widget_show(tray_settings_item);
    gtk_widget_show(tray_website_item);
    gtk_widget_show(tray_about_item);
    gtk_widget_show(tray_quit_item);
    g_signal_connect_data(tray_show_item, "activate", tray_show_activate, NULL, NULL, 0);
    g_signal_connect_data(tray_clean_item, "activate", tray_clean_activate, NULL, NULL, 0);
    g_signal_connect_data(tray_settings_item, "activate", tray_settings_activate, NULL, NULL, 0);
    g_signal_connect_data(tray_website_item, "activate", tray_website_activate, NULL, NULL, 0);
    g_signal_connect_data(tray_about_item, "activate", tray_about_activate, NULL, NULL, 0);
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
    tray_prepare_icon_dir();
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
        gtk_menu_item_set_label((GtkMenuItem *)tray_settings_item,
                                is_zh ? "设置..." : "Settings...");
        gtk_menu_item_set_label((GtkMenuItem *)tray_website_item,
                                is_zh ? "项目网站" : "Website");
        gtk_menu_item_set_label((GtkMenuItem *)tray_about_item,
                                is_zh ? "关于" : "About");
        gtk_menu_item_set_label((GtkMenuItem *)tray_quit_item, is_zh ? "退出" : "Quit");
    } else {
        tray_format_status(percent_hundredths, psi_centi, is_zh);
        gtk_menu_item_set_label((GtkMenuItem *)tray_status_item, tray_status_label);
    }
    int clamped_tier = tier < 0 ? 0 : tier > 2 ? 2 : (int)tier;
    int clamped_percent = percent_hundredths < 0 ? 0
                        : percent_hundredths > 10000 ? 10000 : (int)percent_hundredths;
    tray_history_push(clamped_percent);
    int sparkline_drawn = 0;
    if (tray_sparkline_available()) {
        int ordered[MR_TRAY_HISTORY_CAPACITY];
        for (int i = 0; i < tray_history_len; i++) {
            ordered[i] = tray_history_at(i);
        }
        unsigned char rgba[MR_TRAY_SPARK_SIZE * MR_TRAY_SPARK_SIZE * 4];
        tray_build_sparkline(rgba, ordered, tray_history_len, clamped_tier);
        tray_icon_seq++;
        char name[96];
        snprintf(name, sizeof(name), "memreduct-spark-t%d-%d", clamped_tier, tray_icon_seq);
        char path[640];
        int written = snprintf(path, sizeof(path), "%s/%s.png", tray_icon_dir, name);
        if (written > 0 && (size_t)written < sizeof(path) &&
            tray_write_sparkline_png(path, rgba) == 0) {
            if (fn_app_indicator_set_icon_full != NULL) {
                fn_app_indicator_set_icon_full(tray_indicator, name, "Memory usage");
            } else {
                fn_app_indicator_set_icon(tray_indicator, name);
            }
            if (tray_icon_last_path[0] != '\0') {
                remove(tray_icon_last_path);
            }
            snprintf(tray_icon_last_path, sizeof(tray_icon_last_path), "%s", path);
            tray_current_tier = clamped_tier;
            sparkline_drawn = 1;
        }
    }
    if (!sparkline_drawn && clamped_tier != tray_current_tier) {
        tray_current_tier = clamped_tier;
        tray_set_tier_icon(clamped_tier);
    }
    return 1;
}

/* Read-only tray-host probe for Start minimized. libappindicator can be
 * loaded and create an indicator even when no StatusNotifier host is
 * registered; hiding the only window in that state would leave the app with
 * no way back. Query the session bus for the watcher's host property before
 * allowing the startup hide. No DBus address or a failed query answers 0, so
 * the caller keeps the main window visible. */
static int tray_watcher_host_registered(GDBusConnection *connection,
                                        const char *service,
                                        const char *interface_name)
{
    GVariant *parameters = g_variant_new("(ss)", interface_name,
                                         "IsStatusNotifierHostRegistered");
    if (parameters == NULL) {
        return 0;
    }
    GVariant *result = g_dbus_connection_call_sync(
        connection,
        service,
        "/StatusNotifierWatcher",
        "org.freedesktop.DBus.Properties",
        "Get",
        parameters,
        NULL,
        0,
        500,
        NULL,
        NULL);
    if (result == NULL) {
        return 0;
    }
    int registered = 0;
    GVariant *boxed = g_variant_get_child_value(result, 0);
    if (boxed != NULL) {
        GVariant *value = g_variant_get_variant(boxed);
        if (value != NULL) {
            registered = g_variant_get_boolean(value) != 0;
            g_variant_unref(value);
        }
        g_variant_unref(boxed);
    }
    g_variant_unref(result);
    return registered;
}

int64_t mr_tray_host_available(void)
{
    const char *address = getenv("DBUS_SESSION_BUS_ADDRESS");
    if (address == NULL || address[0] == '\0') {
        return 0;
    }
    GDBusConnection *connection = g_dbus_connection_new_for_address_sync(
        address, MR_GDBUS_CONNECTION_FLAGS_CLIENT_BUS, NULL, NULL, NULL);
    if (connection == NULL) {
        return 0;
    }
    int available = tray_watcher_host_registered(
        connection, "org.kde.StatusNotifierWatcher", "org.kde.StatusNotifierWatcher");
    if (available == 0) {
        available = tray_watcher_host_registered(
            connection, "org.freedesktop.StatusNotifierWatcher",
            "org.freedesktop.StatusNotifierWatcher");
    }
    (void)g_dbus_connection_close_sync(connection, NULL, NULL);
    g_object_unref(connection);
    return available ? 1 : 0;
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
    if (take_settings_request) {
        take_settings_request = 0;
        return 4;
    }
    if (take_website_request) {
        take_website_request = 0;
        return 5;
    }
    if (take_about_request) {
        take_about_request = 0;
        return 6;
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

int64_t mr_tray_test_activate_settings(void)
{
    tray_settings_activate();
    return 0;
}

int64_t mr_tray_test_activate_website(void)
{
    tray_website_activate();
    return 0;
}

int64_t mr_tray_test_activate_about(void)
{
    tray_about_activate();
    return 0;
}

const char *mr_tray_test_status_text(void)
{
    return tray_status_label;
}

int64_t mr_tray_test_history_len(void)
{
    return tray_history_len;
}

int64_t mr_tray_test_history_at(int64_t index)
{
    if (index < 0 || index >= tray_history_len) {
        return -1;
    }
    return tray_history_at((int)index);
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
    take_settings_request = 0;
    take_website_request = 0;
    take_about_request = 0;
    fn_app_indicator_new = NULL;
    fn_app_indicator_set_status = NULL;
    fn_app_indicator_set_menu = NULL;
    fn_app_indicator_set_title = NULL;
    fn_app_indicator_set_icon_full = NULL;
    fn_app_indicator_set_icon = NULL;
    fn_app_indicator_set_icon_theme_path = NULL;
    tray_status_item = NULL;
    tray_show_item = NULL;
    tray_clean_item = NULL;
    tray_settings_item = NULL;
    tray_website_item = NULL;
    tray_about_item = NULL;
    tray_quit_item = NULL;
    tray_history_len = 0;
    tray_history_head = 0;
    tray_icon_dir[0] = '\0';
    tray_icon_dir_ready = 0;
    tray_icon_seq = 0;
    tray_icon_last_path[0] = '\0';
}
#endif
