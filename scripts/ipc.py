#!/usr/bin/env python3
"""Build the optional Unix Core notification adapter next to the Blood binary."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from bootstrap import ROOT, TOOLS, CORE, fetch, unpack

CAPNP = 'capnproto-c++-1.6.1'
SOURCE = TOOLS/CAPNP
BUILD = TOOLS/'capbuild'
SCHEMA = TOOLS/'ipc-schemas'
MAC = sys.platform=='darwin'
OUTPUT = ROOT/'build'/('libpool-tip.dylib' if MAC else 'libpool-tip.so')
FILE_MAP = f'-ffile-prefix-map={ROOT}=.'
FILES = {
    'common.capnp': '6f3a8ce3e7cc341f273bbd3430ce33e38cb65ddd617a2a2ca7222048edee9e16',
    'echo.capnp': '08996987307ec02a0ccec0fc44dc6ba6b415d7346e222783408f49ef876c1ab7',
    'init.capnp': '0842410879108220598041740b7009a9aceb2da381bdc503227a3019d54b3bfb',
    'mining.capnp': '5f1e59f9457c63c2585e70fa934b59374ae4490c4e6dc967b8118fb9058bafbe',
    'rpc.capnp': '40c61fbcb6432747b65bb6b19fdc6abc63faf3e3ccf7951056d0ebd68ae4a915',
    'mp/proxy.capnp': '1b2eace687e0fa8aea1bf9c7d55d28c6db4c713883bd83e71f38f4fd64c866ab',
}


def dependencies():
    bitcoin = f'https://raw.githubusercontent.com/bitcoin/bitcoin/v{CORE}/'
    fetch(bitcoin+'COPYING','b028769f3852a9368ab10bd754ff01ebb741f84a2fa658c9aff82a631bc6ecfc',SCHEMA)
    for name,sha in FILES.items():
        base = 'src/ipc/libmultiprocess/include/' if name.startswith('mp/') else 'src/ipc/capnp/'
        fetch(bitcoin+base+name,sha,(SCHEMA/name).parent)
    archive = fetch(f'https://capnproto.org/{CAPNP}.tar.gz',
                    '7df1c88ff3923b90355186751f6cbe0a4720965229c86602ab2dc24dd0e7ac50')
    if not (SOURCE/'LICENSE.txt').exists():
        unpack(archive,TOOLS)
    subprocess.run(['cmake','-S',SOURCE,'-B',BUILD,'-DCMAKE_BUILD_TYPE=MinSizeRel',
                    f'-DCMAKE_CXX_FLAGS="{FILE_MAP}"',
                    '-DCMAKE_POSITION_INDEPENDENT_CODE=ON','-DWITH_OPENSSL=OFF',
                    '-DWITH_ZLIB=OFF','-DBUILD_TESTING=OFF',
                    *(['-DCMAKE_OSX_DEPLOYMENT_TARGET=15.0'] if MAC else [])],check=True)
    subprocess.run(['cmake','--build',BUILD,'--target','capnp_tool','capnpc_cpp','capnp-rpc',
                    '--parallel',os.environ.get('JOBS','4')],check=True)


def adapter():
    OUTPUT.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='core-binding-',dir=OUTPUT.parent) as work:
        tmp = Path(work)
        bin_dir = BUILD/'src/capnp'
        subprocess.run([bin_dir/'capnp','compile','-I.',f'-I{SOURCE}/src',f'-oc++:{tmp}',*FILES],
                       cwd=SCHEMA,env=dict(os.environ,PATH=f"{bin_dir}:{os.environ['PATH']}"),check=True)
        flags = (['-dynamiclib','-mmacosx-version-min=15.0','-Wl,-dead_strip',
                  '-Wl,-install_name,@loader_path/libpool-tip.dylib'] if MAC else
                 ['-shared','-Wl,--gc-sections','-Wl,-z,defs','-Wl,-z,relro,-z,now','-Wl,--exclude-libs,ALL'])
        subprocess.run([os.environ.get('CXX','c++'),'-std=c++20','-Os','-fPIC','-fvisibility=hidden',FILE_MAP,
                        *flags,'-o',tmp/OUTPUT.name,f'-I{tmp}',f'-I{SOURCE}/src',ROOT/'native/core_ipc.cpp',
                        *(tmp/(key+'.c++') for key in FILES),f'-L{bin_dir}',f'-L{BUILD}/src/kj',
                        '-lcapnp-rpc','-lcapnp','-lkj-async','-lkj','-pthread'],check=True)
        (tmp/OUTPUT.name).replace(OUTPUT)
        print('Built',OUTPUT)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dependencies-only',action='store_true')
    args = parser.parse_args()
    dependencies()
    if not args.dependencies_only:
        adapter()
