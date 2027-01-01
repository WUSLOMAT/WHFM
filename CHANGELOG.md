# Changes

0.35.1 makes updates more reliable. On macOS, **Restart now** also stops for unsaved text in a WHFM tab that could not reach WHFM while it loaded. If the new version does not answer, the page says so after 90 seconds and keeps trying. The older **start.command** tells you in Terminal why it cannot open the newer copy, and the page names an unusable Python environment with its folder and the reason. Closing the Terminal window ends WHFM as cleanly as **Control+C**. On Windows, the update dialog tells you to open the new copy if you chose **Later** before and it is already in its folder. An interrupted download is explained in plain words.

An older permission to check for updates can no longer undo a newer refusal from another window. Opening **Settings → Updates** never closes settings you have not saved. After a failed check, the time shown is labeled as the last successful check.

0.35.0 installs updates from the page when you started WHFM with **start.command** on macOS. Choose **Download and install update**, confirm in the macOS dialog and restart when it suits you. WHFM checks the download against the SHA-256 on GitHub, prepares a new folder next to the current one and tests that it starts before it switches. Terminal window, address, settings and library stay the same, and the previous folder is kept. The first **Control+C** in Terminal now lets running file operations finish, and the second one stops at once. On macOS, install 0.35.0 manually once to get the update button for future versions.

**Settings → Updates** has a **Check now** button for program and pack updates and shows when the last successful check took place. WHFM also checks when you open that tab and the last attempt is more than ten minutes old. An available update appears right below the logo and next to its status in the settings. A failed check no longer hides an update that was already found. In the Windows app, a slow connection has as much time as it needs for the download. **Import / Export** waits until the page has loaded.

0.34.0 imports map variants (`.mvar`) and game types (`.bin`) directly. Drop one or more files on the WHFM window or choose them under **Import / Export**. Check the game, title and base map before confirming. You can open a variant you already have from the preview. WHFM lists files it cannot read and lets you import the others. The original files stay in place. To play a variant, open it in your library and choose **Install to**. Import a WHFM ZIP separately.

0.33.1 shows large pictures as soon as you import them. An open page used to keep the small ones until you reloaded it. When you export at full size, the preview lists entries you received with only a small picture. A folder picture now counts toward the estimated ZIP size. It comes into an empty folder together with the folder color, and a data ZIP brings it back if its file is missing. Labels from the online gallery no longer replace those in the ZIP. Game types and maps that come with MCC show the description from the game instead of a name like `$H1_GVAR_SLAYER_DESC`. If WHFM cannot confirm an archived original, the message mentions a second file name as a possible reason. The Windows ZIP includes the first-steps pages in seven languages. Spanish, Italian and Polish now use the same words for game types and films everywhere.

0.33.0 puts full-size screenshots into data ZIPs and packs. Earlier versions exported pictures at up to 480 pixels on the longer side. WHFM copies the large file from your library unchanged, up to 2560 pixels, next to the small preview. Labels on game types travel along as well. **A ZIP with full-size pictures or game type labels needs WHFM 0.33.0 or later.** Choose **Picture size → Small** for an earlier ZIP format. This leaves out game type labels. Check the minimum version in the preview. The export window estimates the ZIP size with the pictures. To upgrade small pictures you received earlier, import the map or pack again from a new ZIP. Your own pictures stay as they are, and a large file that is missing or damaged comes back from the ZIP. The gallery opens maps and game types with a ZIP of up to 8 MB and shows full-size pictures where the ZIP has them.

Corrections in 0.33.0: **Delete list from MCC** groups the preview by game, counts every file and marks maps that also belong to another list. The label filter counts only the selected game. The gallery now uses the same creator information as the library, and it closes the large view when the catalog changes. If you import one map first and the full pack later, the new maps join the same folder and label. A rejected label change keeps what you typed. WHFM removes an interrupted copy only if it has the current form of its own file names, and for a picture only if it matches a stored checksum. WHFM does not install an original that is damaged or that has a second file name on the disk.

