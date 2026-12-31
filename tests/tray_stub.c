/* Minimal libayatana-appindicator3 stub for tests/test_tray_bridge.py.
 *
 * The real library is only ever dlopened by tray_bridge.c; this stub is the
 * dlopen target under -DMR_TRAY_TESTING builds. It implements the five
 * app_indicator_* entry points tray_bridge.c resolves, records the last
 * icon name it was given, and exposes read-only getters the Python test
 * drives with ctypes. Not part of any production build. */
#include <stdio.h>
#include <string.h>

static char stub_last_icon[128];
static char stub_theme_path[512];
static int stub_status = -1;
static int stub_menu_set;
static int stub_title_set;
static int stub_new_calls;

void *app_indicator_new(const char *id, const char *icon_name, int category)
{
    (void)id;
    (void)category;
    stub_new_calls++;
    snprintf(stub_last_icon, sizeof(stub_last_icon), "%s",
             icon_name != NULL ? icon_name : "");
    /* Non-NULL fake handle; tray_bridge.c only forwards it back. */
    return (void *)&stub_new_calls;
}

void app_indicator_set_status(void *indicator, int status)
{
    (void)indicator;
    stub_status = status;
}

void app_indicator_set_menu(void *indicator, void *menu)
{
    (void)indicator;
    (void)menu;
    stub_menu_set = 1;
}

void app_indicator_set_title(void *indicator, const char *title)
{
    (void)indicator;
    (void)title;
    stub_title_set = 1;
}

void app_indicator_set_icon_full(void *indicator, const char *icon_name,
                                 const char *icon_desc)
{
    (void)indicator;
    (void)icon_desc;
    snprintf(stub_last_icon, sizeof(stub_last_icon), "%s",
             icon_name != NULL ? icon_name : "");
}

const char *tray_stub_last_icon(void)
{
    return stub_last_icon;
}

void app_indicator_set_icon_theme_path(void *indicator, const char *icon_theme_path)
{
    (void)indicator;
    snprintf(stub_theme_path, sizeof(stub_theme_path), "%s",
             icon_theme_path != NULL ? icon_theme_path : "");
}

const char *tray_stub_theme_path(void)
{
    return stub_theme_path;
}

int tray_stub_menu_set(void)
{
    return stub_menu_set;
}

int tray_stub_title_set(void)
{
    return stub_title_set;
}

int tray_stub_status(void)
{
    return stub_status;
}

int tray_stub_new_calls(void)
{
    return stub_new_calls;
}

/* Clears every recorded call so each unittest case starts from a blank
 * indicator, mirroring tray_gtk_stub_reset() on the GTK side. */
void tray_stub_reset(void)
{
    stub_last_icon[0] = '\0';
    stub_theme_path[0] = '\0';
    stub_status = -1;
    stub_menu_set = 0;
    stub_title_set = 0;
    stub_new_calls = 0;
}
