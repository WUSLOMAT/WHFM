# Changes

## English

0.31.16 offers to archive an original MCC map or game type without trailing data when only a padded or downloaded copy is available in the library. WHFM verifies the new copy before removing archive files that differ only by extra zero bytes. MCC files and archived download records stay intact.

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

## Deutsch

0.31.16 bietet das Archivieren einer MCC-Karte oder eines Spieltyps ohne Anhang an, wenn bisher nur eine aufgefüllte oder heruntergeladene Fassung gesichert ist. Nach der Prüfung der neuen Kopie entfernt WHFM Archivkopien, die sich nur durch angehängte Nullbytes unterscheiden. MCC-Dateien und archivierte Fassungen mit Downloadanhang bleiben erhalten.

0.31.15 lässt Ersteller eigene Galeriebilder für ihre Pakete und Galerieordner vorbereiten. Die Veröffentlichung erfolgt separat. Fehlt das Ordnerbild, erscheint das bisherige Mosaik.

0.31.14 zeigt als Gruppenbild den ersten Screenshot der neuesten Version mit Bild. Unter „Versionen bearbeiten“ kannst du jeden Screenshot der Gruppe auswählen oder wieder auf Automatik umstellen. Die Wahl bleibt in deiner Bibliothek. Die Ordnerkacheln berücksichtigen die aktiven Filter, etwa Ersteller und Grundkarte zusammen.

0.31.13 bietet die Labelbearbeitung direkt bei der Zuordnung. MCC-Karten und Spieltypen können ein gemeinsames Label tragen. Listenaktionen betreffen ausschließlich Karten. Unter Design kannst du Project Reclaimer ausblenden. Die Galerie zeigt vor dem Import klar an, ob ein Eintrag bereits vorhanden ist.

0.31.12 zeigt in der Online-Galerie die verfügbaren Kategorien und Empfehlungen. Auf Wunsch lädt WHFM die Galerie beim Öffnen eines Galeriemenüs. Erfolgreich geladene Kataloge bleiben bis zu fünf Minuten im Speicher. Der Aktualisieren-Pfeil prüft sofort.

0.31.11 verwendet in der Galerie das Kartenraster der Bibliothek. Öffne den Titel für vollständige Details vor dem Download. Die Filter behalten den Tastaturfokus. Größe und Version bleiben bei größerer Schrift lesbar. Bei aktiver Paketprüfung aktualisiert das Laden der Galerie auch den Vergleich der empfangenen Pakete.

0.31.9 kann im Windows-Fenster nach Bestätigung das Programm-Update laden, prüfen und neben der bisherigen Version installieren. Du entscheidest, wann WHFM neu startet. Der GitHub-Link bleibt für den manuellen Download verfügbar.

0.31.8 verbindet die optionale Online-Galerie mit dem WHFM-Repository. Vor dem Import kannst du ein ganzes Paket oder eine einzelne Karte prüfen. Die Mac-Anleitung erklärt die Warnung, die nach einem Download erscheinen kann.

0.31.7 bietet auf Wunsch Hinweise auf neue GitHub-Versionen und bringt die Mac-Testfassung im selben ZIP mit.

- Du entscheidest, ob WHFM nach Programm-Updates sucht. Lade neue Versionen auf der Release-Seite herunter und entpacke sie in einen neuen Ordner.
- Unter Windows x64 ist die Laufzeit enthalten. Die Mac-Testfassung startet über `start.command` und benötigt Python ab 3.12. Verwende nur künstliche Daten. Siehe [Mac-Anleitung](docs/macos.md).

0.31.6 prüft vor der Rücknahme einer Filmkopie aus MCC, ob eine unabhängige Kopie erhalten bleibt.

- Verschwindet das Archivoriginal während der Installation, behält WHFM die unbestätigte Kopie und nennt Pfad und Belegung. Vor dem Abschluss einer Filmarchivierung aktualisiert WHFM die Quellen.
- Beim Export lässt WHFM ungeklärte Bilder einschließlich Ordnerbildern aus. Prüfe die Liste der ausgelassenen Bilder, bevor du die ZIP weitergibst.
- Eine verspätete Statusantwort lenkt den Abbruch nicht mehr auf eine alte Suche. Eine veraltete Freigabe aus einem zweiten Fenster kann eine neuere Datenschutzsperre nicht aufheben.
- Listenberichte nennen fehlende Profilkopien, gesperrte Pfade und offene Katalogkorrekturen. Beim Schließen zeigt WHFM die Pfade erhaltener Sicherungen und Zwischenkopien.

0.31.5 prüft vor der Rücknahme einer Archivkopie erneut die Quelle.

- Verschwindet ein Film beim Archivieren aus MCC, verwendet WHFM das beim Lesen erfasste Datum. Es nennt zurückbehaltene Kopien, die noch geprüft werden müssen.
- Die Namenssuche lässt sich auch bei fehlender Startantwort abbrechen. Die Einstellung **Nie online abfragen** verwirft auch frühere Startversuche aus anderen Tabs.
- Das App-Fenster meldet Fehler gleichnamiger Bilder einzeln. Offene Versionsbezeichnungen erscheinen nach Bibliothek getrennt. Abgelaufene Downloadlinks lösen keine dauerhafte Schließwarnung mehr aus.
- Die Importvorschau aktualisiert den Zustand der Originale auch dann, wenn keine Reparatur angeboten wird.
- WHFM merkt sich ungeklärte Bildpfade nach unterbrochenen Importen und überspringt sie beim Neuaufbau und beim Löschen. Beim Listenwechsel prüft es die verbleibenden Karten bis zum Abschluss und nennt fehlgeschlagene Wiederherstellungen.

0.31.4 berücksichtigt den Abbruch einer Namenssuche schon bei der Vorbereitung und prüft Listenwechsel genauer.

