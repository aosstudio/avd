# Build the LineageOS system image

Build on a Linux x86-64 host with Bubblewrap and disk-backed storage. Use the target `lineage_sdk_phone_x86_64-cp2a-eng` from the pinned LineageOS manifest. The build script executes the upstream `emu_img_zip` target offline. Start with eight compile jobs and reserve 250–300 GiB for sources, intermediate files and verification. KVM is required for the current boot check.

## Prepare the inputs

Run `make fetch` to check and unpack the AOSStudio JDK, guest kernel, host tools, emulator, Platform Tools, Command-Line Tools and WebView against `locks/inputs.json`. To stage already downloaded archives, set `AVD_RELEASE_CACHE` to a directory containing one subdirectory per upstream repository. Set `AVD_WEBVIEW_ARCHIVE` to use a local copy of the locked WebView Release archive. The lock verifies both the archive and the APK. The system build imports the APK and applies the product's Android signing configuration.

Set these variables for the prepared LineageOS build environment.

| Variable | Value |
| --- | --- |
| `AVD_SOURCE` | Read-only source directory prepared from `locks/lineage-24.0.xml`, with the audited project selection, LineageOS overlays, patches, toolchains and prebuilts already applied. |
| `AVD_BUILDER_ROOT` | Linux x86-64 host-tool root with Bash, Python 3, Git, Bison, Flex and the shared libraries used by the tools. |
| `AVD_HOST_TOOLS` | Supplemental tools expected in `prebuilts/build-tools/linux-x86/bin`, including the source-built `acp`, `one-true-awk` and `create_minidebuginfo`. The script installs the locked `ckati`, Ninja and Toybox over the supplemental copies. |
| `AVD_HOST_PATH` | Audited `prebuilts/build-tools/path/linux-x86` helper directory. |
| `AVD_GO` | Audited Go toolchain used to build Soong. |
| `AVD_SDK_HISTORY` | The audited source-built API history selected by the prepared tree. |

`AVD_BUILD_CACHE` optionally supplies a matching Soong output tree. Bubblewrap mounts it as the read-only lower layer and writes changes under `out/work/`. Use it only with the exact source layout and product configuration that produced the cache. The first migration run imports the reviewed inputs from the existing local pilot. The cold source preparation and patch replay still need to move into this repository.

For a local rebuild from a previous Bubblewrap build, point `AVD_BUILD_CACHE_OVERLAY` at that run's `work/overlay` and keep its original `AVD_BUILD_CACHE` as the base layer. Set `AVD_BUILD_OUTPUT` to a fresh disk-backed directory under `out/`. Soong reevaluates the current sources before Ninja reuses outputs from either layer.

For a pilot source tree that still contains `external/aac`, apply the codec replacement before building.

```sh
export AVD_SOURCE="$(bash scripts/prepare-aac.sh "$AVD_SOURCE" out/source-xaac)"
```

The resulting source tree omits the FDK project. The patch builds AOSP's XAAC decoder under the existing AAC MediaCodec name and provides mono and stereo AAC-LC encoding through the Apache-2.0 libxaac library. The image retains the software xHE-AAC decoder through libxaac. The first version leaves out xHE-AAC encoding, the FDK-based in-process decoder, Bluetooth A2DP AAC, and IAMF's AAC backend. The other Bluetooth codecs and IAMF's Opus, FLAC and PCM decoding stay enabled. Build preflight rejects any FDK reference in the target graph. [Pinned libxaac license](https://android.googlesource.com/platform/external/libxaac/+/8d9809f480fb56c68ff6b76927aceb382d55045e/LICENSE)

## Build and verify

```sh
make preflight
make build BUILD_JOBS=8
AVD_JAVA_APK=/path/to/java-app-debug.apk \
AVD_KOTLIN_APK=/path/to/kotlin-app-debug.apk \
make verify
```

The ZIP and input record are written under `out/local/`. Verification installs the ZIP and released emulator into a clean SDK root using SDK Manager and a local file repository. It creates an AVD and checks the packaged kernel against the released bytes. It configures the first-boot defaults in the AVD state and restarts the emulator with snapshots disabled. The cold guest must reach Launcher3, register the host keyboard, retain the software keyboard setting and validate AndroidWifi without interaction. It compares the installed WebView's code and native libraries against the imported APK after Android product signing, renders a page in Jelly and checks the Java and Kotlin sample UI. The expected samples are `demo.javaapp` and `demo.kotlinapp` from the AOSStudio SDK verification fixtures.

