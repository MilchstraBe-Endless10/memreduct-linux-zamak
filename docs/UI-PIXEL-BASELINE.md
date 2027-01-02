# UI Pixel Baseline — Windows 3.5.2 vs Linux (Issue #3)

Date: 2027-01-02

This report records a reproducible pixel baseline for the current Linux
production UI against the official Windows Mem Reduct 3.5.2 release. It is a
measurement baseline, **not** a pixel-parity pass: every settings-page pair is
`BASELINE_ONLY; NOT PIXEL PASS`, and the main window remains
`DIMENSION_MISMATCH; NOT PIXEL PASS`.

## Geometry correction (GTK3 X11 CSD shadow margins)

The initial baseline in this report was captured before the GTK3 X11 CSD
geometry fix and was misaligned. On X11, GTK3 client-side decorations include
5 px transparent shadow margins on each side (10 px total on both axes) plus
the 46 px `GtkHeaderBar`. The old geometry hints pinned the canvas-plus-header
size without accounting for those margins, so X11 reported the expected outer
size while the actual drawing canvas was 10 px smaller on both axes:
`327×359` for main (instead of `337×369`) and `548×325` for settings (instead
of `558×335`). The old captures also retained the shadow margins, so the
comparator cropped a misaligned region.

`native/gui_window.c` now measures the X11 CSD insets from GTK preferred sizes
(`measure_x11_csd_insets`) and adds them to the main and settings geometry
hints only when the display backend is `GdkX11Display`; Wayland keeps the
previous hint values and the historical `337×369` / `558×335` client behavior.
With the fix:

- main X11 toplevel is `347×425` (`337×369` canvas + 46 px header + 10 px CSD
  shadow); `CI_DRAW width=337.0 height=369.0`,
  `CI_CONTENT_SIZE_APPLIED tag=main content=337x369 bar_h=46 reached=337x369
  delta=+0x+0 resizable=1`, `CI_CSD_INSET tag=main x=10 y=10 hint=347x425`;
- settings X11 toplevel is `568×391` (`558×335` canvas + 46 px header + 10 px
  CSD shadow); `CI_CSD_INSET tag=settings x=10 y=10 hint=568x391` and
  `CI_SETTINGS_PAGE ... provisional_canvas=558.0x335.0`;
- P2C captures strip the 5 px shadow margins, saving `337×415` / `558×381`
  screenshots whose bottom `369` / `335` rows are the documented canvases
  (the header bar starts at row 0 of the saved image).

The pre-fix artifacts are archived under
`~/.capy/work/ui-pixel-baseline/linux-baseline-pre-csd-fix/` and
`~/.capy/work/ui-pixel-baseline/comparison-pre-csd-fix/`. Their old deltas
(such as General en light `17.9779%` and Memory cleaning zh-CN dark
`73.6714%`) were dominated by the shrunken canvas and shadow-inclusive crop
and are not comparable to the corrected baseline below.

## Sources and provenance

- **Windows reference**: GitHub Actions run
  [53265350237](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/53265350237)
  (`Windows 3.5.2 UI reference capture`, artifact
  `windows-native-3.5.2-reference`), produced by
  `scripts/ci/windows-native-baseline.ps1` on `windows-2022`.
  - Official release tag `v.3.5.2`, commit
    `2f5c55d15f69a2c88859e036b16c6f4c971e1968`.
  - Portable executable SHA-256
    `dd55a81d56e8c32918e5190b2ec2a1f2a7edbbca884627439b4b619fdfb5602d`;
    setup SHA-256
    `025e5c06f7beccf5c85cbe931bc058f53a4642ca83a00855a475026a5e6334c4`;
    detached PGP signature verified by the script.
  - Runner: Windows Server 2022 Datacenter build 20348, 1024×768, 96 DPI
    (100%), `AppsUseLightTheme=1`, captured 2027-01-02T07:19:37Z.
  - Windows settings outer window `574×374`, measured client `558×335` at
    client origin `(8,31)` inside the window.
  - Windows main window outer geometry `352×407`.
