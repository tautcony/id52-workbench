"""RX extended operations shared by the 06 and FC encodings."""

EXT_ALU = {
    0x00: "SBB", 0x02: "ADC", 0x04: "MAX", 0x05: "MIN",
    0x06: "EMUL", 0x07: "EMULU", 0x08: "DIV", 0x09: "DIVU",
    0x0C: "TST", 0x0D: "XOR", 0x10: "XCHG", 0x11: "ITOF", 0x15: "UTOF",
}
