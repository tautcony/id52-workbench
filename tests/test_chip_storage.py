import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from emu.core.faci import CODE, COMMAND, DATA, REG
from emu.core.storage import Mounts
from emu.hardware.onchip.gpio import GPIO_BASE, PORTG
from emu.runtime.monitor import storage_bytes, storage_map
from emu.runtime.session import EmuSession
from tests.test_snapshot import _make_rom


class ChipStorageTests(unittest.TestCase):
    def make(self, mounts=None, ext=b""):
        with patch.object(EmuSession, "_run_steps"):
            return EmuSession(_make_rom(), ext, mounts=mounts)

    def test_fstatr_big_endian_polling(self):
        mem = self.make().mem
        status = REG + 0x80
        self.assertEqual(mem.read_u32(status), 0x8000)
        self.assertEqual(mem.read_u16(status + 2), 0x8000)
        self.assertEqual([mem.read_u8(status + i) for i in range(4)], [0, 0, 0x80, 0])
        mem.write_u8(COMMAND, 0xD0)
        self.assertEqual(mem.read_u8(status + 2), 0xC0)

    def test_guest_swrr_restarts_from_flash(self):
        session = self.make()
        cpu = session.cpu
        cpu.pc = 0x7D342
        cpu.r[14] = 0x800C2
        for i, byte in enumerate(bytes.fromhex("f8e901a5 2e00")):
            session.mem.write_u8((cpu.pc + i) ^ 3, byte)
        session.mem.write_u16(0x800C2, 0xA500)
        session._run_steps(10)
        self.assertIsNot(session.cpu, cpu)
        self.assertEqual(session.system.software_resets, 1)
        self.assertEqual(session.cpu.pc, 0xFFE00000)
        session._run_steps(10)
        self.assertEqual(session.cpu.pc, 0xFFE00002)

    def test_faci_modes_writeback_fetch_and_snapshot(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            root = Path(directory)
            paths = {k: root / k for k in ("rx-code", "rx-data")}
            session = self.make(Mounts(outputs=paths))
            mem = session.mem
            mem.write_u16(REG + 0x84, 0xAA80)
            mem.write_u32(REG + 0x30, DATA)

            def send(*commands):
                for cmd in commands:
                    mem.write_u8(COMMAND, cmd)

            send(0x20, 0xD0)
            self.assertTrue(mem.read_u32(REG + 0x80) & 0x4000)
            send(0x50)
            mem.write_u8(0x8C296, 1)
            send(0xE8, 2)
            mem.write_u16(COMMAND, 0x1234)
            snap = session.save_snapshot()
            mem.write_u16(COMMAND, 0xABCD)
            send(0xD0)
            self.assertEqual(mem.read_u32(DATA), 0x1234ABCD)
            session.load_snapshot(snap)
            self.assertEqual(mem.read_u32(DATA), 0xFFFFFFFF)
            mem.write_u16(COMMAND, 0x5678)
            send(0xD0)
            mem.write_u16(REG + 0x84, 0xAA00)
            mem.write_u16(REG + 0x84, 0xAA01)
            for address in (CODE, 0xFFE00000):
                mem.write_u32(REG + 0x30, address)
                send(0x20, 0xD0, 0xE8, 128)
                for _ in range(128):
                    mem.write_u16(COMMAND, 0x1234)
                send(0xD0)
                self.assertEqual(session.cpu._f8(address), 0x34)
                self.assertEqual(mem.read_u32(address), 0x12341234)
            restarted = self.make(Mounts(inputs=paths))
            self.assertEqual(restarted.mem.read_u32(DATA), 0x12345678)
            self.assertEqual(restarted.cpu._f8(CODE), 0x34)
            self.assertEqual(restarted.cpu._f8(0xFFE00000), 0x34)

    def test_flash_counters_survive_reset(self):
        session = self.make()
        code = session.chips["rx-code"]
        data = session.chips["rx-data"]
        initial = code.reads
        session.cpu.step()
        session.mem.read_u16(CODE)
        session.mem.read_u32(DATA)
        self.assertEqual((code.reads, data.reads), (initial + 3, 4))
        session._reset(boot_steps=0)
        rows = {row["id"]: row for row in storage_map(session)}
        self.assertEqual(rows["rx-code"]["read"], initial + 7)
        self.assertEqual(rows["rx-data"]["read"], 4)
        self.assertEqual(code.reads, initial + 7)

    def test_topology_uses_whole_parallel_chip(self):
        session = self.make(ext=b"\xff" * 0x1000000)
        session.chips["parallel"].path = Path("parallel.bin")
        session.nor_path = Path("opening.bin")
        for page in (0, 1):
            session.mem.nor_page = page
            row = next(r for r in storage_map(session) if r["id"] == "parallel")
            self.assertEqual(row["output"], "parallel.bin")
            self.assertEqual(row["size"], 0x2000000)
            self.assertNotIn(" = ", row["mapping"])
            self.assertEqual(len(storage_bytes(session, "parallel")), row["size"])

    def test_parallel_window_and_spi(self):
        session = self.make(ext=b"\x55" * 0x1000000)
        m = session.mem
        base = m.EXT_FLASH_BASE
        self.assertEqual(m.read_u8(base), 0x55)
        m.write_u8(GPIO_BASE + PORTG, 0x10)
        m.write_u8(GPIO_BASE + 0x20 + PORTG, 0x10)
        self.assertEqual(m.read_u8(base), 255)
        for off, value in [(0xAAA, 0xAA), (0x554, 0x55), (0, 0x25), (0, 0), (0, 0xABCD), (0, 0x29)]:
            m.write_u16(base + off, value)
        self.assertEqual(m.read_u16(base), 0xABCD)
        spi = session.spiflash

        def command(*args):
            spi._start_command()
            for v in args:
                spi._spi_tx_byte(v)
            spi._end_command()

        command(6)
        command(2, 4, 0, 0, 0x55)
        self.assertEqual(spi.data[0x40000], 0x55)
        self.assertEqual(spi.data[0], 255)
        command(3, 4, 0, 0, 0, 0)
        rows = {row["id"]: row for row in storage_map(session)}
        self.assertEqual((rows["spi"]["read"], rows["spi"]["written"]), (2, 1))
        self.assertEqual((rows["parallel"]["read"], rows["parallel"]["written"]), (4, 2))
        snap = session.save_snapshot()
        command(3, 4, 0, 0, 0)
        command(6)
        command(0x20, 4, 0, 0)
        self.assertEqual((spi.chip.reads, spi.chip.written), (3, 4097))
        self.assertEqual(spi.data[0x40000], 255)
        m.write_u8(GPIO_BASE + 0x20 + PORTG, 0)
        self.assertEqual(m.read_u16(base), 0x5555)
        session.load_snapshot(snap)
        self.assertEqual((spi.chip.reads, spi.chip.written), (2, 1))
        self.assertEqual(session.chips["parallel"].reads, 4)
        self.assertEqual(m.read_u16(base), 0xABCD)
        self.assertEqual(spi.data[0x40000], 0x55)

    def test_mounts_and_ram(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            p = Path(directory) / "ram"
            p.write_bytes(b"A" * 0x200000)
            s = self.make(Mounts(inputs={"sram": p}))
            self.assertEqual(s.mem.read_u8(0x071FFFFF), 65)
            self.assertEqual(s.mem.read_u8(0x07200000), 0)
            self.assertEqual({r["id"]: r for r in storage_map(s)}["sram"]["size"], 0x200000)

    def test_eeprom_physical_views(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            a, b = Path(directory) / "a", Path(directory) / "b"
            a.write_bytes(b"A" * 0x20000)
            b.write_bytes(b"B" * 0x20000)
            s = self.make(Mounts(inputs={"ic31": a}, outputs={"ic32": b}))
            self.assertEqual(s.eeprom[:128], b"A" * 64 + b"B" * 64)
            s.eeprom_dev._write_buf = [(0x20001, 0x55)]
            s.eeprom_dev._commit_write_buf()
            self.assertEqual(s.eeprom[65], 0x55)
            self.assertEqual(storage_bytes(s, "ic32"), b.read_bytes())
            self.assertEqual(storage_bytes(s, "ic31"), a.read_bytes())
