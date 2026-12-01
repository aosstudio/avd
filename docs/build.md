# Build the LineageOS system image

Build on a Linux x86-64 host with Bubblewrap, ImageMagick and disk-backed storage. Use the target `lineage_sdk_phone_x86_64-cp2a-eng` from the pinned LineageOS manifest. The build script executes the upstream `emu_img_zip` target offline. Start with eight compile jobs and reserve 250–300 GiB for sources, intermediate files and verification. KVM is required for the current boot check.

## Prepare the inputs

Run `make fetch` to check and unpack the AOSStudio JDK, guest kernel, host tools, emulator, Platform Tools, Build Tools, Command-Line Tools and WebView against `locks/inputs.json`. To stage already downloaded archives, set `AVD_RELEASE_CACHE` to a directory containing one subdirectory per upstream repository. Set `AVD_WEBVIEW_ARCHIVE` to use a local copy of the locked WebView Release archive. The lock verifies both the archive and the APK. The system build imports the APK and applies the product's Android signing configuration.

Set these variables for the prepared LineageOS build environment.

| Variable | Value |
| --- | --- |
| `AVD_SOURCE` | Read-only source directory prepared from `locks/lineage-24.0.xml`, with the audited project selection, LineageOS overlays, patches, toolchains and prebuilts already applied. |
| `AVD_BUILDER_ROOT` | Linux x86-64 host-tool root with Bash, Python 3, Git, Bison, Flex and the shared libraries used by the tools. |
| `AVD_HOST_TOOLS` | Supplemental tools expected in `prebuilts/build-tools/linux-x86/bin`, including the source-built `acp`, `one-true-awk`, `yasm` and `create_minidebuginfo`. The script installs the locked `ckati`, Ninja and Toybox over the supplemental copies. |
| `AVD_HOST_PATH` | Audited `prebuilts/build-tools/path/linux-x86` helper directory. |
| `AVD_GO` | Audited Go toolchain used to build Soong. |
| `AVD_SDK_HISTORY` | The audited source-built API history selected by the prepared tree. |

`AVD_BUILD_CACHE` optionally supplies a matching Soong output tree. Bubblewrap mounts it as the read-only lower layer and writes changes under `out/work/`. Use it only with the exact source layout and product configuration that produced the cache.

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

Select **Build LineageOS AVD** in GitHub Actions and choose a branch. The workflow runs on Ubuntu 26.04 and uses the private `ghcr.io/aosstudio/avd-build-inputs` cache. Grant the repository's Actions workflows access to the package.

Select **cache_only** to populate the upstream source and Release caches for the selected branch. A separate job with read-only registry access restores samples from the source groups and uses the regular host bootstrap script to build and check `acp` and One True Awk with networking disabled.

The `plan` job fills the OCI cache from the upstream archive and AOSStudio Release locks. OCI blobs retain the upstream bytes. Gitiles archives with verified Git tree hashes can be repacked upstream without invalidating their content lock. Build jobs restore the verified upstream archives from GHCR and replay the source patches before compiling. To reproduce the checkout from materialized cached files locally, run `python3 scripts/source_inputs.py <archive-directory> <new-source-directory>`.

The `plan` job compiles host OpenSSL, Jar Jar, MiniDebugInfo and Soong's `pom2bp` from the locked checkout. It generates AndroidX imports from the cached publisher artifacts and POMs. The SDK handoff carries the released AOSStudio API 37.0 public and system stubs, source-built MediaProvider Extension 22 stubs, and API baselines derived from the pinned sources and release flags. Verification builds the Java, Kotlin and AAC samples using the cached SDK components. The verification runner needs access to `/dev/kvm`.