- Beim ZIP-Import prüft WHFM temporäre Dateien vor der Übernahme und beim Aufräumen. Nach einer Unterbrechung behält es Originale ohne Katalogeintrag und versucht unabhängige Reparaturen erneut.
- Die Namenssuche lässt sich während der Vorbereitung in der Galerie und den Einstellungen abbrechen. WHFM prüft den Abbruch auch beim Senden. Scheitern Speichern und Nachladen der Datenschutzeinstellung, bleibt der Schalter als unbestätigt gekennzeichnet.
- Ein erfolgreich wiederholter Bild-Upload löscht nur die zugehörige Warnung. Das Fenster warnt auch bei verzögerten Downloads und ordnet offene Notizen ihrer Bibliothek und ihrem Eintrag zu.
- WHFM speichert den Prüffortschritt für jedes Archivoriginal einzeln. Bei Filmen prüft es die Belegung gleich nach dem Kopieren und meldet nach einer Rücknahme den neuen Bestand.
- Beim Listenwechsel prüft WHFM verbleibende und zu entfernende Karten sowie den endgültigen Ordnerinhalt. Der Bericht nennt ungeklärte Dateipfade.

0.31.3 prüft offene Änderungen und die Identität archivierter Dateien.

- Der Abbruch von Onlineabfragen hat Vorrang vor Anzeigeänderungen. Die Schließwarnung nennt mehrere Speicherfehler zusammen. Nach erfolgreicher Wiederholung entfällt der jeweilige Hinweis.
- Das App-Fenster erkennt neue Gruppennamen und Labels, offene Kopien und angeforderte Downloads. Bei Dienstverlust lassen sich Entwürfe über **Offene Texte** kopieren.
- Beim ersten Scan werden ältere Archivprüfsummen erneut ermittelt. Unter Windows berücksichtigt WHFM auch den Zeitpunkt einer Dateiänderung, wenn das ursprüngliche Änderungsdatum wiederhergestellt wurde.

0.31.2 prüft vor dem Schließen des App-Fensters, welche Arbeiten noch offen sind.

- WHFM wartet auf eingereihte Bilder, Bewertungen und direkt wirksame Einstellungen wie die Datenschutzoption. Vor dem Verwerfen von Versionsentwürfen und anderen Änderungen erscheint eine Rückfrage.
- Bei einem unerwarteten Dienstende bleibt die Seite zum Kopieren von Texten zugänglich. Beim Abbruch des Starts wartet das Fenster auf das Ende des gestarteten Prozesses.
- Das App-Fenster und start.cmd beziehen relative Einstellungspfade auf den Programmordner. Verwende für eine eigene Bibliothek möglichst einen absoluten Pfad.
- Nach dem Update prüft WHFM alle Filme in MCC und Project Reclaimer einmal vollständig, um ausgetauschte Aufnahmen zu erkennen. Unklare temporäre Dateien bleiben erhalten und erscheinen nach zehn Minuten mit Pfad in der Meldung.
- Laufende Übertragungen verkraften kurze Pausen. Schlägt eine Kopie beim Beenden fehl, erscheint ein Hinweis. Beide Startwege prüfen Port und Dienstversion vor dem Öffnen der Bibliothek.
- Die macOS-Testfassung bietet einen Browserstarter und schützt beim Kopieren vor zwischenzeitlich belegten Dateinamen. Beachte die Hinweise in docs/macos.md.

0.31.1 passt die Titelleiste auf unterstützten Systemen an den Windows-App-Modus an. Kontrastdesigns haben Vorrang. Die Darstellung in WHFM bleibt unabhängig davon einstellbar.

0.31.0 öffnet WHFM in einem eigenen Windows-Fenster.

- Starte WHFM.exe aus dem entpackten ZIP. Das Fenster verwendet WebView2, sofern verfügbar. Über start.cmd erreichst du weiterhin die gewohnte Browseroberfläche.
- Beide Varianten verwenden dieselben Einstellungen, dieselbe Bibliothek und denselben lokalen Dienst. Ein zweiter Start holt das App-Fenster in den Vordergrund.

0.30.6 schützt gemeinsame Spieltypen beim Wiederholen einer gescheiterten Löschung.

- Bei der Wiederherstellung erkennt WHFM gespeicherte Dateien auch bei abweichender Großschreibung unter Windows. Nach einem gescheiterten und anschließend wiederholten Löschversuch bleibt das Original des anderen Spiels beim erneuten Öffnen erhalten.
- Beim Export überspringt WHFM Bilder mit abweichender Prüfsumme. Die Bildbereinigung meldet gesperrte Sicherungen einzeln und fährt mit den übrigen Dateien fort.
- Eine verspätete Uploadprüfung lässt die neuere Dateiauswahl bestehen. Nach einer verlorenen Downloadantwort kann WHFM auch den zweiten Link eines Pakets wieder freigeben.

0.30.5 prüft gemeinsame Originale und Bildsicherungen vor dem Löschen.

- Bei gemeinsam genutzten Spieltypen berücksichtigt WHFM den gespeicherten Pfad und die Prüfsumme, auch bei älteren Dateinamen oder geänderter Großschreibung. Beim Neustart erkennt es abgebrochene Löschvorgänge.
- Beim Neuerstellen der Großansichten bleiben belegte Migrationsziele erhalten. Vor dem Entfernen einer Sicherung prüft WHFM alle drei Bildgrößen anhand der bei der Umwandlung gespeicherten Daten. Fehlt der Nachweis, bleibt die Sicherung erhalten, solange der Screenshot existiert.
- Ein ZIP kann beschädigte oder fehlende Vorschaubilder unter neuen Dateinamen wiederherstellen. WHFM behält die bisherige Datei und merkt sich auch Vorschauen aus anderen Bildgrößen.
- Beim Import prüft WHFM bereits vorhandene Filme vor dem Speichern erneut. Ein abgebrochener Upload oder ein ungültiges ZIP lässt die Galerievorschau bestehen. Das Verwerfen eines ungenutzten Downloadlinks gibt den Platz für die nächste Daten-ZIP frei.

0.30.4 schützt vorhandene Dateien beim Umwandeln älterer Screenshots.

- Ist der Pfad für eine Sicherung oder Bildgröße belegt, überspringt WHFM den Screenshot und nennt den Pfad.
- Auch neue Pakete und normale Daten-ZIPs behalten ihre eigene Auswahl. Das gilt auch für ausgeblendete Einträge. Geht der Downloadlink verloren, lässt sich eine neue Vorschau für das Daten-ZIP anfordern.
- Braucht ein anderes Spiel ein gemeinsames Original, prüft WHFM alle Reparaturziele vor dem Löschen. Auch bei einem Abbruch nennt es die verbliebenen Sicherungen.
- WHFM kann einen bytegleichen Film am Ausweichziel übernehmen und nennt den Pfad des zurückbehaltenen Originals.
- Beim Wiederherstellen fehlender Vorschaubilder aus einem ZIP erkennt WHFM mehr Hochformatbilder und ältere Screenshots. Eine verspätete Galerieantwort lässt den aktuellen Katalog unverändert.

