"""Pin the test adapter shape to the official BotPy/AstrBot v4.30.3 fields."""
import base64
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
    package.main = module
    module._test_package = package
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


class MediaAdapterTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = AdapterTests.asyncTearDown

    async def asyncSetUp(self):
        await AdapterTests.asyncSetUp(self)
        self.dot.retain_history = True
        self.dot.media_enabled = True
        self.dot.image_history = True

    def fixture(self, media="image/png", key="image"):
        return {"content_type":media,"filename":"test.png",
                "url":"https://multimedia.nt.qq.com.cn/download?fixture="+key}

    async def test_saves_image_only_without_waking_or_downloading(self):
        source = Event(msg_id="picture", parts=())
        source.raw.attachments = [self.fixture(), self.fixture("application/pdf","pdf")]
        with patch.object(self.dot.tick.__globals__["_test_package"].main, "fetch") as fetch:
            await self.dot.capture_qq_group(source)
            await self.dot.tick()
            fetch.assert_not_called()
        self.assertEqual(self.dot.routes,{})
        self.assertFalse(self.dot.bridge.inbound.called)
        row = self.dot.queue.db.execute("SELECT refs FROM media_refs").fetchone()
        self.assertIn("image/png",row["refs"])
        self.assertNotIn("application/pdf",row["refs"])

    async def test_recent_image_ignores_unreferenced_inline_attachment(self):
        source = Event(msg_id="picture", parts=())
        source.raw.attachments = [self.fixture()]
        await self.dot.capture_qq_group(source)
        request = Event(msg_id="ask", parts=(At("bot"),Plain("刚才的截图是什么？")),api=self.api)
        request.raw.message_type = 103
        request.raw.msg_elements = [{"attachments":[self.fixture("image/png","inline")]}]
        await self.dot.capture_qq_group(request)
        with patch.object(self.dot.tick.__globals__["_test_package"].main, "fetch",return_value={"mime":"image/jpeg","name":"test.jpg","data":"/9j/2Q=="}) as fetch:
            await self.dot.tick()
            self.assertEqual(fetch.call_count,1)
        payload=self.dot.bridge.inbound.call_args.args[0]
        self.assertEqual([x["scope"] for x in payload["media"]],["recent"])
        self.assertNotIn("multimedia.nt.qq.com.cn",str(payload))

    async def test_attachment_only_mention_and_passive_file_reply(self):
        request = Event(msg_id="media-only",parts=(At("bot"),),api=self.api)
        request.raw.attachments = [self.fixture()]
        received = []
        async def upload(path, **kwargs):
            received.append((Path(path).name,Path(path).read_bytes(),kwargs))
            return {"file_info":"fake media"}
        request.upload_group_and_c2c_media = upload
        await self.dot.capture_qq_group(request)
        req, = self.dot.routes
        self.dot.bridge.replies.return_value=[{"id":req,"attachment":{
            "mime":"text/plain","name":"plain.txt","data":base64.b64encode(b"fixture").decode()}}]
        with patch.object(self.dot.tick.__globals__["_test_package"].main, "fetch",side_effect=ValueError("expired")):
            await self.dot.tick()
            await self.dot.tick()
        payload=self.dot.bridge.inbound.call_args.args[0]
        self.assertTrue(payload["media_unavailable"])
        self.assertEqual(payload["text"],"［附件］")
        self.assertEqual(received,[("plain.txt",b"fixture",dict(
            file_type=4,file_name="plain.txt",group_openid="allowed",srv_send_msg=False))])
        self.api.post_group_message.assert_awaited_once_with(group_openid="allowed",
            msg_id="media-only",msg_seq=1,msg_type=7,content="",media={"file_info":"fake media"})

    async def test_file_history_is_opt_in_lazy_and_filters_named_requests(self):
        self.dot.file_history = True
        def file_event(msg,name):
            event = Event(msg_id=msg, parts=())
            event.raw.attachments = [{"content_type":"application/pdf", "filename":name,
                "url":"https://multimedia.nt.qq.com.cn/download?fixture="+msg}]
            return event
        with patch.object(self.dot.tick.__globals__["_test_package"].main, "fetch",
                          return_value={"mime":"application/pdf","name":"report.pdf","data":"JVBERi0="}) as fetch:
            await self.dot.capture_qq_group(file_event("older","report.pdf"))
            await self.dot.capture_qq_group(file_event("latest","other.pdf"))
            await self.dot.tick()
            fetch.assert_not_called()
            self.dot.bridge.inbound.assert_not_called()
            await self.dot.capture_qq_group(Event(msg_id="query",
                parts=(At("bot"), Plain("看看 report.pdf")), api=self.api))
            await self.dot.tick()
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[0]["name"], "report.pdf")
        payload=self.dot.bridge.inbound.call_args.args[0]
        self.assertEqual(payload["media"][0]["scope"],"recent")
        self.assertNotIn("multimedia.nt.qq.com.cn",str(payload))

    async def test_matching_explicit_quote_opens_only_structured_attachment(self):
        request = Event(msg_id="quote", parts=(At("bot"),Plain("这张图是什么？")),api=self.api)
        request.raw.message_type = 103
        request.raw.message_reference = {"message_id":"quoted-id"}
        request.raw.msg_elements = [{"id":"quoted-id","attachments":[self.fixture()]}]
        await self.dot.capture_qq_group(request)
        with patch.object(self.dot.tick.__globals__["_test_package"].main,"fetch",
                          return_value={"mime":"image/jpeg","name":"t.jpg","data":"/9j/2Q=="}):
            await self.dot.tick()
        self.assertEqual(self.dot.bridge.inbound.call_args.args[0]["media"][0]["scope"],"quoted")
