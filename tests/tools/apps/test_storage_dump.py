"""Execute generated SD_DUMP instructions against a controlled host API."""

import unittest

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools.apps import storage_dump as dump
from tools.apps.sd_loader import format as abi


def read_string(mem, addr):
    result = bytearray()
    for offset in range(256):
        value = mem.read_u8(addr + offset)
        if not value:
            return result.decode("ascii")
        result.append(value)
    raise AssertionError("Unterminated host string")


class DumpMemory(MemoryBus):
    def __init__(self):
        super().__init__(b"")
        self.fcu_data = bytes(range(256)) * 16
        self.fcu_writes = []

    def read_bytes(self, addr, length):
        if dump.FCU_FW_SRC <= addr < dump.FCU_FW_SRC + len(self.fcu_data):
            start = addr - dump.FCU_FW_SRC
            return self.fcu_data[start:start + length]
        return super().read_bytes(addr, length)

    def write_u16(self, addr, value):
        if addr == dump.FACI_BASE + 0x44:
            self.fcu_writes.append(value & 0xffff)
            return
        super().write_u16(addr, value)


class DumpHarness:
    API = 0x50000
    STUB = 0x51000

    def __init__(self):
        blob, self.info = dump.build_sd_dump_app_with_info()
        _, payload, _ = abi.unpack_sd_app(blob)
        self.mem = DumpMemory()
        self.mem.write_bytes(abi.APP_LOAD_BASE, payload)
        self.bss = self.info["bss_base"]
        self.mem.write_u32(self.bss + dump.OFF_S_API, self.API)
        for name, offset in vars(abi).items():
            if name.startswith("API_FN_") and isinstance(offset, int):
                self.mem.write_u32(self.API + offset, self.STUB + offset)
        self.SD_STATE_ADDR = 0x52000
        self.mem.write_u32(self.API + abi.API_SD_STATE_ADDR, self.SD_STATE_ADDR)
        self.mem.write_u8(self.SD_STATE_ADDR, 0x04)
        self.calls = []
        self.opened_paths = []
        self.drawn = []
        self.drawn_meta = []
        self.writes = []
        self.read_rc = 0
        self.write_rc = 0
        self.write_count = None
        self.omit_write_count = False
        self.close_rc = 0

    def put(self, offset, value):
        self.mem.write_u8(self.bss + offset, value)

    def get(self, offset):
        return self.mem.read_u8(self.bss + offset)

    def select(self, index):
        self.put(dump.OFF_S_FIDX, index)
        self.put(dump.OFF_S_STATE, dump.ST_OPEN)
        self.call("step_pc")
        assert self.get(dump.OFF_S_STATE) == dump.ST_COPY

    def call(self, key, args=(0, 0, 0)):
        cpu = RxCpu(self.mem)
        cpu.r[0] = 0x7effc
        self.mem.write_u32(cpu.r[0], 0xFFE00004)
        cpu.r[1:4] = args
        cpu.pc = abi.APP_LOAD_BASE + self.info[key]
        for _ in range(2_000_000):
            if cpu.pc == 0xFFE00004:
                return cpu
            if self.STUB <= cpu.pc < self.STUB + abi.HOST_API_SIZE:
                off = cpu.pc - self.STUB
                self.calls.append(off)
                rc = 0
                if off == abi.API_FN_DRAW_TEXT:
                    txt = read_string(self.mem, cpu.r[1])
                    self.drawn.append(txt)
                    self.drawn_meta.append((txt, cpu.r[2], cpu.r[3], cpu.r[4]))
                elif off == abi.API_FN_FS_OPEN:
                    self.opened_paths.append(read_string(self.mem, cpu.r[1]))
                    self.mem.write_u32(cpu.r[3], 123)
                elif off == abi.API_FN_FS_WRITE:
                    count = cpu.r[3] if self.write_count is None else self.write_count
                    self.writes.append(self.mem.read_bytes(cpu.r[2], cpu.r[3]))
                    if not self.omit_write_count:
                        self.mem.write_u32(cpu.r[4], count)
                    rc = self.write_rc
                elif off == abi.API_FN_FS_CLOSE:
                    rc = self.close_rc
                elif off in (abi.API_FN_SPI_READ, abi.API_FN_EEPROM_READ):
                    rc = self.read_rc
                cpu.r[1] = rc
                cpu.pc = self.mem.read_u32(cpu.r[0])
                cpu.r[0] += 4
                continue
            cpu.step()
        raise AssertionError(f"Execution did not return, PC={cpu.pc:#x}")


