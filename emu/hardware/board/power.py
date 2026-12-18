"""Battery pack and external DC supply, independent of the sampling transport."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from emu.hardware.onchip.adc import S12AdController
from emu.hardware.onchip.gpio import PORT4, GpioController

POWER_PRESETS = {
    "external": (12000, 0, 16000),
    "lithium": (7400, 0, 8400),
    "dry": (7500, 0, 9000),
}


class PowerSupply:
    def __init__(self, drive: Callable[[PowerSupply, bool], None]) -> None:
        self._drive = drive
        self.battery_type = "lithium"
        self.battery_mv = POWER_PRESETS["lithium"][0]
        self.external_mv = POWER_PRESETS["external"][0]
        self.external_connected = True

    @property
    def power_source(self) -> str:
        return "external" if self.external_connected else self.battery_type

    @property
    def power_mv(self) -> int:
        return self.external_mv if self.external_connected else self.battery_mv

    def power_state(self) -> dict:
        return dict(battery_type=self.battery_type, battery_mv=self.battery_mv,
                    external_connected=self.external_connected, external_mv=self.external_mv)

    def set_power(self, source=None, mv=None, *, battery_type=None, battery_mv=None,
                  external_connected=None, external_mv=None, notify=True) -> None:
        if source is not None:
            if not isinstance(source, str) or source not in POWER_PRESETS:
                raise ValueError("未知电源类型")
            external_connected = source == "external"
            if external_connected:
                external_mv = mv
            else:
                battery_type, battery_mv = source, mv
        kind = self.battery_type if battery_type is None else battery_type
        if kind not in ("lithium", "dry"):
            raise ValueError("未知电池类型")
        if battery_mv is None:
            battery_mv = self.battery_mv if kind == self.battery_type else POWER_PRESETS[kind][0]
        if external_mv is None:
            external_mv = self.external_mv
        if external_connected is None:
            external_connected = self.external_connected
        if type(external_connected) is not bool:
            raise ValueError("外接状态无效")
        for name, value in ((kind, battery_mv), ("external", external_mv)):
            _, low, high = POWER_PRESETS[name]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"电压范围为 {low}–{high} mV")
        self.battery_type, self.battery_mv = kind, battery_mv
        self.external_connected, self.external_mv = external_connected, external_mv
        self._drive(self, notify)

    def samples(self) -> tuple[int, int, int]:
        # Decivolt conversions: ID-52 1.27 FFEC883F/FFEC8865, ID-50 J1.05 FFE64454/FFE6447A.
        # DC-IN drops two low bits before conversion.
        dc = 4 * round(self.external_mv * 0x43BC / (10 * 0x2010C)) if self.external_connected else 0
        battery = round(self.battery_mv * 0x8BDD0 / (10 * 0x7DAF0))
        sense = round(self.battery_mv * 0x8BDD0 / (10 * 0x78D98)) if self.battery_type == "lithium" else 0
        return dc, sense, battery


@dataclass(frozen=True)
class AdcPowerInputs:
    unit: int
    dc: int
    sense: int
    battery: int

    def connect(self, adc: S12AdController, gpio: GpioController) -> PowerSupply:
        def drive(power: PowerSupply, notify: bool) -> None:
            gpio.set_external_input(PORT4, 0, int(power.battery_type == "dry"))
            for channel, sample in zip((self.dc, self.sense, self.battery), power.samples()):
                adc.set_channel(self.unit, channel, sample)

        return PowerSupply(drive)
