"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const escapeHTML = (value) => String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[char]));
// Drawn centered in its box; a text "×" sits on the font baseline and appears too low.
const CLOSE_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg>';
const LEFT_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M10 3.5L5.5 8l4.5 4.5"/></svg>';
const RIGHT_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M6 3.5L10.5 8 6 12.5"/></svg>';
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif", "image/avif", "image/bmp", "image/tiff"];
// A dropped or chosen file whose type the browser does not know counts by its name.
const IMAGE_NAMES = /\.(png|jpe?g|webp|gif|avif|bmp|tiff?)$/i;
function isImage(file) { return IMAGE_TYPES.includes(file.type) || IMAGE_NAMES.test(file.name || ""); }
// The file symbol before "Show file" (web/brand/07-doc-ring-w.svg), drawn in the colors of the current style.
const FOLDER_ICON = '<svg class="folder-svg" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path fill="currentColor" d="M3 6.6A1.6 1.6 0 0 1 4.6 5h4.9a1.6 1.6 0 0 1 1.13.47L12.2 7h7.2A1.6 1.6 0 0 1 21 8.6v8.8a1.6 1.6 0 0 1-1.6 1.6H4.6A1.6 1.6 0 0 1 3 17.4z"/></svg>';
const FILE_ICON = '<svg class="file-icon" viewBox="0 0 64 64" aria-hidden="true" focusable="false"><path style="fill:var(--accent)" d="M15 3h24l14 14v40a4 4 0 0 1-4 4H15a4 4 0 0 1-4-4V7a4 4 0 0 1 4-4z"/><path style="fill:var(--accent-ink);opacity:.28" d="M39 3v10a4 4 0 0 0 4 4h10z"/><g transform="rotate(-12 32 40)"><path style="fill:none;stroke:var(--accent-ink);stroke-linecap:round" d="M18.5 40a13.5 4.2 0 0 1 27 0" stroke-width="1.9" opacity=".5"/></g><path style="fill:none;stroke:var(--accent-ink);stroke-linecap:round;stroke-linejoin:round" d="M22.8 26 L27.2 39.5 L32 31.5 L36.8 39.5 L41.2 26" stroke-width="4.2"/><g transform="rotate(-12 32 40)"><path style="fill:none;stroke:var(--accent);stroke-linecap:round" d="M45.5 40a13.5 4.2 0 0 1 -27 0" stroke-width="5.2"/><path style="fill:none;stroke:var(--accent-ink);stroke-linecap:round" d="M45.5 40a13.5 4.2 0 0 1 -27 0" stroke-width="2"/></g></svg>';
// view: the area (library or MCC files); kind: all, map, gametype or film; game: all or one game.
// folder: the library folder that is open, or null.
let state, dictionaries = {}, lang = "en", view = "library", kind = "all", game = loadGame(), folder = null, detailKey = null, visible = [];
let folderLabels = false, dragged = {ids: [], data: ""};
let selection = new Set(), toastTimer;
// Uploads keep the entry they were queued for, so switching cards never moves an image elsewhere.
const uploads = {queue: [], current: null, done: 0, failed: []};
let desktopOffline = false, folderBaseline = "", packTouched = false, privacyUnconfirmed = 0;
const closeFailures = new Map(), startingDownloads = new Set();

// The native window asks before shutting down its service. Keep the page alive while
// queued requests are finishing, including settings that have not yet reached fetch().
function desktopCloseState() {
  const pending = uploads.queue.length + Number(!!uploads.current);
  if (!desktopOffline && (creatorCancelling || gallerySaving || pending || Object.keys(pendingDisplay).length || pendingRatings.size ||
      (pendingTransfers.length && !$("#batch-result")?.open))) return "pending";
  if (closeFailures.size) return "failure";
  if (creatorStarting || creatorCancelling || creatorUnconfirmed || privacyUnconfirmed ||
      pendingTransfers.length || startingDownloads.size) return "draft";
  if (pending || Object.keys(pendingDisplay).length || pendingRatings.size || window.onbeforeunload ||
      document.querySelector("[aria-busy=true]") || versionDrafts.size ||
      [...detailDrafts.values()].some(draft => Object.keys(draft.values).length)) return "draft";
  if ($("#folder-dialog")?.open && (Object.keys(editedFolder?.change || {}).length ||
      JSON.stringify([...new FormData($("#folder-form"))]) !== folderBaseline)) return "draft";
  if ($("#settings-dialog")?.open && Object.entries(settingsValues()).some(([key, value]) => settingsOpened[key] !== value)) return "draft";
  if ($("#share-dialog")?.open && packTouched) return "draft";
  if ($("#group-dialog")?.open && ($("#group-name").value || $("#group-target").value || $("#group-confirm").checked)) return "draft";
  if ($("#label-dialog")?.open && ($("#label-form").elements.name.value || $("#label-form").elements.as_list.checked ||
      $$("#label-list input").some(box => !box.indeterminate && String(box.checked) !== box.dataset.before))) return "draft";
  if ($("#label-edit-dialog")?.open && editingLabel &&
      ($("#label-edit-form").elements.name.value !== editingLabel.name ||
       $("#label-edit-form").elements.as_list.checked !== editingLabel.as_list)) return "draft";
  if ($("#ask-dialog")?.open && !$("#ask-input").hidden && $("#ask-input").value !== $("#ask-input").dataset.initial) return "draft";
  if ([...pendingPreferences.values()].some(item => item.phase !== "saved")) return "draft";
  return "ready";
}

function desktopSaveWarning() {
  const messages = [...closeFailures.values()], counts = new Map(), seen = new Map();
  for (const message of messages) counts.set(message, (counts.get(message) || 0) + 1);
  const warning = messages.map(message => {
    if (counts.get(message) === 1) return message;
    seen.set(message, (seen.get(message) || 0) + 1);
    return `[${seen.get(message)}/${counts.get(message)}] ${message}`;
  }).join("\n\n");
  closeFailures.clear();
  return warning;
}

function desktopDraftText() {
  const lines = [];
  const add = (label, text) => { if (text) lines.push(label + "\n" + text); };
  const libraries = new Map();
  function unpack(key) {
    try {
      const parts = JSON.parse(key);
      if (Array.isArray(parts) && parts[0] && parts[1]) return parts;
    } catch { /* Keep the text under the generic heading. */ }
    return [t("library"), t("unnamed")];
  }
  function keep(archive, id, label, field, value) {
    if (!value) return;
    if (!libraries.has(archive)) libraries.set(archive, []);
    libraries.get(archive).push({id:String(id), label, field:t(field), value});
  }
  for (const [key, draft] of detailDrafts) {
    if (!Object.keys(draft.values).length) continue;
    const [archive, id] = unpack(key);
    const entry = state.entries.find(e => detailDraftKey(e) === key);
    const name = draft.title || (entry && title({entry, metadata: entry.metadata})) || id;
    for (const [field, value] of Object.entries(draft.values))
      keep(archive, id, name, field, value);
  }
  for (const [key, draft] of versionDrafts) {
    const [archive, group] = unpack(key);
    keep(archive, group, draft.left?.previous_name || group, "version_name", draft.left?.name);
    for (const [id, changes] of Object.entries(draft.left?.changes || {})) {
      const current = archive === state.archive && state.entries.find(e => e.id === id);
      keep(archive, id, draft.titles?.[id] || current?.metadata.name || id, "version_designation", changes.designation?.[1]);
    }
  }
  for (const [archive, texts] of libraries) {
    const names = new Map();
    for (const {id, label} of texts) {
      if (!names.has(label)) names.set(label, new Set());
      names.get(label).add(id);
    }
    add(archive, texts.map(({id, label, field, value}) => {
      const ids = names.get(label);
      let n = 8;
      while (n < id.length && [...ids].some(other => other !== id && other.slice(0, n) === id.slice(0, n))) n++;
      const suffix = ids.size > 1 ? " [" + id.slice(0, n) + "]" : "";
      return label + suffix + " · " + field + "\n" + value;
    }).join("\n\n"));
  }
  if ($("#group-dialog").open) add(t("version_name"), $("#group-name").value);
  if ($("#label-dialog").open) add(t("labels"), $("#label-form").elements.name.value);
  if ($("#label-edit-dialog").open) add(t("label_edit"), $("#label-edit-form").elements.name.value);
  if ($("#ask-dialog").open && !$("#ask-input").hidden) add($("#ask-title").textContent, $("#ask-input").value);
  if ($("#share-dialog").open && packTouched) add(t("pack_name"), $("#pack-name").value);
  if ($("#folder-dialog").open) {
    const fields = $("#folder-form").elements;
    add(t("edit_folder"), [fields.name.value, fields.description.value].join("\n"));
  }
  return lines.join("\n\n");
}

function desktopDisconnected() {
  desktopOffline = true;
  for (const field of $$("textarea, input:not([type]), input[type=text]")) field.readOnly = true;
  for (const control of $$("button:not(.close-dialog), select, input:not([type=text])[type]")) control.disabled = true;
}
let lightbox = {shots: [], index: 0}, creatorTimer, creatorStarting = false, creatorCancelling = false;
let creatorUnconfirmed = null, creatorGeneration = 0, creatorCancelFailed = null, privacyBarrier = 0;
let creatorCancelRequest = null, confirmedPrivacy;
const pendingTransfers = [];

