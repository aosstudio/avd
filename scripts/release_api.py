"""Export checked-in AOSP signatures with the locked release flag values."""

from argparse import ArgumentParser
from base64 import b64decode
import json
from pathlib import Path
import re


FLAGGED_API = re.compile(r'@FlaggedApi\("([^"]+)"\) ?')


def released_flags(source: Path, provenance: Path) -> dict[str, bool]:
    sdk = source / "prebuilts/sdk"
    flags: dict[str, bool] = {}
    for level in ("35", "36", "36.1", "37.0"):
        flags.update(
            dict.fromkeys(
                (sdk / level / "finalized-flags.txt").read_text().splitlines(), True
            )
        )
    release = source / "build/release/aconfig"
    for value_set in json.loads(provenance.read_text())["selected_value_sets"]:
        directory = value_set.removeprefix("aconfig_value_set-platform_build_release-")
        for entry in (release / directory).glob("*/*_flag_values.textproto"):
            value = entry.read_text()
            if "  state: " in value:
                flag = f"{entry.parent.name}.{entry.name.removesuffix('_flag_values.textproto')}"
                flags[flag] = (
                    "  state: ENABLED" in value and "  permission: READ_ONLY" in value
                )
    return flags


def export_scope(content: str, flags: dict[str, bool], empty_class: str) -> str:
    # Signature files keep classes and members at separate indentation levels.
    result = []
    skip_class = False
    for line in content.splitlines():
        if skip_class:
            if line == "  }":
                skip_class = False
            continue
        if any(not flags.get(flag, False) for flag in FLAGGED_API.findall(line)):
            skip_class = line.endswith(" {")
            continue
        result.append(FLAGGED_API.sub("", line))
    return re.sub(
        rf"(?m)^  public final class {empty_class} [^\n]*\{{\n\n?  }}\n\n?",
        "",
        "\n".join(result) + "\n",
    )


def restore_test_constants(content: str, previous: str) -> str:
    old_fields = {
        "AppFunctionManager": re.findall(
            r"(?m)^    field public static final int ACCESS_FLAG_MASK_(?:ALL|OTHER|USER) = .+$",
            previous,
        ),
        "Context": re.findall(
            r"(?m)^    field public static final String ATTENTION_SERVICE = .+$",
            previous,
        ),
    }
    if len(old_fields["AppFunctionManager"]) != 3 or len(old_fields["Context"]) != 1:
        raise ValueError("Expected the previously released Test API constants")
    for name, fields in old_fields.items():
        declaration = re.compile(rf"(?m)^  public (?:final|abstract) class {name} \{{$")
        content, count = declaration.subn(
            lambda match: match[0] + "\n" + "\n".join(fields), content
        )
        if count != 1:
            raise ValueError(f"Expected one Test API declaration for {name}")
    return content


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source: Path = args.source
    inputs: Path = args.inputs
    output: Path = args.output
    flags = released_flags(source, inputs / "sdk-37.0-framework-flags.json")
    module_lib = b64decode(
        (inputs / "sdk-37.0-module-lib-current.txt.b64").read_bytes()
    ).decode()
    (output / "framework-module-lib.txt").write_text(
        export_scope(module_lib, flags, "Bundle")
    )
    test = (source / "frameworks/base/core/api/test-current.txt").read_text()
    previous = b64decode(
        (inputs / "sdk-36.1-test-current.txt.b64").read_bytes()
    ).decode()
    (output / "framework-test.txt").write_text(
        restore_test_constants(export_scope(test, flags, "Adjustment"), previous)
    )


if __name__ == "__main__":
    main()
