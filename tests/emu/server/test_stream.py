import json
import random
import struct
import threading
import unittest
import zlib
from unittest.mock import Mock, patch

from wsproto import events

from emu.runtime.session import KEY_PRESS_TICKS, KEY_RELEASE_TICKS, EmuSession
from emu.server.stream import (
    FRAME_DEFLATE_MARKER,
    FRAME_MARKER,
    EmulatorStream,
    FrameCommitter,
    FrameEncoder,
    RealtimePacer,
)


class HoldTests(unittest.TestCase):
    def setUp(self):
        with patch.object(EmuSession, "_run_steps"):
            self.session = EmuSession(bytes(0x200000), b"")
        self.run_steps_mock = Mock()
        self.session._run_steps = self.run_steps_mock
        self.stream = EmulatorStream(self.session)
        self.ws = Mock()

    def send(self, *actions, ws=None):
        messages = [json.dumps(action) for action in actions]
        with patch.object(self.stream, "messages", return_value=messages):
            self.stream.serve(Mock(), ws or self.ws)

    def test_device_panel_controls_and_restored_telemetry(self):
        self.send(
            dict(type="dsp", band=1, message="HELLO", duration_ms=350, crc_error=True),
            dict(type="usb", connected=True, civ="FE FE A4 E0 03 FD"),
            dict(type="accessory", preset="speaker_mic"),
            dict(type="audio", pcm_base64="AQD//w==", channels=2),
        )
        saved = self.session.save_snapshot()
        self.send(dict(type="audio", action="clear"), dict(type="accessory", preset="none"))
        self.session.load_snapshot(saved)
        devices = self.stream.state_dict()["devices"]
        dsp = devices["dsp"]
        self.assertEqual(dsp["dv_rx_remaining_ms"], [0, 350])
        self.assertEqual(dsp["dv_rx_headers"][1]["message"], "HELLO")
        self.assertTrue(dsp["dv_rx_headers"][1]["crc_error"])
        self.assertEqual(devices["usb"]["traffic"][0]["size"], 6)
        self.assertEqual(devices["audio"]["rx_pending_frames"], 1)
        self.assertEqual(devices["accessory"]["preset"], "speaker_mic")

    def test_deep_standby_stops_at_rtc_and_input_boundaries(self):
        s = self.session
        del s._run_steps
        s._enter_deep_standby()
        s.rtc.epoch_ms = 125
        s.rtc._last_second = -1
        s._encoder_events.append((300, 0, 1))
        s._key_events.append((1200, "MENU"))
        steps, seq = s.cpu.steps, s.seq
        with patch.object(s.rtc, "advance", wraps=s.rtc.advance) as advance:
            s._advance_ticks(1200)
            self.assertEqual([c.args[0] for c in advance.call_args_list], [125, 300, 301, 1125, 1200])
        self.assertEqual(s.rtc.seconds(), 1)
        self.assertEqual(s.icu.ir[64], 1)
        self.assertEqual(s.mem.current_tick, 1200)
        self.assertEqual(s.cpu.steps, steps)
        self.assertEqual(s.seq, seq + 1200)
        self.assertFalse(s._encoder_events)
        self.assertIsNone(s._active_key)
        s._advance_ticks(1)
        self.assertEqual(s._active_key, "MENU")
        s._deep_wake_pending = True
        self.assertEqual(s.standby_idle_ticks(100), 0)

    @patch("emu.server.stream.time.monotonic_ns", return_value=0)
    def test_powered_off_dispatch_and_input_timestamp(self, now):
        s = self.session
        stream = self.stream
        s.cpu.waiting = True
        stream.driver = self.ws
        stream._start_clock()
        with patch.object(s, "backlight_on", return_value=False):
            self.assertEqual(stream._dispatch(), 0.050)
            now.return_value = 50_000_000
            stream._dispatch()
            self.assertEqual(s.ticks, 50)
            self.assertEqual(self.run_steps_mock.call_count, 50)
            now.return_value = 67_000_000
            self.send({"type": "key_hold", "key": "PWR"})
            self.assertEqual(s._hold_start, 67)
            self.assertEqual(stream._dispatch(), 0.005)
            now.return_value = 72_000_000
            stream._dispatch()
            self.assertEqual(s._active_key, "PWR")

    @patch("emu.server.stream.time.monotonic_ns", return_value=0)
    def test_background_input_interrupts_idle_wait(self, now):
        stream = self.stream
        s = self.session
        s._enter_deep_standby()
        stream.driver = threading.current_thread()
        stream._start_clock()

        def enqueue(delay):
            self.assertEqual(delay, 0.050)
            now.return_value = 18_000_000
            with s.lock:
                stream.remote_action({"type": "encoder", "encoder": "VOL", "delta": 1})
                self.assertTrue(stream._driver_wake.is_set())
                self.assertEqual(s._encoder_events[0][0], 18)
                stream.remote_action({"type": "pause"})

        with patch.object(stream._driver_wake, "wait", side_effect=enqueue) as wait:
            stream._drive(s.snapshot_epoch)
        wait.assert_called_once()

    def test_fast_taps_preserve_minimum_and_release_gap(self):
        self.send({"type": "run"}, {"type": "key_hold", "key": "MENU"},
                  {"type": "key_release"}, {"type": "key_hold", "key": "MAIN"})
        s = self.session
        self.assertEqual(s.ticks, 0)
        s._advance_ticks(KEY_PRESS_TICKS)
        self.assertEqual(s._active_key, "MENU")
        s._advance_ticks(KEY_RELEASE_TICKS)
        self.assertIsNone(s._active_key)
        s._advance_ticks(1500)
        self.assertEqual(s._active_key, "MAIN")
        self.send({"type": "key_release"})
        s._advance_ticks(1)
        self.assertIsNone(s._active_key)

    def test_cancel_before_scan_and_disconnect_after_scan(self):
        hold = {"type": "key_hold", "key": "MENU"}
        self.send({"type": "run"}, hold, {"type": "key_cancel"})
        self.assertFalse(self.session._key_events)
        self.send(hold)
        self.session._advance_ticks(10)
        self.send({"type": "key_release"}, ws=Mock())
        self.assertIs(self.stream.key_owner, self.ws)
        self.stream._cancel_key(self.ws)
        self.assertIsNone(self.session._active_key)
        self.assertIsNone(self.stream.key_owner)

    def test_pause_cancels_hold(self):
        self.send({"type": "run"}, {"type": "key_hold", "key": "MENU"})
        self.session._advance_ticks(50)
        self.send({"type": "pause"})
        self.assertIsNone(self.session._active_key)
        self.assertIsNone(self.stream.key_owner)

    def test_paused_replay_once_on_release(self):
        with patch("emu.server.stream.time.perf_counter", side_effect=[10, 11.5]):
            self.send({"type": "key_hold", "key": "MAIN"})
            self.assertEqual(self.session.ticks, 0)
            self.send({"type": "key_release"}, {"type": "key_release"})
        self.assertEqual(self.session.ticks, 0)
        self.session._advance_ticks(1500)
        self.assertEqual(self.session._active_key, "MAIN")
        self.session._advance_ticks(1)
        self.assertIsNone(self.session._active_key)


    def test_simultaneous_multi_key_hold_and_independent_release(self):
        self.send({"type": "run"}, {"type": "key_hold", "key": "RIGHT"}, {"type": "key_hold", "key": "MAIN"})
        s = self.session
        s._advance_ticks(1)
        self.assertEqual(s._active_keys, {"RIGHT", "MAIN"})
        self.send({"type": "key_release", "key": "MAIN"})
        s._advance_ticks(KEY_PRESS_TICKS)
        self.assertEqual(s._active_keys, {"RIGHT"})
        self.send({"type": "key_release", "key": "RIGHT"})
        s._advance_ticks(1)
        self.assertEqual(s._active_keys, set())

    def test_inputs_do_not_buy_time(self):
        for _ in range(10):
            self.stream.remote_action({"type": "key", "key": "MENU"})
            self.stream.remote_action({"type": "encoder", "encoder": "VOL", "delta": 1})
        self.assertEqual(self.session.ticks, 0)
        self.send({"type": "run"})
        for kind in ("tick", "steps", "step10k"):
            with self.assertRaises(ValueError):
                self.stream.remote_action({"type": kind})
        self.assertEqual(self.session.ticks, 0)


