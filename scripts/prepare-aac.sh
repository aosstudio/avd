#!/usr/bin/env bash
set -euo pipefail
umask 077
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
source=$(realpath -e -- "${1:?Expected the prepared LineageOS source tree}")
destination=$(realpath -m -- "${2:?Expected the destination for the FDK-free source tree}")
[[ $destination == "$root"/out/* && $destination != "$source" && $destination != "$source/"* ]]
test -f "$source/Android.bp"
test ! -e "$destination" && test ! -L "$destination"
mkdir -p -- "$(dirname -- "$destination")"
case $(findmnt -n -o FSTYPE -T "$(dirname -- "$destination")") in
    tmpfs|ramfs) printf 'Use disk-backed storage for the source tree.\n' >&2; exit 1 ;;
esac

stage=$(mktemp -d -- "$(dirname -- "$destination")/.aac-source.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
read -r url digest commit < <(jq -er '.libxaac | [.url,.sha256,.commit] | @tsv' "$root/locks/inputs.json")
grep -Fq "revision=\"$commit\"" "$root/locks/lineage-24.0.xml"
archive=${AVD_LIBXAAC_ARCHIVE:-$stage/libxaac.tar.gz}
if [[ -z ${AVD_LIBXAAC_ARCHIVE:-} ]]; then
    curl --disable --fail --location --retry 4 --proto '=https' --proto-redir '=https' "$url" --output "$archive"
fi
printf '%s  %s\n' "$digest" "$archive" | sha256sum --check --status

mkdir -- "$stage/source"
rsync --archive --link-dest="$source" --exclude=/external/aac/ --exclude=/external/libxaac/ \
    "$source/" "$stage/source/"
mkdir -- "$stage/source/external/libxaac"
tar -xzf "$archive" -C "$stage/source/external/libxaac"
test -s "$stage/source/external/libxaac/LICENSE"
test -s "$stage/source/external/libxaac/NOTICE"
patch --batch --forward --fuzz=0 --no-backup-if-mismatch -d "$stage/source" -p1 \
    <"$root/patches/fdk-aac-replacement.patch" >&2
test ! -e "$stage/source/external/aac"
mv -T -- "$stage/source" "$destination"
printf '%s\n' "$destination"
