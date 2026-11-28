#!/usr/bin/env bash
set -euo pipefail
source=$(realpath -e -- "${1:?Expected an upstream source checkout}")
tools=${2:?Expected the host tools directory}
paths=${3:?Expected the host path directory}
mkdir -p -- "$tools" "$paths"

libhost=$source/build/make/tools/libhost
cc -O2 -D_FILE_OFFSET_BITS=64 -I "$libhost/include" \
    "$source/build/make/tools/acp/acp.c" "$libhost/CopyFile.c" -o "$tools/acp"
make --directory "$source/external/one-true-awk" --jobs=1 a.out
install -m 0755 -- "$source/external/one-true-awk/a.out" "$tools/one-true-awk"

for name in bison flex m4 xz; do
    ln -s -- "/usr/bin/$name" "$tools/$name"
done
ln -s -- /usr/bin/python3 "$tools/py3-cmd"
cat > "$tools/ziptool" <<'ZIPTOOL'
#!/bin/sh
set -eu
[ "${1:-}" = zipinfo ]
shift
exec /usr/bin/zipinfo "$@"
ZIPTOOL
chmod 0755 -- "$tools/ziptool"

for name in awk basename bc bzcat bzip2 cat chmod cmp comm cp cut date dd dirname du \
    echo egrep env file find getconf getopt grep gzip head hostname id install ln ls md5sum \
    mkdir mktemp mv nl od paste patch pgrep pkill printf ps pwd python3 readlink realpath \
    rm rmdir sed seq setsid sha1sum sha256sum sha512sum sleep sort stat tail tar tee test \
    timeout touch tr true truncate uname uniq wc which whoami xargs xxd xz xzcat zipinfo; do
    ln -s -- "/usr/bin/$name" "$paths/$name"
done
ln -s -- /usr/bin/python3 "$paths/python"
for name in dos2unix unix2dos; do
    ln -s -- ../../linux-x86/bin/toybox "$paths/$name"
done
