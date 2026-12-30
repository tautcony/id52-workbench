import unittest

from tests.tools.apps.test_sd_loader import SdLoaderHarness
from tools.apps import app_hub, nes
from tools.apps.nes import abi, bus, video
from tools.apps.nes.cpu import FAULT, HIGH, NT, NT2, OAM, PATTERNS, RAM, instructions
from tools.apps.nes.demo import demo_rom
from tools.apps.sd_loader.sd_app_tui import verify_app_disassembly


class Harness(SdLoaderHarness):
    def __init__(self):
        super().__init__()
        app, m = nes.build_nes_app()
        self.m = m
        self.b = m["bss_va"]
        for i, x in enumerate(abi.unpack_sd_app(app)[1]):
            self.mem.write_u8(abi.APP_LOAD_BASE + i, x)
        self.lines = []
        self.screen = bytearray(256 * 240 * 2)
        self.reads = []
        self.seeks = 0

    def _handle_stubs(self, cpu):
        if cpu.pc == app_hub.BASE + self.p.fn_fs_read_submit:
            self.reads.append(cpu.r[3])
        if cpu.pc == app_hub.BASE + self.p.fn_fs_lseek_submit:
            self.seeks += 1
        if (
            cpu.pc == app_hub.BASE + self.p.fn_11023d
            and cpu.r[1] == 16
            and cpu.r[4] == self.mem.read_u32(self.sym["host_api"] + abi.API_LCD_BUF_ADDR)
            and cpu.r[2] == 256
        ):
            x, y = self.mem.read_u16(cpu.r[3]), self.mem.read_u16(cpu.r[3] + 2)
            if x != 32 or y not in range(20, 260, 16):
                raise AssertionError((x, y))
            off = (y - 20) * 512
            self.screen[off : off + 8192] = self.mem.read_bytes(cpu.r[4], 8192)
            self.lines.append((cpu.r[1], cpu.r[2], y, self.mem.read_u16(cpu.r[4])))
        return super()._handle_stubs(cpu)

    def invoke(self, name, **args):
        if name != "key":
            args["r1"] = self.sym["host_api"]
        return self.call_addr(abi.APP_LOAD_BASE + self.m["off_on_" + name], max_steps=14000000, **args).r[1]

    def fault(self):
        return self.mem.read_u32(self.b + FAULT)


