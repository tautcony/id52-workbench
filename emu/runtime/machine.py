"""Board assembly, virtual time and emulator session control."""

from __future__ import annotations

import io
import sys
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from emu.core import nor
from emu.core.cpu import RxCpu, RxTrap
from emu.core.hooks import HookManager
from emu.core.memory import MemoryBus, MemoryErrorTrap
from emu.core.storage import PARTS, Mounts
from emu.hardware.board.accessory import SpMicJack
from emu.hardware.board.audio import AUDIO_CHANNELS, AudioSink
from emu.hardware.board.bluetooth import SUBCPU_BT_CTRL_OFFSET, BluetoothSerial
from emu.hardware.board.codec import Tlv320Aic3105
from emu.hardware.board.eeprom import Eeprom24xxDevice
from emu.hardware.board.gps import GpsSerial
from emu.hardware.board.keypad import ALL_KEY_NAMES
from emu.hardware.board.power import POWER_PRESETS
from emu.hardware.board.rf import RadioEnvironment
from emu.hardware.board.rtc import CalendarClock
from emu.hardware.board.spiflash import ScifaSpiFlash
from emu.hardware.board.subcpu import SubCpuDevice
from emu.hardware.onchip.adc import S12AdController
from emu.hardware.onchip.gpio import PORT3, PORTF, PORTG, GpioController
from emu.hardware.onchip.icu import Icu
from emu.hardware.onchip.sdhi import SdCard, SdhiController
from emu.hardware.onchip.system import SystemController
from emu.hardware.onchip.timers import STEPS_PER_MS, TimerUnit
from emu.hardware.onchip.usb import UsbController
from emu.runtime.display_text import DisplayText
from emu.runtime.models import BoardModel, resolve_model
from emu.utils.firmware import image_diagnostics
from emu.utils.icf import EEPROM_SIZE

from . import monitor

FB_WIDTH = 320
FB_HEIGHT = 280
FB_STRIDE = 0x280
FB_SIZE = FB_STRIDE * FB_HEIGHT
_PORTG_BACKLIGHT_MASK = 1 << 7
_PORTF_BLED_MASK = 1 << 5
_BLACK_FRAME = bytes(FB_SIZE)

BOOT_STEPS = 60_000
STEPS_PER_TICK = STEPS_PER_MS  # 1 ms of emulated time: tick 中断 + 这段时间的指令
MAX_TICK_BATCH = 600  # 单次请求最多推进 600 ms（约 9M 条指令）
MAX_STEPS_BATCH = 5_000_000

STALL_TICKS = 3000  # 连续 3 秒 PC 困在同一小窗口即判定执行停滞并告警
STALL_PC_SPAN = 64


def _log(message: str) -> None:
    print(f"[id52-emu] {message}", file=sys.stderr, flush=True)


KEY_PRESS_TICKS = 70
KEY_RELEASE_TICKS = 120
ENCODER_SETTLE_TICKS = 45

ENCODER_INDEX: dict[str, int] = {
    "DIAL": 0,
    "VOL": 1,
}

def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


