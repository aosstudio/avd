"""Populate the workflow's OCI cache from locked upstream downloads."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import file_digest, sha1, sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic, sleep


ARTIFACT_TYPE = "application/vnd.aosstudio.avd.inputs.v1"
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
        if self.sha256 is not None:
            with path.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() == self.sha256:
                    return
        github = self.url.startswith("https://codeload.github.com/")
        if self.tree is None:
            raise ValueError(f"SHA-256 mismatch for {self.name}")
        if git_tree(path, strip_prefix=github) != self.tree:
            raise ValueError(f"Git tree mismatch for {self.name}")

    def fetch(self, path: Path) -> None:
        if self.url.startswith(
            "https://android.googlesource.com/"
        ) and self.url.endswith("?format=TEXT"):
            pace_gitiles_text()
        print(f"Fetch {self.name} from {self.url}", flush=True)
        subprocess.run(
            [
                "curl",
                "--disable",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--retry",
                "4",
                "--retry-max-time",
                "300",
                "--connect-timeout",
                "30",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--output",
                path,
                "--",
                self.url,
            ],
            check=True,
        )


class InputCache:
    def __init__(self, repository: str, auth: list[str]) -> None:
        self.repository = repository
        self.auth = auth

    def manifest(self, reference: str) -> dict[str, str] | None:
        result = subprocess.run(
            ["oras", "manifest", "fetch", *self.auth, reference],
            text=True,
            capture_output=True,
        )
        if result.returncode:
            failure = result.stderr.strip()
            if failure.endswith(": not found") or "MANIFEST_UNKNOWN" in failure:
                return None
            raise RuntimeError(f"Cannot look up {reference}: {failure}")
        manifest = json.loads(result.stdout)
        if manifest.get("artifactType") != ARTIFACT_TYPE:
            raise ValueError(f"Unexpected artifact type at {reference}")
        layers = {
            layer["annotations"]["org.opencontainers.image.title"]: layer["digest"]
            for layer in manifest["layers"]
        }
        if len(layers) != len(manifest["layers"]):
            raise ValueError(f"Duplicate layer names at {reference}")
        return layers

    def lookup(self, inputs: list[Download]) -> tuple[str, dict[str, str] | None]:
        digest = sha256(
            json.dumps(
                sorted((item.name, item.tree or item.sha256) for item in inputs),
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        reference = f"{self.repository}:{digest}"
        cached = self.manifest(reference)
        if cached is not None and (
            cached.keys() != {item.name for item in inputs}
            or any(
                not re.fullmatch(r"sha256:[0-9a-f]{64}", cached[item.name])
                or (item.tree is None and cached[item.name] != f"sha256:{item.sha256}")
                for item in inputs
            )
        ):
            raise ValueError(
                f"Input cache content does not match the lock at {reference}"
            )
        return reference, cached

    def seed(self, inputs: list[Download], directory: Path) -> None:
        reference, layers = self.lookup(inputs)
        if layers is not None:
            print(f"Reuse {reference}", flush=True)
            return

        def fetch(item: Download) -> None:
            output = directory / item.name
            with TemporaryDirectory(dir=directory) as scratch:
                temporary = Path(scratch) / item.name
                if not output.exists():
                    item.fetch(temporary)
                    item.check(temporary)
                    temporary.replace(output)
                else:
                    item.check(output)

        directory.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(fetch, inputs))
        print(f"Publish {reference}", flush=True)
        subprocess.run(
            [
                "oras",
                "push",
                *self.auth,
                "--artifact-type",
                ARTIFACT_TYPE,
                "--annotation",
                f"org.opencontainers.image.source=https://github.com/{os.environ['GITHUB_REPOSITORY']}",
                reference,
                *(f"{item.name}:application/octet-stream" for item in inputs),
            ],
            cwd=directory,
            check=True,
        )
        # GHCR can acknowledge a push before the new tag becomes readable.
        for delay in (0, 1, 2, 4, 8):
            sleep(delay)
            if self.lookup(inputs)[1] is not None:
                return
        raise RuntimeError(f"Input cache is missing after publish at {reference}")

    def restore(
        self, inputs: list[Download], selected: list[Download], directory: Path
    ) -> None:
        reference, layers = self.lookup(inputs)
        if layers is None:
            raise ValueError(f"Run the plan job to populate {reference}")
        digests = layers

        def restore_one(item: Download) -> None:
            output = directory / item.name
            if output.exists():
                item.check(output)
                return
            with TemporaryDirectory(dir=directory) as scratch:
                temporary = Path(scratch) / item.name
                subprocess.run(
                    [
                        "oras",
                        "blob",
                        "fetch",
                        *self.auth,
                        "--output",
                        temporary,
                        f"{self.repository}@{digests[item.name]}",
                    ],
                    check=True,
                )
                item.check(temporary)
                temporary.replace(output)

        print(f"Restore {len(selected)} inputs from {reference}", flush=True)
        directory.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(restore_one, selected))
