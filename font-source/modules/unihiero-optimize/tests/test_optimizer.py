import json
from pathlib import Path
import sys
import tempfile
import unittest

from fontTools.ttLib import TTFont, newTable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import candidate, rename_for_distribution, update


class OptimizerTest(unittest.TestCase):
    def test_guards_and_replacement(self):
        font = TTFont()
        font.setGlyphOrder(["base", "shift", "loss"])
        font["glyf"] = glyf = newTable("glyf")
        glyf.glyphs = {}
        glyf.glyphOrder = font.getGlyphOrder()
        square = [[0, 0, 1], [100, 0, 1], [100, 100, 1], [0, 100, 1]]
        for name in font.getGlyphOrder():
            glyph = candidate([[square[0], [50, 0, 1], *square[1:]]])
            glyph.recalcBounds(glyf)
            glyf[name] = glyph
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out"
            rows = [[0, [square]], [1, [[[x+5, y, f] for x, y, f in square]]],
                    [2, [square[:3]]]]
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            update(font, path, [0, 1, 2])
        self.assertEqual([len(glyf[n].coordinates) for n in font.getGlyphOrder()], [4, 5, 5])

    def test_missing_outline(self):
        font = TTFont()
        font["glyf"] = newTable("glyf")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty"
            path.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                update(font, path, [1])

    def test_distribution_names(self):
        font = TTFont()
        names = font["name"] = newTable("name")
        for platform in [(1, 0, 0), (3, 1, 1033)]:
            for key in (0, 1, 3, 4, 6, 13, 16, 18):
                names.setName("UniHieroglyphica", key, *platform)
        rename_for_distribution(font)
        for record in names.names:
            if record.nameID in (0, 13):
                self.assertEqual(record.toUnicode(), "UniHieroglyphica")
            else:
                self.assertNotIn("UniHieroglyphica", record.toUnicode())
        self.assertEqual(names.getDebugName(6), "UFSEgyptian-Regular")
