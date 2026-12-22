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
        self.calls = []
        self.drawn = []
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
                    self.drawn.append(read_string(self.mem, cpu.r[1]))
                elif off == abi.API_FN_FS_OPEN:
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
    def test_read_failures_close_and_display(self):
        for mode, err, message in (
            (dump.MODE_SPI, dump.ERR_SPI_READ, "ERR: SPI READ TIMEOUT"),
            (dump.MODE_EEPROM, dump.ERR_EEPROM_READ, "ERR: EEPROM READ FAILED"),
        ):
            with self.subTest(mode=mode):
                h = DumpHarness()
                index = next(i for i, t in enumerate(dump.DUMP_TARGETS) if t.mode == mode)
                h.select(index)
                h.read_rc = 1 if mode == dump.MODE_SPI else 17
                h.call("step_pc")
                self.assertEqual(h.get(dump.OFF_S_STATE), dump.ST_ERROR)
                self.assertEqual(h.get(dump.OFF_S_ERR), err)
                self.assertEqual(h.get(dump.OFF_S_FD_OPEN), 0)
                self.assertEqual(h.get(dump.OFF_S_SPI), 0)
                self.assertEqual(h.calls.count(abi.API_FN_FS_CLOSE), 1)
                self.assertFalse(h.writes)
                if mode == dump.MODE_SPI:
                    self.assertIn(abi.API_FN_SPI_PIN_A, h.calls)
                    self.assertIn(abi.API_FN_SPI_PIN_B, h.calls)
                h.call("off_on_render", (h.API, 0, 0))
                self.assertIn(message, h.drawn)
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
