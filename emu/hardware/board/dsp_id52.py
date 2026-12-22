"""ID-52 DSP endpoint: SCI1 framed protocol and D-STAR DV digital voice model.

Verified against ID-52E 1.27 (0xFFED9480..0xFFED9CD4):
- Wire frame format: ``[length][command][payload][0xFF]`` where ``length`` counts
  the command, payload, and trailing ``0xFF``.
- RX response length table (0xFFED95B9) and dispatcher (0xFFED9706):
  - ``0x00`` (20B): boot/version frame (handled by ``DspDevice``)
  - ``0x02`` (2B) : DSP status word (b0.bit7 = Band A DV active, b0.bit6 = Band B DV active)
  - ``0x04`` (42B): D-STAR DV RX header (3B flags + 8B RPT2 + 8B RPT1 + 8B UR +
    8B MY + 4B MY_EXT + 2B PFCS CRC-16 + 1B band/status where bit7=band, bit4=CRC error)
  - ``0x06`` (2B), ``0x08`` (7B slow data: 6B data + 1B band), ``0x09`` (3B),
    ``0x0C`` (2B), ``0x19`` (2B), ``0x41`` (6B), ``0x60`` (14B), ``0x71`` (1B),
    ``0x73`` (1B), ``0x75`` (42B).
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from typing import Any

from emu.hardware.board.ambe import (
    AMBE_FRAME_BYTES,
    AMBE_FRAME_MS,
    DSTAR_AMBE_FRAME_BYTES,
    Ambe2400Decoder,
)
from emu.hardware.board.dsp import DspDevice
from emu.hardware.board.spiflash import SPI_FLASH_SIZE

ID52_LEVEL_CMD = 0x19
ID52_LEVEL_INTERVAL_MS = 40
ID52_STATUS_CMD = 0x02
ID52_DV_HEADER_CMD = 0x04
ID52_DV_SLOW_DATA_CMD = 0x08

ID52_STATUS_BAND_A_DV = 0x80
ID52_STATUS_BAND_B_DV = 0x40

# Request -> (response command, response payload length) verified at 0xFFED95B9.
ID52_PROTOCOL_RESPONSES: dict[int, tuple[int, int]] = {
    0x01: (0x02, 2),
    0x05: (0x06, 2),
    0x14: (ID52_LEVEL_CMD, 2),
    0x16: (0x09, 3),
    0x40: (0x41, 6),
    0x52: (0x60, 14),
    0x53: (0x73, 1),
    0x54: (0x75, 42),
    0x70: (0x71, 1),
    0x72: (0x73, 1),
    0x74: (0x75, 42),
}


def dstar_crc16(data: bytes) -> int:
    """Compute standard D-STAR CCITT CRC-16 (poly 0x8408 reflected, init/xor 0xFFFF)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0x8408
            else:
                crc >>= 1
    return crc ^ 0xFFFF


def _pad_callsign(text: str, length: int) -> bytes:
    return text.upper().encode("ascii", "replace")[:length].ljust(length, b" ")


def build_dv_header_payload(
    *,
    my: str = "CQCQCQ",
    my_ext: str = "52",
    ur: str = "CQCQCQ",
    rpt1: str = "DIRECT",
    rpt2: str = "DIRECT",
    flags: bytes = b"\x00\x00\x00",
    band: int = 0,
    crc_error: bool = False,
) -> bytes:
    """Build the 42-byte payload for ID-52 SCI1 0x04 D-STAR DV RX header."""
    if band not in (0, 1):
        raise ValueError("band 必须为 0（A 频段）或 1（B 频段）")
    flg = bytes(flags[:3]).ljust(3, b"\x00")
    header39 = (
        flg
        + _pad_callsign(rpt2, 8)
        + _pad_callsign(rpt1, 8)
        + _pad_callsign(ur, 8)
        + _pad_callsign(my, 8)
        + _pad_callsign(my_ext, 4)
    )
    crc = dstar_crc16(header39)
    if crc_error:
        crc ^= 0xFFFF
    status_byte = ((band & 1) << 7) | (0x10 if crc_error else 0x00)
    return header39 + crc.to_bytes(2, "big") + bytes((status_byte,))


