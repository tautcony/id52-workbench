"""Read-only ID-52 dump statistics. Never print private record contents."""

import hashlib
import re
import struct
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
    slots_fm = records(data, 0xE500, 0x10C10, 20)
    fm = [slot for slot in slots_fm if slot != b"\xff" * 20]
    print("FM occupied span", len(fm), "all-FF slots", len(slots_fm) - len(fm))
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
    slots = struct.unpack_from(">2500H", data, 0x3AF40)
    groups = struct.unpack_from(">50H", data, 0x3C2C8)
    print("index FF slots, group FF slots", slots.count(65535), groups.count(65535))
    indices = [i for i in slots if i != 65535]
    print(
        "callsign templates, empty names",
        records(data, 0x3488C, 0x351EC, 8).count(b"CALLSIGN"),
        records(data, 0x351EC, 0x364AC, 16).count(b" " * 16),
    )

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


def blank_blocks(name, image, start, end, size):
    blocks = records(image, start, end, size)
    mask = bytes(block.count(255) == size for block in blocks)
    for run in re.finditer(b"\x01+", mask):
        print(name, "whole blocks", hex(start + size * run.start()), hex(start + size * run.end()), size * len(run[0]))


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
    code = (base / "127/component1.bin").read_bytes()
    resources = (base / "127/component4.bin").read_bytes()
    compare(hi, lo, [0, 0x1FD800, 0x1FE000, len(hi)])
    compare(hi, code, [0, 0x30, 0x430, 0x18FDCC, 0x1FD800, 0x1FE000, 0x1FFB00, len(hi)])
    compare(
        nor,
        resources,
        [
            0,
            0x3CD8,
            0x1FFF0,
            0x20000,
            0x34059C,
            0xCCD293,
            0xCCD5C4,
            0xD3676C,
            0xD3808C,
            0xEFFFF0,
            0xF00000,
            0xF8A5AE,
            0xF9FFF0,
            0xFA0000,
            0xFBFFF0,
            0xFC0000,
            0xFEBC00,
            0xFFFFF0,
            len(nor),
        ],
    )
    for name, image in (
        ("component1", code),
        ("CODE_HI", hi),
        ("component4", resources),
        ("NOR_P0", nor),
        ("component3", (base / "127/component3.bin").read_bytes()),
    ):
        for gap in re.finditer(b"\xff{4096,}", image):
            print(name, "FF", hex(gap.start()), hex(gap.end()), len(gap[0]))
    for name, image in (("component1", code), ("CODE_HI", hi)):
        blank_blocks(name, image, 0, 0x1F0000, 0x8000)
        blank_blocks(name, image, 0x1F0000, 0x200000, 0x2000)
    for name, image in (("component4", resources), ("NOR_P0", nor)):
        blank_blocks(name, image, 0x20000, 0xF00000, 0x20000)
    print("main vectors", Counter(struct.unpack_from(">256I", code, 0x30)).most_common(1))
    assert code[0x53CF5:0x53D05] == nor[-16:]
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
    analyze_flash(files["DATAFLSH"])
    eeprom, reference = files["EEPROM"], (base / "eeprom.bin").read_bytes()
    compare(
        eeprom,
        reference,
        [
            0,
            0xC936,
            0xDD22,
            0xDDEE,
            0xDE00,
            0xDFA4,
            0xDFC0,
            0xE070,
            0xE208,
            0xE240,
            0xE4FC,
            0xE500,
            0x10404,
            0x10C10,
            0x10C4F,
            0x11677,
            0x11817,
            0x1184B,
            0x11880,
            0x300C8,
            0x34524,
            0x34844,
            0x3488C,
            0x351EC,
            0x364AC,
            0x38522,
            0x3854A,
            0x385C0,
            0x3AD98,
            0x3AF40,
            0x3C2C8,
            0x3C32C,
            0x3E4B3,
            0x3E4C0,
            0x3E9A6,
            0x3EA40,
            0x3F940,
            0x3FA00,
            0x3FA80,
            0x3FDFC,
            0x3FE80,
            0x3FF00,
            0x3FF20,
            len(eeprom),
        ],
    )
    real, stock = map(analyze_eeprom, (eeprom, reference))
    print(
        "same slot, multiset overlap",
        sum(a == b for a, b in zip(real, stock)),
        sum((Counter(real) & Counter(stock)).values()),
    )


if __name__ == "__main__":
    main()
