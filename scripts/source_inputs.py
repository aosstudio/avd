"""Recreate a LineageOS checkout from audited, pinned upstream archives."""

import argparse
from base64 import b64decode
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile, ZipInfo

from input_cache import Download
from target import ABI, TARGET

LOCKS = Path(__file__).resolve().parents[1] / "locks"
ANDROIDX_MAVEN = PurePosixPath("prebuilts/sdk/current/androidx/m2repository")
SDK_PLATFORM_FILES = (
    "android.jar",
    "core-for-system-modules.jar",
    "framework.aidl",
    "org.apache.http.legacy.jar",
)
ARCHIVE_LOCKS = (
    "source-archives.json",
    "system-archives.json",
    "rust-archives.json",
    "toolchain-archives.json",
    "graph-archives.json",
)


def relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError(f"Invalid source path {value}")
    return path


@dataclass(frozen=True)
class Project:
    path: PurePosixPath
    commit: str
    archive: Download
    strip_prefix: bool
    links: tuple[tuple[PurePosixPath, PurePosixPath], ...]


@dataclass(frozen=True)
class AndroidxArtifact:
    binary: Download
    pom: Download
    notice: str | None


def androidx_artifacts() -> dict[PurePosixPath, AndroidxArtifact]:
    entries = json.loads((LOCKS / "androidx-artifacts.json").read_text())
    artifacts = {}
    for coordinate, entry in entries.items():
        path = relative(coordinate)
        checksum = entry["sha256"]
        pom = path.with_suffix(".pom")
        pom_checksum = entry["pom_sha256"]
        origin = "https://dl.google.com/dl/android/maven2"
        query = ""
        suffix = ""
        if snapshot := entry.get("snapshot"):
            if re.fullmatch(r"[0-9a-f]{40}", snapshot) is None:
                raise ValueError(f"Invalid AndroidX snapshot for {path}")
            section = (
                "support"
                if path.parts[:3] == ("com", "android", "support")
                else "androidx"
            )
            origin = (
                "https://android.googlesource.com/platform/prebuilts/sdk"
                f"/+/{snapshot}/current/{section}/m2repository"
            )
            query = "?format=TEXT"
            suffix = ".b64"
        artifacts[ANDROIDX_MAVEN / path] = AndroidxArtifact(
            Download(
                f"{checksum}-{path.name}{suffix}",
                f"{origin}/{path}{query}",
                checksum,
            ),
            Download(
                f"{pom_checksum}-{pom.name}{suffix}",
                f"{origin}/{pom}{query}",
                pom_checksum,
            ),
            entry.get("notice"),
        )
    return artifacts


def files() -> dict[PurePosixPath, Download]:
    entries = json.loads((LOCKS / "source-files.json").read_text())
    inputs = {
        relative(entry["path"]): Download(entry["name"], entry["url"], entry["sha256"])
        for entry in entries
        if entry.get("abi", ABI) == ABI
    }
    modules: dict[str, dict[str, dict[str, str]]] = json.loads(
        (LOCKS / "sdk-module-apis.json").read_text()
    )
    for snapshot, signatures in modules.items():
        for filename, entry in signatures.items():
            path = relative(entry["path"])
            target = PurePosixPath("prebuilts/sdk") / path
            if target in inputs:
                raise ValueError(f"Duplicate source file {target}")
            inputs[target] = Download(
                f"sdk-{'-'.join(path.parts)}.b64",
                f"{snapshot}/{relative(filename)}?format=TEXT",
                entry["sha256"],
            )
    for path, artifact in androidx_artifacts().items():
        for target, download in (
            (path, artifact.binary),
            (path.with_suffix(".pom"), artifact.pom),
        ):
            if target in inputs:
                raise ValueError(f"Duplicate source file {target}")
            inputs[target] = download
    return inputs


