"""Independent Stratum V1 test peer. Restricted to a private regtest target."""
import hashlib
import json
import socket
import ssl
import struct


def sha256d(buf):
    return hashlib.sha256(hashlib.sha256(buf).digest()).digest()


def credit(digest, units):
    """Compare a display-order hash with the exact assigned microdifficulty."""
    return units if int(digest,16)*units <= (65535 << 208)*1000000 else 0


def coinbase_branch(transactions):
    """Independent complete Merkle tree with a placeholder for the first leaf."""
    level = [b'']+[bytes.fromhex(tx['txid'])[::-1] for tx in transactions]
    branch = []
    while len(level)>1:
        branch.append(level[1].hex())
        if len(level)%2:
            level.append(level[-1])
        level = [sha256d(a+b) for a,b in zip(level[::2],level[1::2])]
    return branch


def base58(number, version=111):
    payload = bytes([version]) + number.to_bytes(20, 'big')
    payload += sha256d(payload)[:4]
    result = ''
    n = int.from_bytes(payload, 'big')
    while n:
        n, k = divmod(n, 58)
        result = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'[k] + result
    return '1' * (len(payload) - len(payload.lstrip(b'\0'))) + result


class Miner:
    def __init__(self, port, name='mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn.cpu', cert=None):
        self.login = name
        self.conn = socket.create_connection(('127.0.0.1', port), timeout=8)
        if cert:
            ctx = ssl.create_default_context(cafile=cert)
            self.conn = ctx.wrap_socket(self.conn, server_hostname='localhost')
        self.file = self.conn.makefile('rb')
        self.jobs = []
        self.responses = {}
        self.difficulty = None
        self.serial = 0

    def close(self):
        self.file.close()
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def read(self):
        line = self.file.readline()
        if not line:
            raise ConnectionError('Stratum disconnected')
        message = json.loads(line)
        if message.get('method') == 'mining.notify':
            self.jobs.append(message['params'])
        elif message.get('method') == 'mining.set_difficulty':
            self.difficulty = message['params'][0]
        else:
            self.responses[message['id']] = message

    def request(self, method, params, fragment=False):
        self.serial += 1
        data = json.dumps(dict(id=self.serial, method='mining.' + method, params=params)).encode() + b'\n'
        if fragment:
            self.conn.sendall(data[:10])
            data = data[10:]
        self.conn.sendall(data)
        while self.serial not in self.responses:
            self.read()
        return self.responses.pop(self.serial)

    def job(self):
        while not self.jobs:
            self.read()
        return self.jobs.pop(0)

    def start(self, password='x'):
        subscribed = self.request('subscribe', ['Bitaxe/test'], fragment=True)['result']
        self.extra1 = subscribed[1]
        assert len(self.extra1) == 8 and subscribed[2] == 8
        reply = self.request('configure', [['version-rolling'], {'version-rolling.mask': 'ffffffff'}])
        assert reply['result']['version-rolling.mask'] == '1fffe000'
        assert self.request('authorize', [self.login, password])['result'] is True
        return self.job()

    def solve(self, job, valid=True, extra=1, rolling=0x2000, qualify=False):
        jid, prev, prefix, suffix, branch, version, bits, ts, clean = job
        assert bits == '207fffff', 'test miner is for regtest only'
        extra2 = '%016x' % extra
        coinbase = bytes.fromhex(prefix + self.extra1 + extra2 + suffix)
        root = sha256d(coinbase)
        for sibling in branch:
            root = sha256d(root + bytes.fromhex(sibling))
        prev = b''.join(bytes.fromhex(prev[i:i+8])[::-1] for i in range(0, 64, 8))
        ver = (int(version, 16) & ~0x1fffe000) | rolling
        prefix = struct.pack('<I', ver) + prev + root + struct.pack('<II', int(ts, 16), int(bits, 16))
        assert len(prefix) == 76
        if qualify:
            assert valid and self.difficulty==0.000001, 'the test only supports a one-microdifficulty share'
        for nonce in range(200000 if qualify else 1000):
            digest = sha256d(prefix + struct.pack('<I', nonce))
            if qualify and not credit(digest[::-1].hex(),1):
                continue
            if (int.from_bytes(digest, 'little') <= 0x7fffff << (8 * 29)) == valid:
                return [self.login, jid, extra2, ts, '%08x' % nonce, '%08x' % rolling], digest[::-1].hex()
        raise AssertionError('unexpected regtest work')
