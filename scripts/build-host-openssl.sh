#!/usr/bin/env bash
set -euo pipefail
umask 077
archive=$(realpath -e -- "${1:?Expected the verified OpenSSL source archive}")
source_root=$(realpath -e -- "${2:?Expected the prepared LineageOS source directory}")
destination=$(realpath -m -- "${3:?Expected a new OpenSSL output directory}")
clang=$source_root/prebuilts/clang/host/linux-x86/clang-r596125/bin
gcc=$source_root/prebuilts/gcc/linux-x86/host/x86_64-linux-glibc2.17-4.8
flags="--target=x86_64-linux-gnu --sysroot=$gcc/sysroot --gcc-toolchain=$gcc"
mkdir -p -- "$(dirname -- "$destination")"
work=$(mktemp -d "$(dirname -- "$destination")/openssl-build.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
export TMPDIR=$work/tmp
mkdir -- "$TMPDIR"
tar --extract --gzip --no-same-owner --no-same-permissions --file "$archive" --directory "$work"
cd -- "$work/openssl-3.5.9"

CC=$clang/clang AR=$clang/llvm-ar RANLIB=$clang/llvm-ranlib CFLAGS="$flags -fPIC" \
    LDFLAGS="$flags -fuse-ld=lld -B$gcc/lib/gcc/x86_64-linux/4.8.3 -L$gcc/lib/gcc/x86_64-linux/4.8.3 -L$gcc/x86_64-linux/lib64" \
    perl ./Configure linux-x86_64 no-shared no-tests no-apps --prefix=/usr
make --jobs="${BUILD_JOBS:-4}" build_libs
mkdir -- "$destination"
mkdir -p -- "$destination/include/openssl"
install -m 0644 -- include/openssl/*.h "$destination/include/openssl/"
install -m 0644 -- libssl.a libcrypto.a LICENSE.txt "$destination/"
