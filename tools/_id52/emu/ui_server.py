"""Real-time web UI server for the ID-52 Firmware UI Emulator (pure firmware framebuffer, no mock)."""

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

from .cpu import RxCpu, RxTrap
from .hooks import HookManager
from .memory import MemoryBus

ROOT = Path(__file__).resolve().parents[3]
FB_BASE = 0x0000B8DC
FB_WIDTH = 320
FB_HEIGHT = 280
FB_STRIDE = 0x280
FB_SIZE = FB_STRIDE * FB_HEIGHT

STEPS_PER_TICK = 10_000  # 1 ms of emulated time: tick 中断 + 这段时间的指令
MAX_TICK_BATCH = 600  # 单次请求最多推进 600 ms（约 6M 条指令）
MAX_STEPS_BATCH = 5_000_000
EEPROM_SIZE = 0x40000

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


def parse_icf(text: str) -> bytes:
    """Parse an Icom Clone Format (.icf) ASCII hex file into a 256 KB EEPROM image."""
    buf = bytearray(b"\xff" * EEPROM_SIZE)
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if len(line) == 8:
            int(line, 16)  # model/header line, e.g. 38670001
            continue
        if len(line) < 10:
            raise ValueError(f"无效的 ICF 数据行：{line!r}")
        addr = int(line[:8], 16)
        length = int(line[8:10], 16)
        data = bytes.fromhex(line[10:])
        if len(data) != length:
            raise ValueError(f"ICF 行长度不匹配：0x{addr:08X} 声明 {length} B，实际 {len(data)} B")
        if addr + length > EEPROM_SIZE:
            raise ValueError(f"ICF 地址超出 256 KB EEPROM 范围：0x{addr:08X}+{length}")
        buf[addr:addr + length] = data
    return bytes(buf)


def load_eeprom_file(path: Path) -> bytes:
    """Load either a raw binary EEPROM dump (<=256 KB) or an Icom .icf text file."""
    raw = path.read_bytes()
    if path.suffix.lower() == ".icf" or raw.lstrip().startswith((b"3867", b"#Comment=", b"#MapRev=")):
        return parse_icf(raw.decode("ascii"))
    return raw

_HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>ID-52 Firmware UI Emulator</title>
<style>
  :root { --bg: #11161d; --panel: #1b222c; --border: #2c3746; --accent: #3b82f6;
          --text: #e6edf3; --muted: #8b949e; --ok: #3fb950; --warn: #d29922; --bad: #f85149; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: var(--bg); color: var(--text); padding: 20px; }
  h1 { margin: 0 0 16px; font-size: 18px; font-weight: 600; display: flex; align-items: center; gap: 10px; }
  .badge { font-size: 11px; padding: 2px 8px; border-radius: 999px; background: #1f3a5f; color: #79c0ff; font-weight: 500; }
  .layout { display: grid; grid-template-columns: auto 360px; gap: 20px; align-items: start; max-width: 1120px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
  .stack { display: grid; gap: 14px; }
  .lcd-wrap { background: #000; padding: 12px; border-radius: 8px; border: 2px solid #30363d; display: inline-block; }
  #lcd { width: 640px; height: 560px; image-rendering: pixelated; display: block; background: #000; }
  .lcd-foot { display: flex; justify-content: space-between; align-items: baseline; margin-top: 12px; font-size: 12px; color: var(--muted); }
  .lcd-foot a { color: #79c0ff; text-decoration: none; }
  .lcd-foot a:hover { text-decoration: underline; }
  .card-title { display: flex; align-items: center; gap: 8px; margin: 0 0 12px; font-size: 13px; font-weight: 600; color: #c9d1d9; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
  .dot.run { background: var(--ok); animation: pulse 1.2s ease-in-out infinite; }
  .dot.bad { background: var(--bad); }
  .dot.idle { background: var(--warn); }
  @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: .3; } }
  .row { display: grid; gap: 8px; }
  .row + .row { margin-top: 8px; }
  .row.c2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .row.c3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .row.c2.align { align-items: center; }
  button { background: #26303d; color: var(--text); border: 1px solid #394657; border-radius: 6px;
           padding: 9px 8px; font-size: 13px; font-weight: 500; font-family: inherit; cursor: pointer;
           transition: background .12s, border-color .12s; }
  button:hover { background: #313e4f; border-color: #4b5d73; }
  button:active { transform: translateY(1px); }
  button:disabled { opacity: .45; cursor: progress; }
  button.primary { background: #1f4b8f; border-color: #3b82f6; }
  button.primary:hover { background: #245aa8; }
  button.primary.running { background: #1b6b3a; border-color: #3fb950; }
  button.primary.running:hover { background: #218045; }
  .field { display: flex; align-items: center; gap: 8px; margin-top: 8px; }
  .field input[type=number], .field select, #interval {
    flex: 1; min-width: 0; background: #0d1117; color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 8px; font-size: 13px; font-family: ui-monospace, Menlo, monospace; }
  .field select, #interval {
    -webkit-appearance: none; appearance: none; padding-right: 30px; cursor: pointer;
    background-image: linear-gradient(45deg, transparent 50%, var(--muted) 50%),
                      linear-gradient(135deg, var(--muted) 50%, transparent 50%);
    background-position: calc(100% - 16px) calc(50% + 1px), calc(100% - 11px) calc(50% + 1px);
    background-size: 5px 5px, 5px 5px; background-repeat: no-repeat; }
  option { background: #0d1117; color: var(--text); }
  .field .unit { font-size: 12px; color: var(--muted); white-space: nowrap; }
  .field button { white-space: nowrap; }
  .switch { display: flex; align-items: center; gap: 8px; font-size: 12px; color: #c9d1d9; cursor: pointer; user-select: none; }
  .switch input { accent-color: var(--accent); margin: 0; }
  .hint { margin-top: 10px; font-size: 11px; line-height: 1.7; color: var(--muted); }
  kbd { font-family: ui-monospace, Menlo, monospace; font-size: 10px; padding: 1px 5px; border-radius: 4px;
        border: 1px solid #394657; background: #0d1117; color: #a5d6ff; }
  .stat { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: #a5d6ff;
          background: #0d1117; padding: 10px; border-radius: 6px; border: 1px solid var(--border); }
  .stat > div { display: flex; justify-content: space-between; gap: 12px; padding: 2px 0; }
  .stat .k { color: var(--muted); }
  .stat .v { text-align: right; word-break: break-all; }
  .note { margin-top: 10px; min-height: 15px; font-size: 11px; color: var(--warn); }
</style>
</head>
<body>
  <h1>ID-52 Firmware UI Emulator <span class="badge">Pure Firmware LLE+HLE</span></h1>
  <div class="layout">
    <div class="card">
      <div class="lcd-wrap">
        <img id="lcd" width="640" height="560" alt="ID-52 LCD 320x280">
      </div>
      <div class="lcd-foot">
        <span>320×280 · 固件帧缓冲直出</span>
        <a id="save" href="/api/frame.png" download="id52-frame.png">保存当前帧 PNG ↓</a>
      </div>
    </div>

    <div class="stack">
      <div class="card">
        <h2 class="card-title"><span class="dot" id="dot"></span>执行控制</h2>
        <div class="row c2">
          <button id="run" class="primary" onclick="toggleRun()">▶ 连续运行</button>
          <button onclick="tick(1)">⏭ 单步 +1 ms</button>
        </div>
        <div class="row c2">
          <button onclick="tick(10)">+10 ms</button>
          <button onclick="tick(100)">+100 ms</button>
        </div>
        <div class="row c2">
          <button onclick="doReset()">⟲ 复位</button>
          <button onclick="refresh(true)">↻ 立即刷新</button>
        </div>
        <div class="field">
          <span class="unit">每帧推进</span>
          <select id="chunk">
            <option value="1" selected>1 ms</option>
            <option value="2">2 ms</option>
            <option value="5">5 ms</option>
            <option value="10">10 ms</option>
          </select>
        </div>
        <div class="hint"><kbd>Space</kbd> 运行 / 暂停 · <kbd>→</kbd> 单步 · <kbd>R</kbd> 复位</div>
      </div>

      <div class="card">
        <h2 class="card-title">精确步进</h2>
        <div class="field">
          <input id="ms" type="number" min="1" max="600" value="25" aria-label="毫秒">
          <span class="unit">ms</span>
          <button onclick="tick(document.getElementById('ms').value)">推进</button>
        </div>
        <div class="field">
          <input id="raw" type="number" min="1" max="5000000" step="1000" value="100000" aria-label="指令条数">
          <span class="unit">指令</span>
          <button onclick="rawStep()">裸跑</button>
        </div>
        <div class="hint">1 ms 仿真时间 = 10,000 条指令 + 一次 RTOS tick 中断（矢量 164）。「裸跑」只推进指令、不注入中断，适合跟单条路径。</div>
      </div>

      <div class="card">
        <h2 class="card-title">按键输入 (0x4BE1E)</h2>
        <div class="row c3">
          <button onclick="sendKey('K1_4')">MENU</button>
          <button onclick="sendKey('K2_4')">▲ UP</button>
          <button onclick="sendKey('K4_1')">QUICK</button>
        </div>
        <div class="row c3">
          <button onclick="sendKey('K1_2')">◀ LEFT</button>
          <button onclick="sendKey('K2_2')">● ENT</button>
          <button onclick="sendKey('K3_2')">▶ RIGHT</button>
        </div>
        <div class="row c3">
          <button onclick="sendKey('K3_4')">BACK</button>
          <button onclick="sendKey('K2_1')">▼ DOWN</button>
          <button onclick="sendKey('K4_4')">MAIN/DUAL</button>
        </div>
        <div class="row c2">
          <button onclick="sendKey('K1_1')">DR (K1·1)</button>
          <button onclick="sendKey('K3_1')">V/M (K3·1)</button>
        </div>
        <div class="row c2">
          <button onclick="sendKey('K0_1')">SQL / MONI</button>
          <button onclick="sendKey('K0_8')">PTT</button>
        </div>
        <div class="hint">点击即注入按键脉冲（保持 60 ms 后释放并推进 200 ms 刷新画面）。</div>
      </div>

      <div class="card">
        <h2 class="card-title">运行状态</h2>
        <div class="stat" id="stats">连接中…</div>
        <div class="row c2 align" style="margin-top:10px">
          <label class="switch"><input type="checkbox" id="auto" checked onchange="schedulePoll()"> 自动刷新</label>
          <select id="interval" onchange="schedulePoll()" aria-label="刷新频率">
            <option value="120">~8 fps</option>
            <option value="250" selected>4 fps</option>
            <option value="500">2 fps</option>
            <option value="1000">1 fps</option>
          </select>
        </div>
        <div class="note" id="note"></div>
      </div>
    </div>
  </div>
<script>
const $ = (id) => document.getElementById(id);
let lastSeq = -1;
let running = false;
let busy = false;
let runTimer = null;
let pollTimer = null;
let prevSteps = 0;
let prevAt = 0;
let speed = 0;
let primed = false;
let lastFrameAt = 0;

const fmt = (n) => Number(n).toLocaleString('en-US');
const row = (k, v) => `<div><span class="k">${k}</span><span class="v">${v}</span></div>`;

function statusOf(s) {
  if (running) return ['运行中', 'run'];
  if (s.status.startsWith('trap')) return [s.status, 'bad'];
  if (s.status === 'max_steps') return ['已暂停 · 到达步数上限', 'idle'];
  if (s.status === 'breakpoint') return ['断点', 'idle'];
  if (s.status === 'init') return ['已复位 · 待执行', 'idle'];
  return [s.status, ''];
}

function paint(s) {
  const [label, cls] = statusOf(s);
  $('dot').className = 'dot' + (cls ? ' ' + cls : '');
  const emu = s.emulated_ms;
  const emuTxt = emu >= 1000 ? (emu / 1000).toFixed(3) + ' s' : emu + ' ms';
  $('stats').innerHTML = [
    row('状态', label),
    row('PC', '0x' + s.pc),
    row('SP', '0x' + s.sp),
    row('指令步数', fmt(s.steps)),
    row('仿真时间', `${emuTxt} · ${fmt(s.ticks)} tick`),
    row('执行速度', speed ? fmt(Math.round(speed)) + ' 步/秒' : '—'),
    row('tick 中断', `${fmt(s.tick_irq)} / ${fmt(s.ticks)}`),
    row('帧非零字节', `${fmt(s.fb_nonzero)} / ${fmt(s.fb_total)}`),
    row('EEPROM 写入', fmt(s.eeprom_writes) + ' B'),
  ].join('');

  const now = performance.now();
  // 连续运行时限制画面拉取频率，避免每 tick 都重渲染整帧
  if (s.seq !== lastSeq && (now - lastFrameAt > 60 || !running)) {
    lastSeq = s.seq;
    lastFrameAt = now;
    const url = '/api/frame.png?seq=' + s.seq;
    $('lcd').src = url;
    $('save').href = url;
  }

  if (!primed) {
    // 首次渲染只记录基线，避免把冷启动的 60,000 步算成瞬时速度
    primed = true;
    prevSteps = s.steps;
    prevAt = now;
  } else if (s.steps >= prevSteps) {
    const inst = (s.steps - prevSteps) / ((now - prevAt) / 1000);
    if (inst > 0) speed = speed ? speed * 0.65 + inst * 0.35 : inst;
    prevSteps = s.steps;
    prevAt = now;
  }
}

function note(text) { $('note').textContent = text || ''; }

function setBusy(on) {
  busy = on;
  for (const b of document.querySelectorAll('button')) {
    if (b.id === 'run' && running) continue;
    b.disabled = on;
  }
}

async function post(payload) {
  const r = await fetch('/api/action', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  paint(data);
  return data;
}

async function tick(n) {
  if (busy) return;
  n = Math.max(1, Math.min(600, Math.round(Number(n)) || 1));
  setBusy(true);
  try {
    const s = await post({type: 'tick', count: n});
    if (s.status.startsWith('trap')) {
      note('固件异常：' + s.status);
      stop();
    }
  } catch (e) {
    note('推进失败：' + e.message);
    stop();
  } finally {
    setBusy(false);
  }
}

async function rawStep() {
  if (busy) return;
  const n = Math.max(1, Math.min(5000000, Math.round(Number($('raw').value)) || 1));
  $('raw').value = n;
  setBusy(true);
  try {
    await post({type: 'steps', count: n});
    note('已裸跑 ' + fmt(n) + ' 条指令（未注入中断）');
  } catch (e) {
    note('裸跑失败：' + e.message);
  } finally {
    setBusy(false);
  }
}

async function sendKey(k) {
  if (busy) return;
  setBusy(true);
  try {
    const s = await post({type: 'key', key: k, ticks: 60});
    if (s.status.startsWith('trap')) {
      note('固件异常：' + s.status);
      stop();
    }
  } catch (e) {
    note('按键失败：' + e.message);
  } finally {
    setBusy(false);
  }
}

async function doReset() {
  stop();
  try {
    await post({type: 'reset'});
    speed = 0;
    primed = false;
    note('已复位并重新冷启动 60,000 步，EEPROM 内容保留');
  } catch (e) {
    note('复位失败：' + e.message);
  }
}

async function refresh(force) {
  if (force) lastSeq = -1;
  try {
    const s = await (await fetch('/api/state')).json();
    paint(s);
  } catch (e) {
    note('无法连接模拟器：' + e.message);
  }
}

function stop() {
  running = false;
  clearTimeout(runTimer);
  runTimer = null;
  const b = $('run');
  b.textContent = '▶ 连续运行';
  b.classList.remove('running');
  b.disabled = false;
  refresh(false);
}

function start() {
  running = true;
  const b = $('run');
  b.textContent = '⏸ 暂停';
  b.classList.add('running');
  note('');
  loop();
}

function toggleRun() {
  if (running) stop(); else start();
}

async function loop() {
  if (!running) return;
  const chunk = Math.max(1, Math.min(10, Number($('chunk').value) || 1));
  let s;
  try {
    s = await post({type: 'tick', count: chunk});
  } catch (e) {
    note('执行失败：' + e.message);
    stop();
    return;
  }
  if (s.status.startsWith('trap')) {
    note('固件异常：' + s.status);
    stop();
    return;
  }
  if (running) runTimer = setTimeout(loop, 0);
}

function schedulePoll() {
  clearInterval(pollTimer);
  pollTimer = null;
  if ($('auto').checked) pollTimer = setInterval(() => refresh(false), Number($('interval').value));
}

document.addEventListener('keydown', (e) => {
  const t = e.target;
  if (t && ['INPUT', 'SELECT', 'TEXTAREA'].includes(t.tagName)) return;
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.code === 'Space') { e.preventDefault(); toggleRun(); }
  else if (e.code === 'ArrowRight') { e.preventDefault(); tick(1); }
  else if (e.key === 'r' || e.key === 'R') { doReset(); }
});

window.addEventListener('beforeunload', () => {
  running = false;
  clearTimeout(runTimer);
  clearInterval(pollTimer);
});

prevAt = performance.now();
schedulePoll();
refresh(false);</script>
</body>
</html>
"""


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


class EmuSession:
    """Thread-safe emulator session running real firmware Cold Boot (no mock UI)."""

    def __init__(self, rom: bytes, ext_flash: bytes, *, eeprom: bytes = b"") -> None:
        self.lock = threading.RLock()
        self.rom = rom
        self.ext_flash = ext_flash
        if len(eeprom) > 0x40000:
            raise ValueError("EEPROM exceeds 256 KiB")
        self.eeprom = bytearray(eeprom.ljust(0x40000, b"\xff"))
        # 0x3F943 为工厂/校准模式标志（0xFF 表示未校准的工程模式，会出现 REF1:81/SLO 并屏蔽常规按键）；
        # .icf 文件通常不包含该偏移，默认置 0x00 以正常用户双段待机模式开机。
        if self.eeprom[0x3F943] == 0xFF:
            self.eeprom[0x3F943] = 0x00
        self.eeprom_writes = 0
        self.seq = 0
        self.ticks = 0
        self.tick_irq = 0
        self.status = "init"
        self._png: bytes | None = None
        self._png_seq = -1
        self._reset()

    def _reset(self) -> None:
        self.mem = MemoryBus(self.rom, self.ext_flash)
        self.hooks = HookManager()
        self.mem.mmio_reads[0x0008003C] = lambda a, s: 0xFF
        self.mem.mmio_reads[0x00080006] = lambda a, s: 0xFFFF
        self.mem.mmio_reads[0x000D0048] = lambda a, s: 0xFFFF
        self.mem.mmio_reads[0x0008C043] = lambda a, s: 0xFF
        self.mem.mmio_reads[0x0008C050] = lambda a, s: 0xFF
        self._active_key: tuple[int, int] | None = None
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
                self.eeprom[offset:end] = m.read_bytes(buf, length)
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
        # 总线/ADC 轮询等待：返回 0 表示完成
        self.hooks.register(0xFFE97095, lambda c, m: self.hooks.ret(c, m, 0))
        # 电源/电池检测：返回 1 表示供电正常
        self.hooks.register(0xFFEB6D94, lambda c, m: self.hooks.ret(c, m, 1))
        # 清除外设初始化自检超时/错误状态标志
        self.hooks.register(0xFFE8F346, lambda c, m: (m.write_u32(c.r[0], 0), False)[1])
        self.hooks.register(0xFFEB80FE, lambda c, m: (m.write_u8(0x0004BE03, 0), False)[1])
        self.hooks.register(0xFFEB823A, lambda c, m: (m.write_u8(c.r[13], 0), False)[1])
        self.hooks.register(0xFFEB6DF7, lambda c, m: (m.write_u8(0x0004BA68, 0), False)[1])

        self.cpu = RxCpu(self.mem, self.hooks)
        self.cpu.pc = self.mem.read_u32(0xFFFFFFFC)
        self.ticks = 0
        self.tick_irq = 0
        self._png = None
        self._png_seq = -1
        self._run_steps(60_000)

    def _run_steps(self, count: int) -> None:
        try:
            self.status = self.cpu.run(max_steps=count)
        except RxTrap as exc:
            self.status = f"trap: {exc}"
        self.seq += 1

    def _advance_ticks(self, count: int) -> None:
        """每 tick = 1 ms：先送矢量 164（RTOS 时基中断，IPL=1 不抢占 IPL=2 内核临界区），再跑 10,000 条指令。"""
        for _ in range(count):
            if self.cpu.trigger_interrupt(164, ipl=1):
                self.tick_irq += 1
            self._run_steps(STEPS_PER_TICK)
            self.ticks += 1
            if self.status.startswith("trap"):
                break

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

    def frame_png(self) -> bytes:
        """同一 seq 下复用已编码的 PNG，自动刷新时不必每帧重渲染。"""
        with self.lock:
            if self._png is not None and self._png_seq == self.seq:
                return self._png
            self._png = self.render_png()
            self._png_seq = self.seq
            return self._png

    def handle_action(self, payload: dict[str, Any]) -> None:
        with self.lock:
            kind = payload.get("type")
            if kind == "reset":
                self._reset()
            elif kind == "tick":
                self._advance_ticks(_clamp_int(payload.get("count"), 1, MAX_TICK_BATCH, 1))
            elif kind == "steps":
                self._run_steps(_clamp_int(payload.get("count"), 1, MAX_STEPS_BATCH, 1))
            elif kind == "step10k":  # 兼容旧版前端
                self._run_steps(10_000)
            elif kind == "key":
                key_name = str(payload.get("key", ""))
                if key_name not in KEY_MATRIX:
                    raise ValueError(f"未知按键：{key_name!r}")
                hold = _clamp_int(payload.get("ticks"), 1, 200, 60)
                if self.mem.read_u8(0x4BE0C) != 0:
                    self.mem.write_u8(0x4BE0C, 0)
                self._active_key = KEY_MATRIX[key_name]
                try:
                    self._advance_ticks(hold)
                finally:
                    self._active_key = None
                self._advance_ticks(200)
            elif kind == "key_hold":
                key_name = str(payload.get("key", ""))
                if key_name not in KEY_MATRIX:
                    raise ValueError(f"未知按键：{key_name!r}")
                if self.mem.read_u8(0x4BE0C) != 0:
                    self.mem.write_u8(0x4BE0C, 0)
                self._active_key = KEY_MATRIX[key_name]
            elif kind == "key_release":
                self._active_key = None
            else:
                raise ValueError(f"未知动作：{kind!r}")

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
                "tick_irq": self.tick_irq,
                "steps_per_tick": STEPS_PER_TICK,
                "fb_nonzero": sum(1 for b in fb if b != 0),
                "fb_total": FB_SIZE,
                "eeprom_writes": self.eeprom_writes,
            }


def make_handler(session: EmuSession) -> type[BaseHTTPRequestHandler]:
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
            if path == "/":
                self._send(HTTPStatus.OK, "text/html; charset=utf-8", _HTML_PAGE.encode("utf-8"))
            elif path == "/api/state":
                self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))
            elif path == "/api/frame.png":
                self._send(HTTPStatus.OK, "image/png", session.frame_png())
            else:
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
    parser = argparse.ArgumentParser(description="启动 ID-52 固件 UI 实时交互控制台")
    parser.add_argument("--rom", type=Path, default=ROOT / "build/127/component1.bin")
    parser.add_argument("--ext", type=Path, default=ROOT / "build/127/component4.bin")
    parser.add_argument("--eeprom", type=Path, default=None, help="可选 256 KB EEPROM 镜像文件")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8520)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    eeprom = load_eeprom_file(args.eeprom) if args.eeprom is not None else b""
    session = EmuSession(args.rom.read_bytes(), args.ext.read_bytes(), eeprom=eeprom)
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
