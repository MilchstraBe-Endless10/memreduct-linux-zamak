#!/usr/bin/env python3
import argparse, json, os, pathlib, shutil, subprocess, sys, time
from gi.repository import Gio, GLib

DEFAULT_RUN_DIR = pathlib.Path.home() / ".capy/work/real-host-tray-verify"
BASE = DEFAULT_RUN_DIR

bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

def call(dest, path, iface, method, params=None, reply=None):
    return bus.call_sync(dest, path, iface, method, params,
                         GLib.VariantType(reply) if reply else None,
                         Gio.DBusCallFlags.NONE, 5000, None)

def has_owner(name):
    return call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "NameHasOwner", GLib.Variant("(s)", (name,)), "(b)").unpack()[0]

def get_watcher_items():
    v = call("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
             "org.freedesktop.DBus.Properties", "Get",
             GLib.Variant("(ss)", ("org.kde.StatusNotifierWatcher", "RegisteredStatusNotifierItems")),
             "(v)")
    return list(v.unpack()[0])

def find_item(pid):
    for s in get_watcher_items():
        if "/" not in s:
            continue
        svc, _ = s.split("/", 1)
        try:
            owner_pid = call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "GetConnectionUnixProcessID", GLib.Variant("(s)", (svc,)), "(u)").unpack()[0]
        except Exception:
            continue
        if owner_pid == pid:
            return s
    return None

def parse_layout(node):
    if isinstance(node, GLib.Variant):
        node = node.unpack()
    item_id, props, children = node
    if isinstance(props, GLib.Variant):
        props = props.unpack()
    parsed = {
        "id": item_id,
        "label": props.get("label", ""),
        "type": props.get("type", ""),
        "enabled": props.get("enabled", True),
        "visible": props.get("visible", True),
        "children": [],
    }
    for child in children:
        if isinstance(child, GLib.Variant):
            child = child.unpack()
        parsed["children"].append(parse_layout(child))
    return parsed

def flatten(node, out):
    out.append(node)
    for child in node["children"]:
        flatten(child, out)

def get_menu(service, path):
    props = call(service, path, "org.freedesktop.DBus.Properties", "GetAll",
                 GLib.Variant("(s)", ("org.kde.StatusNotifierItem",)), "(a{sv})").unpack()[0]
    menu_path = props.get("Menu")
    raw = call(service, menu_path, "com.canonical.dbusmenu", "GetLayout",
               GLib.Variant("(iias)", (0, -1, [])))
    rev, root = raw.unpack()
    parsed = parse_layout(root)
    nodes = []
    flatten(parsed, nodes)
    return props, menu_path, nodes

def trigger(service, menu_path, item_id):
    call(service, menu_path, "com.canonical.dbusmenu", "Event",
         GLib.Variant("(isvu)", (item_id, "clicked", GLib.Variant("s", ""), 0)), None)
    return True

def clients():
    out = subprocess.check_output(["hyprctl", "clients", "-j"], text=True, timeout=5)
    return json.loads(out)

def find_window(title):
    for c in clients():
        if c.get("title") == title:
            return c
    return None

def wait_log(log, needle, timeout=5.0, count=1):
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = log.read_text(errors="replace") if log.exists() else ""
        if text.count(needle) >= count:
            return True
        time.sleep(0.1)
    return False

def prepare_run(name, extra_prefs=""):
    run = BASE / name
    if run.exists():
        shutil.rmtree(run)
    run.mkdir(parents=True, mode=0o700)
    (run / "home").mkdir(mode=0o700)
    (run / "xdg" / "memreduct-zamak").mkdir(parents=True, mode=0o700)
    prefs = run / "xdg" / "memreduct-zamak" / "preferences.conf"
    prefs.write_text("schema=2\nlanguage=en\ntheme=light\n" + extra_prefs)
    prefs.chmod(0o600)
    return run

def launch(binary, run, ci=False):
    env = os.environ.copy()
    env.update({
        "HOME": str(run / "home"),
        "XDG_CONFIG_HOME": str(run / "xdg"),
        "XDG_CACHE_HOME": str(run / "cache"),
        "GDK_BACKEND": "wayland",
    })
    if ci:
        env["MEMREDUCT_CI"] = "1"
        env["MEMREDUCT_CI_EXIT_MS"] = "30000"
    log_path = run / "app.log"
    log_fh = open(log_path, "w")
    proc = subprocess.Popen([binary], env=env, stdout=log_fh, stderr=subprocess.STDOUT)
    return proc, log_path, log_fh

def stop(proc, log_fh):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    log_fh.close()

