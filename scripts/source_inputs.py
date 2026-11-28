"""Recreate a LineageOS checkout from audited, pinned upstream archives."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import tarfile
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from input_cache import Download

LOCKS = Path(__file__).resolve().parents[1] / "locks"
ARCHIVE_LOCKS = (
    "source-archives.json",
    "system-archives.json",
    "rust-archives.json",
    "toolchain-archives.json",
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
        path = relative(value)
        owner = next(
            (entry for entry in (path, *path.parents) if str(entry) in entries), None
        )
        if owner is None:
            raise ValueError(f"No manifest revision for {path}")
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
