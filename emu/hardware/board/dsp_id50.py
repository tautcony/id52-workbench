"""ID-50 DSP endpoint: SCI1 framed request/response and speech playback model."""

from __future__ import annotations

from typing import Any

from emu.hardware.board.ambe import AMBE_FRAME_BYTES, AMBE_FRAME_MS, Ambe2400Decoder
from emu.hardware.board.dsp import DspDevice
from emu.hardware.onchip.gpio import PORTJ

# The ID-50 main firmware reads two factory version fields from the SPI flash:
# the DSP application version at 0x2FFEE and the DSP bootloader version at
# 0x3FFEE. The update DAT only contains the application image (0..0x2FFFF), so
# the upper bootloader sector is represented by its factory version marker here.
ID50_DSP_BOOTLOADER_OFFSET = 0x3FFEE
ID50_DSP_BOOTLOADER_VERSION = "0.10-000"

# SCI1 command / status constants observed in ID-50 J1.05:
# - 0xFFEB7A54 polls PORTJ.PIDR.bit3 (PJ3) == 1 before feeding each 0x12 speech
#   frame (6-byte vocoder packet) to the DSP.
# - 0xFFEC48EA / 0xFFEC4FAB unpack 0x02 status responses to 0x156DC..0x156DD;
#   0xFFEB798C polls 0x156DD.bit6 (payload[1] & 0x40) for 0 -> 1 -> 0 per word.
ID50_SPEECH_CMD = 0x12
ID50_STATUS_CMD = 0x02
ID50_STATUS_SPEECH_BUSY = 0x40
ID50_SPEECH_TAIL_MS = 40
_READY_PIN = 5
_SPEECH_READY_PIN = 3


def seed_id50_flash(data: bytearray) -> None:
    """Fill the ID-50 factory DSP bootloader version field when it is blank."""
    start = ID50_DSP_BOOTLOADER_OFFSET
    end = start + 16
    if end > len(data):
        return
    field = data[start:end]
    if any(byte not in (0x00, 0xFF) for byte in field):
        return
    data[start:end] = ID50_DSP_BOOTLOADER_VERSION.encode("utf-16be").ljust(
        16, b"\x00"
    )


# Requests sent by the ID-50 main firmware and the response frames it expects.
# Each value is (response command, response payload length). The lengths come
# from the main firmware's frame-length check at 0xFFEC473E.
# Note: 0x12 (speech vocoder frame) is fire-and-forget and reports playback
# busy/idle via unsolicited 0x02 status frames rather than a 0x0C reply.
ID50_PROTOCOL_RESPONSES: dict[int, tuple[int, int]] = {
    0x01: (0x02, 2),
    0x03: (0x04, 42),
    0x05: (0x06, 2),
    0x07: (0x08, 7),
    0x14: (0x19, 2),
    0x16: (0x09, 3),
    0x40: (0x41, 6),
    0x52: (0x60, 14),
    0x53: (0x73, 1),
    0x54: (0x75, 42),
    0x70: (0x71, 1),
}


