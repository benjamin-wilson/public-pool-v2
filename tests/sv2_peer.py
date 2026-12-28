"""Private regtest peer, using SRI's independent handshake, codecs and typed parsers."""
import ctypes as ffi
from functools import lru_cache
from pathlib import Path
import socket
import struct
import subprocess
import sys

from miner import sha256d

ROOT = Path(__file__).resolve().parents[1]
D1 = 65535 << 208
UMAX = (1 << 256) - 1
PACK = struct.pack
UNPACK = struct.unpack


@lru_cache(maxsize=1)
def reference():
    target = ROOT/'build'/'sv2-client'
    subprocess.run(['cargo','build','--manifest-path',ROOT/'tests/sv2-client/Cargo.toml',
                    '--target-dir',target,'--release','--locked'], check=True)
    lib = ffi.CDLL(str(target/'release'/('libtest_sv2.dylib' if sys.platform == 'darwin' else 'libtest_sv2.so')))
    ptr, size, data, num = ffi.c_void_p, ffi.c_size_t, ffi.c_char_p, ffi.c_int
    for fn, ret, args in [
        (lib.client_start,ptr,[data,size,ptr]), (lib.client_finish,num,[ptr,data,size]),
        (lib.client_free,None,[ptr]), (lib.client_send,num,[ptr,data,size,num,ptr,size]),
        (lib.client_receive,num,[ptr,data,size,ptr,size])
    ]:
        fn.argtypes, fn.restype = args, ret
    return lib


def string(v):
    raw = v.encode() if isinstance(v,str) else v
    return bytes([len(raw)])+raw


def setup(flags=0, protocol=0, versions=(2,2), vendor='SRI/Test'):
    return (PACK('<BHHI', protocol,*versions,flags)+string('localhost')+PACK('<H',34254)+
            string(vendor)+string('regtest')+string('1.0')+string('private-device-id'))


def opening(login, req, extended=False, rate=0., target=UMAX, minimum=8):
    return (PACK('<I',req)+string(login)+PACK('<f',rate)+target.to_bytes(32,'little')+
            (PACK('<H',minimum) if extended else b''))


def getbytes(sock,n):
    data = bytearray()
    while len(data)<n:
        part = sock.recv(n-len(data))
        if not part:
            raise ConnectionError('disconnected')
        data.extend(part)
    return bytes(data)


