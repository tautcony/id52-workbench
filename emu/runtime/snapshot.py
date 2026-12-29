"""Emulator runtime snapshot save/restore (ZIP archive with manifest + memory blobs)."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import zipfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from emu.core import nor
from emu.core.storage import PARTS
from emu.hardware.board import eeprom as eeprom_mod
from emu.hardware.board import rtc as rtc_mod
from emu.hardware.board.eeprom import EEPROM_SIZE
from emu.runtime.machine import EmuMachine

SNAPSHOT_FORMAT = "id52-snapshot"
SNAPSHOT_VERSION = 1

_REQUIRED_BLOBS = (
    "manifest.json",
    "ram_low.bin",
    "ram_high.bin",
    "ext_ram.bin",
    "eeprom.bin",
    "lcd_gram.bin",
)


class SnapshotError(ValueError):
    """Raised when a snapshot archive is invalid, corrupt, or incompatible."""


def _sha256_hex(data: bytes | bytearray) -> str:
    return hashlib.sha256(data).hexdigest()


def _bytes_to_hex(data: bytes | bytearray) -> str:
    return bytes(data).hex()


def _hex_to_bytes(text: str, *, expected_len: int | None = None, name: str = "blob") -> bytes:
    try:
        raw = bytes.fromhex(text)
    except ValueError as exc:
        raise SnapshotError(f"快照字段 {name} 十六进制格式无效: {exc}") from exc
    if expected_len is not None and len(raw) != expected_len:
        raise SnapshotError(f"快照字段 {name} 长度无效: 期望 {expected_len}, 实际 {len(raw)}")
    return raw


def _copy_into_bytearray(dst: bytearray, src: bytes, name: str) -> None:
    if len(src) != len(dst):
        raise SnapshotError(f"快照数据块 {name} 大小不匹配: 期望 {len(dst)}, 实际 {len(src)}")
    dst[:] = src


def _capture_dma(ch: Any) -> dict[str, Any]:
    return {
        "source": int(ch.source),
        "destination": int(ch.destination),
        "count": int(ch.count),
        "transfer_mode": int(ch.transfer_mode),
        "address_mode": int(ch.address_mode),
        "enabled": bool(ch.enabled),
    }


def _restore_dma(ch: Any, data: dict[str, Any]) -> None:
    ch.source = int(data["source"])
    ch.destination = int(data["destination"])
    ch.count = int(data["count"])
    ch.transfer_mode = int(data["transfer_mode"])
    ch.address_mode = int(data["address_mode"])
    ch.enabled = bool(data["enabled"])


def build_manifest(session: EmuMachine) -> dict[str, Any]:
    """Capture all structured metadata and register/device state from *session*."""
    cpu = session.cpu
    system = session.system
    icu = session.icu
    timers = session.timers
    gpio = session.gpio
    spiflash = session.spiflash
    dsp = session.dsp
    adc = session.adc
    subcpu = session.subcpu
    keypad = session.keypad
    eeprom_dev = session.eeprom_dev
    lcd = session.lcd
    rtc = session.rtc
    audio = session.audio

    return {
        "format": SNAPSHOT_FORMAT,
        "version": SNAPSHOT_VERSION,
        "model": session.model.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "images": {
            "rom_size": len(session.rom),
            "rom_sha256": _sha256_hex(session.rom),
            "ext_flash_size": len(session.ext_flash),
            "ext_flash_sha256": _sha256_hex(session.ext_flash),
            "dsp_rom_size": len(session.dsp_rom),
            "dsp_rom_sha256": _sha256_hex(session.dsp_rom),
        },
        "summary": {
            "pc": f"0x{cpu.pc:08X}",
            "sp": f"0x{cpu.r[0]:08X}",
            "steps": int(cpu.steps),
            "ticks": int(session.ticks),
            "status": str(session.status),
        },
        "session": {
            "seq": int(session.seq),
            "ticks": int(session.ticks),
            "exec_wall_ms": float(session.exec_wall_ms),
            "status": str(session.status),
            "firmware_warning": session.firmware_warning,
            "active_key": session._active_key,
            "active_keys": sorted(session._active_keys),
            "pressed_keys": sorted(session._pressed_keys),
            "key_events": [
                [int(ev[0]), ev[1], bool(ev[2])] if len(ev) == 3 else [int(ev[0]), ev[1], ev[1] is not None]
                for ev in session._key_events
            ],
            "key_ready": (
                {str(k): int(v) for k, v in session._key_ready.items()}
                if isinstance(session._key_ready, dict)
                else int(session._key_ready)
            ),
            "held_keys": {str(k): int(v) for k, v in session._held_keys.items()},
            "encoders": [int(x) for x in session._encoders],
            "encoder_events": [[int(t), int(i), int(d)] for t, i, d in session._encoder_events],
            "stall_anchor": session._stall_anchor,
            "stall_lo": int(session._stall_lo),
            "stall_hi": int(session._stall_hi),
            "stall_ticks": int(session._stall_ticks),
            "deep_standby": bool(session._deep_standby),
            "deep_wake_pending": bool(session._deep_wake_pending),
        },
        "memory": {
            "current_tick": int(session.mem.current_tick),
            "progress_epoch": int(session.mem._progress_epoch),
            "unmapped_accesses": [[str(op), int(a), int(v)] for op, a, v in session.mem.unmapped_accesses],
            "invalid_accesses": [[str(op), int(a), int(s), int(v)] for op, a, s, v in session.mem.invalid_accesses],
        },
        "cpu": {
            "r": [int(x) for x in cpu.r],
            "pc": int(cpu.pc),
            "psw": int(cpu.psw),
            "isp": int(cpu.isp),
            "usp": int(cpu.usp),
            "intb": int(cpu.intb),
            "bpsw": int(cpu.bpsw),
            "bpc": int(cpu.bpc),
            "fintv": int(cpu.fintv),
            "fpsw": int(cpu.fpsw),
            "acc": int(cpu.acc),
            "waiting": bool(cpu.waiting),
            "steps": int(cpu.steps),
            "breakpoints": sorted(int(bp) for bp in cpu.breakpoints),
            "reschedule_requested": bool(cpu.reschedule_requested),
        },
        "system": {
            "syscr0": int(system.syscr0),
            "syscr1": int(system.syscr1),
            "sbycr": int(system.sbycr),
            "mstpcra": int(system.mstpcra),
            "mstpcrb": int(system.mstpcrb),
            "mstpcrc": int(system.mstpcrc),
            "mstpcrd": int(system.mstpcrd),
            "sckcr": int(system.sckcr),
            "sckcr2": int(system.sckcr2),
            "sckcr3": int(system.sckcr3),
            "pllcr": int(system.pllcr),
            "pllcr2": int(system.pllcr2),
            "mosccr": int(system.mosccr),
            "sosccr": int(system.sosccr),
            "lococr": int(system.lococr),
            "ilococr": int(system.ilococr),
            "hococr": int(system.hococr),
            "moscwtcr": int(system.moscwtcr),
            "mofcr": int(system.mofcr),
            "hocopcr": int(system.hocopcr),
            "volsr": int(system.volsr),
            "rstsr2": int(system.rstsr2),
            "rstsr0": int(system.rstsr0),
            "rstsr1": int(system.rstsr1),
            "prcr": int(system.prcr),
            "software_resets": int(system.software_resets),
            "dpsbycr": int(system.dpsbycr),
            "dpsier": _bytes_to_hex(system.dpsier),
            "dpsifr": _bytes_to_hex(system.dpsifr),
            "dpsiegr": _bytes_to_hex(system.dpsiegr),
            "rstsr0_lp": int(system.rstsr0_lp),
            "rstsr1_lp": int(system.rstsr1_lp),
        },
        "icu": {
            "ir": _bytes_to_hex(icu.ir),
            "ier": _bytes_to_hex(icu.ier),
            "ipr": _bytes_to_hex(icu.ipr),
            "dmrsr": _bytes_to_hex(icu.dmrsr),
            "dmrsr_raw": _bytes_to_hex(icu._dmrsr_raw),
            "irqcr": _bytes_to_hex(icu.irqcr),
            "irqflte": _bytes_to_hex(icu.irqflte),
            "irqfltc": _bytes_to_hex(icu.irqfltc),
            "delivered": [int(x) for x in icu.delivered],
        },
        "timers": {
            "last_steps": int(timers._last_steps),
            "tmr01": timers._tmr.regs.hex(),
            "tmr01_rem": timers._tmr.rem,
            "tstr": int(timers._tstr),
            "tsyr": int(timers._tsyr),
            "cmt": [
                {
                    "cmcr": int(ch.cmcr),
                    "cmcnt": int(ch.cmcnt),
                    "cmcor": int(ch.cmcor),
                    "running": bool(ch.running),
                    "rem": int(ch.rem),
                }
                for ch in timers._cmt
            ],
            "tpu": [
                {
                    "tcr": int(ch.tcr),
                    "tmdr": int(ch.tmdr),
                    "tior": int(ch.tior),
                    "tiorl": int(ch.tiorl),
                    "tier": int(ch.tier),
                    "tsr": int(ch.tsr),
                    "tcnt": int(ch.tcnt),
                    "tgra": int(ch.tgra),
                    "tgrb": int(ch.tgrb),
                    "tgrc": int(ch.tgrc),
                    "tgrd": int(ch.tgrd),
                    "running": bool(ch.running),
                    "rem": int(ch.rem),
                }
                for ch in timers._tpu
            ],
            "cmtw": {
                "cmwstr": int(timers._cmtw.cmwstr),
                "cmwcr": int(timers._cmtw.cmwcr),
                "cmwior": int(timers._cmtw.cmwior),
                "cmwcnt": int(timers._cmtw.cmwcnt),
                "cmwcor": int(timers._cmtw.cmwcor),
                "cmwicr0": int(timers._cmtw.cmwicr0),
                "cmwicr1": int(timers._cmtw.cmwicr1),
                "cmwocr0": int(timers._cmtw.cmwocr0),
                "cmwocr1": int(timers._cmtw.cmwocr1),
                "rem": int(timers._cmtw.rem),
            },
        },
        "gpio": {
            "pdr": _bytes_to_hex(gpio.pdr),
            "podr": _bytes_to_hex(gpio.podr),
            "pmr": _bytes_to_hex(gpio.pmr),
            "odr": _bytes_to_hex(gpio.odr),
            "pcr": _bytes_to_hex(gpio.pcr),
            "dscr": _bytes_to_hex(gpio.dscr),
            "ext_mask": _bytes_to_hex(gpio.ext_mask),
            "ext_drive": _bytes_to_hex(gpio.ext_drive),
            "default_pull": _bytes_to_hex(gpio.default_pull),
            "od_mask": _bytes_to_hex(gpio._od_mask),
        },
        "writeback": sorted(session.mounts.outputs),
        "chip_reads": {key: chip.reads for key, chip in session.chips.items()},
        "chips": {key: chip.written for key, chip in session.chips.items()},
        "faci": None if session.mem.faci is None else {
            **{key: getattr(session.mem.faci, key) for key in
               ("mode", "protect", "start", "end", "pending", "blank", "error",
                "fprotr", "fcurame", "fcpsr", "freg_e0", "fpckar", "fastat", "fcu_loaded")},
            "fcu_ram": _bytes_to_hex(session.mem.faci.fcu_ram),
        },
        "spiflash": {
            "page": spiflash.page.hex(),
            "page_index": spiflash.page_index,
            "smr": int(spiflash._smr),
            "brr": int(spiflash._brr),
            "scr": int(spiflash._scr),
            "fcr": int(spiflash._fcr),
            "sptr": int(spiflash._sptr),
            "lsr": int(spiflash._lsr),
            "spmr": int(spiflash._spmr),
            "rdf": bool(spiflash._rdf),
            "rx_queue": [int(x) for x in spiflash._rx_queue],
            "cs_active": bool(spiflash._cs_active),
            "status_reg": int(spiflash._status_reg),
            "reset_enable": bool(spiflash._reset_enable),
            "cmd": spiflash._cmd,
            "addr_bytes": [int(x) for x in spiflash._addr_bytes],
            "read_addr": int(spiflash._read_addr),
            "rdid_index": int(spiflash._rdid_index),
        },
        "dsp": dsp.snapshot() if hasattr(dsp, "snapshot") else {
            "registers": _bytes_to_hex(dsp._registers),
            "position": int(dsp._position),
        },
        "sdhi": session.sdhi.snapshot(),
        "power": session.power.power_state() if session.power is not None else None,
        "utc_epoch": session.utc_epoch.isoformat(),
        "nor": None if session.mem.nor is None else {
            "data": session.mem.ext_flash[nor.START:nor.END].hex(),
            "pending": session.mem.nor.pending,
            "programmed": session.mem.nor.programmed,
            "erases": session.mem.nor.erases,
        },
        "gps": None if session.gps is None else session.gps.snapshot(),
        "bluetooth": None if session.bluetooth is None else session.bluetooth.snapshot(),
        "usb": None if getattr(session, "usb", None) is None else session.usb.snapshot(),
        "codec": None if getattr(session, "codec", None) is None else session.codec.snapshot(),
        "accessory": None if getattr(session, "accessory", None) is None else session.accessory.snapshot(),
        "rf": dict(
            session.rf.state(), changed_ticks=session.rf.changed.copy(), scan_steps=session.rf.steps.copy(),
            pll=session.rf.pll.snapshot() if session.rf.pll else None,
        ),
        "adc": {
            "regs": [_bytes_to_hex(r) for r in adc._regs],
            "channels": [[int(v) for v in unit] for unit in adc._channels],
            "conversions": int(adc.conversions),
            "unit_conversions": [int(v) for v in adc.unit_conversions],
        },
        "subcpu": None if subcpu is None else {
            "connected": bool(subcpu.connected),
            "encoders": [int(x) for x in subcpu.encoders],
            "key_columns": int(subcpu.key_columns),
            "mic_ptt_pressed": bool(subcpu.mic_ptt_pressed),
            "tx_frames": int(subcpu.tx_frames),
            "rx_frames": int(subcpu.rx_frames),
            "last_tx_frame": _bytes_to_hex(subcpu.last_tx_frame),
            "ack_level": int(subcpu._ack_level),
            "miso_level": int(subcpu._miso_level),
            "tx_active": bool(subcpu._tx_active),
            "tx_bit_idx": int(subcpu._tx_bit_idx),
            "tx_cur_byte": int(subcpu._tx_cur_byte),
            "tx_frame": _bytes_to_hex(subcpu._tx_frame),
            "tx_regs": _bytes_to_hex(subcpu._tx_regs),
            "rx_queue": [_bytes_to_hex(frame) for frame in subcpu._rx_queue],
            "rx_active": bool(subcpu._rx_active),
            "rx_cur_frame": _bytes_to_hex(subcpu._rx_cur_frame),
            "rx_byte_idx": int(subcpu._rx_byte_idx),
            "rx_bit_idx": int(subcpu._rx_bit_idx),
        },
        "keypad": None if keypad is None else keypad.snapshot(),
        "eeprom_dev": {
            "reads": int(eeprom_dev.reads),
            "writes": int(eeprom_dev.writes),
            "state": eeprom_dev._state.name,
            "next_state": eeprom_dev._next_state.name,
            "shift_reg": int(eeprom_dev._shift_reg),
            "bit_count": int(eeprom_dev._bit_count),
            "tx_byte": int(eeprom_dev._tx_byte),
            "bank": int(eeprom_dev._bank),
            "addr_hi": int(eeprom_dev._addr_hi),
            "phys_addr": int(eeprom_dev._phys_addr),
            "page_base": int(eeprom_dev._page_base),
            "page_offset": int(eeprom_dev._page_offset),
            "write_buf": [[int(a), int(b)] for a, b in eeprom_dev._write_buf],
            "ack_sampled": bool(eeprom_dev._ack_sampled),
            "master_acked": bool(eeprom_dev._master_acked),
            "in_slave_drive": bool(eeprom_dev._in_slave_drive),
            "slave_driving_low": bool(eeprom_dev._slave_driving_low),
        },
        "lcd": {
            "text": session.display_text.snapshot(),
            "kind": session.model.lcd_kind,
            "generation": int(lcd.generation),
            "display_on": bool(lcd.display_on),
            "sleep_out": bool(lcd.sleep_out),
            "madctl": int(lcd.madctl),
            "colmod": int(lcd.colmod),
            "total_frames": int(lcd.total_frames),
            "total_pixels": int(lcd.total_pixels),
            "command_count": int(lcd.command_count),
            "invalid_writes": int(lcd.invalid_writes),
            **(
                {
                    "page": int(lcd._page),
                    "col": int(lcd._col),
                    "contrast": int(lcd.contrast),
                    "pending_cmd": lcd._pending_cmd,
                    "shift": int(lcd._shift),
                    "bits": int(lcd._bits),
                }
                if hasattr(lcd, "_page")
                else {
                    "x0": int(lcd._x0),
                    "y0": int(lcd._y0),
                    "x1": int(lcd._x1),
                    "y1": int(lcd._y1),
                    "cx": int(lcd._cx),
                    "cy": int(lcd._cy),
                    "cmd": int(lcd._cmd),
                    "params": _bytes_to_hex(lcd._params),
                    "in_ramwr": bool(lcd._in_ramwr),
                    "ramwr_pixels": int(lcd._ramwr_pixels),
                    "ramwr_expected": int(lcd._ramwr_expected),
                }
            ),
        },
        "rtc": {
            "start": rtc.start.isoformat(),
            "epoch_ms": int(rtc.epoch_ms),
            "last_second": int(rtc.last_second),
            "_last_second": int(rtc._last_second),
            "scl": int(rtc._scl),
            "sda": int(rtc._sda),
            "in_slave_drive": bool(rtc._in_slave_drive),
            "state": rtc._state.name,
            "bit_count": int(rtc._bit_count),
            "shift_reg": int(rtc._shift_reg),
            "rw": int(rtc._rw),
            "expect_reg_addr": bool(rtc._expect_reg_addr),
            "reg_addr": int(rtc._reg_addr),
            "tx_byte": int(rtc._tx_byte),
            "master_ack": bool(rtc._master_ack),
            "regs": _bytes_to_hex(rtc._regs),
            "read_snapshot": {str(k): int(v) for k, v in rtc._read_snapshot.items()},
            "pending_time": {str(k): int(v) for k, v in rtc._pending_time.items()},
        },
        "audio": {
            "rate": int(audio.rate),
            "channels": int(audio.channels),
            "frames_consumed": int(audio.frames_consumed),
            "frames_dropped": int(audio.frames_dropped),
            "fraction": int(audio._fraction),
            "mic_pcm": b"".join(struct.pack("<hh", *pair) for pair in audio._rx_samples).hex(),
            "dsp_pcm": b"".join(struct.pack("<h", sample) for sample in audio._dsp_samples).hex(),
            "dsp_frames_consumed": audio.dsp_frames_consumed,
            "rx_peak": audio.rx_peak,
            "rx_frames_produced": int(audio.rx_frames_produced),
            "rx_mic_frames_consumed": int(audio.rx_mic_frames_consumed),
            "rx_frames_dropped": int(audio.rx_frames_dropped),
            "rx_fraction": int(audio._rx_fraction),
            "apply_codec_gain": bool(audio.apply_codec_gain),
            "ssi_cr": int(audio._ssi_cr),
            "ssi_sr": int(audio._ssi_sr),
            "ssi_fcr": int(audio._ssi_fcr),
            "ssi_fsr": int(audio._ssi_fsr),
            "ssi_tdr": int(audio._ssi_tdr),
            "ssi_rdr": int(audio._ssi_rdr),
            "ssi_tdmr": int(audio._ssi_tdmr),
            "dmac0": _capture_dma(audio.dmac0),
            "dma_tx": _capture_dma(audio._dma_tx),
            "dma_rx": _capture_dma(audio._dma_rx),
            "dac_dadr0": int(audio._dac_dadr0),
            "dac_dadr1": int(audio.backlight_dac),
            "dac_dacr": int(audio._dac_dacr),
            "cmstr0": int(audio._cmstr0),
            "cmt1_cmcr": int(audio._cmt1_cmcr),
            "cmt1_cmcnt": int(audio._cmt1_cmcnt),
            "cmt1_cmcor": int(audio._cmt1_cmcor),
            "dmrsr0": int(audio._dmrsr0),
            "cmt1_running": bool(audio._cmt1_running),
            "beep_active": bool(audio._beep_active),
            "beep_phase": float(audio._beep_phase),
            "beep_phase_inc": float(audio._beep_phase_inc),
            "beep_elapsed": int(audio._beep_elapsed),
            "beep_attack": int(audio._beep_attack),
            "beeps_played": int(audio.beeps_played),
            "stream_started": bool(audio._stream_started),
            "silence_tail": int(audio._silence_tail),
        },
    }


def save_snapshot_bytes(session: EmuMachine) -> bytes:
    """Serialize *session* into a compressed ZIP snapshot byte string."""
    with session.lock:
        manifest = build_manifest(session)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"))
            for key, chip in session.chips.items():
                zf.writestr(f"chips/{key}.bin", chip.snapshot_data())
            zf.writestr("ram_low.bin", session.mem.ram_low)
            zf.writestr("ram_high.bin", session.mem.ram_high)
            zf.writestr("ext_ram.bin", session.mem.ext_ram)
            zf.writestr("eeprom.bin", session.eeprom)
            zf.writestr("lcd_gram.bin", session.lcd._gram)
            if session.audio._pending:
                zf.writestr("audio_pending.bin", session.audio._pending)
        return buf.getvalue()


def save_snapshot_file(session: EmuMachine, path: Path | str) -> Path:
    """Write a snapshot of *session* to *path* atomically via temp replacement."""
    return write_snapshot_file(path, save_snapshot_bytes(session))


def write_snapshot_file(path: Path | str, data: bytes) -> Path:
    """Atomically replace the target with an already encoded archive."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return target