Set `AVD_VERIFY_GUI=1` and provide Xvfb and xdotool on `PATH` to exercise both keyboards. The GUI check focuses a Jelly text field, waits for the on-screen keyboard and types into the emulator's X11 window with host key events.

To also exercise the guest AAC codecs, compile [AacRoundTrip.java](../tests/AacRoundTrip.java) with the released JDK against the AOSStudio API 37 `android.jar` and use the released SDK's D8 with `--min-api 37` to package the classes as `aac-codec-probe.jar`. Set `AVD_AAC_PROBE` to that JAR for local verification. The guest MediaCodec round trip uses split PCM buffers and a partial final frame. It checks that real AAC output decodes to non-silent PCM at the requested rate and channel count.

## Run the split build

Select **Build LineageOS AVD** in GitHub Actions and choose a branch. The workflow runs on Ubuntu 26.04. The first version uses a reviewed source bundle in the private `ghcr.io/aosstudio/avd-build-inputs` package while cold source intake and patch replay move into this repository. Grant the repository's Actions workflows access to the package and set the following repository variable.

Select **cache_only** to populate the upstream source and Release caches for the selected branch. This run only executes `plan` and needs no prepared source bundle.

| Variable | Input |
| --- | --- |
| `AVD_SOURCE_OCI` | OCI digest reference for a reviewed `tar.zst` with `source/` and `sdk-history/` at its root. The source tree must generate the pinned product graph without FDK AAC. |

Pack the prepared source bundle as a single compressed tar stream split into 768 MiB layers named `bundle.part-0000`, `bundle.part-0001` and so on. Use the `ghcr.io/aosstudio/avd-build-inputs@sha256:…` manifest digest so every job gets the same source. The `plan` job fills an OCI cache from the upstream archive and AOSStudio Release locks. OCI blobs retain the upstream bytes. Gitiles archives with verified Git tree hashes can be repacked upstream without invalidating their content lock. Build and verification jobs restore only the cached blobs they use. Build jobs compile `acp`, awk and Blueprint's Go standard-library files offline. `plan` compiles Jar Jar and MiniDebugInfo, uses the released Turbine, and includes these tools in the plan handoff. Verification compiles and signs the Java and Kotlin SDK examples and builds the AAC probe using the cached SDK components. The verification runner needs access to `/dev/kvm`.

| Stage | Work and handoff |
| --- | --- |
| Plan | Generate the upstream Soong/Kati graph, check the target closure and export job matrices and reduced Ninja manifests. |
| Prepare | Generate headers and sources and build the host tools needed by independent device object compilation. |
| Platform | Compile eight batches of device object files. The planner groups objects by source project and balances the batches by object count. |
| Framework | Compile shared dependencies in three waves based on the Ninja dependency graph and estimated action cost. |
| Components | Build SystemUI, Launcher and Settings in separate jobs. |
| Install | Complete installation and associated metadata once the component outputs are available. |
| Partitions | Build the system and system_ext images, the product image, and the vendor, system_dlkm and ramdisk images in three jobs. |
| Image | Run the upstream packaging rules using the partition images and imported tools. Save the candidate ZIP and check the kernel against the locked input. |
| Verify | Download the stored ZIP, install it through SDK Manager and run the boot and UI checks. This runs on cache hits as well. |

Jobs restore the files that their Ninja rules need. This includes installed host tools and their runtime dependencies, configured build fingerprints, and Android symlinks that resolve inside the guest. The local Launcher proof ran 192 actions after restoring its upstream files. The largest prerequisite set in the pilot occupied about 13 GiB before compression. The image assembly restored about 2.7 GiB, produced a 1.16 GiB ZIP and passed the install and boot checks. Build jobs record elapsed time, peak disk usage and free space, with an 8 GiB reserve. Qualify the compile waves and KVM on an actual GitHub runner before relying on these local measurements.

### Reuse outputs between commits

Use the branch's draft Release to download and reuse completed jobs. Each job has a fixed asset name. If the archive reaches 2 GiB, the upload uses segments plus a fixed-name manifest uploaded last. Each downloaded segment is checked against GitHub's asset digest. To rebuild a job, delete its asset or the corresponding multipart manifest and delete the downstream assets affected by the change. Apply the same procedure when changing an input. The cleanup workflow removes the matching draft after the branch is deleted.

Before publishing an AVD, satisfy the FFmpeg corresponding-source and relink obligations for WebView, qualify release signing, and repeat the runtime checks on the final ZIP. [Android release signing](https://source.android.com/docs/core/ota/sign_builds)
