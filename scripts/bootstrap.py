#!/usr/bin/env python3
"""Install pinned tools in .tools and native libraries in vendor. No global install."""
import argparse
import filecmp
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / '.tools'
BLOOD = '0.0.28'
CORE = '32.1'
BLOOD_DIGESTS = {
    'macos-arm64': '67037f4b13d6e8eacfd9f320dac2a02f9f6fe393263bed06d02ba281db2d9ee1',
    'linux-arm64': '657610f36a2c0b04148a651f2f1308f58ef304e11f2991a4b7e0ad2207db1bce',
    'linux-x86_64': '6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b',
    'windows-x86_64': '096ab95093b94792736121437f43f5eed7a240d14030196c126db79dd1f6aa0b',
}
CORE_ARCHIVES = {
    'macos-arm64': ('arm64-apple-darwin.tar.gz', 'cd3dcdacb4ff861e862b2d7df4786ecef66472e2468dca1673a70dd761e064e7'),
    'linux-arm64': ('aarch64-linux-gnu.tar.gz', '7ed37c7373eb6aa3e3f72842596a1afeba1b223717033cade9842b25773e1922'),
    'linux-x86_64': ('x86_64-linux-gnu.tar.gz', '61545c17c3120fb7412f896d248b11993af04ec8817aad3649c55b2afb044963'),
    'windows-x86_64': ('win64.zip', 'b5b0c2cd007d69e96880907c79f9ae19ae82728f95fc8c923b4a07dab795b45d'),
}


def host():
    system = {'Darwin': 'macos', 'Linux': 'linux', 'Windows': 'windows'}[platform.system()]
    machine = platform.machine().lower()
    arch = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'x86_64', 'amd64': 'x86_64'}[machine]
    return f'{system}-{arch}'


def fetch(url, sha, dest=TOOLS):
    dest.mkdir(parents=True, exist_ok=True)
    file = dest / url.rsplit('/', 1)[1]
    if not file.exists():
        partial = file.with_suffix(file.suffix + '.partial')
        subprocess.run(['curl', '--fail', '--silent', '--show-error', '--location', '--retry', '3',
                        '--proto', '=https', '-o', str(partial), url], check=True)
        partial.replace(file)
    h = hashlib.sha256()
    with file.open('rb') as stream:
        for block in iter(lambda: stream.read(2**20), b''):
            h.update(block)
    if h.hexdigest() != sha:
        raise ValueError(f'Bad SHA-256 for {file}')
    return file


def unpack(file, dest):
    dest.mkdir(parents=True, exist_ok=True)
    if file.suffix == '.zip':
        with zipfile.ZipFile(file) as z:
            z.extractall(dest)
    else:
        with tarfile.open(file) as tar:
            tar.extractall(dest, **({'filter':'data'} if hasattr(tarfile,'data_filter') else {}))


def install_tools(archive, dest):
    # Writing through a live executable can terminate its process on macOS
    # or fail with ETXTBSY on Linux. Stage files on the same filesystem.
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        staging = Path(tmp)
        unpack(archive, staging)
        for source in staging.rglob('*'):
            if source.is_dir():
                continue
            target = dest / source.relative_to(staging)
            target.parent.mkdir(parents=True, exist_ok=True)
            if (target.is_file() and not target.is_symlink() and
                    source.stat().st_mode == target.stat().st_mode and
                    filecmp.cmp(source, target, shallow=False)):
                continue
            source.replace(target)


def install_blood(target):
    ext = 'zip' if target.startswith('windows') else 'tar.gz'
    file = fetch(f'https://github.com/anomalyco/blood/releases/download/v{BLOOD}/blood-{BLOOD}-{target}.{ext}',
                 BLOOD_DIGESTS[target])
    install_tools(file, TOOLS / 'bin')
    exe = 'blood.exe' if ext == 'zip' else 'blood'
    subprocess.run([str(TOOLS / 'bin' / exe), '--version'], check=True)


