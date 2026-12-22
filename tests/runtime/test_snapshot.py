"""Tests for emulator runtime snapshot save/restore (API, HTTP, CLI, determinism)."""

from __future__ import annotations

import io
import json
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from wsproto import events

from emu.hardware.board.keypad_id52 import KeypadMatrix
from emu.hardware.board.subcpu import encode_frame
from emu.runtime.session import EmuSession
from emu.runtime.snapshot import SNAPSHOT_FORMAT, SNAPSHOT_VERSION, SnapshotError
from emu.server.stream import AUDIO_FLUSH_MARKER, EmulatorStream
from emu.ui_server import make_handler
from tests.support.runtime_fixture import write_runtime


def _make_rom(loop_insn: bytes = b"\x00\x00\x00\x00") -> bytes:
    """Create a 2 MiB ROM with reset vector at 0xFFE00000 and an infinite BRA loop."""
    rom = bytearray(b"\xff" * 0x200000)
    # Reset vector at 0xFFFFFFFC -> offset 0x1FFFFC (big-endian 0xFFE00000).
    rom[0x1FFFFC:0x200000] = (0xFFE00000).to_bytes(4, "big")
    # Put simple instructions at 0xFFE00000 (word-swapped for RX fetch: addr ^ 3).
    # 0x03 = NOP, 0x2E 0xFE = BRA.B -2 (loops at 0xFFE00002 -> 0xFFE00002).
    # In big-endian ROM: bytes [0..3] are fetched at [3, 2, 1, 0].
    # Place NOP, NOP, BRA.B 0 (0x2E, 0x00) -> word bytes: [0x03, 0x03, 0x2E, 0x00]
    word = bytes([0x00, 0x2E, 0x03, 0x03]) if loop_insn == b"\x00\x00\x00\x00" else loop_insn
    rom[0:len(word)] = word
    return bytes(rom)


