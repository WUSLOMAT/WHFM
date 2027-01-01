"use strict";

const exportKinds = {map:"maps", gametype:"game_types", film:"films"};
let exportCells, exportChosen, exportEntries, manualSelection, plainSelection, exportVisibleIds;

function editingPlainSelection() {
  return plainSelection !== null && !$("#export-pack").checked;
}

function packageSize(size) {
  return bound(size >= 1073741824 ? bytes(size, 1073741824, "unit_gb")
    : size >= 1048576 ? bytes(size, 1048576, "unit_mb") : bytes(size));
}

function exportName(entry) {
  const name = title({entry, metadata:entry.metadata});
  const original = entry.metadata.name;
  return original && original !== name ? name + " · " + original : name;
}

function openExport(selected, keepOptions = false) {
  const form = $("#export-form");
  if (!keepOptions) {
    form.reset();
    editingPack = null;
    exportOperation = null;
    plainSelection = null;
    exportVisibleIds = selected && !packView && view === "library" ? new Set(visible.map(item => item.entry?.id)) : null;
    replacements.clear();
    $("#pack-replacements").open = false;
    preparePackEditor();
  }
  exportSession = crypto.randomUUID();
  formError(form);
  $("#export-preview").replaceChildren();
  $$("#export-data, #export-confirm").forEach(button => button.hidden = true);
  exportCells = new Map();
  exportChosen = new Set();
  exportEntries = new Map();
  const games = new Set(), excluded = [];
  for (const entry of state.entries) {
    const {game, kind, format} = entry.metadata;
    const checked = selected ? selected.has(entry.id) : kind === "map";
    if (!Object.hasOwn(exportKinds, kind) || reclaimerOnly(entry) || format === "reclaimer") {
      if (!selected || checked) excluded.push(entry);
      continue;
    }
    const key = game + "-" + kind;
    games.add(game);
    if (!exportCells.has(key)) exportCells.set(key, []);
    exportCells.get(key).push(entry);
    exportEntries.set(entry.id, entry);
    if (checked) exportChosen.add(entry.id);
  }
  manualSelection = new Set(exportChosen);
  if (keepOptions) {
    if (plainSelection) plainSelection = new Set([...plainSelection].filter(id => exportEntries.has(id)));
    refreshPackDraft();
    preparePackEditor();
  }
  const unavailable = $("#export-excluded");
  unavailable.hidden = !excluded.length;
  unavailable.open = Boolean(selected && excluded.length);
  $("summary", unavailable).textContent = t("export_unavailable") + " (" + excluded.length + ")";
  $("ul", unavailable).innerHTML = excluded.map(e => `<li>${escapeHTML(exportName(e))} · ${escapeHTML(kindPlural(e.metadata.kind))}</li>`).join("");
  const cell = (game, kind) => {
    const key = game + "-" + kind;
    if (!exportCells.has(key)) return '<td>–</td>';
    const label = escapeHTML(gameLabel(game) + " · " + t(exportKinds[kind]));
    return `<td><div data-export-cell="${escapeHTML(key)}">
      <input type="checkbox" aria-label="${label}">
      <button type="button" aria-controls="export-picker" aria-expanded="false" title="${label}"></button>
    </div></td>`;
  };
  $("#export-games tbody").innerHTML = [...games].sort().map(game =>
    `<tr><th scope="row">${escapeHTML(gameLabel(game))}</th>${Object.keys(exportKinds).map(kind => cell(game, kind)).join("")}</tr>`).join("");
  $("#export-games").hidden = !games.size;
  $("#export-picker").hidden = true;
  $("#export-types").replaceChildren();
  const switchEntries = (entries, toggle) => {
    setExportSelection(entries.map(entry => entry.id), toggle.checked);
  };
  for (const column of $$("[data-export-kind]")) {
    column.onchange = () => switchEntries(exportColumn(column), column);
  }
  for (const group of $$("[data-export-cell]")) {
    const key = group.dataset.exportCell, toggle = $("input", group), number = $("button", group);
    toggle.onchange = () => switchEntries(exportCells.get(key), toggle);
    number.onclick = () => {
      const expand = number.getAttribute("aria-expanded") !== "true";
      for (const button of $$("#export-games button")) button.setAttribute("aria-expanded", "false");
      $("#export-picker").hidden = !expand;
      if (!expand) return;
      number.setAttribute("aria-expanded", "true");
      $("#export-group").textContent = number.title;
      const search = $("#export-search");
      search.value = "";
      const entries = exportCells.get(key).map(entry => ({entry, name:exportName(entry)}));
      entries.sort((a, b) => a.name.localeCompare(b.name, lang));
      $("#export-types").innerHTML = entries.map(({entry, name}) =>
        `<label class="check"><input type="checkbox" value="${escapeHTML(entry.id)}"${exportChosen.has(entry.id) ? " checked" : ""}><span>${escapeHTML(name)}</span><small>${escapeHTML(packageSize(entry.metadata.size))}</small></label>`).join("");
      $("#export-types").scrollTop = 0;
      search.oninput = () => {
        const word = search.value.trim().toLocaleLowerCase(lang);
        let matches = 0;
        $$("#export-types label").forEach((label, index) => {
          label.hidden = !entries[index].name.toLocaleLowerCase(lang).includes(word);
          if (!label.hidden) matches++;
        });
        $("#export-no-results").hidden = Boolean(matches);
        updateExportVisible();
      };
      $("#export-no-results").hidden = true;
      updateExportVisible();
      search.focus({preventScroll:true});
      $("#export-picker").scrollIntoView({block:"start"});
    };
  }
  $("#export-visible").onchange = event => switchEntries(exportShown().map(field => exportEntries.get(field.value)), event.target);
  $("#export-types").onchange = ({target}) => setExportSelection([target.value], target.checked);
  form.onchange = event => {
    if (event.target.type !== "checkbox" && event.target.name !== "large") return;
    clearExport(true);
    updateExportChoices();
  };
  updateExportChoices();
}

