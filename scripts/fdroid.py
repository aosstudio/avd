"""Stage the upstream-signed F-Droid APK before building the product image."""

import argparse
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from input_cache import Download
from target import ROOT


LOCK = json.loads((ROOT / "locks/fdroid.json").read_text())
APK = Download(**LOCK["apk"])
LICENSE = Download(**LOCK["license"])
ARCHIVES = ROOT / "out/archives"
APK_PATH = "app/FDroid/FDroid.apk"
NOTICE_PATH = "etc/licenses/F-Droid.txt"


def fetch() -> None:
    for item in (APK, LICENSE):
        item.fetch(ARCHIVES / item.name)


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
    for item in (APK, LICENSE):
        item.check(ARCHIVES / item.name)
    files = {
        APK_PATH: (ARCHIVES / APK.name).read_bytes(),
        NOTICE_PATH: (
            f"F-Droid {LOCK['version']} by the F-Droid team\n"
            "License: GPL-3.0-or-later\n"
            f"Corresponding source: {LOCK['source_url']}\n\n"
        ).encode()
        + (ARCHIVES / LICENSE.name).read_bytes(),
    }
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
