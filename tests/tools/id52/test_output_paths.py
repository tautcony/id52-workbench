import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools._id52 import preview
from tools.analysis.paths import BUILD, PREVIEW, translation_output
from tools.analysis.research import pcode


class PreviewPathsTests(unittest.TestCase):
    def test_steps_resolve_intermediates_within_selected_directory(self):
        out = Path("experiment")
        for step, fn, extra in [
            ("patch", "cmd_patch", []),
            ("render", "cmd_render", ["--injected"]),
            ("render-real", "cmd_render_real", []),
            ("regress", "cmd_regress", []),
            ("glyphsheet", "cmd_glyphsheet", []),
        ]:
            with self.subTest(step=step), patch.object(preview, fn) as run:
                preview.main([step, "--out", str(out), *extra])
                args = run.call_args.args[0]
                self.assertEqual(args.components, out / "components")
                self.assertEqual(args.mapping, out / "glyphs.json")
                if step == "render-real":
                    self.assertEqual(args.patched_dir, out / "pack_input")
                else:
                    self.assertEqual(args.patched, out / "component4.patched.bin")

    def test_explicit_inputs_take_priority(self):
        with patch.object(preview, "cmd_patch") as run:
            preview.main(["--out", "dest", "patch", "--components", "stock",
                          "--mapping", "custom.json", "--patched", "custom.bin"])
            args = run.call_args.args[0]
            self.assertEqual((args.out, args.components, args.mapping, args.patched),
                             tuple(map(Path, ("dest", "stock", "custom.json", "custom.bin"))))

    def test_pipeline_and_verify_use_same_workspace(self):
        with patch.object(preview, "run_preview") as run:
            preview.main(["--no-open"])
            run.assert_called_with(show=False, output=PREVIEW)
            preview.main(["verify", "--out", "experiment"])
            run.assert_called_with(verify=True, output=Path("experiment"))

    def test_render_inputs_and_reference_follow_work_dir(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            work = Path(tmp).resolve()
            for n in (1, 4):
                (work / f"component{n}.patched.bin").write_bytes(bytes([n]))
            glyphs = work / "p1_render"
            glyphs.mkdir()
            (glyphs / "text.bin").touch()
            with patch.object(pcode, "prepare") as prepare, patch("tools.analysis.research.glyphs.render_frame") as render:
                pcode.render_main(["--backend", "emu", "--work-dir", str(work)])
            prepare.assert_called_once_with(bytes([1]), bytes([4]), 0, patch=work / "patch.json", glyph_dir=glyphs)
            render.assert_called_once_with(work / "components/component1.bin", bytes([4]), glyphs / "spec.txt",
                                           glyphs / "emu_text.bin", glyphs / "text.bin")

    def test_translation_output_by_source(self):
        self.assertEqual(translation_output(Path("stock/radio.v2.dat")), BUILD / "translations/radio.v2")
        self.assertNotIn("..", translation_output(Path("...dat")).parts)

    def test_frame_png_creates_parent(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp, contextlib.redirect_stdout(io.StringIO()):
            raw = Path(tmp) / "frame.bin"
            raw.write_bytes(bytes(pcode.FB_SIZE))
            dest = Path(tmp) / "nested/frame.png"
            pcode.frame_png_main([str(raw), str(dest)])
            self.assertTrue(dest.read_bytes().startswith(b"\x89PNG"))
