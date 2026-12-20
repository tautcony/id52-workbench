"""Unit tests for the RX71M/RX64M on-chip USBa (0x000D0400) controller."""

from __future__ import annotations

import unittest

from emu.core.memory import MemoryBus
from emu.hardware.onchip.icu import Icu
from emu.hardware.onchip.usb import (
    CTSQ_IDLE,
    CTSQ_RD_DATA,
    DCPCTR_CCPL,
    DVSQ_ADDRESS,
    DVSQ_CONFIGURED,
    DVSQ_DEFAULT,
    DVSQ_POWERED,
    FIFOCTR_BVAL,
    FIFOCTR_FRDY,
    INTSTS0_BEMP,
    INTSTS0_BRDY,
    INTSTS0_CTRT,
    INTSTS0_DVST,
    INTSTS0_VALID,
    INTSTS0_VBINT,
    INTSTS0_VBSTS,
    PID_BUF,
    REG_BEMPENB,
    REG_BEMPSTS,
    REG_BRDYENB,
    REG_BRDYSTS,
    REG_CFIFO,
    REG_CFIFOCTR,
    REG_CFIFOSEL,
    REG_D0FIFO,
    REG_D0FIFOSEL,
    REG_D1FIFO,
    REG_D1FIFOSEL,
    REG_D1FIFOCTR,
    REG_DCPCTR,
    REG_DVSTCTR0,
    REG_INTENB0,
    REG_INTSTS0,
    REG_PIPE1CTR,
    REG_PIPECFG,
    REG_PIPEMAXP,
    REG_PIPESEL,
    REG_PLLSTA,
    REG_SUSPMODE,
    REG_SYSCFG,
    REG_USBADDR,
    REG_USBINDX,
    REG_USBLENG,
    REG_USBREQ,
    REG_USBVAL,
    SYSCFG_DPRPU,
    SYSCFG_USBE,
    USBA_BASE,
    USBA_IRQ_VECTOR,
    UsbController,
)


class UsbControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mem = MemoryBus(b"")
        self.icu = Icu()
        self.icu.install(self.mem)
        self.usb = UsbController()
        self.usb.install(self.mem, self.icu)

    def r16(self, off: int) -> int:
        return self.mem.read_u16(USBA_BASE + off)

    def w16(self, off: int, val: int) -> None:
        self.mem.write_u16(USBA_BASE + off, val)

    def test_reconnect_discards_stale_pipe_and_resets_with_pullup(self):
        self.usb.set_vbus(True)
        self.w16(REG_SYSCFG, SYSCFG_USBE | SYSCFG_DPRPU)
        self.usb.tick(5)
        self.usb.inject_bulk_out(b"old", pipe=2)
        self.usb.set_vbus(False)
        self.usb.set_vbus(True)
        self.usb.tick(5)
        self.assertEqual(self.usb.diagnostics()["state"], "default")
        self.w16(REG_CFIFOSEL, 2)
        self.assertEqual(self.r16(REG_CFIFOCTR), FIFOCTR_FRDY)
        self.assertEqual(self.r16(REG_BRDYSTS), 0)

    def test_bulk_history_is_bounded_and_non_destructive(self):
        for i in range(10):
            self.usb.inject_bulk_out(bytes([i]) * 100, pipe=2)
        diag = self.usb.diagnostics()
        self.assertEqual(len(diag["traffic"]), 8)
        self.assertEqual(diag["traffic"][0]["hex"], (b"\x02" * 64).hex(" "))
        self.assertEqual(diag["pipes"][0]["rx_bytes"], 1000)
        self.w16(REG_CFIFOSEL, 2)
        self.assertEqual(self.r16(REG_CFIFOCTR) & 0xFFF, 64)

    def test_independent_big_endian_dma_fifos(self):
        self.w16(REG_D0FIFOSEL, 0x102)
        self.w16(REG_D1FIFOSEL, 0x101)
        self.w16(REG_PIPE1CTR, PID_BUF)
        self.usb.inject_bulk_out(b"ABCDE", pipe=2)
        self.assertEqual(self.mem.read_u32(USBA_BASE + REG_D0FIFO), 0x41424344)
        self.mem.write_u32(USBA_BASE + REG_D1FIFO, 0x01020304)
        self.mem.write_u8(USBA_BASE + REG_D1FIFO + 3, 5)
        self.w16(REG_D1FIFOCTR, FIFOCTR_BVAL)
        self.assertEqual(self.usb.take_bulk_in(), [(1, bytes(range(1, 6)))])
        self.assertEqual(self.mem.read_u8(USBA_BASE + REG_D0FIFO + 3), ord("E"))

    def test_init_pll_lock_and_vbus_attach_reset(self) -> None:
        # Firmware init sequence polls PLLSTA bit 0 and sets SUSPMODE / SYSCFG
        self.assertEqual(self.r16(REG_PLLSTA) & 1, 1)
        self.w16(REG_SUSPMODE, 0x4000)
        self.assertEqual(self.r16(REG_SUSPMODE), 0x4000)

        self.w16(REG_INTENB0, 0xDF00)
        self.w16(REG_BRDYENB, 0x00FF)
        self.w16(REG_BEMPENB, 0x00FF)
        self.w16(REG_SYSCFG, SYSCFG_USBE)

        # Attach VBUS -> raises VBINT | VBSTS and asserts V94
        self.usb.set_vbus(True)
        self.assertTrue(self.icu.is_pending(USBA_IRQ_VECTOR))
        sts = self.r16(REG_INTSTS0)
        self.assertTrue(sts & INTSTS0_VBINT)
        self.assertTrue(sts & INTSTS0_VBSTS)
        self.assertEqual((sts >> 4) & 7, DVSQ_POWERED)

        # Firmware clears VBINT via write-0-to-clear (~sts)
        self.w16(REG_INTSTS0, (~sts) & 0xFFFF)
        self.assertFalse(self.r16(REG_INTSTS0) & INTSTS0_VBINT)
        self.assertTrue(self.r16(REG_INTSTS0) & INTSTS0_VBSTS)

        # Firmware enables D+ pull-up -> triggers scheduled host bus reset
        self.icu.clear_irq(USBA_IRQ_VECTOR)
        self.w16(REG_SYSCFG, SYSCFG_USBE | SYSCFG_DPRPU)
        self.usb.tick(5)
        self.assertTrue(self.icu.is_pending(USBA_IRQ_VECTOR))
        sts2 = self.r16(REG_INTSTS0)
        self.assertTrue(sts2 & INTSTS0_DVST)
        self.assertEqual((sts2 >> 4) & 7, DVSQ_DEFAULT)
        self.assertEqual(self.r16(REG_DVSTCTR0) & 0x7, 0x2)  # Full-speed

        # Detach VBUS returns to Powered state
        self.usb.set_vbus(False)
        self.assertFalse(self.r16(REG_INTSTS0) & INTSTS0_VBSTS)
        self.assertEqual((self.r16(REG_INTSTS0) >> 4) & 7, DVSQ_POWERED)

    def test_control_transfer_setup_and_cfifo_big_endian_writes(self) -> None:
        self.w16(REG_INTENB0, 0xDF00)
        self.w16(REG_BEMPENB, 0x0001)
        self.usb.set_vbus(True, auto_reset=False)
        self.usb.bus_reset()

        # Host sends GET_DESCRIPTOR (Device, 18 bytes)
        self.usb.send_setup(0x80, 0x06, 0x0100, 0x0000, 18)
        sts = self.r16(REG_INTSTS0)
        self.assertTrue(sts & INTSTS0_VALID)
        self.assertTrue(sts & INTSTS0_CTRT)
        self.assertEqual(sts & 7, CTSQ_RD_DATA)
        self.assertEqual(self.r16(REG_USBREQ), 0x0680)
        self.assertEqual(self.r16(REG_USBVAL), 0x0100)
        self.assertEqual(self.r16(REG_USBINDX), 0x0000)
        self.assertEqual(self.r16(REG_USBLENG), 18)

        # Firmware writes 18-byte descriptor via CFIFO+3 (big-endian 8-bit access at +0x17)
        desc = bytes([18, 1, 0x00, 0x02, 0x02, 0, 0, 64, 0x26, 0x0C, 0x52, 0x00, 0x00, 0x01, 1, 2, 3, 1])
        self.w16(REG_CFIFOSEL, 0x0020)  # ISEL=1, CURPIPE=0
        self.assertTrue(self.r16(REG_CFIFOCTR) & FIFOCTR_FRDY)
        for b in desc:
            self.mem.write_u8(USBA_BASE + REG_CFIFO + 3, b)
        self.w16(REG_CFIFOCTR, FIFOCTR_BVAL)
        self.w16(REG_DCPCTR, PID_BUF)

        # Host receives the descriptor and firmware sees BEMP on pipe 0
        self.assertTrue(self.r16(REG_BEMPSTS) & 0x0001)
        self.assertTrue(self.r16(REG_INTSTS0) & INTSTS0_BEMP)
        self.assertEqual(self.usb.take_control_in(), desc)

        # Firmware completes control transfer via CCPL
        self.w16(REG_DCPCTR, PID_BUF | DCPCTR_CCPL)
        self.assertEqual(self.r16(REG_INTSTS0) & 7, CTSQ_IDLE)
        self.assertEqual(self.usb.diagnostics()["control_transfers"], 1)

        # SET_ADDRESS & SET_CONFIGURATION update DVSQ & USBADDR
        self.usb.send_setup(0x00, 0x05, 5, 0, 0)
        self.assertEqual(self.r16(REG_USBADDR), 5)
        self.assertEqual((self.r16(REG_INTSTS0) >> 4) & 7, DVSQ_ADDRESS)
        self.usb.send_setup(0x00, 0x09, 1, 0, 0)
        self.assertEqual((self.r16(REG_INTSTS0) >> 4) & 7, DVSQ_CONFIGURED)

    def test_bulk_civ_out_and_in_and_snapshot(self) -> None:
        self.w16(REG_INTENB0, 0xDF00)
        self.w16(REG_BRDYENB, 0x00FF)
        self.w16(REG_BEMPENB, 0x00FF)

        # Configure Pipe 1 = Bulk IN (EP1), Pipe 2 = Bulk OUT (EP2)
        self.w16(REG_PIPESEL, 1)
        self.w16(REG_PIPECFG, (1 << 14) | (1 << 4) | 1)  # Bulk IN EP1
        self.w16(REG_PIPEMAXP, 64)
        self.w16(REG_PIPESEL, 2)
        self.w16(REG_PIPECFG, (1 << 14) | 2)  # Bulk OUT EP2
        self.w16(REG_PIPEMAXP, 64)

        # Host injects CI-V read-frequency frame over Bulk OUT
        civ_req = bytes.fromhex("fe fe a6 e0 03 fd")
        self.usb.inject_civ(civ_req)
        self.assertTrue(self.r16(REG_BRDYSTS) & (1 << 2))
        self.assertTrue(self.r16(REG_INTSTS0) & INTSTS0_BRDY)

        # Firmware selects Pipe 2 on CFIFO and reads 6 bytes
        self.w16(REG_CFIFOSEL, 2)
        self.assertEqual(self.r16(REG_CFIFOCTR) & 0x0FFF, len(civ_req))
        rx = bytes(self.mem.read_u8(USBA_BASE + REG_CFIFO + 3) for _ in range(len(civ_req)))
        self.assertEqual(rx, civ_req)

        # Firmware replies with CI-V response on Pipe 1 (Bulk IN)
        civ_rsp = bytes.fromhex("fe fe e0 a6 03 00 00 50 45 01 fd")
        self.w16(REG_CFIFOSEL, 1)
        for b in civ_rsp:
            self.mem.write_u8(USBA_BASE + REG_CFIFO + 3, b)
        self.w16(REG_CFIFOCTR, FIFOCTR_BVAL)
        self.w16(REG_PIPE1CTR, PID_BUF)
        self.assertTrue(self.r16(REG_BEMPSTS) & (1 << 1))
        traffic = self.usb.diagnostics()["traffic"]
        self.assertEqual([t["direction"] for t in traffic], ["OUT", "IN"])
        self.assertEqual(traffic[-1]["hex"], civ_rsp.hex(" "))
        self.assertEqual(self.usb.diagnostics()["fifo_pipes"], [1, 0, 0])
        pkts = self.usb.take_bulk_in()
        self.assertEqual(pkts, [(1, civ_rsp)])

        # Snapshot round-trip
        snap = self.usb.snapshot()
        self.usb.reset()
        self.assertEqual(self.usb.diagnostics()["bulk_out_bytes"], 0)
        self.usb.restore(snap)
        self.assertEqual(self.usb.diagnostics()["traffic"], traffic)
        self.assertEqual(self.usb.diagnostics()["bulk_out_bytes"], len(civ_req))
        self.assertEqual(self.usb.diagnostics()["bulk_in_bytes"], len(civ_rsp))
        self.assertEqual(len(self.usb.diagnostics()["pipes"]), 2)


if __name__ == "__main__":
    unittest.main()