function exportColumn(column) {
  return [...exportEntries.values()].filter(entry => entry.metadata.kind === column.dataset.exportKind);
}

// A choice nobody sees decides nothing.
function exportLarge() {
  return $("#export-picture-size").hidden || $("#export-form").elements.large.value === "full";
}

function pictureBytes(entry) {
  const large = exportLarge();
  return entry.screenshots.reduce((sum, {variants:{gr}, bytes}) =>
    sum + (bytes[480] || 0) + (large && gr && Math.max(gr.width, gr.height) > 480 ? bytes.gr : 0), 0);
}

// The files of the open list that the search leaves. One tick switches just these.
function exportShown() { return $$("#export-types label:not([hidden]) input"); }
function updateExportVisible() {
  const fields = exportShown(), count = fields.filter(field => field.checked).length, all = $("#export-visible");
  all.disabled = !fields.length;
  all.checked = count > 0 && count === fields.length;
  all.indeterminate = count > 0 && count < fields.length;
}
function updateExportChoices() {
  exportChosen = new Set(editingPlainSelection() ? plainSelection : manualSelection);
  if (!editingPlainSelection()) {
    for (const replacement of replacements.values()) {
      if (exportEntries.has(replacement.id)) exportChosen.add(replacement.id);
    }
  }
  const hidden = $("#export-hidden");
  const names = exportVisibleIds ? [...exportChosen].filter(id => !exportVisibleIds.has(id)).map(id => exportName(exportEntries.get(id))) : [];
  hidden.hidden = !names.length;
  hidden.textContent = names.length ? t("selection_hidden", {count:names.length, names:names.slice(0, 12).join(", ") + (names.length > 12 ? " …" : "")}) : "";
  for (const field of $$("#export-types input")) field.checked = exportChosen.has(field.value);
  updateExportVisible();
  for (const column of $$("[data-export-kind]")) {
    const entries = exportColumn(column);
    const count = entries.filter(entry => exportChosen.has(entry.id)).length;
    column.disabled = !entries.length;
    column.checked = count > 0 && count === entries.length;
    column.indeterminate = count > 0 && count < entries.length;
  }
  for (const group of $$("[data-export-cell]")) {
    const entries = exportCells.get(group.dataset.exportCell);
    const count = entries.filter(entry => exportChosen.has(entry.id)).length, total = entries.length;
    const toggle = $("input", group), number = $("button", group);
    toggle.checked = total === count;
    toggle.indeterminate = count > 0 && count < total;
    number.textContent = total === count ? t("game_all") + " " + total : t("export_of", {count, total});
    number.setAttribute("aria-label", number.title + " · " + number.textContent);
  }
  optionNames();
  const pictures = $("#export-form").elements.pictures.checked;
  let size = 0;
  for (const id of exportChosen) {
    const entry = exportEntries.get(id);
    size += (entry.metadata.size || 0) + (pictures ? pictureBytes(entry) : 0);
  }
  $("#export-size").textContent = t("export_estimate", {size:packageSize(size)});
  $("#export-create").hidden = false;
  $("#export-create").disabled = !exportChosen.size;
}

