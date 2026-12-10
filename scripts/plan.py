"""Project the upstream Ninja graph onto the AVD build jobs."""

from collections import defaultdict, deque
from dataclasses import dataclass
from functools import cache
import json
from pathlib import Path, PurePosixPath
from posixpath import normpath
import re
import shutil
from typing import Iterator, TextIO, TypedDict

from target import ABI, TARGET


BUILD = "/mnt/work/soong-avd-probe/"
PRODUCT = BUILD + f"target/product/{TARGET['device']}/"
HOST = BUILD + "host/linux-x86/"
NDK_HEADERS_STAMP = "soong/ndk_headers.timestamp"
NDK_INCLUDE = "soong/ndk/sysroot/usr/include/"
ROOT_SETUP = PRODUCT + "root/init.environ.rc"
ROOT_SETUP_STAGES = {"install", "partition-system"}
RELEASE_ARGS = "soong/release-config/args-"
PARTITIONS = {
    "system": (
        "system.img",
        "obj/PACKAGING/system_intermediates/system.img",
        "system_ext.img",
    ),
    "product": ("product.img",),
    "vendor": ("vendor.img", "system_dlkm.img", "ramdisk.img"),
}
NODE = re.compile(r'^"(0x[0-9a-f]+)" \[label="(.*)"(, shape=ellipse)?\]$')
EDGE = re.compile(r'^"(0x[0-9a-f]+)" -> "(0x[0-9a-f]+)"(?: \[(.*)\])?$')
NINJA_SEPARATOR = re.compile(r"\$[ $:]|:")
NINJA_PATH = re.compile(r"(?:\$[ $:]|[^ :|\t\n])+")
NINJA_VALIDATIONS = re.compile(r"(?<!\$)[ \t]+\|@[ \t]+")
ART_BOOT_IMAGE = re.compile(
    re.escape(BUILD) + r"(soong/dexpreopt_[^/]+/)(dex_bootjars|dex_mainlinejars)"
    r"(/android/system/framework/[^/]+/)boot(?:-[^/]+)?\.(?:art|oat|vdex)"
)


@dataclass
class Graph:
    rules: dict[int, str]
    inputs: dict[int, set[str]]
    outputs: dict[int, set[str]]
    producer: dict[str, int]


class Stage(TypedDict):
    wave: str
    actions: int
    parents: dict[str, list[str]]
    exports: list[str]
    configured: list[str]


class Plan(TypedDict):
    abi: str
    stages: dict[str, Stage]
    matrices: dict[str, list[str]]


def release_maps(paths: set[str]) -> set[str]:
    # The configured arguments name a separate map list read by the tool.
    return {
        "soong/release-config/maps_list-" + path.removeprefix(RELEASE_ARGS)
        for path in paths
        if path.startswith(RELEASE_ARGS) and path.endswith(".txt")
    }


def graph_configured(graph: Graph) -> set[str]:
    paths = {
        path.removeprefix(BUILD)
        for inputs in graph.inputs.values()
        for path in inputs
        if path.startswith(BUILD) and path not in graph.producer
    }
    return paths | release_maps(paths)


def read_graph(stream: TextIO) -> Graph:
    files: dict[int, str] = {}
    rules: dict[int, str] = {}
    inputs: dict[int, set[int]] = defaultdict(set)
    outputs: dict[int, set[int]] = defaultdict(set)
    for raw in stream:
        line = raw.rstrip("\n")
        if match := NODE.fullmatch(line):
            node = int(match[1], 16)
            if match[3]:
                rules[node] = match[2]
            else:
                files[node] = match[2]
        elif match := EDGE.fullmatch(line):
            left, right = int(match[1], 16), int(match[2], 16)
            style = match[3] or ""
            if style.startswith('label=" '):
                rules[right] = style[8:-1]
                inputs[right].add(left)
                outputs[right].add(right)
            elif style.startswith("arrowhead=none"):
                inputs[right].add(left)
            elif not style:
                outputs[left].add(right)
            else:
                raise ValueError(f"Unknown Ninja edge: {line}")
        elif not line or line in {
            "digraph ninja {",
            "}",
            'rankdir="LR"',
            "node [fontsize=10, shape=box, height=0.25]",
            "edge [fontsize=10]",
        }:
            continue
        else:
            raise ValueError(f"Unknown Ninja graph line: {line[:300]}")
    # Ninja displays undeclared sibling labels only if they are also traversed.
    # The manifest projection retains the complete rule in either case.
    built = {
        rule: {files[node] for node in nodes if node in files}
        for rule, nodes in outputs.items()
    }
    return Graph(
        rules,
        {rule: {files[node] for node in inputs[rule]} for rule in rules},
        built,
        {path: rule for rule, paths in built.items() for path in paths},
    )


