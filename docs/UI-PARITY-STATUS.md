# UI Parity Status — Issue #3

Date: 2027-01-02

This file tracks the Linux UI parity work against the Windows Mem Reduct 3.5.2
baseline. It complements, and does not rewrite, the historical
`docs/R10-MEMREDUCT-352-PARITY.md` report.

## Implemented in this change: GTK3 X11 CSD canvas geometry fix

- **Root cause**: on X11, GTK3 CSD includes 5 px transparent shadow margins per
  side (10 px total on both axes) plus the 46 px `GtkHeaderBar`. The geometry
  hints pinned only canvas + header, so the X11 drawing canvas shrank to
  `327×359` (main) and `548×325` (settings) while the documented contract is
  `337×369` and `558×335`; the P2C comparator also cropped shadow-inclusive
  captures, inflating the baseline deltas.
- **Fix**: `native/gui_window.c` adds `measure_x11_csd_insets()`, which derives
  the CSD margin from GTK preferred sizes and adds it to the main/settings
  geometry hints and resize only on `GdkX11Display`; Wayland keeps the prior
  hint values. Measured X11 toplevels are now `347×425` main and `568×391`
  settings, and CI test-build draw markers confirm `CI_DRAW width=337.0 height=369.0`,
  `CI_CONTENT_SIZE_APPLIED tag=main content=337x369 bar_h=46 reached=337x369
  delta=+0x+0`, `CI_CSD_INSET tag=main x=10 y=10 hint=347x425`,
  `CI_CSD_INSET tag=settings x=10 y=10 hint=568x391` and
  `provisional_canvas=558.0x335.0`. `scripts/ci/p2c-settings-xvfb.sh` strips the
  5 px shadow margins, so saved screenshots are `337×415` / `558×381` with the
  canvas in the bottom `369` / `335` rows; pointer offsets include the 5 px
  shadow plus the header bar.
- **CI scripts/tests/docs**: geometry and pointer expectations were updated in
  `p2c-settings-xvfb.sh`, `p3a-preferences-xvfb.sh`, `p2b-production-xvfb.sh`,
  `p2b-negative-selftest.sh`, `r10-final-xvfb.sh`, `p3b-clean-simulation-xvfb.sh`,
  `p3b-production-gate-xvfb.sh`, `p3c-crossproc-simulation-xvfb.sh`,
  `q12-balanced-menu-xvfb.sh`, `p0a-production-clean-mock-xvfb.sh`,
  `p0b-self-preview-xvfb.sh` and `r7-smart-clean-xvfb.sh`. The full local P2C
  lane passed against the fixed CI binary (SHA-256
  `e381636ad6817c34c87a0d206d6109713de359f81b985882bfd1eab82bfcce0b`), as did
  P2E, P2B negative self-test and the P2B production lane.
- **Re-baselined pixel comparison**: `docs/UI-PIXEL-BASELINE.md` now records the
  corrected settings deltas: light English 7.17%–12.10%, light zh-CN
  6.20%–12.44%, dark English 7.68%–12.11%, dark zh-CN 48.01%–72.02% (the
  Windows dark zh-CN mixed-language mismatch remains). The pre-fix artifacts
  and numbers (e.g. `17.9779%` General en light and `73.6714%` Memory zh-CN
  dark) are archived under `linux-baseline-pre-csd-fix` /
  `comparison-pre-csd-fix` and are not comparable. Full-page pixel parity
  remains **NOT PASS**; `v0.4.0-beta.2` release artifacts are unchanged.

## Implemented in this change: User-confirmed update install

