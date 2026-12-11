#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
group=${1:?Expected a Debian dependency group}
shift
test "$#" -gt 0

image=docker.io/library/debian:trixie-slim@sha256:ab3b3c8c5159eebfca4376430132d53c4d425f869c765ecbe47177a030da575d
host=$(uname -m)
if [[ $host == aarch64 ]]; then
    image=docker.io/library/debian:trixie-20261123-slim@sha256:65d15c0ac2dd6639a130a05ffaf36b9d60697ef8d07125d79aecaaa9871bc97b
fi
options=(--rm --init --workdir /workspace --mount "type=bind,src=$PWD,dst=/workspace"
    --security-opt seccomp=unconfined --security-opt apparmor=unconfined --security-opt systempaths=unconfined
    --env "AVD_RUN_UID=$(id -u)" --env "AVD_RUN_GID=$(id -g)"
    --env AVD_ABI --env BUILD_JOBS --env GH_TOKEN --env GITHUB_REPOSITORY --env GITHUB_REF_NAME
    --env GITHUB_RUN_ID --env GITHUB_SERVER_URL --env GITHUB_SHA)
if executable=$(command -v oras); then
    options+=(--mount "type=bind,src=$(realpath -- "$executable"),dst=/usr/local/bin/oras,readonly")
    if [[ -r ${DOCKER_CONFIG:-$HOME/.docker}/config.json ]]; then
        options+=(--mount "type=bind,src=${DOCKER_CONFIG:-$HOME/.docker}/config.json,dst=/home/avd/.docker/config.json,readonly")
    fi
fi
if [[ -n ${GITHUB_OUTPUT:-} ]]; then
    options+=(--mount "type=bind,src=$GITHUB_OUTPUT,dst=/run/avd-output" --env GITHUB_OUTPUT=/run/avd-output)
fi
if [[ $group == verify ]]; then
    if [[ -c /dev/kvm ]]; then
        options+=(--device /dev/kvm --env "AVD_KVM_GID=$(stat -c '%g' /dev/kvm)")
    elif [[ $host != aarch64 || ${AVD_ABI:-x86_64} != arm64-v8a ]]; then
        printf 'x86_64 verification requires /dev/kvm.\n' >&2
        exit 1
    fi
fi

exec docker run "${options[@]}" "$image" bash -ec '
    group=$1
    shift
    bash ci/setup-debian.sh "$group"
    export HOME=/home/avd PYTHONPATH=/workspace/build-common/python PYTHONDONTWRITEBYTECODE=1
    export LC_ALL=C.UTF-8 TZ=UTC
    install -d -o "$AVD_RUN_UID" -g "$AVD_RUN_GID" "$HOME"
    groups=(--clear-groups)
    if [[ -n ${AVD_KVM_GID:-} ]]; then
        groups=(--groups "$AVD_KVM_GID")
    fi
    runner=(setpriv --reuid "$AVD_RUN_UID" --regid "$AVD_RUN_GID" "${groups[@]}" --)
    if [[ "$group" != base ]]; then
        "${runner[@]}" bwrap --unshare-all --ro-bind / / --dev /dev --proc /proc /bin/true
    fi
    if [[ -n ${GITHUB_RUN_ID:-} ]]; then
        dpkg-query -W -f="\${binary:Package}\t\${Version}\n"
    fi
    exec "${runner[@]}" "$@"
' bash "$group" "$@"
