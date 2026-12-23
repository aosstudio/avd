import argparse
import hashlib
from io import BufferedReader, BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from tempfile import TemporaryDirectory
from typing import TypedDict
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile, ZipInfo

from target import ABI, HOST_ARCH, IMAGE, LOCK


API = "37"
TAG = "lineage"
PACKAGE = ("system-images", f"android-{API}", TAG, ABI)
PACKAGE_PATH = ";".join(PACKAGE)
SYS_IMG = "http://schemas.android.com/sdk/android/repo/sys-img2/05"
ADDONS = "http://schemas.android.com/sdk/android/addons-list/7"
SYSTEM_IMAGE_INDEX = "sys-img2-5.xml"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
REPOSITORY = "http://schemas.android.com/sdk/android/repo/repository2/04"
GENERIC = "http://schemas.android.com/repository/android/generic/02"
REQUIRED_FILES = {
    "NOTICE.txt",
    "VerifiedBootParams.textproto",
    "advancedFeatures.ini",
    "build.prop",
    "encryptionkey.img",
    "kernel_cmdline.txt",
    "source.properties",
    "kernel-ranchu",
    "ramdisk.img",
    "system.img",
    "vendor.img",
}


class ImageRecord(TypedDict):
    format: int
    package_path: str
    revision: int
    archive: str
    size: int
    sha256: str


def archive_entries(archive: ZipFile) -> dict[PurePosixPath, ZipInfo]:
    entries: dict[PurePosixPath, ZipInfo] = {}
    for member in archive.infolist():
        parts = member.filename.removesuffix("/").split("/")
        if (
            member.orig_filename != member.filename
            or parts[0] != ABI
            or (len(parts) == 1 and not member.is_dir())
            or any(part in {"", ".", ".."} for part in parts)
            or "\\" in member.filename
            or member.flag_bits & 1
        ):
            raise ValueError(f"Invalid ZIP member: {member.orig_filename!r}")
        kind = stat.S_IFMT(member.external_attr >> 16)
        expected_kind = stat.S_IFDIR if member.is_dir() else stat.S_IFREG
        if kind not in {0, expected_kind}:
            raise ValueError(f"Unsupported ZIP member type: {member.filename}")
        path = PurePosixPath(*parts[1:])
        if path in entries or path == PurePosixPath("package.xml"):
            raise ValueError(f"Unexpected duplicate or reserved ZIP entry: {path}")
        entries[path] = member
    for path in entries:
        for parent in path.parents:
            if parent in entries and not entries[parent].is_dir():
                raise ValueError(f"ZIP path has a regular-file parent: {path}")
    for name in sorted(REQUIRED_FILES):
        entry = entries.get(PurePosixPath(name))
        if entry is None or entry.is_dir() or entry.file_size == 0:
            raise ValueError(f"Required system-image file missing or empty: {name}")
    return entries