def _verify_images(session: EmuMachine, images: dict[str, Any], mutable: set[str]) -> None:
    checks = (
        ("主控 ROM", session.rom, images.get("rom_size"), images.get("rom_sha256")),
        ("外部并行 NOR", session.ext_flash, images.get("ext_flash_size"), images.get("ext_flash_sha256")),
        ("DSP ROM", session.dsp_rom, images.get("dsp_rom_size"), images.get("dsp_rom_sha256")),
    )
    for key, (label, blob, exp_size, exp_sha) in zip(("rx-code","parallel","spi"), checks):
        if key in mutable and len(blob) == exp_size:
            continue
        if exp_size != len(blob) or exp_sha != _sha256_hex(blob):
            raise SnapshotError(
                f"快照{label}与当前固件镜像不匹配 "
                f"(快照: size={exp_size}, sha256={str(exp_sha)[:12]}; "
                f"当前: size={len(blob)}, sha256={_sha256_hex(blob)[:12]})"
            )


def apply_snapshot(
    session: EmuMachine,
    manifest: dict[str, Any],
    blobs: dict[str, bytes],
    *,
    verify_rom: bool = True,
) -> None:
    """Restore *session* state from parsed *manifest* and binary *blobs*."""
    if manifest.get("format") != SNAPSHOT_FORMAT:
        raise SnapshotError(f"不支持的快照格式: {manifest.get('format')!r}")
    if manifest.get("version") != SNAPSHOT_VERSION:
        raise SnapshotError(f"不支持的快照版本: {manifest.get('version')!r}")
    if verify_rom:
        mutable = set(manifest.get("writeback", ())) & session.mounts.outputs.keys() & manifest.get("chips", {}).keys()
        _verify_images(session, manifest.get("images", {}), mutable)

    sess_d = manifest["session"]
    mem_d = manifest["memory"]
    cpu_d = manifest["cpu"]
    sys_d = manifest["system"]
    icu_d = manifest["icu"]
    tmr_d = manifest["timers"]
    gpio_d = manifest["gpio"]
    spi_d = manifest["spiflash"]
    dsp_d = manifest["dsp"]
    adc_d = manifest["adc"]
    sub_d = manifest["subcpu"]
    kp_d = manifest["keypad"]
    eep_d = manifest["eeprom_dev"]
    lcd_d = manifest["lcd"]
    rtc_d = manifest["rtc"]
    aud_d = manifest["audio"]

    # Validate binary blob lengths before mutating session state.
    ram_low = blobs["ram_low.bin"]
    ram_high = blobs["ram_high.bin"]
    ext_ram = blobs["ext_ram.bin"]
    eeprom_bin = blobs["eeprom.bin"]
    lcd_gram = blobs["lcd_gram.bin"]
    audio_pending = blobs.get("audio_pending.bin", b"")

    if len(ram_low) != len(session.mem.ram_low):
        raise SnapshotError("ram_low.bin 大小不匹配")
    if len(ram_high) != len(session.mem.ram_high):
        raise SnapshotError("ram_high.bin 大小不匹配")
    legacy_psram = not session.model.has_psram and len(ext_ram) == session.mem.EXT_RAM_SIZE
    if (legacy_psram or len(ext_ram) == 0x800000) and not any(ext_ram[len(session.mem.ext_ram):]):
        ext_ram = ext_ram[:len(session.mem.ext_ram)]
    if len(ext_ram) != len(session.mem.ext_ram):
        raise SnapshotError("ext_ram.bin 大小不匹配")
    if len(eeprom_bin) != EEPROM_SIZE:
        raise SnapshotError("eeprom.bin 大小不匹配")
    if len(lcd_gram) != len(session.lcd._gram):
        raise SnapshotError("lcd_gram.bin 大小不匹配")
    if len(cpu_d["r"]) != 16:
        raise SnapshotError("CPU 寄存器数量无效")

    if "chips" in manifest:
        if set(manifest["chips"]) != session.chips.keys():
            raise SnapshotError("快照与当前挂载的芯片集合不同")
        for key in manifest["chips"]:
            if key not in session.chips or len(blobs[f"chips/{key}.bin"]) != len(session.chips[key].data):
                raise SnapshotError(f"快照芯片与当前挂载不匹配：{key}")
        for key, written in manifest["chips"].items():
            chip = session.chips[key]
            chip.restore(blobs[f"chips/{key}.bin"])
            chip.written = int(written)
            chip.reads = int(manifest.get("chip_reads", {}).get(key, 0))
        session.mem.refresh_code(0x200000, 0x200000)
        faci = session.mem.faci
        faci_d = manifest.get("faci")
        if faci is not None and faci_d is not None:
            for key in ("mode", "protect", "start", "end", "pending", "blank", "error"):
                setattr(faci, key, faci_d[key])
            for key, default in (
                ("fprotr", 0), ("fcurame", 0), ("fcpsr", 0),
                ("freg_e0", 0), ("fpckar", 0), ("fastat", 0), ("fcu_loaded", False),
            ):
                setattr(faci, key, faci_d.get(key, default))
            if "fcu_ram" in faci_d:
                _copy_into_bytearray(
                    faci.fcu_ram,
                    _hex_to_bytes(faci_d["fcu_ram"], expected_len=len(faci.fcu_ram), name="faci.fcu_ram"),
                    "faci.fcu_ram",
                )
            else:
                faci.fcu_ram[:] = bytes(len(faci.fcu_ram))
    if session.mem.nor is not None:
        state = manifest.get("nor")
        data = session.ext_flash[nor.START:nor.END] if state is None else bytes.fromhex(state["data"])
        if len(data) != nor.END - nor.START:
            raise SnapshotError("NOR 图片区大小不匹配")
        session.mem.nor.programmed = int((state or {}).get("programmed", 0))
        session.mem.nor.erases = int((state or {}).get("erases", 0))
        session.mem.nor.pending = [] if state is None else [(int(a), int(v)) for a, v in state["pending"]]
        session.mem.ext_flash[nor.START:nor.END] = data

    # Apply memory & EEPROM.
    _copy_into_bytearray(session.mem.ram_low, ram_low, "ram_low.bin")
    _copy_into_bytearray(session.mem.ram_high, ram_high, "ram_high.bin")
    _copy_into_bytearray(session.mem.ext_ram, ext_ram, "ext_ram.bin")
    _copy_into_bytearray(session.eeprom, eeprom_bin, "eeprom.bin")
    session.mem.current_tick = int(mem_d["current_tick"])
    session.mem._progress_epoch = int(mem_d["progress_epoch"])
    session.mem.unmapped_accesses = [(str(op), int(a), int(v)) for op, a, v in mem_d["unmapped_accesses"]]
    session.mem.invalid_accesses = [(str(op), int(a), int(s), int(v)) for op, a, s, v in mem_d["invalid_accesses"]]

    # Apply session metadata.
    session.seq = int(sess_d["seq"])
    session.ticks = int(sess_d["ticks"])
    session.exec_wall_ms = float(sess_d["exec_wall_ms"])
    session.status = str(sess_d["status"])
    session.firmware_warning = sess_d.get("firmware_warning")
    if "active_keys" in sess_d:
        session._active_keys = {str(k) for k in sess_d["active_keys"]}
    else:
        session._active_keys = {str(sess_d["active_key"])} if sess_d.get("active_key") else set()
    if "pressed_keys" in sess_d:
        session._pressed_keys = {str(k) for k in sess_d["pressed_keys"]}
    else:
        session._pressed_keys = {str(sess_d["pressed_key"])} if sess_d.get("pressed_key") else set()
    raw_events = sess_d["key_events"]
    session._key_events = deque(
        (int(ev[0]), ev[1], bool(ev[2])) if len(ev) == 3 else (int(ev[0]), ev[1], ev[1] is not None)
        for ev in raw_events
    )
    raw_ready = sess_d["key_ready"]
    session._key_ready = {str(k): int(v) for k, v in raw_ready.items()} if isinstance(raw_ready, dict) else {}
    raw_held = sess_d.get("held_keys")
    session._held_keys = {str(k): int(v) for k, v in raw_held.items()} if isinstance(raw_held, dict) else {}
    session._encoders = [int(x) for x in sess_d["encoders"]]
    session._encoder_events = deque((int(t), int(i), int(d)) for t, i, d in sess_d["encoder_events"])
    session._stall_anchor = sess_d["stall_anchor"]
    session._stall_lo = int(sess_d["stall_lo"])
    session._stall_hi = int(sess_d["stall_hi"])
    session._stall_ticks = int(sess_d["stall_ticks"])
    session._deep_standby = bool(sess_d.get("deep_standby", False))
    session._deep_wake_pending = bool(sess_d.get("deep_wake_pending", False))
    session._png = None
    session._png_key = None

    # Apply CPU state.
    cpu = session.cpu
    cpu.r = [int(x) for x in cpu_d["r"]]
    cpu.pc = int(cpu_d["pc"])
    cpu.psw = int(cpu_d["psw"])
    cpu.isp = int(cpu_d["isp"])
    cpu.usp = int(cpu_d["usp"])
    cpu.intb = int(cpu_d["intb"])
    cpu.bpsw = int(cpu_d["bpsw"])
    cpu.bpc = int(cpu_d["bpc"])
    cpu.fintv = int(cpu_d["fintv"])
    cpu.fpsw = int(cpu_d["fpsw"])
    cpu.acc = int(cpu_d["acc"])
    cpu.waiting = bool(cpu_d["waiting"])
    cpu.steps = int(cpu_d["steps"])
    cpu.breakpoints = {int(bp) for bp in cpu_d["breakpoints"]}
    cpu.reschedule_requested = bool(cpu_d["reschedule_requested"])

    # Apply SystemController.
    system = session.system
    for field in (
        "syscr0", "syscr1", "mstpcra", "mstpcrb", "mstpcrc", "mstpcrd",
        "sckcr", "sckcr2", "sckcr3", "pllcr", "pllcr2", "mosccr", "sosccr",
        "lococr", "ilococr", "hococr", "rstsr2", "rstsr0", "rstsr1",
        "prcr", "software_resets",
    ):
        setattr(system, field, int(sys_d[field]))
    if "moscwtcr" in sys_d:
        system.moscwtcr = int(sys_d["moscwtcr"])
        system.mofcr = int(sys_d.get("mofcr", 0))
    else:
        # Older snapshots stored MOSCWTCR under the legacy "mofcr" key.
        system.moscwtcr = int(sys_d.get("mofcr", 0))
        system.mofcr = 0
    system.sbycr = int(sys_d.get("sbycr", 0x8000 if sess_d.get("deep_standby") else 0)) & 0xFFFF
    system.hocopcr = int(sys_d.get("hocopcr", 0))
    system.volsr = int(sys_d.get("volsr", 0))
    system.dpsbycr = int(sys_d.get("dpsbycr", 0))
    system.dpsier[:] = _hex_to_bytes(sys_d.get("dpsier", "00000000"), expected_len=4, name="dpsier")
    system.dpsifr[:] = _hex_to_bytes(sys_d.get("dpsifr", "00000000"), expected_len=4, name="dpsifr")
    system.dpsiegr[:] = _hex_to_bytes(sys_d.get("dpsiegr", "00000000"), expected_len=4, name="dpsiegr")
    system.rstsr0_lp = int(sys_d.get("rstsr0_lp", 0x01))
    system.rstsr1_lp = int(sys_d.get("rstsr1_lp", 0))

    # Apply ICU.
    icu = session.icu
    _copy_into_bytearray(icu.ir, _hex_to_bytes(icu_d["ir"], expected_len=len(icu.ir), name="icu.ir"), "icu.ir")
    _copy_into_bytearray(icu.ier, _hex_to_bytes(icu_d["ier"], expected_len=len(icu.ier), name="icu.ier"), "icu.ier")
    _copy_into_bytearray(icu.ipr, _hex_to_bytes(icu_d["ipr"], expected_len=len(icu.ipr), name="icu.ipr"), "icu.ipr")
    _copy_into_bytearray(icu.dmrsr, _hex_to_bytes(icu_d["dmrsr"], expected_len=len(icu.dmrsr), name="icu.dmrsr"), "icu.dmrsr")
    _copy_into_bytearray(icu._dmrsr_raw, _hex_to_bytes(icu_d["dmrsr_raw"], expected_len=len(icu._dmrsr_raw), name="icu.dmrsr_raw"), "icu.dmrsr_raw")
    _copy_into_bytearray(icu.irqcr, _hex_to_bytes(icu_d["irqcr"], expected_len=len(icu.irqcr), name="icu.irqcr"), "icu.irqcr")
    _copy_into_bytearray(icu.irqflte, _hex_to_bytes(icu_d["irqflte"], expected_len=len(icu.irqflte), name="icu.irqflte"), "icu.irqflte")
    _copy_into_bytearray(icu.irqfltc, _hex_to_bytes(icu_d["irqfltc"], expected_len=len(icu.irqfltc), name="icu.irqfltc"), "icu.irqfltc")
    icu.delivered = [int(x) for x in icu_d["delivered"]]
    icu.sync_route_cache()

    # Apply TimerUnit.
    timers = session.timers
    timers._last_steps = int(tmr_d["last_steps"])
    if "tmr01" in tmr_d:
        timers._tmr.regs[:] = _hex_to_bytes(tmr_d["tmr01"], expected_len=12, name="tmr01")
    elif icu.is_enabled(timers._tmr.VECTOR):
        # Older snapshots did not capture the power monitor timer. Recover
        # the paired mode configured by the guest, starting a fresh period.
        timers._tmr.regs[:] = bytes.fromhex("4848 e0f0 16e2 0000 0000 180d")
    else:
        timers._tmr.regs[:] = bytes(12)
    timers._tmr.rem = int(tmr_d.get("tmr01_rem", 0))
    timers._tstr = int(tmr_d["tstr"])
    timers._tsyr = int(tmr_d["tsyr"])
    for ch, src in zip(timers._cmt, tmr_d["cmt"], strict=True):
        ch.cmcr = int(src["cmcr"])
        ch.cmcnt = int(src["cmcnt"])
        ch.cmcor = int(src["cmcor"])
        ch.running = bool(src["running"])
        ch.rem = int(src["rem"])
    for ch, src in zip(timers._tpu, tmr_d["tpu"], strict=True):
        ch.tcr = int(src["tcr"])
        ch.tmdr = int(src["tmdr"])
        ch.tior = int(src["tior"])
        ch.tiorl = int(src["tiorl"])
        ch.tier = int(src["tier"])
        ch.tsr = int(src["tsr"])
        ch.tcnt = int(src["tcnt"])
        ch.tgra = int(src["tgra"])
        ch.tgrb = int(src["tgrb"])
        ch.tgrc = int(src["tgrc"])
        ch.tgrd = int(src["tgrd"])
        ch.running = bool(src["running"])
        ch.rem = int(src["rem"])
    cmtw_d = tmr_d["cmtw"]
    for field in (
        "cmwstr", "cmwcr", "cmwior", "cmwcnt", "cmwcor",
        "cmwicr0", "cmwicr1", "cmwocr0", "cmwocr1", "rem",
    ):
        setattr(timers._cmtw, field, int(cmtw_d[field]))
    timers.rebuild_caches()

    # Apply GPIO (direct copy without firing watchers).
    if "utc_epoch" in manifest:
        session.utc_epoch = datetime.fromisoformat(manifest["utc_epoch"])
    power = manifest.get("power", sub_d)
    if session.power is not None and power is not None:
        if "battery_type" in power:
            session.power.set_power(**{k: power[k] for k in session.power.power_state()}, notify=False)
        else:
            session.power.set_power(power.get("power_source", "external"), power.get("power_mv"), notify=False)
    gpio = session.gpio
    for attr, key in (
        ("pdr", "pdr"), ("podr", "podr"), ("pmr", "pmr"), ("odr", "odr"),
        ("pcr", "pcr"), ("dscr", "dscr"), ("ext_mask", "ext_mask"),
        ("ext_drive", "ext_drive"), ("default_pull", "default_pull"),
        ("_od_mask", "od_mask"),
    ):
        buf = getattr(gpio, attr)
        _copy_into_bytearray(buf, _hex_to_bytes(gpio_d[key], expected_len=len(buf), name=f"gpio.{key}"), f"gpio.{key}")

    session.mem.nor_page = (gpio.read_port(16) >> 4) & 1
    # Apply ScifaSpiFlash.
    spiflash = session.spiflash
    spiflash.page[:] = bytes.fromhex(spi_d.get("page", ""))
    spiflash.page_index = int(spi_d.get("page_index", 0))
    spiflash._smr = int(spi_d["smr"])
    spiflash._brr = int(spi_d["brr"])
    spiflash._scr = int(spi_d["scr"])
    spiflash._fcr = int(spi_d["fcr"])
    spiflash._sptr = int(spi_d["sptr"])
    spiflash._lsr = int(spi_d["lsr"])
    spiflash._spmr = int(spi_d["spmr"])
    spiflash._rdf = bool(spi_d["rdf"])
    spiflash._rx_queue = deque(int(x) for x in spi_d["rx_queue"])
    spiflash._cs_active = bool(spi_d["cs_active"])
    spiflash._status_reg = int(spi_d["status_reg"])
    spiflash._reset_enable = bool(spi_d["reset_enable"])
    spiflash._cmd = spi_d["cmd"]
    spiflash._addr_bytes = [int(x) for x in spi_d["addr_bytes"]]
    spiflash._read_addr = int(spi_d["read_addr"])
    spiflash._rdid_index = int(spi_d["rdid_index"])

    # Apply DspSerial.
    dsp = session.dsp
    if hasattr(dsp, "restore"):
        dsp.restore(dsp_d)
    else:
        _copy_into_bytearray(dsp._registers, _hex_to_bytes(dsp_d["registers"], expected_len=len(dsp._registers), name="dsp.registers"), "dsp.registers")
        dsp._position = int(dsp_d["position"])

    # Apply S12AdController.
    adc = session.adc
    for idx, reg_hex in enumerate(adc_d["regs"]):
        _copy_into_bytearray(adc._regs[idx], _hex_to_bytes(reg_hex, expected_len=len(adc._regs[idx]), name=f"adc.regs[{idx}]"), f"adc.regs[{idx}]")
    adc._channels = [[int(v) for v in unit] for unit in adc_d["channels"]]
    rf = manifest.get("rf", {})
    session.rf.connect(session)
    if session.rf.pll and rf.get("pll") is not None:
        try:
            session.rf.pll.restore(rf["pll"])
        except ValueError as exc:
            raise SnapshotError(str(exc)) from exc
    tuned = rf.get("tuned_hz", [0, 0])
    if not isinstance(tuned, list) or len(tuned) != 2 or any(type(f) is not int or not 0 <= f <= 0xFFFFFFFF for f in tuned):
        raise SnapshotError("无效的接收频率")
    steps = rf.get("scan_steps", [0, 0])
    changed = rf.get("changed_ticks", [0, 0])
    for pair, limit in ((steps, 3), (changed, session.ticks)):
        if not isinstance(pair, list) or len(pair) != 2 or any(type(v) is not int or not 0 <= v <= limit for v in pair):
            raise SnapshotError("无效的射频调谐记录")
    session.rf.tuned = tuned.copy()
    session.rf.steps = steps.copy()
    session.rf.changed = changed.copy()
    session.rf.configure(rf.get("signals", []))
    adc.conversions = int(adc_d["conversions"])
    unit_convs = adc_d.get("unit_conversions")
    if isinstance(unit_convs, list) and len(unit_convs) == 2:
        adc.unit_conversions = [int(v) for v in unit_convs]
    else:
        adc.unit_conversions = [adc.conversions, 0]

    if "power" not in manifest and session.model.adc_power is not None:
        # Older direct-input snapshots saved floating PLL pins and unconnected ADC defaults.
        session.model.install_inputs(gpio, adc)
        session.power = session.model.adc_power.connect(adc, gpio)
        session.power.set_power(notify=False)

    if manifest.get("sdhi") is not None:
        session.sdhi.restore(manifest["sdhi"])
    if manifest.get("gps") is not None and session.gps is not None:
        session.gps.restore(manifest["gps"])
    if manifest.get("bluetooth") is not None and session.bluetooth is not None:
        session.bluetooth.restore(manifest["bluetooth"])
    if manifest.get("usb") is None:
        session.usb.reset()
    else:
        session.usb.restore(manifest["usb"])
    if manifest.get("codec") is None:
        session.codec.restore(type(session.codec)().snapshot())
    else:
        session.codec.restore(manifest["codec"])
    session.accessory.restore(manifest.get("accessory") or {})

    # Apply SubCpuDevice.
    subcpu = session.subcpu
    if subcpu is not None and sub_d is not None:
        subcpu.connected = bool(sub_d["connected"])
        subcpu.encoders = [int(x) for x in sub_d["encoders"]]
        subcpu.key_columns = int(sub_d["key_columns"])
        subcpu.mic_ptt_pressed = bool(sub_d.get("mic_ptt_pressed", False))
        subcpu.tx_frames = int(sub_d["tx_frames"])
        subcpu.rx_frames = int(sub_d["rx_frames"])
        subcpu.last_tx_frame = _hex_to_bytes(sub_d["last_tx_frame"], name="subcpu.last_tx_frame")
        subcpu._ack_level = int(sub_d["ack_level"])
        subcpu._miso_level = int(sub_d["miso_level"])
        subcpu._tx_active = bool(sub_d["tx_active"])
        subcpu._tx_bit_idx = int(sub_d["tx_bit_idx"])
        subcpu._tx_cur_byte = int(sub_d["tx_cur_byte"])
        subcpu._tx_frame = bytearray(_hex_to_bytes(sub_d["tx_frame"], name="subcpu.tx_frame"))
        if "tx_regs" in sub_d:
            _copy_into_bytearray(
                subcpu._tx_regs,
                _hex_to_bytes(sub_d["tx_regs"], expected_len=len(subcpu._tx_regs), name="subcpu.tx_regs"),
                "subcpu.tx_regs",
            )
        else:
            subcpu._tx_regs[:] = bytes(len(subcpu._tx_regs))
        subcpu._rx_queue = deque(_hex_to_bytes(item, name="subcpu.rx_queue") for item in sub_d["rx_queue"])
        subcpu._rx_active = bool(sub_d["rx_active"])
        subcpu._rx_cur_frame = _hex_to_bytes(sub_d["rx_cur_frame"], name="subcpu.rx_cur_frame")
        subcpu._rx_byte_idx = int(sub_d["rx_byte_idx"])
        subcpu._rx_bit_idx = int(sub_d["rx_bit_idx"])

    # Apply the model-specific keypad state.
    keypad = session.keypad
    if keypad is not None and kp_d is not None:
        keypad.restore(kp_d)
        if subcpu is not None:
            subcpu.ptt_pressed = "PTT" in keypad.pressed_keys
            subcpu.mic_ptt_pressed = ("MIC_PTT" in keypad.pressed_keys) or keypad.external_mic_ptt

    # Apply Eeprom24xxDevice.
    eeprom_dev = session.eeprom_dev
    eeprom_dev.reads = int(eep_d.get("reads", 0))
    eeprom_dev.writes = int(eep_d["writes"])
    eeprom_dev._state = eeprom_mod._I2cState[eep_d["state"]]
    eeprom_dev._next_state = eeprom_mod._I2cState[eep_d["next_state"]]
    eeprom_dev._shift_reg = int(eep_d["shift_reg"])
    eeprom_dev._bit_count = int(eep_d["bit_count"])
    eeprom_dev._tx_byte = int(eep_d["tx_byte"])
    eeprom_dev._bank = int(eep_d["bank"])
    eeprom_dev._addr_hi = int(eep_d["addr_hi"])
    eeprom_dev._phys_addr = int(eep_d["phys_addr"])
    eeprom_dev._page_base = int(eep_d["page_base"])
    eeprom_dev._page_offset = int(eep_d["page_offset"])
    eeprom_dev._write_buf = [(int(a), int(b)) for a, b in eep_d["write_buf"]]
    eeprom_dev._ack_sampled = bool(eep_d["ack_sampled"])
    eeprom_dev._master_acked = bool(eep_d["master_acked"])
    eeprom_dev._in_slave_drive = bool(eep_d["in_slave_drive"])
    eeprom_dev._slave_driving_low = bool(eep_d["slave_driving_low"])

    # Apply LcdController.
    lcd = session.lcd
    _copy_into_bytearray(lcd._gram, lcd_gram, "lcd_gram.bin")
    lcd._dirty = True
    lcd._committed_dirty = False
    lcd._cached_frame = lcd.frame_bytes()
    lcd._committed_frame = lcd._cached_frame
    lcd.generation = int(lcd_d["generation"])
    lcd.committed_generation = lcd.generation
    lcd.display_on = bool(lcd_d["display_on"])
    lcd.sleep_out = bool(lcd_d["sleep_out"])
    lcd.madctl = int(lcd_d["madctl"])
    lcd.colmod = int(lcd_d["colmod"])
    if hasattr(lcd, "_page"):
        lcd._page = int(lcd_d["page"])
        lcd._col = int(lcd_d["col"])
        lcd.contrast = int(lcd_d["contrast"])
        lcd._pending_cmd = lcd_d["pending_cmd"]
        lcd._shift = int(lcd_d["shift"])
        lcd._bits = int(lcd_d["bits"])
    else:
        lcd._x0 = int(lcd_d["x0"])
        lcd._y0 = int(lcd_d["y0"])
        lcd._x1 = int(lcd_d["x1"])
        lcd._y1 = int(lcd_d["y1"])
        lcd._cx = int(lcd_d["cx"])
        lcd._cy = int(lcd_d["cy"])
        lcd._cmd = int(lcd_d["cmd"])
        lcd._params = bytearray(_hex_to_bytes(lcd_d["params"], name="lcd.params"))
        lcd._in_ramwr = bool(lcd_d["in_ramwr"])
        lcd._ramwr_pixels = int(lcd_d["ramwr_pixels"])
        lcd._ramwr_expected = int(lcd_d["ramwr_expected"])
    session.display_text.restore(lcd_d.get("text", [[], []]))
    lcd.total_frames = int(lcd_d["total_frames"])
    lcd.total_pixels = int(lcd_d["total_pixels"])
    lcd.command_count = int(lcd_d["command_count"])
    lcd.invalid_writes = int(lcd_d["invalid_writes"])

    # Apply CalendarClock.
    rtc = session.rtc
    rtc.start = datetime.fromisoformat(rtc_d["start"])
    rtc.epoch_ms = int(rtc_d["epoch_ms"])
    rtc.last_second = int(rtc_d["last_second"])
    rtc._last_second = int(rtc_d["_last_second"])
    rtc._scl = int(rtc_d["scl"])
    rtc._sda = int(rtc_d["sda"])
    rtc._in_slave_drive = bool(rtc_d["in_slave_drive"])
    rtc._state = rtc_mod._I2cState[rtc_d["state"]]
    rtc._bit_count = int(rtc_d["bit_count"])
    rtc._shift_reg = int(rtc_d["shift_reg"])
    rtc._rw = int(rtc_d["rw"])
    rtc._expect_reg_addr = bool(rtc_d["expect_reg_addr"])
    rtc._reg_addr = int(rtc_d["reg_addr"])
    rtc._tx_byte = int(rtc_d["tx_byte"])
    rtc._master_ack = bool(rtc_d["master_ack"])
    _copy_into_bytearray(rtc._regs, _hex_to_bytes(rtc_d["regs"], expected_len=len(rtc._regs), name="rtc.regs"), "rtc.regs")
    rtc._read_snapshot = {int(k): int(v) for k, v in rtc_d["read_snapshot"].items()}
    rtc._pending_time = {int(k): int(v) for k, v in rtc_d["pending_time"].items()}

    # Apply AudioSink.
    audio = session.audio
    audio.rate = int(aud_d["rate"])
    audio.channels = int(aud_d["channels"])
    audio.frames_consumed = int(aud_d["frames_consumed"])
    audio.frames_dropped = int(aud_d["frames_dropped"])
    audio._fraction = int(aud_d["fraction"])
    audio.rx_peak = int(aud_d.get("rx_peak", 0))
    audio.rx_frames_produced = int(aud_d.get("rx_frames_produced", 0))
    audio.rx_mic_frames_consumed = int(aud_d.get("rx_mic_frames_consumed", 0))
    audio.rx_frames_dropped = int(aud_d.get("rx_frames_dropped", 0))
    audio._rx_fraction = int(aud_d.get("rx_fraction", 0))
    audio.apply_codec_gain = bool(aud_d.get("apply_codec_gain", True))
    audio._rx_samples.clear()
    audio.push_mic_pcm(bytes.fromhex(aud_d.get("mic_pcm", "")), channels=2)
    audio.clear_dsp_samples()
    audio.push_dsp_samples([v for v, in struct.iter_unpack("<h", bytes.fromhex(aud_d.get("dsp_pcm", "")))])
    audio.dsp_frames_consumed = int(aud_d.get("dsp_frames_consumed", 0))
    audio._pending = bytearray(audio_pending)
    audio._ssi_cr = int(aud_d["ssi_cr"])
    audio._ssi_sr = int(aud_d["ssi_sr"])
    audio._ssi_fcr = int(aud_d["ssi_fcr"])
    audio._ssi_fsr = int(aud_d["ssi_fsr"])
    audio._ssi_tdr = int(aud_d["ssi_tdr"])
    audio._ssi_rdr = int(aud_d["ssi_rdr"])
    audio._ssi_tdmr = int(aud_d["ssi_tdmr"])
    _restore_dma(audio.dmac0, aud_d["dmac0"])
    _restore_dma(audio._dma_tx, aud_d["dma_tx"])
    _restore_dma(audio._dma_rx, aud_d["dma_rx"])
    audio._dac_dadr0 = int(aud_d["dac_dadr0"])
    audio.backlight_dac = int(aud_d.get("dac_dadr1", 0))
    audio._dac_dacr = int(aud_d["dac_dacr"])
    audio._cmstr0 = int(aud_d["cmstr0"])
    audio._cmt1_cmcr = int(aud_d["cmt1_cmcr"])
    audio._cmt1_cmcnt = int(aud_d["cmt1_cmcnt"])
    audio._cmt1_cmcor = int(aud_d["cmt1_cmcor"])
    audio._dmrsr0 = int(aud_d["dmrsr0"])
    audio._cmt1_running = bool(aud_d["cmt1_running"])
    audio._beep_active = bool(aud_d["beep_active"])
    audio._beep_phase = float(aud_d["beep_phase"])
    audio._beep_phase_inc = float(aud_d["beep_phase_inc"])
    audio._beep_elapsed = int(aud_d["beep_elapsed"])
    audio._beep_attack = int(aud_d["beep_attack"])
    audio.beeps_played = int(aud_d["beeps_played"])
    audio._stream_started = bool(aud_d["stream_started"])
    audio._silence_tail = int(aud_d["silence_tail"])


