"""Shared RX71M fetch-order byte emitter and branch helpers for App Hub modules."""

from __future__ import annotations

from struct import pack, pack_into

BASE = 0xFFE00000


def mov(reg: int, value: int) -> bytes:
    """Encode `MOV.L #imm32, R<reg>`."""
    return bytes((0xFB, reg * 16 + 2)) + pack("<I", value)


def branch(pc: int, target: int, opcode: int = 4) -> bytes:
    """Encode 24-bit PC-relative `BRA.A` (opcode=4) or `BSR.A` (opcode=5)."""
    return bytes([opcode]) + (target - pc).to_bytes(3, "little", signed=True)


def near(pc: int, target: int) -> bytes:
    """Encode 16-bit PC-relative `BSR.W` (opcode=0x39)."""
    return b"\x39" + pack("<h", target - pc)


class Code:
    """Emit RX fetch-order bytes at component1 offsets, resolving local BRA.B labels."""

    def __init__(self, image: bytearray, pc: int) -> None:
        self.image = image
        self.pc = pc
        self.labels: dict[str, int] = {}
        self.fixups: list[tuple[int, str]] = []

    def emit(self, *parts: str | bytes | bytearray) -> None:
        for part in parts:
            data = bytes.fromhex(part) if isinstance(part, str) else part
            self.image[self.pc : self.pc + len(data)] = data
            self.pc += len(data)

    def label(self, name: str) -> None:
        self.labels[name] = self.pc

    def jump(self, opcode: int, label: str) -> None:
        self.fixups.append((self.pc, label))
        self.emit(bytes([opcode, 0]))

    def call(self, target: int) -> None:
        self.emit(branch(self.pc, target, 5))

    def hook(self, pc: int) -> None:
        self.image[pc : pc + 6] = branch(pc, self.pc) + b"\x03\x03"

    def startup(self, profile, next_pc: int | None, *clear_state: str | bytes | bytearray) -> None:
        self.hook(profile.ss_startup)
        # MOV.L #imm,R1 leaves R14 live for the following MOV.B R6,[R14].
        preserve = profile.ss_startup_op == b"\xfb\x12"
        if preserve:
            self.emit("6eef")
        self.emit(*clear_state)
        if preserve:
            self.emit("6fef")
        if next_pc is None:
            self.emit(profile.ss_startup_op + pack("<I", profile.ss_startup_ram))
            next_pc = profile.ss_startup + 6
        self.emit(branch(self.pc, next_pc))

    def finish(self) -> None:
        for pc, label in self.fixups:
            self.image[pc + 1] = pack("b", self.labels[label] - pc)[0]


class RxCode(Code):
    """RXv1/v2 emitter extending `Code` with 16-bit relative branch support."""

    def __init__(self, image: bytearray, pc: int) -> None:
        super().__init__(image, pc)
        self.wfixups: list[tuple[int, str]] = []

    def jw(self, cond: str, label: str) -> None:
        """Emit 3-byte 16-bit PC-relative branch (BEQ.W=0x3A, BNE.W=0x3B, BRA.W=0x38)."""
        op = {"beq": 0x3A, "bne": 0x3B, "bra": 0x38}[cond]
        self.wfixups.append((self.pc, label))
        self.emit(bytes([op, 0, 0]))

    def finish(self) -> None:
        super().finish()
        for pc, label in self.wfixups:
            disp = self.labels[label] - pc
            pack_into("<h", self.image, pc + 1, disp)