- `native/update_install.{c,h}` add the explicitly user-confirmed download,
  verification and user-level install follow-up to the update check. Menu 402
  opens a confirmation modal (default focus Cancel; Install / Release page /
  Cancel; Tab/Shift+Tab/Escape) instead of opening the release page directly.
  Only Install starts the async worker, which downloads the fixed GitHub
  Release `memreduct-zamak-<version>-x86_64.tar.gz` and `.sha256` assets over
  bounded GIO TLS HTTPS (10 s timeout, 32 MiB archive cap, at most 4
  redirects restricted to HTTPS `github.com`,
  `release-assets.githubusercontent.com` and
  `objects.githubusercontent.com`). It verifies the published `.sha256` and
  tarball SHA-256, validates the embedded `production-release-sha256.txt` and
  `SHA256SUMS` binding for the GUI binary, and parses gzip/tar entirely in
  memory with size caps. No shell, root/sudo/pkexec, system path write or
  auto-run is used; test seams compile only with
  `MR_UPDATE_INSTALL_TESTING`.
- The only installed file is the GUI binary at
  `$HOME/.local/bin/memreduct-zamak`, written through `openat2`/`O_NOFOLLOW`
  and ownership/permission checks, a same-directory temporary file, `fsync`,
  read-back SHA-256, `renameat` and directory `fsync`. Symlinks,
  group/world-writable roots/directories/targets and unsafe backups are
  refused. The previous user binary is preserved as
  `memreduct-zamak.backup` and restored if the atomic replace fails; the
  running copy and system package files are never replaced.
- The progress/result modal shows the installed path, verified SHA-256,
  backup note and an explicit "running copy and system package files were not
  replaced" message; successful results offer Close / Check again; the
  running copy is not launched. Closing the window, tray Quit or File > Exit
  is blocked while an install is active. Automatic checks still download and
  install nothing. Test mode emits a no-network/no-install marker and never
  fakes success.
- `tests/test_update_install.py` covers the native bridge (fixture install,
  backup, rollback after backup, checksum/manifest/tar tampering, unsafe
  targets/directories, redirect allowlist, production symbol surface) and the
  modal/docs wiring. A local production-compiled bridge fetched the live
  `v0.4.0-beta.2` assets through GitHub redirects into an isolated temporary
  HOME, verified SHA-256 `1edea555…` and installed the 2,940,304-byte GUI
  binary (`0755`) with no extra files. Full-page pixel parity remains
  **NOT PASS**; `v0.4.0-beta.2` release artifacts are unchanged.

## Implemented in this change: Update check

- `native/update_check.{c,h}` implement the asynchronous GitHub Releases check
  for settings resource 121 and menu rows 304/402. The worker thread performs
  one bounded HTTPS GET through GIO TLS to
  `https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/releases.atom`
  (10 s connect/read timeout, 32 KiB header limit, 512 KiB body limit,
  1 MiB raw limit, chunked-transfer decoding, fixed trusted release-URL prefix)
  and parses only the first release entry. Version comparison is semantic
  versioning with pre-release ordering (`0.4.0-beta.3` is newer than
  `0.4.0-beta.2`; stable `0.4.0` is newer than a pre-release). The check
  downloads and installs nothing and never constructs a shell command; the
  test fetch seam is compiled only with `MR_UPDATE_CHECK_TESTING`.
- `native/preferences_store.{c,h}` add the sparse schema-2 boolean
  `check_updates` (default 1, matching the upstream checkbox, keeps the
  canonical 36-byte file; opting out writes `check_updates=0`; invalid
  arguments are rejected, malformed values are corrupt, reset clears the
  extension). The application seeds resource 121 from this preference and
  enables it; click/Space toggles it through action 24. Main menu row 304
  toggles the same preference and draws its check state; row 402 performs an
  explicit check even when periodic checks are off.
- `src/main.zm` schedules the automatic check 5 s after launch and every 24 h
  while `check_updates` is on, polls the native state from the existing 1 s
  tick without blocking the GUI, and manual checks report network/TLS, HTTP,
  parse, size, version and thread failures honestly; background failures stay
  silent and never claim success. Test mode skips the network entirely.
  A check never downloads or replaces binaries: when a newer release is found
  the status bar names the available and current versions and says nothing was
  downloaded or installed automatically; an explicit second Help > Check for
  updates action opens the update confirmation modal (see the user-confirmed
  install section above), where Release page opens the reviewed page through
  `mr_uri_open` (or reports that no browser launched) and Install starts the
  verified user-level install. No telemetry is sent.
