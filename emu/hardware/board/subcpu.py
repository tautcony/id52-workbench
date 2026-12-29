"""Sub-CPU (IC2: ST STM32L051R8H6) GPIO bit-bang wire protocol device for ID-52 emulator."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable

from emu.hardware.board.power import PowerSupply
from emu.hardware.onchip.gpio import PORT4, PORT6, PORTG, GpioController

# Master -> Slave lines on PORT6 (all idle HIGH = 1).
PIN_CLK = 4
PIN_MOSI = 6
PIN_REQ = 7

# Slave -> Master lines on PORTG (all idle HIGH = 1).
PIN_ACK = 1
PIN_MISO = 6

FRAME_SYNC = 0xFB
FRAME_START = 0xFC
FRAME_END = 0xFE
FRAME_ESC = 0xFF

STATUS_PAYLOAD_LEN = 53
TX_REG_LEN = 64
ENCODER_OFFSET = 48
KEY_COLUMNS_MASK = 0x1F
INPUT_STATUS_OFFSET = 51
INPUT_STATUS_MASK = 0x07
PLL_LOCK_OFFSET = 52
PLL_LOCK_BITS = 0x0C
PLL_LOCK_MASK = 0x0D
DEFAULT_VERSION = b"302E00"
# 副控固件镜像（加载于 08000000）内固定的 8 字节版本串，如 "2.20-E00"；
# 其前 8 字节是另一个版本串（1.00-E00 / 1.01-E00，含义未确认），其后是 2 个指针。
VERSION_OFFSET = 0x7FF0
VERSION_LENGTH = 8
_VERSION_RE = re.compile(rb"\d\.\d\d-E\d\d")


def find_version(sub_code: bytes | bytearray | None) -> bytes:
    """读取副控固件在固定偏移处的版本，返回其状态帧 0..5 字节上报的格式。

    2.20-E00 去掉 `.` 与 `-` 后为 b"220E00"。没有副控镜像（如仅有 RX 组件的测试夹具）
    或该位置不是版本串时使用默认值。
    """
    if sub_code:
        raw = bytes(sub_code[VERSION_OFFSET:VERSION_OFFSET + VERSION_LENGTH])
        if _VERSION_RE.fullmatch(raw):
            return raw.replace(b".", b"").replace(b"-", b"")
    return DEFAULT_VERSION


def escape_payload(payload: bytes) -> bytes:
    """Escape any byte >= 0xFB as [0xFF, b & 0x0F]."""
    out = bytearray()
    for b in payload:
        if b >= 0xFB:
            out.append(FRAME_ESC)
            out.append(b & 0x0F)
        else:
            out.append(b)
    return bytes(out)


def unescape_payload(data: bytes | bytearray) -> bytes:
    """Decode [0xFF, 0x0B..0x0F] sequences back to 0xFB..0xFF."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if b == FRAME_ESC and i + 1 < n:
            nxt = data[i + 1]
            if 0x0B <= nxt <= 0x0F:
                out.append(nxt | 0xF0)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


def encode_frame(offset: int, payload: bytes, start: int = FRAME_START) -> bytes:
    """Build a wire frame: [start, offset] + escaped(payload) + [0xFE]."""
    return bytes([start & 0xFF, offset & 0xFF]) + escape_payload(payload) + bytes([FRAME_END])