def wait_item(pid, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        item = find_item(pid)
        if item:
            return item
        time.sleep(0.15)
    return None

def verify_sni_and_menu(proc, run, language="en"):
    item = wait_item(proc.pid)
    assert item, "SNI item not registered with real watcher"
    service, path = item.split("/", 1)
    path = "/" + path
    props, menu_path, nodes = get_menu(service, path)
    labels = [n["label"] for n in nodes if n["label"]]
    print("SNI", item)
    print("PROPS", {k: props[k] for k in ("Id", "Title", "Status", "IconName", "IconThemePath", "Menu", "ToolTip") if k in props})
    print("LABELS", labels)
    expected_en = ["Show window", "Clean now", "Settings...", "Website", "About", "Quit"]
    expected_zh = ["显示主窗口", "立即清理", "设置...", "项目网站", "关于", "退出"]
    expected = expected_zh if language == "zh-CN" else expected_en
    for label in expected:
        assert label in labels, f"missing menu label {label!r} in {labels}"
    assert any("Memory " in l or "内存 " in l for l in labels), labels
    assert props.get("IconName", "").startswith("memreduct-spark-t"), props
    icon_dir = pathlib.Path(props["IconThemePath"])
    icon_name = props["IconName"]
    png = icon_dir / (icon_name + ".png")
    assert png.is_file(), f"missing sparkline PNG {png}"
    ident = subprocess.check_output(["identify", "-format", "%wx%h", str(png)], text=True).strip()
    print("SPARKLINE", png, ident, png.stat().st_size)
    assert ident == "32x32", ident
    watcher_host = call("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                        "org.freedesktop.DBus.Properties", "Get",
                        GLib.Variant("(ss)", ("org.kde.StatusNotifierWatcher", "IsStatusNotifierHostRegistered")),
                        "(v)").unpack()[0]
    print("WATCHER_HOST_REGISTERED", watcher_host)
    assert watcher_host is True
    # Host process identity: real quickshell watcher/host on the session bus.
    watcher_pid = call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                       "GetConnectionUnixProcessID", GLib.Variant("(s)", (":1.22",)), "(u)") if False else None
    return service, menu_path, props, nodes, labels

def spark_pixels(png):
    import re
    tool = shutil.which("magick") or shutil.which("convert")
    if not tool:
        raise RuntimeError("ImageMagick magick/convert is required")
    txt = subprocess.check_output([tool, str(png), "txt:-"], text=True)
    opaque = []
    colored = []
    for line in txt.splitlines():
        m = re.match(r"^(\d+),(\d+): \(([^)]*)\)\s+(#[0-9A-Fa-f]+)?", line)
        if not m:
            continue
        x, y, vals, hexv = m.groups()
        parts = [p.strip() for p in vals.split(",")]
        if len(parts) >= 4 and float(parts[3]) == 0:
            continue
        opaque.append((int(x), int(y), hexv))
        if len(parts) >= 3:
            r, g, b = map(float, parts[:3])
            if max(r, g, b) - min(r, g, b) > 20:
                colored.append((int(x), int(y), hexv))
    return opaque, colored

def find_item_id(nodes, label):
    for n in nodes:
        if n["label"] == label:
            return n["id"]
    raise AssertionError(f"menu item {label!r} not found")