- `tests/test_update_check.py` covers sparse preference round-trips and
  validation, semver ordering, the async state machine, HTTP/chunked/parse
  errors, URL validation, settings/main wiring and documentation;
  `settings_ui.zm` carries Zamak unit tests for resource 121 and action 24.
  A local production-compiled native bridge fetch against the live Releases
  Atom feed returned `v0.4.0-beta.2` as `UP_TO_DATE` (status 2, error 0).
  Full-page pixel parity remains **NOT PASS**; `v0.4.0-beta.2` release
  artifacts are unchanged.

## Implemented in this change: Real-host tray verification and pixel baseline

- **Real desktop tray host verified** on the active Hyprland 0.57.2 / Wayland
  session (`DISPLAY=:3`, `WAYLAND_DISPLAY=wayland-1`) with quickshell as the
  real `org.kde.StatusNotifierWatcher`/host (PID 3458), using isolated
  `HOME`/`XDG_CONFIG_HOME` and the real session bus. The production binary
  registered its SNI item, exposed the sparkline icon name/path and a valid
  32×32 PNG, and the real watcher reported
  `IsStatusNotifierHostRegistered=true`. English and zh-CN menu labels were
  read from the live DBusMenu, including `Settings...`, `Website`, `About`,
  `Show window`, `Clean now`, `Quit` and the localized variants.
- **Real host actions exercised** through the same DBusMenu `Event` calls the
  host sends: the CI binary recorded all six tray action markers
  (`CI_TRAY_ACTION ...`) and exited 0 on Quit; the production binary opened a
  real Hyprland Settings window (`558×382`), changed rendered pixels when
  About opened (`ABOUT_PIXEL_AE 4338.21`), and exited 0 on Quit. With
  `start_minimized=1` the production binary hid its main window from Hyprland
  clients while staying alive, and tray `Show window` restored it
  (`337×416`, mapped/visible). A real Hyprland close request
  (`hl.dsp.window.close`) hid the main window while the process stayed alive,
  tray `Show window` restored it, and Quit exited 0. zh-CN production labels
  and Quit were also verified.
- **Full sparkline soak verified**: after a 190 s hidden production run the
  icon was `memreduct-spark-t1-64.png` (32×32) with 63 opaque/colored pixels
  spanning x=2..30 and y=5..8; the real bar changed between before/after
  captures (`AE 54.5464 (0.00109268)`); tray Quit exited 0. Early-sample
  captures had shown only a tiny orange dot; the full 60-sample curve is now
  observed in the real host icon and bar.
- **Global hotkey portal availability verified**: a read-only session query
  returned `org.freedesktop.portal.GlobalShortcuts` version `1`; the app's
  real-session startup probe recorded `available=true`. The real
  `BindShortcuts` confirmation dialog still requires user interaction and was
  not automated; no binding is claimed here.
- **Fresh Windows 3.5.2 pixel baseline captured**: the opt-in
  `.github/workflows/windows-ui-reference.yml` ran
  `scripts/ci/windows-native-baseline.ps1` on `windows-2022` (run
  `53265350237`, artifact `windows-native-3.5.2-reference`), producing fresh
  official-release reference captures for main, menus and all five settings
  pages in English/zh-CN and light/dark. `scripts/ci/compare_ui_pixel_baseline.py`
  compared them with the current Linux production P2C artifact. After the X11
  CSD geometry correction the settings deltas are light English 7.17%–12.10%,
  light zh-CN 6.20%–12.44%, dark English 7.68%–12.11%, and dark zh-CN
  48.01%–72.02% (the Windows dark zh-CN captures show Chinese navigation but
  English content labels, so this bucket includes a semantic mismatch). The
  Linux main X11 toplevel is `347×425` (`337×415` after stripping the 5 px CSD
  shadow margins) while the Windows main capture is `352×407`, so no same-size
  main-window metric is claimed. Full-page parity remains **NOT PASS**; see
  `docs/UI-PIXEL-BASELINE.md` for the table and provenance.
