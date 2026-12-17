"""SCI2 Sony GNSS (CXD5603/CXD5605) GPS receiver model for the ID-52 emulator."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from emu.core.memory import MemoryBus
from emu.hardware.onchip.icu import Icu

SCI2_BASE = 0x0008A040
SCI2_REG_SIZE = 16
SCI2_RXI = 62
SCI2_TXI = 63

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

# Sony GNSS BSSL bitmask flags
_BSSL_GGA = 0x0001
_BSSL_GLL = 0x0002
_BSSL_GSA = 0x0004
_BSSL_GSV = 0x0008
_BSSL_RMC = 0x0020
_BSSL_VTG = 0x0040
_BSSL_ZDA = 0x0080

DEFAULT_BSSL_MASK = _BSSL_GGA | _BSSL_GSA | _BSSL_GSV | _BSSL_RMC | _BSSL_VTG | _BSSL_ZDA


def format_nmea(body: str) -> bytes:
    """Wrap an NMEA sentence body (without leading '$' or trailing '*XX') with checksum and CRLF."""
    csum = 0
    for ch in body:
        csum ^= ord(ch)
    return f"${body}*{csum:02X}\r\n".encode("ascii")


def _format_lat(lat: float) -> tuple[str, str]:
    hemi = "N" if lat >= 0 else "S"
    val = abs(lat)
    deg = int(val)
    minutes = (val - deg) * 60.0
    return f"{deg:02d}{minutes:07.4f}", hemi


def _format_lon(lon: float) -> tuple[str, str]:
    hemi = "E" if lon >= 0 else "W"
    val = abs(lon)
    deg = int(val)
    minutes = (val - deg) * 60.0
    return f"{deg:03d}{minutes:07.4f}", hemi


class GpsSerial:
    """Emulates the Sony GNSS receiver attached to RX64M SCI2 (``0x0008A040``)."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        time_source: Callable[[], datetime] | None = None,
    ) -> None:
        self._icu: Icu | None = None
        self._time_source = time_source

        # Receiver configuration / simulated position
        self.enabled: bool = enabled
        self.version: str = "14266"
        self.build: str = "22770"
        self.fix: bool = True
        self.lat: float = 35.6762
        self.lon: float = 139.7671
        self.alt_m: float = 40.0
        self.speed_knots: float = 0.0
        self.course_deg: float = 0.0
        self.satellites: int = 8
        self.hdop: float = 1.1
        self.pdop: float = 1.8
        self.vdop: float = 1.4

        self.reset()

    def reset(self) -> None:
        """Reset SCI2 registers, Sony GNSS state, and buffers."""
        self._regs = bytearray(SCI2_REG_SIZE)
        self._regs[_TDR] = 0xFF
        self._regs[_SSR] = _SSR_TDRE | _SSR_TEND
        self._regs[_SCMR] = 0xF2

        self._tx_buf = bytearray()
        self._rx_queue: deque[int] = deque()
        self.streaming: bool = False
        self.interval_ms: int = 1000
        self.bssl_mask: int = DEFAULT_BSSL_MASK
        self.gns_mask: int = 0x03
        self._tick_accum: int = 0

        # Diagnostic counters
        self.tx_commands: int = 0
        self.rx_bytes: int = 0
        self.nmea_sentences: int = 0
        self.last_command: str = ""

        if self._icu is not None:
            self._icu.clear_irq(SCI2_RXI)
            self._icu.clear_irq(SCI2_TXI)

    def install(self, mem: MemoryBus, icu: Icu) -> None:
        """Bind SCI2 registers to *mem* and link interrupts to *icu*."""
        self._icu = icu
        mem.bind_region(
            SCI2_BASE,
            SCI2_REG_SIZE,
            read=self._read,
            write=self._write,
            name="SCI2.GPS",
        )

    def configure(self, **kwargs: Any) -> None:
        """Update simulated GPS receiver parameters."""
        if "enabled" in kwargs:
            val = kwargs["enabled"]
            if type(val) is not bool:
                raise ValueError("enabled 必须为布尔值")
            self.enabled = val
            if not val:
                self._rx_queue.clear()
        if "fix" in kwargs:
            val = kwargs["fix"]
            if type(val) is not bool:
                raise ValueError("fix 必须为布尔值")
            self.fix = val
        if "lat" in kwargs:
            lat = float(kwargs["lat"])
            if not -90.0 <= lat <= 90.0:
                raise ValueError("lat 必须在 -90 到 90 之间")
            self.lat = lat
        if "lon" in kwargs:
            lon = float(kwargs["lon"])
            if not -180.0 <= lon <= 180.0:
                raise ValueError("lon 必须在 -180 到 180 之间")
            self.lon = lon
        if "alt_m" in kwargs:
            self.alt_m = float(kwargs["alt_m"])
        if "speed_knots" in kwargs:
            spd = float(kwargs["speed_knots"])
            if spd < 0.0:
                raise ValueError("speed_knots 不能为负数")
            self.speed_knots = spd
        if "course_deg" in kwargs:
            self.course_deg = float(kwargs["course_deg"]) % 360.0
        if "satellites" in kwargs:
            sats = kwargs["satellites"]
            if type(sats) is not int or not 0 <= sats <= 24:
                raise ValueError("satellites 应为 0 到 24 之间的整数")
            self.satellites = sats
        if "nmea" in kwargs:
            raw_nmea = str(kwargs["nmea"])
            self.inject_nmea(raw_nmea)

    def inject_nmea(self, sentence: str) -> None:
        """Queue a raw NMEA sentence (adds '$' / '*XX\\r\\n' if omitted)."""
        text = sentence.strip()
        if not text:
            return
        if "*" in text:
            if not text.startswith("$"):
                text = "$" + text
            payload = (text + "\r\n").encode("ascii")
        else:
            body = text[1:] if text.startswith("$") else text
            payload = format_nmea(body)
        self._enqueue_rx(payload)
        self.nmea_sentences += 1

    def tick(self, ms: int = 1) -> None:
        """Advance GPS receiver by *ms* milliseconds (pump RX and emit 1 Hz NMEA)."""
        if ms <= 0:
            return
        if self.enabled and self.streaming and (self._regs[_SCR] & _SCR_RE):
            self._tick_accum += ms
            if self._tick_accum >= self.interval_ms:
                self._tick_accum %= self.interval_ms
                self._emit_nmea_burst()
        self._pump_rx()

    def _pump_rx(self) -> None:
        if not self.enabled or not self._rx_queue:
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
        if not self.enabled:
            return
        self._rx_queue.extend(data)

    def _update_rxi(self) -> None:
        if self._icu is None:
            return
        if (self._regs[_SCR] & _SCR_RIE) and (self._regs[_SSR] & _SSR_RDRF):
            self._icu.raise_irq(SCI2_RXI)
        else:
            self._icu.clear_irq(SCI2_RXI)

    def _update_txi(self) -> None:
        if self._icu is None:
            return
        if (self._regs[_SCR] & _SCR_TIE) and (self._regs[_SSR] & _SSR_TDRE):
            self._icu.raise_irq(SCI2_TXI)
        else:
            self._icu.clear_irq(SCI2_TXI)

    def _read(self, addr: int, width: int) -> int:
        value = 0
        for offset in range(addr - SCI2_BASE, addr - SCI2_BASE + width):
            if 0 <= offset < SCI2_REG_SIZE:
                value = (value << 8) | self._regs[offset]
                if offset == _RDR:
                    self._regs[_SSR] &= ~_SSR_RDRF
                    self._update_rxi()
            else:
                value <<= 8
        return value

    def _write(self, addr: int, width: int, value: int) -> None:
        for index in range(width):
            offset = addr - SCI2_BASE + index
            if not (0 <= offset < SCI2_REG_SIZE):
                continue
            byte = (value >> (8 * (width - 1 - index))) & 0xFF
            if offset == _SSR:
                # Only 0-writes to RDRF/ORER/FER/PER clear flags; TDRE/TEND stay set.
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
        if byte == 0x00:
            return
        if byte in (0x0A, 0x0D):
            if self._tx_buf:
                line = self._tx_buf.decode("ascii", "replace").strip()
                self._tx_buf.clear()
                if line:
                    self._handle_command(line)
        else:
            if len(self._tx_buf) < 256:
                self._tx_buf.append(byte)

    def _handle_command(self, line: str) -> None:
        self.tx_commands += 1
        self.last_command = line
        if not self.enabled or not line.startswith("@"):
            return
        parts = line[1:].split()
        if not parts:
            return
        cmd = parts[0].upper()

        if cmd == "GSTP":
            self.streaming = False
            self._tick_accum = 0
            self._enqueue_rx(b"[GSTP] Done\r\n")
        elif cmd == "BUP":
            self.streaming = False
            self._tick_accum = 0
            self._enqueue_rx(b"[BUP] Done\r\n")
        elif cmd == "GVI":
            resp = f"{self.version},{self.build}\r\n[GVI] Done\r\n".encode("ascii")
            self._enqueue_rx(resp)
        elif cmd == "GSOP":
            if len(parts) >= 3:
                try:
                    interval = int(parts[2], 0)
                    if 100 <= interval <= 60_000:
                        self.interval_ms = interval
                except ValueError:
                    pass
            self._enqueue_rx(b"[GSOP] Done\r\n")
        elif cmd == "GNS":
            if len(parts) >= 2:
                try:
                    self.gns_mask = int(parts[1], 0)
                except ValueError:
                    pass
            self._enqueue_rx(b"[GNS] Done\r\n")
        elif cmd == "BSSL":
            if len(parts) >= 2:
                try:
                    self.bssl_mask = int(parts[1], 0)
                except ValueError:
                    pass
            self._enqueue_rx(b"[BSSL] Done\r\n")
        elif cmd in ("GSP", "GCD"):
            self.streaming = True
            self._tick_accum = self.interval_ms  # emit initial burst on next tick
            self._enqueue_rx(f"[{cmd}] Done\r\n".encode("ascii"))
        else:
            self._enqueue_rx(f"[{cmd}] Done\r\n".encode("ascii"))

    def _current_utc(self) -> datetime:
        if self._time_source is not None:
            dt = self._time_source()
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc)
            return dt
        return datetime.now(timezone.utc)

    def _emit_nmea_burst(self) -> None:
        now = self._current_utc()
        time_str = now.strftime("%H%M%S.00")
        date_str = now.strftime("%d%m%y")
        lat_s, ns = _format_lat(self.lat)
        lon_s, ew = _format_lon(self.lon)
        sats = max(0, min(self.satellites, 12)) if self.fix else 0
        talker = "GN" if (self.gns_mask & 0x02) else "GP"

        sentences: list[str] = []
        if self.bssl_mask & _BSSL_GGA:
            qual = "1" if self.fix else "0"
            if self.fix:
                sentences.append(
                    f"{talker}GGA,{time_str},{lat_s},{ns},{lon_s},{ew},{qual},{sats:02d},{self.hdop:.1f},{self.alt_m:.1f},M,0.0,M,,"
                )
            else:
                sentences.append(f"{talker}GGA,{time_str},,,,,0,00,,,M,,M,,")

        if self.bssl_mask & _BSSL_RMC:
            status = "A" if self.fix else "V"
            mode = "A" if self.fix else "N"
            if self.fix:
                sentences.append(
                    f"{talker}RMC,{time_str},{status},{lat_s},{ns},{lon_s},{ew},{self.speed_knots:.1f},{self.course_deg:.1f},{date_str},,,{mode}"
                )
            else:
                sentences.append(f"{talker}RMC,{time_str},{status},,,,,,,{date_str},,,{mode}")

        if self.bssl_mask & _BSSL_GSA:
            fix_type = "3" if self.fix else "1"
            prns = ",".join(f"{i:02d}" if i <= sats else "" for i in range(1, 13))
            if self.fix:
                sentences.append(f"GPGSA,A,{fix_type},{prns},{self.pdop:.1f},{self.hdop:.1f},{self.vdop:.1f}")
            else:
                sentences.append(f"GPGSA,A,{fix_type},{','.join([''] * 12)},,,")

        if self.bssl_mask & _BSSL_GSV:
            if sats > 0:
                total_msgs = (sats + 3) // 4
                for msg_idx in range(total_msgs):
                    start = msg_idx * 4 + 1
                    end = min(start + 4, sats + 1)
                    fields = []
                    for prn in range(start, end):
                        elev = 20 + ((prn * 11) % 60)
                        azim = (prn * 43) % 360
                        snr = 36 + ((prn * 3) % 12)
                        fields.append(f"{prn:02d},{elev:02d},{azim:03d},{snr:02d}")
                    sentences.append(f"GPGSV,{total_msgs},{msg_idx + 1},{sats:02d}," + ",".join(fields))
            else:
                sentences.append("GPGSV,1,1,00")

        if self.bssl_mask & _BSSL_VTG:
            kmh = self.speed_knots * 1.852
            mode = "A" if self.fix else "N"
            if self.fix:
                sentences.append(
                    f"{talker}VTG,{self.course_deg:.1f},T,,M,{self.speed_knots:.1f},N,{kmh:.1f},K,{mode}"
                )
            else:
                sentences.append(f"{talker}VTG,,T,,M,,N,,K,{mode}")

        if self.bssl_mask & _BSSL_ZDA:
            sentences.append(
                f"{talker}ZDA,{time_str},{now.day:02d},{now.month:02d},{now.year:04d},00,00"
            )

        for body in sentences:
            self._enqueue_rx(format_nmea(body))
            self.nmea_sentences += 1

    def diagnostics(self) -> dict[str, Any]:
        """Return a side-effect-free status dictionary for telemetry and diagnostics."""
        return {
            "enabled": self.enabled,
            "streaming": self.streaming,
            "fix": self.fix,
            "lat": self.lat,
            "lon": self.lon,
            "alt_m": self.alt_m,
            "speed_knots": self.speed_knots,
            "course_deg": self.course_deg,
            "satellites": self.satellites,
            "version": self.version,
            "tx_commands": self.tx_commands,
            "rx_bytes": self.rx_bytes,
            "nmea_sentences": self.nmea_sentences,
            "last_command": self.last_command,
        }

    def snapshot(self) -> dict[str, Any]:
        """Serialize GPS state for snapshot save/restore."""
        return {
            "regs": self._regs.hex(),
            "tx_buf": self._tx_buf.hex(),
            "rx_queue": list(self._rx_queue),
            "enabled": bool(self.enabled),
            "version": self.version,
            "build": self.build,
            "fix": bool(self.fix),
            "lat": float(self.lat),
            "lon": float(self.lon),
            "alt_m": float(self.alt_m),
            "speed_knots": float(self.speed_knots),
            "course_deg": float(self.course_deg),
            "satellites": int(self.satellites),
            "hdop": float(self.hdop),
            "pdop": float(self.pdop),
            "vdop": float(self.vdop),
            "streaming": bool(self.streaming),
            "interval_ms": int(self.interval_ms),
            "bssl_mask": int(self.bssl_mask),
            "gns_mask": int(self.gns_mask),
            "tick_accum": int(self._tick_accum),
            "tx_commands": int(self.tx_commands),
            "rx_bytes": int(self.rx_bytes),
            "nmea_sentences": int(self.nmea_sentences),
            "last_command": self.last_command,
        }

    def restore(self, data: dict[str, Any]) -> None:
        """Restore GPS state from a snapshot dictionary."""
        regs = bytes.fromhex(data["regs"])
        if len(regs) != SCI2_REG_SIZE:
            raise ValueError("Invalid gps.regs length")
        self._regs[:] = regs
        self._tx_buf = bytearray(bytes.fromhex(data.get("tx_buf", "")))
        self._rx_queue = deque(int(b) & 0xFF for b in data.get("rx_queue", []))
        self.enabled = bool(data.get("enabled", True))
        self.version = str(data.get("version", "14266"))
        self.build = str(data.get("build", "22770"))
        self.fix = bool(data.get("fix", True))
        self.lat = float(data.get("lat", 35.6762))
        self.lon = float(data.get("lon", 139.7671))
        self.alt_m = float(data.get("alt_m", 40.0))
        self.speed_knots = float(data.get("speed_knots", 0.0))
        self.course_deg = float(data.get("course_deg", 0.0))
        self.satellites = int(data.get("satellites", 8))
        self.hdop = float(data.get("hdop", 1.1))
        self.pdop = float(data.get("pdop", 1.8))
        self.vdop = float(data.get("vdop", 1.4))
        self.streaming = bool(data.get("streaming", False))
        self.interval_ms = int(data.get("interval_ms", 1000))
        self.bssl_mask = int(data.get("bssl_mask", DEFAULT_BSSL_MASK))
        self.gns_mask = int(data.get("gns_mask", 0x03))
        self._tick_accum = int(data.get("tick_accum", 0))
        self.tx_commands = int(data.get("tx_commands", 0))
        self.rx_bytes = int(data.get("rx_bytes", 0))
        self.nmea_sentences = int(data.get("nmea_sentences", 0))
        self.last_command = str(data.get("last_command", ""))