def generated_api_files() -> list[Path]:
    configuration = LOCKS.parent / "configs/sdk-baselines.tsv"
    paths = [
        Path("37.0/public/api/android-non-updatable.txt"),
        Path("37.0/public/api/android-non-updatable-removed.txt"),
        Path("37.0/system/api/android-non-updatable.txt"),
        Path("37.0/system/api/android-non-updatable-removed.txt"),
        Path("37.0/system-server/api/android.txt"),
        Path("37.0/system-server/api/android-non-updatable.txt"),
        Path("37.0/system-server/api/android-removed.txt"),
        Path("37.0/module-lib/api/android.txt"),
        Path("37.0/module-lib/api/android-non-updatable.txt"),
        Path("37.0/module-lib/api/android-non-updatable-removed.txt"),
        Path("37.0/test/api/android.txt"),
        Path("37.0/test/api/android-non-updatable.txt"),
        Path("37.0/test/api/android-removed.txt"),
        Path("37.0/test/api/android-non-updatable-removed.txt"),
    ]
    for line in configuration.read_text().splitlines():
        module, _directory, scopes, *_flags = line.split("\t", maxsplit=3)
        for scope in scopes.split():
            directory = Path("37.0") / scope / "api"
            paths.extend(
                (directory / f"{module}.txt", directory / f"{module}-removed.txt")
            )
    return paths


def historical_platform_files() -> list[Path]:
    lock = json.loads((LOCKS / "inputs.json").read_text())
    paths = [Path("historical-sdk-NOTICE")]
    for api, scopes in lock["historical_sdk_apis"].items():
        paths.append(Path(api) / "public/framework.aidl")
        for scope in scopes:
            directory = Path(api) / scope
            paths.append(directory / "android.jar")
    for api in lock["historical_sdk_core_modules"]:
        paths.append(Path(api) / "public/core-for-system-modules.jar")
    return paths


def projects(archive_lock: str = "source-archives.json") -> list[Project]:
    lock = json.loads((LOCKS / "inputs.json").read_text())
    snapshot = (LOCKS / "lineage-24.0.xml").read_bytes()
    if sha256(snapshot).hexdigest() != lock["lineage"]["manifest_sha256"]:
        raise ValueError("The LineageOS manifest checksum does not match its lock")
    manifest = ElementTree.fromstring(snapshot)
    entries = {
        node.get("path", node.attrib["name"]): node
        for node in manifest.findall("project")
    }
    default = manifest.find("default")
    if default is None:
        raise ValueError("Missing default remote in the LineageOS lock")
    remotes = {
        node.attrib["name"]: node.attrib["fetch"] for node in manifest.findall("remote")
    }
    hashes: dict[str, dict[str, str]] = json.loads((LOCKS / archive_lock).read_text())
    if archive_lock == "source-archives.json":
        libxaac = lock["libxaac"]
        hashes["external/libxaac"] = {
            "sha256": libxaac["sha256"],
            "tree": libxaac["tree"],
        }
        if entries["external/libxaac"].attrib["revision"] != libxaac["commit"]:
            raise ValueError("The libxaac and LineageOS revisions differ")

    result = []
    for value, expected in hashes.items():
        if expected.get("abi", ABI) != ABI:
            continue
        path = relative(value)
        owner = next(
            (entry for entry in (path, *path.parents) if str(entry) in entries), None
        )
        if owner is None or "repository" in expected:
            commit = expected.get("commit", "")
            if not re.fullmatch(r"[0-9a-f]{40}", commit):
                raise ValueError(f"No pinned upstream revision for {path}")
            repository = relative(expected["repository"])
            external_subtree = relative(expected["subtree"])
            url = f"https://android.googlesource.com/{repository}/+archive/{commit}/{external_subtree}.tar.gz"
            filename = f"{'__'.join(path.parts)}-{commit}.tar.gz"
            result.append(
                Project(
                    path,
                    commit,
                    Download(filename, url, expected.get("sha256"), expected["tree"]),
                    strip_prefix=False,
                    links=(),
                )
            )
            continue
        node = entries[str(owner)]
        name = node.attrib["name"]
        relative(name)
        commit = node.attrib["revision"]
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError(f"Unpinned LineageOS project {path}")
        remote = remotes[node.get("remote", default.attrib["remote"])]
        if remote == "https://github.com/" and owner == path:
            url = f"https://codeload.github.com/{name}/tar.gz/{commit}"
        elif remote == "https://android.googlesource.com/":
            subtree = f"/{path.relative_to(owner)}" if owner != path else ""
            url = f"{remote}{name}/+archive/{commit}{subtree}.tar.gz"
        else:
            raise ValueError(f"Unexpected source remote {remote}")
        filename = f"{'__'.join(path.parts)}-{commit}.tar.gz"
        result.append(
            Project(
                path,
                commit,
                Download(filename, url, expected.get("sha256"), expected.get("tree")),
                strip_prefix=remote == "https://github.com/",
                links=tuple(
                    (relative(link.attrib["src"]), relative(link.attrib["dest"]))
                    for link in node.findall("linkfile")
                    if owner == path
                ),
            )
        )
    return sorted(result, key=lambda project: project.path.parts)


