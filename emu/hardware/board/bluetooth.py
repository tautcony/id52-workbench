"""SCI6 Bluetooth module (IC5: Hosiden HRM1016) for ID-52 emulator."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Any

from emu.core.memory import MemoryBus
from emu.hardware.onchip.icu import Icu

SCI6_BASE = 0x0008A0C0
SCI6_REG_SIZE = 20  # Covers SMR..SPMR (0x00..0x0D) and MDDR (0x12)
SCI6_RXI = 86
SCI6_TXI = 87

# Register offsets
_SMR = 0
_BRR = 1
_SCR = 2
_TDR = 3
_SSR = 4
_RDR = 5
_SCMR = 6
_SEMR = 7
_SPMR = 13
_MDDR = 18

# SCR bits
_SCR_TIE = 0x80
_SCR_RIE = 0x40
_SCR_TE = 0x20
_SCR_RE = 0x10

# SSR bits
_SSR_TDRE = 0x80
_SSR_RDRF = 0x40
_SSR_ORER = 0x20
_SSR_FER = 0x10
_SSR_PER = 0x08
_SSR_TEND = 0x04

# Wire framing constants (verified against 52E127 0xFFE841A3..0xFFE84F89)
FRAME_START = 0xFE
FRAME_END = 0xFD
FRAME_ESC = 0xFF
PROTO_CTRL = 0xF1
PROTO_CIV = 0xEE

# Sub-CPU master->slave control buffer offset (0x3F808 + 36)
SUBCPU_BT_CTRL_OFFSET = 36
SUBCPU_BT_POWER_BIT = 0x01
SUBCPU_BT_RESET_N_BIT = 0x02

DEFAULT_BD_ADDR = bytes.fromhex("0090C7520001")
DEFAULT_DEVICE_NAME = "ICOM BT(ID-52)"
DEFAULT_VERSION = "2.00"
DEFAULT_DEVICE_CLASS = b"\x04\x04\x20"


def escape_bt_bytes(data: bytes) -> bytes:
    """Escape bytes >= 0xFA as [0xFF, b & 0x0F] for HRM1016 binary fields."""
    out = bytearray()
    for b in data:
        if b >= 0xFA:
            out.append(FRAME_ESC)
            out.append(b & 0x0F)
        else:
            out.append(b)
    return bytes(out)


def unescape_bt_bytes(data: bytes | bytearray) -> bytes:
    """Decode [0xFF, 0x0A..0x0F] sequences back to 0xFA..0xFF."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if b == FRAME_ESC and i + 1 < n:
            nxt = data[i + 1]
            if 0x0A <= nxt <= 0x0F:
                out.append(nxt | 0xF0)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


def encode_bt_frame(payload: bytes) -> bytes:
    """Wrap *payload* in HRM1016 0xFE ... 0xFD framing."""
    return bytes((FRAME_START,)) + payload + bytes((FRAME_END,))


def parse_bd_addr(value: str | bytes | bytearray) -> bytes:
    """Parse a 6-byte Bluetooth MAC address from raw bytes or hex/colon string."""
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
    else:
        cleaned = str(value).strip().replace(":", "").replace("-", "").replace(" ", "")
        try:
            raw = bytes.fromhex(cleaned)
        except ValueError as exc:
            raise ValueError(f"无效蓝牙地址：{value!r}") from exc
    if len(raw) != 6:
        raise ValueError("bd_addr 必须为 6 字节（例如 00:90:C7:52:00:01）")
    return raw


def format_bd_addr(raw: bytes) -> str:
    """Format a 6-byte Bluetooth MAC address as AA:BB:CC:DD:EE:FF."""
    return ":".join(f"{b:02X}" for b in raw[:6])