class DspProtocol(DspDevice):
    """ID-50 SCI1 DSP protocol model.

    Inherits the shared clock-synchronous SCI1 transport (PORT2.5 CS#, PORT3.4
    DSP_REQ) from ``DspDevice``. Frames use ``[length][command][payload][0xFF]``
    where ``length`` counts the command, payload, and trailing 0xFF.

    Once the boot/version frame has been clocked out, PORTJ.5 (DSP ready) and
    PORTJ.3 (speech FIFO ready) are driven high. Incoming ``0x12`` vocoder
    frames trigger an immediate ``0x02`` status frame with bit 6 set
    (``0x00 0x40``) and arm a short playback tail timer; when the word finishes,
    ``tick()`` enqueues ``0x02`` with bit 6 cleared (``0x00 0x00``) and asserts
    PORT3.4 so the main CPU clocks out the completion status and advances to
    the next word.
    """

    def __init__(
        self,
        rom: bytes = b"",
        *,
        expected_size: int = 0x30000,
        backup_offset: int = 0x2FFEE,
        ambe: Ambe2400Decoder | None = None,
    ) -> None:
        self._ambe = ambe if ambe is not None else Ambe2400Decoder()
        self._audio: Any = None
        super().__init__(
            rom, expected_size=expected_size, backup_offset=backup_offset
        )

    def attach_audio(self, audio: Any) -> None:
        """Connect the host AudioSink so decoded AMBE-2400 PCM is mixed out."""
        self._audio = audio

    def diagnostics(self) -> dict[str, Any]:
        info = super().diagnostics()
        info.update({
            "protocol": "id50-sci1",
            "requests": self._requests,
            "responses": self._responses,
            "pending": len(self._rx_queue),
            "ready": self._ready_announced,
            "last_command": self._last_command,
            "speech_frames": self._speech_frames,
            "speech_words": self._speech_words,
            "speech_playing": self._speech_playing,
            "ambe_decoder": self._ambe.library_path or self._ambe.backend,
            "ambe_frames_decoded": self._ambe.frames_decoded,
        })
        return info

    def _on_reset(self) -> None:
        self._parse = bytearray()
        self._frame_length = 0
        self._requests = 0
        self._responses = 0
        self._last_command: int | None = None
        self._speech_frames = 0
        self._speech_words = 0
        self._speech_playing = False
        self._speech_tail_ms = 0
        self._ambe.reset()
        if self._audio is not None:
            self._audio.clear_dsp_samples()

    def _drive_pins(self) -> None:
        super()._drive_pins()
        assert self._gpio is not None
        ready = int(self._ready_announced)
        self._gpio.set_external_input(PORTJ, _READY_PIN, ready)
        self._gpio.set_external_input(PORTJ, _SPEECH_READY_PIN, ready)

    def tick(self, ms: int = 1) -> None:
        if not self._speech_playing or ms <= 0:
            return
        self._speech_tail_ms -= ms
        if self._speech_tail_ms <= 0:
            self._speech_playing = False
            self._speech_tail_ms = 0
            self._enqueue_status()

    def _enqueue_status(self) -> None:
        status = ID50_STATUS_SPEECH_BUSY if self._speech_playing else 0x00
        self._enqueue_rx(self._make_frame(ID50_STATUS_CMD, bytes((0x00, status))))
        self._responses += 1

    def _on_cs_byte(self, byte: int) -> None:
        if not self._parse:
            if byte == 0xFF or byte == 0 or byte > 0xA3:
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
        self._requests += 1
        self._last_command = command
        if command == 0x00:
            # The boot/version frame was already queued at reset. Do not queue
            # a duplicate when the main CPU sends its boot request.
            return
        if command == ID50_SPEECH_CMD:
            self._speech_frames += 1
            if not self._speech_playing:
                self._speech_playing = True
                self._speech_words += 1
                self._ambe.reset()
                self._enqueue_status()
            payload = frame[2:-1]
            if self._ambe.available and len(payload) == AMBE_FRAME_BYTES:
                samples = self._ambe.decode_frame(payload)
                if self._audio is not None and samples:
                    self._audio.push_dsp_samples(samples)
                self._speech_tail_ms += AMBE_FRAME_MS
            else:
                self._speech_tail_ms = ID50_SPEECH_TAIL_MS
            return
        if command == 0x01:
            self._enqueue_status()
            return
        response = ID50_PROTOCOL_RESPONSES.get(command)
        if response is None:
            return
        response_command, payload_length = response
        self._enqueue_rx(self._make_frame(response_command, bytes(payload_length)))
        self._responses += 1

    @staticmethod
    def _make_frame(command: int, payload: bytes) -> bytes:
        return bytes((len(payload) + 2, command)) + payload + b"\xff"

    def snapshot(self) -> dict[str, Any]:
        data = super().snapshot()
        data.update({
            "parse": bytes(self._parse).hex(),
            "frame_length": self._frame_length,
            "requests": self._requests,
            "responses": self._responses,
            "last_command": self._last_command,
            "speech_frames": self._speech_frames,
            "speech_words": self._speech_words,
            "speech_playing": self._speech_playing,
            "speech_tail_ms": self._speech_tail_ms,
        })
        return data

    def restore(self, data: dict[str, Any]) -> None:
        self._parse = bytearray.fromhex(data["parse"])
        self._frame_length = int(data["frame_length"])
        self._requests = int(data["requests"])
        self._responses = int(data["responses"])
        last = data["last_command"]
        self._last_command = None if last is None else int(last)
        self._speech_frames = int(data.get("speech_frames", 0))
        self._speech_words = int(data.get("speech_words", 0))
        self._speech_playing = bool(data.get("speech_playing", False))
        self._speech_tail_ms = int(data.get("speech_tail_ms", 0))
        self._ambe.reset()
        if self._audio is not None:
            self._audio.clear_dsp_samples()
        super().restore(data)