- **Linux production reference**: the original pre-fix baseline came from
  GitHub Actions main run
  [53259767123](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/53259767123)
  (`p2c-settings-xvfb`, artifact `18450272945`). The corrected captures were
  recaptured with the fixed CI binary
  `build/memreduct_zamak-d63661809af9cdec2656144b56505bb6160077eec7166eb25ec20f1c93be9a41`
  (SHA-256
  `e381636ad6817c34c87a0d206d6109713de359f81b985882bfd1eab82bfcce0b`)
  and the same P2C lane under isolated Xvfb 1024×768×24 with Adwaita Sans 11,
  96 DPI, scale 1. Source hashes for that run: `src/main.zm`
  `12e2cf48…`, `src/settings_ui.zm` `32106307…`, `src/settings_resources.zm`
  `28af69e3…`, `src/ui_geometry.zm` `b170ba0a…`, `native/gui_window.c`
  `58e7a4f9…`, `native/gui_test.c` `4d8c3bc2…`, `scripts/ci/p2c-settings-xvfb.sh`
  `a18831bd…`, `scripts/ci/compare_ui_pixel_baseline.py` `27dbf617…`.
  - Linux production settings captures are `558×381` after stripping the
    5 px CSD shadow margins: 46 px GTK headerbar at the top plus the
    `558×335` client canvas. The comparator crops the bottom `558×335` rows
    so the canvas is compared with the Windows client area.
  - Linux main captures are `337×415` after stripping the shadow margins
    (46 px GTK headerbar plus the `337×369` canvas); the X11 toplevel measured
    `347×425` before stripping.

The Windows screenshots and Linux artifacts are local evidence under
`~/.capy/work/ui-pixel-baseline/`; the comparison outputs are under
`~/.capy/work/ui-pixel-baseline/comparison/`. They are not committed to the
repository.

## Method

`scripts/ci/compare_ui_pixel_baseline.py` uses ImageMagick to:

1. crop the Windows settings screenshot at the measured client origin and
   `558×335` client size;
2. crop the Linux production settings screenshot to its bottom `558×335`
   canvas;
3. compute changed pixels (`difference > 0`), changed percent, mean absolute
   channel difference (0–255) and maximum channel difference;
4. emit side-by-side, 50% overlay and auto-levelled difference images plus
   SHA-256 manifest entries.

Command:

```bash
python3 scripts/ci/compare_ui_pixel_baseline.py \
  --windows-dir ~/.capy/work/ui-pixel-baseline/windows-3.5.2 \
  --linux-dir ~/.capy/work/ui-pixel-baseline/linux-baseline \
  --output-dir ~/.capy/work/ui-pixel-baseline/comparison
```

## Settings pages (client `558×335`, 186,930 pixels per pair)

| Page | Locale | Theme | Changed pixels | Changed % | Mean abs channel | Verdict |
|---|---|---|---:|---:|---:|---|
| General | en | light | 13,412 | 7.1749% | 7.1150 | BASELINE_ONLY; NOT PIXEL PASS |
| Memory cleaning | en | light | 22,618 | 12.0997% | 8.5297 | BASELINE_ONLY; NOT PIXEL PASS |
| Appearance | en | light | 17,977 | 9.6170% | 7.4538 | BASELINE_ONLY; NOT PIXEL PASS |
| Tray icon | en | light | 14,506 | 7.7601% | 6.1182 | BASELINE_ONLY; NOT PIXEL PASS |
| Advanced | en | light | 13,694 | 7.3257% | 6.1966 | BASELINE_ONLY; NOT PIXEL PASS |
| General | zh-CN | light | 11,581 | 6.1954% | 7.5565 | BASELINE_ONLY; NOT PIXEL PASS |
| Memory cleaning | zh-CN | light | 23,250 | 12.4378% | 9.9474 | BASELINE_ONLY; NOT PIXEL PASS |
| Appearance | zh-CN | light | 17,382 | 9.2987% | 8.8604 | BASELINE_ONLY; NOT PIXEL PASS |
| Tray icon | zh-CN | light | 13,899 | 7.4354% | 7.2365 | BASELINE_ONLY; NOT PIXEL PASS |
| Advanced | zh-CN | light | 12,968 | 6.9374% | 6.0442 | BASELINE_ONLY; NOT PIXEL PASS |
| General | en | dark | 15,591 | 8.3406% | 7.5599 | BASELINE_ONLY; NOT PIXEL PASS |
| Memory cleaning | en | dark | 22,639 | 12.1110% | 9.7176 | BASELINE_ONLY; NOT PIXEL PASS |
| Appearance | en | dark | 20,491 | 10.9619% | 7.9519 | BASELINE_ONLY; NOT PIXEL PASS |
| Tray icon | en | dark | 16,924 | 9.0537% | 7.4759 | BASELINE_ONLY; NOT PIXEL PASS |
| Advanced | en | dark | 14,351 | 7.6772% | 7.0284 | BASELINE_ONLY; NOT PIXEL PASS |
| General | zh-CN | dark | 92,961 | 49.7304% | 98.4368 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |
| Memory cleaning | zh-CN | dark | 134,622 | 72.0173% | 142.9720 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |
| Appearance | zh-CN | dark | 99,753 | 53.3638% | 98.8558 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |
| Tray icon | zh-CN | dark | 98,770 | 52.8380% | 96.8158 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |
| Advanced | zh-CN | dark | 89,743 | 48.0089% | 89.7188 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |

Summary by bucket:

- Light English: 7.17%–12.10% changed, MAE 6.12–8.53.
- Light zh-CN: 6.20%–12.44% changed, MAE 6.04–9.95.
- Dark English: 7.68%–12.11% changed, MAE 7.03–9.72.
- Dark zh-CN: 48.01%–72.02% changed, MAE 89.72–142.97. The Windows 3.5.2
  dark zh-CN captures render Chinese navigation labels but **English content
  labels** (for example `General configuration:` and `Always on top`), while
  Linux dark zh-CN renders Chinese content. The delta therefore includes a
  semantic language mismatch in addition to drawing differences; it is not a
  direct same-text pixel comparison.

## Main window baseline

| Locale | Theme | Windows | Linux | Verdict |
|---|---|---|---|---|
| en | light | 352×407 | 337×415 | DIMENSION_MISMATCH; NOT PIXEL PASS |
| zh-CN | light | 352×407 | 337×415 | DIMENSION_MISMATCH; NOT PIXEL PASS |
| en | dark | 352×407 | 337×415 | DIMENSION_MISMATCH; NOT PIXEL PASS |
| zh-CN | dark | 352×407 | absent from P2C artifact | DIMENSION_MISMATCH; NOT PIXEL PASS |

The Linux main capture is `337×415` after stripping the 5 px CSD shadow
margins (46 px header bar + `337×369` canvas); the X11 toplevel itself is
`347×425`. The Windows main window capture is `352×407` including its DWM
frame, so the two full-window images still differ in size and no same-size
full-window pixel metric is claimed. The side-by-side pair is saved in the
comparison directory as baseline evidence. Menus, tray popup/menu, clean
confirmation and result dialogs are not included in this baseline: Windows
tray and clean dialogs remain blocked by the reference script's
safety/UI Automation constraints, and Linux menu captures include the full
window rather than a popup-only crop.

## What this baseline establishes and what remains open

Established:

- Fresh official Windows 3.5.2 reference captures are reproducible from a
  GitHub Actions Windows runner through the opt-in workflow
  `.github/workflows/windows-ui-reference.yml`.
- All five settings pages have paired Windows/Linux client-area crops in both
  languages and both themes, with recorded hashes and comparison images.
- After the X11 CSD geometry correction the production canvas matches the
  documented targets (`337×369` main, `558×335` settings), and the Linux
  settings deltas drop to 6.20%–12.44% in light mode and 7.68%–12.11% in dark
  English. The dark zh-CN bucket remains dominated by the Windows
  mixed-language behavior.
- The Linux production capture pipeline adds a 46 px GTK CSD headerbar and
  strips the 5 px shadow margins; the X11 toplevel is `347×425` main /
  `568×391` settings, while the saved screenshots are `337×415` / `558×381`.

Still open / not claimed:

- Full-page pixel parity remains **NOT PASS**; no 2 px whole-window or
  whole-page acceptance threshold was applied or met.
- Font metrics, text ink boxes, control raster samples and geometry remain
  separate from these full-page deltas; see the historical
  `docs/P2C-3_VISUAL_FIDELITY_REPORT.md` and `docs/UI-PARITY-STATUS.md`.
- Main-window client-area alignment (Windows main window includes DWM frame
  and a different menu height), dark zh-CN semantic parity, menu/tray popup
  captures, and clean confirmation/result dialog captures are not covered by
  this baseline.
- No release artifact was rebuilt or republished; `v0.4.0-beta.2` remains
  unchanged.
