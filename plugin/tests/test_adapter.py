"""Pin the test adapter shape to the official BotPy/AstrBot v4.30.3 fields."""
import importlib.util
import logging
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from core import Queue


def mod(name, **data):
    module = types.ModuleType(name)
    vars(module).update(data)
    return module


class GroupMessage:
    pass


class At:
    def __init__(self, qq):
        self.qq = qq


class Plain:
    def __init__(self, text):
        self.text = text


class Star:
    def __init__(self, context):
        pass


class Event:
    def __init__(self, group="allowed", sender="human", msg_id="first",
                 parts=(Plain("hello"),), mentions=(), mine="bot", api=None):
        self.bot = types.SimpleNamespace(api=api)
        self.raw = GroupMessage()
        for k, v in dict(group_openid=group, id=msg_id, timestamp=int(time.time()),
                         author=types.SimpleNamespace(member_openid=sender),
                         mentions=mentions).items():
            setattr(self.raw, k, v)
        self.message_obj = types.SimpleNamespace(raw_message=self.raw)
        self.mine, self.parts, self.stopped = mine, parts, False

    def get_platform_id(self):
        return "qq"

    def get_self_id(self):
        return self.mine

    def get_messages(self):
        return self.parts

    def stop_event(self):
        self.stopped = True


def load_plugin():
    path = Path(__file__).resolve().parents[1]
    package = mod("test_astrdot", __path__=[str(path)])
    fake = {
        "test_astrdot": package,
        "botpy": mod("botpy", message=mod("botpy.message", GroupMessage=GroupMessage)),
        "astrbot": mod("astrbot"),
        "astrbot.api": mod("astrbot.api", logger=logging.getLogger("astrdot-test")),
        "astrbot.api.event": mod("astrbot.api.event", AstrMessageEvent=Event, filter=types.SimpleNamespace(
            EventMessageType=types.SimpleNamespace(GROUP_MESSAGE="group"),
            event_message_type=lambda *args, **kw: lambda fn: fn)),
        "astrbot.api.message_components": mod("astrbot.api.message_components", Plain=Plain, At=At),
        "astrbot.api.star": mod("astrbot.api.star", Context=object, Star=Star, StarTools=object,
                                register=lambda *a: lambda cls: cls),
    }
    fake["botpy.message"] = fake["botpy"].message
    with patch.dict(sys.modules, fake):
        spec = importlib.util.spec_from_file_location("test_astrdot.main", path / "main.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module.AstrDot


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dot = load_plugin()(None)
        self.dot.platform_id = "qq"
        self.dot.bridge = MagicMock()
        self.dot.queue = Queue(":memory:", "a"*44, "qq", ("allowed",), bot_ids=("bot",))
        self.dot.bridge.replies.return_value = []
        self.api = types.SimpleNamespace(post_group_message=AsyncMock(return_value={"id": "receipt"}))

    async def asyncTearDown(self):
        await self.dot.terminate()

    async def test_caches_without_wake_and_accepts_real_mention_once(self):
        self.dot.retain_history = True
        plain = Event(parts=(Plain("normal"),))
        await self.dot.capture_qq_group(plain)
        self.assertTrue(plain.stopped)
        for i, part in enumerate((At("another"), At("all"), Plain("<@bot>"))):
            await self.dot.capture_qq_group(Event(msg_id=f"fake{i}", parts=(part, Plain("noise"))))
        await self.dot.capture_qq_group(Event(msg_id="cross", group="other", parts=(At("bot"), Plain("no")), api=self.api))
        await self.dot.capture_qq_group(Event(msg_id="self", sender="bot", parts=(At("bot"), Plain("no")), api=self.api))
        self.assertEqual(self.dot.routes, {})
        trigger = Event(msg_id="real", parts=(At("bot"), Plain("what did they say earlier?")), api=self.api)
        await self.dot.capture_qq_group(trigger)
        await self.dot.capture_qq_group(trigger)
        req = next(iter(self.dot.routes))
        self.dot.bridge.replies.return_value = [{"id": req, "group": "other", "text": "plain <@all> answer"}]
        await self.dot.tick()
        await self.dot.tick()
        self.dot.bridge.inbound.assert_called_once()
        payload = self.dot.bridge.inbound.call_args.args[0]
        self.assertIn("normal", [item["text"] for item in payload["history"]])
        self.api.post_group_message.assert_awaited_once_with(
            group_openid="allowed", msg_id="real", msg_seq=1, msg_type=0, content="plain ＜@all＞ answer")
        self.dot.bridge.ack.assert_called_once_with(req)

    async def test_background_off_by_default(self):
        await self.dot.capture_qq_group(Event(parts=(Plain("ordinary"),)))
        self.assertEqual(self.dot.queue.db.execute("SELECT count(*) FROM messages").fetchone()[0], 0)

    async def test_other_bots_cache_and_genuine_mentions_wake_without_self_loop(self):
        self.dot.retain_history = True
        background = Event(sender="other", msg_id="background", parts=(Plain("other bot text"),))
        background.raw.raw_data = {"author": {"bot": True}}
        await self.dot.capture_qq_group(background)
        self.assertFalse(self.dot.routes)
        own = Event(sender="bot", msg_id="own", parts=(At("bot"), Plain("own text")), api=self.api)
        own.raw.author.bot = True
        await self.dot.capture_qq_group(own)
        mention = Event(sender="other", msg_id="mention", parts=(At("bot"), Plain("earlier?")), api=self.api)
        mention.raw.author.is_bot = True
        await self.dot.capture_qq_group(mention)
        req, = self.dot.routes
        row = self.dot.queue.pending()[0]
        self.assertEqual(row["message_id"], "mention")
        self.assertEqual([x["text"] for x in self.dot.queue.payload(row)["history"]], ["other bot text"])
        self.dot.queue.claim_reply(req)
        repeat = Event(sender="second-bot", msg_id="repeat", parts=(At("bot"), Plain("again")), api=self.api)
        repeat.raw.author.bot = True
        await self.dot.capture_qq_group(repeat)
        self.assertFalse(self.dot.queue.pending())
        self.assertEqual(self.dot.queue.db.execute(
            "SELECT state FROM messages WHERE message_id='repeat'"
        ).fetchone()[0], "history")

    async def test_uses_native_metadata_and_never_falls_back(self):
        authoritative = types.SimpleNamespace(is_you=True, id="bot-member")
        request = Event(msg_id="source", mine="qq_official", mentions=[authoritative], api=self.api)
        await self.dot.capture_qq_group(request)
        req = next(iter(self.dot.routes))
        self.dot.bridge.replies.return_value = [{"id": req, "text": "answer"}]
        self.api.post_group_message.side_effect = RuntimeError("platform rejection")
        await self.dot.tick()
        self.assertEqual(self.api.post_group_message.await_count, 1)
        self.assertEqual(self.api.post_group_message.call_args.kwargs["msg_id"], "source")
        self.dot.bridge.ack.assert_called_once_with(req)