function optionNames(names) {
  if (!names) {
    const grouped = exportChosen;
    const included = [...grouped].map(id => exportEntries.get(id));
    const folders = new Set(included.map(e => e.folder_id)), labels = new Set(included.flatMap(e => e.label_ids));
    names = {folders: state.folders.filter(f => folders.has(f.id)).map(f => f.name),
      labels: state.labels.filter(l => labels.has(l.id)).map(l => l.name), groups: []};
    names.ratings = included.filter(entry => entry.rating).map(exportName);
    const covers = $("#export-options [name=folders]").checked ? state.folders.filter(f => folders.has(f.id) && f.cover_id).map(f => f.name) : [];
    names.pictures = [...included.filter(e => e.screenshots.length).map(exportName), ...covers];
    $("#export-picture-size").hidden = !$("#export-form").elements.pictures.checked || !names.pictures.length;
    for (const group of state.version_groups) {
      const shown = group.members.filter(m => grouped.has(m.entry_id));
      const versions = shown.map(m => m.designation).filter(Boolean).join(", ");
      if (shown.length) names.groups.push(versions ? `${group.name} (${versions})` : group.name);
    }
  }
  for (const key of ["folders", "labels", "groups", "ratings", "pictures"]) {
    const option = $("#export-form").elements[key];
    $("small", option.closest("label")).textContent = option.checked ? names[key].join(" · ") : "";
  }
}

// While a preview shows what is chosen, there is nothing to preview: its button is hidden, and disabled, so that Enter does
// not make the same one again.
let exportId, exportSession, exportRequest = 0, exportSkipped = 0;
let exportOperation;
const pendingCopies = new Map();
try {
  for (const [key, id] of JSON.parse(sessionStorage.getItem("whfm-pending-copies") || "[]")) {
    if (typeof key === "string" && typeof id === "string") pendingCopies.set(key, id);
  }
} catch { /* An unavailable tab store still permits recovery in the open page. */ }

function rememberCopy(key, id) {
  if (id) pendingCopies.set(key, id);
  else pendingCopies.delete(key);
  try {
    if (pendingCopies.size) sessionStorage.setItem("whfm-pending-copies", JSON.stringify([...pendingCopies]));
    else sessionStorage.removeItem("whfm-pending-copies");
  } catch { /* Keep the in-memory operation until the page closes. */ }
}

async function reloadPackState() {
  try {
    take(await api("state"));
    render();
    if (detailKey && $("#detail-dialog").open) renderDetail();
  }
  catch { toast(t("state_outdated"), true); }
}

async function reconcilePackExport(operation, request, session) {
  const active = () => operation === exportOperation && request === exportRequest &&
    session === exportSession && $("#share-dialog").open;
  const saved = await api("export/status", {operation_id:operation.id});
  if (!active()) return false;
  if (!saved.pack_id) {
    operation.uncertain = false;
    return false;
  }
  const current = await api("state");
  if (!active()) return false;
  take(current);
  render();
  const pack = state.packs.find(item => item.id === saved.pack_id && item.source_id === saved.source_id);
  if (!pack?.owned || pack.version !== saved.version) throw new Error(t("error_pack_changed"));
  // Only edits made after the uncertain save carry over into the now confirmed edition.
  const members = new Map(pack.versions[0].items.map(item => [item.slot, item.entry_id]));
  const chosen = new Set([...members.values()].filter(id => id && exportEntries.has(id)));
  const draft = new Set(manualSelection);
  for (const [slot, replacement] of replacements) {
    if (operation.assigned[slot] === replacement.id) {
      draft.add(replacement.id);
      replacements.delete(slot);
    } else {
      if (!members.has(slot)) throw new Error(t("error_pack_changed"));
      replacement.original = members.get(slot);
      draft.delete(replacement.original);
    }
  }
  for (const id of operation.selection) if (!draft.has(id)) chosen.delete(id);
  for (const id of draft) if (!operation.selection.has(id)) chosen.add(id);
  editingPack = pack;
  manualSelection = chosen;
  preparePackEditor();
  updateExportChoices();
  operation.uncertain = false;
  toast(t("pack_saved"));
  return true;
}
function clearExport(keepImages = false, linkRequest) {
  exportRequest++;
  if (exportId) api("export/discard", {id: exportId, keepImages, link_request:linkRequest}).catch(() => {});
  exportId = null;
  $$("#export-data, #export-confirm").forEach(button => button.hidden = true);
  $("#export-preview").replaceChildren();
  $("#export-create").hidden = $("#export-create").disabled = false;
  formError($("#export-form"));
}

function filmNotices(systems) {
  return [true, false].map(local => {
    const rows = systems.filter(item => item.local === local).map(({user, machine, count}) =>
      `<li><bdi>${escapeHTML(user)}</bdi>${machine ? ` · <bdi>${escapeHTML(machine)}</bdi>` : ""} (${count})</li>`).join("");
    return rows ? `<div class="import-notice"><strong>${escapeHTML(t(local ? "export_film_this_pc" : "export_film_pc"))}</strong><ul>${rows}</ul></div>` : "";
  }).join("");
}

