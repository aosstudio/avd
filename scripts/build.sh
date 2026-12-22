#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
mode=${1:?Expected preflight, build, graph, minidebug, or stage}
[[ $mode == preflight || $mode == build || $mode == graph || $mode == minidebug || $mode == stage ]]
root=$PWD
abi=${AVD_ABI:-x86_64}
if [[ $(uname -m) != x86_64 ]]; then
    printf 'Both AVD guest ABIs build on a Linux x86_64 host.\n' >&2
    exit 1
fi
out=${AVD_BUILD_OUTPUT:-$root/out}
work=${AVD_WORK_DIR:-$out/work/$abi}
inputs=$root/out/inputs/$abi/x86_64
source=$(realpath -e -- "${AVD_SOURCE:?Set AVD_SOURCE to the audited, prepared LineageOS tree}")
runtime=$(realpath -e -- "${AVD_BUILDER_ROOT:?Set AVD_BUILDER_ROOT to the prepared Linux builder root}")
host_tools=$(realpath -e -- "${AVD_HOST_TOOLS:?Set AVD_HOST_TOOLS to the supplemental AOSP host tools}")
host_path=$(realpath -e -- "${AVD_HOST_PATH:?Set AVD_HOST_PATH to the AOSP host PATH directory}")
go=$(realpath -e -- "${AVD_GO:?Set AVD_GO to the Go toolchain directory}")
history=$(realpath -e -- "${AVD_SDK_HISTORY:?Set AVD_SDK_HISTORY to the source-built framework API history}")
lock=$root/locks/inputs.json
lineage_version=$(jq -er .lineage.version "$lock")
manifest=$root/locks/lineage-24.0.xml
build=/mnt/work/soong-avd-probe
read -r lunch device kernel_path android_arch webview_sha < <(jq -er --arg abi "$abi" '
    .targets[$abi] | [.lunch,.device,.kernel,.android_arch,.webview.apk_sha256] | @tsv
' "$lock")
IFS=- read -r product target_release variant <<< "$lunch"
ninja=/mnt/source/prebuilts/build-tools/linux-x86/bin/ninja
jdk=/mnt/source/prebuilts/jdk/jdk21/linux-x86
artifact=$build/target/product/$device/sdk-repo-linux-system-images.zip
archive=$out/local/aosstudio-lineageos-$lineage_version-api-37-$abi.zip
kernel=$inputs/guest-kernel/prebuilts/qemu-kernel/$kernel_path
kernel_mount=/mnt/source/prebuilts/qemu-kernel/${kernel_path%/*}
installed_kernel=$build/target/product/$device/kernel-ranchu
product_file_list=$build/target/product/$device/obj/PACKAGING/product_intermediates/file_list.txt

mkdir -p "$work"/{tmp,home,go-cache,tools,soong-avd-probe} "$out/local"
for path in "$work" "$source"; do
    case $(findmnt -n -o FSTYPE -T "$path") in
        tmpfs|ramfs) printf 'Use disk-backed storage for %s.\n' "$path" >&2; exit 1 ;;
    esac
done
printf '%s  %s\n' "$(jq -er .lineage.manifest_sha256 "$lock")" "$manifest" | sha256sum --check --status
printf '%s  %s\n' "$webview_sha" "$inputs/webview/SystemWebView64.apk" | sha256sum --check --status
test -f "$source/Android.bp"
if [[ -e $source/external/aac || -L $source/external/aac ]]; then
    printf 'Prepare a source tree without external/aac using scripts/prepare-aac.sh.\n' >&2
    exit 1
fi

cp -a -- "$host_tools"/. "$work/tools/"
for tool in ckati ninja toybox; do
    cp -p -- "$inputs/aosp-host-tools/bin/$tool" "$work/tools/$tool"
done
cutoff=$(jq -er .lineage.source_date "$lock")
epoch=$(date -u -d "$cutoff 23:59:59 UTC" +%s)
commit=$(jq -er .lineage.commit "$lock")
sed '/<project path="external\/aac" /d' "$manifest" >"$work/avd-public-baseline-manifest.xml.new"
if ! cmp -s -- "$work/avd-public-baseline-manifest.xml.new" "$work/avd-public-baseline-manifest.xml"; then
    mv -- "$work/avd-public-baseline-manifest.xml.new" "$work/avd-public-baseline-manifest.xml"
else
    rm -- "$work/avd-public-baseline-manifest.xml.new"
fi
"${PYTHON:-python3}" - "$inputs/webview/NOTICE" "$work/webview-notice.html" <<'PY'
import html
from pathlib import Path
import sys

notice, output = map(Path, sys.argv[1:])
document = f'<!doctype html>\n<meta charset="utf-8"><pre>{html.escape(notice.read_text(encoding="utf-8"))}</pre>\n'
if not output.exists() or output.read_text(encoding="utf-8") != document:
    output.write_text(document, encoding="utf-8")
PY

history_files=$(PYTHONPATH="$root/build-common/python:$root/scripts" "${PYTHON:-python3}" - "$history" "$work" <<'PY'
from pathlib import Path
import sys
from source_inputs import sdk_history_mounts, sdk_resource_jars

history, work = map(Path, sys.argv[1:])
resource_jars = sdk_resource_jars(history, work / "sdk-resource-jars")
for destination, source in sdk_history_mounts().items():
    print(resource_jars.get(source, history / source), destination, sep="\t")
PY
)
history_mounts=()
while IFS=$'\t' read -r input destination; do
    history_mounts+=(--ro-bind "$input" "/mnt/source/$destination")
done <<< "$history_files"

sandbox=(bwrap --unshare-all --die-with-parent --new-session --clearenv
    --ro-bind "$runtime" / --proc /proc --dev /dev --tmpfs /mnt
    --ro-bind "$source" /mnt/source --bind "$work" /mnt/work
    --bind "$out/local" /mnt/artifacts --bind "$work/tmp" /tmp
    --ro-bind "$work/tools" /mnt/source/prebuilts/build-tools/linux-x86/bin
    --ro-bind "$host_path" /mnt/source/prebuilts/build-tools/path/linux-x86
    --ro-bind "$go" /mnt/source/prebuilts/go/linux-x86
    --ro-bind "$inputs/jdk" "$jdk"
    --ro-bind "$history" /mnt/source/build/source-avd-sdk-history
    "${history_mounts[@]}"
    --ro-bind "$inputs/aosp-host-tools-java/framework/metalava.jar" /mnt/source/tools/metalava/metalava/aosstudio-metalava.jar
    --ro-bind "${kernel%/*}" "$kernel_mount"
    --ro-bind "$inputs/webview/SystemWebView64.apk" "/mnt/source/external/chromium-webview/prebuilt/$android_arch/webview.apk"
    --ro-bind "$work/webview-notice.html" /mnt/source/external/chromium-webview/NOTICE.html
    --setenv HOME /mnt/work/home --setenv TMPDIR /tmp --setenv OUT_DIR "$build" --setenv GOCACHE /mnt/work/go-cache
    --setenv SOURCE_DATE_EPOCH "$epoch" --setenv BUILD_DATETIME "$epoch" --setenv BUILD_NUMBER "aosstudio.${commit:0:12}"
    --setenv BUILD_USERNAME aosstudio --setenv BUILD_HOSTNAME aosstudio --setenv LINEAGE_BUILD_DATE "${cutoff//-/}"
    --setenv LINEAGE_BUILD_MANIFEST_XML_INPUT /mnt/work/avd-public-baseline-manifest.xml
    --setenv ALLOW_MISSING_DEPENDENCIES true --setenv FORCE_BUILD_LLVM_COMPONENTS true
    --setenv SOONG_NINJA ninja --setenv SOONG_PARTIAL_COMPILE false --setenv NINJA_STATUS '[%f/%t] '
    --setenv USE_DEX2OAT_DEBUG false --setenv USE_FIXED_TIMESTAMP_IMG_FILES true
    --setenv PATH "$jdk/bin:/usr/bin:/bin" --setenv LC_ALL C.UTF-8 --setenv TZ UTC
    --setenv JAVA_HOME "$jdk" --setenv OVERRIDE_ANDROID_JAVA_HOME prebuilts/jdk/jdk21/linux-x86
    --setenv GOPROXY off --setenv GOSUMDB off --setenv GOTOOLCHAIN local
    --setenv TARGET_PRODUCT "$product" --setenv TARGET_RELEASE "$target_release" --setenv TARGET_BUILD_VARIANT "$variant"
    --setenv LINEAGE_BUILD "${product#lineage_}"
    --chdir /mnt/source)

ninja_command=("${sandbox[@]}"
    --setenv PATH "$jdk/bin:/mnt/source/prebuilts/build-tools/path/linux-x86:/usr/bin:/bin"
    "$ninja")
stage_product_apps() {
    "$@" "$product_file_list"
    "${PYTHON:-python3}" scripts/product_apps.py stage "$work/soong-avd-probe/target/product/$device"
}
if [[ $mode == stage ]]; then
    [[ $# == 2 && -f $work/stage.ninja ]]
    stage_run=("${ninja_command[@]}" -f /mnt/work/stage.ninja -d nothreads -d keepdepfile -j"${BUILD_JOBS:-8}")
    if [[ $2 == partition-product ]]; then
        stage_product_apps "${stage_run[@]}"
    fi
    exec "${stage_run[@]}" aosstudio_stage
fi
run=("${ninja_command[@]}" -f "$build/combined-$product.ninja" -d nothreads -d keepdepfile)
if [[ $mode == graph && $# -gt 1 ]]; then
    shift
    "${run[@]}" -t commands "$@" | awk '/&& false[[:space:]]*$/ { print substr($0, 1, 350) > "/dev/stderr"; blocked = 1 }
        END { exit blocked }'
    exec "${run[@]}" -t graph emu_img_zip "$@"
fi
if [[ -n ${AVD_HOST_FRAMEWORK:-} ]]; then
    mkdir -p "$work/soong-avd-probe/host/linux-x86/framework"
    cp -p -- "$AVD_HOST_FRAMEWORK"/{jarjar,turbine}.jar "$work/soong-avd-probe/host/linux-x86/framework/"
fi
if [[ $mode != minidebug ]]; then
    "${sandbox[@]}" /bin/bash build/soong/soong_ui.bash --make-mode --skip-ninja -j"${BUILD_JOBS:-8}" emu_img_zip >&2
fi
if [[ $mode == build ]] &&
    ! "${sandbox[@]}" /usr/bin/cmp -s "$kernel_mount/${kernel_path##*/}" "$installed_kernel"; then
    "${sandbox[@]}" /bin/rm -f -- "$installed_kernel"
fi
if [[ $mode != minidebug ]]; then
    "${run[@]}" -t commands emu_img_zip | awk -v arch="$android_arch" '/&& false[[:space:]]*$/ { if (blocked++ < 8) print substr($0, 1, 350) }
     index($0, "external/chromium-webview/prebuilt/" arch "/webview.apk") { webview++ }
     /external\/aac\/|libFraunhofer(AAC|XHEAACEnc)|libaac_ffi/ { fdk++ }
     /\/bin\/dex2oatd([[:space:]]|$)|\/apex\/com\.android\.art\.(debug|testing)\/(bin|lib64)\// {
         if (debug_art++ < 4) print "Debug ART target: " substr($0, 1, 350)
     }
     /\/bin\/r8[[:space:]]/ && /\/SystemUI\/android_common\// { systemui_r8++ }
     index($0, "/priv-app/SystemUI/oat/" arch "/SystemUI.odex") { systemui_preopt++ }
     END { printf "AVD graph: %d commands, %d blocked, %d WebView, %d FDK AAC references\n", NR, blocked, webview, fdk
           printf "Release checks: %d debug ART, %d SystemUI R8, %d SystemUI preopt commands\n", debug_art, systemui_r8, systemui_preopt
           exit !NR || blocked || !webview || fdk || debug_art || !systemui_r8 || !systemui_preopt }' | tee "$out/graph.log" >&2