0.32.0 opens gallery maps and game types with their pictures and details. Opening one with a ZIP of up to 2 MB downloads that ZIP. A variant you already have opens as your own entry. **×** clears the search, game and all other filters at once. **Delete from MCC** takes a whole list out of one profile after a preview of every map. A library on a FAT or exFAT drive can archive and import again. This was checked with simulated file IDs, not with a real drive. WHFM removes a leftover copy only after verifying that all its bytes match the start of an archived original. For pictures, the entire file must match. Anything else stays and is named. Pack ZIPs carry the name of the pack. Pictures for a gallery can be prepared from detail level 4. A picture filter no longer shows cards twice, and the label filter counts only what the view shows.

0.31.20 checks repaired originals and MCC availability during deletion. The prompt puts the warning about last copies first and names the game. A successful retry clears the previous warning for that operation. Details show verified residual files and use the selected source for size and Show file. Export previews refresh the original status. A delayed archive status preserves selection until the follow-up scan.

0.31.19 protects originals returned during a library deletion. The prompt identifies verified copies left by a blocked cleanup. MCC archiving respects the selected source. A blocked first cleanup keeps the card selected. Export reports the current status of a repaired original.

0.31.18 includes pending archive copies when protecting another game's last original and checking a deletion confirmation. A restored file requires a new confirmation. The Not archived filter includes originals still awaiting backup. The export can pick up a repaired file at its previous path.

0.31.17 protects the original without trailing data during MCC cleanup and list switches. Finish a batch installation before archiving the new original. Retry a blocked cleanup from the library even after the MCC source is gone. Exports prefer the unpadded file and can find it if an older path was retired during export.

0.31.16 offers to archive an original MCC map or game type without trailing data when only a padded or downloaded copy is available in the library. WHFM verifies the new copy before attempting to remove standard archive files that differ only by extra zero bytes. MCC files and archived download records stay intact.

0.31.15 lets creators prepare separate gallery pictures for their own packs and gallery folders. Publishing the picture is a separate step. A missing folder picture falls back to the usual mosaic.

0.31.14 uses the first screenshot of the newest version with a picture for the group tile. In Edit versions, choose any screenshot in the group or switch back to Automatic. This choice stays in your library. Folder tiles now reflect the active filters, including the combination of creator and base map.

0.31.13 lets you edit shared labels directly from the assignment dialog. MCC maps and game types can share labels. List operations affect maps only. You can hide Project Reclaimer in Design. Gallery downloads identify existing entries before import.

0.31.12 opens the online gallery with available categories and featured collections. You can opt in to loading it when you enter a gallery section. WHFM reuses successful catalogs for up to five minutes. The refresh arrow checks immediately.

0.31.11 uses the library card layout in the gallery. Select a title to read the full details before downloading. The filters preserve keyboard focus and the size and version wrap at larger text sizes. With pack checks enabled, refreshing the gallery also refreshes the comparison for received packs.

0.31.9 can download a verified program ZIP from the Windows desktop window, install it alongside the current version and restart on request. The GitHub link remains available for manual downloads.

0.31.8 connects the optional gallery to the WHFM repository. You can preview a whole pack or an individual map before importing it. The Mac guide explains the warning that can appear after a download.

0.31.7 adds optional GitHub release notifications and a macOS browser preview to the Windows ZIP.

- You can choose whether to check for newer WHFM releases. Download updates from the release page and extract them into a new folder.
- Windows x64 includes its own runtime. The Mac preview uses `start.command` and needs Python 3.12 or newer. Use synthetic data only. See [macOS setup](docs/macos.md).

0.31.6 checks whether an independent copy remains before withdrawing a film from MCC.

- If the archive original disappears during installation, WHFM keeps the unconfirmed copy and reports its path and the current folder count. A film transfer refreshes the source inventory before it finishes.
- Exports skip disputed images, including folder covers. Check the omitted pictures before sharing the ZIP.
- A delayed lookup status cannot redirect a cancellation to a previous search. An older tab cannot override a newer privacy block with an outdated permission.
- List reports identify missing profile copies, locked paths and installation records that still need correction. The desktop close report includes retained backup and recovery paths.

0.31.5 checks the source again before rolling back an archive copy.

- If a film disappears from MCC during archiving, WHFM uses the date it recorded when reading the source. It reports retained copies that still need checking.
- An online lookup with a missing start response can still be cancelled. Enabling the privacy switch also invalidates older starts from other tabs.
- The desktop lists separate errors for screenshots with the same name. Unsaved version names are grouped by library. An expired download link no longer leaves a close warning.
- Import previews refresh the available originals, even when there is no repair to apply.
- WHFM keeps disputed image paths after interrupted imports and skips them when rebuilding or deleting images. It reports failed list restorations and checks remaining maps until the switch finishes.

