"""Tick-driven calendar for the ID-52 UI emulator."""

from collections.abc import Callable
from datetime import datetime, timedelta

from .hooks import HookManager
from .memory import MemoryBus


class CalendarClock:
    CACHE = 0x4F1DA

    def __init__(self, start: datetime) -> None:
        self.start = start.replace(microsecond=0)
        self.epoch_ms = 0
        self.last_second = 0

    def seconds(self, ticks: int) -> int:
        return (ticks - self.epoch_ms) // 1000

    def read(self, ticks: int) -> bytes:
        now = self.start + timedelta(seconds=self.seconds(ticks))
        return bytes.fromhex(now.strftime("%y%m%d0%w%H%M%S"))

    def write(self, data: bytes, ticks: int) -> None:
        try:
            year, month, day, _, hour, minute, second = (int(f"{b:02x}") for b in data)
            value = datetime(2000 + year, month, day, hour, minute, second)
        except ValueError:
            return
        self.start = value
        self.epoch_ms = ticks
        self.last_second = 0

    def install(self, hooks: HookManager, mem: MemoryBus, ticks: Callable[[], int]) -> None:
        # IRQ0 is latched until the firmware clears it in its RTC poll routine.
        def pending(addr, size):
            return int(self.seconds(ticks()) != self.last_second)

        def acknowledge(addr, size, value):
            if not value & 1:
                self.last_second = self.seconds(ticks())

        def refresh(cpu, bus):
            bus.write_bytes(self.CACHE, self.read(ticks()))
            hooks.ret(cpu, bus)

        def save(cpu, bus):
            self.write(bus.read_bytes(self.CACHE, 7), ticks())
            hooks.ret(cpu, bus)

        # Acknowledge the serial probe and report a healthy oscillator.
        for addr in (0xFFF062ED, 0xFFF06318):
            hooks.register(addr, lambda c, m: hooks.ret(c, m, 0))
        mem.mmio_reads[0x87040] = pending
        mem.mmio_writes[0x87040] = acknowledge
        hooks.register(0xFFF0660A, refresh)
        hooks.register(0xFFF06685, save)