def parse_dv_header39(payload: bytes) -> dict[str, Any]:
    """Decode a 39-byte D-STAR DV TX header (SCI1 command 0x03)."""
    raw = bytes(payload[:39]).ljust(39, b" ")
    return {
        "flags": raw[0:3].hex(),
        "rpt2": raw[3:11].decode("ascii", "replace").rstrip(),
        "rpt1": raw[11:19].decode("ascii", "replace").rstrip(),
        "ur": raw[19:27].decode("ascii", "replace").rstrip(),
        "my": raw[27:35].decode("ascii", "replace").rstrip(),
        "my_ext": raw[35:39].decode("ascii", "replace").rstrip(),
    }


def encode_slow_data_message(message: str, *, band: int = 0) -> list[bytes]:
    """Encode an up to 20-char D-STAR slow-data text message into 7-byte 0x08 payloads."""
    if band not in (0, 1):
        raise ValueError("band 必须为 0 或 1")
    text = message.encode("ascii", "replace")[:20].ljust(20, b" ")
    band_byte = (band & 1) << 7
    payloads: list[bytes] = []
    for idx in range(4):
        chunk = text[idx * 5 : (idx + 1) * 5]
        # D-STAR slow-data mini-header: 0x40..0x43 (message type 0x40 + part 0..3)
        payloads.append(bytes((0x40 | idx,)) + chunk + bytes((band_byte,)))
    return payloads


def _parse_ambe_frame(item: bytes | bytearray | str) -> bytes:
    if isinstance(item, str):
        raw = bytes.fromhex(item.replace(" ", ""))
    else:
        raw = bytes(item)
    if len(raw) not in (AMBE_FRAME_BYTES, DSTAR_AMBE_FRAME_BYTES):
        raise ValueError(
            f"AMBE 帧长度必须为 {AMBE_FRAME_BYTES} 或 {DSTAR_AMBE_FRAME_BYTES} 字节，收到 {len(raw)} 字节"
        )
    return raw


