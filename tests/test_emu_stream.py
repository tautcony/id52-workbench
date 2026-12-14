import json
import threading
import unittest
from unittest.mock import Mock, patch

from wsproto import events

from emu.stream import EmulatorStream


class StreamTests(unittest.TestCase):
    def test_running_sends_only_changed_frames_and_command_replies(self):
        session = Mock(lock=threading.RLock(), status="max_steps")
        session.state_dict.return_value = {"status": "max_steps"}
        session.frame_raw.side_effect = [b"A", b"A", b"A", b"B", b"B", b"B"]
        stream = EmulatorStream(session)
        ws = Mock()
        messages = [
            '{"type":"run","id":1}', None, None, None,
            '{"type":"pause","id":2}',
        ]
        with patch.object(stream, "messages", return_value=messages), \
                patch("emu.stream.time.monotonic", side_effect=range(6)):
            stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        self.assertEqual([e.data for e in sent if isinstance(e, events.BytesMessage)], [b"A", b"B"])
        replies = [json.loads(e.data) for e in sent if isinstance(e, events.TextMessage)]
        self.assertEqual([r.get("id") for r in replies], [None, 1, None, 2])
        self.assertEqual([r["running"] for r in replies], [False, True, True, False])
        self.assertEqual(session.handle_action.call_count, 3)
        self.assertIsNone(stream.driver)
