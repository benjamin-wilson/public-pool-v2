"""Construct many independent, fee-paying transactions on private Bitcoin Core regtest."""
import base64
import http.client
import json
import struct


def rpc_batch(node,method,params):
    # The larger transactions exceed a single command line's argument limit.
    assert node.flags[0]=='-regtest'
    cookie = base64.b64encode(node.cookie.read_bytes().strip()).decode()
    headers = {'Content-Type':'application/json','Authorization':'Basic '+cookie}
    client = http.client.HTTPConnection('127.0.0.1',node.port,timeout=30)
    try:
        results = []
        for i in range(0,len(params),100):
            messages = [dict(jsonrpc='2.0',id=j,method=method,params=p) for j,p in enumerate(params[i:i+100])]
            client.request('POST','/',json.dumps(messages),headers)
            response = client.getresponse()
            assert response.status==200,response.status
            replies = sorted(json.load(response),key=lambda v:v['id'])
            assert len(replies)==len(messages)
            for message,reply in zip(messages,replies):
                assert reply['id']==message['id'] and not reply.get('error'),reply.get('error')
                results.append(reply['result'])
        return results
    finally:
        client.close()


def one_input(txid,index,outputs):
    count = len(outputs)
    size = bytes([count]) if count<253 else b'\xfd'+struct.pack('<H',count)
    return (struct.pack('<IBBB',2,0,1,1)+bytes.fromhex(txid)[::-1]+struct.pack('<IBI',index,0,0xffffffff)+size+
            b''.join(struct.pack('<QB',value,len(script))+script for value,script in outputs)+b'\x01\x01\x51'+bytes(4))


def fill(node,address,count):
    """Make independent P2WSH spends on a disconnected, disposable regtest chain.

    Each test input spends a regtest OP_TRUE script. A wallet does not need
    to save thousands of temporary outputs, and no private keys are needed.
    """
    assert 1 <= count <= 5000 and node('getblockchaininfo')['chain']=='regtest'
    decoded = node('decodescript','51')['segwit']
    script = bytes.fromhex(decoded['hex'])
    funding = node('generatetoaddress',3,decoded['address'])
    node('generatetoaddress',100,address)
    parents = []
    for coin_hash,first in zip(funding,range(0,count,2000)):
        coin = node('getblock',coin_hash,2)['tx'][0]
        n = min(2000,count-first)
        sats = round(coin['vout'][0]['value']*100000000)
        each = (sats-500-n*200)//n
        assert each>50000
        parent = one_input(coin['txid'],0,[(each,script)]*n)
        txid, = rpc_batch(node,'sendrawtransaction',[[parent.hex()]])
        parents.append((txid,n,each))
    node('generatetoaddress',1,address)
    assert not node('getrawmempool')
    children = []
    payload = b'\x6a\x4c\xbe'+bytes(190)
    for txid,n,each in parents:
        for i in range(n):
            outputs = [(each-1500,script)]
            if count <= 2800:
                outputs.append((0,payload))
            children.append([one_input(txid,i,outputs).hex()])
    ids = rpc_batch(node,'sendrawtransaction',children)
    assert len(ids)==count and set(ids)==set(node('getrawmempool'))
    # Force Core to rebuild its template while retaining every child.
    node('generateblock',address,'[]')
    result = node('getblocktemplate','{"rules":["segwit"]}')
    assert {t['txid'] for t in result['transactions']}==set(ids)
    return result
