# UI Parity Status — Issue #3

Date: 2027-01-01

This file tracks the Linux UI parity work against the Windows Mem Reduct 3.5.2
baseline. It complements, and does not rewrite, the historical
`docs/R10-MEMREDUCT-352-PARITY.md` report.

## Implemented in this change: user-level XDG autostart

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
- `src/settings_resources.zm` enables resource 117 while leaving 118
  (`Start minimized`), 119 (`Skip UAC`) and 121 (`Periodically check for
  updates`) disabled. `src/settings_ui.zm` exposes the autostart checkbox
  state and returns action 21 from mouse click or Space on focused resource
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
| Autostart (Load on system startup) | Implemented in this change | Explicit user-level XDG autostart entry for resource 117; no system/root writes, preferences untouched |
| Start minimized | NOT IMPLEMENTED | Resource 118 remains Linux-disabled; startup still always shows the main window |
| Global hotkey (Windows default Ctrl+F1) | NOT IMPLEMENTED | Settings controls 131/132 remain Linux-disabled; no global-hotkey backend |
| Minimize to tray / tray close behavior | NOT IMPLEMENTED | Tray backend exists; minimize-to-tray routing is not wired |
| Tray icon/menu real-host verification | PARTIAL | Hermetic bridge tests and Xvfb markers exist; real StatusNotifier host interaction and sparkline drawing are not verified |
| Update check | NOT IMPLEMENTED | No update-check backend or UI |
| Full-page pixel parity vs 3.5.2 | NOT PASS | Historical R10 pixel comparison remains NOT PASS; no new pixel-parity claim here |

No release artifact was rebuilt or republished for this change;
`v0.4.0-beta.2` binaries and tarball remain unchanged.