0.31.4 protects a cancelled creator search and checks list changes more closely.

- ZIP imports verify temporary files before publishing and cleaning up. Recovery keeps unlisted originals and retries independent repairs after an interruption.
- Cancel a lookup from the gallery or settings while WHFM prepares it. The service checks for cancellation again when sending each request. If saving and reading a privacy choice both fail, the switch stays unconfirmed.
- Retrying a screenshot clears only the matching error. The desktop keeps track of downloads waiting for a response and identifies unsaved notes by library and entry.
- Archive verification saves progress after each original. WHFM checks film capacity again immediately after publication and reports the count after rollback.
- List changes check maps that stay, outgoing files and the final folder contents. The report names paths that still need checking.

0.31.3 checks unsaved work and the identity of archived files.

- Online lookup cancellation takes priority over display changes. Save failures are listed together. Retrying a failed setting successfully clears its warning.
- The window recognizes new group names and labels, pending copies and requested downloads. If the service goes away, use **Unsaved text** to copy your drafts.
- The first scan checks older archive hashes again. On Windows, WHFM also checks file change time to catch in-place edits with a restored modification date.

0.31.2 checks for unfinished work before the desktop window closes.

- WHFM waits for queued images, ratings and immediate settings such as the privacy switch. It warns about unsaved versions and other edits.
- If the service stops unexpectedly, the page stays available so you can copy text. A launcher closing during startup waits for its child process to exit.
- The Windows starter and start.cmd resolve relative settings paths from the application folder. Use an absolute path for a separate library.
- On upgrade, WHFM verifies each MCC and Reclaimer film in full once to distinguish replaced recordings. It keeps temporary copies it cannot identify and lists their paths after ten minutes.
- Active transfers can continue after a short pause. A failed copy during shutdown is reported. Both startup paths check the port and service version before opening a library.
- The macOS browser preview includes a test launcher and checks for late file collisions. See docs/macos.md before using it.

0.31.1 follows the Windows app theme for the title bar on supported systems. High contrast takes precedence. The theme inside WHFM stays independent.

0.31.0 adds a Windows desktop window for WHFM.

- Open WHFM.exe in the extracted ZIP. The window uses WebView2 when available. The original browser interface remains available through start.cmd.
- Both modes use the same settings, library and local service. A second launch brings the desktop window forward.

0.30.6 protects shared game types when a deletion fails and is retried.

- Recovery recognizes registered files even if their Windows names differ in case. A failed deletion and a new attempt must leave the other game's original intact when you reopen the library.
- Export skips a picture that differs from its stored checksum. A locked image backup is reported separately so cleanup can continue.
- An older upload check cannot replace a newer ticket. After a lost download response WHFM can release the unused link even after retrying a pack.

0.30.5 checks shared originals and image backups before removing files.

- Shared game types are checked by catalog path and checksum, including older filenames and changes in capitalization. WHFM distinguishes interrupted deletions from ordinary repairs when it starts again.
- Rebuilding large views leaves occupied migration targets alone. Before removing a backup, WHFM checks all three display sizes against the original migration record. Backups without that record stay while the screenshot exists.
- A ZIP can restore damaged or missing thumbnails under new filenames. WHFM keeps the previous file and remembers previews exported from a remaining image size.
- Import checks the contents of a reused film again before committing. A cancelled upload or a malformed ZIP leaves the previous gallery preview available. Discarding an unused data ZIP link frees its download slot.

0.30.4 protects existing files when converting older screenshots.

- Image migration skips a screenshot if a backup or display file is already in place. WHFM lists the occupied path.
- New packs and regular data ZIPs keep separate selections, including entries hidden by a filter. After a lost download link, request a fresh data ZIP preview.
- When another game needs a shared original, WHFM checks all repair destinations before deletion and reports retained backups even if the operation fails.
- A matching film at the alternative location can be reused. WHFM reports the path of a retained original.
- WHFM recognizes more portrait and older screenshots when a ZIP restores missing previews. A delayed gallery reply leaves the current catalog in place.

0.30.3 checks archived originals before deletion.