function exportDetails(item) {
  const values = [["description_heading", item.description],
    ["folder", item.folder && (item.color ? item.folder + " (" + t("color_" + item.color) + ")" : item.folder)],
    ["folder_games", item.folder_games?.map(gameLabel).join(" · ")],
    ["export_list_labels", item.labels.filter(name => !item.plain_labels.includes(name)).join(" · ")],
    ["export_plain_labels", item.plain_labels.join(" · ")], ["version_target", item.group],
    ["import_keep_order", item.position],
    ["version_designation", item.designation], ["import_keep_parent", item.parent]];
  const rows = values.filter(([, value]) => value).map(([field, value]) =>
    `<dt>${escapeHTML(t(field))}</dt><dd>${escapeHTML(value)}</dd>`).join("");
  const heading = [item.name, gameLabel(item.game), t(item.kind === "map" ? "map_variant" : item.kind === "film" ? "film" : "game_type")];
  if (item.rating) heading.push((item.rating / 2).toLocaleString(lang) + " ★");
  const label = escapeHTML(heading.join(" · "));
  return rows ? `<li><details><summary>${label}</summary><dl>${rows}</dl></details></li>` : `<li>${label}</li>`;
}

async function prepareExport(event) {
  event.preventDefault();
  clearExport(true);
  const request = exportRequest, form = event.target, preview = $("#export-preview");
  if (!exportChosen.size) return;
  const options = {...Object.fromEntries($$("#export-options input").map(node => [node.name, node.checked])), large:exportLarge()};
  const create = $("#export-create"), session = exportSession;
  create.disabled = true;
  preview.textContent = t("export_preparing");
  let pending = true;
  async function progress() {
    if (!pending || request !== exportRequest) return;
    try {
      const current = await api("export/progress", {session});
      if (pending && request === exportRequest && current.total) preview.textContent = t("export_progress", current);
    } catch { /* The preview request reports errors. */ }
    if (pending && request === exportRequest) setTimeout(progress, 450);
  }
  setTimeout(progress, 450);
  try {
    if (exportOperation?.uncertain && $("#export-pack").checked) {
      await reconcilePackExport(exportOperation, request, session);
      if (request !== exportRequest || session !== exportSession || !$("#share-dialog").open) return;
      create.disabled = true;
    }
    const selection = [...exportChosen];
    const body = {archive: state.archive, session, selection, options, ...packRequest()};
    if (body.pack) {
      const signature = JSON.stringify([body.archive, body.pack, [...selection].sort(), options]);
      if (exportOperation?.signature !== signature) {
        exportOperation = {signature, id:crypto.randomUUID(), selection:new Set(selection), assigned:body.pack.replacements || {}};
      }
      body.operation_id = exportOperation.id;
    }
    const result = await api("export/preview", body);
    pending = false;
    const active = () => request === exportRequest && session === exportSession &&
      state.archive === body.archive && $("#share-dialog").open;
    if (active()) {
      try {
        const latest = await api("state");
        if (active() && latest.archive === body.archive) {
          take(latest);
          render();
          if (detailKey && $("#detail-dialog").open) renderDetail();
        }
      } catch {
        if (active()) toast(t("state_outdated"), true);
      }
    }
    if (!active()) {
      if (state.archive === body.archive) {
        api("export/discard", {archive:body.archive, id:result.id, keepImages:session === exportSession && $("#share-dialog").open}).catch(() => {});
      }
      return;
    }
    exportId = result.id;
    const {maps, gametypes, films, pictures, skipped, names, images} = result;
    const summary = t("export_summary", {maps, gametypes, films, pictures});
    const rows = skipped.map(item => `<li>${escapeHTML(item.name)} · ${escapeHTML(t("export_" + item.reason))}</li>`).join("");
    optionNames(names);
    const list = result.items.map(exportDetails).join("");
    const source = file => `/api/export/image/${result.id}/${file}`;
    const shots = images.map(({file, large, name}) => `<button type="button" data-large="${source(large || file)}"><img loading="lazy" alt="" src="${source(file)}"><span>${escapeHTML(name)}</span></button>`).join("");
    const listed = items => `<ul>${items.map(name => `<li>${escapeHTML(name)}</li>`).join("")}</ul>`;
    preview.innerHTML = packSummary(result) + `<p><strong>${escapeHTML(bound(summary))}</strong></p>
      ${result.omitted_gametype_labels?.length ? `<div class="notice"><strong>${escapeHTML(t("export_local_gametype_labels"))}</strong>${listed(result.omitted_gametype_labels)}</div>` : ""}
      ${result.small_only?.length ? `<div class="notice"><strong>${escapeHTML(t("export_small_only"))}</strong>${listed([...new Set(result.small_only)])}</div>` : ""}
      ${rows ? `<div class="blocked"><strong>${escapeHTML(t("export_skipped"))}</strong><ul>${rows}</ul></div>` : ""}
      ${result.format >= 2 ? `<p class="import-notice"><strong>${escapeHTML(t("export_format" + result.format))}</strong></p>` : ""}
      ${films ? `<p class="import-notice"><strong>${escapeHTML(t("export_film_privacy"))}</strong></p>` : ""}
      ${filmNotices(result.systems)}
      <p>${escapeHTML(t("export_privacy"))}</p>
      <p>${escapeHTML(t("export_original_names"))}</p>
      ${list ? `<details><summary>${escapeHTML(t("export_list"))}</summary><ul>${list}</ul></details>` : ""}
      ${shots ? `<div class="export-images">${shots}</div>` : ""}`;
    $$(".export-images button", preview).forEach(button => button.onclick = () => {
      $("#share-picture img").src = button.dataset.large;
      $("#share-caption").textContent = button.textContent;
      openWindow($("#share-picture"));
    });
    const confirm = $("#export-confirm"), data = $("#export-data");
    data.textContent = t(result.pack ? "pack_download" : "export_download") + " · " + packageSize(result.data_size);
    exportSkipped = skipped.length;
    if (maps || gametypes || films) {
      create.hidden = true;
      if (exportSkipped) {
        const without = skipped.every(item => item.kind === "map") ? "export_without_maps" : "export_without";
        confirm.textContent = counted(without, skipped.length);
        confirm.hidden = false;
      } else data.hidden = false;
    }
    preview.focus({preventScroll:true});
    preview.scrollIntoView({block: "start"});
  } catch (error) {
    if (request === exportRequest) {
      preview.replaceChildren();
      formFailed(form, error.message);
    }
  } finally { pending = false; if (request === exportRequest) create.disabled = create.hidden; }
}