def unpack(
    project: Project, archives: Path, source: Path, links: dict[Path, str]
) -> None:
    archive = archives / project.archive.name
    target = source / project.path
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    if parent.resolve() != parent:
        raise ValueError(f"Project parent traverses a symlink: {parent}")
    with TemporaryDirectory(dir=parent) as scratch:
        payload = Path(scratch)

        def filter_member(
            member: tarfile.TarInfo, destination: str
        ) -> tarfile.TarInfo | None:
            try:
                return tarfile.data_filter(member, destination)
            except tarfile.LinkOutsideDestinationError:
                if not member.issym() or PurePosixPath(member.linkname).is_absolute():
                    raise
                path = relative(member.name)
                if project.strip_prefix:
                    path = relative(str(PurePosixPath(*path.parts[1:])))
                links[target / path] = member.linkname
                return None

        with tarfile.open(archive, mode="r|gz") as stream:
            stream.extractall(payload, filter=filter_member)
        if project.strip_prefix:
            (payload,) = payload.iterdir()
            if not payload.is_dir() or not payload.name.endswith(f"-{project.commit}"):
                raise ValueError(f"Unexpected codeload archive root in {archive.name}")
        if target.exists() or target.is_symlink():
            raise FileExistsError(target)
        payload.rename(target)


def checkout(selection: list[Project], archives: Path, source: Path) -> None:
    source = source.resolve()
    source.mkdir(parents=True)
    links = {
        source / "Android.bp": "build/soong/root.bp",
        source / "bootstrap.bash": "build/soong/bootstrap.bash",
    }
    for project in selection:
        unpack(project, archives, source, links)
        for origin, destination in project.links:
            link = source / destination
            links[link] = os.path.relpath(source / project.path / origin, link.parent)
    for link, target in links.items():
        parent = link.parent.resolve()
        if parent != link.parent or not (parent / target).resolve().is_relative_to(
            source
        ):
            raise ValueError(f"Source link escapes the checkout: {link}")
        parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)


def stage_foundation_maven(source: Path) -> None:
    foundation = source / "prebuilts/tools/common/m2/aosstudio-foundation"
    licenses = foundation / "licenses"
    shutil.copyfile(
        LOCKS.parent / "configs/maven-foundation.Android.bp", foundation / "Android.bp"
    )
    formatter = foundation / "google-java-format"
    shutil.copyfile(LOCKS.parent / "tools/google-java-format.sh", formatter)
    formatter.chmod(0o755)
    with ZipFile(foundation / "google-java-format-1.27.0-all-deps.jar") as archive:
        (licenses / "java-formatter-checker-qual").write_bytes(
            archive.read("META-INF/LICENSE.txt")
        )
    shutil.copyfile(source / "external/guava/LICENSE", licenses / "guava")
    for filename, jar, member in (
        ("caffeine", "caffeine-3.2.2.jar", "META-INF/LICENSE"),
        ("javax-annotation", "javax.annotation-api-1.3.2.jar", "META-INF/LICENSE.txt"),
        ("dataflow", "dataflow-errorprone-3.39.0.jar", "META-INF/LICENSE.txt"),
    ):
        with ZipFile(foundation / "jars" / jar) as archive:
            (licenses / filename).write_bytes(archive.read(member))


def stage_dialer_notices(source: Path) -> None:
    dialer = source / "packages/apps/Dialer/prebuilts"
    for name, jar, suffix in (
        ("mime4j-core", "apache-mime4j-core-0.8.15.jar", ""),
        ("mime4j-dom", "apache-mime4j-dom-0.8.15.jar", ""),
        ("commons-io", "commons-io-2.19.0.jar", ".txt"),
    ):
        with ZipFile(dialer / jar) as dependency:
            for notice_kind in ("LICENSE", "NOTICE"):
                (dialer / f"{name}-{notice_kind}").write_bytes(
                    dependency.read(f"META-INF/{notice_kind}{suffix}")
                )


