# Build the LineageOS system image

Build either guest on a Linux x86-64 Docker host with disk-backed storage. Initialize the shared build tools with `git submodule update --init`. The pinned LineageOS targets are `lineage_sdk_phone_x86_64-cp2a-user` and `lineage_sdk_phone_arm64-cp2a-user`. Both select release ART, enable SystemUI's R8 optimization and precompile system app DEX. The build uses release `dex2oat` on the host and executes the upstream `emu_img_zip` target offline in the pinned Debian 13 environment. Reserve 250–300 GiB for sources, intermediate files and verification, plus the configured free-space reserve.

Check **x86_64**, **arm64-v8a**, or both in **Build LineageOS AVD**. Only **x86_64** is checked by default. For local commands, set `AVD_ABI` for the guest to build. Verification runs on a Linux host with the matching CPU architecture. Verify checks the packaged kernel, installs the image through SDK Manager, and creates an AVD. It runs the boot and runtime checks with KVM when available and skips those checks on ARM64 hosts without KVM, including `ubuntu-26.04-arm`. Failed boot and runtime checks upload diagnostic logs.

## Independent cold builds

Use a fresh checkout and output directory for each build. Local preparation downloads the same locked source archives, SDK history inputs and Release assets that the hosted build uses. You can copy verified `out/source-archives` and `out/plan-archives` directories between clean build workspaces to avoid repeating source downloads.

```sh
BUILD_JOBS=8 bash ci/run-debian.sh build python3 scripts/stage.py local build
```

Verify a cold build with the same SDK installation, sample builds and first-boot checks used in CI.

```sh
bash ci/run-debian.sh verify python3 scripts/stage.py local verify
```

Compare `out/split/<abi>/debian-packages.tsv` and the SHA-256 of `out/local/aosstudio-lineageos-24.0-api-37-<abi>.zip` from two independent runs. The ZIP comes from the upstream packaging target. The image build epoch comes from the pinned LineageOS source date, and the upstream ZIP writer sets its own fixed entry timestamps. If the ZIPs differ, compare the uncompressed members to identify which image or metadata changed.

## Prepare the inputs

Run `make fetch` to check and unpack the AOSStudio JDK, guest kernel, host tools, Platform Tools, Build Tools, Command-Line Tools and WebView against `locks/inputs.json`. To stage already downloaded archives, set `AVD_RELEASE_CACHE` to a directory containing one subdirectory per upstream repository. Set `AVD_WEBVIEW_ARCHIVE` to use a local copy of the locked WebView Release archive. The lock verifies both the archive and the APK. The system build imports the APK and applies the product's Android signing configuration.

The `partition-product` job adds the official F-Droid APK from `locks/fdroid.json` to `/product/app/FDroid` before generating `product.img`. Both guest ABIs use that same signed APK and Android's standard install confirmation. The build preserves the APK bytes and installs the GPL license and corresponding source link in `/product/etc/licenses/F-Droid.txt`. The release notes also link to the corresponding source.

The same stage adds the official microG Services and Companion APKs locked in `locks/microg.json`. It preserves their upstream signatures, extracts each guest ABI's native libraries beside GmsCore, and installs the source reference and license material in `/product/etc/licenses/microg`. Companion is a regular preinstalled app. Services is a privileged app with an allowlist for the location provider and Cloud Messaging's temporary Doze exemption. The `user` build keeps LineageOS's package name and signing certificate checks for microG.

## Compare Play Services compatibility

