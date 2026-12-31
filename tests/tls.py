#!/usr/bin/env python3
"""Exercise the TLS wire boundary on disconnected regtest, including a final submit."""
import argparse
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile

from miner import Miner, base58
from regtest import Node, check_pool_tag, eventually, ports, process, web


def create_chain(root):
    """Only the test root is trusted. The server must send the intermediate."""
    def openssl(*args):
        result = subprocess.run(['openssl', *args],cwd=root,timeout=15,
                                stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
        if result.returncode:
            raise RuntimeError(f'openssl {args[0]} failed: {result.stderr[-600:]}')

    ca = 'basicConstraints=critical,CA:TRUE'
    sign = 'keyUsage=critical,keyCertSign,cRLSign'
    openssl('req','-x509','-newkey','rsa:2048','-nodes','-keyout','root.key',
            '-out','root.pem','-days','2','-subj','/CN=Regtest Root',
            '-addext',ca,'-addext',sign,'-addext','subjectKeyIdentifier=hash')

    def issue(name,issuer,serial,subject,extensions):
        openssl('req','-new','-newkey','rsa:2048','-nodes','-keyout',name+'.key',
                '-out',name+'.csr','-subj','/CN='+subject)
        (root/'extensions.cnf').write_text(extensions+'\nsubjectKeyIdentifier=hash\n'
                                            'authorityKeyIdentifier=keyid:always\n')
        openssl('x509','-req','-in',name+'.csr','-CA',issuer+'.pem','-CAkey',issuer+'.key',
                '-set_serial',str(serial),'-out',name+'.pem','-days','1','-extfile','extensions.cnf')

    issue('issuer','root',1,'Regtest Issuer',ca+',pathlen:0\n'+sign)
    for serial,name in enumerate(['first','renewed','hot'],2):
        issue(name,'issuer',serial,'localhost',
              'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n'
              'extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost')
        (root/(name+'.chain')).write_bytes((root/(name+'.pem')).read_bytes()+
                                            (root/'issuer.pem').read_bytes())
    return str(root/'root.pem')


def expect_untrusted(port, hostname, ca=None):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if ca:
        ctx.load_verify_locations(cafile=ca)
    with socket.create_connection(('127.0.0.1',port),timeout=3) as sock:
        try:
            with ctx.wrap_socket(sock,server_hostname=hostname):
                raise AssertionError('client accepted an invalid certificate chain or name')
        except ssl.SSLCertVerificationError:
            pass


def presented(port, ca):
    ctx = ssl.create_default_context(cafile=ca)
    with socket.create_connection(('127.0.0.1',port),timeout=3) as sock:
        with ctx.wrap_socket(sock,server_hostname='localhost') as conn:
            return conn.getpeercert(True)


class TLSMiner(Miner):
    """Control TLS record boundaries separately from TCP writes."""
    def __init__(self, port, cert, version):
        super().__init__(port,base58(46)+'.close')
        self.file.close()
        self.reader, self.writer = ssl.MemoryBIO(), ssl.MemoryBIO()
        context = ssl.create_default_context(cafile=cert)
        context.minimum_version = context.maximum_version = version
        self.engine = context.wrap_bio(self.reader,self.writer,server_hostname='localhost')
        self.pending = bytearray()
        while True:
            try:
                self.engine.do_handshake()
                self.send()
                break
            except ssl.SSLWantReadError:
                self.send(fragment=True)
                self.receive()

    def send(self, fragment=False):
        data = self.writer.read()
        if fragment and data:
            # Divide both the record header and ciphertext across writes.
            for i in range(0,len(data),3):
                self.conn.sendall(data[i:i+3])
        elif data:
            self.conn.sendall(data)

    def receive(self):
        data = self.conn.recv(8192)
        if not data:
            raise ConnectionError('socket closed before the TLS close alert')
        self.reader.write(data)

    def read(self):
        while b'\n' not in self.pending:
            try:
                data = self.engine.read(4096)
                if not data:
                    raise ConnectionError('TLS closed before a complete response')
                self.pending.extend(data)
            except ssl.SSLWantReadError:
                self.send()
                self.receive()
        line,_,self.pending = self.pending.partition(b'\n')
        packet = json.loads(line)
        if packet.get('method')=='mining.notify':
            self.jobs.append(packet['params'])
        elif 'id' in packet:
            self.responses[packet['id']]=packet

    def request(self, method, params, fragment=False, final=False):
        self.serial+=1
        frame = json.dumps(dict(method='mining.'+method,id=self.serial,params=params)).encode()+b'\n'
        if fragment:
            self.engine.write(frame[:7])
            frame=frame[7:]
        self.engine.write(frame)
        if final:
            try:
                self.engine.unwrap()
            except ssl.SSLWantReadError:
                pass
            # Send a complete authenticated submit and close_notify together.
            self.send()
            return
        self.send(fragment)
        while self.serial not in self.responses:
            self.read()
        return self.responses.pop(self.serial)

    def finish(self):
        # The server may reply after the client closes its writing side.
        while True:
            try:
                data = self.engine.read(4096)
                if not data:
                    return
            except ssl.SSLZeroReturnError:
                return
            except ssl.SSLWantReadError:
                self.receive()


def run(binary,root):
    node = Node(root)
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    ca = create_chain(root)
    cert,key = root/'first.chain',root/'first.key'
    port,secure,api=ports(3)
    path = root/'tls.toml'
    path.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
[stratum]
listen="127.0.0.1:{port}"
tls_listen="127.0.0.1:{secure}"
certificate={json.dumps(str(cert))}
private_key={json.dumps(str(key))}
tls_reload_seconds=1
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(root/'tls.sqlite3'))}
''')
    versions = [ssl.TLSVersion.TLSv1_2]
    if ssl.HAS_TLSv1_3:
        versions.append(ssl.TLSVersion.TLSv1_3)
    with node.start():
        eventually(lambda:node('getblockchaininfo'))
        node('generatetoaddress',1,base58(47))
        with process([binary,'--config',str(path)],root/'pool.log',env):
            eventually(lambda:web(api,'/health/ready'))
            expect_untrusted(secure,'wrong.invalid',ca)
            expect_untrusted(secure,'localhost')
            for invalid in [b'{"id":1,"method":"mining.subscribe","params":[]}\n', b'\x16\x03\x03\xff\xff']:
                with socket.create_connection(('127.0.0.1',secure),timeout=3) as bad:
                    try:
                        bad.sendall(invalid)
                        assert b'mining.' not in bad.recv(300)
                    except ConnectionResetError:
                        pass
            for version in versions:
                with TLSMiner(secure,ca,version) as miner:
                    assert miner.engine.getpeercert(True)==ssl.PEM_cert_to_DER_cert((root/'first.pem').read_text())
                    job=miner.start()
                    proof,digest=miner.solve(job)
                    miner.request('submit',proof,final=True)
                    eventually(lambda:node('getbestblockhash')==digest,5)
                    miner.finish()
                eventually(lambda:web(api,'/api/v1/pool')['connected']==0)
                assert node('getblock',digest,2)['tx'][0]['vout'][0]['scriptPubKey']['address']==base58(46)
                print('PASS',version.name,'fragmented handshake, final submit and clean TLS shutdown')
            result=web(api,'/api/v1/pool')
            assert result['accepted']==len(versions) and result['rejected']==0

            # Renew in two steps while a miner stays connected.
            first,hot = [ssl.PEM_cert_to_DER_cert((root/name).read_text()) for name in ('first.pem','hot.pem')]
            log = root/'pool.log'
            with Miner(secure,base58(46)+'.held',ca) as held:
                job=held.start()
                chain=(root/'hot.chain').read_bytes()
                (root/'hot.chain').write_bytes(chain+(root/'root.pem').read_bytes())
                (root/'hot.chain').replace(cert)
                eventually(lambda:'Keeping the active TLS certificate' in log.read_text())
                assert presented(secure,ca)==first
                (root/'hot.key').replace(key)
                eventually(lambda:'Reloaded TLS certificate' in log.read_text())
                assert presented(secure,ca)==hot

                # A complete leaf and matching key can still be a partial chain.
                (root/'hot.pem').replace(cert)
                eventually(lambda:log.read_text().count('Keeping the active TLS certificate')==2)
                assert presented(secure,ca)==hot

                # Restore the intermediate without the optional root.
                (root/'hot.chain').write_bytes(chain)
                (root/'hot.chain').replace(cert)
                eventually(lambda:log.read_text().count('Reloaded TLS certificate')==2)
                assert presented(secure,ca)==hot
                proof,digest=held.solve(job)
                assert held.request('submit',proof)['result'] is True
                eventually(lambda:node('getbestblockhash')==digest,5)
            print('PASS live renewal keeps the old pair until both files match and preserves the connected miner')

        # Model a partial renewal, then install the matching key and restart.
        (root/'renewed.chain').replace(cert)
        command = [binary,'check-config','--config',str(path)]
        check = subprocess.run(command,env=env,capture_output=True,timeout=5)
        assert check.returncode==2 and b'PEM' in check.stderr,check.stderr
        (root/'renewed.key').replace(key)
        subprocess.run(command,env=env,check=True,timeout=5,stdout=subprocess.PIPE)
        with process([binary,'--config',str(path)],root/'restart.log',env):
            eventually(lambda:web(api,'/health/ready'))
            with Miner(secure,base58(46)+'.close',ca) as miner:
                assert miner.conn.getpeercert(True)==ssl.PEM_cert_to_DER_cert((root/'renewed.pem').read_text())
                proof,digest=miner.solve(miner.start())
                assert miner.request('submit',proof)['result'] is True
                eventually(lambda:node('getbestblockhash')==digest,5)
                check_pool_tag(node('getblock',digest,2))
            print('PASS intermediate chain, hostname and trust checks, key mismatch, renewal and tagged block after restart')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    with tempfile.TemporaryDirectory(prefix='pp-tls-') as tmp:
        run(parser.parse_args().binary,Path(tmp))