def image_revision(archive: ZipFile, entry: ZipInfo) -> int:
    if entry.file_size > 65_536:
        raise ValueError("Oversized source.properties")
    properties: dict[str, str] = {}
    for line in archive.read(entry).decode("utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith(("#", "!")):
            key, value = (item.strip() for item in line.split("=", 1))
            if key in properties:
                raise ValueError(f"Repeated system-image property: {key}")
            properties[key] = value
    required_properties = {
        "AndroidVersion.ApiLevel": API,
        "SystemImage.Abi": ABI,
        "SystemImage.TagId": TAG,
    }
    if any(properties.get(key) != value for key, value in required_properties.items()):
        raise ValueError(f"source.properties does not match {PACKAGE_PATH}")
    revision = properties.get("Pkg.Revision", "")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", revision) or int(revision) > 2**31 - 1:
        raise ValueError("Invalid system-image revision")
    return int(revision)


def archive_digest(source: BufferedReader) -> tuple[int, str]:
    source.seek(0, 2)
    size = source.tell()
    source.seek(0)
    return size, hashlib.file_digest(source, "sha256").hexdigest()


def package_xml(record: ImageRecord, url: str | None = None) -> bytes:
    ET.register_namespace("sys-img", SYS_IMG)
    ET.register_namespace("xsi", XSI)
    root = ET.Element(f"{{{SYS_IMG}}}sdk-sys-img")
    package = ET.SubElement(root, "remotePackage", path=record["package_path"])
    details = ET.SubElement(
        package, "type-details", {f"{{{XSI}}}type": "sys-img:sysImgDetailsType"}
    )
    ET.SubElement(details, "api-level").text = API
    ET.SubElement(details, "base-extension").text = "true"
    tag = ET.SubElement(details, "tag")
    ET.SubElement(tag, "id").text = TAG
    ET.SubElement(tag, "display").text = "LineageOS"
    ET.SubElement(details, "abis").text = ABI
    revision = ET.SubElement(package, "revision")
    ET.SubElement(revision, "major").text = str(record["revision"])
    ET.SubElement(
        package, "display-name"
    ).text = f"LineageOS System Image API {API} {ABI}"
    archives = ET.SubElement(package, "archives")
    complete = ET.SubElement(ET.SubElement(archives, "archive"), "complete")
    ET.SubElement(complete, "size").text = str(record["size"])
    ET.SubElement(complete, "checksum", type="sha-256").text = record["sha256"]
    ET.SubElement(complete, "url").text = url or record["archive"]
    ET.indent(root)
    buffer = BytesIO()
    ET.ElementTree(root).write(buffer, encoding="utf-8", xml_declaration=True)
    return buffer.getvalue() + b"\n"


def addons_xml() -> bytes:
    ET.register_namespace("a", ADDONS)
    ET.register_namespace("xsi", XSI)
    root = ET.Element(f"{{{ADDONS}}}sdk-addons-list")
    site = ET.SubElement(root, "site", {f"{{{XSI}}}type": "a:sysImgSiteType"})
    ET.SubElement(site, "url").text = SYSTEM_IMAGE_INDEX
    ET.SubElement(site, "displayName").text = "AOSStudio system images"
    ET.indent(root)
    buffer = BytesIO()
    ET.ElementTree(root).write(buffer, encoding="utf-8", xml_declaration=True)
    return buffer.getvalue() + b"\n"


def emulator_index(archive: Path, destination: Path) -> None:
    with ZipFile(archive) as bundle:
        info = bundle.getinfo("emulator/source.properties")
        if info.file_size > 65_536:
            raise ValueError("Oversized emulator source.properties")
        properties = bundle.read(info).decode("utf-8")
    match = re.search(r"^Pkg\.Revision=(\d+)\.(\d+)\.(\d+)$", properties, re.MULTILINE)
    if match is None:
        raise ValueError(f"Invalid emulator revision in {archive.name}")
    ET.register_namespace("sdk", REPOSITORY)
    ET.register_namespace("xsi", XSI)
    repository = ET.Element(f"{{{REPOSITORY}}}sdk-repository", {"xmlns:g": GENERIC})
    package = ET.SubElement(repository, "remotePackage", path="emulator")
    ET.SubElement(package, "type-details", {f"{{{XSI}}}type": "g:genericDetailsType"})
    revision = ET.SubElement(package, "revision")
    for component, number in zip(
        ("major", "minor", "micro"), match.groups(), strict=True
    ):
        ET.SubElement(revision, component).text = number
    ET.SubElement(package, "display-name").text = "AOSStudio Emulator"
    choice = ET.SubElement(ET.SubElement(package, "archives"), "archive")
    complete = ET.SubElement(choice, "complete")
    ET.SubElement(complete, "size").text = str(archive.stat().st_size)
    with archive.open("rb") as source:
        ET.SubElement(complete, "checksum", type="sha1").text = hashlib.file_digest(
            source, "sha1"
        ).hexdigest()
    ET.SubElement(complete, "url").text = archive.name
    ET.SubElement(choice, "host-os").text = "linux"
    ET.SubElement(choice, "host-arch").text = {"x86_64": "x64", "aarch64": "aarch64"}[
        HOST_ARCH
    ]
    ET.indent(repository)
    ET.ElementTree(repository).write(
        destination, encoding="utf-8", xml_declaration=True
    )


def released_image(releases: Path) -> tuple[Path, str]:
    from build_common.fetch import fetch_verified

    prefix = f"v{LOCK['lineage']['version']}-"
    candidates = {}
    for line in releases.read_bytes().splitlines():
        item = json.loads(line)
        tag = item["tag_name"]
        if item["draft"] or item["prerelease"] or not tag.startswith(prefix):
            continue
        revision = tag[len(prefix) :]
        if re.fullmatch(r"[1-9][0-9]*", revision):
            candidates[int(revision)] = item
    if not candidates:
        raise ValueError(f"No published release for {IMAGE}")
    release = candidates[max(candidates)]
    tag = release["tag_name"]
    assets = [a for a in release["assets"] if a["name"] == IMAGE]
    if len(assets) != 1:
        raise ValueError(f"Expected one {IMAGE} in {tag}")
    asset = assets[0]
    url = f"https://github.com/aosstudio/avd/releases/download/{tag}/{IMAGE}"
    digest = asset.get("digest") or ""
    if (
        asset["browser_download_url"] != url
        or asset["state"] != "uploaded"
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    ):
        raise ValueError(f"Invalid release asset: {IMAGE}")
    archive = releases.parent / "catalog-inputs" / IMAGE
    fetch_verified(archive, url, digest[7:])
    if archive.stat().st_size != asset["size"]:
        raise ValueError(f"Incorrect archive size: {IMAGE}")
    return archive, url


def main() -> int:
    parser = argparse.ArgumentParser(description="Index a LineageOS AVD ZIP.")
    source_group = parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument("archive", type=Path, nargs="?")
    source_group.add_argument("--releases", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--emulator", type=Path)
    args = parser.parse_args()
    try:
        url = None
        if args.releases:
            args.archive, url = released_image(args.releases)
        name = args.archive.name
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*\.zip", name):
            raise ValueError(f"Invalid archive asset name: {name!r}")
        with args.archive.open("rb") as source:
            size, digest = archive_digest(source)
            with ZipFile(source) as archive:
                entries = archive_entries(archive)
                revision = image_revision(
                    archive, entries[PurePosixPath("source.properties")]
                )
        record = ImageRecord(
            format=1,
            package_path=PACKAGE_PATH,
            revision=revision,
            archive=name,
            size=size,
            sha256=digest,
        )
        output: Path = args.out
        if output.exists() or output.is_symlink():
            raise FileExistsError(f"Registry destination already exists: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".registry-", dir=output.parent) as work:
            stage = Path(work) / "registry"
            stage.mkdir()
            (stage / "manifest.json").write_text(
                json.dumps(record, indent=2) + "\n", encoding="utf-8"
            )
            if url:
                (stage / f"sys-img2-5-{ABI}.xml").write_bytes(package_xml(record, url))
            else:
                (stage / SYSTEM_IMAGE_INDEX).write_bytes(package_xml(record))
                (stage / "addons_list-7.xml").write_bytes(addons_xml())
            if args.emulator is not None:
                emulator_index(args.emulator, stage / "repository2-4.xml")
            stage.rename(output)
        print(output / "manifest.json")
    except (
        BadZipFile,
        KeyError,
        NotImplementedError,
        OSError,
        TypeError,
        ValueError,
    ) as error:
        print(f"system-image-package: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
