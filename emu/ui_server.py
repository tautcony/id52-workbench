"""Real-time web UI server for the ID-52 Firmware UI Emulator (pure firmware framebuffer, no mock)."""

from __future__ import annotations

import argparse
import io
import json
import mimetypes
import re
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from PIL import Image

from . import monitor
from .adc import S12AdController
from .audio import AudioSink, AUDIO_CHANNELS
from .cpu import RxCpu, RxTrap
from .dsp import DspSerial
from .eeprom import Eeprom24xxDevice
from .gpio import GpioController, PORT3, PORTG
from .icf import EEPROM_SIZE, parse_icf
from .hooks import HookManager
from .icu import Icu
from .keypad import ALL_KEY_NAMES, KeypadMatrix
from .lcd import LcdController
from .memory import MemoryBus, MemoryErrorTrap
from .rtc import CalendarClock
from .snapshot import SnapshotError, load_snapshot_bytes, load_snapshot_file, save_snapshot_bytes
from .spiflash import ScifaSpiFlash, extract_dsp_version
from .stream import EmulatorStream
from .subcpu import POWER_PRESETS, SubCpuDevice
from .system import SystemController
from .timers import TimerUnit

ROOT = Path(__file__).resolve().parents[1]
FB_WIDTH = 320
FB_HEIGHT = 280
FB_STRIDE = 0x280
FB_SIZE = FB_STRIDE * FB_HEIGHT
_PORTG_BACKLIGHT_MASK = 1 << 7
_BLACK_FRAME = bytes(FB_SIZE)

STEPS_PER_TICK = 10_000  # 1 ms of emulated time: tick 中断 + 这段时间的指令
MAX_TICK_BATCH = 600  # 单次请求最多推进 600 ms（约 6M 条指令）
MAX_STEPS_BATCH = 5_000_000

STALL_TICKS = 3000  # 连续 3 秒 PC 困在同一小窗口即判定执行停滞并告警
STALL_PC_SPAN = 64


def _log(message: str) -> None:
    print(f"[id52-emu] {message}", file=sys.stderr, flush=True)


def firmware_identity(rom: bytes) -> tuple[str, str] | None:
    """Extract (firmware version, RX firmware version) from the ROM header."""
    if len(rom) < 0x28:
        return None
    raw_fw = rom[:8].split(b"\0", 1)[0]
    raw_rx = rom[0x1C:0x28]
    if not raw_rx.startswith(b"DX3867 "):
        return None
    try:
        fw = raw_fw.decode("ascii")
        rx = raw_rx[7:12].decode("ascii")
    except UnicodeDecodeError:
        return None
    if not re.fullmatch(r"\d+\.\d{2}-\d{3}", fw):
        return None
    if not re.fullmatch(r"V\d+\.\d{2}", rx):
        return None
    return fw, rx


def image_diagnostics(rom: bytes) -> dict[str, Any]:
    """Check image identity/integrity without relying on a fixed firmware version."""
    identity = firmware_identity(rom)
    issues: list[str] = []
    if not rom:
        issues.append("ROM 镜像为空")
    elif len(rom) % 4:
        issues.append(f"ROM 长度未按 4 字节对齐: {len(rom)}")
    if identity is None:
        issues.append("无法识别固件版本头或 RX 版本头")
    return {
        "size": len(rom),
        "firmware": identity[0] if identity else None,
        "rx": identity[1] if identity else None,
        "valid": not issues,
        "issues": issues,
    }


KEY_PRESS_TICKS = 70
KEY_RELEASE_TICKS = 120
ENCODER_SETTLE_TICKS = 45

ENCODER_INDEX: dict[str, int] = {
    "DIAL": 0,
    "VOL": 1,
}

def _is_icf(path: Path, raw: bytes) -> bool:
    return path.suffix.lower() == ".icf" or raw.lstrip().startswith(
        (b"38670001\r", b"38670001\n", b"#Comment=", b"#MapRev=")
    )