0.30.3 prüft archivierte Originale vor dem Löschen.

- WHFM bewahrt abweichende und ungeprüfte Originale auf und nennt ihre Pfade sowie verbliebene Sicherungskopien.
- Beim Wechsel zwischen Paket und Daten-ZIP behält jede Auswahl ihren Stand. Verspätete Antworten bleiben dem richtigen Export zugeordnet.
- Das Ergänzen früherer Paketnamen erfordert eine Bestätigung. WHFM kann eine fehlende Vorschau anhand ihrer gespeicherten Prüfsumme wieder zuordnen.

0.30.2 schützt Dateien bei der Reparatur und trennt die Auswahl für Pakete und normale Daten-ZIPs.

- Belegt eine andere lesbare Spieldatei den Archivpfad, nennt WHFM den Ort. Verschiebe sie an einen sicheren Ort und versuche es erneut. Abweichende Dateien unklaren Typs sichert WHFM vor der Reparatur.
- Wenn du im Paketeditor zum normalen Export wechselst und eine sichtbare Datei abwählst, behalten ausgeblendete Dateien ihre bisherige Auswahl.
- Die Detailansicht wählt eine zur Anzeige passende Bildgröße. Die Großansicht zeigt die größte verfügbare Bilddatei. Die Update-Schalter melden unbestätigte Änderungen.

0.30.1 verbessert die Paketbearbeitung und die Auswahl.

- Du kannst eine Variante neben ihrem Nachfolger behalten. Ein zwischenzeitlicher Import erhält deinen Paketentwurf.
- Paketliste und Bestätigung zeigen eine kurze Kennung. Prüfe bei einem Update die Quelle. Nach einem fehlgeschlagenen Download kannst du die gespeicherte Ausgabe erneut exportieren.
- **Auswahl aufheben** entfernt auch ausgeblendete Markierungen. Beim Bilderfilter bleiben Ordner erreichbar. Fehlt die große Vorschau, verwendet die Kachel das vorhandene kleinere Bild.
- Die Galerie verwendet eine temporäre ZIP. Beim Abschalten der Update-Prüfung verschwinden die zugehörigen Angebote.

0.30.0 ergänzt Pakete und einen Filter für fehlende Bilder.

- Speichere eine Auswahl als Paket, überarbeite sie und gib die vollständige ZIP weiter. Prüfe vor dem Import einer neuen Version die Änderungen. Frühere Dateien bleiben in deiner Bibliothek.
- In der **Bibliothek** findest du mit **Ohne Bilder** Einträge, denen eine Vorschau fehlt.
- Fassungen mit eingerichteter GitHub-Quelle bieten getrennte Hinweise für Programm- und Paket-Updates sowie eine Online-Galerie. Du entscheidest, welche Verbindungen du zulässt.

0.29.9 macht das Exportieren einfacher und Meldungen verlässlicher.

- Der Export hat nur noch einen Download, **Datenpaket herunterladen**. Den gemeinsamen Download von WHFM und deinen Daten gibt es nicht mehr. Wer WHFM braucht, bekommt das Windows-ZIP. Datenpakete aus früheren Versionen kannst du weiter importieren.
- **Vorschau** heißt jetzt **Weiter (Vorschau)**. Der Knopf ist nur da, wenn es etwas Neues zu prüfen gibt: vor der ersten Vorschau, nach einer geänderten Auswahl oder Option und wenn ein Download abgelaufen ist.
- **Sichtbare auswählen** über der Dateiliste schaltet alle Dateien an oder aus, die zu deiner Suche passen. Die übrigen behalten ihre Auswahl.
- Folgt auf einen langen Bericht noch eine Meldung, rückt sie ins Blickfeld.
- **Erstellernamen:** Die Online-Abfrage fragt nur nach Erstellern aus der gerade geöffneten Bibliothek. Konnte WHFM nicht alle Ordner lesen, startet sie nicht. Wechselst du währenddessen die Bibliothek, landet nichts davon in der neuen.
- Nach dem Löschen, Archivieren oder Listenwechsel zeigt WHFM das Ergebnis sofort, auch wenn es die Ordner danach nicht lesen kann. Was weg ist, verschwindet aus der Ansicht und den Zählern.
- Kann WHFM einen Ordner nicht auflisten, steht dort ein Fragezeichen statt 0. Installiert wird dorthin nichts.
- Lassen sich einige Dateien nicht archivieren, bleiben nur diese ausgewählt.
- Bevor du eine Versionsgruppe auflöst oder eine Version entfernst, prüft WHFM, was gespeichert ist. Die Frage nennt immer den aktuellen Stand.
- **Aus der Bibliothek löschen** findet auch eine reparierte Datei, die noch nicht im Katalog steht, und gibt sie dem Eintrag, der sie noch braucht. Beim neuen Erzeugen der Großansichten bleiben Bilder eines unfertigen Imports liegen.
- Text, den du für einen gelöschten Eintrag getippt hast, verschwindet von der Seite, auch aus bereits geschlossenen Fenstern.

0.29.8 schützt eine Datei, die ein anderer Eintrag noch braucht, und speichert genau das, was du angeklickt hast.

