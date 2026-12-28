#!/usr/bin/env python3
"""Run a development archive outside the source tree with a private regtest node."""
import argparse
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile


def check_contents(names, windows):
    """Reject any extra path, even if it sits under docs, deploy or licenses."""
    files = {
        'README.md', 'LICENSE.txt', 'THIRD_PARTY.md', 'deploy/init-pool.sh',
        'docs/api.md', 'docs/architecture.md', 'docs/bitcoin-core.md',
        'docs/installation.md', 'docs/operations.md', 'docs/sv2.md', 'docs/testing.md',
        'compose.yaml', 'compose.server.yaml', 'compose.sv2.yaml', 'compose.tls.yaml', 'compose.ipc.yaml',
        'licenses/blood/LICENSE', 'licenses/blood/THIRD-PARTY-NOTICES.md', 'licenses/blood/UNICODE-LICENSE.txt',
    }
    if windows:
        files.update(['public-pool.exe', 'libzmq.dll', 'licenses/curl.txt', 'licenses/LLVM.txt'])
    else:
        ext = 'dylib' if sys.platform == 'darwin' else 'so'
        files.update(['public-pool', 'libpool-tip.'+ext, 'libpool_sv2.'+ext,
                      'licenses/Bitcoin-Core.txt', 'licenses/CapnProto.txt', 'licenses/SV2.txt'])
        if sys.platform == 'darwin':
            files.add('libzmq.5.dylib')
    if windows or sys.platform == 'darwin':
        files.update(['licenses/OpenSSL.txt', 'licenses/ZeroMQ.txt'])
    top = names[0].split('/')[0]
    if not top.startswith('public-pool-') or '\\' in top:
        raise ValueError('Invalid archive root')
    expected = {top+'/'+name for name in files}
    if len(names) != len(files) or set(names) != expected:
        raise ValueError(f'Unexpected archive contents: {sorted(set(names) ^ expected)}')


def run(path):
    with tempfile.TemporaryDirectory(prefix='pp-archive-') as tmp:
        root = Path(tmp)
        windows = path.suffix == '.zip'
        if windows:
            with zipfile.ZipFile(path) as archive:
                check_contents(archive.namelist(), windows)
                assert all(item.file_size > 0 for item in archive.infolist())
                if archive.testzip() is not None:
                    raise ValueError('Corrupt ZIP archive')
                archive.extractall(root)
        else:
            with tarfile.open(path, 'r:gz') as archive:
                check_contents(archive.getnames(), windows)
                assert all(item.isfile() and item.size > 0 for item in archive.getmembers())
                archive.extractall(root, **({'filter':'data'} if hasattr(tarfile,'data_filter') else {}))
        top, = root.iterdir()
        exe = top/('public-pool.exe' if windows else 'public-pool')
        repo = Path(__file__).resolve().parents[1]
        assert (top/'LICENSE.txt').read_text() == (repo/'LICENSE.txt').read_text()
        version = subprocess.check_output([str(exe), 'version'], cwd=root, text=True).split()[1]
        assert top.name.startswith('public-pool-'+version+'-')
        for action in ['init', 'check-config']:
            subprocess.run([str(exe), action], cwd=root, check=True)
        check = Path(__file__).resolve().with_name('distribution.py')
        subprocess.run([sys.executable, str(check), '--binary', str(exe)], cwd=root, check=True)
        if not windows:
            bounds = Path(__file__).resolve().with_name('hardening.py')
            subprocess.run([sys.executable,str(bounds),'--binary',str(exe)],cwd=root,check=True)
            tls = Path(__file__).resolve().with_name('tls.py')
            subprocess.run([sys.executable,str(tls),'--binary',str(exe)],cwd=root,check=True)
            ipc_test = Path(__file__).resolve().with_name('ipc.py')
            subprocess.run([sys.executable,str(ipc_test),'--binary',str(exe)],cwd=root,check=True)
            sv2_test = Path(__file__).resolve().with_name('sv2.py')
            subprocess.run([sys.executable,str(sv2_test),'--binary',str(exe)],cwd=root,check=True)
        print('PASS', path.name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    run(parser.parse_args().archive.resolve())
