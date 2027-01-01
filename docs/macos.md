# Test the WHFM browser interface on macOS

**Use synthetic data in local test folders only.** Keep real game folders, libraries and network shares out of this preview. Moving MCC files to the Windows Recycle Bin is unavailable on macOS.

Installing a new copy checks the temporary and final files against the archived bytes. On macOS, WHFM needs a local file system that supports hard links. If another file takes the destination name, the copy fails and the other file stays in place. Wait for transfers to finish before changing any files in the destination folder.

WHFM checks newly archived originals, files from data ZIPs and list copies against their expected content and file identity. An original with more than one hard link is unverified even if the bytes match. Do not edit the library or profile during a transfer. A change after the final check can still affect the result. A list switch that needs the Windows Recycle Bin remains unavailable on macOS. If a copy fails, check the reported paths before trying again. An unexpected file can remain in place even when WHFM reports a failed operation.

**Known list issue.** If another program replaces a new map during final confirmation and WHFM also fails to correct the database, WHFM reports a database error. At the next start it may suggest the list that failed. Check the maps in the profile before switching lists again.

After an interrupted archive operation, WHFM uses its journal to verify temporary files. It reports unresolved archive parts and keeps complete originals without a catalog entry. It can retry one blocked repair while other originals remain available. Back up the library including hidden work folders before attempting manual recovery.

After an interrupted installation, a refresh checks MCC and Reclaimer destination folders for `*.whfm-part` files older than ten minutes when this library has no copy in progress. WHFM keeps files that start with an older filename prefix and reports their paths. Automatic removal requires a name made up of 32 lowercase hexadecimal characters, an optional extension such as `.mvar` and the suffix `.whfm-part`. WHFM also checks the contents before removal.

- The temporary copy must match a verified game file in the library or the beginning of a larger one. Even if the bytes match, WHFM keeps a shorter copy when it recognizes a complete film, map, game type or Reclaimer file.
- For a picture, WHFM checks the entire temporary file against the library picture and its previously recorded checksum. If the checksum is missing or the bytes differ, the temporary file stays in place.

WHFM reports files it cannot verify. Previews never clean up files. If two libraries share a destination folder, finish all transfers before refreshing either library.

## If macOS blocks start.command

The WHFM browser preview uses a shell script. It has no Apple Developer ID signature or notarization. After an internet download, macOS may stop **start.command** before Terminal opens, even if the script has execute permission.

