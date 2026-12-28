#!/usr/bin/env python3
"""Produce a self-contained release directory per target and a SHA-256 manifest."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile

from bootstrap import ROOT, TOOLS, host

TARGETS = {'macos-arm64', 'linux-arm64', 'linux-x86_64', 'windows-x86_64'}
VERSION = re.search(r'const VERSION: str = "([a-zA-Z0-9.-]+)"', (ROOT/'src/main.blood').read_text())[1]
OUTPUT = ROOT/'build/releases'

# Only these project files belong in a native distribution. In particular,
# never recursively copy a checkout's documentation or deployment directory.
PACKAGE_FILES = (
    'LICENSE.txt', 'README.md', 'THIRD_PARTY.md',
    'compose.yaml', 'compose.server.yaml', 'compose.tls.yaml',
    'compose.sv2.yaml', 'compose.ipc.yaml', 'deploy/init-pool.sh',
    'docs/api.md', 'docs/architecture.md', 'docs/bitcoin-core.md',
    'docs/installation.md', 'docs/operations.md', 'docs/sv2.md', 'docs/testing.md',
)


def architecture(path):
    """Reject accidental cross-packaging and missing native binaries."""
    with path.open('rb') as stream:
        header = stream.read(64)
        if header.startswith(b'MZ'):
            stream.seek(struct.unpack_from('<I', header, 60)[0])
            if stream.read(6) == b'PE\x00\x00\x64\x86':
                return 'windows-x86_64'
        if header.startswith(b'\xcf\xfa\xed\xfe\x0c\x00\x00\x01'):
            return 'macos-arm64'
        if header.startswith(b'\x7fELF\x02\x01'):
            return {62:'linux-x86_64', 183:'linux-arm64'}.get(struct.unpack_from('<H', header, 18)[0])
    raise ValueError(f'Unrecognized executable {path}')


def stage(dest, target, binary):
    names = ['public-pool.exe' if target.startswith('windows') else 'public-pool']
    if target == 'windows-x86_64':
        names.append('libzmq.dll')
    if target == 'macos-arm64':
        names.append('libzmq.5.dylib')
    if target != 'windows-x86_64':
        names.append('libpool-tip.dylib' if target == 'macos-arm64' else 'libpool-tip.so')
        names.append('libpool_sv2.dylib' if target == 'macos-arm64' else 'libpool_sv2.so')
    for idx, name in enumerate(names):
        src = binary if idx == 0 else binary.parent/name
        if architecture(src) != target:
            raise ValueError(f'{src} does not match {target}')
        shutil.copyfile(src, dest/name)
        (dest/name).chmod(0o755)
    for path in PACKAGE_FILES:
        source = ROOT/path
        if source.resolve(strict=True) != source or not source.is_file():
            raise ValueError(f'Expected a regular project file at {path}')
        (dest/path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest/path)
    (dest/'deploy/init-pool.sh').chmod(0o755)
    (dest/'licenses/blood').mkdir(parents=True)
    for name in ['LICENSE','THIRD-PARTY-NOTICES.md','UNICODE-LICENSE.txt']:
        shutil.copyfile(TOOLS/'bin'/name, dest/'licenses/blood'/name)
    if target != 'windows-x86_64':
        shutil.copyfile(TOOLS/'ipc-schemas/COPYING', dest/'licenses/Bitcoin-Core.txt')
        shutil.copyfile(TOOLS/'capnproto-c++-1.6.1/LICENSE.txt', dest/'licenses/CapnProto.txt')
        shutil.copyfile(ROOT/'native/sv2/NOTICES.txt', dest/'licenses/SV2.txt')
    if target in ('macos-arm64','windows-x86_64'):
        shutil.copyfile(TOOLS/'zeromq-4.3.5/LICENSE', dest/'licenses/ZeroMQ.txt')
        openssl = ROOT/'vendor/openssl-LICENSE.txt' if target == 'macos-arm64' else TOOLS/'win/openssl-3.5.10/LICENSE.txt'
        shutil.copyfile(openssl, dest/'licenses/OpenSSL.txt')
    if target == 'windows-x86_64':
        shutil.copyfile(TOOLS/'win/curl-8.24.0/COPYING', dest/'licenses/curl.txt')
        shutil.copyfile(TOOLS/'win/sdk/LICENSE.TXT', dest/'licenses/LLVM.txt')


def archive(target, binary):
    name = f'public-pool-{VERSION}-{target}'
    windows = target.startswith('windows')
    with tempfile.TemporaryDirectory(dir=OUTPUT) as tmp:
        root = Path(tmp)/name
        root.mkdir()
        stage(root, target, binary)
        out = Path(tmp)/(name+('.zip' if windows else '.tar.gz'))
        paths = sorted(p for p in root.rglob('*') if p.is_file())
        if windows:
            with zipfile.ZipFile(out, 'w') as z:
                for path in paths:
                    info = zipfile.ZipInfo(path.relative_to(tmp).as_posix())
                    info.create_system = 3
                    info.external_attr = (0o100755 if path.stat().st_mode & 0o111 else 0o100644) << 16
                    z.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        else:
            with out.open('wb') as data, gzip.GzipFile(fileobj=data, filename='', mode='wb', mtime=0) as gz, \
                    tarfile.open(mode='w|', fileobj=gz) as tar:
                for path in paths:
                    info = tar.gettarinfo(str(path), path.relative_to(tmp).as_posix())
                    info.mtime = info.uid = info.gid = 0
                    info.uname = info.gname = ''
                    info.mode = 0o755 if info.mode & 0o111 else 0o644
                    with path.open('rb') as f:
                        tar.addfile(info, f)
        print(out.replace(OUTPUT/out.name))


def checksums():
    lines = []
    for path in sorted(OUTPUT.glob('public-pool-*')):
        if not path.is_file() or not path.name.endswith(('.tar.gz','.zip')):
            continue
        digest = hashlib.sha256()
        with path.open('rb') as f:
            for block in iter(lambda: f.read(1024*1024), b''):
                digest.update(block)
        lines.append(f'{digest.hexdigest()}  {path.name}\n')
    if not lines:
        raise ValueError(f'No archives in {OUTPUT}')
    (OUTPUT/'SHA256SUMS').write_bytes(''.join(lines).encode('utf-8'))
    print(''.join(lines),end='')


def check_oci(path):
    platforms = set()
    with tarfile.open(path) as tar:
        def document(name):
            item = tar.getmember(name)
            if not item.isfile() or item.size > 1024*1024:
                raise ValueError(f'Unexpected OCI manifest {name}')
            with tar.extractfile(item) as f:
                return json.load(f)

        def descriptor(item):
            digest = item['digest']
            if not re.fullmatch('sha256:[0-9a-f]{64}',digest):
                raise ValueError('Missing SHA-256 in OCI image')
            return document('blobs/'+digest.replace(':','/'))

        def visit(index):
            if 'manifests' in index:
                for entry in index['manifests']:
                    visit(descriptor(entry))
                return
            config = descriptor(index['config'])
            if config.get('os') != 'linux':
                return
            if config['config']['User'] != '10001:10001' or not index.get('layers'):
                raise ValueError('Unexpected runtime configuration')
            platforms.add(config['architecture'])

        visit(document('index.json'))
    if platforms != {'arm64','amd64'}:
        raise ValueError(f'Incomplete OCI image {platforms}')


def image():
    with tempfile.TemporaryDirectory(dir=OUTPUT) as tmp:
        raw = Path(tmp)/'image.tar'
        subprocess.run(['docker','buildx','build','--platform','linux/amd64,linux/arm64',
                        '--output',f'type=oci,dest={raw}','-t','public-pool:local','.'],
                       cwd=ROOT,check=True)
        check_oci(raw)
        name = f'public-pool-{VERSION}-oci.tar.gz'
        out = Path(tmp)/name
        with raw.open('rb') as src, out.open('wb') as data, \
                gzip.GzipFile(fileobj=data, filename='', mode='wb', compresslevel=1, mtime=0) as gz:
            shutil.copyfileobj(src,gz)
        print(out.replace(OUTPUT/name))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', choices=sorted(TARGETS), default=host())
    parser.add_argument('--binary', type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--checksums-only', action='store_true')
    actions.add_argument('--image', action='store_true')
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if args.image:
        image()
    elif not args.checksums_only:
        archive(args.target, args.binary or ROOT/'build'/('public-pool.exe' if args.target.startswith('windows') else 'public-pool'))
    checksums()