- WHFM keeps and reports changed originals, files it cannot verify and repair backups.
- Switching between a pack and a data ZIP preserves both selections. Delayed replies stay with the export that requested them.
- Importing missing information about earlier names requires confirmation. WHFM can recognize an earlier thumbnail from its stored checksum.

0.30.2 protects files during repair and keeps pack and data exports separate.

- If another readable game file is in the way, WHFM names its location. Move it to a safe place and try again. Changed files of uncertain type are backed up before repair.
- When you switch from editing a pack to a regular data ZIP, clearing one visible choice leaves hidden entries alone.
- The details choose a picture size for the display. The large view uses the largest available picture. The update controls report when WHFM cannot confirm a change.

0.30.1 keeps your pack edits and selection consistent.

- You can keep an original alongside its replacement. A separate import leaves your pack draft in place.
- The pack list and confirmations show a short identifier. Check the source before accepting an update. A saved edition can be exported again after a download failure.
- **Clear selection** also clears hidden entries. The image filter keeps folders accessible, and missing high-resolution previews fall back to available thumbnails.
- Gallery downloads reuse one temporary ZIP. Turning off update checks clears the corresponding offers.

0.30.0 adds local packs and a filter for missing images.

- Save a selection as a named pack, revise it and share the complete ZIP. Review the changes before accepting an update. Earlier files stay in your library.
- In **Library**, use **Without images** to find entries that need a screenshot.
- Builds with a configured GitHub source offer separate program and pack update checks and an online gallery. Each connection is optional.

0.29.9 makes exporting simpler and reports more reliably.

- The export has one download now, **Download data package**. The combined download of WHFM and your data is gone. Anyone who needs WHFM gets the Windows ZIP. You can still import data packages from earlier versions.
- **Preview** is now called **Next (preview)**. The button only appears when there is something new to check: before the first preview, after you change the selection or an option, and when a download has expired.
- **Select visible** above the list of files turns all files that match your search on or off. The others keep their selection.
- A message that follows a long report scrolls into view.
- **Creator names:** the online lookup only asks for creators of the library that is open now. If WHFM could not read all folders, it does not start. If you switch libraries during a lookup, nothing of it ends up in the new one.
- After deleting, archiving or switching lists WHFM shows the result at once, even if it cannot read the folders afterwards. Files that are gone leave the view and the counts.
- A folder that WHFM cannot list shows a question mark instead of 0. WHFM does not install anything there.
- If archiving fails for some files, only those stay selected.
- Before you dissolve a version group or remove a version, WHFM checks what is stored. The question always names the current state.
- **Delete from library** also finds a repaired file that is not in the catalog yet and gives it to the entry that still needs it. Making large views again leaves pictures of an unfinished import alone.
- Text you typed for a deleted entry is removed from the page, including windows that are already closed.

0.29.8 protects a file that another entry still needs, and saves exactly what you clicked.

- **Delete from library** first checks whether an entry of another game needs the same file. If that entry has no intact original of its own, it gets a checked copy. If WHFM cannot make one, it deletes nothing and names the path.
- WHFM recognizes an interrupted import as incomplete even if part of its record or all of it is missing. It keeps the files until it is clear what they belong to. You can still delete entries that have nothing to do with it.
- The report after deleting names only files that are still there. Folders that WHFM could not check are listed separately. The report stays complete when another message follows.
- Files deleted from MCC no longer reappear when WHFM cannot read the folders afterwards. **Refreshed** appears only when it has read them.
- **Use as list** saves what you clicked, also during a refresh.
- If you save a note again after a lost connection, WHFM saves what was there when you clicked. What you type after that stays a draft.
- If the connection breaks while you create a version group, the next group you create for other maps stays a group of its own. After several lost answers the last name you entered counts.
- A version change that you take back before WHFM has answered stays a draft, also after a reload. What you typed for a deleted version is removed from the tab.
- Deleting several base maps says how many were moved and names the others. A film that fails in a batch names its destination.
- A canceled question about several places does not come back. If moving to a folder or archiving fails, your selection stays.
- If one rating cannot be saved, the one you gave after it is still saved.

0.29.7 protects repair copies while you delete, and questions say what they mean.

