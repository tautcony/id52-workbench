"""Real-time web UI server for the ID-52 Firmware UI Emulator (pure firmware framebuffer, no mock)."""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlparse
from zipfile import BadZipFile

from emu.core import nor
from emu.core.cpu import cpu_backend
from emu.core.storage import Mounts
from emu.runtime import monitor
from emu.runtime.images import open_directory
from emu.runtime.session import EmuSession
from emu.runtime.snapshot import SnapshotError
from emu.server.stream import EmulatorStream
from emu.utils.fatfs import FatError, FatVolume

_DIST_DIR = Path(__file__).with_name("dist").resolve()


def make_handler(session: EmuSession) -> type[BaseHTTPRequestHandler]:
    stream = EmulatorStream(session)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(
            self,
            status: int,
            content_type: str,
            body: bytes,
            *,
            headers: dict[str, str] | None = None,
        ) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if headers:
                    for key, value in headers.items():
                        self.send_header(key, value)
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
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, "text/plain", b"Build emu/web with npm run build")
            elif path in ("/api/state", "/api/diagnostics", "/api/memory"):
                try:
                    with session.lock:
                        if path == "/api/state":
                            data = stream.state_dict()
                        elif path == "/api/diagnostics":
                            data = session.device_diagnostics()
                        else:
                            query = parse_qs(urlparse(self.path).query)
                            data = monitor.read_memory(session, int(query["address"][0], 0), int(query["length"][0]))
                except (ValueError, KeyError) as exc:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json", json.dumps({"error": str(exc)}).encode())
                    return
                self._send(HTTPStatus.OK, "application/json", json.dumps(data).encode())
            elif path == "/api/frame.raw":
                self._send(HTTPStatus.OK, "application/octet-stream", session.frame_raw())
            elif path == "/api/frame.png":
                self._send(HTTPStatus.OK, "image/png", session.frame_png())
            elif path == "/api/sd/files":
                try:
                    query = parse_qs(urlparse(self.path).query)
                    dir_path = query.get("path", ["/"])[0]
                    with session.lock:
                        card = session.sdhi.card
                        if card is None:
                            raise FatError("未插入 SD 卡")
                        vol = FatVolume(card.image)
                        data = {"fs": vol.fs_type, "path": dir_path or "/", "entries": vol.list_dir(dir_path)}
                except FatError as exc:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json",
                               json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                    return
                self._send(HTTPStatus.OK, "application/json", json.dumps(data, ensure_ascii=False).encode("utf-8"))
            elif path == "/api/sd/file":
                try:
                    query = parse_qs(urlparse(self.path).query)
                    file_path = query["path"][0]
                    with session.lock:
                        card = session.sdhi.card
                        if card is None:
                            raise FatError("未插入 SD 卡")
                        raw = FatVolume(card.image).read_file(file_path)
                except (KeyError, FatError) as exc:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json",
                               json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                    return
                filename = Path(file_path).name.replace('"', "_") or "file.bin"
                self._send(
                    HTTPStatus.OK,
                    "application/octet-stream",
                    raw,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )
            elif path == "/api/storage":
                with session.lock:
                    inventory = monitor.storage_map(session)
                self._send(HTTPStatus.OK, "application/json", json.dumps(inventory).encode())
            elif path.startswith("/api/storage/"):
                key = path.removeprefix("/api/storage/")
                try:
                    with session.lock:
                        image = bytes(monitor.storage_bytes(session, key))
                except KeyError:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self._send(HTTPStatus.OK, "application/octet-stream", image,
                           headers={"Content-Disposition": f'attachment; filename="{key}.bin"'})
            elif path == "/api/nor":
                with session.lock:
                    if session.mem.nor is None:
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return
                    data = bytes(session.mem.ext_flash[nor.START:nor.END])
                self._send(HTTPStatus.OK, "application/octet-stream", data,
                           headers={"Content-Disposition": 'attachment; filename="id52.nor.bin"'})
            elif path == "/api/snapshot":
                with session.lock:
                    ticks = session.ticks
                    data = session.save_snapshot()
                self._send(
                    HTTPStatus.OK,
                    "application/zip",
                    data,
                    headers={
                        "Content-Disposition": f'attachment; filename="id52-snapshot-{ticks}ms.id52snap"',
                    },
                )
            else:
                rel = path.lstrip("/")
                if rel and _DIST_DIR.is_dir():
                    candidate = (_DIST_DIR / rel).resolve()
                    if candidate.is_relative_to(_DIST_DIR) and candidate.is_file():
                        ctype, _ = mimetypes.guess_type(str(candidate))
                        self._send(HTTPStatus.OK, ctype or "application/octet-stream", candidate.read_bytes())
                        return
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")

        def _mutate_sd(self, target_path: str, op) -> None:
            try:
                with session.lock:
                    if stream.driver is not None:
                        self._send(HTTPStatus.CONFLICT, "application/json",
                                   json.dumps({"error": "模拟器运行中，请先暂停后再操作 SD 卡文件"}, ensure_ascii=False).encode("utf-8"))
                        return
                    card = session.sdhi.card
                    if card is None:
                        raise FatError("未插入 SD 卡")
                    was_running = session.ticks > 0 and session.sdhi.inserted
                    if was_running:
                        session.sdhi.inserted = False
                        session._advance_ticks(100)
                    try:
                        vol = FatVolume(card.image)
                        extra = op(vol)
                        if card.path is not None:
                            card.path.write_bytes(card.image)
                        parent = "/" + "/".join([p for p in target_path.split("/") if p][:-1])
                        entries = vol.list_dir(parent)
                    finally:
                        if was_running:
                            session.sdhi.inserted = True
            except (KeyError, ValueError, FatError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, "application/json",
                           json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                return
            body: dict[str, object] = {"ok": True, "entries": entries}
            if isinstance(extra, dict):
                body.update(extra)
            self._send(HTTPStatus.OK, "application/json",
                       json.dumps(body, ensure_ascii=False).encode("utf-8"))

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/snapshot":
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 64 * 1024 * 1024:
                    self._send(
                        HTTPStatus.BAD_REQUEST,
                        "application/json",
                        json.dumps({"error": "快照文件大小无效"}, ensure_ascii=False).encode("utf-8"),
                    )
                    return
                raw = self.rfile.read(length)
                try:
                    session.load_snapshot(raw)
                except (SnapshotError, ValueError) as exc:
                    self._send(
                        HTTPStatus.BAD_REQUEST,
                        "application/json",
                        json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"),
                    )
                    return
                self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))
                return
            if path == "/api/sd/file":
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 16 * 1024 * 1024:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json",
                               json.dumps({"error": "上传文件过大（上限 16 MiB）"}, ensure_ascii=False).encode("utf-8"))
                    return
                raw = self.rfile.read(length) if length else b""
                try:
                    file_path = parse_qs(urlparse(self.path).query)["path"][0]
                except KeyError as exc:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json",
                               json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                    return
                self._mutate_sd(file_path, lambda vol: vol.write_file(file_path, raw))
                return
            if path == "/api/sd/dir":
                try:
                    dir_path = parse_qs(urlparse(self.path).query)["path"][0]
                except KeyError as exc:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json",
                               json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                    return
                self._mutate_sd(dir_path, lambda vol: vol.mkdir(dir_path))
                return
            if path == "/api/sd/rename":
                length = int(self.headers.get("Content-Length", "0"))
                try:
                    payload = json.loads(self.rfile.read(length) or b"{}")
                    if not isinstance(payload, dict):
                        raise ValueError("请求体必须是 JSON 对象")
                    old_path = str(payload["path"])
                    new_name = str(payload["name"])
                except (KeyError, ValueError, TypeError) as exc:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json",
                               json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                    return
                self._mutate_sd(old_path, lambda vol: {"path": vol.rename(old_path, new_name)})
                return
            if path != "/api/action":
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")
                return
            length = int(self.headers.get("Content-Length", "0"))
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise ValueError("请求体必须是 JSON 对象")
                with session.lock:
                    stream.remote_action(payload)
                    state = stream.state_dict()
            except (ValueError, KeyError, TypeError, OverflowError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, "application/json",
                           json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                return
            self._send(HTTPStatus.OK, "application/json", json.dumps(state).encode("utf-8"))

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path not in ("/api/sd/file", "/api/sd/dir"):
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")
                return
            try:
                query = parse_qs(parsed.query)
                target_path = query["path"][0]
                recursive = query.get("recursive", ["0"])[0] in ("1", "true", "yes")
            except KeyError as exc:
                self._send(HTTPStatus.BAD_REQUEST, "application/json",
                           json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                return
            if path == "/api/sd/file":
                self._mutate_sd(target_path, lambda vol: vol.delete_file(target_path))
            else:
                self._mutate_sd(target_path, lambda vol: vol.delete_dir(target_path, recursive=recursive))

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52-emu", description="启动 ID-52 控制台")
    parser.add_argument("command", nargs="?", choices=["mcp"], help="通过 stdio MCP 连接已运行的本地模拟器")
    parser.add_argument("--mcp", action="store_true", help="同时启动仿真、Web UI 和 stdio MCP")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--dat", type=Path, help="从 DAT 启动临时设备，退出后丢弃设备写入")
    source.add_argument("--dir", type=Path, help="设备运行目录（由 id52 runtime 生成）")
    images = parser.add_mutually_exclusive_group()
    images.add_argument("--eeprom", type=Path, help="EEPROM BIN，--dir 模式写回，--dat 模式复制")
    images.add_argument("--icf", type=Path, help="ICF 克隆文件，仅在本次运行中可写")
    parser.add_argument(
        "--hardware",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8520)
    parser.add_argument("--snapshot", type=Path, help="从指定快照文件恢复运行状态（暂停在快照时刻）")
    parser.add_argument("--rom", type=Path, help="主控固件，只读覆盖 rx-code.bin 高 2 MiB")
    parser.add_argument("--dsp", type=Path, help="DSP 固件，只读覆盖 spi.bin 低 256 KiB")
    parser.add_argument("--ext", type=Path, help="界面资源与字库，载入 16 MiB 镜像并保留开机图区")
    parser.add_argument("--sd", type=Path, help="SD 卡镜像（--dir 与 --dat 模式均直接写回）")
    parser.add_argument("--no-browser", default=True, action="store_true", help="不自动打开浏览器（默认）")
    args = parser.parse_args(argv)

    if args.command or args.mcp:
        from emu.server.mcp_server import serve
        if args.host not in ("localhost", "127.0.0.1"):
            parser.error("MCP 仅支持本机模拟器")
        if args.command:
            if args.mcp or any((args.dat, args.dir, args.eeprom, args.icf, args.snapshot, args.sd, args.rom, args.dsp, args.ext)):
                parser.error("连接已有实例请用 mcp --port，启动新实例请用 --mcp")
            serve(args.port)
            return 0

    if args.dat:
        from tools._id52.runtime import create_directory

        with TemporaryDirectory(prefix="id52-emu-") as tmp:
            args.dir = Path(tmp) / "device"
            try:
                create_directory(args.dat, args.dir, icf=args.icf, eeprom=args.eeprom)
            except (OSError, ValueError, BadZipFile) as exc:
                parser.error(str(exc))
            args.icf = args.eeprom = None
            return _run_console(parser, args)
    if args.dir is None:
        parser.error("请用 --dir 指定设备目录或用 --dat 指定固件")
    return _run_console(parser, args)


def _run_console(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    use_jit = sys.implementation.name == "pypy"
    if use_jit:
        import pypyjit  # pyright: ignore[reportMissingImports]

        # Shorter traces reduce compilation cost in the branch-heavy RX decoder.
        pypyjit.set_param(trace_eagerness=10, trace_limit=3200)

    try:
        device = open_directory(
            args.dir, rom=args.rom, dsp=args.dsp, ext=args.ext,
            eeprom=args.eeprom, icf=args.icf, sd=args.sd,
        )
        print(f"RX CPU 后端 {cpu_backend().description}", file=sys.stderr)
        model = getattr(device, "model", "ID-52")
        if use_jit and not args.snapshot:
            started = time.perf_counter()
            warm = Mounts(inputs={**device.mounts.inputs, **device.mounts.outputs},
                          overrides=device.mounts.overrides)
            warm_session = (
                EmuSession(b"", b"", eeprom=device.eeprom, mounts=warm)
                if model == "ID-52"
                else EmuSession(b"", b"", eeprom=device.eeprom, mounts=warm, model=model)
            )
            warm_session.handle_action({"type": "tick", "count": 600})
            print(f"PyPy JIT 预热耗时 {time.perf_counter() - started:.3f} s", file=sys.stderr)
        session = (
            EmuSession(
                b"", b"", eeprom=device.eeprom, snapshot=args.snapshot,
                sd_image=device.sd_image, mounts=device.mounts,
            )
            if model == "ID-52"
            else EmuSession(
                b"", b"", eeprom=device.eeprom, snapshot=args.snapshot,
                sd_image=device.sd_image, mounts=device.mounts, model=model,
            )
        )
    except (SnapshotError, ValueError, OSError) as exc:
        parser.error(str(exc))
    session.eeprom_path = device.eeprom_path
    session.sd_path = device.sd_path
    server = ThreadingHTTPServer((args.host, args.port), make_handler(session))
    url = f"http://{args.host}:{args.port}/"
    if args.mcp:
        from emu.server.mcp_server import serve
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            print(f"ICOM Emulator listening at {url}", file=sys.stderr)
            serve(server.server_port)
        finally:
            server.shutdown()
            server.server_close()
        return 0
    print(f"ICOM Emulator listening at {url}")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()
    return 0