function desktopDownloadFailed(url) {
  if (startingDownloads.delete(url)) toast(t("error_export_expired"), true);
}

async function downloadExport() {
  const id = exportId, button = $("#export-data"), dialog = $("#share-dialog");
  if (!id || button.disabled || !$("#export-confirm").hidden) return;
  const body = {id, without:exportSkipped, archive:state.archive};
  const request = exportRequest, session = exportSession;
  if ($("#export-pack").checked && exportOperation) body.operation_id = exportOperation.id;
  button.disabled = true;
  dialog.setAttribute("aria-busy", "true");
  $("#export-form").inert = true;
  $$(".close-dialog, [data-share-tab]", dialog).forEach(control => control.disabled = true);
  try {
    let download;
    try { download = await api("export/link", body); }
    catch (error) {
      if (!error.unanswered || !body.operation_id) throw error;
      exportOperation.uncertain = true;
      body.link_request = crypto.randomUUID();
      download = await api("export/link", body);
    }
    const {url, pack_id, filename} = download;
    if (exportId !== id) return;
    exportId = null;
    const link = document.createElement("a");
    link.href = url;
    link.download = filename || "WHFM-Daten.zip";
    // The link can expire before a GET is accepted. An accepted GET can still be
    // waiting for its headers much later. Only the native handoff confirms it.
    if (window.whfmDesktop) startingDownloads.add(link.href);
    try { link.click(); }
    catch (error) { startingDownloads.delete(link.href); exportId = id; throw error; }
    if (pack_id) {
      await reloadPackState();
      toast(t("pack_saved"));
    }
    dialog.close();
  } catch (error) {
    if (exportId === id) {
      let recovered = false;
      if (body.operation_id && (error.unanswered || exportOperation?.uncertain || error.code === "export_expired")) {
        exportOperation.uncertain = true;
        try { recovered = await reconcilePackExport(exportOperation, request, session); }
        catch { await reloadPackState(); }
      }
      if (session !== exportSession || request !== exportRequest) return;
      // The original link may already have been consumed even if the reply was lost.
      clearExport(true, body.link_request);
      updateExportChoices();
      if (!recovered) formFailed($("#export-form"), error.message);
    }
  }
  finally {
    $("#export-form").inert = false;
    $$(".close-dialog, [data-share-tab]", dialog).forEach(control => control.disabled = false);
    dialog.removeAttribute("aria-busy");
    button.disabled = false;
  }
}

let importId, importResult, importSession, importUpload, importRequest = 0;
function clearImport() {
  if (importUpload) {
    importUpload.abort();
    api("import/cancel", {session:importSession}).catch(() => {});
  }
  importUpload = null;
  importRequest++;
  if (importId) api("import/discard", {id:importId}).catch(() => {});
  importId = importResult = null;
  $("#import-preview").replaceChildren();
  $("#import-apply").hidden = true;
  $("#import-apply").disabled = false;
  $("#pack-confirm").closest("label").hidden = true;
  $("#pack-confirm").checked = false;
  formError($("#import-form"));
}

// A number stays on one line with its word or unit; a line may only end after a dot.
const bound = text => text.replace(/ (?=·)|(?<!·) (?=\d)|(?<=\d) /g, "\u00a0");