- **Aus der Bibliothek löschen** prüft zuerst, ob ein Eintrag eines anderen Spiels dieselbe Datei braucht. Hat er kein eigenes heiles Original, bekommt er eine geprüfte Kopie. Kann WHFM keine anlegen, löscht es nichts und nennt den Pfad.
- Einen unterbrochenen Import erkennt WHFM auch dann als unvollständig, wenn sein Protokoll teilweise oder ganz fehlt. Die Dateien bleiben, bis klar ist, wozu sie gehören. Einträge, die damit nichts zu tun haben, kannst du weiter löschen.
- Der Bericht nach dem Löschen nennt nur Dateien, die wirklich noch da sind. Ordner, die WHFM nicht prüfen konnte, stehen getrennt. Der Bericht bleibt vollständig, wenn eine weitere Meldung folgt.
- Aus MCC gelöschte Dateien tauchen nicht wieder auf, wenn WHFM die Ordner danach nicht lesen kann. **Aktualisiert** steht nur da, wenn es sie gelesen hat.
- **Als Liste verwenden** speichert, was du angeklickt hast, auch während einer Aktualisierung.
- Speicherst du eine Notiz nach einem Verbindungsabbruch noch einmal, speichert WHFM, was beim Klick dastand. Was du danach tippst, bleibt Entwurf.
- Bricht die Verbindung ab, während du eine Versionsgruppe anlegst, bleibt die nächste Gruppe für andere Karten eine eigene. Nach mehreren verlorenen Antworten gilt der zuletzt eingegebene Name.
- Eine Versionsänderung, die du vor der Antwort zurücknimmst, bleibt als Entwurf erhalten, auch nach dem Neuladen. Was du für eine gelöschte Version getippt hast, verschwindet aus dem Tab.
- Beim Löschen mehrerer Grundkarten steht da, wie viele verschoben wurden und welche nicht. Schlägt ein Film in einem Stapel fehl, steht das Ziel dabei.
- Eine abgebrochene Frage zu mehreren Orten kommt nicht wieder. Schlägt das Verschieben in einen Ordner oder das Archivieren fehl, bleibt deine Auswahl.
- Lässt sich eine Bewertung nicht speichern, wird die danach gegebene trotzdem gespeichert.

0.29.7 schützt Reparaturkopien beim Löschen, und Fragen sagen, was sie meinen.

- **Aus der Bibliothek löschen** löscht nichts, wenn WHFM eine ausstehende Reparatur nicht prüfen kann, etwa weil ein anderes Programm die Datei festhält. Die Meldung nennt den Pfad. Starte WHFM neu und versuche es noch einmal.
- Wurde etwas gelöscht und WHFM kann die Bibliothek direkt danach nicht lesen, siehst du trotzdem, was weg ist und welche Dateien geblieben sind.
- Fragen zum Löschen nennen die Karte und ihr Spiel. Blenden Filter einen Teil der Auswahl aus, zählt die Frage diese Einträge auf.
- Wechselst du Spiel, Auswahl oder Ziel, während WHFM noch prüft, kommt die Frage zum alten Stand nicht mehr. Was du bestätigst, während etwas anderes läuft, wartet, bis es dran ist.
- Eine späte Antwort entfernt keinen neueren Entwurf deiner Notiz mehr.
- Ungespeicherte Änderungen in **Versionen bearbeiten** überstehen das Neuladen im selben Tab.
- Bricht die Verbindung ab, während du eine Versionsgruppe anlegst, erkennt WHFM die neue Gruppe und verwechselt sie nicht mit einer älteren. Nach einer eigenen Änderung kannst du sofort eine Version entfernen oder die Gruppe auflösen.
- Eine Bewertung erreicht nur den Eintrag, dem du sie gegeben hast, keinen Film, den du inzwischen neu archiviert hast.
- Nach einem Neustart von WHFM fällt eine offene Seite nicht mehr auf alte Werte zurück.
- Ein Fehler bleibt sichtbar, wenn eine weitere Meldung folgt. Beim Zurückkopieren eines Films steht bei jedem Fehler das Ziel da.
- Beim Installieren einer Liste nennt WHFM eine archivierte Datei, die es nicht lesen kann.

0.29.6 schützt offene Fragen, Reparaturkopien und deine Eingaben.

- Eine offene Frage wird nie durch eine andere ersetzt. Eine verspätete Frage zum Löschen oder zu einem vollen Ordner kommt nur, wenn du noch dort bist, wo du geklickt hast.
- Nach einem Abbruch behält WHFM auch vollständige Reach-Karten, die es vorher für einen Film halten konnte.
- **Aus der Bibliothek löschen** entfernt auch die Reparaturkopien, die eindeutig zum Eintrag gehören. Jede Datei, die bleibt, nennt WHFM.
- Hält ein anderes Programm die Bibliothek fest, während du Listen wechselst oder aus MCC löschst, steht im Ergebnis, was mit jeder Datei passiert ist.
- Eine einzelne Datei, die WHFM nicht lesen darf, hält nicht mehr die ganze Bibliothek auf.
- **Datei anzeigen** prüft das Original zuerst und öffnet eins, das sich lesen lässt, sonst die Datei im Spielordner.
- Bricht beim Speichern die Verbindung ab, gilt deine eigene Notiz oder Version nicht mehr als Konflikt. Was du getippt hast, bleibt, auch nach dem Neuladen.
- Ein Bild, das spät fertig wird, setzt Bewertung, Detailstufe und Hell/Dunkel nicht mehr zurück.
- Beim Zurückkopieren von Filmen steht das richtige Ziel da, auch bei zweien kurz hintereinander.
- Die Frage bei einem vollen Ordner nennt das Spiel. Die Exportvorschau sagt, wenn ein Original größer als 16 MiB ist.

0.29.5 ordnet Bilder, Fragen und Ergebnisse der richtigen Karte zu.

- Ein Bild legst du innerhalb der geöffneten Details ab. Der dunkle Bereich daneben nimmt keins an.
- Die Frage vor **Aus MCC löschen** nennt die Karte. Hast du die Details inzwischen geschlossen oder andere geöffnet, kommt sie nicht mehr.
- Du kannst Bilder hinzufügen, während du eine Notiz oder eine Version speicherst. Die Seite springt nicht auf einen älteren Text zurück.
- **Escape** schließt nur das Fenster ganz vorn.
- **Versionen bearbeiten:** Drehst du **Basiert auf** um, kommt bei jeder Klickfolge dieselbe Reihenfolge heraus, und Zurücknehmen stellt die alte wieder her. Bricht beim Speichern die Verbindung ab, prüft WHFM zuerst, was gespeichert ist.
- Nach einem Abbruch behält und nutzt WHFM vollständige Reparaturkopien jeder Größe.
- Beim ersten Start nach dem Update liest WHFM jeden Film in MCC und Project Reclaimer einmal ganz. Danach nur noch neue und geänderte.
- Zwei Sammelinstallationen kurz hintereinander zeigen beide ihr Ergebnis. Kann WHFM eine fehlgeschlagene Kopie nicht zurücknehmen, nennt es die Datei, die noch da ist.
- **Datei anzeigen** öffnet zuerst ein heiles Original.

