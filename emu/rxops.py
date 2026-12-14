"""RX extended operations shared by the 06 and FC encodings."""

EXT_ALU = {
    0x00: "SBB", 0x02: "ADC", 0x04: "MAX", 0x05: "MIN",
    0x06: "EMUL", 0x07: "EMULU", 0x08: "DIV", 0x09: "DIVU",
    0x0C: "TST", 0x0D: "XOR", 0x10: "XCHG", 0x11: "ITOF", 0x15: "UTOF",
}


def mov_imm_destination(operand: int, size: int) -> tuple[int, int]:
    """Decode d:Rd[2:0]:disp[3:0] and return the byte displacement."""
    disp = ((operand & 0x80) >> 3) | (operand & 15)
    return (operand >> 4) & 7, disp << size