class NesTests(unittest.TestCase):
    def test_package(self):
        app, m = nes.build_nes_app()
        self.assertEqual(len(instructions()), 151)
        self.assertEqual(abi.validate_app_for_host(app), abi.ERR_NONE)
        self.assertEqual(verify_app_disassembly(abi.unpack_sd_app(app)[1], m["code_len"]), [])

    def test_demo(self):
        h = Harness()
        h.files[nes.ROM_PATH] = demo_rom()
        self.assertEqual(h.invoke("enter"), 0)
        self.assertEqual(h.fault(), 0)
        h.invoke("render")
        self.assertEqual(h.fault(), 0)
        self.assertEqual([line[2] for line in h.lines], list(range(20, 260, 16)))
        self.assertEqual(h.lines[0], (16, 256, 20, 0x025D))
        self.assertEqual(h.mem.read_u8(OAM + 3), 124)
        self.assertEqual(h.invoke("key", r3=2), 1)
        h.invoke("render")
        self.assertEqual(h.fault(), 0)
        self.assertEqual(h.mem.read_u8(OAM + 3), 128)
        self.assertEqual(h.invoke("key", r3=4), 2)
        h.invoke("exit")
        self.assertFalse(h._open_files)

    def test_errors(self):
        for rom, code in ((None, 3), (b"bad", 2), (demo_rom()[:-1], 4)):
            h = Harness()
            if rom:
                h.files[nes.ROM_PATH] = rom
            h.invoke("enter")
            h.invoke("render")
            self.assertEqual(h.fault(), code)
            h.invoke("exit")
            self.assertFalse(h._open_files)

    def test_combo_edges(self):
        h = Harness()
        h.files[nes.ROM_PATH] = demo_rom()
        h.invoke("enter")
        h.invoke("key", r2=2, r3=2)
        self.assertEqual(h.mem.read_u32(h.b + nes.PENDING), 0x81)
        h.invoke("key", r1=1)
        self.assertEqual(h.mem.read_u32(h.b + nes.PENDING), 0x83)
        h.invoke("exit")

    def test_firmware_matrix_read_only(self):
        h = Harness()
        keys = nes.KEY_PROFILES[0xFFF01A80]
        h.files[nes.ROM_PATH] = demo_rom()
        h.mem.write_u8(0x4B21A, ord("3"))
        h.mem.write_u32(0x4BE2A, 0x40000002)
        h.invoke("enter")
        self.assertEqual(h.mem.read_u32(h.b + nes.KEYS), keys)
        for rows, pad in (
            ([1, 2, 2, 0], 0x83),  # MODE + ENT + RIGHT
            ([0, 0, 2, 4], 0x81),  # MAIN + RIGHT
            ([0, 0, 2, 0], 0x80),
            ([3, 0, 0, 0], 0x42),  # MODE + LEFT on one row
            ([0, 0, 0, 0], 0),
        ):
            for i, value in enumerate(rows):
                h.mem.write_u8(keys + i, value)
            h.invoke("render")
            self.assertEqual(h.mem.read_u32(h.b + nes.PAD), pad)
            self.assertEqual(h.mem.read_bytes(keys, 4), bytes(rows))
        h.invoke("exit")
        self.assertEqual(h.mem.read_u32(0x4BE2A), 0x40000002)

    def test_sql_independent_of_matrix(self):
        h = Harness()
        h.files[nes.ROM_PATH] = demo_rom()
        h.invoke("enter")
        keys = h.mem.read_u32(h.b + nes.KEYS)
        for side, right, pad in (
            (0, 2, 0x80),
            (1, 2, 0x81),
            (0, 2, 0x80),
            (1, 2, 0x81),
            (1, 0, 1),
            (8, 0, 0),  # PWR is not SQL.
        ):
            h.mem.write_u8(keys - 1, side)
            h.mem.write_u8(keys + 2, right)
            h.invoke("render")
            self.assertEqual(h.mem.read_u32(h.b + nes.PAD), pad)
        h.invoke("exit")

    def test_held_and_released(self):
        h = Harness()
        h.files[nes.ROM_PATH] = demo_rom()
        h.invoke("enter")
        self.assertFalse(h._open_files)
        h.invoke("render")
        scan = h.p.g2048_key_ram + (0x4BE1F - 0x4BD67)
        self.assertEqual(h.mem.read_u32(h.b + nes.KEYS), scan)
        h.mem.write_u8(scan + 2, 2)
        h.invoke("key", r3=2)
        for n in (1, 2):
            h.invoke("render")
            self.assertEqual(h.mem.read_u8(OAM + 3), (124 + 4 * n * nes.BATCH_SIZE) & 255)
        h.mem.write_u8(scan + 2, 0)
        h.invoke("render")
        self.assertEqual(h.mem.read_u8(OAM + 3), (124 + 8 * nes.BATCH_SIZE) & 255)
        self.assertEqual(h.reads, [16, 16384, 8192])
        self.assertEqual(h.seeks, 0)
        h.invoke("exit")

    def test_nrom256_resident_banks_and_cpu(self):
        # Execute code at both $C000 and $D000 in the upper bank,
        # return through the emulated stack and read through a RAM mirror.
        prg = bytearray(32768)
        code = bytes.fromhex("a9 7f 18 69 01 08 68 85 01 20 00 d0 ad 02 08 85 03 4c 11 c0")
        prg[16384 : 16384 + len(code)] = code
        prg[0x5000:0x5005] = bytes.fromhex("a9 42 85 02 60")
        prg[-4:-2] = bytes.fromhex("00 c0")
        h = Harness()
        patterns = bytes(range(256)) * 32
        h.files[nes.ROM_PATH] = b"NES\x1a\x02\x01" + bytes(10) + prg + patterns
        for addr in (NT2 - 1, OAM + 256, HIGH - 1, HIGH + 16384):
            h.mem.write_u8(addr, 0x5A)
        h.invoke("enter")
        for addr in (NT2 - 1, OAM + 256, HIGH - 1, HIGH + 16384):
            self.assertEqual(h.mem.read_u8(addr), 0x5A)
        self.assertFalse(h._open_files)
        self.assertEqual(h.mem.read_bytes(HIGH, 16384), prg[16384:])
        self.assertEqual(h.mem.read_bytes(PATTERNS, 8192), patterns)
        del h.files[nes.ROM_PATH]
        h.invoke("render")
        self.assertEqual(h.fault(), 0)
        self.assertEqual(h.reads, [16, 16384, 16384, 8192])
        self.assertEqual(h.seeks, 0)
        self.assertEqual(h.mem.read_bytes(h.b + RAM + 1, 3), bytes.fromhex("f4 42 42"))
        h.invoke("exit")
        self.assertFalse(h._open_files)

    def test_mapper_and_opcode_rejection(self):
        for offset, value, code in ((6, 16, 2), (4, 3, 2), (16, 2, 1)):
            h = Harness()
            rom = bytearray(demo_rom())
            rom[offset] = value
            h.files[nes.ROM_PATH] = bytes(rom)
            h.invoke("enter")
            h.invoke("render")
            self.assertEqual(h.fault(), code)
            h.invoke("exit")
            self.assertFalse(h._open_files)

    def test_split_operand_at_bank_boundary(self):
        h = Harness()
        prg = bytearray(32768)
        # $BFFE JMP $C010. The second address byte is in the upper bank.
        prg[0x3FFE:0x4001] = bytes.fromhex("4c 10 c0")
        prg[0x4010:0x4017] = bytes.fromhex("a9 53 85 11 4c 14 c0")
        prg[-4:-2] = bytes.fromhex("fe bf")
        h.files[nes.ROM_PATH] = b"NES\x1a\x02\x01" + bytes(10) + prg + bytes(8192)
        h.invoke("enter")
        h.invoke("render")
        self.assertEqual(h.fault(), 0)
        self.assertEqual(h.mem.read_u8(h.b + RAM + 17), 0x53)
        h.invoke("exit")

    def test_score_band_and_quick_release(self):
        h = Harness()
        rom = bytearray(demo_rom())
        rom[16:19] = bytes.fromhex("4c 00 80")
        # NMI increments the tile at $2042, in the second 16-line band.
        nmi = bytes.fromhex("a9 20 8d 06 20 a9 42 8d 06 20 e6 00 a5 00 8d 07 20 40")
        rom[272 : 272 + len(nmi)] = nmi
        h.files[nes.ROM_PATH] = bytes(rom)
        h.invoke("enter")
        h.mem.write_u32(h.b + bus.CTRL, 128)
        h.mem.write_u32(h.b + bus.MASK, 8)
        h.invoke("render")
        keys = h.mem.read_u32(h.b + nes.KEYS)
        for quick, count in ((0, 4), (1, 1), (0, 4)):
            h.mem.write_u8(keys + 3, quick)
            h.lines.clear()
            before = h.mem.read_u8(h.b + NT + 66)
            h.invoke("render")
            self.assertEqual(h.mem.read_u8(h.b + NT + 66), before + nes.BATCH_SIZE)
            self.assertEqual([line[2] for line in h.lines], [36] * count)
            self.assertEqual(h.mem.read_u32(h.b + nes.PAD), 0)
        h.mem.write_u32(h.b + bus.SCROLL_Y, 1)
        h.lines.clear()
        h.invoke("render")
        self.assertEqual(len(h.lines), 15 * nes.BATCH_SIZE // nes.DRAW_EVERY)
        h.invoke("exit")

    def test_sprite_behind_opaque_background(self):
        h = Harness()
        rom = bytearray(demo_rom())
        rom[16:19] = bytes.fromhex("4c 00 80")
        h.files[nes.ROM_PATH] = bytes(rom)
        h.invoke("enter")
        h.mem.write_u32(h.b + bus.MASK, 24)
        h.mem.write_u32(h.b + bus.SCROLL_X, 3)
        h.mem.write_u8(h.b + bus.PAL + 19, 32)
        # Alternating opaque and transparent pixels have identical background RGB.
        h.mem.write_bytes(PATTERNS, bytes([0xAA] * 8 + [0] * 8 + [255] * 16))
        h.mem.write_bytes(OAM, bytes([15, 1, 0x20, 5]) + bytes([255]) * 252)
        h.invoke("render")
        start = (16 * 256 + 5) * 2
        self.assertEqual(h.screen[start : start + 16], (video.PALETTE[:2] + video.PALETTE[64:66]) * 4)
        h.invoke("exit")

    def test_fine_scroll_and_sprite_clipping(self):
        h = Harness()
        rom = bytearray(demo_rom())
        rom[16:19] = bytes.fromhex("4c 00 80")
        h.files[nes.ROM_PATH] = bytes(rom)
        h.invoke("enter")
        h.mem.write_bytes(h.b + bus.PAL, bytes(range(32)))
        h.mem.write_u32(h.b + bus.MASK, 24)
        h.mem.write_u32(h.b + bus.SCROLL_X, 253)
        h.mem.write_u32(h.b + bus.SCROLL_Y, 237)
        h.mem.write_u32(h.b + bus.MIRROR, 1)
        h.mem.write_bytes(h.b + NT, bytes(1024))
        h.mem.write_bytes(NT2, bytes([1]) * 960 + bytes([255]) * 64)
        # Alternating two-bit indices, and a full sprite at the right edge
        # crossing the boundary between successive LCD bands.
        h.mem.write_bytes(PATTERNS, bytes(16) + bytes([0x55]) * 8 + bytes([0x33]) * 8 + bytes([255]) * 16)
        h.mem.write_bytes(OAM, bytes([12, 2, 0, 253]) + bytes([255]) * 252)
        h.invoke("render")
        expected = bytearray()
        for y in range(240):
            for x in range(256):
                index = (x - 3) % 4 if x >= 3 else 0
                if index:
                    index += 12
                if 13 <= y < 21 and x >= 253:
                    index = 19
                expected.extend(video.PALETTE[index * 2 : index * 2 + 2])
        self.assertEqual(h.screen, expected)
        h.invoke("exit")