Entries with a `snapshot` pin identify individual Apache-2.0 AndroidX or Android Support artifacts and their POMs at the AOSP revision selected by the LineageOS manifest. Their package-specific grants cover those artifacts under the open-source component clause of the SDK terms. The lock covers the artifact and POM downloads, and input preparation preserves their original embedded notices. [Android SDK terms](https://developer.android.com/studio/terms)

Soong runs the published Apache-2.0 Kotlin Symbol Processing CLI for annotation processing. The AndroidX AppFunctions compiler is a host input at the same pinned AOSP revision, with its embedded license carried into the source tree.

The build uses Metalava from the locked AOSStudio host tools release. The release builds Metalava from the same AOSP commit selected by the LineageOS manifest.

Soong builds its D8 and R8 wrappers against the released AOSStudio Build Tools R8. The source lock supplies the AndroidX Jetifier CLI and its publisher dependencies, Manifest Merger 31.9.0-alpha03 for Soong manifests with `uses-sdk`, the Bazel 0.31.0 resource processor and Yasm 1.2.0 source.

Rust Bindgen uses the Clang r584948 driver, library and resource headers named by Soong, from the pinned AOSP toolchain repository. Soong sandboxes receive SDK history inputs as regular files. AAPT2 uses the released API 37 resource table with the historical public SDK stubs used for resource linking, while those stubs retain their original Java declarations.

The API 35 history supplies the Service Entitlement and AndroidX UWB system classpaths. Its public signatures serve as an intermediate for generating the Java system modules and framework AIDL declarations used by Soong.

The image's applications that previously compiled against API 35 or 36 use the AOSStudio API 37.0 Release. Their minimum and target SDK levels stay at the original values. ColorPicker's generated Java bridge uses API 18, and its consumer Messaging requires API 33.

SystemUI uses the published Graphics Core Java and resources. Soong compiles its JNI library from the same AndroidX release source and embeds it in the APK.

PermissionController uses the Apache-2.0 Car UI 2.6.0 publication from Google's Maven repository. The source lock records both the AAR and its publisher POM.

| Stage | Work and handoff |
| --- | --- |
| Plan | Restore or generate the upstream Soong/Kati graph, then export fresh job matrices and reduced Ninja manifests. Ninja validations are scheduled as explicit targets in the split build so they can use outputs from earlier jobs. |
| Prepare | Generate headers and sources and build the host tools needed by independent device object compilation. |
| Platform | Compile eight batches of device object files. The planner groups objects by source project and balances the batches by object count. |
| Framework | Compile shared dependencies in graph order. The last wave builds apps, connectivity, other Mainline modules and platform code in parallel after exporting the prerequisites shared by those jobs. |
| Components | Build SystemUI, Launcher and Settings in separate jobs. |
| Install | Complete installation and associated metadata once the component outputs are available. |
| Partitions | Build the system and system_ext images, the product image, and the vendor, system_dlkm and ramdisk images in three jobs. |
| Image | Run the upstream packaging rules using the partition images and imported tools. Save the candidate ZIP and check the kernel against the locked input. |
| Verify | Download the stored ZIP, install it through SDK Manager and run the boot and UI checks. This runs on cache hits as well. |

Jobs restore the files that their Ninja rules need. This includes installed host tools and their runtime dependencies, generated NDK sysroot headers alongside their Ninja stamp, configured build fingerprints, and Android symlinks that resolve inside the guest. The local Launcher proof ran 192 actions after restoring its upstream files. The largest prerequisite set in the pilot occupied about 13 GiB before compression. The image assembly restored about 2.7 GiB, produced a 1.16 GiB ZIP and passed the install and boot checks. Build jobs record elapsed time, peak disk usage and free space, with an 8 GiB reserve. Qualify the compile waves and KVM on an actual GitHub runner before relying on these local measurements.

### Reuse outputs between commits

Use the branch's draft Release to download and reuse completed jobs. Each job has a fixed asset name. If the archive reaches 2 GiB, the upload uses segments plus a fixed-name manifest uploaded last. Each downloaded segment is checked against GitHub's asset digest. To rebuild a job, delete its asset or the corresponding multipart manifest and delete the downstream assets affected by the change. Apply the same procedure when changing an input. The cleanup workflow removes the matching draft after the branch is deleted.

The Plan job restores `plan-graph.tar.zst` and `plan-support.tar.zst` independently. The graph archive holds the Soong and Kati manifests, Ninja dependencies and validations, and configured files. The support archive holds the host MiniDebugInfo and Java tools, SDK history, and prepared host OpenSSL files. Remove the graph archive when changing graph inputs such as the source locks, product configuration, or patches. Remove the support archive when changing the inputs or scripts that build those files. Changes to sharding alone can reuse both archives. Each Build run generates a fresh `plan.tar.zst` and passes it to that run's jobs as an Actions artifact.

### Publish a nightly build

Before enabling public Nightlies, satisfy the FFmpeg corresponding-source and relink obligations for WebView and qualify release signing. Set the repository Actions variable `AVD_NIGHTLY_RELEASE_ENABLED` to `true` once those prerequisites are complete. [Android release signing](https://source.android.com/docs/core/ota/sign_builds)

Run **Build LineageOS AVD** on `main` with `cache_only` disabled. After the boot and runtime checks pass, the workflow publishes the verified ZIP to the `latest` tag as the `Nightly build` prerelease.
