import json
import sqlite3
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock

from core import Bridge, HISTORY_SECONDS, Inbound, MentionGate, Queue, REPLY_SECONDS, reply_text, source_epoch, wants_history


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.now = 2_000_000
        self.path = Path(self.t.name) / "history.db"
        self.queue = Queue(self.path, "a"*40, "adapter", ["A", "B"], ["owner"], ["bot"],
                           lambda: self.now)

    def tearDown(self):
        self.queue.close()
        self.t.cleanup()

    def msg(self, msg_id, group="A", sender="owner", mention=False, content="hello", age=0):
        return self.queue.record(Inbound(group, sender, msg_id, content, mention, self.now - age))

    def test_whitelist_and_mention(self):
        self.assertIsNone(self.msg("a", "bad", mention=True))
        self.assertIsNone(self.msg("b", mention=True, sender="bot"))
        self.assertIsNone(self.msg("c", mention=True, sender="guest"))
        self.assertIsNone(self.msg("d"))
        self.assertTrue(self.msg("e", mention=True))
        self.assertEqual(len(self.queue.pending()), 1)

    def test_group_scoped_history_and_no_raw_identifiers(self):
        self.msg("x", content="everybody hello", sender="guest")
        self.msg("y", "B", content="cross group secret")
        req = self.msg("z", mention=True, content="what happened?")
        payload = self.queue.payload(self.queue.pending()[0])
        self.assertEqual(payload["id"], req)
        self.assertEqual(payload["text"], "what happened?")
        self.assertEqual([r["text"] for r in payload["history"]], ["everybody hello"])
        self.assertRegex(payload["history"][0]["sender"], r"^[0-9a-f]{64}$")
        self.assertNotIn("cross group secret", json.dumps(payload))
        self.assertNotEqual(payload["group"], "A")
        self.assertNotEqual(payload["sender"], "owner")

    def test_passive_claim_same_original_and_replay_after_reopen(self):
        req = self.msg("reply-origin", mention=True)
        self.queue.submitted(req, True)
        row, ack = self.queue.claim_reply(req)
        self.assertTrue(ack)
        self.assertEqual((row["group_id"], row["message_id"]), ("A", "reply-origin"))
        self.queue.close()
        self.queue = Queue(self.path, "a"*40, "adapter", ["A"], clock=lambda: self.now)
        self.assertEqual(self.queue.claim_reply(req), (None, True))
        self.assertIsNone(self.msg("reply-origin", mention=True))

    def test_unrelated_requests_or_overdue_never_route(self):
        req = self.msg("recent", mention=True)
        self.assertEqual(self.queue.claim_reply("9"*64), (None, False))
        self.assertIsNone(self.msg("old", mention=True, age=REPLY_SECONDS +1))
        self.now += REPLY_SECONDS
        self.assertEqual(self.queue.claim_reply(req), (None, True))

    def test_retention_at_rest(self):
        self.msg("sample")
        self.now += HISTORY_SECONDS + 2
        self.queue.prune()
        self.assertEqual(self.queue.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_only_one_live_turn_per_group(self):
        first = self.msg("main", mention=True)
        self.now += 20
        self.assertIsNone(self.msg("second", mention=True))
        self.assertTrue(self.msg("other", "B", mention=True))
        self.queue.claim_reply(first)
        self.assertTrue(self.msg("new", mention=True))

    def test_stale_not_enqueued_and_errors_bounded(self):
        self.assertIsNone(self.msg("future", mention=True, age=-60))
        x = self.msg("recent", mention=True)
        for _ in range(4):
            self.queue.submitted(x, False)
            self.assertFalse(self.queue.pending())
            self.now += 35
        self.assertFalse(self.queue.pending())
        self.assertEqual(self.queue.claim_reply(x), (None, True))

    def test_history_off_keeps_no_background_or_closed_content(self):
        self.msg("old-cache", sender="guest")
        skip = Inbound("A", "guest", "ordinary", "private context", False, self.now)
        self.assertIsNone(self.queue.record(skip, retain_history=False))
        self.queue.prune(retain_history=False)
        self.assertEqual(self.queue.db.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
        mid = self.msg("real-mention", mention=True)
        self.assertTrue(self.queue.claim_reply(mid)[1])
        self.queue.prune(retain_history=False)
        row = self.queue.db.execute(
            "SELECT text, sender_id, message_id FROM messages WHERE id=?", (mid,)
        ).fetchone()
        self.assertEqual(tuple(row), ("", "", ""))
        self.assertEqual(self.queue.claim_reply(mid), (None, True))

    def test_history_only_in_payload_when_requested(self):
        self.msg("history", sender="other-bot", content="another bot said hello")
        self.msg("mention", mention=True)
        row = self.queue.pending()[0]
        self.assertEqual(self.queue.payload(row, include_history=False)["history"], [])
        self.assertEqual(self.queue.payload(row, include_history=True)["history"][0]["text"],
                         "another bot said hello")


class MentionGateTests(unittest.TestCase):
    def test_other_bot_mentions_share_a_cooldown(self):
        now = 100
        gate = MentionGate(lambda: now)
        self.assertFalse(gate.permits(False, True))
        self.assertTrue(gate.permits(True, True))
        gate.mark(True)
        self.assertFalse(gate.permits(True, True))
        self.assertTrue(gate.permits(True, False))
        now += 90
        self.assertTrue(gate.permits(True, True))

    def test_context_hint_is_opt_in_per_mention(self):
        self.assertFalse(wants_history("你好，今天怎么样？"))
        self.assertTrue(wants_history("刚才群里在说什么？"))


class TransportTests(unittest.TestCase):
    def test_timestamps_and_plain_mentions(self):
        for x in (None, "garbage", "2026-12-06T12:00:00"):
            self.assertIsNone(source_epoch(x))
        self.assertEqual(source_epoch("2026-12-06T12:00:00Z"), source_epoch("2026-12-06T20:00:00+08:00"))
        self.assertEqual(source_epoch("1786068000000"), 1786068000)
        self.assertEqual(reply_text("<@all>\x00\nhi"), "＜@all＞\nhi")

    def test_site_token_is_origin_bound(self):
        for origin in ("https://example.invalid", "https://one.chatgpt.site.fake.invalid",
                       "https://one.chatgpt.site:8443", "http://one.chatgpt.site"):
            with self.assertRaises(ValueError):
                Bridge(origin, "a"*42, "b"*45)
        b = Bridge("https://one.chatgpt.site", "a"*42, "b"*45)
        b.opener.open = MagicMock(side_effect=urllib.error.URLError("offline"))
        with self.assertRaises(urllib.error.URLError):
            b.replies()
        request = b.opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Oai-sites-authorization"), "Bearer " + "b"*45)
        self.assertEqual(request.full_url, "https://one.chatgpt.site/bridge/replies")
        with self.assertRaises(ValueError):
            b.request("//foreign.invalid")

    def test_https_and_no_redirect(self):
        for x in ("http://test.invalid", "https://test.invalid/path", "https://u@test.invalid", "https://test.invalid?q=a"):
            with self.assertRaises(ValueError):
                Bridge(x, "a"*42)
        b = Bridge("https://example.invalid/", "a"*42)
        handler = [h for h in b.opener.handlers if h.__class__.__name__ == "NoRedirect"][0]
        self.assertIsNone(handler.redirect_request(None, None, 302, "redirect", {}, "https://other.invalid/"))
        b.opener.open = MagicMock(side_effect=urllib.error.URLError("offline"))
        with self.assertRaises(urllib.error.URLError):
            b.inbound({"id": "0"*64})
        request = b.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.invalid/bridge/inbound")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + "a"*42)
        self.assertEqual(request.get_header("User-agent"), "AstrDot/0.1.0")
        self.assertEqual(request.get_method(), "POST")


if __name__ == "__main__":
    unittest.main()
