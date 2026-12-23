"""An original NROM controller test. D-pad flies a small ship across a star field."""


def demo_rom():
    prg = bytearray(16384)
    reset = bytearray()

    def store(addr, value):
        reset.extend((0xA9, value, 0x8D, addr & 255, addr >> 8))

    for page in (0, 16):
        store(0x2006, 63)
        store(0x2006, page)
        for color in (15, 17, 33, 48) if not page else (15, 40, 38, 48):
            store(0x2007, color)
    # Transfer four pages of background tiles and attributes from $8200.
    from random import Random

    rng = Random(52)
    prg[512:1472] = bytes(rng.choice((0,) * 7 + (2, 3, 4)) for _ in range(960))
    prg[512] = 2
    store(0x2006, 32)
    store(0x2006, 0)
    for page in range(0x82, 0x86):
        reset.extend((0xA2, 0, 0xBD, 0, page, 0x8D, 7, 32, 0xE8, 0xD0, 0xF7))
    # Hide all sprites, then enable sprite zero.
    reset.extend(bytes.fromhex("a2 00 a9 ff 8d 04 20 e8 d0 fa"))
    for value in (112, 1, 0, 124):
        store(0x2004, value)
    store(0x2001, 30)
    store(0x2000, 128)
    reset.extend((0x4C, len(reset), 0x80))
    prg[: len(reset)] = reset
    nmi = bytearray.fromhex("a9 01 8d 16 40 a9 00 8d 16 40 a2 08 ad 16 40 4a 66 00 ca d0 f7")
    # Read and write OAM Y/X through $2003/$2004.
    for btn, offset, change in ((16, 0, "38 e9 04"), (32, 0, "18 69 04"), (64, 3, "38 e9 04"), (128, 3, "18 69 04")):
        nmi.extend((0xA5, 0, 0x29, btn, 0xF0, 14, 0xA9, offset, 0x8D, 3, 32, 0xAD, 4, 32))
        nmi.extend(bytes.fromhex(change + " 8d 04 20"))
    nmi.append(0x40)
    prg[256 : 256 + len(nmi)] = nmi
    prg[-6:] = bytes.fromhex("00 81 00 80 00 80")
    chr_rom = bytearray(8192)
    chr_rom[32] = 128
    chr_rom[48 + 8 + 3] = 8
    chr_rom[64 + 5] = 32
    chr_rom[16:32] = bytes.fromhex("18 18 3c 3c 7e ff 24 24 18 18 24 24 42 81 18 00")
    return b"NES\x1a\x01\x01" + bytes(10) + prg + chr_rom
