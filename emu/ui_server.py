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
from urllib.parse import parse_qs, urlparse

from emu.core import nor
from emu.runtime import monitor
from emu.runtime.session import EmuSession
from emu.runtime.snapshot import SnapshotError
from emu.server.stream import EmulatorStream
from emu.utils.fatfs import FatError, FatVolume
from emu.utils.icf import EEPROM_SIZE, is_icf, parse_icf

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
            elif path == "/api/nor":
                with session.lock:
                    if session.mem.nor is None:
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return
                    data = bytes(session.mem.ext_flash[nor.START:])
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
                            vol.write_file(file_path, raw)
                            if card.path is not None:
                                card.path.write_bytes(card.image)
                            parent = "/" + "/".join([p for p in file_path.split("/") if p][:-1])
                            entries = vol.list_dir(parent)
                        finally:
                            if was_running:
                                session.sdhi.inserted = True
                except (KeyError, FatError) as exc:
                    self._send(HTTPStatus.BAD_REQUEST, "application/json",
                               json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                    return
                self._send(HTTPStatus.OK, "application/json",
                           json.dumps({"ok": True, "entries": entries}, ensure_ascii=False).encode("utf-8"))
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
            path = urlparse(self.path).path
            if path != "/api/sd/file":
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")
                return
            try:
                file_path = parse_qs(urlparse(self.path).query)["path"][0]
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
                        vol.delete_file(file_path)
                        if card.path is not None:
                            card.path.write_bytes(card.image)
                        parent = "/" + "/".join([p for p in file_path.split("/") if p][:-1])
                        entries = vol.list_dir(parent)
                    finally:
                        if was_running:
                            session.sdhi.inserted = True
            except (KeyError, FatError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, "application/json",
                           json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                return
            self._send(HTTPStatus.OK, "application/json",
                       json.dumps({"ok": True, "entries": entries}, ensure_ascii=False).encode("utf-8"))

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52-emu", description="启动 ID-52 控制台")
    parser.add_argument("command", nargs="?", choices=["mcp"], help="通过 stdio MCP 连接已运行的本地模拟器")
    parser.add_argument("--mcp", action="store_true", help="同时启动仿真、Web UI 和 stdio MCP")
    parser.add_argument("--dir", type=Path, help="固件镜像目录（自动读取 component1/3/4.bin）")
    parser.add_argument("--rom", type=Path, help="主控 ROM 镜像（component1.bin）")
    parser.add_argument("--dsp", type=Path, help="DSP SPI Flash 镜像（component3.bin）")
    parser.add_argument("--ext", type=Path, help="并行 NOR 基础镜像（component4.bin，只读）")
    images = parser.add_mutually_exclusive_group()
    images.add_argument("--eeprom", type=Path, help="原始 EEPROM BIN，固件写入会同步修改文件")
    images.add_argument("--icf", type=Path, help="ICF 克隆文件，仅在本次运行中可写")
    parser.add_argument(
        "--hardware",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8520)
    parser.add_argument("--snapshot", type=Path, help="从指定快照文件恢复运行状态（暂停在快照时刻）")
    parser.add_argument("--nor", type=Path, help="并行 NOR 可写尾区（256 KiB，首次擦写时创建，默认 <EEPROM>.nor.bin）")
    parser.add_argument("--sd", type=Path, help="SD 卡镜像文件，固件与网页端写入会同步修改文件")
    parser.add_argument("--no-browser", default=True, action="store_true", help="不自动打开浏览器（默认）")
    args = parser.parse_args(argv)

    if args.command or args.mcp:
        from emu.server.mcp_server import serve
        if args.host not in ("localhost", "127.0.0.1"):
            parser.error("MCP 仅支持本机模拟器")
        if args.command:
            if args.mcp or any((args.dir, args.rom, args.ext, args.eeprom, args.icf, args.snapshot, args.dsp, args.sd, args.nor)):
                parser.error("连接已有实例请用 mcp --port，启动新实例请用 --mcp")
            serve(args.port)
            return 0

    use_jit = sys.implementation.name == "pypy"
    if use_jit:
        import pypyjit  # pyright: ignore[reportMissingImports]

        # Shorter traces reduce compilation cost in the branch-heavy RX decoder.
        pypyjit.set_param(trace_eagerness=10, trace_limit=3200)

    eeprom = b""
    try:
        if args.icf:
            eeprom = parse_icf(args.icf.read_text(encoding="ascii"))
        elif args.eeprom:
            with args.eeprom.open("r+b") as file:
                eeprom = file.read(EEPROM_SIZE + 1)
            if is_icf(args.eeprom, eeprom):
                parser.error("ICF 文件请使用 --icf，--eeprom 会写回原始 BIN")
            if len(eeprom) > EEPROM_SIZE:
                parser.error("EEPROM 镜像超过 256 KiB")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.dir is not None:
        if any(p is not None for p in (args.rom, args.dsp, args.ext)):
            parser.error("--dir 不能与 --rom/--dsp/--ext 同时指定")
        if not args.dir.is_dir():
            parser.error(f"固件目录不存在：{args.dir}")

        def _pick(names: tuple[str, ...]) -> Path:
            for name in names:
                candidate = args.dir / name
                if candidate.is_file():
                    return candidate
            parser.error(f"目录 {args.dir} 中缺少 {' / '.join(names)}")

        rom_path = _pick(("component1.patched.bin", "component1.bin"))
        dsp_path = _pick(("component3.bin",))
        ext_path = _pick(("component4.patched.bin", "component4.bin"))
    else:
        if not (args.rom and args.dsp and args.ext):
            parser.error("必须指定 --dir，或同时指定 --rom、--dsp 和 --ext")
        rom_path, dsp_path, ext_path = args.rom, args.dsp, args.ext
    rom, ext, dsp_rom = rom_path.read_bytes(), ext_path.read_bytes(), dsp_path.read_bytes()
    sd_image: bytearray | None = None
    if args.sd is not None:
        try:
            sd_image = bytearray(args.sd.read_bytes())
        except OSError as exc:
            parser.error(str(exc))
        if len(sd_image) < 512 * 1024 or len(sd_image) % 512:
            parser.error("SD 卡镜像大小必须是 512 字节的整数倍且至少为 512 KiB")
    if use_jit:
        started = time.perf_counter()
        # Only compiled traces survive. The live session starts with fresh RAM,
        # EEPROM, interrupt counters and the usual boot instruction budget.
        EmuSession(rom, ext, eeprom=eeprom, dsp_rom=dsp_rom).handle_action({"type": "tick", "count": 600})
        print(f"PyPy JIT 预热耗时 {time.perf_counter() - started:.3f} s", file=sys.stderr)
    try:
        session_kwargs: dict = {
            "eeprom": eeprom,
            "dsp_rom": dsp_rom,
            "snapshot": args.snapshot,
        }
        nor_path = args.nor
        if nor_path is not None and len(ext) != nor.END:
            parser.error("--nor 需要 16 MiB 的 component4 基础镜像")
        if nor_path is None and args.eeprom is not None:
            nor_path = args.eeprom.with_name(args.eeprom.name + ".nor.bin")
        if nor_path is not None:
            if not nor_path.parent.is_dir():
                parser.error(f"NOR 目录不存在：{nor_path.parent}")
            if nor_path.exists():
                for source in (rom_path, dsp_path, ext_path, args.eeprom, args.icf, args.sd, args.snapshot):
                    if source and nor_path.samefile(source):
                        parser.error("NOR 可写区不能与其他输入共用文件")
            session_kwargs["nor_path"] = nor_path
        if sd_image is not None:
            session_kwargs["sd_image"] = sd_image
        session = EmuSession(rom, ext, **session_kwargs)
    except (SnapshotError, ValueError, OSError) as exc:
        parser.error(str(exc))
    session.eeprom_path = args.eeprom
    session.sd_path = args.sd
    server = ThreadingHTTPServer((args.host, args.port), make_handler(session))
    url = f"http://{args.host}:{args.port}/"
    if args.mcp:
        from emu.server.mcp_server import serve
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            print(f"ID-52 UI Emulator listening at {url}", file=sys.stderr)
            serve(server.server_port)
        finally:
            server.shutdown()
            server.server_close()
        return 0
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
