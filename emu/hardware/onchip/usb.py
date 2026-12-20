"""Renesas RX71M/RX64M on-chip USBa (0x000D0400) device controller model.

Verified against ID-52E 1.27 firmware (V94 ISR 0xFFEADE24 -> 0xFFF7A51D,
controller init 0xFFF7AD69, control transfer 0xFFF7A931..0xFFF7B55D):
- Base address: ``0x000D0400`` (stored in RAM table ``0x981C``), size ``0x110``
  (including ``SUSPMODE`` at ``+0x102``).
- Interrupt vector: **V94** (USBI).
- Big-endian byte access to 32-bit FIFOs: firmware writes 8-bit bytes to
  ``CFIFO+3`` (``+0x17``), ``D0FIFO+3`` (``+0x1B``), ``D1FIFO+3`` (``+0x1F``),
  while 16/32-bit accesses target the FIFO base offsets.
- Provides a host-side virtual USB bus (VBUS attach/detach, bus reset,
  SETUP control transfers, and Bulk IN/OUT pipe bridge for CI-V / MSC).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from emu.core.memory import MemoryBus
from emu.hardware.onchip.gpio import GpioController, PORT7
from emu.hardware.onchip.icu import Icu

USBA_BASE = 0x000D0400
USBA_SIZE = 0x110
USBA_IRQ_VECTOR = 94

# Register offsets relative to USBA_BASE
REG_SYSCFG = 0x00
REG_BUSWAIT = 0x02
REG_SYSSTS0 = 0x04
REG_PLLSTA = 0x06
REG_DVSTCTR0 = 0x08
REG_TESTMODE = 0x0C
REG_CFIFO = 0x14
REG_D0FIFO = 0x18
REG_D1FIFO = 0x1C
REG_CFIFOSEL = 0x20
REG_CFIFOCTR = 0x22
REG_D0FIFOSEL = 0x28
REG_D0FIFOCTR = 0x2A
REG_D1FIFOSEL = 0x2C
REG_D1FIFOCTR = 0x2E
REG_INTENB0 = 0x30
REG_BRDYENB = 0x36
REG_NRDYENB = 0x38
REG_BEMPENB = 0x3A
REG_SOFCFG = 0x3C
REG_PHYSET = 0x3E
REG_INTSTS0 = 0x40
REG_BRDYSTS = 0x46
REG_NRDYSTS = 0x48
REG_BEMPSTS = 0x4A
REG_FRMNUM = 0x4C
REG_UFRMNUM = 0x4E
REG_USBADDR = 0x50
REG_USBREQ = 0x54
REG_USBVAL = 0x56
REG_USBINDX = 0x58
REG_USBLENG = 0x5A
REG_DCPCFG = 0x5C
REG_DCPMAXP = 0x5E
REG_DCPCTR = 0x60
REG_PIPESEL = 0x64
REG_PIPECFG = 0x68
REG_PIPEBUF = 0x6A
REG_PIPEMAXP = 0x6C
REG_PIPEPERI = 0x6E
REG_PIPE1CTR = 0x70
REG_PIPE9CTR = 0x80
REG_PIPE1TRE = 0x90
REG_PIPE5TRN = 0xA2
REG_SUSPMODE = 0x102

# SYSCFG bits
SYSCFG_USBE = 1 << 0
SYSCFG_DPRPU = 1 << 4
SYSCFG_DRPD = 1 << 5
SYSCFG_DCFM = 1 << 6
SYSCFG_HSE = 1 << 7
SYSCFG_CNEN = 1 << 8
SYSCFG_SCKE = 1 << 10

# INTSTS0 / INTENB0 bits
INTSTS0_VBINT = 1 << 15
INTSTS0_RESM = 1 << 14
INTSTS0_SOFR = 1 << 13
INTSTS0_DVST = 1 << 12
INTSTS0_CTRT = 1 << 11
INTSTS0_BEMP = 1 << 10
INTSTS0_NRDY = 1 << 9
INTSTS0_BRDY = 1 << 8
INTSTS0_VBSTS = 1 << 7
INTSTS0_DVSQ_SHIFT = 4
INTSTS0_DVSQ_MASK = 0x7 << 4
INTSTS0_VALID = 1 << 3
INTSTS0_CTSQ_MASK = 0x7

INTSTS0_W0C_MASK = (
    INTSTS0_VBINT
    | INTSTS0_RESM
    | INTSTS0_SOFR
    | INTSTS0_DVST
    | INTSTS0_CTRT
    | INTSTS0_VALID
)

# Device states (DVSQ)
DVSQ_POWERED = 0
DVSQ_DEFAULT = 1
DVSQ_ADDRESS = 2
DVSQ_CONFIGURED = 3

# Control transfer stages (CTSQ)
CTSQ_IDLE = 0
CTSQ_RD_DATA = 1
CTSQ_RD_STATUS = 2
CTSQ_WR_DATA = 3
CTSQ_WR_STATUS = 4
CTSQ_WR_NODATA_STATUS = 5

# FIFO control bits
FIFOCTR_BVAL = 1 << 15
FIFOCTR_BCLR = 1 << 14
FIFOCTR_FRDY = 1 << 13
FIFOCTR_DTLN_MASK = 0x0FFF

# Pipe control bits
PIPECTR_BSTS = 1 << 15
PIPECTR_INBUFM = 1 << 14
PIPECTR_ACLRM = 1 << 9
PIPECTR_SQCLR = 1 << 8
PIPECTR_SQSET = 1 << 7
PIPECTR_SQMON = 1 << 6
DCPCTR_CCPL = 1 << 2
PIPECTR_PID_MASK = 0x3
PID_NAK = 0
PID_BUF = 1
PID_STALL = 2

NUM_PIPES = 10  # Pipe 0 (DCP) + Pipes 1..9


@dataclass
class _PipeState:
    cfg: int = 0
    buf: int = 0
    maxp: int = 64
    peri: int = 0
    ctr: int = 0
    tre: int = 0
    trn: int = 0
    tx_buf: bytearray = field(default_factory=bytearray)
    rx_queue: deque[bytes] = field(default_factory=deque)
    rx_current: bytearray = field(default_factory=bytearray)

    @property
    def epnum(self) -> int:
        return self.cfg & 0x0F

    @property
    def is_in(self) -> bool:
        return bool(self.cfg & (1 << 4))

    @property
    def pid(self) -> int:
        return self.ctr & PIPECTR_PID_MASK

    def snapshot(self) -> dict[str, Any]:
        return {
            "cfg": self.cfg,
            "buf": self.buf,
            "maxp": self.maxp,
            "peri": self.peri,
            "ctr": self.ctr,
            "tre": self.tre,
            "trn": self.trn,
            "tx_buf": self.tx_buf.hex(),
            "rx_queue": [pkt.hex() for pkt in self.rx_queue],
            "rx_current": self.rx_current.hex(),
        }

    def restore(self, data: dict[str, Any]) -> None:
        self.cfg = int(data.get("cfg", 0))
        self.buf = int(data.get("buf", 0))
        self.maxp = int(data.get("maxp", 64))
        self.peri = int(data.get("peri", 0))
        self.ctr = int(data.get("ctr", 0))
        self.tre = int(data.get("tre", 0))
        self.trn = int(data.get("trn", 0))
        self.tx_buf = bytearray.fromhex(data.get("tx_buf", ""))
        self.rx_queue = deque(bytes.fromhex(x) for x in data.get("rx_queue", []))
        self.rx_current = bytearray.fromhex(data.get("rx_current", ""))


class UsbController:
    """RX71M/RX64M USBa (0x000D0400) function controller and virtual host bus."""

    def __init__(self, *, base: int = USBA_BASE, irq_vector: int = USBA_IRQ_VECTOR) -> None:
        self.base = base
        self.irq_vector = irq_vector
        self._gpio: GpioController | None = None
        self._icu: Icu | None = None
        self.reset()

    def reset(self) -> None:
        self._syscfg = 0x0000
        self._buswait = 0x000F
        self._dvstctr0 = 0x0000
        self._testmode = 0x0000
        self._cfifosel = 0x0000
        self._d0fifosel = 0x0000
        self._d1fifosel = 0x0000
        self._intenb0 = 0x0000
        self._brdyenb = 0x0000
        self._nrdyenb = 0x0000
        self._bempenb = 0x0000
        self._sofcfg = 0x0000
        self._physet = 0x0000
        self._suspmode = 0x0000

        self._intsts0_latched = 0x0000
        self._brdysts = 0x0000
        self._nrdysts = 0x0000
        self._bempsts = 0x0000

        self._vbus_connected = False
        self._dvsq = DVSQ_POWERED
        self._ctsq = CTSQ_IDLE
        self._usbaddr = 0
        self._frmnum = 0
        self._ufrmnum = 0
        self._usbreq = 0
        self._usbval = 0
        self._usbindx = 0
        self._usbleng = 0

        self._pipes = [_PipeState() for _ in range(NUM_PIPES)]
        self._pipes[0].maxp = 64
        self._pipesel = 0

        # Host-side capture buffers & diagnostics
        self._control_in_data = bytearray()
        self._control_transfers = 0
        self._bulk_in_packets: deque[tuple[int, bytes]] = deque()
        self._traffic: deque[dict[str, Any]] = deque(maxlen=8)
        self._bulk_in_total = 0
        self._bulk_out_total = 0
        self._irq_count = 0
        self._pending_reset_ticks = 0
        self._auto_reset_on_pullup = True

    def install(self, mem: MemoryBus, icu: Icu, gpio: GpioController | None = None) -> None:
        self._gpio = gpio
        self._icu = icu
        mem.bind_region(
            self.base,
            USBA_SIZE,
            read=self._read,
            write=self._write,
            name="usba",
        )

    # -- Interrupt helpers -------------------------------------------------

    def _compute_intsts0(self) -> int:
        val = self._intsts0_latched & INTSTS0_W0C_MASK
        if self._bempsts & self._bempenb:
            val |= INTSTS0_BEMP
        if self._nrdysts & self._nrdyenb:
            val |= INTSTS0_NRDY
        if self._brdysts & self._brdyenb:
            val |= INTSTS0_BRDY
        if self._vbus_connected:
            val |= INTSTS0_VBSTS
        val |= (self._dvsq & 0x7) << INTSTS0_DVSQ_SHIFT
        val |= self._ctsq & INTSTS0_CTSQ_MASK
        return val

    def _update_irq(self) -> None:
        if self._icu is None:
            return
        status = self._compute_intsts0()
        # Mask interrupt-generating bits (bits 15..8) against INTENB0
        if (status & self._intenb0) & 0xFF00:
            self._irq_count += 1
            self._icu.raise_irq(self.irq_vector)

    # -- Host-side virtual USB bus API -------------------------------------

    @property
    def vbus_connected(self) -> bool:
        return self._vbus_connected

    @property
    def pullup_enabled(self) -> bool:
        return bool(self._syscfg & SYSCFG_DPRPU)

    def set_vbus(self, connected: bool, *, auto_reset: bool | None = None) -> None:
        """Simulate plugging in or unplugging the USB cable (VBUS 5V)."""
        connected = bool(connected)
        if auto_reset is not None:
            self._auto_reset_on_pullup = bool(auto_reset)
        if connected == self._vbus_connected:
            return
        self._vbus_connected = connected
        self._intsts0_latched |= INTSTS0_VBINT
        if connected and self.pullup_enabled and self._auto_reset_on_pullup:
            self._pending_reset_ticks = 5
        if not connected:
            self._clear_transfers()
            self._dvsq = DVSQ_POWERED
            self._ctsq = CTSQ_IDLE
            self._usbaddr = 0
            self._dvstctr0 &= ~0x0007
            self._pending_reset_ticks = 0
        self._update_irq()

    def _clear_transfers(self) -> None:
        self._pending_reset_ticks = 0
        self._intsts0_latched &= INTSTS0_VBINT
        self._brdysts = self._nrdysts = self._bempsts = 0
        self._control_in_data.clear()
        self._bulk_in_packets.clear()
        for pipe in self._pipes:
            pipe.ctr = 0
            pipe.tx_buf.clear()
            pipe.rx_current.clear()
            pipe.rx_queue.clear()

    def bus_reset(self) -> None:
        """Issue a USB bus reset from the virtual host, moving device to Default state."""
        if not self._vbus_connected:
            return
        self._clear_transfers()
        self._dvsq = DVSQ_DEFAULT
        self._ctsq = CTSQ_IDLE
        self._usbaddr = 0
        rhst = 0x03 if (self._syscfg & SYSCFG_HSE) else 0x02
        self._dvstctr0 = (self._dvstctr0 & ~0x0007) | rhst
        self._intsts0_latched |= INTSTS0_DVST
        self._update_irq()

    def send_setup(
        self,
        bm_request_type: int,
        b_request: int,
        w_value: int = 0,
        w_index: int = 0,
        w_length: int = 0,
        data: bytes = b"",
    ) -> None:
        """Deliver an 8-byte USB SETUP packet to Pipe 0 (DCP)."""
        self._usbreq = ((b_request & 0xFF) << 8) | (bm_request_type & 0xFF)
        self._usbval = w_value & 0xFFFF
        self._usbindx = w_index & 0xFFFF
        self._usbleng = w_length & 0xFFFF

        # Handle standard SET_ADDRESS / SET_CONFIGURATION hardware state transitions
        if (bm_request_type & 0x7F) == 0x00 and b_request == 0x05:
            # SET_ADDRESS: hardware updates USBADDR and DVSQ -> Address
            self._usbaddr = w_value & 0x7F
            self._dvsq = DVSQ_ADDRESS if self._usbaddr else DVSQ_DEFAULT
            self._intsts0_latched |= INTSTS0_DVST
        elif (bm_request_type & 0x7F) == 0x00 and b_request == 0x09:
            # SET_CONFIGURATION: hardware transitions DVSQ -> Configured
            self._dvsq = DVSQ_CONFIGURED if w_value else DVSQ_ADDRESS
            self._intsts0_latched |= INTSTS0_DVST

        self._control_in_data.clear()
        self._pipes[0].tx_buf.clear()
        self._pipes[0].rx_queue.clear()
        self._pipes[0].rx_current.clear()

        if w_length == 0:
            self._ctsq = CTSQ_WR_NODATA_STATUS
        elif bm_request_type & 0x80:
            self._ctsq = CTSQ_RD_DATA
        else:
            self._ctsq = CTSQ_WR_DATA
            if data:
                self._pipes[0].rx_queue.append(bytes(data[:w_length]))
                self._brdysts |= 1 << 0

        self._intsts0_latched |= INTSTS0_VALID | INTSTS0_CTRT
        self._update_irq()

    def take_control_in(self) -> bytes:
        """Return and clear bytes sent by firmware on Control IN (Pipe 0)."""
        out = bytes(self._control_in_data)
        self._control_in_data.clear()
        return out

    def find_pipe(self, *, direction_in: bool, epnum: int | None = None) -> int | None:
        """Find a configured non-zero pipe matching direction and optional endpoint number."""
        for idx in range(1, NUM_PIPES):
            pipe = self._pipes[idx]
            if pipe.cfg == 0:
                continue
            if pipe.is_in != direction_in:
                continue
            if epnum is not None and pipe.epnum != epnum:
                continue
            return idx
        return None

    def inject_bulk_out(self, data: bytes | str, *, pipe: int | None = None, epnum: int | None = None) -> int:
        """Inject host-to-device bulk OUT bytes (e.g. CI-V frame) into a bulk OUT pipe."""
        raw = bytes.fromhex(data.replace(" ", "")) if isinstance(data, str) else bytes(data)
        if not raw:
            return 0
        target = pipe if pipe is not None else self.find_pipe(direction_in=False, epnum=epnum)
        if target is None:
            # Default to Pipe 2 (standard Renesas CDC/bulk OUT pipe) if not yet configured
            target = 2
        if not 1 <= target < NUM_PIPES:
            raise ValueError(f"无效 USB 管道号: {target}")
        p = self._pipes[target]
        maxp = max(1, p.maxp & 0x07FF)
        for off in range(0, len(raw), maxp):
            p.rx_queue.append(raw[off : off + maxp])
        self._record_bulk(target, "OUT", raw)
        self._bulk_out_total += len(raw)
        self._load_next_rx_packet(target)
        self._brdysts |= 1 << target
        self._update_irq()
        return len(raw)

    def inject_civ(self, frame: bytes | str) -> int:
        """Inject a CI-V command frame over the USB bulk OUT endpoint."""
        return self.inject_bulk_out(frame)

    def _record_bulk(self, pipe: int, direction: str, data: bytes) -> None:
        self._traffic.append(dict(pipe=pipe, direction=direction, size=len(data), hex=data[:64].hex(" ")))

    def take_bulk_in(self) -> list[tuple[int, bytes]]:
        """Drain device-to-host bulk IN packets captured from firmware."""
        items = list(self._bulk_in_packets)
        self._bulk_in_packets.clear()
        return items

    def configure(self, **kwargs: Any) -> None:
        """Handle runtime monitor configuration for USB simulation."""
        if "connected" in kwargs:
            self.set_vbus(bool(kwargs["connected"]))
        if kwargs.get("bus_reset"):
            self.bus_reset()
        if "civ" in kwargs and kwargs["civ"]:
            self.inject_civ(kwargs["civ"])
        if "bulk_out" in kwargs and kwargs["bulk_out"]:
            self.inject_bulk_out(
                kwargs["bulk_out"],
                pipe=kwargs.get("pipe"),
                epnum=kwargs.get("epnum"),
            )

    def tick(self, ms: int = 1) -> None:
        if ms <= 0:
            return
        self._frmnum = (self._frmnum + ms) & 0x07FF
        if self._pending_reset_ticks > 0:
            self._pending_reset_ticks -= ms
            if self._pending_reset_ticks <= 0:
                self._pending_reset_ticks = 0
                if self._vbus_connected and self.pullup_enabled:
                    self.bus_reset()

    # -- Internal FIFO & Pipe helpers --------------------------------------

    def _fifo_pipe_index(self, fifosel: int) -> int:
        return fifosel & 0x0F

    def _load_next_rx_packet(self, pipe_idx: int) -> None:
        p = self._pipes[pipe_idx]
        if not p.rx_current and p.rx_queue:
            p.rx_current.extend(p.rx_queue.popleft())

    def _commit_tx_pipe(self, pipe_idx: int) -> None:
        p = self._pipes[pipe_idx]
        if pipe_idx == 0:
            if p.tx_buf:
                self._control_in_data.extend(p.tx_buf)
                p.tx_buf.clear()
            self._bempsts |= 1 << 0
            self._update_irq()
            return
        if p.tx_buf:
            payload = bytes(p.tx_buf)
            p.tx_buf.clear()
            self._bulk_in_packets.append((pipe_idx, payload))
            self._record_bulk(pipe_idx, "IN", payload)
            self._bulk_in_total += len(payload)
            self._bempsts |= 1 << pipe_idx
            self._update_irq()

    def _read_fifo(self, fifosel: int, size: int, sub_off: int) -> int:
        pipe_idx = self._fifo_pipe_index(fifosel)
        if pipe_idx >= NUM_PIPES:
            return 0
        self._load_next_rx_packet(pipe_idx)
        p = self._pipes[pipe_idx]
        chunk = bytes(p.rx_current[:size])
        del p.rx_current[:size]
        if not p.rx_current and p.rx_queue:
            self._load_next_rx_packet(pipe_idx)
            self._brdysts |= 1 << pipe_idx
            self._update_irq()
        chunk = chunk.ljust(size, b"\x00")
        if size == 1:
            return chunk[0]
        if size == 2:
            return int.from_bytes(chunk, "big" if (fifosel & (1 << 8)) else "little")
        return int.from_bytes(chunk, "big" if (fifosel & (1 << 8)) else "little")

    def _write_fifo(self, fifosel: int, size: int, value: int) -> None:
        pipe_idx = self._fifo_pipe_index(fifosel)
        if pipe_idx >= NUM_PIPES:
            return
        p = self._pipes[pipe_idx]
        if size == 1:
            p.tx_buf.append(value & 0xFF)
        elif size == 2:
            order = "big" if (fifosel & (1 << 8)) else "little"
            p.tx_buf.extend((value & 0xFFFF).to_bytes(2, order))
        else:
            order = "big" if (fifosel & (1 << 8)) else "little"
            p.tx_buf.extend((value & 0xFFFFFFFF).to_bytes(4, order))

    def _read_fifoctr(self, fifosel: int) -> int:
        pipe_idx = self._fifo_pipe_index(fifosel)
        if pipe_idx >= NUM_PIPES:
            return FIFOCTR_FRDY
        self._load_next_rx_packet(pipe_idx)
        dtln = len(self._pipes[pipe_idx].rx_current) & FIFOCTR_DTLN_MASK
        return FIFOCTR_FRDY | dtln

    def _write_fifoctr(self, fifosel: int, value: int) -> None:
        pipe_idx = self._fifo_pipe_index(fifosel)
        if pipe_idx >= NUM_PIPES:
            return
        p = self._pipes[pipe_idx]
        if value & FIFOCTR_BCLR:
            p.tx_buf.clear()
            p.rx_current.clear()
        if value & FIFOCTR_BVAL:
            # Always commit if PID is already BUF, or mark ready for when PID becomes BUF
            if p.pid == PID_BUF:
                self._commit_tx_pipe(pipe_idx)

    # -- MMIO read / write -------------------------------------------------

    def _read(self, addr: int, size: int) -> int:
        offset = addr - self.base
        # FIFO windows (4-byte aligned, supporting 8-bit BE access at +3)
        if REG_CFIFO <= offset < REG_CFIFO + 4:
            return self._read_fifo(self._cfifosel, size, offset - REG_CFIFO)
        if REG_D0FIFO <= offset < REG_D0FIFO + 4:
            return self._read_fifo(self._d0fifosel, size, offset - REG_D0FIFO)
        if REG_D1FIFO <= offset < REG_D1FIFO + 4:
            return self._read_fifo(self._d1fifosel, size, offset - REG_D1FIFO)

        val = self._read_reg16(offset & ~1)
        if size == 1:
            return (val >> 8) & 0xFF if (offset & 1) == 0 else val & 0xFF
        if size == 4:
            lo = self._read_reg16((offset & ~1) + 2)
            return ((val & 0xFFFF) << 16) | (lo & 0xFFFF)
        return val & 0xFFFF

    def _write(self, addr: int, size: int, value: int) -> None:
        offset = addr - self.base
        if REG_CFIFO <= offset < REG_CFIFO + 4:
            self._write_fifo(self._cfifosel, size, value)
            return
        if REG_D0FIFO <= offset < REG_D0FIFO + 4:
            self._write_fifo(self._d0fifosel, size, value)
            return
        if REG_D1FIFO <= offset < REG_D1FIFO + 4:
            self._write_fifo(self._d1fifosel, size, value)
            return

        if size == 4:
            self._write_reg16(offset & ~1, (value >> 16) & 0xFFFF)
            self._write_reg16((offset & ~1) + 2, value & 0xFFFF)
            return
        if size == 1:
            reg_off = offset & ~1
            cur = self._read_reg16(reg_off)
            if (offset & 1) == 0:
                val16 = ((value & 0xFF) << 8) | (cur & 0xFF)
            else:
                val16 = (cur & 0xFF00) | (value & 0xFF)
            self._write_reg16(reg_off, val16)
            return
        self._write_reg16(offset & ~1, value & 0xFFFF)

    def _read_reg16(self, offset: int) -> int:
        if offset == REG_SYSCFG:
            return self._syscfg
        if offset == REG_BUSWAIT:
            return self._buswait
        if offset == REG_SYSSTS0:
            # LNST=01 (J-state) when VBUS connected and D+ pull-up enabled
            return 0x0001 if (self._vbus_connected and self.pullup_enabled) else 0x0000
        if offset == REG_PLLSTA:
            # PLLLOCK (bit 0) = 1 so firmware init loop at 0xFFF7AE07 completes immediately
            return 0x0001
        if offset == REG_DVSTCTR0:
            return self._dvstctr0
        if offset == REG_TESTMODE:
            return self._testmode
        if offset == REG_CFIFOSEL:
            return self._cfifosel
        if offset == REG_CFIFOCTR:
            return self._read_fifoctr(self._cfifosel)
        if offset == REG_D0FIFOSEL:
            return self._d0fifosel
        if offset == REG_D0FIFOCTR:
            return self._read_fifoctr(self._d0fifosel)
        if offset == REG_D1FIFOSEL:
            return self._d1fifosel
        if offset == REG_D1FIFOCTR:
            return self._read_fifoctr(self._d1fifosel)
        if offset == REG_INTENB0:
            return self._intenb0
        if offset == REG_BRDYENB:
            return self._brdyenb
        if offset == REG_NRDYENB:
            return self._nrdyenb
        if offset == REG_BEMPENB:
            return self._bempenb
        if offset == REG_SOFCFG:
            return self._sofcfg
        if offset == REG_PHYSET:
            return self._physet
        if offset == REG_INTSTS0:
            return self._compute_intsts0()
        if offset == REG_BRDYSTS:
            return self._brdysts
        if offset == REG_NRDYSTS:
            return self._nrdysts
        if offset == REG_BEMPSTS:
            return self._bempsts
        if offset == REG_FRMNUM:
            return self._frmnum
        if offset == REG_UFRMNUM:
            return self._ufrmnum
        if offset == REG_USBADDR:
            return self._usbaddr
        if offset == REG_USBREQ:
            return self._usbreq
        if offset == REG_USBVAL:
            return self._usbval
        if offset == REG_USBINDX:
            return self._usbindx
        if offset == REG_USBLENG:
            return self._usbleng
        if offset == REG_DCPCFG:
            return self._pipes[0].cfg
        if offset == REG_DCPMAXP:
            return self._pipes[0].maxp
        if offset == REG_DCPCTR:
            return self._pipes[0].ctr | PIPECTR_BSTS
        if offset == REG_PIPESEL:
            return self._pipesel
        if offset == REG_PIPECFG:
            return self._pipes[self._pipesel].cfg if self._pipesel < NUM_PIPES else 0
        if offset == REG_PIPEBUF:
            return self._pipes[self._pipesel].buf if self._pipesel < NUM_PIPES else 0
        if offset == REG_PIPEMAXP:
            return self._pipes[self._pipesel].maxp if self._pipesel < NUM_PIPES else 0
        if offset == REG_PIPEPERI:
            return self._pipes[self._pipesel].peri if self._pipesel < NUM_PIPES else 0
        if REG_PIPE1CTR <= offset <= REG_PIPE9CTR:
            idx = 1 + (offset - REG_PIPE1CTR) // 2
            return self._pipes[idx].ctr | PIPECTR_BSTS
        if REG_PIPE1TRE <= offset <= REG_PIPE5TRN:
            rel = offset - REG_PIPE1TRE
            idx = 1 + rel // 4
            return self._pipes[idx].tre if (rel % 4) == 0 else self._pipes[idx].trn
        if offset == REG_SUSPMODE:
            return self._suspmode
        return 0

    def _write_reg16(self, offset: int, value: int) -> None:
        if offset == REG_SYSCFG:
            old_pullup = self.pullup_enabled
            self._syscfg = value
            if not old_pullup and self.pullup_enabled and self._vbus_connected and self._auto_reset_on_pullup:
                # Schedule a host bus reset shortly after D+ pull-up is asserted
                self._pending_reset_ticks = 5
            return
        if offset == REG_BUSWAIT:
            self._buswait = value
            return
        if offset == REG_DVSTCTR0:
            # Preserve read-only RHST bits [2:0]
            self._dvstctr0 = (value & ~0x0007) | (self._dvstctr0 & 0x0007)
            return
        if offset == REG_TESTMODE:
            self._testmode = value
            return
        if offset == REG_CFIFOSEL:
            self._cfifosel = value
            return
        if offset == REG_CFIFOCTR:
            self._write_fifoctr(self._cfifosel, value)
            return
        if offset == REG_D0FIFOSEL:
            self._d0fifosel = value
            return
        if offset == REG_D0FIFOCTR:
            self._write_fifoctr(self._d0fifosel, value)
            return
        if offset == REG_D1FIFOSEL:
            self._d1fifosel = value
            return
        if offset == REG_D1FIFOCTR:
            self._write_fifoctr(self._d1fifosel, value)
            return
        if offset == REG_INTENB0:
            self._intenb0 = value
            self._update_irq()
            return
        if offset == REG_BRDYENB:
            self._brdyenb = value & 0x03FF
            self._update_irq()
            return
        if offset == REG_NRDYENB:
            self._nrdyenb = value & 0x03FF
            self._update_irq()
            return
        if offset == REG_BEMPENB:
            self._bempenb = value & 0x03FF
            self._update_irq()
            return
        if offset == REG_SOFCFG:
            self._sofcfg = value
            return
        if offset == REG_PHYSET:
            self._physet = value
            return
        if offset == REG_INTSTS0:
            # Write-0-to-clear on status bits; writing 1 leaves bit unchanged
            self._intsts0_latched &= (value | ~INTSTS0_W0C_MASK) & 0xFFFF
            return
        if offset == REG_BRDYSTS:
            self._brdysts &= value & 0x03FF
            return
        if offset == REG_NRDYSTS:
            self._nrdysts &= value & 0x03FF
            return
        if offset == REG_BEMPSTS:
            self._bempsts &= value & 0x03FF
            return
        if offset == REG_DCPCFG:
            self._pipes[0].cfg = value
            return
        if offset == REG_DCPMAXP:
            self._pipes[0].maxp = value
            return
        if offset == REG_DCPCTR:
            p0 = self._pipes[0]
            if value & PIPECTR_SQSET:
                p0.ctr |= PIPECTR_SQMON
            if value & PIPECTR_SQCLR:
                p0.ctr &= ~PIPECTR_SQMON
            p0.ctr = (p0.ctr & ~PIPECTR_PID_MASK) | (value & PIPECTR_PID_MASK)
            if value & DCPCTR_CCPL:
                self._ctsq = CTSQ_IDLE
                self._control_transfers += 1
            if p0.pid == PID_BUF:
                if p0.tx_buf or self._ctsq == CTSQ_RD_DATA:
                    self._commit_tx_pipe(0)
            return
        if offset == REG_PIPESEL:
            self._pipesel = value & 0x0F
            return
        if offset == REG_PIPECFG and self._pipesel < NUM_PIPES:
            self._pipes[self._pipesel].cfg = value
            return
        if offset == REG_PIPEBUF and self._pipesel < NUM_PIPES:
            self._pipes[self._pipesel].buf = value
            return
        if offset == REG_PIPEMAXP and self._pipesel < NUM_PIPES:
            self._pipes[self._pipesel].maxp = value
            return
        if offset == REG_PIPEPERI and self._pipesel < NUM_PIPES:
            self._pipes[self._pipesel].peri = value
            return
        if REG_PIPE1CTR <= offset <= REG_PIPE9CTR:
            idx = 1 + (offset - REG_PIPE1CTR) // 2
            p = self._pipes[idx]
            if value & PIPECTR_ACLRM:
                p.tx_buf.clear()
                p.rx_queue.clear()
                p.rx_current.clear()
            if value & PIPECTR_SQSET:
                p.ctr |= PIPECTR_SQMON
            if value & PIPECTR_SQCLR:
                p.ctr &= ~PIPECTR_SQMON
            p.ctr = (p.ctr & ~PIPECTR_PID_MASK) | (value & PIPECTR_PID_MASK)
            if p.pid == PID_BUF and p.tx_buf:
                self._commit_tx_pipe(idx)
            return
        if REG_PIPE1TRE <= offset <= REG_PIPE5TRN:
            rel = offset - REG_PIPE1TRE
            idx = 1 + rel // 4
            if (rel % 4) == 0:
                self._pipes[idx].tre = value
            else:
                self._pipes[idx].trn = value
            return
        if offset == REG_SUSPMODE:
            self._suspmode = value

    # -- Diagnostics & Snapshots -------------------------------------------

    def diagnostics(self) -> dict[str, Any]:
        dvsq_names = {
            DVSQ_POWERED: "powered",
            DVSQ_DEFAULT: "default",
            DVSQ_ADDRESS: "address",
            DVSQ_CONFIGURED: "configured",
        }
        active_pipes = [
            {
                "pipe": i,
                "ep": p.epnum,
                "dir": "IN" if p.is_in else "OUT",
                "maxp": p.maxp & 0x07FF,
                "pid": p.pid,
                "rx_bytes": len(p.rx_current) + sum(map(len, p.rx_queue)),
                "tx_bytes": len(p.tx_buf),
            }
            for i, p in enumerate(self._pipes)
            if i > 0 and (p.cfg or p.rx_current or p.rx_queue or p.tx_buf)
        ]
        return {
            "ic23_p71": self._gpio.read_pin(PORT7, 1) if self._gpio else None,
            "vbus": self._vbus_connected,
            "enabled": bool(self._syscfg & SYSCFG_USBE),
            "pullup": self.pullup_enabled,
            "state": dvsq_names.get(self._dvsq, f"suspended({self._dvsq})"),
            "address": self._usbaddr,
            "irq_count": self._irq_count,
            "control_transfers": self._control_transfers,
            "bulk_in_bytes": self._bulk_in_total,
            "bulk_out_bytes": self._bulk_out_total,
            "traffic": list(self._traffic),
            "fifo_pipes": [sel & 15 for sel in (self._cfifosel, self._d0fifosel, self._d1fifosel)],
            "bulk_in_pending": len(self._bulk_in_packets),
            "pipes": active_pipes,
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "syscfg": self._syscfg,
            "buswait": self._buswait,
            "dvstctr0": self._dvstctr0,
            "testmode": self._testmode,
            "cfifosel": self._cfifosel,
            "d0fifosel": self._d0fifosel,
            "d1fifosel": self._d1fifosel,
            "intenb0": self._intenb0,
            "brdyenb": self._brdyenb,
            "nrdyenb": self._nrdyenb,
            "bempenb": self._bempenb,
            "sofcfg": self._sofcfg,
            "physet": self._physet,
            "suspmode": self._suspmode,
            "intsts0_latched": self._intsts0_latched,
            "brdysts": self._brdysts,
            "nrdysts": self._nrdysts,
            "bempsts": self._bempsts,
            "vbus_connected": self._vbus_connected,
            "dvsq": self._dvsq,
            "ctsq": self._ctsq,
            "usbaddr": self._usbaddr,
            "frmnum": self._frmnum,
            "ufrmnum": self._ufrmnum,
            "usbreq": self._usbreq,
            "usbval": self._usbval,
            "usbindx": self._usbindx,
            "usbleng": self._usbleng,
            "pipesel": self._pipesel,
            "pipes": [p.snapshot() for p in self._pipes],
            "control_in_data": self._control_in_data.hex(),
            "control_transfers": self._control_transfers,
            "traffic": list(self._traffic),
            "bulk_in_packets": [[idx, pkt.hex()] for idx, pkt in self._bulk_in_packets],
            "bulk_in_total": self._bulk_in_total,
            "bulk_out_total": self._bulk_out_total,
            "irq_count": self._irq_count,
            "pending_reset_ticks": self._pending_reset_ticks,
            "auto_reset_on_pullup": self._auto_reset_on_pullup,
        }

    def restore(self, data: dict[str, Any]) -> None:
        self._syscfg = int(data.get("syscfg", 0))
        self._buswait = int(data.get("buswait", 0x000F))
        self._dvstctr0 = int(data.get("dvstctr0", 0))
        self._testmode = int(data.get("testmode", 0))
        self._cfifosel = int(data.get("cfifosel", 0))
        self._d0fifosel = int(data.get("d0fifosel", 0))
        self._d1fifosel = int(data.get("d1fifosel", 0))
        self._intenb0 = int(data.get("intenb0", 0))
        self._brdyenb = int(data.get("brdyenb", 0))
        self._nrdyenb = int(data.get("nrdyenb", 0))
        self._bempenb = int(data.get("bempenb", 0))
        self._sofcfg = int(data.get("sofcfg", 0))
        self._physet = int(data.get("physet", 0))
        self._suspmode = int(data.get("suspmode", 0))
        self._intsts0_latched = int(data.get("intsts0_latched", 0))
        self._brdysts = int(data.get("brdysts", 0))
        self._nrdysts = int(data.get("nrdysts", 0))
        self._bempsts = int(data.get("bempsts", 0))
        self._vbus_connected = bool(data.get("vbus_connected", False))
        self._dvsq = int(data.get("dvsq", DVSQ_POWERED))
        self._ctsq = int(data.get("ctsq", CTSQ_IDLE))
        self._usbaddr = int(data.get("usbaddr", 0))
        self._frmnum = int(data.get("frmnum", 0))
        self._ufrmnum = int(data.get("ufrmnum", 0))
        self._usbreq = int(data.get("usbreq", 0))
        self._usbval = int(data.get("usbval", 0))
        self._usbindx = int(data.get("usbindx", 0))
        self._usbleng = int(data.get("usbleng", 0))
        self._pipesel = int(data.get("pipesel", 0))
        pipes_data = data.get("pipes", [])
        self._pipes = [_PipeState() for _ in range(NUM_PIPES)]
        for idx, pdata in enumerate(pipes_data[:NUM_PIPES]):
            self._pipes[idx].restore(pdata)
        self._control_in_data = bytearray.fromhex(data.get("control_in_data", ""))
        self._control_transfers = int(data.get("control_transfers", 0))
        self._traffic = deque(data.get("traffic", []), maxlen=8)
        self._bulk_in_packets = deque(
            (int(idx), bytes.fromhex(raw)) for idx, raw in data.get("bulk_in_packets", [])
        )
        self._bulk_in_total = int(data.get("bulk_in_total", 0))
        self._bulk_out_total = int(data.get("bulk_out_total", 0))
        self._irq_count = int(data.get("irq_count", 0))
        self._pending_reset_ticks = int(data.get("pending_reset_ticks", 0))
        self._auto_reset_on_pullup = bool(data.get("auto_reset_on_pullup", True))
