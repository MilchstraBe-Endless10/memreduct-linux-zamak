# UI Pixel Baseline — Windows 3.5.2 vs Linux (Issue #3)

Date: 2027-01-02

This report records a fresh, reproducible pixel baseline for the current Linux
production UI against the official Windows Mem Reduct 3.5.2 release. It is a
measurement baseline, **not** a pixel-parity pass: every settings-page pair is
`BASELINE_ONLY; NOT PIXEL PASS`, and the main window remains
`DIMENSION_MISMATCH; NOT PIXEL PASS`.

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
- **Linux production reference**: GitHub Actions main run
  [53259767123](https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/actions/runs/53259767123)
  (`p2c-settings-xvfb`, artifact `18450272945`) plus the matching production
  main capture from the P2B lane (`production-main-initial.png` was not used;
  English light main is `production-settings-main-before.png` from the P2C
  artifact). The P2C artifact source hashes match the current UI source:
  `src/main.zm` `ff4ac21c…`, `src/settings_ui.zm` `0a4a9b65…`,
  `src/settings_resources.zm` `44ace20f…`, `src/ui_geometry.zm`
  `b170ba0a…`.
  - Linux production settings captures are `558×381`: GTK CSD headerbar at the
    top plus the `558×335` client canvas. The comparator crops the bottom
    `558×335` rows so the canvas is compared with the Windows client area.
  - Linux main captures are `337×415` (GTK headerbar plus `337×369` canvas).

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
| General | en | light | 33,606 | 17.9779% | 11.1359 | BASELINE_ONLY; NOT PIXEL PASS |
| Memory cleaning | en | light | 46,839 | 25.0570% | 13.7019 | BASELINE_ONLY; NOT PIXEL PASS |
| Appearance | en | light | 40,254 | 21.5343% | 12.4949 | BASELINE_ONLY; NOT PIXEL PASS |
| Tray icon | en | light | 36,331 | 19.4356% | 10.4693 | BASELINE_ONLY; NOT PIXEL PASS |
| Advanced | en | light | 30,735 | 16.4420% | 9.7368 | BASELINE_ONLY; NOT PIXEL PASS |
| General | zh-CN | light | 30,324 | 16.2221% | 11.0485 | BASELINE_ONLY; NOT PIXEL PASS |
| Memory cleaning | zh-CN | light | 45,873 | 24.5402% | 14.2170 | BASELINE_ONLY; NOT PIXEL PASS |
| Appearance | zh-CN | light | 38,408 | 20.5467% | 13.2987 | BASELINE_ONLY; NOT PIXEL PASS |
| Tray icon | zh-CN | light | 34,502 | 18.4572% | 11.0740 | BASELINE_ONLY; NOT PIXEL PASS |
| Advanced | zh-CN | light | 28,748 | 15.3790% | 8.9053 | BASELINE_ONLY; NOT PIXEL PASS |
| General | en | dark | 30,850 | 16.5035% | 19.3304 | BASELINE_ONLY; NOT PIXEL PASS |
| Memory cleaning | en | dark | 40,749 | 21.7991% | 22.1840 | BASELINE_ONLY; NOT PIXEL PASS |
| Appearance | en | dark | 37,478 | 20.0492% | 20.8042 | BASELINE_ONLY; NOT PIXEL PASS |
| Tray icon | en | dark | 34,548 | 18.4818% | 19.5502 | BASELINE_ONLY; NOT PIXEL PASS |
| Advanced | en | dark | 28,831 | 15.4234% | 18.4519 | BASELINE_ONLY; NOT PIXEL PASS |
| General | zh-CN | dark | 95,399 | 51.0346% | 90.8015 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |
| Memory cleaning | zh-CN | dark | 137,714 | 73.6714% | 135.0550 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |
| Appearance | zh-CN | dark | 103,383 | 55.3057% | 91.7413 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |
| Tray icon | zh-CN | dark | 101,916 | 54.5209% | 89.4316 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |
| Advanced | zh-CN | dark | 90,871 | 48.6123% | 81.1681 | BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS |

Summary by bucket:

- Light English: 16.44%–25.06% changed, MAE 9.74–13.70.
- Light zh-CN: 15.38%–24.54% changed, MAE 8.91–14.22.
- Dark English: 15.42%–21.80% changed, MAE 18.45–22.18.
- Dark zh-CN: 48.61%–73.67% changed, MAE 81.17–135.06. The Windows 3.5.2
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

The current Windows main window is 15 px wider and 8 px shorter than the Linux
GTK CSD window, so no same-size full-window pixel metric is claimed. The
side-by-side pair is still saved in the comparison directory as baseline
evidence. Menus, tray popup/menu, clean confirmation and result dialogs are
not included in this baseline: Windows tray and clean dialogs remain blocked
by the reference script's safety/UI Automation constraints, and Linux menu
captures include the full window rather than a popup-only crop.

## What this baseline establishes and what remains open

Established:

- Fresh official Windows 3.5.2 reference captures are reproducible from a
  GitHub Actions Windows runner through the opt-in workflow
  `.github/workflows/windows-ui-reference.yml`.
- All five settings pages have paired Windows/Linux client-area crops in both
  languages and both themes, with recorded hashes and comparison images.
- Light-mode deltas are in the 15–25% range; dark English is 15–22%; the
  dark zh-CN delta is dominated by the Windows mixed-language behavior.
- The Linux production capture pipeline currently adds a 46 px GTK CSD
  headerbar, and the main-window outer geometry does not match Windows
  (337×415 vs 352×407).

Still open / not claimed:

- Full-page pixel parity remains **NOT PASS**; no 2 px whole-window or
  whole-page acceptance threshold was applied or met.
- Font metrics, text ink boxes, control raster samples and geometry remain
  separate from these full-page deltas; see the historical
  `docs/P2C-3_VISUAL_FIDELITY_REPORT.md` and `docs/UI-PARITY-STATUS.md`.
- Main-window client-area alignment, dark zh-CN semantic parity, menu/tray
  popup captures, and clean confirmation/result dialog captures are not
  covered by this baseline.
- No release artifact was rebuilt or republished; `v0.4.0-beta.2` remains
  unchanged.
