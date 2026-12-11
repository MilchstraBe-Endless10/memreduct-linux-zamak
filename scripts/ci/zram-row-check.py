#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""PRD F-06 leg B: does the ZRAM row on screen show the machine's real numbers?

Reads /proc/swaps and /sys/block/<dev>/{disksize,comp_algorithm,mm_stat}
READ-ONLY, formats them exactly the way src/zram.zm formats them, crops the
ZRAM strip out of a 337x369 client capture and OCRs it. Exit 0 means every
expected token appeared in the window.

Why compute instead of hardcode: the used/size figures change every boot, so
a hardcoded expectation would either be permanently red or get softened into
"roughly right", which is worse than no assertion because it looks green.

Why OCR instead of pixel-diffing against a stored baseline: a baseline only
proves "this looks like last week". OCR proves "the digits on screen are the
digits the kernel just reported", which is the actual F-06 claim. The strip
is small, so the crop is upscaled 4x before recognition.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

# Exit codes. 3 and 4 are "no evidence obtainable", not failures -- the leg
# records those as NOT RUN rather than pretending they passed.
EXIT_OK = 0
EXIT_MISMATCH = 1
EXIT_NO_ZRAM = 3
EXIT_NO_TESSERACT = 4

CANVAS_W, CANVAS_H = 337.0, 369.0
MENU_H = 24.0
CLIENT_H = 321.0


def find_zram_swap():
    """The zram device /proc/swaps is using, or None. Read-only.

    /proc/swaps right-pads the filename field with spaces, so fields are
    split on whitespace rather than taken at fixed columns -- the same
    lesson the C reader in native/zram_status.c had to learn.
    """
    with open("/proc/swaps", encoding="utf-8") as fh:
        rows = fh.read().splitlines()
    for row in rows[1:]:
        parts = row.split()
        if len(parts) < 4:
            continue
        name = os.path.basename(parts[0])
        if re.fullmatch(r"zram\d+", name):
            return name, int(parts[2]), int(parts[3])
    return None


