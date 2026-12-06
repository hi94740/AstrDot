"""AstrDot bridge core; no AstrBot imports or network side effects at import time."""
import hashlib
import hmac
import json
import re
import sqlite3
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

ID_RE = re.compile(r"^[0-9a-f]{64}$")
HISTORY_SECONDS = 86400
REPLY_SECONDS = 270  # Safety margin for QQ's 5-minute passive reply window.
MESSAGE_LIMIT = 1200
HISTORY_LIMIT = 8
MAX_GROUP_ROWS = 500
BOT_WAKE_SECONDS = 90
_CONTEXT_HINT = re.compile(
    r"刚才|上面|上文|上下文|前面|接着|继续|群里.{0,10}(聊|说|提)|聊天记录|回顾|总结|(?:earlier|context|previous messages)",
    re.I,
)


def wants_history(text):
    """Send recent context only when the current mention refers to it."""
    return bool(_CONTEXT_HINT.search(text))


class MentionGate:
    """Keep normal text passive; bound wakeups by identified external bots."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.next_bot_wake = self.clock()

    def permits(self, genuine_mention, other_bot):
        return genuine_mention and (not other_bot or self.clock() >= self.next_bot_wake)

    def mark(self, other_bot):
        if other_bot:
            self.next_bot_wake = self.clock() + BOT_WAKE_SECONDS


@dataclass(frozen=True)
class Inbound:
    group: str
    sender: str
    message_id: str
    text: str
    mentioned: bool
    source_time: int


def source_epoch(value):
    """Reject missing/malformed source times rather than restarting QQ's deadline."""
    try:
        if isinstance(value, datetime):
            return int(value.timestamp()) if value.tzinfo is not None else None
        if isinstance(value, (float, int)) or isinstance(value, str) and value.isdecimal():
            stamp = int(value)
            return stamp // 1000 if stamp >= 10**12 else stamp
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return int(dt.timestamp()) if dt.tzinfo is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def reply_text(value):
    if not isinstance(value, str):
        return ""
    # Plain text only, including neutralizing native QQ mention tags.
    value = value.replace("<", "＜").replace(">", "＞")
    return "".join(ch for ch in value if ord(ch) >= 32 or ch in "\n\t").strip()[:MESSAGE_LIMIT]


