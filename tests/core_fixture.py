"""Deterministic loopback RPC fixture for timing and fault injection.

The synthetic transactions have no spendable inputs. Only real Bitcoin Core
regtest runs in regtest.py and distribution.py check consensus acceptance.
"""
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import struct
import threading
import time

from miner import sha256d


def display(number):
    return sha256d(struct.pack('<Q', number))[::-1].hex()


def transaction(index):
    raw = (bytes.fromhex('0200000001') + bytes.fromhex(display(index))
           + bytes.fromhex('0000000000ffffffff010100000000000000') + b'\xb4'
           + b'\x6a\x4c\xb1' + b'\x00'*177 + bytes(4))
    txid = sha256d(raw)[::-1].hex()
    return dict(data=raw.hex(),txid=txid,hash=txid,depends=[],fee=1200,sigops=2,weight=4*len(raw))


class Core:
    def __init__(self, count=0):
        self.changed = threading.Condition()
        self.body = json.dumps([transaction(i+50000) for i in range(count)],separators=(',',':'))
        self.count = count
        self.generation = 1000
        self.chain = 'regtest'
        self.ibd = False
        self.header_lead = 0
        self.failed = False
        self.hidden = False
        self.bad = False
        self.shutdown = False
        self.submissions = []
        self.known = {}
        self.longpolling = threading.Event()
        self.submission = 'ok'
        self.deferred = None
        self.sent_deferred = threading.Event()
        self.required_bits = 0
        self.extra = {}
        self.tip_checks = 0
        self.last_send = 0
        self.publish()

    def publish(self, height=None, *, same_tip=False):
        with self.changed:
            self.generation += 1
            if not same_tip:
                self.tip = display(self.generation)
                self.height = height or self.generation
            self.token = self.tip + (str(self.generation) if same_tip else '0')
            self.payload = (b'{"result":{"capabilities":["proposal"],"version":536870912,'
                            b'"rules":["csv","!segwit","taproot"],"vbavailable":{},"vbrequired":'
                            + str(self.required_bits).encode() + b','
                            b'"previousblockhash":"' + self.tip.encode() + b'","transactions":' +
                            self.body.encode() + b',"coinbaseaux":{},' + json.dumps({
                                'coinbasevalue':5000000000+1200*self.count,
                                'longpollid':self.token,'target':'7fffff'+'00'*29,
                                'mintime':int(time.time())-1,'curtime':int(time.time()),
                                'mutable':['time','transactions','prevblock'],'noncerange':'00000000ffffffff',
                                'sigoplimit':80000,'sizelimit':4000000,'weightlimit':4000000,
                                'bits':'207fffff','height':self.height,
                                'default_witness_commitment':'6a24aa21a9ed'+hashlib.sha256(b'test').hexdigest(),
                                **self.extra
                            },separators=(',',':')).encode()[1:] + b',"error":null,"id":1}')
            self.longpolling.clear()
            self.changed.notify_all()
            return self.tip

    def respond(self, data):
        method, params = data['method'],data['params']
        if self.failed:
            return 503,b''
        if method=='getblockchaininfo':
            self.tip_checks += 1
            result = dict(chain=self.chain,initialblockdownload=self.ibd,bestblockhash=self.tip,
                          blocks=self.height-1,headers=self.height-1+self.header_lead)
        elif method=='getblocktemplate':
            token = params[0].get('longpollid')
            with self.changed:
                if token==self.token:
                    self.longpolling.set()
                    self.changed.wait_for(lambda:self.shutdown or self.token!=token,timeout=12)
                self.last_send = time.time_ns()
                if token and self.deferred is not None:
                    payload,self.deferred = self.deferred,None
                    self.sent_deferred.set()
                    return 200,payload
                return 200, b'{"result":null,"error":null}' if self.bad else self.payload
        elif method=='submitblock':
            digest = sha256d(bytes.fromhex(params[0][:160]))[::-1].hex()
            self.submissions.append((digest,params[0]))
            if self.submission=='offline':
                return 503,b''
            result = 'duplicate' if digest in self.known else None
            self.known[digest] = 1
            if self.submission=='lost':
                return 503,b''
        elif method=='getblockheader':
            if self.hidden or params[0] not in self.known:
                return 500,b''
            result = dict(hash=params[0],confirmations=self.known[params[0]])
        else:
            return 404,b''
        return 200, json.dumps(dict(result=result,id=data['id'],error=None)).encode()

    @contextmanager
    def run(self):
        core = self

        class RPC(BaseHTTPRequestHandler):
            protocol_version='HTTP/1.1'

            def log_message(self,*_):
                pass

            def handle(self):
                try:
                    super().handle()
                except ConnectionResetError:
                    # Core clients may cancel a long poll on shutdown.
                    self.close_connection = True

            def do_POST(self):
                try:
                    data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    code, payload = core.respond(data)
                    self.send_response(code)
                    self.send_header('Content-Type','application/json')
                    self.send_header('Content-Length',str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection=True

        with ThreadingHTTPServer(('127.0.0.1',0),RPC) as server:
            self.port = server.server_port
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                yield
            finally:
                with self.changed:
                    self.shutdown=True
                    self.changed.notify_all()
                server.shutdown()
                thread.join()

    def config(self,root,listen,api):
        path = root/'pool.toml'
        path.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{self.port}"
user="probe"
password="local"
[stratum]
listen="127.0.0.1:{listen}"
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(root/'pool.db'))}
''')
        return path
