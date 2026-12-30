"use strict";

// The optional layout groups existing catalog IDs. Navigation alone never asks for a ZIP.
const galleryKinds = {pack:"packs", map:"map_variants", gametype:"game_types", film:"films"};
let galleryKind = "all", galleryCollection = null, galleryCollections = [], galleryFeatured = [];
let galleryAutomatic = false, gallerySaving = false;

function clearGallery() {
  galleryVisit++;
  galleryItems = gallerySession = null;
  galleryCollections = [];
  galleryFeatured = [];
  galleryKind = "all";
  galleryCollection = null;
  galleryBusy = galleryAutomatic = false;
  galleryError = "";
  $("#gallery-tiles").replaceChildren();
  $("#gallery-tiles").packContent = "";
  $("#gallery-info-dialog").close();
}

function galleryAutoEnabled() {
  return (galleryState?.gallery_on_open ?? state.settings.gallery_on_open) === true;
}

function galleryMenu() {
  const kinds = new Set((galleryItems || []).map(item => item.kind));
  for (const button of $$("[data-gallery-kind]")) button.hidden = !kinds.has(button.dataset.galleryKind);
  $("#gallery-categories").hidden = !kinds.size;
  if (!kinds.has(galleryKind)) galleryKind = "all";
  if (!galleryCollections.some(group => group.id === galleryCollection && group.kind === galleryKind)) galleryCollection = null;
  const online = packView === "gallery";
  $("#packs-view").toggleAttribute("data-online", online);
  $("#gallery-auto").hidden = !online || !galleryState?.configured;
  const check = $("#gallery-auto input");
  if (!gallerySaving) check.checked = galleryAutoEnabled();
  check.disabled = gallerySaving || desktopOffline;
  $("#gallery-auto-note").hidden = !online || !galleryState?.configured || !!galleryItems;
  $("#gallery-auto").title = t("gallery_auto_note");
  $("#gallery-home").hidden = !online;
  $("#gallery-back").hidden = !online || galleryKind === "all";
  if (!online) {
    $("#gallery-tiles").replaceChildren();
    $("#gallery-tiles").packContent = "";
    return;
  }
  const current = galleryCollections.find(group => group.id === galleryCollection);
  $("#packs-title").textContent = current?.name || (galleryKind === "all" ? t("online_gallery") : t(galleryKinds[galleryKind]));
  $("#gallery-back").textContent = "← " + t(current ? galleryKinds[galleryKind] : "online_gallery");
}

function enterGallery(kind = "all", collection = null) {
  galleryKind = kind;
  galleryCollection = collection;
  openPackView("gallery");
  $("#packs-title").focus({preventScroll:true});
  if (galleryAutoEnabled() && !gallerySaving) loadGallery(true);
}

async function changeGalleryAuto() {
  if (gallerySaving || desktopOffline) return;
  const check = $("#gallery-auto input"), wanted = check.checked, archive = state.archive;
  gallerySaving = true;
  galleryRequest++;
  check.disabled = true;
  check.indeterminate = true;
  if (!wanted) { clearGallery(); renderPackView(); }
  try {
    take(await api("settings", {gallery_on_open:wanted}));
    if (archive !== state.archive) return;
    galleryRequest++;
    if (galleryState) galleryState.gallery_on_open = state.settings.gallery_on_open;
    closeFailures.delete("setting:gallery_on_open");
  } catch (error) {
    const message = t("gallery_auto") + " · " + error.message;
    closeFailures.set("setting:gallery_on_open", message);
    toast(message, true);
  } finally {
    gallerySaving = false;
    check.indeterminate = false;
    check.disabled = desktopOffline;
    renderPackView();
    await readGalleryStatus();
  }
  if (wanted && archive === state.archive && packView === "gallery" && galleryAutoEnabled()) loadGallery(true);
}

function galleryMosaic(members) {
  const seen = new Set(), pictures = [];
  for (const item of members) {
    if (!item.thumbnail || seen.has(item.thumbnail)) continue;
    seen.add(item.thumbnail);
    pictures.push(`<img alt="" loading="lazy" src="/api/gallery/image/${encodeURIComponent(item.id)}?revision=${encodeURIComponent(item.sha256)}&session=${encodeURIComponent(gallerySession)}">`);
    if (pictures.length === 4) break;
  }
  return pictures.length
    ? `<span class="folder-mosaic mosaic-${pictures.length}">${pictures.join("")}</span><span class="folder-mark">${FOLDER_ICON}</span>`
    : `<span class="folder-icon">${FOLDER_ICON}</span>`;
}

function galleryTile(id, label, members, collection = false) {
  const cover = collection && galleryCollections.find(group => group.id === id)?.thumbnail;
  const visual = cover ? `<span class="folder-mosaic mosaic-1"><img class="gallery-cover" alt="" loading="lazy"
    src="/api/gallery/image/${encodeURIComponent(id)}?revision=${encodeURIComponent(cover)}&session=${encodeURIComponent(gallerySession)}"></span><span class="folder-mark">${FOLDER_ICON}</span>`
    : galleryMosaic(members);
  const count = counted("folder_items", members.length);
  return `<button class="card gallery-tile" type="button" ${collection ? "data-gallery-collection" : "data-gallery-category"}="${escapeHTML(id)}">
    <span class="card-visual">${visual}</span>
    <span class="card-body"><strong>${escapeHTML(label)}</strong><span class="muted">${escapeHTML(count)}</span></span>
  </button>`;
}