class SnapshotTests(unittest.TestCase):
    def _new_session(self, *, rom: bytes | None = None, ext: bytes = b"", dsp: bytes = b"") -> EmuSession:
        with patch.object(EmuSession, "_run_steps"):
            return EmuSession(rom or _make_rom(), ext, dsp_rom=dsp)

    def test_pending_mic_and_dsp_audio(self):
        session = self._new_session()
        session.audio.push_mic_samples([(123, -456)], stereo=True)
        session.audio.push_dsp_samples([789])
        session.handle_action(dict(type="accessory", preset="speaker_mic", mic_ptt=True))
        saved = session.save_snapshot()
        session.handle_action(dict(type="accessory", preset="none"))
        session.audio.clear_mic_samples()
        session.load_snapshot(saved)
        assert session.subcpu is not None
        self.assertTrue(session.subcpu.mic_ptt_pressed)
        self.assertEqual(list(session.audio._rx_samples), [(123, -456)])
        self.assertEqual(list(session.audio._dsp_samples), [789])

    def test_legacy_snapshot_resets_new_devices(self):
        session = self._new_session()
        legacy = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(session.save_snapshot())) as src, zipfile.ZipFile(legacy, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                if name == "manifest.json":
                    manifest = json.loads(data)
                    for key in ("usb", "codec", "accessory"):
                        del manifest[key]
                    for key in ("mic_pcm", "dsp_pcm", "dsp_frames_consumed"):
                        del manifest["audio"][key]
                    data = json.dumps(manifest)
                dst.writestr(name, data)
        session.usb.set_vbus(True)
        session.codec.i2c_writes = 10
        session.accessory.configure(preset="speaker_mic", mic_ptt=True)
        session.audio.push_mic_samples([1])
        session.load_snapshot(legacy.getvalue())
        self.assertFalse(session.usb.vbus_connected)
        self.assertFalse(session.codec.initialized)
        assert session.subcpu is not None
        self.assertFalse(session.subcpu.mic_ptt_pressed)
        self.assertEqual(session.accessory.preset, "none")
        self.assertEqual(session.audio.rx_pending_frames, 0)

    def test_rf_mid_sweep(self):
        session = self._new_session()
        assert session.subcpu is not None
        session.rf.configure([dict(frequency_hz=146010000, bandwidth_hz=4000, strength=100)])
        for hz in (145995000, 146000000, 146005000, 146010000):
            session.ticks += 25
            session.subcpu._process_tx_frame(encode_frame(8, hz.to_bytes(4, "big")))
        snapshot = session.save_snapshot()
        session.subcpu._process_tx_frame(encode_frame(20, b"\x02"))
        self.assertEqual(session.rf.activity(0), "off")
        session.load_snapshot(snapshot)
        self.assertEqual(session.rf.activity(0), "scanning")
        session.ticks += 60
        session.rf.tick(session.ticks)
        self.assertEqual(session.rf.activity(0), "receiving")
        session.subcpu._process_tx_frame(encode_frame(10, (146005000).to_bytes(4, "big")[2:]))
        self.assertEqual(session.rf.tuned[0], 146005000)

    def test_power_roundtrip_and_reset(self):
        session = self._new_session()
        session.handle_action({"type": "power", "source": "dry", "mv": 7600})
        for source, mv in (("dry", -1), ("lithium", 9000), ("unknown", 1), ("dry", 7.6)):
            with self.assertRaises(ValueError):
                session.handle_action({"type": "power", "source": source, "mv": mv})
        session.handle_action({"type": "power", "external_mv": 13800})
        assert session.subcpu is not None
        self.assertFalse(session.subcpu.external_connected)
        self.assertEqual(session.subcpu.build_status_payload()[36:38], bytes(2))
        payload = session.subcpu.build_status_payload()
        snapshot = session.save_snapshot()
        session.handle_action({"type": "reset"})
        self.assertEqual(session.subcpu.build_status_payload(), payload)
        session.handle_action({"type": "power", "source": "external"})
        session.load_snapshot(snapshot)
        self.assertEqual(session.state_dict()["power_source"], "dry")
        self.assertEqual(session.state_dict()["power_mv"], 7600)
        self.assertEqual(session.state_dict()["external_mv"], 13800)
        self.assertEqual(session.subcpu.build_status_payload(), payload)

    def test_ptt_roundtrip(self):
        session = self._new_session()
        session._set_key("PTT")
        state = session.save_snapshot()
        session._set_key(None)
        assert session.subcpu is not None
        self.assertEqual(session.subcpu.build_status_payload()[51], 1)
        session.load_snapshot(state)
        self.assertEqual(session.subcpu.build_status_payload()[51], 0)
        session._set_key(None)
        self.assertEqual(session.subcpu.build_status_payload()[51], 1)

    def test_full_state_roundtrip_file_and_bytes(self):
        session = self._new_session(ext=b"EXTFLASH" * 16, dsp=b"\x00" * 0x40000)

        # Mutate state across CPU, memory, and every peripheral.
        session.seq = 42
        session.ticks = 1234
        session.exec_wall_ms = 56.7
        session.status = "max_steps"
        session.firmware_warning = "test warning"
        session._active_key = "MENU"
        session._pressed_key = "MENU"
        session._key_events.append((1240, None))
        session._key_ready = 1230
        session._hold_start = 1200
        session._encoders = [3, -2]
        session._encoder_events.append((1250, 0, 1))
        session._stall_anchor = 0xFFE00100
        session._stall_lo = 0xFFE00100
        session._stall_hi = 0xFFE00110
        session._stall_ticks = 99

        session.mem.ram_low[0x1234] = 0xAB
        session.mem.ram_high[0x567] = 0xCD
        session.mem.ext_ram[0x123456] = 0xEF
        session.mem.current_tick = 1234
        session.mem._progress_epoch = 7
        session.mem.unmapped_accesses.append(("r8", 0x12345678, 0))
        session.mem.invalid_accesses.append(("w16", 0x87654321, 2, 0x1234))

        session.cpu.r = [0x1000 + i for i in range(16)]
        session.cpu.pc = 0xFFE00002
        session.cpu.psw = 0x00030005
        session.cpu.isp = 0x00010000
        session.cpu.usp = 0x00020000
        session.cpu.intb = 0xFFE01000
        session.cpu.bpsw = 0x11111111
        session.cpu.bpc = 0x22222222
        session.cpu.fintv = 0x33333333
        session.cpu.fpsw = 0x44444444
        session.cpu.acc = 0x5555555566666666
        session.cpu.waiting = True
        session.cpu.steps = 987654
        session.cpu.breakpoints = {0xFFE00010, 0xFFE00020}

        session.system.mstpcra = 0x12345678
        session.system.software_resets = 2
        session.icu.ir[164] = 1
        session.icu.ier[20] = 0x10
        session.icu.ipr[164] = 5
        session.icu.delivered[164] = 77

        session.timers._last_steps = 987654
        session.timers._cmt[0].cmcnt = 321
        session.timers._cmt[0].running = True
        session.timers._tpu[1].tcnt = 456
        session.timers._tpu[1].running = True
        session.timers._cmtw.cmwcnt = 789

        session.gpio.podr[3] = 0x55
        session.gpio.ext_drive[1] = 0xAA

        session.spiflash._read_addr = 0x1234
        session.spiflash._rx_queue.extend([0x11, 0x22])
        session.dsp._position = 5
        session.adc.set_channel(0, 3, 0x0ABC)
        session.adc.conversions = 9

        assert session.subcpu is not None
        assert isinstance(session.keypad, KeypadMatrix)
        session.subcpu.encoders = [10, 20]
        session.subcpu.tx_frames = 12
        session.subcpu._rx_queue.append(b"\xfc\x00\xfe")
        session.keypad.pressed_keys.add("MENU")
        session.keypad._latched_rows = 0xFFF0

        session.eeprom[0x100] = 0x42
        session.eeprom_dev.writes = 3
        session.eeprom_dev._write_buf.append((0x100, 0x42))

        session.lcd._gram[100:104] = b"\x12\x34\x56\x78"
        session.lcd.display_on = True
        session.lcd.generation = 15
        session.lcd.total_frames = 8

        session.rtc.start = datetime(2025, 6, 1, 12, 30, 0)
        session.rtc.epoch_ms = 500
        session.rtc._regs[0x10] = 0x59

        session.mem.write_u16(0x88042, 0x017F)
        session.audio.frames_consumed = 320
        session.audio.beeps_played = 4
        session.audio._pending.extend(b"\x01\x02\x03\x04")
        session.audio.dmac0.source = 0x00004000
        session.audio.dmac0.enabled = True

        with TemporaryDirectory(prefix="id52-test-") as tmp:
            snap_path = Path(tmp) / "test.id52snap"
            raw = session.save_snapshot(snap_path)
            self.assertTrue(snap_path.is_file())
            self.assertEqual(snap_path.read_bytes(), raw)

            with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.json", names)
                self.assertIn("ram_low.bin", names)
                self.assertIn("audio_pending.bin", names)
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                self.assertEqual(manifest["format"], SNAPSHOT_FORMAT)
                self.assertEqual(manifest["version"], SNAPSHOT_VERSION)
                self.assertEqual(manifest["summary"]["ticks"], 1234)

            restored = self._new_session(ext=b"EXTFLASH" * 16, dsp=b"\x00" * 0x40000)
            restored.load_snapshot(snap_path)

        self.assertEqual(restored.seq, 42)
        self.assertEqual(restored.ticks, 1234)
        self.assertEqual(restored.exec_wall_ms, 56.7)
        self.assertEqual(restored.status, "max_steps")
        self.assertEqual(restored.firmware_warning, "test warning")
        self.assertEqual(restored._active_key, "MENU")
        self.assertEqual(list(restored._key_events), [(1240, None)])
        self.assertEqual(restored._encoders, [3, -2])
        self.assertEqual(list(restored._encoder_events), [(1250, 0, 1)])

        self.assertEqual(restored.mem.ram_low[0x1234], 0xAB)
        self.assertEqual(restored.mem.ram_high[0x567], 0xCD)
        self.assertEqual(restored.mem.ext_ram[0x123456], 0xEF)
        self.assertEqual(restored.mem.unmapped_accesses, [("r8", 0x12345678, 0)])
        self.assertEqual(restored.mem.invalid_accesses, [("w16", 0x87654321, 2, 0x1234)])

        self.assertEqual(restored.cpu.r, [0x1000 + i for i in range(16)])
        self.assertEqual(restored.cpu.pc, 0xFFE00002)
        self.assertEqual(restored.cpu.psw, 0x00030005)
        self.assertEqual(restored.cpu.acc, 0x5555555566666666)
        self.assertTrue(restored.cpu.waiting)
        self.assertEqual(restored.cpu.steps, 987654)
        self.assertEqual(restored.cpu.breakpoints, {0xFFE00010, 0xFFE00020})

        self.assertEqual(restored.system.mstpcra, 0x12345678)
        self.assertEqual(restored.icu.ir[164], 1)
        self.assertEqual(restored.icu.delivered[164], 77)
        self.assertEqual(restored.timers._cmt[0].cmcnt, 321)
        self.assertTrue(restored.timers._cmt[0].running)
        self.assertEqual(restored.timers._tpu[1].tcnt, 456)
        self.assertEqual(restored.timers._cmtw.cmwcnt, 789)
        self.assertEqual(restored.gpio.podr[3], 0x55)
        self.assertEqual(list(restored.spiflash._rx_queue), [0x11, 0x22])
        self.assertEqual(restored.dsp._position, 5)
        self.assertEqual(restored.adc.get_channel(0, 3), 0x0ABC)
        assert restored.subcpu is not None
        assert restored.keypad is not None
        self.assertEqual(restored.subcpu.encoders, [10, 20])
        self.assertEqual(list(restored.subcpu._rx_queue), [b"\xfc\x00\xfe"])
        self.assertEqual(restored.keypad.pressed_keys, {"MENU"})
        self.assertEqual(restored.eeprom[0x100], 0x42)
        self.assertIs(restored.eeprom, restored.eeprom_dev.data)
        self.assertEqual(restored.eeprom_dev.writes, 3)
        self.assertEqual(restored.lcd.snapshot()[0], 15)
        self.assertEqual(restored.lcd._gram[100:104], b"\x12\x34\x56\x78")
        self.assertEqual(restored.rtc.start, datetime(2025, 6, 1, 12, 30, 0))
        self.assertEqual(restored.state_dict()["backlight_dac"], 0x017F)
        self.assertEqual(restored.audio.frames_consumed, 320)
        self.assertEqual(restored.audio.take(), b"\x01\x02\x03\x04")
        self.assertEqual(restored.audio.dmac0.source, 0x00004000)

    def test_deterministic_resume_after_snapshot(self):
        rom = _make_rom()
        s1 = EmuSession(rom, b"")
        s1.handle_action({"type": "tick", "count": 5})
        snap = s1.save_snapshot()
        s1.handle_action({"type": "tick", "count": 10})

        s2 = EmuSession(rom, b"", snapshot=snap)
        self.assertEqual(s2.ticks, 5)
        s2.handle_action({"type": "tick", "count": 10})

        self.assertEqual(s1.cpu.pc, s2.cpu.pc)
        self.assertEqual(s1.cpu.r, s2.cpu.r)
        self.assertEqual(s1.cpu.steps, s2.cpu.steps)
        self.assertEqual(s1.ticks, s2.ticks)
        self.assertEqual(s1.mem.ram_low, s2.mem.ram_low)
        self.assertEqual(s1.mem.ram_high, s2.mem.ram_high)
        self.assertEqual(s1.icu.delivered, s2.icu.delivered)

    def test_rom_mismatch_and_corrupt_snapshot_errors(self):
        s1 = self._new_session(rom=_make_rom())
        snap = s1.save_snapshot()

        other_rom = bytearray(_make_rom())
        other_rom[0x100] = 0x42
        s2 = self._new_session(rom=bytes(other_rom))
        with self.assertRaises(SnapshotError):
            s2.load_snapshot(snap)
        # Can override check explicitly when needed.
        s2.load_snapshot(snap, verify_rom=False)

        with self.assertRaises(SnapshotError):
            s2.load_snapshot(b"not a zip archive")

        bad_zip = io.BytesIO()
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("manifest.json", "{}")
        with self.assertRaises(SnapshotError):
            s2.load_snapshot(bad_zip.getvalue())

    def test_http_snapshot_endpoints_and_stream_sync(self):
        session = self._new_session()
        session.ticks = 77
        session.mem.ram_low[0x10] = 0x99

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(session))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot") as resp:
                self.assertEqual(resp.status, 200)
                snap_bytes = resp.read()

            # Mutate session, then restore via POST /api/snapshot.
            session.ticks = 999
            session.mem.ram_low[0x10] = 0x00

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/snapshot",
                data=snap_bytes,
                method="POST",
                headers={"Content-Type": "application/octet-stream"},
            )
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(payload["ticks"], 77)
            self.assertEqual(session.mem.ram_low[0x10], 0x99)

            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/snapshot",
                data=b"invalid",
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()

        # Verify EmulatorStream pauses and flushes audio when snapshot_epoch advances.
        stream = EmulatorStream(session)
        ws = Mock()
        with patch.object(EmuSession, "_run_steps"):
            def msgs(*args):
                yield '{"type":"run","id":1}'
                session.load_snapshot(snap_bytes)
                yield None

            with patch.object(stream, "messages", msgs), \
                    patch("emu.server.stream.time.monotonic", return_value=0), \
                    patch("emu.server.stream.time.monotonic_ns", return_value=0):
                stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        self.assertIn(AUDIO_FLUSH_MARKER, [e.data for e in sent if isinstance(e, events.BytesMessage)])
        replies = [json.loads(e.data) for e in sent if isinstance(e, events.TextMessage)]
        self.assertFalse(replies[-1]["running"])

    def test_cli_snapshot_flag_skips_cold_boot(self):
        from emu import ui_server

        with TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp)
            snap_path = root / "booted.id52snap"
            write_runtime(root)
            device = ui_server.open_directory(root)
            s = EmuSession(b"", b"", eeprom=device.eeprom, mounts=device.mounts)
            s.ticks = 321
            s.mem.ram_low[0x20] = 0x5A
            s.save_snapshot(snap_path)

            with (
                patch.object(ui_server, "ThreadingHTTPServer"),
                patch.object(ui_server, "make_handler") as handler,
                patch.object(ui_server, "sys") as runtime,
                patch("builtins.print"),
            ):
                runtime.implementation.name = "cpython"
                ui_server.main([
                    "--dir", str(root),
                    "--snapshot", str(snap_path),
                ])
                loaded = handler.call_args.args[0]
                self.assertEqual(loaded.ticks, 321)
                self.assertEqual(loaded.mem.ram_low[0x20], 0x5A)
