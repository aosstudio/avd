#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
root=$PWD
abi=${AVD_ABI:-x86_64}
host=$(uname -m)
case "$abi:$host" in
    x86_64:x86_64 | arm64-v8a:aarch64) ;;
    *) printf 'Verification requires a native host for guest ABI %s (got %s).\n' "$abi" "$host" >&2; exit 1 ;;
esac
inputs=$root/out/inputs/$abi/$host
package="system-images;android-37;lineage;$abi"
lineage_version=$(jq -er .lineage.version locks/inputs.json)
archive=$(realpath -e -- "${AVD_ARCHIVE:-out/local/aosstudio-lineageos-$lineage_version-api-37-$abi.zip}")
java_apk=$(realpath -e -- "${AVD_JAVA_APK:?Set AVD_JAVA_APK to the SDK Java sample APK}")
kotlin_apk=$(realpath -e -- "${AVD_KOTLIN_APK:?Set AVD_KOTLIN_APK to the SDK Kotlin sample APK}")
python=${PYTHON:-python3}
work=$(mktemp -d "$root/out/verify.XXXXXXXX")
printf 'AVD verification logs: %s\n' "$work"
trap 'printf "AVD verification failed at line %s. See %s\n" "$LINENO" "$work" >&2' ERR
read -r kernel_path oat_arch < <(jq -er --arg abi "$abi" '
    .targets[$abi] | [.kernel, .android_arch] | @tsv
' locks/inputs.json)
kernel=$inputs/guest-kernel/prebuilts/qemu-kernel/$kernel_path
unzip -p "$archive" "$abi/kernel-ranchu" | cmp - "$kernel"
if ! unzip -p "$archive" "$abi/build.prop" | grep -Fx 'ro.build.type=user' >/dev/null; then
    printf 'AVD archive must use the user build variant.\n' >&2
    exit 1
fi
if ! unzip -p "$archive" "$abi/source.properties" | grep -Ex 'Pkg\.Revision=([3-9]|[1-9][0-9]+)' >/dev/null; then
    printf 'AVD archive must be revision 3 or later for microG.\n' >&2
    exit 1
fi

fetch=(curl --disable --fail --silent --show-error --location --retry 4 --proto '=https' --proto-redir '=https')
emulator_version=$(
    if [[ -n ${AVD_EMULATOR_RELEASE_JSON:-} ]]; then
        cat -- "$AVD_EMULATOR_RELEASE_JSON"
    else
        "${fetch[@]}" https://api.github.com/repos/aosstudio/emulator/releases/tags/latest
    fi |
        jq -er --arg host "$host" '
            [.assets[] | select(.state == "uploaded") | .name
             | capture("^aosstudio-emulator-(?<version>[0-9]+\\.[0-9]+\\.[0-9]+)-" + $host + "-linux-gnu\\.zip$")
             | .version]
            | max_by(split(".") | map(tonumber)) // error("No Linux GNU Emulator Nightly for " + $host)
        '
)
emulator_name=aosstudio-emulator-$emulator_version-$host-linux-gnu.zip
emulator_archive=$work/$emulator_name
printf 'Downloading Emulator Nightly %s\n' "$emulator_name"
"${fetch[@]}" "https://github.com/aosstudio/emulator/releases/download/latest/$emulator_name" --output "$emulator_archive"

export ANDROID_HOME=$work/sdk ANDROID_SDK_ROOT=$work/sdk ANDROID_AVD_HOME=$work/avds
export ANDROID_USER_HOME=$work/android JAVA_HOME=$inputs/jdk
export HOME=$work/home XDG_RUNTIME_DIR=$work/run TMPDIR=$work/tmp
mkdir -p "$ANDROID_HOME/cmdline-tools" "$ANDROID_AVD_HOME" "$ANDROID_USER_HOME" "$HOME" "$XDG_RUNTIME_DIR" "$TMPDIR"
cp -a -- "$inputs/cmdline-tools/cmdline-tools" "$ANDROID_HOME/cmdline-tools/24.0"
ln -s -- "$inputs/platform-tools/platform-tools" "$ANDROID_HOME/platform-tools"
export PATH="$ANDROID_HOME/platform-tools:$PATH"

"$python" scripts/system_image.py "$archive" --out "$work/repo" --emulator "$emulator_archive"
ln -s -- "$archive" "$work/repo/${archive##*/}"
ln -s -- "$emulator_archive" "$work/repo/${emulator_archive##*/}"
export SDK_TEST_BASE_URL
SDK_TEST_BASE_URL=$("$python" -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).as_uri() + "/")' "$work/repo")
manager=$ANDROID_HOME/cmdline-tools/24.0/bin
offline=(bwrap --unshare-net --die-with-parent --ro-bind / / --dev /dev --proc /proc
    --bind "$work" "$work" --bind "$TMPDIR" /tmp)
