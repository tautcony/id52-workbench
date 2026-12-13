"""Real-time web UI server for the ID-52 Firmware UI Emulator (stdlib http.server + HTML5 Canvas)."""

from __future__ import annotations

import argparse
import io
import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image

from .. import dat as id52_dat
from .. import preview as id52_preview
from ..display import stock_menu
from .cpu import RxCpu
from .memory import MemoryBus

ROOT = Path(__file__).resolve().parents[3]
FB_BASE = 0x0000B8DC
FB_WIDTH = 320
FB_HEIGHT = 280
FB_STRIDE = 0x280
FB_SIZE = FB_STRIDE * FB_HEIGHT
TEXT_BUF = 0x00039000
STACK_TOP = 0x0003D000
SENTINEL = 0x0000B000

_HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>ID-52 Firmware UI Emulator</title>
<style>
  :root { --bg: #11161d; --panel: #1b222c; --border: #2c3746; --accent: #3b82f6; --text: #e6edf3; --muted: #8b949e; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); padding: 20px; }
  h1 { margin: 0 0 16px; font-size: 18px; font-weight: 600; display: flex; align-items: center; gap: 10px; }
  .badge { font-size: 11px; padding: 2px 8px; border-radius: 999px; background: #1f3a5f; color: #79c0ff; }
  .layout { display: grid; grid-template-columns: auto 340px; gap: 20px; align-items: start; max-width: 1060px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
  .lcd-wrap { background: #000; padding: 12px; border-radius: 8px; border: 2px solid #30363d; display: inline-block; }
  #lcd { width: 640px; height: 560px; image-rendering: pixelated; display: block; background: #000; }
  .keypad { margin-top: 14px; display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
  button { background: #26303d; color: var(--text); border: 1px solid #394657; border-radius: 6px; padding: 10px 8px; font-size: 13px; cursor: pointer; font-weight: 500; }
  button:hover { background: #313e4f; border-color: #4b5d73; }
  button:active { background: var(--accent); }
  button.primary { background: #1f4b8f; border-color: #3b82f6; }
  .ctrl { margin-bottom: 12px; }
  .ctrl label { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); margin-bottom: 4px; }
  .ctrl input[type="range"], .ctrl select, .ctrl input[type="text"] { width: 100%; }
  .row { display: flex; gap: 10px; align-items: center; }
  .stat { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: #a5d6ff; background: #0d1117; padding: 10px; border-radius: 6px; border: 1px solid var(--border); white-space: pre-wrap; }
</style>
</head>
<body>
  <h1>ID-52 Firmware UI Emulator <span class="badge">Python RX LLE+HLE</span></h1>
  <div class="layout">
    <div class="card">
      <div class="lcd-wrap">
        <img id="lcd" width="640" height="560" alt="ID-52 LCD 320x280">
      </div>
      <div class="keypad">
        <button onclick="sendKey('up')">▲ UP</button>
        <button onclick="sendKey('down')">▼ DOWN</button>
        <button class="primary" onclick="sendKey('ent')">ENT / OK</button>
        <button onclick="sendKey('back')">BACK</button>
        <button onclick="sendKey('menu')">MENU</button>
        <button onclick="sendKey('dial_ccw')">DIAL -</button>
        <button onclick="sendKey('dial_cw')">DIAL +</button>
        <button onclick="sendKey('reset')">RESET</button>
      </div>
    </div>
    <div class="card">
      <h2 style="margin:0 0 12px;font-size:14px;">虚拟硬件状态控制台</h2>
      <div class="ctrl">
        <label><span>菜单页面</span><span id="pageVal">-</span></label>
        <select id="pageSelect" onchange="selectPage(this.value)"></select>
      </div>
      <div class="ctrl">
        <label><span>频率 (MHz)</span><span id="freqVal">433.000</span></label>
        <input id="freqInput" type="text" value="433.000" onchange="updateHw()">
      </div>
      <div class="ctrl">
        <label><span>通信模式</span></label>
        <select id="modeSelect" onchange="updateHw()">
          <option value="FM">FM</option>
          <option value="DV">DV (D-STAR)</option>
          <option value="AM">AM</option>
        </select>
      </div>
      <div class="ctrl">
        <label><span>信号强度 (S-Meter)</span><span id="sVal">5/9</span></label>
        <input id="sRange" type="range" min="0" max="9" value="5" oninput="updateHw()">
      </div>
      <div class="ctrl">
        <label><span>电池电量</span><span id="batVal">85%</span></label>
        <input id="batRange" type="range" min="0" max="100" value="85" oninput="updateHw()">
      </div>
      <div class="ctrl row">
        <label style="margin:0;gap:6px;display:flex;align-items:center;"><input id="gpsChk" type="checkbox" checked onchange="updateHw()"> GPS 已定位</label>
        <label style="margin:0;gap:6px;display:flex;align-items:center;"><input id="txChk" type="checkbox" onchange="updateHw()"> 模拟发射 (TX)</label>
      </div>
      <h2 style="margin:14px 0 8px;font-size:14px;">模拟器状态</h2>
      <div class="stat" id="stats">Loading...</div>
    </div>
  </div>
<script>
let lastSeq = -1;
async function refreshState() {
  const r = await fetch('/api/state');
  const s = await r.json();
  document.getElementById('stats').textContent =
    `PC: 0x${s.pc}\\nSteps: ${s.steps}\\nPage: ${s.page_title} (${s.page_idx + 1}/${s.page_count})\\nSelected Row: ${s.selected_row}\\nHW: ${s.hw.freq} MHz ${s.hw.mode} S${s.hw.s_meter} BAT=${s.hw.battery}% GPS=${s.hw.gps} TX=${s.hw.tx}`;
  document.getElementById('pageVal').textContent = s.page_title;
  const sel = document.getElementById('pageSelect');
  if (sel.options.length === 0 && s.pages) {
    s.pages.forEach((p, idx) => {
      const o = document.createElement('option');
      o.value = idx;
      o.textContent = p;
      sel.appendChild(o);
    });
  }
  sel.value = s.page_idx;
  if (s.seq !== lastSeq) {
    lastSeq = s.seq;
    document.getElementById('lcd').src = `/api/frame.png?seq=${s.seq}`;
  }
}
async function sendKey(key) {
  await fetch('/api/action', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({type: 'key', key})
  });
  await refreshState();
}
async function selectPage(idx) {
  await fetch('/api/action', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({type: 'page', page_idx: Number(idx)})
  });
  await refreshState();
}
async function updateHw() {
  const freq = document.getElementById('freqInput').value;
  const mode = document.getElementById('modeSelect').value;
  const s_meter = Number(document.getElementById('sRange').value);
  const battery = Number(document.getElementById('batRange').value);
  const gps = document.getElementById('gpsChk').checked;
  const tx = document.getElementById('txChk').checked;
  document.getElementById('freqVal').textContent = freq;
  document.getElementById('sVal').textContent = `${s_meter}/9`;
  document.getElementById('batVal').textContent = `${battery}%`;
  await fetch('/api/action', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({type: 'hw', hw: {freq, mode, s_meter, battery, gps, tx}})
  });
  await refreshState();
}
document.addEventListener('keydown', (e) => {
  const map = {ArrowUp:'up', ArrowDown:'down', Enter:'ent', Escape:'back', Backspace:'back'};
  if (map[e.key]) { e.preventDefault(); sendKey(map[e.key]); }
});
refreshState();
</script>
</body>
</html>
"""


def _encode_zh(text: str, char_map: dict[str, int]) -> bytes:
    out = bytearray()
    for ch in text:
        if ord(ch) < 0x80:
            out.append(ord(ch))
        elif ch in char_map:
            code = char_map[ch]
            out.extend([(code >> 8) & 0xFF, code & 0xFF])
        else:
            try:
                out.extend(ch.encode("cp932"))
            except UnicodeEncodeError:
                out.append(ord("?"))
    return bytes(out)


def _load_menu_pages(catalog_path: Path, zh_path: Path) -> list[dict[str, Any]]:
    """Build interactive menu pages from Display patch + menu catalog + zh glyph map."""
    pages: list[dict[str, Any]] = []
    glyphs_path = ROOT / "build/zh/menu/glyphs.json"
    char_map: dict[str, int] = {}
    if glyphs_path.exists():
        gdata = json.loads(glyphs_path.read_text())
        for g in gdata.get("glyphs", []):
            ch = g.get("char")
            code = g.get("code")
            if ch and code is not None:
                char_map[ch] = int(code, 16) if isinstance(code, str) else int(code)

    patch_path = ROOT / "build/zh/patch.json"
    if patch_path.exists():
        pdata = json.loads(patch_path.read_text())
        entries = [e for e in pdata.get("entries", []) if not e.get("synthetic") and e.get("key") != "set.display.item"]
        title_entry = next((e for e in entries if e.get("key") == "title"), None)
        row_entries = [e for e in entries if e.get("key") != "title"][:6]
        if title_entry and row_entries:
            pages.append(
                {
                    "title": bytes.fromhex(title_entry["after_hex"]).split(b"\x00", 1)[0],
                    "title_str": f"SET > {title_entry.get('zh', 'DISPLAY')}",
                    "items": [bytes.fromhex(e["after_hex"]).split(b"\x00", 1)[0] for e in row_entries],
                    "mode": 1,
                }
            )

    if catalog_path.exists():
        cat = json.loads(catalog_path.read_text())
        zh = json.loads(zh_path.read_text()).get("translations", {}) if zh_path.exists() else {}
        all_items = cat.get("items", [])
        # Group catalog items into pages of 6 items for interactive browsing
        for idx, rec in enumerate(cat.get("pages", [])[:20]):
            jp_title = rec.get("jp_title") or rec.get("en_title") or f"PAGE {idx}"
            title_str = zh.get(jp_title, jp_title)
            slice_items = all_items[idx * 6 : idx * 6 + 6]
            if not slice_items:
                break
            encoded_items = []
            for it in slice_items:
                jp_item = it.get("jp") or it.get("en") or ""
                txt = zh.get(jp_item, jp_item)
                encoded_items.append(_encode_zh(txt, char_map))
            pages.append(
                {
                    "title": _encode_zh(title_str, char_map),
                    "title_str": title_str,
                    "items": encoded_items,
                    "mode": 1,
                }
            )

    return pages or [{"title": b"DISPLAY", "title_str": "DISPLAY", "items": [b"Item 1"], "mode": 0}]


class EmuSession:
    """Thread-safe emulator session managing RX CPU, framebuffer, and virtual HW."""

    def __init__(self, rom: bytes, ext_flash: bytes) -> None:
        self.lock = threading.Lock()
        self.rom = rom
        self.ext_flash = ext_flash
        self.fonts = id52_dat.read_fonts(rom, ext_flash)
        self.mem = MemoryBus(rom, ext_flash)
        self.cpu = RxCpu(self.mem)
        self.cpu.breakpoints.add(SENTINEL)
        self.pages = _load_menu_pages(
            ROOT / "wordlists/id52e_127_menu_catalog.json",
            ROOT / "wordlists/zh_cn_menu.json",
        )
        self.page_idx = 0
        self.selected_row = 0
        self.seq = 0
        self.hw = {
            "freq": "433.000",
            "mode": "FM",
            "s_meter": 5,
            "battery": 85,
            "gps": True,
            "tx": False,
        }
        self._render_current_page()

    def _draw_bg(self, n_rows: int) -> None:
        # Render exact firmware chrome (outer frame, header texture, selection bar, separators, arrows)
        # using stock_menu with empty glyph lists, then let RxCpu draw all text pixels.
        rows = [(f"row{i}", []) for i in range(max(1, min(6, n_rows)))]
        sel = min(self.selected_row, len(rows) - 1)
        png_bytes, _ = stock_menu.render_stock_menu(
            self.rom,
            self.ext_flash,
            self.fonts,
            [],
            rows,
            selected=sel,
        )
        rgb_bytes = Image.open(io.BytesIO(png_bytes)).convert("RGB").tobytes()
        fb = bytearray(FB_SIZE)
        src = 0
        for y in range(FB_HEIGHT):
            dst = y * FB_STRIDE
            for x in range(FB_WIDTH):
                r, g, b = rgb_bytes[src], rgb_bytes[src + 1], rgb_bytes[src + 2]
                src += 3
                p = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
                fb[dst] = (p >> 8) & 0xFF
                fb[dst + 1] = p & 0xFF
                dst += 2
        self.mem.write_bytes(FB_BASE, bytes(fb))

    def _run_firmware_text(self, text: bytes, x: int, y: int, ramp: int, mode: int) -> None:
        if not text:
            return
        self.mem.write_u8(0x00FFA7C3, 0)
        self.mem.write_bytes(TEXT_BUF, text[:63])
        self.mem.write_u32(STACK_TOP, SENTINEL)
        self.mem.write_u32(STACK_TOP + 4, ramp)
        self.mem.write_bytes(STACK_TOP + 8, bytes([1, 1, 0, 0]))
        self.mem.write_u32(STACK_TOP + 12, STACK_TOP + 0x40)
        self.mem.write_u32(STACK_TOP + 16, 0)
        self.mem.write_u16(STACK_TOP + 0x40, x)
        self.mem.write_u16(STACK_TOP + 0x42, y)
        self.mem.write_u16(STACK_TOP + 0x44, 319)
        self.mem.write_u16(STACK_TOP + 0x46, 279)
        self.cpu.r[0] = STACK_TOP
        self.cpu.r[1] = TEXT_BUF
        self.cpu.r[2] = min(len(text), 63)
        self.cpu.r[3] = 0
        self.cpu.r[4] = mode
        self.cpu.pc = 0xFFF10FAE
        self.cpu.run(max_steps=200_000)

    def _render_current_page(self) -> None:
        page = self.pages[self.page_idx]
        items = page["items"][:6]
        self._draw_bg(len(items))
        self._run_firmware_text(page["title"], *stock_menu.TITLE_ORIGIN, stock_menu.TITLE_RAMP, page.get("mode", 1))
        for idx, item in enumerate(items):
            tx, ty, _, _ = id52_preview.row_text_rect(self.rom, 1, stock_menu.ROW_TOP + idx * stock_menu.ROW_PITCH)
            ramp = stock_menu.SELECTED_RAMP if idx == self.selected_row else stock_menu.NORMAL_RAMP
            self._run_firmware_text(item, tx, ty, ramp, page.get("mode", 1))
        self.seq += 1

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

    def handle_action(self, payload: dict[str, Any]) -> None:
        with self.lock:
            kind = payload.get("type")
            if kind == "key":
                key = payload.get("key")
                n_items = max(1, len(self.pages[self.page_idx]["items"][:6]))
                if key in ("down", "dial_cw"):
                    self.selected_row = (self.selected_row + 1) % n_items
                elif key in ("up", "dial_ccw"):
                    self.selected_row = (self.selected_row - 1) % n_items
                elif key == "ent":
                    self.page_idx = (self.page_idx + 1) % len(self.pages)
                    self.selected_row = 0
                elif key in ("back", "menu"):
                    self.page_idx = (self.page_idx - 1) % len(self.pages)
                    self.selected_row = 0
                elif key == "reset":
                    self.page_idx = 0
                    self.selected_row = 0
            elif kind == "page":
                self.page_idx = int(payload.get("page_idx", 0)) % len(self.pages)
                self.selected_row = 0
            elif kind == "hw":
                self.hw.update(payload.get("hw", {}))
            self._render_current_page()

    def state_dict(self) -> dict[str, Any]:
        with self.lock:
            page = self.pages[self.page_idx]
            return {
                "seq": self.seq,
                "pc": f"{self.cpu.pc:08X}",
                "steps": self.cpu.steps,
                "page_idx": self.page_idx,
                "page_count": len(self.pages),
                "page_title": page.get("title_str", "MENU"),
                "pages": [p.get("title_str", "MENU") for p in self.pages],
                "selected_row": self.selected_row,
                "hw": dict(self.hw),
            }


def make_handler(session: EmuSession) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/":
                self._send(HTTPStatus.OK, "text/html; charset=utf-8", _HTML_PAGE.encode("utf-8"))
            elif path == "/api/state":
                self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))
            elif path == "/api/frame.png":
                self._send(HTTPStatus.OK, "image/png", session.render_png())
            else:
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/action":
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                session.handle_action(payload)
                self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))
            else:
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动 ID-52 固件 UI 实时交互控制台")
    parser.add_argument("--rom", type=Path, default=ROOT / "build/127/component1.bin")
    parser.add_argument("--ext", type=Path, default=ROOT / "build/zh/component4.patched.bin")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8520)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    ext_path = args.ext if args.ext.exists() else (ROOT / "build/127/component4.bin")
    session = EmuSession(args.rom.read_bytes(), ext_path.read_bytes())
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