// A text in the chosen language, or in English while its file lacks it.
function t(key, values = {}, language = lang) {
  let text = dictionaries[language]?.[key] || dictionaries.en?.[key] || key;
  for (const [name, value] of Object.entries(values)) text = text.replaceAll(`{${name}}`, () => value);  // as it is, also with $
  return text;
}
// A date as set in the settings (date, time, seconds); some details show the time only from a higher level.
// null for a missing value, "" when nothing of it is to be shown.
// Every shown time follows the time basis from the settings: local time on that day ("then", what the operating system
// knew for that date), as MCC shows it, or UTC. Sorting keeps the stored value (UTC).
function when(value, timeLevel = 1) {
  if (!value) return null;
  const options = {};
  if (state.settings.show_date !== false) options.dateStyle = "medium";
  if (timeShown(timeLevel)) options.timeStyle = state.settings.show_seconds ? "medium" : "short";
  if (!options.dateStyle && !options.timeStyle) return "";
  let date = new Date(value);
  const basis = state.settings.time_basis || "then";
  if (basis !== "then") {
    options.timeZone = "UTC";
    if (basis === "mcc") date = new Date(date.getTime() + mccOffset(date) * 60000);
  }
  return new Intl.DateTimeFormat(lang, options).format(date);
}
// MCC's offset from UTC in minutes: the one valid today, whatever the date shown. Measured: a March map showed +2 h in
// summer, an August map +1 h in December.
function mccOffset(date) { return -new Date().getTimezoneOffset(); }
function timeLabel() { return t({then: "local_time", mcc: "mcc_time", utc: "utc_time"}[state.settings.time_basis] || "local_time"); }
function timeShown(timeLevel) { return state.settings.show_time !== false && shown(timeLevel); }
// Sizes as Explorer shows them (1024 based, one decimal): films in MB, other files in KB.
function bytes(value, unit = 1024, name = "unit_kb") {
  return value == null ? t("unknown") : new Intl.NumberFormat(lang, {minimumFractionDigits: 1, maximumFractionDigits: 1}).format(value / unit) + " " + t(name);
}
function fileSize(meta, value) { return isFilm(meta) ? bytes(value, 1048576, "unit_mb") : bytes(value); }
// Paths break only after a backslash or slash, not inside a name (not even at its hyphens): each part is a block of its
// own that breaks inside only when it alone is wider than the line.
function pathHTML(path) { return path.split(/(?<=[\\/])/).map(part => `<span class="part">${escapeHTML(part)}</span>`).join("<wbr>"); }
function title(item) { return item.entry?.display_name || (isFilm(item.metadata) ? filmTitle(item.metadata.name) : item.metadata.name) || t("unnamed"); }
// With "own name | original" in the settings, card and details show both.
function shownTitle(item) {
  const original = isFilm(item.metadata) ? filmTitle(item.metadata.name || "") : item.metadata.name;
  return item.entry?.display_name && original && state.settings.name_display === "own_original" ? `${item.entry.display_name} | ${original}` : title(item);
}
// "1 map" and "3 maps": every language has its own forms (French also says 0 in the singular, Polish has three). A file
// names them key_one, key_few and so on; the key itself is for all other numbers.
function counted(key, count, values = {}) {
  const own = dictionaries[lang] || {}, form = `${key}_${new Intl.PluralRules(lang).select(count)}`;
  return t(own[form] ? form : !own[key] && count === 1 ? `${key}_one` : key, {count, ...values});
}
// The chosen game stays across areas and reloads; a stored game without files counts as all.
const GAME_LABELS = {"Halo3": "Halo 3", "HaloReach": "Halo: Reach", "Halo4": "Halo 4", "Halo2A": "Halo 2: Anniversary", "Halo3ODST": "Halo 3: ODST", "Halo2": "Halo 2"};
const SHORT_GAMES = {"HaloReach": "Reach", "Halo2A": "H2A", "Halo3ODST": "ODST"};  // on cards, where the full name would be cut off
// null: that folder could not be listed. When the folders could not be read, a missing number is not known, either.
function shownCount(count) { return count ?? (count === null || state.scan_failed ? "?" : 0); }
// How full an MCC folder is: against MCC's limit for Halo 3, for the other games only the number of files (no limit is measured).
function fullness(target, kind, gameId = "Halo3") {
  const count = shownCount(state.game_counts?.[target]?.[gameId]?.[kind]);
  return gameId === "Halo3" ? `${count}/${kind === "film" ? 12 : 50}` : String(count);
}
function gameLabel(id) { return GAME_LABELS[id] || id; }
function loadGame() { try { return localStorage.getItem("whfm-game") || "all"; } catch { return "all"; } }
function rememberGame(next) { game = next; try { localStorage.setItem("whfm-game", next); } catch {} }
function setGame(next) { rememberGame(next); render(); }
function labelsOf(entry) { return (entry?.label_ids || []).length ? state.labels.filter(label => entry.label_ids.includes(label.id)) : []; }
// A label can describe either type. Its list actions always refer to the MCC maps only.
function canBeLabeled(item) { return Boolean(item.entry) && ["map","gametype"].includes(kindOf(item.metadata)) && !reclaimerOnly(item.entry); }
function acceptsGame(entryFolder, gameId) {
  return !entryFolder.games?.length || entryFolder.games.includes(gameId || "Halo3");
}
function acceptsItems(entryFolder, chosen) {
  return chosen.length > 0 && chosen.every(item => kindOf(item.metadata) === entryFolder.kind && acceptsGame(entryFolder, item.metadata.game));
}
function folderOf(item) { return item.entry?.folder_id ? state.folders.find(entryFolder => entryFolder.id === item.entry.folder_id) : null; }
function entryIds(keys) { return items().filter(item => keys.has(item.key) && item.entry).map(item => item.entry.id); }
function kindPlural(value) { return t(value === "map" ? "map_variants" : value === "gametype" ? "game_types" : value === "playlist" ? "playlists" : "films"); }
function isGametype(meta) { return meta.kind === "gametype"; }
function isFilm(meta) { return meta.kind === "film"; }
function modeOf(meta) { return meta.mode ?? meta.mode_text ?? null; }
function isPlaylist(meta) { return meta.kind === "playlist"; }
// Where a name in a Reclaimer playlist is found ("reclaimer", "mod", "mcc", "base", "shipped"), or null; the service sends the
// index. Null is "not found", not "missing": a Steam Workshop map, for one, is there without WHFM seeing it.
function namePlace(group, name) { return state.names?.[group]?.[String(name || "").trim().toLowerCase()] || null; }
function unfoundGames(meta) { return (meta.rotation || []).filter(game => !namePlace("maps", game.map) || !namePlace("games", game.game)).length; }
function kindOf(meta) { return isGametype(meta) || isFilm(meta) || isPlaylist(meta) ? meta.kind : "map"; }
// A film is titled with its game type name or an identifier. Observed: $GT_INFECT (Infection) and $GT_SANDBOX (Forge);
// any other identifier is shown as a word ("$GT_SOME_MODE" -> "Some Mode") rather than raw.
const FILM_TITLES = {"$GT_INFECT": "mode_10", "$GT_SANDBOX": "mode_5"};
function filmTitle(name) {
  if (FILM_TITLES[name]) return t(FILM_TITLES[name]);
  return name.startsWith("$GT_") ? name.slice(4).toLowerCase().replace(/_/g, " ").replace(/\b\w/g, letter => letter.toUpperCase()) : name;
}
// MCC writes the line below a film's title into the file itself, in the language it ran in:
// "<title> auf <variant>, Samstag, 26. September 2026, 04:25:08" or "<title> film on <variant>, Sunday September 27, 2026 22:01:32".
// Date and time are in the details already, so title and variant are put together again in the interface language;
// if the variant is the film's map, its name follows the map name setting. A line of another form stays as MCC wrote it.
// Reach, Halo 4 and Halo 2: Anniversary write "<title> on <variant>" and "<title>-Film von <variant>" too, without a name when
// the variant has none. " on " can stand in a name as well, so it comes last, and the film's own title decides where it is known.
const WEEKDAY = "(?:Montag|Dienstag|Mittwoch|Donnerstag|Freitag|Samstag|Sonntag|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\\b";
const FILM_LINES = ["^(.*?)(?: auf | film on )(.+?), ", "^(.*?)(?: on |-Film von )(.+?), ", "^(.*?)(?: auf| film on| on|-Film von) ?(), "].map(form => new RegExp(form + WEEKDAY));
function filmLine(meta) {
  const start = `${meta.name} on `, named = meta.name && meta.description.startsWith(start) && meta.description.slice(start.length).match(new RegExp(`^(.+?), ${WEEKDAY}`));
  if (named) return [meta.name, named[1]];
  const line = FILM_LINES.map(form => meta.description.match(form)).find(Boolean);
  return line ? [line[1], line[2]] : null;
}
// Variants that come with MCC have only the name of one of its texts as their description ("$H1_GVAR_SLAYER_DESC"). MCC's ID of
// a text is the CRC-32 of its name in capitals: checked with the names in MCC's DBG_LBL_Global.bin, 9060 of 9099 are right.
function gameTextKey(name) {
  let id = -1;
  for (const letter of name.toUpperCase()) {
    id ^= letter.charCodeAt(0) << 24;
    for (let bit = 0; bit < 8; bit++) id = id << 1 ^ (id < 0 ? 0x04c11db7 : 0);
  }
  return "mcc.G:" + (id >>> 0).toString(16).toUpperCase().padStart(8, "0");
}
// MCC's text for such a name, or none where there is no text for it. Everything else is somebody's own description.
function ownDescription(text) {
  const name = (text || "").match(/^\s*\$([a-z][\w-]*_[\w-]+)\s*$/i)?.[1];
  if (!name) return text;
  const key = gameTextKey(name), known = t(key);
  return known === key ? "" : known;
}
function descriptionOf(meta) {
  if (isPlaylist(meta)) {  // "3 games · 20 s vote", and how many were not found only when some were not
    const unfound = unfoundGames(meta);
    return [counted("playlist_games", (meta.rotation || []).length), meta.vote_seconds != null ? t("playlist_vote", {seconds: meta.vote_seconds}) : "",
      unfound ? counted("playlist_not_found", unfound) : ""].filter(Boolean).join(" · ");
  }
  if (!isFilm(meta) || !meta.description) return ownDescription(meta.description);
  const readable = text => text.replace(/\$GT_\w+/g, name => filmTitle(name));
  const line = filmLine(meta), map = meta.map || {};
  const names = [map.file, ...Object.values(dictionaries).map(texts => texts[map.key])];
  const variant = line && ((!line[1] || names.includes(line[1])) && mapName(meta) || line[1]);
  return variant ? t("film_line", {title: readable(line[0]), variant}) : readable(meta.description);
}
function duration(seconds) {
  if (seconds == null) return t("unknown");
  return `${Math.floor(seconds / 3600)}:${String(Math.floor(seconds % 3600 / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}
// Base modes of game types; values without a known name stay visible as their number.
function modeName(mode) {
  if (mode == null) return t("unknown");
  if (typeof mode === "string") return mode;  // a Reclaimer mode without a Halo 3 number keeps its text
  return t(`mode_${mode}`) === `mode_${mode}` ? t("mode_unknown", {mode}) : t(`mode_${mode}`);
}
// Cards show m:ss, from one hour on h:mm:ss; the details always show h:mm:ss.
function shortDuration(seconds) { return seconds != null && seconds < 3600 ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}` : duration(seconds); }
// The line above a card title: game, type and what matters most for the type; unknown parts are left out.
// Map names as set: the .map file name or one language's names; "auto" follows the interface language.
function mapName(meta) {
  if (!meta.map) return null;
  const form = !state.settings.map_names || state.settings.map_names === "auto" ? lang : state.settings.map_names;
  return form === "file" ? meta.map.file : t(meta.map.key, {}, form);
}
// A film's length leaves the type line when one of the card's places shows it.
function kindLine(meta, withoutLength = false, showType = true, short = false) {
  const parts = [(short && SHORT_GAMES[meta.game] || gameLabel(meta.game || "Halo3")).toLocaleUpperCase(lang)];
  if (isFilm(meta)) parts.push(showType ? t("film") : "", meta.length_seconds != null && !withoutLength ? shortDuration(meta.length_seconds) : "");
  else if (isGametype(meta)) parts.push(showType ? t("game_type") : "", modeOf(meta) != null ? modeName(modeOf(meta)) : "");
  else if (isPlaylist(meta)) parts.push(showType ? t("playlist") : "");
  else if (showType) parts.push(t("map_variant"));
  return parts.filter(Boolean).join(" • ");
}
// One list of the fields that cards and details show: the value, the level it shows from and, for dates, the level its
// time shows from. The details take their levels from here too, so both always agree.
const FIELDS = {
  map: {value: (item, meta) => isFilm(meta) ? mapName(meta) || meta.base_map : mapName(meta), level: 1},
  base_mode: {value: (item, meta) => modeOf(meta) != null ? modeName(modeOf(meta)) : null, level: 1},
  creator: {value: item => creatorInfo(item).name, level: 1},
  variant_date: {value: (item, meta) => meta.variant_date, level: 1, time: 3},
  film_start: {value: (item, meta) => meta.variant_date, level: 1, time: 3},
  film_length: {value: (item, meta) => meta.length_seconds != null ? duration(meta.length_seconds) : null, level: 1,
    card: (item, meta) => meta.length_seconds != null ? shortDuration(meta.length_seconds) : null},  // on a card as in the type line
  players: {value: (item, meta) => meta.players?.length ? counted("players_count", meta.players.length) : null, level: 2},
  file_date: {value: item => lastSaved(item), level: 4, time: 5},
  archived_date: {value: item => item.entry?.archived_at, level: 5, time: 4},
  file_size: {value: (item, meta) => meta.size != null ? fileSize(meta, meta.size) : null, level: meta => isFilm(meta) ? 3 : 5},
  map_id: {value: (item, meta) => meta.map_id != null ? String(meta.map_id) : null, level: 5},
  xuid: {value: (item, meta) => meta.xuid, level: 4},
};
// The three places of a card: a below the type line, b bottom left, c bottom right. Each type has its own choice (the
// service checks the same lists); the default is the card as it was. "none" leaves a place empty.
const CARD_FIELDS = {
  map: ["map", "creator", "variant_date", "file_date", "archived_date", "file_size", "map_id", "xuid"],
  gametype: ["base_mode", "creator", "variant_date", "file_date", "archived_date", "file_size", "xuid"],
  film: ["map", "film_length", "film_start", "players", "creator", "file_size"],
};
const CARD_DEFAULTS = {map: {a: "map", b: "creator", c: "variant_date"}, gametype: {a: "none", b: "creator", c: "variant_date"}, film: {a: "map", b: "creator", c: "film_start"}};
const PLACES = ["a", "b", "c"];
const KIND_TITLES = {map: "map_variants", gametype: "game_types", film: "films"};
function fieldLevel(key, meta) { const level = FIELDS[key].level; return typeof level === "function" ? level(meta) : level; }
// Last saved is, for an archived entry, the date MCC gave its originals (kept when archiving; the latest if there are
// several), not that of a copy WHFM installed later, which is written anew and so dated at installing; otherwise the
// date of the file in MCC.
function lastSaved(item) {
  const saved = (item.entry?.originals || []).map(original => original.file_date).filter(Boolean).sort();
  return saved.at(-1) || item.sources[0]?.file_date;
}
// What a place shows: the chosen field when its level is shown, otherwise the default (the settings' sample cards show
// the chosen field whatever the level).
function placeField(kind, place, meta, anyLevel = false) {
  const chosen = state.settings.card_fields?.[kind]?.[place], fallback = CARD_DEFAULTS[kind][place];
  if (!chosen || chosen !== "none" && !CARD_FIELDS[kind].includes(chosen)) return fallback;
  return chosen === "none" || anyLevel || shown(fieldLevel(chosen, meta)) ? chosen : fallback;
}
// A field's text on a card: null when the item has no value, "" when the settings switch a date's parts off.
function fieldText(item, key) {
  if (key === "none") return "";
  const field = FIELDS[key], raw = (field.card || field.value)(item, item.metadata);
  if (field.time) return when(raw, field.time);
  return raw == null || raw === "" ? null : String(raw);
}
function fieldName(key) {
  if (key === "none" || key === "default") return t(`field_${key}`);
  return t(`field_${key}`) === `field_${key}` ? t(key) : t(`field_${key}`);
}
// The map has a line of its own below it, which wraps instead of being cut off.
function cardMap(meta) { return isGametype(meta) || isPlaylist(meta) ? null : isFilm(meta) ? mapName(meta) || meta.base_map : mapName(meta); }
// Detail level 1-5: 1 starter, 2 simple, 3 normal, 4 more, 5 debug; each piece of information has a minimum level.
function detailLevel() { return state.settings.detail || 3; }
function shown(minimum) { return detailLevel() >= minimum; }
// Levels 1 and 2 show plain labels; where a name comes from follows from level 3, "local time" wherever a time is shown.
function fieldLabel(key, timed) {
  const label = !shown(3) && (key.startsWith("creator_") || key === "manual_creator") ? t("creator") : t(key);
  return timed ? label + timeLabel() : label;
}
// Where a file lies: "Temporary" or a profile by its gamertag (the end of its ID without one).
function profileName(profile) { return state.profile_names?.[profile] || `…${profile.slice(-6)}`; }
function placeLabel(source) {
  return source.source_kind === "temporary" ? t("temporary_short") : source.source_kind === "reclaimer" ? t("reclaimer") : profileName(source.profile);
}
// Where the file lies, in MCC’s own words, with the default target first.
function mccPlaces(sources) {
  const profiles = [...new Set(sources.filter(source => source.source_kind === "local").sort((a, b) => isTarget(b) - isTarget(a)).map(placeLabel))];
  return [profiles.length ? `${t("private_files")}: ${profiles.join(", ")}` : "", sources.some(source => source.source_kind === "temporary") ? t("temporary_files") : "",
    sources.some(source => source.source_kind === "reclaimer") ? t("reclaimer") : ""].filter(Boolean).join(" · ");
}
// One place per badge; the profile chosen for installing is marked and comes first.
function placesOf(sources) {
  const places = new Map();
  sources.forEach(source => places.set(source.source_kind === "temporary" ? "" : source.profile,
    {label: placeLabel(source), chosen: isTarget(source), temporary: source.source_kind === "temporary"}));
  return [...places.values()].sort((a, b) => b.chosen - a.chosen);
}
// A card whose creator ID has no name yet and whose lookup is open or failed: only then is the lookup offered.
function missingCreator(item) {
  const xuid = item.metadata.xuid, known = state.creator_names?.[xuid];
  return /^[0-9a-f]{16}$/.test(xuid || "") && !item.entry?.creator && !known?.name && (!known || ["open", "error"].includes(known.status));
}
function errorText(code, values = {}) {
  if (code === "creator_cancelled") return t("creator_names") + " · " + t("creator_reason_cancelled");
  if (values.catalog_error) {
    const {catalog_error, ...other} = values;
    return [errorText(code, other), t("list_database"), code === "target_full" ? values.path : ""].filter(Boolean).join("\n");
  }
  if (["batch_check", "batch_rollback"].includes(code) && Number.isInteger(values.count) && values.limit) {
    const {count, limit, ...other} = values;
    return errorText(code, other) + `\n${count}/${limit}`;
  }
  if (values.unchecked?.length) {
    const {unchecked, ...other} = values;
    const message = errorText(code, other);
    const paths = [...new Set(unchecked)].filter(path => path !== other.path || !message.includes(path));
    return paths.length ? [message, t("delete_unchecked"), ...paths].join("\n") : message;
  }
  if (values.repair_backups?.length) {
    const {repair_backups, ...other} = values;
    return [errorText(code, other), t("repair_backups"), ...repair_backups].join("\n");
  }
  if (code === "target_full" && values.needed) return counted("error_batch_target_full", values.needed, limitValues(values));
  if (code === "batch_check" && values.part_only && values.path) return t("error_part_only", values);
  if (t(`error_${code}`) === `error_${code}`) return t("error_generic");
  // The service names the folder as it is now, also to a page that has not heard of it.
  if (code === "scan_incomplete" && values.unreadable_folders?.length) return foldersUnread(values.unreadable_folders);
  if (["archive_changed", "file_access", "import_expired", "import_occupied", "share_space"].includes(code) && values.path) return `${t("error_" + code)}\n${values.path}`;
  if (code === "trash_unavailable") return t("error_trash_unavailable", {reason: t(`trash_reason_${values.reason || "no_bin"}`)});
  return t(`error_${code}`, code === "target_full" ? limitValues(values) : values);
}
// A full MCC folder is named like a place: "Temporary" or a profile's gamertag, with the kind in plural.
function folderLabel(folder) { return folder === "temporary" ? t("temporary_short") : folder === "reclaimer" ? t("reclaimer") : profileName(folder); }
function limitValues(values) {
  const kind = t(`limit_kind_${values.kind}`);  // the kind as it reads inside the sentence ("von 12 Filmen", "of 50 map variants")
  return {...values, folder: folderLabel(values.folder), kind, fullness: t(!values.empty ? "fullness" : values.empty === 1 ? "fullness_empty_one" : "fullness_empty", {...values, kind})};
}
// The creator: your own entry, Reclaimer's name (it has no XUID), the name for the XUID, and last the name written in the
// file. That one is from the time of saving and counts only when the lookup found nothing or there is no XUID; "Bungie"
// stands in most players' files too, so it counts only without an XUID.
function creatorInfo(item) {
  const meta = item.metadata, known = state.creator_names?.[meta.xuid], written = (meta.author_field || "").trim();
  if (item.entry?.creator) return {name: item.entry.creator, key: "manual_creator"};
  if (meta.creator_name) return {name: meta.creator_name, key: "creator_reclaimer"};
  if (known?.name) return {name: known.name, key: `creator_${known.source}`};
  if (written && (!meta.xuid || known?.status === "not_found" && written.toLowerCase() !== "bungie")) return {name: written, key: "creator_file"};
  return {name: "", key: "creator"};
}
function shotName(shot, index) {
  return shot.unnamed ? t("version_picture_number", {number:index + 1}) : shot.filename;
}
function imageURL(shot, size = "gr") {
  // An import can replace the file while the old image is still on the page under the same ID.
  const path = size === "480" ? shot.thumbnail_path : shot.relative_path;
  const file = path?.split(/[\\/]/).pop();
  return `/api/image/${shot.id}?size=${size}` + (file ? `&v=${encodeURIComponent(file)}` : "");
}
function cardPicture(entry) { return entry?.screenshots.find(shot => shot.thumbnail_available !== false); }
function largestImage(shot) {
  if (shot.large_available !== false) return "gr";
  if (shot.variants?.["960"]) return "960";
  return shot.thumbnail_available !== false ? "480" : null;
}
// With object-fit: cover, a panorama must fill the hero by height to avoid upscaling.
function heroPicture(shot) {
  const detail = shot.variants?.["960"], large = shot.variants?.gr;
  const minWidth = detail?.height ? Math.ceil(state.settings.detail_image_height * detail.width / detail.height) : 0;
  const slot = minWidth && large ? `max(${minWidth}px, min(870px, 100vw - 36px))` : "(max-width: 906px) calc(100vw - 36px), 870px";
  return picture(shot, ["960", "gr"], slot, largestImage(shot), 'alt=""');
}
// Screenshots from 0.2 have no variants; they fall back to their preview or original file.
function picture(shot, sizes, slot, fallback, attributes) {
  const variants = shot.variants || {}, widths = new Map();
  sizes.filter(size => variants[size]).forEach(size => widths.set(variants[size].width, `${imageURL(shot, size)} ${variants[size].width}w`));
  const source = widths.size ? `src="${imageURL(shot, sizes.find(size => variants[size]))}" srcset="${[...widths.values()].join(", ")}" sizes="${slot}"` : `src="${imageURL(shot, fallback)}"`;
  // Not draggable itself: dragging starts at the card or the screenshot's frame, not at the picture in it.
  return `<img ${source} draggable="false" ${attributes}>`;
}
// An error that still stands there is not replaced: what comes after it goes below, and it stays at least as long as it
// would have alone. Nor does an error take away what was done just before it. Each message is kept whole, a list of files too; of the others only the last few.
let toasts = [];
function toast(message, error = false, ms = error ? 9500 : 4500, scope = "") {
  clearTimeout(toastTimer);
  const el = $("#toast"), now = performance.now();
  if (el.hidden || !error && !toasts.some(one => one.error)) toasts = [];
  toasts = [...toasts.filter(one => one.message !== message), {message, error, scope, until: now + ms}];
  const others = toasts.filter(one => !one.error).slice(-4);
  toasts = toasts.filter(one => one.error || others.includes(one));
  ms = Math.max(...toasts.map(one => one.until)) - now;
  el.textContent = toasts.map(one => one.message).join("\n");
  el.classList.toggle("error", toasts.some(one => one.error));
  el.hidden = false;
  if (el.matches(":popover-open")) el.hidePopover();
  el.showPopover();  // shown anew, it lies above every window open now
  // Below a long report the new message would lie out of sight: the box goes to where it begins.
  el.scrollTop = 0;
  if (toasts.length > 1 && message) {
    const begin = document.createRange();
    begin.setStart(el.firstChild, el.firstChild.length - message.length);
    begin.setEnd(el.firstChild, el.firstChild.length);
    el.scrollTop = begin.getClientRects()[0].top - el.getBoundingClientRect().top - parseFloat(getComputedStyle(el).paddingTop);
  }
  toastTimer = setTimeout(() => { el.hidePopover(); el.hidden = true; }, ms);
}
// Questions, warnings and a name to type, as a dialog in the page's style instead of the browser's own. Resolves true
// (or, with input, the text typed) for the OK button, false for "Cancel", Escape or a click on the background. An open
// question is never replaced: the one that comes later is not asked and counts as "Cancel".
let asked = 0;
function ask(text, {ok = t("ok"), danger = false, title = "", input} = {}) {
  if ($("#ask-dialog").open) return Promise.resolve(false);
  return new Promise(resolve => {
    const dialog = $("#ask-dialog"), okButton = $("#ask-ok"), field = $("#ask-input"), turn = ++asked;
    let answer = false;
    $("#ask-title").textContent = title;
    $("#ask-title").hidden = !title;
    $("#ask-text").textContent = text;
    field.hidden = input === undefined;
    field.value = input ?? "";
    field.dataset.initial = field.value;
    okButton.textContent = ok;
    okButton.className = `button ${danger ? "danger" : "primary"}`;
    $("#ask-form").onsubmit = event => { event.preventDefault(); answer = input === undefined ? true : field.value; dialog.close(); };
    $("#ask-cancel").onclick = () => dialog.close();
    dialog.addEventListener("close", function closed() {
      if (dialog.open && turn === asked) return;  // the browser tells only now of the question before
      dialog.removeEventListener("close", closed);
      resolve(answer);
    });
    openWindow(dialog);
    (input === undefined ? $("#ask-cancel") : field).focus();  // Enter must not confirm a deletion or a warning by accident
    $("#ask-text").scrollTop = 0;
  });
}
// Pictures are added while other things are saved, so an answer can arrive after a newer one. The service numbers its states
// in the order they were read. After a new start it has another name and counts from 1 again; the one before it is over.
const endedServices = new Set();
function take(next) {
  if (endedServices.has(next.service) || next.service === state.service && next.number < state.number) return;
  const restart = next.service !== state.service || next.creator_scan?.operation_id !== state.creator_scan?.operation_id;
  const finished = state.creator_scan?.running && !next.creator_scan?.running;
  if (restart || finished) invalidateCreatorPoll();
  if (next.service !== state.service) {
    endedServices.add(state.service);
    creatorStarting = false;  // A start bound to the previous service cannot run here.
  }
  confirmedPrivacy = next.settings.never_lookup;
  state = next;
  confirmCreatorCancellation(next.creator_scan);
  if (restart && state.creator_scan?.running && !creatorCancelling) watchCreatorScan();
  for (const [key, change] of changes) if (change.service !== next.service || change.number <= next.number) changes.delete(key);
  applyChanges();
  forgetDrafts();
  if (!state.scan_failed && archiving.size) {
    const confirmed = [...archiving].filter(([, p]) => p.receipt === state.archive).map(([id]) => id);
    if (confirmed.length) settleArchived(confirmed);
  }
}
// Whether the folders were read to the end. Some that cannot be read then are named; refreshing does not help with them.
function readToTheEnd() { return !state.scan_failed || state.unreadable_folders?.length > 0; }
function foldersUnread(folders = state.unreadable_folders) { return [t("folders_unreadable"), ...folders].join("\n"); }
// The service did it, but could not read the folders after that. What is gone goes here, from the counts too, and the result
// is told at once. The answer has its number among the states: one that was read before it does not bring anything back.
function takeOut({deleted = [], moved = [], service, number}) {
  const gone = new Set([...deleted, ...moved]);
  if (service && !endedServices.has(service) && !(service === state.service && number < state.number)) {
    if (service !== state.service) endedServices.add(state.service);
    state = {...state, service, number};
  }
  const skipped = state.skipped_files.filter(file => !gone.has(file.path)), counts = structuredClone(state.game_counts), reclaimer = structuredClone(state.reclaimer);
  const less = (values, name) => { if (values?.[name] > 0) values[name]--; };
  for (const {id, metadata, source_kind, profile} of state.sources) {
    if (!gone.has(id)) continue;
    if (source_kind === "reclaimer") less(reclaimer.counts, metadata.kind);
    else less(counts[profile || "temporary"]?.[metadata.game || "Halo3"], metadata.kind);
  }
  for (const {path} of state.skipped_files) {
    if (!gone.has(path)) continue;
    const [profile, gameId] = path.split(/[\\/]/).slice(-4, -2);  // …/LocalFiles/<profile>/<game>/Map/<file> or …/Temporary/UserContent/<game>/Map/<file>
    less(counts[profile === "UserContent" ? "temporary" : profile]?.[gameId], "map");
  }
  state = {...state, game_counts: counts, folder_counts: Object.fromEntries(Object.entries(counts).map(([place, games]) => [place, games.Halo3])), reclaimer, scan_failed: true, unreadable_folders: [], entries: state.entries.filter(entry => !gone.has(entry.id)), sources: state.sources.filter(source => !gone.has(source.id)),
    skipped_files: skipped, skipped: skipped.length,
    version_groups: state.version_groups.map(group => ({...group, members: group.members.filter(member => !gone.has(member.entry_id))
      .map(member => gone.has(member.parent_id) ? {...member, parent_id: null} : member)})).filter(group => group.members.length)};
  forgetDrafts();
}
// The page has the folders read once more, as the state alone would count what was there before. Nothing waits for that.
async function readAgain(result) {
  const {archive} = state, gone = new Set([...result.deleted || [], ...result.moved || []]);
  let read = false;
  try {
    take(await api("scan", {}));
    read = readToTheEnd();
    if ([...state.entries.map(entry => entry.id), ...state.sources.map(source => source.id), ...state.skipped_files.map(file => file.path)].some(id => gone.has(id))) {
      takeOut({...result, service: undefined});  // still listed: that was not read either
      read = false;
    }
  } catch { /* It says so below. */ }
  if (archive !== state.archive) return;
  if (read) settleArchived(result.archived_sources || []);
  render();
  if (detailKey && $("#detail-dialog").open) renderDetail();
  if (!read) toast(t("state_outdated"), true);
}
// Ratings and display switches are stored without a new state. One that was read before such a change does not undo it. The
// last change of each thing counts. When the answer comes from a service that was started again, all that the page shows is
// from before: the whole state is asked for until it comes.
const changes = new Map();
function applyChanges() {
  changes.forEach(({apply}) => apply());
  Object.assign(state.settings, pendingDisplay);
}
function changed({service, number}, key, apply) {
  if (endedServices.has(service) || service === state.service && number < state.number) return;  // as in take
  changes.set(key, {service, number, apply});
  applyChanges();
  if (service === state.service) return;
  endedServices.add(state.service);
  catchUp();
}
let catchingUp = false;
async function catchUp() {
  if (catchingUp) return;
  catchingUp = true;
  while (endedServices.has(state.service)) {
    try { take(await api("state")); } catch { await new Promise(resolve => setTimeout(resolve, 2000)); }
  }
  catchingUp = false;
  render();
  if (detailKey && $("#detail-dialog").open) renderDetail();
}
// Bind every write to the library the user was looking at. Queued work
// carries its own archive from the time it was requested.
async function api(path, body, refreshing = false, signal) {
  if (desktopOffline) throw new Error(t("error_network"));
  const checkingPrivacy = privacyUnconfirmed;
  const raw = body instanceof Blob, archive = state?.archive;
  let response, result;
  try {
    response = await fetch(`/api/${path}`, body === undefined ? {} : {
      method: "POST", signal, headers: {"Content-Type": raw ? "application/octet-stream" : "application/json"},
      body: raw ? body : JSON.stringify({archive, ...body})
    });
    result = await response.json();
  } catch { throw Object.assign(new Error(t("error_network")), {unanswered: true}); }  // it can have been done all the same

  // A background refresh must never attach an old dialog to another
  // library, even when both libraries have entries with the same IDs.
  const next = result.state || result;
  const switching = path === "settings" && Object.hasOwn(body, "archive_root");
  if (archive && archive !== state.archive) {
    // runUploads handles late replies from its own queue without switching the visible library.
    if (response.ok && path.startsWith("screenshot/upload?")) return result;
    throw new Error(t("error_library_changed"));
  }
  if (!refreshing && (result.error === "library_changed" ||
      (archive && next.archive && next.archive !== archive && !switching))) {
    const current = result.error === "library_changed" ? await api("state", undefined, true) : next;
    if (archive !== current.archive) useChangedLibrary(current);
    throw new Error(t("error_library_changed"));
  }
  if (!response.ok) {
    const error = new Error(errorText(result.error, result.values));
    Object.assign(error, {code: result.error, values: result.values});
    // What the page showed is no longer so: it shows what is there now, and the next click counts for that.
    if (["source_missing", "source_changed", "file_changed", "delete_changed", "edit_changed", "label_missing", "install_changed", "batch_location_changed", "not_list", "pack_changed"].includes(error.code) && path !== "state") {
      const shown = state.entries;
      // The service already refreshed the sources before rejecting a stale entry deletion.
      take(["file_changed", "source_changed", "source_missing"].includes(error.code) ? await api("scan", {}) : await api("state"));
      if (error.code === "delete_changed" && body.entry_ids?.length > 1) {
        const current = new Map(state.entries.map(entry => [entry.id, entry.revision]));
        const changed = shown.find(entry => Object.hasOwn(body.revisions, entry.id) && current.get(entry.id) !== body.revisions[entry.id]);
        if (changed) error.message = title({entry: changed, metadata: changed.metadata}) + " · " + error.message;
      }
      // Whatever is no longer there cannot stay chosen; the rest does.
      const there = new Set([...state.entries.map(entry => `entry:${entry.id}`), ...state.sources.map(source => `source:${source.metadata.digest}`)]);
      selection = new Set([...selection].filter(key => there.has(key)));
      render();
      if ($("#detail-dialog").open) renderDetail();
    }
    throw error;
  }
  // Only a read requested after the failed save can confirm the switch.
  if (checkingPrivacy && checkingPrivacy === privacyUnconfirmed && (path === "state" || path === "scan") &&
      typeof result.settings?.never_lookup === "boolean" && !endedServices.has(result.service) &&
      (result.service !== state.service || result.number >= state.number)) {
    if (checkingPrivacy.wanted === result.settings.never_lookup && !Object.hasOwn(pendingDisplay, "never_lookup"))
      closeFailures.delete("setting:never_lookup");
    privacyUnconfirmed = 0;
    state.settings.never_lookup = pendingDisplay.never_lookup ?? result.settings.never_lookup;
    syncSettingsControls();
    showCreatorStatus();
  }
  return result;
}
// Windows lie over each other in the order they were opened.
let windows = [];
function openWindow(dialog) {
  windows = [...windows.filter(other => other.open && other !== dialog), dialog];
  dialog.showModal();
}
function frontWindow() { return windows.findLast(dialog => dialog.open); }
// Whether a point lies on the window as it is seen, with its round corners. The dark background belongs to the dialog, too.
function onWindow(dialog, {clientX: x, clientY: y}) {
  const box = dialog.getBoundingClientRect(), radius = parseFloat(getComputedStyle(dialog).borderTopLeftRadius) || 0;
  if (x < box.left || x >= box.right || y < box.top || y >= box.bottom) return false;
  return Math.hypot(Math.max(box.left + radius - x, x - box.right + radius, 0), Math.max(box.top + radius - y, y - box.bottom + radius, 0)) <= radius;
}
// Where the user is, what is chosen and seen of it, and where it would be installed.
function standing() {
  const detail = $("#detail-dialog").open, seen = visible.filter(item => selection.has(item.key)).map(item => item.key).sort();
  return JSON.stringify([state.archive, view, kind, game, folder, detail && detailOpened, frontWindow()?.id, [...selection], seen, $(detail ? "#install-target" : "#batch-target")?.value]);
}
// For a question that can be asked only after an answer from the service: whether the user still is there by then and was
// asked nothing else meanwhile.
function questionFits() {
  const before = standing(), turn = asked;
  return () => standing() === before && asked === turn;
}
// What a question about deleting names: a single variant with its game, and of a selection what is hidden at the moment.
function namedTargets(chosen) {
  const name = item => `${title(item)} · ${gameLabel(item.metadata.game || "Halo3")}`;
  const hidden = $("#detail-dialog").open ? [] : chosen.filter(item => !visible.some(seen => seen.key === item.key)).map(name);
  return {title: chosen.length === 1 ? name(chosen[0]) : "", hidden: hidden.length ? t("selection_hidden", {count: hidden.length,
    names: hidden.slice(0, 12).join(", ") + (hidden.length > 12 ? " …" : "")}) : ""};
}
function useChangedLibrary(current) {
  invalidateCreatorPoll();
  confirmedPrivacy = current.settings.never_lookup;
  state = current;
  if (state.creator_scan?.running) watchCreatorScan();
  changes.clear();
  $$("dialog[open]").forEach(dialog => dialog.close());
  selection.clear();
  folder = detailKey = null;
  pendingRatings.clear();
  render();
  toast(t("error_library_changed"), true);
}
// failed: where to show an error; by default a message at the page's edge, which lies behind an open window.
// One after the other: what was confirmed while something else runs waits for its turn, but not for another library. What it
// saves is read before, when it is clicked: the page is drawn anew meanwhile. Buttons are blocked.
let lastAction = Promise.resolve();
async function action(operation, success, failed = message => toast(message, true)) {
  const before = lastAction, archive = state.archive;
  let ended;
  lastAction = new Promise(resolve => { ended = resolve; });
  await before;
  if (archive !== state.archive) { ended(); return failed(t("error_library_changed"), {}); }
  let unfinished;
  document.body.classList.add("busy");
  document.body.setAttribute("aria-busy", "true");
  try {
    const result = await operation();
    if (result?.state === null) {
      takeOut(result);
      unfinished = result;
    } else if (result) take(result.state || result);
    lang = state.settings.language;
    render();
    if (detailKey && $("#detail-dialog").open) renderDetail();
    // What the folders held before is still shown then: what was asked for is done, but nothing says "refreshed".
    const refreshed = success === "refresh_done", unread = !readToTheEnd() && (refreshed || result?.state && (result.deleted || result.moved || result.archived_sources));
    if (unread) toast(t("state_outdated"), true);
    if (refreshed && !unread && state.scan_failed) toast(foldersUnread(), true);
    else if (success && !(unread && refreshed)) toast(t(success));
    return result;
  } catch (error) { failed(error.message, error); }
  finally {
    document.body.classList.remove("busy");
    document.body.removeAttribute("aria-busy");
    ended();
    if (unfinished) setTimeout(readAgain, 0, unfinished);  // the result is told first
  }
}
// While a window saves it takes nothing in and does not close (closeDialog): what is typed then would be lost with it, and
// nobody would see why something was refused.
async function whileSaving(form, save) {
  const at = document.activeElement, dialog = form.closest("dialog");
  form.inert = true;
  dialog.setAttribute("aria-busy", "true");
  try { return await save(); }
  finally {
    form.inert = false;
    dialog.removeAttribute("aria-busy");
    if (form.contains(at)) at.focus({preventScroll: true});
  }
}
function items(area = view) {
  const entries = new Map(state.entries.map(entry => [entry.digest, entry]));
  if (area === "library") return state.entries.map(entry => ({key: `entry:${entry.id}`, entry, metadata: entry.metadata,
    sources: state.sources.filter(source => source.metadata.digest === entry.digest)}));
  // MCC files and Project Reclaimer each show the files of their own folders.
  const grouped = new Map();
  for (const source of state.sources.filter(source => (source.source_kind === "reclaimer") === (area === "reclaimer"))) {
    const digest = source.metadata.digest;
    if (!grouped.has(digest)) grouped.set(digest, {key: `source:${digest}`, metadata: source.metadata, entry: entries.get(digest), sources: []});
    grouped.get(digest).sources.push(source);
  }
  return [...grouped.values()];
}
// Films live only in MCC's temporary folder: a film found there is in MCC.
// The default install target from the settings: a profile, or Temporary.
function isTarget(source) {
  return state.settings.profile === "temporary" ? source.source_kind === "temporary" : source.source_kind === "local" && source.profile === state.settings.profile;
}
// MCC's and Reclaimer's copies of a variant. An entry whose archived originals are all Reclaimer's own files (JSON,
// .film) can only go back to Reclaimer; it is "installed" when Reclaimer has it.
function mccSources(item) { return item.sources.filter(source => source.source_kind !== "reclaimer"); }
function reclaimerSources(item) { return item.sources.filter(source => source.source_kind === "reclaimer"); }
function reclaimerOnly(entry) {
  return entry?.places ? entry.places.includes("reclaimer") && !entry.places.includes("mcc")
    : Boolean(entry?.originals?.length) && entry.originals.every(original => original.place === "reclaimer");
}
function filmInstallButtons(item, home) {
  const sources = state.sources.filter(source => source.metadata.digest === item.entry.digest);
  const missing = (item.entry.places || [home]).filter(place =>
    !sources.some(source => (source.source_kind === "reclaimer") === (place === "reclaimer")));
  return missing.map((place, i) => {
    const reclaimer = place === "reclaimer";
    return `<button id="${i ? "install-other" : "install-button"}" class="button primary" data-target="${reclaimer ? "reclaimer" : "temporary"}">${escapeHTML(t(reclaimer ? "copy_back_reclaimer" : "copy_back"))}</button>`;
  }).join("");
}
function originView() { return view === "discover" || view === "reclaimer"; }
function installed(item) {
  if (reclaimerOnly(item.entry)) return reclaimerSources(item).length > 0;
  if (isFilm(item.metadata)) return mccSources(item).length > 0;
  return item.sources.some(isTarget);
}
function translatePage() {
  document.documentElement.lang = lang;
  $$('[data-i18n]').forEach(el => { el.textContent = t(el.dataset.i18n); });
  $$('[data-placeholder]').forEach(el => { el.placeholder = t(el.dataset.placeholder); });
  $$('[data-label]').forEach(el => { el.setAttribute("aria-label", t(el.dataset.label)); });
  $$('[data-title]').forEach(el => { el.title = t(el.dataset.title); });
  $("#source-filter").setAttribute("aria-label", t("source_filter"));
  $("#status-filter").setAttribute("aria-label", t("status_filter"));
  $("#game-filter").setAttribute("aria-label", t("game_filter"));
  $("#mode-filter").setAttribute("aria-label", t("mode_filter"));
  $("#map-filter").setAttribute("aria-label", t("map_filter"));
  $("#creator-filter").setAttribute("aria-label", t("creator_filter"));
  $("#label-filter").setAttribute("aria-label", t("label_filter"));
  $("#sort").setAttribute("aria-label", t("sort_label"));
}
// The box at the top holds the languages ticked in the settings, in the order they were ticked. The language in use is in
// it in any case; with fewer than two ticked there is no box, and the settings alone change the language.
function readyLanguages() { return state.languages.filter(({code}) => dictionaries[code]); }
// The first language of the browser that WHFM has, also from another country (es-419, pt-PT); otherwise English.
function browserLanguage() {
  const codes = state.languages.map(({code}) => code);  // also one whose file did not come: it comes with the next start
  for (const wanted of navigator.languages.map(code => code.toLowerCase())) {
    const main = wanted.split("-")[0], same = {no: "nb", nn: "nb"}[main] || main;
    const found = codes.find(code => code.toLowerCase() === wanted) || codes.find(code => code.split("-")[0] === same);
    if (found) return found;
  }
  return "en";
}
function showLanguages() {
  const chosen = state.settings.languages, box = $("#language-switch"), known = new Map(readyLanguages().map(language => [language.code, language]));
  const codes = [...chosen, ...(chosen.includes(lang) ? [] : [lang])].filter(code => known.has(code));
  box.hidden = chosen.length < 2;
  if (box.dataset.codes !== codes.join()) {
    box.innerHTML = codes.map(code => { const {name, short} = known.get(code);
      return `<button type="button" data-language-value="${code}" lang="${code}" aria-label="${escapeHTML(name)}" title="${escapeHTML(name)}">${escapeHTML(short)}</button>`; }).join("");
    box.dataset.codes = codes.join();
    $$("button", box).forEach(button => button.onclick = () => button.dataset.languageValue !== lang && setDisplay({language: button.dataset.languageValue}));
  }
  $$("button", box).forEach(button => button.setAttribute("aria-pressed", String(button.dataset.languageValue === lang)));
}
function applyLook() {
  const {style, theme} = state.settings, root = document.documentElement;
  root.dataset.style = style;
  root.dataset.theme = theme;
  root.style.setProperty("--hero-height", `${state.settings.detail_image_height || 300}px`);
  try { localStorage.setItem("whfm-look", JSON.stringify({style, theme})); } catch {}
  showLanguages();
  $$('[data-style-value]').forEach(button => button.setAttribute("aria-pressed", String(button.dataset.styleValue === style)));
  $$(".theme-toggle").forEach(button => button.setAttribute("aria-pressed", String(theme === "light")));
  $("#favicon").href = style === "mono" ? "/brand/favicon-mono.svg" : "/brand/favicon.svg";
  showDetailLevel(detailLevel());
  $('meta[name="theme-color"]').content = getComputedStyle(root).getPropertyValue("--bg").trim();
}
// The detail level shows in the header and in the settings, both always alike.
function showDetailLevel(level) {
  const name = t(`detail_${level}`) === `detail_${level}` ? String(level) : t(`detail_${level}`);
  $$(".detail-slider").forEach(slider => { slider.value = level; slider.setAttribute("aria-valuetext", name); });
  $$(".detail-name").forEach(label => { label.textContent = name; });
}
// Display switches (language, detail level, style, light or dark) apply at once and are saved in the background, without
// the busy state: nothing dims and nothing waits. Until a save is answered its values also win over any state that
// arrives meanwhile (a refresh started before the click); if it fails, the saved settings are loaded again.
const pendingDisplay = {};
const displayVersions = {};
let displayVersion = 0, displaySave = Promise.resolve(), privacySave = Promise.resolve();
function saveQuietly(values) {
  const version = ++displayVersion, archive = state.archive;
  Object.assign(pendingDisplay, values);
  Object.keys(values).forEach(key => { displayVersions[key] = version; });
  const settle = () => Object.keys(values).forEach(key => {
    if (displayVersions[key] === version) { delete pendingDisplay[key]; delete displayVersions[key]; }
  });
  // Privacy decisions keep their own order, independent of slower design requests.
  const privacy = Object.hasOwn(values, "never_lookup");
  const permission = values.never_lookup === false ?
    {service: state.service, operation_epoch: state.creator_scan?.operation_epoch ?? 0} : {};
  const operation_id = values.never_lookup === true ? creatorOperation() : undefined;
  if (operation_id) cancelCreatorScan();
  const store = async () => {
    try {
      const saved = await api("settings", {archive, ...values, operation_id, ...permission});
      if (privacy) {
        privacyUnconfirmed = 0;
        const fresh = saved.service === state.service && saved.number >= state.number && !endedServices.has(saved.service);
        if (fresh) confirmedPrivacy = saved.settings.never_lookup;
        if (saved.service === state.service && saved.creator_scan && state.creator_scan) {
          state.creator_scan.operation_epoch = Math.max(state.creator_scan.operation_epoch || 0, saved.creator_scan.operation_epoch || 0);
        }
        if (values.never_lookup && fresh) {
          privacyBarrier++;
          creatorStarting = false;
          creatorUnconfirmed = null;
          creatorCancelFailed = null;
          closeFailures.delete("creator-cancel");
          if (saved.service === state.service && saved.number >= state.number && saved.creator_scan) {
            state.creator_scan = saved.creator_scan;
            invalidateCreatorPoll();
            if (state.creator_scan.running) watchCreatorScan();
          }
        }
      }
      for (const key of Object.keys(values)) closeFailures.delete("setting:" + key);
      settle();
      for (const [name, value] of Object.entries(values)) changed(saved, name, () => { state.settings[name] = value; });
      if (privacy && !Object.hasOwn(pendingDisplay, "never_lookup") && confirmedPrivacy !== undefined) {
        state.settings.never_lookup = confirmedPrivacy;
        $("#settings-form").elements.never_lookup.checked = confirmedPrivacy;
      }
    }
    catch (error) {
      if (privacy) privacyUnconfirmed = {version, wanted:values.never_lookup};
      settle();
      const message = (privacy ? t("never_lookup") : t("settings")) + " · " +
        (privacy && error.code === "creator_cancelled" ? t("update_unconfirmed") : error.message);
      for (const key of Object.keys(values)) closeFailures.set("setting:" + key, message);
      toast(message, true);
      try { take(await api("state")); render(); if (detailKey && $("#detail-dialog").open) renderDetail(); } catch {}
    } finally {
      if (privacy) showCreatorStatus();
    }
  };
  if (privacy) privacySave = privacySave.then(store);
  else displaySave = displaySave.then(store);
}
function setDisplay(values) {
  saveQuietly(values);  // render must already see the latest pending values
  Object.assign(state.settings, values);
  render();
  if (detailKey && $("#detail-dialog").open) renderDetail();
}
function setDetail(level) { setDisplay({detail: level}); }
function setLook(values) { saveQuietly(values); Object.assign(state.settings, values); applyLook(); }
// The MCC counts behind the (i) at the title stay open or closed across reloads.
let showStats = (() => { try { return localStorage.getItem("whfm-stats") === "open"; } catch { return false; } })();
function toggleStats() { showStats = !showStats; try { localStorage.setItem("whfm-stats", showStats ? "open" : "closed"); } catch {} render(); }
// A settings file that could not be used fully: what fell back to its default, and where the old file is kept.
let settingsNoticeClosed = false;
function showSettingsNotice() {
  const problem = state.settings_problem, notice = $("#settings-notice");
  notice.hidden = !problem || settingsNoticeClosed;
  if (notice.hidden) return;
  const labels = {detail: "detail_level", hidden_badges: "badges", card_fields: "card_fields", check_updates: "program_updates", check_pack_updates: "pack_updates"}, unreadable = problem.fields.includes("file");
  const folders = unreadable || problem.fields.some(field => ["mcc_root", "archive_root", "reclaimer_root"].includes(field));
  $("#settings-notice-text").textContent = [unreadable ? t("settings_unreadable") : t("settings_fell_back", {fields: problem.fields.map(field => t(labels[field] || field)).join(", ")}),
    problem.backup ? t("settings_backup", {path: problem.backup}) : "", folders ? t("settings_check_folders") : ""].filter(Boolean).join(" ");
}
function render() {
  Object.assign(state.settings, pendingDisplay);
  indexVersions();
  if (view === "reclaimer" && state.settings.show_reclaimer === false) {
    view = "library"; kind = "all"; folder = null; selection.clear();
  }
  lang = dictionaries[state.settings.language] ? state.settings.language : "en";
  translatePage();
  showSettingsNotice();
  renderUpdates();
  showPackSettings();
  applyLook();
  syncSettingsControls();
  renderPackView();
  const games = [...new Set([...state.entries, ...state.sources].map(item => item.metadata.game).filter(Boolean))].sort();
  const activeGame = games.includes(game) ? game : "all", gameBar = $("#game-filter");
  if (gameBar.dataset.options !== lang + games.join(",")) {  // rebuilt only on change, so keyboard focus stays
    gameBar.innerHTML = ["all", ...games].map(id => `<button type="button" data-game="${escapeHTML(id)}">${escapeHTML(id === "all" ? t("game_all") : gameLabel(id))}</button>`).join("");
    gameBar.dataset.options = lang + games.join(",");
    $$("button", gameBar).forEach(button => button.onclick = () => setGame(button.dataset.game));
  }
  $$("button", gameBar).forEach(button => button.setAttribute("aria-pressed", String(button.dataset.game === activeGame)));
  $(".game-bar").hidden = games.length < 2;  // with one game the buttons would change nothing
  const inGame = item => activeGame === "all" || item.metadata.game === activeGame;
  // Each sidebar entry counts the cards it shows in the chosen game.
  $("#reclaimer-nav").hidden = state.settings.show_reclaimer === false;
  // Playlists in the library only where there are any or Reclaimer is there.
  $("#library-playlist-nav").hidden = !state.reclaimer?.present && !state.entries.some(entry => isPlaylist(entry.metadata));
  for (const area of ["library", "discover", "reclaimer"]) {
    const areaItems = items(area).filter(inGame);
    if (area === "reclaimer") {
      $("#reclaimer-nav .nav-sub").hidden = !areaItems.length;
      if (view === area && !areaItems.length && kind !== "all") { kind = "all"; selection.clear(); }
    }
    $(`[data-count="${area}-all"]`).textContent = areaItems.length;
    ["map", "gametype", "film", "playlist"].forEach(value => {
      const count = $(`[data-count="${area}-${value}"]`);
      if (count) count.textContent = areaItems.filter(item => kindOf(item.metadata) === value).length;
    });
  }
  $$(".nav-item[data-view]").forEach(button => {
    const current = !packView && button.dataset.view === view && button.dataset.kind === kind;
    button.classList.toggle("active", current);
    button.classList.toggle("within", !packView && button.dataset.view === view && button.dataset.kind === "all" && kind !== "all");
    if (current) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  });
  // Library folders: in a type view folder tiles come first, an open folder shows only its entries.
  const folderView = view === "library" && kind !== "all";
  // A chosen label shows its map variants from every folder; an open folder comes back with "All labels".
  const labelFilter = renderLabelFilter(activeGame), labeled = labelFilter !== "all";
  // A past member stays accessible after the folder's allowed games change.
  const occupied = new Set(state.entries.filter(entry => inGame({metadata: entry.metadata})).map(entry => entry.folder_id));
  // A game of which the library holds nothing of this type shows no folders: they would look as if something of it were in them.
  const emptyGame = folderView && activeGame !== "all" && !state.entries.some(entry => kindOf(entry.metadata) === kind && inGame({metadata: entry.metadata}));
  const folderShown = f => !emptyGame && f.kind === kind && (activeGame === "all" || acceptsGame(f, activeGame) || occupied.has(f.id));
  const openFolder = folderView && folder && !labeled ? state.folders.find(f => f.id === folder && folderShown(f)) : null;
  if (!openFolder && !labeled) folder = null;
  // In an open folder the button at the title leads back to its type.
  $("#folder-back").hidden = !openFolder;
  $("#folder-back").textContent = `← ${kindPlural(kind)}`;
  $("#page-title").textContent = openFolder ? openFolder.name : t(`${view}_title`);
  $("#folder-description").textContent = openFolder?.description || "";
  $("#folder-description").hidden = !openFolder?.description;
  $("#folder-tools").hidden = !folderView || !shown(2) || labeled;
  $("#new-folder").hidden = Boolean(openFolder) || emptyGame;
  $("#edit-folder").hidden = $("#delete-folder").hidden = !openFolder;
  // From level 2 the (i) at the title shows the files in MCC against MCC's usual limits.
  $("#stats-toggle").hidden = !shown(2);
  $("#stats-toggle").setAttribute("aria-expanded", String(shown(2) && showStats));
  $("#stats").hidden = !shown(2) || !showStats;
  $(".version").hidden = !shown(3);
  // MCC's limits: 12 films (Temporary only) and 50 map variants per folder. Observed on Windows in September 2026: a 13th film
  // made one film disappear from disk (which one was not checked); with 51 map variants all 51 files stay on disk and
  // MCC's counter shows 50/50 (that MCC then saves no new variants comes from a community guide). Expected, not measured:
  // 50 game types, as map variants.
  // Shown for the chosen game (Halo 3 when all are shown); only Halo 3's limits are known.
  const countedGame = games.length === 1 ? games[0] : activeGame === "all" ? "Halo3" : activeGame;
  $("#stat-installed").innerHTML = [["map", "maps", 50, "map"], ["gametype", "game_types", 50, "game_type"], ["film", "films", 12, "film"]]
    .filter(([kind]) => countedGame === "Halo3" || state.game_counts.temporary[countedGame]?.[kind] !== undefined).map(([kind, label, limit, one]) => {
      const count = shownCount(state.game_counts[kind === "film" ? "temporary" : state.settings.profile]?.[countedGame]?.[kind]);
      return `<span class="stat-count">${count} ${countedGame === "Halo3" ? `<em>/ ${limit}</em>` : ""}<small>${escapeHTML(t(count === 1 && countedGame !== "Halo3" ? one : label))}</small></span>`;
    }).join("");
  $("#stat-game").textContent = games.length > 1 ? `· ${gameLabel(countedGame)}` : "";
  // Private and temporary files are told apart from level 3; sorting and the status filter follow from level 2.
  // Project Reclaimer as a source is a choice in the library only; its own area has no sources to tell apart.
  $('#source-filter option[value="reclaimer"]').hidden = view !== "library";
  $("#source-filter").hidden = !shown(3) || view === "reclaimer";
  if ($("#source-filter").hidden || $("#source-filter").selectedOptions[0]?.hidden) $("#source-filter").value = "all";
  // Sorting: by what (when archived only in the library, films by length, a map where there is one), the direction beside it.
  const minimumRating = renderRatingFilter();
  const sortSelect = $("#sort"), sortOptions = ["name", "created", ...(view === "library" ? ["archived"] : []), ...(kind === "film" ? ["length"] : []),
    ...(!["gametype", "playlist"].includes(kind) ? ["map"] : []), ...(state.settings.show_ratings ? ["rating"] : [])];
  if (sortSelect.dataset.options !== lang + sortOptions) {
    const current = restoring.sort ?? sortSelect.value;
    sortSelect.innerHTML = sortOptions.map(value => `<option value="${value}">${escapeHTML(t(`sort_${value}`))}</option>`).join("");
    sortSelect.dataset.options = lang + sortOptions;
    sortSelect.value = sortOptions.includes(current) ? current : "name";
    if (sortSelect.value !== current) sortDescending = SORTS.name.descending;
  }
  if (!shown(2)) { sortSelect.value = "name"; sortDescending = SORTS.name.descending; }  // neither is shown there
  $(".sort-group").hidden = !shown(2);
  const directionName = t("sort_direction", {direction: t(`sort_${SORTS[sortSelect.value].names[Number(sortDescending)]}`)});
  $("#sort-direction").classList.toggle("descending", sortDescending);
  $("#sort-direction").setAttribute("aria-label", directionName);
  $("#sort-direction").title = directionName;
  // In the library everything is archived, so there the status filter only asks whether the file is in MCC.
  const statusSelect = $("#status-filter"), statusOptions = view === "library"
    ? [["all", "all_statuses"], ["installed", "in_mcc"], ["missing", "not_in_mcc"]]
    : view === "reclaimer" ? [["all", "all_statuses"], ["archived", "archived"], ["new", "not_archived"]]
    : [["all", "all_statuses"], ["installed", "installed"], ["archived", "archived"], ["new", "not_archived"]];
  if (statusSelect.dataset.options !== lang + view) {
    const current = restoring["status-filter"] ?? statusSelect.value;
    statusSelect.innerHTML = statusOptions.map(([value, label]) => `<option value="${value}">${escapeHTML(t(label))}</option>`).join("");
    statusSelect.dataset.options = lang + view;
    statusSelect.value = statusOptions.some(([value]) => value === current) ? current : "all";
  }
  statusSelect.hidden = !shown(2);
  if (!shown(2)) statusSelect.value = "all";
  const query = $("#search").value.trim().toLocaleLowerCase(lang);
  const sourceFilter = $("#source-filter").value, statusFilter = $("#status-filter").value;
  const imageSelect = $("#image-filter");
  imageSelect.hidden = view !== "library";
  const imageFilter = imageSelect.hidden ? "all" : imageSelect.value;
  const acrossFolders = Boolean(query) || labeled || imageFilter !== "all" && !openFolder;
  const all = items().filter(item => inGame(item) && (kind === "all" || kindOf(item.metadata) === kind)), modeSelect = $("#mode-filter");
  // Only the base modes present in this view are offered.
  const modes = [...new Set(all.filter(item => isGametype(item.metadata) && modeOf(item.metadata) != null).map(item => modeOf(item.metadata)))]
    .sort((a, b) => modeName(a).localeCompare(modeName(b), lang));
  const wantedMode = restoring["mode-filter"] ?? modeSelect.value, chosen = modes.map(String).includes(String(wantedMode)) ? String(wantedMode) : "all";
  if (modeSelect.dataset.options !== lang + modes.join(",")) {  // rebuilt only on change, so an open list stays open
    modeSelect.innerHTML = `<option value="all">${escapeHTML(t("all_modes"))}</option>` + modes.map(mode => `<option value="${escapeHTML(String(mode))}">${escapeHTML(modeName(mode))}</option>`).join("");
    modeSelect.dataset.options = lang + modes.join(",");
  }
  modeSelect.value = chosen;
  // Only in the game type view and only with modes to choose from.
  modeSelect.hidden = !shown(2) || kind !== "gametype" || !modes.length;
  const modeFilter = modeSelect.hidden ? "all" : chosen;
  // Filters by map (not for game types, which fit any map) and by creator, offering only the values in this view.
  const offer = (select, values, allLabel, hide) => {
    const current = restoring[select.id] ?? select.value;
    if (select.dataset.options !== lang + values.join("\n")) {
      select.innerHTML = `<option value="all">${escapeHTML(t(allLabel))}</option>` + values.map(value => `<option value="${escapeHTML(value)}">${escapeHTML(value)}</option>`).join("");
      select.dataset.options = lang + values.join("\n");
    }
    select.value = values.includes(current) ? current : "all";
    select.hidden = hide || !shown(2) || !values.length;
    return select.hidden ? "all" : select.value;
  };
  // The values come from what the view shows (area, type, game, open folder), not from search or the other filters.
  const shownHere = item => !(folderView && !acrossFolders && (item.entry?.folder_id || null) !== folder);
  // At the root, folder contents also contribute choices, including creators found only in a folder.
  const here = openFolder && !acrossFolders ? all.filter(shownHere) : all;
  const sorted = values => [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b, lang));
  const mapFilter = offer($("#map-filter"), sorted(here.map(item => cardMap(item.metadata))), "all_maps", ["gametype", "playlist"].includes(kind));
  const creatorFilter = offer($("#creator-filter"), sorted(here.map(item => creatorInfo(item).name)), "all_creators", false);
  // The filters are as wide as their first words need in this language.
  const pen = document.createElement("canvas").getContext("2d");
  pen.font = getComputedStyle(statusSelect).font;
  const words = $$(".filters select").filter(select => !select.hidden).map(select => pen.measureText(select.options[0].text).width);
  $(".filters").style.setProperty("--words", Math.ceil(Math.max(0, ...words)) + "px");
  const showFolders = folderView && !openFolder && !acrossFolders;
  const filterFolders = minimumRating > 0 || [sourceFilter, statusFilter, imageFilter, modeFilter, mapFilter, creatorFilter].some(value => value !== "all");
  const folderMatches = new Map();
  folderLabels = !folderView || acrossFolders;
  const matches = item => {
    if ((item.entry?.rating || 0) < minimumRating) return false;
    if (imageFilter !== "all" && Boolean(cardPicture(item.entry)) !== (imageFilter === "present")) return false;
    if (query) {
      const map = item.metadata.map || {};
      const version = view === "library" && versionIndex.get(item.entry?.id);
      const searchable = [title(item), version?.group?.name, version?.member?.designation, descriptionOf(item.metadata), creatorInfo(item).name, item.entry?.notes, map.file, mapName(item.metadata), map.key && t(map.key), map.key && t(map.key, {}, "en"), ...labelsOf(item.entry).map(label => label.name),
        ...(item.metadata.rotation || []).flatMap(game => [game.map, game.game])].join(" ").toLocaleLowerCase(lang);
      if (!searchable.includes(query)) return false;
    }
    const sources = item.sources.length ? item.sources : item.entry?.sources || [];
    const present = statusFilter !== "all" && (view === "library" ? mccSources(item).length > 0 : installed(item));
    return (!labeled || item.entry?.label_ids.includes(labelFilter)) && (sourceFilter === "all" || sources.some(s => s.source_kind === sourceFilter)) &&
      (statusFilter === "all" || statusFilter === "installed" && present || statusFilter === "missing" && !present ||
       statusFilter === "archived" && archivedInView(item) || statusFilter === "new" && !archivedInView(item)) &&
      (modeFilter === "all" || isGametype(item.metadata) && String(modeOf(item.metadata)) === modeFilter) &&
      (mapFilter === "all" || cardMap(item.metadata) === mapFilter) && (creatorFilter === "all" || creatorInfo(item).name === creatorFilter);
  };
  // One pass. The same item must satisfy all filters. Only directly displayed cards can be selected here.
  visible = all.filter(item => {
    const id = showFolders && item.entry?.folder_id, direct = shownHere(item);
    if ((!direct && !id) || !matches(item)) return false;
    if (id) {
      if (!folderMatches.has(id)) folderMatches.set(id, []);
      folderMatches.get(id).push(item);
    }
    return direct;
  });
  const folders = showFolders ? state.folders.filter(f => folderShown(f) && (!filterFolders || folderMatches.has(f.id))) : [];
  const sortValue = SORTS[sortSelect.value].value, direction = sortDescending ? -1 : 1;
  visible = visible.map(item => ({item, value: sortValue(item), name: title(item)})).sort((a, b) => {
    const none = Number(a.value == null) - Number(b.value == null);  // without a value: at the end in both directions
    const order = a.value == null || b.value == null ? 0 : typeof a.value === "string" ? a.value.localeCompare(b.value, lang) : a.value - b.value;
    return none || order * direction || a.name.localeCompare(b.name, lang);
  }).map(({item}) => item);
  // Selecting belongs to archiving from MCC on every level; in the library it serves folders and deleting, from level 2.
  if (view === "library" && !shown(2)) selection.clear();
  const availableKeys = new Set(items().map(item => item.key));
  selection = new Set([...selection].filter(key => availableKeys.has(key)));
  $("#results-count").textContent = shown(2) ? counted("results", visible.length) : "";
  const hiddenCount = selection.size - visible.filter(item => selection.has(item.key)).length;
  const hiddenText = hiddenCount ? ` · ${t("version_hidden")} (${hiddenCount})` : "";
  $("#selection-count").textContent = t("selected", {count: selection.size}) + hiddenText;
  $("#selection-tools").hidden = !visible.length && !selection.size || view === "library" && !shown(2);
  $("#selection-bar").hidden = Boolean(packView) || $("#selection-tools").hidden || !selection.size;
  // Count each variant once, including a newly available original without trailing data.
  const toArchive = items().filter(item => selection.has(item.key) && toArchiveSources(item).length);
  $("#archive-selected").hidden = !originView() || !toArchive.length;
  $("#mcc-delete-selected").hidden = !originView() || !selection.size;
  $("#export-selected").hidden = view !== "library" || !selection.size;
  $("#delete-selected").hidden = view !== "library" || !selection.size;
  $("#delete-selected").textContent = counted("selection_delete_library", selection.size);
  $("#archive-selected").textContent = counted("selection_archive", toArchive.length);
  // Everything shown that the library holds, at once and without a question; the service checks each file.
  const archivedItems = view === "discover" && shown(2) ? visible.filter(item => archivedSources(item).length) : [];
  $("#delete-archived").hidden = !archivedItems.length;
  $("#delete-archived").textContent = counted("delete_archived", archivedItems.length);
  $("#mcc-delete-selected").textContent = counted(view === "reclaimer" ? "selection_delete_reclaimer" : "selection_delete_mcc", selection.size);
  const maps = selectedMaps();
  $("#group-selected").hidden = maps.length < 2 && !matchingGroups(maps).length;
  $("#label-selected").hidden = view !== "library" || !items().some(item => selection.has(item.key) && canBeLabeled(item));
  renderBatchTarget();
  const moveSelect = $("#move-selected"), moving = items().filter(item => selection.has(item.key));
  moveSelect.hidden = !folderView || !selection.size;
  moveSelect.innerHTML = `<option value="">${escapeHTML(t("move_to_folder"))}</option><option value="-">${escapeHTML(t("no_folder"))}</option>` +
    state.folders.filter(f => f.kind === kind && acceptsItems(f, moving)).map(entryFolder => `<option value="${entryFolder.id}">${escapeHTML(entryFolder.name)}</option>`).join("");
  $("#select-all").textContent = t(selection.size && visible.every(item => selection.has(item.key)) ? "clear_selection" : "select_all");
  renderGallery(folders.map(entryFolder => folderTile(entryFolder, folderMatches.get(entryFolder.id) || [])).join(""));
  placeSelectionBar();
  $$(".card-open").forEach(button => button.addEventListener("click", () => openDetail(button.dataset.key)));
  $$(".folder-open").forEach(button => button.addEventListener("click", () => openFolderView(button.dataset.folder)));
  $$(".card-check[data-key]").forEach(input => input.addEventListener("change", () => { input.checked ? selection.add(input.dataset.key) : selection.delete(input.dataset.key); render(); }));
  // Cards can be dragged onto a folder tile, a group with the versions it shows; a selected card or group takes the whole selection along.
  $$(".card[draggable=true]").forEach(element => element.addEventListener("dragstart", event => {
    const keys = (element.dataset.keys || element.dataset.key).split(" ");
    const ids = entryIds(keys.every(key => selection.has(key)) ? selection : new Set(keys));
    dragged = {ids, data: JSON.stringify([state.archive, Date.now(), ...ids])};
    event.dataTransfer.setData("application/x-whfm-entries", dragged.data);
    event.dataTransfer.effectAllowed = "move";
  }));
  $$(".card[draggable=true]").forEach(element => element.addEventListener("dragend", () => { dragged = {ids: [], data: ""}; }));
  const targets = new Map(folders.map(f => [f.id, f]));
  const entries = new Map(state.entries.map(entry => [entry.id, entry]));
  $$(".folder-card").forEach(tile => {
    const target = targets.get(tile.dataset.folder);
    const allowed = () => target && dragged.ids.length && dragged.ids.every(id => {
      const entry = entries.get(id);
      return entry && kindOf(entry.metadata) === target.kind && acceptsGame(target, entry.metadata.game);
    });
    tile.addEventListener("dragover", event => {
      if (!event.dataTransfer.types.includes("application/x-whfm-entries") || !allowed()) return;
      event.preventDefault();
      tile.classList.add("drop-target");
    });
    tile.addEventListener("dragleave", () => tile.classList.remove("drop-target"));
    tile.addEventListener("drop", event => {
      event.preventDefault();
      tile.classList.remove("drop-target");
      // Only what was dragged in this window: what comes from another one has other data, also after an own drag that was given up.
      if (allowed() && event.dataTransfer.getData("application/x-whfm-entries") === dragged.data) moveEntries(dragged.ids, tile.dataset.folder);
    });
  });
  $("#empty").hidden = visible.length > 0 || folders.length > 0;
  const filtered = query || (games.length > 1 && activeGame !== "all") || labeled || filterFolders;
  $("#clear-filters").hidden = !filtered;
  const reason = filtered ? "search" : openFolder ? "folder" : view === "library" ? "library" : "sources";
  $("#empty-title").textContent = t(reason === "folder" ? "empty_folder_title" : `empty_${reason}_title`);
  const emptyText = reason === "sources" ? t("empty_sources_description") : "";
  $("#empty-description").textContent = emptyText;
  $("#empty-description").hidden = !emptyText;
  $("#empty-action").textContent = t(reason === "search" ? "clear_filters" : reason === "folder" ? "back" : reason === "library" ? "discover" : "settings");
  $("#empty-import").hidden = reason !== "library";
  $("#empty-action").onclick = reason === "search" ? resetFileFilters : reason === "folder" ? () => openFolderView(null) : reason === "library" ? () => changeView("discover", kind) : openSettings;
  const messages = [];
  if (state.warnings.some(w => w.code === "mcc_missing")) messages.push(escapeHTML(t("error_mcc_missing")));
  if (state.merge_problem) messages.push(escapeHTML(t("merge_problem", {reason: state.merge_problem})));
  // Unreadable files are counted on every level; their paths follow from level 3.
  const fileWarnings = state.warnings.filter(w => !["mcc_missing", "unlisted_original", "recovered_backup", "unverified_part", "repair_unreadable"].includes(w.code));
  const repairs = state.warnings.filter(w => w.code === "repair_unreadable");
  if (repairs.length) messages.push(`<details><summary>${escapeHTML(t("repair_files_unverified"))} (${repairs.length})</summary><ul>${repairs.map(w => `<li>${escapeHTML(w.path)}</li>`).join("")}</ul></details>`);
  const parts = state.warnings.filter(w => w.code === "unverified_part");
  if (parts.length) messages.push(`<details><summary>${escapeHTML(t("unverified_parts"))} (${parts.length})</summary><ul>${parts.map(w => `<li>${escapeHTML(w.path)}</li>`).join("")}</ul></details>`);
  const unlisted = state.warnings.filter(w => w.code === "unlisted_original");
  const backups = state.warnings.filter(w => w.code === "recovered_backup");
  if (backups.length) messages.push(`<details><summary>${escapeHTML(t("repair_backups"))}</summary><ul>${backups.map(w => `<li>${escapeHTML(w.path)}</li>`).join("")}</ul></details>`);
  if (fileWarnings.length && !shown(3)) messages.push(escapeHTML(counted("warnings", fileWarnings.length)));
  else if (fileWarnings.length) messages.push(`<details><summary>${escapeHTML(counted("warnings", fileWarnings.length))}</summary><ul>${fileWarnings.map(w => `<li>${escapeHTML(w.path)}</li>`).join("")}</ul></details>`);
  // What a broken-off import left in the library without an entry: nothing is wrong with these files, their window lists them.
  if (view === "library" && unlisted.length) messages.push(`<button id="unlisted-files" type="button" class="text-button">${escapeHTML(`${t("unlisted_files")} (${unlisted.length})`)}</button>`);
  $("#warnings").hidden = !messages.length;
  // Untouched base maps are only counted, on level 5, as a plain line apart from the warnings.
  $("#skipped").hidden = !(view === "discover" && shown(5) && state.skipped);  // they are MCC files
  $("#skipped-text").textContent = counted("skipped", state.skipped);
  $("#warnings").innerHTML = messages.map(message => `<div>${message}</div>`).join("");
  if ($("#unlisted-files")) $("#unlisted-files").onclick = openFiles;
  showCreatorStatus();
  showTransferStatus();
  if ($("#files-dialog").open && filesShown !== listedFiles()) renderFiles();
}
// A folder shows its cover, up to four of its members’ pictures or its icon. Its color, if
// it has one, colors the icon and the frame.
function folderTile(entryFolder, members) {
  const shots = members.map(item => cardPicture(item.entry)).filter(Boolean).slice(0, 4);
  const visual = entryFolder.cover_id
    ? `<div class="folder-mosaic mosaic-1"><img class="folder-cover" src="${folderImageURL(entryFolder.cover_id)}" alt="" draggable="false" loading="lazy"></div><span class="folder-mark">${FOLDER_ICON}</span>`
    : shots.length
    ? `<div class="folder-mosaic mosaic-${shots.length}">${shots.map(shot => picture(shot, ["480", "960"], shots.length > 1 ? "(max-width: 760px) 50vw, 180px" : "(max-width: 760px) calc(100vw - 40px), 360px", "480", 'alt="" loading="lazy" decoding="async"')).join("")}</div><span class="folder-mark">${FOLDER_ICON}</span>`
    : `<span class="folder-icon">${FOLDER_ICON}</span>${members.length ? "" : `<span class="folder-empty">${escapeHTML(t("folder_empty"))}</span>`}`;
  const color = entryFolder.color ? ` style="--folder-color:var(--folder-${entryFolder.color})"` : "";
  return `<article class="card folder-card${entryFolder.color ? " colored" : ""}" data-folder="${entryFolder.id}"${color}><button class="folder-open" data-folder="${entryFolder.id}" aria-label="${escapeHTML(entryFolder.name)}">
      <div class="card-visual folder-visual">${visual}</div>
      <div class="card-body"><span class="card-kind">${escapeHTML(t("folder"))}</span><h3>${escapeHTML(entryFolder.name)}</h3>${entryFolder.description ? `<p>${escapeHTML(entryFolder.description)}</p>` : ""}${members.length || entryFolder.cover_id ? `<div class="card-meta"><span>${escapeHTML(counted("folder_items", members.length))}</span></div>` : ""}</div>
    </button></article>`;
}
// Cards never say "unknown": a missing value is left out, on level 5 it shows as "-". In the settings a card is a sample:
// it does not open, and its places are buttons that choose the field.
function card(item, {sample = false} = {}) {
  const name = escapeHTML(title(item)), shot = cardPicture(item.entry), meta = item.metadata, kind = kindOf(meta);
  // An entry that lives in Reclaimer only carries the Reclaimer badge, no "Installed".
  const isInstalled = installed(item) && !reclaimerOnly(item.entry), entryFolder = folderLabels && !sample ? folderOf(item) : null;
  // Up to level 2 the status "Installed"; from level 3 one badge per place where the file lies, the chosen profile
  // marked like "Installed". Films always lie in Temporary, their badge stays "In MCC".
  // Each kind of badge can be switched off in the settings.
  const hidden = new Set(state.settings.hidden_badges || []);
  const places = shown(3) && !isFilm(meta) ? placesOf(mccSources(item)).filter(place => !hidden.has(place.temporary ? "temporary" : "profiles")) : null;
  const reclaimerBadge = view !== "reclaimer" && !sample && (reclaimerSources(item).length || reclaimerOnly(item.entry)) && !hidden.has("reclaimer")
    ? `<span class="badge neutral">${escapeHTML(t("badge_reclaimer"))}</span>` : "";
  const status = places ? places.map(place => `<span class="badge${place.chosen ? "" : " temp"}">${escapeHTML(place.label)}</span>`).join("")
    : isInstalled && !hidden.has("installed") ? `<span class="badge">${escapeHTML(t(isFilm(meta) ? "in_mcc_short" : "installed"))}</span>` : "";
  // A film's MCC summary repeats title and map; the card shows it from level 3.
  const description = (isFilm(meta) && !shown(3) ? "" : descriptionOf(meta)) || (shown(5) ? "-" : "");
  const size = isFilm(meta) && shown(3) ? fileSize(meta, meta.size) : "";
  // The three places keep their room when empty, so cards keep their shape and a place can be right-clicked.
  const fields = isPlaylist(meta) ? {a: "none", b: "none", c: "none"} : Object.fromEntries(PLACES.map(place => [place, placeField(kind, place, meta, sample)]));
  const placeHTML = (place, className) => {
    const key = fields[place], text = fieldText(item, key), date = key !== "none" && FIELDS[key].time ? " is-date" : "";
    if (!sample) {
      const shownText = text ?? (shown(5) && key !== "none" ? "-" : "");
      if (!shownText && !shown(5)) return "";  // below level 5 an empty place takes no room, as on 0.16.0
      return `<span class="${className} card-slot${date}${shownText ? "" : " place-empty"}" data-slot="${place}">${escapeHTML(shownText)}</span>`;
    }
    const label = fieldName(key);
    return `<button type="button" class="${className} card-slot${date}${text ? "" : " placeholder"}" data-kind="${kind}" data-slot="${place}" aria-haspopup="menu" aria-label="${escapeHTML(`${t(`card_place_${place}`)}: ${label}`)}">${escapeHTML(text || label)}</button>`;
  };
  const saved = isPlaylist(meta) ? when(lastSaved(item), 3) : "";
  const footer = isPlaylist(meta) ? (saved ? `<span class="card-date card-slot is-date" data-slot="c">${escapeHTML(saved)}</span>` : "")
    : placeHTML("b", "card-creator") + placeHTML("c", "card-date");
  // Two dates keep their full width; when they do not fit side by side, the bottom line wraps (C to the right below).
  const twoDates = ["b", "c"].every(place => fields[place] !== "none" && FIELDS[fields[place]].time);
  const kindText = escapeHTML(kindLine(meta, Object.values(fields).includes("film_length"), state.settings.card_type_labels?.[kind] !== false, true));
  const typeLine = sample
    ? `<button type="button" class="card-kind" data-kind="${kind}" data-slot="kind" aria-haspopup="menu" aria-label="${escapeHTML(t("card_type_label"))}">${kindText}</button>`
    : `<span class="card-kind" data-slot="kind">${kindText}</span>`;
  // Each card's picture has a slightly different hue from its content, or one hue for all in the settings.
  const hue = state.settings.tile_colors === "uniform" ? 100 : parseInt(item.metadata.digest.slice(0, 2), 16) % 100 + 60;
  const rated = state.settings.show_ratings && item.entry?.rating;
  const body = `<div class="card-visual" style="--hue:${hue}">${shot ? picture(shot, ["480", "960"], "(max-width: 760px) calc(100vw - 40px), 360px", "480", 'alt="" loading="lazy" decoding="async"') : ""}
        <div class="card-badges">${status}${reclaimerBadge}${originView() && (sample ? item.entry : isArchived(item)) && !hidden.has("archived") ? `<span class="badge neutral">${escapeHTML(t(!sample && archiveScope(item).some(s => s.archive_upgrade) ? "archive_plain" : !sample && archiveScope(item).some(s => s.archive_cleanup) ? "archive_cleanup" : "archived"))}</span>` : ""}${entryFolder && !hidden.has("folder") ? `<span class="badge folder">${FOLDER_ICON}${escapeHTML(entryFolder.name)}</span>` : ""}${sample || hidden.has("labels") || !shown(2) ? "" : labelBadges(item.entry, 2)}</div>
        ${rated ? `<span class="card-rating" title="${escapeHTML(ratingText(rated))}">${stars(rated)}</span>` : ""}
      </div><div class="card-body"><div class="card-kind-line">${typeLine}${size ? `<span class="card-size">${escapeHTML(size)}</span>` : ""}</div>${placeHTML("a", "card-map")}<h3>${escapeHTML(shownTitle(item))}</h3>${description ? `<p>${escapeHTML(description)}</p>` : ""}${footer ? `<div class="card-meta${twoDates ? " two-dates" : ""}">${footer}</div>` : ""}</div>`;
  if (sample) return `<article class="card card-sample-card" data-kind="${kind}"><div class="card-sample-open">${body}</div></article>`;
  return `<article class="card ${selection.has(item.key) ? "selected" : ""}" data-key="${item.key}" data-kind="${kind}" draggable="${view === "library"}">
    ${originView() || item.entry && shown(2) ? `<label class="card-check-area"><input class="card-check" type="checkbox" data-key="${item.key}" aria-label="${escapeHTML(t("select_variant", {name: title(item)}))}" ${selection.has(item.key) ? "checked" : ""}></label>` : ""}
    <button class="card-open" data-key="${item.key}" aria-label="${name}${rated ? `, ${escapeHTML(ratingText(rated))}` : ""}">
      ${body}
    </button></article>`;
}
// What the list can be sorted by: the value, the direction it starts with, and the names of both directions (ascending,
// descending). Each compares one kind of date only: created is the date in the file (a playlist has only the file's own).
const dateNumber = value => value ? Date.parse(value) : null;
const SORTS = {
  rating: {value: item => item.entry?.rating ?? null, descending: true, names: ["worst", "best"]},
  name: {value: title, descending: false, names: ["az", "za"]},
  created: {value: item => dateNumber(isPlaylist(item.metadata) ? lastSaved(item) : item.metadata.variant_date), descending: true, names: ["oldest", "newest"]},
  archived: {value: item => dateNumber(item.entry?.archived_at), descending: true, names: ["oldest", "newest"]},
  length: {value: item => item.metadata.length_seconds ?? null, descending: true, names: ["shortest", "longest"]},
  map: {value: item => cardMap(item.metadata) || null, descending: false, names: ["az", "za"]},
};
let sortDescending = false;
// Up to 0.19.4 the list held both directions, and its date was the archive date in the library.
function rememberedSort(stored) {
  const old = {name_desc: ["name", true], date: [view === "library" ? "archived" : "created", true], date_asc: [view === "library" ? "archived" : "created", false]}[stored?.sort];
  if (old) return old;
  if (!SORTS[stored?.sort]) return null;
  return [stored.sort, ["asc", "desc"].includes(stored["sort-direction"]) ? stored["sort-direction"] === "desc" : SORTS[stored.sort].descending];
}
function starNumber(value) { return (value / 2).toLocaleString(lang); }
function ratingText(value) { return value ? t("rating_value", {value: starNumber(value)}) : t("unrated"); }
function renderRatingFilter() {
  const select = $("#rating-filter"), wanted = restoring[select.id] ?? select.value;
  if (!state.settings.show_ratings && select.dataset.enabled !== "false") forgetRatingFilters();
  select.dataset.enabled = String(state.settings.show_ratings);
  select.hidden = !state.settings.show_ratings || !shown(2);
  // A half star already given can still be found when new ratings must be whole.
  const halves = state.settings.half_stars || state.entries.some(entry => entry.rating % 2);
  if (select.dataset.options !== lang + halves) {
    select.replaceChildren(new Option(t("all_ratings"), "all"));
    const step = halves ? 1 : 2;
    for (let value = step; value <= 10; value += step) select.add(new Option(t("min_rating", {value: starNumber(value)}), value));
    select.dataset.options = lang + halves;
  }
  select.value = !select.hidden && [...select.options].some(option => option.value === wanted) ? wanted : "all";
  return Number(select.value) || 0;
}
// Switching off ratings clears only these two choices, including the ones in other views.
function forgetRatingFilters() {
  const memory = filterMemory();
  let changed = false;
  for (const filters of Object.values(memory)) {
    if (filters?.sort === "rating") {
      filters.sort = "name";
      filters["sort-direction"] = "asc";
      changed = true;
    }
    if (filters?.["rating-filter"] && filters["rating-filter"] !== "all") {
      filters["rating-filter"] = "all";
      changed = true;
    }
  }
  if (changed) try { localStorage.setItem("whfm-filters", JSON.stringify(memory)); } catch {}
}
// A label filters the library. Only lists offer the actions for MCC. The tick shows what was clicked until that is saved.
const pendingLists = new Map();
function renderLabelFilter(activeGame) {
  const counts = new Map();
  for (const entry of state.entries) {
    if ((activeGame !== "all" && entry.metadata.game !== activeGame) || (kind !== "all" && entry.metadata.kind !== kind)) continue;
    for (const id of entry.label_ids || []) counts.set(id, (counts.get(id) || 0) + 1);
  }
  const select = $("#label-filter"), wanted = restoring["label-filter"] ?? select.value;
  const options = JSON.stringify([lang, kind, activeGame, state.labels, [...counts]]);
  if (select.dataset.options !== options) {
    select.innerHTML = `<option value="all">${escapeHTML(t("all_labels"))}</option>` + state.labels.map(label => `<option value="${label.id}">${escapeHTML(`${label.name} (${counts.get(label.id) || 0})`)}</option>`).join("");
    select.dataset.options = options;
  }
  select.hidden = view !== "library" || !["all", "map", "gametype"].includes(kind) || !shown(2) || !state.labels.length;
  const chosen = select.hidden ? null : state.labels.find(label => label.id === wanted);
  select.value = chosen ? wanted : "all";
  $("#list-tools").hidden = !chosen;
  $("#label-as-list").closest("label").hidden = kind === "gametype" || !chosen?.map_count && !chosen?.as_list;  // only maps go into MCC as a list
  $("#label-as-list").checked = Boolean((pendingLists.get(chosen?.id) || chosen)?.as_list);
  $("#list-install").hidden = kind === "gametype" || !state.profiles.length || !chosen?.map_count || !chosen.as_list;
  $("#list-switch").hidden = $("#list-install").hidden || !state.labels.some(other => other.as_list && other.map_count && other.id !== chosen.id);
  $("#list-remove").hidden = kind === "gametype" || !chosen?.as_list || !listProfiles(chosen).length;
  return select.value;
}
// The profiles in which something of a list lies, as the last reading found it.
function listProfiles(label) {
  const maps = new Set(state.entries.filter(entry => entry.metadata.kind === "map" && entry.label_ids.includes(label.id)).map(entry => entry.digest));
  const found = new Set(state.sources.filter(source => source.source_kind === "local" && maps.has(source.metadata.digest)).map(source => source.profile));
  return state.profiles.filter(profile => found.has(profile));
}
// An entry's labels as badges; on a card two at most and how many more there are.
function labelIcon(label) {
  return label.as_list ? `<svg class="list-icon" role="img" aria-label="${escapeHTML(t("label_as_list"))}" viewBox="0 0 16 16" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M2 3h.4M6 3h8M2 8h.4M6 8h8M2 13h.4M6 13h8"/></svg>` : "";
}
function labelBadges(entry, most = Infinity) {
  const labels = labelsOf(entry), rest = labels.slice(most);
  return labels.slice(0, most).map(label => `<span class="badge label">${labelIcon(label)}${escapeHTML(label.name)}</span>`).join("") +
    (rest.length ? `<span class="badge label" title="${escapeHTML(rest.map(label => label.name).join(", "))}">+${rest.length}</span>` : "");
}
// Sorting and the filters are remembered per view (area and type) in this browser only; the search is not. A value that
// a list only offers once it is built (maps, creators, modes) is handed to render() and applied there.
const FILTER_IDS = ["source-filter", "status-filter", "mode-filter", "map-filter", "creator-filter", "label-filter", "rating-filter", "image-filter", "sort"];
let restoring = {};
function filterMemory() {  // anything but an object (a damaged or foreign value) is dropped
  try {
    const memory = JSON.parse(localStorage.getItem("whfm-filters"));
    return memory && typeof memory === "object" && !Array.isArray(memory) ? memory : {};
  } catch { return {}; }
}
function rememberFilters() {
  const memory = filterMemory();
  memory[`${view}:${kind}`] = {...Object.fromEntries(FILTER_IDS.map(id => [id, $("#" + id).value])), "sort-direction": sortDescending ? "desc" : "asc"};
  try { localStorage.setItem("whfm-filters", JSON.stringify(memory)); } catch {}
}
function restoreFilters() {
  $("#search").value = "";
  const stored = filterMemory()[`${view}:${kind}`];
  restoring = Object.fromEntries(FILTER_IDS.filter(id => id !== "sort" && typeof stored?.[id] === "string").map(id => [id, stored[id]]));
  const sorted = rememberedSort(stored);
  if (sorted) [restoring.sort, sortDescending] = sorted;
  FILTER_IDS.forEach(id => {
    const select = $("#" + id), value = restoring[id] ?? (id === "sort" ? select.value : "all");
    if ([...select.options].some(option => option.value === value)) select.value = value;
    else if (id !== "sort") select.value = "all";
  });
  render();
  restoring = {};
}
function resetFileFilters() {
  rememberGame("all");
  clearFilters();
  $("#search").focus();
}
function clearFilters() {
  $("#search").value = "";
  restoring = {};
  FILTER_IDS.filter(id => id !== "sort").forEach(id => { $("#" + id).value = "all"; });
  render();
  rememberFilters();
}
// The floating selection bar lines up with the content column, whatever the sidebar and screen width; while it shows,
// the content gets room for it below, so that the last cards can be scrolled above it.
function placeSelectionBar() {
  const bar = $("#selection-bar"), main = $("main");
  main.style.paddingBottom = "";
  document.body.style.removeProperty("--selection-space");
  if (bar.hidden) return;
  const box = main.getBoundingClientRect(), style = getComputedStyle(main);
  const left = box.left + parseFloat(style.paddingLeft), width = box.width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  bar.style.left = `${left}px`;
  bar.style.width = `${width}px`;
  main.style.paddingBottom = `${Math.max(parseFloat(style.paddingBottom), bar.offsetHeight + 32)}px`;
  document.body.style.setProperty("--selection-space", `${bar.offsetHeight + 16}px`);
}
function changeView(next, nextKind = "all") {
  packView = null;
  view = next; kind = nextKind; folder = null; selection.clear();
  if (state) { restoreFilters(); revealNav(); }  // before that the click only decides what the page shows first
}
function openFolderView(id) { folder = id; selection.clear(); restoreFilters(); window.scrollTo(0, 0); }
function moveEntries(ids, folderId) {
  if (ids.length) action(() => api("folder/move", {entry_ids: ids, folder_id: folderId || null}), "moved_done").then(done => {
    if (done) ids.forEach(id => selection.delete(`entry:${id}`));
    render();
  });
}
async function deleteFolder() {
  const current = state.folders.find(item => item.id === folder), archive = state.archive;
  if (!current || !await ask(t("folder_delete_confirm", {name: current.name}), {ok: t("delete_folder"), danger: true})) return;
  if (await action(() => api("folder/delete", {archive, folder_id: current.id, revision: current.revision}), "folder_deleted")) openFolderView(null);
}
// Deleting from the library cannot be undone; the files in MCC stay. An import that was never finished can leave a folder
// nobody can account for: it is named after one deletion, not after each.
const toldFolders = new Set();
async function deleteEntries(ids) {
  const archive = state.archive, revisions = Object.fromEntries(state.entries.filter(entry => ids.includes(entry.id)).map(entry => [entry.id, entry.revision]));
  const targets = items("library").filter(item => ids.includes(item.entry.id));
  const {title: name, hidden} = namedTargets(targets);
  const pending = targets.filter(item => item.entry.pending_copies > 0)
    .sort((a, b) => Number(Boolean(mccSources(a).length)) - Number(Boolean(mccSources(b).length)));
  const warning = pending.length ? [
    t("delete_pending_copies"),
    ...pending.map(item => [title(item), gameLabel(item.metadata.game || "Halo3"),
      t(!state.scan_failed && mccSources(item).length ? "in_mcc" : state.scan_failed ? "unknown" : "not_in_mcc")].join(" · ") +
      (isArchived(item) ? "" : "\n" + t("archive_pending_only"))),
    t("archive_pending_copies", {count: pending.reduce((total, item) => total + item.entry.pending_copies, 0)})
  ].join("\n") : "";
  const mcc = !state.scan_failed && targets.some(item => mccSources(item).length) ? t("delete_existing_mcc") : "";
  if (!ids.length || !await ask([warning, ids.length === 1 ? t("delete_confirm") : t("delete_confirm_many", {count: ids.length}), mcc, hidden].filter(Boolean).join("\n\n"),
    {ok: t("delete_from_library"), danger: true, title: name})) return;
  if (!await confirmManyDeletes(ids.length)) return;
  const scope = JSON.stringify(["entry/delete", archive, [...ids].sort()]);
  const result = await action(() => api("entry/delete", {archive, entry_ids: ids, revisions}), null,
    (message, error) => toast(message, true, 9500, error.code === "delete_changed" ? scope : ""));
  if (!result) return;
  toasts = toasts.filter(one => one.scope !== scope);
  selection.clear();
  render();
  const {kept = []} = result, unchecked = (result.unchecked || []).filter(path => !toldFolders.has(path));
  unchecked.filter(path => /[\\/]\.whfm-import-[0-9a-f]{32}$/.test(path)).forEach(path => toldFolders.add(path));
  const others = result.other_files || [], backups = result.repair_backups || [];
  if (kept.length || unchecked.length || others.length || backups.length) toast([...kept.length ? [counted("delete_kept", kept.length), ...kept] : [], ...unchecked.length ? [t("delete_unchecked"), ...unchecked] : [],
    ...others.length ? [t("delete_other_files"), ...others] : [],
    ...backups.length ? [t("repair_backups"), ...backups] : []].join("\n"), true, 15000);
  else toast(t("deleted_done"));
}
// which: the path of one file, or an entry_id: then the service chooses one that it can read, first an archived original.
async function revealFile(which) {
  try { await api("reveal", which); } catch (error) { toast(error.message, true); }
}
// In the narrow layout the navigation is one scrolling row; the chosen entry is scrolled into sight.
function revealNav() {
  const nav = $(".sidebar nav"), button = $(".nav-item.active", nav);
  if (!button || nav.scrollWidth <= nav.clientWidth) return;
  const box = button.getBoundingClientRect(), frame = nav.getBoundingClientRect();
  if (box.left < frame.left || box.right > frame.right) nav.scrollLeft += box.left - frame.left - 12;
}
function isArchived(item) { return (item.entry?.originals || []).some(original => original.present); }
function archiveScope(item) {
  const source = $("#source-filter").value;
  return view !== "discover" || source === "all" ? item.sources : item.sources.filter(s => s.source_kind === source);
}
function archivedInView(item) {
  return isArchived(item) && (view !== "discover" || !archiveScope(item).some(s => s.archive_upgrade));
}
function toArchiveSources(item) {
  const sources = archiveScope(item);
  return isArchived(item) ? sources.filter(source => source.archive_upgrade || source.archive_cleanup) : sources;
}
// The MCC files of an archived variant, only those of the chosen source when the source filter is set.
function archivedSources(item) {
  if (!isArchived(item) || $("#status-filter").value === "new") return [];
  return archiveScope(item).filter(file => file.source_kind !== "reclaimer" && !file.archive_upgrade);
}
async function deleteArchived() {
  const files = visible.flatMap(archivedSources);
  const result = files.length && await action(() => api("mcc/delete-archived", {source_ids: files.map(source => source.id)}));
  if (!result) return;
  selection.clear(); render();
  if (result.failed.length || result.stayed) deletedMessage(files, result);
  else toast(t("in_trash", {files: counted("file_count", result.moved.length)}));
}
// Upgrades already have an archive copy. Only a receipt can confirm the requested new one.
const archiving = new Map();
function settleArchived(done = []) {
  const there = new Set(state.entries.filter(entry => entry.originals.some(original => original.present)).flatMap(entry => [`entry:${entry.id}`, `source:${entry.digest}`]));
  for (const [id, {key, upgrade, entryId}] of archiving) {
    if (!done.includes(id) && (upgrade || !there.has(key))) continue;
    if (!entryId || !state.entries.some(entry => entry.id === entryId && entry.archive_cleanup)) selection.delete(key);
    archiving.delete(id);
  }
}
async function archiveSelected(only = null) {
  const selected = only ? [only] : items().filter(item => selection.has(item.key));
  const chosen = selected.flatMap(item => toArchiveSources(item).map(source =>
    [source.id, {key: item.key, upgrade: source.archive_upgrade || source.archive_cleanup, film: isFilm(source.metadata),
      entryId: item.entry?.id}]));
  if (!chosen.length) return;
  for (const [id, pending] of chosen) if (selection.has(pending.key)) archiving.set(id, pending);
  const result = await fileAction(() => api("archive", {source_ids: chosen.map(([id]) => id)}), "archived_done", undefined,
    selected.filter(item => item.entry?.archive_cleanup).map(item => item.entry.id));
  if (result && result.state === null) {
    // A brand new entry cannot have an older padded copy to clean up. Its receipt is final.
    // For upgrades, retain the receipt until a fresh inventory tells us whether cleanup is still due.
    const ready = [];
    for (const id of result.archived_sources || []) {
      const pending = archiving.get(id);
      if (pending?.entryId) pending.receipt = state.archive;
      else ready.push(id);
    }
    settleArchived(ready);
    render();
    return;
  }
  if (result) settleArchived(result.archived_sources);
  else chosen.forEach(([id]) => archiving.delete(id));
  render();
}
function stars(value) {
  return [2, 4, 6, 8, 10].map(end => `<span aria-hidden="true" class="star" style="--empty:${Math.max(0, Math.min(2, end - value)) * 50}%"></span>`).join("");
}
function ratingControls() {
  const help = [state.settings.half_stars ? t("half_help") : "", t("rating_keys")].filter(Boolean).join(" ");
  return `<div class="rating-row">
    <div id="rating-stars" role="slider" tabindex="0" aria-label="${escapeHTML(t("sort_rating"))}" aria-valuemin="0" aria-valuemax="5" aria-describedby="rating-help"></div>
    <span id="rating-value"></span>
    <button class="button secondary small" type="button" id="remove-rating">${escapeHTML(t("remove_rating"))}</button>
    <span id="rating-help" hidden>${escapeHTML(help)}</span>
    <span id="rating-error" role="alert"></span></div>`;
}
// Handle quick key repeats in order, even while the preceding value is still being saved. Each has its own object: one that
// fails does not take a later one with it, not even one of the same value.
// Keep the slider in place so the focus, scroll position and unsaved form fields stay where they were.
const pendingRatings = new Map();
let ratingSave = Promise.resolve();
function bindRating(entry) {
  const archive = state.archive, slider = $("#rating-stars"), clear = $("#remove-rating"), step = state.settings.half_stars ? 1 : 2;
  const key = JSON.stringify([archive, entry.id, entry.archived_at]), here = () => state.entries.find(item => item.id === entry.id && item.archived_at === entry.archived_at);
  const current = () => pendingRatings.has(key) ? pendingRatings.get(key).value : currentItem()?.entry?.rating;
  function show(value) {
    slider.innerHTML = stars(value || 0);
    slider.setAttribute("aria-valuenow", (value || 0) / 2);
    slider.setAttribute("aria-valuetext", ratingText(value));
    $("#rating-value").textContent = ratingText(value);
    clear.hidden = !value;
  }
  function change(value) {
    if (value === current()) return;
    $("#rating-error").textContent = "";
    const mine = {value};
    pendingRatings.set(key, mine);
    show(value);
    ratingSave = ratingSave.then(async () => {
      if (pendingRatings.get(key) !== mine) return;
      await displaySave;
      try {
        if (archive === state.archive && !here()) return;  // deleted meanwhile; archived again it is another one
        const saved = await api("entry/rating", {archive, entry_id: entry.id, archived_at: entry.archived_at, rating: value});
        closeFailures.delete("rating:" + key);
        if (archive !== state.archive) return;
        changed(saved, key, () => { if (here()) here().rating = saved.rating; });
        if (openEntry()?.id === entry.id && $("#rating-error")) $("#rating-error").textContent = "";
        render();
      } catch (error) {
        closeFailures.set("rating:" + key, t("sort_rating") + " · " + error.message);
        if (state.archive === archive && openEntry()?.id === entry.id && $("#rating-error")) $("#rating-error").textContent = error.message;
        else toast(error.message, true);
      } finally {
        if (pendingRatings.get(key) === mine) {
          pendingRatings.delete(key);
          if (state.archive === archive && openEntry()?.id === entry.id && $("#rating-stars")) bindRating(openEntry());
        }
      }
    });
  }
  slider.onclick = event => {
    const box = slider.getBoundingClientRect();
    const part = Math.floor((event.clientX - box.left) / box.width * (10 / step));
    change(Math.max(step, Math.min(10, (part + 1) * step)));
  };
  slider.onkeydown = event => {
    const value = current() || 0;
    const up = Math.min(10, (Math.floor(value / step) + 1) * step);
    const down = value ? Math.max(step, (Math.ceil(value / step) - 1) * step) : null;
    const keys = {ArrowRight: up, ArrowUp: up, ArrowLeft: down, ArrowDown: down, Home: step, End: 10, Delete: null};
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    change(keys[event.key]);
  };
  clear.onclick = () => { slider.focus(); change(null); };
  show(current());
}
// Unsaved details live only in this tab, one draft per library and entry. Keep the
// original value of each edited field until the service confirms that exact change. It is always the same object: an answer
// can come when the details were drawn anew and more was typed.
const detailDrafts = new Map();
const draftStorage = "whfm-details";
try {
  for (const [key, draft] of JSON.parse(sessionStorage.getItem(draftStorage) || "[]")) {
    if (typeof key === "string" && draft?.values && draft.previous) detailDrafts.set(key, {sent: {}, ...draft});
  }
} catch { /* Storage is optional. Keep drafts in this page when unavailable. */ }
function detailDraftKey(entry) {
  // A deleted film gets the same ID when archived again.
  return JSON.stringify([state.archive, entry.id, entry.archived_at]);
}
function detailDraft(key) {
  if (!detailDrafts.has(key)) detailDrafts.set(key, {values: {}, previous: {}, sent: {}, error: ""});
  return detailDrafts.get(key);
}
// Text for an entry that is gone does not stay in the tab.
function forgetDrafts() {
  const there = new Set(state.entries.map(detailDraftKey)), gone = [...detailDrafts.keys()].filter(key => JSON.parse(key)[0] === state.archive && !there.has(key));
  gone.forEach(key => detailDrafts.delete(key));
  if (gone.length) saveDrafts();
  forgetVersions();
  clearDetails();
}
// The closed details of an entry that is gone do not keep its text, either.
function clearDetails() {
  const form = $("#edit-form");
  if (!form || $("#detail-dialog").open) return;
  const [archive, id, archived] = JSON.parse(form.dataset.draft);
  if (archive !== state.archive || !state.entries.some(entry => entry.id === id && entry.archived_at === archived)) $("#detail-content").replaceChildren();
}
function saveDrafts() {
  try {
    // Only the fields in conflict revert on reload. Keep other edits, including text added after a rejected save.
    const rows = [];
    for (const [key, draft] of detailDrafts) {
      const values = {...draft.values}, previous = {...draft.previous}, sent = {...draft.sent};
      for (const field of draft.conflicts || []) {
        delete values[field];
        delete previous[field];
        delete sent[field];
      }
      if (Object.keys(values).length) rows.push([key, {values, previous, sent, title: draft.title}]);
    }
    if (rows.length) {
      sessionStorage.setItem(draftStorage, JSON.stringify(rows));
    } else sessionStorage.removeItem(draftStorage);
    window.onbeforeunload = null;
  } catch {
    window.onbeforeunload = [...detailDrafts.values()].some(draft => Object.keys(draft.values).length) ? event => { event.preventDefault(); event.returnValue = true; } : null;
  }
}
// These values are stored: what was typed since is compared with them. draft.saving: what a click on "Save details" has still
// to save; until then a field that is back at the stored value is not done.
function confirmDraft(draft, values) {
  for (const [name, value] of Object.entries(values)) {
    delete draft.sent[name];
    const waits = Object.hasOwn(draft.saving || {}, name) && draft.saving[name] !== value;
    if (Object.hasOwn(draft.values, name) && (draft.values[name] !== value || waits)) draft.previous[name] = value;
    else {
      delete draft.values[name];
      delete draft.previous[name];
    }
  }
}
// What was sent stays noted until an answer comes, also over a reload. The library can hold it without one.
function settleDraft(draft, entry) {
  confirmDraft(draft, Object.fromEntries(Object.entries(draft.sent).filter(([name, value]) => entry[name] === value)));
}
function bindDetails(form, entry, focus) {
  const archive = state.archive, key = detailDraftKey(entry), draft = detailDraft(key);
  draft.title = title({entry, metadata: entry.metadata});
  settleDraft(draft, entry);
  form.dataset.draft = key;
  const showState = () => {
    if (Object.keys(draft.values).length) form.dataset.dirty = "1";
    else {
      delete form.dataset.dirty;
      draft.error = "";
      draft.conflicts = [];
    }
    saveDrafts();
    formError(form, draft.error);
    // Green as long as something waits to be stored; typed text looks like stored text otherwise.
    const save = $("button.button", form), waiting = Boolean(form.dataset.dirty);
    save.classList.toggle("primary", waiting);
    save.classList.toggle("secondary", !waiting);
  };
  for (const [name, value] of Object.entries(draft.values)) {
    if (form.elements[name]) form.elements[name].value = value;
  }
  showState();
  if (focus?.name && form.elements[focus.name]) {
    const field = form.elements[focus.name];
    field.focus();
    field.setSelectionRange(focus.start, focus.end);
  }
  form.oninput = ({target: field}) => {
    const name = field.name;
    if (!name) return;
    if (!Object.hasOwn(draft.previous, name)) draft.previous[name] = entry[name];
    if (field.value === draft.previous[name] && !Object.hasOwn(draft.sent, name) && !Object.hasOwn(draft.saving || {}, name)) {
      delete draft.values[name];
      delete draft.previous[name];
      if (draft.conflicts?.includes(name)) {
        draft.conflicts = draft.conflicts.filter(field => field !== name);
        if (!draft.conflicts.length) draft.error = "";
      }
    } else draft.values[name] = field.value;
    showState();
  };
  form.onsubmit = event => {
    event.preventDefault();
    if (!Object.keys(draft.values).length) return;
    const wanted = draft.saving = {...draft.values};  // as it stands now; what is typed while it waits stays a draft
    const done = result => {
      draft.error = "";
      draft.conflicts = [];
      showState();
      return result;
    };
    // Whether all that was sent without an answer is stored.
    const check = async () => {
      take(await api("state"));
      const now = state.entries.find(one => one.id === entry.id && one.archived_at === entry.archived_at);
      if (now) settleDraft(draft, now);
      return !Object.keys(draft.sent).length;
    };
    action(async () => {
      if (Object.keys(draft.sent).length) await check();
      const left = Object.keys(wanted).filter(name => Object.hasOwn(draft.previous, name) && draft.previous[name] !== wanted[name]);
      const values = Object.fromEntries(left.map(name => [name, wanted[name]])), previous = Object.fromEntries(left.map(name => [name, draft.previous[name]]));
      if (!left.length) {
        confirmDraft(draft, wanted);  // as it was before an earlier try: nothing of that is a draft any more
        return done(state);
      }
      draft.sent = {...values};
      showState();
      try {
        const result = await api("entry", {archive, entry_id: entry.id, archived_at: entry.archived_at, values, previous});
        // Only what no state has confirmed yet: what was typed since that is compared with that state.
        confirmDraft(draft, Object.fromEntries(Object.entries(values).filter(([name, value]) => draft.sent[name] === value)));
        return done(result);
      } catch (error) {
        if (!error.unanswered) draft.sent = {};
        else if (await check().catch(() => false)) return done(state);
        throw error;
      }
    }, "saved_done", (message, error) => {
      draft.error = message;
      if (error.code === "entry_changed") draft.conflicts = error.values.fields;
      saveDrafts();
      const current = $("#edit-form");
      if (current?.dataset.draft === key) {
        formFailed(current, message);
      } else toast(message, true);
    }).finally(() => {
      if (draft.saving === wanted) delete draft.saving;
    });
  };
}
function currentItem() { return items(packView ? "library" : view).find(item => item.key === detailKey); }
function openEntry() { return $("#detail-dialog").open ? currentItem()?.entry : null; }
// For pictures dropped or pasted: only while no other window lies over the details, and only a drop in them.
function frontEntry(drop) {
  const detail = $("#detail-dialog");
  return frontWindow() === detail && (!drop || onWindow(detail, drop)) ? openEntry() : null;
}
let detailOpened = 0;  // counts, so that an answer can tell whether the same details are still open
function openDetail(key) {
  detailKey = key;
  detailOpened++;
  rulesRead.forEach((rules, digest) => { if (rules === false) rulesRead.delete(digest); });  // rules that failed to load are asked for again
  renderDetail();
  openWindow($("#detail-dialog"));
}
function renderDetail() {
  const item = currentItem();
  if (!item) { $("#detail-dialog").close(); return; }
  const primary = !packView && view !== "library" ? archiveScope(item)[0] : null;
  const entry = item.entry, meta = primary?.metadata || item.metadata, shot = entry?.screenshots.find(largestImage), creator = creatorInfo(item);
  // A re-render after an upload or save must not discard details the user is still typing.
  const previous = $("#edit-form"), focused = document.activeElement;
  const sameEntry = entry && $("#detail-dialog").open && previous?.dataset.draft === detailDraftKey(entry);
  const showCreator = shown(2) || (entry && Object.hasOwn(detailDrafts.get(detailDraftKey(entry))?.values || {}, "creator"));
  const kept = sameEntry && previous.contains(focused) ? {name: focused.name, start: focused.selectionStart, end: focused.selectionEnd} : null;
  const chosen = sameEntry && $("#install-target")?.value;
  // Copies in MCC's temporary folder (films put back, variants installed there) have no profile.
  const copies = (entry?.installations || []).filter(installation => installation.mcc_root.toLowerCase() === state.settings.mcc_root.replace(/[\\/]$/, "").toLowerCase());
  // Installing: films go back to Temporary; map variants and game types to a profile or to Temporary, offered where the
  // variant is not yet, each with how full that folder is.
  const home = reclaimerOnly(entry) ? "reclaimer" : "mcc";
  const targets = isFilm(meta) ? [] : home === "reclaimer" ? (reclaimerSources(item).length ? [] : ["reclaimer"])
    : [...state.profiles, "temporary"].filter(target => !item.sources.some(source =>
      target === "temporary" ? source.source_kind === "temporary" : source.source_kind === "local" && source.profile === target));
  const preferred = targets.includes(chosen) ? chosen : targets.includes(state.settings.profile) ? state.settings.profile : targets[0];
  // Not in the library yet, or its original is damaged or gone while MCC still has the file: archiving comes first.
  const retry = (view === "library" || archiveScope(item).some(s => s.archive_cleanup)) ? entry?.archive_cleanup : null;
  const toArchive = Boolean(retry) || toArchiveSources(item).length > 0, upgrade = toArchive && isArchived(item);
  const installGroup = !entry ? "" : !isArchived(item) ?
    `<p class="notice original-status">${escapeHTML(t(entry.originals.some(o => o.there) ? "original_unverified" : "error_archive_missing"))}</p>`
    : isFilm(meta) ? filmInstallButtons(item, home)
    : home === "reclaimer" ? (targets.length ? `<button id="install-button" class="button primary" data-target="reclaimer">${escapeHTML(t("install_reclaimer"))}</button>` : "")  // one place, no choice
    : targets.length ? `<span class="install-group"><button id="install-button" class="button primary">${escapeHTML(t("install"))}</button><select id="install-target" aria-label="${escapeHTML(t("install_target"))}">${targets.map(target => `<option value="${escapeHTML(target)}" ${target === preferred ? "selected" : ""}>${escapeHTML(target === "reclaimer" ? folderLabel(target) : `${folderLabel(target)} · ${fullness(target, kindOf(meta), meta.game)}`)}</option>`).join("")}</select></span>` : "";
  // [label, value or null, minimum level, for dates the level from which the time shows]; a missing value appears only at level 5, as "unknown"; a missing creator not at all.
  // Levels and the levels of the times come from the same list as the card places (FIELDS).
  const field = key => [key, FIELDS[key].value(item, meta), fieldLevel(key, meta), FIELDS[key].time];
  const archived = entry ? [field("archived_date")] : [], creatorField = creator.name ? [[creator.key, creator.name, FIELDS.creator.level]] : [];
  const fields = (isPlaylist(meta)
    ? [["vote_seconds", meta.vote_seconds == null ? null : t("seconds", {seconds: meta.vote_seconds}), 1], field("file_date"), ...archived, field("file_size")]
    : isFilm(meta)
    ? [field("film_start"), field("film_length"), ...creatorField, field("map"), field("file_date"), ...archived, field("map_id"), field("xuid"), field("file_size")]
    : [field(isGametype(meta) ? "base_mode" : "map"), ...creatorField,
      // Reclaimer maps: the Halo objects placed in Forge (flag 0x83); Reclaimer's own building blocks only as "there are".
      ...(meta.format === "reclaimer" && !isGametype(meta) ? [["placed_objects", meta.placed_objects == null ? null : String(meta.placed_objects), 3],
        ...(meta.reclaimer_blocks ? [["reclaimer_blocks", t("yes"), 3]] : [])] : []),
      field("variant_date"), field("file_date"), ...archived, ...(isGametype(meta) ? [] : [field("map_id")]), field("xuid"), field("file_size")])
    .filter(([, value, minimum]) => shown(value ? minimum : 5))
    .map(([key, value, , timeLevel]) => timeLevel ? [fieldLabel(key, timeShown(timeLevel)), when(value, timeLevel), key] : [fieldLabel(key), value, key])
    .filter(([, value]) => value !== "");  // a date whose parts are all switched off in the settings
  const original = entry?.display_name && meta.name && shown(2) && state.settings.name_display !== "own_original" ? `<p class="hero-original">${escapeHTML(isFilm(meta) ? filmTitle(meta.name) : meta.name)}</p>` : "";
  const strong = new Set(["map", creator.key]);  // map and creator stand out among the details
  const dateKeys = new Set(["variant_date", "film_start", "file_date", "archived_date"]);
  const fieldsHTML = list => list.map(([label, value, key]) => `<div><dt>${escapeHTML(label)}</dt><dd${strong.has(key) ? ' class="strong"' : ""}>${escapeHTML(value || t("unknown"))}</dd></div>`).join("");
  const dates = fields.filter(([, , key]) => dateKeys.has(key));
  const metadataHTML = `<dl class="metadata">${fieldsHTML(fields.filter(([, , key]) => !dateKeys.has(key)))}</dl>` +
    (dates.length ? `<dl class="metadata metadata-dates">${fieldsHTML(dates)}</dl>` : "");
  // Show file (from level 2): in the library the service chooses the archived original, under MCC files it is the file in MCC.
  const shownFile = !packView && view !== "library" ? (primary ? {path: primary.path} : null)
    : item.sources.length || entry?.pending_copies || entry?.originals.some(one => one.there) ? {entry_id: entry.id} : null;
  // A playlist has no description: its card line (games, vote time) is in the fields and the games below.
  const description = isPlaylist(meta) ? "" : descriptionOf(meta) || (shown(5) ? t("no_description") : "");
  const where = (group, name) => { const place = namePlace(group, name);
    return `${escapeHTML(name)} <span class="${place ? "found" : "not-found"}">· ${escapeHTML(t(place ? `found_${place}` : "not_found"))}</span>`; };
  const rotation = isPlaylist(meta) ? `<section class="detail-section"><div class="section-heading"><h3>${escapeHTML(t("rotation"))} <span class="muted">(${(meta.rotation || []).length})</span></h3></div>
    <table class="rotation"><thead><tr><th>${escapeHTML(t("map"))}</th><th>${escapeHTML(t("game_type"))}</th></tr></thead><tbody>${(meta.rotation || []).map(game =>
      `<tr><td>${where("maps", game.map)}</td><td>${where("games", game.game)}</td></tr>`).join("")}</tbody></table></section>` : "";
  const players = isFilm(meta) && meta.players?.length && shown(2) ? `<section class="detail-section"><div class="section-heading"><h3>${escapeHTML(t("players"))} <span class="muted">(${meta.players.length})</span></h3></div><p class="players">${meta.players.map(escapeHTML).join(" · ")}</p></section>` : "";
  $("#detail-content").innerHTML = `<div class="detail-hero">${shot ? heroPicture(shot) : ""}<div class="hero-caption"><span class="eyebrow">${escapeHTML(kindLine(meta, false, state.settings.card_type_labels?.[kindOf(meta)] !== false))}</span><h2>${escapeHTML(shownTitle(item))}</h2>${original}</div></div>
    <div class="detail-main">${entry && item.sources.length ? `<p class="install-status">${escapeHTML(t("installed_in", {places: mccPlaces(item.sources)}))}</p>` : ""}<div class="detail-actions">${!toArchive || upgrade ? installGroup : ""}${toArchive ? `<button id="archive-one" class="button ${upgrade ? "secondary" : "primary"}">${escapeHTML(t(retry ? "archive_cleanup" : upgrade ? "archive_plain" : isFilm(meta) ? "archive_film" : isPlaylist(meta) ? "archive_playlist" : "archive_one"))}</button>` : ""}${shownFile && shown(2) ? `<button id="show-file" type="button" class="button secondary">${FILE_ICON}${escapeHTML(t("show_file"))}</button>` : ""}${entry && shown(2) ? `<label class="folder-select" title="${escapeHTML(t("folder"))}">${FOLDER_ICON}<select id="entry-folder" aria-label="${escapeHTML(t("folder"))}"><option value="">${escapeHTML(t("no_folder"))}</option>${state.folders.filter(f => f.id === entry.folder_id || (f.kind === kindOf(meta) && acceptsGame(f, meta.game))).map(entryFolder => `<option value="${entryFolder.id}" ${entryFolder.id === entry.folder_id ? "selected" : ""}>${escapeHTML(entryFolder.name)}</option>`).join("")}</select></label>` : ""}</div>${item.sources.length || entry ? `<div class="detail-actions delete-actions">${mccSources(item).length ? `<button id="mcc-delete" type="button" class="button danger">${escapeHTML(t("delete_from_mcc"))}</button>` : ""}${reclaimerSources(item).length ? `<button id="reclaimer-delete" type="button" class="button danger">${escapeHTML(t("delete_from_reclaimer"))}</button>` : ""}${entry ? `<button id="delete-entry" type="button" class="button danger">${escapeHTML(t("delete_from_library"))}</button>` : ""}</div>` : ""}
    ${entry?.pending_copies ? `<div class="notice pending-copies">${escapeHTML(t("archive_pending_copies", {count:entry.pending_copies}))}
      ${(entry.pending_paths || []).map(path => `<div class="archive-path"><bdi>${escapeHTML(path)}</bdi></div>`).join("")}</div>` : ""}
    ${versionDetails(entry)}
    ${entry && state.settings.show_ratings ? ratingControls() : ""}
    ${canBeLabeled(item) && shown(2) ? `<div class="label-row"><button id="edit-labels" type="button" class="button secondary small">${escapeHTML(t("labels"))}</button>${labelBadges(entry)}</div>` : ""}
    ${meta.metadata_status !== "read" ? `<p class="notice">${escapeHTML(t("unknown_format"))}</p>` : ""}${meta.unknown_trailer && shown(5) ? `<p class="muted">${escapeHTML(t("unknown_trailer"))}</p>` : ""}
    ${description ? `<p class="field-label">${escapeHTML(t("description_heading"))}</p><p class="description">${escapeHTML(description)}</p>` : ""}${entry?.notes ? `<p class="note">${escapeHTML(entry.notes)}</p>` : ""}${metadataHTML}${rulesHTML(item)}${rotation}${players}
    ${entry ? `<section class="detail-section"><div class="section-heading"><h3>${escapeHTML(t("screenshots"))} <span class="muted">(${entry.screenshots.length})</span></h3><button id="add-screenshots" class="button secondary small">${escapeHTML(t("add_screenshots"))}</button></div><input id="image-input" type="file" accept="${IMAGE_TYPES.join(",")},.avif,.bmp,.tif,.tiff" multiple hidden><div class="screenshots">${entry.screenshots.map((s, index, shots) => `<div class="shot" draggable="${shots.length > 1}" data-shot="${s.id}"><button class="shot-open" title="${escapeHTML(shotName(s, index))}" data-shot="${s.id}" aria-label="${escapeHTML(shotName(s, index))}">${picture(s, ["480", "960"], "200px", largestImage(s) || "480", `alt="${escapeHTML(shotName(s, index))}" decoding="async"`)}</button><button class="icon-button shot-remove" data-shot="${s.id}" aria-label="${escapeHTML(t("remove_image"))}">${CLOSE_ICON}</button>${shots.length > 1 ? `<div class="shot-move">${index > 0 ? `<button type="button" class="icon-button shot-left" data-shot="${s.id}" aria-label="${escapeHTML(t("move_left"))}">${LEFT_ICON}</button>` : ""}${index < shots.length - 1 ? `<button type="button" class="icon-button shot-right" data-shot="${s.id}" aria-label="${escapeHTML(t("move_right"))}">${RIGHT_ICON}</button>` : ""}</div>` : ""}</div>`).join("")}</div><p id="upload-status" class="muted" aria-live="polite"></p><div class="drop-zone">${escapeHTML(t("drop_images"))}</div></section>
    <section class="detail-section"><div class="section-heading"><h3>${escapeHTML(t("your_details"))}</h3></div><form id="edit-form" class="edit-form"><label>${escapeHTML(t("display_name"))}<input name="display_name" value="${escapeHTML(entry.display_name)}" placeholder="${escapeHTML(meta.name ? (isFilm(meta) ? filmTitle(meta.name) : meta.name) : t("display_name_hint"))}"></label>${showCreator ? `<label>${escapeHTML(t("manual_creator"))}<input name="creator" value="${escapeHTML(entry.creator)}"></label>` : ""}<label class="wide">${escapeHTML(t("notes"))}<textarea name="notes" rows="3">\n${escapeHTML(entry.notes)}</textarea></label><button class="button secondary small">${escapeHTML(t("save_details"))}</button><p class="form-error wide blocked" role="alert" hidden></p></form></section>
    ${copies.length && shown(4) ? `<section class="detail-section"><div class="section-heading"><h3>${escapeHTML(t("installations"))}</h3></div>${copies.map(copy => `<div class="install-row"><span class="place">${escapeHTML(folderLabel(copy.profile || "temporary"))}</span><span class="path">${pathHTML(copy.path)}</span><button type="button" class="button secondary reveal-file" data-path="${escapeHTML(copy.path)}">${FILE_ICON}${escapeHTML(t("show_file"))}</button></div>`).join("")}</section>` : ""}` : ""}
    ${shown(4) ? `<details class="details-source"><summary>${escapeHTML(t("sources_heading"))}</summary>${((packView || view === "library") && entry ? entry.sources : item.sources).map(source => `<div class="source-path"><div class="source-head"><strong>${escapeHTML(placeLabel(source))}</strong><span class="source-buttons"><button type="button" class="button secondary reveal-file" data-path="${escapeHTML(source.path)}">${FILE_ICON}${escapeHTML(t("show_file"))}</button></span></div><span class="path">${pathHTML(source.path)}</span></div>`).join("")}${(entry?.originals || []).map(original => `<div class="source-path"><div class="source-head"><strong>${escapeHTML(t("original_name"))}: ${escapeHTML(original.filename)}</strong><span class="original-status">${escapeHTML(t(original.present ? "archived" : original.there ? "original_unverified" : "error_archive_missing"))}</span><button type="button" class="button secondary reveal-file" data-path="${escapeHTML(original.path)}">${FILE_ICON}${escapeHTML(t("show_file"))}</button></div><span class="path">${pathHTML(original.path)}</span></div>`).join("")}</details>` : ""}</div>`;
  $$(".reveal-file").forEach(button => button.onclick = () => revealFile({path: button.dataset.path}));
  if ($("#show-file")) $("#show-file").onclick = () => revealFile(shownFile);
  if ($("#mcc-delete")) $("#mcc-delete").onclick = () => deleteFromMcc(mccSources(item));
  if ($("#reclaimer-delete")) $("#reclaimer-delete").onclick = () => deleteFromMcc(reclaimerSources(item));
  if ($("#archive-one")) $("#archive-one").onclick = async () => {
    if (!retry) return archiveSelected(item);
    const result = await fileAction(() => api("archive/cleanup", {entry_id: entry.id, plain: retry}), "archived_done", undefined, [entry.id]);
    if (result && !state.entries.some(e => e.id === entry.id && e.archive_cleanup)) {
      selection.delete(item.key);
      render();
    }
  };
  if (!entry) return;
  $$("#install-button, #install-other").forEach(button => {
    button.onclick = () => installEntry(entry, meta, $("#install-target")?.value || button.dataset.target);
  });
  if ($("#entry-folder")) $("#entry-folder").onchange = event => action(() => api("folder/move", {entry_ids: [entry.id], folder_id: event.target.value || null}), "moved_done");
  $("#delete-entry").onclick = () => deleteEntries([entry.id]);
  if ($("#edit-version")) $("#edit-version").onclick = () => editVersion(entry.id);
  if ($("#rating-stars")) bindRating(entry);
  if ($("#edit-labels")) $("#edit-labels").onclick = () => openLabelDialog([item]);
  bindDetails($("#edit-form"), entry, kept);
  $("#add-screenshots").onclick = () => $("#image-input").click();
  $("#image-input").onchange = event => { queueImages(entry, [...event.target.files]); event.target.value = ""; };
  $$("#detail-content .shot-open").forEach(button => button.onclick = () => openLightbox(entry.screenshots, entry.screenshots.findIndex(s => s.id === button.dataset.shot)));
  $$(".shot-remove").forEach(button => button.onclick = () => action(() => api("screenshot/remove", {entry_id: entry.id, shot_id: button.dataset.shot}), "image_removed"));
  // Screenshots are ordered by dragging or with the arrows (shown on hover or focus); the first one is the title picture.
  const order = entry.screenshots.map(s => s.id);
  const saveOrder = (ids, focusShot) => action(() => api("screenshot/order", {entry_id: entry.id, shot_ids: ids})).then(() => {
    if (focusShot) ($(`.shot[data-shot="${focusShot}"] .shot-left`) || $(`.shot[data-shot="${focusShot}"] .shot-right`))?.focus();
  });
  $$(".shot-left, .shot-right").forEach(button => button.onclick = () => {
    const ids = [...order], from = ids.indexOf(button.dataset.shot), to = from + (button.classList.contains("shot-left") ? -1 : 1);
    [ids[from], ids[to]] = [ids[to], ids[from]];
    saveOrder(ids, button.dataset.shot);
  });
  let draggedShot = null;
  $$(".shot[draggable=true]").forEach(box => {
    box.addEventListener("dragstart", event => { draggedShot = box.dataset.shot; event.dataTransfer.setData("application/x-whfm-shot", draggedShot); event.dataTransfer.effectAllowed = "move"; });
    box.addEventListener("dragover", event => { if (!draggedShot || draggedShot === box.dataset.shot) return; event.preventDefault(); box.classList.add("drop-target"); });
    box.addEventListener("dragleave", () => box.classList.remove("drop-target"));
    box.addEventListener("dragend", () => { draggedShot = null; });
    box.addEventListener("drop", event => {
      box.classList.remove("drop-target");
      if (!draggedShot || draggedShot === box.dataset.shot) return;
      event.preventDefault();
      const ids = order.filter(id => id !== draggedShot), after = order.indexOf(draggedShot) < order.indexOf(box.dataset.shot);
      ids.splice(ids.indexOf(box.dataset.shot) + (after ? 1 : 0), 0, draggedShot);
      draggedShot = null;
      saveOrder(ids);
    });
  });
  showUploadStatus();
}
// The rules of a Halo 3 game type: a few at a glance, the others folded up. They are read from the file when its details
// open and kept by content, for every language: null for a file without rules WHFM can read, which shows no such section,
// false when asking failed. What is folded out stays so for the next game type, to compare them.
const rulesRead = new Map(), rulesOpen = new Set();
function rulesHTML(item) {
  $$("#rules details").forEach(fold => fold.open ? rulesOpen.add(fold.dataset.fold) : rulesOpen.delete(fold.dataset.fold));  // as it stands on the page now
  const meta = item.metadata, heading = `<div class="section-heading"><h3>${escapeHTML(t("rules"))}</h3></div>`;
  if (!isGametype(meta) || (meta.game || "Halo3") !== "Halo3" || meta.format === "reclaimer" || meta.metadata_status !== "read" || !shown(2)) return "";
  const rules = rulesRead.get(meta.digest);
  if (rules === undefined) readRules(item);
  if (rules === false) return `<section id="rules" class="detail-section">${heading}<p class="muted">${escapeHTML(t("rules_failed"))}</p></section>`;
  if (!rules) return '<section id="rules" hidden></section>';
  // MCC's words come as the key of a text, numbers with their unit.
  const said = value => typeof value === "string" ? t(value) : value.unit ? t(`unit_${value.unit}`, {value: value.number.toLocaleString(lang)}) : value.number.toLocaleString(lang);
  const text = value => escapeHTML(said(value)), differs = row => "standard" in row;
  const standard = row => differs(row) && row.standard ? ` title="${escapeHTML(t("rules_standard", {value: said(row.standard)}))}"` : "";
  const groups = rules.groups.map(group => ({...group, differing: group.rows.filter(differs)})), other = groups.filter(group => group.differing.length);
  const count = (list, key) => list.reduce((sum, group) => sum + group[key].length, 0);
  const fold = (name, title, number, content) => `<details class="rules-fold" data-fold="${name}"${rulesOpen.has(name) ? " open" : ""}><summary>${escapeHTML(t(title))} <span class="muted">(${number})</span></summary>${content}</details>`;
  const differing = !rules.compared ? "" : other.length ? fold("differing", "rules_differing", count(other, "differing"), `<dl class="rule-lines">${other.map(group =>
      `<div><dt>${text(group.name)}</dt><dd>${group.differing.map(row => `<span>${text(row.label)} ${row.standard ? `<span class="rule-standard">${text(row.standard)}</span> → ` : ""}<strong>${text(row.value)}</strong></span>`).join(" · ")}</dd></div>`).join("")}</dl>${
      rules.unknown ? `<p class="muted">${escapeHTML(counted("rules_unknown", rules.unknown))}</p>` : ""}`)
    : `<p class="muted">${escapeHTML(rules.unknown ? t("rules_only_unknown", {count: rules.unknown}) : t("rules_same"))}</p>`;
  return `<section id="rules" class="detail-section">${heading}${
    rules.basics.length ? `<dl class="metadata">${rules.basics.map(row => `<div><dt>${text(row.label)}</dt><dd>${text(row.value)}</dd></div>`).join("")}</dl>` : ""}${differing}${
    fold("all", "rules_all", count(groups, "rows"), groups.map(group => `<div class="rule-group"><h4>${text(group.name)}</h4><dl>${group.rows.map(row =>
      `<div><dt>${text(row.label)}</dt><dd${differs(row) ? ' class="strong"' : ""}${standard(row)}>${text(row.value)}</dd></div>`).join("")}</dl></div>`).join(""))}</section>`;
}
async function readRules(item) {
  const digest = item.metadata.digest;
  rulesRead.set(digest, null);  // asked once, not with every drawing
  try { rulesRead.set(digest, (await api(`rules?${item.entry ? "entry" : "source"}=${encodeURIComponent((item.entry || item.sources[0]).id)}`)).rules); }
  catch { rulesRead.set(digest, false); }
  if (!$("#rules") || currentItem()?.metadata.digest !== digest) return;  // something else is open by now
  $("#rules").outerHTML = rulesHTML(item);
}
// The large view changes image, counter and name together, once the next image has loaded; of several steps in a row
// only the last one counts. An image that fails leaves the one shown in place and says so for a moment.
let lightboxLoad = 0, lightboxShown = -1, lightboxErrorTimer;
function openLightbox(shots, index) {
  lightbox = {shots, index};
  lightboxShown = -1;
  clearTimeout(lightboxErrorTimer);
  $("#lightbox-error").hidden = true;
  $("#lightbox-image").removeAttribute("src");  // not the picture of the last time
  setLightboxText(index);
  showLightboxImage();
  openWindow($("#lightbox"));
}
function setLightboxText(index) {
  const name = shotName(lightbox.shots[index], index);
  $("#lightbox-image").alt = name;
  $("#lightbox-counter").textContent = `${index + 1} / ${lightbox.shots.length}`;
  $("#lightbox-caption").textContent = name;
}
function showLightboxImage() {
  const {shots, index} = lightbox, shot = shots[index], several = shots.length > 1, load = ++lightboxLoad;
  $$(".lightbox-nav").forEach(button => { button.hidden = !several; });
  const next = new Image();
  next.onload = () => {
    if (load !== lightboxLoad) return;
    $("#lightbox-image").src = next.src;
    setLightboxText(index);
    lightboxShown = index;
    clearTimeout(lightboxErrorTimer);  // a note about an earlier image does not stay over this one
    $("#lightbox-error").hidden = true;
  };
  next.onerror = () => {
    if (load !== lightboxLoad) return;
    if (lightboxShown >= 0) lightbox.index = lightboxShown;  // stepping goes on from the image that is shown
    clearTimeout(lightboxErrorTimer);
    $("#lightbox-error").textContent = t("image_failed");
    $("#lightbox-error").hidden = false;
    lightboxErrorTimer = setTimeout(() => { $("#lightbox-error").hidden = true; }, 4000);
  };
  next.src = shot.galleryImage || imageURL(shot, largestImage(shot) || "gr");
  // Neighbors load in advance so stepping through does not wait for the next image.
  if (several) [1, -1].forEach(step => {
    const neighbor = shots[(index + step + shots.length) % shots.length];
    const size = largestImage(neighbor);
    if (size) new Image().src = neighbor.galleryImage || imageURL(neighbor, size);
  });
}
function stepLightbox(step) {
  const count = lightbox.shots.length;
  if (count < 2) return;
  lightbox.index = (lightbox.index + step + count) % count;
  showLightboxImage();
}
function jumpLightbox(index) {
  if (lightbox.shots.length < 2 || index === lightbox.index) return;
  lightbox.index = index;
  showLightboxImage();
}
function queueImages(entry, files) {
  const images = files.filter(isImage);
  if (!images.length) { if (files.length) toast(t("error_invalid_image"), true); return; }
  images.forEach(file => uploads.queue.push({entryId: entry.id, archivedAt: entry.archived_at, file, archive: state.archive}));
  showUploadStatus();
  runUploads();
}
// A retry may be a fresh File object. Compare bytes only for errors and possible
// retries so two different screenshots with the same name keep separate warnings.
async function imageFailureKey(prefix, file) {
  try {
    if (file.size <= 64 * 1024 * 1024) {
      const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
      return prefix + Array.from(new Uint8Array(digest)).join(".");
    }
  } catch { /* An unreadable file cannot confirm a previous upload. */ }
  return Symbol(prefix);
}
// Independent of the busy lock: images added while another upload or action runs join the queue.
async function runUploads() {
  if (uploads.current) return;
  while (uploads.queue.length) {
    uploads.current = uploads.queue.shift();
    showUploadStatus();
    const {entryId, archivedAt, file, archive} = uploads.current, name = file.name || t("pasted_image");
    const prefix = "picture:" + JSON.stringify([archive, entryId, archivedAt, name, file.size]) + ":";
    try {
      if (file.size > 64 * 1024 * 1024) throw new Error(t("error_image_too_large"));
      const result = await api(`screenshot/upload?entry_id=${encodeURIComponent(entryId)}&archived_at=${encodeURIComponent(archivedAt)}&filename=${encodeURIComponent(name)}&archive=${encodeURIComponent(archive)}`, file);
      uploads.done += 1;
      if ([...closeFailures.keys()].some(key => typeof key === "string" && key.startsWith(prefix)))
        closeFailures.delete(await imageFailureKey(prefix, file));
      // An answer from the previous library must not put its entries/settings back on the page.
      if (state.archive === archive && state.entries.some(e => e.id === entryId && e.archived_at === archivedAt)) {
        take(result);
        render();
        if (detailKey && $("#detail-dialog").open) renderDetail();
      }
    } catch (error) {
      const message = `${name}: ${error.message}`;
      uploads.failed.push(message);
      closeFailures.set(await imageFailureKey(prefix, file),
        [archive, state.archive === archive && state.entries.find(e => e.id === entryId)?.metadata.name || entryId,
          t("images_failed", {done:0, failed:1}) + " " + message].join(" · "));
    }
  }
  uploads.current = null;
  const {done, failed} = uploads;
  uploads.done = 0; uploads.failed = [];
  showUploadStatus();
  if (failed.length) {
    const message = `${t("images_failed", {done, failed: failed.length})} ${failed.join(" · ")}`;
    toast(message, true);
  }
  else if (done) toast(counted("images_done", done));
}
function showUploadStatus() {
  const status = $("#upload-status"), entry = openEntry();
  if (!status || !entry) return;
  const belongs = upload => upload?.entryId === entry.id && upload.archivedAt === entry.archived_at && upload.archive === state.archive;
  const pending = uploads.queue.filter(belongs).length + (belongs(uploads.current) ? 1 : 0);
  status.textContent = pending ? counted("uploading", pending) : "";
}
// Missing creator names are looked up from above the gallery, the button shows only while cards in view miss one;
// asking all again is in the settings. While a lookup runs, its status and "Cancel" stand above the gallery.
function showCreatorStatus() {
  const scan = state.creator_scan || {}, running = Boolean(scan.running || creatorStarting || creatorCancelling || creatorUnconfirmed);
  const saving = !!privacyUnconfirmed || Object.hasOwn(pendingDisplay, "never_lookup");
  const control = $("#settings-form").elements.never_lookup;
  control.indeterminate = saving;
  control.setAttribute("aria-busy", String(saving));
  $("#creator-scan").disabled = $("#creator-rescan").disabled = running || saving || desktopOffline;
  $("#creator-scan").hidden = running || state.settings.never_lookup || !visible.some(missingCreator);  // only for names missing in this view
  $("#creator-rescan").hidden = running || state.settings.never_lookup;
  for (const button of [$("#creator-cancel"), $("#creator-settings-cancel")]) {
    button.hidden = !running;
    button.disabled = desktopOffline || creatorCancelling;
  }
  const countdown = scan.phase === "pause" ? t("creator_scan_pause", {seconds: scan.wait_seconds}) : scan.phase === "retry" ? t("creator_scan_retry", {seconds: scan.wait_seconds}) : "";
  const progress = scan.running ? [t("creator_scan_progress", scan), countdown].filter(Boolean).join(" · ") :
    creatorUnconfirmed ? t("error_network") : creatorStarting ? t("creator_preparing") : "";
  $("#creator-settings-status").textContent = saving ? t("never_lookup") + " · " + t("update_unconfirmed") : progress;
  $("#creator-status").textContent = progress && `${t("creator_names")}: ${progress}`;
}
function creatorOperation() {
  // Another window can start the next lookup before this window receives its own start reply.
  return (state.creator_scan?.running && state.creator_scan.operation_id) || creatorStarting || creatorUnconfirmed || undefined;
}
function confirmCreatorCancellation(scan) {
  if (!scan?.operation_id) return;
  if (scan.operation_id === creatorStarting && !scan.running) creatorStarting = false;
  if (scan.running && creatorCancelRequest && creatorCancelRequest !== scan.operation_id) {
    creatorCancelRequest = null;
    creatorCancelling = false;
  }
  if (scan.running && scan.operation_id !== creatorUnconfirmed) creatorUnconfirmed = null;
  if (!creatorCancelFailed || (scan.running ? scan.operation_id === creatorCancelFailed : scan.operation_id !== creatorCancelFailed)) return;
  creatorCancelFailed = null;
  if (creatorUnconfirmed === scan.operation_id) creatorUnconfirmed = null;
  closeFailures.delete("creator-cancel");
}
function invalidateCreatorPoll() {
  clearTimeout(creatorTimer);
  creatorGeneration++;
}
// Online lookups only start here, on the user's request; the service then asks one ID after another by itself.
async function startCreatorScan(everything) {
  if (creatorStarting || creatorCancelling || creatorUnconfirmed || state.creator_scan?.running || privacyUnconfirmed ||
      Object.hasOwn(pendingDisplay, "never_lookup") || desktopOffline || state.settings.never_lookup) return;
  const operation = creatorStarting = crypto.randomUUID();
  invalidateCreatorPoll();
  const generation = creatorGeneration;
  showCreatorStatus();
  try {
    const reply = await api("creators/scan", {all: everything, operation_id: operation,
      operation_epoch: state.creator_scan?.operation_epoch ?? 0, service: state.service});
    if (creatorStarting !== operation) return;
    take(reply);
  } catch (error) {
    if (creatorStarting !== operation) return;
    toast(error.message, true);
    if (error.unanswered) {
      // The service may already have accepted the POST. Keep Cancel available while
      // checking its ID. A start still in transit must also be stopped if not found.
      try {
        const scan = await api("creators/status");
        if (generation !== creatorGeneration) return;
        if (scan.operation_id === operation) {
          state.creator_scan = scan;
          if (!scan.running) await creatorScanFinished();
        } else if (creatorStarting === operation) await cancelCreatorScan();
      } catch {
        if (generation === creatorGeneration && creatorStarting === operation) await cancelCreatorScan();
      }
    } else if (error.code === "creator_cancelled" || error.code === "lookup_off") {
      try { take(await api("state")); render(); } catch { /* The next refresh can retry. */ }
    }
    return;
  } finally {
    if (creatorStarting === operation) {
      creatorStarting = false;
      if (state.creator_scan?.running && !creatorCancelling) watchCreatorScan();
    }
    showCreatorStatus();
  }
  render();
  if (!state.creator_scan.total) toast(t("creator_scan_nothing"));
  else if (!state.creator_scan.running) creatorScanFinished();
}
function watchCreatorScan() {
  invalidateCreatorPoll();
  const generation = creatorGeneration, service = state.service;
  const current = () => generation === creatorGeneration && service === state.service && !desktopOffline;
  creatorTimer = setTimeout(async () => {
    if (!current()) return;
    const before = state.creator_scan?.done;
    let scan;
    try { scan = await api("creators/status"); } catch { if (current()) watchCreatorScan(); return; }
    if (!current()) return;
    confirmCreatorCancellation(scan);
    if (creatorUnconfirmed) {
      if (scan.operation_id !== creatorUnconfirmed) return;  // A retry can still cancel a delayed POST by ID.
      creatorUnconfirmed = null;
      if (!scan.running) closeFailures.delete("creator-cancel");
    }
    state.creator_scan = scan;
    if (!state.creator_scan.running) { creatorScanFinished(); return; }
    if (state.creator_scan.done !== before) {  // each answer is stored at once; show the new names right away
      try {
        const latest = await api("state");
        if (!current()) return;
        take(latest);
      } catch { if (!current()) return; }
      // The refresh itself can have finished the operation and invalidated this timer.
      render();
      if (detailKey && $("#detail-dialog").open) renderDetail();
    }
    showCreatorStatus();
    if (current()) watchCreatorScan();
  }, 1000);
}
async function cancelCreatorScan() {
  if (creatorCancelling || desktopOffline) return;
  const operation_id = creatorOperation(), barrier = privacyBarrier;
  if (!operation_id) return;
  invalidateCreatorPoll();
  creatorCancelRequest = operation_id;
  creatorCancelling = true;
  showCreatorStatus();
  try {
    const reply = await api("creators/cancel", {operation_id});
    // The service remembers cancelled IDs even if the corresponding start has not arrived yet.
    // A late acknowledgement can settle its own start without touching a newer cancellation.
    if (creatorStarting === operation_id) creatorStarting = false;
    if (creatorCancelRequest !== operation_id) return;
    take(reply);
    creatorCancelFailed = null;
    if (creatorUnconfirmed === operation_id) creatorUnconfirmed = null;
    closeFailures.delete("creator-cancel");
  } catch (error) {
    if (creatorCancelRequest !== operation_id || privacyBarrier !== barrier ||
        state.creator_scan?.running && state.creator_scan.operation_id !== operation_id ||
        state.creator_scan?.operation_id === operation_id &&
        state.creator_scan.reason === "cancelled" && !state.creator_scan.running) return;
    creatorCancelFailed = operation_id;
    if (operation_id && state.creator_scan?.operation_id !== operation_id) creatorUnconfirmed = operation_id;
    const message = t("creator_cancel") + " · " + error.message;
    closeFailures.set("creator-cancel", message);
    toast(message, true);
    watchCreatorScan();
    return;
  }
  finally {
    if (creatorCancelRequest === operation_id) {
      creatorCancelRequest = null;
      creatorCancelling = false;
    }
    showCreatorStatus();
  }
  if (state.creator_scan?.running) watchCreatorScan();
}
async function creatorScanFinished() {
  const generation = creatorGeneration, operation = state.creator_scan?.operation_id;
  try {
    const latest = await api("state");
    if (generation !== creatorGeneration) return;
    take(latest);
  } catch { if (generation !== creatorGeneration) return; }
  render();
  if (detailKey && $("#detail-dialog").open) renderDetail();
  const scan = state.creator_scan;
  if (scan.running || scan.operation_id !== operation) return;
  toast(t("creator_scan_done", {...scan, reason: t(`creator_reason_${scan.reason}`)}), scan.error > 0 || scan.reason !== "finished");
}
// Installing refuses a full MCC folder; with "beyond MCC's limits" in the settings it asks once and then goes ahead.
// The folders the page shows go with every installation; the service copies into no others.
function installRoots() { return {mcc_root: state.settings.mcc_root, reclaimer_root: state.settings.reclaimer_root}; }
function installEntry(entry, meta, target) {
  const archive = state.archive, roots = installRoots(), fits = questionFits();
  const request = over => api("install", {archive, ...roots, entry_id: entry.id, target: target || null, over_limit: over});
  const installPlace = target === "reclaimer" || reclaimerOnly(entry) ? "reclaimer" : "mcc";
  fileAction(async () => {
    try { return await request(false); } catch (error) {
      // What MCC does beyond its limit differs: it removes a film (measured; which one was not checked); map variants all
      // stay, with 51 the counter showed 50/50 (measured; a community guide says MCC then saves no new ones); game types
      // probably alike.
      if (error.code !== "target_full" || !state.settings.allow_over_limit) throw error;
      if (!fits() || !await ask(t(`over_limit_confirm_${error.values.kind}`, limitValues(error.values)),
        {ok: t("install_anyway"), title: `${title({entry, metadata: meta})} · ${gameLabel(meta.game || "Halo3")}`})) return null;
      return request(true);
    }
  }, installPlace === "reclaimer" ? (isFilm(meta) ? "copy_back_reclaimer_done" : "installed_reclaimer_done") : isFilm(meta) ? "copy_back_done" : "installed_done",
  isFilm(meta) ? (message, error) => copyBackFailed(installPlace, error.code, message) : undefined);
}
function renderBatchTarget() {
  const chosen = items().filter(item => selection.has(item.key)), group = $("#batch-install");
  group.hidden = view !== "library" || !chosen.length;
  const select = $("#batch-target");
  if (group.hidden) { select.innerHTML = ""; return; }
  $("#install-selected").textContent = counted("selection_install", chosen.length);
  const toReclaimer = chosen.filter(item => reclaimerOnly(item.entry)), toMcc = chosen.filter(item => !reclaimerOnly(item.entry));
  const kinds = [...new Set(toMcc.map(item => kindOf(item.metadata)))], onlyFilms = kinds.length > 0 && kinds.every(value => value === "film");
  // Of several games only Halo 3's numbers, the only ones with a limit; the others would push them out of sight.
  const gameIds = new Set(toMcc.map(item => item.metadata.game || "Halo3")), mixed = gameIds.size > 1;
  const groups = kinds.flatMap(value => toMcc.filter(item => kindOf(item.metadata) === value && (!mixed || (item.metadata.game || "Halo3") === "Halo3")).slice(0, 1)
    .map(item => [item.metadata.game || "Halo3", value]));
  const targets = !toMcc.length ? ["reclaimer"] : onlyFilms ? ["temporary"] : [...state.profiles, "temporary"];
  if (onlyFilms && toMcc.every(item => item.entry.places?.includes("reclaimer"))) targets.push("reclaimer");
  const previous = select.value || state.settings.profile;
  select.innerHTML = targets.map(target => {
    const numbers = target === "reclaimer" ? [] : groups.filter(([, value]) => value !== "film" || target === "temporary");
    const counts = (mixed && numbers.length ? `${gameLabel("Halo3")}: ` : "") + numbers.map(([gameId, value]) => `${kindPlural(value)} ${fullness(target, value, gameId)}`).join(" · ");
    return `<option value="${escapeHTML(target)}">${escapeHTML([folderLabel(target), counts].filter(Boolean).join(" · "))}</option>`;
  }).join("");
  select.value = targets.includes(previous) ? previous : targets[0];
  $("#batch-film-note").hidden = !kinds.includes("film") || onlyFilms || select.value === "temporary";
  $("#batch-reclaimer-note").hidden = !toReclaimer.length || !toMcc.length;
}
async function installSelected() {
  const ids = entryIds(selection), target = $("#batch-target").value;
  if (!ids.length) return;
  // Everything as it stands in the window now; the service copies nothing to another place.
  const places = Object.fromEntries(state.entries.filter(entry => ids.includes(entry.id)).map(entry => [entry.id, entry.places]));
  const request = {entry_ids: ids, target, archive: state.archive, places, ...installRoots()}, fits = questionFits();
  const done = await fileAction(async () => {
    const preview = await api("install/batch/check", request);
    let over = [];  // the full folders the question names, only they take more
    if (preview.full.length && state.settings.allow_over_limit) {
      if (!fits()) return null;
      const warnings = preview.full.map(group => `${gameLabel(group.game)} · ${errorText("target_full", group)} ${t(`over_limit_confirm_${group.kind}`, limitValues(group))}`);
      if (!await ask(warnings.join("\n\n"), {ok: t("install_anyway")})) return null;
      over = preview.full.map(({game, folder, kind}) => ({game, folder, kind}));
    }
    return api("install/batch", {...request, over_limit: over});
  });
  if (done) { selection.clear(); render(); }
}
function showBatchResult(transfer) {
  const results = transfer.results || [], count = status => results.filter(item => item.status === status).length;
  // Only what happened: "2 of 2 installed"; already present only when some were, and refusals as a red warning with their reasons.
  const installed = count("installed"), present = count("present"), rejected = count("rejected"), unconfirmed = count("unconfirmed");
  $("#batch-summary").textContent = [installed || rejected ? t("batch_installed", {installed, total: results.length}) : "",
    present ? t("batch_present", {count: present}) : "", unconfirmed ? t("batch_unconfirmed", {count: unconfirmed}) : ""].filter(Boolean).join(" · ");
  const warnings = results.filter(item => item.status === "rejected" || item.reason === "batch_rollback" || item.reason === "batch_check");
  $("#batch-rejected").hidden = !warnings.length;
  $("#batch-rejected strong").textContent = [rejected ? t("batch_rejected", {count: rejected}) : "",
    warnings.length > rejected ? t("batch_check_folder") : ""].filter(Boolean).join(" · ");
  const groups = new Set();
  $("#batch-failures").innerHTML = warnings.map(item => {
    const message = escapeHTML(errorText(item.reason, item.values));
    if (item.reason === "target_full" && item.values?.needed) {
      const group = JSON.stringify([item.values.game, item.values.folder, item.values.kind]);
      if (groups.has(group)) return "";
      groups.add(group);
      return `<li>${message}</li>`;
    }
    const place = !item.destination || item.reason === "target_exists" ? "" : ` · ${item.destination === "reclaimer" ? t("reclaimer") : "MCC"}`;
    return `<li><strong>${escapeHTML(item.name || t("unnamed"))}</strong>${escapeHTML(place)}: ${message}</li>`;
  }).join("");
  openWindow($("#batch-result"));
  $("#batch-result .close-dialog").focus();
}
async function confirmManyDeletes(count) {
  return count < 10 || await ask(t("delete_many_warning", {count}), {ok: t("delete_file"), danger: true});
}
// Deleting from MCC moves the files into the recycle bin. From one place: a plain question. From several places: each
// place is a box, all ticked, so that a place can be kept. Both say how many files are not archived; archived counts
// only where the archive holds the original unchanged (the service checks its hash), so that the number never reassures wrongly.
async function deleteFromMcc(sources, warning = "") {
  if (!sources.length) return;
  const archive = state.archive, before = standing(), fits = questionFits();
  const named = files => namedTargets([...new Set(files.map(source => source.metadata.digest))].map(digest => ({key: `source:${digest}`,
    metadata: files.find(source => source.metadata.digest === digest).metadata, entry: state.entries.find(entry => entry.digest === digest)})));
  let unarchived;
  try { unarchived = (await api("mcc/delete/check", {archive, source_ids: sources.map(source => source.id)})).unarchived; }
  catch (error) { toast(error.message, true); return; }
  if (!fits()) return;
  const byPlace = new Map();
  sources.forEach(source => { const place = ["temporary", "reclaimer"].includes(source.source_kind) ? source.source_kind : source.profile; byPlace.set(place, [...(byPlace.get(place) || []), source]); });
  const noteFor = files => {
    const count = files.filter(source => unarchived.includes(source.id)).length;
    return [[warning, count ? t("not_archived_count", {count}) : ""].filter(Boolean).join(" "), named(files).hidden].filter(Boolean).join("\n\n");
  };
  const send = async files => {
    if (!await confirmManyDeletes(new Set(files.map(source => source.metadata.digest)).size)) return;
    let changed = false;
    const result = await action(() => api("mcc/delete", {archive, source_ids: files.map(source => source.id), unarchived}), null,
      (message, error) => {
        changed = error.code === "confirm_changed" && standing() === before;
        if (!changed) toast(message, true);
      });
    if (changed && archive === state.archive) return deleteFromMcc(files, t("error_confirm_changed"));
    if (!result) return;
    selection.clear(); render();
    deletedMessage(files, result);
  };
  if (byPlace.size === 1) {
    const confirmKey = byPlace.has("reclaimer") ? "reclaimer_delete_confirm" : "mcc_delete_confirm";
    if (await ask([counted(confirmKey, sources.length, {places: folderLabel([...byPlace.keys()][0])}), noteFor(sources)].filter(Boolean).join(" "), {ok: t("move_to_trash"), danger: true, title: named(sources).title})) send(sources);
    return;
  }
  $("#delete-places").innerHTML = [...byPlace].map(([place, files]) => `<label class="check"><input type="checkbox" value="${escapeHTML(place)}" checked><span>${escapeHTML(`${folderLabel(place)} · ${counted("file_count", files.length)}`)}</span></label>`).join("");
  const chosenFiles = () => $$("#delete-places input:checked").flatMap(input => byPlace.get(input.value));
  const showNote = () => {
    const files = chosenFiles(), note = noteFor(files);
    $("#delete-dialog h2").textContent = named(files).title || t("delete_from_mcc");
    $("#delete-note").textContent = note;
    $("#delete-note").hidden = !note;
  };
  $("#delete-places").onchange = showNote;
  showNote();
  $("#delete-form").onsubmit = event => {
    event.preventDefault();
    const chosen = chosenFiles();
    $("#delete-dialog").close();
    if (chosen.length) send(chosen);
  };
  asked++;  // a question like any other: one asked for before it does not come after it
  openWindow($("#delete-dialog"));
  $("#delete-form .dialog-actions .close-dialog").focus();
}
// A file that did not move (open in another program, for example) does not stop the others; the message names it with
// its place and the reason, and how many are in the recycle bin.
// result.stayed: files left alone because the library does not hold their current content.
function deletedMessage(files, result) {
  if (!result.failed.length && !result.stayed) { toast(t("mcc_deleted")); return; }
  const byId = new Map(files.map(source => [source.id, source]));
  const failed = result.failed.map(({id, reason, code}) => {
    const source = byId.get(id), entry = state.entries.find(entry => entry.digest === source.metadata.digest);
    return t("not_deleted_file", {name: title({metadata: source.metadata, entry}), place: placeLabel(source), reason: t(`delete_reason_${reason}`, {code})});
  });
  toast([result.moved.length ? t("in_trash", {files: counted("file_count", result.moved.length)}) : "", failed.length ? t("not_deleted", {files: failed.join("; ")}) : "",
    result.stayed ? counted("archived_stayed", result.stayed) : ""].filter(Boolean).join(" "), true);
}
// After installing or copying back MCC may still list the old files; the hint comes with that message instead of standing in the detail view.
// Observed on Windows in September 2026: a film copied back shows in MCC at once, a map variant after MCC -> Settings -> My files;
// the same is expected, not measured, for game types.
function doneToast(key) {
  if (key === "installed_done" || key === "copy_back_done") toast(`${t(key)} ${t("reload_hint")}`, false, 7000);
  else if (key === "installed_reclaimer_done") toast(`${t(key)} ${t("reclaimer_refresh_hint")}`, false, 7000);  // Reclaimer's README
  else toast(t(key));
}
// Films are archived and copied back in the background. The copy this call started is recognized by its
// id; it may already have ended, also with an error, when the answer arrives.
function archiveReport({kept = [], repair_backups: backups = [], entry_ids = []}, retries = []) {
  const lines = [];
  if (kept.length) lines.push(t("delete_other_files"), ...kept);
  if (backups.length) lines.push(t("repair_backups"), ...backups);
  if (lines.length) {
    // Never hide a backup notice or a warning for an unrelated retained file.
    const entries = state.entries.filter(e => (entry_ids.includes(e.id) || retries.includes(e.id)) && e.archive_cleanup);
    const paths = new Set(entries.flatMap(e => e.pending_paths || []));
    const scope = !backups.length && kept.length && kept.every(path => paths.has(path))
      ? JSON.stringify(["cleanup", state.archive, entries.map(e => e.id)]) : "";
    toast(lines.join("\n"), true, 15000, scope);
  }
}
async function fileAction(operation, success, failed, retries = []) {
  const before = state.transfer?.id;
  const result = await action(operation, null, failed);
  if (!result) return;
  if (retries.length && result.state && !result.kept?.length) {
    const resolved = new Set(state.entries.filter(e => retries.includes(e.id) && !e.archive_cleanup).map(e => e.id));
    toasts = toasts.filter(one => {
      if (!one.scope) return true;
      const [type, archive, ids] = JSON.parse(one.scope);
      return type !== "cleanup" || state.archive !== archive || !ids.every(id => resolved.has(id));
    });
  }
  const transfer = (result.state || result).transfer || {};
  if (!transfer.id || transfer.id === before) doneToast(success);
  else {
    if (transfer.running) {
      const restore = transfer.destination === "reclaimer" ? "copy_back_reclaimer_started" : "copy_back_started";
      toast(t(transfer.action === "install_batch" ? "batch_started" : transfer.action === "archive" ? "archive_started" : restore));
    }
    watchTransfer(transfer);
  }
  if (success === "archived_done") archiveReport(result, retries);
  return result;
}
function showTransferStatus() {
  const transfer = state.transfer || {};
  const percent = transfer.bytes_total ? Math.min(100, Math.floor(transfer.bytes_done * 100 / transfer.bytes_total)) : 0;
  const restore = transfer.destination === "reclaimer" ? "transfer_restore_reclaimer" : "transfer_restore";
  $("#transfer-status").textContent = !transfer.running ? "" : t(transfer.action === "install_batch" ? "transfer_install" : transfer.action === "archive" ? "transfer_archive" : restore,
    {file: Math.min(transfer.files_done + 1, transfer.files_total), files: transfer.files_total, percent});
}
async function watchTransfer(transfer = state.transfer) {
  // A second fast copy can start before the previous poll. Keep each ID until its own result has been shown.
  if (pendingTransfers.some(job => job.id === transfer.id)) return;
  pendingTransfers.push(transfer);
  if (pendingTransfers.length > 1) return;
  while (pendingTransfers.length) {
    let job = pendingTransfers[0];
    try {
      while (job.running) {
        await new Promise(resolve => setTimeout(resolve, 500));
        try { job = await api(`transfer/status?id=${encodeURIComponent(job.id)}`); }
        catch (error) {
          if (error.code || desktopOffline) throw error;
          continue;
        }
        if (state.transfer?.id === job.id) {
          state.transfer = job;
          showTransferStatus();
        }
      }
      await transferFinished(job);
    } catch (error) {
      closeFailures.set("transfer:" + job.id, error.message);
      toast(error.message, true);
    }
    finally { pendingTransfers.shift(); }
  }
}
// Two copies can run one after the other: the message says which place it is about. A file name already in use names it itself.
function copyBackFailed(place, code, message) {
  toast(code === "target_exists" ? message : `${place === "reclaimer" ? t("reclaimer") : "MCC"} · ${message}`, true);
}
async function transferFinished(completed) {
  const {action: kind, error, error_values: values} = completed;
  if (error) closeFailures.set("transfer:" + completed.id,
    [completed.file, errorText(error, values)].filter(Boolean).join(" · "));
  // A batch already refreshed the folders before reporting completion.
  try { take(await (kind === "restore" ? api("scan", {}) : api("state"))); } catch {}
  if (kind === "archive") {
    settleArchived(completed.archived_sources);
    if (!state.transfer?.running) {
      for (const [id, pending] of archiving) if (pending.film) archiving.delete(id);
    }
  }
  render();
  if (detailKey && $("#detail-dialog").open) renderDetail();
  if (error && kind === "restore") copyBackFailed(completed.destination, error, errorText(error, values));
  else if (error) toast(errorText(error, values), true);
  else if (kind === "install_batch") {
    showBatchResult(completed);
    await new Promise(resolve => $("#batch-result").addEventListener("close", resolve, {once: true}));
  } else doneToast(kind === "archive" ? "films_archived" : completed.destination === "reclaimer" ? "copy_back_reclaimer_done" : "copy_back_done");
  if (kind === "archive") archiveReport(completed);
  if (completed.id && (error || kind === "install_batch")) {
    try { await api("transfer/ack", {id:completed.id}); } catch { /* The service retains the warning. */ }
  }
}
// Untouched base maps (MCC writes them without a name or any change, they only say which map) and unreadable files, with
// path, size, date and "Show file". Base maps can go to the recycle bin, one or all, the same careful way as "Delete from MCC".
// The window stays open while the state goes on; its buttons mean the files that stand in it, and it follows a change.
let filesShown = "";
function listedFiles() { return JSON.stringify([state.skipped_files, state.warnings]); }
function renderFiles() {
  const listed = state.skipped_files;
  filesShown = listedFiles();
  // Of a folder that cannot be read the path has to do: there is no file to show.
  const isFolder = ({path}) => path === state.settings.mcc_root || (state.unreadable_folders || []).includes(path);
  const row = (file, empty) => `<div class="file-row">${empty ? `<strong>${escapeHTML(mapName(file) || t("unknown"))}</strong>` : ""}<span class="file-path path">${pathHTML(file.path)}</span><span class="muted">${escapeHTML([file.size != null ? bytes(file.size) : "", when(file.file_date)].filter(Boolean).join(" · "))}</span><span class="file-buttons">${isFolder(file) ? "" : `<button type="button" class="button secondary reveal-file" data-path="${escapeHTML(file.path)}">${FILE_ICON}${escapeHTML(t("show_file"))}</button>`}${empty ? `<button type="button" class="button danger small delete-empty" data-path="${escapeHTML(file.path)}">${escapeHTML(t("delete_file"))}</button>` : ""}</span></div>`;
  const [unreadable, unlisted] = ["scan_file", "unlisted_original"].map(code => state.warnings.filter(warning => warning.code === code));
  const all = state.skipped_files.length > 1 ? `<button id="delete-all-empty" type="button" class="button danger small">${escapeHTML(t("delete_all"))}</button>` : "";
  // The base maps are named when they are gone, too: that is why the window is open then. Not where another list opened it.
  $("#files-content").innerHTML = (listed.length || !unreadable.length && !unlisted.length ? `<div class="files-heading"><h2>${escapeHTML(t("empty_files"))} <span class="muted">(${listed.length})</span></h2>${all}</div>${listed.map(file => row(file, true)).join("")}` : "") +
    (unreadable.length ? `<h2>${escapeHTML(t("unreadable_files"))} <span class="muted">(${unreadable.length})</span></h2>${unreadable.map(file => row(file, false)).join("")}` : "") +
    (unlisted.length ? `<h2>${escapeHTML(t("unlisted_files"))} <span class="muted">(${unlisted.length})</span></h2>${unlisted.map(file => row(file, false)).join("")}` : "");
  $$("#files-content .reveal-file").forEach(button => button.onclick = () => revealFile({path: button.dataset.path}));
  $$("#files-content .delete-empty").forEach(button => button.onclick = () => deleteEmptyFiles(listed.filter(file => file.path === button.dataset.path)));
  if (all) $("#delete-all-empty").onclick = () => deleteEmptyFiles(listed);
}
function openFiles() { renderFiles(); openWindow($("#files-dialog")); }
async function deleteEmptyFiles(shown) {
  const archive = state.archive, files = shown.map(({path, sha256}) => ({path, sha256}));
  if (!await ask(counted("empty_delete_confirm", files.length), {ok: t("move_to_trash"), danger: true})) return;
  const result = await action(() => api("mcc/delete-empty", {archive, files}));
  if (!result) return;
  const failed = result.failed.map(({path, reason, code}) => `${path} (${t(`delete_reason_${reason}`, {code})})`);
  toast(!failed.length ? t("mcc_deleted") : [result.moved.length ? t("in_trash", {files: counted("file_count", result.moved.length)}) : "",
    t("not_deleted", {files: failed.join("; ")})].filter(Boolean).join(" "), Boolean(failed.length));
}
// Settings in five tabs. Design and Cards use the header's own controls and act and save at once, as the header
// does; MCC & library and Images keep "Save settings" and "Cancel", closing without saving drops their changes.
// settings.json is the one source; the browser's copy of style and theme ("whfm-look") only avoids a flash on load.
const BADGES = ["installed", "archived", "temporary", "profiles", "folder", "reclaimer", "labels"];
// The settings show one card per type as it looks with the chosen places: the first of that type in the library or
// under MCC files, else a blank one; a place opens the same menu as the right-click.
function renderCardSamples() {
  const host = $("#card-samples");
  const focused = host.contains(document.activeElement) ? document.activeElement.closest("[data-slot]") : null;
  const keep = focused && [focused.dataset.kind, focused.dataset.slot];
  const library = items("library"), mcc = items("discover");
  for (const sample of $$(".card-sample", host)) {
    const kind = sample.dataset.sampleKind;
    try {
      const item = library.find(entry => kindOf(entry.metadata) === kind) || mcc.find(source => kindOf(source.metadata) === kind)
        || {key: "", metadata: {kind, game: "Halo3", digest: "00", name: "", description: ""}, entry: null, sources: []};
      sample.innerHTML = card(item, {sample: true});
    } catch (error) {  // a broken preview must never stop the page or the other previews from rendering
      sample.innerHTML = "";
      console.error(error);
    }
  }
  if (keep) host.querySelector(`[data-kind="${keep[0]}"][data-slot="${keep[1]}"]`)?.focus();
}
// Use the gallery's actual column width, also when it is empty. Read only on opening or resizing; no timer or redraw.
function sizeCardSamples() {
  const width = parseFloat(getComputedStyle($("#grid")).gridTemplateColumns);
  if (Number.isFinite(width) && width > 0) $("#card-samples").style.setProperty("--sample-width", `${width}px`);
}
// The menu of one place: the fields of that type (those above the current level marked), then "Empty" and "Default",
// the current choice ticked. Arrow keys, Home and End move, Enter chooses, Escape closes.
let fieldMenu = null;
function openFieldMenu(kind, place, {x = 0, y = 0, anchor = null, key = ""} = {}) {
  closeFieldMenu(false);
  const menu = $("#field-menu"), isType = place === "kind", meta = {kind};
  const chosen = isType ? (state.settings.card_type_labels?.[kind] === false ? "hide" : "show")
    : state.settings.card_fields?.[kind]?.[place] || "default";
  const option = value => {
    const level = value in FIELDS ? fieldLevel(value, meta) : 1, checked = value === chosen;
    return `<button type="button" role="menuitemradio" aria-checked="${checked}" data-value="${value}" tabindex="-1"><span class="field-menu-check" aria-hidden="true">${checked ? "✓" : ""}</span><span>${escapeHTML(isType ? t(`card_type_${value}`) : fieldName(value))}</span>${level > detailLevel() ? `<span class="level-hint">${escapeHTML(t("from_level", {level}))}</span>` : ""}</button>`;
  };
  menu.setAttribute("aria-label", `${t(KIND_TITLES[kind])} · ${t(isType ? "card_type_label" : `card_place_${place}`)}`);
  menu.innerHTML = isType ? ["show", "hide"].map(option).join("")
    : CARD_FIELDS[kind].map(option).join("") + '<div class="field-menu-separator" role="separator"></div>' + option("none") + option("default");
  fieldMenu = {kind, place, settings: Boolean(anchor), key};
  // Inside an open settings window the menu must be part of it: everything outside a modal dialog is inert.
  const host = anchor?.closest("dialog") || document.body;
  if (menu.parentElement !== host) host.append(menu);
  menu.hidden = false;
  if (menu.showPopover) menu.showPopover();  // above an open settings window too
  const box = menu.getBoundingClientRect(), at = anchor ? anchor.getBoundingClientRect() : {left: x, bottom: y};
  menu.style.left = `${Math.max(8, Math.min(at.left, innerWidth - box.width - 8))}px`;
  menu.style.top = `${Math.max(8, Math.min(at.bottom + (anchor ? 4 : 0), innerHeight - box.height - 8))}px`;
  (menu.querySelector('[aria-checked="true"]') || menu.querySelector("[role=menuitemradio]")).focus();
}
function closeFieldMenu(restoreFocus = true) {
  if (!fieldMenu) return;
  const menu = $("#field-menu"), was = fieldMenu;
  fieldMenu = null;
  if (menu.hidePopover && menu.matches(":popover-open")) menu.hidePopover();
  menu.hidden = true;
  if (!restoreFocus) return;
  const target = was.settings ? $(`#card-samples [data-kind="${was.kind}"][data-slot="${was.place}"]`)
    : was.key && $(`#grid .card-open[data-key="${CSS.escape(was.key)}"]`);
  target?.focus();
}
function setCardField(kind, place, value) {
  const next = structuredClone(state.settings.card_fields || {}), forKind = next[kind] || {};
  if (value === "default") delete forKind[place]; else forKind[place] = value;
  if (Object.keys(forKind).length) next[kind] = forKind; else delete next[kind];
  setDisplay({card_fields: next});  // acts and saves at once, like the other display settings
}
function chooseField(value) {
  if (!fieldMenu) return;
  if (fieldMenu.place === "kind") setDisplay({card_type_labels: {...state.settings.card_type_labels, [fieldMenu.kind]: value === "show"}});
  else setCardField(fieldMenu.kind, fieldMenu.place, value);
  closeFieldMenu();
}
function fieldMenuKeys(event) {
  const options = $$("#field-menu [role=menuitemradio]"), index = options.indexOf(document.activeElement);
  const move = {ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: options.length - 1}[event.key];
  if (move !== undefined) { event.preventDefault(); options[(move + options.length) % options.length].focus(); }
  else if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeFieldMenu(); }
  else if (event.key === "Tab") { event.preventDefault(); closeFieldMenu(); }
}
function settingsValues() {
  const fields = $("#settings-form").elements;
  return {mcc_root: fields.mcc_root.value, archive_root: fields.archive_root.value, reclaimer_root: fields.reclaimer_root.value, profile: fields.profile.value,
    allow_over_limit: fields.allow_over_limit.checked, keep_originals: fields.keep_originals.checked, large_size: Number(fields.large_size.value)};
}
// The controls that act at once show the settings as they are (also after a save failed and the saved ones came back).
function syncSettingsControls() {
  const settings = state.settings, fields = $("#settings-form").elements;
  // Change the translated label only; the selected target and unsaved fields stay untouched.
  for (const option of fields.profile.options) if (option.value === "temporary") option.textContent = t("temporary_short");
  $$("[data-setting]").forEach(group => group.querySelectorAll("button").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.value === String(settings[group.dataset.setting])))));
  BADGES.forEach(badge => { fields[`badge_${badge}`].checked = !(settings.hidden_badges || []).includes(badge); });
  ["show_date", "show_time", "show_seconds", "never_lookup", "show_ratings", "half_stars"].forEach(name => { fields[name].checked = Boolean(settings[name]); });
  fields.half_stars.closest("label").hidden = !settings.show_ratings;
  fields.show_reclaimer.checked = settings.show_reclaimer !== false;
  fields.time_basis.value = settings.time_basis || "then";
  const names = languages => languages.map(({code, name}) => `<option value="${code}" lang="${code}">${escapeHTML(name)}</option>`).join("");
  fields.language.innerHTML = names(readyLanguages());
  fields.language.value = lang;
  fields.map_names.innerHTML = `<option value="auto">${escapeHTML(t("map_names_auto"))}</option><option value="file">${escapeHTML(t("map_names_file"))}</option>${
    names(state.languages.filter(({code}) => dictionaries[code] || code === settings.map_names))}`;  // the chosen one also without its file
  fields.map_names.value = settings.map_names || "auto";
  if (!$("#language-choices").children.length) {
    $("#language-choices").innerHTML = readyLanguages().map(({code, name}) => `<label class="check"><input type="checkbox" value="${code}"><span lang="${code}">${escapeHTML(name)}</span></label>`).join("");
    $$("#language-choices input").forEach(box => box.onchange = () => {
      const others = state.settings.languages.filter(code => code !== box.value);
      setDisplay({languages: box.checked ? [...others, box.value] : others});  // a new one goes to the end
    });
  }
  $$("#language-choices input").forEach(box => { box.checked = settings.languages.includes(box.value); });
  renderCardSamples();
}
function showTab(name) {
  closeFieldMenu(false);
  if (name === "updates" && $("#panel-updates").hidden) refreshUpdateTab();
  $$("#settings-form [data-tab]").forEach(tab => { const on = tab.dataset.tab === name; tab.setAttribute("aria-selected", String(on)); tab.tabIndex = on ? 0 : -1; });
  $$("#settings-form > .tab-panels > .tab-panel").forEach(panel => { panel.hidden = panel.id !== `panel-${name}`; });
  $("#settings-actions").hidden = !["mcc", "images"].includes(name);
}
function showCardsTab(name) {
  closeFieldMenu(false);
  $$("[data-cards-tab]").forEach(tab => { const on = tab.dataset.cardsTab === name; tab.setAttribute("aria-selected", String(on)); tab.tabIndex = on ? 0 : -1; });
  $$("#card-samples > .tab-panel").forEach(panel => { panel.hidden = panel.id !== `cards-panel-${name}`; });
}
// Screenshots with a kept original can be made again after the large view size changed (counted for the saved size). The
// service does it in the background; meanwhile the settings show how far it is, and afterwards what could not be made.
let rebuildTimer, rebuildDone = "";
function showRebuild() {
  const count = state.screenshots_to_rebuild || 0, job = state.rebuild?.library === state.archive ? state.rebuild : {};
  $("#rebuild-shots").hidden = job.running || !count;
  $("#rebuild-shots").textContent = counted("rebuild_shots", count);
  $("#rebuild-status").textContent = job.running ? t("rebuild_progress", job) : job.id && job.id === rebuildDone ? rebuildResult(job) : "";
  $("#rebuild-cancel").hidden = !job.running || Boolean(job.reason);
  const missing = job.running ? [] : job.missing || [];
  $("#rebuild-missing").hidden = !missing.length;
  $("#rebuild-missing").textContent = missing.length ? `${counted("rebuilt_missing", missing.length)} ${missing.map(shot => `${shot.entry || t("unnamed")} (${shot.file})`).join(", ")}` : "";
}
function rebuildResult(job) { return [counted("rebuilt_done", job.rebuilt), job.error ? errorText(job.error) : ""].filter(Boolean).join(" "); }
async function startRebuild(path) {
  if (!await action(() => api(`screenshots/${path}`, {}))) return;
  showRebuild();
  if (state.rebuild.running) watchRebuild(); else rebuildFinished();
}
function watchRebuild() {
  clearTimeout(rebuildTimer);
  rebuildTimer = setTimeout(async () => {
    try { state.rebuild = await api("screenshots/status"); } catch { watchRebuild(); return; }
    if (!state.rebuild.running) { rebuildFinished(); return; }
    showRebuild();
    watchRebuild();
  }, 1000);
}
async function rebuildFinished() {
  clearTimeout(rebuildTimer);
  try { take(await api("state")); } catch {}
  const job = state.rebuild;
  rebuildDone = job.id;
  render();
  if (detailKey && $("#detail-dialog").open) renderDetail();
  showRebuild();
  toast([rebuildResult(job), job.missing.length ? counted("rebuilt_missing", job.missing.length) : ""].filter(Boolean).join(" "), Boolean(job.error || job.missing.length));
}
let settingsOpened = {};  // only what differs from this is saved, so that nothing of another window goes back to an old value
function openSettings() {
  const settings = state.settings, fields = $("#settings-form").elements, names = state.profile_names || {};
  formError($("#settings-form"));
  fields.mcc_root.value = settings.mcc_root;
  fields.reclaimer_root.value = settings.reclaimer_root;
  fields.archive_root.value = settings.archive_root;
  // The default install target: a profile by its ID and gamertag, or Temporary.
  fields.profile.innerHTML = [...state.profiles.map(profile => `<option value="${escapeHTML(profile)}">${escapeHTML(names[profile] ? `${profile} — ${names[profile]}` : profile)}</option>`),
    `<option value="temporary">${escapeHTML(t("temporary_short"))}</option>`].join("");
  // The profile chosen before, also while its folder is away and the first one stands in for it: saving keeps the choice.
  const chosen = state.chosen_profile || settings.profile || "temporary";
  if (chosen !== "temporary" && !state.profiles.includes(chosen)) fields.profile.add(new Option(`${names[chosen] ? `${chosen} — ${names[chosen]}` : chosen} · ${t("not_in_mcc")}`, chosen), 0);
  fields.profile.value = chosen;
  fields.allow_over_limit.checked = Boolean(settings.allow_over_limit);
  fields.keep_originals.checked = Boolean(settings.keep_originals);
  fields.large_size.value = String(settings.large_size);
  settingsOpened = settingsValues();
  syncSettingsControls();
  showRebuild();
  showCreatorStatus();
  showTab("design");
  showCardsTab("general");
  sizeCardSamples();
  openWindow($("#settings-dialog"));
}
// An error stands in the form's own window; without a message it goes away.
function formError(form, message = "") {
  const line = $(".form-error", form);
  line.textContent = message;
  line.hidden = !message;
}
// What just failed, said in the form alone and brought into sight there.
function formFailed(form, message) { formError(form, message); $(".form-error", form).scrollIntoView({block: "nearest"}); }
// Assignment choices are drafts. Editing a shared label is a separate, explicitly saved operation.
let labeledEntries = [], editingLabel = null, labelArchive = null;
function labelChoices(preserve = false) {
  const list = $("#label-list"), drafts = new Map(), scroll = list.scrollTop;
  if (preserve) for (const box of $$("input",list)) {
    if (!box.indeterminate && String(box.checked) !== box.dataset.before) drafts.set(box.value, box.checked);
  }
  list.replaceChildren();
  for (const label of state.labels) {
    const row = document.createElement("div");
    row.className = "label-choice";
    const description = escapeHTML(t("label_edit") + " · " + label.name);
    row.innerHTML = `<label class="check"><input type="checkbox" value="${escapeHTML(label.id)}"><span>${labelIcon(label)}${escapeHTML(label.name)}</span></label>
      <button class="icon-button" type="button" title="${description}" aria-label="${description}" data-edit-label="${escapeHTML(label.id)}">
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M10 3.5l2.5 2.5M2 14l3.3-.8 8.3-8.3a1.8 1.8 0 0 0-2.5-2.5l-8.3 8.3z"/></svg>
      </button>`;
    const box = $("input",row);
    const count = labeledEntries.filter(entry => entry.label_ids.includes(label.id)).length;
    box.checked = count === labeledEntries.length;
    box.indeterminate = count > 0 && !box.checked;
    box.dataset.before = box.indeterminate ? "some" : String(box.checked);
    if (drafts.has(label.id)) { box.indeterminate = false; box.checked = drafts.get(label.id); }
    $("button", row).onclick = () => openLabelEditor(label);
    list.append(row);
  }
  $("#label-choices").hidden = !state.labels.length;
  list.scrollTop = preserve ? scroll : 0;
}