- **Delete from library** deletes nothing if WHFM cannot check a pending repair, for example because another program holds its file. The message names the path. Restart WHFM and try again.
- If something was deleted but WHFM cannot read the library right after it, you still see what is gone and which files stayed.
- Questions about deleting name the map and its game. If filters hide some of the selected entries, the question lists them.
- If you change the game, the selection or the destination while WHFM is still checking, the question about the old one no longer appears. What you confirm while something else is running waits its turn.
- A late answer no longer removes a newer draft of your note.
- Unsaved changes in **Edit versions** survive a reload in the same tab.
- If the connection breaks while you create a version group, WHFM recognizes the new group and does not mistake an older one for it. After a change of your own you can remove a version or dissolve the group at once.
- A rating reaches only the entry you gave it to, not a film you archived again meanwhile.
- After a restart of WHFM an open page no longer falls back to old values.
- An error stays visible when another message follows. Copying a film back names the destination for every error.
- Installing a list names an archived file that WHFM cannot read.

0.29.6 protects open questions, repair copies and what you type.

- An open question is never replaced by another one. A late question about deleting or a full folder appears only if you are still where you clicked.
- After an interruption WHFM also keeps complete Reach maps that it could take for a film before.
- **Delete from library** also removes the repair copies that clearly belong to the entry. WHFM names every file that stays.
- If another program holds the library while you switch lists or delete from MCC, the result says what happened to each file.
- A single file that Windows does not let WHFM read no longer stops the whole library.
- **Show file** checks the original first and opens one that can be read, otherwise the file in the game folder.
- If the connection breaks while saving, your own note or version is no longer reported as a conflict. What you typed stays, also after a reload.
- A picture that finishes late no longer sets back a rating, the detail level or light and dark.
- Copying films back names the right destination, also for two in a row.
- The question about a full folder names the game. The export preview says when an original is larger than 16 MiB.

0.29.5 keeps pictures, questions and results with the right map.

- Drop a picture inside the open details to add it. The dark area around them takes none.
- The question before **Delete from MCC** names the map. It no longer appears after you have closed the details or opened others.
- Add pictures while you save a note or a version: the page never goes back to an older text.
- **Escape** closes only the window in front.
- **Edit versions:** turning **Based on** around gives the same order whichever way you click, and taking it back restores the old one. If the connection breaks while saving, WHFM first checks what was stored.
- After an interruption WHFM keeps and uses complete repair copies of any size.
- The first start after the update reads every film in MCC and Project Reclaimer once in full. After that only new or changed ones.
- Two batch installations in a row each show their result. If WHFM cannot undo a failed copy, it names the file that is still there.
- **Show file** opens an intact original first.

0.29.4 fixes editing versions and closes gaps in recovery.

- In a version group sorted by hand you can turn **Based on** around again. 0.29.3 refused to save that.
- A window stays open until it has finished saving. If WHFM refuses something, you see why, and what you typed is still there.
- A picture you paste or drop goes only to the details in front. While another window lies over them, WHFM takes none.
- After an interruption WHFM can also repair a map or game type from a copy with a different MCC download block.
- A damaged original counts as damaged until WHFM can read it again. A film restored from a backup can be exported at once.
- WHFM notices when another film with the same size and date takes the place of one in MCC.
- The counts are right after a batch even if nothing was installed.

0.29.3 improves recovery after an interruption.

- WHFM checks for a complete repair copy when you reopen the library. If it cannot read the original yet, it keeps the copy for the next attempt.
- Restored a damaged file outside WHFM? An old deletion prompt now stops before removing it. A screenshot waiting to be added to a deleted film stays off a new entry for the same recording.
- WHFM checks folder limits again just before installing. The counts update when a batch finishes. The list preview shows the current names.
- While a dialog saves, it pauses editing. A change to a version’s origin cannot silently rearrange an order someone else just saved.
- The export preview shows the origin’s version name and lists only ratings and pictures that made it into the package.
- If the browser cannot load its language file on the very first start, WHFM remembers the language for the next reload.

0.29.2 protects edits made in another window.

