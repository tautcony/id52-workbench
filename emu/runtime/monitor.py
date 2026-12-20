"""Side-effect-free views of emulator devices and adjustable board inputs."""

from dataclasses import asdict
from datetime import datetime

from emu.core.storage import PARTS
from emu.hardware.board.keypad import ALL_KEY_NAMES
from emu.hardware.onchip.adc import NUM_CHANNELS
from emu.runtime.screen import screen_state
from emu.utils.firmware import firmware_identity


def integer(payload, field, low, high):
    value = payload.get(field)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} 应为 {low} 到 {high} 之间的整数")
    return value


def configure(session, payload):
    kind = payload["type"]
    if kind == "rf":
        session.rf.configure(payload.get("signals"))
    elif kind == "adc":
        session.adc.set_channel(integer(payload, "unit", 0, 1),
                                integer(payload, "channel", 0, NUM_CHANNELS - 1),
                                integer(payload, "value", 0, 4095))
    elif kind == "gpio":
        level = payload.get("level")
        if "level" not in payload or level is not None and (type(level) is not int or level not in (0, 1)):
            raise ValueError("level 必须为 0、1 或 null")
        session.gpio.set_external_input(integer(payload, "port", 0, 18),
                                        integer(payload, "pin", 0, 7), level)
    elif kind == "rtc":
        time = datetime.fromisoformat(str(payload.get("time", "")))
        if time.tzinfo is not None or not 2000 <= time.year <= 2099:
            raise ValueError("RTC 需要 2000–2099 年的本地时间")
        session.rtc.write(bytes.fromhex(time.strftime("%y%m%d0%w%H%M%S")), session.ticks)
    elif kind == "power":
        if session.power is None:
            raise ValueError(f"{session.model.name} 无电源控制")
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        legacy = "source" in fields
        allowed = {"source", "mv"} if legacy else session.power.power_state().keys()
        if not fields or fields.keys() - allowed or any(v is None for v in fields.values()):
            raise ValueError("无效电源参数")
        session.power.set_power(**fields, notify=session.ticks > 0)
    elif kind == "gps":
        if session.gps is None:
            raise ValueError(f"{session.model.name} 无 GPS 设备")
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        allowed = {"enabled", "fix", "lat", "lon", "alt_m", "speed_knots", "course_deg", "satellites", "nmea"}
        if not fields or fields.keys() - allowed:
            raise ValueError("无效 GPS 参数")
        session.gps.configure(**fields)
    elif kind == "bluetooth":
        if session.bluetooth is None:
            raise ValueError(f"{session.model.name} 无蓝牙设备")
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        allowed = {"enabled", "version", "bd_addr", "device_name", "raw_frame", "civ"}
        if not fields or fields.keys() - allowed:
            raise ValueError("无效蓝牙参数")
        session.bluetooth.configure(**fields)
    elif kind == "dsp":
        if not hasattr(session.dsp, "configure"):
            raise ValueError(f"{session.model.name} DSP 不支持运行时配置")
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        allowed = {
            "action", "band", "my", "my_ext", "ur", "rpt1", "rpt2",
            "flags", "message", "ambe_frames", "duration_ms", "crc_error",
        }
        if not fields or fields.keys() - allowed:
            raise ValueError("无效 DSP 参数")
        session.dsp.configure(**fields)
    elif kind == "usb":
        if getattr(session, "usb", None) is None:
            raise ValueError(f"{session.model.name} 无 USB 设备")
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        allowed = {"connected", "bus_reset", "civ", "bulk_out", "pipe", "epnum"}
        if not fields or fields.keys() - allowed:
            raise ValueError("无效 USB 参数")
        session.usb.configure(**fields)
    elif kind == "audio":
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        allowed = {
            "action", "frequency_hz", "duration_ms", "amplitude",
            "pcm_hex", "pcm_base64", "samples", "channels", "apply_codec_gain",
        }
        if not fields or fields.keys() - allowed:
            raise ValueError("无效音频参数")
        session.audio.configure(**fields)
    elif kind == "accessory":
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        allowed = {"preset", "sp_plugged", "mic_plugged", "mic_ptt"}
        if not fields or fields.keys() - allowed:
            raise ValueError("无效外接附件参数")
        session.accessory.configure(**fields, notify=session.ticks > 0)
    else:
        raise ValueError("未知硬件输入")


