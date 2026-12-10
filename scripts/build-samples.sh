#!/usr/bin/env bash
set -euo pipefail
umask 077
output=$(realpath -m -- "${1:?Expected a new verification-sample directory}")
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
inputs=$PWD/out/inputs/${AVD_ABI:-x86_64}/$(uname -m)
sdk=$inputs/sdk-platform/android-37.0/android.jar
tools=$inputs/build-tools/build-tools
kotlin=$inputs/kotlin-compiler/kotlinc
examples=$inputs/sdk-examples/examples/built-in
export JAVA_HOME=$inputs/jdk
export PATH="$JAVA_HOME/bin:$PATH"

mkdir -- "$output"
work=$(mktemp -d "$output/work.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
export HOME=$work/home
mkdir -- "$HOME"
keytool -genkeypair -noprompt -keystore "$work/debug.p12" -storepass android \
    -alias debug -keyalg RSA -dname 'CN=AOSStudio AVD Test' >/dev/null

for language in java kotlin; do
    app=$examples/$language-app/src/main
    package=demo.${language}app
    source=$app/$language/demo/${language}app/MainActivity
    target=$work/$language
    mkdir -p -- "$target/classes" "$target/dex"
    extra_dex=()
    if [[ $language == java ]]; then
        javac --release 17 -classpath "$sdk" -d "$target/classes" "$source.java"
    else
        stdlib=$kotlin/lib/kotlin-stdlib.jar
        "$kotlin/bin/kotlinc" -jvm-target 17 -no-stdlib -no-reflect \
            -classpath "$sdk:$stdlib" -d "$target/classes" "$source.kt"
        extra_dex+=("$stdlib")
    fi
    "$tools/d8" --min-api 24 --lib "$sdk" --output "$target/dex" \
        "$target/classes/demo/${language}app/MainActivity.class" "${extra_dex[@]}"

    sed "s/<manifest /<manifest package=\"$package\" /" "$app/AndroidManifest.xml" >"$target/AndroidManifest.xml"
    "$tools/aapt2" link --manifest "$target/AndroidManifest.xml" -I "$sdk" \
        --min-sdk-version 24 --target-sdk-version 37 --debug-mode -o "$target/app.zip"
    zip -q -j "$target/app.zip" "$target/dex"/classes*.dex
    "$tools/zipalign" -f -P 16 4 "$target/app.zip" "$target/aligned.apk"
    apk=$output/$language-app-debug.apk
    "$tools/apksigner" sign --ks "$work/debug.p12" --ks-pass pass:android \
        --out "$apk" "$target/aligned.apk"
    "$tools/apksigner" verify "$apk"
done

mkdir -- "$work/aac"
javac --release 17 -classpath "$sdk" -d "$work/aac" tests/AacRoundTrip.java
"$tools/d8" --min-api 37 --lib "$sdk" --output "$output/aac-codec-probe.jar" \
    "$work/aac"/*.class
