# UI Parity Status — Issue #3

Date: 2027-01-01

This file tracks the Linux UI parity work against the Windows Mem Reduct 3.5.2
baseline. It complements, and does not rewrite, the historical
`docs/R10-MEMREDUCT-352-PARITY.md` report.

## Implemented in this change: Shift+Tab reverse navigation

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
| Shift+Tab reverse navigation | Implemented in this change | Real X11 bridge verified by the P2E lane; settings and main windows both covered |
| Global hotkey (Windows default Ctrl+F1) | NOT IMPLEMENTED | Settings controls 131/132 remain Linux-disabled; no global-hotkey backend |
| Autostart / start minimized | NOT IMPLEMENTED | Linux does not write `~/.config/autostart`; p3a currently asserts no autostart write |
| Minimize to tray / tray close behavior | NOT IMPLEMENTED | Tray backend exists; minimize-to-tray routing is not wired |
| Tray icon/menu real-host verification | PARTIAL | Hermetic bridge tests and Xvfb markers exist; real StatusNotifier host interaction and sparkline drawing are not verified |
| Update check | NOT IMPLEMENTED | No update-check backend or UI |
| Full-page pixel parity vs 3.5.2 | NOT PASS | Historical R10 pixel comparison remains NOT PASS; no new pixel-parity claim here |

No release artifact was rebuilt or republished for this change;
`v0.4.0-beta.2` binaries and tarball remain unchanged.
