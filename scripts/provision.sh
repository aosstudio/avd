#!/usr/bin/env bash
set -euo pipefail

if (( $# != 3 )) || [[ ! $2 =~ ^emulator-[0-9]+$ ]]; then
    printf 'Usage: %s ADB emulator-PORT AVD_NAME\n' "$0" >&2
    exit 2
fi

adb=("$1" -s "$2")
avd_name=$("${adb[@]}" emu avd name | tr -d '\r')
if [[ ${avd_name%%$'\n'*} != "$3" ]] || [[ -z $("${adb[@]}" shell getprop ro.lineage.build.version) ]]; then
    printf 'Expected a running LineageOS AVD named %s.\n' "$3" >&2
    exit 1
fi

"${adb[@]}" shell settings put secure show_ime_with_hard_keyboard 1
"${adb[@]}" shell settings put global device_provisioned 1
"${adb[@]}" shell settings put secure user_setup_complete 1
"${adb[@]}" shell pm disable-user --user 0 org.lineageos.setupwizard
"${adb[@]}" shell cmd package set-home-activity --user 0 com.android.launcher3/.uioverrides.QuickstepLauncher
"${adb[@]}" shell input keyevent KEYCODE_HOME

"${adb[@]}" shell svc wifi enable
wifi_status=$("${adb[@]}" shell cmd wifi status)
if [[ $wifi_status != *'Wifi is connected to "AndroidWifi"'* || $wifi_status != *'&VALIDATED&'* ]]; then
    "${adb[@]}" shell cmd wifi connect-network AndroidWifi open
fi

deadline=$((SECONDS + 90))
while (( SECONDS < deadline )); do
    wifi_status=$("${adb[@]}" shell cmd wifi status)
    routes=$("${adb[@]}" shell ip -4 route show table all)
    if [[ $wifi_status == *'Wifi is connected to "AndroidWifi"'* ]] &&
        [[ $wifi_status == *'&VALIDATED&'* ]] &&
        [[ $routes =~ default[[:space:]]via[[:space:]][^[:space:]]+[[:space:]]dev[[:space:]]wlan0([[:space:]]|$) ]]; then
        "${adb[@]}" shell sync
        printf 'AndroidWifi is validated and has a default IPv4 route.\n'
        exit 0
    fi
    sleep 2
done

printf 'Timed out waiting for validated AndroidWifi and its default IPv4 route.\n' >&2
exit 1
