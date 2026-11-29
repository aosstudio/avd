#!/usr/bin/env bash
set -euo pipefail
source=$(realpath -e -- "${1:?Expected an upstream source checkout}")
tools=${2:?Expected the host tools directory}
paths=${3:?Expected the host path directory}
root=$(realpath -e -- "$(dirname -- "${BASH_SOURCE[0]}")/..")
mkdir -p -- "$tools" "$paths"

libhost=$source/build/make/tools/libhost
cc -O2 -D_FILE_OFFSET_BITS=64 -I "$libhost/include" \
    "$source/build/make/tools/acp/acp.c" "$libhost/CopyFile.c" -o "$tools/acp"
work=$(mktemp -d "$tools/awk.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp -a -- "$source/external/one-true-awk"/. "$work/"
make --directory "$work" --jobs=1 a.out
install -m 0755 -- "$work/a.out" "$tools/one-true-awk"

# The cache check extracts only the inputs for its bootstrap sample.
yasm=$source/prebuilts/misc/linux-x86/yasm
if [[ -f $yasm/yasm-1.2.0.tar.gz ]]; then
    mkdir -- "$work/yasm"
    tar -xzf "$yasm/yasm-1.2.0.tar.gz" --strip-components=1 -C "$work/yasm"
    (
        cd -- "$work/yasm"
        CFLAGS='-O2 -std=gnu17' ./configure
        make --jobs=4 yasm
    )
    install -m 0755 -- "$work/yasm/yasm" "$tools/yasm"
    ln -s -- ../../../build-tools/linux-x86/bin/yasm "$yasm/yasm"
fi

parser=$source/prebuilts/build-tools/aosstudio-parser-tools
bison_data=$source/prebuilts/build-tools/common/bison
mkdir -p -- "$parser/bin" "$parser/licenses" "$bison_data"
install -m 0644 -- "$root/configs/parser-tools.Android.bp" "$parser/Android.bp"
cp -a -- /usr/share/bison/. "$bison_data/"
install -m 0644 -- /usr/share/common-licenses/GPL-{2,3} "$parser/licenses/"
for name in bison flex m4; do
    install -m 0755 -- "/usr/bin/$name" "$parser/bin/$name"
    install -m 0644 -- "/usr/share/doc/$name/copyright" "$parser/licenses/$name"
    ln -s -- "/usr/bin/$name" "$tools/$name"
done
ln -s -- /usr/bin/xz "$tools/xz"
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
