"""AstrDot AstrBot v4.30.3 adapter for normal QQ official bot groups."""
import asyncio
import os
import re
import time
from tempfile import TemporaryDirectory
from pathlib import Path

import botpy.message
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import At, Plain
from astrbot.api.star import Context, Star, StarTools, register

from .core import Bridge, Inbound, MentionGate, Queue, REPLY_SECONDS, FILE_HISTORY_HINT, IMAGE_HISTORY_HINT, reply_text, source_epoch, wants_history

from .media import collect, decode_outgoing, fetch, get_field, MAX_ITEMS


def env_set(key):
    return {x.strip() for x in os.getenv(key, "").split(",") if x.strip()}


@register("astrbot_plugin_astrdot", "AstrDot contributors", "QQ Official Bot bridge for a personal dot", "0.1.0")
class AstrDot(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.queue = self.bridge = self.worker = None
        self.routes = {}
        self.observed_self_ids = {}
        self.mention_gate = MentionGate()
        self.retain_history = os.getenv("ASTRDOT_HISTORY_ENABLED", "0") == "1"
        self.media_enabled = os.getenv("ASTRDOT_MEDIA_ENABLED", "0") == "1"
        self.image_history = self.media_enabled and self.retain_history and os.getenv("ASTRDOT_IMAGE_HISTORY_ENABLED", "0") == "1"
        self.file_history = self.media_enabled and self.retain_history and os.getenv("ASTRDOT_FILE_HISTORY_ENABLED", "0") == "1"
        self.media_routes = {}
        self.platform_id = os.getenv("ASTRDOT_PLATFORM_ID", "").strip()

    async def initialize(self):
        groups = env_set("ASTRDOT_GROUPS")
        url, token = os.getenv("ASTRDOT_BRIDGE_URL", ""), os.getenv("ASTRDOT_BRIDGE_TOKEN", "")
        if not (groups and self.platform_id and url and token):
            logger.info("AstrDot disabled; configure bridge, platform ID, and consented group IDs.")
            return
        if len(groups) > 8:
            raise ValueError("AstrDot supports at most eight explicitly configured groups per instance")
        self.bridge = Bridge(url, token, os.getenv("ASTRDOT_SITE_TOKEN", ""))
        data = Path(StarTools.get_data_dir("astrbot_plugin_astrdot"))
        db = data / "messages.sqlite"
        fd = os.open(db, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        os.chmod(db, 0o600)
        self.queue = Queue(db, token, self.platform_id, groups,
                           env_set("ASTRDOT_SENDERS"), env_set("ASTRDOT_SELF_IDS"))
        self.queue.prune(retain_history=self.retain_history)
        self.queue.prune_media(self.media_enabled, self.image_history, self.file_history)
        self.worker = asyncio.create_task(self.run_worker())
        logger.info("AstrDot enabled for consented QQ group messages.")

    async def terminate(self):
        if self.worker:
            self.worker.cancel()
            try:
                await self.worker
            except asyncio.CancelledError:
                pass
        if self.queue:
            self.queue.close()

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=10000)
    async def capture_qq_group(self, event: AstrMessageEvent) -> None:
        if self.queue is None or event.get_platform_id() != self.platform_id:
            return
        # BotPy GroupMessage is the ordinary QQ group API (not Guild/Channel, DM, or OneBot).
        raw = getattr(event.message_obj, "raw_message", None)
        if not isinstance(raw, botpy.message.GroupMessage):
            return
        group = str(raw.group_openid or "")
        if group not in self.queue.groups:
            return
        # Own only this opted-in group in the dedicated instance. In particular, an
        # ordinary cache-only message must not also reach an AstrBot model provider.
        event.stop_event()
        sender = str(getattr(raw.author, "member_openid", "") or "")
        mine = str(event.get_self_id() or "")
        mentions = getattr(raw, "mentions", ()) or ()
        authoritative = [m for m in mentions if getattr(m, "is_you", False) is True]
        self.observed_self_ids.setdefault(group, set()).update(
            str(m.id) for m in authoritative if getattr(m, "id", None)
        )
        if (not sender or sender == mine or sender in self.queue.bot_ids
                or sender in self.observed_self_ids[group]):
            return
        # The tagged adapter also inserts a self-At for GROUP_AT_MESSAGE_CREATE
        # when Tencent leaves its mentions list empty.
        normalized_self_at = mine not in ("", "all", "unknown_selfid") and any(
            isinstance(part, At) and str(part.qq) == mine
            for part in event.get_messages()
        )
        raw_data = getattr(raw, "raw_data", None)
        author_data = raw_data.get("author") if isinstance(raw_data, dict) else None
        other_bot = (
            any(getattr(raw.author, key, False) is True for key in ("is_bot", "bot"))
            or (isinstance(author_data, dict)
                and any(author_data.get(key) is True for key in ("is_bot", "bot")))
        )
        called = self.mention_gate.permits(bool(authoritative) or normalized_self_at, other_bot)
        if not (called or self.retain_history):
            return
        stamp = source_epoch(getattr(raw, "timestamp", None))
        if stamp is None:
            return
        original_id = str(getattr(raw, "id", "") or "")
        text = "".join(part.text for part in event.get_messages() if isinstance(part, Plain))
        refs = collect(raw) if self.media_enabled and (called or self.image_history or self.file_history) else []
        # Quote fields come exclusively from the authenticated QQ group event.
        quote_id, inline = None, []
        if self.media_enabled and called:
            reference = get_field(raw, "message_reference")
            quote_id = get_field(reference, "message_id")
            if not isinstance(quote_id, str) or not 0 < len(quote_id) <= 256:
                quote_id = None
            elements = get_field(raw, "msg_elements")
            if quote_id and isinstance(elements, list) and elements and str(get_field(raw, "message_type")) == "103":
                # Type 103 without message_reference can be an unrelated passive echo.
                element = elements[0]
                inline_id = get_field(element, "id") or get_field(element, "message_id")
                if inline_id == quote_id:
                    inline = collect(element)
        self.queue.prune(retain_history=self.retain_history)
        request_id = self.queue.record(
            Inbound(group, sender, original_id, text or ("［引用附件］" if inline else ""), called, stamp, tuple(refs)),
            retain_history=self.retain_history, retain_media_history=self.image_history,
            retain_file_history=self.file_history,
        )
        if request_id:
            self.mention_gate.mark(other_bot)
            api = getattr(getattr(event, "bot", None), "api", None)
            if api is not None and callable(getattr(api, "post_group_message", None)):
                self.routes[request_id] = (stamp + REPLY_SECONDS, api)
                if self.media_enabled:
                    self.media_routes[request_id] = (event, quote_id, inline)
            else:
                self.queue.claim_reply(request_id)
                logger.warning("AstrDot passive reply API unavailable; request not forwarded.")

    async def run_worker(self):
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                # No exception payloads, URLs, user data, or tokens in logs.
                logger.warning("AstrDot bridge check failed; will try again.")
            await asyncio.sleep(3)

    async def tick(self):
        self.queue.prune(retain_history=self.retain_history)
        self.queue.prune_media(self.media_enabled, self.image_history, self.file_history)
        now = time.time()
        self.routes = {k: v for k, v in self.routes.items() if v[0] > now}
        self.media_routes = {k: v for k, v in self.media_routes.items() if k in self.routes}
        for row in self.queue.pending():
            if row["id"] not in self.routes:
                self.queue.claim_reply(row["id"])
                continue
            try:
                payload = self.queue.payload(
                    row, include_history=self.retain_history and wants_history(row["text"]),
                )
                if row["id"] in self.media_routes:
                    _, quote_id, inline = self.media_routes[row["id"]]
                    earlier = self.image_history and bool(IMAGE_HISTORY_HINT.search(row["text"])) and wants_history(row["text"])
                    query = row["text"].casefold()
                    named_file = bool(re.search(r"[\w-]\.(?:pdf|zip|txt)\b", query))
                    files = self.file_history and (named_file or (bool(FILE_HISTORY_HINT.search(query)) and wants_history(query)))
                    refs = self.queue.media_for(row, quote_id, earlier, self.image_history,
                                               earlier_files=files, allow_quoted_files=self.file_history,
                                               filename_query=query if named_file else "")
                    refs.extend(("quoted", ref) for ref in inline)
                    refs.sort(key=lambda item: {"current": 0, "quoted": 1, "recent": 2}[item[0]])
                    media, seen = [], set()
                    for scope, ref in refs:
                        if len(seen) >= MAX_ITEMS:
                            break
                        if ref["url"] in seen:
                            continue
                        seen.add(ref["url"])
                        try:
                            # Independent transient downloads: stale QQ URLs do not block the text request.
                            item = await asyncio.wait_for(asyncio.to_thread(fetch, ref), timeout=7)
                        except Exception:
                            continue
                        media.append({**item, "scope": scope})
                    if media:
                        payload["media"] = media
                    if seen and len(media) != len(seen):
                        payload["media_unavailable"] = True
                await asyncio.to_thread(self.bridge.inbound, payload)
            except Exception:
                self.queue.submitted(row["id"], False)
            else:
                self.queue.submitted(row["id"], True)
        if not self.routes:
            return
        for item in await asyncio.to_thread(self.bridge.replies):
            if not isinstance(item, dict):
                continue
            mid, text = item.get("id"), reply_text(item.get("text"))
            row, ack = self.queue.claim_reply(mid)
            if row:
                route = self.routes.get(mid)
                attachment = item.get("attachment")
                if route and (text or attachment) and time.time() < route[0]:
                    try:
                        payload = dict(group_openid=row["group_id"], msg_id=row["message_id"],
                                       msg_seq=1, msg_type=0, content=text)
                        if attachment:
                            mm = self.media_routes.get(mid)
                            if not self.media_enabled or not mm:
                                raise ValueError("media disabled")
                            event = mm[0]
                            mime, name, raw = decode_outgoing(attachment)
                            with TemporaryDirectory(prefix="astrdot-reply-") as tmp:
                                path = Path(tmp) / name
                                path.write_bytes(raw)
                                media = await asyncio.wait_for(event.upload_group_and_c2c_media(
                                    str(path), file_type=1 if mime.startswith("image/") else 4,
                                    file_name=name, group_openid=row["group_id"], srv_send_msg=False,
                                ), timeout=18)
                            if time.time() >= route[0]:
                                raise TimeoutError("passive reply expired")
                            payload.update(msg_type=7, media=media)
                        result = await asyncio.wait_for(route[1].post_group_message(**payload), timeout=8)
                        if not isinstance(result, dict) or not result.get("id"):
                            logger.warning("AstrDot QQ passive reply missing a platform receipt.")
                    except Exception:
                        logger.warning("AstrDot QQ passive reply failed; no proactive fallback.")
            if ack:
                await asyncio.to_thread(self.bridge.ack, mid)
                self.routes.pop(mid, None)
                self.media_routes.pop(mid, None)