def read_memory(session, address, length):
    """Only plain RAM is readable. MMIO reads may acknowledge an interrupt."""
    if not 1 <= length <= 4096:
        raise ValueError("读取长度应为 1–4096 字节")
    mem = session.mem
    for base, data in ((0, mem.ram_low), (mem.RAM_HIGH_BASE, mem.ram_high), (mem.EXT_RAM_BASE, mem.ext_ram)):
        start = address - base
        if 0 <= start and start + length <= len(data):
            return {"address": hex(address), "length": length,
                    "hex": data[start:start + length].hex(" "), "ticks": session.ticks}
    raise ValueError("读取范围必须完全位于 RAM 内")


def telemetry(session, frame=None):
    cpu, icu, gpio = session.cpu, session.icu, session.gpio
    sub, timers = session.subcpu, session.timers
    nor = session.mem.nor
    sdhi = getattr(session, "sdhi", None)
    sd_card = sdhi.card if sdhi is not None else None
    rom_id = firmware_identity(bytes(session.mem.rom[:0x8028])) if len(session.mem.rom) >= 0x28 else None
    dsp_info = session.dsp.diagnostics() if getattr(session, "dsp", None) is not None else None
    c1_bank1 = None
    if session.model.has_parallel_nor and len(session.mem.rom) >= 0x5445F:
        raw_marker = bytes(session.mem.rom[0x5444F:0x5445F])
        if raw_marker.startswith(b"DX3867 "):
            c1_bank1 = raw_marker[8:16].decode("ascii", "replace").strip() or None
    return {
        "screen": screen_state(session, frame),
        "versions": {
            "firmware": rom_id[0] if rom_id else None,
            "rx": rom_id[1] if rom_id else None,
            "dsp": dsp_info.get("version") if dsp_info else None,
            "bank1_expected": c1_bank1,
        },
        "cpu": {"registers": list(cpu.r), "psw": cpu.psw, "intb": cpu.intb, "waiting": cpu.waiting},
        "irq": [{"vector": v, "enabled": icu.is_enabled(v), "pending": icu.is_pending(v),
                 "priority": icu.priority(v), "delivered": icu.delivered[v]}
                for v in range(256) if icu.is_enabled(v) or icu.is_pending(v) or icu.delivered[v]],
        "timers": {
            "tmr01": timers._tmr.regs.hex(" "),
            "tpu": [{"running": t.running, "counter": t.tcnt, "compare": t.tgra} for t in timers._tpu],
            "cmt": [{"running": t.running, "counter": t.cmcnt, "compare": t.cmcor} for t in timers._cmt],
        },
        "gpio": [{"input": gpio.read_port(i), "output": gpio.podr[i], "direction": gpio.pdr[i],
                  "mask": gpio.ext_mask[i], "drive": gpio.ext_drive[i], "pmr": gpio.pmr[i]} for i in range(19)],
        "rf": session.rf.state(),
        "adc": {
            "channels": [[session.adc.get_channel(u, ch) for ch in range(NUM_CHANNELS)] for u in range(2)],
            "conversions": session.adc.conversions,
            "unit_conversions": list(session.adc.unit_conversions),
            "units": [{"unit": spec.unit, "channels": list(spec.channels)} for spec in session.model.adc_units],
        },
        "lcd": session.lcd.diagnostics(),
        "subcpu": {"connected": False, "tx": 0, "rx": 0, "encoders": list(session._encoders),
                   "pressed": sorted(session.keypad.pressed_keys) if session.keypad is not None else [],
                   "keys": sorted(ALL_KEY_NAMES) if session.keypad is not None else [], "payload": ""}
        if sub is None else {"connected": sub.connected, "tx": sub.tx_frames, "rx": sub.rx_frames,
                   "encoders": list(sub.encoders), "pressed": sorted(session.keypad.pressed_keys),
                   "keys": sorted(ALL_KEY_NAMES), "payload": sub.build_status_payload().hex(" ")},
        "power_adc": asdict(session.model.adc_power) if session.model.adc_power else None,
        "rtc": session.rtc.now(session.ticks).isoformat(),
        "nor": None if nor is None else {
            "size_bytes": 0x1000000,
            "file": nor.path.name if nor.path else (nor.chip.path.name if nor.chip.path else None),
            "programmed": nor.programmed,
            "erases": nor.erases,
            "marker": nor.flash[0xFFFFF0:0x1000000] == b"ICOM INC 2020.07",
            "banks": [nor.flash[end-16:end].decode("ascii", "replace").strip()
                      for end in (0x20000, 0xF00000, 0xFA0000, 0xFC0000)],
        },
        "sd": None if (sd_card is None or sdhi is None) else {
            "size_bytes": len(sd_card.image),
            "blocks": sd_card.blocks,
            "state": sd_card.state,
            "commands": len(sdhi.commands),
            "bus4": sd_card.bus4,
        },
        "gps": None if session.gps is None else session.gps.diagnostics(),
        "bluetooth": None if session.bluetooth is None else session.bluetooth.diagnostics(),
        "dsp": dsp_info,
        "usb": None if getattr(session, "usb", None) is None else session.usb.diagnostics(),
        "codec": None if getattr(session, "codec", None) is None else session.codec.diagnostics(),
        "accessory": None if getattr(session, "accessory", None) is None else session.accessory.diagnostics(),
        "audio": session.audio.diagnostics(),
    }