0.29.4 behebt einen Fehler beim Bearbeiten von Versionen und schließt Lücken bei der Wiederherstellung.

- In einer von Hand sortierten Versionsgruppe kannst du **Basiert auf** wieder umdrehen. 0.29.3 hat das Speichern abgelehnt.
- Ein Fenster bleibt offen, bis es fertig gespeichert hat. Lehnt WHFM etwas ab, siehst du den Grund, und das Getippte ist noch da.
- Ein eingefügtes oder abgelegtes Bild landet nur in den Details, die ganz vorn sind. Liegt ein anderes Fenster darüber, nimmt WHFM keins an.
- Nach einem Abbruch repariert WHFM eine Karte oder einen Spieltyp auch aus einer Kopie mit anderem Download-Block von MCC.
- Ein beschädigtes Original gilt so lange als beschädigt, bis WHFM es wieder lesen kann. Ein aus einem Backup wiederhergestellter Film lässt sich sofort exportieren.
- WHFM bemerkt, wenn in MCC ein anderer Film mit gleicher Größe und gleichem Datum an die Stelle des alten tritt.
- Nach einer Sammelinstallation stimmen die Zähler auch dann, wenn nichts installiert wurde.

0.29.3 verbessert die Wiederherstellung nach einem Abbruch.

- Beim Öffnen der Bibliothek sucht WHFM nach vollständigen Reparaturkopien. Ist das Original gerade nicht lesbar, bleibt die Kopie für den nächsten Versuch erhalten.
- Hast du eine beschädigte Datei außerhalb von WHFM wiederhergestellt, stoppt eine alte Löschfrage vor dem Entfernen. Noch ausstehende Screenshots eines gelöschten Films landen auch nach erneutem Archivieren nicht beim neuen Eintrag.
- WHFM prüft den Platz im Zielordner direkt vor der Installation. Nach einer Sammelinstallation stimmen die Zähler sofort. Die Listenvorschau zeigt die aktuellen Namen.
- Während ein Dialog speichert, sind seine Eingabefelder kurz gesperrt. Ändert jemand die Versionsreihenfolge, kann die Wahl eines Vorgängers diese Änderung nicht mehr unbemerkt verschieben.
- Die Exportvorschau zeigt die Versionsbezeichnung des Vorgängers. Bei Sternen und Bildern nennt sie nur, was tatsächlich mitgeht.
- Kann der Browser beim allerersten Start die Sprachdatei nicht laden, merkt sich WHFM die Sprache trotzdem für das nächste Laden.

0.29.2 schützt Änderungen aus einem zweiten Fenster.

- Vor dem Löschen, dem Verschieben einer Version, einem Listenwechsel und der Installation prüft WHFM die Angaben aus der Frage. Hat sich das Ziel geändert oder würde ein weiterer Ordner seine Grenze überschreiten, prüfe die Auswahl erneut.
- Hast du dasselbe Feld in zwei Fenstern geändert, kopiere deinen Text vor dem Neuladen. In den anderen Feldern bleiben deine Entwürfe erhalten. Archivierst du einen gelöschten Film erneut, startet er ohne alte Entwürfe.
- Archivieren und Importieren verwenden jetzt dasselbe Journal. Beim erneuten Öffnen der Bibliothek räumt WHFM abgebrochene Kopien auf. Eine Reparatur behält den lokalen MCC-Dateinamen des Films bei.
- Die Importvorschau zeigt auch fehlende Originale neben einer intakten Kopie und nennt Filme, die du anschließend nach MCC kopieren kannst. Klappe in der Exportvorschau einen Eintrag auf, um die Spiele des Ordners, die Listeneinstellungen und die Versionsreihenfolge zu sehen.
- Du kannst einen zweiten Download starten, während der Browser den ersten Link noch öffnet. Statusmeldungen und die Dateien der Oberfläche bleiben während der Arbeit an der Bibliothek erreichbar.
- Ein hoher Zeitstrahl lässt Platz für die Karten. Die Tastatursteuerung beginnt bei der ersten angezeigten Version.

0.29.1: Drei Kleinigkeiten bei Versionsgruppen.

- **Karten:** Sie stehen jetzt wie im Zeitstrahl, links die älteste. Willst du die neueste zuerst, stell es unter **Einstellungen → Kacheln → Kartenvarianten** um.
- **Zeitstrahl:** Zeig mit der Maus auf eine Version, dann bekommt ihre Karte einen Rahmen. Mit der Tastatur geht es auch.
- **Bild:** Es füllt das linke Ende der Leiste bis an den Rand.

0.29.0 zeigt die Versionen einer Karte auf einem Zeitstrahl.

- Klapp eine Versionsgruppe auf, dann steht der Zeitstrahl oben in der Leiste, links die älteste Version, rechts die neueste. Eine zweite Version mit demselben Ursprung zweigt nach unten ab. Ein Klick auf eine Version wählt ihre Karte aus.
- Die Karten einer Gruppe stehen nebeneinander, die neueste zuerst. Darunter steht, welche Version es ist und worauf sie basiert.
- **Versionen bearbeiten** zeigt alle Versionen der Gruppe in einer Liste. Zieh sie oder nimm die Pfeile, um sie selbst zu ordnen. **Nach Datum sortieren** stellt die alte Reihenfolge wieder her.
- Liegt von einem Spiel nichts in der Bibliothek, siehst du dort auch keine Ordner mehr. Du kannst einen Ordner auf bestimmte Spiele beschränken. Was schon darin liegt, bleibt erreichbar.
- Mit **Als Liste verwenden** kannst du die Karten eines Labels installieren. Alte Labels behalten das Häkchen. Neue Labels starten ohne.
- Pakete mit Spielauswahl am Ordner, Labels ohne Listenfunktion oder eigener Versionsreihenfolge brauchen WHFM 0.29.0. Die Importvorschau zeigt nun auch fehlende Originale an, die sie wiederherstellen kann.
- Die Sterne der Bewertung sitzen mittig im Feld. Im Detail steht der Knopf **Labels** vor den Labels. Bilder im Detail sind ab Werk 300 Pixel hoch, deine eigene Einstellung bleibt.