class DspSerial(DspDevice):
    """Model the ID-52 TMS320C5517 DSP endpoint on SCI1 with D-STAR DV support."""

    def __init__(
        self,
        rom: bytes = b"",
        *,
        expected_size: int = SPI_FLASH_SIZE,
        backup_offset: int = 0x3FFEE,
        ambe: Ambe2400Decoder | None = None,
    ) -> None:
        self._ambe = ambe if ambe is not None else Ambe2400Decoder()
        self._audio: Any = None
        super().__init__(
            rom, expected_size=expected_size, backup_offset=backup_offset
        )

    def attach_audio(self, audio: Any) -> None:
        """Connect the host AudioSink so decoded D-STAR AMBE PCM is mixed out."""
        self._audio = audio

    def _on_reset(self) -> None:
        self._parse = bytearray()
        self._frame_length = 0
        self._requests = 0
        self._responses = 0
        self._last_command: int | None = None
        self._last_mode_payload: bytes = b""
        self._last_tx_header: dict[str, Any] | None = None
        self._tx_slow_data: list[str] = []
        self._dv_rx_active: list[bool] = [False, False]
        self._dv_rx_remaining_ms: list[int] = [0, 0]
        self._dv_rx_headers: list[dict[str, Any] | None] = [None, None]
        self._level_ms = 0
        self._level = 0
        self._voice_band = 0
        self._dv_voice_queue: deque[bytes] = deque()
        self._dv_voice_accum_ms: int = 0
        self._dv_voice_frames_rx: int = 0
        self._ambe.reset()
        if self._audio is not None:
            self._audio.clear_dsp_samples()

    @staticmethod
    def _make_frame(command: int, payload: bytes) -> bytes:
        return bytes((len(payload) + 2, command)) + payload + b"\xff"

    def _status_payload(self) -> bytes:
        b0 = 0
        if self._dv_rx_active[0]:
            b0 |= ID52_STATUS_BAND_A_DV
        if self._dv_rx_active[1]:
            b0 |= ID52_STATUS_BAND_B_DV
        return bytes((b0, 0x00))

    def _enqueue_status(self) -> None:
        self._enqueue_rx(self._make_frame(ID52_STATUS_CMD, self._status_payload()))
        self._responses += 1

    def _on_cs_byte(self, byte: int) -> None:
        if not self._parse:
            if byte == 0xFF or byte == 0 or byte > 0xA6:
                return
            self._parse.append(byte)
            self._frame_length = byte
            return
        self._parse.append(byte)
        if len(self._parse) < self._frame_length + 1:
            return
        frame = bytes(self._parse)
        self._parse.clear()
        self._frame_length = 0
        if frame[-1] != 0xFF:
            return
        command = frame[1]
        payload = frame[2:-1]
        self._requests += 1
        self._last_command = command

        if command == 0x00:
            # Boot/version frame is already queued at reset.
            return
        if command == 0x01:
            self._last_mode_payload = payload
            self._enqueue_status()
            return
        if command == 0x03:
            self._last_tx_header = parse_dv_header39(payload)
            return
        if command == 0x07:
            self._tx_slow_data.append(payload.hex())
            if len(self._tx_slow_data) > 32:
                del self._tx_slow_data[:-32]
            return
        if command in (0x30, 0x31):
            # Audio/filter configuration frames; no response expected.
            return

        response = ID52_PROTOCOL_RESPONSES.get(command)
        if response is None:
            return
        response_cmd, response_len = response
        body = bytes((self._level, 0)) if response_cmd == ID52_LEVEL_CMD else bytes(response_len)
        self._enqueue_rx(self._make_frame(response_cmd, body))
        self._responses += 1

    def inject_dv_call(
        self,
        *,
        band: int = 0,
        my: str = "JA1ABC",
        my_ext: str = "52",
        ur: str = "CQCQCQ",
        rpt1: str = "DIRECT",
        rpt2: str = "DIRECT",
        flags: bytes = b"\x00\x00\x00",
        message: str = "",
        ambe_frames: Sequence[bytes | bytearray | str] | None = None,
        duration_ms: int | None = None,
        crc_error: bool = False,
    ) -> None:
        """Inject a D-STAR DV reception (header + optional slow data + AMBE voice)."""
        if band not in (0, 1):
            raise ValueError("band 必须为 0（A 频段）或 1（B 频段）")
        parsed_frames = [_parse_ambe_frame(f) for f in (ambe_frames or ())]
        if duration_ms is None:
            duration_ms = max(200, len(parsed_frames) * AMBE_FRAME_MS)
        else:
            duration_ms = int(duration_ms)
            if duration_ms <= 0:
                raise ValueError("duration_ms 必须为正整数")

        header_payload = build_dv_header_payload(
            my=my,
            my_ext=my_ext,
            ur=ur,
            rpt1=rpt1,
            rpt2=rpt2,
            flags=flags,
            band=band,
            crc_error=crc_error,
        )
        self._dv_rx_active[band] = True
        self._dv_rx_remaining_ms[band] = duration_ms
        self._dv_rx_headers[band] = {
            **parse_dv_header39(header_payload[:39]),
            "message": message.encode("ascii", "replace")[:20].decode("ascii"),
            "crc_error": crc_error,
        }

        # Queue status (carrier active) -> 0x04 DV header -> optional 0x08 slow data.
        self._enqueue_status()
        self._enqueue_rx(self._make_frame(ID52_DV_HEADER_CMD, header_payload))
        self._responses += 1
        if message:
            for sd_payload in encode_slow_data_message(message, band=band):
                self._enqueue_rx(self._make_frame(ID52_DV_SLOW_DATA_CMD, sd_payload))
                self._responses += 1

        if parsed_frames or band == self._voice_band:
            self._voice_band = band
            self._dv_voice_queue.clear()
            self._ambe.reset()
            self._dv_voice_accum_ms = AMBE_FRAME_MS - 1 if parsed_frames else 0  # decode first frame on next tick
            self._dv_voice_queue.extend(parsed_frames)

    def stop_dv_rx(self, band: int | None = None) -> None:
        """End an active D-STAR DV reception and notify the firmware."""
        bands = (0, 1) if band is None else (band,)
        changed = False
        for b in bands:
            if b not in (0, 1):
                raise ValueError("band 必须为 0 或 1")
            if self._dv_rx_active[b]:
                self._dv_rx_active[b] = False
                self._dv_rx_remaining_ms[b] = 0
                changed = True
        if not self._dv_rx_active[self._voice_band]:
            self._dv_voice_queue.clear()
            self._dv_voice_accum_ms = 0
        if changed:
            self._enqueue_status()

    def configure(self, **kwargs: Any) -> None:
        """Handle runtime monitor configuration for ID-52 D-STAR DV simulation."""
        action = kwargs.get("action")
        if action == "stop_dv":
            band = kwargs.get("band")
            self.stop_dv_rx(None if band is None else int(band))
            return
        flags_raw = kwargs.get("flags", b"\x00\x00\x00")
        if isinstance(flags_raw, str):
            flags_bytes = bytes.fromhex(flags_raw.replace(" ", ""))
        else:
            flags_bytes = bytes(flags_raw)
        self.inject_dv_call(
            band=int(kwargs.get("band", 0)),
            my=str(kwargs.get("my", "JA1ABC")),
            my_ext=str(kwargs.get("my_ext", "52")),
            ur=str(kwargs.get("ur", "CQCQCQ")),
            rpt1=str(kwargs.get("rpt1", "DIRECT")),
            rpt2=str(kwargs.get("rpt2", "DIRECT")),
            flags=flags_bytes,
            message=str(kwargs.get("message", "")),
            ambe_frames=kwargs.get("ambe_frames"),
            duration_ms=kwargs.get("duration_ms"),
            crc_error=bool(kwargs.get("crc_error", False)),
        )

    def _tick_level(self, ms: int) -> None:
        audio = self._audio
        if audio is None:
            return
        if audio.receiving:
            self._level_ms += ms
            if self._level_ms < ID52_LEVEL_INTERVAL_MS:
                return
        elif not self._level:
            self._level_ms = 0
            return
        if not self._ready_announced or self._rx_queue:
            return
        self._level_ms = 0
        peak = audio.rx_peak if audio.receiving else 0
        audio.rx_peak = 0
        # ID-52 1.27 consumes byte 0 at FFED9816 and caps it at 30.
        # Approximate the DSP transfer curve with 2 dB per segment.
        level = max(0, min(30, round(30 + 10 * math.log10(peak / 32768)))) if peak else 0
        if level != self._level:
            self._level = level
            self._enqueue_rx(self._make_frame(ID52_LEVEL_CMD, bytes((level, 0))))
            self._responses += 1

    def tick(self, ms: int = 1) -> None:
        """Pace AMBE voice decoding (20 ms/frame) and DV carrier timers."""
        if ms <= 0:
            return
        self._tick_level(ms)
        if self._dv_voice_queue:
            self._dv_voice_accum_ms += min(ms, self._dv_rx_remaining_ms[self._voice_band])
            while self._dv_voice_accum_ms >= AMBE_FRAME_MS and self._dv_voice_queue:
                self._dv_voice_accum_ms -= AMBE_FRAME_MS
                frame = self._dv_voice_queue.popleft()
                if len(frame) == DSTAR_AMBE_FRAME_BYTES:
                    samples = self._ambe.decode_dstar_frame(frame)
                else:
                    samples = self._ambe.decode_frame(frame)
                self._dv_voice_frames_rx += 1
                if self._audio is not None and samples:
                    self._audio.push_dsp_samples(samples)

        status_changed = False
        for band in (0, 1):
            if self._dv_rx_active[band]:
                self._dv_rx_remaining_ms[band] -= ms
                if self._dv_rx_remaining_ms[band] <= 0:
                    self._dv_rx_active[band] = False
                    self._dv_rx_remaining_ms[band] = 0
                    status_changed = True
        if not self._dv_rx_active[self._voice_band]:
            self._dv_voice_queue.clear()
            self._dv_voice_accum_ms = 0
        if status_changed:
            self._enqueue_status()

    def diagnostics(self) -> dict[str, Any]:
        info = super().diagnostics()
        info.update({
            "protocol": "id52-sci1",
            "requests": self._requests,
            "responses": self._responses,
            "pending": len(self._rx_queue),
            "ready": self._ready_announced,
            "last_command": self._last_command,
            "dv_rx_active": list(self._dv_rx_active),
            "dv_rx_headers": list(self._dv_rx_headers),
            "dv_tx_header": self._last_tx_header,
            "dv_tx_slow_data": self._tx_slow_data[-8:],
            "dv_rx_remaining_ms": list(self._dv_rx_remaining_ms),
            "dv_voice_frames_rx": self._dv_voice_frames_rx,
            "dv_voice_queued": len(self._dv_voice_queue),
            "ambe_decoder": self._ambe.backend,
            "ambe_frames_decoded": self._ambe.frames_decoded,
        })
        return info

    def snapshot(self) -> dict[str, Any]:
        data = super().snapshot()
        data.update({
            "parse": bytes(self._parse).hex(),
            "frame_length": self._frame_length,
            "requests": self._requests,
            "responses": self._responses,
            "last_command": self._last_command,
            "last_mode_payload": self._last_mode_payload.hex(),
            "last_tx_header": self._last_tx_header,
            "tx_slow_data": list(self._tx_slow_data),
            "dv_rx_active": list(self._dv_rx_active),
            "dv_rx_remaining_ms": list(self._dv_rx_remaining_ms),
            "dv_rx_headers": list(self._dv_rx_headers),
            "level": self._level,
            "level_ms": self._level_ms,
            "voice_band": self._voice_band,
            "dv_voice_queue": [f.hex() for f in self._dv_voice_queue],
            "dv_voice_accum_ms": self._dv_voice_accum_ms,
            "dv_voice_frames_rx": self._dv_voice_frames_rx,
        })
        return data

    def restore(self, data: dict[str, Any]) -> None:
        self._parse = bytearray.fromhex(data.get("parse", ""))
        self._frame_length = int(data.get("frame_length", 0))
        self._requests = int(data.get("requests", 0))
        self._responses = int(data.get("responses", 0))
        last = data.get("last_command")
        self._last_command = None if last is None else int(last)
        self._last_mode_payload = bytes.fromhex(data.get("last_mode_payload", ""))
        self._last_tx_header = data.get("last_tx_header")
        self._tx_slow_data = list(data.get("tx_slow_data", []))
        self._dv_rx_active = [bool(x) for x in data.get("dv_rx_active", [False, False])]
        self._dv_rx_remaining_ms = [int(x) for x in data.get("dv_rx_remaining_ms", [0, 0])]
        self._dv_rx_headers = list(data.get("dv_rx_headers", [None, None]))
        self._level = int(data.get("level", 0))
        self._level_ms = int(data.get("level_ms", 0))
        self._voice_band = int(data.get("voice_band", int(self._dv_rx_active == [False, True])))
        self._dv_voice_queue = deque(bytes.fromhex(x) for x in data.get("dv_voice_queue", []))
        self._dv_voice_accum_ms = int(data.get("dv_voice_accum_ms", 0))
        self._dv_voice_frames_rx = int(data.get("dv_voice_frames_rx", 0))
        self._ambe.reset()
        if self._audio is not None:
            self._audio.clear_dsp_samples()
        super().restore(data)