function galleryListing(items, query, game) {
  const byID = new Map(items.map(item => [item.id, item]));
  const permitted = item => item && (game === "all" || item.games.includes(game));
  const members = group => group.items.map(id => byID.get(id)).filter(permitted);
  const groups = new Map(galleryCollections.map(group => [group.id, group]));
  const chosen = groups.get(galleryCollection);
  const scope = (chosen ? members(chosen) : items.filter(item => permitted(item) &&
    (galleryKind === "all" || item.kind === galleryKind)));
  const home = galleryKind === "all" && !query && game === "all";
  const label = $("#gallery-recommendations"), tiles = $("#gallery-tiles");
  let folders = "", cards = "", count = 0;
  if (home) {
    for (const [kind, key] of Object.entries(galleryKinds)) {
      const set = items.filter(item => item.kind === kind);
      if (set.length) folders += galleryTile(kind, t(key), set);
    }
    for (const id of galleryFeatured) {
      const group = groups.get(id), item = byID.get(id);
      if (group && members(group).length) cards += galleryTile(id, group.name, members(group), true);
      else if (item) cards += galleryCard(item);
    }
  } else {
    const grouped = new Set();
    if (!chosen && !query) {
      for (const group of galleryCollections) {
        if (galleryKind !== "all" && group.kind !== galleryKind) continue;
        const visible = members(group);
        if (!visible.length) continue;
        folders += galleryTile(group.id, group.name, visible, true);
        visible.forEach(item => grouped.add(item.id));
      }
    }
    const matches = scope.filter(item => !grouped.has(item.id) && [item.name, item.description, ...item.games.map(gameLabel)]
      .join(" ").toLocaleLowerCase(lang).includes(query));
    cards = matches.map(galleryCard).join("");
    count = grouped.size + matches.length;
  }
  if (tiles.packContent !== folders) {
    tiles.innerHTML = folders;
    tiles.packContent = folders;
  }
  label.hidden = !home || !cards;
  $("#gallery-home").hidden = !folders && label.hidden;
  $("#gallery-home").classList.toggle("with-items", !home && !!folders && !!cards);
  $("#pack-results").hidden = home || !count || galleryBusy || Boolean(galleryError);
  $("#pack-result-count").textContent = counted("results", count);
  return {cards, found:!!(folders || cards)};
}

// A publication file is separate from the playable pack and does not change its version.
function prepareGalleryPicture(pack = null) {
  const dialog = $("#gallery-picture-dialog"), form = $("#gallery-picture-form"), archive = state.archive;
  const id = $("#gallery-folder-id"), file = $("#gallery-picture-file"), preview = $("#gallery-picture-preview");
  const submit = $('button[type="submit"]', form);
  let url;
  const reset = () => {
    if (url) URL.revokeObjectURL(url);
    url = null;
    preview.removeAttribute("src");
    preview.hidden = submit.disabled = true;
    formError(form);
  };
  form.reset();
  reset();
  $("#gallery-picture-heading").textContent = pack ? t("gallery_picture") + " · " + pack.name : t("gallery_folder_picture");
  $("#gallery-folder-field").hidden = id.disabled = Boolean(pack);
  $("#gallery-folder-options").replaceChildren(...galleryCollections.map(group => new Option(group.name, group.id)));
  $("#gallery-picture-choose").onclick = () => file.click();
  file.onchange = () => {
    reset();
    const image = file.files[0];
    if (!image) return;
    if (image.size > 64 * 1024 * 1024) return formError(form, t("error_image_too_large"));
    url = URL.createObjectURL(image);
    preview.src = url;
    preview.hidden = submit.disabled = false;
  };
  dialog.onclose = () => {
    if (dialog.open) return;
    reset();
    form.reset();
    $("#gallery-picture-heading").textContent = "";
    $("#gallery-folder-options").replaceChildren();
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const image = file.files[0];
    if (!image || form.inert) return;
    const query = new URLSearchParams({archive, kind: pack ? "pack" : "collection", id: pack?.source_id || id.value});
    formError(form);
    try {
      const result = await whileSaving(form, () => api("gallery/cover?" + query, image));
      if (!dialog.open || archive !== state.archive) return;
      const link = document.createElement("a");
      link.href = result.url;
      link.download = result.filename;
      if (window.whfmDesktop) startingDownloads.add(link.href);
      try { link.click(); }
      catch (error) { startingDownloads.delete(link.href); throw error; }
      dialog.close();
    } catch (error) {
      if (dialog.open) formError(form, error.message);
    }
  };
  openWindow(dialog);
  (pack ? $("#gallery-picture-choose") : id).focus();
}

function bindGallery() {
  $("#gallery-folder-picture").onclick = () => prepareGalleryPicture();
  $("#packs-view").addEventListener("error", event => {
    const img = event.target;
    if (!img.matches?.("img.gallery-cover") || !galleryItems) return;
    const tile = img.closest("[data-gallery-collection]");
    const group = galleryCollections.find(one => one.id === tile?.dataset.galleryCollection);
    if (!group || !img.isConnected) return;
    const items = new Map(galleryItems.map(item => [item.id, item])), game = $("#pack-game").value;
    const members = group.items.map(key => items.get(key)).filter(item => item && (game === "all" || item.games.includes(game)));
    $(".card-visual", tile).innerHTML = galleryMosaic(members);
  }, true);
  $("#gallery-auto input").onchange = changeGalleryAuto;
  $("#gallery-back").onclick = () => enterGallery(galleryCollection ? galleryKind : "all");
  $("#packs-view").addEventListener("click", event => {
    const button = event.target.closest("[data-gallery-category],[data-gallery-collection]");
    if (!button || packView !== "gallery") return;
    if (button.dataset.galleryCategory) return enterGallery(button.dataset.galleryCategory);
    const group = galleryCollections.find(item => item.id === button.dataset.galleryCollection);
    if (group) enterGallery(group.kind, group.id);
  });
}