function refreshLabelChoices() {
  const byID = new Map(state.entries.map(entry => [entry.id, entry]));
  labeledEntries = labeledEntries.map(entry => byID.get(entry.id) || entry);
  labelChoices(true);
}

function openLabelEditor(label) {
  const form = $("#label-edit-form");
  editingLabel = label;
  form.elements.name.value = label.name;
  form.elements.as_list.checked = label.as_list;
  form.elements.as_list.closest("label").hidden = !label.map_count && !label.as_list && !labeledEntries.some(entry => entry.metadata.kind === "map");
  formError(form);
  openWindow($("#label-edit-dialog"));
  form.elements.name.select();
}

async function editSharedLabel(remove) {
  const form = $("#label-edit-form"), label = editingLabel, dialog = $("#label-edit-dialog");
  if (!label || !dialog.open || form.inert || labelArchive !== state.archive) return;
  const request = {archive:labelArchive, label_id:label.id, revision:label.revision};
  const name = form.elements.name.value.trim(), asList = form.elements.as_list.checked;
  const noChange = !remove && name === label.name && asList === label.as_list;
  if (noChange) { dialog.close(); return; }
  if (remove) {
    if (!await ask(t("label_delete_confirm", {name:label.name}), {ok:t("label_delete"), danger:true})) return;
  } else {
    if (!name) { formFailed(form, t("error_label_name")); return; }
    if (name !== label.name) Object.assign(request, {name, previous:label.name});
    if (asList !== label.as_list) request.as_list = asList;
  }
  if (!dialog.open || editingLabel !== label || labelArchive !== state.archive) return;
  const result = await action(() => whileSaving(form, () => api(remove ? "label/delete" : "label/edit", request)),
    remove ? "label_deleted" : "labels_saved", (message, error) => {
      if (!dialog.open || editingLabel !== label || labelArchive !== state.archive) return;
      const now = state.labels.find(other => other.id === label.id);
      if ($("#label-dialog").open) refreshLabelChoices();
      if (error.code === "label_missing" || !now) {
        dialog.close();
        if ($("#label-dialog").open) {
          ($("#label-list input") || $("#label-form").elements.name).focus();
          formFailed($("#label-form"), message);
        } else {
          ($("#label-filter").hidden ? $("#search") : $("#label-filter")).focus();
          toast(message, true);
        }
        return;
      }
      if (now.revision !== label.revision) {
        // Keep only the fields the user actually edited. Other fields follow the new revision.
        const draft = form.elements.name.value;
        openLabelEditor(now);
        if (name !== label.name) form.elements.name.value = draft;
        if (asList !== label.as_list) {
          form.elements.as_list.closest("label").hidden = false;
          form.elements.as_list.checked = asList;
        }
      }
      formFailed(form, message);
    });
  if (!result || !dialog.open || labelArchive !== state.archive || editingLabel !== label) return;
  dialog.close();
  if (!$("#label-dialog").open) {  // opened for the chosen label of the library
    if (remove) $("#label-filter").focus();
    return;
  }
  refreshLabelChoices();
  ($(`[data-edit-label="${CSS.escape(label.id)}"]`) || $("#label-list input") || $("#label-form").elements.name).focus();
}