function importSummary(result) {
  const {enlarged = 0} = result;
  const summary = t("import_summary", {added:result.new, known:result.known, pictures:result.pictures - enlarged})
    + (enlarged ? " · " + t("import_enlarged", {count:enlarged}) : "");
  // Each assignment in the translation has its own placeholder and is separated by a middle dot.
  const [heading, ...parts] = t("import_links").split("·");
  const shown = parts.filter(part => result[part.match(/\{(\w+)\}/)?.[1]] > 0);
  const links = [heading, ...shown].join("·").replace(/\{(\w+)\}/g, (_, key) => result[key]);
  return `<p><strong>${escapeHTML(bound(summary))}</strong></p>` + (shown.length ? `<p>${escapeHTML(bound(links))}</p>` : "");
}

async function importProgress(key, operation) {
  const preview = $("#import-preview"), request = importRequest, session = importSession;
  const message = t(key);
  preview.textContent = message;
  let pending = true;
  async function update() {
    if (!pending || request !== importRequest) return;
    try {
      const {percent} = await api("import/progress", {session});
      if (pending && request === importRequest && percent != null && percent < 100) {
        preview.textContent = message + " " + (percent / 100).toLocaleString(lang, {style:"percent"});
      }
    } catch { /* The original request reports any error. */ }
    if (pending && request === importRequest) setTimeout(update, 500);
  }
  setTimeout(update, 1000);
  try { return await operation(); }
  finally { pending = false; }
}

async function prepareImport(galleryItem) {
  clearImport();
  const file = $("#import-file").files[0], form = $("#import-form");
  if (!file && !galleryItem) return;
  if (file && file.size > 64 * 1073741824) return formError(form, t("error_share_size"));
  const request = importRequest, preview = $("#import-preview");
  importSession = crypto.randomUUID();
  importUpload = new AbortController();
  try {
    const {signal} = importUpload, archive = state.archive, session = importSession;
    const result = await importProgress("import_reading", async () => {
      if (galleryItem) {
        return api("gallery/preview", {archive, session, gallery_session:galleryItem.session, id:galleryItem.id, sha256:galleryItem.sha256}, false, signal);
      }
      const {ticket} = await api("import/check", {archive, session, size:file.size}, false, signal);
      signal.throwIfAborted();
      return api(`import/preview?archive=${encodeURIComponent(archive)}&session=${session}&ticket=${ticket}`, file, false, signal);
    });
    // Even a superseded preview or one with no repairs can change the
    // verification status of another download of the same variant.
    await reloadPackState();
    if (request !== importRequest) {
      api("import/discard", {id:result.id}).catch(() => {});
      return;
    }
    importId = result.id;
    const copyKey = result.pack?.copy_key, operation = pendingCopies.get(copyKey);
    if (operation) {
      try {
        const status = await api("import/copy-status", {archive, copy_key:copyKey, operation_id:operation}, false, signal);
        if (request !== importRequest) return;
        result.pack.copy_target = status.pack;
      } catch (error) {
        if (error.code !== "pack_changed") throw error;
        if (request !== importRequest) return;
        rememberCopy(copyKey, null);
      }
    }
    importUpload = null;
    importResult = result;
    const {known, conflicts, items, names, existing_labels, repairs = []} = result;
    const backups = (result.repair_backups || []).map(path => `<li>${escapeHTML(path)}</li>`).join("");
    const mcc = result.mcc_films.map(name => `<li>${escapeHTML(name)}</li>`).join("");
    const repaired = repairs.map(name => `<li>${escapeHTML(name)}</li>`).join("");
    const labels = existing_labels.filter(row => row.name !== result.gallery_label?.name)
      .map(({name, count}) => `<li>${escapeHTML(name)} (+${count})</li>`).join("");
    const list = existing => items.filter(item => item.known === existing).map(item =>
      `<li>${escapeHTML(item.name)} · ${escapeHTML(gameLabel(item.game))} · ${escapeHTML(t(item.kind === "map" ? "map_variant" : item.kind === "film" ? "film" : "game_type"))}</li>`).join("");
    const rows = conflicts.map(item => `<li>${escapeHTML(item.name)} · ${escapeHTML(t("import_keep_" + item.field))}${item.path ? " · " + escapeHTML(item.path) : ""}</li>`).join("");
    const kept = (result.kept || []).map(path => `<li>${escapeHTML(path)}</li>`).join("");
    const unchecked = (result.unchecked || []).map(path => `<li>${escapeHTML(path)}</li>`).join("");
    const sizes = t("import_size", {total:packageSize(result.unpacked_size), added:packageSize(result.added_size)});
    const single = galleryItem && galleryItem.kind !== "pack" && items.length === 1;
    const complete = single && known && !result.changes && !repairs.length && !rows && !kept && !unchecked && !backups;
    const headline = single ? `<div class="gallery-import-state${known ? " known" : ""}"><strong>${escapeHTML(t(known ? "gallery_known" : "gallery_new"))}</strong>${complete ? `<span>${escapeHTML(t("gallery_unchanged"))}</span>` : ""}</div>` : "";
    if (single && items[0].name) $("#gallery-download-name").textContent = items[0].name;
    if (complete) {
      preview.innerHTML = headline;
      $("#import-cancel").textContent = t("close");
      $("#import-cancel").dataset.i18n = "close";
      setupPackConfirmation(result);
      return;
    }
    preview.innerHTML = headline + packSummary(result) + importSummary(result) + `
      <p>${escapeHTML(sizes)}</p>
      ${result.gallery_label ? `<div class="import-notice"><strong>${escapeHTML(t("import_keep_label"))}</strong> · ${escapeHTML(result.gallery_label.name)}${result.gallery_label.as_list ? " · " + escapeHTML(t("label_as_list")) : ""}</div>` : ""}
      ${result.pack?.history_added ? `<p class="import-notice">${escapeHTML(t("pack_history_added"))} (${result.pack.history_added})</p>` : ""}
      ${mcc ? `<div class="import-notice"><strong>${escapeHTML(t("import_mcc_films"))}</strong><ul>${mcc}</ul></div>` : ""}
      ${repaired ? `<div class="import-notice"><strong>${escapeHTML(t("import_repairs"))}</strong><ul>${repaired}</ul></div>` : ""}
      ${backups ? `<div class="import-notice"><strong>${escapeHTML(t("import_repair_backups"))}</strong><ul>${backups}</ul></div>` : ""}
      ${kept ? `<div class="import-notice"><strong>${escapeHTML(t("import_retained"))}</strong><ul>${kept}</ul></div>` : ""}
      ${unchecked ? `<div class="import-notice"><strong>${escapeHTML(t("unreadable_files"))}</strong><ul>${unchecked}</ul></div>` : ""}
      ${rows ? `<div class="import-notice"><strong>${escapeHTML(t("import_conflicts"))}</strong><ul>${rows}</ul></div>` : ""}
      ${result.new && !single ? `<strong>${escapeHTML(t("import_new"))}</strong><ul>${list(false)}</ul>` : ""}
      ${known && !single ? `<details><summary>${escapeHTML(t("import_known"))} (${known})</summary><ul>${list(true)}</ul></details>` : ""}
      ${labels ? `<div class="import-notice"><strong>${escapeHTML(t("import_existing_labels"))}</strong><ul>${labels}</ul></div>` : ""}
      ${names.length && (!single || result.folders || result.labels || result.versions) ? `<p>${escapeHTML(t("export_names"))} · ${escapeHTML([...new Set(names)].join(" · "))}</p>` : ""}
      ${result.changes ? `<p>${escapeHTML(t("import_library"))}</p>` : ""}`;
    setupPackConfirmation(result);
  } catch (error) {
    if (error.code !== "import_invalid") await reloadPackState();
    if (request === importRequest) {
      clearImport();
      if (!galleryItem) $("#import-file").value = "";
      formFailed(form, error.message);
    }
  }
}

