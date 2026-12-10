#!/usr/bin/env bash
set -euo pipefail
umask 077
texts=$(realpath -e -- "${1:?Expected the verified API signature inputs}")
output=$(realpath -m -- "${2:?Expected a new SDK history directory}")
source_root=$(realpath -e -- "${3:?Expected the prepared LineageOS source directory}")
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
inputs=$PWD/out/inputs/${AVD_ABI:-x86_64}/$(uname -m)
sdk=$inputs/sdk-platform/android-37.0
metalava=$inputs/aosp-host-tools-java/framework/metalava.jar
kotlinc=$inputs/kotlin-compiler/kotlinc/bin/kotlinc
export JAVA_HOME=$inputs/jdk
export PATH="$JAVA_HOME/bin:$PATH"

mkdir -- "$output"
work=$(mktemp -d "$output/work.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
export HOME=$work/home
mkdir -- "$HOME"

mkdir -p -- "$output/37.0/public"
install -m 0644 -- "$sdk"/{android.jar,core-for-system-modules.jar,framework.aidl} "$output/37.0/public/"
install -m 0644 -- "$sdk/optional/org.apache.http.legacy.jar" "$output/37.0/public/"
install -D -m 0644 -- "$texts/aosstudio-system-stubs-37.0.jar" "$output/current/system/android.jar"
install -D -m 0644 -- "$inputs/build-tools/build-tools/core-lambda-stubs.jar" "$output/tools/core-lambda-stubs.jar"
install -m 0644 -- "$sdk/NOTICE.txt" "$output/NOTICE.txt"
install -m 0644 -- configs/sdk-history.Android.bp "$output/Android.bp"
base64 -d "$texts/media-22-license.b64" >"$output/MediaProvider-LICENSE"

r8=("$inputs/build-tools/build-tools/lib"/r8-[0-9]*.jar)
[[ ${#r8[@]} == 1 && -f ${r8[0]} ]]
annotations=$work/keepanno
mkdir -- "$annotations"
(
    cd -- "$annotations"
    unzip -q "${r8[0]}" 'com/android/tools/r8/keepanno/annotations/*.class' META-INF/aosstudio/r8/LICENSE.upstream
)
jar --create --date=2026-06-05T00:00:00Z --file "$output/tools/keepanno-annotations.jar" -C "$annotations" com
install -m 0644 -- "$annotations/META-INF/aosstudio/r8/LICENSE.upstream" "$output/tools/keepanno-LICENSE"

# The adapter uses Metalava's internal stub writer from the locked release.
"$kotlinc" -jvm-target 17 -no-stdlib -no-reflect -Xskip-metadata-version-check \
    "-Xfriend-paths=$metalava" -classpath "$metalava" \
    tools/{WriteTypeOnlyStubs,WriteScopedBaseline}.kt -d "$work/writer.jar"

# Preserve the released compile surfaces without consuming SDK distribution archives.
base64 -d "$texts/historical-sdk-NOTICE.b64" >"$output/historical-sdk-NOTICE"
host_jars=$inputs/aosp-host-tools-java/framework
shopt -s nullglob
while IFS=$'\t' read -r api scope exported; do
    target=$output/$api/$scope
    variant=$work/sdk-$api-$scope
    if [[ $exported == false ]]; then
        target=$variant
    fi
    mkdir -p -- "$target" "$variant"
    input="$texts/sdk-$api-$scope.txt.b64"
    test -f "$input"
    for input in "$input" "$texts/sdk-$api-$scope-"*.txt.b64; do
        filename=${input##*/}
        # These legacy signatures omitted the constructor's declaration of T.
        base64 -d "$input" |
            sed -E 's/ctor public OutputConfiguration\((.*Class<T>.*)\);/ctor public <T> OutputConfiguration(\1);/' \
            >"$variant/${filename%.b64}"
    done
    if [[ $api == 31 && $scope == public ]]; then
        patch --batch --forward --fuzz=0 -p1 -d "$variant" -i "$PWD/patches/sdk-31-frame-layout.patch"
    fi
    platform_signatures=("$variant/sdk-$api-$scope"*.txt)
    if [[ $scope == system ]]; then
        platform_signatures=("$work/sdk-$api-public/sdk-$api-public"*.txt "${platform_signatures[@]}")
    fi
    (
        cd -- "$variant"
        java -cp "$work/writer.jar:$metalava" WriteTypeOnlyStubsKt stubs "${platform_signatures[@]}"
        find stubs -name '*.java' | sort > sources.txt
        java -jar "$host_jars/turbine.jar" --output "$target/android.jar" --nojavac_fallback --sources @sources.txt
        if [[ $scope == public ]]; then
            java -jar "$host_jars/sdkparcelables.jar" "$target/android.jar" framework.aidl --guarantee_stable
            mkdir -p -- "$output/$api/public"
            sort -u framework.aidl >"$output/$api/public/framework.aidl"
        fi
    )
done < <(jq -er '
    .historical_sdk_apis | to_entries[] | .key as $api | .value as $scopes |
    (["public"] + ($scopes - ["public"]))[] as $scope |
    [$api, $scope, ($scopes | index($scope) != null)] | @tsv
' locks/inputs.json)
shopt -u nullglob

jmod extract --dir "$work/java-compiler" "$JAVA_HOME/jmods/java.compiler.jmod"
generated=javax/annotation/processing/Generated.class
while read -r api; do
    target=$output/$api/public
    classes=$work/core-$api
    public_jar=$target/android.jar
    if [[ ! -f $public_jar ]]; then
        public_jar=$work/sdk-$api-public/android.jar
    fi
    mkdir -p -- "$classes" "$target"
    core_packages=('java/*.class' 'javax/*.class' 'org/*.class' 'android/icu/*.class'
        'android/system/*.class' 'android/net/ssl/*.class' 'dalvik/*.class')
    if unzip -Z1 "$public_jar" 'android/crypto/hpke/*.class' >/dev/null 2>&1; then
        core_packages+=('android/crypto/hpke/*.class')
    fi
    unzip -q "$public_jar" "${core_packages[@]}" \
        -x 'javax/microedition/*' 'org/apache/http/*' -d "$classes"
    unzip -q "$output/tools/core-lambda-stubs.jar" java/lang/invoke/LambdaMetafactory.class \
        java/lang/invoke/SerializedLambda.class -d "$classes"
    if [[ $api == 30 || $api == 31 ]]; then
        install -D -m 0644 "$work/java-compiler/classes/$generated" "$classes/$generated"
    fi
    jar --create --date=2026-06-05T00:00:00Z --file "$target/core-for-system-modules.jar" -C "$classes" .
done < <(jq -er '.historical_sdk_core_modules[]' locks/inputs.json)

signatures=()
for scope in public system module-lib; do
    base64 -d "$texts/media-22-$scope.txt.b64" >"$work/$scope.txt"
    signatures+=("$work/$scope.txt")
    target=$work/$scope
    mkdir -p "$target/classes/META-INF" "$output/extensions/22/$scope"
    java -cp "$work/writer.jar:$metalava" WriteTypeOnlyStubsKt "$target/stubs" "${signatures[@]}"
    mapfile -d '' -t sources < <(find "$target/stubs" -name '*.java' -type f -print0 | sort -z)
    javac --release 8 -Xlint:-options -classpath "$sdk/android.jar" -d "$target/classes" "${sources[@]}"
    install -m 0644 -- "$output/MediaProvider-LICENSE" "$target/classes/META-INF/LICENSE"
    jar --create --date=2026-06-05T00:00:00Z --file "$output/extensions/22/$scope/framework-mediaprovider.jar" \
        -C "$target/classes" .
done

flag_dirs=$source_root/build/release/aconfig
require_finalized_flag() {
    local values=$flag_dirs/$1/$2/${3}_flag_values.textproto
    grep -qx '  state: ENABLED' "$values"
    grep -qx '  permission: READ_ONLY' "$values"
}

strip_finalized_flags() {
    local input=$1 spec release package flag name
    local -a filters=()
    shift
    for spec; do
        IFS=: read -r release package flag <<<"$spec"
        require_finalized_flag "$release" "$package" "$flag"
        name=$package.$flag
        filters+=(-e "s/@FlaggedApi\\(\"${name//./\\.}\"\\) //g")
    done
    sed -E "${filters[@]}" "$input"
}

location_flags=$work/location-flags.xml
{
    printf '%s\n' '<config xmlns="http://www.google.com/tools/metalava/config"><api-flags>'
    while IFS=$'\t' read -r release flag; do
        require_finalized_flag "$release" android.location.flags "$flag"
        printf '<api-flag package="android.location.flags" name="%s" mutability="immutable" status="enabled" is-exported="true"/>\n' "$flag"
    done <configs/sdk-location-flags.tsv
    printf '%s\n' '</api-flags></config>'
} >"$location_flags"

# The finalized API keeps the attestation methods in the historical test surface.
virtualization=$source_root/packages/modules/Virtualization/libs/framework-virtualization/api
vm_flags='com\.android\.system\.virtualmachine\.flags'
require_finalized_flag bp2a com.android.system.virtualmachine.flags promote_set_should_use_hugepages_to_system_api
sed -E "/@FlaggedApi\(\"$vm_flags\.(microdroid_updatable_vm_attestation_support|virtualmachineexception_code)\"\)/d; s/@FlaggedApi\(\"$vm_flags\.promote_set_should_use_hugepages_to_system_api\"\) //" \
    "$virtualization/system-current.txt" >"$work/virtualization-system.txt"
grep -F '@FlaggedApi("com.android.system.virtualmachine.flags.microdroid_updatable_vm_attestation_support")' \
    "$virtualization/system-current.txt" | sed -E 's/@FlaggedApi\("[^"]+"\) //' >"$work/virtualization-test-methods.txt"
[[ $(wc -l <"$work/virtualization-test-methods.txt") == 2 ]]
awk -v extra="$work/virtualization-test-methods.txt" '
    /^    method public void testOnlyClearCache\(\);$/ {
        while ((getline line < extra) > 0) print line
        close(extra)
        inserted = 1
    }
    { print }
    END { if (!inserted) exit 1 }
' "$virtualization/test-current.txt" | sed -E \
    's/android\.system\.virtualmachine\.VirtualMachine\.(USE_CUSTOM_VIRTUAL_MACHINE|MANAGE_VIRTUAL_MACHINE)_PERMISSION/"android.permission.\1"/g' \
    >"$work/virtualization-test.txt"

baselines=()
while IFS=$'\t' read -r module directory scopes finalized_flags; do
    read -r -a surfaces <<<"$scopes"
    read -r -a flags <<<"$finalized_flags"
    for scope in "${surfaces[@]}"; do
        prefix=
        if [[ $scope != public ]]; then
            prefix=$scope-
        fi
        input=$source_root/$directory/${prefix}current.txt
        if ((${#flags[@]})); then
            strip_finalized_flags "$input" "${flags[@]}" >"$work/$module-$scope.txt"
            input=$work/$module-$scope.txt
        fi
        if [[ $module == framework-virtualization && ( $scope == system || $scope == test ) ]]; then
            input=$work/virtualization-$scope.txt
        fi
        target=$output/baselines/37.0/$scope/api
        mkdir -p -- "$target"
        if [[ $module == framework-location ]]; then
            java -jar "$metalava" main --source-files "$input" \
                --config-file "$location_flags" --format 2.0 --api "$target/$module.txt"
        else
            cp -- "$input" "$target/$module.txt"
            baselines+=("$target/$module.txt")
        fi
        cp -- "$source_root/$directory/${prefix}removed.txt" "$target/$module-removed.txt"
        baselines+=("$target/$module-removed.txt")
    done
done <configs/sdk-baselines.tsv
framework_api=$source_root/frameworks/base/core/api
public_api=$output/baselines/37.0/public/api
java -jar "$metalava" signature-to-dex --out "$work/framework-public.dex" "$framework_api/current.txt"
# The checked-in signature omits this override of the flagged Context method.
grep -Fq 'public boolean shouldShowRequestPermissionRationale(@NonNull String permission)' \
    "$source_root/frameworks/base/core/java/android/app/Activity.java"
printf '%s\n' 'Landroid/app/Activity;->shouldShowRequestPermissionRationale(Ljava/lang/String;)Z' \
    >>"$work/framework-public.dex"
java -cp "$work/writer.jar:$metalava" aosstudio.history.WriteScopedBaselineKt \
    "$work/framework-public.dex" "$source_root/prebuilts/sdk/37.0/public/api/android.txt" \
    "$public_api/android-non-updatable.txt"
cp -- "$framework_api/removed.txt" "$public_api/android-non-updatable-removed.txt"
baselines+=("$public_api/android-non-updatable-removed.txt")

system_api=$output/baselines/37.0/system/api
java -jar "$metalava" signature-to-dex --out "$work/framework-system.dex" "$framework_api/system-current.txt"
# A released System API can be listed in the source tree's public signature.
cat "$work/framework-public.dex" >>"$work/framework-system.dex"
java -cp "$work/writer.jar:$metalava" aosstudio.history.WriteScopedBaselineKt \
    "$work/framework-system.dex" "$source_root/prebuilts/sdk/37.0/system/api/android.txt" \
    "$system_api/android-non-updatable.txt"
strip_finalized_flags "$framework_api/system-removed.txt" ap3a:android.app:api_tvextender \
    >"$system_api/android-non-updatable-removed.txt"
baselines+=("$system_api/android-non-updatable-removed.txt")

server_api=$output/baselines/37.0/system-server/api
sed -E '/@FlaggedApi\("android\.content\.pm\.verified_dexopt"\)/d; s/@FlaggedApi\("[^"]+"\) //g' \
    "$source_root/frameworks/base/services/api/current.txt" >"$work/framework-system-server.txt"
mapfile -d '' -t server_modules < <(
    find "$source_root/prebuilts/sdk/37.0/system-server/api" "$server_api" -maxdepth 1 \
        -type f -name 'service-*.txt' ! -name '*-removed.txt' -print0 | sort -z
)
java -jar "$metalava" merge-signatures --format 2.0 --out "$server_api/android.txt" \
    "$work/framework-system-server.txt" "${server_modules[@]}"
cp -- "$work/framework-system-server.txt" "$server_api/android-non-updatable.txt"
baselines+=("$server_api/android-non-updatable.txt")
mapfile -d '' -t server_removals < <(
    find "$source_root/prebuilts/sdk/37.0/system-server/api" "$server_api" -maxdepth 1 \
        -type f -name 'service-*-removed.txt' -print0 | sort -z
)
java -jar "$metalava" merge-signatures --format 2.0 --out "$server_api/android-removed.txt" \
    "$source_root/frameworks/base/services/api/removed.txt" "${server_removals[@]}"

"${PYTHON:-python3}" scripts/release_api.py "$source_root" "$texts" "$work"
for scope in module-lib test; do
    scope_api=$output/baselines/37.0/$scope/api
    # The combined Test API lists the mock library separately.
    mapfile -d '' -t scope_modules < <(
        find "$source_root/prebuilts/sdk/37.0/$scope/api" "$scope_api" -maxdepth 1 \
            -type f -name '*.txt' ! -name 'android.txt' ! -name '*-removed.txt' \
            ! -name '*-incompatibilities.txt' ! -name 'android-non-updatable.txt' \
            ! -name 'android.test.mock.txt' -print0 | sort -z
    )
    java -jar "$metalava" merge-signatures --format 2.0 --out "$scope_api/android.txt" \
        "$work/framework-$scope.txt" "${scope_modules[@]}"
    cp -- "$work/framework-$scope.txt" "$scope_api/android-non-updatable.txt"
    baselines+=("$scope_api/android-non-updatable.txt")
done
module_api=$output/baselines/37.0/module-lib/api
cp -- "$framework_api/module-lib-removed.txt" "$module_api/android-non-updatable-removed.txt"
baselines+=("$module_api/android-non-updatable-removed.txt")

test_api=$output/baselines/37.0/test/api
for module in android android-non-updatable; do
    cp -- "$framework_api/test-removed.txt" "$test_api/$module-removed.txt"
    baselines+=("$test_api/$module-removed.txt")
done
java -jar "$metalava" signature-reformat --format 2.0 "${baselines[@]}"
