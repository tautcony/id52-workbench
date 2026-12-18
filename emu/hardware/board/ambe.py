"""AMBE-2400 (D-STAR 48-bit) speech decoder for ID-50 SCI1 0x12 frames.

The ID-50 main CPU stores speech announcements in internal ROM as 6-byte
(48-bit) uncoded DVSI AMBE-2400 frames (20 ms / 160 samples @ 8 kHz) and
streams them to the external TI TMS320C5517 DSP via SCI1 command 0x12.

Each 6-byte payload packs the 48 active bits of a standard 49-bit D-STAR
``ambe_d[0..48]`` vector MSB-first, omitting the unused bit ``ambe_d[24]``.

By default this module uses the built-in pure-Python decoder in
``emu.utils.pyambe2400`` so ID-50 speech works out of the box with zero
external dependencies. Setting ``ID52_MBELIB_PATH`` (or passing
``backend="mbelib"`` / ``library_path=...``) switches to a host ``libmbe``
shared library via ``ctypes``.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
from pathlib import Path

from emu.utils.pyambe2400 import Ambe2400Decoder as _PyAmbe2400Decoder

AMBE_FRAME_BYTES = 6
AMBE_DATA_BITS = 49
AMBE_SAMPLES_PER_FRAME = 160
AMBE_FRAME_MS = 20

_REPO_ROOT = Path(__file__).resolve().parents[3]


class _MbeParms(ctypes.Structure):
    """Exact ABI mirror of ``struct mbe_parameters`` in mbelib.h."""

    _fields_ = [
        ("w0", ctypes.c_float),
        ("L", ctypes.c_int),
        ("K", ctypes.c_int),
        ("Vl", ctypes.c_int * 57),
        ("Ml", ctypes.c_float * 57),
        ("log2Ml", ctypes.c_float * 57),
        ("PHIl", ctypes.c_float * 57),
        ("PSIl", ctypes.c_float * 57),
        ("gamma", ctypes.c_float),
        ("un", ctypes.c_int),
        ("repeat", ctypes.c_int),
    ]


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


def _candidate_library_paths(explicit: str | Path | None) -> list[str]:
    candidates: list[str] = []
    if explicit is not None:
        candidates.append(str(explicit))
        return candidates
    env_path = os.environ.get("ID52_MBELIB_PATH")
    if env_path:
        candidates.append(env_path)
    for rel in (
        _REPO_ROOT / "build" / "libmbe.dylib",
        _REPO_ROOT / "build" / "libmbe.so",
        _REPO_ROOT / "build" / "libmbe-neo.dylib",
        _REPO_ROOT / "build" / "libmbe-neo.so",
    ):
        if rel.exists():
            candidates.append(str(rel))
    for path in (
        "/opt/homebrew/lib/libmbe.dylib",
        "/usr/local/lib/libmbe.dylib",
        "/opt/homebrew/lib/libmbe-neo.dylib",
        "/usr/local/lib/libmbe-neo.dylib",
    ):
        if Path(path).exists():
            candidates.append(path)
    for name in ("mbe", "mbe-neo"):
        found = ctypes.util.find_library(name)
        if found:
            candidates.append(found)
    candidates.extend(("libmbe.dylib", "libmbe.so.1", "libmbe.so"))
    seen: set[str] = set()
    unique: list[str] = []
    for item in candidates:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _load_mbelib(explicit: str | Path | None = None) -> tuple[ctypes.CDLL | None, str | None]:
    for candidate in _candidate_library_paths(explicit):
        try:
            lib = ctypes.CDLL(candidate)
            init_fn = lib.mbe_initMbeParms
            proc_fn = lib.mbe_processAmbe2400Data
        except (OSError, AttributeError):
            continue
        parms_p = ctypes.POINTER(_MbeParms)
        init_fn.argtypes = [parms_p, parms_p, parms_p]
        init_fn.restype = None
        proc_fn.argtypes = [
            ctypes.POINTER(ctypes.c_short),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_char_p,
            ctypes.c_char_p,
            parms_p,
            parms_p,
            parms_p,
            ctypes.c_int,
        ]
        proc_fn.restype = None
        return lib, candidate
    return None, None


class Ambe2400Decoder:
    """Stateful AMBE-2400 decoder backed by ``pyambe2400`` or optional ``libmbe``."""

    def __init__(
        self,
        *,
        backend: str = "auto",
        library_path: str | Path | None = None,
        uvquality: int = 3,
    ) -> None:
        if backend not in ("auto", "pyambe2400", "mbelib"):
            raise ValueError(f"不支持的 AMBE 解码后端: {backend!r}")
        self._uvquality = max(1, min(64, int(uvquality)))
        self._lib: ctypes.CDLL | None = None
        self._library_path: str | None = None
        self._py: _PyAmbe2400Decoder | None = None
        self._backend: str | None = None

        if library_path is not None or backend == "mbelib":
            self._lib, self._library_path = _load_mbelib(library_path)
            if self._lib is not None:
                self._backend = "mbelib"
        elif backend == "auto" and os.environ.get("ID52_MBELIB_PATH"):
            self._lib, self._library_path = _load_mbelib(None)
            if self._lib is not None:
                self._backend = "mbelib"
            else:
                self._py = _PyAmbe2400Decoder(uvquality=self._uvquality)
                self._backend = "pyambe2400"
        else:
            self._py = _PyAmbe2400Decoder(uvquality=self._uvquality)
            self._backend = "pyambe2400"

        self._cur = _MbeParms()
        self._prev = _MbeParms()
        self._prev_enh = _MbeParms()
        self._out = (ctypes.c_short * AMBE_SAMPLES_PER_FRAME)()
        self._err_str = ctypes.create_string_buffer(64)
        self.frames_decoded = 0
        self.reset()

    @property
    def available(self) -> bool:
        return self._py is not None or self._lib is not None

    @property
    def backend(self) -> str | None:
        return self._backend

    @property
    def library_path(self) -> str | None:
        return self._library_path

    def reset(self) -> None:
        """Reset inter-frame MBE state between words or on device reset."""
        if self._py is not None:
            self._py.reset()
            return
        if self._lib is None:
            return
        self._lib.mbe_initMbeParms(
            ctypes.byref(self._cur),
            ctypes.byref(self._prev),
            ctypes.byref(self._prev_enh),
        )

    def decode_frame(self, payload: bytes) -> tuple[int, ...]:
        """Decode one 6-byte ID-50 0x12 payload into 160 signed 16-bit samples."""
        if len(payload) != AMBE_FRAME_BYTES:
            return ()
        if self._py is not None:
            ambe_d = unpack_id50_frame(payload)
            pcm, _ = self._py.decode_ambe_d(ambe_d)
            self.frames_decoded += 1
            return tuple(pcm)
        if self._lib is None:
            return ()
        ambe_d = unpack_id50_frame(payload)
        errs = ctypes.c_int(0)
        errs2 = ctypes.c_int(0)
        self._lib.mbe_processAmbe2400Data(
            self._out,
            ctypes.byref(errs),
            ctypes.byref(errs2),
            self._err_str,
            ambe_d,
            ctypes.byref(self._cur),
            ctypes.byref(self._prev),
            ctypes.byref(self._prev_enh),
            self._uvquality,
        )
        self.frames_decoded += 1
        return tuple(self._out)