def load_eeprom_file(path: Path) -> bytes:
    """Load either a raw binary EEPROM dump (<=256 KB) or an Icom .icf text file."""
    raw = path.read_bytes()
    if _is_icf(path, raw):
        return parse_icf(raw.decode("ascii"))
    return raw

_DIST_DIR = Path(__file__).with_name("dist").resolve()


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


class EmuSession:
    """Thread-safe emulator session running real firmware Cold Boot (no mock UI)."""

    def __init__(
        self,
        rom: bytes,
        ext_flash: bytes,
        *,
        eeprom: bytes = b"",
        dsp_rom: bytes | None = None,
        legacy_hle: bool = False,
        diagnostics: bool = False,
        snapshot: bytes | Path | str | None = None,
        verify_rom: bool = True,
    ) -> None:
        self.lock = threading.RLock()
        self.rom = rom
        self.ext_flash = ext_flash
        self.dsp_rom: bytes = b"" if dsp_rom is None else bytes(dsp_rom)
        # Accept the former mode parameter for callers of the original API.
        self.legacy_hle = False
        self.diagnostics = diagnostics
        self.firmware_warning = None
        self._eeprom_path: Path | None = None
        if len(eeprom) > EEPROM_SIZE:
            raise ValueError("EEPROM exceeds 256 KiB")
        self.eeprom = bytearray(eeprom.ljust(EEPROM_SIZE, b"\xff"))
        self.seq = 0
        self.ticks = 0
        self.exec_wall_ms = 0.0
        self.status = "init"
        self.snapshot_epoch = 0
        self._png: bytes | None = None
        self._png_key: tuple[int, bool] | None = None
        self._stall_anchor: int | None = None
        self._stall_lo = 0
        self._stall_hi = 0
        self._stall_ticks = 0
        if snapshot is not None:
            self._reset(boot_steps=0)
            self.load_snapshot(snapshot, verify_rom=verify_rom)
        else:
            self._reset()

    @property
    def eeprom_path(self) -> Path | None:
        return self._eeprom_path

    @eeprom_path.setter
    def eeprom_path(self, value: Path | None) -> None:
        self._eeprom_path = value
        if hasattr(self, "eeprom_dev"):
            self.eeprom_dev.eeprom_path = value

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

    def _reset(self, *, boot_steps: int = 60_000) -> None:
        self.mem = MemoryBus(self.rom, self.ext_flash, diagnostics=self.diagnostics)
        self.mem.current_tick = self.ticks
        self.mem.diagnostic_context = self._diagnostic_context
        self.hooks = HookManager()

        self.system = SystemController(install_spi_status=False)
        self.system.install(self.mem)
        self.icu = Icu(on_change=self._request_reschedule)
        self.icu.install(self.mem)
        self.timers = TimerUnit(
            self.icu,
            lambda: self.cpu.steps if hasattr(self, "cpu") else 0,
            on_deadline_changed=self._request_reschedule,
        )
        self.timers.install(self.mem)
        self.icu.before_ir_read = self.timers.sync
        self.gpio = GpioController()
        self.gpio.install(self.mem)
        self.gpio.set_default_pull(PORT3, 0xFF, True)
        self.gpio.set_default_pull(PORTG, 0xFF, True)
        self.icu.install_gpio(self.gpio)

        self.spiflash = ScifaSpiFlash(self.dsp_rom)
        self.spiflash.install(self.mem, self.gpio)
        self.dsp = DspSerial(self.dsp_rom)
        self.dsp.install(self.mem, self.gpio, self.icu)
        self.adc = S12AdController()
        self.adc.install(self.mem)

        previous = getattr(self, "subcpu", None)
        self.subcpu = SubCpuDevice()
        self.subcpu.install(self.gpio)
        if previous is not None:
            self.subcpu.set_power(**previous.power_state(), notify=False)
        self.keypad = KeypadMatrix()
        self.keypad.install(self.gpio, self.subcpu)
        self.eeprom_dev = Eeprom24xxDevice(self.eeprom, eeprom_path=self._eeprom_path)
        self.eeprom_dev.install(self.gpio)

        self.lcd = LcdController()
        self.lcd.install(self.mem)

        self.rtc = CalendarClock(datetime.now())
        self.rtc.install(
            ticks=lambda: self.ticks,
            icu=self.icu,
            gpio=self.gpio,
        )

        # SSI + DMAC4 feed the firmware's speech/beep PCM ring to the speaker
        # path.  AudioSink advances the DMA source pointer at the SSI frame
        # rate, captures 16-bit stereo PCM, and reports transmit underflow.
        self.audio = AudioSink(self.mem, timers=self.timers, icu=self.icu)

        self._active_key: str | None = None
        self._pressed_key: str | None = None
        self._key_events: deque[tuple[int, str | None]] = deque()
        self._key_ready = 0
        self._hold_start: int | None = None
        self._encoders = [0, 0]
        self._encoder_events: deque[tuple[int, int, int]] = deque()

        self.cpu = RxCpu(self.mem, self.hooks)
        self.cpu.pc = self.mem.read_u32(0xFFFFFFFC)
        self.ticks = 0
        self.mem.current_tick = 0
        self.exec_wall_ms = 0.0
        self._png = None
        self._png_key = None
        self._stall_anchor = None
        self._stall_lo = 0
        self._stall_hi = 0
        self._stall_ticks = 0
        if boot_steps > 0:
            self._run_steps(boot_steps)

    def save_snapshot(self, path: Path | str | None = None) -> bytes:
        """Capture the full emulator runtime state as a compressed snapshot archive."""
        with self.lock:
            data = save_snapshot_bytes(self)
        if path is not None:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
        return data

    def load_snapshot(
        self,
        source: bytes | bytearray | Path | str,
        *,
        verify_rom: bool = True,
    ) -> dict[str, Any]:
        """Restore emulator runtime state from a snapshot archive."""
        with self.lock:
            if isinstance(source, (bytes, bytearray)):
                manifest = load_snapshot_bytes(self, bytes(source), verify_rom=verify_rom)
            else:
                manifest = load_snapshot_file(self, source, verify_rom=verify_rom)
            self.snapshot_epoch += 1
            return manifest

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

    def _run_steps(self, count: int) -> None:
        end_steps = self.cpu.steps + count
        try:
            while self.cpu.steps < end_steps:
                self.timers.sync(self.cpu.steps)
                self.icu.deliver_to(self.cpu)
                next_ev = self.timers.next_event_steps(self.cpu.steps, sync_first=False)
                limit = end_steps if next_ev is None else min(end_steps, next_ev)
                budget = limit - self.cpu.steps
                if budget <= 0:
                    break
                if self.cpu.waiting:
                    self.cpu.steps = limit
                    self.status = "waiting"
                    continue
                self.status = self.cpu.run(max_steps=budget)
                if self.status == "breakpoint":
                    break
        except (RxTrap, MemoryErrorTrap) as exc:
            status = f"trap: {exc}"
            if self.status != status:
                _log(f"固件执行异常: {status}（PC=0x{self.cpu.pc:08X}）")
            self.status = status
        self.timers.sync(self.cpu.steps)
        self.seq += 1

    def begin_hold(self, action: dict[str, Any]) -> None:
        name = str(action.get("key", ""))
        if name not in ALL_KEY_NAMES:
            raise ValueError(f"未知按键：{name!r}")
        if self._hold_start is not None:
            raise ValueError("已有按键按下")
        if len(self._key_events) >= 64:
            raise ValueError("按键队列已满")
        self._hold_start = max(self.ticks, self._key_ready)
        self._key_events.append((self._hold_start, name))

    def end_hold(self, minimum: int = KEY_PRESS_TICKS, *, paused: bool = False) -> None:
        if self._hold_start is None:
            return
        if paused:
            # A paused tap is delivered only when guest time advances.
            minimum = max(KEY_PRESS_TICKS, min(minimum, 3000))
        end = max(self.ticks, self._hold_start + minimum)
        self._hold_start = None
        self._key_events.append((end, None))
        self._key_ready = end + KEY_RELEASE_TICKS

    def cancel_hold(self) -> None:
        if self._hold_start is None:
            return
        if self._hold_start >= self.ticks:
            self._key_events.pop()
        else:
            self._set_key(None)
            self._key_ready = self.ticks + KEY_RELEASE_TICKS
        self._hold_start = None

    def schedule_key(self, action: dict[str, Any]) -> None:
        """Queue a pulse on the guest timeline without jumping ahead of real time."""
        duration = _clamp_int(action.get("ticks"), 1, 3000, KEY_PRESS_TICKS)
        self.begin_hold(action)
        self.end_hold(duration)

    def _set_key(self, key: str | None) -> None:
        self._active_key = key
        self._sync_keypad()

    def _sync_keypad(self) -> None:
        key = self._active_key
        if key == self._pressed_key:
            return
        if self._pressed_key is not None:
            self.keypad.release(self._pressed_key)
        if key is not None:
            self.keypad.press(key)
        self._pressed_key = key

    def _apply_encoder(self, idx: int, delta: int) -> None:
        self.subcpu.adjust_encoder(idx, delta)
        self._encoders[idx] = self.subcpu.encoders[idx]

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

    def _advance_ticks(self, count: int) -> None:
        """Advance RTOS and software timer interrupts on the guest timeline."""
        for _ in range(count):
            while self._key_events and self._key_events[0][0] <= self.ticks:
                _, key = self._key_events.popleft()
                self._set_key(key)
            while self._encoder_events and self._encoder_events[0][0] <= self.ticks:
                _, idx, delta = self._encoder_events.popleft()
                self._apply_encoder(idx, delta)
            self._run_steps(STEPS_PER_TICK)
            self.ticks += 1
            self.mem.current_tick = self.ticks
            self.rtc.advance(self.ticks)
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

    @staticmethod
    def _render_png_from_raw(raw: bytes) -> bytes:
        rgb = bytearray(FB_WIDTH * FB_HEIGHT * 3)
        pos = 0
        for y in range(FB_HEIGHT):
            row_off = y * FB_STRIDE
            for x in range(FB_WIDTH):
                p = (raw[row_off + x * 2] << 8) | raw[row_off + x * 2 + 1]
                rgb[pos] = ((p >> 11) & 0x1F) * 255 // 31
                rgb[pos + 1] = ((p >> 5) & 0x3F) * 255 // 63
                rgb[pos + 2] = (p & 0x1F) * 255 // 31
                pos += 3
        img = Image.frombytes("RGB", (FB_WIDTH, FB_HEIGHT), bytes(rgb))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def panel_powered(self) -> bool:
        # PF5 also falls during PTT. Infer shutdown from WAIT with the light off.
        return not self.cpu.waiting or self.backlight_on()

    def backlight_on(self) -> bool:
        if not self.gpio.pdr[PORTG] & _PORTG_BACKLIGHT_MASK:
            return True
        return bool(self.gpio.podr[PORTG] & _PORTG_BACKLIGHT_MASK)

    def display_visible(self) -> bool:
        if not self.gpio.pdr[PORTG] & _PORTG_BACKLIGHT_MASK:
            return True
        if not self.backlight_on():
            return False
        return self.lcd.display_on and self.lcd.sleep_out

    def render_png(self) -> bytes:
        with self.lock:
            raw = self.lcd.frame_bytes() if self.display_visible() else _BLACK_FRAME
        return self._render_png_from_raw(raw)

    def frame_raw(self) -> bytes:
        """Return raw 179,200-byte big-endian RGB565 framebuffer without PNG encoding."""
        with self.lock:
            return self.lcd.frame_bytes() if self.display_visible() else _BLACK_FRAME

    def frame_png(self) -> bytes:
        """同一 LCD generation 与可见状态下复用已编码的 PNG，自动刷新时不必每帧重渲染。"""
        with self.lock:
            gen, raw = self.lcd.snapshot()
            visible = self.display_visible()
            key = (gen, visible)
            if self._png is not None and self._png_key == key:
                return self._png
            self._png = self._render_png_from_raw(raw if visible else _BLACK_FRAME)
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
            elif kind in ("power", "gpio", "rtc", "adc"):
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
                self._set_key(key_name)
                try:
                    self._advance_ticks(hold)
                finally:
                    self._set_key(None)
                self._advance_ticks(KEY_RELEASE_TICKS)
                self.exec_wall_ms += (time.perf_counter() - t0) * 1000.0
            elif kind == "key_hold":
                key_name = str(payload.get("key", ""))
                if key_name not in ALL_KEY_NAMES:
                    raise ValueError(f"未知按键：{key_name!r}")
                self._set_key(key_name)
            elif kind == "key_release":
                self._set_key(None)
            elif kind == "encoder":
                idx, delta = self._parse_encoder(payload)
                settle = _clamp_int(payload.get("ticks"), 1, 200, ENCODER_SETTLE_TICKS)
                self._apply_encoder(idx, delta)
                self._advance_ticks(settle)
                self.exec_wall_ms += (time.perf_counter() - t0) * 1000.0
            else:
                raise ValueError(f"未知动作：{kind!r}")

    def device_diagnostics(self) -> dict[str, Any]:
        """Return image/integrity checks plus actual bus-level device diagnostics."""
        with self.lock:
            snapshot = self.mem.diagnostics_snapshot()
            snapshot["mode"] = "hardware"
            snapshot["image"] = image_diagnostics(self.rom)
            snapshot["firmware_warning"] = self.firmware_warning
            snapshot["lcd"] = self.lcd.diagnostics()
            snapshot["subcpu"] = {
                "connected": self.subcpu.connected,
                "tx_frames": self.subcpu.tx_frames,
                "rx_frames": self.subcpu.rx_frames,
                "encoders": list(self.subcpu.encoders),
            }
            snapshot["eeprom"] = {
                "writes": self.eeprom_dev.writes,
            }
            snapshot["dsp"] = extract_dsp_version(self.dsp_rom)
            return snapshot

    def state_dict(self) -> dict[str, Any]:
        with self.lock:
            gen, fb = self.lcd.snapshot()
            backlight = self.backlight_on()
            visible = self.display_visible()
            visible_fb = fb if visible else _BLACK_FRAME
            return {
                "seq": self.seq,
                "devices": monitor.telemetry(self),
                "pc": f"{self.cpu.pc:08X}",
                "sp": f"{self.cpu.r[0]:08X}",
                "steps": self.cpu.steps,
                "status": self.status,
                "ticks": self.ticks,
                "emulated_ms": self.ticks,
                "wall_ms": round(self.exec_wall_ms, 1),
                "queued_inputs": len(self._key_events) + len(self._encoder_events),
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
                "fb_total": FB_SIZE,
                "lcd_generation": gen,
                "backlight_on": backlight,
                "backlight_dac": self.audio.backlight_dac,
                **self.subcpu.power_state(),
                "power_source": self.subcpu.power_source,
                "power_mv": self.subcpu.power_mv,
                "power_presets": POWER_PRESETS,
                "panel_powered": self.panel_powered(),
                "display_on": bool(self.lcd.display_on),
                "eeprom_writes": self.eeprom_writes,
                "audio_rate": self.audio.rate,
                "audio_channels": AUDIO_CHANNELS,
                "audio_frames": self.audio.frames_consumed,
                "audio_pending": self.audio.pending_bytes,
                "audio_dropped": self.audio.frames_dropped,
                "audio_beeps": self.audio.beeps_played,
            }


