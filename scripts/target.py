"""Select the locked Android guest independently of the Linux build host."""

import json
import os
from pathlib import Path
from platform import machine
from typing import TypedDict


class Target(TypedDict):
    lunch: str
    device: str
    kernel: str
    android_arch: str
    webview: dict[str, str]


ROOT = Path(__file__).resolve().parents[1]
LOCK = json.loads((ROOT / "locks/inputs.json").read_text())
ABI = os.environ.get("AVD_ABI", "x86_64")
HOST_ARCH = machine()
if ABI not in LOCK["targets"]:
    raise ValueError(f"Unsupported AVD ABI: {ABI}")
TARGET: Target = LOCK["targets"][ABI]
INPUTS = ROOT / "out" / "inputs" / ABI / HOST_ARCH
IMAGE = f"aosstudio-lineageos-{LOCK['lineage']['version']}-api-37-{ABI}.zip"
PLAN_ARCHIVE = f"plan-{ABI}.tar.zst"