If Apple says it cannot verify the file, choose **Done** to close the alert and keep the file. **Move to Trash** removes the launcher. Check that the ZIP came from the [WHFM release page](https://github.com/WUSLOMAT/WHFM/releases) and compare its SHA-256 with the value for that release. A matching checksum confirms the download matches the published ZIP. Apple’s verification is a separate check.

Read [Apple’s explanation of macOS alerts](https://support.apple.com/en-us/102445) before deciding whether to continue. Only proceed if you trust the source and have verified the download. If macOS reports malware or a damaged file, stop. Keep the system’s security protections enabled.

If you decide to open the verified copy of **start.command**, follow [Apple’s instructions](https://support.apple.com/guide/mac-help/open-a-mac-app-from-an-unknown-developer-mh40616/mac) for this file only.

1. From the Apple menu, open **System Settings**. Select **Privacy & Security** and scroll down to **Security**.
2. Find the notice for **start.command**. Choose **Open Anyway**. If the first button says **Open**, select it to reach **Open Anyway**. This option is available for about an hour after the blocked attempt. If it has expired, double-click the same verified file again, close the alert with **Done** and return to **Privacy & Security**.
3. Make sure the confirmation names **start.command**. Follow the onscreen prompts. macOS may ask you to confirm or enter your login password.

When Terminal opens, continue with the [setup prompt](#first-start-from-the-shared-zip). If you are unsure about the file or the warning, cancel.

## First start from the shared ZIP

Extract the entire WHFM ZIP into a writable local folder. Keep the files together. The Mac preview uses the same program files as the Windows app and runs in your browser. The included Windows runtime works only on Windows.

1. Install [Python for macOS](https://www.python.org/downloads/macos/) 3.12 or newer if you do not already have it. WHFM does not install Python.
2. Double-click **start.command** in the extracted folder. If macOS stops the launch, see [the warning above](#if-macos-blocks-startcommand). When the script starts, Terminal shows the setup prompt or the address of the running service.
3. Review the setup prompt. Type `y` or `yes` and press Return to create a private `.venv` in the WHFM folder and install the Pillow version from `requirements.txt`. The first installation normally needs an internet connection. Press Return alone to cancel without installing anything.

Once Python and Pillow with ImageCms and WebP are ready, WHFM starts. Further launches reuse the environment without a setup download. If Pillow installation failed, check the connection and open **start.command** again. WHFM asks again before installing. For a broken environment, extract a fresh copy of the ZIP into a new folder. Keep your test library separate.

### Manual setup

You can also prepare the environment yourself. In Terminal, open the extracted folder and use a Python 3.12 or newer installation.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

## Start and stop

Open **start.command** again to restart. WHFM asks the default browser to open `http://127.0.0.1:5180`. Keep Terminal open. If the browser stays closed, copy the address printed by WHFM. For another free port, run `./start.command --port 5181`. A second start with the same port and settings reuses the service.

Save your edits and wait for uploads, copies and downloads to finish. Closing the tab leaves the service running. Press **Control+C** in the original Terminal window to stop the service. WHFM finishes file operations already in progress. Closing the Terminal window also lets those operations finish. To stop at once, press **Control+C** again.

## Update

With **Settings → Updates → Check for program updates** on, the sidebar offers a new version. **Download and install update** opens a macOS dialog that names the version, its size, the source and the new folder. WHFM downloads the update ZIP only after you confirm in the macOS dialog. If macOS cannot show the confirmation dialog, WHFM tells you to use the release link for a manual update.

After you confirm, WHFM asks GitHub for the release again and downloads its ZIP from `github.com/WUSLOMAT/WHFM`. The size and SHA-256 must match the values GitHub lists for that release. WHFM extracts the ZIP into a new folder next to the current one, such as `WHFM-0.35.1`. Your current folder keeps running and stays complete. An existing folder with that name is used only if its program files match the release exactly.

The new copy gets its own `.venv`. If WHFM cannot reuse a verified copy of the required Pillow version, it asks before downloading Pillow from PyPI. WHFM checks the new launcher with `--help` before switching.

Choose **Restart now** to switch. WHFM finishes running file operations, checks the program files in the new folder once more and then starts it in the same Terminal window with the same port, settings and library. If the update check fails before the service stops, WHFM stays open and reports the reason. If a file operation fails during shutdown or the final file check fails, the current version starts again and shows the reason. If the new version stops while opening, Terminal shows the reason.

After a successful switch, the older **start.command** tries to open the newer copy next to it. If that copy is missing or fails the startup check, Terminal reports the folder and the reason and opens an earlier working copy. To open a specific copy directly, run `./start.command --this-version` in its folder.

WHFM neither adds nor removes the quarantine mark that macOS uses for downloaded files. macOS may show another security prompt. The SHA-256 comparison verifies the ZIP against GitHub’s release metadata. It does not mean Apple has verified the software.

## Test folders

The starter prints its test home, `~/Library/Application Support/WHFM Mac Test`. It sets `HOME` to that folder and `LOCALAPPDATA` to its `AppData/Local` subfolder for the launched process. WHFM uses the following folders inside the test home.

- `AppData/Local/WHFM` for settings and the default `Library`
- `AppData/LocalLow/MCC` for MCC
- `Documents/My Games/Project Reclaimer` for Project Reclaimer

These defaults persist between runs. Check **Settings → MCC & library** before using any files. Explicitly selected paths and existing settings can point outside the test home. `--state-dir` alone changes the settings location and does not isolate game folders. Relative paths start at the calling directory. Keep the library outside the source tree.

For a fresh test with its own profile, sources and temporary files, run this from the prepared WHFM folder with a free port. It leaves the browser closed and prints the temporary folder to inspect after shutdown.

```sh
(
    sandbox=$(mktemp -d /tmp/whfm-mac.XXXXXXXX) || exit 1
    echo "$sandbox"
    HOME="$sandbox" TMPDIR="$sandbox" ./start.command --port 5181 --no-browser
)
```

## Automated check for developers

Run this from a complete source checkout with the prepared environment. The shared program ZIP omits the `tests` folder.

```sh
.venv/bin/python -B -m unittest discover -s tests -p test_macos_start.py -v
```

The tests use temporary folders, a local HTTP service and substitutes for pip downloads and the browser. They check setup consent, retries, reuse and the URL WHFM asks to open. They do not exercise Finder, browser rendering or a real game installation.
