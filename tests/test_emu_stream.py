import json
import threading
import unittest
from unittest.mock import Mock, patch

from wsproto import events

from emu.stream import EmulatorStream, RealtimePacer


class StreamTests(unittest.TestCase):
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
                patch("emu.stream.time.monotonic", side_effect=[0, 0.1, 0.35, 0.6, 0.85, 0.9]), \
                patch("emu.stream.time.monotonic_ns", side_effect=range(0, 200_000_000, 10_000_000)):
            stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        self.assertEqual([e.data for e in sent if isinstance(e, events.BytesMessage)], [b"A", b"B"])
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
                patch("emu.stream.time.monotonic", side_effect=[0, 1, 1.49, 1.5, 2, 2.1, 5]):
            stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        replies = [json.loads(e.data) for e in sent if isinstance(e, events.TextMessage)]
        self.assertEqual([r["running"] for r in replies], [False, True, True, True, False])
        self.assertEqual(sum(isinstance(e, events.BytesMessage) for e in sent), 1)

    @patch("emu.stream.time.monotonic_ns")
    def test_deadlines_compensate_overrun_and_ignore_pause(self, now):
        pacer = RealtimePacer()
        now.return_value = 0
        pacer.reset(600)
        self.assertEqual(pacer.delay(600), 0.005)
        now.return_value = 17_000_000
        self.assertEqual(pacer.delay(605), 0)
        self.assertEqual(pacer.delay(610), 0)
        self.assertEqual(pacer.delay(615), 0.003)
        now.return_value = 60_000_000_000
        self.assertEqual(pacer.delay(615), 0)
        self.assertEqual(pacer.delay(2615), 0.005)
        pacer.reset(615)
        self.assertEqual(pacer.delay(615), 0.005)
        pacer.enabled = False
        self.assertEqual(pacer.delay(615), 0)

    def test_encoder_routes_to_schedule_when_running_and_handle_when_paused(self):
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
                patch("emu.stream.time.monotonic", side_effect=[0, 0.1, 0.2, 0.3, 0.4]), \
                patch("emu.stream.time.monotonic_ns", side_effect=range(0, 100_000_000, 10_000_000)):
            stream.serve(Mock(), ws)
        session.handle_action.assert_called_once_with({"type": "encoder", "encoder": "DIAL", "delta": 1, "id": 1})
        session.schedule_encoder.assert_called_once_with({"type": "encoder", "encoder": "VOL", "delta": -1, "id": 3})