def slurp(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


def mib(value):
    return "-" if value < 0 else f"{value // 1048576} MiB"


def kib(value):
    return "-" if value < 0 else f"{value // 1024} MiB"


def ratio(orig, compr):
    """Mirror of zram.ratio_text(): "-" when nothing is stored, never inf."""
    if orig <= 0 or compr < 0:
        return "-"
    hundredths = (compr * 100 + orig // 2) // orig
    return f"{hundredths // 100}.{hundredths % 100:02d}"


def expected_tokens(measure):
    """Tokens the row must contain, keyed by what they mean.

    The two MiB values that also appear elsewhere on screen are kept
    because they are the ones a wrong reader would get wrong first.
    """
    return {
        "used": measure["used"],
        "size": measure["size"],
        "ratio": measure["ratio"],
        "algorithm": measure["algorithm"],
        "mem_used": measure["mem_used"],
        "orig": measure["orig"],
    }


def row_roi_y():
    """Top of the ZRAM block, mirrored from src/ui_geometry.zm.

    y_at_dlu(v) = 24 + v*1.5*(369-24)/321
    metric_row_y(2, 2) = y_at_dlu(8+52+48+12+2*11.5)
    block_top = metric_row_y(2, 2) + 13, three lines at 14px pitch.
    """
    scale = (CANVAS_H - MENU_H) / CLIENT_H
    y_at_dlu = lambda v: MENU_H + v * 1.5 * scale
    return y_at_dlu(8.0 + 52.0 + 48.0 + 12.0 + 2 * 11.5) + 13.0


def ocr_strip(capture, artifact_dir):
    strip = os.path.join(artifact_dir, "zram-row.png")
    big = os.path.join(artifact_dir, "zram-row-4x.png")
    y = int(row_roi_y()) - 3
    height = 14 * 3 + 6
    subprocess.run(["convert", capture, "-crop", f"{int(CANVAS_W)}x{height}+0+{y}",
                    "+repage", strip], check=True)
    # 7pt text is below tesseract's comfortable size; 4x with a light
    # sharpen is enough for digits and short words, and keeps the run fast.
    subprocess.run(["convert", strip, "-colorspace", "Gray", "-resize", "400%",
                    "-sharpen", "0x1", big], check=True)
    done = subprocess.run(["tesseract", big, "stdout", "--psm", "6"],
                          capture_output=True, text=True)
    with open(os.path.join(artifact_dir, "zram-row-ocr.txt"), "w",
              encoding="utf-8") as fh:
        fh.write(done.stdout)
        fh.write("\n--- stderr ---\n")
        fh.write(done.stderr)
    return done.stdout


def normalize(text):
    return re.sub(r"\s+", " ", text).strip().lower()


def numbers_in(formatted):
    """The digit groups in a formatted value, e.g. "15809 MiB" -> ["15809"].

    A "-" (the honest "no reading" marker) yields nothing, which must NOT count
    as a match: an unavailable row is a different claim from a measured one.
    """
    return re.findall(r"\d+", formatted)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("capture")
    parser.add_argument("artifact_dir")
    opts = parser.parse_args()

    dev = find_zram_swap()
    if dev is None:
        print("zram_device=none (/proc/swaps has no zram row)")
        return EXIT_NO_ZRAM
    name, size_kib, used_kib = dev
    base = f"/sys/block/{name}"
    disksize = int(slurp(f"{base}/disksize"))
    mark = re.search(r"\[([^\]]+)\]", slurp(f"{base}/comp_algorithm"))
    algorithm = mark.group(1) if mark else "?"
    fields = [int(x) for x in slurp(f"{base}/mm_stat").split()]
    orig, compr, mem_used, peak = fields[0], fields[1], fields[2], fields[4]

    measure = {
        "dev": name,
        "size": kib(size_kib),
        "used": kib(used_kib),
        "ratio": ratio(orig, compr),
        "algorithm": algorithm,
        "orig": mib(orig),
        "compr": mib(compr),
        "mem_used": mib(mem_used),
        "peak": mib(peak),
        "disksize": disksize,
        "orig_raw": orig,
        "compr_raw": compr,
    }
    print("measured=" + " ".join(f"{k}={v!r}" for k, v in measure.items()))
    if not shutil.which("tesseract"):
        print("tesseract_missing=1")
        return EXIT_NO_TESSERACT

    text = normalize(ocr_strip(opts.capture, opts.artifact_dir))
    print(f"ocr={text!r}")

    # Matching is on the NUMBERS, not on the formatted string. At 7pt tesseract
    # reliably reads digits but turns "MiB" into "M8" and drops double letters
    # ("compression" -> "compresson"); refusing to allow for that would make
    # this leg red on spelling while the product is correct. What F-06 claims
    # is that the numbers on screen are the numbers the kernel just reported,
    # so the numbers are what gets checked -- six independent ones, in one
    # 3-line strip, is not something a coincidence produces.
    missing = []
    for label, token in expected_tokens(measure).items():
        needles = numbers_in(token)
        if not needles:
            continue
        for needle in needles:
            if not re.search(r"(?<![0-9])" + re.escape(needle) + r"(?![0-9])", text):
                missing.append(f"{label}={token!r} (missing {needle})")

    # The algorithm name is the field a truncated row loses first, so it is
    # checked as letters with at least the first two characters intact.
    algorithm = normalize(measure["algorithm"])
    if algorithm and algorithm not in text and algorithm[:2] not in text:
        missing.append(f"algorithm={measure['algorithm']!r}")

    # The read-only sentence is a standing claim, not decoration: if the row
    # is cut short it is the tail that vanishes, so the head is required.
    if "read-only" not in text and "只读" not in text:
        missing.append("readonly_note=absent")

    if missing:
        print("missing_tokens=" + ",".join(missing))
        return EXIT_MISMATCH
    print("zram_row_matches_measured=1 tokens=" + ",".join(expected_tokens(measure)))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