def label(path: str) -> str:
    if any(
        f"/{name}/" in path for name in ("SystemUI", "SystemUI-core", "SystemUI-res")
    ):
        return "system-ui"
    if re.search(r"/[^/]*(?:Launcher3|Trebuchet)[^/]*/", path):
        return "launcher"
    if "/Settings/" in path:
        return "settings"
    if "/apex/" in path or ".apex" in path:
        return "mainline"
    if "/host/" in path or "/linux_glibc_" in path or "/linux_musl_" in path:
        return "host-tools"
    if "/art/" in path or "/libcore/" in path:
        return "runtime"
    if any(
        part in path
        for part in ("/bluetooth/", "/system/bt/", "/packages/modules/Bluetooth/")
    ):
        return "bluetooth"
    if any(part in path for part in ("/av/", "/media/", "/external/libcamera/")):
        return "media"
    if any(
        part in path
        for part in (
            "/graphics/",
            "/surfaceflinger/",
            "/external/angle/",
            "/external/mesa3d/",
        )
    ):
        return "graphics"
    if "/bionic/" in path or "/libc/" in path:
        return "libc"
    if "/frameworks/" in path or "/framework/" in path:
        return "framework"
    if path.startswith(PRODUCT + "product/"):
        return "product-files"
    if path.startswith(PRODUCT + "vendor/") or path.startswith(
        PRODUCT + "system_dlkm/"
    ):
        return "vendor-files"
    if "/app/" in path or "/priv-app/" in path or "/packages/apps/" in path:
        return "apps"
    if "/external/" in path:
        return "external-native"
    return "system-files"


def action_weight(rule: str) -> int:
    if rule in {"g.java.kotlinc", "g.java.r8", "g.java.metalava", "g.java.javac"}:
        return 80
    if rule in {"g.rust.rustc", "g.java.turbine", "g.java.d8", "g.cc.ld"}:
        return 25
    if rule.startswith(("g.java.", "g.cc.", "g.aidl.", "g.go.")):
        return 5
    return 1


def framework_lane(path: str) -> str:
    if "/packages/modules/" in path:
        module = path.split("/packages/modules/", 1)[1].split("/", 1)[0]
        if module in {
            "Bluetooth",
            "Connectivity",
            "IPsec",
            "NetworkStack",
            "Nfc",
            "Telephony",
            "Uwb",
            "Wifi",
        }:
            return "connectivity"
        return "mainline"
    if "/packages/apps/" in path or "/packages/providers/" in path:
        return "apps"
    return "platform"