fi
intermediate="$build/soong/.intermediates"
minidebug="$intermediate/art/tools/create_minidebuginfo/create_minidebuginfo/linux_glibc_x86_64/create_minidebuginfo"
libcxx="$intermediate/prebuilts/clang/host/linux-x86/libc++/linux_glibc_x86_64_shared/libc++.so"
if [[ $mode == graph ]]; then
    # A dry run needs to resolve the tool path. The support step builds it.
    [[ -e $work/tools/create_minidebuginfo ]] || touch -- "$work/tools/create_minidebuginfo"
    "${run[@]}" -n emu_img_zip >/dev/null
    "${run[@]}" -t graph "$minidebug" "$libcxx" > "$work/minidebug.dot"
    exec "${run[@]}" -t graph emu_img_zip
fi
if [[ ! -x $work/tools/create_minidebuginfo ]]; then
    # Ninja lists the MiniDebugInfo tool even for strip rules that never invoke it.
    # The empty dependency can be read, but cannot serve as an executable.
    touch -- "$work/tools/create_minidebuginfo"
    "${run[@]}" -j"${BUILD_JOBS:-8}" "$minidebug" "$libcxx" >&2
    mkdir -p "$work/tools/art-host"
    "${sandbox[@]}" /bin/cp -- "$minidebug" "$libcxx" /mnt/work/tools/art-host/
    cat > "$work/tools/create_minidebuginfo" <<'MINIDEBUG'
#!/bin/sh
set -eu
tool_dir=${0%/*}/art-host
export LD_LIBRARY_PATH="$tool_dir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$tool_dir/create_minidebuginfo" "$@"
MINIDEBUG
    chmod 0755 -- "$work/tools/create_minidebuginfo"
fi
[[ $mode != minidebug ]] || exit 0
if [[ $mode == preflight ]]; then
    "${run[@]}" -n emu_img_zip >"$out/preflight.log"
    tail -n 1 "$out/preflight.log"
    exit
fi

stage_product_apps "${run[@]}" -j"${BUILD_JOBS:-8}"
"${PYTHON:-python3}" scripts/measure.py --stage image-build --disk "$out" --min-free-gib 100 \
    --report "$out/build-disk.jsonl" -- "${run[@]}" -j"${BUILD_JOBS:-8}" emu_img_zip >"$out/build.log" 2>&1
"${sandbox[@]}" /bin/cp -- "$artifact" "/mnt/artifacts/${archive##*/}.new"
unzip -p "$archive.new" "$abi/kernel-ranchu" | cmp - "$kernel"
mv -T -- "$archive.new" "$archive"
printf '%s\n' "$archive"
