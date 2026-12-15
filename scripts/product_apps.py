"""Stage upstream-signed apps before building the product image."""

import argparse
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from input_cache import Download, fetch_group
from target import ABI, ROOT, TARGET


FDROID = json.loads((ROOT / "locks/fdroid.json").read_text())
MICROG = json.loads((ROOT / "locks/microg.json").read_text())
FDROID_APK = Download(**FDROID["apk"])
FDROID_LICENSE = Download(**FDROID["license"])
MICROG_SERVICES = Download(**MICROG["services"])
MICROG_COMPANION = Download(**MICROG["companion"])
MICROG_LICENSES = [Download(**entry) for entry in MICROG["licenses"]]
DOWNLOADS = [
    FDROID_APK,
    FDROID_LICENSE,
    MICROG_SERVICES,
    MICROG_COMPANION,
    *MICROG_LICENSES,
]
ARCHIVES = ROOT / "out/archives"
GMSCORE = "priv-app/GmsCore"
MICROG_NOTICE_DIR = "etc/licenses/microg"


def fetch() -> None:
    fetch_group(DOWNLOADS, ARCHIVES)


def write_changed(path: Path, data: bytes, *, force: bool = False) -> None:
    if not force and path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as stream:
        stream.write(data)
        stream.flush()
        temporary = Path(stream.name)
        temporary.chmod(0o644)
        temporary.replace(path)


def stage(product_out: Path) -> None:
    file_list = product_out / "obj/PACKAGING/product_intermediates/file_list.txt"
    members = file_list.read_text().splitlines()
    if not members or not all(members):
        raise ValueError(f"Invalid product image file list: {file_list}")
    for item in DOWNLOADS:
        item.check(ARCHIVES / item.name)
    files = {
        "app/FDroid/FDroid.apk": (ARCHIVES / FDROID_APK.name).read_bytes(),
        "etc/licenses/F-Droid.txt": (
            f"F-Droid {FDROID['version']} by the F-Droid team\n"
            "License: GPL-3.0-or-later\n"
            f"Corresponding source: {FDROID['source_url']}\n\n"
        ).encode()
        + (ARCHIVES / FDROID_LICENSE.name).read_bytes(),
        f"{GMSCORE}/GmsCore.apk": (ARCHIVES / MICROG_SERVICES.name).read_bytes(),
        "app/MicroGCompanion/MicroGCompanion.apk": (
            ARCHIVES / MICROG_COMPANION.name
        ).read_bytes(),
        "etc/permissions/privapp-permissions-microg.xml": (
            ROOT / "configs/privapp-permissions-microg.xml"
        ).read_bytes(),
        f"{MICROG_NOTICE_DIR}/NOTICE.txt": (
            f"microG {MICROG['version']} by the microG Project Team\n"
            f"Source: {MICROG['source_url']}\n"
            "Includes Mapbox Outdoors v12 (Mapbox)\n"
            "https://docs.mapbox.com/map-styles/reference/outdoors/\n"
        ).encode(),
        **{
            f"{MICROG_NOTICE_DIR}/{notice.name}": (ARCHIVES / notice.name).read_bytes()
            for notice in MICROG_LICENSES
        },
    }
    # PackageManager loads bundled apps' compressed ZIP libraries from the
    # adjacent instruction-set directory. Keep the signed APK untouched.
    with ZipFile(ARCHIVES / MICROG_SERVICES.name) as apk:
        libraries = {
            f"{GMSCORE}/lib/{TARGET['android_arch']}/{Path(name).name}": apk.read(name)
            for name in apk.namelist()
            if Path(name).parent == Path("lib", ABI) and Path(name).suffix == ".so"
        }
    if not libraries:
        raise ValueError(f"GmsCore has no native libraries for {ABI}")
    files.update(libraries)
    original_mtime = file_list.stat().st_mtime_ns
    newest_member = original_mtime
    for name, data in files.items():
        installed = product_out / "product" / name
        write_changed(installed, data)
        newest_member = max(newest_member, installed.stat().st_mtime_ns)
    members.extend(name for name in files if name not in members)
    # The upstream recipe includes this list as a Ninja input. Rebuild when the
    # APK or notice changes, even if both installed paths are already present.
    write_changed(
        file_list,
        ("\n".join(members) + "\n").encode(),
        force=newest_member > original_mtime,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch")
    commands.add_parser("stage").add_argument("product_out", type=Path)
    args = parser.parse_args()
    if args.command == "fetch":
        fetch()
    else:
        stage(args.product_out)


if __name__ == "__main__":
    main()