- WHFM checks what a confirmation showed before deleting, moving a version, switching lists or installing files. If the destination changed or another folder would exceed its limit, check the selection again.
- If two windows edit the same field, copy your text before reloading. The other fields keep their drafts. A film archived again starts with fresh details.
- Archiving and importing use the same recovery journal. Reopening the library cleans up interrupted copies. A repair keeps the local MCC film name.
- The import preview lists missing originals even when another copy is intact. It also names films you’ll be able to copy to MCC. Expand an entry in the export preview to see folder games, list settings and version order.
- You can start a second download while the first link is waiting for the browser. Status updates and page files stay available during library operations.
- A tall timeline leaves room for the cards. Tab starts at the first displayed version.

0.29.1: Three small things about version groups.

- **Cards:** they stand in the order of the timeline now, the oldest on the left. To have the newest first, choose it in **Settings → Cards → Map variants**.
- **Timeline:** point at a version and its card gets a frame. The keyboard shows it, too.
- **Picture:** it fills the left end of the group's header, up to the edge.

0.29.0 shows the versions of a map on a timeline.

- Open a version group and its header shows the timeline, the oldest version on the left and the newest on the right. A second version based on the same one branches off below. Click a version to select its card.
- The cards of a group stand side by side, the newest first. Below each stands which version it is and what it is based on.
- **Edit versions** lists all versions of the group. Drag them or use the arrows to set your own order. **Sort by date** goes back.
- A game without files of a type in your library no longer shows folders there. You can also limit a folder to specific games. Existing contents stay accessible.
- Select **Use as a list** to install a label's maps. Older labels keep this option. New ones start with it off.
- Packages with these new settings or a manual version order require WHFM 0.29.0. The import preview now lists missing originals as well as damaged ones.
- The stars of a rating sit in the middle of their field. In the details, the **Labels** button comes before the labels. Pictures in the details are 300 px high by default. The height you chose stays.

0.28.1 fixes issues with archiving, restoring, deleting and sharing files.

- WHFM checks that the entries and destination folders still match your choices. Film copies check the target limit again before the final move.
- After an import, your export selection and picture setting stay as chosen. The import preview shows the unpacked size and the additional space needed for new files. Closing the preview cancels the check.
- The import preview lists damaged originals that the package can repair. WHFM checks their saved checksums before replacing them.
- Importing a film already archived from Reclaimer can make it available for MCC too. Concurrent archiving reuses the imported copy. WHFM retries cleanup of busy files on reopening.
- Unsaved names and notes survive a reload in the same tab when session storage is available.

0.28.0 brings import and export together.

- Pick maps, game types and films by game or start with your selection in the library. Click the number to search individual files. Check sizes, included names and pictures before downloading.
- Film packages and packages over 512 MiB require WHFM 0.28.0 or later. Import tells you which existing labels will gain entries.
- Search sits next to the game selector when space allows. The sidebar footer takes less space. Choose a picture height from 200 to 350 px in steps of 25. Settings errors appear once, in the form.

0.27.1: Fixes. Close an older WHFM before you start this one.

- **One WHFM per library.** A second one says that the library is open already, instead of getting in the way of the first.
- **Deleting:** WHFM reads each file again before handing it to the Windows recycle bin. Keep other programs from editing those files during cleanup. A window that still shows another library changes nothing.
- **Full disk or a file in use:** no cut maps in MCC, Reclaimer or the library, no half switch to another library folder, no lost settings.
- **Damaged originals** count as missing: archive the variant again and WHFM replaces them. When an entry has several originals, it installs a whole one.
- **Foreign files:** a damaged or odd file of another program no longer keeps WHFM from starting, refreshing or showing the page, and WHFM checks size limits before opening package contents.
- **Two windows:** own names and notes no longer overwrite each other. What you type stays until you save it, also when you close the details.
- **Smaller ones:** the chosen target profile stays in the details, the default profile comes back with its folder, a film that MCC and Reclaimer both had goes back to each of them, deleting a folder asks first, and creators are known right after an import.

0.27.0: **Offline start on Windows x64.** Extract the standalone ZIP and double-click `start.cmd`. Python and Pillow are included. WHFM follows your browser language on first launch and remembers your choice. In the export preview, choose between `WHFM-Daten.zip` for an existing installation and a ZIP with the source launcher and data. Each button shows the download size. Added an illustrated quick start and the MIT license.

0.26.1: **Italian, Polish, Portuguese (Brazil) and Russian.** Maps, weapons and rules have MCC's names in all four; five names of weapon and vehicle sets stay in English in Polish and Russian, because MCC has none. Map names that MCC writes in capitals are written normally, in Spanish and French too.

