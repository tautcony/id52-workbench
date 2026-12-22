"""Read-only ID-52 dump statistics. Never print private record contents."""

import hashlib
import re
import struct
import zlib
from collections import Counter
from pathlib import Path


def number(data):
    return int.from_bytes(data, "big")


def records(data, start, end, width):
    assert (end - start) % width == 0
    return [data[i : i + width] for i in range(start, end, width)]


def compare(data, reference, cuts):
    assert len(data) == len(reference) == cuts[-1]
    for start, end in zip(cuts, cuts[1:]):
        block = data[start:end]
        diff = sum(x != y for x, y in zip(block, reference[start:end]))
        print(f"[{start:06x},{end:06x}) non-FF={len(block) - block.count(255)} diff={diff}")


def callsign(raw):
    return "".join(chr((number(raw) >> shift) & 127) for shift in range(49, -1, -7))


def analyze_eeprom(data):
    longest = max(re.finditer(b"\xff+", data), key=lambda m: len(m[0]))
    print("FF", hex(longest.start()), hex(longest.end()))
    channels = records(data, 0, 0xC936, 51)
    print("channels", Counter(i // 100 for i, r in enumerate(channels) if r != b"\xff" * 51))
    print("100 MHz bands", Counter(number(r[:4]) // 100000000 for r in channels[:79]))
    print("templates", len(set(records(data, 0xC936, 0xDD22, 51))))
    fm = records(data, 0xE500, 0x10404, 20)
    freq = [number(r[:4]) for r in fm if r[:4] != b"\xff" * 4]
    print("FM 10 MHz bands", Counter(x // 10000000 for x in freq))
    freq = [x for x in freq if x]
    print("FM", len(freq), min(freq), max(freq), len(set(freq)), sum(bool(r[4:].strip(b" ")) for r in fm))
    rows = records(data, 0x11880, 0x300C8, 50)
    gates = list(map(callsign, records(data, 0x300C8, 0x34524, 7)))
    print("direction", Counter(r[43:44] + r[47:48] for r in rows))
    print(
        "name, coordinates, index, gateway, G",
        sum(bool(r[16:32].strip()) for r in rows),
        sum(any(r[40:43] + r[44:47]) for r in rows),
        sum(r[5:7] != b"\xff\xff" for r in rows),
        sum(bool(g.strip()) for g in gates),
        sum(g.endswith("G") for g in gates),
    )
    print(
        "coordinate bounds",
        sum(r[40] <= 90 and r[44] <= 180 and number(r[41:43]) < 60000 and number(r[45:47]) < 60000 for r in rows),
    )
    print("offset", Counter(int.from_bytes(r[48:], "big", signed=True) for r in rows).most_common(4))
    print(
        "100 MHz bands",
        Counter((number(r[:3]) & 0x3FFFFF) * (6250 if r[0] >> 6 == 3 else 5000) // 100000000 for r in rows),
    )
    print("frequency flags", Counter(r[0] >> 6 for r in rows))
    indices = list(map(number, records(data, 0x3AF40, 0x3C1B2, 2)))
    print(
        "indices",
        len(indices),
        len(set(indices)),
        min(indices),
        max(indices),
        sum(b == a + 1 for a, b in zip(indices, indices[1:])),
    )
    print("index breaks", [(a, b) for a, b in zip(indices, indices[1:]) if b != a + 1][:5])
    return rows


def analyze_flash(data):
    for start, end, fill in [(0, 16, 255), (16, 48, 0), (48, 64, 255)]:
        part = b"".join(data[i + start : i + end] for i in range(0, len(data), 64))
        print(start, end, len(part), part.count(fill), sum((x ^ fill).bit_count() for x in part))
    template = b"\xff" * 16 + bytes(32) + b"\xff" * 16
    assert template == bytes(Counter(data[i::64]).most_common(1)[0][0] for i in range(64))
    for shift in (32, 64):
        print("shift", shift, sum((a ^ b).bit_count() for a, b in zip(data, data[shift:])))
    print("unique rows", len(set(records(data, 0, len(data), 64))))
    print(
        "deviations by 16 KiB",
        [
            sum((v ^ template[j % 64]).bit_count() for j, v in enumerate(chunk))
            for chunk in records(data, 0, len(data), 16384)
        ],
    )
    errors = [sum((a ^ b).bit_count() for a, b in zip(row, template)) for row in records(data, 0, len(data), 64)]
    print("bits", sum(errors), min(errors), max(errors), errors.count(0))


def main():
    files = {}
    for path in sorted(Path("Dump").glob("*.BIN")):
        data = files[path.stem] = path.read_bytes()
        print(
            path.name,
            len(data),
            len(data) - data.count(255),
            len(data) - data.count(0),
            hashlib.sha256(data).hexdigest(),
        )
    base = Path("build/tests/fixtures")
    hi, lo, nor = (files[k] for k in ("CODE_HI", "CODE_LO", "NOR_P0"))
    compare(hi, lo, [0, 0x1FD800, 0x1FE000, len(hi)])
    compare(
        hi, (base / "127/component1.bin").read_bytes(), [0, 0x190000, 0x1AA000, 0x1AA1A0, 0x1AD800, 0x1FD800, len(hi)]
    )
    compare(
        nor,
        (base / "127/component4.bin").read_bytes(),
        [
            0,
            0xD3808C,
            0xD7BF16,
            0xDC0000,
            0xDCE000,
            0xE00748,
            0xEFFFF0,
            0xF00000,
            0xFC0000,
            0xFEBC00,
            0xFFFFF0,
            len(nor),
        ],
    )
    vectors = struct.unpack_from(">256I", hi, 0x1FFB00)
    print(
        "vector exceptions",
        [i for i, v in enumerate(vectors) if hi[v - 0xFFE00000 : v - 0xFFE00000 + 2] != bytes.fromhex("957f")],
    )
    print("tail span", len(hi[0x1FD800:0x1FE000].rstrip(b"\xff")))
    for endian in (">", "<"):
        pixels = struct.unpack_from(endian + "89600H", nor, 0xFC0000)
        for stride in (319, 320, 321):
            distance = sum(
                abs((a >> 11) - (b >> 11)) + abs((a >> 5 & 63) - (b >> 5 & 63)) + abs((a & 31) - (b & 31))
                for a, b in zip(pixels, pixels[stride:])
            )
            print("RGB565", endian, stride, round(distance / (len(pixels) - stride), 3))
    table = hi[0x1AA000:0x1AA1A0]
    assert zlib.crc32(table[:28] + bytes(4) + table[32:]) == number(table[28:32])
    for offset in (0xDC0000, 0xDCE000):
        magic, app, version, size, stride, flags, reserved, crc = struct.unpack_from(">8sHH5I", nor, offset)
        payload = nor[offset + 32 : offset + size]
        assert magic == b"ID52RES\0" and zlib.crc32(payload) == crc
        print(app, version, len(payload), stride, hex(crc))
    analyze_flash(files["DATAFLSH"])
    eeprom, reference = files["EEPROM"], (base / "eeprom.bin").read_bytes()
    compare(
        eeprom,
        reference,
        [0, 0xC936, 0xDD22, 0xE500, 0x10404, 0x11880, 0x300C8, 0x34524, 0x3AF40, 0x3C1B2, len(eeprom)],
    )
    real, stock = map(analyze_eeprom, (eeprom, reference))
    print(
        "same slot, multiset overlap",
        sum(a == b for a, b in zip(real, stock)),
        sum((Counter(real) & Counter(stock)).values()),
    )


if __name__ == "__main__":
    main()
