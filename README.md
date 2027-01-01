# Wuslo's Halo File Manager (WHFM)

**0.33.0 · Windows x64 · macOS browser preview** · [What's new](CHANGELOG.md)

[Download WHFM](https://github.com/WUSLOMAT/WHFM/releases/latest) · Choose the versioned **WHFM ZIP** under Assets. Extract the whole ZIP into a new folder. On Windows, open **WHFM.exe**.

**Mac preview** · Requires Python 3.12 or later. macOS may block the unsigned **start.command** after download. If Apple cannot verify it, choose **Done** and read the [Mac guide](docs/macos.md#if-macos-blocks-startcommand) before continuing.

Save a favorite Forge map before it disappears from the temporary files in Halo: The Master Chief Collection. Organize variants into folders, compare versions, and put the ones you want back in your MCC profile. You can also keep game types, films and screenshots in the same local library.

WHFM is an independent fan project. It is not affiliated with or endorsed by Microsoft or Halo Studios.

Created by **Wuslomat (Wuslo)** · [Privacy and sharing](PRIVACY.md) · [Credits and game references](THIRD_PARTY.md)

![Example library with made-up maps, version groups and ratings](docs/library.png)

## Start on Windows

**Upgrading from 0.31.8 or earlier?** Download this version manually once. Starting with 0.31.9, the desktop window can offer direct installation of future updates if it started its own service. Windows may show **Unknown publisher** because WHFM.exe is unsigned. Verify the source and check the ZIP against the SHA-256 on the release page. Cancel if you are unsure.

1. If you received the app in a ZIP, extract the entire folder first.
2. Double-click **WHFM.exe** to open the desktop window. If Windows shows a warning, check who supplied the program before running it.
3. WHFM.exe requires .NET Framework 4.8 and uses the Microsoft Edge WebView2 Runtime when available. Without it, your default browser opens. To use the original browser interface directly, double-click **start.cmd** and leave the console open. The ZIP includes Python and Pillow. No account or internet connection is needed.

On first launch, WHFM chooses the first supported language in your browser’s list. If none match, it opens in English. To change it, go to **Settings → Design → Language**. Choose from English, Spanish, French, German, Italian, Norwegian Bokmål, Polish, Brazilian Portuguese and Russian.

## Store and restore a map

1. In **MCC files**, open a map and click **Archive variant**. WHFM copies the file into your library and leaves the original in place.
2. In **Library**, open the copy. Give it a name, add a note or paste a screenshot with **Ctrl+V**. Turn on stars under **Settings → Cards → General → Show ratings**.
3. To put the map back in MCC, choose your profile and click **Install to**. If the file list is out of date, open **Settings → My files** in MCC.

**Check before deleting.** The command to delete archived entries from MCC applies to the whole filtered result and runs immediately. It can move several copies of one entry to the Windows Recycle Bin. Deleting an entry from the library removes the archive copy, its notes and pictures.

## Share a library

Open **Import / Export → Export**. WHFM starts with all archived MCC map variants across games, even when filters hide them. Check a box for all maps, game types or films in one game. The checkboxes in the header apply to every game. Click a number to search within that group. **Select visible** toggles the matching files and leaves the other groups alone. To export a folder, open it in **Library**, clear any filters you do not need, choose **Select visible** and click **Export**. Check **Folders** to include the folder assignments. Folders, labels, versions and pictures are optional. Ratings start off.

With **Include pictures** selected, choose **Picture size** for a data ZIP or a pack.

- **Full size** (default) shares the large WebP copy in your library. For example, a 1920 × 1080 library copy keeps its resolution in the ZIP. Original photos stay on your device.
- **Small** limits pictures to 480 pixels on the longer side. Choose it for a smaller ZIP. With **Small**, WHFM leaves game type labels out of the ZIP.

WHFM hides **Picture size** when you clear **Include pictures** or the selection has no pictures. Game type labels can still require WHFM 0.33.0. Clear **Labels** as well if the recipient uses an earlier version and the preview shows this requirement.

![Export preview with synthetic data](docs/sharing.png)

Click **Next (preview)** and check the files before sending. Creator names and Xbox IDs can be embedded in game files. Films include players’ names and Xbox IDs. Some also contain the Windows username and computer name of the recording PC. WHFM shows the detected values before download. Pictures and folder names can also identify people. WHFM omits personal display names, manual creator fields, notes, original photos, local settings, playlists and files that only Project Reclaimer can use. Films found only in Reclaimer are excluded. It removes download trailers from exported copies only after verifying that the result is the same variant.

Click **Download data package** to save **WHFM-Daten.zip**. Share that ZIP. Recipients can download the application separately. Changing your selection or options brings back **Next (preview)**.

**Using an earlier version?** Update to WHFM 0.33.0 or later to open a ZIP with full-size screenshots or game type labels. Alternatively, ask the sender to export it again with **Picture size → Small** and check the minimum version in the preview.

Packages with a manual version order, game restrictions on folders or labels without the list option require WHFM 0.29.0 or later. To share with older versions, clear the corresponding options under **Export**. Films and packages over 512 MiB require at least WHFM 0.28.0. The estimated ZIP size includes pictures. The preview shows the actual download size. Allow enough space for a temporary copy of the package during export and import.

To receive files, leave **WHFM-Daten.zip** zipped. Open **Import / Export → Import**, select it, review the entries and confirm. Existing local details take priority. Importing the same package again reuses known variants and pictures. Nothing is installed in MCC until you choose to install it.

## Make a pack

Open **Packs → Create pack**, give it a name and choose the maps, game types and films to include. You can also select entries in your library, click **Export** and tick **Save as a pack**. Check the preview and save the ZIP. Packs with full-size screenshots or game type labels require WHFM 0.33.0 or later. With **Small**, the first edition requires WHFM 0.30.0 and editions with named history require WHFM 0.30.1 or later.

Use **Edit and export** for the next version. Choose the updated variant beside the previous one under **Choose updated variants**. Recipients can import the latest ZIP directly. They can review which entries changed and keep earlier files. **Remove from list** removes the pack’s history while keeping library files.

To find missing pictures, choose **Without images** in the library. Add a screenshot in the details to give a tile a preview.

## Where your files go

**Before switching versions**, back up the entire library, including hidden work folders. If WHFM reports unverified images, keep using 0.31.6 or later for that library. Earlier versions may miss protection records or incomplete import journals. Rebuilding images or deleting entries in an older version can remove the disputed files.

WHFM runs a local service at `http://127.0.0.1:5179`. Closing the desktop window waits for queued screenshots, pending quick settings and ratings. WHFM warns before discarding unsaved edits and waits for the local service it started to exit. If the service disconnects, use **Unsaved text** to copy open drafts. If the service was already running, close its original console or press **Ctrl+C** there to stop it. Both launch modes use the same library. Browser storage such as unsaved drafts is separate, so save your edits before switching. Settings and the default library are under `%LOCALAPPDATA%\WHFM`. Check **Settings → MCC & library** for your actual folders. To back up the library, stop WHFM and copy the entire library folder, including its database, files and pictures.

Online creator lookup is optional. It sends creators' Xbox IDs to PlayerDB when requested. To disable it, select **Settings → Creators → Never look up online**.

## macOS browser preview

The same ZIP contains **start.command** for isolated tests on a Mac. Install Python 3.12 or later first. The launcher offers to set up Pillow in a private environment. See the [macOS preview guide](docs/macos.md). Use artificial MCC and Reclaimer folders and a separate library. The bundled runtime and Recycle Bin actions are Windows-only.

## Run from source

Use Python 3.12 or newer on Windows. Double-click **start.cmd** in the source folder. The first run creates a private environment in `.venv` and downloads the pinned version of Pillow. You can also run the commands yourself.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m whfm
```

For a separate library, pass `--state-dir` and a free `--port` to the launcher. Add `--no-browser` to start the service without opening a browser.

```powershell
.\start.cmd --port 5180 --state-dir "$env:LOCALAPPDATA\WHFM-Example"
```

## Online gallery

Choose **Online gallery → Load from GitHub**. Browse **Map variants → Halo 3 – OG** for individual maps or **Packs** for a complete set. Click a card or open it with the keyboard. Its catalog information appears first.

For an individual map or game type, opening the card downloads its ZIP if the file is 8 MB or smaller. WHFM checks the ZIP and shows the available screenshots and details. Select a screenshot to enlarge it. A match by content opens your existing library entry. A matching name alone is not enough. For a pack, film or larger item, opening the card shows only the catalog information.

Choose **Download and preview** to review an import. WHFM can reuse the verified ZIP from the current gallery session. Confirm the preview to add the item to your library.

**Already have the small pictures?** If the publisher has added larger screenshots, choose **Download and preview** directly on the gallery card and confirm the import again. Changing the picture size alone keeps the same pack version, so you won’t see a pack update notice.

**Load automatically when opened** is off by default. WHFM can reuse the catalog for up to five minutes. Use the refresh arrow to check immediately. You can enable pack update notices separately under **Settings → Updates**. A pack update requires a matching pack ID and a newer version. Downloading individual maps does not subscribe you to updates for the full pack.

## Clear filters

Choose **×** when a filter is active. It clears the current search, selected game and other filters while keeping your selection, folder and sort order. Switching to a game with no matching entries can close a folder or clear a Project Reclaimer selection. Clearing the filters won’t restore either.

## Program updates

WHFM links to newer published releases of [WUSLOMAT/WHFM](https://github.com/WUSLOMAT/WHFM/releases). Drafts and pre-releases are excluded. In the Windows app, choose **Download and install update** when available. Confirm the download and choose **Restart now** or **Later**. WHFM installs into a separate folder. Existing shortcuts still open the previous version. See the [Windows update guide](desktop/README.md#updating-the-portable-windows-app).

The first launch offers a choice. With update checks enabled, WHFM checks the public GitHub releases API on startup and once a day while it is running. It sends a request for the program’s release metadata. For manual installation, open the GitHub release from the notice and extract the ZIP into a new folder. **Settings → Updates** has independent controls for program releases and pack updates when their sources are configured. The [gallery format](docs/guide.md#online-gallery) describes the optional catalog.

## Build the shared ZIP on Windows

To build the desktop launcher, install the .NET SDK and the .NET Framework 4.8 targeting pack on the Windows build machine. Run `py -3.12 build_windows.py` from the source checkout. The build downloads and verifies the pinned Microsoft.Web.WebView2 SDK, compiles the x64 launcher and includes the SDK notices. See [desktop development](desktop/README.md) for the launcher and browser workflows. The script downloads [Python 3.15.3 for Windows x64](https://www.python.org/downloads/release/python-3153/) and the [Pillow 12.3.0 wheel](https://pypi.org/project/pillow/12.3.0/#files), verifies their SHA-256 checksums and collects the component notices. It stores `start.command` with Unix execute permissions and writes the verified ZIP to `WHFM-Fertig` in your home folder. Use `--output` to select a different directory outside the checkout. The resulting ZIP includes no player data.

See the [user and file format guide](docs/guide.md) for supported games, storage, limitations and tests, or [TRANSLATING.md](TRANSLATING.md) to add a language.

## License

The WHFM code is available under the [MIT License](LICENSE). Third-party libraries and game content remain subject to their own terms. The Windows package includes the Python and Pillow license texts and additional notices under `runtime` and `licenses`.
