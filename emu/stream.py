"""WebSocket control and framebuffer streaming for a shared emulator session."""

import json
import select
import time
from itertools import chain
from urllib.parse import urlparse

from wsproto import ConnectionType, WSConnection, events
from wsproto.extensions import PerMessageDeflate
from wsproto.utilities import ProtocolError


class EmulatorStream:
    def __init__(self, session):
        self.session = session
        self.driver = None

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
                if self.driver is ws:
                    self.driver = None

    def messages(self, sock, ws):
        fragment = ""
        while True:
            timeout = 0 if self.driver is ws else 0.1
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
        chunk = 5
        last_frame = last_running = None
        next_check = 0
        # Send the initial snapshot before waiting for the first command.
        for message in chain([None], self.messages(sock, ws)):
            reply = {}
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
                            chunk = max(1, min(10, int(action["chunk"])))
                            next_check = 0
                            continue
                        if kind == "run":
                            self.driver = ws
                        elif kind == "pause":
                            self.driver = None
                        else:
                            if kind == "reset":
                                self.driver = None
                            session.handle_action(action)
                    except (ValueError, KeyError, TypeError, OverflowError) as exc:
                        reply["error"] = str(exc)
                elif self.driver is ws:
                    session.handle_action({"type": "tick", "count": chunk})

                if session.status.startswith("trap") or session.status == "breakpoint":
                    self.driver = None
                running = self.driver is not None
                now = time.monotonic()
                force = message is not None or running != last_running
                if not force and (not auto or now < next_check):
                    continue
                next_check = now + interval
                frame = session.frame_raw()
                if not force and frame == last_frame:
                    continue
                reply.update(state=session.state_dict(), running=running)
            if frame != last_frame:
                sock.sendall(ws.send(events.BytesMessage(data=frame)))
                last_frame = frame
            last_running = running
            sock.sendall(ws.send(events.TextMessage(data=json.dumps(reply))))
