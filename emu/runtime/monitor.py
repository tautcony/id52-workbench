"""Side-effect-free views of emulator devices and adjustable board inputs."""

from datetime import datetime

from emu.hardware.board.keypad import ALL_KEY_NAMES
from emu.hardware.onchip.adc import NUM_CHANNELS


def integer(payload, field, low, high):
    value = payload.get(field)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} 应为 {low} 到 {high} 之间的整数")
    return value


def configure(session, payload):
    kind = payload["type"]
    if kind == "adc":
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
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        legacy = "source" in fields
        allowed = {"source", "mv"} if legacy else session.subcpu.power_state().keys()
        if not fields or fields.keys() - allowed or any(v is None for v in fields.values()):
            raise ValueError("无效电源参数")
        session.subcpu.set_power(**fields, notify=session.ticks > 0)
    elif kind == "gps":
        fields = {k: v for k, v in payload.items() if k not in ("type", "id")}
        allowed = {"enabled", "fix", "lat", "lon", "alt_m", "speed_knots", "course_deg", "satellites", "nmea"}
        if not fields or fields.keys() - allowed:
            raise ValueError("无效 GPS 参数")
        session.gps.configure(**fields)
    else:
        raise ValueError("未知硬件输入")


def read_memory(session, address, length):
    """Only plain RAM is readable. MMIO reads may acknowledge an interrupt."""
    if not 1 <= length <= 4096:
        raise ValueError("读取长度应为 1–4096 字节")
    mem = session.mem
    for base, data in ((0, mem.ram_low), (mem.EXT_RAM_BASE, mem.ext_ram)):
        start = address - base
        if 0 <= start and start + length <= len(data):
            return {"address": hex(address), "length": length,
                    "hex": data[start:start + length].hex(" "), "ticks": session.ticks}
    raise ValueError("读取范围必须完全位于 RAM 内")


def telemetry(session):
    cpu, icu, gpio = session.cpu, session.icu, session.gpio
    sub, timers = session.subcpu, session.timers
    nor = session.mem.nor
    sdhi = getattr(session, "sdhi", None)
    sd_card = sdhi.card if sdhi is not None else None
    return {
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
                  "mask": gpio.ext_mask[i], "drive": gpio.ext_drive[i]} for i in range(19)],
        "adc": {"channels": [list(c) for c in session.adc._channels], "conversions": session.adc.conversions},
        "lcd": session.lcd.diagnostics(),
        "subcpu": {"connected": sub.connected, "tx": sub.tx_frames, "rx": sub.rx_frames,
                   "encoders": list(sub.encoders), "pressed": sorted(session.keypad.pressed_keys),
                   "keys": sorted(ALL_KEY_NAMES), "payload": sub.build_status_payload().hex(" ")},
        "rtc": session.rtc.now(session.ticks).isoformat(),
        "nor": None if nor is None else {
            "size_bytes": len(nor.flash),
            "file": nor.path.name if nor.path else None,
            "programmed": nor.programmed,
            "erases": nor.erases,
            "marker": nor.flash[-16:] == b"ICOM INC 2020.07",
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
        "gps": session.gps.diagnostics(),
    }
