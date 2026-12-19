"""Function-level hook dispatcher and CC-RX ABI helpers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from emu.core.memory import MemoryBus


class CpuProtocol(Protocol):
    r: list[int]
    pc: int
    steps: int


HookFn = Callable[[Any, MemoryBus], bool | None]


class HookManager:
    """Maps firmware instruction addresses to Python HLE handlers."""

    def __init__(self) -> None:
        self._hooks: dict[int, HookFn] = {}

    def register(self, addr: int, fn: HookFn) -> None:
        self._hooks[addr & 0xFFFFFFFF] = fn

    def unregister(self, addr: int) -> None:
        self._hooks.pop(addr & 0xFFFFFFFF, None)

    def dispatch(self, addr: int, cpu: CpuProtocol, mem: MemoryBus) -> bool:
        """Run hook if registered at ``addr``. Returns True if execution was handled."""
        fn = self._hooks.get(addr & 0xFFFFFFFF)
        if fn is None:
            return False
        handled = fn(cpu, mem)
        return True if handled is None else bool(handled)

    @staticmethod
    def get_arg(cpu: CpuProtocol, mem: MemoryBus, index: int) -> int:
        """Read CC-RX argument (0..3 in R1..R4, 4+ on stack above return address)."""
        if 0 <= index < 4:
            return cpu.r[index + 1]
        return mem.read_u32(cpu.r[0] + 4 + (index - 4) * 4)

    @staticmethod
    def ret(cpu: CpuProtocol, mem: MemoryBus, retval: int | None = None) -> None:
        """Simulate RTS from a hooked function, optionally setting R1."""
        if retval is not None:
            cpu.r[1] = retval & 0xFFFFFFFF
        cpu.pc = mem.read_u32(cpu.r[0])
        cpu.r[0] = (cpu.r[0] + 4) & 0xFFFFFFFF
