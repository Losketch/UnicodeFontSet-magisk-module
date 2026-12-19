import contextlib
import hashlib
import io
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/python"))

import font_modules as fm
import prepare_fonts as pf


def fixture():
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder([".notdef", "A"])
    builder.setupCharacterMap({65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((200, 700))
    pen.lineTo((400, 0))
    pen.closePath()
    builder.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "A": pen.glyph()})
    builder.setupHorizontalMetrics({n: (500, 0) for n in (".notdef", "A")})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": "Fixture", "styleName": "Regular"})
    builder.setupOS2()
    builder.setupPost()
    stream = io.BytesIO()
    builder.save(stream)
    return stream.getvalue()


SCRIPT = """
import json, sys, os
from pathlib import Path
i, o, p = map(Path,sys.argv[2::2])
assert sys.argv[1::2] == ['--input','--output','--options-json']
assert all(f.is_absolute() and f.parent == Path.cwd() for f in (i,o,p))
assert not o.exists() and i.suffix == o.suffix == '.ttf'
assert 'UFS_TEST_TOKEN' not in os.environ
opts = json.loads(p.read_text(encoding='utf8'))
"""

CHANGE = """
from fontTools.ttLib import TTFont
f = TTFont(i)
assert f['hmtx']['A'][0] == opts['from']
f['hmtx']['A'] = opts['to'], 0
f.save(o)
"""


class ProcessorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ufs 中文 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "sources.toml"
        self.source = self.root / "asset.ttf"
        self.source.write_bytes(fixture())
        self.args = SimpleNamespace(sources=self.config, variant="cbdt", font_dir=self.root/"out",
                                    licenses_output=self.root/"licenses", env_dir=self.root/"env")
        self.font = self.args.font_dir / "test.ttf"
        self.manifest = self.args.licenses_output / pf.MANIFEST

    def module(self, name, script=CHANGE, runtime="python", timeout=30):
        folder = self.root / "modules" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder/"module.toml").write_text(f"""
schema = 1
id = "{name}"
version = "1.0.0"
runtime = "{runtime}"
description = "fixture"
entrypoint = "run.py"
timeout_seconds = {timeout}
""", encoding="utf8")
        (folder/"README.md").write_text("test")
        (folder/"run.py").write_text(SCRIPT + script, encoding="utf8")
        return folder

    def bind(self, chain="", schema=2, source=None):
        self.config.write_text(f"""schema = {schema}
[[fonts]]
file = "test.ttf"
acquisition = "local"
source_location = "{(source or self.source).as_posix()}"
{chain}
""", encoding="utf8")

    def build(self):
        with contextlib.redirect_stdout(io.StringIO()), patch.dict(os.environ, UFS_TEST_TOKEN="private"):
            pf.prepare(self.args)

    def test_sequence_disable_delete(self):
        from fontTools.ttLib import TTFont
        self.module("first")
        self.module("second")
        raw = self.source.read_bytes()
        self.bind("""processors=[
            {id="first", options={from=500,to=501}},
            {id="second", options={from=501,to=502}},
            {id="first", options={from=502,to=503}}]""")
        self.build()
        with TTFont(self.font) as font:
            self.assertEqual(font["hmtx"]["A"][0], 503)
        self.assertEqual(self.source.read_bytes(), raw)
        shutil.rmtree(self.root/"modules")
        for schema, chain in [(2, ""), (2, "processors=[]"), (1, "")]:
            self.bind(chain, schema)
            with patch("font_modules.execute", side_effect=AssertionError):
                self.build()
            self.assertEqual(self.font.read_bytes(), raw)

    def test_stop_on_second_step(self):
        self.module("first", "o.write_bytes(i.read_bytes())")
        self.module("stop", "sys.exit(17)")
        self.bind('processors=[{id="first"},{id="stop"},{id="first"}]')
        with self.assertRaisesRegex(RuntimeError, r"test.ttf \(cbdt\) step 2 stop@1.0.0 .*exit 17"):
            self.build()
        self.assertFalse(self.font.exists())
        self.assertFalse(self.manifest.exists())

    @unittest.skipUnless(shutil.which("fontforge"), "requires FontForge CLI")
    def test_fontforge(self):
        self.module("ff", "import fontforge\nprint(fontforge.version())\no.write_bytes(i.read_bytes())",
                    runtime="fontforge")
        self.bind('processors=[{id="ff"}]')
        self.build()
        self.assertEqual(self.font.read_bytes(), self.source.read_bytes())

    def test_validation_and_variant_isolation(self):
        for bad in ('processors=1', 'processors=[{id="a",cmd="x"}]', 'processors=[{id="../x"}]',
                    'processors=[{id="A"}]', 'processors=[{id="a",options=[]}]',
                    'processors=[{id="a",options={x=[nan]}}]',
                    'processors=[{id="a",options={x=2001-01-01}}]', 'file2="x"'):
            self.bind(bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(SystemExit, "sources.toml"):
                fm.read_sources(self.config)
        for version in (1, 3, "true"):
            self.bind("processors=[]", version)
            with self.assertRaises(SystemExit):
                fm.read_sources(self.config)
        self.bind('variant="colrv1"\nprocessors=[{id="missing"}]')
        self.assertEqual(fm.make_plan(self.config, "cbdt"), [])
        with self.assertRaises(SystemExit):
            fm.make_plan(self.config, "colrv1")
        self.module("unused")
        self.bind()
        (self.root/"modules/unused/module.toml").write_text("!")
        self.build()

    def test_descriptor_boundary(self):
        folder = self.module("a")
        path = folder/"module.toml"
        valid = path.read_text()
        self.bind('processors=[{id="a"}]')
        for old, new in [("1.0.0", "1.x"), ("30", "true"), ("30", "0"), ("python", "other"),
                         ("run.py", "../run.py"), ("run.py", "/run.py"), ("run.py", "README.md"),
                         ('"a"', '"b"'), ("schema = 1", "schema = true"), ("schema", "unknown")]:
            path.write_text(valid.replace(old, new))
            with self.subTest(new=new), self.assertRaises(SystemExit):
                fm.make_plan(self.config, "cbdt")
        self.module("a", runtime="fontforge")
        (folder/"requirements.txt").touch()
        with self.assertRaisesRegex(SystemExit, "python entry"):
            fm.make_plan(self.config, "cbdt")

    def test_link_escape(self):
        folder = self.module("a")
        self.bind('processors=[{id="a"}]')
        outside = self.root/"outside.py"
        script = folder/"run.py"
        script.rename(outside)
        try:
            script.symlink_to(outside)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaises(SystemExit):
            fm.make_plan(self.config, "cbdt")

    def test_output_conflict_and_legacy(self):
        self.bind()
        self.build()
        stale = self.font.parent/"obsolete.ttf"
        stale.write_bytes(b"old")
        self.bind(schema=1, source=self.font)
        stamp = self.font.stat().st_mtime_ns
        self.build()
        self.assertFalse(stale.exists())
        self.assertEqual(stamp, self.font.stat().st_mtime_ns)
        self.module("a")
        self.bind('processors=[{id="a"}]', source=self.font)
        with self.assertRaisesRegex(ValueError, "overlaps"):
            self.build()
        self.bind()
        self.args.licenses_output = self.root
        with self.assertRaises(ValueError):
            self.build()
        self.assertEqual(self.font.read_bytes(), self.source.read_bytes())

    def test_failed_outputs_preserve_previous_build(self):
        self.bind()
        self.build()
        old = self.manifest.read_bytes()
        self.bind('processors=[{id="bad"}]')
        for body in ["pass", "o.touch()", "o.write_bytes(b'bad')", "o.hardlink_to(i)",
                     "from fontTools.ttLib import TTFont\nf=TTFont(i)\nf.flavor='woff'\nf.save(o)"]:
            self.module("bad", body)
            with self.subTest(body=body), self.assertRaisesRegex(RuntimeError, "font validation"):
                self.build()
            self.assertEqual(self.manifest.read_bytes(), old)
            self.assertEqual(self.font.read_bytes(), self.source.read_bytes())
            self.assertEqual(list(self.args.font_dir.iterdir()), [self.font])
            self.assertEqual(list(self.args.licenses_output.iterdir()), [self.manifest])

    def test_timeout_kills_descendants(self):
        witness = self.root/"escaped"
        work = self.root/"work"
        # Let the grandchild itself confirm startup, even on a loaded runner.
        code = (f"import time,pathlib;pathlib.Path({str(work)!r}).write_text(str(pathlib.Path.cwd()));"
                f"time.sleep(6);pathlib.Path({str(witness)!r}).touch()")
        self.module("slow", f"""
import subprocess,time
subprocess.Popen([sys.executable, '-c', {code!r}])
time.sleep(30)
""", timeout=5)
        self.bind('processors=[{id="slow"}]')
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            self.build()
        self.assertFalse(Path(work.read_text()).exists())
        time.sleep(6.1)
        self.assertFalse(witness.exists())
        self.assertFalse(self.manifest.exists())

    def test_final_replace_failure_invalidates_manifest(self):
        self.bind()
        self.build()
        replace = os.replace

        def fail_last(src, dst):
            if dst == self.manifest:
                raise OSError("disk full")
            replace(src, dst)

        with patch("os.replace", side_effect=fail_last), self.assertRaisesRegex(OSError, "disk full"):
            self.build()
        self.assertFalse(self.manifest.exists())
        self.assertEqual(list(self.args.licenses_output.iterdir()), [])
        self.assertEqual(self.source.read_bytes(), self.font.read_bytes())

    def test_manifest_tampering(self):
        self.module("a", "o.write_bytes(i.read_bytes())")
        self.module("b", "o.write_bytes(i.read_bytes())")
        self.bind('processors=[{id="a",options={z=[1,{x="汉"}],a=true}},{id="b"}]')
        self.build()
        plan = fm.make_plan(self.config, "cbdt")
        header, row = self.manifest.read_text(encoding="utf8").splitlines()
        cells = row.split("\t")
        self.assertIn("REVIEW_REQUIRED", cells)
        self.assertEqual(cells[-2], "a@1.0.0,b@1.0.0")
        canonical = ('[{"id":"a","options":{"a":true,"z":[1,{"x":"汉"}]},"version":"1.0.0"},'
                     '{"id":"b","options":{},"version":"1.0.0"}]')
        self.assertEqual(cells[-1], hashlib.sha256(canonical.encode()).hexdigest())
        for col in range(len(cells)):
            bad = cells.copy()
            bad[col] += "0"
            self.manifest.write_text(header+"\n"+"\t".join(bad)+"\n", encoding="utf8")
            with self.subTest(col=col), self.assertRaises(ValueError):
                pf.check_manifest(self.font.parent, self.manifest.parent, plan, "cbdt")
        self.manifest.write_text(header+"\n"+row+"\n", encoding="utf8")
        self.font.write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            pf.check_manifest(self.font.parent, self.manifest.parent, plan, "cbdt")

    def test_private_versions_offline(self):
        import zipfile
        # Build two tiny, incompatible local wheels. No network or package index.
        base = self.root/"base.txt"
        base.write_text("")
        for name, version in (("a", "1.0"), ("b", "2.0")):
            wheel = self.root/f"ufs_fixture-{version}-py3-none-any.whl"
            dist = f"ufs_fixture-{version}.dist-info/"
            with zipfile.ZipFile(wheel, "w") as z:
                z.writestr("ufs_fixture.py", f"VERSION = '{version}'")
                z.writestr(dist+"METADATA", f"Metadata-Version: 2.1\nName: ufs-fixture\nVersion: {version}\n")
                z.writestr(dist+"WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
                z.writestr(dist+"RECORD", "")
            folder = self.module(name, f"""
import ufs_fixture
assert ufs_fixture.VERSION == '{version}'
assert sys.prefix != sys.base_prefix
o.write_bytes(i.read_bytes())
""")
            (folder/"requirements.txt").write_text("--no-index\n"+wheel.as_uri()+"\n")
        self.bind('processors=[{id="a"},{id="b"},{id="a"}]')
        plan = fm.make_plan(self.config, "cbdt")
        with patch.object(fm, "BASE", base), patch.object(fm, "install_private", wraps=fm.install_private) as install:
            fm.install(plan, self.args.env_dir)
            self.assertEqual(install.call_count, 2)
            self.build()
            (folder/"requirements.txt").write_text("--no-index\n")
            with self.assertRaisesRegex(RuntimeError, "outdated"):
                self.build()

    def test_debug_rejects_input_alias(self):
        args = SimpleNamespace(input=self.source, output=self.source)
        with self.assertRaisesRegex(ValueError, "alias"):
            fm.debug(args)
        args.output = self.root/"another.ttf"
        args.output.hardlink_to(self.source)
        with self.assertRaisesRegex(ValueError, "alias"):
            fm.debug(args)

    def test_remote_sources_and_no_network_at_validation(self):
        self.config.write_text("""schema = 2
[[fonts]]
file = "direct.ttf"
acquisition = "direct"
source_location = "https://example.invalid/direct.ttf"
license = "https://example.invalid/OFL"
[[fonts]]
file = "css.ttf"
acquisition = "google-css"
source_location = "https://example.invalid/css"
license = "https://example.invalid/OFL"
""")
        raw = self.source.read_bytes()
        css = b"src: url(https://example.invalid/resolved.ttf)"
        with patch.object(pf, "fetch", side_effect=[raw, b"OFL", css, raw]) as fetch:
            self.build()
            self.assertEqual(fetch.call_count, 4)
            plan = fm.make_plan(self.config, self.args.variant)
            pf.check_manifest(self.font.parent, self.manifest.parent, plan, self.args.variant)
            self.assertEqual(fetch.call_count, 4)
        self.assertIn("https://example.invalid/resolved.ttf", self.manifest.read_text())
        self.assertEqual((self.font.parent/"css.ttf").read_bytes(), raw)

    def test_staging_validation_failure_preserves_old_files(self):
        self.bind()
        self.build()
        old = self.manifest.read_bytes()
        with patch.object(pf, "check_manifest", side_effect=ValueError("bad staging")):
            with self.assertRaisesRegex(RuntimeError, "pre-publication"):
                self.build()
        self.assertEqual(self.manifest.read_bytes(), old)
        self.assertEqual(self.font.read_bytes(), self.source.read_bytes())

    def test_output_symlink_rejected(self):
        self.module("link", "o.symlink_to(i)")
        self.bind('processors=[{id="link"}]')
        with self.assertRaisesRegex(RuntimeError, "linked|privilege|1314"):
            self.build()
        self.assertFalse(self.font.exists())