class Queue:
    """Single-owner inbox/cache; all raw identifiers stay inside the AstrBot instance."""
    def __init__(self, path, key, instance, groups, senders=(), bot_ids=(), clock=time.time):
        self.key = key.encode()
        self.instance = instance
        self.groups, self.senders, self.bot_ids = map(frozenset, (groups, senders, bot_ids))
        self.clock = clock
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA secure_delete = ON;
            CREATE TABLE IF NOT EXISTS messages(
                seq INTEGER PRIMARY KEY,
                id TEXT NOT NULL UNIQUE,
                group_id TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                text TEXT NOT NULL,
                source_time INTEGER NOT NULL,
                state TEXT NOT NULL,
                fail_count INTEGER NOT NULL DEFAULT 0,
                retry_after INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS group_seq ON messages(group_id, seq);
        """)

    def opaque(self, *parts):
        return hmac.new(self.key, json.dumps(parts, ensure_ascii=False).encode(), hashlib.sha256).hexdigest()

    def prune(self, retain_history=True):
        self.db.execute("DELETE FROM messages WHERE source_time < ?", (int(self.clock()) - HISTORY_SECONDS,))
        self.db.execute("UPDATE messages SET state='closed' WHERE state IN ('pending','submitted') AND source_time <= ?",
                        (int(self.clock()) - REPLY_SECONDS,))
        if not retain_history:
            self.db.execute(
                "DELETE FROM messages WHERE state='history' OR source_time <= ?",
                (int(self.clock()) - REPLY_SECONDS,),
            )
            # Only the short-lived replay marker is needed after closing a request.
            self.db.execute(
                "UPDATE messages SET text='', sender_id='', message_id='' WHERE state='closed' AND text!=''"
            )
        self.db.commit()

    def record(self, incoming, retain_history=True):
        if (incoming.group not in self.groups or not incoming.sender or
                incoming.sender in self.bot_ids or not incoming.message_id or not incoming.text.strip()):
            return None
        now = int(self.clock())
        if incoming.source_time > now + 15 or incoming.source_time < now - HISTORY_SECONDS:
            return None
        mid = self.opaque("message", self.instance, incoming.group, incoming.message_id)
        with self.db:
            if self.db.execute("SELECT 1 FROM messages WHERE id=?", (mid,)).fetchone():
                return None
            eligible = (incoming.mentioned and
                        (not self.senders or incoming.sender in self.senders) and
                        now - incoming.source_time < REPLY_SECONDS)
            # Bound automated wakes and allow one outstanding reply per opted-in group.
            if eligible and self.db.execute(
                """SELECT 1 FROM messages WHERE group_id=? AND
                (state IN ('pending','submitted') OR (state!='history' AND source_time >= ?)) LIMIT 1""",
                (incoming.group, now - 12),
            ).fetchone():
                eligible = False
            if not eligible and not retain_history:
                return None
            self.db.execute(
                """INSERT INTO messages(id,group_id,sender_id,message_id,text,source_time,state)
                VALUES (?,?,?,?,?,?,?)""",
                (mid, incoming.group, incoming.sender, incoming.message_id, incoming.text.strip()[:MESSAGE_LIMIT],
                 incoming.source_time, "pending" if eligible else "history"),
            )
            self.db.execute("""DELETE FROM messages WHERE group_id=? AND state='history'
                AND seq NOT IN (SELECT seq FROM messages WHERE group_id=? ORDER BY seq DESC LIMIT ?)""",
                (incoming.group, incoming.group, MAX_GROUP_ROWS))
        return mid if eligible else None

    def pending(self):
        return self.db.execute(
            "SELECT * FROM messages WHERE state='pending' AND retry_after<=? ORDER BY seq LIMIT 3",
            (int(self.clock()),),
        ).fetchall()

    def payload(self, row, include_history=True):
        group = self.opaque("group", self.instance, row["group_id"])
        mask = lambda user: self.opaque("sender", group, user)
        recent = self.db.execute("""
            SELECT sender_id,text FROM messages WHERE group_id=? AND seq < ? AND source_time <= ?
            AND source_time >= ? ORDER BY seq DESC LIMIT ?""",
            (row["group_id"], row["seq"], row["source_time"],
             int(self.clock()) - HISTORY_SECONDS, HISTORY_LIMIT),
        ).fetchall() if include_history else []
        return {
            "id": row["id"], "group": group, "sender": mask(row["sender_id"]), "text": row["text"],
            "history": [{"sender": mask(item["sender_id"]), "text": item["text"][:320]} for item in reversed(recent)],
        }

    def submitted(self, mid, success):
        with self.db:
            if success:
                self.db.execute("UPDATE messages SET state='submitted' WHERE id=? AND state='pending'", (mid,))
            else:
                self.db.execute("""UPDATE messages SET
                    state=CASE WHEN fail_count>=3 THEN 'closed' ELSE 'pending' END,
                    fail_count=fail_count+1,retry_after=? + fail_count*8 WHERE id=? AND state='pending'""",
                    (int(self.clock()) + 3, mid))

    def claim_reply(self, mid):
        """Claim before send: favor no duplicate posts over recovery from an ambiguous API failure."""
        if not isinstance(mid, str) or not ID_RE.fullmatch(mid):
            return None, False
        with self.db:
            row = self.db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
            # State 'pending' is allowed: backend may have received a request whose HTTP ACK was lost.
            if not row or row["state"] == "history":
                return None, False
            if row["state"] not in ("pending", "submitted"):
                return None, True
            self.db.execute("UPDATE messages SET state='closed' WHERE id=?", (mid,))
            if row["group_id"] not in self.groups or (
                self.senders and row["sender_id"] not in self.senders
            ) or int(self.clock()) >= row["source_time"] + REPLY_SECONDS:
                return None, True
            return row, True

    def close(self):
        self.db.close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Bridge:
    def __init__(self, url, token, site_token=''):
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError("ASTRDOT_BRIDGE_URL must be a bare HTTPS origin")
        if len(token) < 32 or not token.isascii() or any(ch.isspace() for ch in token):
            raise ValueError("ASTRDOT_BRIDGE_TOKEN must be a high-entropy token of at least 32 characters")
        if site_token and (
            not parsed.hostname.endswith(".chatgpt.site") or parsed.port not in (None, 443)
            or len(site_token) < 32 or not site_token.isascii()
            or any(ch.isspace() for ch in site_token)
        ):
            raise ValueError("Provide the Site token only for the exact default-port HTTPS .chatgpt.site origin")
        self.url, self.token, self.site_token = url.rstrip("/"), token, site_token
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, path, payload=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        if path not in ("/bridge/inbound", "/bridge/replies", "/bridge/ack"):
            raise ValueError("Unknown bridge route")
        headers = {
            "Authorization": "Bearer " + self.token, "Accept": "application/json",
            "Content-Type": "application/json", "User-Agent": "AstrDot/0.1.0",
        }
        if self.site_token:
            headers["OAI-Sites-Authorization"] = "Bearer " + self.site_token
        req = urllib.request.Request(self.url + path, data=data, headers=headers)
        with self.opener.open(req, timeout=6) as res:
            raw = res.read(65537)
            if len(raw) > 65536:
                raise ValueError("Oversize bridge response")
            return json.loads(raw) if raw else None

    def inbound(self, payload):
        return self.request("/bridge/inbound", payload)

    def replies(self):
        body = self.request("/bridge/replies")
        if not isinstance(body, dict) or not isinstance(body.get("replies"), list):
            raise ValueError("Invalid bridge response")
        return body["replies"][:12]

    def ack(self, mid):
        return self.request("/bridge/ack", {"id": mid})
