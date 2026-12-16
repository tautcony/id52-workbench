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
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image

from .audio import AudioSink, AUDIO_CHANNELS
from .cpu import RxCpu, RxTrap
from .icf import EEPROM_SIZE, parse_icf
from .hooks import HookManager
from .memory import MemoryBus
from .rtc import CalendarClock
from .stream import EmulatorStream

ROOT = Path(__file__).resolve().parents[1]
FB_BASE = 0x0000B8DC
FB_WIDTH = 320
FB_HEIGHT = 280
FB_STRIDE = 0x280
FB_SIZE = FB_STRIDE * FB_HEIGHT

STEPS_PER_TICK = 10_000  # 1 ms of emulated time: tick 中断 + 这段时间的指令
MAX_TICK_BATCH = 600  # 单次请求最多推进 600 ms（约 6M 条指令）
MAX_STEPS_BATCH = 5_000_000

SUPPORTED_FIRMWARE = "1.27-"  # 全部 Hook 地址与 RAM 布局均按 1.27（RX 4.01）校准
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


def firmware_warning(rom: bytes) -> str | None:
    """Version mismatch warning for the transitional HLE path only."""
    identity = firmware_identity(rom)
    if identity is None:
        return None
    fw, rx = identity
    if fw.startswith(SUPPORTED_FIRMWARE) and rx == "V4.01":
        return None
    target = SUPPORTED_FIRMWARE.rstrip("-")
    return (
        f"固件版本 {fw}（RX {rx}）与过渡 HLE 路径校准版本 {target}（RX 4.01）不一致；"
        "硬件建模模式不使用该版本判断"
    )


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


# ID-52E 1.27 timed message state, read by 0xFFE8215E and 0xFFE82537.
MESSAGE_ID = 0x3F4BC
MESSAGE_TIMEOUT = MESSAGE_ID + 6
MESSAGE_ELAPSED = 0x44FD8

KEY_PRESS_TICKS = 45
KEY_RELEASE_TICKS = 120
ENCODER_SETTLE_TICKS = 45

ENCODER_INDEX: dict[str, int] = {
    "DIAL": 0,
    "VOL": 1,
}

