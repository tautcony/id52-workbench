"""Stdio MCP bridge for one local ID-52 emulator, using its shared HTTP API."""

import json
from http.client import HTTPConnection
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP, Image

from emu.runtime.session import KEY_PRESS_TICKS


def create_server(port: int) -> FastMCP:
    server = FastMCP("ID-52 Emulator")

    def _request_raw(path: str, payload: dict[str, Any] | None = None) -> bytes:
        conn = HTTPConnection("127.0.0.1", port, timeout=120)
        try:
            if payload is None:
                conn.request("GET", "/api/" + path)
            else:
                conn.request("POST", "/api/" + path, json.dumps(payload), {"Content-Type": "application/json"})
            response = conn.getresponse()
            body = response.read()
            if response.status != 200:
                raise ValueError(json.loads(body)["error"])
            return body
        except ConnectionRefusedError as exc:
            raise RuntimeError(f"No emulator listening at 127.0.0.1:{port}") from exc
        finally:
            conn.close()

    def request_json(path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return json.loads(_request_raw(path, payload))

    def action(kind: str, **fields: Any) -> dict[str, Any]:
        state = request_json("action", {"type": kind, **fields})
        devices = state.pop("devices", {})
        state["screen"] = devices.get("screen")
        return state

    @server.tool()
    def screen() -> Image:
        """Capture the current visible LCD as a 320 × 280 PNG. Backlight off produces a black frame."""
        return Image(data=_request_raw("frame.png"), format="png")

    @server.tool()
    def inspect_device(device: Literal["overview", "screen", "cpu", "irq", "timers", "gpio", "adc", "subcpu",
                                       "lcd", "rtc", "power", "audio", "storage", "diagnostics"] = "overview") -> dict[str, Any]:
        """Read live state. Use screen for universal UI layout (kind, source, title, page, lines, items, 1-based cursor, selected, tuned_hz). Subcpu lists valid keys. Diagnostics includes firmware and DSP integrity."""
        if device == "diagnostics":
            return request_json("diagnostics")
        state = request_json("state")
        devices = state.pop("devices")
        if device in devices:
            return {"ticks": state["ticks"], device: devices[device]}
        if device != "overview":
            prefixes = {"power": ("battery_", "external_", "backlight_", "panel_", "power_"),
                        "audio": ("audio_",), "storage": ("eeprom_",)}
            return {k: v for k, v in state.items() if k == "ticks" or k.startswith(prefixes[device])}
        state["screen"] = devices.get("screen")
        return state

    @server.tool()
    def read_memory(address: str, length: int = 16) -> dict[str, Any]:
        """Read 1..4096 bytes in low or external RAM, e.g. address 0x4B23E. No MMIO side effects."""
        return request_json(f"memory?address={int(address, 0)}&length={length}")

    @server.tool()
    def control(command: Literal["run", "pause", "reset", "tick", "steps"], count: int = 1) -> dict[str, Any]:
        """Run continuously, pause, reset, or advance a paused guest by 1..600 ms or 1..5000000 instructions."""
        if command in ("tick", "steps") and not 1 <= count <= (600 if command == "tick" else 5000000):
            raise ValueError("Count out of range")
        return action(command, count=count)

    @server.tool()
    def set_realtime(enabled: bool) -> dict[str, Any]:
        """Limit guest time to 1x wall time or run unrestricted. Starts a new measurement."""
        return action("realtime", enabled=enabled)

    @server.tool()
    def press_key(key: str, ticks: int = KEY_PRESS_TICKS) -> dict[str, Any]:
        """Queue a press and release of one keypad or side key for 1..3000 guest ms, including long PWR presses."""
        if not 1 <= ticks <= 3000:
            raise ValueError("Expected 1..3000 ticks")
        return action("key", key=key, ticks=ticks)

    @server.tool()
    def turn_encoder(encoder: Literal["VOL", "DIAL"], delta: int) -> dict[str, Any]:
        """Queue a turn of one encoder by -16..-1 or 1..16 steps."""
        if not 1 <= abs(delta) <= 16:
            raise ValueError("Expected 1..16 steps in either direction")
        return action("encoder", encoder=encoder, delta=delta)

    @server.tool()
    def set_power(battery_type: Literal["lithium", "dry"] | None = None, battery_mv: int | None = None,
                  external_connected: bool | None = None, external_mv: int | None = None) -> dict[str, Any]:
        """Set independent battery and external DC inputs in millivolts. Omit unchanged fields."""
        fields = {"battery_type": battery_type, "battery_mv": battery_mv,
                  "external_connected": external_connected, "external_mv": external_mv}
        return action("power", **{k: v for k, v in fields.items() if v is not None})

    @server.tool()
    def set_adc(unit: int, channel: int, value: int) -> dict[str, Any]:
        """Drive S12AD unit 0/1, channel 0..20 with a 12-bit reading."""
        return action("adc", unit=unit, channel=channel, value=value)

    @server.tool()
    def set_gpio(port: int, pin: int, level: int | None) -> dict[str, Any]:
        """Drive an external pin 0..7 low (0), high (1), or release (null). Ports are numeric, F=15."""
        return action("gpio", port=port, pin=pin, level=level)

    @server.tool()
    def set_rtc(time: str) -> dict[str, Any]:
        """Set the emulated local clock using YYYY-MM-DDTHH:MM:SS."""
        return action("rtc", time=time)

    return server


def serve(port: int):
    create_server(port).run(transport="stdio")