class StreamTests(unittest.TestCase):
    def test_pending_frame_rechecked_before_refresh_deadline(self):
        session = Mock(ticks=0, lock=threading.RLock(), status="max_steps")
        session.state_dict.return_value = {}
        stream = EmulatorStream(session)
        ws = Mock()

        def messages(*args):
            yield '{"type":"run"}'
            for tick in (5, 10, 15, 20, 25):
                session.ticks = tick
                yield '{"type":"encoder"}' if tick == 5 else None

        session.frame_raw.side_effect = [b"A", b"A", b"partial", b"B", b"B", b"B", b"B"]
        with patch.object(stream, "messages", messages), patch("emu.server.stream.time.monotonic", return_value=0):
            stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        self.assertEqual(
            [e.data for e in sent if isinstance(e, events.BytesMessage)],
            [b"\x01A", b"\x01B"],
        )

    def test_animation_timeout_and_pause(self):
        frames = FrameCommitter()
        limit = FrameCommitter.MAX_WAIT_TICKS
        for tick in range(0, limit, 5):
            self.assertIsNone(frames.observe(bytes([tick]), tick, True))
        self.assertEqual(frames.observe(b"latest", limit, True), b"latest")
        self.assertIsNone(frames.observe(b"partial", limit + 1, True))
        self.assertIsNone(frames.observe(b"latest", limit + 2, True))
        self.assertIsNone(frames.pending)
        self.assertEqual(frames.observe(b"debug", limit + 3, False), b"debug")

    def test_high_frequency_animation_supports_60hz_interval(self):
        session = Mock(ticks=0, lock=threading.RLock(), status="max_steps")
        session.state_dict.return_value = {}
        stream = EmulatorStream(session)
        ws = Mock()

        session.frame_raw.side_effect = lambda: bytes([(session.ticks // 16) & 0xFF])

        def messages(*args):
            yield '{"type":"settings","interval":16,"auto":true}'
            yield '{"type":"run"}'
            for t in range(5, 1005, 5):
                session.ticks = t
                yield None

        with patch.object(stream, "messages", messages), \
                patch("emu.server.stream.time.monotonic", side_effect=lambda: session.ticks / 1000.0):
            stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        delivered = [e.data for e in sent if isinstance(e, events.BytesMessage)]
        # 1 initial frame + continuous 60 Hz updates over 1 second should deliver >= 45 FPS.
        self.assertGreaterEqual(len(delivered), 45)


    def test_frame_and_state_deadlines_are_independent(self):
        session = Mock(ticks=0, lock=threading.RLock(), status="max_steps")
        session.state_dict.return_value = {"status": "max_steps"}
        session.frame_raw.side_effect = [b"A", b"A", b"A", b"B", b"B", b"B"]
        stream = EmulatorStream(session)
        ws = Mock()
        messages = [
            '{"type":"run","id":1}', None, None, None,
            '{"type":"pause","id":2}',
        ]
        with patch.object(stream, "messages", return_value=messages), \
                patch("emu.server.stream.time.monotonic", side_effect=[0, 0.1, 0.35, 0.6, 0.85, 0.9]), \
                patch("emu.server.stream.time.monotonic_ns", side_effect=range(0, 200_000_000, 10_000_000)):
            stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        self.assertEqual(
            [e.data for e in sent if isinstance(e, events.BytesMessage)],
            [b"\x01A", b"\x01B"],
        )
        replies = [json.loads(e.data) for e in sent if isinstance(e, events.TextMessage)]
        self.assertEqual([r.get("id") for r in replies], [None, 1, None, 2])
        self.assertEqual([r["running"] for r in replies], [False, True, True, False])
        self.assertEqual(session.handle_action.call_count, 3)
        self.assertIsNone(stream.driver)

    def test_state_without_auto_refresh_and_no_idle_heartbeat(self):
        session = Mock(ticks=0, lock=threading.RLock(), status="max_steps")
        session.state_dict.return_value = {}
        session.frame_raw.return_value = b"A"
        stream = EmulatorStream(session)
        ws = Mock()
        messages = [
            '{"type":"settings","auto":false,"chunk":5,"interval":1000}',
            '{"type":"run"}', None, None, None, '{"type":"pause"}', None,
        ]
        with patch.object(stream, "messages", return_value=messages), \
                patch("emu.server.stream.time.monotonic", side_effect=[0, 1, 1.49, 1.5, 2, 2.1, 5]):
            stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        replies = [json.loads(e.data) for e in sent if isinstance(e, events.TextMessage)]
        self.assertEqual([r["running"] for r in replies], [False, True, True, True, False])
        self.assertEqual(sum(isinstance(e, events.BytesMessage) for e in sent), 1)

    def test_canonical_frames_are_encoded_unless_raw_requested(self):
        frame = b"\x12\x34" * (320 * 280)
        for raw_frames, expected in ((False, FRAME_DEFLATE_MARKER), (True, FRAME_MARKER)):
            session = Mock(ticks=0, lock=threading.RLock(), status="max_steps")
            session.state_dict.return_value = {}
            session.frame_raw.return_value = frame
            stream = EmulatorStream(session)
            ws = Mock()
            with patch.object(stream, "messages", return_value=[]), \
                    patch("emu.server.stream.time.monotonic", return_value=0):
                stream.serve(Mock(), ws, raw_frames=raw_frames)
            sent = [call.args[0] for call in ws.send.call_args_list]
            binary = [e.data for e in sent if isinstance(e, events.BytesMessage)]
            self.assertEqual(len(binary), 1)
            self.assertEqual(binary[0][:1], expected)
            payload = zlib.decompress(binary[0][1:]) if expected == FRAME_DEFLATE_MARKER else binary[0][1:]
            self.assertEqual(payload, frame)

    def test_audio_chunks_and_reset_marker_use_separate_binary_types(self):
        session = Mock(ticks=0, lock=threading.RLock(), status="max_steps")
        session.state_dict.return_value = {}
        session.frame_raw.return_value = b"F"
        session.take_audio.side_effect = [b"", b"\x00\x01\x02\x03", b""]
        stream = EmulatorStream(session)
        ws = Mock()
        messages = ['{"type":"reset","id":1}', None]
        with patch.object(stream, "messages", return_value=messages), \
                patch("emu.server.stream.time.monotonic", return_value=0):
            stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        binary = [e.data for e in sent if isinstance(e, events.BytesMessage)]
        self.assertEqual(binary, [b"\x01F", b"\x02\x00\x01\x02\x03", b"\x03"])
        session.handle_action.assert_called_once_with({"type": "reset", "id": 1})

    @patch("emu.server.stream.time.monotonic_ns")
    def test_deadlines_compensate_overrun_and_ignore_pause(self, now):
        pacer = RealtimePacer()
        now.return_value = 0
        pacer.reset(600)
        self.assertEqual(pacer.delay(600), 0.005)
        now.return_value = 17_000_000
        self.assertTrue(pacer.ready(605))
        self.assertEqual(pacer.delay(610), 0.004)
        now.return_value = 21_000_000
        self.assertTrue(pacer.ready(610))
        self.assertEqual(pacer.delay(615), 0.004)
        now.return_value = 25_000_000
        self.assertTrue(pacer.ready(615))
        self.assertEqual(pacer.delay(620), 0.004)
        now.return_value = 60_000_000_000
        self.assertTrue(pacer.ready(620))
        self.assertEqual(pacer.delay(625), 0.005)
        pacer.reset(615)
        self.assertEqual(pacer.delay(615), 0.005)
        pacer.enabled = False
        self.assertEqual(pacer.delay(615), 0)

    @patch("emu.server.stream.time.monotonic_ns")
    def test_realtime_recovers_repeated_jitter_without_drift_or_overshoot(self, now):
        now.return_value = 0
        pacer = RealtimePacer()
        pacer.reset(0)
        ticks = 0
        for ms in range(1, 10001):
            now.return_value = ms * 1_000_000
            # Simulate an 8 ms scheduling stall every 100 ms.
            if 40 <= ms % 100 < 48:
                continue
            if pacer.ready(ticks):
                ticks += pacer.chunk
                self.assertFalse(pacer.ready(ticks))
            self.assertLessEqual(ticks, ms)
        self.assertEqual(ticks, 10000)

    def test_encoder_always_scheduled(self):
        session = Mock(ticks=0, lock=threading.RLock(), status="max_steps")
        session.state_dict.return_value = {"status": "max_steps"}
        session.frame_raw.return_value = b"A"
        stream = EmulatorStream(session)
        ws = Mock()
        messages = [
            '{"type":"encoder","encoder":"DIAL","delta":1,"id":1}',
            '{"type":"run","id":2}',
            '{"type":"encoder","encoder":"VOL","delta":-1,"id":3}',
            '{"type":"pause","id":4}',
        ]
        with patch.object(stream, "messages", return_value=messages), \
                patch("emu.server.stream.time.monotonic", side_effect=[0, 0.1, 0.2, 0.3, 0.4]), \
                patch("emu.server.stream.time.monotonic_ns", side_effect=range(0, 100_000_000, 10_000_000)):
            stream.serve(Mock(), ws)
        session.handle_action.assert_not_called()
        self.assertEqual([c.args[0]["encoder"] for c in session.schedule_encoder.call_args_list], ["DIAL", "VOL"])

    @patch("emu.server.stream.time.monotonic_ns")
    def test_tick_rollback_reanchors_run_metrics_and_committer(self, now):
        session = Mock(ticks=142_975, lock=threading.RLock(), status="max_steps")
        stream = EmulatorStream(session)
        now.return_value = 10_000_000_000
        stream._start_clock()
        now.return_value = 12_000_000_000
        stream._measure(7_548)
        self.assertEqual(stream.run_ticks, 0)
        self.assertEqual(stream.run_elapsed_ns, 0)
        self.assertIsNone(stream.run_ratio)
        now.return_value = 12_500_000_000
        stream._measure(8_048)
        self.assertEqual(stream.run_ticks, 500)
        assert stream.run_ratio is not None
        self.assertAlmostEqual(stream.run_ratio, 1.0)

        frames = FrameCommitter()
        self.assertIsNone(frames.observe(b"A", 142_975, True))
        self.assertIsNone(frames.observe(b"A", 10, True))
        self.assertEqual(frames.observe(b"A", 25, True), b"A")


class FrameEncoderTests(unittest.TestCase):
    WIDTH = 320
    HEIGHT = 280

    def frame(self, fill=0xFFFF):
        return struct.pack(">H", fill) * (self.WIDTH * self.HEIGHT)

    def test_short_frames_keep_raw_marker(self):
        self.assertEqual(FrameEncoder().encode(b"A"), FRAME_MARKER + b"A")

    def test_full_frame_is_compressed_and_round_trips(self):
        frame = self.frame()
        message = FrameEncoder().encode(frame)
        self.assertEqual(message[:1], FRAME_DEFLATE_MARKER)
        self.assertEqual(zlib.decompress(message[1:]), frame)
        self.assertLess(len(message), len(frame) // 100)

    def test_incompressible_frame_falls_back_to_raw(self):
        frame = random.Random(0).randbytes(self.WIDTH * self.HEIGHT * 2)
        message = FrameEncoder().encode(frame)
        self.assertEqual(message[:1], FRAME_MARKER)
        self.assertEqual(message[1:], frame)