"${offline[@]}" "$manager/sdkmanager" --sdk_root="$ANDROID_HOME" --install emulator "$package" >"$work/install.log" 2>&1 || { cat "$work/install.log" >&2; exit 1; }
"${offline[@]}" "$manager/sdkmanager" --sdk_root="$ANDROID_HOME" --list_installed >"$work/installed.log"
grep -Fq "$package" "$work/installed.log"
image=$ANDROID_HOME/system-images/android-37/lineage/$abi
cmp -- "$image/kernel-ranchu" "$kernel"
name=aosstudio_avd_check
printf 'no\n' | "${offline[@]}" "$manager/avdmanager" create avd --name "$name" --package "$package" --device medium_phone >"$work/create.log" 2>&1 || { cat "$work/create.log" >&2; exit 1; }
if [[ $abi == arm64-v8a ]] && ! [[ -r /dev/kvm && -w /dev/kvm ]]; then
    printf 'ARM64 image installation and AVD creation passed. Skipping runtime verification because KVM is unavailable.\n'
    exit 0
fi
# Exercise the guest with a hardware keyboard attached. The CLI profile lacks one.
config=$ANDROID_AVD_HOME/$name.avd/config.ini
sed -i -e '/^hw\.keyboard\(\.lid\)\?=/d' -e '/^hw\.lcd\.\(width\|height\|density\)=/d' "$config"
printf 'hw.keyboard=yes\nhw.keyboard.lid=no\n' >>"$config"
# Keep Medium Phone's logical dimensions while reducing software rendering work.
printf 'hw.lcd.width=720\nhw.lcd.height=1600\nhw.lcd.density=280\n' >>"$config"
printf 'Host logical CPUs available to Verify: %s\n' "$(nproc)"

adb_port=${AVD_ADB_PORT:-5039}
emu_port=${AVD_EMULATOR_PORT:-5570}
serial=emulator-$emu_port
for port in "$adb_port" "$emu_port" "$((emu_port + 1))"; do
    [[ -z $(ss -Hltn "sport = :$port") ]] || { printf 'Port in use: %s\n' "$port" >&2; exit 1; }
done
export ADB_SERVER_SOCKET=tcp:localhost:$adb_port ANDROID_ADB_SERVER_PORT=$adb_port
device=(adb -s "$serial")
adb start-server >"$work/adb.log" 2>&1
emulator_pid=
xvfb_pid=
stop_emulator() {
    if [[ -n $emulator_pid ]]; then
        kill "$emulator_pid" 2>/dev/null || true
        wait "$emulator_pid" 2>/dev/null || true
        emulator_pid=
    fi
}
cleanup() {
    stop_emulator
    if [[ -n $xvfb_pid ]]; then
        kill "$xvfb_pid" 2>/dev/null || true
        wait "$xvfb_pid" 2>/dev/null || true
    fi
    adb kill-server >/dev/null 2>&1 || true
}
trap cleanup EXIT
display_args=(-no-window)
if [[ ${AVD_VERIFY_GUI:-} == 1 ]]; then
    export DISPLAY=:$((300 + RANDOM % 700)) XAUTHORITY=$work/Xauthority QT_QPA_PLATFORM=xcb
    touch "$XAUTHORITY"
    xauth add "$DISPLAY" . "$(openssl rand -hex 16)"
    Xvfb "$DISPLAY" -screen 0 1280x2100x24 -nolisten tcp -auth "$XAUTHORITY" >"$work/xvfb.log" 2>&1 &
    xvfb_pid=$!
    for _ in {1..20}; do
        if xwininfo -root >/dev/null 2>&1; then break; fi
        sleep 0.5
    done
    kill -0 "$xvfb_pid"
    xwininfo -root >/dev/null
    display_args=()
