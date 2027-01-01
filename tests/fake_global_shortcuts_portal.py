# SPDX-License-Identifier: GPL-3.0-or-later
"""Private-bus fake of org.freedesktop.portal.Desktop GlobalShortcuts.

Used by tests/test_global_hotkey.py to drive native/hotkey_bridge.c without a
real desktop portal. FAKE_PORTAL_MODE selects success, cancel, unbound or
error behavior. The org.memreduct.TestPortal.Trigger method emits the portal
Activated signal for every created session.
"""

import os
import sys

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()
mode = os.environ.get("FAKE_PORTAL_MODE", "success")
bus_name = dbus.service.BusName(
    "org.freedesktop.portal.Desktop", bus,
    allow_replacement=True, replace_existing=True)


def sender_part(sender):
    return sender.lstrip(":").replace(".", "_")


def request_path(sender, token):
    return "/org/freedesktop/portal/desktop/request/{}/{}".format(
        sender_part(sender), token)


class Request(dbus.service.Object):
    @dbus.service.signal("org.freedesktop.portal.Request", signature="ua{sv}")
    def Response(self, response, results):
        pass


sessions = {}


class Session(dbus.service.Object):
    def __init__(self, path):
        super().__init__(bus, path)
        self.path = path

    @dbus.service.method("org.freedesktop.portal.Session",
                         in_signature="", out_signature="")
    def Close(self):
        sessions.pop(self.path, None)
        self.remove_from_connection()

    @dbus.service.signal("org.freedesktop.portal.GlobalShortcuts",
                         signature="osta{sv}")
    def Activated(self, session_handle, shortcut_id, timestamp, options):
        pass


class Control(dbus.service.Object):
    @dbus.service.method("org.memreduct.TestPortal",
                         in_signature="s", out_signature="")
    def Trigger(self, shortcut_id):
        for path, session in list(sessions.items()):
            session.Activated(
                path, str(shortcut_id), dbus.UInt64(1),
                dbus.Dictionary({}, signature="sv"))


class Portal(dbus.service.Object):
    @dbus.service.method("org.freedesktop.DBus.Properties",
                         in_signature="ss", out_signature="v")
    def Get(self, interface, prop):
        if (interface == "org.freedesktop.portal.GlobalShortcuts" and
                prop == "version"):
            return dbus.UInt32(1)
        raise dbus.exceptions.DBusException("unknown property")

    @dbus.service.method("org.freedesktop.portal.GlobalShortcuts",
                         in_signature="a{sv}", out_signature="o",
                         sender_keyword="sender")
    def CreateSession(self, options, sender=None):
        if mode == "error":
            raise dbus.exceptions.DBusException(
                "org.freedesktop.DBus.Error.Failed", "injected create error")
        token = str(options.get("handle_token", "token"))
        session_token = str(options.get("session_handle_token", "session"))
        path = request_path(sender, token)
        request = Request(bus, path)
        session_path = "/org/freedesktop/portal/desktop/session/{}/{}".format(
            sender_part(sender), session_token)
        sessions[session_path] = Session(session_path)
        results = dbus.Dictionary({
            "session_handle": dbus.String(session_path, variant_level=1),
        }, signature="sv")
        GLib.idle_add(
            lambda: (request.Response(dbus.UInt32(0), results), False)[1])
        return dbus.ObjectPath(path)

    @dbus.service.method("org.freedesktop.portal.GlobalShortcuts",
                         in_signature="oa(sa{sv})sa{sv}", out_signature="o",
                         sender_keyword="sender")
    def BindShortcuts(self, session_handle, shortcuts, parent_window,
                      options, sender=None):
        if mode == "error":
            raise dbus.exceptions.DBusException(
                "org.freedesktop.DBus.Error.Failed", "injected bind error")
        token = str(options.get("handle_token", "bind"))
        path = request_path(sender, token)
        request = Request(bus, path)
        if mode == "cancel":
            results = dbus.Dictionary({}, signature="sv")
            GLib.idle_add(
                lambda: (request.Response(dbus.UInt32(1), results), False)[1])
        elif mode == "unbound":
            results = dbus.Dictionary({
                "shortcuts": dbus.Array([], signature="(sa{sv})",
                                        variant_level=1),
            }, signature="sv")
            GLib.idle_add(
                lambda: (request.Response(dbus.UInt32(0), results), False)[1])
        else:
            properties = dbus.Dictionary({
                "description": dbus.String("Clean memory", variant_level=1),
                "trigger_description": dbus.String("Ctrl+F1",
                                                   variant_level=1),
            }, signature="sv")
            item = dbus.Struct((dbus.String("clean-memory"), properties),
                               signature=None)
            shortcuts_array = dbus.Array([item], signature="(sa{sv})",
                                         variant_level=1)
            results = dbus.Dictionary({
                "shortcuts": shortcuts_array,
            }, signature="sv")
            GLib.idle_add(
                lambda: (request.Response(dbus.UInt32(0), results), False)[1])
        return dbus.ObjectPath(path)


portal = Portal(bus, "/org/freedesktop/portal/desktop")
Control(bus, "/org/memreduct/TestPortal")
print("READY", flush=True)
GLib.MainLoop().run()