- **Tests/docs**: `scripts/ci/real-host-tray-verify.py` (modes
  `ci-actions`, `prod`, `start-minimized`, `zh`, `close-to-tray`,
  `sparkline-soak`), `scripts/ci/compare_ui_pixel_baseline.py` and
  `.github/workflows/windows-ui-reference.yml` are added;
  `docs/UI-PIXEL-BASELINE.md` records the baseline and
  `tests/test_ui_pixel_baseline.py` pins the contract. No UI source code
  changed and no release artifact was rebuilt; `v0.4.0-beta.2` remains
  unchanged.

## Implemented in this change: Main menu, Help and tray actions

- `src/main.zm` View and Settings menu rows now use the same persisted/native
  actions as the settings dialog instead of placeholder text: `201` Always on
  top and `203` Confirm memory cleaning start show the saved check state and
  call `persist_always_on_top` / `persist_confirm_clear`; `301` Load on system
  startup and `302` Start minimized call the existing XDG autostart and sparse
  `start_minimized` handlers and show the actual state. `303` Skip UAC and
  `304` update check was disabled at that change (it is implemented in the
  update-check section above; `303` Skip UAC remains disabled).
- `401` Website and the new tray `Website` item open the reviewed public
  repository through `native/uri_open.c` (`mr_uri_open`), which accepts only
  explicit `https://` URLs and calls GIO's default URI handler without a
  shell; failures are reported and no browser is claimed. Test mode records
  `CI_HELP_ACTION` without launching anything.
- `403` About, `F1` and the new tray `About` item open a modal dialog showing
  the independent-port disclaimer, `Mem Reduct Linux — Zamak Native`, version
  `0.4.0`, upstream 3.5.2 attribution, GPL-3.0-or-later license and the project
  URL. Close/Escape/Enter/Space close it; no donation link is claimed.
- `native/tray_bridge.c` adds Settings/Website/About menu rows (poll codes
  4/5/6) alongside Show window/Clean now/Quit and relabels all of them on
  language switch. `src/main.zm` routes them to the settings window, the
  Website helper and the About modal. Real StatusNotifier host verification
  remains PARTIAL.
- `tests/test_menu_help_parity.py` covers the native URI bridge
  validation/failure path, menu wiring, modal input contract, tray poll
  routing and documentation; `tests/test_tray_bridge.py` pins the ten-child
  tray menu and six actions.

## Implemented previously: Global hotkey

- `native/hotkey_bridge.{c,h}` implement the XDG Desktop Portal
  `org.freedesktop.portal.GlobalShortcuts` backend. `mr_hotkey_probe()` asks
  the session portal for the interface version and returns 0 when the session
  bus or interface is unavailable. Enabling creates a portal session and calls
  `BindShortcuts` asynchronously for the clean-memory shortcut with the
  upstream default `CTRL+F1` as `preferred_trigger`; the portal dialog owns
  the actual binding. `Activated` signals for that session/shortcut queue a
  poll event. Request/response subscriptions are set before each call using
  the documented predicted request path, and GDBus callbacks are drained by
  the normal GTK/GLib main loop.
- `native/preferences_store.{c,h}` add the sparse schema 2 boolean
  `hotkey_clean_enable` (default 0, so the canonical 36-byte file is unchanged;
  invalid arguments are rejected, malformed values are corrupt, reset clears
  the extension). The portal owns the key combination; the application does
  not persist a fake local trigger string.
- `src/settings_resources.zm` enables resources 131 (`Clean memory:`) and 132
  (`Ctrl+F1` field) for Linux. `src/settings_ui.zm` enables 131 only when the
  portal probe succeeded, shows the portal-confirmed trigger in 132, returns
  action 23 from click/Space on 131, and explains the unavailable/cancelled
  state without changing the reference defaults. `src/main.zm` requests the
  binding at startup when the preference is on, persists enable only after the
  portal confirms it, clears the preference on cancellation/unbound/portal
  error, routes activation through `clean_menu_row_1()` (the same path as the
  tray `Clean now` item), and releases the binding on toggle-off or Reset.
