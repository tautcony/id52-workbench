"""WebSocket control and framebuffer streaming for a shared emulator session."""

import json
import select
import threading
import time
import zlib
from itertools import chain
from urllib.parse import parse_qs, urlparse

from wsproto import ConnectionType, WSConnection, events
from wsproto.utilities import ProtocolError

from emu.hardware.board.lcd import FB_SIZE

FRAME_MARKER = b"\x01"
AUDIO_MARKER = b"\x02"
AUDIO_FLUSH_MARKER = b"\x03"
FRAME_DEFLATE_MARKER = b"\x04"


class FrameCommitter:
    """Wait for a quiet framebuffer in guest time, even on a slow host."""

    STABLE_TICKS = 8
    MAX_WAIT_TICKS = 33

    def __init__(self, *, stable_ticks: int | None = None, max_wait_ticks: int | None = None):
        self.stable_ticks = self.STABLE_TICKS if stable_ticks is None else stable_ticks
        self.max_wait_ticks = self.MAX_WAIT_TICKS if max_wait_ticks is None else max_wait_ticks
        self.displayed = None
        self.pending = None
        self.started = self.changed = 0

    def observe(self, frame: bytes, ticks: int, running: bool) -> bytes | None:
        if frame == self.displayed:
            self.pending = None
            return None
        if running:
            if self.pending is None or ticks < self.changed or ticks < self.started:
                self.started = self.changed = ticks
            if frame != self.pending:
                self.pending = frame
                self.changed = ticks
            if ticks - self.changed < self.stable_ticks and ticks - self.started < self.max_wait_ticks:
                return None
        self.pending = None
        self.displayed = frame
        return frame


class FrameEncoder:
    """Compress complete framebuffers while keeping the render path unchanged."""

    def encode(self, frame: bytes) -> bytes:
        if len(frame) != FB_SIZE:
            return FRAME_MARKER + frame
        compressed = zlib.compress(frame, 1)
        if len(compressed) < len(frame):
            return FRAME_DEFLATE_MARKER + compressed
        return FRAME_MARKER + frame


class RealtimePacer:
    """Schedule batches against absolute deadlines, including execution and I/O time."""

    # Recover ordinary scheduler stalls gradually. Drop long suspend gaps.
    MAX_LAG_NS = 250_000_000
    RECOVERY_NS = 1_000_000

    def __init__(self):
        self.enabled = True
        self.chunk = 5
        self.anchor_ns = 0
        self.next_dispatch_ns = 0

    def reset(self, ticks):
        now = time.monotonic_ns()
        self.anchor_ns = now - ticks * 1_000_000
        self.next_dispatch_ns = now
        return now

    def ready(self, ticks):
        if self.delay(ticks) > 0:
            return False
        if self.enabled:
            self.next_dispatch_ns = time.monotonic_ns() + self.chunk * 1_000_000 - self.RECOVERY_NS
        return True

    def delay(self, ticks, count=None):
        if not self.enabled:
            return 0.0
        now = time.monotonic_ns()
        target = (ticks + (self.chunk if count is None else count)) * 1_000_000
        if now - (self.anchor_ns + target) > self.MAX_LAG_NS:
            self.anchor_ns = now - target
        deadline = max(self.anchor_ns + target, self.next_dispatch_ns)
        return max(0, deadline - now) / 1_000_000_000