def stage_room_processor_notices(source: Path) -> None:
    processor = source / ANDROIDX_MAVEN.parent / "room-processor"
    with (processor / "NOTICE").open("xb") as notices:
        notices.write((source / "build/soong/licenses/LICENSE").read_bytes())
        for jar in sorted(processor.glob("*.jar")):
            with ZipFile(jar) as archive:
                for member in sorted(archive.namelist()):
                    if member.endswith("/"):
                        continue
                    if (
                        PurePosixPath(member)
                        .name.upper()
                        .startswith(("LICENSE", "NOTICE"))
                    ):
                        notices.write(f"\n\n{jar.name}: {member}\n\n".encode())
                        notices.write(archive.read(member))


def stage_slice(source: Path) -> None:
    slices = source / "external/androidx-slice"
    shutil.copyfile(LOCKS.parent / "configs/slice.Android.bp", slices / "Android.bp")
    core = slices / "slice-core"
    manifest = (core / "src/main/AndroidManifest.xml").read_text()
    (core / "AndroidManifest.xml").write_text(
        manifest.replace("<manifest ", '<manifest package="androidx.slice.core" ', 1)
    )
    for name in ("builders", "view"):
        manifest_path = slices / f"slice-{name}/AndroidManifest.xml"
        manifest_path.write_text(f'<manifest package="androidx.slice.{name}" />\n')