- `tests/test_global_hotkey.py` covers sparse preference round-trips and
  validation, a private-bus fake portal for success/cancel/unbound/error plus
  `Activated` delivery, and the settings/main wiring; `settings_ui.zm` carries
  a Zamak unit test for the portal-gated checkbox, field and action 23. A local
  read-only probe against the running Hyprland/xdg-desktop-portal session
  returned 1 (GlobalShortcuts interface present); the real BindShortcuts
  confirmation dialog requires user interaction and is not automated.

## Implemented previously: Minimize/close to tray

- `native/gui_window.c` adds `mr_gui_set_tray_routing(enabled)`, which
  connects the main window's `window-state-event` handler when the tray bridge
  started. Iconifying the main window records a minimize request through
  `mr_gui_take_main_minimize_request()`; `mr_gui_hide_main_window()` hides
  the toplevel. `mr_gui_show_main_window()` restores a hidden or iconified
  window with `gtk_widget_show()` plus `gtk_window_present()`. The
  production wrapper still contains no window-state control symbols
  (`gtk_window_iconify`, `gtk_window_deiconify`, `gtk_window_maximize`,
  `gtk_window_unmaximize`).
- `src/main.zm` enables tray routing only when the tray bridge started and
  the native state handler connected. A window close request and a minimize
  request both call `hide_main_to_tray()`, which probes
  `mr_tray_host_available()` again at action time. With a confirmed
  StatusNotifier host it closes the settings window if open and hides the main
  window to the tray; without a host the existing close path exits normally and
  minimize stays in the taskbar. Cleanup/helper busy guards still run before
  close routing, and tray Quit or File > Exit still exits unconditionally.
- `tests/test_tray_routing.py` pins the native state handler, the live host
  probe and fallback contract, the busy/quit distinctions, and the status docs.
  A local Xvfb/Openbox run with the real X11 backend verified that
  `gtk_window_iconify()` reaches the handler, hides the window
  (`visible=0 mapped=0`) and restores it (`visible=1 mapped=1`); a private
  session-bus fake StatusNotifier watcher smoke verified the app-level close
  and minimize hide markers with `tray_host=true`. Real desktop tray-host
  verification remains PARTIAL.

## Implemented previously: Start minimized

- `native/preferences_store.{c,h}` add the sparse schema 2 boolean
  `start_minimized` (default 0, so the canonical default file stays 36 bytes;
  invalid arguments are rejected, malformed values are corrupt, reset clears
  the extension).
- `native/gui_window.c` adds `mr_gui_set_start_minimized(on, tray_available)`.
  On the first idle after the main window is mapped it hides the window only
  when the preference is on and a tray host was confirmed; without a host the
  window stays visible so it cannot become unreachable. The setting takes
  effect on the next launch. `mr_gui_show_main_window()` calls
  `gtk_widget_show()` then `gtk_window_present()`, so the tray "Show window"
  action restores the hidden window; no GTK window-state control symbol is
  added to the production wrapper.
- `native/tray_bridge.c` adds `mr_tray_host_available()`: a read-only session
  D-Bus query for `org.kde.StatusNotifierWatcher` (with a freedesktop-name
  fallback) property `IsStatusNotifierHostRegistered`. A missing bus address,
  failed query or unregistered host answers 0.
- `src/settings_resources.zm` enables resource 118
  (`IDC_STARTMINIMIZED_CHK`); `src/settings_ui.zm` exposes the checkbox state
  and returns action 22 from a mouse click or Space on focused resource 118;
  `src/main.zm` seeds it from the store, persists only on explicit
  click/Space, and schedules the startup hide after `mr_tray_start_default`.
  If the tray bridge or host is unavailable, the window stays visible.
