import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from emu.core.memory import MemoryBus
from tools.analysis.peripheral_audit import report, start_window
from tools.analysis.probe_hw import main


class PeripheralAuditTests(unittest.TestCase):
    def test_reporting_does_not_read_devices(self):
        mem = MemoryBus(b"")
        read = Mock(return_value=42)
        mem.bind_register(0x80000, 1, read, name="test")
        start_window(mem)
        mem.current_pc = 0xFFE00000
        mem.read_u8(0x80000)
        mem.write_u8(0x80001, 7)
        result = report(mem, "idle")
        self.assertEqual(result["unhandled_addresses"], 1)
        unknown, known = result["rows"]
        self.assertFalse(unknown["bound"])
        self.assertEqual(known["peripheral"], "test")
        self.assertEqual(known["first_pc"], "0xFFE00000")
        self.assertEqual(known["last_value"], 42)
        read.assert_called_once_with()

    def test_one_way_callback_can_still_have_unhandled_writes(self):
        mem = MemoryBus(b"")
        mem.mmio_reads[0x80000] = lambda addr, size: 1
        start_window(mem)
        mem.read_u8(0x80000)
        mem.write_u8(0x80000, 2)
        row, = report(mem, "idle")["rows"]
        self.assertTrue(row["bound"])
        self.assertTrue(row["unhandled"])
        start_window(mem)
        mem.read_u8(0x80000)
        self.assertFalse(report(mem, "idle")["rows"][0]["unhandled"])

    @patch("tools.analysis.probe_hw.create_session")
    def test_snapshot_windows(self, create):
        session = create.return_value
        mem = session.mem = MemoryBus(b"", diagnostics=True)
        mem.read_u8(0x80003)
        session.save_snapshot.return_value = b"snapshot"
        addresses = iter([0x80001, 0x80002, 0x80002])

        def advance(ticks):
            self.assertEqual(ticks, 10)
            mem.read_u8(next(addresses))
            mem.write_u8(0x80000, session.load_snapshot.call_count)

        session._advance_ticks.side_effect = advance
        output = io.StringIO()
        with redirect_stdout(output):
            main(["peripheral-audit", "--include-boot", "--ticks", "10",
                  "--key", "PTT", "--key", "SQL", "--json"])
        boot, idle, ptt, sql = json.loads(output.getvalue())["windows"]
        self.assertEqual(boot["addresses"], 1)
        self.assertEqual(idle["addresses"], 2)
        self.assertEqual(session.load_snapshot.call_count, 3)
        for window in (ptt, sql):
            self.assertEqual(window["idle_only"], ["0x00080001"])
            common, new = window["rows"]
            self.assertEqual(common["delta_writes"], 0)
            self.assertTrue(common["last_value_changed"])
            self.assertTrue(new["new"])
            self.assertEqual(new["delta_reads"], 1)
