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
        self._icu = None
        self._ticks: Callable[[], int] | None = None
        self._last_second = 0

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
        self._last_second = 0

    def advance(self, ticks_ms: int | None = None) -> None:
        if self._icu is not None:
            now = self._ticks() if ticks_ms is None else ticks_ms
            sec = self.seconds(now)
            if sec != self._last_second:
                self._last_second = sec
                self._icu.raise_irq(64)

    def install(
        self,
        hooks: HookManager,
        mem: MemoryBus,
        ticks: Callable[[], int],
        *,
        icu=None,
        install_hooks: bool = True,
    ) -> None:
        if icu is not None:
            self._icu = icu
            self._ticks = ticks
            self._last_second = self.seconds(ticks())
        else:
            # IRQ0 is latched until the firmware clears it in its RTC poll routine.
            def pending() -> int:
                return int(self.seconds(ticks()) != self.last_second)

            def acknowledge(value: int) -> None:
                if not value & 1:
                    self.last_second = self.seconds(ticks())

            mem.bind_register(0x00087040, 1, pending, acknowledge, name="rtc:ICU.IR[64]")

        if install_hooks:
            def refresh(cpu, bus):
                bus.write_bytes(self.CACHE, self.read(ticks()))
                hooks.ret(cpu, bus)

            def save(cpu, bus):
                self.write(bus.read_bytes(self.CACHE, 7), ticks())
                hooks.ret(cpu, bus)

            # Acknowledge the serial probe and report a healthy oscillator.
            for addr in (0xFFF062ED, 0xFFF06318):
                hooks.register(addr, lambda c, m: hooks.ret(c, m, 0))
            hooks.register(0xFFF0660A, refresh)
            hooks.register(0xFFF06685, save)
