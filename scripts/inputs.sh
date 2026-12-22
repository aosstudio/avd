#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
mkdir -p out/{archives,inputs,tmp}
case $(findmnt -n -o FSTYPE -T out) in
    tmpfs|ramfs) printf 'Use disk-backed storage for AVD inputs.\n' >&2; exit 1 ;;
esac
offline=${2:-}
[[ -z $offline || $offline == --offline ]]
abi=${AVD_ABI:-x86_64}
host=$(uname -m)
jq -e --arg abi "$abi" '.targets[$abi] != null' locks/inputs.json >/dev/null
inputs="out/inputs/$abi/$host"
mkdir -p -- "$inputs"

stage=$(mktemp -d "$PWD/out/tmp/intake.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
check_sha() {
    printf '%s  %s\n' "$1" "$2" | sha256sum --check --status
}

components=(jdk guest-kernel)
case ${1:-all} in
    all) components+=(aosp-host-tools aosp-host-tools-java build-tools platform-tools cmdline-tools) ;;
    plan) components+=(aosp-host-tools aosp-host-tools-java build-tools cmdline-tools go sdk-platform kotlin-compiler) ;;
    build) components+=(aosp-host-tools aosp-host-tools-java build-tools cmdline-tools go kotlin-compiler) ;;
    verify) components+=(platform-tools cmdline-tools sdk-platform build-tools kotlin-compiler sdk-examples) ;;
    *) exit 2 ;;
esac
for component in "${components[@]}"; do
    read -r name digest url < <(jq -er --arg abi "$abi" --arg host "$host" --arg component "$component" '
        if $component == "guest-kernel" then .targets[$abi][$component]
        elif $host == "aarch64" then .arm64_verify_releases[$component] // .releases[$component]
        else .releases[$component] end | [.name,.sha256,.url] | @tsv
    ' locks/inputs.json)
    archive="out/archives/$name"
    if [[ ! -f $archive ]] || ! check_sha "$digest" "$archive"; then
        if [[ $offline == --offline ]]; then
            printf 'Missing or invalid cached input %s\n' "$archive" >&2
            exit 1
        elif [[ -n ${AVD_RELEASE_CACHE:-} ]]; then
            cp -- "$AVD_RELEASE_CACHE/$component/$name" "$stage/$name"
        else
            curl --disable --fail --location --retry 4 --proto '=https' --proto-redir '=https' "$url" --output "$stage/$name"
        fi
        check_sha "$digest" "$stage/$name"
        mv -- "$stage/$name" "$archive"
    fi
    destination="out/inputs/$component-$digest"
    if [[ ! -d $destination ]]; then
        mkdir -- "$stage/$component"
        case $archive in
            *.zip) unzip -q "$archive" -d "$stage/$component" ;;
            *.tar.gz)
                strip=1
                if [[ $component == guest-kernel ]]; then strip=0; fi
                tar -xzf "$archive" -C "$stage/$component" --strip-components="$strip"
                ;;
        esac
        if [[ $component == guest-kernel ]]; then
            # Release files use epoch timestamps. A different build tree may be newer.
            find "$stage/$component/prebuilts/qemu-kernel" -type f -exec touch -- {} +
        fi
        if [[ $component == go ]]; then
            # Blueprint's microfactory reads the standard packages directly under GOROOT.
            GOROOT="$stage/go" GOCACHE="$stage/go-cache" GOPROXY=off GOSUMDB=off \
                GOTOOLCHAIN=local GOENV=off GODEBUG=installgoroot=all CGO_ENABLED=0 \
                "$stage/go/bin/go" install -p "${BUILD_JOBS:-4}" std
            test -s "$stage/go/pkg/linux_amd64/fmt.a"
        fi
        mv -T -- "$stage/$component" "$destination"
    fi
    ln -sfn -- "../../${destination##*/}" "$inputs/$component"
done

read -r name archive_sha apk_sha url < <(jq -er --arg abi "$abi" '.targets[$abi].webview | [.name,.archive_sha256,.apk_sha256,.url] | @tsv' locks/inputs.json)
webview_archive=${AVD_WEBVIEW_ARCHIVE:-}
if [[ -n $webview_archive ]]; then
    check_sha "$archive_sha" "$webview_archive"
else
    webview_archive="out/archives/$name"
    if [[ ! -f $webview_archive ]] || ! check_sha "$archive_sha" "$webview_archive"; then
        if [[ $offline == --offline ]]; then
            printf 'Missing or invalid cached input %s\n' "$webview_archive" >&2
            exit 1
        fi
        curl --disable --fail --location --retry 4 --proto '=https' --proto-redir '=https' "$url" --output "$stage/$name"
        check_sha "$archive_sha" "$stage/$name"
        mv -- "$stage/$name" "$webview_archive"
    fi
fi
destination="out/inputs/webview-$apk_sha"
if [[ ! -d $destination ]]; then
    tar --zstd -xf "$webview_archive" -C "$stage" apks/SystemWebView64.apk apks/NOTICE apks/SystemWebView64.spdx.json
    check_sha "$apk_sha" "$stage/apks/SystemWebView64.apk"
    touch -- "$stage/apks/SystemWebView64.apk"
    mv -T -- "$stage/apks" "$destination"
fi
check_sha "$apk_sha" "$destination/SystemWebView64.apk"
ln -sfn -- "../../${destination##*/}" "$inputs/webview"