async function applyImport(event) {
  event.preventDefault();
  if (!importId || $("#import-apply").disabled || $("#import-apply").hidden) return;
  const dialog = $("#share-dialog"), id = importId, result = importResult, preview = $("#import-preview");
  importId = null;
  const choice = {};
  if ($("#pack-confirm").checked && result.pack?.status === "update") choice.confirm_pack = true;
  if ($("#pack-confirm").checked && requiresPackRestoration(result)) choice.restore_pack = true;
  const copyKey = result.pack?.copy_key;
  if ($("#pack-confirm").checked && result.pack?.can_copy) {
    choice.copy_pack = true;
    choice.operation_id = pendingCopies.get(copyKey) || crypto.randomUUID();
    rememberCopy(copyKey, choice.operation_id);
  }
  $("#pack-confirm").closest("label").hidden = true;
  dialog.setAttribute("aria-busy", "true");
  $("#import-file").disabled = true;
  $("#import-apply").hidden = true;
  $$(".close-dialog, [data-share-tab]", dialog).forEach(button => button.disabled = true);
  let obsolete = false;
  const updated = await action(() => importProgress("import_working", () => api("import/apply", {id, archive:state.archive, ...choice})),
    null, (message, error) => {
      obsolete = error.code === "pack_changed";
      formFailed($("#import-form"), message);
    });
  if (!updated) await reloadPackState();
  if (choice.copy_pack && (updated || obsolete)) rememberCopy(copyKey, null);
  dialog.removeAttribute("aria-busy");
  $$(".close-dialog, [data-share-tab]", dialog).forEach(button => button.disabled = false);
  $("#import-file").disabled = false;
  if (!updated) {
    preview.replaceChildren();
    $("#import-file").value = "";
    return;
  }
  clearExport();
  openExport(manualSelection, true);
  packView = result.pack ? "mine" : null;
  $("#pack-search").value = "";
  $("#pack-game").value = $("#pack-filter").value = "all";
  game = "all";
  try { localStorage.setItem("whfm-game", game); } catch {}
  view = "library";
  kind = "all";
  folder = null;
  selection.clear();
  clearFilters();
  revealNav();
  window.scrollTo(0, 0);
  $("#import-file").closest("label").hidden = true;
  $("#import-cancel").hidden = true;
  $("#import-close").hidden = false;
  $("#import-close").dataset.i18n = result.pack ? "my_packs" : "library";
  $("#import-close").textContent = t($("#import-close").dataset.i18n);
  preview.innerHTML = `<h3>${escapeHTML(t("import_done"))}</h3>` + importSummary(result);
  for (const [label, files] of [["delete_other_files", updated.kept], ["repair_backups", updated.repair_backups],
                                ["delete_unchecked", updated.unchecked]]) {
    if (!files?.length) continue;
    const notice = document.createElement("div");
    notice.className = "import-notice";
    notice.innerHTML = `<strong>${escapeHTML(t(label))}</strong><ul>${files.map(path => `<li>${escapeHTML(path)}</li>`).join("")}</ul>`;
    preview.append(notice);
  }
  if (result.pack?.history_added) {
    const history = document.createElement("p");
    history.textContent = t("pack_history_added") + " (" + result.pack.history_added + ")";
    preview.append(history);
  }
  if (updated.import_cleanup) {
    const warning = document.createElement("p");
    warning.className = "import-notice";
    warning.textContent = t("import_cleanup");
    preview.append(warning);
  }
  if (result.ratings && !state.settings.show_ratings) {
    const hint = document.createElement("p");
    hint.textContent = ["settings", "tab_cards", "tab_general", "show_ratings"].map(key => t(key)).join(" → ");
    preview.append(hint);
  }
  $("#import-close").focus();
}