class BluetoothSerial:
    """Emulates the ID-52 HRM1016 Bluetooth module attached to RX71M SCI6."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        version: str = DEFAULT_VERSION,
        bd_addr: bytes = DEFAULT_BD_ADDR,
        device_name: str = DEFAULT_DEVICE_NAME,
        on_civ_tx: Callable[[bytes], None] | None = None,
    ) -> None:
        self._icu: Icu | None = None
        self._on_civ_tx = on_civ_tx

        self.enabled: bool = enabled
        self.version: str = version[:16]
        self.bd_addr: bytes = parse_bd_addr(bd_addr)
        self.device_name: str = device_name[:16]
        self.device_class: bytes = DEFAULT_DEVICE_CLASS
        self.paired_devices: list[dict[str, Any]] = []

        self.reset()

    def reset(self) -> None:
        """Reset SCI6 registers, protocol state, and buffers."""
        self._regs = bytearray(SCI6_REG_SIZE)
        self._regs[_TDR] = 0xFF
        self._regs[_SSR] = _SSR_TDRE | _SSR_TEND
        self._regs[_SCMR] = 0xF2
        self._regs[_MDDR] = 0xFF

        self._in_frame: bool = False
        self._tx_buf = bytearray()
        self._rx_queue: deque[int] = deque()

        self.powered: bool = True
        self.reset_released: bool = True
        self.high_speed: bool = False
        self.init_config: bytes = b""
        self.ext_config: bytes = b""
        self.ctrl_bits: int = SUBCPU_BT_POWER_BIT | SUBCPU_BT_RESET_N_BIT

        # Diagnostic counters
        self.tx_frames: int = 0
        self.rx_frames: int = 0
        self.rx_bytes: int = 0
        self.last_cmd: int | None = None
        self.last_tx_frame: bytes = b""
        self.civ_tx_count: int = 0
        self.civ_rx_count: int = 0
        self.last_civ_tx: bytes = b""

        if self._icu is not None:
            self._icu.clear_irq(SCI6_RXI)
            self._icu.clear_irq(SCI6_TXI)

    def install(self, mem: MemoryBus, icu: Icu) -> None:
        """Bind SCI6 registers to *mem* and link interrupts to *icu*."""
        self._icu = icu
        mem.bind_region(
            SCI6_BASE,
            SCI6_REG_SIZE,
            read=self._read,
            write=self._write,
            name="SCI6.BT",
        )

    def on_subcpu_ctrl(self, value: int) -> None:
        """Handle updates to Sub-CPU master->slave byte 36 (0x3F82C)."""
        value &= 0xFF
        prev_power = self.powered
        prev_reset = self.reset_released
        self.ctrl_bits = value
        self.powered = bool(value & SUBCPU_BT_POWER_BIT)
        self.reset_released = bool(value & SUBCPU_BT_RESET_N_BIT)

        # Power loss or active-low reset clears in-flight protocol state.
        if (prev_power and not self.powered) or (prev_reset and not self.reset_released):
            self._reset_module_state()

    def _reset_module_state(self) -> None:
        self._in_frame = False
        self._tx_buf.clear()
        self._rx_queue.clear()
        self.high_speed = False
        self.init_config = b""
        self.ext_config = b""

    @property
    def active(self) -> bool:
        return self.enabled and self.powered and self.reset_released

    def configure(self, **kwargs: Any) -> None:
        """Update simulated Bluetooth module parameters or inject frames."""
        if "enabled" in kwargs:
            val = kwargs["enabled"]
            if type(val) is not bool:
                raise ValueError("enabled 必须为布尔值")
            self.enabled = val
            if not val:
                self._rx_queue.clear()
        if "version" in kwargs:
            ver = str(kwargs["version"]).strip()
            if not ver or len(ver) > 16:
                raise ValueError("version 长度应为 1 到 16 个 ASCII 字符")
            self.version = ver
        if "bd_addr" in kwargs:
            self.bd_addr = parse_bd_addr(kwargs["bd_addr"])
        if "device_name" in kwargs:
            name = str(kwargs["device_name"]).strip()
            if not name or len(name) > 16:
                raise ValueError("device_name 长度应为 1 到 16 个 ASCII 字符")
            self.device_name = name
        if "raw_frame" in kwargs:
            raw = bytes.fromhex(str(kwargs["raw_frame"]).replace(" ", ""))
            self.inject_frame(raw)
        if "civ" in kwargs:
            civ = bytes.fromhex(str(kwargs["civ"]).replace(" ", ""))
            self.inject_civ(civ)

    def inject_frame(self, payload: bytes) -> None:
        """Queue a raw HRM1016 frame (adds 0xFE / 0xFD if omitted)."""
        if not payload:
            return
        if payload[0] == FRAME_START and payload[-1] == FRAME_END:
            frame = payload
        else:
            frame = encode_bt_frame(payload)
        self._enqueue_rx(frame)
        self.rx_frames += 1

    def inject_civ(self, body: bytes) -> None:
        """Queue a Bluetooth-encapsulated CI-V frame (FE EE ... FD)."""
        if not body:
            return
        if body[0] == FRAME_START and body[-1] == FRAME_END:
            body = body[1:-1]
        if not body or body[0] != PROTO_CIV:
            body = bytes((PROTO_CIV,)) + body
        self._enqueue_rx(encode_bt_frame(body))
        self.rx_frames += 1
        self.civ_rx_count += 1

    def tick(self, ms: int = 1) -> None:
        """Advance Bluetooth UART by *ms* milliseconds (pump RX queue)."""
        if ms <= 0:
            return
        self._pump_rx()

    def _pump_rx(self) -> None:
        if not self.active or not self._rx_queue:
            return
        if not (self._regs[_SCR] & _SCR_RE):
            return
        if self._regs[_SSR] & _SSR_RDRF:
            return
        self._regs[_RDR] = self._rx_queue.popleft()
        self._regs[_SSR] |= _SSR_RDRF
        self.rx_bytes += 1
        self._update_rxi()

    def _enqueue_rx(self, data: bytes) -> None:
        if not self.active:
            return
        self._rx_queue.extend(data)

    def _reply(self, payload: bytes) -> None:
        self._enqueue_rx(encode_bt_frame(payload))
        self.rx_frames += 1

    def _update_rxi(self) -> None:
        if self._icu is None:
            return
        if (self._regs[_SCR] & _SCR_RIE) and (self._regs[_SSR] & _SSR_RDRF):
            self._icu.raise_irq(SCI6_RXI)
        else:
            self._icu.clear_irq(SCI6_RXI)

    def _update_txi(self) -> None:
        if self._icu is None:
            return
        if (self._regs[_SCR] & _SCR_TIE) and (self._regs[_SSR] & _SSR_TDRE):
            self._icu.raise_irq(SCI6_TXI)
        else:
            self._icu.clear_irq(SCI6_TXI)

    def _read(self, addr: int, width: int) -> int:
        value = 0
        for offset in range(addr - SCI6_BASE, addr - SCI6_BASE + width):
            if 0 <= offset < SCI6_REG_SIZE:
                value = (value << 8) | self._regs[offset]
                if offset == _RDR:
                    self._regs[_SSR] &= ~_SSR_RDRF
                    self._update_rxi()
            else:
                value <<= 8
        return value

    def _write(self, addr: int, width: int, value: int) -> None:
        for index in range(width):
            offset = addr - SCI6_BASE + index
            if not (0 <= offset < SCI6_REG_SIZE):
                continue
            byte = (value >> (8 * (width - 1 - index))) & 0xFF
            if offset == _SSR:
                clear_mask = byte | 0x87
                self._regs[_SSR] = (self._regs[_SSR] & clear_mask) | _SSR_TDRE | _SSR_TEND
                self._update_rxi()
            elif offset == _RDR:
                continue
            else:
                self._regs[offset] = byte

            if offset == _TDR and (self._regs[_SCR] & _SCR_TE):
                self._on_tx_byte(byte)
                self._regs[_SSR] |= _SSR_TDRE | _SSR_TEND
                self._update_txi()
            elif offset == _SCR:
                if not (byte & _SCR_RE):
                    self._regs[_SSR] &= ~_SSR_RDRF
                self._update_rxi()
                self._update_txi()

    def _on_tx_byte(self, byte: int) -> None:
        if byte == FRAME_START:
            self._in_frame = True
            self._tx_buf.clear()
            return
        if not self._in_frame:
            return
        if byte == FRAME_END:
            self._in_frame = False
            payload = bytes(self._tx_buf)
            self._tx_buf.clear()
            if payload:
                self._handle_frame(payload)
            return
        if len(self._tx_buf) < 524:
            self._tx_buf.append(byte)
        else:
            self._in_frame = False
            self._tx_buf.clear()

    def _handle_frame(self, payload: bytes) -> None:
        self.tx_frames += 1
        self.last_tx_frame = payload
        if not self.active:
            return

        proto = payload[0]
        if proto == PROTO_CTRL and len(payload) >= 2:
            self._handle_ctrl_cmd(payload[1], payload[2:])
        elif proto == PROTO_CIV:
            self.civ_tx_count += 1
            self.last_civ_tx = payload
            if self._on_civ_tx is not None:
                self._on_civ_tx(payload)

    def _handle_ctrl_cmd(self, cmd: int, data: bytes) -> None:
        self.last_cmd = cmd

        # 0x0F: Query HRM1016 firmware version -> 16-byte ASCII payload (0xFFE84907)
        if cmd == 0x0F:
            ver_bytes = self.version.encode("ascii", "replace")[:16].ljust(16, b" ")
            self._reply(bytes((PROTO_CTRL, 0x0F)) + ver_bytes)
            return

        # 0x12: Query local Bluetooth device info -> escaped BD_ADDR + CoD + attrs + name (0xFFE8497D)
        if cmd == 0x12:
            name_bytes = self.device_name.encode("ascii", "replace")[:16]
            resp = (
                bytes((PROTO_CTRL, 0x12))
                + escape_bt_bytes(self.bd_addr)
                + self.device_class
                + b"\x00\x00"
                + name_bytes
            )
            self._reply(resp)
            return

        # 0x13: Set local Bluetooth device name -> 2-byte status (0xFFE84A03)
        if cmd == 0x13:
            if data:
                new_name = data.decode("ascii", "replace").rstrip("\x00 ").strip()
                if new_name:
                    self.device_name = new_name[:16]
            self._reply(bytes((PROTO_CTRL, 0x13, 0x00, 0x00)))
            return

        # 0x14: Initialize / factory reset Bluetooth device -> 1-byte status (0xFFE84A2A)
        if cmd == 0x14:
            self.paired_devices.clear()
            self.device_name = DEFAULT_DEVICE_NAME
            self._reply(bytes((PROTO_CTRL, 0x14, 0x00)))
            return

        # 0x18: Module initialization parameters (4 bytes) -> empty OK ack (0xFFE84AFE)
        if cmd == 0x18:
            self.init_config = data
            self._reply(bytes((PROTO_CTRL, 0x18)))
            return

        # 0x3E: Extended configuration -> 1-byte status (0xFFE84E74)
        if cmd == 0x3E:
            self.ext_config = data
            self._reply(bytes((PROTO_CTRL, 0x3E, 0x00)))
            return

        # 0x86: Baud rate switch request -> 0x00 = accepted (0xFFE84EF2 + 0xFFEBCC19)
        if cmd == 0x86:
            self.high_speed = bool(data and data[0])
            self._reply(bytes((PROTO_CTRL, 0x86, 0x00)))
            return

        # 0x0C: Paired device list query -> empty list terminator if none (0xFFE8479F)
        if cmd == 0x0C:
            if not self.paired_devices:
                self._reply(bytes((PROTO_CTRL, 0x0C, 0x00, 0x00)))
                return
            total = min(len(self.paired_devices), 8)
            for idx, dev in enumerate(self.paired_devices[:total], start=1):
                addr = parse_bd_addr(dev.get("bd_addr", DEFAULT_BD_ADDR))
                cod = bytes(dev.get("cod", DEFAULT_DEVICE_CLASS))[:3].ljust(3, b"\x00")
                name = str(dev.get("name", f"BT-{idx}")).encode("ascii", "replace")[:16]
                flags = int(dev.get("flags", 0)) & 0xFF
                self._reply(
                    bytes((PROTO_CTRL, 0x0C, idx, total, flags))
                    + escape_bt_bytes(addr)
                    + escape_bt_bytes(cod)
                    + b"\x00\x00\x00\x00\x00"
                    + name
                )
            return

        # 0x0D, 0x10, 0x11: 2-byte status replies (0xFFE84895, 0xFFE8492F, 0xFFE84956)
        if cmd in (0x0D, 0x10, 0x11):
            self._reply(bytes((PROTO_CTRL, cmd, 0x00, 0x00)))
            return

        # 0x0E: Connected device query -> status=1 (none connected) (0xFFE848B9)
        if cmd == 0x0E:
            self._reply(bytes((PROTO_CTRL, 0x0E, 0x01, 0x00)))
            return

        # 0x00, 0x01, 0x03, 0x15: 1-byte status replies (0xFFE8454B, 0xFFE8456A, 0xFFE845ED, 0xFFE84A4C)
        if cmd in (0x00, 0x01, 0x03, 0x15):
            self._reply(bytes((PROTO_CTRL, cmd, 0x00)))
            return

    def diagnostics(self) -> dict[str, Any]:
        """Return a side-effect-free status dictionary for telemetry and diagnostics."""
        return {
            "enabled": self.enabled,
            "powered": self.powered,
            "reset_released": self.reset_released,
            "high_speed": self.high_speed,
            "brr": int(self._regs[_BRR]),
            "version": self.version,
            "bd_addr": format_bd_addr(self.bd_addr),
            "device_name": self.device_name,
            "paired_count": len(self.paired_devices),
            "tx_frames": self.tx_frames,
            "rx_frames": self.rx_frames,
            "rx_bytes": self.rx_bytes,
            "last_cmd": None if self.last_cmd is None else f"0x{self.last_cmd:02X}",
            "civ_tx_count": self.civ_tx_count,
            "civ_rx_count": self.civ_rx_count,
        }

    def snapshot(self) -> dict[str, Any]:
        """Serialize Bluetooth state for snapshot save/restore."""
        return {
            "regs": self._regs.hex(),
            "in_frame": bool(self._in_frame),
            "tx_buf": self._tx_buf.hex(),
            "rx_queue": list(self._rx_queue),
            "enabled": bool(self.enabled),
            "powered": bool(self.powered),
            "reset_released": bool(self.reset_released),
            "high_speed": bool(self.high_speed),
            "ctrl_bits": int(self.ctrl_bits),
            "version": self.version,
            "bd_addr": self.bd_addr.hex(),
            "device_name": self.device_name,
            "device_class": self.device_class.hex(),
            "init_config": self.init_config.hex(),
            "ext_config": self.ext_config.hex(),
            "paired_devices": list(self.paired_devices),
            "tx_frames": int(self.tx_frames),
            "rx_frames": int(self.rx_frames),
            "rx_bytes": int(self.rx_bytes),
            "last_cmd": self.last_cmd,
            "last_tx_frame": self.last_tx_frame.hex(),
            "civ_tx_count": int(self.civ_tx_count),
            "civ_rx_count": int(self.civ_rx_count),
            "last_civ_tx": self.last_civ_tx.hex(),
        }

    def restore(self, data: dict[str, Any]) -> None:
        """Restore Bluetooth state from a snapshot dictionary."""
        regs = bytes.fromhex(data["regs"])
        if len(regs) != SCI6_REG_SIZE:
            raise ValueError("Invalid bluetooth.regs length")
        self._regs[:] = regs
        self._in_frame = bool(data.get("in_frame", False))
        self._tx_buf = bytearray(bytes.fromhex(data.get("tx_buf", "")))
        self._rx_queue = deque(int(b) & 0xFF for b in data.get("rx_queue", []))
        self.enabled = bool(data.get("enabled", True))
        self.powered = bool(data.get("powered", True))
        self.reset_released = bool(data.get("reset_released", True))
        self.high_speed = bool(data.get("high_speed", False))
        self.ctrl_bits = int(data.get("ctrl_bits", SUBCPU_BT_POWER_BIT | SUBCPU_BT_RESET_N_BIT))
        self.version = str(data.get("version", DEFAULT_VERSION))[:16]
        self.bd_addr = parse_bd_addr(bytes.fromhex(data.get("bd_addr", DEFAULT_BD_ADDR.hex())))
        self.device_name = str(data.get("device_name", DEFAULT_DEVICE_NAME))[:16]
        self.device_class = bytes.fromhex(data.get("device_class", DEFAULT_DEVICE_CLASS.hex()))[:3].ljust(3, b"\x00")
        self.init_config = bytes.fromhex(data.get("init_config", ""))
        self.ext_config = bytes.fromhex(data.get("ext_config", ""))
        self.paired_devices = list(data.get("paired_devices", []))
        self.tx_frames = int(data.get("tx_frames", 0))
        self.rx_frames = int(data.get("rx_frames", 0))
        self.rx_bytes = int(data.get("rx_bytes", 0))
        self.last_cmd = data.get("last_cmd")
        self.last_tx_frame = bytes.fromhex(data.get("last_tx_frame", ""))
        self.civ_tx_count = int(data.get("civ_tx_count", 0))
        self.civ_rx_count = int(data.get("civ_rx_count", 0))
        self.last_civ_tx = bytes.fromhex(data.get("last_civ_tx", ""))
