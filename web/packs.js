"use strict";

let packView = null, packArchive, editingPack = null;
const replacements = new Map();
let galleryState, galleryRequest = 0, galleryTimer, galleryBusy = false;
let galleryError = "", galleryItems = null, gallerySession, galleryVisit = 0;

function openPackView(name, filter = "all") {
  packView = name;
  $("#pack-search").value = "";
  $("#pack-filter").replaceChildren();
  $("#pack-game").replaceChildren();
  render();
  $("#pack-filter").value = filter;
  renderPackList();
  revealNav();
  window.scrollTo(0, 0);
}

// The code tells packs of one name apart. Otherwise it is a detail for level 5.
function packCode(pack) {
  const needed = shown(5) || state.packs?.some(other => other.source_id !== pack.source_id && other.name === pack.name);
  return pack.source_id && needed ? " · #" + pack.source_id.slice(0, 10) : "";
}
function packLabel(pack) { return `${pack.name} · ${t("pack_version", {version: pack.version})}${packCode(pack)}`; }

function packContents(pack) {
  return pack.versions.map((edition, index) => {
    const rows = edition.items.map(item => {
      const identifier = item.entry_id;
      const name = escapeHTML(item.name);
      const entry = identifier ? `<button type="button" class="text-button" data-pack-entry="${escapeHTML(identifier)}">${name}</button>`
        : `${name} · ${escapeHTML(t("pack_missing"))}`;
      return `<li>${entry} · ${escapeHTML(gameLabel(item.game))} · ${escapeHTML(t(exportKinds[item.kind]))}</li>`;
    }).join("");
    const heading = index ? packLabel(edition) : t("export_list");
    return `<details data-edition="${edition.version}"><summary>${escapeHTML(heading)} (${edition.items.length})</summary><ul>${rows}</ul></details>`;
  }).join("");
}

function localPackCard(pack) {
  const update = galleryState?.preference === true && galleryState.items?.find(item => item.kind === "pack" && item.id === pack.source_id && item.version > pack.version);
  const own = pack.owned;
  const version = t("pack_version", {version: pack.version});
  return `<article class="pack-card" data-local-pack="${escapeHTML(pack.id)}">
    <span class="muted">${escapeHTML(t(own ? "pack_owned" : "pack_received"))} · ${escapeHTML(version + packCode(pack))}</span>
    <h2><bdi>${escapeHTML(pack.name)}</bdi></h2>
    ${packContents(pack)}
    <div class="settings-buttons">
      <button class="button secondary small pack-edit" type="button">${escapeHTML(t(own ? "pack_edit" : "pack_copy"))}</button>
      ${own && shown(4) ? `<button class="button secondary small pack-picture" type="button">${escapeHTML(t("gallery_picture"))}</button>` : ""}
      <button class="button secondary small pack-remove" type="button">${escapeHTML(t("pack_remove"))}</button>
      ${update && !own ? `<button class="button primary small" type="button" data-gallery-item="${escapeHTML(update.id)}">${escapeHTML(t("pack_update_available", {version: update.version}))}</button>` : ""}
    </div></article>`;
}

function galleryCard(item) {
  const type = t({map:"map_variant", gametype:"game_type", film:"film", pack:"pack_single"}[item.kind]);
  const games = item.games.map(gameLabel).join(" · ");
  const version = t("pack_version", {version:item.version});
  const label = [games.toLocaleUpperCase(lang), type].filter(Boolean).join(" • ");
  const hue = state.settings.tile_colors === "uniform" ? 100 : parseInt(item.sha256.slice(0, 2), 16) % 100 + 60;
  const description = item.description.startsWith(games + " · ") ? item.description.slice(games.length + 3) : item.description;
  const name = escapeHTML(item.name);
  return `<article class="card gallery-card">
    <div class="card-visual" style="--hue:${hue}">
      ${item.thumbnail ? `<img loading="lazy" alt="" src="/api/gallery/image/${encodeURIComponent(item.id)}?revision=${encodeURIComponent(item.sha256)}&session=${encodeURIComponent(gallerySession)}">` : ""}
    </div>
    <div class="card-body">
      <div class="card-kind-line"><span class="card-kind" title="${escapeHTML(label)}">${escapeHTML(label)}</span></div>
      <h3><button type="button" class="gallery-info" data-gallery-info="${escapeHTML(item.id)}" aria-haspopup="dialog" aria-label="${escapeHTML(t("detail_level"))} · ${name}"><bdi>${name}</bdi><span aria-hidden="true">ⓘ</span></button></h3>
      ${description ? `<p title="${escapeHTML(item.description)}">${escapeHTML(description)}</p>` : ""}
      <div class="gallery-actions">
        <div class="card-meta"><span>${escapeHTML(version)}</span><span>${escapeHTML(packageSize(item.size))}</span></div>
        <button class="button secondary small" type="button" data-gallery-item="${escapeHTML(item.id)}" aria-label="${escapeHTML(t("gallery_preview"))} · ${name}">${escapeHTML(t("gallery_preview"))}</button>
      </div>
    </div>
  </article>`;
}