def plan(graph: Graph, validations: set[str]) -> tuple[Plan, dict[str, set[str]]]:
    @cache
    def leaves(path: str) -> frozenset[str]:
        node = graph.producer.get(path)
        if node is None or graph.rules[node] != "phony":
            return frozenset({path})
        return frozenset().union(*(leaves(item) for item in graph.inputs[node]))

    @cache
    def runtime_files(path: str) -> frozenset[str]:
        producer = graph.producer.get(path)
        if producer is None:
            return frozenset()
        # An installed host tool also needs its installed runtime files.
        # For example, lpmake loads liblp.so and build_image invokes mke2fs.
        files = frozenset(
            item
            for source in graph.inputs[producer]
            for item in leaves(source)
            if item.startswith(HOST)
        )
        return files.union(*(runtime_files(item) for item in files))

    @cache
    def notice_metadata(path: str) -> frozenset[str]:
        producer = graph.producer.get(path)
        if producer is None:
            return frozenset()
        dependencies = frozenset(
            item
            for source in graph.inputs[producer]
            for item in leaves(source)
            if item.endswith(("/meta_lic", ".meta_lic"))
        )
        return dependencies.union(*(notice_metadata(item) for item in dependencies))

    real = {node for node, rule in graph.rules.items() if rule != "phony"}
    paths = {
        node: frozenset().union(*(leaves(p) for p in graph.inputs[node]))
        for node in real
    }
    base_images: dict[tuple[str, str], set[str]] = defaultdict(set)
    for path in graph.producer:
        if (boot := ART_BOOT_IMAGE.fullmatch(path)) and boot[2] == "dex_bootjars":
            base_images[boot[1], boot[3]].add(path)
    notice_tools = {HOST + "bin/htmlnotice", HOST + "bin/textnotice"}
    for node, files in paths.items():
        tools = (path for path in files if path.startswith(HOST + "bin/"))
        paths[node] = files.union(*(runtime_files(path) for path in tools))
        # Dex2oat opens the base boot image and its components when using
        # the mainline extension, even when Soong declares only the extension.
        paths[node] = paths[node].union(
            *(
                base_images[boot[1], boot[3]]
                for path in files
                if (boot := ART_BOOT_IMAGE.fullmatch(path))
                and boot[2] == "dex_mainlinejars"
            )
        )
        if files.intersection(notice_tools):
            # Notice generators read the dependency graph encoded in metadata.
            paths[node] = paths[node].union(
                *(
                    notice_metadata(path)
                    for path in files
                    if path.endswith(("/meta_lic", ".meta_lic"))
                )
            )
        if graph.rules[node] == "g.rust.bindgen":
            # Soong can name the generated AIDL C++ sources as input
            # dependencies while Bindgen reads their sibling headers.
            paths[node] = paths[node].union(
                output
                for path in files
                if "-cpp-source/gen/" in path
                and (producer := graph.producer.get(path)) is not None
                and graph.rules[producer] == "g.aidl.aidlCppRule"
                for output in graph.outputs[producer]
                if output.endswith(".h")
            )
    # Goldfish copies the data staging directory into the ZIP. The upstream
    # recipe only names userdata.img, whose rule lists the actual data files.
    package = graph.producer[PRODUCT + "sdk-repo-linux-system-images.zip"]
    userdata = graph.producer[PRODUCT + "userdata.img"]
    paths[package] = paths[package].union(
        path for path in paths[userdata] if path.startswith(PRODUCT + "data/")
    )
    partition = {
        graph.producer[PRODUCT + name]: group
        for group, names in PARTITIONS.items()
        for name in names
    }
    # The filesystem recipes read the Kati fingerprint files and use the
    # system tree's filesystem config when assigning modes and ownership.
    fs_metadata = {
        path
        for items in graph.inputs.values()
        for path in items
        if path
        in {
            PRODUCT + "system/etc/fs_config_dirs",
            PRODUCT + "system/etc/fs_config_files",
        }
        or (
            path.startswith(PRODUCT + "build_")
            and "fingerprint-" in path
            and path.endswith(".txt")
        )
    }
    for node in (*partition, userdata):
        paths[node] = paths[node].union(fs_metadata)
    parents = {
        node: {graph.producer[p] for p in paths[node] if p in graph.producer}
        for node in real
    }
    children: dict[int, set[int]] = defaultdict(set)
    counts = {node: len(items) for node, items in parents.items()}
    for node, items in parents.items():
        for parent in items:
            children[parent].add(node)
    pending = deque(node for node, count in counts.items() if not count)
    order: list[int] = []
    while pending:
        node = pending.popleft()
        order.append(node)
        for child in children[node]:
            counts[child] -= 1
            if counts[child] == 0:
                pending.append(child)
    if len(order) != len(real):
        raise ValueError("Cycle in the AVD build graph")

    image: set[int] = set()
    validation_nodes = {graph.producer[path] for path in validations}
    for node in order:
        if node not in partition and (
            parents[node] & image
            or parents[node] & partition.keys()
            or (not children[node] and node not in validation_nodes)
        ):
            image.add(node)
    pre_tail = real - image - partition.keys()
    device_objects = {
        node
        for node in pre_tail
        if graph.rules[node] in {"g.cc.cc", "g.cc.yasm"}
        and any(
            re.search(r"/android_[^/]+/.*\.o$", path) for path in graph.outputs[node]
        )
    }
    object_inputs: set[int] = set()
    for node in reversed(order):
        if node in device_objects or node in object_inputs:
            object_inputs.update(parents[node])
    object_batch = device_objects - object_inputs
    # Part of the graph has a wide fan out into device C/C++ objects. Move
    # their generators and host tools before the object matrix. Any object
    # needed to build another object stays with those prerequisites.
    names = {node: label(min(graph.outputs[node])) for node in pre_tail}
    shared: list[int] = []
    depth: dict[int, int] = {}
    weights: dict[int, int] = {}
    waves: dict[int, str] = {}
    shards: dict[int, str] = {}
    features = {"system-ui", "launcher", "settings"}
    for node in order:
        if node in image:
            waves[node] = shards[node] = "image"
        elif node in partition:
            waves[node] = "partitions"
            shards[node] = "partition-" + partition[node]
        elif node in object_inputs:
            waves[node] = "prepare"
        elif node in object_batch:
            waves[node] = "platform"
        else:
            previous = {waves[parent] for parent in parents[node]}
            if "install" in previous or any(
                shards[parent] != f"components-{names[node]}"
                for parent in parents[node]
                if waves[parent] == "components"
            ):
                waves[node] = shards[node] = "install"
            elif names[node] in features:
                waves[node] = "components"
                shards[node] = f"components-{names[node]}"
            else:
                # Use coarse relative weights. A compile or link can cost much
                # more than a copy or a license metadata edge.
                rule = graph.rules[node]
                weight = action_weight(rule)
                weights[node] = weight
                depth[node] = weight + max(
                    (depth.get(parent, 0) for parent in parents[node]), default=0
                )
                waves[node] = "framework"
                shared.append(node)
    cost = sum(weights.values())
    spent = 0
    layers = ("framework-base", "framework-core", "framework")
    for node in sorted(shared, key=lambda n: (depth[n], min(graph.outputs[n]))):
        waves[node] = layers[min(len(layers) - 1, len(layers) * spent // cost)]
        spent += weights[node]

    # Device object edges are independent after prepare. Balance clusters by
    # their original source project so stage names describe the work.
    batches: dict[str, list[int]] = defaultdict(list)
    for node in object_batch:
        path = min(graph.outputs[node])
        project = re.search(r"/external/([^/]+)", path)
        theme = (
            project[1] if project and names[node] == "external-native" else names[node]
        )
        batches[re.sub(r"[^a-z0-9-]", "-", theme.lower())].append(node)
    buckets: list[list[tuple[str, list[int]]]] = [
        [] for _ in range(min(8, len(batches)))
    ]
    sizes = [0] * len(buckets)
    for theme, batch in sorted(
        batches.items(), key=lambda entry: (-len(entry[1]), entry[0])
    ):
        index = min(range(len(buckets)), key=lambda n: sizes[n])
        buckets[index].append((theme, batch))
        sizes[index] += len(batch)
    for bucket in buckets:
        if bucket:
            shard = "platform-" + bucket[0][0]
            for _, batch in bucket:
                for node in batch:
                    shards[node] = shard

    for wave in ("prepare", *layers):
        remaining = {node for node in pre_tail if waves[node] == wave}
        # Connected actions stay together so jobs in the same matrix have
        # no dependencies on one another.
        for start in sorted(remaining, key=lambda node: min(graph.outputs[node])):
            if start not in remaining:
                continue
            queue = [start]
            remaining.remove(start)
            component: list[int] = []
            total: dict[str, int] = defaultdict(int)
            while queue:
                node = queue.pop()
                component.append(node)
                total[names[node]] += action_weight(graph.rules[node])
                adjacent = (parents[node] | children[node]) & remaining
                remaining.difference_update(adjacent)
                queue.extend(adjacent)
            theme = min(total, key=lambda name: (-total[name], name))
            for node in component:
                shards[node] = f"{wave}-{theme}"

    # Put prerequisites used by both system lanes in the existing core wave.
    # Following consumers in reverse topological order keeps each lane closed
    # over its inputs, apart from the outputs supplied by earlier waves.
    system_lanes: dict[int, set[str]] = {}
    for node in reversed(order):
        if shards[node] != "framework-core-system-files":
            continue
        rule = graph.rules[node]
        path = min(graph.outputs[node])
        jvm_or_resources = not rule.startswith(("g.cc.", "g.rust.", "g.go.")) and (
            rule.startswith("g.java.")
            or any(kind in rule.lower() for kind in ("metalava", "aapt", "resource"))
            or "/android_common" in path
            or path.endswith((".apk", ".jar"))
        )
        lanes = {"java" if jvm_or_resources else "native"}
        for child in children[node]:
            lanes.update(system_lanes.get(child, ()))
        system_lanes[node] = lanes
        if len(lanes) == 1:
            waves[node] = "framework-core-system"
            shards[node] = f"framework-core-system-{next(iter(lanes))}"
        else:
            shards[node] = "framework-core-system-shared"

    # Put only the producers used by multiple lanes in the earlier wave.
    # Work back from the terminal consumers to keep each lane closed over
    # its inputs, apart from the shared outputs and earlier waves.
    framework_lanes: dict[int, set[str]] = {}
    framework = {
        node for node, shard in shards.items() if shard == "framework-framework"
    }
    outputs = {node: min(graph.outputs[node]) for node in framework}
    intermediate = {
        node: framework_lane(path)
        for node, path in outputs.items()
        if "/.intermediates/" in path
    }
    for node in reversed(order):
        if node not in framework:
            continue
        lanes = {
            lane for child in children[node] for lane in framework_lanes.get(child, ())
        }
        if not lanes:
            # Install and packaging targets have no source path of their own.
            if node in intermediate:
                lanes = {intermediate[node]}
            else:
                input_lanes = {
                    intermediate[parent]
                    for parent in parents[node]
                    if parent in intermediate
                }
                lanes = (
                    input_lanes
                    if len(input_lanes) == 1
                    else {framework_lane(outputs[node])}
                )
        framework_lanes[node] = lanes
        if len(lanes) == 1:
            waves[node] = "framework-products"
            shards[node] = f"framework-{next(iter(lanes))}"
        else:
            shards[node] = "framework-shared"

    stages: dict[str, Stage] = {}
    matrices: dict[str, list[str]] = defaultdict(list)
    manifests: dict[str, set[str]] = defaultdict(set)
    external: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    exported: dict[str, set[str]] = defaultdict(set)
    configured: dict[str, set[str]] = defaultdict(set)
    wave_order = {
        wave: index
        for index, wave in enumerate(
            (
                "prepare",
                "platform",
                "framework-base",
                "framework-core",
                "framework-core-system",
                "framework",
                "framework-products",
                "components",
                "install",
                "partitions",
                "image",
            )
        )
    }
    root_setup = graph.producer[ROOT_SETUP]
    for node in order:
        shard, wave = shards[node], waves[node]
        inputs = paths[node]
        if shard not in stages:
            stages[shard] = Stage(
                wave=wave, actions=0, parents={}, exports=[], configured=[]
            )
            matrices[wave].append(shard)
            if shard in ROOT_SETUP_STAGES and shard != shards[root_setup]:
                # Kati also creates the guest root directories and symlinks.
                manifests[shard].update(graph.outputs[root_setup])
                inputs = inputs.union(paths[root_setup])
                stages[shard]["actions"] += 1
        stages[shard]["actions"] += 1
        manifests[shard].update(graph.outputs[node])
        for path in inputs:
            if path == ROOT_SETUP and shard in ROOT_SETUP_STAGES:
                continue
            producer = graph.producer.get(path)
            if producer is None:
                if path.startswith(BUILD):
                    configured[shard].add(path.removeprefix(BUILD))
                continue
            upstream = shards[producer]
            if upstream == shard:
                continue
            if wave_order[waves[producer]] >= wave_order[wave]:
                raise ValueError(
                    f"Job {shard} needs {upstream} in the same or a later wave: {path}"
                )
            if not path.startswith(BUILD):
                raise ValueError(f"Job output outside the transferable tree: {path}")
            relative = path.removeprefix(BUILD)
            external[shard][upstream].add(relative)
            exported[upstream].add(relative)
        # Keep phony rules consumed by this job, stopping at the next real edge.
        virtual = list(graph.inputs[node])
        while virtual:
            path = virtual.pop()
            producer = graph.producer.get(path)
            if (
                producer is not None
                and graph.rules[producer] == "phony"
                and path not in manifests[shard]
            ):
                manifests[shard].update(graph.outputs[producer])
                virtual.extend(graph.inputs[producer])

    # Clang reads the generated sysroot headers through --sysroot. Ninja
    # declares the stamp as an order-only input to the compiler.
    ndk_producer = graph.producer[BUILD + NDK_HEADERS_STAMP]
    ndk_stage = shards[ndk_producer]
    ndk_headers = {
        path
        for path in graph.inputs[ndk_producer]
        if path.startswith(BUILD + NDK_INCLUDE)
    }
    if not ndk_headers or any(
        shards[graph.producer[path]] != ndk_stage for path in ndk_headers
    ):
        raise ValueError("NDK sysroot headers must be built with their stamp")
    if NDK_HEADERS_STAMP in exported[ndk_stage]:
        headers = {path.removeprefix(BUILD) for path in ndk_headers}
        exported[ndk_stage].update(headers)
        for stage_parents in external.values():
            ndk_inputs = stage_parents.get(ndk_stage)
            if ndk_inputs and NDK_HEADERS_STAMP in ndk_inputs:
                ndk_inputs.update(headers)

    for name, stage in stages.items():
        configured[name].update(release_maps(configured[name]))
        stage["parents"] = {
            parent: sorted(items) for parent, items in sorted(external[name].items())
        }
        stage["exports"] = sorted(exported[name])
        stage["configured"] = sorted(configured[name])
    return Plan(
        abi=ABI,
        stages=dict(sorted(stages.items())),
        matrices={wave: sorted(names) for wave, names in matrices.items()},
    ), dict(manifests)


def build_outputs(line: str) -> list[str]:
    # Ninja escapes a literal colon, space, or dollar with '$'. The first
    # unescaped colon separates the outputs from the rule and its inputs.
    separator = line.index(":", 6)
    prefix = line[6:separator]
    if "$" not in prefix:
        paths = prefix.split()
    else:
        separator = next(
            match.start()
            for match in NINJA_SEPARATOR.finditer(line, 6)
            if match[0] == ":"
        )
        paths = ninja_paths(line[6:separator])
    return [canonical_ninja_path(path) for path in paths if path != "|"]


def canonical_ninja_path(path: str) -> str:
    normalized = normpath(path)
    return normalized.removeprefix("/") if normalized.startswith("//") else normalized


def ninja_paths(value: str) -> list[str]:
    return [re.sub(r"\$([ $:])", r"\1", path) for path in NINJA_PATH.findall(value)]


def ninja_lines(source: TextIO) -> Iterator[tuple[str, str]]:
    for line in source:
        pieces = [line]
        while line.endswith("$\n") and not line.endswith("$$\n"):
            line = next(source)
            pieces.append(line)
        block = "".join(pieces)
        # Only build paths need to be read. Preserve Ninja's raw blocks when writing.
        yield (
            block.replace("$\n", "") if pieces[0].startswith("build ") else pieces[0],
            block,
        )


def ninja_include(line: str) -> str:
    member = line.strip().split(maxsplit=1)[1]
    if not member.startswith(BUILD):
        raise ValueError(f"Unexpected Ninja include: {member}")
    return member.removeprefix(BUILD)


def scan_manifests(root: Path, entry: str) -> tuple[dict[str, list[str]], set[str]]:
    validators: dict[str, list[str]] = {}
    visited: set[str] = set()
    pending = [entry]
    while pending:
        relative = pending.pop()
        if relative in visited:
            continue
        visited.add(relative)
        with (root / relative).open() as source:
            for line, _ in ninja_lines(source):
                if line.startswith(("subninja ", "include ")):
                    pending.append(ninja_include(line))
                elif (
                    line.startswith("build ")
                    and "|@" in line
                    and (marker := NINJA_VALIDATIONS.search(line))
                ):
                    targets = [
                        canonical_ninja_path(path)
                        for path in ninja_paths(line[marker.end() :])
                    ]
                    for output in build_outputs(line):
                        validators[output] = targets
    return validators, visited


def project_manifests(
    root: Path, entry: str, destination: Path, selected: set[str], rules: set[str]
) -> None:
    # First retain only build blocks in the final image closure. Rules and
    # variables are kept in their original subninja scopes.
    unresolved = selected.copy()

    def project(relative: str) -> None:
        target = destination / relative
        if target.exists():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with (root / relative).open() as source, target.open("w") as output:
            keep = True
            for line, block in ninja_lines(source):
                if line.startswith(("subninja ", "include ")):
                    child = ninja_include(line)
                    project(child)
                    output.write(f"{line.split()[0]} /mnt/work/manifests/{child}\n")
                elif line.startswith("build "):
                    matches = selected.intersection(build_outputs(line))
                    keep = bool(matches)
                    if keep:
                        unresolved.difference_update(matches)
                        # The validators are scheduled as explicit shard targets.
                        marker = (
                            NINJA_VALIDATIONS.search(line) if "|@" in line else None
                        )
                        output.write(line[: marker.start()] + "\n" if marker else block)
                elif line.startswith("rule "):
                    keep = line.split()[1] in rules
                    if keep:
                        output.write(block)
                elif line.startswith((" ", "\t")):
                    if keep:
                        output.write(block)
                elif line.strip() and not line.startswith(("#", "default ")):
                    keep = True
                    output.write(block)

    project(entry)
    if unresolved:
        missing = ", ".join(sorted(unresolved)[:5])
        raise ValueError(
            f"{len(unresolved)} selected Ninja outputs have no rule: {missing}"
        )


def select_stage(
    source: Path, destination: Path, selected: set[str], entry: str
) -> None:
    for path in source.rglob("*.ninja"):
        target = destination / "manifests" / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        with path.open() as original, target.open("w") as projected:
            keep = True
            for line, block in ninja_lines(original):
                if line.startswith("build "):
                    keep = any(item in selected for item in build_outputs(line))
                elif not line.startswith((" ", "\t")):
                    keep = True
                if keep:
                    projected.write(block)
    shutil.copyfile(destination / "manifests" / entry, destination / "stage.ninja")
    with (destination / "stage.ninja").open("a") as projected:
        projected.write("\nbuild aosstudio_stage: phony")
        for item in sorted(selected):
            projected.write(" $\n  " + ninja_path(item))
        # Kati marks aliases as phony outputs in Android's Ninja.
        projected.write("\n  phony_output = true\n")


def ninja_path(path: str) -> str:
    return path.replace("$", "$$").replace(" ", "$ ").replace(":", "$:")


def safe_output(path: str) -> Path:
    parsed = PurePosixPath(path)
    if not parsed.parts or parsed.is_absolute() or ".." in parsed.parts:
        raise ValueError(f"Unexpected build output: {path!r}")
    return Path(parsed)


def write_plan(
    graph: Graph, validations: set[str], ninja_root: Path, entry: str, destination: Path
) -> Plan:
    print(f"Scheduled {len(validations)} Ninja validation targets")
    destination.mkdir()
    result, selection = plan(graph, validations)
    (destination / "plan.json").write_text(
        json.dumps(result, separators=(",", ":")) + "\n"
    )
    (destination / "selection.json").write_text(
        json.dumps(
            {stage: sorted(paths) for stage, paths in selection.items()},
            separators=(",", ":"),
        )
        + "\n"
    )
    project_manifests(
        ninja_root,
        entry,
        destination / "manifests",
        set().union(*selection.values()),
        set(graph.rules.values()),
    )
    for name, stage in result["stages"].items():
        print(
            f"{name:30} {stage['actions']:7} actions {len(stage['exports']):7} outputs to transfer"
        )
    return result
