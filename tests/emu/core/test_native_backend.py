import os
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from emu.core import cpu


class NativeBackendTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="id52-test-native-")
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.library = self.directory / "_rxcpu.so"
        for name in ("_rxcpu.c", "_onchip.c", "_onchip.h"):
            shutil.copyfile(Path(cpu.__file__).with_name(name), self.directory / name)
        env = patch.dict(os.environ, ID52_EMU_NO_NATIVE="", CC="cc")
        env.start()
        self.addCleanup(env.stop)

    @unittest.skipUnless(shutil.which("cc"), "requires cc")
    def test_build_reuse_and_rebuild(self):
        built = cpu._load_backend(self.directory)
        self.assertIsNotNone(built.run_until, built.description)
        self.assertTrue(self.library.is_file())
        with patch("subprocess.run") as run:
            cached = cpu._load_backend(self.directory)
            self.assertIsNotNone(cached.run_slice, cached.description)
            run.assert_not_called()
        for name in ("_rxcpu.c", "_onchip.c", "_onchip.h"):
            with self.subTest(name=name):
                source = self.directory / name
                newer = self.library.stat().st_mtime_ns + 1_000_000_000
                os.utime(source, ns=(newer, newer))
                rebuilt = cpu._load_backend(self.directory)
                self.assertIsNotNone(rebuilt.run_slice, rebuilt.description)
                self.assertIn("已重新编译", rebuilt.description)
                os.utime(source, (1, 1))

    def test_failed_build_does_not_use_or_replace_old_library(self):
        self.library.write_bytes(b"old")
        os.utime(self.library, (1, 1))
        with patch("subprocess.run") as run, patch("ctypes.CDLL") as load:
            run.return_value.returncode = 1
            run.return_value.stderr = "compiler error"
            backend = cpu._load_backend(self.directory)
            load.assert_not_called()
        self.assertIsNone(backend.run_slice)
        self.assertIn("compiler error", backend.description)
        self.assertEqual(self.library.read_bytes(), b"old")
        self.assertFalse(list(self.directory.glob(".rxcpu-*")))

    def test_invalid_library(self):
        self.library.write_bytes(b"invalid")
        with patch("subprocess.run") as run:
            backend = cpu._load_backend(self.directory)
            run.assert_not_called()
        self.assertIsNone(backend.run_slice)
        self.assertIn("Python", backend.description)

    def test_missing_compiler(self):
        os.environ["CC"] = str(self.directory / "missing-cc")
        backend = cpu._load_backend(self.directory)
        self.assertIsNone(backend.run_until)
        self.assertIn("missing-cc", backend.description)

    def test_disabled_skips_compiler(self):
        os.environ["ID52_EMU_NO_NATIVE"] = "1"
        with patch("subprocess.run") as run:
            backend = cpu._load_backend(self.directory)
            run.assert_not_called()
        self.assertIsNone(backend.run_slice)
        self.assertIn("ID52_EMU_NO_NATIVE", backend.description)
