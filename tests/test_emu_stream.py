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
        self.session._run_steps = Mock()
        self.stream = EmulatorStream(self.session)
        self.ws = Mock()

    def send(self, *actions, ws=None):
        messages = [json.dumps(action) for action in actions]
        with patch.object(self.stream, "messages", return_value=messages):
            self.stream.serve(Mock(), ws or self.ws)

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
        for tick in range(0, 150, 5):
            self.assertIsNone(frames.observe(bytes([tick]), tick, True))
        self.assertEqual(frames.observe(b"latest", 150, True), b"latest")
        self.assertIsNone(frames.observe(b"partial", 151, True))
        self.assertIsNone(frames.observe(b"latest", 152, True))
        self.assertIsNone(frames.pending)
        self.assertEqual(frames.observe(b"debug", 153, False), b"debug")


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
