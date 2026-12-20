"""External SP/MIC jack (J301/J302) detection, MIC_PTT, and audio routing model.

Hardware grounding (Icom ID-52 Service Manual pp. 48, 50–51 & ID-50 Service Manual pp. 48, 56):
- J301 (HSJ4456-010320, 3.5 mm SP jack): mechanical normally-closed switch
  physically disconnects the internal speaker SP1 (SP+) when a plug is inserted
  and couples the external speaker/earphone plus EARANT (FM broadcast antenna).
- J302 (HSJ1102-018540, 2.5 mm MIC jack): routes EXTMIC (tip), OPT (ring, 3VS
  via R1005 470 ohm), and MICGND (sleeve).  Pulling EXTMIC low through an
  external speaker-mic PTT resistor turns on Q20 (2SA1832) and drives MIC_PTT
  HIGH (3.0 V active / 0 V idle).
- MIC_PTT signal destination:
  - ID-52 / ID-52 PLUS: Sub-CPU IC2 (STM32L051R8H6) pin C5 (PB5) -> status
    payload[51].bit1 (active HIGH; firmware sets 0x47665.bit6 and clears IC37
    INTMIC so audio routes from EXTMIC via MICSW).
  - ID-50: Main CPU PORTB.4 (PB4, active HIGH, idle pulled LOW).
- Audio switch telemetry (ID-52 IC37/IC38 SN74HC595BRWN 16-bit shift register):
  reads live firmware-driven INTMIC, MICSW, BTMICSW, MGAIN1..3, CODEC_RESET,
  and I2S_SEL bits from KeypadMatrix.
"""

from __future__ import annotations

from typing import Any

from emu.hardware.onchip.gpio import PORTB, GpioController

PIN_ID50_MIC_PTT = 4  # PORTB.4 (active HIGH)

ACCESSORY_PRESETS: dict[str, tuple[bool, bool]] = {
    "none": (False, False),
    "earphone": (True, False),
    "speaker_mic": (True, True),
    "mic_only": (False, True),
}