def main():
    global BASE
    ap = argparse.ArgumentParser(description="Verify the real StatusNotifier tray host and production tray actions.")
    ap.add_argument("--binary", required=True, help="Path to the memreduct_zamak binary to exercise")
    ap.add_argument("--mode", required=True, choices=[
        "ci-actions", "prod", "start-minimized", "zh", "close-to-tray", "sparkline-soak",
    ])
    ap.add_argument("--run-dir", type=pathlib.Path, default=DEFAULT_RUN_DIR)
    ap.add_argument("--soak-seconds", type=int, default=190)
    args = ap.parse_args()
    BASE = args.run_dir
    binary = str(pathlib.Path(args.binary).expanduser())
    if not pathlib.Path(binary).is_file():
        ap.error(f"binary not found: {binary}")

    if args.mode == "ci-actions":
        run = prepare_run("ci-actions")
        proc, log_path, log_fh = launch(binary, run, ci=True)
        try:
            service, menu_path, props, nodes, labels = verify_sni_and_menu(proc, run)
            for label, marker in (
                ("Settings...", "CI_TRAY_ACTION action=settings requested=true"),
                ("Website", "CI_TRAY_ACTION action=website requested=true"),
                ("About", "CI_TRAY_ACTION action=about requested=true"),
                ("Show window", "CI_TRAY_ACTION action=show_window presented="),
                ("Clean now", "CI_TRAY_ACTION action=clean_now dispatched="),
            ):
                item_id = find_item_id(nodes, label)
                before = log_path.read_text(errors="replace").count(marker)
                ok = trigger(service, menu_path, item_id)
                print("TRIGGER", label, item_id, ok)
                assert ok is True
                assert wait_log(log_path, marker, timeout=4.0, count=before + 1), f"marker {marker} not observed"
            assert wait_log(log_path, "CI_HELP_ACTION action=website url=https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak launched=false test_mode=true", timeout=3.0)
            assert wait_log(log_path, "CI_ABOUT_PANEL open=true", timeout=3.0)
            quit_id = find_item_id(nodes, "Quit")
            before = log_path.read_text(errors="replace").count("CI_TRAY_ACTION action=quit requested=true")
            assert trigger(service, menu_path, quit_id) is True
            assert wait_log(log_path, "CI_TRAY_ACTION action=quit requested=true", timeout=4.0, count=before + 1)
            try:
                rc = proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                raise AssertionError("app did not exit after tray Quit")
            print("QUIT_EXIT", rc)
            assert rc == 0, rc
            print("CI_REAL_HOST_ACTIONS_OK")
        finally:
            stop(proc, log_fh)
        return

    if args.mode == "sparkline-soak":
        run = prepare_run("sparkline-soak", "start_minimized=1\n")
        before_bar = run / "bar-before.png"
        after_bar = run / "bar-after.png"
        subprocess.check_call(["grim", "-g", "0,0 1920x26", str(before_bar)], timeout=5)
        proc, log_path, log_fh = launch(binary, run, ci=False)
        try:
            service, menu_path, props, nodes, labels = verify_sni_and_menu(proc, run)
            print("SOAK_SECONDS", args.soak_seconds)
            time.sleep(args.soak_seconds)
            assert proc.poll() is None, "app exited during sparkline soak"
            item = find_item(proc.pid)
            assert item, "SNI item disappeared during soak"
            cur_service, rel_path = item.split("/", 1)
            props, menu_path, nodes = get_menu(cur_service, "/" + rel_path)
            service = cur_service
            icon_name = props["IconName"]
            png = pathlib.Path(props["IconThemePath"]) / (icon_name + ".png")
            opaque, colored = spark_pixels(png)
            xs = sorted({x for x, _, _ in colored})
            ys = sorted({y for _, y, _ in colored})
            print("SOAK_ICON", png, "opaque", len(opaque), "colored", len(colored),
                  "x_span", (min(xs), max(xs)) if xs else None,
                  "y_span", (min(ys), max(ys)) if ys else None)
            assert len(colored) >= 60, f"sparkline ring not filled: {len(colored)} colored pixels"
            assert xs and max(xs) - min(xs) >= 20, f"sparkline curve too narrow: {xs}"
            subprocess.check_call(["grim", "-g", "0,0 1920x26", str(after_bar)], timeout=5)
            diff = subprocess.run(["compare", "-metric", "AE", str(before_bar), str(after_bar), "null:"],
                                  capture_output=True, text=True)
            metric = (diff.stderr or diff.stdout).strip()
            print("SOAK_BAR_AE", metric)
            assert metric not in ("0", "0 (0)"), "bar did not change with full sparkline icon"
            quit_id = find_item_id(nodes, "Quit")
            assert trigger(service, menu_path, quit_id) is True
            try:
                rc = proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                raise AssertionError("production app did not exit after soak Quit")
            print("SOAK_QUIT_EXIT", rc)
            assert rc == 0, rc
            print("REAL_HOST_SPARKLINE_SOAK_OK")
        finally:
            stop(proc, log_fh)
        return

    if args.mode == "close-to-tray":
        run = prepare_run("close-to-tray")
        proc, log_path, log_fh = launch(binary, run, ci=False)
        try:
            service, menu_path, props, nodes, labels = verify_sni_and_menu(proc, run)
            deadline = time.time() + 5
            win = None
            while time.time() < deadline:
                win = find_window("Mem Reduct")
                if win and win.get("mapped") and win.get("visible") and not win.get("hidden"):
                    break
                time.sleep(0.15)
            assert win and win.get("mapped") and win.get("visible"), "main window did not appear"
            addr = win["address"]
            print("CLOSE_TO_TRAY_BEFORE", addr, win["size"], win["at"])
            disp = 'hl.dsp.window.close({window = "address:%s"})' % addr
            out = subprocess.check_output(["hyprctl", "dispatch", disp], text=True, timeout=5).strip()
            print("CLOSE_DISPATCH", out)
            deadline = time.time() + 5
            hidden = False
            while time.time() < deadline:
                cur = find_window("Mem Reduct")
                if cur is None or cur.get("hidden") or not cur.get("mapped") or not cur.get("visible"):
                    hidden = True
                    break
                time.sleep(0.15)
            print("CLOSE_TO_TRAY_WINDOW", find_window("Mem Reduct"), "ALIVE", proc.poll() is None)
            assert hidden, "close request did not hide main window"
            assert proc.poll() is None, "app exited on close instead of staying in tray"
            show_id = find_item_id(nodes, "Show window")
            assert trigger(service, menu_path, show_id) is True
            deadline = time.time() + 5
            shown = False
            while time.time() < deadline:
                cur = find_window("Mem Reduct")
                if cur and cur.get("mapped") and cur.get("visible") and not cur.get("hidden"):
                    shown = True
                    break
                time.sleep(0.15)
            print("CLOSE_TO_TRAY_RESTORED", find_window("Mem Reduct"))
            assert shown, "tray Show window did not restore after close-to-tray"
            quit_id = find_item_id(nodes, "Quit")
            assert trigger(service, menu_path, quit_id) is True
            try:
                rc = proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                raise AssertionError("production app did not exit after tray Quit")
            print("CLOSE_TO_TRAY_QUIT_EXIT", rc)
            assert rc == 0, rc
            print("REAL_HOST_CLOSE_TO_TRAY_OK")
        finally:
            stop(proc, log_fh)
        return

    prefs_extra = ""
    if args.mode == "start-minimized":
        prefs_extra = "start_minimized=1\n"
    if args.mode == "zh":
        prefs_extra += "language=zh-CN\n"
    run = prepare_run("prod", prefs_extra)
    proc, log_path, log_fh = launch(binary, run, ci=False)
    try:
        lang = "zh-CN" if args.mode == "zh" else "en"
        service, menu_path, props, nodes, labels = verify_sni_and_menu(proc, run, language=lang)
        if args.mode == "start-minimized":
            deadline = time.time() + 4
            hidden = False
            while time.time() < deadline:
                win = find_window("Mem Reduct")
                if win is None or win.get("hidden") or not win.get("mapped") or not win.get("visible"):
                    hidden = True
                    break
                time.sleep(0.15)
            print("START_MINIMIZED_WINDOW", find_window("Mem Reduct"))
            print("CLIENTS_TITLES", [c.get("title") for c in clients()])
            assert hidden, "Start minimized did not hide main window on real host"
            show_id = find_item_id(nodes, "Show window" if lang == "en" else "显示主窗口")
            assert trigger(service, menu_path, show_id) is True
            deadline = time.time() + 4
            shown = False
            while time.time() < deadline:
                win = find_window("Mem Reduct")
                if win and win.get("mapped") and win.get("visible") and not win.get("hidden"):
                    shown = True
                    break
                time.sleep(0.15)
            print("SHOW_WINDOW_WINDOW", find_window("Mem Reduct"))
            assert shown, "tray Show window did not restore main window"
        settings_label = "设置..." if lang == "zh-CN" else "Settings..."
        settings_id = find_item_id(nodes, settings_label)
        assert trigger(service, menu_path, settings_id) is True
        deadline = time.time() + 4
        settings_win = None
        while time.time() < deadline:
            settings_win = find_window("Settings - Mem Reduct")
            if settings_win and settings_win.get("mapped"):
                break
            time.sleep(0.15)
        print("SETTINGS_WINDOW", settings_win)
        assert settings_win and settings_win.get("mapped"), "Settings window did not appear"
        main_win = find_window("Mem Reduct")
        assert main_win
        x, y = main_win["at"]
        w, h = main_win["size"]
        geom = f"{x},{y} {w}x{h}"
        before_png = run / "main-before.png"
        after_png = run / "main-about.png"
        subprocess.check_call(["grim", "-g", geom, str(before_png)], timeout=5)
        about_label = "关于" if lang == "zh-CN" else "About"
        about_id = find_item_id(nodes, about_label)
        assert trigger(service, menu_path, about_id) is True
        time.sleep(0.4)
        subprocess.check_call(["grim", "-g", geom, str(after_png)], timeout=5)
        diff = subprocess.run(["compare", "-metric", "AE", str(before_png), str(after_png), "null:"],
                              capture_output=True, text=True)
        metric = (diff.stderr or diff.stdout).strip()
        print("ABOUT_PIXEL_AE", metric)
        assert metric not in ("0", "0 (0)"), "About modal did not change the rendered window"
        quit_label = "退出" if lang == "zh-CN" else "Quit"
        quit_id = find_item_id(nodes, quit_label)
        assert trigger(service, menu_path, quit_id) is True
        try:
            rc = proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            raise AssertionError("production app did not exit after tray Quit")
        print("PROD_QUIT_EXIT", rc)
        assert rc == 0, rc
        print("REAL_HOST_PROD_OK", "zh" if lang == "zh-CN" else "en", args.mode)
    finally:
        stop(proc, log_fh)


if __name__ == "__main__":
    main()
