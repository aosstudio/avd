"""Build one AVD stage and exchange its declared outputs."""

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
from typing import cast
from zipfile import ZipFile

from input_cache import Download, InputCache
from plan import (
    BUILD,
    NDK_HEADERS_STAMP,
    NDK_INCLUDE,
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
from release_cache import ReleaseCache
from source_inputs import (
    ARCHIVE_LOCKS,
    SDK_PLATFORM_FILES,
    Project,
    checkout,
    files,
    generated_api_files,
    historical_platform_files,
    prepare,
    projects,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
STATE = OUT / "split"
PLAN = STATE / "plan"
GRAPH = STATE / "plan-graph"
SUPPORT = STATE / "plan-support"
WORK = STATE / "work"
IMAGE = "aosstudio-lineageos-24.0-api-37-x86_64.zip"
IMAGE_OUTPUT = Path(PRODUCT.removeprefix(BUILD) + "sdk-repo-linux-system-images.zip")
ROOT_SETUP = PRODUCT.removeprefix(BUILD) + "root/init.environ.rc"
ROOT_SETUP_STAGES = {"install", "partition-system"}
ENTRY = "combined-lineage_sdk_phone_x86_64.ninja"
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
SOURCE_CACHE_SAMPLES = {
    "build/blueprint",
    "external/go-cmp",
    "external/rust/android-crates-io/crates/android_log-sys",
    "prebuilts/clang/host/linux-x86/soong",
    "external/emboss",
}
HOST_BOOTSTRAP_PROJECTS = {"build/make", "external/one-true-awk"}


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


def registry_input_cache() -> InputCache:
    repository = os.environ["GITHUB_REPOSITORY"].lower()
    return InputCache(
        f"ghcr.io/{repository}-build-inputs",
        ["--registry-config", os.environ["AVD_GHCR_CONFIG"]],
    )


def restore_releases(stage: str) -> None:
    lock = json.loads((ROOT / "locks/inputs.json").read_text())
    entries = {
        role: Download(entry["name"], entry["url"], entry["sha256"])
        for role, entry in lock["releases"].items()
    }
    webview = lock["webview"]
    entries["webview"] = Download(
        webview["name"], webview["url"], webview["archive_sha256"]
    )
    cache = registry_input_cache()
    inputs = list(entries.values())
    archive_dir = OUT / "archives"
    if stage == "seed":
        cache.seed(inputs, archive_dir)
    else:
        roles = ["jdk", "guest-kernel", "webview"]
        if stage == "verify":
            roles.extend(
                [
                    "emulator",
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
        cache.restore(inputs, [entries[role] for role in roles], archive_dir)


def plan_inputs(*, seed: bool) -> Path:
    lock = json.loads((ROOT / "locks/inputs.json").read_text())
    inputs = [Download(**entry) for entry in lock["plan_inputs"]]
    directory = OUT / "plan-archives"
    cache = registry_input_cache()
    if seed:
        cache.seed(inputs, directory)
    else:
        cache.restore(inputs, inputs, directory)
    return directory


def source_archives(*, seed: bool) -> Path:
    directory = OUT / "source-archives"
    cache = registry_input_cache()
    groups = [[project.archive for project in projects(lock)] for lock in ARCHIVE_LOCKS]
    groups.append(list(files().values()))
    for inputs in groups:
        if seed:
            cache.seed(inputs, directory)
        else:
            cache.restore(inputs, inputs, directory)
    return directory


def check_source_cache() -> None:
    cache = registry_input_cache()
    directory = OUT / "source-archives"
    bootstrap: list[Project] = []
    for lock in ARCHIVE_LOCKS:
        selection = projects(lock)
        samples = [
            project.archive
            for project in selection
            if str(project.path) in SOURCE_CACHE_SAMPLES
        ]
        if len(samples) != 1:
            raise ValueError(f"Expected one source cache sample for {lock}")
        for project in selection:
            if str(project.path) in HOST_BOOTSTRAP_PROJECTS:
                bootstrap.append(project)
                samples.append(project.archive)
        cache.restore([project.archive for project in selection], samples, directory)
    source_files = files()
    api = source_files[PurePosixPath("prebuilts/sdk/37.0/public/api/android.txt")]
    cache.restore(list(source_files.values()), [api], directory)

    source = STATE / "source"
    host_tools = STATE / "host-tools"
    checkout(
        sorted(bootstrap, key=lambda project: project.path.parts), directory, source
    )
    build_host_tools(source, host_tools, STATE / "host-path")

    acp_source = source / "build/make/tools/acp/acp.c"
    acp_copy = STATE / "acp-copy.c"
    subprocess.run([host_tools / "acp", acp_source, acp_copy], check=True)
    if acp_source.read_bytes() != acp_copy.read_bytes():
        raise ValueError("The rebuilt acp did not copy the source sample")
    result = subprocess.check_output(
        [host_tools / "one-true-awk", "{ total += $1 } END { print total }"],
        input=b"3\n5\n",
    )
    if result != b"8\n":
        raise ValueError("The rebuilt awk did not sum the sample")
    print("Built and verified acp and One True Awk from cached sources offline.")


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
    distribution = OUT / "inputs/kotlin-compiler/kotlinc"
    compiler = source / "external/kotlinc"
    shutil.copytree(distribution / "bin", compiler / "bin")
    shutil.copytree(distribution / "lib", compiler / "lib", dirs_exist_ok=True)
    shutil.copytree(distribution / "license", compiler / "license")
    shutil.copyfile(distribution / "license/LICENSE.txt", compiler / "LICENSE")
    shutil.copyfile(ROOT / "configs/kotlin.Android.bp", compiler / "Android.bp")


def stage_lint_api(source: Path) -> None:
    distribution = OUT / "inputs/cmdline-tools/cmdline-tools"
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
    distribution = OUT / "inputs/build-tools/build-tools"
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
    stage: str, *, graph_miss: bool = False, support_hit: bool = False
) -> dict[str, str]:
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
        "AVD_BUILD_CACHE",
        "AVD_WEBVIEW_ARCHIVE",
        "AVD_RELEASE_CACHE",
        "GH_TOKEN",
    ):
        env.pop(variable, None)
    restore_releases(stage)
    subprocess.run(
        ["bash", "scripts/inputs.sh", stage, "--offline"], env=env, check=True
    )
    env["AVD_GO"] = str((OUT / "inputs/go").resolve(strict=True))
    prepare(source_archives(seed=False), source)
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
    inputs = plan_inputs(seed=False)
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
    return cast(Plan, json.loads((directory / "plan.json").read_text()))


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


def save_plan(destination: Path, cache: ReleaseCache, release: int) -> None:
    assets = cache.assets(release)
    hits: set[Path] = set()
    for directory in (GRAPH, SUPPORT):
        name = cache_output(directory.name)
        if receipt := cache.lookup(release, name, assets=assets):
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
    selected = set(selection[stage])
    if stage in ROOT_SETUP_STAGES:
        # The Kati install recipe also creates the guest root directories and links.
        selected.add(BUILD + ROOT_SETUP)
    select_stage(plan / "manifests", work, selected, ENTRY)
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
    return IMAGE if stage == "image" else f"{stage}.tar.zst"


def get_plan() -> Plan:
    archive = STATE / "plan.tar.zst"
    extract_archive(archive, PLAN)
    archive.unlink()
    return load_plan(PLAN)


def stage_inputs(plan: Plan, stage: str) -> dict[str, list[str]]:
    inputs = dict(plan["stages"][stage]["parents"])
    for parent, paths in inputs.items():
        if stage in ROOT_SETUP_STAGES and ROOT_SETUP in paths:
            inputs[parent] = [path for path in paths if path != ROOT_SETUP]
        if NDK_HEADERS_STAMP in paths:
            headers = {
                path
                for path in plan["stages"][parent]["exports"]
                if path.startswith(NDK_INCLUDE)
            }
            if not headers:
                raise ValueError(
                    f"{parent} exports the NDK header stamp without headers"
                )
            inputs[parent] = sorted(headers.union(inputs[parent]))
    return inputs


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


def build_job(cache: ReleaseCache, release: int, stage: str, destination: Path) -> None:
    plan = get_plan()
    info = plan["stages"][stage]
    env = build_environment("build")
    restore_support(PLAN)
    stage_workspace(PLAN, stage, WORK)
    tree = WORK / "soong-avd-probe"
    assets = cache.assets(release)
    archive = STATE / "upstream.tar.zst"
    inputs = stage_inputs(plan, stage)
    for parent, paths in inputs.items():
        receipt = cache.lookup(release, cache_output(parent), assets=assets)
        if receipt is None:
            raise ValueError(f"The branch has no completed output for {parent}")
        cache.fetch(receipt, archive)
        tar_paths(tree, archive, paths, extract=True)
        archive.unlink()
    register_guest_links(WORK, [path for paths in inputs.values() for path in paths])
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
    env = {
        **os.environ,
        "AVD_ARCHIVE": str(archive),
        "AVD_VERIFY_GUI": "1",
        "AVD_JAVA_APK": str(samples / "java-app-debug.apk"),
        "AVD_KOTLIN_APK": str(samples / "kotlin-app-debug.apk"),
        "AVD_AAC_PROBE": str(samples / "aac-codec-probe.jar"),
    }
    env.pop("GH_TOKEN", None)
    restore_releases("verify")
    subprocess.run(
        ["bash", "scripts/inputs.sh", "verify", "--offline"], env=env, check=True
    )
    subprocess.run(["bash", "scripts/build-samples.sh", samples], env=env, check=True)
    subprocess.run(["bash", "scripts/verify.sh"], env=env, check=True)
    output("image", str(archive))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=("lookup", "build", "matrices", "verify", "workspace", "inputs"),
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
    if args.command == "inputs":
        if args.stage == "cache-check":
            check_source_cache()
            return
        if args.stage != "plan":
            parser.error("Only plan populates the input cache")
        restore_releases("seed")
        plan_inputs(seed=True)
        source_archives(seed=True)
        return
    cache = ReleaseCache(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF_NAME"])
    if args.command == "lookup":
        release = cache.find()
        assets = cache.assets(release) if release is not None else {}
        if args.stage == "plan":
            hit = False
            graph_miss = cache_output(GRAPH.name) not in assets
            support_miss = cache_output(SUPPORT.name) not in assets
            output("graph_miss", str(graph_miss).lower())
            needs_inputs = graph_miss or support_miss
        else:
            hit = release is not None and (
                cache.lookup(release, cache_output(args.stage), assets=assets)
                is not None
            )
            needs_inputs = not hit
        output("hit", "true" if hit else "false")
        output("needs_inputs", str(needs_inputs).lower())
        print(f"{'Reuse' if hit else 'Build'} {cache_output(args.stage)}")
        return
    if args.command == "build":
        destination = STATE / cache_output(args.stage)
        if args.stage == "plan":
            save_plan(destination, cache, cache.ensure())
            return
        release = cache.find()
        if release is None:
            raise ValueError("The branch draft Release disappeared")
        build_job(cache, release, args.stage, destination)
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
    verify(cache, release)


if __name__ == "__main__":
    main()