class SubCpuDevice:
    """Emulates the ID-52 Sub-CPU attached via GPIO bit-bang on PORT6/PORTG."""

    def __init__(self, connected: bool = True, firmware: bytes | bytearray | None = None) -> None:
        """firmware 为副控固件镜像（component2），版本从中识别。"""
        self.version = find_version(firmware)
        self.connected: bool = connected
        self.encoders: list[int] = [0, 0]
        self.key_columns: int = KEY_COLUMNS_MASK
        self.ptt_pressed = False
        self.mic_ptt_pressed = False
        self.power = PowerSupply(self._drive_power)

        # Diagnostic counters.
        self.tx_frames: int = 0
        self.rx_frames: int = 0
        self.last_tx_frame: bytes = b""

        self._gpio: GpioController | None = None
        self._ack_level: int = 1
        self._miso_level: int = 1

        # Master -> Slave TX state.
        self._tx_active: bool = False
        self._tx_bit_idx: int = 0
        self._tx_cur_byte: int = 0
        self._tx_frame: bytearray = bytearray()

        # Slave -> Master RX state.
        self._rx_queue: deque[bytes] = deque()
        self._rx_active: bool = False
        self._rx_cur_frame: bytes = b""
        self._rx_byte_idx: int = 0
        self._rx_bit_idx: int = 0

        self._tx_regs: bytearray = bytearray(TX_REG_LEN)
        self._tx_watchers: list[tuple[int, Callable[[int], None]]] = []
        self._tx_range_watchers: list[tuple[int, int, Callable[[bytes], None]]] = []

    @property
    def _rx_pending(self) -> bool:
        return bool(self._rx_queue) and not self._rx_active

    def install(self, gpio: GpioController) -> None:
        """Attach pin watchers to GpioController and drive idle HIGH levels."""
        self._gpio = gpio
        gpio.set_default_pull(
            PORT6,
            (1 << PIN_CLK) | (1 << PIN_MOSI) | (1 << PIN_REQ),
            high=True,
        )
        self._set_ack(1)
        self._set_miso(1)

        gpio.watch_pin(PORT6, PIN_REQ, self._on_req)
        gpio.watch_pin(PORT6, PIN_CLK, self._on_clk)
        gpio.watch_pin(PORT6, PIN_MOSI, self._on_mosi)

    def reset(self) -> None:
        """Clear in-flight TX/RX state and queue, releasing ACK=1 and MISO=1."""
        self._tx_active = False
        self._tx_bit_idx = 0
        self._tx_cur_byte = 0
        self._tx_frame.clear()
        self._tx_regs[:] = bytes(TX_REG_LEN)

        self._rx_queue.clear()
        self._rx_active = False
        self._rx_cur_frame = b""
        self._rx_byte_idx = 0
        self._rx_bit_idx = 0

        self._set_ack(1)
        self._set_miso(1)

    def _drive_power(self, power: PowerSupply, notify: bool) -> None:
        if self._gpio is not None:
            self._gpio.set_external_input(PORT4, 0, int(power.battery_type == "dry"))
        if notify:
            self.queue_status_frame()

    @property
    def external_connected(self) -> bool:
        return self.power.external_connected

    @property
    def external_mv(self) -> int:
        return self.power.external_mv

    def power_state(self) -> dict:
        return self.power.power_state()

    def set_power(self, *args, **kwargs) -> None:
        self.power.set_power(*args, **kwargs)

    def build_status_payload(self) -> bytes:
        """Build the 53-byte Sub-CPU status payload."""
        buf = bytearray(STATUS_PAYLOAD_LEN)
        buf[0:6] = self.version
        buf[6:12] = b"010000"
        buf[32:48] = b"\x0C\x00" * 8
        for offset, sample in zip((36, 38, 40), self.power.samples()):
            buf[offset:offset + 2] = bytes(divmod(sample, 128))
        buf[48] = self.encoders[0] & 0xFF
        buf[49] = self.encoders[1] & 0xFF
        buf[50] = self.key_columns & KEY_COLUMNS_MASK  # STM32L051 0x8003d78: active-LOW bits 0..4 (& 0x1F)
        # Input status bit 0 (INTPTT) is active low; bit 1 (MIC_PTT) is active high (STM32L051 & 0x07).
        status = 0 if self.ptt_pressed else 0x01
        if self.mic_ptt_pressed:
            status |= 0x02
        buf[INPUT_STATUS_OFFSET] = status & INPUT_STATUS_MASK
        # Firmware reads bit 3 for the main receiver and bit 2 for the secondary receiver (STM32L051 & 0x0D).
        buf[PLL_LOCK_OFFSET] = PLL_LOCK_BITS & PLL_LOCK_MASK
        return bytes(buf)

    @staticmethod
    def _is_encoder_delta_frame(frame: bytes) -> bool:
        return (
            len(frame) >= 5
            and frame[0] == FRAME_START
            and frame[1] == ENCODER_OFFSET
            and len(unescape_payload(frame[2:-1])) == 2
        )

    def queue_status_slice(self, start: int, end: int) -> None:
        """Queue a status slice [start, end), coalescing with any pending status slice in _rx_queue."""
        start = max(0, min(STATUS_PAYLOAD_LEN, start))
        end = max(start, min(STATUS_PAYLOAD_LEN, end))
        if start >= end:
            return
        payload = self.build_status_payload()
        for idx, queued in enumerate(self._rx_queue):
            if queued and queued[0] == FRAME_START and not self._is_encoder_delta_frame(queued):
                q_start = queued[1]
                q_end = min(STATUS_PAYLOAD_LEN, q_start + len(unescape_payload(queued[2:-1])))
                m_start = min(q_start, start)
                m_end = max(q_end, end)
                self._rx_queue[idx] = encode_frame(m_start, payload[m_start:m_end])
                if not self._rx_active:
                    self._set_miso(0)
                return
        self._queue_frame(encode_frame(start, payload[start:end]))

    def queue_status_frame(self) -> None:
        """Queue a full 53-byte status frame at offset 0, replacing any pending status slice."""
        self.queue_status_slice(0, STATUS_PAYLOAD_LEN)

    def adjust_encoder(self, idx: int, delta: int) -> None:
        """Update encoder counter (0=DIAL, 1=VOL) and queue a 2-byte delta frame."""
        if idx not in (0, 1):
            raise ValueError(f"encoder index must be 0 or 1, got {idx}")
        self.encoders[idx] = (self.encoders[idx] + delta) & 0xFF
        self._queue_frame(encode_frame(ENCODER_OFFSET, bytes(self.encoders)))

    def _queue_frame(self, frame: bytes) -> None:
        self._rx_queue.append(frame)
        if not self._rx_active:
            self._set_miso(0)

    def _set_ack(self, level: int) -> None:
        self._ack_level = 1 if level else 0
        if self._gpio is not None:
            self._gpio.set_external_input(PORTG, PIN_ACK, self._ack_level)

    def _set_miso(self, level: int) -> None:
        self._miso_level = 1 if level else 0
        if self._gpio is not None:
            self._gpio.set_external_input(PORTG, PIN_MISO, self._miso_level)

    def _on_req(self, _port: int, _pin: int, old_lvl: int, new_lvl: int) -> None:
        if old_lvl == 1 and new_lvl == 0:
            # REQ falling edge: Master -> Slave TX request.
            if self.connected:
                self._set_ack(0)
                self._tx_active = True
                self._tx_bit_idx = 0
                self._tx_cur_byte = 0
                self._tx_frame.clear()
        elif old_lvl == 0 and new_lvl == 1:
            # REQ rising edge: end of Master -> Slave TX frame.
            self._set_ack(1)
            if self._tx_active:
                self._tx_active = False
                frame = bytes(self._tx_frame)
                self._tx_frame.clear()
                self._process_tx_frame(frame)

    def _on_clk(self, _port: int, _pin: int, old_lvl: int, new_lvl: int) -> None:
        if self._gpio is None:
            return
        if old_lvl == 0 and new_lvl == 1:
            # CLK rising edge: sample MOSI during Master -> Slave TX.
            if (
                self._tx_active
                and self._ack_level == 0
                and self._gpio.read_pin(PORT6, PIN_REQ) == 0
            ):
                mosi = self._gpio.read_pin(PORT6, PIN_MOSI)
                self._tx_cur_byte |= mosi << self._tx_bit_idx
                self._tx_bit_idx += 1
                if self._tx_bit_idx == 8:
                    self._tx_frame.append(self._tx_cur_byte)
                    self._tx_bit_idx = 0
                    self._tx_cur_byte = 0
        elif old_lvl == 1 and new_lvl == 0:
            # CLK falling edge: drive next MISO bit during Slave -> Master RX.
            if self._rx_active:
                if self._rx_byte_idx < len(self._rx_cur_frame):
                    bit = (
                        self._rx_cur_frame[self._rx_byte_idx] >> self._rx_bit_idx
                    ) & 1
                    self._set_miso(bit)
                    self._rx_bit_idx += 1
                    if self._rx_bit_idx == 8:
                        self._rx_bit_idx = 0
                        self._rx_byte_idx += 1
                else:
                    self._set_miso(1)

    def _on_mosi(self, _port: int, _pin: int, old_lvl: int, new_lvl: int) -> None:
        if self._gpio is None:
            return
        if old_lvl == 1 and new_lvl == 0:
            # MOSI falling edge while REQ == 1: Master acknowledges Slave RX-REQ.
            if self._gpio.read_pin(PORT6, PIN_REQ) == 1 and self._rx_pending:
                self._rx_cur_frame = self._rx_queue.popleft()
                self._rx_active = True
                self._rx_byte_idx = 0
                self._rx_bit_idx = 0
        elif old_lvl == 0 and new_lvl == 1:
            # MOSI rising edge: end of Slave -> Master RX frame.
            if self._rx_active:
                self._rx_active = False
                self._rx_cur_frame = b""
                self.rx_frames += 1
                if self._rx_queue:
                    self._set_miso(0)
                else:
                    self._set_miso(1)

    @property
    def tx_regs(self) -> bytes:
        """Shadow copy of the Sub-CPU's master->slave register table."""
        return bytes(self._tx_regs)

    def watch_tx_byte(self, offset: int, callback: Callable[[int], None]) -> None:
        """Register *callback(value)* for master->slave writes covering *offset*."""
        self._tx_watchers.append((offset, callback))

    def watch_tx_range(self, start: int, length: int, callback: Callable[[bytes], None]) -> None:
        """Register *callback(slice)* whenever a master->slave write touches [start, start+length)."""
        if start < 0 or length <= 0 or start + length > TX_REG_LEN:
            raise ValueError(f"invalid TX register range: [{start}, {start + length})")
        self._tx_range_watchers.append((start, length, callback))

    def _requested_status_slice(self) -> tuple[int, int] | None:
        """Decode STM32L051 TX_REG[0x29..0x2B] request bits (component2 0x8003a6e..0x8003da8)."""
        b29 = self._tx_regs[0x29] & 0x03
        b2a = self._tx_regs[0x2A] & 0x0F
        b2b = self._tx_regs[0x2B] & 0x0F
        if not (b29 or b2a or b2b):
            return None
        self._tx_regs[0x29] &= ~0x03
        self._tx_regs[0x2A] &= ~0x0F
        self._tx_regs[0x2B] &= ~0x0F
        start = 0xFF
        if b29 & 0x01:
            start = 0
        else:
            for reg_val, base_off in ((b2a, 32), (b2b, 40)):
                for bit in range(4):
                    if reg_val & (1 << bit):
                        start = min(start, base_off + bit * 2)
                        break
                if start != 0xFF:
                    break
        if start != 0xFF:
            return (start, STATUS_PAYLOAD_LEN if (b29 & 0x02) else ENCODER_OFFSET)
        return (ENCODER_OFFSET, STATUS_PAYLOAD_LEN)

    def _process_tx_frame(self, frame: bytes) -> None:
        if not frame:
            return
        self.tx_frames += 1
        self.last_tx_frame = frame
        if frame[0] == FRAME_START and frame[-1] == FRAME_END:
            body = unescape_payload(frame[1:-1])
            if len(body) >= 2:
                base = body[0]
                payload = body[1:]
                end = base + len(payload)
                if base < TX_REG_LEN:
                    write_end = min(end, TX_REG_LEN)
                    self._tx_regs[base:write_end] = payload[:write_end - base]
                for offset, callback in self._tx_watchers:
                    if base <= offset < end:
                        callback(payload[offset - base])
                for start, length, callback in self._tx_range_watchers:
                    if base < start + length and end > start:
                        callback(bytes(self._tx_regs[start:start + length]))
                req_slice = self._requested_status_slice()
                if req_slice is not None:
                    self.queue_status_slice(*req_slice)
        elif frame[0] == FRAME_SYNC:
            self.queue_status_frame()