class StorageDumpExecutionTests(unittest.TestCase):
    def test_target_order_puts_diag_first_and_spi_last_in_nvm(self):
        nvm_names = [t.filename for t in dump.DUMP_TARGETS[: dump.NVM_TARGET_COUNT]]
        self.assertEqual(nvm_names[0], "DIAG.BIN")
        self.assertEqual(nvm_names[-1], "SPI_NOR.BIN")
        self.assertLess(nvm_names.index("EEPROM.BIN"), nvm_names.index("SPI_NOR.BIN"))
        self.assertLess(nvm_names.index("FCU_FW.BIN"), nvm_names.index("SPI_NOR.BIN"))

    def test_spi_read_timeout_skips_and_continues(self):
        h = DumpHarness()
        index = next(i for i, t in enumerate(dump.DUMP_TARGETS) if t.mode == dump.MODE_SPI)
        h.mem.write_bytes(h.bss + dump.OFF_S_DIAG_JEDEC, bytes([0xFF, 0xFF, 0xFF, 0x00]))
        h.select(index)
        h.read_rc = 1
        h.call("step_pc")
        self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_OPEN)
        self.assertEqual(h.get(dump.OFF_S_FIDX), index + 1)
        self.assertEqual(h.get(dump.OFF_S_SPI_ERR), 1)
        self.assertEqual(h.get(dump.OFF_S_FD_OPEN), 0)
        self.assertEqual(h.get(dump.OFF_S_SPI), 0)
        self.assertEqual(h.calls.count(abi.API_FN_FS_UNLINK), 1)
        # SPI_NOR.BIN closed + SPI_NOR.ERR opened, written, and closed
        self.assertEqual(h.calls.count(abi.API_FN_FS_CLOSE), 2)
        self.assertIn("C:\\ID-52\\Dump\\SPI_NOR.ERR", h.opened_paths)
        self.assertEqual(len(h.writes), 1)
        err_text = h.writes[0].decode("ascii")
        self.assertIn("TARGET: SPI_NOR.BIN", err_text)
        self.assertIn("ERROR: SPI READ TIMEOUT (DSP BUS CONTENTION)", err_text)
        self.assertIn("RC=00000001 OFF=00000000", err_text)
        self.assertIn("JEDEC=FF FF FF ST=00", err_text)
        self.assertIn("SD=04 DF=00", err_text)
        self.assertIn(abi.API_FN_SPI_PIN_A, h.calls)
        self.assertIn(abi.API_FN_SPI_PIN_B, h.calls)
        self.assertEqual(
            h.mem.read_u32(h.bss + dump.OFF_S_DONE),
            dump.DUMP_TARGETS[index].size,
        )
        # Transition to ST_DONE and verify completion screen shows only skipped block(s)
        h.call("step_pc")
        self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_DONE)
        h.call("off_on_render", (h.API, 0, 0))
        self.assertIn("DONE (WITH SKIPS)", h.drawn)
        self.assertIn("SKIPPED: SPI_NOR", h.drawn)
        self.assertFalse(any(line.startswith("WARN:") for line in h.drawn))
        self.assertNotIn("ALL FILES SAVED TO SD!", h.drawn)

    def test_eeprom_read_failure_closes_and_displays(self):
        h = DumpHarness()
        index = next(i for i, t in enumerate(dump.DUMP_TARGETS) if t.mode == dump.MODE_EEPROM)
        h.select(index)
        h.read_rc = 17
        h.call("step_pc")
        self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_ERROR)
        self.assertEqual(h.get(dump.OFF_S_ERR), dump.ERR_EEPROM_READ)
        self.assertEqual(h.get(dump.OFF_S_FD_OPEN), 0)
        self.assertEqual(h.calls.count(abi.API_FN_FS_CLOSE), 1)
        self.assertFalse(h.writes)
        h.call("off_on_render", (h.API, 0, 0))
        self.assertIn("ERR: EEPROM READ FAILED", h.drawn)
        self.assertTrue(any(f"OP={h.read_rc:08X}" in line for line in h.drawn))
        self.assertNotIn("ALL FILES SAVED TO SD!", h.drawn)

    def test_write_and_close_failures(self):
        for write_rc, count, close_rc in ((9, None, 0), (0, 1, 0), (0, None, 7)):
            with self.subTest(write_rc=write_rc, count=count, close_rc=close_rc):
                h = DumpHarness()
                h.select(0)
                h.put(dump.OFF_S_OFF, 0)  # fresh first chunk
                h.write_rc, h.write_count, h.close_rc = write_rc, count, close_rc
                if close_rc:
                    h.mem.write_u32(h.bss + dump.OFF_S_OFF, dump.DUMP_TARGETS[0].size - 1)
                h.call("step_pc")
                self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_ERROR)
                self.assertEqual(h.get(dump.OFF_S_ERR), dump.ERR_WRITE)
                self.assertEqual(h.get(dump.OFF_S_FD_OPEN), 0)
                self.assertEqual(h.calls.count(abi.API_FN_FS_CLOSE), 1)
                self.assertEqual(h.get(dump.OFF_S_FIDX), 0)
                h.call("off_on_render", (h.API, 0, 0))
                self.assertIn("ERR: SD WRITE FAILED", h.drawn)
                expected_rc = write_rc or close_rc or 0xFFFFFFFF
                self.assertTrue(any(f"OP={expected_rc:08X}" in line for line in h.drawn))

    def test_fcu_data_and_register_restore(self):
        h = DumpHarness()
        index = next(i for i, t in enumerate(dump.DUMP_TARGETS) if t.mode == dump.MODE_FCU)
        h.select(index)
        h.call("step_pc")
        self.assertEqual(b"".join(h.writes), h.mem.fcu_data)
        self.assertEqual(h.mem.fcu_writes, [0xc403, 0xc400])
        self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_OPEN)
        self.assertEqual(h.get(dump.OFF_S_FIDX), index + 1)

    def test_missing_write_count_and_spi_close_failure_cleanup(self):
        index = next(i for i, t in enumerate(dump.DUMP_TARGETS) if t.mode == dump.MODE_SPI)
        for missing_count in (True, False):
            with self.subTest(missing_count=missing_count):
                h = DumpHarness()
                h.select(index)
                h.mem.write_u32(h.bss + dump.OFF_S_OUT, dump.CHUNK_SIZE)
                h.omit_write_count = missing_count
                if not missing_count:
                    h.close_rc = 11
                    h.mem.write_u32(h.bss + dump.OFF_S_OFF, dump.DUMP_TARGETS[index].size - 1)
                h.call("step_pc")
                self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_ERROR)
                self.assertEqual(h.get(dump.OFF_S_ERR), dump.ERR_WRITE)
                self.assertEqual(h.get(dump.OFF_S_SPI), 0)
                self.assertEqual(h.get(dump.OFF_S_FD_OPEN), 0)
                self.assertIn(abi.API_FN_SPI_PIN_A, h.calls)
                self.assertIn(abi.API_FN_SPI_PIN_B, h.calls)
                self.assertEqual(h.calls.count(abi.API_FN_FS_CLOSE), 1)

    def test_selection_ui_navigation_presets_and_footer_at_bottom(self):
        h = DumpHarness()
        h.call("off_on_enter", (h.API, 0, 0))
        self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_CONFIRM)
        self.assertEqual(h.mem.read_u16(h.bss + dump.OFF_S_SEL_MASK), dump.MASK_NVM)
        self.assertEqual(h.get(dump.OFF_S_CURSOR), 0)
        self.assertEqual(h.get(dump.OFF_S_TOP), 0)

        h.call("off_on_render", (h.API, 0, 0))
        # Footer must sit at FOOTER_Y (260) and contain key hints
        footer_rows = [row for row in h.drawn_meta if row[1] == dump.FOOTER_Y]
        self.assertEqual(len(footer_rows), 1)
        self.assertIn("[R]CHK", footer_rows[0][0])
        self.assertIn("[VFO]EXIT", footer_rows[0][0])
        # Sub-header shows default NVM preset 10/13
        sub_rows = [row for row in h.drawn_meta if row[1] == 18]
        self.assertEqual(len(sub_rows), 1)
        self.assertIn("SEL 10/13", sub_rows[0][0])
        self.assertIn("[NVM]", sub_rows[0][0])
        # First visible item is DIAG.BIN with cursor highlight
        list_rows = [row for row in h.drawn_meta if dump.LIST_Y0 <= row[1] < dump.LIST_Y0 + dump.VISIBLE_ROWS * dump.LIST_ROW_H]
        self.assertEqual(len(list_rows), dump.VISIBLE_ROWS)
        self.assertTrue(list_rows[0][0].startswith("> [x] 01 DIAG.BIN"))
        self.assertEqual(list_rows[0][3], dump.COL_SEL_BG)

        # Navigate down to last item (index 12) -> S_TOP scrolls to 3
        for _ in range(12):
            h.call("off_on_key", (0, 1 << 0, 0))  # [DOWN] = row1 bit 0
        self.assertEqual(h.get(dump.OFF_S_CURSOR), 12)
        self.assertEqual(h.get(dump.OFF_S_TOP), 3)
        # Toggle bit 12 (EXT_SRAM.BIN) ON via [RIGHT] = row2 bit 1
        h.call("off_on_key", (0, 0, 1 << 1))
        self.assertEqual(h.mem.read_u16(h.bss + dump.OFF_S_SEL_MASK), dump.MASK_NVM | (1 << 12))

        # Cycle presets via [LEFT] (row0 bit 1): CUSTOM -> NVM -> ALL -> NONE -> NVM
        h.call("off_on_key", (1 << 1, 0, 0))
        self.assertEqual(h.mem.read_u16(h.bss + dump.OFF_S_SEL_MASK), dump.MASK_NVM)
        h.call("off_on_key", (1 << 1, 0, 0))
        self.assertEqual(h.mem.read_u16(h.bss + dump.OFF_S_SEL_MASK), dump.MASK_ALL)
        h.call("off_on_key", (1 << 1, 0, 0))
        self.assertEqual(h.mem.read_u16(h.bss + dump.OFF_S_SEL_MASK), 0)

        # [ENT] (row1 bit 1) with empty selection must stay in ST_CONFIRM
        h.call("off_on_key", (0, 1 << 1, 0))
        self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_CONFIRM)
        # [VFO] (row2 bit 2) exits with rc=2
        cpu = h.call("off_on_key", (0, 0, 1 << 2))
        self.assertEqual(cpu.r[1], 2)

    def test_custom_subset_dump_skips_unselected_targets(self):
        h = DumpHarness()
        h.call("off_on_enter", (h.API, 0, 0))
        # Select only target 1 (OPT_MEM.BIN, 64 B) and target 2 (FCU_FW.BIN, 4096 B)
        mask = (1 << 1) | (1 << 2)
        h.mem.write_u16(h.bss + dump.OFF_S_SEL_MASK, mask)
        h.call("off_on_key", (0, 1 << 1, 0))  # [ENT]
        self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_MKDIR)
        for _ in range(30):
            if h.get(dump.OFF_S_STATE) in (dump.ST_DONE, dump.ST_ERROR):
                break
            h.call("step_pc")
        self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_DONE)
        self.assertEqual(
            h.opened_paths,
            ["C:\\ID-52\\Dump\\OPT_MEM.BIN", "C:\\ID-52\\Dump\\FCU_FW.BIN"],
        )
        self.assertEqual(h.get(dump.OFF_S_SEL_CNT), 2)
        self.assertEqual(h.get(dump.OFF_S_DONE_CNT), 2)
        self.assertEqual(h.mem.read_u32(h.bss + dump.OFF_S_TOTAL_BYTES), 0x40 + 0x1000)
        self.assertEqual(h.mem.read_u32(h.bss + dump.OFF_S_DONE), 0x40 + 0x1000)

    def test_tiny_selection_under_1kb_renders_without_div_zero(self):
        h = DumpHarness()
        h.call("off_on_enter", (h.API, 0, 0))
        # Select only OPT_MEM.BIN (64 B) -> total < 1 KiB
        h.mem.write_u16(h.bss + dump.OFF_S_SEL_MASK, 1 << 1)
        h.call("off_on_render", (h.API, 0, 0))
        sub_rows = [row[0] for row in h.drawn_meta if row[1] == 18]
        self.assertTrue(any("64 B" in s and "[CUSTOM]" in s for s in sub_rows))

        # Enter ST_COPY mid-way (32/64 B = 50%) and render progress bar safely
        h.put(dump.OFF_S_STATE, dump.ST_COPY)
        h.put(dump.OFF_S_FIDX, 1)
        h.put(dump.OFF_S_SEL_CNT, 1)
        h.put(dump.OFF_S_DONE_CNT, 0)
        h.mem.write_u32(h.bss + dump.OFF_S_TOTAL_BYTES, 64)
        h.mem.write_u32(h.bss + dump.OFF_S_DONE, 32)
        h.drawn.clear()
        h.drawn_meta.clear()
        h.call("render_pc", (h.API, 0, 0))
        self.assertTrue(any("32 / 64 B" in s for s in h.drawn))
        footer_rows = [row for row in h.drawn_meta if row[1] == dump.FOOTER_Y]
        self.assertEqual(len(footer_rows), 1)
        self.assertIn("[VFO] STOP", footer_rows[0][0])
