#!/usr/bin/env bash
set -euo pipefail
umask 077
source=$(realpath -e -- "${1:?Expected the prepared LineageOS source tree}")
work=$(realpath -m -- "${2:?Expected a new host tool output directory}")
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)

mkdir -- "$work"
mkdir -- "$work"/{home,tmp}
export HOME=$work/home TMPDIR=$work/tmp GOCACHE=$work/go-cache
export GOROOT=${AVD_GO:?Set AVD_GO to the staged Go toolchain}
export GOPROXY=off GOSUMDB=off GOTOOLCHAIN=local GOENV=off GOTELEMETRY=off

# Use the same Blueprint microfactory and Soong pom2bp as the locked checkout.
# shellcheck disable=SC1091
source "$source/build/blueprint/microfactory/microfactory.bash"
BUILDDIR=$work SRCDIR=$source BLUEPRINTDIR=$source/build/blueprint \
    EXTRA_ARGS="-pkg-path android/soong=$source/build/soong" \
    build_go pom2bp android/soong/cmd/pom2bp

cd -- "$source/prebuilts/sdk/current/androidx"
# A released API keeps the annotation imports out of the framework-stub dependency cycle.
# Keep the Java-only WindowManager shared libraries' annotations on the compile classpath.
# The replacement arguments use Go regexp capture references.
# shellcheck disable=SC2016
"$work/pom2bp" --sdk-version 37.0 --write-cmd=false --prepend "$root/configs/androidx-licenses.Android.bp" \
    --rewrite '^androidx\.constraintlayout:constraintlayout$=androidx-constraintlayout_constraintlayout' \
    --rewrite '^androidx\.test\.espresso:espresso-idling-resource$=androidx.test.espresso.idling-resource' \
    --rewrite '^(androidx\.test[^:]*):(.+)$=${1}.${2}' \
    --rewrite '^androidx\.window\.extensions(\.core)?:([^:]+)$=androidx.window.extensions${1}_${2}-nodeps' \
    --rewrite '^(androidx\.[^:]+):(.+)-(android|jvm)$=${1}_${2}' \
    --rewrite '^(androidx\.[^:]+):(.+)$=${1}_${2}' \
    --rewrite '^com\.android\.support:recyclerview-v7$=android-support-v7-recyclerview' \
    --rewrite '^com\.android\.support:versionedparcelable$=android-versionedparcelable' \
    --rewrite '^com\.android\.support:(support-)?(.+)$=android-support-${2}' \
    --rewrite '^android\.arch\.(lifecycle|core):(.+)$=android-arch-${1}-${2}' \
    --rewrite '^com\.google\.android\.flexbox:flexbox$=flexbox' \
    --rewrite '^com\.google\.android\.material:material$=com.google.android.material_material' \
    --rewrite '^com\.google\.dagger:hilt-android$=hilt_android' \
    --rewrite '^com\.google\.guava:listenablefuture$=guava-listenablefuture-prebuilt-jar' \
    --rewrite '^org\.jetbrains\.kotlin:kotlin-stdlib(-common)?$=kotlin-stdlib' \
    --rewrite '^org\.jetbrains\.kotlinx:atomicfu-jvm$=kotlinx_atomicfu' \
    --rewrite '^org\.jetbrains\.kotlinx:kotlinx-serialization-core$=kotlinx-serialization-core-jvm' \
    --optional-uses-libs 'androidx.window_window=androidx.window.extensions,androidx.window.sidecar' \
    --host androidx.room:room-compiler \
    --host androidx.room:room-compiler-processing \
    --host-and-device androidx.annotation:annotation-jvm \
    --host-and-device androidx.room:room-common-jvm \
    --host-and-device androidx.room:room-external-antlr \
    --host-and-device androidx.room:room-migration-jvm m2repository |
    sed -E -e '/^    name: "androidx\.window\.extensions(\.core_core|_extensions)-nodeps",$/,/^}/ {
        s/^    static_libs: \[$/    libs: [/
        /^        "kotlin-stdlib",$/d
    }' \
        -e '/^    name: "androidx.datastore_datastore-preferences-external-protobuf",$/a\    licenses: ["aosstudio_androidx_protobuf_license"],' \
        -e '/^    name: "androidx.datastore_datastore-preferences-proto",$/a\    static_libs: ["androidx.datastore_datastore-preferences-external-protobuf"],' \
        -e '/^    name: "androidx.room_room-external-antlr",$/a\    licenses: ["aosstudio_androidx_antlr_license"],' \
        -e '/^    name: "androidx\.wear\.compose_compose-foundation",$/a\    manifest: "wear-compose-foundation.AndroidManifest.xml",' \
        >"$work/Android.bp"
install -m 0644 -- "$work/Android.bp" Android.bp
