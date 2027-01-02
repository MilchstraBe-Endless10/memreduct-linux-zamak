#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture-side pixel baseline comparison for Windows 3.5.2 vs Linux.

This is a measurement tool, not a pass/fail gate: it records exact client-area
pixel deltas for the five settings pages (light/dark, English/zh-CN) and notes
main-window geometry differences. It requires ImageMagick (magick or convert)
and the artifacts produced by the Windows reference workflow and P2C lane.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import re
import shutil
import subprocess
from pathlib import Path

CONVERT = shutil.which("magick") or shutil.which("convert")
IDENTIFY = shutil.which("identify")
PAGES = ("general", "memory", "appearance", "tray", "advanced")
LOCALES = (("en", "English"), ("zh", "zh-CN"))
SETTINGS_RE = re.compile(
    r"settings geometry outer=(\d+)x(\d+) client=(\d+)x(\d+).*?"
    r"client_origin_in_window=(\d+),(\d+)"
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(cmd: list[str], allow_failure: bool = False) -> str:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 and not allow_failure:
        raise RuntimeError(f"{' '.join(cmd)} failed: {result.stderr.strip()}")
    return (result.stdout + result.stderr).strip()


def dimensions(path: Path) -> tuple[int, int]:
    width, height = run([IDENTIFY, "-format", "%w %h", str(path)]).split()
    return int(width), int(height)


def crop(source: Path, width: int, height: int, x: int, y: int, destination: Path) -> None:
    run([CONVERT, str(source), "-crop", f"{width}x{height}+{x}+{y}", "+repage", str(destination)])


def pixel_metrics(reference: Path, actual: Path) -> tuple[int, float, float, int]:
    width, height = dimensions(reference)
    if dimensions(actual) != (width, height):
        raise ValueError(f"size mismatch: {reference.name} vs {actual.name}")
    count_text = run([
        CONVERT, str(reference), str(actual), "-alpha", "off",
        "-compose", "difference", "-composite", "-threshold", "0",
        "-format", "%[fx:round(mean*w*h)]", "info:",
    ])
    changed = int(float(count_text))
    stats = run([
        CONVERT, str(reference), str(actual), "-alpha", "off",
        "-compose", "difference", "-composite",
        "-format", "%[fx:mean*255] %[fx:maxima*255]", "info:",
    ]).split()
    mean_abs = float(stats[0])
    max_channel = int(round(float(stats[1])))
    return changed, changed * 100.0 / (width * height), mean_abs, max_channel


def parse_windows_settings(result_file: Path) -> tuple[int, int, int, int, int, int]:
    match = SETTINGS_RE.search(result_file.read_text(encoding="utf-8-sig", errors="replace"))
    if not match:
        raise ValueError("Windows result.txt lacks settings client geometry")
    return tuple(int(value) for value in match.groups())  # type: ignore[return-value]


def compare_pair(
    reference: Path,
    actual: Path,
    output_dir: Path,
    stem: str,
    manifest: list[tuple[str, str]],
) -> dict[str, object]:
    width, height = dimensions(reference)
    if dimensions(actual) != (width, height):
        raise ValueError(f"{stem}: expected {width}x{height}, got {dimensions(actual)}")
    changed, percent, mean_abs, max_channel = pixel_metrics(reference, actual)
    side = output_dir / f"side-by-side-{stem}.png"
    overlay = output_dir / f"overlay-50-{stem}.png"
    difference = output_dir / f"difference-{stem}.png"
    run([CONVERT, str(reference), str(actual), "+append", str(side)])
    run([CONVERT, str(reference), str(actual), "-compose", "blend", "-define", "compose:args=50", "-composite", str(overlay)])
    run([
        CONVERT, str(reference), str(actual), "-alpha", "off",
        "-compose", "difference", "-composite", "-auto-level", str(difference),
    ])
    for path in (reference, actual, side, overlay, difference):
        manifest.append((path.name, sha256(path)))
    return {
        "changed_pixels": changed,
        "total_pixels": width * height,
        "changed_percent": f"{percent:.4f}",
        "mean_abs_channel": f"{mean_abs:.4f}",
        "max_channel": max_channel,
        "width": width,
        "height": height,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--windows-dir", required=True, type=Path)
    parser.add_argument("--linux-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    if not CONVERT or not IDENTIFY:
        raise SystemExit("ImageMagick convert/magick and identify are required")

    windows_dir = args.windows_dir
    linux_dir = args.linux_dir
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    outer_w, outer_h, client_w, client_h, origin_x, origin_y = parse_windows_settings(
        windows_dir / "result.txt"
    )
    manifest: list[tuple[str, str]] = []
    rows: list[dict[str, object]] = []

    for theme in ("light", "dark"):
        for locale_key, locale_label in LOCALES:
            for page_index, page_name in enumerate(PAGES):
                windows_name = f"windows-native-settings-{page_index}-{locale_label}"
                if theme == "dark":
                    windows_name += "-dark"
                windows_source = windows_dir / (windows_name + ".png")
                linux_source = linux_dir / f"production-settings-{page_index}-{locale_key}"
                if theme == "dark":
                    linux_source = linux_dir / f"production-settings-{page_index}-{locale_key}-dark.png"
                else:
                    linux_source = linux_dir / f"production-settings-{page_index}-{locale_key}.png"
                if not windows_source.is_file() or not linux_source.is_file():
                    raise FileNotFoundError(f"missing pair for {page_name} {locale_key} {theme}")
                if dimensions(windows_source) != (outer_w, outer_h):
                    raise ValueError(f"unexpected Windows size for {windows_source.name}")
                linux_w, linux_h = dimensions(linux_source)
                if linux_w != client_w or linux_h < client_h:
                    raise ValueError(f"unexpected Linux size for {linux_source.name}: {linux_w}x{linux_h}")
                # The Linux production capture includes the GTK CSD headerbar at
                # the top; the client canvas is the bottom client_h rows.
                linux_y = linux_h - client_h
                stem = f"settings-{page_name}-{locale_key}-{theme}"
                windows_client = output_dir / f"windows-client-{stem}.png"
                linux_client = output_dir / f"linux-client-{stem}.png"
                crop(windows_source, client_w, client_h, origin_x, origin_y, windows_client)
                crop(linux_source, client_w, client_h, 0, linux_y, linux_client)
                metrics = compare_pair(windows_client, linux_client, output_dir, stem, manifest)
                notes = ""
                verdict = "BASELINE_ONLY; NOT PIXEL PASS"
                if theme == "dark" and locale_key == "zh":
                    verdict = "BASELINE_ONLY; WINDOWS_DARK_ZH_MIXED_LANGUAGE; NOT PIXEL PASS"
                    notes = ("Windows 3.5.2 dark zh-CN capture shows Chinese navigation but English "
                             "content labels; Linux shows Chinese content; delta includes semantic mismatch")
                rows.append({
                    "suite": "settings",
                    "page": page_name,
                    "locale": locale_key,
                    "theme": theme,
                    "windows_file": windows_source.name,
                    "linux_file": linux_source.name,
                    "client_size": f"{client_w}x{client_h}",
                    "windows_sha256": sha256(windows_source),
                    "linux_sha256": sha256(linux_source),
                    "verdict": verdict,
                    "notes": notes,
                    **metrics,
                })

    main_pairs = (
        ("en", "light", "windows-native-main-en.png", "production-settings-main-before.png"),
        ("zh", "light", "windows-native-main-zh-CN.png", "production-main-zh.png"),
        ("en", "dark", "windows-native-main-English-dark.png", "production-main-dark-en.png"),
        ("zh", "dark", "windows-native-main-zh-CN-dark.png", None),
    )
    for locale_key, theme, windows_name, linux_name in main_pairs:
        windows_source = windows_dir / windows_name
        if not windows_source.is_file():
            raise FileNotFoundError(windows_source)
        if linux_name is None:
            rows.append({
                "suite": "main",
                "page": "main",
                "locale": locale_key,
                "theme": theme,
                "windows_file": windows_name,
                "linux_file": "MISSING_LINUX_CAPTURE",
                "client_size": f"{dimensions(windows_source)[0]}x{dimensions(windows_source)[1]}",
                "windows_sha256": sha256(windows_source),
                "linux_sha256": "",
                "changed_pixels": "",
                "total_pixels": "",
                "changed_percent": "",
                "mean_abs_channel": "",
                "max_channel": "",
                "verdict": "DIMENSION_MISMATCH; NOT PIXEL PASS",
                "notes": "Linux dark zh-CN main capture is absent from the P2C artifact",
            })
            continue
        linux_source = linux_dir / linux_name
        if not linux_source.is_file():
            raise FileNotFoundError(linux_source)
        win_w, win_h = dimensions(windows_source)
        lin_w, lin_h = dimensions(linux_source)
        verdict = "BASELINE_ONLY; NOT PIXEL PASS" if (win_w, win_h) == (lin_w, lin_h) else "DIMENSION_MISMATCH; NOT PIXEL PASS"
        row = {
            "suite": "main",
            "page": "main",
            "locale": locale_key,
            "theme": theme,
            "windows_file": windows_name,
            "linux_file": linux_name,
            "client_size": f"windows={win_w}x{win_h} linux={lin_w}x{lin_h}",
            "windows_sha256": sha256(windows_source),
            "linux_sha256": sha256(linux_source),
            "changed_pixels": "",
            "total_pixels": "",
            "changed_percent": "",
            "mean_abs_channel": "",
            "max_channel": "",
            "verdict": verdict,
            "notes": ("" if (win_w, win_h) == (lin_w, lin_h) else
                      f"full-window sizes differ: Windows {win_w}x{win_h} vs Linux {lin_w}x{lin_h}; no pixel metric"),
        }
        if (win_w, win_h) == (lin_w, lin_h):
            metrics = compare_pair(windows_source, linux_source, output_dir, f"main-{locale_key}-{theme}", manifest)
            row.update(metrics)
        else:
            side = output_dir / f"side-by-side-main-{locale_key}-{theme}.png"
            run([CONVERT, str(windows_source), str(linux_source), "+append", str(side)])
            manifest.extend((path.name, sha256(path)) for path in (windows_source, linux_source, side))
        rows.append(row)

    fields = [
        "suite", "page", "locale", "theme", "windows_file", "linux_file", "client_size",
        "width", "height", "changed_pixels", "total_pixels", "changed_percent",
        "mean_abs_channel", "max_channel", "windows_sha256", "linux_sha256", "verdict", "notes",
    ]
    csv_path = output_dir / "pixel-baseline.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    manifest.append((csv_path.name, sha256(csv_path)))
    manifest_path = output_dir / "manifest-sha256.txt"
    with manifest_path.open("w", encoding="utf-8") as stream:
        for name, digest in sorted(set(manifest)):
            stream.write(f"{digest}  {name}\n")
    print(f"WROTE {csv_path} rows={len(rows)}")
    for row in rows:
        print(
            f"{row['suite']} {row['page']} {row['locale']} {row['theme']} "
            f"{row['verdict']} changed={row.get('changed_percent', '')}% "
            f"mae={row.get('mean_abs_channel', '')}"
        )


if __name__ == "__main__":
    main()
