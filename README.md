# Wuslo's Halo File Manager (WHFM)

**0.34.0 · Windows x64 · [macOS browser preview](#macos-browser-preview)** · [What's new](CHANGELOG.md)

**Quick start** · [Español](docs/start/es.md) · [Français](docs/start/fr.md) · [Italiano](docs/start/it.md) · [Norsk bokmål](docs/start/nb.md) · [Polski](docs/start/pl.md) · [Português (Brasil)](docs/start/pt-BR.md) · [Русский](docs/start/ru.md)

[Download WHFM](https://github.com/WUSLOMAT/WHFM/releases/latest) · Under **Assets**, choose the versioned **WHFM ZIP**. The separate source archives need additional setup.

Save a favorite Forge map before it disappears from the temporary files in Halo: The Master Chief Collection (MCC). Organize variants into folders, compare versions and put the ones you want back in your MCC profile. Keep game types, films and screenshots in the same local library, or [browse the online gallery](#online-gallery) for maps to try.

WHFM is an independent fan project. It is not affiliated with or endorsed by Microsoft or Halo Studios.

Created by **Wuslomat (Wuslo)** · [Privacy and sharing](PRIVACY.md) · [Credits and game references](THIRD_PARTY.md)

![Example library with made-up maps, version groups and ratings](docs/library.png)

## Start on Windows

1. Extract the entire ZIP into a new folder.
2. Double-click **WHFM.exe**. Windows may show **Unknown publisher** because the launcher is unsigned. Continue only if you downloaded the ZIP from this page. To be sure, compare its SHA-256 with the value on the release page.
3. In **Settings → MCC & library**, check that WHFM found your MCC folder and the library you want to use.

The ZIP includes Python and Pillow. WHFM works offline without an account. WHFM.exe requires .NET Framework 4.8 and uses Microsoft Edge WebView2 when available. Otherwise, WHFM opens your default browser. To open the browser interface directly, double-click **start.cmd** and leave the console open.

WHFM starts in the first supported language in your browser’s list, with English as the fallback. Under **Settings → Design → Language**, choose English, Spanish, French, German, Italian, Norwegian Bokmål, Polish, Brazilian Portuguese or Russian.

## Online gallery

Choose **Online gallery → Load from GitHub**. Browse **Map variants → Halo 3 – OG** to try a single map, or open **Packs** for a complete set. You can also download the ZIPs from the [gallery on GitHub](https://github.com/WUSLOMAT/WHFM/releases/tag/whfm-gallery). The current gallery requires WHFM 0.33.0 or later.

1. Select the picture or title on a card. For an individual map or game type with a ZIP of up to 8 MB, WHFM downloads the ZIP to show details and screenshots. Select a screenshot to enlarge it. If the file matches a variant in your library, WHFM opens your own copy.
2. Choose **Download and preview** on the card to see what the import would add. For packs, films and larger items, this is when WHFM downloads the ZIP.
3. Review the changes and confirm. Opening a card alone adds nothing to your library. To play a map, [install it in your profile](#store-and-restore-a-map).

**Load automatically when opened** is off by default. Use the refresh arrow to check for new entries. See the [gallery guide](docs/guide.md#online-gallery) for larger pictures on maps you already have and for pack updates.

## Store and restore a map

1. In **MCC files**, open a map and click **Archive variant**. WHFM copies the file into your library and leaves the original in place.
2. In **Library**, open the copy. Give it a name, add a note or paste a screenshot with **Ctrl+V**. Choose **Save details** to keep your text. Turn on stars under **Settings → Cards → General → Show ratings**.
3. To put the map back in MCC, choose your profile and click **Install to**. If the file list is out of date, open **Settings → My files** in MCC.

**Already have a file?** Choose `.mvar` maps or `.bin` game types under **Import / Export → Import**, or drop them on the WHFM window. Check the [import preview](docs/guide.md#import-map-and-game-type-files) and confirm. The originals stay where they are.

**Check before deleting**

- Deleting archived entries from MCC applies to the whole [filtered result](docs/guide.md#clear-filters) and runs immediately. It can move several copies of one entry to the Windows Recycle Bin.
- **Delete list from MCC** covers all games in the selected profile, even when a filter hides some maps. Check the [list preview](docs/guide.md#remove-a-list-from-a-profile) before confirming.
- Deleting a library entry removes the archive copy, its notes and pictures.

## Share a library

Open **Import / Export → Export**. WHFM starts with all archived MCC map variants across games, even when filters hide them. Select maps, game types or films by game. Click a number to search within a group, then use **Select visible** to toggle just the matching files.

To share a folder, open it in **Library**, clear any unwanted filters, choose **Select visible** and click **Export**. Keep **Folders** checked to include the folder assignments. Labels, versions and pictures are optional. Ratings are off by default. If the selection has pictures, keep **Include pictures** checked and choose **Picture size**.

- **Full size** (default) shares the large WebP copy in your library. A screenshot stored at 1920 × 1080 keeps that resolution.
- **Small** limits pictures to 480 pixels on the longer side and leaves out game type labels. Use this for a smaller download or to share with someone using an earlier version.

ZIPs with full-size pictures or game type labels require WHFM 0.33.0 or later. Check the download size and any version requirement in the preview. The [sharing guide](docs/guide.md#sharing-format) covers earlier versions, folder exports and space requirements. Allow space for a temporary copy of the ZIP.

![Export preview with synthetic data](docs/sharing.png)

**Check what you share.** Click **Next (preview)** and review the files. Game files can contain creator names and Xbox IDs. Films include players’ names and Xbox IDs and may reveal the Windows username and computer name of the recording PC. WHFM shows detected names before download. Check screenshots and folder names for private details, too.

WHFM leaves out custom display names, creator details you entered, notes, original photos, local settings, playlists and files that only Project Reclaimer can use.

Click **Download data package** to save **WHFM-Daten.zip**. Send that ZIP to the recipient, who can download WHFM separately. To receive a package, leave it zipped. Open **Import / Export → Import**, select it, review the entries and confirm. Existing local details take priority. Importing the same ZIP again reuses known variants and pictures. You decide separately which files to install in MCC.

## Make a pack

Open **Packs → Create pack**, give it a name and choose the maps, game types and films to include. You can also select entries in your library, click **Export** and tick **Save as a pack**.

For the next edition, choose **Edit and export** and use **Choose updated variants** to match replacements to earlier files. Recipients can import the latest ZIP directly and keep the earlier files. **Remove from list** removes the pack’s history while keeping the files in your library. See [named packs](docs/guide.md#named-packs) for version history and how WHFM handles existing folders and labels.

## Where your files go

Settings and the default library are under `%LOCALAPPDATA%\WHFM`. Check **Settings → MCC & library** for your actual folders.

**Before changing versions, close WHFM and back up the entire library folder**, including the database, game files, pictures and hidden work folders. An exported ZIP leaves out your notes, local settings and original photos. See [opening and closing WHFM](docs/guide.md#open-whfm-on-windows) for saving drafts and using an older library.

Online creator lookup is optional. When requested, it sends creators’ Xbox IDs to PlayerDB. To disable it, select **Settings → Creators → Never look up online**.

## Program updates

On first launch, choose whether WHFM should check GitHub for updates. If enabled, WHFM checks for new releases at startup and once a day while it stays open. Open **Settings → Updates** to control program and pack checks separately.

If the Windows app offers **Download and install update**, confirm the download, save your work and choose **Restart now** or **Later**. WHFM installs into a separate folder. Existing shortcuts still open the previous version. For manual installation and older versions, see [getting a new version](docs/guide.md#get-a-new-version) and [Windows updates](desktop/README.md#updating-the-portable-windows-app).

## macOS browser preview

Use artificial MCC and Reclaimer folders and a separate library. Install Python 3.12 or later and open **start.command** from the same ZIP. The launcher offers to set up Pillow in a private environment. If macOS cannot verify the unsigned script, choose **Done** and read the [Mac guide](docs/macos.md#if-macos-blocks-startcommand). The bundled runtime and Recycle Bin actions are Windows-only.

## Run from source

On Windows, install Python 3.12 or later and double-click **start.cmd** in the source folder. The first run creates a private environment in `.venv` and downloads the pinned version of Pillow.

See [development and checks](docs/guide.md#development-and-checks) for manual setup, a separate test library and tests. To build the Windows ZIP, follow the [desktop build instructions](desktop/README.md#development) and check the [packaging details](docs/guide.md#build-the-shared-zip-on-windows).

See the [user and file format guide](docs/guide.md) for supported games, storage and limitations, or [TRANSLATING.md](TRANSLATING.md) to add a language.

## License

The WHFM code is available under the [MIT License](LICENSE). Third-party libraries and game content remain subject to their own terms. The Windows package includes the Python and Pillow license texts and additional notices under `runtime` and `licenses`.