function showShareTab(name) {
  const dialog = $("#share-dialog");
  if (dialog.getAttribute("aria-busy") === "true") return;
  for (const tab of $$("[data-share-tab]", dialog)) {
    const active = tab.dataset.shareTab === name;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    $("#" + tab.getAttribute("aria-controls")).hidden = !active;
  }
}
function openSharing(name, selected, galleryItem = null) {
  packTouched = false;
  const gallery = Boolean(galleryItem);
  const dialog = $("#share-dialog");
  dialog.classList.toggle("gallery-download", gallery);
  dialog.setAttribute("aria-labelledby", gallery ? "gallery-download-title gallery-download-name" : "share-title");
  $("#share-title").hidden = gallery;
  $("#gallery-download-heading").hidden = !gallery;
  $("#gallery-download-title").textContent = gallery ? t("gallery_download_" + galleryItem.kind) : "";
  $("#gallery-download-name").textContent = galleryItem?.name || "";
  $("#share-dialog .tabs").hidden = gallery;
  $("#import-panel").setAttribute("aria-labelledby", gallery ? "gallery-download-title" : "import-button");
  $("#import-form").reset();
  $("#import-file").closest("label").hidden = gallery;
  $("#import-cancel").dataset.i18n = "cancel";
  $("#import-cancel").textContent = t("cancel");
  $("#import-cancel").hidden = false;
  $("#import-close").hidden = true;
  clearImport();
  openExport(selected);
  showShareTab(name);
  openWindow($("#share-dialog"));
  $("#export-scroll").scrollTop = 0;
  $("#import-panel").scrollTop = 0;
  (gallery ? $("#import-cancel") : $("#" + name + "-button")).focus();
}
function bindSharing() {
  $("#export-form").addEventListener("input", event => {
    if ($("#export-pack").checked && event.target.id !== "export-search") packTouched = true;
  });
  $("#export-selected").onclick = () => openSharing("export", new Set(entryIds(selection)));
  $("#export-search").onkeydown = event => {
    if (event.key === "Enter") event.preventDefault();
  };
  $("#empty-import").onclick = $("#share-button").onclick = () => openSharing("import");
  $("#share-dialog").onclose = event => {
    if (event.target.open) return;  // open again already
    clearImport();
    clearExport();
    replacements.clear();
    editingPack = null;
    $("#pack-replacements div").replaceChildren();
    $("#export-hidden").textContent = "";
    $("#pack-name").value = "";
    $("#import-form").reset();
  };
  $("#import-file").onchange = () => prepareImport();
  $("#import-form").onsubmit = applyImport;
  $("#export-form").onsubmit = prepareExport;
  $("#export-confirm").onclick = () => {
    $("#export-confirm").hidden = true;
    $("#export-data").hidden = false;
    $("#export-data").focus();
  };
  $("#export-data").onclick = downloadExport;
  $("#share-picture").onclose = event => event.target.open || $("#share-picture img").removeAttribute("src");
}