function setPackFilter(select, options) {
  const value = select.value;
  select.replaceChildren(...options.map(([key, text]) => new Option(text, key)));
  if (options.some(([key]) => key === value)) select.value = value;
}

function packGames(pack) {
  return [...new Set(pack.versions[0].items.map(item => item.game))];
}

function renderPackList() {
  const online = packView === "gallery";
  const items = online ? galleryItems || [] : state.packs || [];
  const query = $("#pack-search").value.trim().toLocaleLowerCase(lang);
  const type = online ? galleryKind : $("#pack-filter").value, game = $("#pack-game").value;
  const sub = online && type !== "all";
  // Gallery categories and collections are navigation, like library folders.
  // With search alone the native search field already has its own clear button.
  $("#clear-pack-filters").hidden = ($("#pack-game").hidden || game === "all") && (online || type === "all");
  for (const button of $$("[data-gallery-kind], [data-pack-view]")) {
    const active = button.dataset.galleryKind ? online && button.dataset.galleryKind === type
      : button.dataset.packView === packView && !sub;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  $('[data-pack-view="gallery"]').classList.toggle("within", sub);
  const matches = online ? [] : items.filter(item => {
    const kind = item.owned ? "owned" : "received";
    if (type !== "all" && kind !== type) return false;
    const games = packGames(item);
    if (game !== "all" && !games.includes(game)) return false;
    const names = [item.name, ...item.versions[0].items.map(file => file.name)];
    return names.join(" ").toLocaleLowerCase(lang).includes(query);
  });
  const list = $("#pack-list");
  list.classList.toggle("grid", online);
  for (const button of $$("#pack-type-bar button"))
    button.setAttribute("aria-pressed", String(button.dataset.packType === type));
  const listing = online ? galleryListing(items, query, game) : null;
  if (!online) {
    $("#pack-results").hidden = !matches.length;
    $("#pack-result-count").textContent = counted("results", matches.length);
  }
  const cards = online ? listing.cards : matches.map(localPackCard).join("");
  if (list.packContent !== cards) {
    const open = $$("details[open]", list).map(el => [el.closest("article").dataset.localPack, el.dataset.edition]);
    list.innerHTML = cards;
    list.packContent = cards;
    for (const [id, version] of open) {
      const details = $(`[data-local-pack="${CSS.escape(id)}"] [data-edition="${CSS.escape(version)}"]`, list);
      if (details) details.open = true;
    }
  }
  const status = $("#pack-status");
  status.textContent = "";
  if (online && galleryBusy) status.textContent = t("gallery_loading");
  else if (online) {
    const empty = galleryItems && !listing.found ? t(items.length ? "empty_search_title" : "gallery_empty") : "";
    status.textContent = [galleryError && t(galleryError), empty].filter(Boolean).join(" ");
  }
  else if (!online && !matches.length) status.textContent = t(items.length ? "empty_search_title" : "pack_empty");
  status.hidden = !status.textContent;
}

function renderPackView() {
  if (packArchive !== state.archive) {
    packArchive = state.archive;
    clearGallery();
    $("#pack-search").value = "";
    $("#pack-list").replaceChildren();
    $("#pack-list").packContent = "";
  }
  $("#files-view").hidden = Boolean(packView);
  $("#packs-view").hidden = !packView;
  $("#packs-count").textContent = (state.packs || []).length;
  galleryMenu();
  if (!packView) {
    for (const button of $$("[data-gallery-kind], [data-pack-view]")) {
      button.classList.remove("active", "within");
      button.removeAttribute("aria-current");
    }
    $("#pack-list").replaceChildren();
    $("#pack-list").packContent = "";
    return;
  }
  const online = packView === "gallery";
  if (!online) $("#packs-title").textContent = t("my_packs");
  $("#pack-actions").hidden = online;
  $("#gallery-folder-picture").hidden = !shown(4);  // for publishing a gallery
  $("#gallery-intro").hidden = !online || Boolean(galleryItems);
  $("#gallery-hint").textContent = t(galleryState?.configured ? "gallery_hint" : "gallery_unconfigured");
  $("#gallery-connect").hidden = !galleryState?.configured;
  $("#gallery-connect").disabled = galleryBusy;
  const items = online ? galleryItems || [] : state.packs || [];
  $("#pack-filters").hidden = !items.length;
  const filters = [["owned", "pack_owned"], ["received", "pack_received"]];
  const filterLabel = t("packs");
  $("#pack-filter").setAttribute("aria-label", filterLabel);
  $("#pack-type-bar").setAttribute("aria-label", filterLabel);
  setPackFilter($("#pack-filter"), [["all", "game_all"], ...filters].map(([key, label]) => [key, t(label)]));
  const bar = $("#pack-type-bar");
  const options = [...$("#pack-filter").options];
  const signature = JSON.stringify(options.map(option => [option.value, option.text]));
  if (bar.dataset.options !== signature) {
    bar.replaceChildren(...options.map(option => {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.packType = option.value;
      button.textContent = option.value === "all" ? t("game_all") : option.text;
      button.onclick = () => {
        $("#pack-filter").value = option.value;
        renderPackList();
      };
      return button;
    }));
    bar.dataset.options = signature;
  }
  const scoped = online && galleryKind !== "all" ? items.filter(item => item.kind === galleryKind) : items;
  const games = [...new Set(scoped.flatMap(item => online ? item.games : packGames(item)))].sort();
  setPackFilter($("#pack-game"), [["all", t("folder_all_games")], ...games.map(game => [game, gameLabel(game)])]);
  $("#pack-game").hidden = games.length < 2;
  renderPackList();
}

function startPackExport(pack) {
  const ids = pack ? pack.versions[0].items.map(item => item.entry_id).filter(Boolean) : [];
  openSharing("export", new Set(ids));
  editingPack = pack?.owned ? pack : null;
  $("#export-pack").checked = true;
  $("#pack-name").value = pack?.name || "";
  preparePackEditor();
  $("#pack-name").focus();
}

async function removePack(pack) {
  const archive = state.archive;
  const message = [t("pack_remove_confirm"), pack.owned && t("pack_remove_owned")].filter(Boolean).join(" ");
  const confirmed = await ask(message, {title:packLabel(pack), ok:t("pack_remove"), danger:true});
  if (confirmed) await action(() => api("pack/remove", {archive, id:pack.id, version:pack.version}));
}

function refreshPackDraft() {
  if (!editingPack) return;
  const current = state.packs.find(pack => pack.id === editingPack.id);
  if (!current?.owned || current.version !== editingPack.version) {
    formFailed($("#export-form"), t("error_pack_changed"));
    return;
  }
  for (const item of current.versions[0].items) {
    const replacement = replacements.get(item.slot);
    if (replacement) {
      if (!replacement.original && item.entry_id) replacement.restore = true;
      replacement.original = item.entry_id;
    }
  }
  editingPack = current;
}

function preparePackEditor() {
  const enabled = $("#export-pack").checked;
  $("#pack-fields").hidden = !enabled;
  $("#pack-name").required = enabled;
  $("#pack-replacements").hidden = !editingPack;
  const container = $("#pack-replacements div");
  container.replaceChildren();
  if (!editingPack || !enabled) return;
  const previous = editingPack.versions[0].items;
  const existing = new Set(previous.map(item => item.entry_id));
  for (const item of previous) {
    const label = document.createElement("label");
    label.append(item.name + " · " + gameLabel(item.game));
    const select = document.createElement("select");
    select.dataset.slot = item.slot;
    select.add(new Option(t("pack_no_replacement"), ""));
    const assigned = replacements.get(item.slot);
    if (assigned && exportEntries.has(assigned.id)) {
      select.add(new Option(exportName(exportEntries.get(assigned.id)), assigned.id));
      select.value = assigned.id;
    }
    const offer = () => {
      const taken = new Set([...replacements.values()].map(value => value.id));
      if (!select.dataset.ready) {
        for (const entry of exportEntries.values()) {
          if (entry.id !== assigned?.id && !existing.has(entry.id) && entry.metadata.kind === item.kind && entry.metadata.game === item.game) {
            select.add(new Option(exportName(entry), entry.id));
          }
        }
        select.dataset.ready = "true";
      }
      for (const option of select.options) option.disabled = taken.has(option.value) && !option.selected;
    };
    select.onpointerdown = select.onfocus = offer;
    select.onchange = () => {
      const last = replacements.get(item.slot);
      if (select.value) {
        const restore = last ? last.restore : manualSelection.delete(item.entry_id);
        replacements.set(item.slot, {id:select.value, original:item.entry_id, restore});
      } else {
        if (last?.restore && exportEntries.has(item.entry_id)) manualSelection.add(item.entry_id);
        replacements.delete(item.slot);
      }
      clearExport(true);
      updateExportChoices();
    };
    label.append(select);
    container.append(label);
  }
}

function setExportSelection(ids, checked) {
  if (editingPlainSelection()) {
    for (const id of ids) {
      if (checked) plainSelection.add(id);
      else plainSelection.delete(id);
    }
    return;
  }
  const changed = new Set(ids);
  for (const [slot, replacement] of replacements) {
    if (changed.has(replacement.original)) replacement.restore = false;
    if (!checked && changed.has(replacement.id)) {
      replacements.delete(slot);
      const select = $(`#pack-replacements select[data-slot="${CSS.escape(slot)}"]`);
      if (select) select.value = "";
    }
  }
  for (const id of ids) {
    if (checked) manualSelection.add(id);
    else manualSelection.delete(id);
  }
}

function packRequest() {
  if (!$("#export-pack").checked) return {};
  const name = $("#pack-name").value.trim();
  if (!editingPack) return {pack:{name}};
  const previous = state.packs.find(pack => pack.id === editingPack.id);
  if (!previous?.owned) throw new Error(t("error_pack_changed"));
  if ([...replacements.values()].some(replacement => !exportEntries.has(replacement.id))) throw new Error(t("error_pack_selection"));
  const assigned = Object.fromEntries([...replacements].map(([slot, replacement]) => [slot, replacement.id]));
  return {pack:{id:editingPack.id, version:editingPack.version, name, replacements:assigned}};
}

function packSummary(result) {
  const pack = result.pack;
  if (!pack) return "";
  if (pack.status === "older") {
    const message = t("pack_older", {version:pack.previous_version});
    return `<section class="import-notice"><strong>${escapeHTML(packLabel(pack))}</strong><p>${escapeHTML(message)}</p></section>`;
  }
  const counts = ["new", "changed", "unchanged", "removed"].filter(key => pack[key])
    .map(key => `${escapeHTML(t("pack_" + key))} (${pack[key]})`).join(" · ");
  const rows = pack.status === "new" ? [] : result.items.map(item => {
    const name = item.pack_status === "changed" && item.previous_name ? item.previous_name + " → " + item.name : item.name;
    return `<li>${escapeHTML(t("pack_" + item.pack_status))} · ${escapeHTML(name)}</li>`;
  });
  for (const item of pack.removed_items || []) rows.push(`<li>${escapeHTML(t("pack_removed"))} · ${escapeHTML(item.name)}</li>`);
  let note = "";
  if (pack.status === "conflict") note = t("pack_conflict_" + pack.reason);
  else if (pack.status === "same") note = t("pack_same");
  const previous = pack.previous_version && ["update", "conflict"].includes(pack.status)
    ? packLabel({name:pack.previous_name, version:pack.previous_version, source_id:pack.source_id}) + " → " : "";
  if (pack.copy_target) note += " " + t("pack_resume_copy", {pack:packLabel(pack.copy_target)});
  else if (pack.can_copy) note += " " + t("pack_copy") + " · " + t("pack_version", {version:1});
  return `<section class="import-notice"><strong>${escapeHTML(previous + packLabel(pack))}</strong>
    ${note ? `<p>${escapeHTML(note)}</p>` : ""}
    ${rows.length ? `<details><summary>${counts || escapeHTML(t("export_list"))}</summary><ul>${rows.join("")}</ul></details>` : ""}
    ${pack.removed ? `<p>${escapeHTML(t("pack_retained"))}</p>` : ""}</section>`;
}

function requiresPackRestoration(result) {
  return result.changes && (result.pack?.status === "older" || result.pack?.status === "same" && result.pack.history_added > 0);
}

function setupPackConfirmation(result) {
  const pack = result.pack, checkbox = $("#pack-confirm"), apply = $("#import-apply");
  const update = pack?.status === "update", copy = pack?.status === "conflict" && pack.can_copy;
  const restore = requiresPackRestoration(result);
  checkbox.checked = false;
  checkbox.closest("label").hidden = !update && !copy && !restore;
  apply.hidden = !result.changes && !copy;
  apply.disabled = Boolean(update || copy || restore);
  if (apply.disabled) {
    $("span", checkbox.closest("label")).textContent = pack.copy_target
      ? t("pack_resume_copy", {pack:packLabel(pack.copy_target)})
      : t(restore ? "pack_restore_confirm" : copy ? "pack_copy_confirm" : "pack_confirm");
  }
  checkbox.onchange = () => { apply.disabled = !checkbox.checked; };
}

function showPackSettings() {
  const configured = galleryState?.configured === true;
  $("#gallery-nav").hidden = !configured;
  $("#pack-update-settings").hidden = !configured;
  showUpdateSources();
  const checkbox = $("#pack-update-settings input");
  if (!checkbox.disabled) checkbox.checked = galleryState?.preference === true;
  const pending = pendingPreferences.get(true);
  checkbox.indeterminate = pending?.phase === "unknown";
  const status = $("#pack-update-status");
  let key;
  if (pending) key = pending.phase === "unknown" ? "update_unconfirmed" : "updates_status_waiting";
  else if (galleryState?.preference !== true) key = "";  // the empty tick says it
  else if (galleryState.status === "unavailable") key = "updates_status_unavailable";
  else if (galleryState.status !== "available" && galleryState.status !== "current") key = "updates_status_waiting";
  else {
    // A nonempty catalog alone does not mean that an imported pack has an update.
    const received = state?.packs?.filter(pack => !pack.owned) || [];
    if (!received.length) key = "pack_updates_empty";
    else {
      const newer = galleryState.items?.some(item => item.kind === "pack" &&
        received.some(pack => pack.source_id === item.id && pack.version < item.version));
      key = newer ? "pack_updates_available" : "pack_updates_none";
    }
  }
  const message = configured && key ? t(key) : "";
  if (status.textContent !== message) status.textContent = message;
}

async function readGalleryStatus() {
  clearTimeout(galleryTimer);
  const request = ++galleryRequest;
  try {
    const current = await api("gallery/status");
    if (request !== galleryRequest) return;
    if (canRefreshPreference(true)) {
      pendingPreferences.delete(true);
      if (current.gallery_on_open === false && (galleryAutomatic || galleryState?.gallery_on_open) && !gallerySaving)
        clearGallery();
      galleryState = current;
      showPackSettings();
      if (packView) renderPackView();
    }
  } catch { /* A missing status leaves the local pack list available. */ }
  if (request === galleryRequest && galleryState?.configured !== false && !document.hidden) {
    galleryTimer = setTimeout(readGalleryStatus, nextStatusDelay(true, galleryState));
  }
}

async function setPackUpdates(checked) {
  const checkbox = $("#pack-update-settings input");
  checkbox.disabled = true;
  const id = crypto.randomUUID();
  announcePreference(true, "start", id, checked);
  galleryRequest++;
  clearTimeout(galleryTimer);
  try {
    take(await api("settings", {check_pack_updates:checked}));
    announcePreference(true, "saved", id, checked);
  } catch (error) {
    announcePreference(true, "unknown", id, checked);
    toast(error.message, true);
  } finally {
    checkbox.disabled = false;
    showPackSettings();
    if (packView) renderPackView();
    await readGalleryStatus();
  }
}

async function loadGallery(automatic = false) {
  if (galleryBusy || !galleryState?.configured) return;
  if (automatic && (!galleryAutoEnabled() || packView !== "gallery")) return;
  galleryBusy = true;
  const previousAutomatic = galleryAutomatic;
  galleryAutomatic = automatic;
  const archive = state.archive, visit = ++galleryVisit;
  const current = () => visit === galleryVisit && archive === state.archive;
  galleryError = "";
  renderPackView();
  try {
    const result = await api("gallery/list", automatic ? {automatic:true} : {connect:true});
    if (!current()) return;
    if (result.session !== gallerySession) $("#gallery-info-dialog").close();
    galleryItems = result.items;
    gallerySession = result.session;
    galleryCollections = result.collections || [];
    galleryFeatured = result.featured || [];
    if (galleryState?.preference === true && !pendingPreferences.has(true)) {
      // Discard the old comparison while the service confirms the catalog used for pack previews.
      galleryState = {...galleryState, status:"waiting", items:[]};
      showPackSettings();
      await readGalleryStatus();
    }
  } catch (error) {
    if (current()) {
      galleryAutomatic = previousAutomatic;
      galleryError = ["gallery_invalid", "gallery_changed", "library_changed"].includes(error.code)
        ? "error_" + error.code : "error_gallery_unavailable";
    }
  } finally {
    if (current()) {
      galleryBusy = false;
      renderPackView();
    }
  }
}

function previewGalleryItem(identifier) {
  const online = packView === "gallery";
  const item = (online ? galleryItems : galleryState?.items)?.find(entry => entry.id === identifier);
  if (!item) return;
  openSharing("import", undefined, item);
  prepareImport({...item, session: online ? gallerySession : null});
}

function bindPacks() {
  // Match tab order to the visible controls and keep keyboard focus across breakpoints.
  const row = $("#pack-filters"), search = $(".search", row), bar = $("#pack-type-bar"), select = $("#pack-filter");
  const narrow = matchMedia("(max-width:760px)"), compact = matchMedia("(max-width:1150px)");
  let lastTypeFocus = null;
  document.addEventListener("focusin", event => {
    lastTypeFocus = bar.contains(event.target) || event.target === select ? event.target : null;
  });
  document.addEventListener("pointerdown", () => { lastTypeFocus = null; });
  const arrangeSearch = () => {
    const active = document.activeElement;
    if (narrow.matches === (row.firstElementChild === search)) return;
    if (narrow.matches) row.prepend(search);
    else $("#clear-pack-filters").before(search);
    if (active === $("#pack-search")) active.focus({preventScroll:true});
  };
  arrangeSearch();
  narrow.addEventListener("change", arrangeSearch);
  row.addEventListener("focusin", event => {
    if (event.target === $("#pack-search")) arrangeSearch();
  });
  compact.addEventListener("change", () => {
    if (!lastTypeFocus || !packView || row.hidden) return;
    const active = document.activeElement;
    if (active !== lastTypeFocus && active !== document.body) return;
    const target = compact.matches ? select : $('[aria-pressed="true"]', bar);
    target?.focus({preventScroll:true});
  });
  bindGallery();
  for (const button of $$("[data-pack-view]")) button.onclick = () =>
    button.dataset.packView === "gallery" ? enterGallery() : openPackView(button.dataset.packView);
  $("#packs-button").disabled = false;
  for (const button of $$("[data-gallery-kind]")) button.onclick = () => enterGallery(button.dataset.galleryKind);
  $("#pack-create").onclick = () => startPackExport();
  $("#pack-import").onclick = () => openSharing("import");
  $("#pack-filter").onchange = $("#pack-game").onchange = $("#pack-search").oninput = renderPackList;
  $("#clear-pack-filters").onclick = () => {
    $("#pack-search").value = "";
    $("#pack-game").value = $("#pack-filter").value = "all";
    renderPackList();
    $("#pack-search").focus();
  };
  $("#pack-list").onclick = event => {
    const button = event.target.closest("button") || event.target.closest(".gallery-card")?.querySelector(".gallery-info");
    if (!button || button.dataset.galleryCollection) return;
    if (button.dataset.galleryInfo) {
      button.focus({preventScroll:true});
      return showGalleryInfo(button.dataset.galleryInfo);
    }
    if (button.dataset.galleryItem) return previewGalleryItem(button.dataset.galleryItem);
    if (button.dataset.packEntry) return openDetail("entry:" + button.dataset.packEntry);
    const pack = state.packs.find(item => item.id === button.closest("article").dataset.localPack);
    if (pack && button.classList.contains("pack-remove")) return removePack(pack);
    if (pack?.owned && button.classList.contains("pack-picture")) return prepareGalleryPicture(pack);
    if (pack) startPackExport(pack);
  };
  $("#export-pack").onchange = () => {
    // Whichever mode was opened first supplies the initial selection for the other.
    if (plainSelection === null) plainSelection = new Set(exportChosen);
    preparePackEditor();
  };
  $("#pack-name").oninput = () => { clearExport(true); updateExportChoices(); };
  $("#gallery-connect").onclick = () => loadGallery();
  $("#pack-update-settings input").onchange = event => setPackUpdates(event.target.checked);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(galleryTimer);
    else if (!$("#pack-update-settings input").disabled && galleryState?.configured !== false) readGalleryStatus();
  });
  readGalleryStatus();
}