def prepare(archives: Path, source: Path) -> None:
    selection = sorted(
        (project for lock in ARCHIVE_LOCKS for project in projects(lock)),
        key=lambda project: project.path.parts,
    )
    if len({project.path for project in selection}) != len(selection):
        raise ValueError("A project occurs in multiple source locks")
    checkout(selection, archives, source)
    for path, download in files().items():
        archive = archives / download.name
        payload = archive.read_bytes()
        output = source / path
        if not output.parent.resolve().is_relative_to(source.resolve()):
            raise ValueError(f"Source overlay path escapes the checkout: {path}")
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as file:
            file.write(
                b64decode(payload) if download.name.endswith(".b64") else payload
            )

    bindgen_bin = source / "prebuilts/clang/host/linux-x86/clang-r584948/bin"
    for name in ("clang", "clang-22"):
        (bindgen_bin / name).chmod(0o755)
    (bindgen_bin / "clang-real").symlink_to("clang-22")

    stage_foundation_maven(source)
    shutil.copyfile(
        LOCKS.parent / "tools/KspWithOptions.java",
        source / "external/ksp/aosstudio-cli/KspWithOptions.java",
    )
    appfunctions = source / ANDROIDX_MAVEN.parent / "appfunctions-processor"
    with ZipFile(appfunctions / "appfunctions-compiler-1.0.0-alpha08.jar") as compiler:
        (appfunctions / "LICENSE.txt").write_bytes(
            compiler.read(
                "META-INF/androidx/appfunctions/appfunctions-compiler/LICENSE.txt"
            )
        )
    bootanimation_tools = source / "prebuilts/tools-lineage"
    bootanimation_tools.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        LOCKS.parent / "configs/mogrify.Android.bp", bootanimation_tools / "Android.bp"
    )
    shutil.copyfile(LOCKS.parent / "tools/mogrify.sh", bootanimation_tools / "mogrify")
    (bootanimation_tools / "mogrify").chmod(0o755)
    stage_dialer_notices(source)
    stage_room_processor_notices(source)
    stage_slice(source)
    jetifier = source / "external/aosstudio-jetifier"
    notices = jetifier / "notices"
    notices.mkdir()
    shutil.copyfile(
        LOCKS.parent / "configs/jetifier.Android.bp", jetifier / "Android.bp"
    )
    shutil.copyfile(source / "build/soong/licenses/LICENSE", notices / "Apache-2.0.txt")
    shutil.copyfile(
        source
        / "external/perfmark/agent/src/main/resources/io/perfmark/agent/third_party/asm/LICENSE",
        notices / "ASM-LICENSE.txt",
    )
    for jar, member in (
        ("commons-cli-1.3.1", "NOTICE"),
        ("jdom2-2.0.6", "LICENSE"),
    ):
        with ZipFile(jetifier / f"lib/{jar}.jar") as dependency:
            (notices / f"{jar}-{member}.txt").write_bytes(
                dependency.read(f"META-INF/{member}.txt")
            )
    merger = source / "prebuilts/aosstudio-manifest-merger"
    notices = merger / "notices"
    notices.mkdir()
    shutil.copyfile(
        LOCKS.parent / "configs/manifest-merger.Android.bp", merger / "Android.bp"
    )
    for merger_jar in sorted((merger / "lib").glob("*.jar")):
        with ZipFile(merger_jar) as dependency:
            (notices / f"{merger_jar.stem}-NOTICE").write_bytes(
                dependency.read("NOTICE")
            )
    for component in (
        "appsearch",
        "graphics-core",
        "interpolator",
        "recyclerview",
        "viewpager2",
    ):
        shutil.copyfile(
            LOCKS.parent / f"configs/{component}.Android.bp",
            source / f"external/androidx-{component}/Android.bp",
        )
    for component in ("appsearch", "viewpager2"):
        manifest = source / f"external/androidx-{component}/AndroidManifest.xml"
        manifest.write_text(f'<manifest package="androidx.{component}" />\n')
    shutil.copyfile(
        LOCKS.parent / "configs/recyclerview.AndroidManifest.xml",
        source / "external/androidx-recyclerview/AndroidManifest.xml",
    )
    glide_notice = source / "prebuilts/maven_repo/bumptech/LICENSE"
    with glide_notice.open("ab") as notice:
        notice.write(b"\n\n")
        notice.write((LOCKS.parent / "configs/glide-NOTICE").read_bytes())
        notice.write(b"\n")
        notice.write((source / "external/guava/LICENSE").read_bytes())

    ndk = source / "prebuilts/ndk"
    shutil.copyfile(LOCKS.parent / "configs/ndk-headers.Android.bp", ndk / "Android.bp")
    cpufeatures = ndk / "current/sources/android/cpufeatures"
    copyright_notice, closing, _ = (
        (cpufeatures / "cpu-features.c").read_text().partition("*/")
    )
    if (
        not closing
        or "Redistribution and use in source and binary forms" not in copyright_notice
    ):
        raise ValueError("The locked NDK CPU features BSD notice is missing")
    (cpufeatures / "NOTICE.bsd").write_text(copyright_notice + closing + "\n")
    shutil.copytree(
        LOCKS.parent / "tools/pocketfft",
        source / "external/aosstudio-pocketfft",
        dirs_exist_ok=True,
    )

    for path, artifact in androidx_artifacts().items():
        if artifact.notice:
            library = source / path
            with (
                ZipFile(library) as contents,
                library.with_name("LICENSE.txt").open("xb") as file,
            ):
                file.write(contents.read(artifact.notice))

    wear_manifest = "wear-compose-foundation.AndroidManifest.xml"
    shutil.copyfile(
        LOCKS.parent / "configs" / wear_manifest,
        source / ANDROIDX_MAVEN.parent / wear_manifest,
    )
    sdk = source / "prebuilts/sdk"
    car_ui = sdk / "current/aaos-libs"
    shutil.copyfile(LOCKS.parent / "configs/car-ui.Android.bp", car_ui / "Android.bp")
    shutil.copyfile(LOCKS.parent / "LICENSE", car_ui / "LICENSE")
    for filename, origin in (
        ("Android.bp", LOCKS.parent / "configs/sdk-baselines.Android.bp"),
        (
            "37.0/public/api/art-incompatibilities.txt",
            LOCKS.parent / "configs/art-public-incompatibilities.txt",
        ),
        ("LICENSE.libcore", source / "libcore/LICENSE"),
        ("NOTICE.libcore", source / "libcore/NOTICE"),
        ("NOTICE.libcore-ojluni", source / "libcore/ojluni/src/main/NOTICE"),
        ("LICENSE.icu-runtime-history", source / "external/icu/LICENSE"),
    ):
        with (sdk / filename).open("xb") as file:
            file.write(origin.read_bytes())

    patches = LOCKS.parent / "patches"
    order = (patches / "lineage/series.tsv").read_text().splitlines()
    for line in order:
        scope, name = line.split("\t")
        directory = source if scope == "." else source / relative(scope)
        subprocess.run(
            [
                "patch",
                "--batch",
                "--forward",
                "--fuzz=0",
                "--no-backup-if-mismatch",
                "-p1",
                "-d",
                directory,
                "-i",
                patches / "lineage" / relative(name),
            ],
            check=True,
        )
    subprocess.run(
        [
            "patch",
            "--batch",
            "--forward",
            "--fuzz=0",
            "--no-backup-if-mismatch",
            "-p1",
            "-d",
            source,
            "-i",
            patches / "fdk-aac-replacement.patch",
        ],
        check=True,
    )
    for mount_dir in (
        "build/source-avd-sdk-history",
        "prebuilts/build-tools/linux-x86/bin",
        "prebuilts/build-tools/path/linux-x86",
        "prebuilts/go/linux-x86",
        "prebuilts/jdk/jdk21/linux-x86",
        f"prebuilts/qemu-kernel/{PurePosixPath(TARGET['kernel']).parent}",
        f"external/chromium-webview/prebuilt/{TARGET['android_arch']}",
    ):
        (source / mount_dir).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        LOCKS.parent / "configs/jdk21.Android.bp",
        source / "prebuilts/jdk/jdk21/Android.bp",
    )
    for webview_file in (
        "NOTICE.html",
        f"prebuilt/{TARGET['android_arch']}/webview.apk",
    ):
        (source / "external/chromium-webview" / webview_file).touch(exist_ok=False)
    (source / "tools/metalava/metalava/aosstudio-metalava.jar").touch(exist_ok=False)

    # Soong's file sandbox copies links without staging their target files.
    for mount_path in sdk_history_mounts():
        target = source / mount_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch(exist_ok=False)
    r8 = source / "prebuilts/r8"
    shutil.copyfile(
        LOCKS.parent / "configs/r8-annotations.Android.bp", r8 / "Android.bp"
    )


