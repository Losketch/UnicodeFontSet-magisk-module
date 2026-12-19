import sys
import tempfile
import unittest
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.removeOverlaps import skPathFromGlyph

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import process


class Overlaps(unittest.TestCase):
    def test_merge_and_keep_counter(self):
        pen = TTGlyphPen(None)
        for left, bottom, right, top in [(0, 0, 500, 600), (400, 0, 800, 600), (300, 100, 100, 500)]:
            pen.moveTo((left, bottom))
            pen.lineTo((left, top))
            pen.lineTo((right, top))
            pen.lineTo((right, bottom))
            pen.closePath()
        builder = FontBuilder(1000, isTTF=True)
        builder.setupGlyphOrder([".notdef", "counter"])
        builder.setupCharacterMap({65: "counter"})
        builder.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "counter": pen.glyph()})
        builder.setupHorizontalMetrics({n: (900, 0) for n in (".notdef", "counter")})
        builder.setupHorizontalHeader(ascent=800, descent=-200)
        builder.setupNameTable({"familyName": "Overlap", "styleName": "Regular"})
        builder.setupOS2()
        builder.setupPost()
        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp)/"in.ttf", Path(tmp)/"out.ttf"
            builder.save(source)
            with TTFont(source) as font:
                self.assertEqual(font["glyf"]["counter"].numberOfContours, 3)
            process(source, output, {})
            with TTFont(output) as font:
                self.assertEqual(font["glyf"]["counter"].numberOfContours, 2)
                shape = skPathFromGlyph("counter", font.getGlyphSet())
                self.assertTrue(shape.contains((450, 300)))
                self.assertFalse(shape.contains((200, 300)))
                self.assertEqual(shape.area, 400000)

    def test_bad_options(self):
        for options in ({"backend": "other"}, {"extra": True}):
            with self.assertRaises(ValueError):
                process(None, None, options)