class EmulatorStream:
    STATE_INTERVAL = 0.5
    IDLE_BATCH = 50

    def __init__(self, session):
        self.session = session
        self._driver_wake = threading.Event()
        self.pacer = RealtimePacer()
        self.run_elapsed_ns = 0
        self.run_ticks = 0
        self.held_keys: dict[str, tuple[object, float]] = {}
        self.driver = None
        self.run_start = None
        self.run_ratio = None

    @property
    def key_owner(self):
        return next((owner for owner, _ in self.held_keys.values()), None)

    def _start_clock(self):
        ticks = self.session.ticks
        self.run_start = (self.pacer.reset(ticks), ticks)
        self.run_ratio = None
        self.run_elapsed_ns = self.run_ticks = 0

    def _pause(self):
        for key, (owner, _) in list(self.held_keys.items()):
            self._cancel_key(owner, key)
        self.driver = None
        self._measure(self.session.ticks)
        self.run_start = None

    def _set_realtime(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("限速开关需要布尔值")
        if self.pacer.enabled != enabled:
            self.pacer.enabled = enabled
            self.run_ratio = None
            self.run_elapsed_ns = self.run_ticks = 0
            if self.driver is not None:
                self._start_clock()

    def _batch(self):
        if self.pacer.enabled:
            idle = self.session.standby_idle_ticks(self.IDLE_BATCH)
            if isinstance(idle, int) and idle > self.pacer.chunk:
                return idle
        return self.pacer.chunk

    def _sync_idle(self):
        """Timestamp incoming controls after elapsed idle time, never in the future."""
        if self.driver is None or not self.pacer.enabled:
            return
        if isinstance(self.driver, threading.Thread):
            self._driver_wake.set()
        count = self._batch()
        if count > self.pacer.chunk:
            elapsed = (time.monotonic_ns() - self.pacer.anchor_ns) // 1_000_000 - self.session.ticks
            if elapsed > 0:
                self.session.handle_action({"type": "tick", "count": min(count, elapsed)})

    def _dispatch(self):
        count = self._batch()
        delay = self.pacer.delay(self.session.ticks, count)
        if not delay and (count > self.pacer.chunk or self.pacer.ready(self.session.ticks)):
            self.session.handle_action({"type": "tick", "count": count})
        return delay

    def remote_action(self, action):
        """Public controls queue inputs on the guest clock, even while paused."""
        self._sync_idle()
        kind = action.get("type")
        if kind == "run":
            if self.driver is None:
                worker = threading.Thread(target=self._drive, args=(self.session.snapshot_epoch,), daemon=True)
                self.driver = worker
                self._start_clock()
                worker.start()
        elif kind == "pause":
            self._pause()
        elif kind == "realtime":
            self._set_realtime(action.get("enabled"))
        elif kind == "reset":
            self._pause()
            self.run_ratio = None
            self.run_elapsed_ns = self.run_ticks = 0
            self.session.handle_action(action)
        elif kind == "key":
            if str(action.get("key", "")) in self.held_keys:
                raise ValueError("已有按键按下")
            self.session.schedule_key(action)
        elif kind == "encoder":
            self.session.schedule_encoder(action)
        elif kind in ("key_hold", "key_release", "key_cancel"):
            raise ValueError("持续按键需要 WebSocket 连接")
        elif kind in ("tick", "steps", "step10k") and self.driver is not None:
            raise ValueError("请暂停后再手动推进")
        else:
            self.session.handle_action(action)

    def _drive(self, epoch):
        session = self.session
        try:
            while True:
                with session.lock:
                    if self.driver is not threading.current_thread() or epoch != session.snapshot_epoch:
                        break
                    self._driver_wake.clear()
                    delay = self._dispatch()
                    if session.status.startswith("trap") or session.status == "breakpoint":
                        break
                if delay:
                    self._driver_wake.wait(delay)
                else:
                    time.sleep(0)
        finally:
            with session.lock:
                if self.driver is threading.current_thread():
                    self._pause()

    def upgrade(self, handler):
        origin = handler.headers.get("Origin")
        if origin and urlparse(origin).netloc != handler.headers.get("Host"):
            handler.send_error(403)
            return
        if handler.headers.get("Upgrade", "").lower() != "websocket":
            handler.send_error(400)
            return
        handler.close_connection = True
        sock = handler.connection
        ws = WSConnection(ConnectionType.SERVER)
        try:
            headers = [(k.encode(), v.encode("latin1")) for k, v in handler.headers.items()]
            ws.initiate_upgrade_connection(headers, handler.path)
            next(ws.events())
            sock.sendall(ws.send(events.AcceptConnection()))
            raw_frames = parse_qs(urlparse(handler.path).query).get("frames") == ["raw"]
            self.serve(sock, ws, raw_frames=raw_frames)
        except (OSError, ProtocolError):
            return
        finally:
            with self.session.lock:
                self._cancel_key(ws)
                if self.driver is ws:
                    self._pause()

    def _cancel_key(self, ws, key=None):
        if key is not None:
            entry = self.held_keys.get(key)
            if entry is not None and entry[0] is ws:
                del self.held_keys[key]
                self.session.cancel_hold(key=key)
            return
        for k, (owner, _) in list(self.held_keys.items()):
            if owner is ws:
                del self.held_keys[k]
                self.session.cancel_hold(key=k)

    def messages(self, sock, ws, pacer):
        fragment = ""
        while True:
            with self.session.lock:
                if self.driver is ws:
                    timeout = min(0.016, pacer.delay(self.session.ticks, self._batch()))
                elif self.driver is not None:
                    timeout = 0.016
                else:
                    timeout = 0.1
            if select.select([sock], [], [], timeout)[0]:
                data = sock.recv(8192)
                if not data:
                    return
                ws.receive_data(data)
                for event in ws.events():
                    if isinstance(event, events.CloseConnection):
                        sock.sendall(ws.send(event.response()))
                        return
                    if isinstance(event, events.Ping):
                        sock.sendall(ws.send(event.response()))
                        continue
                    if not isinstance(event, events.TextMessage) or len(fragment) + len(event.data) > 4096:
                        sock.sendall(ws.send(events.CloseConnection(code=1008)))
                        return
                    fragment += event.data
                    if event.message_finished:
                        yield fragment
                        fragment = ""
            yield None

    def serve(self, sock, ws, *, raw_frames: bool = False):
        session = self.session
        interval = 0.016
        auto = True
        pacer = self.pacer
        frames = FrameCommitter(stable_ticks=5, max_wait_ticks=16)
        encoder = None if raw_frames else FrameEncoder()
        last_realtime = None
        last_running = None
        last_seq = None
        last_lcd_key = None
        last_snapshot_epoch = getattr(session, "snapshot_epoch", 0)
        next_check = next_state = 0
        # Send the initial snapshot before waiting for the first command.
        for message in chain([None], self.messages(sock, ws, pacer)):
            reply = {}
            audio_flush = False
            with session.lock:
                if message is not None:
                    try:
                        action = json.loads(message)
                        if not isinstance(action, dict):
                            raise ValueError("Expected a JSON object")
                        reply["id"] = action.get("id")
                        kind = action.get("type")
                        if kind in ("settings", "key_hold", "key_release", "key_cancel"):
                            self._sync_idle()
                        if kind == "settings":
                            interval_ms = max(16, min(1000, int(action["interval"])))
                            interval = interval_ms / 1000
                            frames.max_wait_ticks = max(16, min(FrameCommitter.MAX_WAIT_TICKS, interval_ms))
                            frames.stable_ticks = min(FrameCommitter.STABLE_TICKS, max(5, frames.max_wait_ticks // 3))
                            auto = bool(action["auto"])
                            if "realtime" in action:
                                self._set_realtime(action["realtime"])
                            next_check = 0
                            continue
                        if kind == "run":
                            if self.driver is None:
                                self.driver = ws
                                self._start_clock()
                        elif kind == "key_hold":
                            key = str(action.get("key", ""))
                            session.begin_hold(action)
                            self.held_keys[key] = (ws, time.perf_counter())
                        elif kind == "key_release":
                            req_key = action.get("key")
                            targets = [str(req_key)] if req_key is not None else [
                                k for k, (owner, _) in list(self.held_keys.items()) if owner is ws
                            ]
                            for k in targets:
                                entry = self.held_keys.get(k)
                                if entry is not None and entry[0] is ws:
                                    del self.held_keys[k]
                                    if self.driver is None:
                                        elapsed = round((time.perf_counter() - entry[1]) * 1000)
                                        session.end_hold(max(1, min(3000, elapsed)), paused=True, key=k)
                                    else:
                                        session.end_hold(key=k)
                        elif kind == "key_cancel":
                            req_key = action.get("key")
                            self._cancel_key(ws, str(req_key) if req_key is not None else None)
                        else:
                            self.remote_action(action)
                            audio_flush = kind == "reset"
                    except (ValueError, KeyError, TypeError, OverflowError) as exc:
                        reply["error"] = str(exc)
                elif self.driver is ws:
                    self._dispatch()

                if session.status.startswith("trap") or session.status == "breakpoint":
                    self._pause()
                snapshot_restored = False
                current_snapshot_epoch = getattr(session, "snapshot_epoch", 0)
                if current_snapshot_epoch != last_snapshot_epoch:
                    last_snapshot_epoch = current_snapshot_epoch
                    self.driver = None
                    self.run_ratio = None
                    self.run_elapsed_ns = self.run_ticks = 0
                    self.run_start = None
                    for k, (owner, _) in list(self.held_keys.items()):
                        self._cancel_key(owner, k)
                    audio_flush = True
                    snapshot_restored = True
                running = self.driver is not None
                now = time.monotonic()
                seq = getattr(session, "seq", None)
                force = message is not None or running != last_running or snapshot_restored or (not running and seq != last_seq)
                force |= last_realtime != pacer.enabled
                last_realtime = pacer.enabled
                last_seq = seq
                frame = None
                due = force or (auto and now >= next_check)
                if due or frames.pending is not None:
                    if due:
                        next_check = now + interval
                    lcd = getattr(session, "lcd", None)
                    cgen = getattr(lcd, "committed_generation", None)
                    if lcd is not None and isinstance(cgen, int):
                        vis = session.display_visible() if callable(getattr(session, "display_visible", None)) else True
                        lcd_key = (cgen, vis)
                        if lcd_key != last_lcd_key or frames.pending is not None or snapshot_restored:
                            last_lcd_key = lcd_key
                            _, raw = lcd.committed_snapshot()
                            if not vis:
                                raw = session.frame_raw()
                            frame = frames.observe(raw, session.ticks, running)
                    else:
                        frame = frames.observe(session.frame_raw(), session.ticks, running)
                send_state = force or (running and now >= next_state)
                if send_state:
                    if running != last_running or now >= next_state:
                        next_state = now + self.STATE_INTERVAL
                    reply.update(state=self.state_dict(), running=running)
            if frame is not None:
                data = FRAME_MARKER + frame if encoder is None else encoder.encode(frame)
                sock.sendall(ws.send(events.BytesMessage(data=data)))
            if send_state:
                sock.sendall(ws.send(events.TextMessage(data=json.dumps(reply))))
            take_audio = getattr(session, "take_audio", None)
            audio = take_audio() if callable(take_audio) else None
            if isinstance(audio, (bytes, bytearray)) and audio:
                sock.sendall(ws.send(events.BytesMessage(data=AUDIO_MARKER + bytes(audio))))
            if audio_flush:
                sock.sendall(ws.send(events.BytesMessage(data=AUDIO_FLUSH_MARKER)))
            last_running = running

    def _measure(self, ticks):
        if self.run_start is None:
            return
        started, initial = self.run_start
        if ticks < initial:
            self.run_start = (self.pacer.reset(ticks), ticks)
            self.run_elapsed_ns = self.run_ticks = 0
            self.run_ratio = None
            return
        self.run_elapsed_ns = time.monotonic_ns() - started
        self.run_ticks = ticks - initial
        if self.run_elapsed_ns >= 1_000_000:
            self.run_ratio = self.run_ticks * 1_000_000 / self.run_elapsed_ns

    def state_dict(self):
        state = self.session.state_dict()
        self._measure(self.session.ticks)
        state.update(running=self.driver is not None, realtime=self.pacer.enabled,
                     run_ratio=self.run_ratio, run_ticks=self.run_ticks,
                     run_wall_ms=self.run_elapsed_ns / 1_000_000)
        return state