class EmuMachine:
    """Board devices, firmware execution and virtual time."""

    def __init__(
        self,
        rom: bytes,
        ext_flash: bytes,
        *,
        eeprom: bytes,
        dsp_rom: bytes | None,
        diagnostics: bool,
        sd_image: bytearray | None,
        nor_path: Path | None,
        mounts: Mounts | None,
        model: str | BoardModel,
        boot_steps: int,
    ) -> None:
        self.lock = threading.RLock()
        self.model = resolve_model(model)
        self.rom = rom
        self.ext_flash = ext_flash
        self.nor_path = nor_path
        self.dsp_rom: bytes = b"" if dsp_rom is None else bytes(dsp_rom)
        # Card images are modified in place by firmware writes; None = no card.
        self.sd_image = sd_image
        self.diagnostics = diagnostics
        self.firmware_warning: str | None = None
        self._eeprom_path: Path | None = None
        self._sd_path: Path | None = None
        if len(eeprom) > EEPROM_SIZE:
            raise ValueError("EEPROM exceeds 256 KiB")
        self.eeprom = bytearray(eeprom.ljust(EEPROM_SIZE, b"\xff"))
        self.mounts = mounts or Mounts()
        if ext_flash and not self.model.has_parallel_nor:
            raise ValueError(f"{self.model.name} 无并行 Flash")
        for key in self.mounts.inputs.keys() | self.mounts.outputs.keys() | self.mounts.overrides.keys():
            if not self.model.supports_image(key):
                raise ValueError(f"{self.model.name} 无 {key} 设备")
        self.chips = self.mounts.flash_chips(rom, ext_flash, self.dsp_rom)
        if "rx-code" in self.mounts.inputs or "rx-code" in self.mounts.outputs:
            self.rom = bytes(self.chips["rx-code"].data)
        if "parallel" in self.mounts.inputs or "parallel" in self.mounts.outputs:
            self.ext_flash = bytes(self.chips["parallel"].data)
        if "spi" in self.mounts.inputs or "spi" in self.mounts.outputs:
            self.dsp_rom = bytes(self.chips["spi"].data)
        if nor_path is not None and "parallel" in self.chips and nor_path.exists():
            with nor_path.open("r+b") as f:
                tail = f.read(nor.END - nor.START + 1)
            if len(tail) != nor.END - nor.START:
                raise ValueError(f"NOR 可写区必须为 256 KiB：{nor_path}")
            self.chips["parallel"].data[nor.START:nor.END] = tail
        split = {}
        for i, key in enumerate(("ic31", "ic32")):
            if key in self.mounts.inputs or key in self.mounts.outputs:
                split[key] = self.mounts.load(key)
                for offset in range(0, 0x20000, 64):
                    pos = offset * 2 + i * 64
                    self.eeprom[pos:pos+64] = split[key].data[offset:offset+64]
        self.ram_seeds = {k:self.mounts.load(k).data for k in self.mounts.inputs if PARTS[k].access=="RAM"}
        self.mounts.initialize({**self.chips, **split})
        self.seq = 0
        self.utc_epoch = datetime.now(timezone.utc)
        self.ticks = 0
        self.exec_wall_ms = 0.0
        self.status = "init"
        self._png: bytes | None = None
        self._png_key: tuple[int, bool] | None = None
        self._stall_anchor: int | None = None
        self._stall_lo = 0
        self._stall_hi = 0
        self._stall_ticks = 0
        self.rf = RadioEnvironment()
        self._reset(boot_steps=boot_steps)

    @property
    def eeprom_path(self) -> Path | None:
        return self._eeprom_path

    @eeprom_path.setter
    def eeprom_path(self, value: Path | None) -> None:
        self._eeprom_path = value
        if hasattr(self, "eeprom_dev"):
            self.eeprom_dev.eeprom_path = value

    @property
    def sd_path(self) -> Path | None:
        return self._sd_path

    @sd_path.setter
    def sd_path(self, value: Path | None) -> None:
        self._sd_path = value
        if hasattr(self, "sdhi") and self.sdhi.card is not None:
            self.sdhi.card.path = value

    @property
    def eeprom_writes(self) -> int:
        return self.eeprom_dev.writes

    @eeprom_writes.setter
    def eeprom_writes(self, value: int) -> None:
        self.eeprom_dev.writes = value

    def _request_reschedule(self) -> None:
        cpu = getattr(self, "cpu", None)
        if cpu is not None:
            cpu.request_reschedule()

    def _request_software_reset(self) -> None:
        self._software_reset_pending = True
        self._request_reschedule()

    def _reset(self, *, boot_steps: int = BOOT_STEPS) -> None:
        parallel = self.chips.get("parallel") if self.model.has_parallel_nor else None
        self.mem = MemoryBus(b"", b"" if parallel else self.ext_flash, diagnostics=self.diagnostics,
                             has_psram=self.model.has_psram)
        # Uninitialised SRAM at address zero must not alias an empty string
        # in ID-52 Voice TX. An explicit RAM image below takes precedence.
        if self.model.name == "ID-52":
            self.mem.ram_low[:4] = b"\xff" * 4
        self.mem.attach_flash(self.chips["rx-code"], self.chips["rx-data"])
        if parallel:
            self.mem.ext_flash = parallel.data
            self.mem.ext_flash_end = self.mem.EXT_FLASH_BASE + nor.END
            self.mem.nor = nor.ParallelNor(parallel.data)
            self.mem.nor.chip = parallel
            self.mem.nor.path = self.nor_path
        for key, buf in (("rx-ram", self.mem.ram_low), ("rx-high", self.mem.ram_high), ("sram", self.mem.ext_ram)):
            if key in self.ram_seeds:
                buf[:] = self.ram_seeds[key]
        self.mem.current_tick = self.ticks
        self.mem.diagnostic_context = self._diagnostic_context
        self.hooks = HookManager()

        self._software_reset_pending = False
        self.system = SystemController(
            install_spi_status=False, on_software_reset=self._request_software_reset
        )
        self.system.install(self.mem)
        self.icu = Icu(on_change=self._request_reschedule)
        self.icu.install(self.mem)
        self.timers = TimerUnit(
            self.icu,
            lambda: self.cpu.steps if hasattr(self, "cpu") else 0,
            on_deadline_changed=self._request_reschedule,
        )
        self.timers.install(self.mem)
        self.icu.before_ir_read = self.timers.sync_irqs
        self.icu._on_ier_enable = self.timers.check_deadline_after_route_change
        self.gpio = GpioController()
        self.gpio.install(self.mem)
        self.adc = S12AdController()
        self.adc.install(self.mem)
        self.model.install_inputs(self.gpio, self.adc)
        if self.model.has_parallel_nor:
            self.gpio.watch_pin(PORTG, 4, lambda _port, _pin, _old, level: setattr(self.mem, "nor_page", level))
        self.icu.install_gpio(self.gpio)
        self._install_deep_standby_wake()

        self.spiflash = ScifaSpiFlash()
        self.spiflash.chip = self.chips["spi"]
        self.spiflash.data = self.spiflash.chip.data
        self.spiflash.install(self.mem, self.gpio)
        dsp_size = self.model.component_sizes.get("spi", 0x40000)
        self.dsp = self.model.create_dsp(bytes(self.spiflash.data[:dsp_size]))
        self.dsp.install(self.mem, self.gpio, self.icu)
        # A receiver reports UTC independently of the radio's writable local RTC.
        self.utc_epoch += timedelta(milliseconds=self.ticks)
        if self.model.has_gps:
            self.gps = GpsSerial(time_source=lambda: self.utc_epoch + timedelta(milliseconds=self.ticks))
            self.gps.install(self.mem, self.icu)
        else:
            self.gps = None
        if self.model.has_bluetooth:
            self.bluetooth = BluetoothSerial()
            self.bluetooth.install(self.mem, self.icu)
        else:
            self.bluetooth = None
        previous_sd = getattr(self, "sdhi", None)
        sd_card = None if self.sd_image is None else SdCard(self.sd_image, path=self._sd_path)
        if sd_card is not None and previous_sd is not None and previous_sd.card is not None:
            sd_card.reads = previous_sd.card.reads
            sd_card.writes = previous_sd.card.writes
        self.sdhi = SdhiController(sd_card)
        self.sdhi.install(self.mem, self.icu)
        self.usb = UsbController()
        self.usb.install(self.mem, self.icu, self.gpio)

        previous_power = getattr(self, "power", None)
        if self.model.has_subcpu:
            sub_code = self.chips.get("sub-code")
            self.subcpu = SubCpuDevice(firmware=sub_code.data if sub_code else None)
            self.subcpu.install(self.gpio)
            if self.bluetooth is not None:
                self.subcpu.watch_tx_byte(SUBCPU_BT_CTRL_OFFSET, self.bluetooth.on_subcpu_ctrl)
        else:
            self.subcpu = None
        self.rf.connect(self)
        self.power = self.model.connect_power(self.gpio, self.adc, self.subcpu)
        if self.power is not None:
            self.power.set_power(**(previous_power.power_state() if previous_power else {}), notify=False)
        self.keypad = self.model.create_keypad()
        if self.keypad is not None:
            self.keypad.install(self.gpio, self.subcpu)
        previous_eeprom = getattr(self, "eeprom_dev", None)
        self.eeprom_dev = Eeprom24xxDevice(self.eeprom, eeprom_path=self._eeprom_path)
        if previous_eeprom is not None:
            self.eeprom_dev.reads = previous_eeprom.reads
            self.eeprom_dev.writes = previous_eeprom.writes
        self.eeprom_dev.split_paths = {k:p for k,p in self.mounts.outputs.items() if k in ("ic31","ic32")}
        self.eeprom_dev.install(self.gpio)

        self.lcd = self.model.create_lcd()
        self.lcd.install(self.mem, self.gpio)

        previous_rtc = getattr(self, "rtc", None)
        self.rtc = CalendarClock(previous_rtc.start if previous_rtc else datetime.now())
        if previous_rtc:
            self.rtc.epoch_ms = previous_rtc.epoch_ms - self.ticks
        self.ticks = 0
        self.rtc.install(
            ticks=lambda: self.ticks,
            icu=self.icu,
            gpio=self.gpio,
        )

        # IC25 (TI TLV320AIC3105) I2C audio codec on PORT8.0 (SCL) / PORT8.2 (SDA).
        self.codec = Tlv320Aic3105()
        self.codec.install(self.gpio)

        # External SP/MIC jacks (J301 3.5 mm SP / J302 2.5 mm MIC) and MIC_PTT.
        self.accessory = SpMicJack()
        self.accessory.install(self.gpio, subcpu=self.subcpu, keypad=self.keypad)

        # SSI + DMAC4 (TX) and DMAC5 (RX) connect the firmware's PCM rings to
        # the speaker/microphone path, linked with IC25 hardware gain/mute.
        self.audio = AudioSink(
            self.mem, timers=self.timers, icu=self.icu, codec=self.codec, accessory=self.accessory
        )
        if hasattr(self.dsp, "attach_audio"):
            self.dsp.attach_audio(self.audio)

        self._active_keys: set[str] = set()
        self._pressed_keys: set[str] = set()
        self._key_events: deque[tuple[int, str | None, bool]] = deque()
        self._key_ready: dict[str, int] = {}
        self._last_release_ready = 0
        self._held_keys: dict[str, int] = {}
        self._encoders = [0, 0]
        self._encoder_events: deque[tuple[int, int, int]] = deque()

        self.cpu = RxCpu(self.mem, self.hooks)
        cpu = self.cpu
        self.timers._get_steps = lambda: cpu.steps
        self.display_text = DisplayText(self)
        self.cpu.pc = self.mem.read_u32(0xFFFFFFFC)
        self.mem.current_tick = 0
        self.exec_wall_ms = 0.0
        self._png = None
        self._png_key = None
        self._stall_anchor = None
        self._stall_lo = 0
        self._stall_hi = 0
        self._stall_ticks = 0
        self._deep_standby = False
        self._deep_wake_pending = False
        if boot_steps > 0:
            self._run_steps(boot_steps)

    def _diagnostic_context(self) -> dict[str, Any]:
        cpu = getattr(self, "cpu", None)
        icu = getattr(self, "icu", None)
        timers = getattr(self, "timers", None)
        return {
            "ticks": self.ticks,
            "psw": int(cpu.psw) if cpu is not None else None,
            "waiting": bool(cpu.waiting) if cpu is not None else None,
            "icu": icu.snapshot() if icu is not None else None,
            "next_event_steps": (
                timers.next_event_steps(cpu.steps)
                if timers is not None and cpu is not None
                else None
            ),
        }

    def _install_deep_standby_wake(self) -> None:
        """Watch PORT3 pins 0..7 as IRQ0..IRQ7 deep-standby cancel inputs."""
        for pin in range(8):
            self.gpio.watch_pin(PORT3, pin, self._make_dps_irq_watcher(pin))

    def _make_dps_irq_watcher(self, pin: int):
        def _on_pin_change(port: int, pin: int, old: int, new: int) -> None:
            if not self.system.dps_edge_trigger(0, pin, old, new):
                return
            if self._deep_standby:
                self._deep_wake_pending = True
                self._request_reschedule()

        return _on_pin_change

    def _enter_deep_standby(self) -> None:
        self._deep_standby = True
        self._deep_wake_pending = False
        self.status = "waiting"
        self.cpu.waiting = True

    def _wake_from_deep_standby(self) -> None:
        """Apply the internal reset generated when deep software standby is cancelled."""
        system = self.system
        system.mark_deep_standby_cancel()
        dps = system.dps_state()
        saved = {
            "ticks": self.ticks,
            "seq": self.seq,
            "exec_wall_ms": self.exec_wall_ms,
            "ram_low": bytes(self.mem.ram_low),
            "ram_high": bytes(self.mem.ram_high),
            "ext_ram": bytes(self.mem.ext_ram),
            "gpio": {
                name: bytes(getattr(self.gpio, name))
                for name in ("pdr", "podr", "pmr", "odr", "pcr", "dscr", "_od_mask")
            },
            "utc_epoch": self.utc_epoch,
            "rtc_start": self.rtc.start,
            "rtc_epoch": self.rtc.epoch_ms,
            "key_events": list(self._key_events),
            "key_ready": dict(self._key_ready),
            "last_release_ready": self._last_release_ready,
            "held_keys": dict(self._held_keys),
            "encoders": list(self.subcpu.encoders) if self.subcpu is not None else list(self._encoders),
            "encoder_events": list(self._encoder_events),
            "active_keys": set(self._active_keys),
            "pressed_keys": set(self._pressed_keys),
            "keypad": self.keypad.snapshot() if self.keypad is not None else None,
        }
        self._reset(boot_steps=0)
        self.system.restore_dps_state(dps)
        self.ticks = saved["ticks"]
        self.mem.current_tick = self.ticks
        self.seq = saved["seq"]
        self.exec_wall_ms = saved["exec_wall_ms"]
        self.mem.ram_low[:] = saved["ram_low"]
        self.mem.ram_high[:] = saved["ram_high"]
        self.mem.ext_ram[:] = saved["ext_ram"]
        if dps["dpsbycr"] & 0x40:  # IOKEEP retains port configuration until firmware clears it
            for name, data in saved["gpio"].items():
                getattr(self.gpio, name)[:] = data
        self.utc_epoch = saved["utc_epoch"]
        self.rtc.start = saved["rtc_start"]
        self.rtc.epoch_ms = saved["rtc_epoch"]
        self.rtc._last_second = self.rtc.seconds(self.ticks)
        self._key_events = deque(saved["key_events"])
        self._key_ready = dict(saved["key_ready"])
        self._last_release_ready = saved["last_release_ready"]
        self._held_keys = dict(saved["held_keys"])
        if self.subcpu is not None:
            self.subcpu.encoders = list(saved["encoders"])
        self._encoders = list(saved["encoders"])
        self._encoder_events = deque(saved["encoder_events"])
        self._active_keys = set(saved["active_keys"])
        self._pressed_keys = set(saved["pressed_keys"])
        if self.keypad is not None:
            self.keypad.restore(saved["keypad"])
        self._deep_standby = False
        self._deep_wake_pending = False
        self.status = "reset"

    def _apply_software_reset(self) -> None:
        resets = self.system.software_resets
        ticks = self.ticks
        exec_wall_ms = self.exec_wall_ms
        utc_epoch = self.utc_epoch
        rtc_start = self.rtc.start
        rtc_epoch = self.rtc.epoch_ms
        self._reset(boot_steps=0)
        self.system.software_resets = resets
        self.ticks = ticks
        self.mem.current_tick = ticks
        self.exec_wall_ms = exec_wall_ms
        self.utc_epoch = utc_epoch
        self.rtc.start = rtc_start
        self.rtc.epoch_ms = rtc_epoch
        self.rtc._last_second = self.rtc.seconds(ticks)
        self.status = "reset"

    def _run_steps(self, count: int) -> None:
        if self._deep_standby:
            if not self._deep_wake_pending:
                self.status = "waiting"
                self.seq += 1
                return
            self._wake_from_deep_standby()
        end_steps = self.cpu.steps + count
        try:
            native_status = self.cpu.run_until(end_steps)
            if native_status is not None:
                if self._software_reset_pending or native_status == "reset":
                    self._apply_software_reset()
                elif native_status == "deep_standby" or (self.cpu.waiting and self.system.dpsby):
                    self._enter_deep_standby()
                else:
                    self.status = native_status
            else:
                while self.cpu.steps < end_steps:
                    self.timers.sync(self.cpu.steps)
                    self.icu.deliver_to(self.cpu)
                    next_ev = self.timers.next_interrupt_steps(self.cpu.steps, sync_first=False)
                    limit = end_steps if next_ev is None else min(end_steps, next_ev)
                    budget = limit - self.cpu.steps
                    if budget <= 0:
                        break
                    if self.cpu.waiting:
                        if self.system.dpsby:
                            self._enter_deep_standby()
                            break
                        self.cpu.steps = limit
                        self.status = "waiting"
                        continue
                    self.timers._slice_limit = limit
                    try:
                        self.status = self.cpu.run(max_steps=budget)
                    finally:
                        self.timers._slice_limit = 0
                    if self._software_reset_pending:
                        self._apply_software_reset()
                        break
                    if self.cpu.waiting and self.system.dpsby:
                        self._enter_deep_standby()
                        break
                    if self.status == "breakpoint":
                        break
        except (RxTrap, MemoryErrorTrap) as exc:
            status = f"trap: {exc}"
            if self.status != status:
                _log(f"固件执行异常: {status}（PC=0x{self.cpu.pc:08X}）")
            self.status = status
        if not self._deep_standby:
            self.timers.sync(self.cpu.steps)
        self.seq += 1

    def _queue_key_event(self, tick: int, key: str | None, pressed: bool) -> None:
        if not self._key_events or self._key_events[-1][0] <= tick:
            self._key_events.append((tick, key, pressed))
            return
        items = list(self._key_events)
        idx = len(items)
        while idx > 0 and items[idx - 1][0] > tick:
            idx -= 1
        items.insert(idx, (tick, key, pressed))
        self._key_events = deque(items)

    @property
    def _hold_start(self) -> int | None:
        return next(iter(self._held_keys.values()), None)

    @_hold_start.setter
    def _hold_start(self, value: int | None) -> None:
        self._held_keys.clear()
        if value is not None:
            key = self._active_key or "MENU"
            self._held_keys[key] = value

    def begin_hold(self, action: dict[str, Any]) -> None:
        name = str(action.get("key", ""))
        if name not in ALL_KEY_NAMES:
            raise ValueError(f"未知按键：{name!r}")
        if name in self._held_keys:
            raise ValueError("已有按键按下")
        if len(self._key_events) >= 64:
            raise ValueError("按键队列已满")
        ready = self._key_ready.get(name, 0)
        if not self._held_keys:
            ready = max(ready, self._last_release_ready)
        start = max(self.ticks, ready)
        self._held_keys[name] = start
        self._queue_key_event(start, name, True)

    def end_hold(self, minimum: int = KEY_PRESS_TICKS, *, paused: bool = False, key: str | None = None) -> None:
        if key is None:
            for k in list(self._held_keys):
                self.end_hold(minimum, paused=paused, key=k)
            return
        start = self._held_keys.pop(key, None)
        if start is None:
            return
        if paused:
            # A paused tap is delivered only when guest time advances.
            minimum = max(KEY_PRESS_TICKS, min(minimum, 3000))
        end = max(self.ticks, start + minimum)
        self._queue_key_event(end, key, False)
        ready = end + KEY_RELEASE_TICKS
        self._key_ready[key] = ready
        if not self._held_keys:
            self._last_release_ready = max(self._last_release_ready, ready)

    def cancel_hold(self, key: str | None = None) -> None:
        if key is None:
            for k in list(self._held_keys):
                self.cancel_hold(k)
            return
        start = self._held_keys.pop(key, None)
        if start is None:
            return
        if start >= self.ticks:
            items = list(self._key_events)
            for i in range(len(items) - 1, -1, -1):
                if items[i] == (start, key, True):
                    del items[i]
                    break
            self._key_events = deque(items)
        else:
            self._set_key(key, False)
            ready = self.ticks + KEY_RELEASE_TICKS
            self._key_ready[key] = ready
            if not self._held_keys:
                self._last_release_ready = max(self._last_release_ready, ready)

    def schedule_key(self, action: dict[str, Any]) -> None:
        """Queue a pulse on the guest timeline without jumping ahead of real time."""
        name = str(action.get("key", ""))
        duration = _clamp_int(action.get("ticks"), 1, 3000, KEY_PRESS_TICKS)
        self.begin_hold(action)
        self.end_hold(duration, key=name)

    @property
    def _active_key(self) -> str | None:
        return next(iter(self._active_keys), None)

    @_active_key.setter
    def _active_key(self, value: str | None) -> None:
        self._active_keys.clear()
        if value is not None:
            self._active_keys.add(value)

    def _set_key(self, key: str | None, pressed: bool = True) -> None:
        if key is None:
            self._active_keys.clear()
        elif pressed:
            self._active_keys.add(key)
        else:
            self._active_keys.discard(key)
        self._sync_keypad()

    def _sync_keypad(self) -> None:
        if self.keypad is None:
            return
        if self._active_keys == self._pressed_keys:
            return
        for k in self._pressed_keys - self._active_keys:
            self.keypad.release(k)
        for k in self._active_keys - self._pressed_keys:
            self.keypad.press(k)
        self._pressed_keys = set(self._active_keys)

    def _apply_encoder(self, idx: int, delta: int) -> None:
        if self.subcpu is not None:
            self.subcpu.adjust_encoder(idx, delta)
            self._encoders[idx] = self.subcpu.encoders[idx]
        elif self.keypad is not None:
            self.keypad.adjust_encoder(idx, delta)
            self._encoders[idx] = (self._encoders[idx] + delta) & 0xFF

    def _parse_encoder(self, action: dict[str, Any]) -> tuple[int, int]:
        raw_name = str(action.get("encoder", "")).strip().upper()
        if raw_name not in ENCODER_INDEX:
            raise ValueError(f"未知编码器：{action.get('encoder')!r}")
        try:
            delta = int(action.get("delta", 0))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"无效编码器步进：{action.get('delta')!r}") from exc
        if delta == 0:
            raise ValueError("编码器步进不能为 0")
        delta = max(-16, min(16, delta))
        return ENCODER_INDEX[raw_name], delta

    def schedule_encoder(self, action: dict[str, Any]) -> None:
        """Queue an encoder step on the guest timeline without advancing ticks synchronously."""
        idx, delta = self._parse_encoder(action)
        if len(self._encoder_events) >= 64:
            raise ValueError("编码器队列已满")
        self._encoder_events.append((self.ticks, idx, delta))

    def standby_idle_ticks(self, limit: int) -> int:
        """Bound a powered-off batch by queued input and the RTC second edge."""
        if self._deep_wake_pending or (not self._deep_standby and self.panel_powered()):
            return 0
        for queue in (self._key_events, self._encoder_events):
            if queue:
                limit = min(limit, queue[0][0] - self.ticks)
        return max(0, min(limit, 1000 - (self.ticks - self.rtc.epoch_ms) % 1000))

    def _advance_ticks(self, count: int) -> None:
        """Advance RTOS and software timer interrupts on the guest timeline."""
        while count > 0:
            if self._deep_standby and (idle := self.standby_idle_ticks(count)):
                self.status = "waiting"
                count -= idle
                self.seq += idle
                self.ticks += idle
                self.mem.current_tick = self.ticks
                self.rtc.advance(self.ticks)
                self._check_stall()
                continue
            count -= 1
            while self._key_events and self._key_events[0][0] <= self.ticks:
                ev = self._key_events.popleft()
                if len(ev) == 3:
                    _, key, pressed = ev
                else:
                    _, key = ev
                    pressed = key is not None
                self._set_key(key, pressed)
            while self._encoder_events and self._encoder_events[0][0] <= self.ticks:
                if self.keypad is not None and self.keypad.encoder_busy():
                    break
                _, idx, delta = self._encoder_events.popleft()
                self._apply_encoder(idx, delta)
            if self.keypad is not None:
                self.keypad.tick_encoders()
            if self.rf.signals:
                self.rf.tick(self.ticks)
            self._run_steps(STEPS_PER_TICK)
            self.ticks += 1
            self.mem.current_tick = self.ticks
            self.rtc.advance(self.ticks)
            if not self._deep_standby:
                self.sdhi.tick()
                self.usb.tick()
                if self.gps is not None:
                    self.gps.tick()
                if self.bluetooth is not None:
                    self.bluetooth.tick()
                self.dsp.tick()
                self.audio.tick()
            if self.status.startswith("trap") or self.status == "breakpoint":
                break
            self._check_stall()

    def _check_stall(self) -> None:
        """Warn once when execution stays in one tiny PC window for seconds."""
        raw_pc = self.cpu.pc
        if not isinstance(raw_pc, int) or self.status != "max_steps":
            self._stall_anchor = None
            self._stall_ticks = 0
            return
        pc = raw_pc & 0xFFFFFFFF
        if self._stall_anchor is None or abs(pc - self._stall_anchor) > STALL_PC_SPAN:
            self._stall_anchor = pc
            self._stall_lo = self._stall_hi = pc
            self._stall_ticks = 1
            return
        self._stall_ticks += 1
        self._stall_lo = min(self._stall_lo, pc)
        self._stall_hi = max(self._stall_hi, pc)
        if self._stall_ticks != STALL_TICKS:
            return
        regs = [
            f"R{i}=0x{value:08X}"
            for i, value in enumerate(self.cpu.r)
            if isinstance(value, int) and 0x00080000 <= value < 0x00100000
        ]
        register_text = f"；疑似 MMIO 指针 {', '.join(regs)}" if regs else ""
        _log(
            f"警告: 固件执行停滞 {STALL_TICKS} ms，PC 持续停留在 "
            f"0x{self._stall_lo:08X}..0x{self._stall_hi:08X}（当前 0x{pc:08X}）"
            f"{register_text}；可能是未模拟的硬件就绪位轮询"
        )

    def _render_png_from_raw(self, raw: bytes) -> bytes:
        width, height = self.lcd.width, self.lcd.height
        stride = width * 2
        rgb = bytearray(width * height * 3)
        pos = 0
        for y in range(height):
            row_off = y * stride
            for x in range(width):
                p = (raw[row_off + x * 2] << 8) | raw[row_off + x * 2 + 1]
                rgb[pos] = ((p >> 11) & 0x1F) * 255 // 31
                rgb[pos + 1] = ((p >> 5) & 0x3F) * 255 // 63
                rgb[pos + 2] = (p & 0x1F) * 255 // 31
                pos += 3
        img = Image.frombytes("RGB", (width, height), bytes(rgb))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def _black_frame(self) -> bytes:
        if self.lcd.width == FB_WIDTH and self.lcd.height == FB_HEIGHT:
            return _BLACK_FRAME
        return bytes(self.lcd.width * self.lcd.height * 2)

    def panel_powered(self) -> bool:
        # PF5 also falls during PTT. Infer shutdown from WAIT with the light off.
        return not self.cpu.waiting or self.backlight_on()

    def backlight_on(self) -> bool:
        if not self.gpio.pdr[PORTG] & _PORTG_BACKLIGHT_MASK:
            return True
        return bool(self.gpio.podr[PORTG] & _PORTG_BACKLIGHT_MASK)

    def tx_led_on(self) -> bool:
        if not self.panel_powered() or self._deep_standby:
            return False
        return self.keypad is not None and self.keypad.tx_led_on()

    def busy_led_on(self) -> bool:
        if not self.panel_powered() or self._deep_standby:
            return False
        if not (self.gpio.pdr[PORTF] & _PORTF_BLED_MASK):
            return False
        return bool(self.gpio.podr[PORTF] & _PORTF_BLED_MASK)

    def display_visible(self) -> bool:
        if not self.gpio.pdr[PORTG] & _PORTG_BACKLIGHT_MASK:
            return True
        if self._deep_standby:
            return False
        return self.lcd.display_on and self.lcd.sleep_out

    def render_png(self) -> bytes:
        with self.lock:
            raw = self.lcd.frame_bytes() if self.display_visible() else self._black_frame()
        return self._render_png_from_raw(raw)

    def frame_raw(self) -> bytes:
        """Return raw big-endian RGB565 framebuffer without PNG encoding."""
        with self.lock:
            return self.lcd.frame_bytes() if self.display_visible() else self._black_frame()

    def frame_png(self) -> bytes:
        """同一 LCD generation 与可见状态下复用已编码的 PNG，自动刷新时不必每帧重渲染。"""
        with self.lock:
            gen, raw = self.lcd.snapshot()
            visible = self.display_visible()
            key = (gen, visible)
            if self._png is not None and self._png_key == key:
                return self._png
            self._png = self._render_png_from_raw(raw if visible else self._black_frame())
            self._png_key = key
            return self._png

    def take_audio(self) -> bytes:
        """Drain PCM captured since the previous call (s16le stereo)."""
        with self.lock:
            return self.audio.take()

    def handle_action(self, payload: dict[str, Any]) -> None:
        with self.lock:
            kind = payload.get("type")
            t0 = time.perf_counter()
            if kind == "reset":
                self._reset()
            elif kind in ("power", "gpio", "rtc", "rf", "adc", "gps", "bluetooth", "dsp", "usb", "audio", "accessory"):
                monitor.configure(self, payload)
                self.seq += 1
            elif kind == "tick":
                self._advance_ticks(_clamp_int(payload.get("count"), 1, MAX_TICK_BATCH, 1))
                self.exec_wall_ms += (time.perf_counter() - t0) * 1000.0
            elif kind == "steps":
                self._run_steps(_clamp_int(payload.get("count"), 1, MAX_STEPS_BATCH, 1))
                self.exec_wall_ms += (time.perf_counter() - t0) * 1000.0
            elif kind == "step10k":  # 兼容旧版前端
                self._run_steps(10_000)
                self.exec_wall_ms += (time.perf_counter() - t0) * 1000.0
            elif kind == "key":
                key_name = str(payload.get("key", ""))
                if key_name not in ALL_KEY_NAMES:
                    raise ValueError(f"未知按键：{key_name!r}")
                hold = _clamp_int(payload.get("ticks"), 1, 3000, KEY_PRESS_TICKS)
                self._set_key(key_name, True)
                try:
                    self._advance_ticks(hold)
                finally:
                    self._set_key(key_name, False)
                self._advance_ticks(KEY_RELEASE_TICKS)
                self.exec_wall_ms += (time.perf_counter() - t0) * 1000.0
            elif kind == "key_hold":
                key_name = str(payload.get("key", ""))
                if key_name not in ALL_KEY_NAMES:
                    raise ValueError(f"未知按键：{key_name!r}")
                self._set_key(key_name, True)
            elif kind == "key_release":
                key_name = payload.get("key")
                self._set_key(str(key_name) if key_name else None, False)
            elif kind == "encoder":
                self.schedule_encoder(payload)
                settle = _clamp_int(payload.get("ticks"), 1, 200, ENCODER_SETTLE_TICKS)
                self._advance_ticks(settle)
                self.exec_wall_ms += (time.perf_counter() - t0) * 1000.0
            else:
                raise ValueError(f"未知动作：{kind!r}")

    def device_diagnostics(self) -> dict[str, Any]:
        """Return image/integrity checks plus actual bus-level device diagnostics."""
        with self.lock:
            snapshot = self.mem.diagnostics_snapshot()
            snapshot["mode"] = "hardware"
            snapshot["image"] = image_diagnostics(bytes(self.mem.rom))
            snapshot["firmware_warning"] = self.firmware_warning
            snapshot["lcd"] = self.lcd.diagnostics()
            snapshot["subcpu"] = None if self.subcpu is None else {
                "connected": self.subcpu.connected,
                "tx_frames": self.subcpu.tx_frames,
                "rx_frames": self.subcpu.rx_frames,
                "encoders": list(self.subcpu.encoders),
            }
            snapshot["eeprom"] = {
                "writes": self.eeprom_dev.writes,
            }
            snapshot["dsp"] = self.dsp.diagnostics()
            snapshot["gps"] = None if self.gps is None else self.gps.diagnostics()
            snapshot["bluetooth"] = None if self.bluetooth is None else self.bluetooth.diagnostics()
            snapshot["usb"] = self.usb.diagnostics()
            snapshot["codec"] = self.codec.diagnostics()
            snapshot["accessory"] = self.accessory.diagnostics()
            snapshot["audio"] = self.audio.diagnostics()
            return snapshot

    def state_dict(self) -> dict[str, Any]:
        with self.lock:
            gen, fb = self.lcd.snapshot()
            backlight = self.backlight_on()
            visible = self.display_visible()
            visible_fb = fb if visible else self._black_frame()
            return {
                "seq": self.seq,
                "model": self.model.name,
                "devices": monitor.telemetry(self, visible_fb),
                "pc": f"{self.cpu.pc:08X}",
                "sp": f"{self.cpu.r[0]:08X}",
                "steps": self.cpu.steps,
                "status": self.status,
                "ticks": self.ticks,
                "emulated_ms": self.ticks,
                "wall_ms": round(self.exec_wall_ms, 1),
                "queued_inputs": (len(self._key_events) + len(self._encoder_events)
                                  + int(self.keypad is not None and self.keypad.encoder_busy())),
                "tick_irq": self.icu.delivered[164],
                "tick_deferred": 0,
                "tick_pending": self.icu.is_pending(164),
                "tick_merged": 0,
                "timer_irq": self.icu.delivered[144],
                "timer_pending": self.icu.is_pending(144),
                "timer_deferred": 0,
                "timer_merged": 0,
                "steps_per_tick": STEPS_PER_TICK,
                "fb_nonzero": len(visible_fb) - visible_fb.count(0),
                "fb_total": len(visible_fb),
                "lcd_generation": gen,
                "backlight_on": backlight,
                "backlight_dac": self.audio.backlight_dac,
                "tx_led_on": self.tx_led_on(),
                "busy_led_on": self.busy_led_on(),
                **(self.power.power_state() if self.power is not None else {}),
                "power_source": self.power.power_source if self.power is not None else None,
                "power_mv": self.power.power_mv if self.power is not None else None,
                "power_presets": POWER_PRESETS if self.power is not None else {},
                "panel_powered": self.panel_powered(),
                "deep_standby": self._deep_standby,
                "display_on": bool(self.lcd.display_on),
                "eeprom_writes": self.eeprom_writes,
                "audio_rate": self.audio.rate,
                "audio_channels": AUDIO_CHANNELS,
                "audio_frames": self.audio.frames_consumed,
                "audio_pending": self.audio.pending_bytes,
                "audio_dropped": self.audio.frames_dropped,
                "audio_rx_frames": self.audio.rx_frames_produced,
                "audio_rx_pending": self.audio.rx_pending_frames,
                "audio_beeps": self.audio.beeps_played,
                "sp_plugged": self.accessory.sp_plugged,
                "mic_plugged": self.accessory.mic_plugged,
                "speaker_route": self.accessory.speaker_route,
                "mic_route": self.accessory.mic_route,
            }
