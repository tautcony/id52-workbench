import importlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

try:
    _token_usage = importlib.import_module("tools.token_usage")
except ModuleNotFoundError:
    _token_usage = None


@unittest.skipIf(_token_usage is None, "tools.token_usage is not present")
class TokenUsageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="id52-test-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "project name"

    def log(self, name, *events):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(map(json.dumps, events)), encoding="utf8")

    def test_codex(self):
        def usage(n):
            counts = dict(input_tokens=n, cached_input_tokens=5, output_tokens=n)
            return dict(type="event_msg", payload=dict(type="token_count", info=dict(total_token_usage=counts)))

        def turn(model):
            return dict(type="turn_context", payload=dict(model=model))

        for folder in ("sessions", "archived_sessions"):
            self.log(
                f".codex/{folder}/a.jsonl",
                dict(payload=dict(cwd=str(self.root / "sub"), id="1")),
                turn("A"),
                usage(10),
                turn("B"),
                usage(10),
                usage(15),
            )
        self.log(".codex/sessions/b.jsonl", dict(payload=dict(cwd=str(self.root) + "2")), turn("A"), usage(10))
        assert _token_usage is not None
        self.assertEqual(
            _token_usage.collect(self.root, self.home), ({("ChatGPT/Codex", "A"): [5, 5, 10], ("ChatGPT/Codex", "B"): [5, 0, 5]}, {})
        )

    def test_harness_and_gemini(self):
        self.log(
            ".dsh/sessions/a/session.v4.jsonl",
            dict(cwd=str(self.root)),
            dict(type="request/context", data=dict(model="flash")),
            dict(type="assistant/message", data=dict(usage=dict(inputTokens=2, cacheReadTokens=4, outputTokens=3))),
        )
        self.log(
            ".gemini/tmp/a/chats/session-a.json",
            dict(messages=[dict(type="gemini", model="pro", tokens=dict(input=6, cached=4, output=2, thoughts=1))]),
        )
        (self.home / ".gemini/tmp/a/.project_root").write_text(str(self.root))
        assert _token_usage is not None
        self.assertEqual(
            _token_usage.collect(self.root, self.home),
            ({("DeepSeek Harness", "flash"): [2, 4, 3], ("Gemini CLI", "pro"): [2, 4, 3]}, {}),
        )

    def test_antigravity(self):
        base = self.home / ".gemini/antigravity"
        (base / "conversations").mkdir(parents=True)
        db = sqlite3.connect(base / "conversation_summaries.db")
        db.execute("CREATE TABLE conversation_summaries(conversation_id,workspace_uris)")
        db.execute("INSERT INTO conversation_summaries VALUES ('a',?)", (json.dumps([self.root.as_uri()]),))
        db.commit()
        db.close()
        db = sqlite3.connect(base / "conversations/a.db")
        db.execute("CREATE TABLE gen_metadata(data)")
        db.execute("INSERT INTO gen_metadata VALUES (?)", (bytes.fromhex("0a0c 2206 1002 1803 2804 9a0101 41"),))
        db.commit()
        db.close()
        assert _token_usage is not None
        self.assertEqual(_token_usage.collect(self.root, self.home), ({("Antigravity", "A"): [2, 4, 3]}, {}))

    def test_gemini_activity(self):
        assert _token_usage is not None
        gemini_activity = _token_usage.gemini_activity

        for sid, suffix in [("c_a", ""), ("c_b", ""), ("c_c", "-other")]:
            self.log(f".gemini/tasks/users/user1/{sid}/backup/{self.root.relative_to('/')}{suffix}/sub/file", {})
        base = self.home / "Library/Caches/com.google.GeminiMacOS/Gemini/user1"
        base.mkdir(parents=True)
        db = sqlite3.connect(base / "ChatInfo2.store")
        db.executescript("""
            CREATE TABLE ZCHATINFOSTOREDMODEL(ZCHATUUID, ZROBINCONVERSATIONID);
            CREATE TABLE ZCHATMESSAGESTOREDMODEL(ZCHATUUID, ZISUSERTURN);
            INSERT INTO ZCHATINFOSTOREDMODEL VALUES (1,'c_a'),(2,'c_c');
            INSERT INTO ZCHATMESSAGESTOREDMODEL VALUES (1,1),(1,0),(1,0),(2,1);
        """)
        db.close()
        self.assertEqual(
            gemini_activity(self.root, self.home), dict(tasks=2, matched_chats=1, user_messages=1, assistant_messages=2)
        )

    def test_default_report_includes_gemini(self):
        from io import StringIO
        from unittest.mock import patch

        assert _token_usage is not None
        main = _token_usage.main

        self.log(f".gemini/tasks/users/user1/c_a/backup/{self.root.relative_to('/')}/file", {})
        with patch.object(Path, "home", return_value=self.home):
            for args in ([], ["--json"]):
                with (
                    patch("sys.argv", ["token_usage", str(self.root), *args]),
                    patch("sys.stdout", new_callable=StringIO) as out,
                ):
                    main()
                    if args:
                        (row,) = json.loads(out.getvalue())
                        self.assertEqual(row["app"], "Gemini App")
                        self.assertEqual(row["tasks"], 1)
                        self.assertIsNone(row["total"])
                    else:
                        self.assertIn("Gemini App 活动合计 1", out.getvalue())
                        self.assertIn(" + ?", out.getvalue())
