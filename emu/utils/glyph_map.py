"""Self-contained Unicode metadata for localized LCD font resources."""

from struct import Struct
from zlib import crc32

_MAGIC = b"ID52UMAP"
_VERSION = 1
_HEADER = Struct(">8sHHI")  # magic, version, entry count, payload CRC32
_ENTRY = Struct(">HI")      # firmware glyph code, Unicode scalar


def _valid(code: int, scalar: int) -> bool:
    return (0x81 <= code >> 8 <= 0x9F or 0xE0 <= code >> 8 <= 0xEF) and (
        0 < scalar <= 0x10FFFF and not 0xD800 <= scalar <= 0xDFFF
    )


def encode(mapping: dict[str, int]) -> bytes:
    """Serialize in glyph-code order, independent of dictionary insertion order."""
    entries = sorted((code, ord(char)) for char, code in mapping.items())
    if len(set(mapping.values())) != len(entries) or not all(_valid(*entry) for entry in entries):
        raise ValueError("无效或重复的固件字形码")
    payload = b"".join(_ENTRY.pack(*entry) for entry in entries)
    return _HEADER.pack(_MAGIC, _VERSION, len(entries), crc32(payload)) + payload


def read(image: bytes | bytearray, start: int = 0, end: int | None = None) -> dict[int, str]:
    """Find one valid table in the selected flash bank. Ignore damaged or ambiguous metadata."""
    end = len(image) if end is None else min(end, len(image))
    offset = image.find(_MAGIC, start, end)
    if offset < 0 or offset + _HEADER.size > end or image.find(_MAGIC, offset + 1, end) >= 0:
        return {}
    _, version, count, checksum = _HEADER.unpack_from(image, offset)
    first = offset + _HEADER.size
    stop = first + count * _ENTRY.size
    if version != _VERSION or stop > end:
        return {}
    payload = memoryview(image)[first:stop]
    if crc32(payload) != checksum:
        return {}
    mapping = {}
    for code, scalar in _ENTRY.iter_unpack(payload):
        if not _valid(code, scalar) or code in mapping:
            return {}
        mapping[code] = chr(scalar)
    return mapping
