"""Two-site fixed-recipe node. No SQL, paths, or filters accepted from clients."""
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import ssl
import sys
import time
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MOD = 2**256
SCALE = 1000
LIMIT = 1000000


def validate(task, dataset):
    if (set(task) != {'nonce','dataset','method','issued'} or task['dataset'] != dataset
            or task['method'] not in ('summary','regression')
            or not re.fullmatch('[a-f0-9]{64}', task['nonce'])
            or type(task['issued']) is not int or abs(task['issued']-time.time()) > 90):
        raise ValueError('invalid task')


def calculate(db, task, site, secret, stopped=None):
    if site not in ('A','B') or len(secret)!=32:
        raise ValueError('invalid site')
    regression = task['method']=='regression'
    values = [0]*(6 if regression else 3)
    deadline=time.monotonic()+8
    db.execute('PRAGMA trusted_schema=OFF')
    db.execute('PRAGMA query_only=ON')
    db.set_progress_handler(lambda:int(time.monotonic()>deadline or bool(stopped and stopped.is_set())),1000)
    sql = 'SELECT x,y FROM research_input' if regression else 'SELECT x FROM research_input'
    for i,row in enumerate(db.execute(sql)):
        if i>=LIMIT or time.monotonic()>deadline or (stopped and stopped.is_set()):
            raise ValueError('source budget exceeded')
        if None in row:
            continue
        if any(type(v) not in (int,float) or not math.isfinite(v) or abs(v)>1e9 for v in row):
            raise ValueError('invalid numeric source')
        x=round(row[0]*SCALE)
        values[0]+=1
        values[1]+=x
        values[2]+=x*x
        if regression:
            y=round(row[1]*SCALE)
            values[3]+=y
            values[4]+=x*y
            values[5]+=y*y
    context=json.dumps(task,sort_keys=True,separators=(',',':')).encode()
    vector=[]
    for j,v in enumerate(values):
        mask=int.from_bytes(hmac.digest(secret,context+bytes([j]),'sha256'),'big')
        vector.append((v+(mask if site=='A' else -mask))%MOD)
    return {'site':site,'nonce':task['nonce'],'vector':vector}


def simulate(task, site, key):
    validate(task,'demo-v1')
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('CREATE TABLE research_input(x REAL,y REAL)')
        start,end=(1,41) if site=='A' else (41,101)
        db.executemany('INSERT INTO research_input VALUES (?,?)',
                       ((i,3*i+4+(i%5-2)) for i in range(start,end)))
        return calculate(db,task,site,bytes.fromhex(key))


_lock=threading.Lock()
_active={}


def dispatch(cfg,key,task,cancel=False):
    # A tombstone also prevents a delayed compute request overtaking cancellation.
    nonce=task['nonce']
    ident=(cfg['audit'],nonce)
    with _lock:
        with closing(sqlite3.connect(cfg['audit'])) as log,log:
            log.execute('CREATE TABLE IF NOT EXISTS jobs(nonce TEXT PRIMARY KEY, issued INTEGER, method TEXT)')
            if cancel:
                log.execute('INSERT OR IGNORE INTO jobs VALUES (?,?,?)',(nonce,task['issued'],task['method']))
            else:
                log.execute('INSERT INTO jobs VALUES (?,?,?)',(nonce,task['issued'],task['method']))
        if cancel:
            active=_active.get(ident)
            if active:
                active[0].set()
        else:
            stopped,done=threading.Event(),threading.Event()
            _active[ident]=(stopped,done)
    if cancel:
        confirmed=not active or active[1].wait(2)
        return dict(site=cfg['site'],nonce=nonce,stopped=confirmed)
    try:
        with closing(sqlite3.connect(Path(cfg['source']).resolve().as_uri()+'?mode=ro',uri=True)) as db:
            result=calculate(db,task,cfg['site'],key,stopped)
        if stopped.is_set():
            raise ValueError('cancelled')
        return result
    finally:
        with _lock:
            _active.pop(ident,None)
            done.set()


def serve(cfg):
    key=bytes.fromhex(Path(cfg['pair_key']).read_text().strip())
    if len(key)!=32 or cfg['site'] not in ('A','B'):
        raise ValueError('invalid configuration')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cfg['cert'],cfg['key'])
    ctx.load_verify_locations(cfg['ca'])
    ctx.verify_mode=ssl.CERT_REQUIRED

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                fingerprint=hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
                length=int(self.headers.get('Content-Length',0))
                if (not hmac.compare_digest(fingerprint,cfg['client_sha256']) or self.path not in ('/v1/compute','/v1/cancel')
                        or not 0<length<=2048):
                    raise ValueError()
                task=json.loads(self.rfile.read(length))
                validate(task,cfg['dataset'])
                if task['method'] not in cfg['methods']:
                    raise ValueError()
                result=dispatch(cfg,key,task,self.path=='/v1/cancel')
                data=json.dumps(result).encode()
            except Exception:
                self.send_error(403,'Task rejected')
                return
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class Server(ThreadingHTTPServer):
        def get_request(self):
            conn,addr=super().get_request()
            conn.settimeout(12)
            try:
                return ctx.wrap_socket(conn,server_side=True),addr
            except Exception:
                conn.close()
                raise

    with Server((cfg.get('host','127.0.0.1'),cfg['port']),Handler) as server:
        server.serve_forever()


if __name__=='__main__':
    if len(sys.argv)==2:
        serve(json.loads(Path(sys.argv[1]).read_text(encoding='utf-8-sig')))
    else:
        print(json.dumps(simulate(*json.load(sys.stdin.buffer))))
