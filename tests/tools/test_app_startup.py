import unittest
from unittest.mock import patch

from emu import MemoryBus, RxCpu
from tools.analysis.paths import FIXTURES
from tools.apps import app_hub, fw_resolve


class AppStartupTests(unittest.TestCase):
    def test_inspect_rejects_stale_boot_marker(self):
        root = FIXTURES / "122"
        c1 = bytearray((root / "component1.bin").read_bytes())
        c4 = bytearray((root / "component4.bin").read_bytes())
        app_hub.BundleContext(c1, c4).write_app_table(timestamp=0)
        c4[0xEFFFF0:0xF00000] = b"DX3867 V3.31.01 "
        components = [("main", c1), ("sub", b""), ("dsp", b""), ("nor", c4)]
        report = {"header_versions": [""] * 4 + ["3.31.01"]}
        with patch.object(app_hub.dat, "unpack", return_value=(components, report)):
            with self.assertRaisesRegex(ValueError, "Bank 1 boot markers"):
                app_hub.inspect_dat(root / "component1.bin")

    def test_startup_store_matches_stock(self):
        for version in (122, 123, 125, 126, 127):
            root = FIXTURES / str(version)
            stock = (root / "component1.bin").read_bytes()
            ctx = app_hub.BundleContext(bytearray(stock), bytearray((root / "component4.bin").read_bytes()))
            pc = fw_resolve.BASE + ctx.profile.ss_startup

            def execute(image):
                mem = MemoryBus(bytes(image))
                cpu = RxCpu(mem)
                cpu.pc = pc
                cpu.r[0] = 0x30000
                cpu.r[6] = 0
                cpu.r[14] = 0x40000
                mem.write_u8(0x40000, 0x55)
                for _ in range(100):
                    if cpu.pc == pc + 8:
                        return cpu.r[0], cpu.r[1], cpu.r[14], mem.read_u8(0x40000)
                    cpu.step()
                self.fail("Startup hook did not return")

            expected = execute(stock)
            for install in app_hub.resolve_modules(["screensaver", "mem_scope", "game_2048", "sd_dump", "sd_files"]):
                with self.subTest(version=version, module=install.__module__):
                    install(ctx)
                    self.assertEqual(execute(ctx.comp1), expected)
