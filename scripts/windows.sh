#!/bin/sh
# Cross-compile the Windows x64 native executable on Linux or Apple Silicon.
# Blood supplies the Windows runtime and PE manifest in its target-specific IR.
set -eu
cd "$(dirname "$0")/.."
root="$PWD"
jobs=${JOBS:-4}
win="$root/.tools/win"
export PATH="$root/.tools/bin:$win/sdk/bin:$PATH"
export BLOOD_CPU=generic
# Never let pkg-config select native Linux or macOS libraries for the PE build.
export PKG_CONFIG_PATH="" PKG_CONFIG_LIBDIR="$win/sdk/x86_64-w64-mingw32/lib/pkgconfig"
mkdir -p build
python3 scripts/embed.py
python3 scripts/bootstrap.py windows
blood --frozen build --release --target windows-x64 --emit ir -o build/windows-ir
(
    cd build/windows-ir
    mkdir -p objs
    rm -f objs/*.ll.o
    sed -n 's/^\([0-9][0-9][0-9][0-9]-[^ ]*\.ll\) [0-9].*/\1/p' MANIFEST.txt |
        xargs -P "$jobs" -I {} sh -c 'exec x86_64-w64-mingw32-clang -Wno-override-module -ffp-contract=off -O3 -march=x86-64 -c "$1" -o "objs/$1.o"' _ {}
)
cd "$win"
if ! test -f openssl-3.5.10/libssl.a || ! test -f openssl-3.5.10/libcrypto.a; then
    (cd openssl-3.5.10 && perl Configure mingw64 --cross-compile-prefix=x86_64-w64-mingw32- \
        no-shared no-tests no-module no-legacy --prefix=C:/OpenSSL && make -j "$jobs" build_libs)
fi
configure_windows() {
    cmake -G Ninja -DCMAKE_SYSTEM_NAME=Windows -DCMAKE_SYSTEM_VERSION=10.0 \
        "-DCMAKE_C_FLAGS=\"-ffile-prefix-map=$root=.\"" \
        -DCMAKE_C_COMPILER=x86_64-w64-mingw32-clang -DCMAKE_CXX_COMPILER=x86_64-w64-mingw32-clang++ \
        -DCMAKE_RC_COMPILER=x86_64-w64-mingw32-windres -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_FIND_ROOT_PATH="$win/sdk/x86_64-w64-mingw32" \
        -DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY -DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY "$@"
}
configure_windows -B curl-build -S curl-8.24.0 -DBUILD_SHARED_LIBS=OFF -DBUILD_STATIC_LIBS=ON \
    -DBUILD_CURL_EXE=OFF -DBUILD_TESTING=OFF -DBUILD_EXAMPLES=OFF -DBUILD_LIBCURL_DOCS=OFF \
    -DBUILD_MISC_DOCS=OFF -DENABLE_CURL_MANUAL=OFF -DHTTP_ONLY=ON -DCURL_USE_SCHANNEL=ON \
    -DCURL_USE_OPENSSL=OFF -DCURL_USE_LIBPSL=OFF -DCURL_ZLIB=OFF -DCURL_BROTLI=OFF \
    -DCURL_ZSTD=OFF -DUSE_NGHTTP2=OFF -DUSE_LIBIDN2=OFF
cmake --build curl-build --parallel "$jobs" --target libcurl_static
configure_windows -B zmq -S ../zeromq-4.3.5 -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
    -U 'LIBBSD_*' -DWITH_LIBBSD=OFF \
    -DCMAKE_SHARED_LINKER_FLAGS=-static -DWITH_LIBSODIUM=OFF -DBUILD_STATIC=OFF \
    -DBUILD_TESTS=OFF -DWITH_DOCS=OFF -DZMQ_BUILD_TESTS=OFF -DZMQ_WIN32_WINNT=0x0A00 \
    -DZMQ_HAVE_IPC=OFF "-DCMAKE_CXX_FLAGS=-include new \"-ffile-prefix-map=$root=.\""
cmake --build zmq --parallel "$jobs" --target libzmq
cp zmq/bin/libzmq.dll "$root/build/libzmq.dll"
x86_64-w64-mingw32-clang -O2 -DSQLITE_OMIT_LOAD_EXTENSION -c sqlite-amalgamation-3550000/sqlite3.c -o sqlite3.o
x86_64-w64-mingw32-clang -O2 -DCURL_STATICLIB -Iopenssl-3.5.10/include -Icurl-8.24.0/include \
    -Isqlite-amalgamation-3550000 -c "$root/native/bridge.c" -o bridge.o
x86_64-w64-mingw32-clang -Wl,--stack,8388608 -Wl,--gc-sections -o "$root/build/public-pool.exe" \
    "$root"/build/windows-ir/objs/*.o bridge.o sqlite3.o "$root/build/windows-ir/blood0.res" \
    curl-build/lib/libcurl.a openssl-3.5.10/libssl.a openssl-3.5.10/libcrypto.a \
    -lsynchronization -lbcrypt -lws2_32 -lwldap32 -lcrypt32 -lsecur32 -liphlpapi -ladvapi32 -luser32 -lgdi32
llvm-strip "$root/build/public-pool.exe" "$root/build/libzmq.dll"