# 13 physical keys from 0xFFE650E9..0xFFE652C9 -> (byte_offset_in_0x4BE1E, bit_mask)
KEY_MATRIX: dict[str, tuple[int, int]] = {
    "K0_1": (0, 0x01),   # SQL / MONI (side)
    "K0_8": (0, 0x08),   # PTT (side)
    "K1_1": (1, 0x01),   # DR (K1_1)
    "K1_2": (1, 0x02),   # LEFT
    "K1_4": (1, 0x04),   # MENU
    "K2_1": (2, 0x01),   # DOWN
    "K2_2": (2, 0x02),   # ENT
    "K2_4": (2, 0x04),   # UP
    "K3_1": (3, 0x01),   # V/M / BAND (K3_1)
    "K3_2": (3, 0x02),   # RIGHT
    "K3_4": (3, 0x04),   # BACK / CLR
    "K4_1": (4, 0x01),   # QUICK
    "K4_4": (4, 0x04),   # MAIN / DUAL (K4_4)
    # Friendly aliases
    "SQL": (0, 0x01),
    "MONI": (0, 0x01),
    "PTT": (0, 0x08),
    "DR": (1, 0x01),
    "LEFT": (1, 0x02),
    "MENU": (1, 0x04),
    "DOWN": (2, 0x01),
    "ENT": (2, 0x02),
    "UP": (2, 0x04),
    "VM": (3, 0x01),
    "RIGHT": (3, 0x02),
    "BACK": (3, 0x04),
    "QUICK": (4, 0x01),
    "MAIN_DUAL": (4, 0x04),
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

_UI_HTML_PATH = Path(__file__).with_name("ui.html")
_DIST_DIR = Path(__file__).with_name("dist").resolve()


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


@dataclass
class InterruptSource:
    vector: int
    ipl: int
    pending: bool = False
    delivered: int = 0
    deferred: int = 0
    merged: int = 0


class EmuSession:
    """Thread-safe emulator session running real firmware Cold Boot (no mock UI)."""

    def __init__(
        self,
        rom: bytes,
        ext_flash: bytes,
        *,
        eeprom: bytes = b"",
        legacy_hle: bool = True,
    ) -> None:
        self.lock = threading.RLock()
        self.rom = rom
        self.ext_flash = ext_flash
        self.legacy_hle = legacy_hle
        self.firmware_warning = firmware_warning(rom) if legacy_hle else None
        if self.firmware_warning:
            _log(self.firmware_warning)
        self.eeprom_path: Path | None = None
        if len(eeprom) > EEPROM_SIZE:
            raise ValueError("EEPROM exceeds 256 KiB")
        self.eeprom = bytearray(eeprom.ljust(EEPROM_SIZE, b"\xff"))
        # 0x3F943 为工厂/校准模式标志（0xFF 表示未校准的工程模式，会出现 REF1:81/SLO 并屏蔽常规按键）；
        # .icf 文件通常不包含该偏移，默认置 0x00 以正常用户双段待机模式开机。
        if self.eeprom[0x3F943] == 0xFF:
            self.eeprom[0x3F943] = 0x00
        self.eeprom_writes = 0
        self.seq = 0
        self.ticks = 0
        self.exec_wall_ms = 0.0
        self.status = "init"
        self._png: bytes | None = None
        self._png_seq = -1
        self._stall_anchor: int | None = None
        self._stall_lo = 0
        self._stall_hi = 0
        self._stall_ticks = 0
        self._reset()

    def _reset(self) -> None:
        self.mem = MemoryBus(self.rom, self.ext_flash)
        self.mem.now_ms = lambda: self.ticks
        self.mem.diagnostic_context = self._diagnostic_context
        self.hooks = HookManager()
        self.rtc = CalendarClock(datetime.now())
        if self.legacy_hle:
            self.rtc.install(self.hooks, self.mem, lambda: self.ticks)
            self.mem.mmio_reads[0x0008003C] = lambda a, s: 0xFF
            self.mem.mmio_reads[0x00080006] = lambda a, s: 0xFFFF
            self.mem.mmio_reads[0x000D0048] = lambda a, s: 0xFFFF
            self.mem.mmio_reads[0x0008C043] = lambda a, s: 0xFF
            self.mem.mmio_reads[0x0008C050] = lambda a, s: 0xFF

        # SSI + DMAC4 feed the firmware's speech/beep PCM ring to the speaker
        # path.  AudioSink advances the DMA source pointer at the SSI frame
        # rate, captures 16-bit stereo PCM, and reports transmit underflow.
        self.audio = AudioSink(self.mem)

        self._active_key: tuple[int, int] | None = None
        self._key_events = deque()
        self._key_ready = 0
        self._hold_start: int | None = None
        self._encoders = [0, 0]
        self._encoder_events: deque[tuple[int, int, int]] = deque()
        if self.legacy_hle:
            self._install_legacy_hle()

        self.cpu = RxCpu(self.mem, self.hooks)
        self.cpu.pc = self.mem.read_u32(0xFFFFFFFC)
        self.ticks = 0
        self.rtos = InterruptSource(164, 1)
        self.timer = InterruptSource(144, 3)  # IPR[144]=3, verified on 1.22–1.27
        self.exec_wall_ms = 0.0
        self._png = None
        self._png_seq = -1
        self._stall_anchor = None
        self._stall_lo = 0
        self._stall_hi = 0
        self._stall_ticks = 0
        self._run_steps(60_000)

    def _install_legacy_hle(self) -> None:
        # 外部 SPI Flash / 写保护状态查询：返回 0 表示非保护/就绪
        self.hooks.register(0x0007D348, lambda c, m: self.hooks.ret(c, m, 0))

        def eeprom_transfer(c: RxCpu, m: MemoryBus) -> None:
            offset, buf, length = c.r[1:4]
            end = offset + length
            if end > len(self.eeprom):
                self.hooks.ret(c, m, 1)
                return
            if c.pc == 0xFFF01A80:
                m.write_bytes(buf, bytes(self.eeprom[offset:end]))
            else:
                data = m.read_bytes(buf, length)
                if self.eeprom_path is not None and length:
                    with self.eeprom_path.open("r+b") as file:
                        size = file.seek(0, 2)
                        if offset > size:
                            file.write(b"\xff" * (offset - size))
                        file.seek(offset)
                        file.write(data)
                self.eeprom[offset:end] = data
                self.eeprom_writes += length
            self.hooks.ret(c, m, 0)

        # EEPROM 读 / 写底层驱动：重定向到 self.eeprom 256 KiB 镜像
        self.hooks.register(0xFFF01A80, eeprom_transfer)
        self.hooks.register(0xFFF019ED, eeprom_transfer)
        def subcpu_sync(c: RxCpu, m: MemoryBus) -> bool:
            """Inject a 53-byte coprocessor frame into 0x4B252 and let 0xFFE974FA copy it to 0x4B21A."""
            payload = bytearray(53)
            payload[0:6] = b"302E00"
            payload[6:12] = b"010000"
            for off in range(32, 48, 2):
                payload[off] = 0x0C
                payload[off + 1] = 0x00
            payload[48] = self._encoders[0]
            payload[49] = self._encoders[1]
            m.write_u8(0x4B252, 0)
            m.write_u8(0x4B253, 0)
            m.write_bytes(0x4B254, bytes(payload))
            m.write_u8(0x4B252 + 75, len(payload) + 2)
            c.pc = 0xFFE974FA
            return True

        def scan_keys(c: RxCpu, m: MemoryBus) -> bool:
            m.write_bytes(0x4BE1E, b"\x00\x00\x00\x00\x00")
            key = self._active_key
            # 正常用户模式下在开机 200..350ms 自动注入一次 K1_4（电源键）脉冲，使机器自动上电进入待机界面
            if key is None and 200 <= self.ticks < 350:
                key = KEY_MATRIX["K1_4"]
            if key is not None:
                bidx, mask = key
                m.write_u8(0x4BE1E + bidx, mask)
            self.hooks.ret(c, m, 0)
            return True

        # 硬件初始化轮询桩：直接返回 0（就绪）
        self.hooks.register(0xFFEB6CF4, lambda c, m: self.hooks.ret(c, m, 0))
        # 按键矩阵与侧键扫描：跳过硬件消抖，直接把 _active_key 写入 0x4BE1E[0..4]
        self.hooks.register(0xFFEBB695, scan_keys)
        self.hooks.register(0xFFEBB2D9, scan_keys)
        # 协处理器（Sub-CPU）串口同步等待：直接返回 0（不阻塞）
        self.hooks.register(0xFFE97353, lambda c, m: self.hooks.ret(c, m, 0))
        # 注入 53 字节 Sub-CPU 状态帧（302E00 匹配 3.02-E00 + 010000 + 0x0C 频段字）到 0x4B252 并转交 0xFFE974FA
        self.hooks.register(0xFFE96F28, subcpu_sync)
        # 在版本比对前向 0x4BD50 写入 DSP 版本串 "3.61-000\x00"（匹配 0xFFE54435），使 0xAF31..0xAF34 全 0、消除报错弹窗
        self.hooks.register(0xFFEAD7C2, lambda c, m: (m.write_bytes(0x4BD50, b"3.61-000\x00"), False)[1])
        # 满足 0xFFEAFE63 按键差分扫描的硬件门控引脚（0x44E83 bit2=0、0x44E85 bit2=1）
        self.hooks.register(0xFFE9755C, lambda c, m: (self.hooks.ret(c, m, 0), True)[1])
        self.hooks.register(0xFFE975CA, lambda c, m: (self.hooks.ret(c, m, 1), True)[1])
        # 解除 0x442F6 bit5 锁键拦截，允许 0xFFEB0049 正常分发 UI 按键
        self.hooks.register(0xFFE6D40A, lambda c, m: (self.hooks.ret(c, m, 0), True)[1])
        def complete_adc(c: RxCpu, m: MemoryBus) -> None:
            # Publish idle/ready together for FFE97592 and FFE97600.
            m.write_u8(0x44E82, m.read_u8(0x44E82) & 0xFE)
            m.write_u8(0x44E84, m.read_u8(0x44E84) | 1)
            self.hooks.ret(c, m, 0)

        self.hooks.register(0xFFE97095, complete_adc)
        # 电源/电池检测：返回 1 表示供电正常
        self.hooks.register(0xFFEB6D94, lambda c, m: self.hooks.ret(c, m, 1))
        # 清除外设初始化自检超时/错误状态标志
        self.hooks.register(0xFFE8F346, lambda c, m: (m.write_u32(c.r[0], 0), False)[1])
        self.hooks.register(0xFFEB6DF7, lambda c, m: (m.write_u8(0x0004BA68, 0), False)[1])


    def _diagnostic_context(self) -> dict[str, Any]:
        cpu = getattr(self, "cpu", None)
        rtos = getattr(self, "rtos", None)
        timer = getattr(self, "timer", None)
        return {
            "ticks": self.ticks,
            "psw": int(cpu.psw) if cpu is not None else None,
            "waiting": bool(cpu.waiting) if cpu is not None else None,
            "pending": {
                "rtos": bool(rtos.pending) if rtos is not None else False,
                "timer": bool(timer.pending) if timer is not None else False,
            },
            "next_deadline_ms": None,
        }

    def _run_steps(self, count: int, *, tick: bool = False) -> None:
        try:
            if tick and self.legacy_hle:
                # Provisional 1 kHz timer, staggered after the RTOS tick.
                timer_budget = count * 3 // 10
                self._deliver_tick(self.rtos, count - timer_budget)
                if timer_budget and self.status in ("max_steps", "waiting"):
                    self._deliver_tick(self.timer, timer_budget)
            elif count:
                self.status = self.cpu.run(max_steps=count)
        except RxTrap as exc:
            status = f"trap: {exc}"
            if self.status != status:
                _log(f"固件执行异常: {status}（PC=0x{self.cpu.pc:08X}）")
            self.status = status
        self.seq += 1

    def _deliver_tick(self, source: InterruptSource, budget: int) -> None:
        """Latch one request per source and charge masked retries to its slice."""
        if source.pending:
            source.merged += 1
        source.pending = True
        for remaining in range(budget, 0, -1):
            if self.cpu.trigger_interrupt(source.vector, ipl=source.ipl):
                source.pending = False
                source.delivered += 1
                self.status = self.cpu.run(max_steps=remaining)
                return
            if remaining == budget:
                source.deferred += 1
            self.status = self.cpu.run(max_steps=1)
            if self.status != "max_steps":
                return

    def begin_hold(self, action: dict[str, Any]) -> None:
        name = str(action.get("key", ""))
        if name not in KEY_MATRIX:
            raise ValueError(f"未知按键：{name!r}")
        if self._hold_start is not None:
            raise ValueError("已有按键按下")
        if len(self._key_events) >= 64:
            raise ValueError("按键队列已满")
        self._hold_start = max(self.ticks, self._key_ready)
        self._key_events.append((self._hold_start, KEY_MATRIX[name]))

    def end_hold(self, minimum: int = KEY_PRESS_TICKS, *, paused: bool = False) -> None:
        if self._hold_start is None:
            return
        if paused:
            # Limit synchronous replay to three seconds of guest time.
            minimum = max(KEY_PRESS_TICKS, min(minimum, 3000))
        end = max(self.ticks, self._hold_start + minimum)
        self._hold_start = None
        self._key_events.append((end, None))
        self._key_ready = end + KEY_RELEASE_TICKS
        if paused:
            self._advance_ticks(self._key_ready - self.ticks)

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
        duration = _clamp_int(action.get("ticks"), 1, 200, KEY_PRESS_TICKS)
        self.begin_hold(action)
        self.end_hold(duration)

    def _set_key(self, key: tuple[int, int] | None) -> None:
        if key == KEY_MATRIX["BACK"] and self.mem.read_u32(MESSAGE_ID):
            timeout = self.mem.read_u16(MESSAGE_TIMEOUT)
            # Only consume BACK for passive notices. Prompts with callbacks
            # at +12/+16 must keep their own confirm/cancel handling.
            if (0 < timeout < 0xFFFF and not self.mem.read_u32(MESSAGE_ID + 12)
                    and not self.mem.read_u32(MESSAGE_ID + 16)):
                self.mem.write_u16(MESSAGE_ELAPSED, timeout + 1)
                self._active_key = None
                return
        self._active_key = key
        if key is not None:
            self.mem.write_u8(0x4BE0C, 0)

    def _apply_encoder(self, idx: int, delta: int) -> None:
        self._encoders[idx] = (self._encoders[idx] + delta) & 0xFF
        self.mem.write_u8(0x4B21A + 48 + idx, self._encoders[idx])
        if self.mem.read_u8(0x4BE0C) != 0:
            self.mem.write_u8(0x4BE0C, 0)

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
            self._run_steps(STEPS_PER_TICK, tick=True)
            self.audio.tick()
            self.ticks += 1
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
            f"{register_text}；可能是未模拟的硬件就绪位轮询或 Hook 地址不匹配"
        )

    def render_png(self) -> bytes:
        with self.lock:
            raw = self.mem.read_bytes(FB_BASE, FB_SIZE)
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

    def frame_raw(self) -> bytes:
        """Return raw 179,200-byte big-endian RGB565 framebuffer without PNG encoding."""
        with self.lock:
            return self.mem.read_bytes(FB_BASE, FB_SIZE)

    def frame_png(self) -> bytes:
        """同一 seq 下复用已编码的 PNG，自动刷新时不必每帧重渲染。"""
        with self.lock:
            if self._png is not None and self._png_seq == self.seq:
                return self._png
            self._png = self.render_png()
            self._png_seq = self.seq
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
                if key_name not in KEY_MATRIX:
                    raise ValueError(f"未知按键：{key_name!r}")
                hold = _clamp_int(payload.get("ticks"), 1, 200, KEY_PRESS_TICKS)
                self._set_key(KEY_MATRIX[key_name])
                try:
                    self._advance_ticks(hold)
                finally:
                    self._active_key = None
                self._advance_ticks(KEY_RELEASE_TICKS)
                self.exec_wall_ms += (time.perf_counter() - t0) * 1000.0
            elif kind == "key_hold":
                key_name = str(payload.get("key", ""))
                if key_name not in KEY_MATRIX:
                    raise ValueError(f"未知按键：{key_name!r}")
                self._set_key(KEY_MATRIX[key_name])
            elif kind == "key_release":
                self._active_key = None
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
            snapshot["mode"] = "hle" if self.legacy_hle else "hardware"
            snapshot["image"] = image_diagnostics(self.rom)
            snapshot["firmware_warning"] = self.firmware_warning if self.legacy_hle else None
            return snapshot

    def state_dict(self) -> dict[str, Any]:
        with self.lock:
            fb = self.mem.read_bytes(FB_BASE, FB_SIZE)
            return {
                "seq": self.seq,
                "pc": f"{self.cpu.pc:08X}",
                "sp": f"{self.cpu.r[0]:08X}",
                "steps": self.cpu.steps,
                "status": self.status,
                "ticks": self.ticks,
                "emulated_ms": self.ticks,
                "wall_ms": round(self.exec_wall_ms, 1),
                "emu_real_ratio": round(self.ticks / self.exec_wall_ms, 4) if self.exec_wall_ms > 0 else 0.0,
                "tick_irq": self.rtos.delivered,
                "tick_deferred": self.rtos.deferred,
                "tick_pending": self.rtos.pending,
                "tick_merged": self.rtos.merged,
                "timer_irq": self.timer.delivered,
                "timer_pending": self.timer.pending,
                "timer_deferred": self.timer.deferred,
                "timer_merged": self.timer.merged,
                "steps_per_tick": STEPS_PER_TICK,
                "fb_nonzero": len(fb) - fb.count(0),
                "fb_total": FB_SIZE,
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

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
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
                    self._send(HTTPStatus.OK, "text/html; charset=utf-8", _UI_HTML_PATH.read_bytes())
            elif path == "/api/state":
                self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))
            elif path == "/api/frame.raw":
                self._send(HTTPStatus.OK, "application/octet-stream", session.frame_raw())
            elif path == "/api/frame.png":
                self._send(HTTPStatus.OK, "image/png", session.frame_png())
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
            if path != "/api/action":
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")
                return
            length = int(self.headers.get("Content-Length", "0"))
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise ValueError("请求体必须是 JSON 对象")
                session.handle_action(payload)
            except (ValueError, json.JSONDecodeError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, "application/json",
                           json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                return
            self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52-emu", description="启动 ID-52 控制台")
    parser.add_argument("--rom", type=Path, default=ROOT / "build/127/component1.bin")
    parser.add_argument("--ext", type=Path, default=ROOT / "build/127/component4.bin")
    images = parser.add_mutually_exclusive_group()
    images.add_argument("--eeprom", type=Path, help="原始 EEPROM BIN，固件写入会同步修改文件")
    images.add_argument("--icf", type=Path, help="ICF 克隆文件，仅在本次运行中可写")
    parser.add_argument(
        "--hardware",
        action="store_true",
        help="硬件建模模式（Phase 0 仅用于诊断，不安装 HLE 固定桩）",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8520)
    parser.add_argument("--no-browser", default=True, action="store_true")
    args = parser.parse_args(argv)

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
    rom, ext = args.rom.read_bytes(), args.ext.read_bytes()
    if use_jit:
        started = time.perf_counter()
        # Only compiled traces survive. The live session starts with fresh RAM,
        # EEPROM, interrupt counters and the usual boot instruction budget.
        if args.hardware:
            EmuSession(rom, ext, eeprom=eeprom, legacy_hle=False).handle_action({"type": "tick", "count": 600})
        else:
            EmuSession(rom, ext, eeprom=eeprom).handle_action({"type": "tick", "count": 600})
        print(f"PyPy JIT 预热耗时 {time.perf_counter() - started:.3f} s")
    if args.hardware:
        session = EmuSession(rom, ext, eeprom=eeprom, legacy_hle=False)
    else:
        session = EmuSession(rom, ext, eeprom=eeprom)
    session.eeprom_path = args.eeprom
    server = ThreadingHTTPServer((args.host, args.port), make_handler(session))
    url = f"http://{args.host}:{args.port}/"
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