def sdk_history_mounts() -> dict[Path, Path]:
    sdk = Path("prebuilts/sdk")
    return {
        **{sdk / path: path for path in historical_platform_files()},
        **{sdk / path: Path("baselines") / path for path in generated_api_files()},
        **{
            sdk / "37.0/public" / name: Path("37.0/public") / name
            for name in SDK_PLATFORM_FILES
        },
        sdk / "current/public/android.jar": Path("37.0/public/android.jar"),
        sdk / "current/system/android.jar": Path("current/system/android.jar"),
        sdk / "tools/core-lambda-stubs.jar": Path("tools/core-lambda-stubs.jar"),
        Path("prebuilts/r8/keepanno-annotations.jar"): Path(
            "tools/keepanno-annotations.jar"
        ),
        Path("prebuilts/r8/keepanno-LICENSE"): Path("tools/keepanno-LICENSE"),
    }


def sdk_resource_jars(history: Path, destination: Path) -> dict[Path, Path]:
    # The signature-built Java stubs have no table for AAPT2 to link against.
    with ZipFile(history / "37.0/public/android.jar") as platform:
        resources = platform.read("resources.arsc")
    jars = {}
    for version in ("29", "31", "33", "34"):
        relative = Path(version) / "public/android.jar"
        jar = destination / relative
        jar.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(history / relative, jar)
        with ZipFile(jar, mode="a") as archive:
            archive.writestr(ZipInfo("resources.arsc"), resources)
        jars[relative] = jar
    return jars


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_directory", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    archives: Path = args.archive_directory.resolve()
    source: Path = args.destination.absolute()
    source.parent.mkdir(parents=True, exist_ok=True)
    fs = subprocess.check_output(
        ["findmnt", "-n", "-o", "FSTYPE", "-T", source.parent], text=True
    ).strip()
    if fs in {"tmpfs", "ramfs", ""}:
        raise ValueError(f"Use a disk-backed source directory: {source}")
    for entry in [
        *(p.archive for lock in ARCHIVE_LOCKS for p in projects(lock)),
        *files().values(),
    ]:
        entry.check(archives / entry.name)
    prepare(archives, source)


if __name__ == "__main__":
    main()
