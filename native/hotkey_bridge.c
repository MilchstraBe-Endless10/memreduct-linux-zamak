/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Global clean hotkey bridge implementation (Issue #3).
 *
 * Portal flow:
 *   CreateSession(options) -> Request::Response -> session_handle
 *   BindShortcuts(session, shortcuts, "", options) -> Request::Response
 *   GlobalShortcuts::Activated(session, "clean-memory", ...) -> poll event
 *
 * The request object paths are predicted from the caller's unique bus name
 * and handle_token (xdg-desktop-portal >= 0.9) and the Response signal is
 * subscribed before the method call to avoid the race described by the
 * portal Request documentation. If a portal returns a different handle, the
 * subscription is moved to the returned path.
 *
 * Zero CI/test hooks in production: the test seam only adds the state reset
 * under MR_HOTKEY_TESTING. No environment variable changes behavior.
 */
#define _POSIX_C_SOURCE 200809L

#include "hotkey_bridge.h"

#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

/* Structural GIO/GLib declarations, same header-free ABI idiom as
 * tray_bridge.c: the Zamak build links GTK3/GIO but does not add pkg-config
 * include directories for every native unit, so no gio/gio.h here. */
typedef char gchar;
typedef void *gpointer;
typedef unsigned int guint;
typedef struct _GDBusConnection GDBusConnection;
typedef struct _GVariant GVariant;
typedef struct _GVariantType GVariantType;
typedef struct _GError GError;
typedef struct _GObject GObject;
typedef struct _GAsyncResult GAsyncResult;
typedef struct _GVariantIter GVariantIter;
struct _GVariantIter {
    uintptr_t x[16];
};
typedef struct _GVariantBuilder GVariantBuilder;
struct _GVariantBuilder {
    union {
        struct {
            size_t partial_magic;
            const GVariantType *type;
            uintptr_t y[14];
        } s;
        uintptr_t x[16];
    } u;
};

typedef void (*MrGAsyncReadyCallback)(GObject *source_object, GAsyncResult *res, void *user_data);
typedef void (*MrGDBusSignalCallback)(GDBusConnection *connection, const char *sender_name,
                                      const char *object_path, const char *interface_name,
                                      const char *signal_name, GVariant *parameters,
                                      void *user_data);

extern GDBusConnection *g_bus_get_sync(int bus_type, void *cancellable, GError **error);
extern GDBusConnection *g_dbus_connection_new_for_address_sync(const char *address, int flags, void *observer, void *cancellable, GError **error);
extern int g_dbus_connection_close_sync(GDBusConnection *connection, void *cancellable, GError **error);
extern const char *g_dbus_connection_get_unique_name(GDBusConnection *connection);
extern void g_object_unref(void *object);
extern void g_error_free(GError *error);
extern GVariant *g_dbus_connection_call_finish(GDBusConnection *connection, GAsyncResult *res, GError **error);
extern void g_dbus_connection_call(GDBusConnection *connection, const char *bus_name,
                                   const char *object_path, const char *interface_name,
                                   const char *method_name, GVariant *parameters,
                                   const GVariantType *reply_type, int flags, int timeout_msec,
                                   void *cancellable, MrGAsyncReadyCallback callback, void *user_data);
extern GVariant *g_dbus_connection_call_sync(GDBusConnection *connection, const char *bus_name,
                                             const char *object_path, const char *interface_name,
                                             const char *method_name, GVariant *parameters,
                                             const GVariantType *reply_type, int flags,
                                             int timeout_msec, void *cancellable, GError **error);
extern unsigned int g_dbus_connection_signal_subscribe(
    GDBusConnection *connection, const char *sender, const char *interface_name,
    const char *member, const char *object_path, const char *arg0, int flags,
    MrGDBusSignalCallback callback, void *user_data, void *destroy_data);
extern void g_dbus_connection_signal_unsubscribe(GDBusConnection *connection,
                                                 unsigned int subscription_id);
extern void g_variant_unref(GVariant *value);
extern GVariant *g_variant_get_child_value(GVariant *value, size_t index);
extern const char *g_variant_get_string(GVariant *value, size_t *length);
extern unsigned int g_variant_get_uint32(GVariant *value);
extern int g_variant_is_of_type(GVariant *value, const GVariantType *type);
extern GVariant *g_variant_lookup_value(GVariant *dictionary, const char *key,
                                        const GVariantType *expected_type);
extern size_t g_variant_iter_init(GVariantIter *iter, GVariant *value);
extern GVariant *g_variant_iter_next_value(GVariantIter *iter);
extern void g_variant_get(GVariant *value, const char *format_string, ...);
extern GVariant *g_variant_new(const char *format_string, ...);
extern GVariant *g_variant_new_string(const char *string);
extern void g_variant_builder_init(GVariantBuilder *builder, const GVariantType *type);
extern void g_variant_builder_add(GVariantBuilder *builder, const char *format_string, ...);
extern void g_variant_builder_add_value(GVariantBuilder *builder, GVariant *value);
extern GVariant *g_variant_builder_end(GVariantBuilder *builder);

#define MR_G_BUS_TYPE_SESSION 2
#define MR_VARIANT_TYPE(text) ((const GVariantType *)(text))
#define MR_UINT_TO_POINTER(value) ((void *)(uintptr_t)(value))
#define MR_POINTER_TO_UINT(pointer) ((unsigned int)(uintptr_t)(pointer))

#define PORTAL_BUS "org.freedesktop.portal.Desktop"
#define PORTAL_PATH "/org/freedesktop/portal/desktop"
#define PORTAL_IFACE "org.freedesktop.portal.GlobalShortcuts"
#define REQUEST_IFACE "org.freedesktop.portal.Request"
#define SESSION_IFACE "org.freedesktop.portal.Session"
#define SHORTCUT_ID "clean-memory"
#define EVENT_QUEUE_CAPACITY 16
#define PATH_CAPACITY 256
#define TOKEN_CAPACITY 128
#define TRIGGER_CAPACITY 96

static GDBusConnection *bus;
static int probe_cache = -2;
static int active;
static int desired_enabled;
static int status_code = MR_HOTKEY_STATUS_NONE;
static guint generation = 1;
static guint token_sequence;
static int bind_zh;

static int events[EVENT_QUEUE_CAPACITY];
static unsigned int event_head;
static unsigned int event_tail;

static char session_handle[PATH_CAPACITY];
static char pending_request_path[PATH_CAPACITY];
static char pending_request_kind; /* 'c' create, 'b' bind */
static guint pending_response_sub;
static guint activated_sub;
static char trigger_text[TRIGGER_CAPACITY] = MR_HOTKEY_DISPLAY_TRIGGER;

static void queue_event(int event)
{
    unsigned int next = (event_tail + 1U) % EVENT_QUEUE_CAPACITY;
    if (next == event_head) return;
    events[event_tail] = event;
    event_tail = next;
}

static void clear_trigger(void)
{
    snprintf(trigger_text, sizeof(trigger_text), "%s", MR_HOTKEY_DISPLAY_TRIGGER);
}

static int ensure_bus(void)
{
    if (bus != NULL) return 1;
    GError *error = NULL;
    const char *address = getenv("DBUS_SESSION_BUS_ADDRESS");
    if (address == NULL || address[0] == '\0') return 0;
    /* Same explicit session-bus connection as the tray host probe: it avoids
     * GIO's process-wide bus singleton and lets tests and a restarted session
     * bus get a fresh connection. Missing address is reported as unavailable,
     * matching the tray host probe contract. */
    bus = g_dbus_connection_new_for_address_sync(address, 9, NULL, NULL, &error);
    if (bus == NULL) {
        if (error != NULL) g_error_free(error);
        return 0;
    }
    return 1;
}

static void on_void_reply(GObject *source, GAsyncResult *result, gpointer user_data)
{
    (void)user_data;
    GError *error = NULL;
    GVariant *reply = g_dbus_connection_call_finish((GDBusConnection *)source, result, &error);
    if (reply != NULL) g_variant_unref(reply);
    if (error != NULL) g_error_free(error);
}

static void close_portal_object(const char *path, const char *interface_name, const char *method)
{
    if (bus == NULL || path == NULL || path[0] == '\0') return;
    g_dbus_connection_call(bus, PORTAL_BUS, path, interface_name, method,
                           NULL, NULL, 0, 1500, NULL,
                           on_void_reply, NULL);
}

static void unsubscribe_response(void)
{
    if (pending_response_sub != 0 && bus != NULL) {
        g_dbus_connection_signal_unsubscribe(bus, pending_response_sub);
    }
    pending_response_sub = 0;
    pending_request_kind = 0;
    pending_request_path[0] = '\0';
}

static void clear_activated_subscription(void)
{
    if (activated_sub != 0 && bus != NULL) {
        g_dbus_connection_signal_unsubscribe(bus, activated_sub);
    }
    activated_sub = 0;
}

static void close_session(void)
{
    if (session_handle[0] == '\0') return;
    close_portal_object(session_handle, SESSION_IFACE, "Close");
    session_handle[0] = '\0';
}

static void fail_operation(int code)
{
    unsubscribe_response();
    clear_activated_subscription();
    active = 0;
    desired_enabled = 0;
    status_code = code;
    close_session();
    queue_event(MR_HOTKEY_EVENT_FAILED);
}

static void request_path_for(const char *token, char *out, size_t capacity)
{
    char sender[128];
    size_t used = 0;
    const char *unique = bus != NULL ? g_dbus_connection_get_unique_name(bus) : NULL;
    if (unique != NULL) {
        for (const char *p = unique; *p != '\0' && used + 1U < sizeof(sender); p++) {
            if (*p == ':') continue;
            sender[used++] = *p == '.' ? '_' : *p;
        }
    }
    sender[used] = '\0';
    snprintf(out, capacity, "/org/freedesktop/portal/desktop/request/%s/%s", sender, token);
}

static void make_token(const char *prefix, char *out, size_t capacity)
{
    token_sequence++;
    snprintf(out, capacity, "memreduct_%s_%ld_%u", prefix, (long)getpid(), token_sequence);
}

static void on_response(GDBusConnection *connection, const gchar *sender_name,
                        const gchar *object_path, const gchar *interface_name,
                        const gchar *signal_name, GVariant *parameters, gpointer user_data);

static void subscribe_response_for(const char *path, char kind, guint request_generation)
{
    unsubscribe_response();
    pending_request_kind = kind;
    snprintf(pending_request_path, sizeof(pending_request_path), "%s", path);
    pending_response_sub = g_dbus_connection_signal_subscribe(
        bus, PORTAL_BUS, REQUEST_IFACE, "Response", path, NULL,
        0, on_response,
        MR_UINT_TO_POINTER(request_generation), NULL);
}

static void on_activated(GDBusConnection *connection, const gchar *sender_name,
                         const gchar *object_path, const gchar *interface_name,
                         const gchar *signal_name, GVariant *parameters, gpointer user_data)
{
    (void)connection;
    (void)sender_name;
    (void)object_path;
    (void)interface_name;
    (void)signal_name;
    (void)user_data;
    if (!active || session_handle[0] == '\0' || parameters == NULL) return;
    if (!g_variant_is_of_type(parameters, MR_VARIANT_TYPE("(osta{sv})"))) return;
    GVariant *session_value = g_variant_get_child_value(parameters, 0);
    GVariant *id_value = g_variant_get_child_value(parameters, 1);
    const char *session = g_variant_get_string(session_value, NULL);
    const char *id = g_variant_get_string(id_value, NULL);
    if (session != NULL && id != NULL &&
        strcmp(session, session_handle) == 0 && strcmp(id, SHORTCUT_ID) == 0) {
        queue_event(MR_HOTKEY_EVENT_ACTIVATED);
    }
    g_variant_unref(id_value);
    g_variant_unref(session_value);
}

static void subscribe_activated(void)
{
    clear_activated_subscription();
    activated_sub = g_dbus_connection_signal_subscribe(
        bus, PORTAL_BUS, PORTAL_IFACE, "Activated", NULL, NULL,
        0, on_activated, NULL, NULL);
}

static void on_create_reply(GObject *source, GAsyncResult *result, gpointer user_data)
{
    guint request_generation = MR_POINTER_TO_UINT(user_data);
    if (request_generation != generation) return;
    GError *error = NULL;
    GVariant *reply = g_dbus_connection_call_finish((GDBusConnection *)source, result, &error);
    if (reply == NULL) {
        if (error != NULL) g_error_free(error);
        fail_operation(MR_HOTKEY_STATUS_PORTAL_ERROR);
        return;
    }
    GVariant *handle_value = g_variant_get_child_value(reply, 0);
    const char *handle = g_variant_get_string(handle_value, NULL);
    if (handle != NULL && strcmp(handle, pending_request_path) != 0) {
        char actual[PATH_CAPACITY];
        snprintf(actual, sizeof(actual), "%s", handle);
        subscribe_response_for(actual, 'c', request_generation);
    }
    g_variant_unref(handle_value);
    g_variant_unref(reply);
}

static void on_bind_reply(GObject *source, GAsyncResult *result, gpointer user_data)
{
    guint request_generation = MR_POINTER_TO_UINT(user_data);
    if (request_generation != generation) return;
    GError *error = NULL;
    GVariant *reply = g_dbus_connection_call_finish((GDBusConnection *)source, result, &error);
    if (reply == NULL) {
        if (error != NULL) g_error_free(error);
        fail_operation(MR_HOTKEY_STATUS_PORTAL_ERROR);
        return;
    }
    GVariant *handle_value = g_variant_get_child_value(reply, 0);
    const char *handle = g_variant_get_string(handle_value, NULL);
    if (handle != NULL && strcmp(handle, pending_request_path) != 0) {
        char actual[PATH_CAPACITY];
        snprintf(actual, sizeof(actual), "%s", handle);
        subscribe_response_for(actual, 'b', request_generation);
    }
    g_variant_unref(handle_value);
    g_variant_unref(reply);
}

static int parse_bound_trigger(GVariant *results, char *out, size_t capacity)
{
    GVariant *shortcuts = g_variant_lookup_value(
        results, "shortcuts", MR_VARIANT_TYPE("a(sa{sv})"));
    if (shortcuts == NULL) return 0;
    int found = 0;
    GVariantIter iterator;
    g_variant_iter_init(&iterator, shortcuts);
    GVariant *entry;
    while ((entry = g_variant_iter_next_value(&iterator)) != NULL) {
        GVariant *id_value = g_variant_get_child_value(entry, 0);
        GVariant *properties = g_variant_get_child_value(entry, 1);
        const char *id = g_variant_get_string(id_value, NULL);
        if (id != NULL && strcmp(id, SHORTCUT_ID) == 0) {
            found = 1;
            GVariant *description = g_variant_lookup_value(
                properties, "trigger_description", MR_VARIANT_TYPE("s"));
            if (description != NULL) {
                const char *text = g_variant_get_string(description, NULL);
                if (text != NULL && text[0] != '\0') {
                    snprintf(out, capacity, "%s", text);
                }
                g_variant_unref(description);
            }
        }
        g_variant_unref(properties);
        g_variant_unref(id_value);
        g_variant_unref(entry);
    }
    g_variant_unref(shortcuts);
    return found;
}

static void start_bind(guint request_generation)
{
    char handle_token[TOKEN_CAPACITY];
    char path[PATH_CAPACITY];
    make_token("bind", handle_token, sizeof(handle_token));
    request_path_for(handle_token, path, sizeof(path));
    subscribe_response_for(path, 'b', request_generation);

    GVariantBuilder properties;
    g_variant_builder_init(&properties, MR_VARIANT_TYPE("a{sv}"));
    g_variant_builder_add(&properties, "{sv}", "description",
                          g_variant_new_string(bind_zh ? "清理内存" : "Clean memory"));
    g_variant_builder_add(&properties, "{sv}", "preferred_trigger",
                          g_variant_new_string(MR_HOTKEY_DEFAULT_TRIGGER));

    GVariantBuilder shortcuts;
    g_variant_builder_init(&shortcuts, MR_VARIANT_TYPE("a(sa{sv})"));
    g_variant_builder_add_value(
        &shortcuts,
        g_variant_new("(s@a{sv})", SHORTCUT_ID, g_variant_builder_end(&properties)));

    GVariantBuilder options;
    g_variant_builder_init(&options, MR_VARIANT_TYPE("a{sv}"));
    g_variant_builder_add(&options, "{sv}", "handle_token",
                          g_variant_new_string(handle_token));

    g_dbus_connection_call(
        bus, PORTAL_BUS, PORTAL_PATH, PORTAL_IFACE, "BindShortcuts",
        g_variant_new("(o@a(sa{sv})s@a{sv})", session_handle,
                      g_variant_builder_end(&shortcuts), "",
                      g_variant_builder_end(&options)),
        MR_VARIANT_TYPE("(o)"), 0, -1, NULL,
        on_bind_reply, MR_UINT_TO_POINTER(request_generation));
}

static void on_response(GDBusConnection *connection, const gchar *sender_name,
                        const gchar *object_path, const gchar *interface_name,
                        const gchar *signal_name, GVariant *parameters, gpointer user_data)
{
    (void)sender_name;
    (void)object_path;
    (void)interface_name;
    (void)signal_name;
    guint request_generation = MR_POINTER_TO_UINT(user_data);
    if (request_generation != generation || pending_request_kind == 0) return;
    char kind = pending_request_kind;
    guint subscription = pending_response_sub;
    pending_response_sub = 0;
    pending_request_kind = 0;
    pending_request_path[0] = '\0';
    if (subscription != 0 && connection != NULL) {
        g_dbus_connection_signal_unsubscribe(connection, subscription);
    }
    if (parameters == NULL || !g_variant_is_of_type(parameters, MR_VARIANT_TYPE("(ua{sv})"))) {
        fail_operation(MR_HOTKEY_STATUS_PORTAL_ERROR);
        return;
    }
    unsigned int response = 1;
    GVariant *results = NULL;
    g_variant_get(parameters, "(u@a{sv})", &response, &results);
    if (response != 0) {
        int code = response == 1 ? MR_HOTKEY_STATUS_CANCELLED : MR_HOTKEY_STATUS_PORTAL_ERROR;
        if (results != NULL) g_variant_unref(results);
        fail_operation(code);
        return;
    }
    if (kind == 'c') {
        GVariant *session_value = results != NULL
            ? g_variant_lookup_value(results, "session_handle", MR_VARIANT_TYPE("s"))
            : NULL;
        if (session_value == NULL) {
            if (results != NULL) g_variant_unref(results);
            fail_operation(MR_HOTKEY_STATUS_PORTAL_ERROR);
            return;
        }
        const char *handle = g_variant_get_string(session_value, NULL);
        if (handle == NULL || handle[0] == '\0') {
            g_variant_unref(session_value);
            g_variant_unref(results);
            fail_operation(MR_HOTKEY_STATUS_PORTAL_ERROR);
            return;
        }
        snprintf(session_handle, sizeof(session_handle), "%s", handle);
        g_variant_unref(session_value);
        g_variant_unref(results);
        start_bind(request_generation);
        return;
    }
    if (kind == 'b') {
        char bound_trigger[TRIGGER_CAPACITY];
        snprintf(bound_trigger, sizeof(bound_trigger), "%s", trigger_text);
        int found = results != NULL ? parse_bound_trigger(results, bound_trigger, sizeof(bound_trigger)) : 0;
        if (results != NULL) g_variant_unref(results);
        if (!found) {
            fail_operation(MR_HOTKEY_STATUS_UNBOUND);
            return;
        }
        snprintf(trigger_text, sizeof(trigger_text), "%s", bound_trigger);
        active = 1;
        desired_enabled = 1;
        status_code = MR_HOTKEY_STATUS_ACTIVE;
        subscribe_activated();
        queue_event(MR_HOTKEY_EVENT_BOUND);
        return;
    }
    if (results != NULL) g_variant_unref(results);
    fail_operation(MR_HOTKEY_STATUS_PORTAL_ERROR);
}

int64_t mr_hotkey_probe(void)
{
    if (probe_cache != -2) return probe_cache;
    probe_cache = 0;
    if (!ensure_bus()) return 0;
    GError *error = NULL;
    GVariant *reply = g_dbus_connection_call_sync(
        bus, PORTAL_BUS, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get",
        g_variant_new("(ss)", PORTAL_IFACE, "version"), MR_VARIANT_TYPE("(v)"),
        0, 2000, NULL, &error);
    if (reply == NULL) {
        if (error != NULL) g_error_free(error);
        return 0;
    }
    GVariant *version = NULL;
    g_variant_get(reply, "(v)", &version);
    if (version != NULL) {
        if (g_variant_is_of_type(version, MR_VARIANT_TYPE("u"))) {
            probe_cache = 1;
        }
        g_variant_unref(version);
    }
    g_variant_unref(reply);
    return probe_cache;
}

int64_t mr_hotkey_set_enabled(int64_t enabled, int64_t zh)
{
    if (enabled != 0 && enabled != 1) return -1;
    if (enabled == 0) {
        generation++;
        desired_enabled = 0;
        active = 0;
        if (pending_request_kind != 0 && pending_request_path[0] != '\0') {
            char request_path[PATH_CAPACITY];
            snprintf(request_path, sizeof(request_path), "%s", pending_request_path);
            unsubscribe_response();
            close_portal_object(request_path, REQUEST_IFACE, "Close");
        } else {
            unsubscribe_response();
        }
        clear_activated_subscription();
        close_session();
        status_code = MR_HOTKEY_STATUS_DISABLED;
        return 1;
    }
    if (active) {
        desired_enabled = 1;
        return 1;
    }
    if (desired_enabled && pending_request_kind != 0) return 1;
    if (mr_hotkey_probe() != 1 || !ensure_bus()) {
        active = 0;
        desired_enabled = 0;
        status_code = MR_HOTKEY_STATUS_UNAVAILABLE;
        return 0;
    }
    close_session();
    unsubscribe_response();
    clear_activated_subscription();
    generation++;
    desired_enabled = 1;
    active = 0;
    bind_zh = zh != 0;
    status_code = MR_HOTKEY_STATUS_NONE;
    clear_trigger();

    char handle_token[TOKEN_CAPACITY];
    char session_token[TOKEN_CAPACITY];
    char path[PATH_CAPACITY];
    make_token("create", handle_token, sizeof(handle_token));
    make_token("session", session_token, sizeof(session_token));
    request_path_for(handle_token, path, sizeof(path));
    subscribe_response_for(path, 'c', generation);

    GVariantBuilder options;
    g_variant_builder_init(&options, MR_VARIANT_TYPE("a{sv}"));
    g_variant_builder_add(&options, "{sv}", "handle_token",
                          g_variant_new_string(handle_token));
    g_variant_builder_add(&options, "{sv}", "session_handle_token",
                          g_variant_new_string(session_token));
    g_dbus_connection_call(
        bus, PORTAL_BUS, PORTAL_PATH, PORTAL_IFACE, "CreateSession",
        g_variant_new("(a{sv})", &options), MR_VARIANT_TYPE("(o)"),
        0, -1, NULL, on_create_reply,
        MR_UINT_TO_POINTER(generation));
    return 1;
}

int64_t mr_hotkey_poll(void)
{
    if (event_head == event_tail) return MR_HOTKEY_EVENT_NONE;
    int event = events[event_head];
    event_head = (event_head + 1U) % EVENT_QUEUE_CAPACITY;
    return event;
}

int64_t mr_hotkey_active(void)
{
    return active ? 1 : 0;
}

int64_t mr_hotkey_status(void)
{
    return status_code;
}

const char *mr_hotkey_trigger(void)
{
    return trigger_text;
}

#ifdef MR_HOTKEY_TESTING
void mr_hotkey_test_reset(void)
{
    generation++;
    unsubscribe_response();
    clear_activated_subscription();
    active = 0;
    desired_enabled = 0;
    status_code = MR_HOTKEY_STATUS_NONE;
    event_head = 0;
    event_tail = 0;
    session_handle[0] = '\0';
    pending_request_path[0] = '\0';
    pending_request_kind = 0;
    trigger_text[0] = '\0';
    clear_trigger();
    bind_zh = 0;
    probe_cache = -2;
    if (bus != NULL) {
        (void)g_dbus_connection_close_sync(bus, NULL, NULL);
        g_object_unref(bus);
        bus = NULL;
    }
}
#endif