0.28.1 korrigiert Fehler beim Archivieren, Zurückkopieren, Löschen und Weitergeben.

- WHFM prüft, ob die Einträge und Zielordner noch zur Auswahl passen. Beim Zurückkopieren eines Films prüft es die Platzgrenze noch einmal unmittelbar vor dem Ablegen der Datei.
- Nach dem Import bleiben die Auswahl und die Bildoption beim Export erhalten. Die Importvorschau zeigt die entpackte Größe und den Platzbedarf der neuen Dateien. Schließen bricht die Prüfung ab.
- Die Importvorschau zeigt, welche beschädigten Originale das Paket reparieren kann. WHFM prüft vor dem Ersetzen die gespeicherten Prüfsummen.
- Der Import kann einen aus Reclaimer archivierten Film auch für MCC verfügbar machen. Eine gleichzeitige Archivierung nutzt die importierte Kopie. Belegte temporäre Dateien räumt WHFM beim erneuten Öffnen der Bibliothek auf, sobald sie frei sind.
- Wenn der Browser die Sitzung speichern kann, bleiben ungespeicherte Namen und Notizen beim Neuladen im selben Tab erhalten.

0.28.0 fasst Import und Export in einem Fenster zusammen.

- Wähle Karten, Spieltypen und Filme je Spiel aus oder übernimm deine Auswahl aus der Bibliothek. Ein Klick auf die Zahl öffnet die Suche nach einzelnen Dateien. Die Vorschau zeigt Größe, Namen und Bilder.
- Pakete mit Filmen oder über 512 MiB brauchen WHFM 0.28.0 oder neuer. Beim Import siehst du, welche vorhandenen Labels neue Einträge bekommen.
- Die Suche steht bei ausreichend Platz neben der Spielauswahl. Der Fuß der Seitenleiste braucht weniger Platz. Die Bildhöhe im Detail reicht von 200 bis 350 Pixeln in 25er-Schritten. Fehler beim Speichern der Einstellungen erscheinen einmal im Formular.

0.27.1: Fehlerbehebungen. Schließ ein älteres WHFM, bevor du dieses startest.

- **Nur ein WHFM je Bibliothek.** Ein zweites sagt, dass die Bibliothek schon geöffnet ist, statt dem ersten dazwischenzukommen.
- **Löschen:** WHFM liest jede Datei erneut, bevor Windows sie in den Papierkorb verschiebt. Vermeide währenddessen Änderungen durch andere Programme. Ein Fenster, das noch eine andere Bibliothek zeigt, ändert nichts.
- **Volle Platte oder Datei in Benutzung:** keine halben Karten in MCC, Reclaimer oder der Bibliothek, kein halber Wechsel des Bibliotheksordners, keine verlorenen Einstellungen.
- **Beschädigte Originale** zählen als fehlend: Archiviere die Variante neu, dann ersetzt WHFM sie. Hat ein Eintrag mehrere Originale, wird ein heiles installiert.
- **Fremde Dateien:** Eine kaputte oder ungewöhnliche Datei eines anderen Programms verhindert weder den Start noch das Aktualisieren noch die Seite, und WHFM prüft die Größen vor dem Öffnen der Paketdaten.
- **Zwei Fenster:** Eigene Namen und Notizen überschreiben sich nicht mehr gegenseitig. Getipptes bleibt bis zum Speichern erhalten, auch wenn du die Details schließt.
- **Kleineres:** Das gewählte Zielprofil bleibt in den Details stehen, das Standardprofil kommt mit seinem Ordner zurück, ein Film, der in MCC und Reclaimer lag, geht an beide Orte zurück, vor dem Löschen eines Ordners fragt WHFM nach, und Ersteller sind direkt nach einem Import bekannt.

0.27.0: **Offline starten unter Windows x64.** Entpacke das eigenständige ZIP und doppelklicke auf `start.cmd`. Python und Pillow sind enthalten. Beim ersten Start übernimmt WHFM nach Möglichkeit die Sprache deines Browsers und merkt sich danach deine Auswahl. In der Exportvorschau kannst du `WHFM-Daten.zip` für ein vorhandenes WHFM oder ein ZIP mit Quelltext, Startskript und Daten wählen. Beide Knöpfe zeigen die Dateigröße. Neu sind außerdem ein bebilderter Schnellstart und die MIT-Lizenz.

0.26.1: **Italienisch, Polnisch, Portugiesisch (Brasilien) und Russisch.** Karten, Waffen und Spielregeln heißen in allen vieren wie in MCC; fünf Namen von Waffen- und Fahrzeugsets bleiben auf Polnisch und Russisch englisch, weil MCC dafür keine hat. Kartennamen, die MCC in Großbuchstaben schreibt, sind normal geschrieben, auch auf Spanisch und Französisch.

0.26.0: **Spanisch, Französisch und Norwegisch.** Karten, Waffen und Spielregeln heißen auf Spanisch und Französisch wie in MCC; Norwegisch gibt es dort nicht, sie bleiben dann englisch. Unter **Einstellungen → Design** wählst du die Sprache und welche im Kasten oben stehen, in der Reihenfolge, in der du sie anhakst; bei weniger als zwei verschwindet der Kasten. Die Kurzanleitung im Paket und die Meldungen beim Start gibt es in allen fünf. Die Suche findet eine Karte unter dem gezeigten Namen, auf Englisch und unter dem Dateinamen. Ein Import, der nichts Neues bringt, zeigt keinen Knopf zum Importieren mehr.

0.25.0: **Zum Weitergeben exportieren und importieren.** Verschicke WHFM mit allen archivierten MCC-Kartenvarianten, ausgewählten Spieltypen, Ordnern, Labels, Sternen, Versionen und kleinen Bildern. Prüfe die Vorschau vor dem Weitergeben und vor dem Import. Lokale Angaben bleiben erhalten. Ziehe eine Versionsgruppe auf einen Ordner, um die gerade gezeigten Versionen zu verschieben.

