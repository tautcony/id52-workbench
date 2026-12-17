"""WebSocket control and framebuffer streaming for a shared emulator session."""

import json
import select
import time
from itertools import chain
from urllib.parse import urlparse

from wsproto import ConnectionType, WSConnection, events
from wsproto.extensions import PerMessageDeflate
from wsproto.utilities import ProtocolError

FRAME_MARKER = b"\x01"
AUDIO_MARKER = b"\x02"
AUDIO_FLUSH_MARKER = b"\x03"


class FrameCommitter:
    """Wait for a quiet framebuffer in guest time, even on a slow host."""

    STABLE_TICKS = 15
    MAX_WAIT_TICKS = 150

    def __init__(self):
        self.displayed = None
        self.pending = None
        self.started = self.changed = 0

    def observe(self, frame: bytes, ticks: int, running: bool) -> bytes | None:
        if frame == self.displayed:
            self.pending = None
            return None
        if running:
            if self.pending is None:
                self.started = ticks
            if frame != self.pending:
                self.pending = frame
                self.changed = ticks
            if ticks - self.changed < self.STABLE_TICKS and ticks - self.started < self.MAX_WAIT_TICKS:
                return None
        self.pending = None
        self.displayed = frame
        return frame


class RealtimePacer:
    """Schedule batches against absolute deadlines, including execution and I/O time."""

    MAX_LAG_NS = 2_000_000_000

    def __init__(self):
        self.enabled = True
        self.chunk = 5
        self.anchor_ns = 0

    def reset(self, ticks):
        self.anchor_ns = time.monotonic_ns() - ticks * 1_000_000

    def delay(self, ticks):
        if not self.enabled:
            return 0.0
        now = time.monotonic_ns()
        # Discard excess backlog after a long host suspension, never skip guest ticks.
        elapsed = ticks * 1_000_000
        self.anchor_ns = max(self.anchor_ns, now - elapsed - self.MAX_LAG_NS)
        deadline = self.anchor_ns + elapsed + self.chunk * 1_000_000
        return max(0, deadline - now) / 1_000_000_000


class EmulatorStream:
    STATE_INTERVAL = 0.5

    def __init__(self, session):
        self.session = session
        self.key_owner = None
        self.pressed_at = 0.0
        self.driver = None
        self.run_start = None
        self.run_ratio = None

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
            request = next(ws.events())
            extensions = [PerMessageDeflate()] if any(
                ext.startswith("permessage-deflate") for ext in request.extensions
            ) else []
            sock.sendall(ws.send(events.AcceptConnection(extensions=extensions)))
            self.serve(sock, ws)
        except (OSError, ProtocolError):
            return
        finally:
            with self.session.lock:
                self._cancel_key(ws)
                if self.driver is ws:
                    self.driver = None
                    self.run_start = None

    def _cancel_key(self, ws):
        if self.key_owner is ws:
            self.session.cancel_hold()
            self.key_owner = None

    def messages(self, sock, ws, pacer):
        fragment = ""
        while True:
            timeout = min(0.1, pacer.delay(self.session.ticks)) if self.driver is ws else 0.1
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

    def serve(self, sock, ws):
        session = self.session
        interval = 0.25
        auto = True
        pacer = RealtimePacer()
        frames = FrameCommitter()
        last_running = None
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
                        if kind == "settings":
                            interval = max(50, min(1000, int(action["interval"]))) / 1000
                            auto = bool(action["auto"])
                            pacer.chunk = max(1, min(10, int(action["chunk"])))
                            enabled = bool(action.get("realtime", True))
                            if enabled != pacer.enabled:
                                pacer.enabled = enabled
                                pacer.reset(session.ticks)
                            next_check = 0
                            continue
                        if kind == "run":
                            pacer.reset(session.ticks)
                            self.run_start = (time.monotonic_ns(), session.ticks)
                            self.run_ratio = None
                            self.driver = ws
                        elif kind == "key_hold":
                            session.begin_hold(action)
                            self.key_owner = ws
                            self.pressed_at = time.perf_counter()
                        elif kind == "key_release":
                            if self.key_owner is ws:
                                self.key_owner = None
                                if self.driver is None:
                                    elapsed = round((time.perf_counter() - self.pressed_at) * 1000)
                                    session.end_hold(elapsed, paused=True)
                                else:
                                    session.end_hold()
                        elif kind == "key_cancel":
                            self._cancel_key(ws)
                        elif kind == "pause":
                            if self.key_owner is not None:
                                self._cancel_key(self.key_owner)
                            self.driver = None
                        else:
                            if kind == "reset":
                                self.key_owner = None
                                self.driver = None
                                self.run_ratio = None
                                self.run_start = None
                                audio_flush = True
                            if kind == "key" and self.key_owner is not None:
                                raise ValueError("已有按键按下")
                            if kind == "key" and self.driver is not None:
                                session.schedule_key(action)
                            elif kind == "encoder" and self.driver is not None:
                                session.schedule_encoder(action)
                            else:
                                session.handle_action(action)
                            if kind in ("tick", "steps", "step10k") and self.driver is ws:
                                pacer.reset(session.ticks)
                                self.run_start = (time.monotonic_ns(), session.ticks)
                                self.run_ratio = None
                    except (ValueError, KeyError, TypeError, OverflowError) as exc:
                        reply["error"] = str(exc)
                elif self.driver is ws and pacer.delay(session.ticks) == 0:
                    session.handle_action({"type": "tick", "count": pacer.chunk})

                if session.status.startswith("trap") or session.status == "breakpoint":
                    self.driver = None
                    if self.key_owner is not None:
                        self._cancel_key(self.key_owner)
                snapshot_restored = False
                current_snapshot_epoch = getattr(session, "snapshot_epoch", 0)
                if current_snapshot_epoch != last_snapshot_epoch:
                    last_snapshot_epoch = current_snapshot_epoch
                    self.driver = None
                    self.run_ratio = None
                    self.run_start = None
                    if self.key_owner is not None:
                        self._cancel_key(self.key_owner)
                    audio_flush = True
                    snapshot_restored = True
                running = self.driver is not None
                now = time.monotonic()
                force = message is not None or running != last_running or snapshot_restored
                frame = None
                if force or (auto and now >= next_check) or frames.pending is not None:
                    next_check = now + interval
                    frame = frames.observe(session.frame_raw(), session.ticks, running)
                send_state = force or (running and now >= next_state)
                if send_state:
                    if running != last_running or now >= next_state:
                        next_state = now + self.STATE_INTERVAL
                    reply.update(state=session.state_dict(), running=running)
                    self._update_ratio(reply["state"], running, session.ticks)
            if frame is not None:
                sock.sendall(ws.send(events.BytesMessage(data=FRAME_MARKER + frame)))
            if send_state:
                sock.sendall(ws.send(events.TextMessage(data=json.dumps(reply))))
            take_audio = getattr(session, "take_audio", None)
            audio = take_audio() if callable(take_audio) else None
            if isinstance(audio, (bytes, bytearray)) and audio:
                sock.sendall(ws.send(events.BytesMessage(data=AUDIO_MARKER + bytes(audio))))
            if audio_flush:
                sock.sendall(ws.send(events.BytesMessage(data=AUDIO_FLUSH_MARKER)))
            last_running = running

    def _update_ratio(self, state, running, current_ticks):
        if self.run_start is not None:
            started, ticks = self.run_start
            elapsed = time.monotonic_ns() - started
            if elapsed >= 1_000_000:
                self.run_ratio = (current_ticks - ticks) * 1_000_000 / elapsed
            if not running:
                self.run_start = None
        state["run_ratio"] = self.run_ratio
