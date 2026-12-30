# WHFM privacy and sharing

WHFM runs a local service on your computer. The desktop window or browser connects to `127.0.0.1`. No WHFM account is needed.

## What stays on the computer

WHFM reads the configured game folders and stores archived originals, pictures, notes, ratings, lists, paths, creator names and identifiers in your local library. It can read names from the local Xbox app cache and MCC reports. Check **Settings → MCC & library** for your folders. On Windows the default settings are under `%LOCALAPPDATA%\WHFM`. The [Mac preview](docs/macos.md) uses a separate test profile. The desktop window and your browser can store separate preferences and drafts.

Keep backups private. Closing the browser tab can leave the local service running. Save your changes and close WHFM before moving the library. Removing the application folder alone leaves the library and settings in place.

## When WHFM contacts other services

- **Program updates** are optional. If enabled under **Settings → Updates**, WHFM requests public release information for `WUSLOMAT/WHFM` from GitHub on startup and periodically while running. The check sends no library files, account credentials or player IDs. You choose whether to follow the release link.
- **Creator names** are a separate choice. Starting an online lookup sends creator Xbox IDs to [PlayerDB](https://playerdb.co/), one at a time. Answers are saved in the library. Use **Cancel lookup** to stop further requests or **Settings → Creators → Never look up online** to disable them. A request already sent cannot be recalled.
- **Pack updates and the online gallery** have no source configured in this build.
- **Installation** of Python dependencies for a source checkout or the Mac preview can contact the configured Python package index. The Windows application ZIP includes its own runtime.

External services receive network information such as your IP address. See [GitHub’s privacy statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement) for GitHub’s handling of requests.

## Before sharing a ZIP or reporting a problem

Check the export preview, including names and pictures. Game files can contain creator names and Xbox IDs. Films can include other players’ identifiers, a Windows username and a computer name. A data ZIP is a local file until you share it. Share only material you are comfortable distributing.

Use made-up examples for public reports. Remove usernames, full paths and player identifiers from screenshots and error messages. Keep your library, settings, game files and private download links out of reports.
