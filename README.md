# AOSStudio AVD

AOSStudio AVD builds LineageOS 24.0 system images for the Android emulator. The x86-64 and ARM64 images target API 37.0 and use the matching AOSStudio guest kernel and WebView builds.

<img src="./screenshots/avd.png" width="240" alt="LineageOS app drawer showing F-Droid and microG Services">

[LICENSE](LICENSE) covers this repository’s build and packaging code. The system image and its components retain their upstream licenses.

## Use with AOSStudio Emulator
The system image can be used with a standalone emulator. See emulator's [doc](https://github.com/aosstudio/emulator/blob/main/README.md).

## Use with Android Studio

Although built for [AOSStudio](https://github.com/aosstudio/studio), you can install the system image into an existing Android Studio SDK and use it with the Android Emulator.

1. In Android Studio, open **Tools > SDK Manager** and copy the **Android SDK Location**. Install or update **Android Emulator** on the **SDK Tools** tab. [SDK Manager documentation](https://developer.android.com/studio/intro/update)
2. Download `aosstudio-lineageos-24.0-api-37-x86_64.zip` for Intel or AMD, or `aosstudio-lineageos-24.0-api-37-arm64-v8a.zip` for a supported ARM64 host such as Apple silicon. [Download the system images](https://github.com/aosstudio/avd/releases/tag/latest)
3. Run the commands for your OS below. Set the SDK path to the location from SDK Manager, select the ABI that matches your ZIP, and adjust the ZIP path if you downloaded it somewhere other than Downloads.

### Linux

```sh
sdk="$HOME/Android/Sdk"
abi=x86_64
image_dir="$sdk/system-images/android-37/lineage"
mkdir -p "$image_dir"
unzip "$HOME/Downloads/aosstudio-lineageos-24.0-api-37-$abi.zip" -d "$image_dir"
```

### macOS

On Apple silicon, use a native Terminal session so `uname -m` reports `arm64`.

```sh
sdk="$HOME/Library/Android/sdk"
case "$(uname -m)" in
    arm64) abi=arm64-v8a ;;
    x86_64) abi=x86_64 ;;
esac
image_dir="$sdk/system-images/android-37/lineage"
mkdir -p "$image_dir"
tar -xf "$HOME/Downloads/aosstudio-lineageos-24.0-api-37-$abi.zip" -C "$image_dir"
```

### Windows (PowerShell)

```powershell
$sdk = Join-Path $env:LOCALAPPDATA 'Android\Sdk'
$abi = 'x86_64'
$imageDir = Join-Path $sdk 'system-images\android-37\lineage'
$zip = Join-Path $HOME "Downloads\aosstudio-lineageos-24.0-api-37-$abi.zip"
New-Item -ItemType Directory -Force -Path $imageDir | Out-Null
tar.exe -xf $zip -C $imageDir
```

The ZIP creates the ABI subdirectory. After extraction, the image files and `source.properties` should be directly under `<SDK>/system-images/android-37/lineage/<ABI>/`.

### Create and start the virtual device

1. In Android Studio, open **View > Tool Windows > Device Manager**. From the welcome screen, use **More Actions > Virtual Device Manager**.
2. Click **+ > Create Virtual Device**, select a phone profile such as **Medium Phone**, and click **Next**.
3. Set **API** to **37** and **Services** to **Android Open Source**. Select the installed **LineageOS** system image for your ABI. Older wizards may list it under **x86 Images** or **Other Images**.
4. Click **Next** if the wizard shows a separate confirmation page. Name the device, click **Finish**, then click **Launch** next to it in Device Manager. [Device Manager documentation](https://developer.android.com/studio/run/managing-avds)

If the image is missing, restart Android Studio and check that `source.properties` is in the expected ABI directory under the **Android SDK Location** shown in SDK Manager.

## Changes from the default LineageOS emulator build

These changes apply to the AOSStudio phone images. The baseline is the default `eng` phone build described in the [LineageOS emulator build guide](https://lineageos.github.io/lineage_wiki/emulator.html#start-the-build).

- **First boot.** The device skips the setup wizard, connects to `AndroidWifi`, and opens the home screen. The on-screen keyboard stays available when the AVD's hardware keyboard is enabled.
- **App installation.** F-Droid is preinstalled. Installing an app from F-Droid uses Android's standard confirmation dialog.
- **Google Play services compatibility.** microG Services and microG Companion are preinstalled. You can disable or re-enable either app in **Settings > Apps > See all apps**.
- **Web content.** Jelly and apps that display embedded web content use the bundled Chromium WebView with proprietary codecs disabled. [AOSStudio WebView](https://github.com/aosstudio/webview)
- **ADB access.** The `user` image starts ADB with shell privileges. Run `adb root` to start a root ADB session or `adb unroot` to return to shell privileges. SELinux continues to enforce the guest's access policy.
- **Media.** The system uses libxaac for software AAC decoding and AAC-LC encoding. It omits xHE-AAC encoding, Bluetooth A2DP AAC, and the AAC decoder for IAMF. The platform image decoder omits RAW/DNG decoding.
- **Shell tools.** The preinstalled shell tools omit `unrar`.

The build also includes patches to make the system image ZIPs reproducible.
