"""ID-50 DSP endpoint: SCI1 framed request/response protocol model."""

from __future__ import annotations

from collections import deque
from typing import Any

from emu.hardware.board.dsp import (
    DspDevice,
    _RDR,
    _RDRF,
    _RE,
    _REQ_PIN,
    _SCR,
    _SSR,
)
from emu.hardware.onchip.gpio import PORT3, PORTJ

# The ID-50 main firmware reads two factory version fields from the SPI flash:
# the DSP application version at 0x2FFEE and the DSP bootloader version at
# 0x3FFEE. The update DAT only contains the application image (0..0x2FFFF), so
# the upper bootloader sector is represented by its factory version marker here.
ID50_DSP_BOOTLOADER_OFFSET = 0x3FFEE
ID50_DSP_BOOTLOADER_VERSION = "0.10-000"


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
ID50_PROTOCOL_RESPONSES: dict[int, tuple[int, int]] = {
    0x01: (0x02, 2),
    0x03: (0x04, 42),
    0x05: (0x06, 2),
    0x07: (0x08, 7),
    0x12: (0x0C, 2),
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

    The main firmware sends framed requests to the DSP and receives framed
    responses on SCI1. Frames use ``[length][command][payload][0xFF]`` where
    ``length`` counts the command, payload, and trailing 0xFF. The model keeps
    the boot/version frame ready from reset, parses request frames written to
    TDR, and delivers response bytes through RDR as the main CPU clocks the
    link or as ticks advance. PORTJ.5 is driven high once the boot response has
    been transferred; PORT3.4 follows the ID-52 request-pin convention.
    """

    def __init__(
        self,
        rom: bytes = b"",
        *,
        expected_size: int = 0x30000,
        backup_offset: int = 0x2FFEE,
    ) -> None:
        super().__init__(
            rom, expected_size=expected_size, backup_offset=backup_offset
        )

    def diagnostics(self) -> dict[str, Any]:
        info = super().diagnostics()
        info.update({
            "protocol": "id50-sci1",
            "requests": self._requests,
            "responses": self._responses,
            "pending": len(self._rx_queue),
            "ready": self._ready_announced,
            "last_command": self._last_command,
        })
        return info

    def _on_reset(self) -> None:
        self._position = 0
        self._rx_queue: deque[int] = deque(self._boot_frame)
        self._boot_remaining = len(self._boot_frame)
        self._parse = bytearray()
        self._frame_length = 0
        self._ready_announced = False
        self._requests = 0
        self._responses = 0
        self._last_command: int | None = None
        if self._gpio is not None:
            self._drive_pins()

    def _on_install(self) -> None:
        self._drive_pins()

    def _drive_pins(self) -> None:
        assert self._gpio is not None
        if self._ready_announced:
            self._gpio.set_external_input(PORT3, _REQ_PIN, 0)
            self._gpio.set_external_input(PORTJ, 5, 1)
        else:
            self._gpio.set_external_input(PORT3, _REQ_PIN, 1)
            self._gpio.set_external_input(PORTJ, 5, 0)

    def tick(self, ms: int = 1) -> None:
        for _ in range(max(0, ms)):
            if not self._rx_queue:
                return
            if not (self._registers[_SCR] & _RE):
                return
            if self._registers[_SSR] & _RDRF:
                return
            self._deliver_rx(self._rx_queue.popleft())

    def _deliver_rx(self, value: int) -> None:
        self._registers[_RDR] = value
        self._registers[_SSR] |= _RDRF
        if self._boot_remaining > 0:
            self._boot_remaining -= 1
            if self._boot_remaining == 0 and not self._ready_announced:
                self._ready_announced = True
                if self._gpio is not None:
                    self._drive_pins()
        self._update_irq()

    def _on_tdr_write(self, byte: int) -> None:
        self._receive_request_byte(byte)
        self._exchange_idle_byte()

    def _exchange_idle_byte(self) -> None:
        """Complete the byte exchange: return queued data or an idle 0xFF."""
        if self._registers[_SSR] & _RDRF:
            return
        value = self._rx_queue.popleft() if self._rx_queue else 0xFF
        self._deliver_rx(value)

    def _receive_request_byte(self, byte: int) -> None:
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
        response = ID50_PROTOCOL_RESPONSES.get(command)
        if response is None:
            return
        response_command, payload_length = response
        self._rx_queue.extend(self._make_frame(response_command, bytes(payload_length)))
        self._responses += 1

    @staticmethod
    def _make_frame(command: int, payload: bytes) -> bytes:
        return bytes((len(payload) + 2, command)) + payload + b"\xff"

    def snapshot(self) -> dict[str, Any]:
        return {
            "registers": bytes(self._registers).hex(),
            "position": 0,
            "rx_queue": list(self._rx_queue),
            "parse": bytes(self._parse).hex(),
            "frame_length": self._frame_length,
            "boot_remaining": self._boot_remaining,
            "ready_announced": self._ready_announced,
            "requests": self._requests,
            "responses": self._responses,
            "last_command": self._last_command,
        }

    def restore(self, data: dict[str, Any]) -> None:
        self._registers[:] = bytes.fromhex(data["registers"])
        self._rx_queue = deque(int(x) for x in data["rx_queue"])
        self._parse = bytearray.fromhex(data["parse"])
        self._frame_length = int(data["frame_length"])
        self._boot_remaining = int(data["boot_remaining"])
        self._ready_announced = bool(data["ready_announced"])
        self._requests = int(data["requests"])
        self._responses = int(data["responses"])
        last = data["last_command"]
        self._last_command = None if last is None else int(last)
