"""AstrDot OneBot transport. The only outbound QQ action is a matched @ reply."""
import json, os, queue, re, signal, sys, threading, time, unicodedata, urllib.request
from pathlib import Path
from core import (Bridge, Queue, Inbound, NoRedirect, REPLY_SECONDS, IMAGE_HISTORY_HINT, wants_history, reply_text)
from media import source_url, fetch
import outgoing

INSTANCE = 'onebot-private-v1'
MAX = 262144
NUM = re.compile(r'^-?[0-9]{1,20}$')
STATE = Path(os.getenv('ASTRDOT_ONEBOT_STATE_DIR', '/state'))
FIXED = 'AstrDot OneBot connection verified.'
STOP = threading.Event()
def num(v):
    return str(v) if type(v) in (str,int) and NUM.fullmatch(str(v)) else ''
def clean(s, limit):
    return ''.join(c for c in s if unicodedata.category(c)[0]!='C' or c in '\n\t')[:limit].strip() if isinstance(s,str) else ''
def nickname(e):
    d=e.get('sender')
    if not isinstance(d,dict) or num(d.get('user_id'))!=num(e.get('user_id')): return ''
    for field in ('card','nickname'):
        n=clean(d.get(field),24)
        if n and not re.search(r'[<>@/\\\n\t]|\d{5,}',n):
            return n
    return ''
def parse(e,group,mine,now):
    if not isinstance(e,dict) or e.get('post_type')!='message' or e.get('message_type')!='group' or num(e.get('group_id'))!=group or num(e.get('self_id'))!=mine: return
    sender, mid, ts = num(e.get('user_id')), num(e.get('message_id')), e.get('time')
    if not sender or sender==mine or not mid or type(ts)!=int or not -10<=now-ts<=90: return
    p=e.get('message')
    if not isinstance(p,list) or not 1<=len(p)<=60: return
    text,refs,ats=[],[],[]
    for x in p:
        if not isinstance(x,dict) or not isinstance(x.get('data'),dict): continue
        d=x['data']
        if x.get('type')=='text': text.append(clean(d.get('text'),1020))
        elif x.get('type')=='at': ats.append(num(d.get('qq')))
        elif x.get('type')=='image' and (u:=source_url(d.get('url'))) and not refs:
            refs.append(dict(url=u,mime='image/jpeg',name='image.jpg'))
    t=clean(' '.join(filter(None,text)),1020)
    if not (t or refs or mine in ats): return
    return (Inbound(group,sender,mid,t or ('请看这张图' if mine in ats and refs else '［图片］' if refs else '你好'),mine in ats,ts,tuple(refs)),nickname(e))
def stage():
    try: return (STATE/'phase').read_text().strip()
    except OSError: return 'hold'
def audit(s): print(s,flush=True)
def history_enabled():
    return (STATE/'history-enabled').is_file() and not (STATE/'history-off').exists()
def local_port(name, default):
    raw=os.getenv(name,str(default))
    if not re.fullmatch(r'[0-9]{1,5}',raw) or not 1024<=int(raw)<=65535:
        raise ValueError(name+' must be a non-privileged loopback port')
    return int(raw)