0.24.1: **Großansichten neu erzeugen läuft im Hintergrund.** WHFM bleibt dabei benutzbar, es dauert weniger als halb so lange und lässt sich abbrechen und später fortsetzen. Nicht lesbare Originale werden genannt. Anzeige-Einstellungen, Archivieren, Installieren und Notizen antworten schneller, bei einer großen Bibliothek umso mehr.

0.24.0: **Kartenversionen.** Archivierte Karten eines Spiels lassen sich gruppieren und frei benennen. Für jede Version kannst du festhalten, auf welcher sie basiert. Aufgeklappt zeigt die Gruppenkachel die passenden Karten und ihre Abzweigungen. Jede Karte bleibt einzeln auswählbar und installierbar. Beim Herausnehmen oder Auflösen bleiben die Karten erhalten.

0.23.0: **Spielregeln der Halo-3-Spieltypen** im Detail: Runden, Zeitlimit, Punkte zum Sieg, Leben, Respawn und bei Infektion die Startzombies auf einen Blick; zugeklappt, was vom MCC-Standard abweicht, und alle bekannten Regeln, in MCCs Worten. Abweichungen, die WHFM noch nicht benennen kann, werden gezählt. Spieltypen von Eskalations-Showdown zeigen Name und Beschreibung.

0.22.0: **Bewertungen und Ordnerbilder.** Unter **Einstellungen → Kacheln → Allgemein** lassen sich Bewertungen einschalten. Vergib ganze oder halbe Sterne, filtere nach der Mindestbewertung und sortiere in beide Richtungen. Beim Ausblenden bleiben deine Sterne erhalten. In **Ordner bearbeiten** kannst du ein Bild hochladen oder einen Screenshot aus dem Ordner auswählen. Der Ordner behält eine eigene Kopie. Auch beim Filtern nach Label zeigen die Kacheln jetzt den Ordnernamen.

0.21.0: **Labels und Listen.** Archivierte Kartenvarianten können beliebig viele Labels tragen, vergeben in der Auswahlleiste oder im Detail, gezeigt auf den Kacheln (**Einstellungen → Kacheln**) und als Filter in der Bibliothek. Jedes Label ist eine Liste: **Liste installieren** ergänzt, was im Profil fehlt, und entfernt nichts; **Zu dieser Liste wechseln** legt außerdem die Kartenvarianten der bisherigen Liste in den Papierkorb, nur solche, die nicht in der neuen stehen und die die Bibliothek sicher hat. Alles andere im Profil bleibt. Vorher zeigt WHFM mit Namen, was geht, kommt und bleibt und wie viele Plätze fehlen; je Profil schlägt es die zuletzt installierte Liste vor. Abgeschnittene Halo-3-Filme werden erkannt und bleiben ein unbekanntes Format, wie bei den anderen Spielen.

0.20.0: Dieselbe Kartenvariante oder derselbe Spieltyp, mehrmals heruntergeladen, ist **ein Eintrag**: Was MCC an einen Download anhängt, zählt nicht mehr. Schon vorhandene Doppelte werden einmal beim ersten Start zusammengefasst; vorher wird die Datenbank als `catalog-before-0.20.0.sqlite3` gesichert, Originale, Screenshots, Notizen und Ordner bleiben erhalten. **N archivieren** zählt und speichert nur, was der Bibliothek fehlt. Unter MCC-Dateien legt ein Knopf alles Gezeigte, das archiviert ist, ohne Rückfrage in den Papierkorb; jede Datei wird direkt vorher geprüft. Die bisherigen „leeren MCC-Dateien“ sind unveränderte Grundkarten: Sie zeigen den Kartennamen und lassen sich alle auf einmal löschen.

Kartenvarianten von der Xbox 360 (gespeichert etwa 2007 bis 2012) werden gelesen: Name, Beschreibung, Karte, Ersteller und Datum, auch bei schon archivierten Einträgen.

**Die anderen MCC-Spiele**: Kartenvarianten, Spieltypen und Filme von Halo: Reach, Halo 4 und Halo 2: Anniversary, Spieltypen und Filme von Halo 3: ODST und Spieltypen von Halo 2 werden gezeigt, archiviert und installiert, immer in den Ordner des eigenen Spiels. Die Knöpfe über der Suche wählen ein Spiel.

0.19.5: Fehlerbehebungen. Ein belegter Port wird abgelehnt statt still geteilt, nur die eigene Adresse dieses Rechners wird beantwortet, und ein Bibliotheksordner, der sich nicht öffnen lässt, wird beim Start genannt. Datum und Ersteller-ID werden bei jeder Kartenvariante gelesen, auch bei schon archivierten Einträgen; ohne Xbox-ID oder wenn die Suche keinen Namen findet, steht der Name aus der Datei als Ersteller da. Die Sortierung nennt, wonach sortiert wird (Name, Erstellt, Archiviert, Länge, Karte), daneben ein Knopf für die Richtung. Kacheln mit Bild lassen sich in Ordner ziehen, die Klickfläche um das Auswahlkästchen ist größer, das Installationsergebnis nennt nur, was passiert ist, und Text im Detail bleibt stehen, bis er gespeichert ist. Eine außerhalb von WHFM gelöschte Playlist lässt sich wieder installieren.

0.19.4 gibt Project Reclaimer in der Seitenleiste ein eigenes Symbol statt des MCC-Symbols, ein R auf der Kachel der Bibliothek (hell und dunkel), und Playlists ihres, einen Kreispfeil um eine Liste. Beide Symbole liegen in `web/icons/`.