class Peer:
    def __init__(self, port, pubkey, fragment=False):
        self.lib = reference()
        self.conn = socket.create_connection(('127.0.0.1',port),timeout=8)
        self.conn.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        self.state = None
        self.fragment = fragment
        try:
            first = ffi.create_string_buffer(64)
            self.state = self.lib.client_start(pubkey.encode('ascii'),len(pubkey),first)
            assert self.state, 'authority is invalid'
            self.write(first.raw)
            reply = getbytes(self.conn,234)
            if not self.lib.client_finish(self.state,reply,len(reply)):
                raise ValueError('authority did not authenticate the server')
        except BaseException:
            self.close()
            raise

    def close(self):
        self.conn.close()
        if self.state:
            self.lib.client_free(self.state)
            self.state = None

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.close()

    def write(self,buf):
        if self.fragment:
            for i in range(0,len(buf),3):
                self.conn.sendall(buf[i:i+3])
        else:
            self.conn.sendall(buf)

    def frame(self,kind,payload,raw=False,extension=None):
        if extension is None:
            extension = 0x8000 if kind in (0x16,0x18,0x1a,0x1b) else 0
        msg = PACK('<HB',extension,kind)+len(payload).to_bytes(3,'little')+payload
        wire = ffi.create_string_buffer(len(msg)+32)
        n = self.lib.client_send(self.state,msg,len(msg),int(raw),wire,len(wire))
        assert n==len(wire),f'SRI rejected outbound message 0x{kind:02x}'
        return wire.raw

    def send(self,kind,payload,**kwargs):
        self.write(self.frame(kind,payload,**kwargs))

    def receive(self,expected=None):
        data = ffi.create_string_buffer(4102)
        n = -22
        while n<0:
            assert -n<=4112, n
            wire = getbytes(self.conn,-n)
            n = self.lib.client_receive(self.state,wire,len(wire),data,len(data))
        assert 6<n<=4102, 'SRI rejected a server frame'
        raw = data.raw[:n]
        kind = raw[2]
        assert int.from_bytes(raw[3:6],'little')==len(raw)-6
        if expected is not None:
            assert kind==expected, (hex(kind),hex(expected),raw[6:86])
        return kind,raw[6:]

    def negotiate(self,flags=0,*,fixed=False,**kwargs):
        self.send(0,setup(flags,**kwargs))
        assert self.receive(1)[1]==PACK('<HI',2,int(fixed))
        self.fixed=fixed

    def start(self,login,req,extended=False,**kwargs):
        self.send(0x13 if extended else 0x10,opening(login,req,extended,**kwargs))
        _,reply = self.receive(0x14 if extended else 0x11)
        request,channel = UNPACK('<II',reply[:8])
        assert req==request and channel>0
        target = int.from_bytes(reply[8:40],'little')
        assert 0<target<=kwargs.get('target',UMAX)
        offset = 40
        if extended:
            assert UNPACK('<H',reply[40:42])==(8,)
            offset += 2
        prefix = reply[offset+1:-4]
        assert len(prefix)==reply[offset]==(4 if extended else 12)
        group, = UNPACK('<I',reply[-4:])
        assert group!=channel
        job = self.job(extended,channel)
        job.update(prefix=prefix,group=group,target=target)
        return job

    def job(self,extended,channel,prior=None):
        _,msg = self.receive(0x1f if extended else 0x15)
        cid,jid,active = UNPACK('<IIB',msg[:9])
        assert cid==channel and active==(prior is not None)
        job = dict(prior or {},channel=cid,job=jid,extended=extended)
        if active:
            start, = UNPACK('<I',msg[9:13])
            assert start>=prior['activation'] and jid!=prior['job']
            job['time'] = start
        offset = 9+4*active
        job['version'], = UNPACK('<I',msg[offset:offset+4])
        body = msg[offset+4:]
        if extended:
            assert body[0]==int(not self.fixed)
            branch = [body[i:i+32] for i in range(2,2+32*body[1],32)]
            i = 2+32*len(branch)
            length, = UNPACK('<H',body[i:i+2])
            coinbase1 = body[i+2:i+2+length]
            i += 2+length
            length, = UNPACK('<H',body[i:i+2])
            coinbase2 = body[i+2:]
            assert b'Public-Pool' in coinbase1 and len(coinbase2)==length and coinbase1[4]==1
            job.update(coinbase1=coinbase1,coinbase2=coinbase2,branch=branch)
        else:
            assert len(body)==32
            job['root'] = body
        if not active:
            _,prev = self.receive(0x20)
            c,j,parent,t,bits = UNPACK('<II32sII',prev)
            assert c==cid and j==jid
            job.update(parent=parent,time=t,activation=t,bits=bits)
        return job

    def next_tip(self,prior):
        job = self.job(prior['extended'],prior['channel'])
        assert job['job']!=prior['job']
        return dict(prior,**job)


def solution(job, seq, extra=b'\x45\x56\x67\x78\x89\x9a\xab\xbc', roll=0x2000, valid=True, share=False):
    """Reference solution for disconnected Core or a hard-target loopback fixture."""
    assert job['bits']==(0x1d00ffff if share else 0x207fffff)
    if job['extended']:
        assert len(extra)==8
        root = sha256d(job['coinbase1']+job['prefix']+extra+job['coinbase2'])
        for item in job['branch']:
            root = sha256d(root+item)
    else:
        root = job['root']
    version = job['version'] ^ roll
    partial = PACK('<I32s32sII',version,job['parent'],root,job['time'],job['bits'])
    target = job['target'] if share else 0x7fffff << (8*29)
    for nonce in range(2000000 if share else 2000):
        digest = sha256d(partial+PACK('<I',nonce))
        value = int.from_bytes(digest,'little')
        if share and value<=D1:
            continue
        if (value<=target)==valid:
            submit = PACK('<6I',job['channel'],seq,job['job'],nonce,job['time'],version)
            if job['extended']:
                submit += string(extra)
            return submit,digest[::-1].hex()
    raise AssertionError('no private test solution')
