# PoGO Fleet for macOS

PoGO Fleet is a native macOS 14+ dashboard for the [automation workflows](../docs/README.md). Its local bridge reports connected phones, active workers, job output and saved session logs.

## Install the standalone app

On Apple Silicon, open the disk image and drag PoGO Fleet to Applications. Quit older instances after jobs finish, eject the image and open the installed copy. The standalone app includes Python, the Python dependencies, two compiled Vision OCR helpers and the workflows. It uses its own settings key for external checkout overrides. Choose **Fleet & Setup → Use Built-in Workflows** to return to the bundled version.

Configure the phones and machines in the private configuration directory on each Mac as described in [Getting started](../docs/getting-started.md). If Android Platform Tools are missing, review the Android SDK license in Control Room and choose **Accept license and install Android tools**. The app verifies the Google download and saves it privately. Enable USB debugging on the phone and authorize this Mac. Keep ADB on an accessible local volume, such as `~/sdk/platform-tools`, and put that directory first in the local machine's `path_prefix` if multiple SDKs are installed. iPhone control requires Xcode, Appium, WebDriverAgent and a trusted USB connection. The disk image contains no device profiles or signing keys.

Allow **PoGO Fleet** in **System Settings → Privacy & Security → Local Network** on each Mac that initiates fleet connections. If one direction fails, check permission on the initiating Mac. Check the configured ADB server if a connected Android phone disappears while another project is using a separate server.

## Build a disk image

Use an Apple Silicon Mac with Xcode tools, `uv`, a project Python environment and a Developer ID Application signing identity. Choose an unused output path.

```sh
./macos/test-app.sh
./macos/build-standalone.sh "$PWD/dist/PoGO Fleet.dmg"
```

The builder stages an allowlisted export, checks it for private data, verifies dependency hashes, signs the embedded code and tests both OCR helpers. Signing alone does not notarize the image. To request Apple notarization during a release build, set `POGO_NOTARY_PROFILE` to an existing `notarytool` Keychain profile. This submits the signed image to Apple, waits for acceptance, then staples and validates the ticket. Keep credentials out of source control.

## Build the checkout-based app

Follow [Getting started](../docs/getting-started.md) to set up Python, private configuration and the device tools. With Xcode command line tools available, run these commands at the checkout root.

```sh
./macos/test-app.sh
./macos/build-app.sh "$PWD/dist/PoGO Fleet.app" "$PWD"
open "$PWD/dist/PoGO Fleet.app"
```

The tests use offline fixtures. This build targets the current Mac's architecture, embeds the checkout path and verifies the signature. It prefers the checkout's `.venv` for Python. Set `POGO_SIGNING_IDENTITY` to pin a signing identity. Automatic selection prefers an Apple Development certificate and can fall back to ad hoc signing. This produces a local app without a bundled Python runtime or notarization.

Quit any older instance after jobs finish before opening a new build. Check **Fleet & Setup** if a saved checkout overrides the embedded path. To install a build in your Applications folder, use `"$HOME/Applications/PoGO Fleet.app"` as the first build argument. The script replaces an existing PoGO Fleet bundle only after verifying the staged build.

## Pairing and scope

The bridge listens on port 8795 by default. Use a trusted private network. The normal Bonjour connection uses token-authenticated HTTP, so network traffic is unencrypted. An explicit HTTPS endpoint needs a trusted TLS server that supports the `pogo-exec` protocol upgrade. Keep the token and private settings in `~/.config/pokemon-go-automation/fleet-bridge.json` outside the checkout.

On the first Mac, use **Fleet & Setup → Copy Fleet Token**. On the second Mac, enter the token with **Use Token**. Open both apps on the same network for Bonjour discovery.

- **All Online Apps** uses the local bridge and paired online apps.
- **This Mac Only** restricts the workflow to local devices. For a loopback-only bridge without Bonjour, quit the app and launch its executable with `POGO_FLEET_TRANSPORT=local` in the environment.
- **Apps + SSH Fallback** also allows configured Macs without an active app to participate. Their phones can be absent from the live preview.

## Before running a workflow

- Check the target list and use the workflow's plan or review option when available. Some previews read screens or fetch data. Clear's dry run applies the storage filter and counts matches without transferring them.
- Selectable workflows pass explicit phone names. Compatible workflows allow opting into unregistered Android devices. Starter skips unregistered devices. Direct trade and friendly battle pairs must share a host.
- **Ender** uses every eligible phone in scope, including unchecked phones. Review its plan before confirming. Full runs can permanently transfer Pokémon and complete trades.
- The app and bridge block Research Claim All combined with Plan because older workers could claim rewards. The updated Python command previews that combination without touching phones.
- The live console fetches changes for the visible job and keeps a bounded tail in memory. Use the job's on-disk log for older output. Wait for active jobs and workers to finish before changing bridge settings.