def make_handler(session: EmuSession) -> type[BaseHTTPRequestHandler]:
    stream = EmulatorStream(session)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(
            self,
            status: int,
            content_type: str,
            body: bytes,
            *,
            headers: dict[str, str] | None = None,
        ) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if headers:
                    for key, value in headers.items():
                        self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/ws":
                stream.upgrade(self)
                return
            if path == "/":
                dist_index = _DIST_DIR / "index.html"
                if dist_index.is_file():
                    self._send(HTTPStatus.OK, "text/html; charset=utf-8", dist_index.read_bytes())
                else:
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, "text/plain", b"Build emu/web with npm run build")
            elif path in ("/api/state", "/api/diagnostics", "/api/memory"):
                try:
                    with session.lock:
                        if path == "/api/state":
                            data = stream.state_dict()
                        elif path == "/api/diagnostics":
                            data = session.device_diagnostics()
                        else:
                            query = parse_qs(urlparse(self.path).query)
                            data = monitor.read_memory(session, int(query["address"][0], 0), int(query["length"][0]))
                except (ValueError, KeyError) as exc:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json", json.dumps({"error": str(exc)}).encode())
                    return
                self._send(HTTPStatus.OK, "application/json", json.dumps(data).encode())
            elif path == "/api/frame.raw":
                self._send(HTTPStatus.OK, "application/octet-stream", session.frame_raw())
            elif path == "/api/frame.png":
                self._send(HTTPStatus.OK, "image/png", session.frame_png())
            elif path == "/api/snapshot":
                with session.lock:
                    ticks = session.ticks
                    data = session.save_snapshot()
                self._send(
                    HTTPStatus.OK,
                    "application/zip",
                    data,
                    headers={
                        "Content-Disposition": f'attachment; filename="id52-snapshot-{ticks}ms.id52snap"',
                    },
                )
            else:
                rel = path.lstrip("/")
                if rel and _DIST_DIR.is_dir():
                    candidate = (_DIST_DIR / rel).resolve()
                    if candidate.is_relative_to(_DIST_DIR) and candidate.is_file():
                        ctype, _ = mimetypes.guess_type(str(candidate))
                        self._send(HTTPStatus.OK, ctype or "application/octet-stream", candidate.read_bytes())
                        return
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/snapshot":
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 64 * 1024 * 1024:
                    self._send(
                        HTTPStatus.BAD_REQUEST,
                        "application/json",
                        json.dumps({"error": "快照文件大小无效"}, ensure_ascii=False).encode("utf-8"),
                    )
                    return
                raw = self.rfile.read(length)
                try:
                    session.load_snapshot(raw)
                except (SnapshotError, ValueError) as exc:
                    self._send(
                        HTTPStatus.BAD_REQUEST,
                        "application/json",
                        json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"),
                    )
                    return
                self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))
                return
            if path != "/api/action":
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")
                return
            length = int(self.headers.get("Content-Length", "0"))
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise ValueError("请求体必须是 JSON 对象")
                with session.lock:
                    stream.remote_action(payload)
                    state = stream.state_dict()
            except (ValueError, KeyError, TypeError, OverflowError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, "application/json",
                           json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                return
            self._send(HTTPStatus.OK, "application/json", json.dumps(state).encode("utf-8"))

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52-emu", description="启动 ID-52 控制台")
    parser.add_argument("command", nargs="?", choices=["mcp"], help="通过 stdio MCP 连接已运行的本地模拟器")
    parser.add_argument("--mcp", action="store_true", help="同时启动仿真、Web UI 和 stdio MCP")
    parser.add_argument("--dir", type=Path, help="固件镜像目录（自动读取 component1/3/4.bin）")
    parser.add_argument("--rom", type=Path, help="主控 ROM 镜像（component1.bin）")
    parser.add_argument("--dsp", type=Path, help="DSP SPI Flash 镜像（component3.bin）")
    parser.add_argument("--ext", type=Path, help="外部 SPI Flash 镜像（component4.bin）")
    images = parser.add_mutually_exclusive_group()
    images.add_argument("--eeprom", type=Path, help="原始 EEPROM BIN，固件写入会同步修改文件")
    images.add_argument("--icf", type=Path, help="ICF 克隆文件，仅在本次运行中可写")
    parser.add_argument(
        "--hardware",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8520)
    parser.add_argument("--snapshot", type=Path, help="从指定快照文件恢复运行状态（暂停在快照时刻）")
    parser.add_argument("--no-browser", default=True, action="store_true", help="不自动打开浏览器（默认）")
    args = parser.parse_args(argv)

    if args.command or args.mcp:
        from .mcp_server import serve
        if args.host not in ("localhost", "127.0.0.1"):
            parser.error("MCP 仅支持本机模拟器")
        if args.command:
            if args.mcp or any((args.dir, args.rom, args.ext, args.eeprom, args.icf, args.snapshot, args.dsp)):
                parser.error("连接已有实例请用 mcp --port，启动新实例请用 --mcp")
            serve(args.port)
            return 0

    use_jit = sys.implementation.name == "pypy"
    if use_jit:
        import pypyjit

        # Shorter traces reduce compilation cost in the branch-heavy RX decoder.
        pypyjit.set_param(trace_eagerness=10, trace_limit=3200)

    eeprom = b""
    try:
        if args.icf:
            eeprom = parse_icf(args.icf.read_text(encoding="ascii"))
        elif args.eeprom:
            with args.eeprom.open("r+b") as file:
                eeprom = file.read(EEPROM_SIZE + 1)
            if _is_icf(args.eeprom, eeprom):
                parser.error("ICF 文件请使用 --icf，--eeprom 会写回原始 BIN")
            if len(eeprom) > EEPROM_SIZE:
                parser.error("EEPROM 镜像超过 256 KiB")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.dir is not None:
        if any(p is not None for p in (args.rom, args.dsp, args.ext)):
            parser.error("--dir 不能与 --rom/--dsp/--ext 同时指定")
        if not args.dir.is_dir():
            parser.error(f"固件目录不存在：{args.dir}")

        def _pick(names: tuple[str, ...]) -> Path:
            for name in names:
                candidate = args.dir / name
                if candidate.is_file():
                    return candidate
            parser.error(f"目录 {args.dir} 中缺少 {' / '.join(names)}")

        rom_path = _pick(("component1.patched.bin", "component1.bin"))
        dsp_path = _pick(("component3.bin",))
        ext_path = _pick(("component4.patched.bin", "component4.bin"))
    else:
        if not (args.rom and args.dsp and args.ext):
            parser.error("必须指定 --dir，或同时指定 --rom、--dsp 和 --ext")
        rom_path, dsp_path, ext_path = args.rom, args.dsp, args.ext
    rom, ext, dsp_rom = rom_path.read_bytes(), ext_path.read_bytes(), dsp_path.read_bytes()
    if use_jit:
        started = time.perf_counter()
        # Only compiled traces survive. The live session starts with fresh RAM,
        # EEPROM, interrupt counters and the usual boot instruction budget.
        EmuSession(rom, ext, eeprom=eeprom, dsp_rom=dsp_rom).handle_action({"type": "tick", "count": 600})
        print(f"PyPy JIT 预热耗时 {time.perf_counter() - started:.3f} s", file=sys.stderr)
    try:
        session = EmuSession(
            rom,
            ext,
            eeprom=eeprom,
            dsp_rom=dsp_rom,
            snapshot=args.snapshot,
        )
    except SnapshotError as exc:
        parser.error(str(exc))
    session.eeprom_path = args.eeprom
    server = ThreadingHTTPServer((args.host, args.port), make_handler(session))
    url = f"http://{args.host}:{args.port}/"
    if args.mcp:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            print(f"ID-52 UI Emulator listening at {url}", file=sys.stderr)
            serve(server.server_port)
        finally:
            server.shutdown()
            server.server_close()
        return 0
    print(f"ID-52 UI Emulator listening at {url}")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()
    return 0