- `scripts/ci/p3a-preferences-xvfb.sh` toggles 118, verifies sparse
  `start_minimized=1` across a restart with `DBUS_SESSION_BUS_ADDRESS` unset
  and the main window still visible (no-host fallback), then toggles back to
  the canonical 33-byte file. `tests/test_start_minimized.py` covers the
  sparse field, validation/reset, native wiring, the tray-host guard and the
  P3A contract; `tests/test_tray_bridge.py` pins the no-bus probe and a
  private-bus registered-host probe. A local Xvfb smoke with a fake
  `org.kde.StatusNotifierWatcher` confirmed the hide path
  (`tray_host=true`, `applied=1`, `mapped=0`), and a native GTK harness
  confirmed `mr_gui_show_main_window()` restores visibility; real desktop
  tray-host verification remains PARTIAL.

## Implemented previously: user-level XDG autostart

- `native/autostart_store.c` / `native/autostart_store.h` implement the
  explicit user-level autostart bridge for settings resource 117
  (`IDC_LOADONSTARTUP_CHK`). It only creates or removes
  `$XDG_CONFIG_HOME/autostart/memreduct-zamak.desktop` (falling back to
  `$HOME/.config/autostart/memreduct-zamak.desktop` when `XDG_CONFIG_HOME` is
  unset or relative). It never writes a preference file, a system-wide path,
  a root-owned location, or a shell/service unit.
- The bridge opens the config root with `O_NOFOLLOW` and the `autostart`
  directory/entry with `openat2` (`RESOLVE_NO_SYMLINKS` plus `O_NOFOLLOW`,
  falling back to `openat` only on `ENOSYS`), refuses
  symlink/non-current-user/group- or world-writable root, directory or entry
  objects, and writes atomically via a temporary file, `fsync`, `rename`, and
  directory `fsync`. The generated entry uses the resolved `/proc/self/exe`
  path with Desktop Entry quoting and `%` escaping.
- `src/settings_resources.zm` enabled resource 117; at that change 118
  (`Start minimized`), 119 (`Skip UAC`) and 121 (`Periodically check for
  updates`) stayed disabled (118 is implemented in the section above).
  `src/settings_ui.zm` exposes the autostart checkbox state and returns
  action 21 from mouse click or Space on focused resource
  117; `src/main.zm` seeds the checkbox from the actual entry on startup,
  applies the requested toggle through the native bridge, re-reads the actual
  state, updates the status bar, and emits test markers without touching the
  persisted preferences file.
- `scripts/ci/p3a-preferences-xvfb.sh` now asserts that clicking resource 117
  in an isolated XDG environment creates the owned, non-symlink user entry
  with `[Desktop Entry]`, quoted `Exec`, and
  `X-GNOME-Autostart-enabled=true`, leaves the preferences file hash
  unchanged, and that clicking again removes the entry.
- `tests/test_autostart_store.py` covers the native bridge (default off,
  enable/disable/idempotence, invalid arguments, symlink root/entry/directory,
  group-writable root/directory/entry, missing root, XDG/HOME fallback and
  relative XDG) plus the manifest, resource and UI wiring contract.

## Implemented previously: Shift+Tab reverse navigation

- `native/gui_window.c` keeps the existing libui/GTK scancode bridge unchanged
  (both `Tab` and `ISO_Left_Tab` still arrive as `Tab`), but records whether the
  currently delivered Tab event came from `ISO_Left_Tab` or a shifted `Tab`.
  `mr_gui_take_shift_tab()` exposes that pending bit synchronously to the
  application key handler and clears it on read.
- `src/main.zm` consumes the bit in `key()` and `settings_key()`:
  - main window focus cycles backwards with `4 -> 3 -> 2 -> 1 -> 0 -> 4`;
  - cross-process picker and confirmation focus steps backwards with the same
    bounds as forward navigation;
  - clean confirmation and settings focus navigation accept reverse Tab;
  - `normalized_key_name()` maps `ISO_Left_Tab` to `Shift+Tab`, and
    `src/settings_ui.zm` accepts `ISO_Left_Tab` at top level as well.