fi
boot_seconds=360
start_emulator() {
    "$ANDROID_HOME/emulator/emulator" -avd "$name" -port "$emu_port" "${display_args[@]}" \
        -no-audio -no-snapshot -no-metrics -crash-report-mode disabled -gpu swiftshader -accel on \
        >"$work/$1" 2>&1 &
    emulator_pid=$!
}
start_emulator emulator.log

boot() {
    local previous=${1:-} deadline=$((SECONDS + boot_seconds)) boot_id
    while ((SECONDS < deadline)); do
        kill -0 "$emulator_pid" 2>/dev/null || { tail -30 "$work/emulator.log" >&2; return 1; }
        boot_id=$(timeout 5s "${device[@]}" shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r' || true)
        if [[ -n $boot_id && $boot_id != "$previous" ]] && [[ $(timeout 5s "${device[@]}" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r') == 1 ]]; then
            printf '%s\n' "$boot_id"
            return
        fi
        sleep 2
    done
    timeout 10s "${device[@]}" logcat -d >"$work/boot-timeout-logcat.log" 2>&1 || true
    printf 'Timed out waiting for LineageOS after %s seconds. See %s/emulator.log\n' "$boot_seconds" "$work" >&2
    return 1
}

adb_restart_as() {
    local operation=$1 expected_uid=$2 log=$work/adb-$1.log response
    for _ in {1..3}; do
        if response=$(timeout 30s "${device[@]}" wait-for-device "$operation" 2>&1); then
            printf '%s\n' "$response" >>"$log"
            timeout 30s "${device[@]}" wait-for-device shell id -u |
                tr -d '\r' | tee -a "$log" | grep -Fx "$expected_uid"
            return
        fi
        printf '%s\n' "$response" >>"$log"
        # adbd can close the transport while restarting immediately after boot or root.
        [[ $response == "adb: unable to connect for $operation: closed" ]] || break
        sleep 1
    done
    cat "$log" >&2
    return 1
}

first_boot=$(boot)
[[ $("${device[@]}" shell getprop ro.product.cpu.abi | tr -d '\r') == "$abi" ]]
[[ $("${device[@]}" shell getprop ro.lineage.build.version | tr -d '\r') == "$lineage_version" ]]
[[ $("${device[@]}" shell getprop ro.build.version.sdk | tr -d '\r') == 37 ]]
[[ $("${device[@]}" shell getprop ro.build.version.sdk_full | tr -d '\r') == 37.0 ]]
[[ $("${device[@]}" shell getprop ro.boot.veritymode | tr -d '\r') == enforcing ]]
[[ $("${device[@]}" shell getprop ro.build.type | tr -d '\r') == user ]]
[[ $("${device[@]}" shell getprop ro.debuggable | tr -d '\r') == 0 ]]
[[ $("${device[@]}" shell getprop ro.adb.secure | tr -d '\r') == 1 ]]
[[ $("${device[@]}" shell getprop persist.sys.dalvik.vm.lib.2 | tr -d '\r') == libart.so ]]
[[ $(timeout 30s "${device[@]}" shell id -u | tr -d '\r') == 2000 ]]
adb_restart_as root 0
timeout 30s "${device[@]}" shell getenforce | tr -d '\r' | grep -Fx Enforcing
adb_restart_as unroot 2000
printf 'Verified adb root and adb unroot on a fresh AVD.\n'
fdroid_path=/product/app/FDroid/FDroid.apk
[[ $("${device[@]}" shell pm path org.fdroid.fdroid | tr -d '\r') == "package:$fdroid_path" ]]
"${device[@]}" exec-out cat "$fdroid_path" |
    sha256sum --check <(printf '%s  -\n' "$(jq -er .apk.sha256 locks/fdroid.json)")
microg_packages=(com.google.android.gms com.android.vending)
microg_paths=(/product/priv-app/GmsCore/GmsCore.apk /product/app/MicroGCompanion/MicroGCompanion.apk)
microg_roles=(services companion)
for i in "${!microg_packages[@]}"; do
    apk_path=${microg_paths[i]}
    [[ $("${device[@]}" shell pm path "${microg_packages[i]}" | tr -d '\r') == "package:$apk_path" ]]
    "${device[@]}" exec-out cat "$apk_path" |
        sha256sum --check <(printf '%s  -\n' "$(jq -er --arg role "${microg_roles[i]}" '.[$role].sha256' locks/microg.json)")
done
"${device[@]}" shell test -s "/product/priv-app/GmsCore/lib/$oat_arch/libconscrypt_gmscore_jni.so"
"${device[@]}" shell dumpsys package com.google.android.gms >"$work/microg-permissions.log"
grep -Fq 'android.permission.CHANGE_DEVICE_IDLE_TEMP_WHITELIST: granted=true' "$work/microg-permissions.log"
"${device[@]}" shell 'test ! -e /apex/com.android.art/lib64/libartd.so &&
    test ! -e /system/apex/com.android.art.debug.apex &&
    test ! -e /system/apex/com.android.art.testing.apex'
"${device[@]}" shell test -s "/system_ext/priv-app/SystemUI/oat/$oat_arch/SystemUI.odex"
"${device[@]}" shell test -s "/system_ext/priv-app/SystemUI/oat/$oat_arch/SystemUI.vdex"
"${device[@]}" shell cat /proc/mounts >"$work/mounts.log"
grep -Eq '^[^ ]+ / ext4 ro,' "$work/mounts.log"
grep -Eq '^[^ ]+ /data ext4 rw,' "$work/mounts.log"
"${device[@]}" shell uname -r >"$work/kernel-release.log"
"${device[@]}" shell cat /proc/modules >"$work/kernel-modules.log"
"${device[@]}" shell pm list packages -a | tr -d '\r' >"$work/packages.log"
if grep -Ex 'package:(org.microg.gms|com.google.android.gsf)' "$work/packages.log"; then exit 1; fi

check_boot_defaults() {
    local boot_name=$1
    local validated_wifi='^[[:space:]]*NetworkAgentInfo\{.* nc\{\[ Transports: WIFI Capabilities: ([^&[:space:]]+&)*VALIDATED(&|[[:space:]]|\])'
    "${device[@]}" shell 'printf "Guest CPUs: "; cat /sys/devices/system/cpu/online; wm size; wm density' >"$work/$boot_name-hardware.log"
    for _ in {1..60}; do
        "${device[@]}" shell dumpsys activity activities >"$work/$boot_name-launcher.log"
        if grep -Eq 'topResumedActivity=.*com\.android\.launcher3/' "$work/$boot_name-launcher.log"; then break; fi
        sleep 2
    done
    grep -Eq 'topResumedActivity=.*com\.android\.launcher3/' "$work/$boot_name-launcher.log" || {
        printf '%s did not reach Launcher3 without interaction.\n' "$boot_name" >&2
        return 1
    }
    [[ $("${device[@]}" shell settings get global device_provisioned | tr -d '\r') == 1 ]]
    [[ $("${device[@]}" shell settings get secure user_setup_complete | tr -d '\r') == 1 ]]
    [[ $("${device[@]}" shell settings get secure show_ime_with_hard_keyboard | tr -d '\r') == 1 ]]
    "${device[@]}" shell dumpsys input >"$work/$boot_name-input.log"
    grep -Fq qwerty2 "$work/$boot_name-input.log"
    for _ in {1..45}; do
        "${device[@]}" shell cmd wifi status >"$work/$boot_name-wifi.log"
        # cmd wifi status only reports capabilities to root.
        "${device[@]}" shell dumpsys connectivity >"$work/$boot_name-connectivity.log"
        if grep -Fq 'Wifi is connected to "AndroidWifi"' "$work/$boot_name-wifi.log" &&
            grep -Eq "$validated_wifi" "$work/$boot_name-connectivity.log"; then break; fi
        sleep 2
    done
    grep -Fq 'Wifi is connected to "AndroidWifi"' "$work/$boot_name-wifi.log"
    grep -Eq "$validated_wifi" "$work/$boot_name-connectivity.log"
    "${device[@]}" shell ip -4 route show table all >"$work/$boot_name-routes.log"
    grep -Eq '^default via .* dev wlan0([[:space:]]|$)' "$work/$boot_name-routes.log"
    "${device[@]}" exec-out screencap -p >"$work/$boot_name-launcher.png"
    "${device[@]}" logcat -b events -d -s am_anr >"$work/$boot_name-anr.log"
    if grep -F ',com.android.systemui,' "$work/$boot_name-anr.log"; then
        timeout 15s "${device[@]}" logcat -b all -d >"$work/$boot_name-logcat.log" 2>&1 || true
        timeout 15s "${device[@]}" shell dumpsys dropbox --print system_app_anr \
            >"$work/$boot_name-dropbox.log" 2>&1 || true
        printf 'SystemUI reported an ANR during %s.\n' "$boot_name" >&2
        return 1
    fi
}

check_boot_defaults first-boot

if [[ -n ${AVD_AAC_PROBE:-} ]]; then
    "${device[@]}" shell ls -1 /apex/com.android.media.swcodec/lib64 >"$work/media-codecs.log"
    if grep -Eiq 'fraunhofer|libcodec2_soft_xheaacenc|libaac_ffi' "$work/media-codecs.log"; then
        printf 'An FDK AAC module remains in the media APEX.\n' >&2
        exit 1
    fi
    "${device[@]}" push "$AVD_AAC_PROBE" /data/local/tmp/aosstudio-aac.jar >/dev/null
    "${device[@]}" shell 'CLASSPATH=/data/local/tmp/aosstudio-aac.jar app_process /system/bin AacRoundTrip' \
        >"$work/aac.log" 2>&1 || { cat "$work/aac.log" >&2; exit 1; }
    grep -F 'AAC-LC MediaCodec round trip passed' "$work/aac.log"
fi

"${device[@]}" shell dumpsys webviewupdate >"$work/provider.log"
grep -Fq 'Current WebView package (name, version): (com.android.webview, 156.0.8078.93)' "$work/provider.log"
provider=$("${device[@]}" shell pm path com.android.webview | tr -d '\r' | sed -n '1s/^package://p')
[[ $provider == /product/app/webview/webview.apk ]]
"${device[@]}" exec-out cat "$provider" >"$work/webview.apk"
"$python" - "$inputs/webview/SystemWebView64.apk" "$work/webview.apk" "$abi" <<'PY'
import hashlib
import sys
from zipfile import ZipFile

with ZipFile(sys.argv[1]) as candidate, ZipFile(sys.argv[2]) as installed:
    members = set(candidate.namelist())
    if members != set(installed.namelist()):
        raise SystemExit("The image WebView does not contain the candidate payload members")
    if "classes.dex" not in members or f"lib/{sys.argv[3]}/libwebviewchromium.so" not in members:
        raise SystemExit("The WebView DEX or native library is absent")
    for name in sorted(members):
        with candidate.open(name) as source, installed.open(name) as output:
            if hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(output, "sha256").digest():
                raise SystemExit(f"The installed WebView payload differs at {name}")
    print(f"All {len(members)} WebView APK members match the CI input after product signing.")
PY
page='data:text/html,%3Cmeta%20name%3Dviewport%20content%3Dwidth%3Ddevice-width%3E%3Ch1%3EAOSStudio%20WebView%3C%2Fh1%3E%3Cinput%20aria-label%3D%22Keyboard%20input%22%3E'
"${device[@]}" shell am start -W -n org.lineageos.jelly/.MainActivity -a android.intent.action.VIEW -d "$page" >"$work/jelly.log"

check_text() {
    local label=$1 output=$2 attribute=${3:-text}
    for _ in {1..8}; do
        if "${device[@]}" shell uiautomator dump --compressed /data/local/tmp/aosstudio-avd-check.xml >"$work/ui.log" 2>&1 &&
            "${device[@]}" exec-out cat /data/local/tmp/aosstudio-avd-check.xml >"$output" &&
            grep -Fq "$attribute=\"$label\"" "$output"; then return; fi
        sleep 2
    done
    printf 'Text not visible in the guest: %s. See %s\n' "$label" "$output" >&2
    return 1
}

ui_node_center() {
    "$python" - "$1" "$2" <<'PY'
import re
import sys
from xml.etree import ElementTree

nodes = ElementTree.parse(sys.argv[1]).findall(sys.argv[2])
if len(nodes) != 1:
    raise SystemExit(f"Expected one visible node matching {sys.argv[2]} in {sys.argv[1]}")
left, top, right, bottom = map(int, re.findall(r"\d+", nodes[0].attrib["bounds"]))
print((left + right) // 2, (top + bottom) // 2)
PY
}

tap_text() {
    local label=$1 output=$2 x y
    check_text "$label" "$output"
    read -r x y < <(ui_node_center "$output" ".//node[@text='$label']")
    "${device[@]}" shell input tap "$x" "$y"
}

check_text 'AOSStudio WebView' "$work/jelly-window.xml"
if [[ ${AVD_VERIFY_GUI:-} == 1 ]]; then
    read -r x y < <(ui_node_center "$work/jelly-window.xml" ".//node[@class='android.widget.EditText']")
    "${device[@]}" shell input tap "$x" "$y"
    for _ in {1..20}; do
        "${device[@]}" shell dumpsys input_method >"$work/ime.log"
        if grep -Fq 'mInputShown=true' "$work/ime.log"; then break; fi
        sleep 1
    done
    grep -Fq 'mInputShown=true' "$work/ime.log"
    window=$(xdotool search --onlyvisible --name "Android Emulator - $name:$emu_port" | tail -1)
    xdotool windowfocus --sync "$window"
    xdotool type --clearmodifiers aosstudio
    check_text aosstudio "$work/keyboard-window.xml"
    "${device[@]}" exec-out screencap -p >"$work/keyboard.png"
    printf 'Verified the on-screen keyboard and input from the host emulator window.\n'
fi
for sample in java kotlin; do
    if [[ $sample == java ]]; then apk=$java_apk; label=Java; else apk=$kotlin_apk; label=Kotlin; fi
    "${device[@]}" install "$apk" >"$work/$sample-install.log"
    grep -Fxq Success "$work/$sample-install.log"
    "${device[@]}" shell am start -W -n "demo.${sample}app/.MainActivity" >"$work/$sample-start.log"
    check_text "Hello from $label" "$work/$sample-window.xml"
done

"${device[@]}" shell cmd statusbar expand-settings
check_text 'Edit order of Quick Settings.' "$work/quick-settings.xml" content-desc
read -r x y < <(ui_node_center "$work/quick-settings.xml" ".//node[@content-desc='Edit order of Quick Settings.']")
systemui_pid=$("${device[@]}" shell pidof com.android.systemui | tr -d '\r')
"${device[@]}" shell input tap "$x" "$y"
if ! check_text 'Edit tiles' "$work/quick-settings-editor.xml" ||
    [[ $("${device[@]}" shell pidof com.android.systemui | tr -d '\r') != "$systemui_pid" ]]; then
    timeout 15s "${device[@]}" logcat -b crash -d >"$work/quick-settings-crash.log" 2>&1 || true
    printf 'SystemUI failed to open the Quick Settings editor.\n' >&2
    exit 1
fi
"${device[@]}" shell cmd statusbar collapse
printf 'Verified the Quick Settings editor opens without restarting SystemUI.\n'

for app in "${microg_packages[@]}"; do
    "${device[@]}" shell am start -W -a android.settings.APPLICATION_DETAILS_SETTINGS \
        -d "package:$app" >"$work/$app-settings.log"
    tap_text Disable "$work/$app-disable.xml"
    tap_text 'Disable app' "$work/$app-confirm.xml"
    check_text Enable "$work/$app-disabled.xml"
done
"${device[@]}" shell input keyevent KEYCODE_HOME

"${device[@]}" logcat -d >"$work/logcat.log"
# Android saves pending PackageManager state during an orderly shutdown.
timeout 30s "${device[@]}" shell svc power reboot --no-wait >"$work/reboot.log" 2>&1
boot "$first_boot" >"$work/boot-id"
check_boot_defaults second-boot
"${device[@]}" shell pm list packages -d | tr -d '\r' >"$work/disabled-packages.log"
for app in "${microg_packages[@]}"; do
    grep -Fxq "package:$app" "$work/disabled-packages.log"
    "${device[@]}" shell am start -W -a android.settings.APPLICATION_DETAILS_SETTINGS \
        -d "package:$app" >"$work/$app-restore.log"
    tap_text Enable "$work/$app-enable.xml"
    check_text Disable "$work/$app-enabled.xml"
done
"${device[@]}" shell pm list packages -e | tr -d '\r' >"$work/enabled-packages.log"
for app in "${microg_packages[@]}"; do
    grep -Fxq "package:$app" "$work/enabled-packages.log"
done
printf 'Verified microG defaults, upstream-signed APK bytes, and Settings disable/enable across a cold restart.\n'
printf 'Verified SDK installation, first boot directly into Launcher3, cold restart, Wi-Fi, the WebView payload and rendering, and Java/Kotlin sample launches.\n'
