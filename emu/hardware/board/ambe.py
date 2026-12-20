"""AMBE-2400 (D-STAR 48-bit & 72-bit) speech decoder for ID-50 and ID-52 DSP frames.

The ID-50 main CPU stores speech announcements in internal ROM as 6-byte
(48-bit) uncoded DVSI AMBE-2400 frames (20 ms / 160 samples @ 8 kHz) and
streams them to the external TI TMS320C5517 DSP via SCI1 command 0x12.

ID-52 D-STAR DV digital voice uses standard 9-byte (72-bit) over-the-air
AMBE-2400 frames (also 20 ms / 160 samples @ 8 kHz), or 6-byte uncoded frames.
This module decodes both formats to 160 signed 16-bit mono PCM samples using
the pure-Python ``pymbelib`` decoder.
"""

from __future__ import annotations

from pymbelib import Ambe2400Decoder as _PyMbelibAmbe2400Decoder

AMBE_FRAME_BYTES = 6
DSTAR_AMBE_FRAME_BYTES = 9
AMBE_DATA_BITS = 49
AMBE_SAMPLES_PER_FRAME = 160
AMBE_FRAME_MS = 20


def unpack_id50_frame(payload: bytes) -> bytes:
    """Expand a 6-byte ID-50 0x12 payload into 49-byte ``ambe_d[0..48]`` bits."""
    if len(payload) != AMBE_FRAME_BYTES:
        raise ValueError(f"AMBE-2400 帧必须为 {AMBE_FRAME_BYTES} 字节，收到 {len(payload)} 字节")
    value = int.from_bytes(payload, "big")
    out = bytearray(AMBE_DATA_BITS)
    for bit in range(24):
        out[bit] = (value >> (47 - bit)) & 1
    out[24] = 0
    for bit in range(24, 48):
        out[bit + 1] = (value >> (47 - bit)) & 1
    return bytes(out)


class Ambe2400Decoder:
    """Stateful AMBE-2400 decoder backed by pure-Python ``pymbelib``."""

    def __init__(self, *, uvquality: int = 3) -> None:
        self._uvquality = max(1, min(64, int(uvquality)))
        self._py = _PyMbelibAmbe2400Decoder(uvquality=self._uvquality, phase_correction=False)
        self.frames_decoded = 0

    @property
    def available(self) -> bool:
        return True

    @property
    def backend(self) -> str:
        return "pymbelib"

    def reset(self) -> None:
        """Reset inter-frame MBE state between words or on device reset."""
        self._py.reset()

    def decode_frame(self, payload: bytes) -> tuple[int, ...]:
        """Decode one 6-byte ID-50 0x12 payload into 160 signed 16-bit samples."""
        if len(payload) != AMBE_FRAME_BYTES:
            return ()
        ambe_d = unpack_id50_frame(payload)
        pcm, _ = self._py.decode_data(ambe_d)
        self.frames_decoded += 1
        return tuple(pcm)

    def decode_dstar_frame(self, payload: bytes) -> tuple[int, ...]:
        """Decode one 9-byte (72-bit) over-the-air D-STAR AMBE frame into 160 PCM samples."""
        if len(payload) != DSTAR_AMBE_FRAME_BYTES:
            return ()
        decoded = self._py.decode_dstar_bytes(payload)
        self.frames_decoded += 1
        return tuple(decoded.samples)
