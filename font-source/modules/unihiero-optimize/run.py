"""Keep the original sfnt and replace only smaller Egyptian outlines."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from fontTools.pens.areaPen import AreaPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._g_l_y_f import Glyph, GlyphCoordinates, dropImpliedOnCurvePoints
from fontTools.ttLib.tables.ttProgram import Program


def candidate(contours):
    glyph = Glyph()
    glyph.numberOfContours = len(contours)
    glyph.coordinates = GlyphCoordinates()
    glyph.flags = bytearray()
    glyph.endPtsOfContours = []
    glyph.program = Program()
    for contour in contours:
        for x, y, flag in contour:
            glyph.coordinates.append((x, y))
            glyph.flags.append(flag)
        glyph.endPtsOfContours.append(len(glyph.flags) - 1)
    return glyph


def area(glyph, glyf):
    pen = AreaPen(None)
    glyph.draw(pen, glyf)
    return pen.value


def update(font, output, ids):
    pending = set(ids)
    glyf = font["glyf"]
    changed = 0
    with output.open(encoding="utf-8") as stream:
        for line in stream:
            gid, contours = json.loads(line)
            pending.remove(gid)
            if not contours or any(len(c) < 3 for c in contours):
                continue
            name = font.getGlyphName(gid)
            old = glyf[name]
            new = candidate(contours)
            new.recalcBounds(glyf)
            if any(abs(getattr(old, k) - getattr(new, k)) > 2
                   for k in ("xMin", "xMax", "yMin", "yMax")):
                continue
            if len(new.compile(glyf)) < len(old.compile(glyf)):
                before = area(old, glyf)
                if not before or abs(area(new, glyf) / before - 1) > 0.01:
                    continue
                glyf[name] = new
                changed += 1
    if pending:
        raise ValueError("Incomplete optimization")
    print(f"Replaced {changed}/{len(ids)} eligible outlines")


# OFL reserved font name. Leave attribution, copyright and license records intact.
DISTRIBUTION_NAMES = {
    1: "UFS Egyptian",
    3: "UFS Egyptian Regular 2.1.0",
    4: "UFS Egyptian Regular",
    6: "UFSEgyptian-Regular",
    16: "UFS Egyptian",
    18: "UFS Egyptian Regular",
    21: "UFS Egyptian",
    25: "UFSEgyptian",
}


def rename_for_distribution(font):
    for record in font["name"].names:
        if record.nameID in DISTRIBUTION_NAMES:
            record.string = DISTRIBUTION_NAMES[record.nameID].encode(record.getEncoding())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--options-json", required=True, type=Path)
    args = parser.parse_args()
    options = json.loads(args.options_json.read_text(encoding="utf-8"))
    tolerance = options.pop("simplify", 1.5)
    if options or type(tolerance) not in (int, float) or not 0 <= tolerance <= 2:
        raise ValueError("Expected only simplify in [0, 2]")
    with TTFont(args.input, recalcTimestamp=False) as font:
        if "glyf" not in font or "fvar" in font:
            raise ValueError("Expected static UniHieroglyphica-Regular")
        ids = [i for i, g in enumerate(font.getGlyphOrder())
               if font["glyf"][g].numberOfContours > 0]
        with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
            plan = Path(tmp) / "plan.json"
            result = Path(tmp) / "outlines.jsonl"
            plan.write_text(json.dumps([ids, tolerance]), encoding="utf-8")
            subprocess.run(["fontforge", "-lang=py", "-script",
                            Path(__file__).with_name("optimize_glyph.py"),
                            args.input, plan, result], check=True)
            update(font, result, ids)
        for name in font.getGlyphOrder():
            glyph = font["glyf"][name]
            glyph.removeHinting()
            if glyph.numberOfContours > 0:
                dropImpliedOnCurvePoints(glyph)
        font["head"].flags &= ~0x18
        for tag in ("LTSH", "hdmx", "VDMX", "DSIG", "fpgm", "prep", "cvt "):
            if tag in font:
                del font[tag]
        rename_for_distribution(font)
        font.save(args.output)
        with TTFont(args.output) as final:
            for key in (1, 4, 6):
                if final["name"].getDebugName(key) != DISTRIBUTION_NAMES[key]:
                    raise ValueError(f"Invalid distribution name ID {key}")
            for tag in ("cmap", "GSUB", "GPOS", "GDEF", "kern", "hmtx"):
                if tag in font and final.getTableData(tag) != font.getTableData(tag):
                    raise ValueError(f"Unexpected change to {tag}")


if __name__ == "__main__":
    main()
