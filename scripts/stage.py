"""Build one AVD stage and exchange its declared outputs."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import cast

from plan import BUILD, PRODUCT, Plan, ninja_path, select_stage, safe_output
from release_cache import ReleaseCache

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
STATE = OUT / "split"
PLAN = STATE / "plan"
WORK = STATE / "work"
IMAGE = "aosstudio-lineageos-24.0-api-37-x86_64.zip"
IMAGE_OUTPUT = Path(PRODUCT.removeprefix(BUILD) + "sdk-repo-linux-system-images.zip")
ENTRY = "combined-lineage_sdk_phone_x86_64.ninja"


def output(name: str, value: str) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        print(f"{name}={value}", file=stream)


def ensure_disk() -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    fs = subprocess.check_output(
        ["findmnt", "-n", "-o", "FSTYPE", "-T", STATE], text=True
    ).strip()
    if fs in {"tmpfs", "ramfs"} or not fs:
        raise ValueError(f"Use a disk-backed build directory: {STATE}")
    if shutil.disk_usage(STATE).free < 8 * 1024**3:
        raise ValueError("The AVD build needs at least 8 GiB of free space in reserve")


def unpack_inputs(kind: str, target: Path) -> None:
    variable = f"AVD_{kind}_OCI"
    reference = os.environ.get(variable, "")
    if not re.fullmatch(
        r"ghcr\.io/aosstudio/avd-build-inputs@sha256:[0-9a-f]{64}", reference
    ):
        raise ValueError(f"Set {variable} to the reviewed GHCR artifact digest")
    with TemporaryDirectory(dir=STATE) as scratch:
        layers = Path(scratch)
        subprocess.run(
            [
                "oras",
                "pull",
                "--registry-config",
                os.environ["AVD_GHCR_CONFIG"],
                "--output",
                layers,
                reference,
            ],
            check=True,
        )
        parts = sorted(layers.iterdir())
        if (
            not parts
            or [part.name for part in parts]
            != [f"bundle.part-{index:04d}" for index in range(len(parts))]
            or any(not part.is_file() or part.is_symlink() for part in parts)
        ):
            raise ValueError(f"Unexpected {kind} bundle layers")
        target.mkdir()
        with subprocess.Popen(["cat", *parts], stdout=subprocess.PIPE) as stream:
            assert stream.stdout is not None
            try:
                subprocess.run(
                    [
                        "tar",
                        "--extract",
                        "--zstd",
                        "--no-same-owner",
                        "--no-same-permissions",
                        "-f",
                        "-",
                        "-C",
                        target,
                    ],
                    stdin=stream.stdout,
                    check=True,
                )
            finally:
                stream.stdout.close()
            if stream.wait():
                raise OSError(f"Could not read {kind} bundle layers")


def build_environment() -> dict[str, str]:
    """Supply the same prepared source and tool roots as the local builder."""
    prepared = STATE / "prepared"
    unpack_inputs("SOURCE", prepared)
    roots = {
        "SOURCE": "source",
        "HOST_TOOLS": "host-tools",
        "HOST_PATH": "host-path",
        "HOST_FRAMEWORK": "host-framework",
        "GO": "go",
        "SDK_HISTORY": "sdk-history",
    }
    env = {
        **os.environ,
        "AVD_BUILDER_ROOT": "/",
        "AVD_WORK_DIR": str(WORK),
    }
    for variable in (
        "AVD_BUILD_CACHE",
        "AVD_WEBVIEW_ARCHIVE",
        "AVD_RELEASE_CACHE",
        "GH_TOKEN",
    ):
        env.pop(variable, None)
    for variable, directory in roots.items():
        env[f"AVD_{variable}"] = str((prepared / directory).resolve(strict=True))
    subprocess.run(["bash", "scripts/inputs.sh", "build"], env=env, check=True)
    return env


def tar_paths(
    root: Path, archive: Path, paths: list[str], *, extract: bool = False
) -> None:
    members = b"".join(os.fsencode(safe_output(path)) + b"\0" for path in paths)
    if not members:
        return
    root.mkdir(parents=True, exist_ok=True)
    tar = [
        "tar",
        "--extract" if extract else "--create",
        "--sparse",
        "-I",
        "zstd" if extract else "zstd -T2",
        "--file",
        archive,
        "--directory",
        root,
        "--no-recursion",
        "--null",
        "--verbatim-files-from",
        "--files-from=-",
    ]
    if not extract:
        tar.insert(2, "--hard-dereference")
    subprocess.run(tar, input=members, check=True)


def load_plan(directory: Path) -> Plan:
    return cast(Plan, json.loads((directory / "plan.json").read_text()))


def save_plan(destination: Path) -> None:
    env = build_environment()
    with (STATE / "graph.dot").open("xb") as dot:
        subprocess.run(
            ["bash", "scripts/build.sh", "graph"], env=env, stdout=dot, check=True
        )
    subprocess.run(
        [
            sys.executable,
            "scripts/plan.py",
            STATE / "graph.dot",
            WORK / "soong-avd-probe",
            ENTRY,
            PLAN,
        ],
        check=True,
    )
    plan = load_plan(PLAN)
    configure = sorted(
        {path for stage in plan["stages"].values() for path in stage["configured"]}
    )
    if configure:
        tar_paths(WORK / "soong-avd-probe", PLAN / "configured.tar.zst", configure)
    files = [
        "plan.json",
        "selection.json",
        *(
            str(file.relative_to(PLAN))
            for file in sorted((PLAN / "manifests").rglob("*.ninja"))
        ),
    ]
    if configure:
        files.append("configured.tar.zst")
    tar_paths(PLAN, destination, files)


def stage_workspace(plan: Path, stage: str, work: Path) -> None:
    selection: dict[str, list[str]] = json.loads((plan / "selection.json").read_text())
    select_stage(plan / "manifests", work, set(selection[stage]), ENTRY)
    configured = load_plan(plan)["stages"][stage]["configured"]
    tar_paths(
        work / "soong-avd-probe", plan / "configured.tar.zst", configured, extract=True
    )


def validate_image(archive: Path) -> None:
    kernel = OUT / "inputs/guest-kernel/prebuilts/qemu-kernel/x86_64/6.12/kernel-6.12"
    with subprocess.Popen(
        ["unzip", "-p", archive, "x86_64/kernel-ranchu"], stdout=subprocess.PIPE
    ) as reader:
        assert reader.stdout is not None
        subprocess.run(["cmp", "-", kernel], stdin=reader.stdout, check=True)
        if reader.wait():
            raise ValueError("The AVD archive could not be read")


def register_guest_links(work: Path, paths: list[str]) -> None:
    tree = work / "soong-avd-probe"
    product = PRODUCT.removeprefix(BUILD)
    guest_roots = {
        "apex",
        "odm",
        "product",
        "system",
        "system_ext",
        "system_dlkm",
        "vendor",
        "vendor_dlkm",
    }
    with (work / "stage.ninja").open("a") as manifest:
        for path in paths:
            if not path.startswith(product):
                continue
            link = tree / safe_output(path)
            if not link.is_symlink():
                continue
            target = link.readlink().parts
            # Ninja stats external files through the link. Guest paths only
            # resolve after boot, so declare the verified link as an input
            # already supplied by the staging directory.
            if len(target) > 1 and target[0] == "/" and target[1] in guest_roots:
                print(f"build {ninja_path(BUILD + path)}: phony", file=manifest)


def cache_output(stage: str) -> str:
    return IMAGE if stage == "image" else f"{stage}.tar.zst"


def get_plan(cache: ReleaseCache, release: int) -> Plan:
    receipt = cache.lookup(release, cache_output("plan"))
    if receipt is None:
        raise ValueError("The branch has no saved AVD plan")
    archive = STATE / "plan.tar.zst"
    cache.fetch(receipt, archive)
    PLAN.mkdir()
    subprocess.run(
        ["tar", "--extract", "--zstd", "-f", archive, "-C", PLAN], check=True
    )
    archive.unlink()
    return load_plan(PLAN)


def build_job(cache: ReleaseCache, release: int, stage: str, destination: Path) -> None:
    plan = get_plan(cache, release)
    info = plan["stages"][stage]
    env = build_environment()
    stage_workspace(PLAN, stage, WORK)
    tree = WORK / "soong-avd-probe"
    assets = cache.assets(release)
    archive = STATE / "upstream.tar.zst"
    for parent, paths in info["parents"].items():
        receipt = cache.lookup(release, cache_output(parent), assets=assets)
        if receipt is None:
            raise ValueError(f"The branch has no completed output for {parent}")
        cache.fetch(receipt, archive)
        tar_paths(tree, archive, paths, extract=True)
        archive.unlink()
    register_guest_links(
        WORK, [path for paths in info["parents"].values() for path in paths]
    )
    subprocess.run(
        ["bash", "scripts/build.sh", "stage", "aosstudio_stage"], env=env, check=True
    )
    if stage == "image":
        image = tree / IMAGE_OUTPUT
        validate_image(image)
        image.replace(destination)
    else:
        tar_paths(tree, destination, info["exports"])


def verify(cache: ReleaseCache, release: int) -> None:
    receipt = cache.lookup(release, IMAGE)
    if receipt is None:
        raise ValueError("The branch has no AVD image to verify")
    archive = STATE / IMAGE
    cache.fetch(receipt, archive)
    samples = STATE / "samples"
    unpack_inputs("SAMPLES", samples)
    env = {
        **os.environ,
        "AVD_ARCHIVE": str(archive),
        "AVD_VERIFY_GUI": "1",
        "AVD_JAVA_APK": str(samples / "java-app-debug.apk"),
        "AVD_KOTLIN_APK": str(samples / "kotlin-app-debug.apk"),
        "AVD_AAC_PROBE": str(samples / "aac-codec-probe.jar"),
    }
    env.pop("GH_TOKEN", None)
    subprocess.run(["bash", "scripts/inputs.sh", "verify"], env=env, check=True)
    subprocess.run(["bash", "scripts/verify.sh"], env=env, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("lookup", "build", "matrices", "verify", "workspace")
    )
    parser.add_argument("stage")
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.command == "workspace":
        if args.directory is None or args.work is None:
            parser.error("workspace requires --directory and --work")
        stage_workspace(args.directory, args.stage, args.work)
        return
    ensure_disk()
    cache = ReleaseCache(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF_NAME"])
    if args.command == "lookup":
        release = cache.find()
        hit = (
            release is not None
            and cache.lookup(release, cache_output(args.stage)) is not None
        )
        output("hit", "true" if hit else "false")
        print(f"{'Reuse' if hit else 'Build'} {cache_output(args.stage)}")
        return
    if args.command == "build":
        destination = STATE / cache_output(args.stage)
        if args.stage == "plan":
            save_plan(destination)
            release = cache.ensure()
        else:
            release = cache.find()
            if release is None:
                raise ValueError("The branch draft Release disappeared")
            build_job(cache, release, args.stage, destination)
        cache.store(release, destination.name, destination)
        return
    release = cache.find()
    if release is None:
        raise ValueError("The branch draft Release disappeared")
    if args.command == "matrices":
        plan = (
            load_plan(PLAN)
            if (PLAN / "plan.json").exists()
            else get_plan(cache, release)
        )
        output("matrices", json.dumps(plan["matrices"], separators=(",", ":")))
    else:
        verify(cache, release)


if __name__ == "__main__":
    main()
