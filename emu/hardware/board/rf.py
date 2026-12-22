"""Synthetic RF environment driven by Sub-CPU frames or direct PLL writes."""

from __future__ import annotations

import struct
from dataclasses import asdict, dataclass

from emu.hardware.board.pll_id50 import Id50Pll
from emu.hardware.onchip.gpio import PORTC

# Official ID-52A/ID-52E Service Manual (MAIN 9-4 & LOGIC 9-7):
# Both PLL synthesizers — IC206 (Band A, TI LMX2571) and IC205 (Band B, TI LMX2571) —
# are driven by the Sub-CPU (IC2: STM32L051R8H6) via PLLCK/PLLDATA/APLLSTB/BPLLSTB.
# The Main CPU (IC1: RX71M) sends target RF frequencies and PLL power/mute states to IC2
# over the PORT6/PORTG bit-bang serial protocol into IC2's TX register table:
#   offset  8..11 (>I): Band A RF frequency in Hz
#   offset 12..15 (>I): Band B RF frequency in Hz
#   offset 20     (B) : Band A PLL control (0x00 = active, 0x02 = powered down)
#   offset 21     (B) : Band B PLL control (0x00 = active, 0x02 = powered down)
SCAN_INTERVAL = 50
# Keep the panel stable across PLL writes. The receiver's noise output must
# settle within a Memory Scope dwell, independently of the panel indicator.
ACTIVITY_HOLD_TICKS = 60
SQUELCH_TICKS = 5
SUBCPU_PLL_OFFSET = 8
SUBCPU_PLL_LENGTH = 14
_BAND_FREQ_OFF = (0, 4)
_BAND_CTRL_OFF = (12, 13)


@dataclass(frozen=True)
class Signal:
    frequency_hz: int
    bandwidth_hz: int
    strength: int
    enabled: bool = True

    def __post_init__(self):
        for value in (self.frequency_hz, self.bandwidth_hz):
            if type(value) is not int or not 1 <= value <= 0xFFFFFFFF:
                raise ValueError("频率和带宽须为正整数 Hz（最多 4294967295）")
        if type(self.strength) is not int or not 0 <= self.strength <= 100 or type(self.enabled) is not bool:
            raise ValueError("强度须为 0–100 的整数，enabled 须为布尔值")


def _adc_floor(hz: int) -> int:
    """Calibrated S12AD0 AN006/AN007 1-segment floor on ID-52 (full 8-seg = floor + 84)."""
    if hz < 137_000_000:
        mhz = max(108.0, hz / 1_000_000)
        return round(266 - (mhz - 118.0))
    if 175_000_000 <= hz < 400_000_000:
        return 218
    return 241


class RadioEnvironment:
    def __init__(self):
        self.signals = []
        self.tuned = [0, 0]
        self.steps = [0, 0]
        self.changed = [0, 0]
        self.supported = False
        self._subcpu = None
        self.pll = None

    def connect(self, session):
        self._ticks = lambda: session.ticks
        self.steps = [0, 0]
        self.changed = [0, 0]
        self.adc = session.adc
        self.gpio = session.gpio
        self.tuned = [0, 0]
        subcpu = getattr(session, "subcpu", None)
        direct = session.model.name == "ID-50"
        self.supported = direct or (session.model.name in ("ID-52", "ID-52 PLUS") and subcpu is not None)
        if direct:
            if self.pll is None or self.pll.gpio is not self.gpio:
                self.pll = Id50Pll(self.gpio, self._tune)
            else:
                self.pll.reset()
        elif self.supported and subcpu is not None and self._subcpu is not subcpu:
            subcpu.watch_tx_range(SUBCPU_PLL_OFFSET, SUBCPU_PLL_LENGTH, self._on_pll_regs)
            self._subcpu = subcpu
        self.refresh()

    def _on_pll_regs(self, regs: bytes) -> None:
        for band in range(2):
            if regs[_BAND_CTRL_OFF[band]] == 2:
                hz = 0
            else:
                hz = struct.unpack_from(">I", regs, _BAND_FREQ_OFF[band])[0]
            self._tune(band, hz)

    def _tune(self, band, hz):
        if self.tuned[band] != hz:
            now = self._ticks()
            interval = now - self.changed[band]
            if hz and self.tuned[band] and 0 < interval <= SCAN_INTERVAL:
                self.steps[band] = min(3, self.steps[band] + 1)
            else:
                self.steps[band] = 0
            self.changed[band] = now
            self.tuned[band] = hz
            if self.signals:
                self.sample(band)

    def _strength_at(self, hz: int) -> int:
        if not hz:
            return 0
        return max((s.strength for s in self.signals
                    if s.enabled and 2 * abs(hz - s.frequency_hz) <= s.bandwidth_hz), default=0)

    def configure(self, rows):
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("signals 须为信号列表")
        if rows and not self.supported:
            raise ValueError("当前机型不支持 PLL 射频仿真")
        try:
            self.signals = [Signal(**row) for row in rows]
        except TypeError as exc:
            raise ValueError("信号字段无效") from exc
        self.refresh()

    def activity(self, band):
        if not self.tuned[band]:
            return "off"
        if self._ticks() - self.changed[band] < ACTIVITY_HOLD_TICKS:
            return "scanning" if self.steps[band] >= 3 else "tuning"
        return "receiving" if self.gpio.read_pin(PORTC, band) == 0 else "monitoring"

    def state(self):
        return dict(
            activity=[self.activity(i) for i in range(2)],
            supported=self.supported,
            source="RX64M · LMX2571" if self.pll else "Sub-CPU · LMX2571" if self.supported else None,
            tuned_hz=self.tuned.copy(),
            signals=[asdict(signal) for signal in self.signals],
        )

    def tick(self, now):
        for band, deadline in enumerate(self.pending):
            if deadline is not None and now >= deadline:
                self.pending[band] = None
                self.gpio.set_external_input(PORTC, band, 0)

    def refresh(self):
        self.pending = [None, None]
        for band in range(2):
            if self.supported and self.signals:
                self.sample(band)
            else:
                self.adc.overrides.pop((0, 6 + band), None)
                self.gpio.set_external_input(PORTC, band, None)

    def sample(self, band):
        hz = self.tuned[band]
        level = self._strength_at(hz)
        # ANOISE (PORTC.0) / BNOISE (PORTC.1): 0 = squelch open (S-meter + BUSY LED), 1 = closed.
        # J1.05 gates scope samples on ANOISE/BNOISE even during a single dwell.
        deadline = self.changed[band] + (0 if self.pll else SQUELCH_TICKS)
        ready = level and self._ticks() >= deadline
        self.pending[band] = deadline if level and not ready else None
        self.gpio.set_external_input(PORTC, band, 0 if ready else 1)
        if not level:
            self.adc.overrides[0, 6 + band] = 0
            return
        # Calibrated per-band against ID-52 scope (full 8/8 at floor+84) and S-meter (full at floor+87).
        floor = _adc_floor(hz)
        self.adc.overrides[0, 6 + band] = floor + (level - 1) * 87 // 99
