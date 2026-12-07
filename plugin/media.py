"""Bounded transfer of attachments originating in the QQ SDK, never chat URLs."""
import base64
import binascii
import io
import re
import urllib.request
from urllib.parse import urlsplit

LIMIT = 256 * 1024
MAX_IMAGE_DOWNLOAD = 6 * 1024 * 1024
MAX_ITEMS = 3
CDN_HOSTS = {"multimedia.nt.qq.com.cn", "gchat.qpic.cn", "c2cpicdw.qpic.cn"}
KINDS = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/gif": ".gif", "text/plain": ".txt", "application/pdf": ".pdf",
    "application/zip": ".zip",
}
NAME_RE = re.compile(r"[^\w. -]", re.UNICODE)


def get_field(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def source_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\x00-\x20\\]", value):
        return None
    if value.startswith("//"):
        value = "https:" + value
    elif "://" not in value and value.split("/", 1)[0].lower() in CDN_HOSTS:
        # QQ may omit the scheme. Normalize only a known CDN authority.
        value = "https://" + value
    try:
        u = urlsplit(value)
        if (u.scheme == "https" and u.hostname in CDN_HOSTS and u.port in (None, 443)
                and not (u.username or u.password or u.fragment) and u.path.startswith("/")):
            return value
    except ValueError:
        pass
    return None


def safe_name(name, mime):
    name = NAME_RE.sub("_", str(name or "").split("/")[-1].split("\\")[-1])
    stem = name.rsplit(".", 1)[0].strip(" .")[:68] or "attachment"
    return stem + KINDS[mime]


def collect(raw, images_only=False):
    result = []
    attachments = get_field(raw, "attachments")
    if not isinstance(attachments, (list, tuple)):
        return result
    for part in attachments[:16]:
        mime = str(get_field(part, "content_type") or get_field(part, "contentType") or "").split(";", 1)[0].lower()
        filename = get_field(part, "filename") or get_field(part, "name")
        if mime in ("", "application/octet-stream") and isinstance(filename, str):
            ext = "." + filename.rsplit(".", 1)[-1].lower()
            mime = {v: k for k, v in KINDS.items()}.get(ext, "image/jpeg" if ext == ".jpeg" else "")
        url = source_url(get_field(part, "url"))
        if not url or mime not in KINDS or images_only and not mime.startswith("image/"):
            continue
        result.append({"url": url, "mime": mime, "name": safe_name(filename, mime)})
        if len(result) == MAX_ITEMS:
            break
    return result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def valid_bytes(mime, data):
    if not 0 < len(data) <= LIMIT:
        return False
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if mime == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if mime == "application/pdf":
        return data.startswith(b"%PDF-")
    if mime == "application/zip":
        return data.startswith((b"PK\x03\x04", b"PK\x05\x06"))
    if mime == "text/plain":
        try:
            return not re.search(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f]", data.decode("utf-8"))
        except UnicodeError:
            return False
    return False


def preview(raw):
    # Re-encode bounded pixels; no ZIP extraction, executable opening, EXIF, or SVG.
    from PIL import Image
    with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "GIF", "WEBP")) as im:
        if im.width * im.height > 16_000_000:
            raise ValueError("pixel limit")
        im.thumbnail((1100, 1100))
        rgb = Image.new("RGB", im.size, "white")
        rgba = im.convert("RGBA")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        for quality in (82, 65, 45):
            f = io.BytesIO()
            rgb.save(f, "JPEG", quality=quality)
            if f.tell() <= LIMIT:
                return f.getvalue()
        raise ValueError("preview too large")


def fetch(ref):
    url = source_url(ref["url"])
    if not url:
        raise ValueError("invalid media source")
    mime = ref["mime"]
    is_image = mime.startswith("image/")
    cap = MAX_IMAGE_DOWNLOAD if is_image else LIMIT
    # No env proxies, cookies, credentials, or redirects on QQ CDN fetches.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "AstrDot/0.2"}), timeout=4) as res:
        raw = res.read(cap + 1)
    if not 0 < len(raw) <= cap:
        raise ValueError("attachment too large")
    if is_image:
        raw, mime = preview(raw), "image/jpeg"
    if not valid_bytes(mime, raw):
        raise ValueError("invalid media")
    return {"mime": mime, "name": safe_name(ref["name"], mime), "data": base64.b64encode(raw).decode("ascii")}


def decode_outgoing(blob):
    if not isinstance(blob, dict) or set(blob) != {"mime", "name", "data"}:
        raise ValueError("invalid attachment")
    mime, name, data = blob["mime"], blob["name"], blob["data"]
    if (not isinstance(mime, str) or mime not in KINDS or not isinstance(name, str) or
            not isinstance(data, str) or not 0 < len(data) <= ((LIMIT + 2) // 3) * 4):
        raise ValueError("invalid attachment fields")
    try:
        raw = base64.b64decode(data, validate=True)
    except binascii.Error as exc:
        raise ValueError("invalid encoding") from exc
    if not valid_bytes(mime, raw):
        raise ValueError("invalid attachment bytes")
    return mime, safe_name(name, mime), raw
