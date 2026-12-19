import json
import sys

import fontforge


def optimize(glyph, tolerance):
    glyph.simplify(0.1, ("mergelines", "choosehv"), 0.1, 0.1, 0)
    glyph.simplify(tolerance, ("mergelines", "smoothcurves", "removesingletonpoints"),
                   0.3, 0, 0.5)
    glyph.canonicalContours()
    glyph.canonicalStart()
    glyph.correctDirection()
    glyph.simplify(tolerance, ("mergelines", "smoothcurves"), 0.3, 0, 0.5)
    glyph.round()


def main(source, plan, output):
    with open(plan, encoding="utf-8") as stream:
        ids, tolerance = json.load(stream)
    pending = set(ids)
    font = fontforge.open(source)
    with open(output, "w", encoding="utf-8") as stream:
        for glyph in font.glyphs():
            gid = glyph.originalgid
            if gid not in pending:
                continue
            pending.remove(gid)
            optimize(glyph, tolerance)
            layer = glyph.foreground
            if not layer.is_quadratic or any(not c.closed for c in layer):
                raise ValueError(f"Unexpected outline in glyph {gid}")
            contours = [[[round(p.x), round(p.y), int(p.on_curve)] for p in c]
                        for c in layer]
            print(json.dumps([gid, contours]), file=stream)
    font.close()
    if pending:
        raise ValueError(f"FontForge missed {len(pending)} glyphs")


if __name__ == "__main__":
    main(*sys.argv[1:])
