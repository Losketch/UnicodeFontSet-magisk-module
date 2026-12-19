"""Merge overlaps in static outlines and validate the serialized result."""

import argparse
import json
from pathlib import Path

import pathops
from fontTools.ttLib import TTFont
from fontTools.ttLib.removeOverlaps import removeOverlaps, skPathFromGlyph


def metadata(font):
    order = font.getGlyphOrder()
    return {
        "glyph order": order,
        "count": font["maxp"].numGlyphs,
        "UPM": font["head"].unitsPerEm,
        "Unicode cmap": [(t.platformID, t.platEncID, t.format, t.language, t.cmap,
                          getattr(t, "uvsDict", None))
                         for t in font["cmap"].tables if t.isUnicode()],
        "best cmap": font.getBestCmap(),
        "advances": {t: [font[t][g][0] for g in order] for t in ("hmtx", "vmtx") if t in font},
        "layout": {t for t in ("GDEF", "GSUB", "GPOS", "BASE", "JSTF", "kern", "MATH") if t in font},
        "names": [(n.nameID, n.platformID, n.platEncID, n.langID, n.toUnicode())
                  for n in font["name"].names],
    }


def check_outlines(before, after):
    original, result = before.getGlyphSet(), after.getGlyphSet()
    changed = 0
    max_shift = max_error = 0
    for name in before.getGlyphOrder():
        a, b = (skPathFromGlyph(name, glyphs) for glyphs in (original, result))
        if list(a) == list(b):
            continue
        changed += 1
        if not len(a) or not len(b):
            raise ValueError(f"{name}: empty outline changed")
        shift = max(abs(x-y) for x, y in zip(a.bounds, b.bounds))
        if shift > 2:
            raise ValueError(f"{name}: bounds moved by {shift}")
        # Compare nonzero filled areas and interior samples separately. A boolean
        # XOR of almost coincident curves is numerically unstable in PathOps.
        ink = pathops.simplify(a).area
        error = abs(ink - pathops.simplify(b).area) / max(ink, 1)
        left, bottom, right, top = a.bounds
        for i in range(32):
            x = left + (right - left) * (i + 0.5) / 32
            for j in range(32):
                y = bottom + (top - bottom) * (j + 0.5) / 32
                if a.contains((x, y)) == b.contains((x, y)):
                    continue
                # Allow sub-unit rounding at boundaries, never a missing interior.
                if all(a.contains((x+dx, y+dy)) != b.contains((x+dx, y+dy))
                       for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                    raise ValueError(f"{name}: fill changed near {(x, y)}")
        if error > 0.01:
            raise ValueError(f"{name}: fill difference {error:.4%}")
        max_shift, max_error = max(max_shift, shift), max(max_error, error)
    print(f"changed={changed} max_bounds_shift={max_shift:g} max_fill_difference={max_error:.5%}")


def process(source, output, options):
    if not isinstance(options, dict) or options.keys() - {"backend"} or options.get("backend", "pathops") != "pathops":
        raise ValueError("only backend=pathops is supported")
    with TTFont(source, recalcTimestamp=False) as font:
        if "fvar" in font or "CFF2" in font or not ("CFF " in font or "glyf" in font):
            raise ValueError("expected static CFF or glyf outlines")
        removeOverlaps(font, removeHinting=False, ignoreErrors=False, removeUnusedSubroutines=True)
        font.save(output)
    with TTFont(source) as before, TTFont(output) as after:
        saved = metadata(after)
        for key, value in metadata(before).items():
            if saved[key] != value:
                raise ValueError(f"{key} changed")
        check_outlines(before, after)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("--input", "--output", "--options-json"):
        parser.add_argument(key, required=True, type=Path)
    args = parser.parse_args()
    if args.output.is_symlink() or (args.output.exists() and args.input.samefile(args.output)):
        parser.error("output must not alias input")
    process(args.input, args.output, json.loads(args.options_json.read_text(encoding="utf-8")))