0.26.0: **Spanish, French and Norwegian.** Maps, weapons and rules have the names of MCC in Spanish and French; MCC has no Norwegian, so they stay in English there. **Settings → Design** chooses the language and which ones stand in the box at the top, in the order you tick them; with fewer than two the box goes. The guide in a package and the messages of its start speak all five. The search finds a map by its name as shown, in English and by its file. An import that brings nothing new offers no button to import.

0.25.0: **Export for sharing and import.** Send WHFM with all archived MCC map variants, selected game types, folders, labels, ratings, versions and small pictures. Preview what you share and check incoming files before importing. Local details are preserved. Drag a version group onto a folder to move the versions currently shown.

0.24.1: **Making large views again runs in the background.** WHFM stays usable meanwhile, it takes less than half the time, and it can be canceled and continued later. Originals that cannot be read are named. Clicks on the display settings, archiving, installing and notes answer sooner, more so with a large library.

0.24.0: **Map versions.** Group archived maps of one game, name versions and record which map each one is based on. The group tile expands to show matching cards and their branches. Maps stay individually selectable and installable. Removing a member or dissolving a group keeps the maps.

0.23.0: **Rules of Halo 3 game types** in the details: rounds, time limit, score to win, lives, respawn and, for Infection, the first zombies at a glance; folded up what differs from MCC's standard and all known rules, with MCC's own words. Differences WHFM cannot name yet are counted. Game types of Escalation Slayer show their name and description.

0.22.0: **Ratings and folder pictures.** Turn on ratings in **Settings → Cards → General** to rate library entries with whole or half stars, filter by a minimum and sort in either direction. Hiding ratings keeps your stars. In **Edit folder**, choose an image file or a screenshot from the folder. The folder keeps its own copy. Filtering by label now shows the folder name on cards.

0.21.0: **Labels and lists.** Archived map variants can carry any number of labels, given in the selection bar or in the details, shown on the cards (**Settings → Cards**) and offered as a filter in the library. Each label is a list: **Install list** adds what a profile lacks and removes nothing; **Switch to this list** also moves the map variants of the list you switch from to the recycle bin, only those that are not in the new list and that the library holds safely. Everything else in the profile stays. Before that WHFM shows by name what goes, comes and stays and how many places are missing; per profile it suggests the list installed last. Cut off Halo 3 films are recognized and stay an unknown format, as for the other games.

0.20.0: The same map variant or game type downloaded several times is **one entry**: what MCC appends to a download no longer counts. Double entries from before are brought together once, at the first start; the database is saved first as `catalog-before-0.20.0.sqlite3`, and originals, screenshots, notes and folders are kept. **Archive N** counts and stores only what the library lacks. Under MCC files a button moves everything shown that is archived to the recycle bin, without a question; each file is checked right before. The former “empty MCC files” are untouched base maps: they show the map's name and can be deleted all at once.

Map variants from the Xbox 360 (saved 2007 to 2012, for example) are read: name, description, map, creator and date, also in entries archived before.

**The other MCC games**: map variants, game types and films of Halo: Reach, Halo 4 and Halo 2: Anniversary, game types and films of Halo 3: ODST and game types of Halo 2 are listed, archived and installed, always into their own game's folder. The game buttons above the search choose one game.

0.19.5: Fixes. A port in use is refused instead of silently shared; only this computer's own address is answered; a library folder that cannot be opened is named at the start instead of ending in an error. Date and creator ID are read from every map variant, also for entries already archived; without an Xbox ID, or when the lookup finds no name, the name written in the file is shown as the creator. Sorting names what it sorts by (name, created, archived, length, map), with a button for the direction. Cards with a picture can be dragged into folders, the click area around the selection box is larger, the installation result names only what happened, and text typed in the details stays until it is saved. A playlist deleted outside WHFM can be installed again.

0.19.4: Project Reclaimer has its own symbol in the sidebar, an R on the library's tile (light and dark), instead of MCC's; playlists have theirs, a circular arrow around a list. Both icons are in `web/icons/`.

0.19.3: **Playlists** from Project Reclaimer are a fourth kind: they can be archived, installed back into Reclaimer's `Playlists` and deleted into the recycle bin. The details list each game of the playlist with where its map and game type are found, or that they were not found. See [Project Reclaimer](docs/guide.md#project-reclaimer).

