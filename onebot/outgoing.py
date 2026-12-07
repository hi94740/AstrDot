"""Outbound, generated-only media transport over a short-lived loopback URL."""
import base64
import re
import secrets
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IMAGE={'image/png','image/jpeg'}
LIMIT=65536
TXT_LIMIT=8192
PORT=31997
NAME=re.compile(r'^[\w][\w .-]{0,62}\.(?:txt|png|jpe?g)$',re.IGNORECASE)
PRIVATE_LIKE=re.compile(r'(?i)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|(?<!\d)\+?\d[\d -]{7,}\d|\b(?:bearer\s+[\w.-]+|sk-[\w-]{12,}|gh[pousr]_[\w]{12,}|-----BEGIN .*PRIVATE KEY-----|(?:password|api[_ -]?key|token)\s*[:=]\s*\S+)|(?:https?://|file://|base64://)',re.UNICODE)
def prepare(blob):
    from media import valid_bytes,preview
    if not isinstance(blob,dict) or set(blob)!={'mime','name','data'}: raise ValueError('shape')
    mime,name,data=(blob['mime'],blob['name'],blob['data'])
    if mime not in IMAGE|{'text/plain'} or not isinstance(name,str) or not NAME.fullmatch(name) or '..' in name: raise ValueError('type or filename')
    cap=TXT_LIMIT if mime=='text/plain' else LIMIT
    if not isinstance(data,str) or len(data)>((cap+2)//3)*4: raise ValueError('capacity')
    raw=base64.b64decode(data,validate=True)
    if len(raw)>cap or not valid_bytes(mime,raw): raise ValueError('invalid bytes')
    ext=name.lower().rsplit('.',1)[-1]
    if mime=='text/plain':
        if ext!='txt' or PRIVATE_LIKE.search(raw.decode('utf-8')): raise ValueError('text format')
        return name,mime,raw
    if (mime=='image/png' and ext!='png') or (mime=='image/jpeg' and ext not in ('jpg','jpeg')): raise ValueError('image suffix')
    # Canonicalize as JPEG to strip metadata and ignore appended bytes.
    return name.rsplit('.',1)[0]+'.jpg','image/jpeg',preview(raw)

class LimitedServer(ThreadingHTTPServer):
    daemon_threads=True
    def get_request(self):
        sock,addr=super().get_request()
        sock.settimeout(2)
        return sock,addr

@contextmanager
def serve_one(data,mime):
    path='/astrdot-generated/'+secrets.token_urlsafe(24)+('.txt' if mime=='text/plain' else '.jpg')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def emit(self,send):
            if self.client_address[0]!='127.0.0.1' or self.path!=path:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            if send: self.wfile.write(data)
        def do_GET(self): self.emit(True)
        def do_HEAD(self): self.emit(False)
    server=LimitedServer(('127.0.0.1',PORT),Handler)
    thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.1},daemon=True)
    thread.start()
    try: yield f'http://127.0.0.1:{server.server_port}{path}'
    finally: server.shutdown();server.server_close();thread.join(timeout=1)

def send(api,group,mid,ready):
    name,mime,data=ready
    with serve_one(data,mime) as url:
        if mime=='text/plain':
            # OneBot uses a standalone group file message; same authorized group.
            return bool(api('upload_group_file',{'group_id':group,'name':name,'file':url}).get('file_id'))
        parts=[{'type':'reply','data':{'id':mid}},{'type':'image','data':{'file':url,'name':name}}]
        return bool(api('send_group_msg',{'group_id':group,'message':parts}).get('message_id'))