class SpMicJack:
    """Models the 3.5 mm SP (J301) and 2.5 mm MIC (J302) accessory jacks."""

    def __init__(self) -> None:
        self.sp_plugged: bool = False
        self.mic_plugged: bool = False
        self.mic_ptt: bool = False
        self._gpio: GpioController | None = None
        self._subcpu: Any = None
        self._keypad: Any = None

    def install(
        self,
        gpio: GpioController,
        *,
        subcpu: Any = None,
        keypad: Any = None,
    ) -> None:
        """Bind jack state to board GPIO, Sub-CPU (ID-52), and keypad."""
        self._gpio = gpio
        self._subcpu = subcpu
        self._keypad = keypad
        self._sync_hardware(notify=False)

    @property
    def preset(self) -> str:
        for name, pair in ACCESSORY_PRESETS.items():
            if (self.sp_plugged, self.mic_plugged) == pair:
                return name
        return "custom"

    @property
    def internal_speaker_muted(self) -> bool:
        """J301 mechanical switch opens SP+ whenever a 3.5 mm plug is inserted."""
        return self.sp_plugged

    @property
    def speaker_route(self) -> str:
        return "external" if self.sp_plugged else "internal"

    @property
    def earphone_antenna(self) -> bool:
        """3.5 mm plug couples EARANT for WFM broadcast reception."""
        return self.sp_plugged

    def audio_switches(self) -> dict[str, Any] | None:
        """Decode live firmware-latched IC37/IC38 audio switches when available."""
        if self._keypad is not None and hasattr(self._keypad, "audio_switches"):
            return self._keypad.audio_switches()
        return None

    @property
    def mic_route(self) -> str:
        """Active microphone path from firmware switches (ID-52) or jack state."""
        switches = self.audio_switches()
        if switches is not None:
            if switches["btmicsw"]:
                return "bluetooth"
            if switches["micsw"]:
                return "internal" if switches["intmic"] else "external"
            return "none"
        if self.mic_ptt or (self._keypad is not None and "MIC_PTT" in self._keypad.pressed_keys):
            return "external"
        return "external" if self.mic_plugged else "internal"

    def set_state(
        self,
        *,
        preset: str | None = None,
        sp_plugged: bool | None = None,
        mic_plugged: bool | None = None,
        mic_ptt: bool | None = None,
        notify: bool = True,
    ) -> dict[str, Any]:
        """Update plug states and external MIC_PTT, then drive board inputs."""
        new_sp = self.sp_plugged
        new_mic = self.mic_plugged
        new_ptt = self.mic_ptt

        if preset is not None:
            key = str(preset).strip().lower()
            if key not in ACCESSORY_PRESETS:
                allowed = ", ".join(ACCESSORY_PRESETS)
                raise ValueError(f"未知外接附件预设：{preset!r}（可选：{allowed}）")
            new_sp, new_mic = ACCESSORY_PRESETS[key]
            if not new_mic and mic_ptt is None:
                new_ptt = False

        if sp_plugged is not None:
            if not isinstance(sp_plugged, bool):
                raise ValueError("sp_plugged 必须为布尔值")
            new_sp = sp_plugged

        if mic_plugged is not None:
            if not isinstance(mic_plugged, bool):
                raise ValueError("mic_plugged 必须为布尔值")
            new_mic = mic_plugged
            if not new_mic and mic_ptt is None:
                new_ptt = False

        if mic_ptt is not None:
            if not isinstance(mic_ptt, bool):
                raise ValueError("mic_ptt 必须为布尔值")
            if mic_ptt:
                if mic_plugged is False:
                    raise ValueError("未插入外接麦克风（mic_plugged=false）时无法触发 MIC_PTT")
                new_mic = True
            new_ptt = mic_ptt

        if not new_mic and new_ptt:
            raise ValueError("未插入外接麦克风（mic_plugged=false）时无法触发 MIC_PTT")

        ptt_changed = new_ptt != self.mic_ptt
        self.sp_plugged = new_sp
        self.mic_plugged = new_mic
        self.mic_ptt = new_ptt
        self._sync_hardware(notify=notify and ptt_changed)
        return self.diagnostics()

    def configure(self, **kwargs: Any) -> dict[str, Any]:
        """Host control entry point for monitor/action payloads."""
        return self.set_state(**kwargs)

    def _sync_hardware(self, *, notify: bool) -> None:
        if self._keypad is not None and hasattr(self._keypad, "set_external_mic_ptt"):
            self._keypad.set_external_mic_ptt(self.mic_ptt)
        elif self._subcpu is not None:
            self._subcpu.mic_ptt_pressed = self.mic_ptt
        elif self._gpio is not None:
            self._gpio.set_external_input(PORTB, PIN_ID50_MIC_PTT, 1 if self.mic_ptt else 0)

        if notify and self._subcpu is not None:
            self._subcpu.queue_status_frame()

    def diagnostics(self) -> dict[str, Any]:
        switches = self.audio_switches()
        effective_mic_ptt = self.mic_ptt or (
            self._keypad is not None and "MIC_PTT" in self._keypad.pressed_keys
        )
        return {
            "preset": self.preset,
            "sp_plugged": self.sp_plugged,
            "mic_plugged": self.mic_plugged,
            "mic_ptt": effective_mic_ptt,
            "speaker_route": self.speaker_route,
            "internal_speaker_muted": self.internal_speaker_muted,
            "earphone_antenna": self.earphone_antenna,
            "mic_route": self.mic_route,
            "ic37_ic38": switches,
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "sp_plugged": bool(self.sp_plugged),
            "mic_plugged": bool(self.mic_plugged),
            "mic_ptt": bool(self.mic_ptt),
        }

    def restore(self, data: dict[str, Any]) -> None:
        self.sp_plugged = bool(data.get("sp_plugged", False))
        self.mic_plugged = bool(data.get("mic_plugged", False))
        self.mic_ptt = bool(data.get("mic_ptt", False)) and self.mic_plugged
        self._sync_hardware(notify=False)
