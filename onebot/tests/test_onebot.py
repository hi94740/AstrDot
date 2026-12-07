import base64
import io
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen
from unittest.mock import patch

import outgoing
import relay


def attachment(data, mime='text/plain', name='example.txt'):
    return dict(mime=mime, name=name, data=base64.b64encode(data).decode('ascii'))


class IntakeTest(unittest.TestCase):
    def setUp(self):
        self.message = dict(post_type='message', message_type='group', group_id=12345,
                            self_id=11,user_id=22,message_id=33,time=100,
                            sender={'user_id':22,'nickname':'Nickname','card':'Group name'})
    def parse(self, **data):
        return relay.parse(self.message | data,'12345','11',100)

    def test_standalone_image_and_real_mention(self):
        im = {'type':'image','data':{'url':'https://gchat.qpic.cn/example'}}
        result,name = self.parse(message=[im])
        self.assertEqual(name,'Group name')
        self.assertFalse(result.mentioned)
        self.assertEqual(len(result.media),1)
        result,_ = self.parse(message=[im,{'type':'at','data':{'qq':11}}])
        self.assertTrue(result.mentioned)

    def test_other_routes_and_plain_at_dont_wake(self):
        msg = [{'type':'text','data':{'text':'@AstrDot'}}]
        self.assertFalse(self.parse(message=msg)[0].mentioned)
        for change in ({'group_id':54321},{'user_id':11},{'time':1},{'post_type':'notice'}):
            with self.subTest(change=change):
                self.assertIsNone(self.parse(message=msg,**change))
        self.assertEqual(self.parse(message=msg,sender={'user_id':99,'nickname':'Other'})[1],'')

    def test_unknown_image_hosts_never_cached(self):
        parts=[{'type':'at','data':{'qq':11}},{'type':'image','data':{'url':'http://127.0.0.1/x'}}]
        self.assertEqual(self.parse(message=parts)[0].media,())

    @patch.dict('os.environ', {'QA_HTTP_PORT': '31998'})
    def test_loopback_port_is_numeric_and_non_privileged(self):
        self.assertEqual(relay.local_port('QA_HTTP_PORT',31996),31998)
        self.assertEqual(relay.local_port('QA_MISSING_PORT',31997),31997)
        for bad in ('http://other:3131','65536','80','-1'):
            with patch.dict('os.environ',{'QA_HTTP_PORT':bad}), self.assertRaises(ValueError):
                relay.local_port('QA_HTTP_PORT',31996)

    def test_defaults_to_hold_and_history_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(relay,'STATE',Path(tmp)):
            self.assertEqual(relay.stage(),'hold')
            self.assertFalse(relay.history_enabled())
            (Path(tmp)/'history-enabled').touch()
            self.assertTrue(relay.history_enabled())
            (Path(tmp)/'history-off').touch()
            self.assertFalse(relay.history_enabled())


class OutgoingTest(unittest.TestCase):
    def test_deny_private_looking_unsafe_path_oversize_and_binary(self):
        for blob in (attachment(b'x@example.org'),attachment(b'x',name='../../x.txt'),
                     attachment(b'y'*8200),attachment(b'%PDF-',mime='application/pdf',name='x.pdf'),
                     attachment(b'x',name='wrong.png'),attachment(b'https://example.org/private'),
                     attachment(b'not png',mime='image/png',name='test.png')):
            with self.subTest(mime=blob['mime'],name=blob['name']),self.assertRaises(ValueError):
                outgoing.prepare(blob)

    def test_fixed_group_loopback_and_receipts(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('Pillow required for image preview')
        raw=io.BytesIO()
        Image.new('RGB',(12,12),'green').save(raw,'PNG')
        image = outgoing.prepare(attachment(raw.getvalue()+b'embedded metadata',mime='image/png',name='leaf.png'))
        txt = outgoing.prepare(attachment(b'Synthetic trial.\n'))
        self.assertEqual(image[:2],('leaf.jpg','image/jpeg'))
        self.assertNotIn(b'embedded metadata',image[2])
        def mock_api(k,p):
            self.assertEqual(p['group_id'],'12345')
            if k=='upload_group_file':
                self.assertEqual(p['name'],'example.txt')
                with urlopen(p['file'],timeout=2) as r: self.assertEqual(r.read(),txt[2])
                return {'file_id':'receipt'}
            self.assertEqual(k,'send_group_msg')
            self.assertEqual(p['message'][0],{'type':'reply','data':{'id':'99'}})
            with urlopen(p['message'][1]['data']['file'],timeout=2) as r: self.assertEqual(r.read(),image[2])
            return {'message_id':'receipt'}
        with patch.object(outgoing,'PORT',0):
            self.assertTrue(outgoing.send(mock_api,'12345','99',txt))
            self.assertTrue(outgoing.send(mock_api,'12345','99',image))


if __name__=='__main__':
    unittest.main()
