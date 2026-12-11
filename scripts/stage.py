"""Build one AVD stage and exchange its declared outputs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
from tempfile import TemporaryDirectory
from typing import cast
from zipfile import ZipFile

from build_common.release_cache import Asset, ReleaseCache
from fdroid import LOCK as FDROID_LOCK
from fdroid import fetch as fetch_fdroid
from input_cache import Download, fetch_group
from plan import (
    BUILD,
    PRODUCT,
    Plan,
    graph_configured,
    ninja_path,
    read_graph,
    scan_manifests,
    select_stage,
    safe_output,
    write_plan,
)
from source_inputs import (
    ARCHIVE_LOCKS,
    SDK_PLATFORM_FILES,
    files,
    generated_api_files,
    historical_platform_files,
    prepare,
    projects,
)
from target import ABI, HOST_ARCH, IMAGE, INPUTS, LOCK, PLAN_ARCHIVE, ROOT, TARGET

OUT = ROOT / "out"
STATE = OUT / "split" / ABI
PLAN = STATE / "plan"
GRAPH = STATE / "plan-graph"
SUPPORT = STATE / "plan-support"
WORK = STATE / "work"
IMAGE_OUTPUT = Path(PRODUCT.removeprefix(BUILD) + "sdk-repo-linux-system-images.zip")
ENTRY = f"combined-{TARGET['lunch'].split('-')[0]}.ninja"
HOST_OPENSSL = Path("prebuilts/build-tools/aosstudio-host-openssl")
MINIDEBUG = [
    "create_minidebuginfo",
    "art-host/create_minidebuginfo",
    "art-host/libc++.so",
]
SUPPORT_ARCHIVES = ["minidebug.tar.zst", "sdk-history.tar.zst", "host-openssl.tar.zst"]
HOST_FRAMEWORK = ["host-framework/jarjar.jar", "host-framework/turbine.jar"]
SDK_HISTORY_FILES = [
    "Android.bp",
    "NOTICE.txt",
    "MediaProvider-LICENSE",
    *(str(path) for path in historical_platform_files()),
    *(f"37.0/public/{name}" for name in SDK_PLATFORM_FILES),
    "current/system/android.jar",
    "tools/core-lambda-stubs.jar",
    "tools/keepanno-annotations.jar",
    "tools/keepanno-LICENSE",
    *(
        f"extensions/22/{scope}/framework-mediaprovider.jar"
        for scope in ("public", "system", "module-lib")
    ),
    *(f"baselines/{path}" for path in generated_api_files()),
]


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


def fetch_releases(stage: str) -> None:
    releases = {
        **LOCK["releases"],
        "guest-kernel": LOCK["targets"][ABI]["guest-kernel"],
    }
    if stage == "verify" and HOST_ARCH == "aarch64":
        releases.update(LOCK["arm64_verify_releases"])
    entries = {
        role: Download(entry["name"], entry["url"], entry["sha256"])
        for role, entry in releases.items()
    }
    webview = TARGET["webview"]
    entries["webview"] = Download(
        webview["name"], webview["url"], webview["archive_sha256"]
    )
    roles = ["jdk", "guest-kernel", "webview"]
    if stage == "verify":
        roles.extend(
            [
                "platform-tools",
                "cmdline-tools",
                "sdk-platform",
                "build-tools",
                "kotlin-compiler",
                "sdk-examples",
            ]
        )
    else:
        roles.extend(
            [
                "aosp-host-tools",
                "aosp-host-tools-java",
                "build-tools",
                "cmdline-tools",
                "go",
                "kotlin-compiler",
            ]
        )
        if stage == "plan":
            roles.append("sdk-platform")

    def download(role: str) -> None:
        item = entries[role]
        item.fetch(OUT / "archives" / item.name)

    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(download, roles))


def plan_inputs() -> Path:
    lock = json.loads((ROOT / "locks/inputs.json").read_text())
    inputs = [Download(**entry) for entry in lock["plan_inputs"]]
    directory = OUT / "plan-archives"
    fetch_group(inputs, directory)
    return directory


def source_archives() -> Path:
    directory = OUT / "source-archives"
    groups = [[project.archive for project in projects(lock)] for lock in ARCHIVE_LOCKS]
    groups.append(list(files().values()))
    for inputs in groups:
        fetch_group(inputs, directory)
    return directory


def build_host_tools(source: Path, host_tools: Path, host_path: Path) -> None:
    scratch = STATE / "bootstrap-tmp"
    scratch.mkdir()
    subprocess.run(
        [
            "bwrap",
            "--unshare-net",
            "--die-with-parent",
            "--clearenv",
            "--ro-bind",
            "/",
            "/",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--bind",
            STATE,
            STATE,
            "--bind",
            scratch,
            "/tmp",
            "--setenv",
            "PATH",
            "/usr/bin:/bin",
            "--setenv",
            "LC_ALL",
            "C.UTF-8",
            "/bin/bash",
            ROOT / "scripts/build-boot-tools.sh",
            source,
            host_tools,
            host_path,
        ],
        check=True,
    )


def stage_kotlin(source: Path) -> None:
    distribution = INPUTS / "kotlin-compiler/kotlinc"
    compiler = source / "external/kotlinc"
    shutil.copytree(distribution / "bin", compiler / "bin")
    shutil.copytree(distribution / "lib", compiler / "lib", dirs_exist_ok=True)
    shutil.copytree(distribution / "license", compiler / "license")
    shutil.copyfile(distribution / "license/LICENSE.txt", compiler / "LICENSE")
    shutil.copyfile(ROOT / "configs/kotlin.Android.bp", compiler / "Android.bp")


def stage_lint_api(source: Path) -> None:
    distribution = INPUTS / "cmdline-tools/cmdline-tools"
    lint = source / "prebuilts/cmdline-tools"
    notices = lint / "notices"
    notices.mkdir(parents=True)
    shutil.copyfile(ROOT / "configs/lint-api.Android.bp", lint / "Android.bp")
    shutil.copyfile(distribution / "LICENSE", notices / "Apache-2.0.txt")
    shutil.copyfile(source / "external/jsr305/NOTICE", notices / "jsr305.txt")
    for name in (
        "lint/intellij-core-32.5.2.jar",
        "lint/kotlin-compiler-32.5.2.jar",
        "lint/lint-api-32.5.2-source.jar",
        "lint/lint-checks-32.5.2-source.jar",
        "lint/uast-32.5.2.jar",
        "shared/common-32.5.2.jar",
        "shared/guava-33.4.0-jre.jar",
        "shared/jsr305-3.0.2.jar",
        "shared/sdklib-32.5.2.jar",
    ):
        path = Path("lib") / name
        target = lint / path
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(distribution / path, target)
        with ZipFile(target) as jar:
            for member in jar.namelist():
                filename = PurePosixPath(member).name.upper()
                if filename.startswith(("LICENSE", "NOTICE")) and not member.endswith(
                    "/"
                ):
                    key = f"{target.stem}-{member.replace('/', '_')}"
                    (notices / key).write_bytes(jar.read(member))


def stage_r8(source: Path) -> None:
    distribution = INPUTS / "build-tools/build-tools"
    r8 = source / "prebuilts/aosstudio-r8"
    libraries = r8 / "lib"
    libraries.mkdir()
    for jar in sorted((distribution / "lib").glob("r8-*.jar")):
        shutil.copyfile(jar, libraries / jar.name)
    for jar in sorted((distribution / "lib/r8-runtime").glob("*.jar")):
        shutil.copyfile(jar, libraries / jar.name)
    notices = r8 / "notices"
    notices.mkdir()
    for name in ("r8-LICENSE", "r8-LIBRARY-LICENSE"):
        shutil.copyfile(distribution / "licenses" / name, notices / name)
    shutil.copyfile(ROOT / "configs/r8.Android.bp", r8 / "Android.bp")


def build_environment(
    stage: str,
    *,
    graph_miss: bool = False,
    support_hit: bool = False,
) -> dict[str, str]:
    if HOST_ARCH != "x86_64":
        raise ValueError("Both AVD guest ABIs build on a Linux x86_64 host")
    source = STATE / "source"
    host_tools = STATE / "host-tools"
    host_path = STATE / "host-path"
    env = {
        **os.environ,
        "AVD_BUILDER_ROOT": "/",
        "AVD_WORK_DIR": str(WORK),
        "AVD_SOURCE": str(source),
        "AVD_SDK_HISTORY": str(STATE / "sdk-history"),
        "AVD_HOST_TOOLS": str(host_tools),
        "AVD_HOST_PATH": str(host_path),
    }
    for variable in (
        "AVD_WEBVIEW_ARCHIVE",
        "AVD_RELEASE_CACHE",
        "GH_TOKEN",
    ):
        env.pop(variable, None)
    fetch_releases(stage)
    subprocess.run(
        ["bash", "scripts/inputs.sh", stage, "--offline"], env=env, check=True
    )
    env["AVD_GO"] = str((INPUTS / "go").resolve(strict=True))
    prepare(source_archives(), source)
    stage_kotlin(source)
    stage_lint_api(source)
    stage_r8(source)
    openssl = source / HOST_OPENSSL
    openssl.mkdir(parents=True)
    shutil.copyfile(ROOT / "configs/host-openssl.Android.bp", openssl / "Android.bp")
    build_host_tools(source, host_tools, host_path)
    if stage == "plan":
        env["AVD_HOST_FRAMEWORK"] = str(SUPPORT / "host-framework")
        if graph_miss:
            subprocess.run(
                ["bash", "scripts/build-androidx.sh", source, STATE / "androidx-tools"],
                env=env,
                check=True,
            )
        if support_hit:
            restore_support(SUPPORT)
        else:
            SUPPORT.mkdir()
            build_plan_support(env, source, openssl)
    return env


def build_plan_support(env: dict[str, str], source: Path, openssl: Path) -> None:
    inputs = plan_inputs()
    commands = (
        (
            "Prepare the host OpenSSL files",
            "scripts/build-host-openssl.sh",
            [inputs / "openssl-3.5.9.tar.gz", source, openssl / "openssl-3.5.9"],
        ),
        (
            "Build the plan's host Java tools",
            "scripts/build-host-framework.sh",
            [source / "external/jarjar", SUPPORT / "host-framework"],
        ),
        (
            "Generate the SDK history for the plan",
            "scripts/build-sdk-history.sh",
            [inputs, STATE / "sdk-history", source],
        ),
    )
    for description, script, arguments in commands:
        print(description, flush=True)
        subprocess.run(["bash", script, *arguments], env=env, check=True)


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
    plan = cast(Plan, json.loads((directory / "plan.json").read_text()))
    if plan["abi"] != ABI:
        raise ValueError(f"Expected a build plan for {ABI}, got {plan['abi']}")
    return plan


def generate_graph(env: dict[str, str]) -> list[str]:
    print("Generate the Soong and Kati build graph", flush=True)
    GRAPH.mkdir()
    dot_path = GRAPH / "graph.dot"
    graph_command = ["bash", "scripts/build.sh", "graph"]
    with dot_path.open("xb") as dot:
        subprocess.run(graph_command, env=env, stdout=dot, check=True)
    ninja_root = WORK / "soong-avd-probe"
    validators, manifests = scan_manifests(ninja_root, ENTRY)
    validations: set[str] = set()
    while True:
        with dot_path.open() as dot:
            graph = read_graph(dot)
        additional = {
            path for output in graph.producer for path in validators.get(output, [])
        } - validations
        if not additional:
            break
        validations.update(additional)
        del graph
        with dot_path.open("wb") as dot:
            subprocess.run(
                [*graph_command, *sorted(validations)], env=env, stdout=dot, check=True
            )
    configured = graph_configured(graph)
    with (WORK / "minidebug.dot").open() as dot:
        configured.update(graph_configured(read_graph(dot)))
    tar_paths(ninja_root, GRAPH / "configured.tar.zst", sorted(configured))
    (GRAPH / "validations.txt").write_text("\n".join(sorted(validations)))
    for member in sorted(manifests):
        copied = GRAPH / "manifests" / safe_output(member)
        copied.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ninja_root / member, copied)
    return [
        "graph.dot",
        "configured.tar.zst",
        "validations.txt",
        *(f"manifests/{member}" for member in sorted(manifests)),
    ]


def pack_support(env: dict[str, str], *, graph_hit: bool) -> None:
    if graph_hit:
        ninja_root = WORK / "soong-avd-probe"
        shutil.copytree(GRAPH / "manifests", ninja_root)
        extract_archive(GRAPH / "configured.tar.zst", ninja_root)
    subprocess.run(["bash", "scripts/build.sh", "minidebug"], env=env, check=True)
    tar_paths(WORK / "tools", SUPPORT / "minidebug.tar.zst", MINIDEBUG)
    tar_paths(STATE / "sdk-history", SUPPORT / "sdk-history.tar.zst", SDK_HISTORY_FILES)
    subprocess.run(
        [
            "tar",
            "--create",
            "--zstd",
            "--file",
            SUPPORT / "host-openssl.tar.zst",
            "--directory",
            STATE / "source" / HOST_OPENSSL,
            "openssl-3.5.9",
        ],
        check=True,
    )


def extract_archive(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["tar", "--extract", "--zstd", "-f", archive, "-C", destination], check=True
    )


def save_plan(
    destination: Path, cache: ReleaseCache, release: int, fallback: dict[str, Asset]
) -> None:
    assets = cache.assets(release)
    hits: set[Path] = set()
    for directory in (GRAPH, SUPPORT):
        name = cache_output(directory.name)
        if receipt := cache.lookup(release, name, assets=assets, fallback=fallback):
            print(f"Reuse {name}", flush=True)
            archive = STATE / name
            cache.fetch(receipt, archive)
            extract_archive(archive, directory)
            archive.unlink()
            hits.add(directory)
    if hits != {GRAPH, SUPPORT}:
        env = build_environment(
            "plan", graph_miss=GRAPH not in hits, support_hit=SUPPORT in hits
        )
        if GRAPH not in hits:
            graph_members = generate_graph(env)
            archive = STATE / cache_output(GRAPH.name)
            tar_paths(GRAPH, archive, graph_members)
            cache.store(release, archive.name, archive)
            archive.unlink()
        if SUPPORT not in hits:
            pack_support(env, graph_hit=GRAPH in hits)
            archive = STATE / cache_output(SUPPORT.name)
            tar_paths(SUPPORT, archive, [*SUPPORT_ARCHIVES, *HOST_FRAMEWORK])
            cache.store(release, archive.name, archive)
            archive.unlink()

    with (GRAPH / "graph.dot").open() as dot:
        graph = read_graph(dot)
    validations = set((GRAPH / "validations.txt").read_text().splitlines())
    plan = write_plan(graph, validations, GRAPH / "manifests", ENTRY, PLAN)
    configured = GRAPH / "configured.tar.zst"
    members = subprocess.check_output(
        ["tar", "-tf", configured, "-I", "zstd"], text=True
    )
    missing = {
        path for stage in plan["stages"].values() for path in stage["configured"]
    } - set(members.splitlines())
    if missing:
        raise ValueError(
            f"Build graph snapshot is missing configured files: {sorted(missing)}"
        )
    shutil.copyfile(configured, PLAN / configured.name)
    for name in SUPPORT_ARCHIVES:
        shutil.copyfile(SUPPORT / name, PLAN / name)
    files = [
        "plan.json",
        "selection.json",
        configured.name,
        *SUPPORT_ARCHIVES,
        *(
            str(file.relative_to(PLAN))
            for file in sorted((PLAN / "manifests").rglob("*.ninja"))
        ),
    ]
    tar_paths(PLAN, destination, files)


def stage_workspace(plan: Path, stage: str, work: Path) -> None:
    selection: dict[str, list[str]] = json.loads((plan / "selection.json").read_text())
    select_stage(plan / "manifests", work, set(selection[stage]), ENTRY)
    configured = load_plan(plan)["stages"][stage]["configured"]
    tar_paths(
        work / "soong-avd-probe", plan / "configured.tar.zst", configured, extract=True
    )


def validate_image(archive: Path) -> None:
    kernel = INPUTS / "guest-kernel/prebuilts/qemu-kernel" / TARGET["kernel"]
    with subprocess.Popen(
        ["unzip", "-p", archive, f"{ABI}/kernel-ranchu"], stdout=subprocess.PIPE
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
        "data",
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
            # Ninja follows imported symlinks. Guest paths resolve after boot,
            # and NetBpfLoad reads the version marker with readlink().
            guest_path = (
                len(target) > 1 and target[0] == "/" and target[1] in guest_roots
            )
            apex_version = (
                path == product + "system/etc/source_apex_version"
                and len(target) == 1
                and target[0].isdecimal()
            )
            if guest_path or apex_version:
                print(f"build {ninja_path(BUILD + path)}: phony", file=manifest)


def cache_output(stage: str) -> str:
    version = FDROID_LOCK["version"]
    if stage == "image":
        return f"fdroid-{version}-{IMAGE}"
    if stage == "partition-product":
        stage = f"partition-product-fdroid-{version}"
    suffix = "" if ABI == "x86_64" or stage == "plan-support" else f"-{ABI}"
    return f"{stage}{suffix}.tar.zst"


def main_cache_assets(repo: str, branch: str) -> dict[str, Asset]:
    if branch == "main":
        return {}
    baseline = "refs/remotes/origin/main"
    upstream = subprocess.run(
        [
            "git",
            "diff",
            "--quiet",
            baseline,
            "HEAD",
            "--",
            "locks",
            "patches",
            "configs",
            "ci",
            "scripts/source_inputs.py",
            "scripts/plan.py",
            "scripts/input_cache.py",
            "scripts/inputs.sh",
            ":(glob)scripts/build-*.sh",
            ":(exclude)locks/fdroid.json",
        ],
        check=False,
    )
    if upstream.returncode == 1:
        print("Build inputs differ from main. Use only the branch draft.")
        return {}
    upstream.check_returncode()
    cache = ReleaseCache(repo, "main", project="AVD")
    release = cache.find()
    if release is None:
        return {}
    assets = cache.assets(release)
    product = subprocess.run(
        ["git", "diff", "--quiet", baseline, "HEAD", "--", "locks/fdroid.json"],
        check=False,
    )
    if product.returncode == 1:
        names = (cache_output("partition-product"), cache_output("image"))
        assets = {
            name: asset
            for name, asset in assets.items()
            if not any(
                name == changed or name.startswith(f"{changed}.") for changed in names
            )
        }
    else:
        product.check_returncode()
    return assets


def get_plan() -> Plan:
    archive = STATE / PLAN_ARCHIVE
    extract_archive(archive, PLAN)
    archive.unlink()
    return load_plan(PLAN)


def restore_support(directory: Path) -> None:
    subprocess.run(
        [
            "tar",
            "--extract",
            "--zstd",
            "--no-same-owner",
            "--no-same-permissions",
            "--file",
            directory / "host-openssl.tar.zst",
            "--directory",
            STATE / "source" / HOST_OPENSSL,
            "openssl-3.5.9",
        ],
        check=True,
    )
    tar_paths(
        STATE / "host-tools", directory / "minidebug.tar.zst", MINIDEBUG, extract=True
    )
    tar_paths(
        STATE / "sdk-history",
        directory / "sdk-history.tar.zst",
        SDK_HISTORY_FILES,
        extract=True,
    )


def build_job(
    cache: ReleaseCache,
    release: int,
    stage: str,
    destination: Path,
    fallback: dict[str, Asset],
) -> None:
    plan = get_plan()
    info = plan["stages"][stage]
    if stage == "partition-product":
        fetch_fdroid()
    env = build_environment("build")
    restore_support(PLAN)
    stage_workspace(PLAN, stage, WORK)
    tree = WORK / "soong-avd-probe"
    assets = cache.assets(release)
    archive = STATE / "upstream.tar.zst"
    inputs = info["parents"]
    for parent, paths in inputs.items():
        receipt = cache.lookup(
            release, cache_output(parent), assets=assets, fallback=fallback
        )
        if receipt is None:
            raise ValueError(f"The branch has no completed output for {parent}")
        cache.fetch(receipt, archive)
        tar_paths(tree, archive, paths, extract=True)
        archive.unlink()
    register_guest_links(WORK, [path for paths in inputs.values() for path in paths])
    subprocess.run(["bash", "scripts/build.sh", "stage", stage], env=env, check=True)
    if stage == "image":
        image = tree / IMAGE_OUTPUT
        validate_image(image)
        image.replace(destination)
    else:
        tar_paths(tree, destination, info["exports"])


def verify_image(archive: Path) -> None:
    if not archive.is_file():
        raise FileNotFoundError(archive)
    expected_host = {"x86_64": "x86_64", "arm64-v8a": "aarch64"}[ABI]
    if HOST_ARCH != expected_host:
        raise ValueError(f"Verification of {ABI} requires a {expected_host} host")
    fetch_releases("verify")
    with TemporaryDirectory(prefix="samples.", dir=STATE) as directory:
        samples = Path(directory) / "built"
        env = {
            **os.environ,
            "AVD_ARCHIVE": str(archive),
            "AVD_VERIFY_GUI": "1",
            "AVD_JAVA_APK": str(samples / "java-app-debug.apk"),
            "AVD_KOTLIN_APK": str(samples / "kotlin-app-debug.apk"),
            "AVD_AAC_PROBE": str(samples / "aac-codec-probe.jar"),
        }
        env.pop("GH_TOKEN", None)
        subprocess.run(
            ["bash", "scripts/inputs.sh", "verify", "--offline"], env=env, check=True
        )
        subprocess.run(
            ["bash", "scripts/build-samples.sh", samples], env=env, check=True
        )
        subprocess.run(["bash", "scripts/verify.sh"], env=env, check=True)


def verify(cache: ReleaseCache, release: int, fallback: dict[str, Asset]) -> None:
    receipt = cache.lookup(release, cache_output("image"), fallback=fallback)
    if receipt is None:
        raise ValueError("The branch has no AVD image to verify")
    archive = STATE / IMAGE
    cache.fetch(receipt, archive)
    verify_image(archive)
    output("image", str(archive.relative_to(ROOT)))
    output("fdroid_version", FDROID_LOCK["version"])
    output("fdroid_source", FDROID_LOCK["source_url"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "lookup",
            "build",
            "matrices",
            "verify",
            "workspace",
            "inputs",
            "local",
        ),
    )
    parser.add_argument("stage")
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--work", type=Path)
    parser.add_argument(
        "--base-assets", default=os.environ.get("AVD_BASE_ASSETS") or "{}"
    )
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.command == "workspace":
        if args.directory is None or args.work is None:
            parser.error("workspace requires --directory and --work")
        load_plan(args.directory)
        stage_workspace(args.directory, args.stage, args.work)
        return
    ensure_disk()
    if args.command == "local":
        os.environ.pop("GITHUB_REPOSITORY", None)
        if args.stage == "verify":
            verify_image(OUT / "local" / IMAGE)
            return
        if args.stage not in {"build", "preflight"}:
            parser.error("The local stage must be build, preflight, or verify")
        with (STATE / "debian-packages.tsv").open("w") as report:
            subprocess.run(
                ["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\n"],
                stdout=report,
                check=True,
            )
        if args.stage == "build":
            fetch_fdroid()
        env = build_environment("plan", graph_miss=True)
        subprocess.run(["bash", "scripts/build.sh", args.stage], env=env, check=True)
        return
    if args.command == "inputs":
        if args.stage != "plan":
            parser.error("Only plan populates the input cache")
        plan_inputs()
        source_archives()
        return
    repo, branch = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF_NAME"]
    cache = ReleaseCache(repo, branch, project="AVD")
    fallback: dict[str, Asset] = json.loads(args.base_assets)
    if args.command == "lookup":
        release = cache.find()
        assets = cache.assets(release) if release is not None else {}
        if args.stage == "plan":
            hit = False
            fallback = main_cache_assets(repo, branch)
            output("base_assets", json.dumps(fallback, separators=(",", ":")))
            graph_miss = (
                cache.lookup(
                    release, cache_output(GRAPH.name), assets=assets, fallback=fallback
                )
                is None
            )
            support_miss = (
                cache.lookup(
                    release,
                    cache_output(SUPPORT.name),
                    assets=assets,
                    fallback=fallback,
                )
                is None
            )
            output("graph_miss", str(graph_miss).lower())
            needs_inputs = graph_miss or support_miss
        else:
            hit = (
                cache.lookup(
                    release, cache_output(args.stage), assets=assets, fallback=fallback
                )
                is not None
            )
            needs_inputs = not hit
        output("hit", "true" if hit else "false")
        output("needs_inputs", str(needs_inputs).lower())
        print(f"{'Reuse' if hit else 'Build'} {cache_output(args.stage)}")
        return
    if args.command == "build":
        if args.stage == "plan":
            save_plan(STATE / PLAN_ARCHIVE, cache, cache.ensure(), fallback)
            return
        destination = STATE / cache_output(args.stage)
        release = cache.find()
        if release is None:
            raise ValueError("The branch draft Release disappeared")
        build_job(cache, release, args.stage, destination, fallback)
        cache.store(release, destination.name, destination)
        return
    if args.command == "matrices":
        output(
            "matrices", json.dumps(load_plan(PLAN)["matrices"], separators=(",", ":"))
        )
        return
    release = cache.find()
    if release is None:
        raise ValueError("The branch draft Release disappeared")
    verify(cache, release, fallback)


if __name__ == "__main__":
    main()
