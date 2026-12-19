"""AMBE-2400 (D-STAR 48-bit) speech decoder for ID-50 SCI1 0x12 frames.

The ID-50 main CPU stores speech announcements in internal ROM as 6-byte
(48-bit) uncoded DVSI AMBE-2400 frames (20 ms / 160 samples @ 8 kHz) and
streams them to the external TI TMS320C5517 DSP via SCI1 command 0x12.

Each 6-byte payload packs the 48 active bits of a standard 49-bit D-STAR
``ambe_d[0..48]`` vector MSB-first, omitting the unused bit ``ambe_d[24]``.
This module unpacks each 6-byte frame and decodes it to 160 signed 16-bit
mono PCM samples using the pure-Python ``pymbelib`` decoder.
"""

from __future__ import annotations

from inspect import signature
from types import FunctionType

from pymbelib import Ambe2400Decoder as _PyMbelibAmbe2400Decoder

AMBE_FRAME_BYTES = 6
AMBE_DATA_BITS = 49
AMBE_SAMPLES_PER_FRAME = 160
AMBE_FRAME_MS = 20


def _id50_decoder_type():
    if "phase_correction" in signature(_PyMbelibAmbe2400Decoder).parameters:
        from functools import partial

        return partial(_PyMbelibAmbe2400Decoder, **{"phase_correction": False})

    # PyPI 0.2.0 only: isolate the phase setting without modifying shared module globals.
    from pymbelib.ambe import ambe2400, common
    from pymbelib.core import synth

    def bind(function, **overrides):
        bound = FunctionType(
            function.__code__, {**function.__globals__, **overrides},
            function.__name__, function.__defaults__, function.__closure__,
        )
        bound.__kwdefaults__ = function.__kwdefaults__
        return bound

    phases = bind(synth._regenerate_voiced_phases, _PHASE_KERNEL_SCALE=0.0)
    speech = bind(synth.synthesize_speech_f, _regenerate_voiced_phases=phases)
    process = bind(common.process_ambe_data_f, synthesize_speech_f=speech)

    class LegacyDecoder(_PyMbelibAmbe2400Decoder):
        _data_processor_f = staticmethod(bind(ambe2400.process_ambe2400_data_f, process_ambe_data_f=process))

    return LegacyDecoder


_Id50Decoder = _id50_decoder_type()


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
        self._py = _Id50Decoder(uvquality=self._uvquality)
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