def main():
    group=os.environ['ASTRDOT_ONEBOT_GROUP']; code=os.getenv('ASTRDOT_ONEBOT_BIND_PHRASE', '').strip(); key=os.environ['ASTRDOT_BRIDGE_TOKEN']
    if not re.fullmatch(r'[1-9][0-9]{4,14}', group): raise ValueError('one explicit numeric group is required')
    if code and len(code) > 100: raise ValueError('binding phrase too long')
    db=Queue(STATE/'messages.sqlite',key,INSTANCE,[group]); alias=db.opaque('group',INSTANCE,group)
    if sys.argv[1:] == ['--alias']:
        print(alias); return
    api_port=local_port('ASTRDOT_ONEBOT_HTTP_PORT',31996)
    outgoing.PORT=local_port('ASTRDOT_ONEBOT_MEDIA_PORT',31997)
    if api_port==outgoing.PORT:
        raise ValueError('OneBot and attachment listeners need different ports')
    api_url=f'http://127.0.0.1:{api_port}/'
    bridge=Bridge(os.environ['ASTRDOT_BRIDGE_URL'],key,os.environ.get('ASTRDOT_SITE_TOKEN',''))
    opener=urllib.request.build_opener(NoRedirect(),urllib.request.ProxyHandler({}))
    token=Path(os.getenv('ASTRDOT_ONEBOT_TOKEN_FILE', '/run/astrdot/onebot-token')).read_text().strip()
    if len(token) < 32 or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError('OneBot requires a random token of at least 32 ASCII characters')
    def api(k, val=None):
        if k not in ('_events','get_status','get_login_info','get_group_info','send_group_msg','upload_group_file'): raise ValueError('unexpected action')
        req=urllib.request.Request(api_url+k,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'},data=None if k=='_events' else json.dumps(val or {}).encode())
        r=opener.open(req,timeout=14 if k=='_events' else 7)
        if k=='_events': return r
        with r: raw=r.read(MAX+1)
        if len(raw)>MAX: raise ValueError('oversize')
        j=json.loads(raw)
        if j.get('retcode')!=0: raise ValueError('action rejected')
        return j.get('data') or {}
    incoming=queue.Queue(64)
    def read():
        while not STOP.is_set():
            try:
                mine=num(api('get_login_info').get('user_id'))
                if not mine or not api('get_status').get('online') or num(api('get_group_info',{'group_id':group,'no_cache':False}).get('group_id'))!=group: raise ValueError('group or login')
                with api('_events') as resp:
                    audit('ready_scoped')
                    while not STOP.is_set():
                        l=resp.readline(MAX+1)
                        if not l or len(l)>MAX: break
                        if not l.startswith(b'data:'): continue
                        try:
                            found=parse(json.loads(l[5:]),group,mine,time.time())
                            if found: incoming.put_nowait(found)
                        except (ValueError,queue.Full): pass
            except Exception:
                audit('transport_reconnecting')
            STOP.wait(2)
    threading.Thread(target=read,daemon=True).start()
    routes={}
    last_prune=last_poll=0
    while not STOP.is_set():
        p=stage()
        now=time.time()
        if now-last_prune>20:
            # Only the established 24 h opt-in, and never after local opt-out.
            history=p=='active' and history_enabled()
            db.prune(retain_history=history);db.prune_media(True,history,False)
            last_prune=now
        routes={k:v for k,v in routes.items() if v[0]>now}
        try:
            req,nick=incoming.get(timeout=.5)
            history=p=='active' and history_enabled()
            if (p=='test' and bool(code) and req.mentioned and req.text==code and not (STATE/'bound').exists()) or p=='active':
                owner=STATE/'bound'
                if p=='active' and req.mentioned and req.text=='薄荷关闭群聊历史' and owner.exists() and owner.read_text().strip()==db.opaque('sender',alias,req.sender):
                    (STATE/'history-off').touch(mode=0o600)
                    db.prune(retain_history=False);db.prune_media(False,False)
                    history=False
                    req=Inbound(req.group,req.sender,req.message_id,'［已在本地关闭群聊历史］',req.mentioned,req.source_time)
                mid=db.record(req,retain_history=history,retain_media_history=history)
                if mid:
                    routes[mid]=(req.source_time+REPLY_SECONDS,p,nick)
                    if p=='test':
                        owner.write_text(db.opaque('sender',alias,req.sender)+'\n');audit('binding_test_mention')
        except queue.Empty: pass
        except Exception: audit('intake_error')
        if time.time()-last_poll<2: continue
        last_poll=time.time()
        try:
            for row in db.pending():
                route=routes.get(row['id'])
                if not route or route[1]!=stage():
                    db.claim_reply(row['id']);continue
                is_test=route[1]=='test'
                h=not is_test and history_enabled()
                payload=db.payload(row,h)
                if h: payload["history"]=payload["history"][-5:]
                if not is_test:
                    payload['text']=json.dumps({'name':route[2],'message':payload['text']},ensure_ascii=False,separators=(',',':'))
                    if len(payload['text'])>1200: payload['text']=row['text']
                if not is_test:
                    refs=db.media_for(row,earlier=h and bool(IMAGE_HISTORY_HINT.search(row['text'])) and wants_history(row['text']))
                    if refs:
                        scope,ref=refs[0]
                        try: payload['media']=[dict(fetch(ref),scope=scope)]
                        except Exception: payload['media_unavailable']=True
                try: bridge.inbound(payload)
                except Exception: db.submitted(row['id'],False)
                else: db.submitted(row['id'],True)
            if not routes: continue
            for item in bridge.replies():
                if not isinstance(item,dict): continue
                rid=item.get('id')
                if not isinstance(rid,str) or rid not in routes: continue
                deadline,phase,_=routes.pop(rid)
                row,ack=db.claim_reply(rid)
                if not ack: continue
                try:
                    val=reply_text(item.get('text'))
                    if row and deadline>time.time() and phase==stage():
                        blob=item.get('attachment')
                        if blob is not None and phase=='active' and (STATE/'attachment-enabled').is_file():
                            marker=STATE/'last-attachment-attempt'
                            last=marker.stat().st_mtime if marker.exists() else 0
                            try:
                                prepared=outgoing.prepare(blob) if time.time()-last>=90 else None
                            except Exception:
                                prepared=None
                            if prepared is not None and deadline>time.time():
                                marker.touch(mode=0o600)
                                ok=outgoing.send(api,group,row['message_id'],prepared)
                                audit('qq_attachment_accepted' if ok else 'qq_attachment_unverified')
                                continue
                            # No send was attempted: it is safe to reply with one short explanation.
                            val='这次没有发附件：格式、大小或发送频率超过了限制。'
                            blob=None
                        if blob is None and val and (phase!='test' or val==FIXED):
                            j=api('send_group_msg',{'group_id':group,'message':[{'type':'reply','data':{'id':row['message_id']}},{'type':'text','data':{'text':val}}]})
                            audit('binding_test_qq_receipt' if phase=='test' and num(j.get('message_id')) else 'qq_reply_accepted' if num(j.get('message_id')) else 'qq_reply_unverified')
                except Exception: audit('qq_reply_unverified')
                finally: bridge.ack(rid)
        except Exception: audit('bridge_retry')
    db.close()
if __name__=='__main__':
    os.umask(0o077)
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,lambda *_:STOP.set())
    main()