0.19.2: Phone photos with an appended second image (MPO, for example Ultra HDR) are taken as screenshots; the photo itself is used and a kept original is stored as `.jpg`. Converting a screenshot no longer holds up the rest of WHFM: a large photo is decoded and encoded while the page keeps answering, and nothing half stored stays behind if the entry is deleted meanwhile. The large view changes image, counter and name together once the next image has loaded, keeps the image shown when one cannot be loaded (and says so), and goes to the first and last screenshot with Home and End.

0.19.1: A list under **Settings → Cards → General → Dates and times** chooses how every time is shown: **Local time then** (as before: the local time that was valid on that day), **As in MCC** (for now with today's offset from UTC, which MCC was seen to use for a March map in summer; whether it always does is measured once winter time applies) or **UTC**. Sorting by date keeps the stored UTC value.

0.19.0: **Project Reclaimer** is a third area next to the library and the MCC files, when its folder exists: its map variants, game types and films can be archived, installed back into Reclaimer's folder and deleted into the recycle bin. See [Project Reclaimer](docs/guide.md#project-reclaimer).

0.18.3: The installation result has the inner margin of the other windows. A selection row that wraps keeps space above the cards. **Archive N** counts the selected variants for which archiving would store something (not archived yet, another copy of an archived variant, or an archived original that is missing) and is not shown when there are none. Base mode 12 shows as Gun Game. Beyond the film limit MCC removes a film; which one has not been checked.

0.18.2: The library icon in dark mode now shows a filled tile with a cutout W. The light mode icon stays the same.

0.18.1: A type word hidden under **Settings → Cards** is hidden in the top line of the open details as well; a game type keeps its base mode there.

0.18.0: **Settings → Cards** replaces Display, with **General / Map variants / Game types / Films** tabs. General holds card colors, badges, the detail picture height, dates and times, map names and own-name display. Each type has one preview at gallery size, with clickable fields. Click its type line to show or hide the type label independently for that type, or right-click the line in the gallery at level 5. The game name, base mode and film length remain. Choices save immediately. The settings window is 640 px wide where space permits, keeps the height of its tallest tab or subtab and scrolls on smaller screens.

0.17.0: Each card has three places you can fill per type (map variants, game types, films): the line below the type, bottom left and bottom right. By default they show what cards showed before (map, creator, date). Choose under **Settings → Cards → the type** on a sample card, or right-click a place at detail level 5. Map variants offer map, creator, variant date, last saved, archived, size, map ID and creator ID; game types the base mode instead of the map and no map ID; films map, length, film start, players, creator and size; every place also offers **Empty** and **Default**. A field above the current detail level shows the default instead; a film's length leaves the type line when a place shows it. Search and sorting do not depend on the places.

0.16.0: Selection buttons show how many entries they affect. Deleting 10 or more entries asks a second time, with Cancel focused; for MCC this counts distinct variants after choosing their places, not copies of the same variant. In the library, **Install N to** installs the selection into a chosen profile or Temporary. Films always go to Temporary, also in a mixed selection. Existing copies are skipped. The limits (50 maps, 50 game types, 12 films) are checked for all new copies together per destination and type: a group that does not fit is refused completely while other groups continue. With **Install beyond MCC's limits**, confirm the excess before starting; canceling that question starts nothing. The background job keeps the library and MCC folder it started with and finishes with one report: installed, already present, rejected with reasons.

Cards show the variant's date at the bottom right, with time from detail level 3 according to the display settings. Map and game-type cards no longer repeat the file size; film MB sit beside the type and duration, from level 3. In the details the date fields share a row when there is enough space and wrap on narrow screens. The archive date appears only at level 5 (Debug).

0.15.2: The sidebar shows icons for the library, MCC files, map variants, game types and films (`web/icons/`), drawn in the style's colors; library and MCC files have their own symbol in the light modes.

0.15.1: Rebuilding screenshots preserves the previous versions if writing fails; images already completed stay completed. Pending uploads remain tied to their original library and are refused if the library changed. Quick display changes save in click order. **Clear filters** resets the remembered filters; **In MCC / Not in MCC** includes every profile and Temporary. The default target's label follows language changes without clearing unsaved settings.