0.19.3 führt **Playlists** aus Project Reclaimer als vierte Art: Sie lassen sich archivieren, zurück in Reclaimers `Playlists` installieren und in den Papierkorb löschen. Das Detail nennt zu jedem Spiel der Playlist, wo Karte und Spieltyp zu finden sind oder dass sie nicht gefunden wurden. Einzelheiten unter [Project Reclaimer](docs/guide.md#project-reclaimer).

0.19.2 nimmt Handyfotos mit angehängtem Zweitbild (MPO, zum Beispiel Ultra HDR) als Screenshots an; verwendet wird das Foto selbst, ein behaltenes Original liegt als `.jpg`. Das Umwandeln eines Screenshots hält WHFM nicht mehr an: Ein großes Foto wird umgewandelt, während die Seite weiter antwortet, und wird der Eintrag währenddessen gelöscht, bleibt nichts halb liegen. Die Großansicht wechselt Bild, Zähler und Namen gemeinsam, sobald das nächste Bild geladen ist, behält bei einem Ladefehler das gezeigte Bild (mit Hinweis) und springt mit Pos1 und Ende zum ersten und letzten Screenshot.

0.19.1: Eine Liste unter **Einstellungen → Kacheln → Allgemein → Datum und Uhrzeit** legt fest, wie jede Zeit erscheint: **Ortszeit damals** (wie bisher: die an jenem Tag gültige Ortszeit), **Wie MCC** (vorläufig mit dem heutigen Versatz zu UTC, wie MCC es bei einer Märzkarte im Sommer zeigte; ob immer, wird gemessen, sobald die Winterzeit gilt) oder **UTC**. Sortiert wird weiter nach dem gespeicherten UTC-Wert.

0.19.0 zeigt **Project Reclaimer** als dritten Bereich neben Bibliothek und MCC-Dateien, wenn sein Ordner existiert. Seine Kartenvarianten, Spieltypen und Filme lassen sich archivieren, zurück in Reclaimers Ordner installieren und in den Papierkorb löschen. Einzelheiten unter [Project Reclaimer](docs/guide.md#project-reclaimer).

0.18.3 gibt dem Installationsergebnis den Innenrand der anderen Fenster. Eine umbrechende Auswahlzeile lässt Platz über den Kacheln. **N archivieren** zählt die ausgewählten Varianten, bei denen Archivieren etwas ablegt (noch nicht archiviert, eine weitere Kopie einer archivierten Variante oder ein fehlendes archiviertes Original), und fehlt, wenn es keine gibt. Grundmodus 12 heißt Gun Game. Über der Filmgrenze entfernt MCC einen Film; welchen, ist nicht geprüft.

0.18.2 zeigt im Dunkelmodus als Bibliothekszeichen eine gefüllte Kachel mit ausgeschnittenem W. Im Hellmodus bleibt das bisherige Symbol.

0.18.1 blendet ein unter **Einstellungen → Kacheln** ausgeblendetes Typwort auch in der Oberzeile des geöffneten Details aus; Spieltypen behalten dort ihren Grundmodus.

0.18.0 ersetzt „Anzeige“ durch **Einstellungen → Kacheln**, mit **Allgemein / Kartenvarianten / Spieltypen / Filme**. Allgemein enthält Kachelfarben, Badges, Bildhöhe im Detail, Datum/Uhrzeit, Kartennamen und die Anzeige eigener Namen. Je Art gibt es eine Vorschau in Galeriegröße mit anklickbaren Feldern. Ein Klick auf die Typzeile schaltet die Typbezeichnung für diese Art an oder aus, auf Stufe 5 geht das auch per Rechtsklick in der Galerie. Spielname, Grundmodus und Filmlänge bleiben erhalten. Änderungen speichern sofort. Das Fenster ist bei genügend Platz 640 px breit, behält die Höhe seines höchsten Reiters bzw. Unterreiters und lässt sich auf kleineren Bildschirmen scrollen.

0.17.0: Jede Kachel hat drei Plätze, die du je Art (Kartenvarianten, Spieltypen, Filme) belegen kannst: die Zeile unter der Art, unten links und unten rechts. Vorgabe ist die bisherige Kachel (Karte, Ersteller, Datum). Gewählt wird unter **Einstellungen → Kacheln → die Art** an einer Beispielkachel oder auf Stufe 5 per Rechtsklick auf einen Platz. Jeder Platz bietet auch **Leer** und **Standard**. Ein Feld über der aktuellen Stufe zeigt stattdessen die Vorgabe; liegt die Filmlänge auf einem Platz, entfällt sie aus der Typzeile.

0.16.0 zeigt auf den Auswahlknöpfen die Anzahl der Einträge. Ab 10 zu löschenden Einträgen folgt eine zweite Nachfrage mit Fokus auf Abbrechen; bei MCC zählen unterschiedliche Varianten nach der Ortsauswahl, keine mehrfachen Kopien. **N installieren in** installiert die Bibliotheksauswahl ins gewählte Profil oder nach Temporär; Filme gehen immer nach Temporär. Vorhandene Kopien werden übersprungen. Die Grenzen 50/50/12 werden für alle neuen Kopien gemeinsam je Zielordner und Typ geprüft. Passt eine Gruppe nicht, wird sie vollständig abgelehnt; andere Gruppen laufen weiter. Mit der Extra-Option muss die Überschreitung vorab bestätigt werden, Abbrechen startet nichts. Der Hintergrundauftrag bleibt an seine ursprüngliche Bibliothek und den MCC-Ordner gebunden und meldet am Ende: installiert, schon vorhanden, abgelehnt mit Grund.

Unten rechts auf den Kacheln steht das Variantendatum, die Uhrzeit nach Anzeige-Einstellungen ab Stufe 3. Bei Karten und Spieltypen entfällt dort die Dateigröße; Film-MB stehen ab Stufe 3 rechts neben Typ und Laufzeit. Im Detail bilden die Datumsangaben bei genügend Platz eine Zeile, auf schmalen Ansichten brechen sie um. Das Archivdatum erscheint nur auf Stufe 5 (Debug).

0.15.2 zeigt in der Seitenleiste Symbole für Bibliothek, MCC-Dateien, Kartenvarianten, Spieltypen und Filme (`web/icons/`) in den Farben des Stils; Bibliothek und MCC-Dateien haben in den hellen Modi ein eigenes Symbol.

0.15.1 erhält beim fehlgeschlagenen Neuerstellen eines Screenshots dessen bisherige Bilder; bereits fertige Bilder bleiben fertig. Wartende Uploads gehören weiter zur ursprünglichen Bibliothek und werden nach einem Wechsel abgewiesen. Schnelle Anzeigeänderungen speichern in Klickreihenfolge. **Filter zurücksetzen** löscht die gemerkten Filter; **In MCC / Nicht in MCC** berücksichtigt alle Profile und Temporär. Die Beschriftung des Standardziels folgt der Sprache, ungespeicherte Einstellungen bleiben erhalten.