def install_core(target):
    suffix, digest = CORE_ARCHIVES[target]
    file = fetch(f'https://bitcoincore.org/bin/bitcoin-core-{CORE}/bitcoin-{CORE}-{suffix}', digest)
    install_tools(file, TOOLS)
    print(f'Test node installed to {TOOLS / ("bitcoin-"+CORE) / "bin"}')


def sqlite_sources(dest):
    file = fetch('https://www.sqlite.org/2026/sqlite-amalgamation-3550000.zip',
                 'c3408626159420e3096ff78825648787eb92e3e1250ecbae1ea096cfeb1fd782')
    unpack(file, dest)
    return dest/'sqlite-amalgamation-3550000'


def install_sqlite():
    # Use one SQLite version for WAL and JSON behavior on all three OSes.
    source = sqlite_sources(TOOLS)
    include, lib = ROOT/'vendor/include', ROOT/'vendor/lib'
    for folder in [include,lib]:
        folder.mkdir(parents=True,exist_ok=True)
    obj = source/'sqlite3.o'
    cc = os.environ.get('BLOOD_CC', 'clang')
    flags = ['-mmacosx-version-min=15.0'] if platform.system()=='Darwin' else []
    subprocess.run([cc,*flags,'-Os','-fPIC','-DSQLITE_OMIT_LOAD_EXTENSION',
                    '-c',source/'sqlite3.c','-o',obj],check=True)
    shutil.copyfile(source/'sqlite3.h',include/'sqlite3.h')
    subprocess.run(['ar','rcs',source/'libpp_sqlite.a',obj],check=True)
    (source/'libpp_sqlite.a').replace(lib/'libpp_sqlite.a')


def install_win_deps(target):
    sdk = {
        'macos-arm64': ('macos-universal','b4351e7d29b9b0a706802a29e9006b0c617e06608d8d781d521d463c783bf46c'),
        'linux-x86_64': ('ubuntu-22.04-x86_64','7f4e94c4c3a22644d55d161c15c3c0cb4aae2373a83af87e460bb8c0af7058be'),
        'linux-arm64': ('ubuntu-22.04-aarch64','8285046ceb5fb848bcdb8db2bdaef075725453b128ab339f8d4498140dd62eb5'),
    }
    suffix, digest = sdk[target]
    dest = TOOLS / 'win'
    llvm = fetch(f'https://github.com/mstorsjo/llvm-mingw/releases/download/20261215/llvm-mingw-20261215-ucrt-{suffix}.tar.xz', digest, dest)
    if not (dest / 'sdk/bin/x86_64-w64-mingw32-clang').exists():
        unpack(llvm, dest)
        (dest / llvm.name.removesuffix('.tar.xz')).rename(dest / 'sdk')
    for url, sha in [
        ('https://curl.se/download/curl-8.24.0.tar.xz','fc2186817a3966cc99567da5d7284bcd5ed0538d654a634f666ebeeeebe4b174'),
        ('https://github.com/openssl/openssl/releases/download/openssl-3.5.10/openssl-3.5.10.tar.gz','809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03'),
    ]:
        file = fetch(url, sha, TOOLS if 'openssl' in url else dest)
        unpack(file, dest)
    sqlite_sources(dest)
    install_zmq()


def install_zmq():
    file = fetch('https://github.com/zeromq/libzmq/releases/download/v4.3.5/zeromq-4.3.5.tar.gz',
                 '6653ef5910f17954861fe72332e68b03ca6e4d9c7160eb3a8de5a5a913bfab43')
    unpack(file, TOOLS)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packages', choices=['blood','core','zmq','windows','sqlite'], nargs='+')
    for package in parser.parse_args().packages:
        if package == 'blood':
            install_blood(host())
        elif package == 'core':
            install_core(host())
        elif package == 'zmq':
            install_zmq()
        elif package == 'sqlite':
            install_sqlite()
        else:
            install_win_deps(host())