Download [OwnTracks 2.6.0 GMS](https://github.com/owntracks/android/releases/download/v2.6.0/owntracks-release-gms-420600069.apk) from the OwnTracks release. Its SHA-256 is `4ae93e0a53729231d5f8b578e0eefc0368c3511960d4e41722f2f28bb2d448da`. The F-Droid build uses the Android location APIs and serves as a control for basic location support. [OwnTracks build flavors](https://github.com/owntracks/android#build-flavours)

1. Install the same GMS APK on a clean older AVD without Play Services and on the microG AVD. Use a fresh app installation so that the welcome screens appear on both.
2. Open OwnTracks and advance through the welcome screens, granting precise location permission. Continue past **Set up a connection** without setting up a server. No Google account is needed. The old image should display **Google Play Services are not available**. The microG image should skip the Play Services screen and reach the final welcome page. OwnTracks decides whether to display the screen using `GoogleApiAvailability`. [OwnTracks Play Services check](https://github.com/owntracks/android/blob/v2.6.0/project/app/src/gms/java/org/owntracks/android/ui/welcome/fragments/PlayFragment.kt)
3. After setup, select **Move** monitoring in OwnTracks. In the emulator's **Extended controls → Location**, send a new position to the running microG AVD. Check that the current position in OwnTracks changes to the injected location. Move mode requests a GPS fix regularly, and the GMS build routes that request through `FusedLocationProviderClient`. [OwnTracks Move mode](https://owntracks.org/booklet/features/location/#android) · [OwnTracks location client](https://github.com/owntracks/android/blob/v2.6.0/project/app/src/gms/java/org/owntracks/android/gms/location/GMSLocationProviderClient.kt)

Use **Settings → Apps → See all apps** to disable or re-enable microG Services and microG Companion individually. The build verification checks that both remain disabled after a cold restart and can be enabled again.

Set these variables for the prepared LineageOS build environment.

| Variable | Value |
| --- | --- |
| `AVD_SOURCE` | Read-only source directory prepared from `locks/lineage-24.0.xml`, with the audited project selection, LineageOS overlays, patches, toolchains and prebuilts already applied. |
| `AVD_BUILDER_ROOT` | Linux x86-64 host-tool root with Bash, Python 3, Git, Bison, Flex and the shared libraries used by the tools. |
| `AVD_HOST_TOOLS` | Supplemental tools expected in `prebuilts/build-tools/linux-x86/bin`, including the source-built `acp`, `one-true-awk`, `yasm` and `create_minidebuginfo`. The script installs the locked `ckati`, Ninja and Toybox over the supplemental copies. |
| `AVD_HOST_PATH` | Audited `prebuilts/build-tools/path/linux-x86` helper directory. |
| `AVD_GO` | Audited Go toolchain used to build Soong. |
| `AVD_SDK_HISTORY` | The audited source-built API history selected by the prepared tree. |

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

The ZIP and input record are written under `out/local/`. The image uses Goldfish `SdkSetup` for noninteractive first boot. It completes Android setup, joins AndroidWifi and enables the soft keyboard alongside the hardware keyboard. Verification downloads the newest Linux GNU Emulator for the host architecture from the Emulator repository's `latest` Nightly. It installs the Emulator and the built ZIP into a clean SDK root using SDK Manager and creates a fresh AVD. It checks the packaged kernel against the released bytes and checks the guest build variant, ART and SystemUI precompiled files. On first boot and after a cold restart it checks Launcher3, both keyboards, AndroidWifi and the SystemUI ANR log. It compares the installed WebView's code and native libraries against the imported APK after Android product signing, renders a page in Jelly and checks the Java and Kotlin sample UI. The expected samples are `demo.javaapp` and `demo.kotlinapp` from the AOSStudio SDK verification fixtures.

Set `AVD_VERIFY_GUI=1` and provide Xvfb and xdotool on `PATH` to exercise both keyboards on first boot. Verification attaches a host keyboard through the AVD hardware profile. The GUI check focuses a Jelly text field, waits for the on-screen keyboard and types into the emulator's X11 window with host key events.

Revision 2 adds rooted ADB. Verification checks the packaged revision and build variant before starting the emulator. On a fresh boot it checks that ADB starts as UID 2000, `adb root` changes it to UID 0 and `adb unroot` returns it to UID 2000. The root session runs under enforcing SELinux, and the image keeps ADB authentication and the `user` build's non-debuggable setting.

To also exercise the guest AAC codecs, compile [AacRoundTrip.java](../tests/AacRoundTrip.java) with the released JDK against the AOSStudio API 37 `android.jar` and use the released SDK's D8 with `--min-api 37` to package the classes as `aac-codec-probe.jar`. Set `AVD_AAC_PROBE` to that JAR for local verification. The guest MediaCodec round trip uses split PCM buffers and a partial final frame. It checks that real AAC output decodes to non-silent PCM at the requested rate and channel count.

## Run the split build

Select **Build LineageOS AVD** in GitHub Actions and choose a branch. Ubuntu 26.04 hosts the fixed Debian 13 build and verification containers. The `plan` job enables extra disk swap on the host before starting a cold Soong graph build.

Build jobs look for each stage output in the current branch's draft first, then in the `main` draft. The plan job records the `main` asset IDs and SHA-256 digests for the duration of the run. Jobs upload newly built outputs to the current branch. If a change invalidates a cached output, remove the affected assets from the branch draft and the `main` draft before running the build.

The `plan` job fetches the locked source and SDK history inputs through the shared downloader and fills `ghcr.io/aosstudio/avd-downloads` with verified third-party files eligible for caching. The shared cache is available to subsequent jobs. GitHub releases, source archives and raw files are fetched directly and checked against the locks. Gitiles archives with verified Git tree hashes can be repacked upstream without invalidating their content lock. Build jobs replay the source patches before compiling. To reproduce the checkout from materialized input files locally, run `PYTHONPATH=build-common/python python3 scripts/source_inputs.py <archive-directory> <new-source-directory>`.

Qualify a guest build variant change on a fresh branch. Before rebuilding on a branch with an existing draft, retire the graph, stage and image assets from the previous environment or variant. Reuse the host support archive when its inputs are unchanged.

The `plan` job compiles host OpenSSL, Jar Jar, MiniDebugInfo and Soong's `pom2bp` from the locked checkout. It generates AndroidX imports from the cached publisher artifacts and POMs. The SDK handoff carries the released AOSStudio API 37.0 public and system stubs, source-built MediaProvider Extension 22 stubs, and API baselines derived from the pinned sources and release flags. Verification builds the Java, Kotlin and AAC samples using the cached SDK components.

Entries with a `snapshot` pin identify individual Apache-2.0 AndroidX or Android Support artifacts and their POMs at the AOSP revision selected by the LineageOS manifest. Their package-specific grants cover those artifacts under the open-source component clause of the SDK terms. The lock covers the artifact and POM downloads, and input preparation preserves their original embedded notices. [Android SDK terms](https://developer.android.com/studio/terms)

Soong runs the published Apache-2.0 Kotlin Symbol Processing CLI for annotation processing. The AndroidX AppFunctions compiler is a host input at the same pinned AOSP revision, with its embedded license carried into the source tree.

The build uses Metalava from the locked AOSStudio host tools release. The release builds Metalava from the same AOSP commit selected by the LineageOS manifest.

The `user` variant uses the Apache-2.0 native AFDO profiles from the pinned AOSP `toolchain/pgo-profiles` project. The ART patch excludes the debug and testing APEXes from the release build graph, and preflight checks the graph for SystemUI R8 and dexpreopt commands. [Pinned AFDO package](https://android.googlesource.com/toolchain/pgo-profiles/+/44bae3346df2d8657cde54a5ee069067d607e689/sampling/Android.bp)

The build enables Soong's fixed filesystem timestamps so partition images do not record when staging files were created. The empty EROFS mount probe uses root ownership regardless of the build account. IntentResolver keeps a coroutine helper and its compiler-generated bridge signatures stable across R8 worklist orders so its DEX, mapping and precompiled files can be reproduced. The emulator system and vendor disks use stable UUIDv5 identifiers for their primary and backup GUID partition tables.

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

Use the branch's draft Release to download and reuse completed jobs. x86-64 keeps its existing stage names, and ARM64 uses the `-arm64-v8a` suffix for its graph, stage and image assets. Each multipart upload publishes its manifest after the segments have been uploaded. Each downloaded segment is checked against GitHub's asset digest. To rebuild a job, delete its asset or the corresponding multipart manifest and delete the downstream assets affected by the change. Apply the same procedure when changing an input. The cleanup workflow removes the matching draft after the branch is deleted.

The Plan job restores the ABI-specific graph and shared `plan-support.tar.zst` independently. When both guests are selected, their Plan jobs run one at a time so they can reuse the same host support archive. The subsequent build jobs can overlap. Both guests use the same x86-64 host MiniDebugInfo and Java tools, SDK history, and prepared host OpenSSL files. The upstream source caches are also shared when the locked inputs match. Remove the applicable graph archive when changing graph inputs such as source locks, product configuration, or patches. Remove the support archive when changing the inputs or scripts that build it. Changes to sharding alone can reuse both archives. Each run passes its fresh `plan-<abi>.tar.zst` Actions artifact to the jobs for that guest.

### Publish a nightly build

Run **Build LineageOS AVD** on `main` with the guest ABI to publish. The image job uploads every newly built ZIP to the branch draft before verification. After the boot and runtime checks pass, the workflow replaces that ABI's ZIP on the `latest` Nightly release. The other ABI keeps its current asset.

### Publish a versioned release

After changing the WebView lock, invalidate the affected framework stages and their downstream outputs for both guests before running **Build LineageOS AVD**. Clearing only the final ZIPs can leave the old APK in the product partition. Wait until both guests pass the on-device WebView payload check and update Nightly.

Run **Release** on `main` with a positive `build_revision` starting at `1`. The workflow checks both Nightly ZIPs against the guest ABIs, Android package metadata and pinned LineageOS commit. Both images must have the same SDK package revision. The release tag uses the LineageOS version and the independent AOSStudio build revision, for example `v24.0-1`. Publication copies the verified ZIPs without rebuilding them.

### Generate system image catalogs

After publishing both images, run `make catalog AVD_ABI=x86_64` and `make catalog AVD_ABI=arm64-v8a` with an authenticated GitHub CLI. Use `FEED` to choose a fresh output directory instead of `out/catalog-<abi>`. Each command verifies the image for the highest public build revision of the locked LineageOS version and writes `sys-img2-5-<abi>.xml` with a versioned ZIP URL. The SDK catalogs expect both XML files on the AVD repository's `latest` release.

Run **Publish catalog** on `main` after **Release** succeeds. It checks both images from one release listing and requires matching SDK revisions before updating either XML asset on the existing `latest` release. It leaves the tag, release notes and ZIPs in place. Uploads are separate, so rerun the workflow after an interruption. It skips matching SHA-256 digests and checks both digests after uploading.
