"""Synthetic RF environment driven by the ID-52E 1.27 RX parameter dispatcher."""

from dataclasses import asdict, dataclass

DISPATCH = 0xFFF009DF
SIGNATURE = bytes.fromhex("610613e369610713c37bec01610121030d ec01c31e3f6d09")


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


class RadioEnvironment:
    def __init__(self):
        self.signals = []
        self.tuned = [0, 0]
        self.supported = False

    def connect(self, session):
        self.adc = session.adc
        self.tuned = [0, 0]
        offset = DISPATCH - session.mem.ROM_BASE
        self.supported = (session.model.name == "ID-52" and
                          session.mem.code[offset:offset + len(SIGNATURE)] == SIGNATURE)
        if self.supported:
            session.hooks.register(DISPATCH, self.observe)
        self.refresh()

    def configure(self, rows):
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("signals 须为信号列表")
        if rows and not self.supported:
            raise ValueError("当前固件未识别到 ID-52E 1.27 接收分发点")
        try:
            self.signals = [Signal(**row) for row in rows]
        except TypeError as exc:
            raise ValueError("信号字段无效") from exc
        self.refresh()

    def state(self):
        return dict(supported=self.supported, tuned_hz=self.tuned.copy(),
                    signals=[asdict(signal) for signal in self.signals])

    def observe(self, cpu, mem):
        band = cpu.r[8]
        if self.supported and band in (0, 1) and self.tuned[band] != cpu.r[9]:
            self.tuned[band] = cpu.r[9]
            if self.signals:
                self.sample(band)
        return False

    def refresh(self):
        for band in range(2):
            if self.supported and self.signals:
                self.sample(band)
            else:
                self.adc.overrides.pop((0, 6 + band), None)

    def sample(self, band):
        hz = self.tuned[band]
        level = max((s.strength for s in self.signals
                     if s.enabled and hz and 2 * abs(hz - s.frequency_hz) <= s.bandwidth_hz), default=0)
        # Calibrated against ID-52E 1.27 VFO scope (AN006: 0 seg <= 237, 1 seg >= 241, 8 seg full >= 325).
        self.adc.overrides[0, 6 + band] = 241 + (level - 1) * 84 // 99 if level else 0