function openLabelDialog(chosen) {
  labeledEntries = chosen.filter(canBeLabeled).map(item => item.entry);
  if (!labeledEntries.length) return;
  labelArchive = state.archive;
  $("#label-dialog-title").textContent = labeledEntries.length === 1 ? title(chosen.find(canBeLabeled)) :
    labeledEntries.every(entry => entry.metadata.kind === "map") ? counted("labels_for", labeledEntries.length) :
    t("labels") + " · " + counted("results", labeledEntries.length);
  labelChoices();
  $("#label-form").elements.name.value = "";
  const fields = $("#label-form").elements;
  fields.as_list.checked = false;
  fields.as_list.closest("label").hidden = true;
  fields.name.oninput = () => {
    const hidden = !fields.name.value.trim() || !labeledEntries.some(entry => entry.metadata.kind === "map");
    fields.as_list.closest("label").hidden = hidden;
    if (hidden) fields.as_list.checked = false;
  };
  formError($("#label-form"));
  openWindow($("#label-dialog"));
  if (!state.labels.length) $("#label-form").elements.name.focus();
}
async function saveLabels(event) {
  event.preventDefault();
  const form = event.target;
  formError(form);
  const changed = $$("#label-list input").filter(box => !box.indeterminate && String(box.checked) !== box.dataset.before);
  const request = {archive:labelArchive, entry_ids: labeledEntries.map(entry => entry.id), add: changed.filter(box => box.checked).map(box => box.value),
    remove: changed.filter(box => !box.checked).map(box => box.value), name: form.elements.name.value, as_list: form.elements.as_list.checked};
  if (!request.add.length && !request.remove.length && !request.name.trim()) { $("#label-dialog").close(); return; }
  if (await action(() => whileSaving(form, () => api("label/assign", request)), "labels_saved", message => formError(form, message))) $("#label-dialog").close();
}
function chosenLabel() { return state.labels.find(label => label.id === $("#label-filter").value); }
// The chosen label's own window: name, list setting and deleting. It is the one the assignment window opens, too.
function editChosenLabel() {
  const label = chosenLabel();
  if (!label) return;
  labeledEntries = [];
  labelArchive = state.archive;
  openLabelEditor(label);
}
// Installing a list into a profile, or switching to it from another one. The window always shows what would happen now, by
// name; the button does exactly that, and when something changed meanwhile, the new preview comes first.
// It belongs to the MCC folder it opened with; when that is another one by now, it closes.
let listWindow = {label: null, switching: false, removing: false, plan: null, request: 0, mcc_root: ""};
function openListDialog(switching, removing = false) {
  const label = chosenLabel(), form = $("#list-form"), fields = form.elements;
  const profiles = removing && label ? listProfiles(label) : state.profiles;
  if (!label?.as_list || !profiles.length) return;
  listWindow = {label, switching, removing, plan: null, request: listWindow.request + 1, mcc_root: state.settings.mcc_root};
  nameList(label.name);
  $("#list-go").textContent = t(removing ? "list_remove" : switching ? "list_switch_go" : "list_install_go");
  $("#list-go").className = `button ${removing ? "danger" : "primary"}`;
  $("#list-profile-label").textContent = t(removing ? "list_remove_from" : "list_profile");
  fields.list_profile.innerHTML = profiles.map(profile => `<option value="${escapeHTML(profile)}">${escapeHTML(folderLabel(profile))}</option>`).join("");
  fields.list_profile.value = profiles.includes(state.settings.profile) ? state.settings.profile : profiles[0];
  $("#list-from-row").hidden = !switching;
  fields.list_from.innerHTML = `<option value="">${escapeHTML(t("list_from_choose"))}</option>` + state.labels.filter(other => other.as_list && other.map_count && other.id !== label.id).map(other => `<option value="${other.id}">${escapeHTML(other.name)}</option>`).join("");
  const suggest = () => { fields.list_from.value = state.installed_lists[fields.list_profile.value] || ""; if (fields.list_from.selectedIndex < 0) fields.list_from.value = ""; };
  suggest();
  fields.list_profile.onchange = () => { suggest(); previewList(); };
  fields.list_from.onchange = () => previewList();
  openWindow($("#list-dialog"));
  previewList();
}
function nameList(name) {
  $("#list-dialog-title").textContent = listWindow.removing ? `${t("list_remove")} · ${name}` : t(listWindow.switching ? "list_switch_title" : "list_install_title", {name});
}
function listRequest() {
  const fields = $("#list-form").elements;
  const list = listWindow.label.id, place = {mcc_root: listWindow.mcc_root, profile: fields.list_profile.value};
  return listWindow.removing ? {...place, label_id: null, from_id: list} : {...place, label_id: list, from_id: listWindow.switching ? fields.list_from.value : null};
}
function closeListOfAnotherFolder(error) {
  if (error.code !== "batch_location_changed") return false;
  $("#list-dialog").close();
  toast(error.message, true);
  return true;
}
async function previewList(note = "") {
  const request = ++listWindow.request, body = listRequest();
  listWindow.plan = null;
  showListPlan(note);
  if (listWindow.switching && !body.from_id) return;
  try {
    const plan = await api("list/plan", body);
    if (request !== listWindow.request) return;  // another choice was made meanwhile
    listWindow.plan = plan;
    showListPlan(note);
  } catch (error) { if (request === listWindow.request && !closeListOfAnotherFolder(error)) $("#list-preview").innerHTML = `${note}<div class="blocked" role="alert">${escapeHTML(error.message)}</div>`; }
}
function listReason({name, reason, values, path}) {
  if (reason === "batch_check") return t("batch_check_folder");
  if (reason === "file_changed") return [name, t("list_changed")].filter(Boolean).join(" · ");
  return [name, t(["in_use", "not_held", "changed", "database"].includes(reason) ? `list_${reason}` : `error_${reason}`, values?.reason ? {reason: t(`trash_reason_${values.reason}`)} : {}), path].filter(Boolean).join(": ");
}
function showListPlan(note = "") {
  const plan = listWindow.plan;
  const complete = plan && !plan.blocked && !plan.coming.length && !plan.leaving.length;
  $("#list-go").hidden = !plan || plan.blocked || complete && (listWindow.removing || state.installed_lists[plan.profile] === plan.label_id);
  if (!plan) { $("#list-preview").innerHTML = note; return; }
  nameList(listWindow.removing ? plan.from_name : plan.name);  // another window may have renamed one since
  if (plan.from_id && listWindow.switching) $("#list-form").elements.list_from.selectedOptions[0].textContent = plan.from_name;
  const several = plan.places.length > 1, inGame = (place, text) => several ? `${gameLabel(place.game)}: ${text}` : text, group = (key, entries) => entries.length ? `<h3>${escapeHTML(t(key))} <span class="muted">(${entries.length})</span></h3><p>${escapeHTML(
    entries.map(entry => several ? `${entry.name || t("unnamed")} (${gameLabel(entry.game)})` : entry.name || t("unnamed")).join(", "))}</p>` : "";
  const files = plan.leaving.reduce((sum, item) => sum + item.copies, 0);
  const outgoing = !files ? "" : `<h3>${escapeHTML(t("list_leaving"))} (${plan.leaving.length}) · ${escapeHTML(counted("file_count", files))}</h3>` +
    plan.places.map(({game}) => {
      const entries = plan.leaving.filter(item => item.game === game);
      if (!entries.length) return "";
      const names = entries.map(item => {
        const details = [item.copies > 1 && counted("file_count", item.copies), item.shared && t("list_shared")].filter(Boolean);
        return `<bdi>${escapeHTML(item.name || t("unnamed"))}</bdi>` + (details.length ? ` (${escapeHTML(details.join(", "))})` : "");
      });
      return `<p><strong>${escapeHTML(gameLabel(game))} (${entries.length})</strong><br>${names.join(", ")}</p>`;
    }).join("");
  const reasons = [...plan.problems.map(listReason), ...plan.places.filter(place => place.missing).map(place => inGame(place, counted("list_missing_places", place.missing, {profile: folderLabel(plan.profile)})))];
  const others = plan.places.reduce((sum, place) => sum + place.others, 0), limited = plan.places.find(place => place.limit);
  $("#list-preview").innerHTML = note + (reasons.length ? `<div class="blocked" role="alert"><strong>${escapeHTML(t("list_blocked"))}</strong><ul>${reasons.map(reason => `<li>${escapeHTML(reason)}</li>`).join("")}</ul></div>` : "") +
    (complete ? `<p>${escapeHTML(t(listWindow.removing ? "list_remove_none" : "list_complete"))}</p>` : "") + outgoing + group("list_coming", plan.coming) + group("list_staying", plan.staying) +
    `<p class="muted">${escapeHTML([others ? counted("list_others", others) : "", limited ? inGame(limited, t("list_places", {used: limited.used, after: limited.after, limit: limited.limit})) : ""].filter(Boolean).join(" · "))}</p>`;
}
async function runList(event) {
  event.preventDefault();
  if (!listWindow.plan || $("#list-go").hidden) return;
  const apply = () => api("list/apply", {...listRequest(), token: listWindow.plan.token});
  const box = html => `<div class="blocked" role="alert">${html}</div>`, line = text => `<li>${escapeHTML(text)}</li>`;
  const result = await action(() => whileSaving(event.target, apply), null, (message, error) => {
    if (closeListOfAnotherFolder(error)) return;
    if (error.code === "not_list") {
      listWindow.plan = null;
      listWindow.request++;
      showListPlan(box(escapeHTML(message)));
    } else previewList(box(escapeHTML(message)));
  });
  if (!result) return;
  if (result.done) {
    $("#list-dialog").close();
    if (listWindow.removing) $("#label-filter").focus();
    toast([result.installed.length ? t("list_installed", {count: result.installed.length}) : "", result.removed.length ? counted("list_removed", result.removed.length) : "",
      result.removed_files > result.removed.length ? t("list_removed_files", {files:counted("file_count", result.removed_files)}) : "",
      result.installed.length ? t("reload_hint") : ""].filter(Boolean).join(" ") || t("list_complete"), false, 7000);
  } else if (result.plan) { listWindow.plan = result.plan; listWindow.request++; showListPlan(result.changed ? box(escapeHTML(t("list_changed"))) : ""); }
  else previewList(box(`<strong>${escapeHTML(t("list_stopped"))}</strong> ${escapeHTML(listReason(result.failed))}<ul>${[
    result.removed.length ? t("list_done_removed", {names: result.removed.join(", ")}) : result.partly || result.unconfirmed_restores?.length ? "" : t("list_done_removed_none"),
    result.partly ? t("list_partly", result.partly) : "",
    ...(result.catalog_errors || []).map(item => [item.name, t("list_database"), item.path].filter(Boolean).join(" · ")),
    ...(result.unconfirmed_restores || []).map(item => [item.name, t("list_check_restore", {path:item.path}),
      item.reason === "target_exists" ? errorText(item.reason, {destination:"MCC"}) :
        item.reason && item.reason !== "batch_check" ? listReason({...item, name:"", path:""}) : ""].filter(Boolean).join(" · ")),
    result.installed.length ? t("list_done_installed", {names: result.installed.join(", ")}) : result.unconfirmed?.length || listWindow.removing ? "" : t("list_done_installed_none"),
    ...(result.unconfirmed || []).map(item => [item.name, t("list_check_copy", {path:item.path}),
      Number.isInteger(item.count) && item.limit ? `${item.count}/${item.limit}` : ""].filter(Boolean).join(" · "))
  ].filter(Boolean).map(line).join("")}</ul>`));
}
// One draft per opening. Previews never write a file. Saving sends either a file or a screenshot ID.
let editedFolder = null;
function folderImageURL(id) { return `/api/folder-image/${encodeURIComponent(id)}`; }
function discardCoverPreview() {
  const preview = $("#folder-preview");
  if (preview.src.startsWith("blob:")) URL.revokeObjectURL(preview.src);
  preview.removeAttribute("src");
  preview.hidden = true;
  $("#folder-file-name").hidden = true;
  $("#folder-upload").value = "";
}
function chooseCover({file, shot, remove} = {}) {
  discardCoverPreview();
  formError($("#folder-form"));
  editedFolder.change = file ? {file} : shot ? {shot_id: shot.id} : remove ? {remove_cover: true} : {};
  const preview = $("#folder-preview");
  const url = file ? URL.createObjectURL(file) : shot ? imageURL(shot, largestImage(shot))
    : !remove && editedFolder.cover_id ? folderImageURL(editedFolder.cover_id) : "";
  if (url) {
    // TIFF and some other accepted formats have no preview in every browser.
    preview.onerror = () => {
      if (preview.src !== url) return;
      preview.hidden = true;
      const fallback = $("#folder-file-name");
      fallback.textContent = file?.name || t("error_image_missing");
      fallback.hidden = false;
    };
    preview.src = url;
    preview.hidden = false;
  }
  $("#folder-remove").hidden = !url;
  $$("#folder-shots button").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.shot === shot?.id)));
}
function prepareCoverPicker(entryFolder) {
  const picker = $("#folder-picker"), upload = $("#folder-upload");
  upload.accept = [...IMAGE_TYPES, ".avif", ".bmp", ".tif", ".tiff"].join(",");
  upload.onchange = () => { if (upload.files.length) chooseCover({file: upload.files[0]}); };
  $("#folder-choose").onclick = () => upload.click();
  $("#folder-remove").onclick = () => { chooseCover({remove: true}); $("#folder-choose").focus(); };
  const members = items("library").filter(item => item.entry.folder_id === entryFolder.id);
  const shots = members.flatMap(item => item.entry.screenshots.map((shot, index) =>
    ({shot, name: `${title(item)} · ${shotName(shot, index)}`})).filter(({shot}) => largestImage(shot)));
  picker.open = false;
  picker.hidden = !shots.length;
  $("#folder-shots").innerHTML = shots.map(({shot, name}) =>
    `<button type="button" data-shot="${shot.id}" title="${escapeHTML(name)}" aria-label="${escapeHTML(name)}"><img src="${imageURL(shot, shot.thumbnail_available !== false ? "480" : shot.variants?.["960"] ? "960" : "gr")}" alt="" loading="lazy" draggable="false"></button>`).join("");
  $$("#folder-shots button").forEach((button, index) => {
    button.onclick = () => chooseCover({shot: shots[index].shot});
  });
  chooseCover();
}
function openFolderDialog(entryFolder) {
  editedFolder = entryFolder ? {...entryFolder, archive: state.archive} : null;
  const form = $("#folder-form");
  $("#folder-dialog-title").textContent = t(entryFolder ? "edit_folder" : "new_folder_title");
  form.elements.name.value = entryFolder?.name || "";
  form.elements.description.value = entryFolder?.description || "";
  const games = Object.keys(state.folder_kinds).filter(id => state.folder_kinds[id].includes(kind));
  $("#folder-games").hidden = games.length < 2;
  $("#folder-game-options").innerHTML = games.map(id =>
    `<label class="check"><input type="checkbox" name="game" value="${id}" ${entryFolder?.games.includes(id) ? "checked" : ""}><span>${escapeHTML(gameLabel(id))}</span></label>`
  ).join("");
  const allGames = form.elements.all_games, boxes = $$("#folder-game-options input");
  allGames.checked = !entryFolder?.games.length;
  allGames.onchange = () => {
    if (allGames.checked) boxes.forEach(box => box.checked = false);
    else if (!boxes.some(box => box.checked)) (boxes.find(box => box.value === game) || boxes[0]).checked = true;
  };
  boxes.forEach(box => box.onchange = () => { allGames.checked = !boxes.some(box => box.checked); });
  // Setting a radio group's value to "" can leave the preceding folder's color checked.
  for (const choice of form.elements.color) choice.checked = choice.value === (entryFolder?.color || "");
  formError(form);
  $("#folder-picture").hidden = !entryFolder;
  if (entryFolder) prepareCoverPicker(entryFolder);
  folderBaseline = JSON.stringify([...new FormData(form)]);
  openWindow($("#folder-dialog"));
  $("#folder-scroll").scrollTop = 0;
  form.elements.name.focus();
}
// Another window changed the folder: what was not touched here shows how it is now, what was typed stays, and the next click
// counts for that.
function renewFolderDialog(form, now) {
  const draft = editedFolder, fields = form.elements, boxes = $$("#folder-game-options input");
  for (const key of ["name", "description"]) if (fields[key].value === draft[key]) fields[key].value = now[key];
  if (fields.color.value === draft.color) for (const choice of fields.color) choice.checked = choice.value === now.color;
  if (String(boxes.filter(box => box.checked).map(box => box.value).sort()) === String(draft.games)) {
    boxes.forEach(box => { box.checked = now.games.includes(box.value); });
    fields.all_games.checked = !now.games.length;
  }
  for (const key of ["name", "description", "color", "cover_id", "games"]) draft[key] = now[key];
  if (!Object.keys(draft.change).length) chooseCover();
}
async function saveFolder(event) {
  event.preventDefault();
  const form = event.target, values = {name: form.elements.name.value, description: form.elements.description.value, color: form.elements.color.value};
  if (!values.name.trim()) return;
  const draft = editedFolder;
  const games = $$("#folder-game-options input:checked").map(box => box.value).sort();
  if (!draft || JSON.stringify(games) !== JSON.stringify(draft.games)) values.games = games;
  formError(form);
  const save = () => {
    if (!draft) return api("folder/create", {kind, ...values});
    const previous = Object.fromEntries(["name", "description", "color", "cover_id", "games"].map(key => [key, draft[key]]));
    const edit = {folder_id: draft.id, archive: draft.archive, previous, ...values};
    const {file, ...change} = draft.change;
    return file ? api(`folder/upload?archive=${encodeURIComponent(edit.archive)}&edit=${encodeURIComponent(JSON.stringify(edit))}`, file) : api("folder/edit", {...edit, ...change});
  };
  const done = await action(() => whileSaving(form, save), draft ? "folder_saved" : "folder_created", (message, error) => {
    if (draft !== editedFolder || !$("#folder-dialog").open) return toast(message, true);
    const now = error.code === "edit_changed" && state.folders.find(item => item.id === draft.id);
    if (now) renewFolderDialog(form, now);
    formError(form, message);
    $(".form-error", form).scrollIntoView({block: "nearest"});
  });
  if (done && draft === editedFolder) $("#folder-dialog").close();
}
function hasFiles(event) { return event.dataTransfer?.types.includes("Files"); }
async function start() {
  $$(".nav-item[data-view]").forEach(button => button.onclick = () => changeView(button.dataset.view, button.dataset.kind));
  try {
    const initial = await api("state");
    // A single dropped connection during startup must not hide a language until the next reload.
    const load = async ({code}) => {
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          const response = await fetch(`/locales/${code}.json`);
          if (!response.ok) throw new Error(response.statusText);
          const texts = await response.json();
          if (!texts?.language_name) throw new Error(code);
          return [code, texts];
        } catch (error) {
          if (!attempt) await new Promise(resolve => setTimeout(resolve, 150));
          else if (code === "en") throw error;
        }
      }
    };
    dictionaries = Object.fromEntries((await Promise.all(initial.languages.map(load))).filter(Boolean));
    state = initial;
    confirmedPrivacy = state.settings.never_lookup;
    forgetDrafts();
    if (state.first_start) saveQuietly({language: browserLanguage()});  // stored, so it stays
    lang = state.settings.language; restoreFilters();
    const wanted = state.languages.find(({code}) => code === state.settings.language);
    if (!dictionaries[wanted.code]) toast(wanted.unavailable, true);  // the page is in English meanwhile, the setting stays
    revealNav();
    startUpdates();
    bindPacks();
    $("#search").oninput = render;
    $("#clear-filters").innerHTML = $("#clear-pack-filters").innerHTML = CLOSE_ICON;
    $("#clear-filters").onclick = resetFileFilters;
    FILTER_IDS.forEach(id => $("#" + id).onchange = () => { if (id === "sort") sortDescending = SORTS[$("#sort").value].descending; render(); rememberFilters(); });
    $("#sort-direction").onclick = () => { sortDescending = !sortDescending; render(); rememberFilters(); };
    // Refreshing is real work; meanwhile only its arrow turns.
    $("#refresh-button").onclick = async () => {
      const button = $("#refresh-button");
      button.classList.add("spinning");
      try {
        if (packView === "gallery" && (galleryItems || galleryError)) await loadGallery();
        else await action(() => api("scan", {}), "refresh_done");
      } finally { button.classList.remove("spinning"); }
    };
    $("#settings-button").onclick = openSettings;
    $("#creator-scan").onclick = () => startCreatorScan(false);
    $("#creator-cancel").onclick = cancelCreatorScan;
    $("#creator-settings-cancel").onclick = cancelCreatorScan;
    $("#creator-rescan").onclick = async () => { if (await ask(t("creator_rescan_confirm"), {ok: t("creator_rescan")})) startCreatorScan(true); };
    if (state.creator_scan?.running) watchCreatorScan();
    if (state.transfer?.running) watchTransfer();
    $("#settings-form").elements.language.onchange = event => setDisplay({language: event.target.value});
    $("#settings-form").elements.show_reclaimer.onchange = event => setDisplay({show_reclaimer:event.target.checked});
    $("#settings-form").elements.map_names.onchange = event => setDisplay({map_names: event.target.value});
    $$(".detail-slider").forEach(slider => {
      slider.oninput = event => showDetailLevel(Number(event.target.value));
      slider.onchange = event => setDetail(Number(event.target.value));
    });
    $$('[data-style-value]').forEach(button => button.onclick = () => button.dataset.styleValue !== state.settings.style && setLook({style: button.dataset.styleValue}));
    $$(".theme-toggle").forEach(button => button.onclick = () => setLook({theme: state.settings.theme === "light" ? "dark" : "light"}));
    $("#folder-back").onclick = () => openFolderView(null);
    $("#stats-toggle").onclick = toggleStats;
    $("#archive-selected").onclick = () => archiveSelected();
    $("#install-selected").onclick = installSelected;
    $("#batch-target").onchange = renderBatchTarget;
    $("#mcc-delete-selected").onclick = () => deleteFromMcc(items().filter(item => selection.has(item.key)).flatMap(item => item.sources));
    $("#delete-selected").onclick = () => deleteEntries(entryIds(selection));
    $("#move-selected").onchange = event => { const value = event.target.value; event.target.value = ""; if (value) moveEntries(entryIds(selection), value === "-" ? null : value); };
    $("#new-folder").onclick = () => openFolderDialog(null);
    $("#edit-folder").onclick = () => openFolderDialog(state.folders.find(entryFolder => entryFolder.id === folder));
    $("#delete-folder").onclick = deleteFolder;
    $("#delete-archived").onclick = deleteArchived;
    $("#select-all").onclick = () => {
      if (visible.every(item => selection.has(item.key))) selection.clear();
      else visible.forEach(item => selection.add(item.key));
      render();
    };
    $$("#settings-form [role=tab], #share-dialog [role=tab]").forEach(tab => {
      tab.onclick = () => {
        if (tab.dataset.shareTab) showShareTab(tab.dataset.shareTab);
        else if (tab.dataset.cardsTab) showCardsTab(tab.dataset.cardsTab);
        else showTab(tab.dataset.tab);
      };
      tab.onkeydown = event => {  // the arrow keys move between the tabs
        const tabs = $$("[role=tab]", tab.closest("[role=tablist]")), index = tabs.indexOf(tab);
        const move = {ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: tabs.length - 1}[event.key];
        if (move === undefined) return;
        event.preventDefault();
        const next = tabs[(move + tabs.length) % tabs.length];
        next.click();
        next.focus();
      };
    });
    // Card fields and the type label: right-click in the gallery at level 5, click in Settings -> Cards at any level.
    $("#grid").addEventListener("contextmenu", event => {
      const place = event.target.closest("[data-slot]"), cardElement = place?.closest(".card[data-kind]");
      if (!cardElement || !shown(5)) return;  // elsewhere the browser's own menu
      event.preventDefault();
      openFieldMenu(cardElement.dataset.kind, place.dataset.slot, {x: event.clientX, y: event.clientY, key: cardElement.dataset.key});
    });
    $("#card-samples").addEventListener("click", event => {
      const place = event.target.closest("[data-slot]");
      if (place) openFieldMenu(place.dataset.kind, place.dataset.slot, {anchor: place});
    });
    $("#field-menu").addEventListener("keydown", fieldMenuKeys);
    $("#field-menu").addEventListener("click", event => { const option = event.target.closest("[role=menuitemradio]"); if (option) chooseField(option.dataset.value); });
    document.addEventListener("pointerdown", event => { if (fieldMenu && !$("#field-menu").contains(event.target)) closeFieldMenu(false); }, true);
    document.addEventListener("scroll", event => { if (fieldMenu && !$("#field-menu").contains(event.target)) closeFieldMenu(false); }, true);
    window.addEventListener("resize", () => { closeFieldMenu(false); placeSelectionBar(); placeVersionLines(); if ($("#settings-dialog").open) sizeCardSamples(); });
    $("#settings-dialog").addEventListener("close", () => closeFieldMenu(false));
    // Design and Cards act and save at once, like the header.
    $$("[data-setting] button").forEach(button => button.onclick = () => {
      const key = button.parentElement.dataset.setting;
      if (String(state.settings[key]) !== button.dataset.value) setDisplay({[key]: key === "detail_image_height" ? Number(button.dataset.value) : button.dataset.value});
    });
    $("#settings-form").elements.time_basis.onchange = event => setDisplay({time_basis: event.target.value});
    $$("#panel-cards input[type=checkbox]").forEach(box => box.onchange = () => {
      const fields = $("#settings-form").elements;
      setDisplay(box.name.startsWith("badge_") ? {hidden_badges: BADGES.filter(badge => !fields[`badge_${badge}`].checked)} : {[box.name]: box.checked});
    });
    $("#settings-form").onsubmit = async event => {
      event.preventDefault();
      const values = {archive: state.archive, ...Object.fromEntries(Object.entries(settingsValues()).filter(([key, value]) => value !== settingsOpened[key]))};
      // A large view below the recommended 1920 px only after a short question; larger without one.
      if (values.large_size < 1920 && values.large_size !== state.settings.large_size &&
          !await ask(t("smaller_confirm", {size: values.large_size}), {ok: t("smaller_ok")})) return;
      formError(event.target);
      const previousSize = state.settings.large_size, result = await action(() => whileSaving(event.target, () => api("settings", values)), "saved_done", message => {
        formFailed(event.target, message);
      });
      if (!result) return;
      settingsOpened = settingsValues();
      selection.clear();
      // After a new large view size the button to make kept originals again shows at once; the window stays open for it.
      if (values.large_size && values.large_size !== previousSize && state.screenshots_to_rebuild) {
        showRebuild();
        showTab("images");
        $("#rebuild-shots").focus();
      } else $("#settings-dialog").close();
    };
    $("#folder-form").onsubmit = saveFolder;
    // The browser tells of a closing only later. By then the window can be open again, with something else in it.
    $("#folder-dialog").addEventListener("close", event => {
      if (event.target.open) return;
      discardCoverPreview();
      $("#folder-shots").replaceChildren();
      editedFolder = null;
    });
    $("#label-form").onsubmit = saveLabels;
    $("#label-edit-form").onsubmit = event => { event.preventDefault(); editSharedLabel(false); };
    $("#label-edit-delete").onclick = () => editSharedLabel(true);
    bindSharing();
    $("#group-selected").onclick = openGroupDialog;
    $("#label-selected").onclick = () => openLabelDialog(items().filter(item => selection.has(item.key)));
    $("#label-as-list").onchange = async event => {
      const archive = state.archive, label = chosenLabel(), clicked = {as_list: event.target.checked};
      if (!label) return;
      pendingLists.set(label.id, clicked);
      await action(() => api("label/edit", {archive, label_id: label.id, ...clicked}), "labels_saved");
      if (pendingLists.get(label.id) === clicked) pendingLists.delete(label.id);
      render();
    };
    $("#label-edit").onclick = editChosenLabel;
    $("#list-install").onclick = () => openListDialog(false);
    $("#list-switch").onclick = () => openListDialog(true);
    $("#list-remove").onclick = () => openListDialog(false, true);
    $("#list-form").onsubmit = runList;
    // While an action runs the mouse reaches no button that starts something (styles.css), nor does the keyboard.
    document.addEventListener("click", event => {
      if (!document.body.classList.contains("busy") || !event.target.closest(".button:not(.close-dialog), #delete-archived") || event.target.closest("#ask-dialog")) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
    // For the version draft, X, Cancel and the backdrop must go through the same check as Escape.
    const closeDialog = dialog => {
      if (dialog.getAttribute("aria-busy") === "true") return;
      if (dialog.id === "version-dialog") dialog.dispatchEvent(new Event("cancel", {cancelable: true}));
      else dialog.close();
    };
    $$(".close-dialog").forEach(button => button.onclick = () => closeDialog(button.closest("dialog")));
    // Escape comes here itself and means the window in front. Left to the browser, it closes a window that refuses it twice in a
    // row, and together with one that opened by itself also the window below. A list that is unfolded takes it first.
    const unfolded = field => { try { return field.matches("select:open"); } catch { return false; } };  // unknown to older browsers
    document.addEventListener("keydown", event => {
      const dialog = frontWindow();
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented || !dialog || unfolded(event.target)) return;
      event.preventDefault();
      closeDialog(dialog);
    });
    // A click on the dark background closes a dialog (the settings as with "Cancel"), but only if the press started
    // there too: selecting text out of a field and letting go outside must not close it.
    $$("dialog").forEach(dialog => {
      const outside = event => event.target === dialog && !onWindow(dialog, event);
      let pressed = false;
      dialog.addEventListener("pointerdown", event => { pressed = outside(event); });
      // The second click of a double click belongs to the button that opened the window.
      dialog.addEventListener("click", event => { if (pressed && outside(event) && event.detail < 2) closeDialog(dialog); pressed = false; });
    });
    $("#skipped-info").onclick = openFiles;
    $("#settings-notice-close").onclick = () => { settingsNoticeClosed = true; showSettingsNotice(); };
    // Going beyond MCC's limits is explained the moment the box is ticked; "Cancel" takes the tick back.
    $("#settings-form").elements.allow_over_limit.onchange = async event => {
      if (event.target.checked && !await ask(t("over_limit_warning"), {ok: t("allow"), title: t("allow_over_limit")})) event.target.checked = false;
    };
    // "Never look up online" acts and saves at once, like Design and Cards; the lookup buttons go at once.
    $("#settings-form").elements.never_lookup.onchange = event => setDisplay({never_lookup: event.target.checked});
    $("#rebuild-shots").onclick = () => startRebuild("rebuild");
    $("#rebuild-cancel").onclick = () => startRebuild("cancel");
    if (state.rebuild?.running) watchRebuild();  // the page was loaded again meanwhile
    const detail = $("#detail-dialog");
    detail.addEventListener("close", () => {
      if (detail.open) return;
      detailKey = null;
      clearDetails();
    });
    ["#version-dialog", "#group-dialog"].forEach(name => $(name).addEventListener("close", clearVersionForms));
    // The whole open details view of an archived variant accepts dropped and pasted images.
    detail.addEventListener("dragover", event => {
      const taken = hasFiles(event) && Boolean(frontEntry(event));
      detail.classList.toggle("dragover", taken);
      if (!taken) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
    });
    detail.addEventListener("dragleave", event => { if (!detail.contains(event.relatedTarget)) detail.classList.remove("dragover"); });
    detail.addEventListener("drop", event => { detail.classList.remove("dragover"); const entry = frontEntry(event); if (!entry || !hasFiles(event)) return; event.preventDefault(); queueImages(entry, [...event.dataTransfer.files]); });
    // The browser reveals file names only on drop. Accept the drag anywhere, then route variants and images separately.
    window.addEventListener("dragover", event => { if (hasFiles(event) && !event.defaultPrevented) { event.preventDefault(); event.dataTransfer.dropEffect = "copy"; } });
    window.addEventListener("drop", event => { if (hasFiles(event)) event.preventDefault(); });
    document.addEventListener("paste", event => {
      const entry = frontEntry(), files = [...(event.clipboardData?.files || [])].filter(isImage);
      if (!entry || !files.length) return;
      // Text pasted into a field stays normal text input.
      if (event.target.closest?.("input, textarea") && event.clipboardData.types.includes("text/plain")) return;
      event.preventDefault();
      queueImages(entry, files);
    });
    $("#lightbox-prev").onclick = () => stepLightbox(-1);
    $("#lightbox-next").onclick = () => stepLightbox(1);
    $("#lightbox").addEventListener("keydown", event => {
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") { event.preventDefault(); stepLightbox(event.key === "ArrowLeft" ? -1 : 1); }
      if (event.key === "Home" || event.key === "End") { event.preventDefault(); jumpLightbox(event.key === "Home" ? 0 : lightbox.shots.length - 1); }
    });
  } catch (error) {
    // At startup even the English dictionary may not have arrived yet.
    const message = dictionaries.en ? error.message : "Cannot reach WHFM. Check that the app is running and reload the page.";
    $("#page-title").textContent = "WHFM";
    toast(message, true);
  }
}
start();
