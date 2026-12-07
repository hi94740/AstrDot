import io
import unittest

from PIL import Image
from media import collect, decode_outgoing, preview, source_url


class MediaTests(unittest.TestCase):
    def test_only_qq_attachment_host_from_sdk(self):
        base = "https://multimedia.nt.qq.com.cn"
        self.assertEqual(source_url(base+"/download?sig=test"),base+"/download?sig=test")
        self.assertEqual(source_url("multimedia.nt.qq.com.cn/download"),base+"/download")
        self.assertIsNone(source_url("multimedia.nt.qq.com.cn.invalid/download"))
        for url in (base+".invalid/a","https://u@multimedia.nt.qq.com.cn/a",base+":88/a",
                    base+"/a#fragment","file:///private", "https://127.0.0.1/a",base+"/a\\b"):
            self.assertIsNone(source_url(url),url)
        item={"url":base+"/download","filename":"../ a.png","content_type":"image/png"}
        self.assertEqual(collect({"attachments":[item]},True)[0]["name"],"a.png")
        self.assertEqual(collect({"attachments":[{**item,"content_type":"image/svg+xml"}]}),[])

    def test_preview_is_real_image_without_original_metadata(self):
        buf=io.BytesIO()
        Image.new("RGB",(1400,700),"red").save(buf,"PNG")
        out=preview(buf.getvalue())
        result=Image.open(io.BytesIO(out))
        self.assertEqual(result.format,"JPEG")
        self.assertEqual(result.size,(1100,550))
        self.assertGreater(result.getpixel((2,2))[0],240)

    def test_content_type_not_inferred_from_extension(self):
        with self.assertRaises(ValueError):
            decode_outgoing({"mime":"image/png","name":"image.png","data":"aGVsbG8="})
        self.assertEqual(decode_outgoing({
            "mime":"text/plain","name":"../../file.txt","data":"aGVsbG8="
        }),("text/plain","file.txt",b"hello"))


    def test_history_is_group_scoped_expires_and_can_be_purged(self):
        from core import HISTORY_SECONDS, Inbound, Queue

        clock = [100000]
        db = Queue(":memory:", "secret", "instance", ["g1", "g2"], clock=lambda: clock[0])
        ref = {"mime":"image/png","name":"pic.png","url":"https://multimedia.nt.qq.com.cn/p"}
        try:
            db.record(Inbound("g2", "u", "same-id", "", False, clock[0], (ref,)), retain_media_history=True)
            db.record(Inbound("g1", "u", "q", "刚才的截图", True, clock[0]))
            row = db.pending()[0]
            self.assertEqual(db.media_for(row, "same-id", earlier=True), [])
            self.assertEqual(db.db.execute("SELECT count(*) FROM media_refs").fetchone()[0], 1)
            clock[0] += HISTORY_SECONDS + 1
            db.prune()
            self.assertEqual(db.db.execute("SELECT count(*) FROM media_refs").fetchone()[0], 0)
            db.record(Inbound("g1", "u", "new", "", False, clock[0], (ref,)), retain_media_history=True)
            db.prune_media(True, False)
            self.assertEqual(db.db.execute("SELECT count(*) FROM media_refs").fetchone()[0], 0)
        finally:
            db.close()

    def test_history_categories_can_be_disabled_independently(self):
        from core import Inbound, Queue
        now = 100000
        db = Queue(":memory:", "secret", "instance", ["g"], clock=lambda: now)
        file = {"mime":"application/zip","name":"test.zip","url":"https://multimedia.nt.qq.com.cn/f"}
        image = {"mime":"image/png","name":"test.png","url":"https://multimedia.nt.qq.com.cn/p"}
        try:
            db.record(Inbound("g", "u", "source", "", False, now, (file,image)),
                      retain_media_history=True, retain_file_history=True)
            db.prune_media(True, True, False)
            db.record(Inbound("g", "u", "query", "刚才的附件", True, now))
            row = db.pending()[0]
            self.assertEqual(db.media_for(row, "source", earlier_files=True, allow_quoted_files=True),
                             [("quoted",image)])
        finally:
            db.close()
