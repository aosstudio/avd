#!/usr/bin/env bash
set -euo pipefail
source=$(realpath -e -- "${1:?Expected the upstream Jar Jar source}")
target=$(realpath -m -- "${2:?Expected a new host-framework directory}")
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
inputs=$PWD/out/inputs/${AVD_ABI:-x86_64}/$(uname -m)
export JAVA_HOME=$inputs/jdk
export PATH="$JAVA_HOME/bin:$PATH"

mkdir -- "$target"
work=$(mktemp -d "$target/work.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
runtime=$inputs/build-tools/build-tools/lib/r8-runtime
asm=("$runtime"/asm-[0-9]*.jar "$runtime"/asm-tree-[0-9]*.jar "$runtime"/asm-commons-[0-9]*.jar)
classpath=$(IFS=:; printf '%s' "${asm[*]}")
mapfile -d '' -t sources < <(find "$source/src/main" "$source/src/android" -name '*.java' \
    ! -name JarJarMojo.java ! -name JarJarTask.java ! -name AntJarProcessor.java -print0 | sort -z)
mkdir -- "$work/classes"
javac --release 17 -classpath "$classpath" -d "$work/classes" "${sources[@]}"
cp -a -- "$source/res"/. "$work/classes/"
install -D -- "$source/NOTICE" "$work/classes/META-INF/LICENSE.jarjar"
jar --create --no-manifest --file "$work/classes.jar" -C "$work/classes" .
printf 'Main-Class: com.tonicsystems.jarjar.Main\n' > "$work/manifest.mf"
"$inputs/aosp-host-tools/bin/merge_zips" -j -ignore-duplicates -m "$work/manifest.mf" \
    -stripFile 'module-info.class' -stripFile 'META-INF/versions/*/module-info.class' \
    "$target/jarjar.jar" "$work/classes.jar" "${asm[@]}"
cp -- "$inputs/aosp-host-tools-java/framework/turbine.jar" "$target/turbine.jar"
