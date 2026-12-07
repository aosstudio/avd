"""Download and verify the locked upstream inputs."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha1
import os
from pathlib import Path, PurePosixPath
import re
import tarfile
from threading import Lock
from time import monotonic, sleep

from build_common.fetch import fetch_verified, sha256_file


GITILES_TEXT_LOCK = Lock()
next_gitiles_text_request = 0.0


def pace_gitiles_text() -> None:
    global next_gitiles_text_request
    with GITILES_TEXT_LOCK:
        # The small signature files arrive fast enough for parallel requests
        # to exhaust the Gitiles quota on GitHub-hosted runners.
        sleep(max(0.0, next_gitiles_text_request - monotonic()))
        next_gitiles_text_request = monotonic() + 1.0


def git_tree(archive: Path, *, strip_prefix: bool = False) -> str:
    """Hash the Git payload independently of its tar and gzip metadata."""
    directories: dict[PurePosixPath, dict[bytes, tuple[bytes, bytes]]] = {
        PurePosixPath(): {}
    }
    top_level = None
    with tarfile.open(archive, mode="r|gz") as stream:
        for member in stream:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"Invalid archive path {member.name}")
            if strip_prefix and path.parts:
                if top_level is None:
                    top_level = path.parts[0]
                if path.parts[0] != top_level:
                    raise ValueError(f"Multiple root directories in {archive}")
                path = PurePosixPath(*path.parts[1:])
            if member.isdir():
                continue
            name = os.fsencode(path.name)
            contents = directories.setdefault(path.parent, {})
            if not name or name in contents:
                raise ValueError(f"Duplicate or empty archive path {member.name}")
            if member.isfile():
                mode = b"100755" if member.mode & 0o111 else b"100644"
                digest = sha1(f"blob {member.size}\0".encode())
                source = stream.extractfile(member)
                if source is None:
                    raise ValueError(f"Unreadable archive member {member.name}")
                with source:
                    for block in iter(lambda: source.read(1024**2), b""):
                        digest.update(block)
            elif member.issym():
                mode = b"120000"
                link = os.fsencode(member.linkname)
                digest = sha1(f"blob {len(link)}\0".encode() + link)
            else:
                raise ValueError(f"Unexpected archive member {member.name}")
            contents[name] = mode, digest.digest()
            for parent in path.parents:
                directories.setdefault(parent, {})
    for directory in sorted(directories, key=lambda path: -len(path.parts)):
        children = directories[directory]
        body = b"".join(
            mode + b" " + name + b"\0" + digest
            for name, (mode, digest) in sorted(
                children.items(),
                key=lambda entry: entry[0] + (b"/" if entry[1][0] == b"40000" else b""),
            )
        )
        digest = sha1(f"tree {len(body)}\0".encode() + body)
        if not directory.parts:
            return digest.hexdigest()
        parent_entries = directories[directory.parent]
        name = os.fsencode(directory.name)
        if name in parent_entries:
            raise ValueError(
                f"Archive path is both a directory and a file: {directory}"
            )
        parent_entries[name] = b"40000", digest.digest()
    raise AssertionError("Missing root tree")


@dataclass(frozen=True)
class Download:
    name: str
    url: str
    sha256: str | None = None
    tree: str | None = None

    def __post_init__(self) -> None:
        if not (
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", self.name)
            and self.url.startswith("https://")
            and (self.sha256 is not None or self.tree is not None)
            and (self.sha256 is None or re.fullmatch(r"[0-9a-f]{64}", self.sha256))
            and (self.tree is None or re.fullmatch(r"[0-9a-f]{40}", self.tree))
        ):
            raise ValueError(f"Invalid input lock for {self.name}")

    def check(self, path: Path) -> None:
        if self.tree is None:
            if sha256_file(path) != self.sha256:
                raise ValueError(f"SHA-256 mismatch for {self.name}")
        elif self._tree_checksum(path) != self.tree:
            raise ValueError(f"Git tree mismatch for {self.name}")

    def _tree_checksum(self, path: Path) -> str:
        if self.sha256 is not None and sha256_file(path) == self.sha256:
            assert self.tree is not None
            return self.tree
        return git_tree(
            path, strip_prefix=self.url.startswith("https://codeload.github.com/")
        )

    def fetch(self, path: Path) -> None:
        pace = (
            pace_gitiles_text
            if self.url.startswith("https://android.googlesource.com/")
            and self.url.endswith("?format=TEXT")
            else None
        )
        if self.tree is not None:
            fetch_verified(
                path,
                self.url,
                self.tree,
                checksum=self._tree_checksum,
                before_download=pace,
            )
        else:
            assert self.sha256 is not None
            fetch_verified(path, self.url, self.sha256, before_download=pace)


def fetch_group(inputs: list[Download], directory: Path) -> None:
    def fetch(item: Download) -> None:
        output = directory / item.name
        if output.exists():
            item.check(output)
        else:
            item.fetch(output)

    directory.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(fetch, inputs))