- `scripts/ci/p2e-return-key-focus-xvfb.sh` now injects real X11
  `ISO_Left_Tab` and `shift+Tab` in the main window (asserting focus `0 -> 4 ->
  0 -> 4 -> 0`) and real `ISO_Left_Tab` in the settings window (asserting
  `105 -> 100 -> 105`), while keeping the existing no-clean-activation checks.
- `tests/test_ui_parity.py` guards the native/app/script contract, and
  `src/main.zm` carries Zamak unit tests for the reverse focus helpers.

## Remaining UI parity items

| Item | Current status | Notes |
|---|---|---|
| Shift+Tab reverse navigation | Implemented | Real X11 bridge verified by the P2E lane; settings and main windows both covered |
| Autostart (Load on system startup) | Implemented | Explicit user-level XDG autostart entry for resource 117; no system/root writes, preferences untouched |
| Start minimized | Implemented | Resource 118 persists sparse schema-2 `start_minimized`; at launch the main window is hidden only when a StatusNotifier host is available, otherwise it stays visible; tray "Show window" restores it |
| Global hotkey (Windows default Ctrl+F1) | Implemented | XDG Desktop Portal GlobalShortcuts backend; resources 131/132 enabled only when the portal exposes the interface; portal owns the binding, Ctrl+F1 is the preferred trigger; activation reuses the clean menu row; cancellation/unavailability is reported honestly; real session portal version 1 probe available=true, BindShortcuts confirmation dialog remains manual |
| Main menu settings/help actions | Implemented | View/Settings rows 201/203/301/302 share the persisted/native actions with the settings dialog; 401 Website and 403 About/F1 work; 303 Skip UAC stays disabled; 304 toggles periodic update checks and 402 runs an explicit check / opens the update confirmation modal |
| Website / About | Implemented | The reviewed project URL opens through the native GIO bridge; the About modal shows the independent-port disclaimer, version and GPL license; no donation link is claimed |
| Minimize to tray / tray close behavior | Implemented | With a live StatusNotifier host, minimizing or closing the main window hides it to the tray; without a host minimize stays in the taskbar and close exits; tray "Show window" restores it; tray Quit and File > Exit still exit |
| Tray icon/menu real-host verification | VERIFIED | Verified on real Hyprland/quickshell StatusNotifier host: SNI registration, 32×32 sparkline icon path/PNG, 60-sample curve + bar repaint, EN/zh-CN labels, all six menu actions, production Settings/About, start-minimized, close-to-tray restore and Quit exit 0 |
| Update check | Implemented | Asynchronous GIO TLS GitHub Releases Atom check (bounded, 10 s timeout); sparse schema-2 `check_updates` default on; resource 121 and menu 304/402 wired; automatic check after 5 s then every 24 h; manual check available when periodic checks are off; an available update opens the explicit confirmation modal; checks themselves download, install, or replace nothing; manual errors are honest and background failures never claim success; test mode makes no network request |
| Update install (user-confirmed) | Implemented | Menu 402 confirmation modal (default Cancel; Install / Release page / Cancel); Install downloads the fixed GitHub Release tarball + `.sha256` over bounded HTTPS, verifies SHA-256 and embedded manifest/SHA256SUMS, and atomically installs only the GUI binary to `$HOME/.local/bin/memreduct-zamak` with backup/rollback; no root/sudo/pkexec/shell/system writes/auto-run; test mode skips network/install; live production fetch verified `v0.4.0-beta.2` into an isolated HOME |
| Full-page pixel parity vs 3.5.2 | NOT PASS | Fresh Windows 3.5.2 reference baseline captured (run 53265350237); after the X11 CSD canvas geometry fix (`347×425` main / `568×391` settings toplevels, `337×369` / `558×335` canvases) the 20 settings client-area pairs measure light 6.20%–12.44%, dark English 7.68%–12.11%, dark zh-CN 48.01%–72.02% (includes Windows mixed-language behavior); main window geometry still differs (`352×407` Windows vs `337×415` stripped Linux capture); see docs/UI-PIXEL-BASELINE.md |

No release artifact was rebuilt or republished for these changes;
`v0.4.0-beta.2` binaries and tarball remain unchanged.
