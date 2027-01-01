/* Minimal GTK3 menu stub for tests/test_tray_bridge.py.
 *
 * tray_bridge.c declares the GTK3 menu entry points as extern prototypes and
 * the zamak production build resolves them from the real GTK link. Test
 * builds resolve them from this stub instead, so the bridge logic runs
 * hermetically with no display. The stub records what was appended,
 * labeled, sensitized and connected, and exposes read-only getters the
 * Python test drives with ctypes. Not part of any production build. */
#include <stddef.h>
#include <stdio.h>
#include <string.h>

#define MR_GTK_STUB_MAX 64

typedef struct _GtkMenuShell GtkMenuShell;
typedef struct _GtkMenuItem GtkMenuItem;

static void *stub_widget[MR_GTK_STUB_MAX];
static char stub_label[MR_GTK_STUB_MAX][160];
static int stub_sensitive[MR_GTK_STUB_MAX];
static int stub_is_separator[MR_GTK_STUB_MAX];
static int stub_count;
/* Append order into the one menu shell (indices into the arrays above). */
static int stub_append_order[MR_GTK_STUB_MAX];
static int stub_append_count;

static struct {
    void *instance;
    char signal[64];
    unsigned long handler;
} stub_connect[MR_GTK_STUB_MAX];
static int stub_connect_count;

static int stub_slot(void *widget)
{
    for (int i = 0; i < stub_count; i++) {
        if (stub_widget[i] == widget) {
            return i;
        }
    }
    return -1;
}

static void *stub_new_item(const char *label, int separator)
{
    if (stub_count >= MR_GTK_STUB_MAX) {
        return NULL;
    }
    int i = stub_count++;
    stub_widget[i] = (void *)(long)(i + 1);
    snprintf(stub_label[i], sizeof(stub_label[i]), "%s", label != NULL ? label : "");
    stub_sensitive[i] = 1;
    stub_is_separator[i] = separator;
    return stub_widget[i];
}

void *gtk_menu_new(void)
{
    return (void *)(long)0x5EED;
}

void *gtk_menu_item_new_with_label(const char *label)
{
    return stub_new_item(label, 0);
}

void *gtk_separator_menu_item_new(void)
{
    return stub_new_item("", 1);
}

void gtk_menu_shell_append(GtkMenuShell *menu_shell, void *child)
{
    (void)menu_shell;
    int slot = stub_slot(child);
    if (slot >= 0 && stub_append_count < MR_GTK_STUB_MAX) {
        stub_append_order[stub_append_count++] = slot;
    }
}

void gtk_widget_show(void *widget)
{
    (void)widget;
}

void gtk_widget_set_sensitive(void *widget, int sensitive)
{
    int slot = stub_slot(widget);
    if (slot >= 0) {
        stub_sensitive[slot] = sensitive;
    }
}

void gtk_menu_item_set_label(GtkMenuItem *menu_item, const char *label)
{
    int slot = stub_slot(menu_item);
    if (slot >= 0) {
        snprintf(stub_label[slot], sizeof(stub_label[slot]), "%s", label != NULL ? label : "");
    }
}

__attribute__((visibility("hidden")))
unsigned long g_signal_connect_data(void *instance, const char *detailed_signal,
                                    void (*handler)(void), void *data,
                                    void *destroy_data, int connect_flags)
{
    (void)data;
    (void)destroy_data;
    (void)connect_flags;
    if (stub_connect_count >= MR_GTK_STUB_MAX) {
        return 0;
    }
    stub_connect[stub_connect_count].instance = instance;
    snprintf(stub_connect[stub_connect_count].signal,
             sizeof(stub_connect[stub_connect_count].signal), "%s",
             detailed_signal != NULL ? detailed_signal : "");
    stub_connect[stub_connect_count].handler = (unsigned long)handler;
    return (unsigned long)++stub_connect_count;
}

/* ---- ctypes getters ---- */

int tray_gtk_menu_child_count(void)
{
    return stub_append_count;
}

const char *tray_gtk_child_label(int index)
{
    if (index < 0 || index >= stub_append_count) {
        return "";
    }
    return stub_label[stub_append_order[index]];
}

int tray_gtk_child_is_separator(int index)
{
    if (index < 0 || index >= stub_append_count) {
        return -1;
    }
    return stub_is_separator[stub_append_order[index]];
}

int tray_gtk_child_sensitive(int index)
{
    if (index < 0 || index >= stub_append_count) {
        return -1;
    }
    return stub_sensitive[stub_append_order[index]];
}

int tray_gtk_connect_count(void)
{
    return stub_connect_count;
}

const char *tray_gtk_connect_signal(int index)
{
    if (index < 0 || index >= stub_connect_count) {
        return "";
    }
    return stub_connect[index].signal;
}

/* Appended-menu position of the widget a connect was registered on, -1 when
 * the connected widget is not an appended menu child. */
int tray_gtk_connect_child_index(int index)
{
    if (index < 0 || index >= stub_connect_count) {
        return -1;
    }
    int slot = stub_slot(stub_connect[index].instance);
    if (slot < 0) {
        return -1;
    }
    for (int i = 0; i < stub_append_count; i++) {
        if (stub_append_order[i] == slot) {
            return i;
        }
    }
    return -1;
}

void tray_gtk_stub_reset(void)
{
    stub_count = 0;
    stub_append_count = 0;
    stub_connect_count = 0;
    memset(stub_widget, 0, sizeof(stub_widget));
    memset(stub_append_order, 0, sizeof(stub_append_order));
    memset(stub_connect, 0, sizeof(stub_connect));
}