def storage_bytes(session, key):
    if not session.model.supports_image(key):
        raise KeyError(key)
    if key in ("ic31", "ic32"):
        start = 64 if key == "ic32" else 0
        return b"".join(session.eeprom[i:i+64] for i in range(start, len(session.eeprom), 128))
    if key in session.chips:
        return session.chips[key].data
    mem = session.mem
    return {"rx-ram":mem.ram_low, "rx-high":mem.ram_high, "sram":mem.ext_ram,
            "eeprom":session.eeprom, "lcd":session.lcd._gram}[key]


def storage_map(session):
    rows = []
    for key, part in PARTS.items():
        if key in ("ic31", "ic32") or not session.model.supports_image(key):
            continue
        chip = session.chips.get(key)
        src = session.mounts.sources.get(key)
        output = chip.path.name if chip and chip.path else None
        offset, payload_size = session.model.payload_layout(key, part)
        override = None
        if key in session.mounts.overrides:
            path, length = session.mounts.overrides[key]
            start = session.model.payload_offset(key, part, length)
            override = {"file": path.name, "start": start, "end": start + length - 1}
        owner = session.model.cpu_label if key.startswith("rx-") else part.owner
        rows.append(dict(id=key, owner=owner, name=part.name, size=part.size, mapping=part.mapping,
                         payload=part.payload, offset=offset, payload_size=payload_size, override=override,
                         access=part.access, source=src, output=output,
                         read=chip.reads if chip else None,
                         written=chip.written if chip else 0,
                         present=chip is not None or part.access in ("RAM","I²C")))
    split_names = [p.name for p in session.eeprom_dev.split_paths.values()]
    eeprom_output = session.eeprom_path.name if session.eeprom_path else (
        " + ".join(split_names) + " · 交织" if split_names else None
    )
    sd_card = session.sdhi.card
    mono = session.model.lcd_kind == "id50-mono"
    rows.extend([
        dict(id="eeprom",owner="IC31 + IC32 · GT24C1024",name="EEPROM",size=len(session.eeprom),
             mapping="RX P14/P15 · I²C · 64 B 交织",access="I²C",source=session.mounts.sources.get("eeprom"),
             output=eeprom_output,read=session.eeprom_dev.reads,written=session.eeprom_writes,present=True),
        dict(id="sd",owner="microSD",name="可移除存储",size=len(session.sd_image or b""),
             mapping="RX SDHI ↔ DMAC2 · 512 B 扇区",access="SDHI",present=session.sd_image is not None,
             output=session.sd_path.name if session.sd_path else None,
             read=sd_card.reads if sd_card else 0,written=sd_card.writes if sd_card else 0),
        dict(id="lcd",owner="DS1 · 单色 LCD" if mono else "DS12 · ST7796S",name="LCD GRAM",size=len(session.lcd._gram),
             mapping="RX PORT9 · 128 × 104 单色" if mono else "RX 06000000 · 320 × 280 RGB565 显示区",access="RAM",present=True),
    ])
    return rows
