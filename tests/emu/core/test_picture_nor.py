import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from emu.core.nor import END, START
from emu.runtime.session import EmuSession
from tests.emu.runtime.test_snapshot import _make_rom


class PictureNorTests(unittest.TestCase):
    def test_program_reset_restore_and_erase(self):
        with TemporaryDirectory(prefix="id52-test-") as directory:
            path = Path(directory) / "eeprom.bin.nor.bin"
            flash = b"\xff" * END
            session = EmuSession(_make_rom(), flash, nor_path=path)
            base = session.mem.EXT_FLASH_BASE
            sector = base + START

            def unlock():
                session.mem.write_u16(base + 0xAAA, 0xAA)
                session.mem.write_u16(base + 0x554, 0x55)

            session.mem.write_u16(sector, 0)
            self.assertFalse(path.exists())
            unlock()
            session.mem.write_u16(sector, 0x25)
            session.mem.write_u16(sector, 1)
            session.mem.write_u16(sector + 64, 0x1234)
            snapshot = session.save_snapshot()
            session.mem.write_u16(sector + 66, 0x5678)
            session.mem.write_u16(sector, 0)
            self.assertFalse(path.exists())
            session.load_snapshot(snapshot)
            session.mem.write_u16(sector + 66, 0x5678)
            session.mem.write_u16(sector, 0x29)
            info = session.state_dict()["devices"]["nor"]
            self.assertEqual(info["file"], path.name)
            self.assertEqual(info["programmed"], 4)
            self.assertFalse(info["marker"])
            session._reset()
            self.assertEqual(session.mem.read_u32(sector + 64), 0x12345678)
            session = EmuSession(_make_rom(), flash, nor_path=path)
            self.assertEqual(session.mem.read_u32(sector + 64), 0x12345678)
            unlock()
            session.mem.write_u16(base + 0xAAA, 0x80)
            unlock()
            session.mem.write_u16(sector, 0x30)
            self.assertEqual(path.read_bytes(), flash[START:])
