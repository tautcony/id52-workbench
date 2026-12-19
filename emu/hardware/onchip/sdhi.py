"""On-chip SD host controller (SDHI, base ``0x0008AC00``) and a virtual SD card.

Register layout follows the Renesas/TMIO SDHI block with 32-bit registers.
Offsets, flag bits, and firmware behaviour were checked against the 1.27
component1 image (see ``docs/hardware/sd-card.md``).  The card is an SD 2.0
high-capacity (block-addressed) card backed by a ``bytearray`` image.  Commands
complete instantly, so ``CBSY`` never reads as set.  Interrupts are not wired
because the firmware polls ``SD_INFO1``/``SD_INFO2``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from emu.core.memory import MemoryBus

SDHI_BASE = 0x0008AC00
SDHI_SIZE = 0x200
DMA_MODE = 0x1B0  # bit1 routes BUF0 to the DMAC
DMA_MODE_EN = 0x02

# DMAC channel 2 moves sector data; the firmware routes SDHI buffer requests
# (ICU vector 44, DMRSR2) to it and takes DMAC2I (vector 122) on completion.
DMAC2_BASE = 0x00082080
DMAC2_CHANNEL = 2
SDHI_DMA_VECTOR = 44
DMAC2I_VECTOR = 122
DMINT_DTIE = 0x10

# Register offsets.
CMD = 0x00
ARG = 0x08
STOP = 0x10
SECCNT = 0x14
RSP0, RSP1, RSP2, RSP3 = 0x18, 0x20, 0x28, 0x30
INFO1 = 0x38
INFO2 = 0x3C
INFO1_MASK = 0x40
INFO2_MASK = 0x44
SIZE = 0x4C
BUF0 = 0x60
SOFT_RST = 0xE0

# SD_INFO1 bits.
INFO1_RE = 0x01  # response end
INFO1_AE = 0x04  # access (data) end
INFO1_CD = 0x20  # card present (level)
INFO1_WP = 0x80  # writable (level); matches the Linux TMIO sense
# SD_INFO2 bits.
INFO2_RSPTO = 0x40
INFO2_RXRDY = 0x100
INFO2_TXRQ = 0x200
INFO2_SCLKDIVEN = 0x2000  # level: clock divider idle (no busy)
INFO2_ERRORS = 0x007F

CMD_APP = 0x40
CMD_DATA = 0x800
CMD_READ = 0x1000
CMD_MULTI = 0x2000

BLOCK = 512

# Response kinds from the command word bits 10:8.
RESP_R1, RESP_R1B, RESP_R2, RESP_R3, RESP_NONE = 4, 5, 6, 7, 3

OCR = 0xC0FF8000  # powered-up, CCS=1 (high capacity), 2.7-3.6 V
RCA = 0x0001

# Card states (CURRENT_STATE field of the status word).
IDLE, READY, IDENT, STBY, TRAN, DATA, RCV, PRG = range(8)

ST_ILLEGAL = 1 << 22
ST_APP_CMD = 1 << 5
ST_READY = 1 << 8


def _field(value: int, hi: int, lo: int, bits: int) -> int:
    """Place ``bits`` at [hi:lo] of a register image."""
    return (bits & ((1 << (hi - lo + 1)) - 1)) << lo


def build_cid() -> int:
    cid = 0
    cid |= _field(0, 127, 120, 0xAA)
    cid |= _field(0, 119, 104, int.from_bytes(b"ID", "big"))
    cid |= _field(0, 103, 64, int.from_bytes(b"VSD01", "big"))
    cid |= _field(0, 63, 56, 0x10)
    cid |= _field(0, 55, 24, 0x12345678)
    cid |= _field(0, 19, 8, 0x5C1)
    return cid | 1  # CRC left 0, end bit 1


def build_csd(blocks: int) -> int:
    c_size = max(blocks // 1024 - 1, 0)
    csd = _field(0, 127, 126, 1) | _field(0, 119, 112, 0x0E) | _field(0, 103, 96, 0x32)
    csd |= _field(0, 95, 84, 0x5B5) | _field(0, 83, 80, 9)
    csd |= _field(0, 69, 48, c_size) | _field(0, 46, 46, 1) | _field(0, 45, 39, 0x7F)
    csd |= _field(0, 28, 26, 2) | _field(0, 25, 22, 9)
    return csd | 1


class SdCard:
    """SD 2.0 SDHC card in SD bus mode."""

    def __init__(self, image: bytearray, *, init_polls: int = 1, path: Path | None = None) -> None:
        if len(image) < 1024 * BLOCK or len(image) % BLOCK:
            raise ValueError("SD image must be a multiple of 512 bytes and at least 512 KiB")
        self.image = image
        self.blocks = len(image) // BLOCK
        self.init_polls = init_polls
        self.path = path
        self.reads = 0
        self.writes = 0
        self.log: list[tuple[int, bool, int]] = []
        self.reset()

    def write_sector(self, lba: int, data: bytes | bytearray) -> None:
        """Write one 512-byte sector in memory and sync to backing file if set."""
        if lba >= self.blocks:
            return
        sector = bytes(data[:BLOCK])
        off = lba * BLOCK
        self.image[off : off + BLOCK] = sector
        self.writes += len(sector)
        if self.path is not None:
            mode = "r+b" if self.path.exists() else "wb"
            with open(self.path, mode) as f:
                f.seek(off)
                f.write(sector)

    def reset(self) -> None:
        self.state = IDLE
        self.app = False
        self.polls = 0
        self.block_len = BLOCK
        self.bus4 = False

    def status(self) -> int:
        return (self.state << 9) | ST_READY | (ST_APP_CMD if self.app else 0)

    def execute(self, index: int, app: bool, arg: int):
        """Return ``None`` (no response), an int (R1/R3/R6/R7) or a 120-bit R2 payload.

        Also returns the kind of data phase as the second value: ``None``,
        ``("read", lba, scr_bytes_or_None)`` or ``("write", lba)``.
        """
        app = app or self.app
        self.app = False
        self.log.append((index, app, arg))
        if index == 0 and not app:
            self.reset()
            return None, None
        if app:
            return self._acmd(index, arg)
        if index == 55:
            self.app = True
            return self.status(), None
        if index == 8:
            if self.state != IDLE or (arg >> 8) & 0xF != 1:
                return None, None
            return arg & 0xFFF, None
        if index == 2 and self.state == READY:
            self.state = IDENT
            return build_cid() >> 8, None
        if index == 3 and self.state in (IDENT, STBY):
            self.state = STBY
            return (RCA << 16) | (self.state << 9) | ST_READY, None
        if index in (9, 10) and self.state == STBY and (arg >> 16) == RCA:
            return (build_csd(self.blocks) if index == 9 else build_cid()) >> 8, None
        if index == 7:
            if self.state in (STBY, TRAN) and (arg >> 16) == RCA:
                self.state = TRAN
                return self.status(), None
            if self.state == TRAN:
                self.state = STBY
            return None, None
        if index == 13 and self.state in (STBY, TRAN):
            return self.status(), None
        if self.state != TRAN:
            return None, None
        if index == 16:
            self.block_len = arg or BLOCK
            return self.status(), None
        if index in (17, 18):
            return self._lba_cmd("read", arg)
        if index in (24, 25):
            return self._lba_cmd("write", arg)
        if index == 12:
            return self.status(), None
        if index == 6:
            return self.status(), ("read", 0, self._switch_status(arg))
        return self.status() | ST_ILLEGAL, None

    def _lba_cmd(self, kind: str, lba: int):
        if lba >= self.blocks:
            return self.status() | (1 << 31), None  # OUT_OF_RANGE
        return self.status(), (kind, lba, None)

    @staticmethod
    def _switch_status(arg: int) -> bytes:
        """64-byte CMD6 status: default-speed only, nothing switched."""
        out = bytearray(64)
        out[13] = 0x01  # group 1 supports function 0 (default speed) only
        out[16] = 0x0F if arg & 0xF == 1 else 0x00  # requested high speed fails
        return bytes(out)

    def _acmd(self, index: int, arg: int):
        if index == 41 and self.state in (IDLE, READY):
            if arg & 0xFFFFFF == 0:  # inquiry; no state change
                return OCR & 0x7FFFFFFF, None
            self.polls += 1
            if self.polls <= self.init_polls:
                return OCR & 0x7FFFFFFF, None
            self.state = READY
            return OCR, None
        if self.state not in (STBY, TRAN):
            return None, None
        if index == 6:
            self.bus4 = bool(arg & 2)
            return self.status(), None
        if index == 51 and self.state == TRAN:
            scr = bytes([0x02, 0x35, 0x80, 0x00, 0, 0, 0, 0])  # SD 2.0, 1/4-bit, no security
            return self.status(), ("read", 0, scr)
        if index == 13 and self.state == TRAN:
            return self.status(), ("read", 0, bytes(64))
        return self.status() | ST_ILLEGAL, None


class SdhiController:
    """SDHI register block with an optional inserted card."""

    def __init__(self, card: SdCard | None = None) -> None:
        self.card = card
        self.inserted = True
        self.mem: MemoryBus | None = None
        self.icu = None
        self.dmac: dict[int, int] = {}
        self._dma_armed = False
        self._dma_left = 0
        self.trace: list[tuple[int, str, int, int]] | None = None  # (pc, r/w, offset, value)
        self.reset()
        self.commands: list[tuple[int, int]] = []

    def reset(self) -> None:
        self.regs: dict[int, int] = {}
        self.info1 = 0
        self.info2 = 0
        self.rsp = [0, 0, 0, 0]
        self.argument = 0
        self.rx = bytearray()
        self.tx = bytearray()
        self.xfer: tuple[str, int] | None = None  # (kind, next lba)
        self.xfer_left = 0
        self.fixed: bytes | None = None
        if self.card is not None:
            self.card.reset()

    # -- bus wiring -----------------------------------------------------
    def install(self, mem: MemoryBus, icu=None) -> None:
        self.mem, self.icu = mem, icu
        def bind(off: int, get: Callable[[], int], set_: Callable[[int], None]) -> None:
            def read() -> int:
                value = get()
                if self.trace is not None:
                    self.trace.append((mem.current_pc or 0, "r", off, value))
                return value

            def write(value: int) -> None:
                if self.trace is not None:
                    self.trace.append((mem.current_pc or 0, "w", off, value))
                set_(value)

            mem.bind_register(SDHI_BASE + off, 4, read, write, name=f"sdhi:{off:#04x}")

        for off in range(0, SDHI_SIZE, 4):
            if off in (CMD, ARG, INFO1, INFO2, BUF0, STOP, SOFT_RST, RSP0, RSP1, RSP2, RSP3, DMA_MODE):
                continue
            bind(off, lambda o=off: self.regs.get(o, 0), lambda v, o=off: self.regs.__setitem__(o, v))
        bind(CMD, lambda: 0, self._command)
        bind(ARG, lambda: self.argument, self._set_arg)
        bind(STOP, lambda: self.regs.get(STOP, 0), self._write_stop)
        bind(SOFT_RST, lambda: self.regs.get(SOFT_RST, 0), self._write_reset)
        for i, off in enumerate((RSP0, RSP1, RSP2, RSP3)):
            bind(off, lambda i=i: self.rsp[i], lambda v: None)
        bind(INFO1, self.read_info1, self._write_info1)
        bind(INFO2, self.read_info2, self._write_info2)
        bind(BUF0, self._read_buf, self._write_buf)
        bind(DMA_MODE, lambda: self.regs.get(DMA_MODE, 0), self._write_dma_mode)
        self._install_dmac(mem)

    def _install_dmac(self, mem: MemoryBus) -> None:
        regs = self.dmac

        def bind(off: int, width: int, set_hook: Callable[[], None] | None = None) -> None:
            def write(value: int) -> None:
                regs[off] = value
                if self.trace is not None:
                    self.trace.append((mem.current_pc or 0, "dw", off, value))
                if set_hook is not None:
                    set_hook()

            mem.bind_register(DMAC2_BASE + off, width, lambda: regs.get(off, 0), write, name=f"sdhi-dmac2:{off:#04x}")

        for off, width in ((0x00, 4), (0x04, 4), (0x08, 4), (0x0C, 4), (0x10, 2), (0x13, 1),
                           (0x14, 2), (0x18, 4), (0x1D, 1), (0x1F, 1)):
            bind(off, width)
        bind(0x1C, 1, self._enable_dmac)
        mem.bind_register(DMAC2_BASE + 0x1E, 1, lambda: regs.get(0x1E, 0),
                          lambda v: regs.__setitem__(0x1E, regs.get(0x1E, 0) & v), name="sdhi-dmac2:DMSTS")

    def _write_dma_mode(self, value: int) -> None:
        self.regs[DMA_MODE] = value
        self._pump()

    # -- DMAC channel 2 -------------------------------------------------
    def _enable_dmac(self) -> None:
        d = self.dmac
        if d.get(0x1C, 0) & 1 and not self._dma_armed:
            # Block mode (DMTMD.MD=2): DMCRAL words per block, DMCRB blocks
            # (16-bit register at +0x0C, so the high half of a 32-bit write).
            # Normal mode (MD=0): DMCRA words.
            if (d.get(0x10, 0) >> 14) & 3 == 2:
                self._dma_left = (d.get(0x08, 0) & 0xFFFF) * (d.get(0x0C, 0) >> 16)
            else:
                self._dma_left = d.get(0x08, 0)
            # A channel enabled with an exhausted count moves nothing; the
            # driver rewrites DMCRB before each sector.
            self._dma_armed = self._dma_left > 0
        elif not d.get(0x1C, 0) & 1:
            self._dma_armed = False
        self._pump()

    def _pump(self) -> None:
        """Nothing to do inline: ``tick`` drains the buffer at the next tick boundary.

        Real DMA needs time to move a block, so the firmware polling
        ``SD_INFO2`` sees ``RXRDY``/``TXRQ`` before the buffer drains. Draining
        at once would clear the flag the firmware is waiting for.
        """

    def tick(self) -> None:
        """Advance DMA once per guest tick (call after the CPU slice)."""
        self._drain()

    def _drain(self) -> None:
        """Move buffered words while DMA is routed to BUF0 and the channel is enabled."""
        d, mem = self.dmac, self.mem
        if mem is None or not self._dma_armed or not self.regs.get(DMA_MODE, 0) & DMA_MODE_EN:
            return
        if self.icu is not None and self.icu.dmrsr[DMAC2_CHANNEL] != SDHI_DMA_VECTOR:
            return
        if (d.get(0x10, 0) >> 8) & 3 != 2:  # 32-bit units only
            return
        src, dst = d.get(0x00, 0), d.get(0x04, 0)
        reading = src == SDHI_BASE + BUF0
        while self._dma_left and (
            self.rx if reading else (self.xfer and self.xfer[0] == "write")
        ):
            if reading:
                mem.write_u32(dst, self._read_buf())
                dst = (dst + 4) & 0xFFFFFFFF
            else:
                self._write_buf(mem.read_u32(src))
                src = (src + 4) & 0xFFFFFFFF
            self._dma_left -= 1
        d[0x04 if reading else 0x00] = dst if reading else src
        if self._dma_left == 0:
            d[0x1C] = 0
            d[0x0C] = 0  # block count is consumed; DMCRAL reloads from DMCRAH
            d[0x1E] = d.get(0x1E, 0) | 0x10  # DTIF
            self._dma_armed = False
            if d.get(0x13, 0) & DMINT_DTIE and self.icu is not None:
                self.icu.raise_irq(DMAC2I_VECTOR)

    # -- status ---------------------------------------------------------
    def read_info1(self) -> int:
        level = (INFO1_CD | INFO1_WP) if (self.card is not None and self.inserted) else 0
        return self.info1 | level

    def read_info2(self) -> int:
        return self.info2 | INFO2_SCLKDIVEN

    def _write_info1(self, value: int) -> None:
        self.info1 &= value  # write 0 clears; levels are not latched

    def _write_info2(self, value: int) -> None:
        self.info2 &= value

    def _set_arg(self, value: int) -> None:
        self.argument = value & 0xFFFFFFFF

    def _write_reset(self, value: int) -> None:
        self.regs[SOFT_RST] = value
        if not value & 1:
            self.reset()

    def _write_stop(self, value: int) -> None:
        self.regs[STOP] = value & ~1
        if value & 1:
            self._end_transfer(done=False)

    # -- commands -------------------------------------------------------
    def _command(self, value: int) -> None:
        self.commands.append((value, self.argument))
        card = self.card
        self.info1 &= ~(INFO1_RE | INFO1_AE)
        self.info2 &= ~(INFO2_ERRORS | INFO2_RXRDY | INFO2_TXRQ)
        self.rsp = [0, 0, 0, 0]
        if card is None:
            self.info2 |= INFO2_RSPTO
            return
        self._end_transfer(done=False)
        index = value & 0x3F
        kind = (value >> 8) & 7
        response, data = card.execute(index, bool(value & CMD_APP), self.argument)
        if response is None:
            if kind != RESP_NONE:
                self.info2 |= INFO2_RSPTO
                return
        elif kind == RESP_R2:
            for i in range(4):
                self.rsp[i] = (response >> (32 * i)) & 0xFFFFFFFF
        elif kind != RESP_NONE:
            self.rsp[0] = response & 0xFFFFFFFF
        self.info1 |= INFO1_RE
        if data is not None and value & CMD_DATA:
            self._begin_transfer(value, data)

    # -- data phase -----------------------------------------------------
    def _begin_transfer(self, cmd: int, data: tuple) -> None:
        kind, lba, fixed = data
        self.fixed = fixed
        self.xfer = (kind, lba)
        count = self.regs.get(SECCNT, 0) & 0xFFFF
        self.xfer_left = 1 if fixed is not None or not cmd & CMD_MULTI else (count or 0x7FFFFFFF)
        if kind == "read":
            self._fill_rx()
        else:
            self.tx.clear()
            self.info2 |= INFO2_TXRQ
            self._pump()

    def _block_size(self) -> int:
        return len(self.fixed) if self.fixed is not None else (self.regs.get(SIZE, BLOCK) & 0x3FF) or BLOCK

    def _fill_rx(self) -> None:
        assert self.xfer is not None
        _, lba = self.xfer
        size = self._block_size()
        if self.fixed is not None:
            self.rx = bytearray(self.fixed)
        elif self.card is None or lba >= self.card.blocks:
            self.rx = bytearray(size)
        else:
            self.rx = bytearray(self.card.image[lba * BLOCK : lba * BLOCK + size])
            self.card.reads += size
        self.info2 |= INFO2_RXRDY
        self._pump()

    def _read_buf(self) -> int:
        if not self.rx:
            return 0
        word = bytes(self.rx[:4]).ljust(4, b"\0")
        del self.rx[:4]
        if not self.rx:
            self._block_done()
        return int.from_bytes(word, "big")

    def _write_buf(self, value: int) -> None:
        if self.xfer is None or self.xfer[0] != "write":
            return
        self.tx += value.to_bytes(4, "big")
        if len(self.tx) >= self._block_size():
            assert self.card is not None
            self.info2 &= ~INFO2_TXRQ
            _, lba = self.xfer
            self.card.write_sector(lba, self.tx)
            self.tx.clear()
            self._block_done()

    def _block_done(self) -> None:
        assert self.xfer is not None
        kind, lba = self.xfer
        self.info2 &= ~(INFO2_RXRDY | INFO2_TXRQ)
        self.xfer_left -= 1
        self.xfer = (kind, lba + 1)
        if self.xfer_left <= 0:
            self._end_transfer(done=True)
        elif kind == "read":
            self._fill_rx()
        else:
            self.info2 |= INFO2_TXRQ
            self._pump()

    def _end_transfer(self, *, done: bool) -> None:
        if self.xfer is None:
            return
        self.xfer = None
        self.rx.clear()
        self.tx.clear()
        self.info2 &= ~(INFO2_RXRDY | INFO2_TXRQ)
        if done:
            self.info1 |= INFO1_AE

    # -- snapshot -------------------------------------------------------
    def snapshot(self) -> dict:
        card = self.card
        return {
            "regs": {str(k): v for k, v in self.regs.items()},
            "info1": self.info1,
            "info2": self.info2,
            "rsp": list(self.rsp),
            "argument": self.argument,
            "rx": self.rx.hex(),
            "tx": self.tx.hex(),
            "xfer": list(self.xfer) if self.xfer else None,
            "xfer_left": self.xfer_left,
            "fixed": self.fixed.hex() if self.fixed is not None else None,
            "card": None
            if card is None
            else {
                "state": card.state,
                "app": card.app,
                "polls": card.polls,
                "block_len": card.block_len,
                "bus4": card.bus4,
                "reads": card.reads,
                "writes": card.writes,
            },
        }

    def restore(self, data: dict) -> None:
        self.regs = {int(k): int(v) for k, v in data["regs"].items()}
        self.info1, self.info2 = int(data["info1"]), int(data["info2"])
        self.rsp = [int(v) for v in data["rsp"]]
        self.argument = int(data["argument"])
        self.rx = bytearray.fromhex(data["rx"])
        self.tx = bytearray.fromhex(data["tx"])
        self.xfer = (data["xfer"][0], int(data["xfer"][1])) if data["xfer"] else None
        self.xfer_left = int(data["xfer_left"])
        self.fixed = bytes.fromhex(data["fixed"]) if data["fixed"] is not None else None
        card = data["card"]
        if card is not None and self.card is not None:
            self.card.state, self.card.app = int(card["state"]), bool(card["app"])
            self.card.polls, self.card.block_len = int(card["polls"]), int(card["block_len"])
            self.card.bus4 = bool(card["bus4"])
            self.card.reads = int(card.get("reads", 0))
            self.card.writes = int(card.get("writes", 0))
