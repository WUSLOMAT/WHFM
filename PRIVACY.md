# WHFM privacy and sharing

WHFM runs a local service on your computer. The desktop window or browser connects to `127.0.0.1`. No WHFM account is needed.

## What stays on the computer

WHFM reads the configured game folders and stores archived originals, pictures, notes, ratings, lists, paths, creator names and identifiers in your local library. It can read names from the local Xbox app cache and MCC reports. Check **Settings → MCC & library** for your folders. On Windows the default settings are under `%LOCALAPPDATA%\WHFM`. The [Mac preview](docs/macos.md) uses a separate test profile. The desktop window and your browser can store separate preferences and drafts.

Keep backups private. Closing the browser tab can leave the local service running. Save your changes and close WHFM before moving the library. Removing the application folder alone leaves the library and settings in place.

## When WHFM contacts other services

- **Program updates** are optional. If enabled under **Settings → Updates**, WHFM requests public release information for `WUSLOMAT/WHFM` from GitHub when you enable the check, at startup, once a day, when you open the Updates tab more than ten minutes after the last attempt, and when you select **Check now**. The displayed time is the last successful check in the current service session. WHFM schedules a retry one hour after a failed attempt. The check sends no library files, account credentials or player IDs. You choose whether to follow the release link. If you confirm a direct update in the Windows app or in the macOS dialog, WHFM rechecks GitHub’s release metadata and retrieves the program ZIP from GitHub’s download service. Windows may run its own download checks. On macOS, if WHFM cannot reuse a verified copy of the required Pillow version, it asks before downloading Pillow from PyPI.
- **Creator names** are a separate choice. Starting an online lookup sends creator Xbox IDs to [PlayerDB](https://playerdb.co/), one at a time. Answers are saved in the library. Use **Cancel lookup** to stop further requests or **Settings → Creators → Never look up online** to disable them. A request already sent cannot be recalled.
- **Online gallery** connects to the separate `whfm-gallery` release in `WUSLOMAT/WHFM` when you choose **Load from GitHub**, use the gallery refresh arrow or enable **Load automatically when opened**. WHFM requests the catalog, optional layout, image and label information, and preview images. It can reuse the catalog for up to five minutes. Leaving the gallery open does not start a recurring check.
- **Opening a gallery card** for an individual map or game type requests its ZIP from GitHub if the ZIP is 8 MB (8,388,608 bytes) or smaller. The ZIP can include full-size screenshots. WHFM compares the content with your library locally. For packs, films and larger files, only **Download and preview** requests the ZIP. WHFM reuses verified ZIPs for details and import previews in the same gallery session. WHFM holds up to 32 MiB of these ZIPs in memory during the session. It drops the oldest files when space runs out and clears the cache when the session changes. GitHub and its download service receive requests for these files. Opening a card does not import it. Turning off automatic loading clears the gallery session. Pack and program update checks keep their separate settings.
- **Pack updates** are optional and separate from program updates. If enabled, WHFM fetches the gallery catalog on the same schedule. **Check now** for packs requests the catalog independently of the program check. It compares versions on your computer. It does not send GitHub a list of the packs in your library. New pack versions require your confirmation.
- **Installation** of Python dependencies for a source checkout or the Mac preview can contact the configured Python package index. The Windows application ZIP includes its own runtime.

External services receive network information such as your IP address. See [GitHub’s privacy statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement) for GitHub’s handling of requests.

## Before sharing a ZIP or reporting a problem

Check the export preview, including names and pictures. With **Include pictures** selected, **Full size** is the default. Open screenshots in your library to check for names, chat messages and other details that can be hard to see on a small card. WHFM shares WebP copies. Original photos and their location metadata stay on your device. Clear **Include pictures** to leave pictures out.

Game files can contain creator names and Xbox IDs. Films can include other players’ identifiers, a Windows username and a computer name. A data ZIP is a local file until you share it. Share only material you are comfortable distributing.

Use made-up examples for public reports. Remove usernames, full paths and player identifiers from screenshots and error messages. Keep your library, settings, game files and private download links out of reports.