def load_snapshot_bytes(
    session: EmuMachine,
    data: bytes,
    *,
    verify_rom: bool = True,
) -> dict[str, Any]:
    """Load a compressed ZIP snapshot byte string into *session*."""
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(data), mode="r")
    except zipfile.BadZipFile as exc:
        raise SnapshotError(f"无效的快照压缩包: {exc}") from exc

    with zf_ctx as zf:
        names = set(zf.namelist())
        missing = [name for name in _REQUIRED_BLOBS if name not in names]
        if missing:
            raise SnapshotError(f"快照缺少必要文件: {', '.join(missing)}")
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SnapshotError(f"快照 manifest.json 解析失败: {exc}") from exc
        if not isinstance(manifest, dict):
            raise SnapshotError("快照 manifest.json 必须是 JSON 对象")

        blobs = {name: zf.read(name) for name in _REQUIRED_BLOBS if name != "manifest.json"}
        for key in manifest.get("chips", {}):
            name = f"chips/{key}.bin"
            if key not in PARTS or name not in names or zf.getinfo(name).file_size != PARTS[key].size:
                raise SnapshotError(f"快照芯片数据无效：{key}")
            blobs[name] = zf.read(name)
        if "audio_pending.bin" in names:
            blobs["audio_pending.bin"] = zf.read("audio_pending.bin")

    with session.lock:
        try:
            apply_snapshot(session, manifest, blobs, verify_rom=verify_rom)
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, SnapshotError):
                raise
            raise SnapshotError(f"快照数据格式错误: {exc}") from exc
    return manifest


def load_snapshot_file(
    session: EmuMachine,
    path: Path | str,
    *,
    verify_rom: bool = True,
) -> dict[str, Any]:
    """Load a snapshot file from *path* into *session*."""
    target = Path(path)
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise SnapshotError(f"无法读取快照文件 {target}: {exc}") from exc
    return load_snapshot_bytes(session, data, verify_rom=verify_rom)
