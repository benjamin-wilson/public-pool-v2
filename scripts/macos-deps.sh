#!/bin/sh
# Build the same OpenSSL on Apple Silicon regardless of the local Homebrew target.
set -eu
cd "$(dirname "$0")/.."
version=3.5.10
digest=809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03
mkdir -p .tools vendor/lib vendor/include
root="$PWD"
cd .tools
file="openssl-$version.tar.gz"
test -f "$file" || curl -fsSL --retry 3 -o "$file" "https://github.com/openssl/openssl/releases/download/openssl-$version/$file"
echo "$digest  $file" | shasum -a 256 -c -
tar xzf "$file"
cd "openssl-$version"
export MACOSX_DEPLOYMENT_TARGET=15.0
./Configure darwin64-arm64-cc no-shared no-tests no-module no-legacy --prefix=/usr/local
make -j "${JOBS:-6}" build_libs
cp -f libssl.a libcrypto.a "$root/vendor/lib"
cp -Rf include/openssl "$root/vendor/include/"
cp LICENSE.txt "$root/vendor/openssl-LICENSE.txt"
cd "$root"
python3 scripts/bootstrap.py zmq
cmake -S .tools/zeromq-4.3.5 -B .tools/zeromq-4.3.5/build -DCMAKE_BUILD_TYPE=Release \
    "-DCMAKE_CXX_FLAGS=\"-ffile-prefix-map=$root=.\"" \
    -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DWITH_LIBSODIUM=OFF -DBUILD_STATIC=OFF \
    -DBUILD_TESTS=OFF -DWITH_DOCS=OFF -DZMQ_BUILD_TESTS=OFF -DCMAKE_OSX_DEPLOYMENT_TARGET=15.0
cmake --build .tools/zeromq-4.3.5/build --target libzmq --parallel "${JOBS:-6}"
mkdir -p build
cp .tools/zeromq-4.3.5/build/lib/libzmq.5.dylib "build/libzmq.5.dylib.$$"
mv -f "build/libzmq.5.dylib.$$" build/libzmq.5.dylib
