import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from emu.core.faci import CODE, COMMAND, DATA, FCU_RAM, FCU_ROM, FCU_SIZE, REG
from emu.core.storage import Mounts
from emu.hardware.onchip.gpio import GPIO_BASE, PORTG
from emu.runtime.monitor import storage_bytes, storage_map
from emu.runtime.session import EmuSession
from tests.emu.runtime.test_snapshot import _make_rom


def _init_faci_fcu(mem) -> None:
    """Perform RX71M FCLK notification and FCU firmware transfer."""
    mem.write_u16(REG + 0xE4, 0x1E3C)  # FPCKAR = 60 MHz
    mem.write_u16(REG + 0x54, 0xC403)  # FCURAME: enable FCU RAM write
    for off in range(0, FCU_SIZE, 4):
        mem.write_u32(FCU_RAM + off, mem.read_u32(FCU_ROM + off))
    mem.write_u16(REG + 0x54, 0xC400)  # FCURAME: close FCU RAM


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
        session.ticks = 142_975
        session.mem.current_tick = 142_975
        session.exec_wall_ms = 1234.5
        rtc_before = session.rtc.now()
        utc_before = session.utc_epoch
        cpu = session.cpu
        cpu.pc = 0x7D342
        cpu.r[14] = 0x800C2
        for i, byte in enumerate(bytes.fromhex("f8e901a5 2e00")):
            session.mem.write_u8((cpu.pc + i) ^ 3, byte)
        # Writing SWRR while PRCR.PRC1=0 must be ignored.
        session.mem.write_u16(0x800C2, 0xA501)
        self.assertEqual(session.system.software_resets, 0)
        # Unlock PRCR.PRC1=1 before guest executes SWRR=0xA501.
        session.mem.write_u16(0x803FE, 0xA502)
        session.mem.write_u16(0x800C2, 0xA500)
        session._run_steps(10)
        self.assertIsNot(session.cpu, cpu)
        self.assertEqual(session.system.software_resets, 1)
        self.assertEqual(session.ticks, 142_975)
        self.assertEqual(session.mem.current_tick, 142_975)
        self.assertEqual(session.exec_wall_ms, 1234.5)
        self.assertEqual(session.utc_epoch, utc_before)
        self.assertEqual(session.rtc.now(), rtc_before)
        self.assertEqual(session.cpu.pc, 0xFFE00000)
        session._run_steps(10)
        self.assertEqual(session.cpu.pc, 0xFFE00002)

    def test_faci_safety_locks_and_fcu_mapping(self):
        session = self.make()
        mem = session.mem

        def send(*commands):
            for cmd in commands:
                mem.write_u8(COMMAND, cmd)

        # FCU RAM writes are ignored when FCURAME is closed; no unmapped accesses recorded.
        mem.write_u32(FCU_RAM, 0xDEADBEEF)
        self.assertEqual(mem.read_u32(FCU_RAM), 0)
        self.assertEqual(mem.unmapped_accesses, [])

        # While FCURAME is open, entering P/E mode is rejected.
        mem.write_u16(REG + 0x54, 0xC403)
        self.assertEqual(mem.read_u16(REG + 0x54), 3)
        mem.write_u16(REG + 0x84, 0xAA01)
        self.assertEqual(mem.read_u16(REG + 0x84), 0)
        mem.write_u16(REG + 0x54, 0xC400)
        self.assertEqual(mem.read_u16(REG + 0x54), 0)

        # Without FPCKAR and FCU transfer, P/E commands lock with CMDLK (0x10).
        mem.write_u8(0x8C296, 1)
        mem.write_u16(REG + 0x84, 0xAA01)
        mem.write_u16(REG + 0x88, 0x5501)
        mem.write_u32(REG + 0x30, CODE)
        send(0x20, 0xD0)
        self.assertEqual(mem.read_u8(REG + 0x10) & 0x10, 0x10)
        send(0x50)
        mem.write_u16(REG + 0x84, 0xAA00)
        # Exiting P/E mode clears FPROTR.
        self.assertEqual(mem.read_u16(REG + 0x88), 0)

        # Initialize FPCKAR + copy FCU firmware ROM -> FCU RAM.
        _init_faci_fcu(mem)
        assert mem.faci is not None
        self.assertTrue(mem.faci.fcu_loaded)
        self.assertEqual(mem.unmapped_accesses, [])

        # Code Flash erase without FPROTR=0x5501 must fail with CMDLK.
        mem.write_u16(REG + 0x84, 0xAA01)
        mem.write_u32(REG + 0x30, CODE)
        send(0x20, 0xD0)
        self.assertEqual(mem.read_u8(REG + 0x10) & 0x10, 0x10)
        send(0x50)

        # Unlocking FPROTR=0x5501 allows Code Flash erase.
        mem.write_u16(REG + 0x88, 0x5501)
        self.assertEqual(mem.read_u16(REG + 0x88), 1)
        send(0x20, 0xD0)
        self.assertEqual(mem.read_u8(REG + 0x10) & 0x10, 0)

        # FASTAT ROMAE/DFLAE write-0-to-clear.
        mem.faci.fastat = 0x88
        mem.write_u8(REG + 0x10, 0x7F)  # clear ROMAE (bit 7), keep DFLAE (bit 3)
        self.assertEqual(mem.read_u8(REG + 0x10) & 0x88, 0x08)
        mem.write_u8(REG + 0x10, 0xF7)  # clear DFLAE
        self.assertEqual(mem.read_u8(REG + 0x10) & 0x88, 0x00)

    def test_faci_modes_writeback_fetch_and_snapshot(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            root = Path(directory)
            paths = {k: root / k for k in ("rx-code", "rx-data")}
            session = self.make(Mounts(outputs=paths))
            mem = session.mem
            _init_faci_fcu(mem)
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
            mem.write_u16(REG + 0x88, 0x5501)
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
        self.assertEqual((code.reads, data.reads), (initial + 2, 4))
        session._reset(boot_steps=0)
        rows = {row["id"]: row for row in storage_map(session)}
        self.assertEqual(rows["rx-code"]["read"], initial + 6)
        self.assertEqual(rows["rx-data"]["read"], 4)
        self.assertEqual(code.reads, initial + 6)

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

    def test_id50_and_plus_headers_overrides_and_topology_segments(self):
        from emu.runtime.images import open_directory
        from emu.utils.firmware import image_diagnostics

        for model, prefix, fw, rx in (
            ("ID-50", b"DX4389 ", b"1.05-000", b"V3.41"),
            ("ID-52 PLUS", b"DX3867 ", b"1.13-000", b"V3.31"),
        ):
            with self.subTest(model=model):
                short_rom = bytearray(b"\xff" * 0x1F8000)
                short_rom[:8] = fw
                short_rom[0x1C:0x28] = prefix + rx
                short_rom[-4:] = (0xFFE08000).to_bytes(4, "big")
                padded = b"\xff" * 0x8000 + bytes(short_rom)
                diag = image_diagnostics(padded)
                self.assertTrue(diag["valid"])
                self.assertEqual((diag["firmware"], diag["rx"]), (fw.decode(), rx.decode()))
                with patch.object(EmuSession, "_run_steps"):
                    s = EmuSession(padded, b"", model=model)
                rows = {r["id"]: r for r in storage_map(s)}
                self.assertEqual(rows["rx-code"]["offset"], 0x208000)
                self.assertEqual(rows["rx-code"]["payload_size"], 0x1F8000)
                self.assertEqual(rows["spi"]["payload_size"], 0x30000 if model == "ID-50" else 0x40000)

        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            root = Path(directory) / "id50"
            root.mkdir()
            (root / "runtime.json").write_text('{"model": "ID-50"}\n', encoding="utf-8")
            (root / "rx-code.bin").write_bytes(b"\xff" * 0x400000)
            (root / "rx-data.bin").write_bytes(b"\xff" * 0x10000)
            (root / "spi.bin").write_bytes(b"\xff" * 0x80000)
            (root / "eeprom.bin").write_bytes(b"\xff" * 0x40000)
            override_rom = Path(directory) / "component1.bin"
            payload = bytearray(b"\xaa" * 0x1F8000)
            payload[:8] = b"1.05-000"
            payload[0x1C:0x28] = b"DX4389 V3.41"
            override_rom.write_bytes(payload)
            device = open_directory(root, rom=override_rom)
            with patch.object(EmuSession, "_run_steps"):
                s = EmuSession(b"", b"", eeprom=device.eeprom, mounts=device.mounts, model=device.model)
            row = next(r for r in storage_map(s) if r["id"] == "rx-code")
            self.assertEqual(row["override"], {"file": "component1.bin", "start": 0x208000, "end": 0x3FFFFF})
            self.assertEqual(s.mem.read_bytes(0xFFE08000, 8), b"1.05-000")
            self.assertEqual(s.mem.read_u8(0xFFE07FFF), 0xFF)
            bad_override = Path(directory) / "too_large.bin"
            bad_override.write_bytes(b"\xff" * 0x200000)
            with self.assertRaises(ValueError):
                open_directory(root, rom=bad_override)

        # Every model derives rx-code layout purely from its BoardModel profile, even on blank ROM.
        for model, expected in (
            ("ID-52", (0x200000, 0x200000)),
            ("ID-52 PLUS", (0x208000, 0x1F8000)),
            ("ID-50", (0x208000, 0x1F8000)),
        ):
            with self.subTest(blank_model=model):
                with patch.object(EmuSession, "_run_steps"):
                    blank = EmuSession(b"\xff" * 0x200000, b"", model=model)
                row = next(r for r in storage_map(blank) if r["id"] == "rx-code")
                self.assertEqual((row["offset"], row["payload_size"]), expected)

    def test_eeprom_sd_counters_and_spi_jedec_id(self):
        with patch.object(EmuSession, "_run_steps"):
            s = EmuSession(_make_rom(), b"", sd_image=bytearray(512 * 1024))
        s.eeprom_dev.reads = 123
        s.eeprom_dev.writes = 45
        assert s.sdhi.card is not None
        s.sdhi.card.reads = 1024
        s.sdhi.card.writes = 512
        snap = s.save_snapshot()
        s._reset(boot_steps=0)
        rows = {r["id"]: r for r in storage_map(s)}
        self.assertEqual((rows["eeprom"]["read"], rows["eeprom"]["written"]), (123, 45))
        self.assertEqual((rows["sd"]["read"], rows["sd"]["written"]), (1024, 512))
        s.eeprom_dev.reads = s.eeprom_dev.writes = 0
        assert s.sdhi.card is not None
        s.sdhi.card.reads = s.sdhi.card.writes = 0
        s.load_snapshot(snap)
        rows = {r["id"]: r for r in storage_map(s)}
        self.assertEqual((rows["eeprom"]["read"], rows["eeprom"]["written"]), (123, 45))
        self.assertEqual((rows["sd"]["read"], rows["sd"]["written"]), (1024, 512))
        spi = s.spiflash
        spi._start_command()
        spi._spi_tx_byte(0x9F)
        jedec = tuple(spi._spi_tx_byte(0xFF) for _ in range(3))
        spi._end_command()
        self.assertEqual(jedec, (0x1C, 0x30, 0x13))
