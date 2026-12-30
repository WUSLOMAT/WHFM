"use strict";

// Only the library groups cards. Filters, selection, lists and file operations still use individual entries.
const openVersions = new Set(), versionIndex = new Map();

function indexVersions() {
  versionIndex.clear();
  const byId = new Map(state.entries.map(entry => [entry.id, entry]));
  for (const group of state.version_groups) {
    for (const member of group.members) {
      const entry = byId.get(member.entry_id);
      if (entry) versionIndex.set(entry.id, {group, member, item: {entry, metadata: entry.metadata}});
    }
  }
}

function versionTitle(id, index = versionIndex) {
  const {item, member: {designation}} = index.get(id), name = title(item);
  const label = name.toLowerCase().endsWith(" " + designation.toLowerCase()) ? "" : designation;
  return [name, label, creatorInfo(item).name, when(item.metadata.variant_date, 3)].filter(Boolean).join(" · ");
}

function selectedMaps() {
  if (view !== "library" || !shown(2) || !selection.size) return [];
  const chosen = items().filter(item => selection.has(item.key));
  return chosen.every(item => kindOf(item.metadata) === "map" && (item.metadata.game || "Halo3") === (chosen[0].metadata.game || "Halo3")) ? chosen : [];
}

function matchingGroups(maps) {
  if (!maps.length) return [];
  const existing = maps.length === 1 ? versionIndex.get(maps[0].entry.id)?.group.id : null;
  return state.version_groups.filter(group => group.game === (maps[0].metadata.game || "Halo3") && group.id !== existing);
}

// The order set by hand, from the oldest to the newest; null for a group sorted by date.
function savedOrder(group) {
  const placed = group.members.filter(member => member.position != null).sort((a, b) => a.position - b.position);
  return placed.length ? placed.map(member => member.entry_id) : null;
}

// A group from the oldest to the newest version: by date, or as sorted by hand.
// An origin always stands before what is based on it, even with a newer date: that is only the date of its last save.
// Without a date that of the origin counts, else the version is taken for the oldest.
function versionOrder(group, order = savedOrder(group), parentOf = id => versionIndex.get(id).member.parent_id, index = versionIndex) {
  const ids = group.members.map(member => member.entry_id).filter(id => index.has(id)), known = new Set(ids);
  const place = new Map((order || []).map((id, index) => [id, index])), dates = new Map(), names = new Map();
  for (const id of ids) {
    let at = id, date = null;
    for (const seen = new Set(); known.has(at) && !seen.has(at) && (date = versionDate(at, index)) == null; at = parentOf(at)) seen.add(at);
    dates.set(id, date ?? -Infinity);
    names.set(id, title(index.get(id).item));
  }
  ids.sort((a, b) => {
    if (order) return place.get(a) - place.get(b);
    return (dates.get(a) !== dates.get(b) ? dates.get(a) - dates.get(b) : 0) ||
      names.get(a).localeCompare(names.get(b), lang) || (a < b ? -1 : 1);
  });
  const ordered = new Set();
  for (const id of ids) {
    const chain = new Set();
    for (let at = id; known.has(at) && !ordered.has(at) && !chain.has(at); at = parentOf(at)) chain.add(at);
    [...chain].reverse().forEach(at => ordered.add(at));
  }
  return [...ordered];
}
function versionDate(id, index = versionIndex) { return dateNumber(index.get(id).item.metadata.variant_date); }

// What a version is called in the timeline, on its card and in the dialog: its own name, else its number.
function versionMarks(ids, designationOf = id => versionIndex.get(id).member.designation) {
  return new Map(ids.map((id, index) => [id, designationOf(id).trim() || String(index + 1)]));
}

// The lines of the timeline. A version without an origin goes to the end of the first line. One with an origin goes on in
// its line when the origin is the last there, else a line of its own branches off below. Of several branches of one line the
// one that starts furthest right comes first, so that no connection runs through a version.
function versionLines(ids) {
  const first = {start: 0, ids: [], branches: []}, spots = new Map(), lines = [], todo = [first];
  for (const id of ids) {
    const {parent_id: from} = versionIndex.get(id).member, origin = spots.get(from);
    let line = origin?.line || first;
    if (origin && line.ids.at(-1) !== from) {
      line = {from, start: origin.column + 1, ids: [], branches: []};
      origin.line.branches.push(line);
    }
    spots.set(id, {line, column: line.start + line.ids.length});
    line.ids.push(id);
  }
  while (todo.length) {
    const line = todo.pop();
    line.index = lines.push(line) - 1;
    todo.push(...line.branches.sort((a, b) => b.start - a.start).reverse());
  }
  return {lines, spots, columns: Math.max(...[...spots.values()].map(spot => spot.column)) + 1};
}

// Where each open timeline is scrolled to and which of its versions the keyboard is at; both outlive a new drawing of the page.
const lineScroll = new Map(), linePoint = new Map(), LINE_HEIGHT = 28;

function versionLine(group, ids, marks, maps) {
  const {lines, spots, columns} = versionLines(ids), visibleIds = new Map(maps.map(item => [item.entry.id, item]));
  const pen = document.createElement("canvas").getContext("2d");
  pen.font = `600 14px ${getComputedStyle(document.body).fontFamily}`;
  // Every column is as wide as its widest version, from 28 to 96 px as in .version-point, with 26 px for the connection.
  const widths = Array(columns).fill(28);
  for (const [id, {column}] of spots) widths[column] = Math.min(96, Math.max(widths[column], Math.ceil(pen.measureText(marks.get(id)).width) + 18));
  let width = 3;
  const middles = widths.map(wide => { width += wide + 26; return width - 26 - wide / 2; });
  width -= 23;
  const x = id => middles[spots.get(id).column], y = id => (spots.get(id).line.index + .5) * LINE_HEIGHT;
  const byHand = Boolean(savedOrder(group)), links = [], tip = id => versionTip(id, marks);
  for (const line of lines) {
    line.ids.forEach((id, index) => {
      const before = index ? line.ids[index - 1] : line.from;
      if (!before) return;
      const based = versionIndex.get(id).member.parent_id === before;
      if (!based && !byHand && (versionDate(before) == null || versionDate(id) == null)) return;  // no date, no order to show
      const path = `M${x(before)} ${y(before)}${y(before) === y(id) ? "" : `V${y(id)}`}H${x(id)}`;
      links.push(`<g class="${based ? "based" : "sorted"}"><title>${escapeHTML(based ? `${marks.get(id)}: ${t("based_on_value", {name: marks.get(before)})}` : t(byHand ? "version_sorted_hand" : "version_sorted_date"))}</title><path class="reach" d="${path}"/><path d="${path}"/></g>`);
    });
  }
  const chosen = ids.filter(id => visibleIds.has(id) && selection.has(visibleIds.get(id).key));
  const first = state.settings.version_cards === "newest" ? ids.findLast(id => visibleIds.has(id)) : ids.find(id => visibleIds.has(id));  // where it opens
  const point = [linePoint.get(group.id), chosen.at(-1), first].find(id => visibleIds.has(id));
  const points = ids.map(id => {
    const place = `style="left:${x(id)}px;top:${y(id)}px"`, mark = escapeHTML(marks.get(id));
    if (!visibleIds.has(id)) return `<span class="version-point" ${place} title="${escapeHTML(`${tip(id)}\n${t("version_hidden")}`)}">${mark}</span>`;
    const {key} = visibleIds.get(id), pressed = shown(2) ? ` aria-pressed="${selection.has(key)}"` : "";
    return `<button type="button" class="version-point" ${place} data-entry="${id}" data-line="${spots.get(id).line.index}" data-column="${spots.get(id).column}"${pressed} tabindex="${id === point ? 0 : -1}" title="${escapeHTML(tip(id))}" aria-label="${escapeHTML(`${marks.get(id)}: ${tip(id).replaceAll("\n", ", ")}`)}">${mark}</button>`;
  }).join("");
  const height = lines.length * LINE_HEIGHT;
  const move = (name, sign) => `<button type="button" class="version-move ${name}" aria-label="${escapeHTML(t(`version_${name}`))}" title="${escapeHTML(t(`version_${name}`))}">${sign}</button>`;
  return `<div class="version-line" data-width="${width}" data-lines="${lines.length}">${move("older", "‹")}
      <div class="version-track" role="group" aria-label="${escapeHTML(group.name)}"><div class="version-canvas" style="width:${width}px;height:${height}px">
        <svg width="${width}" height="${height}">${links.join("")}</svg>${points}</div></div>
      ${move("newer", "›")}<span class="version-range"></span></div>`;
}

function versionTip(id, marks) {
  const {item, member} = versionIndex.get(id), parent = marks.get(member.parent_id);
  return [versionTitle(id), item.metadata.variant_date ? "" : t("version_undated"), parent ? t("based_on_value", {name: parent}) : ""].filter(Boolean).join("\n");
}

// With more versions than fit, the timeline scrolls on its own: with the arrows, by swiping and along with the keyboard.
function placeVersionLines() {
  for (const line of $$(".version-line")) {
    const track = $(".version-track", line), id = line.closest(".version-set").dataset.group;
    const fits = () => Number(line.dataset.width) + 24 <= line.clientWidth;  // 24: its padding
    line.classList.remove("own-row");
    line.classList.toggle("own-row", !fits() && matchMedia("(max-width: 1400px)").matches);
    const scrolls = !fits(), tile = line.closest(".version-tile");
    line.classList.toggle("scrolls", scrolls);
    tile.parentElement.style.setProperty("--tile-height", `${tile.offsetHeight}px`);
    tile.parentElement.classList.toggle("tall", tile.offsetHeight > innerHeight * .4);  // staying in sight it would cover the cards
    if (!scrolls) continue;
    const most = track.scrollWidth - track.clientWidth, points = $$("button.version-point", track);
    const middle = point => {
      const start = point.offsetLeft - track.clientWidth / 2;
      lineScroll.set(id, start < most ? Math.max(0, start) : Infinity);
    };
    // Opened just now: at the chosen version, else at the one whose card is the first; the newest may branch off anywhere.
    const first = points.at(state.settings.version_cards === "newest" ? -1 : 0);
    if (!lineScroll.has(id)) middle($$('.version-point[aria-pressed="true"]', track).at(-1) || first);
    // A filter can leave only pale versions in sight: then likewise at the first that it shows.
    const from = Math.min(most, lineScroll.get(id));
    if (!points.some(({offsetLeft: x}) => x > from && x < from + track.clientWidth)) middle(first);
    track.scrollLeft = Math.min(most, lineScroll.get(id));
    showLineRange(line, track);
  }
}
function showLineRange(line, track) {
  const from = track.scrollLeft, to = from + track.clientWidth, points = $$(".version-point", track);
  const inside = points.map((point, index) => [point.offsetLeft, index + 1]).filter(([x]) => x > from && x < to).map(([, number]) => number);
  $(".older", line).disabled = from < 2;
  $(".newer", line).disabled = to > track.scrollWidth - 2;
  // With branches the versions in sight are not in one row of numbers.
  $(".version-range", line).textContent = inside.length && line.dataset.lines === "1" ? t("version_range", {from: Math.min(...inside), to: Math.max(...inside), total: points.length}) : "";
}

function bindVersionLine(tile, id, maps) {
  const line = $(".version-line", tile);
  if (!line) return;
  const track = $(".version-track", line), points = $$("button.version-point", track), items = new Map(maps.map(item => [item.entry.id, item]));
  track.onscroll = () => {  // at the newest it stays there, also in a narrower window
    lineScroll.set(id, track.scrollLeft + track.clientWidth > track.scrollWidth - 2 ? Infinity : track.scrollLeft);
    showLineRange(line, track);
  };
  for (const [name, direction] of [["older", -1], ["newer", 1]]) {
    $(`.${name}`, line).onclick = () => track.scrollBy({left: direction * track.clientWidth * .8, behavior: "smooth"});
  }
  const go = point => {
    if (!point) return;
    points.forEach(other => { other.tabIndex = other === point ? 0 : -1; });
    linePoint.set(id, point.dataset.entry);
    point.focus({preventScroll: true});
    point.scrollIntoView({block: "nearest", inline: "nearest"});
  };
  // The card of the version under the mouse, or at which the keyboard is, has a frame meanwhile.
  // After a click the page is drawn anew and the focus set again, which the browser takes for the keyboard's (byMouse).
  const frame = (key, on) => $(`#grid .card[data-key="${key}"]`)?.classList.toggle("pointed", on);
  const atKeyboard = point => point.matches(":focus-visible") && !Object.hasOwn(point.dataset, "byMouse");
  for (const point of points) {
    const {key} = items.get(point.dataset.entry);
    point.onpointerenter = event => { if (event.pointerType !== "touch") frame(key, true); };  // a finger never leaves again
    point.onfocus = () => { if (atKeyboard(point)) frame(key, true); };
    point.onpointerleave = () => frame(key, atKeyboard(point));
    point.onblur = () => {
      delete point.dataset.byMouse;
      frame(key, point.matches(":hover"));
    };
    const spot = other => [Number(other.dataset.line), Number(other.dataset.column)];
    point.onclick = event => {
      linePoint.set(id, point.dataset.entry);
      if (!shown(2)) return openDetail(key);
      const chosen = !selection.has(key), hovered = event.pointerType !== "touch" && point.matches(":hover");
      chosen ? selection.add(key) : selection.delete(key);
      render();
      const again = $(`[data-group="${id}"] .version-point[data-entry="${point.dataset.entry}"]`);
      if (event.detail) again.dataset.byMouse = "";  // 0: the click came from the space bar
      again.focus({preventScroll: true});
      if (hovered) {  // the new one does not know yet that the mouse is on it, so it would not notice either that it leaves
        frame(key, true);
        window.addEventListener("pointermove", ({target}) => { if (target !== again) frame(key, atKeyboard(again)); }, {once: true});
      }
      if (chosen) $(`.card[data-key="${key}"]`)?.scrollIntoView({block: "nearest"});
      if (!event.detail) again.scrollIntoView({block: "nearest", inline: "nearest"});  // the keyboard stays where it can be seen
    };
    point.onkeydown = event => {
      const [row, column] = spot(point), last = points.length - 1;
      const inLine = points.filter(other => spot(other)[0] === row), index = inLine.indexOf(point);
      const near = step => {  // the closest version in the next line that has one
        const rows = points.filter(other => (spot(other)[0] - row) * step > 0);
        const next = Math.min(...rows.map(other => Math.abs(spot(other)[0] - row)));
        return rows.filter(other => Math.abs(spot(other)[0] - row) === next)
          .sort((a, b) => Math.abs(spot(a)[1] - column) - Math.abs(spot(b)[1] - column))[0];
      };
      const target = {ArrowLeft: () => inLine[index - 1], ArrowRight: () => inLine[index + 1], ArrowUp: () => near(-1), ArrowDown: () => near(1),
        Home: () => points[0], End: () => points[last]}[event.key];
      if (!target && !["Enter", " "].includes(event.key)) return;
      delete point.dataset.byMouse;
      frame(key, true);
      if (target) { event.preventDefault(); go(target()); }
      else if (event.key === "Enter") { event.preventDefault(); openDetail(key); }
    };
  }
}

// A card of an open group: the usual card, below it what it is called in the timeline and what it is based on.
function versionMember(item, marks) {
  const {member} = versionIndex.get(item.entry.id), parent = marks.has(member.parent_id) && member.parent_id;
  const fields = PLACES.map(place => placeField("map", place, item.metadata));
  const own = [!fields.includes("creator") && creatorInfo(item).name,
    !fields.includes("variant_date") && when(item.metadata.variant_date, 3)].filter(Boolean).join(" · ");
  return `<div class="version-member">
    ${card(item)}
    <div class="version-info">${marks.size > 1 || member.designation ? `<strong>${escapeHTML(marks.get(item.entry.id))}</strong>` : ""}
      ${own ? `<span>${escapeHTML(own)}</span>` : ""}
      ${parent ? `<span class="muted" title="${escapeHTML(versionTitle(parent))}">${escapeHTML(t("based_on_value", {name: [...new Set([marks.get(parent), title(versionIndex.get(parent).item)])].join(" · ")}))}</span>` : ""}
    </div></div>`;
}

// A group keeps its picture across folder, sort and search changes. The timeline determines what "newest" means.
function versionPicture(ids, cover, index) {
  let automatic;
  for (let i = ids.length - 1; i >= 0; i--) {
    const entry = index.get(ids[i]).item.entry;
    automatic ||= cardPicture(entry);
    if (!cover && automatic) break;
    const chosen = cover && entry.screenshots.find(shot => shot.id === cover && shot.thumbnail_available !== false);
    if (chosen) return chosen;
  }
  return automatic;
}

function versionTile(group, maps) {
  const expanded = openVersions.has(group.id), all = maps.every(item => selection.has(item.key));
  const ids = versionOrder(group), shot = versionPicture(ids, group.cover_id, versionIndex);
  const preview = shot ? picture(shot, ["480", "960"], "320px", "480", 'alt="" loading="lazy" decoding="async"') : "";
  const count = maps.length === group.members.length ? counted("version_count", maps.length)
    : t("version_matches", {count: maps.length, total: group.members.length});
  const base = cardMap(maps[0].metadata);
  const sameMap = base && group.members.every(member => cardMap(versionIndex.get(member.entry_id).item.metadata) === base);
  const select = shown(2) ? `<label class="card-check-area"><input class="card-check version-check" type="checkbox" aria-label="${escapeHTML(t("version_select", {group: group.name, count}))}" ${all ? "checked" : ""}></label>` : "";
  const marks = expanded && versionMarks(ids), shownItems = new Map(maps.map(item => [item.entry.id, item]));
  const cardIds = !expanded ? [] : state.settings.version_cards === "newest" ? [...ids].reverse() : ids;
  const manage = shown(2) ? `<button type="button" class="button secondary small manage-versions">${escapeHTML(t("version_manage"))}</button>` : "";
  return `<section class="version-set${expanded ? " expanded" : ""}" data-group="${group.id}">
      <div class="card version-tile${all ? " selected" : ""}" data-keys="${maps.map(item => item.key).join(" ")}" draggable="true">${select}
        <button type="button" class="version-toggle" aria-expanded="${expanded}" aria-controls="versions-${group.id}">
          <div class="card-visual">${preview}<span class="version-count">${escapeHTML(count)}</span></div>
          <div class="card-body"><span class="card-kind">${escapeHTML(gameLabel(group.game))}</span>
            ${sameMap ? `<span class="card-map">${escapeHTML(base)}</span>` : ""}
            <h3><span aria-hidden="true">${expanded ? "▾" : "▸"}</span> ${escapeHTML(group.name)}</h3></div>
        </button>${expanded && ids.length > 1 ? versionLine(group, ids, marks, maps) : ""}${manage}
      </div>
      <div class="version-branch" id="versions-${group.id}" ${expanded ? "" : "hidden"}>
        ${cardIds.filter(id => shownItems.has(id)).map(id => versionMember(shownItems.get(id), marks)).join("")}
      </div></section>`;
}

function renderGallery(folderTiles) {
  const matches = new Map(), tiles = [];
  for (const item of visible) {
    const group = view === "library" && versionIndex.get(item.entry.id)?.group;
    if (!group) {
      tiles.push({item});
      continue;
    }
    if (!matches.has(group.id)) {
      matches.set(group.id, []);
      tiles.push({group});
    }
    matches.get(group.id).push(item);
  }
  if (matches.size && $("#sort").value === "name") {
    const name = tile => tile.group?.name ?? title(tile.item);
    tiles.sort((a, b) => name(a).localeCompare(name(b), lang) * (sortDescending ? -1 : 1));
  }
  const grid = $("#grid");
  grid.classList.toggle("with-versions", Boolean(matches.size));
  grid.innerHTML = folderTiles + tiles.map(({item, group}) => item ? card(item) : versionTile(group, matches.get(group.id))).join("");
  for (const tile of $$(".version-set", grid)) {
    const id = tile.dataset.group, maps = matches.get(id);
    const focus = selector => $(`[data-group="${id}"] ${selector}`)?.focus({preventScroll: true});
    $(".version-toggle", tile).onclick = () => {
      if (openVersions.has(id)) openVersions.delete(id);
      else {
        openVersions.add(id);
        lineScroll.delete(id);
        linePoint.delete(id);
      }
      render();
      focus(".version-toggle");
    };
    const check = $(".version-check", tile);
    if (check) {
      check.indeterminate = !check.checked && maps.some(item => selection.has(item.key));
      check.onchange = () => {
        for (const item of maps) check.checked ? selection.add(item.key) : selection.delete(item.key);
        render();
        focus(".version-check");
      };
      $(".manage-versions", tile).onclick = () => {
        const here = new Set(maps.map(item => item.entry.id));
        editVersion(versionOrder(state.version_groups.find(group => group.id === id)).findLast(entry => here.has(entry)));
      };
    }
    bindVersionLine(tile, id, maps);
  }
  placeVersionLines();
}

function versionDetails(entry) {
  const info = versionIndex.get(entry?.id);
  if (!info) return "";
  const text = escapeHTML([info.group.name, info.member.designation].filter(Boolean).join(" · "));
  return `<div class="label-row">${shown(2) ? `<button id="edit-version" class="button secondary small">${text}</button>` : text}</div>`;
}

async function openGroupDialog() {
  if (!await freshVersions($("#group-form"))) return;
  const maps = selectedMaps();
  if (!maps.length) return;
  let made = null;  // the new group of just these maps, when its answer was lost: another name renames it, another choice moves its versions on
  const form = $("#group-form"), target = $("#group-target"), name = $("#group-name"), single = maps.length === 1;
  const offer = () => {
    const groups = matchingGroups(maps), chosen = target.value;
    target.replaceChildren(...groups.map(group => {
      const duplicate = groups.some(other => other !== group && other.name === group.name);
      const label = duplicate ? `${group.name} · ${versionTitle(group.members[0].entry_id)}` : group.name;
      return new Option(label, group.id);
    }));
    target.add(new Option(t(single ? "version_choose" : "version_new"), ""), 0);
    target.value = groups.some(group => group.id === chosen) ? chosen : "";
  };
  target.replaceChildren();
  offer();
  name.value = "";
  formError(form);
  // Where the maps are now. When that is another than the window showed, moving them is to be confirmed anew.
  const whereabouts = () => JSON.stringify(maps.map(item => [versionIndex.get(item.entry.id)?.group.id, versionIndex.get(item.entry.id)?.member.revision]));
  const update = () => {
    const choose = single && !target.value;
    name.required = !single && !target.value;
    name.closest("label").hidden = !name.required;
    const moving = maps.filter(item => {
      const group = versionIndex.get(item.entry.id)?.group;
      return !choose && group && group.id !== target.value && group.id !== made?.id;
    });
    const confirm = $("#group-confirm");
    $("#group-moves").replaceChildren(...moving.map(item => {
      const line = document.createElement("li");
      line.textContent = t("version_previous", {title: versionTitle(item.entry.id), group: versionIndex.get(item.entry.id).group.name});
      return line;
    }));
    $("#group-warning").hidden = !moving.length;
    confirm.checked = false;
    const save = $(".primary", form);
    save.disabled = choose || Boolean(moving.length);
    confirm.onchange = () => { save.disabled = !confirm.checked; };
    const previous = Object.fromEntries(moving.map(item => [item.entry.id, versionIndex.get(item.entry.id).group.id]));
    const revisions = Object.fromEntries(moving.map(item => [item.entry.id, versionIndex.get(item.entry.id).member.revision]));
    form.onsubmit = async event => {
      event.preventDefault();
      if (choose || moving.length && !confirm.checked) return;
      const joining = maps.map(item => [dateNumber(item.metadata.variant_date) ?? 0, item.entry.id]).sort((a, b) => a[0] - b[0]);
      const entry_ids = joining.map(([, id]) => id), group_id = target.value;
      const request = () => {
        if (made && !group_id) return {operation: "update", group_id: made.id, changes: {}, ...(name.value.trim() === made.name ? {} : {name: name.value.trim(), previous_name: made.name})};
        const from = made ? {previous: Object.fromEntries(entry_ids.map(id => [id, made.id])), revisions: Object.fromEntries(made.members.map(member => [member.entry_id, member.revision]))}
          : {previous, revisions};
        return {operation: "assign", entry_ids, ...from, ...(group_id ? {group_id} : {name: name.value})};
      };
      // What was sent before this window opened can be about other maps.
      const adopt = (last, held) => {
        if (last.operation === "assign" && !last.group_id && String([...last.entry_ids].sort()) === String([...entry_ids].sort())) made = held;
        if (last.operation === "update" && last.group_id === made?.id) made = state.version_groups.find(group => group.id === made.id);
      };
      const before = whereabouts();
      if (await saveVersions(form, request, {adopt})) {
        selection.clear();
        render();
      } else if (whereabouts() !== before) {
        offer();
        update();
      }
    };
  };
  target.onchange = update;
  update();
  openWindow($("#group-dialog"));
  (single ? target : name).focus();
}

// What is saved without an answer can be stored all the same, and saving it again would be refused. So what was sent stays
// noted by its form, and the state is asked for first.
const unanswered = new Map();
// Whether the state holds what this request asked for. Only what it sent counts, not what another window changed elsewhere.
// known: the groups there were before; a new one is none of them and has just these members. That one is the answer then.
function versionsHold({sent: request, known}) {
  const {operation, group_id, entry_id, entry_ids, name, changes: sent, order} = request;
  const group = state.version_groups.find(one => one.id === group_id), of = (one, id) => one.members.find(member => member.entry_id === id);
  if (operation === "dissolve") return !group;
  if (operation === "remove") return !group || !of(group, entry_id);
  if (operation === "assign" && group_id) return Boolean(group) && entry_ids.every(id => of(group, id));
  if (operation === "assign") return state.version_groups.find(one => !known.includes(one.id) && one.name === name.trim() &&
    one.members.length === entry_ids.length && entry_ids.every(id => of(one, id)));
  const placed = group && savedOrder(group);
  return Boolean(group) && (name === undefined || group.name === name) &&
    (!request.cover_id || (group.cover_id ?? null) === request.cover_id[1]) &&
    Object.entries(sent).every(([id, fields]) => Object.entries(fields).every(([field, [, after]]) => of(group, id)?.[field] === after)) &&
    (!order || String(order[1] && placed ? placed.filter(id => order[1].includes(id)) : placed) === String(order[1]));
}
// A window given up without knowing what was stored opens with what is stored by then. Whether it still is to open.
async function freshVersions(form) {
  if (!unanswered.has(form)) return true;
  const before = standing();
  try {
    take(await api("state"));
    unanswered.delete(form);
    render();
  } catch { /* It opens with what the page has, and saving asks again. */ }
  return standing() === before;
}
// An unsaved window of versions outlives a reload, like unsaved details: by library and group what is left to save, and what
// was sent last, as long as no answer came.
const versionDrafts = new Map(), versionStorage = "whfm-versions";
try {
  for (const [key, kept] of JSON.parse(sessionStorage.getItem(versionStorage) || "[]")) {
    if (typeof key === "string" && kept?.left?.changes) versionDrafts.set(key, kept);
  }
} catch { /* Storage is optional. */ }
function keepVersions(key, kept) {
  if (kept) {
    const archive = JSON.parse(key)[0], previous = versionDrafts.get(key)?.titles || {};
    const titles = {};
    for (const id of Object.keys(kept.left.changes)) {
      const entry = archive === state.archive && state.entries.find(e => e.id === id);
      titles[id] = entry ? title({entry, metadata:entry.metadata}) : previous[id] || id;
    }
    versionDrafts.set(key, {...kept, titles});
  }
  else if (!versionDrafts.delete(key)) return;
  try {
    if (versionDrafts.size) sessionStorage.setItem(versionStorage, JSON.stringify([...versionDrafts]));
    else sessionStorage.removeItem(versionStorage);
  } catch { /* It stays as long as the page. */ }
}
// Without the versions that are no longer in the group; null when nothing is left.
function stillThere(kept, group) {
  const members = new Set(group?.members.map(member => member.entry_id)), here = ids => ids && ids.filter(id => members.has(id));
  const without = request => {
    if (!request) return request;
    const changes = {}, order = request.order?.map(here);
    for (const [id, fields] of Object.entries(request.changes)) {
      const own = {...fields};
      if (own.parent_id && own.parent_id[1] !== null && !members.has(own.parent_id[1])) delete own.parent_id;
      else if (own.parent_id && !members.has(own.parent_id[0])) own.parent_id = [null, own.parent_id[1]];
      if (members.has(id) && Object.keys(own).length) changes[id] = own;
    }
    const result = {...request, changes, ...(order ? {order} : {})};
    if (result.cover_id?.[1] && !state.entries.some(entry => members.has(entry.id) &&
        entry.screenshots.some(shot => shot.id === result.cover_id[1] && shot.thumbnail_available !== false))) delete result.cover_id;
    return result;
  };
  const left = without(kept.left);
  return members.size && (Object.keys(left.changes).length || left.name !== undefined || left.order || left.cover_id) ? {left, sent: without(kept.sent)} : null;
}
function forgetVersions() {
  for (const [key, kept] of versionDrafts) {
    const [archive, id] = JSON.parse(key);
    if (archive === state.archive) keepVersions(key, stillThere(kept, state.version_groups.find(group => group.id === id)));
  }
  // Nor does it stay in what was sent and never answered.
  const there = new Set(state.entries.map(entry => entry.id));
  for (const [form, {sent}] of unanswered) {
    if (sent.changes) sent.changes = Object.fromEntries(Object.entries(sent.changes).filter(([id]) => there.has(id)));
    if (!form.closest("dialog").open && [...sent.entry_ids || [], ...sent.entry_id ? [sent.entry_id] : []].some(id => !there.has(id))) unanswered.delete(form);
  }
}
// A closed window keeps nothing that was typed in it.
function clearVersionForms() {
  if (!$("#version-dialog").open) {
    $("#version-rows").replaceChildren();
    $("#version-picture").open = false;
    $("#version-picture-options").replaceChildren();
    $("#version-picture-preview").replaceChildren();
    $("#version-picture-caption").textContent = "";
    $("#version-parent").replaceChildren();
    $("#version-name").value = $("#version-designation").value = "";
  }
  if (!$("#group-dialog").open) {
    $("#group-moves").replaceChildren();
    $("#group-name").value = "";
  }
}
// Whether what was sent without an answer is stored: asks for the state, and adopt takes over what the window did not know.
// same: what is to be sent is just that again, then nothing has to be taken over.
async function settleVersions(form, adopt, same = () => false) {
  take(await api("state"));
  render();
  const last = unanswered.get(form);
  unanswered.delete(form);
  const held = last && versionsHold(last);
  if (held && !same(last.sent)) adopt(last.sent, held);
  return Boolean(held);
}
// request: a function, as what is stored by then changes what is left to save: adopt takes that over. Nothing is sent again by
// itself.
async function saveVersions(form, request, {onInvalid, adopt = () => {}} = {}) {
  formError(form);
  const check = async () => {
    let again = false;
    if (!await settleVersions(form, adopt, sent => { again = JSON.stringify(request()) === JSON.stringify(sent); return again; })) return false;
    if (again) return true;
    return Boolean(versionsHold({sent: request(), known: state.version_groups.map(group => group.id)}));  // nothing is left to do
  };
  const send = async () => {
    if (unanswered.has(form) && await check()) return state;
    const sent = request(), known = state.version_groups.map(group => group.id);
    try { return await api("versions", {archive: state.archive, ...sent}); }
    catch (error) {
      if (!error.unanswered) throw error;
      unanswered.set(form, {sent, known});
      if (await check().catch(() => false)) return state;
      throw error;
    }
  };
  const done = await action(() => whileSaving(form, send), null, (message, error) => {
    if (error.code === "version_parent") onInvalid?.(error.values.entry_id);
    formError(form, message);
    $(".form-error", form).scrollIntoView({block: "nearest"});
  });
  if (done) form.closest("dialog").close();
  return done;
}

async function editVersion(id) {
  if (!await freshVersions($("#version-form")) || !versionIndex.has(id)) return;
  // The window keeps to what it opened with, also when another one takes a version out of the group meanwhile.
  const index = new Map(versionIndex), group = structuredClone(index.get(id).group);
  for (const member of group.members) if (index.has(member.entry_id)) index.set(member.entry_id, {...index.get(member.entry_id), group, member});
  let saved = savedOrder(group), fault = false;
  const form = $("#version-form"), rows = $("#version-rows"), parent = $("#version-parent"), designation = $("#version-designation");
  const picker = $("#version-picture"), options = $("#version-picture-options");
  picker.open = false;
  group.cover_id ??= null;
  let cover = group.cover_id;
  $("#version-name").value = group.name;
  formError(form);
  // Keep the entire draft in the dialog. Only fields that differ from the snapshot go back to the library.
  const draft = new Map(group.members.map(member => [member.entry_id, {...member}]));
  let current = id, order = saved, dragged = null, sent = null;
  const parentOf = key => draft.get(key).parent_id, key = JSON.stringify([state.archive, group.id]);
  const looped = key => {
    const seen = new Set();
    for (; key && !seen.has(key); key = parentOf(key)) seen.add(key);
    return Boolean(key);
  };
  // In an order by hand what stands before its origin goes right behind it, in one block with all that is based on it. This
  // always starts from the last order by hand: only the origins count, not the way they were chosen. A loop stays as it is,
  // saving names it.
  const settled = () => {
    let ids = order;
    const at = key => ids.indexOf(key);
    for (let key; (key = ids.findLast(one => at(parentOf(one)) > at(one) && !looped(one)));) {
      const family = new Set([key]);
      for (const one of family) for (const child of ids) if (parentOf(child) === one) family.add(child);
      const block = ids.slice(0, at(parentOf(key))).filter(one => family.has(one));
      ids = ids.filter(one => !block.includes(one));
      ids.splice(at(parentOf(key)) + 1, 0, ...block);
    }
    return ids;
  };
  // What the list shows counts, not order alone.
  const sequence = () => versionOrder(group, order && settled(), parentOf, index), sorted = () => String(order && sequence()) !== String(saved);
  const marksOf = ids => versionMarks(ids, key => draft.get(key).designation);
  // What is left to save.
  const left = () => {
    const changes = {}, name = $("#version-name").value.trim();
    for (const before of group.members) {
      const now = draft.get(before.entry_id), after = {designation: now.designation.trim(), parent_id: now.parent_id};
      const fields = Object.fromEntries(Object.keys(after).filter(field => before[field] !== after[field]).map(field => [field, [before[field], after[field]]]));
      if (Object.keys(fields).length) changes[before.entry_id] = fields;
    }
    const rename = name === group.name ? {} : {name, previous_name: group.name};
    const pictureChange = cover === group.cover_id ? {} : {cover_id: [group.cover_id, cover]};
    return {operation: "update", group_id: group.id, changes, ...rename, ...pictureChange, ...(sorted() ? {order: [saved, order && sequence()]} : {})};
  };
  // The draft: what is left to save, and as long as an answer is missing also what is again as it was before it was sent.
  const drafted = () => {
    const now = left();
    if (!sent) return now;
    if (sent.cover_id && !now.cover_id) now.cover_id = [group.cover_id, group.cover_id];
    const changes = {...now.changes};
    for (const [entry_id, fields] of Object.entries(sent.changes)) {
      const before = group.members.find(member => member.entry_id === entry_id);
      for (const field of Object.keys(before ? fields : {})) if (!changes[entry_id]?.[field]) changes[entry_id] = {...changes[entry_id], [field]: [before[field], before[field]]};
    }
    return {...now, changes, ...(sent.name !== undefined && now.name === undefined ? {name: group.name, previous_name: group.name} : {}), ...(sent.order && !now.order ? {order: [saved, saved]} : {})};
  };
  const edited = () => { const {changes, name, order: places, cover_id} = drafted(); return Boolean(Object.keys(changes).length || name !== undefined || places || cover_id); };
  const remember = () => keepVersions(key, edited() ? stillThere({left: drafted(), sent}, state.version_groups.find(one => one.id === group.id)) : null);
  const discardWarning = () => edited() ? "\n\n" + t("version_discard") : "";
  // This is stored now: what was typed since is a draft compared with it. Where nothing else is another, the window's questions
  // count for the group as it is by now.
  const adopt = ({operation, group_id, entry_id, name, changes: stored, order: places, cover_id}) => {
    if (!["update", "remove"].includes(operation) || group_id !== group.id) return;
    const now = state.version_groups.find(one => one.id === group.id);
    if (operation === "remove") {
      if (!now) return;  // it was the last one
      const others = ids => ids && ids.filter(one => one !== entry_id);
      group.members = group.members.filter(member => member.entry_id !== entry_id);
      const removed = index.get(entry_id)?.item.entry.screenshots || [];
      if (removed.some(shot => shot.id === cover)) cover = null;
      if (removed.some(shot => shot.id === group.cover_id)) group.cover_id = null;
      draft.delete(entry_id);
      for (const one of [...group.members, ...draft.values()]) if (one.parent_id === entry_id) one.parent_id = null;
      [saved, order] = [others(saved), others(order)];
      if (current === entry_id) choose(sequence().at(-1));
      else refresh();
    } else {
      sent = null;
      if (name !== undefined) group.name = name;
      if (cover_id) group.cover_id = cover_id[1];
      if (places) saved = places[1];
      for (const member of group.members) for (const [field, [, after]] of Object.entries(stored[member.entry_id] || {})) member[field] = after;
    }
    const based = (one, on) => String(one.members.filter(member => member.parent_id === on).map(member => member.entry_id).sort());
    let same = now.name === group.name && (now.cover_id ?? null) === group.cover_id && now.members.length === group.members.length && String(savedOrder(now)) === String(saved);
    for (const member of group.members) {
      const there = now.members.find(one => one.entry_id === member.entry_id);
      const pictures = index.get(member.entry_id)?.item.entry.screenshots || [];
      const samePicture = (now.cover_id ?? null) === group.cover_id ||
        !pictures.some(shot => shot.id === now.cover_id || shot.id === group.cover_id);
      if (there && samePicture && now.name === group.name && there.designation === member.designation && there.parent_id === member.parent_id &&
          based(now, member.entry_id) === based(group, member.entry_id)) member.revision = there.revision;
      else same = false;
    }
    if (same) group.revision = now.revision;
  };
  // A draft from before a reload. What another window has changed since is shown as it is; an own save without an answer is none.
  const restore = kept => {
    const own = kept.sent || {changes: {}}, was = (now, [before, after], stored) => now === before || now === after || now === stored;
    for (const [entry_id, fields] of Object.entries(kept.left.changes)) {
      const member = group.members.find(one => one.entry_id === entry_id), one = draft.get(entry_id);
      for (const [field, pair] of Object.entries(member ? fields : {})) {
        if (was(member[field], pair, own.changes[entry_id]?.[field]?.[1]) && (field !== "parent_id" || pair[1] === null || draft.has(pair[1]))) one[field] = pair[1];
      }
    }
    if (kept.left.name !== undefined && was(group.name, [kept.left.previous_name, kept.left.name], own.name)) $("#version-name").value = kept.left.name;
    const picture = kept.left.cover_id;
    if (picture && was(group.cover_id, picture, own.cover_id?.[1]) && (picture[1] === null ||
        group.members.some(m => index.get(m.entry_id)?.item.entry.screenshots.some(shot => shot.id === picture[1] && shot.thumbnail_available !== false)))) cover = picture[1];
    const [before, after] = kept.left.order || [];
    if (kept.left.order && was(String(saved), [String(before), String(after)], own.order && String(own.order[1])) &&
        (!after || after.length === group.members.length && after.every(one => draft.has(one)))) order = after;
  };
  if (versionDrafts.has(key)) restore(versionDrafts.get(key));
  const dialog = $("#version-dialog");
  dialog.oncancel = async event => {
    event.preventDefault();
    const warning = discardWarning();
    if (!warning || await ask(warning.trim(), {ok: t("version_discard_ok"), danger: true})) {
      keepVersions(key, null);
      dialog.close();
    }
  };
  $("#version-name").oninput = remember;
  const thumb = shot => picture(shot, ["480"], "144px", "480", 'alt="" loading="lazy" decoding="async"');
  const auto = t("version_picture_auto"), preview = $("#version-picture-preview");
  const choices = new Map();
  for (const {entry_id} of group.members) {
    const {item} = index.get(entry_id);
    item.entry.screenshots.forEach((shot, position) => {
      if (shot.thumbnail_available !== false) choices.set(shot.id,
        title(item) + " · " + t("version_picture_number", {number: position + 1}));
    });
  }
  const showPicture = ids => {
    const shot = versionPicture(ids, cover, index);
    picker.hidden = !shot;
    if (!shot) return;
    if (preview.dataset.shot !== shot.id || !preview.firstChild) {
      preview.innerHTML = thumb(shot);
      preview.dataset.shot = shot.id;
    }
    $("#version-picture-caption").textContent = choices.get(cover) || auto;
  };
  const listPictures = () => {
    if (!picker.open) return;
    const ids = sequence().reverse();
    const choice = (id, caption, image = "") => `<label>${image}<input type="radio" name="version-picture" value="${escapeHTML(id)}"${id === (cover || "") ? " checked" : ""}><span>${escapeHTML(caption)}</span></label>`;
    const parts = [choice("", auto)];
    for (const key of ids) for (const shot of index.get(key).item.entry.screenshots) {
      const option = choices.get(shot.id);
      if (option) parts.push(choice(shot.id, option, thumb(shot)));
    }
    options.innerHTML = parts.join("");
  };
  picker.ontoggle = listPictures;
  options.onchange = event => {
    cover = event.target.value || null;
    showPicture(sequence());
    remember();
  };
  // The newest version is on top.
  const refresh = () => {
    const ids = sequence(), marks = marksOf(ids), names = new Map(), counts = new Map(), top = rows.scrollTop;
    showPicture(ids);
    listPictures();
    for (const key of ids) {
      const {item} = index.get(key);
      const text = [title(item), creatorInfo(item).name, when(item.metadata.variant_date, 3) || t("version_undated")].filter(Boolean).join(" · ");
      names.set(key, text);
      counts.set(marks.get(key) + text, (counts.get(marks.get(key) + text) || 0) + 1);
    }
    $("#version-sorted").textContent = t(order ? "version_sorted_hand" : "version_sorted_date");
    $("#version-sort-date").hidden = !order;
    const step = (key, way, sign, off) => `<button type="button" class="icon-button" data-step="${way}" aria-label="${escapeHTML(`${t(`move_${way}`)}: ${marks.get(key)}`)}" title="${escapeHTML(t(`move_${way}`))}"${off ? " disabled" : ""}>${sign}</button>`;
    rows.innerHTML = [...ids].reverse().map((key, index) => `<div class="version-row" data-entry="${key}" draggable="true">
      <label><input type="radio" name="version-entry" value="${key}"${key === current ? " checked" : ""}><strong>${escapeHTML(marks.get(key))}</strong><span>${escapeHTML(names.get(key))}</span></label>
      ${step(key, "up", "▲", !index)}${step(key, "down", "▼", index === ids.length - 1)}</div>`).join("");
    rows.scrollTop = top;
    parent.replaceChildren(new Option(t("version_unknown"), ""), ...[...ids].reverse().filter(key => key !== current).map(key =>
      new Option(`${marks.get(key)} · ${names.get(key)}${counts.get(marks.get(key) + names.get(key)) > 1 ? ` · #${ids.indexOf(key) + 1}` : ""}`, key)));
    parent.value = parentOf(current) || "";
    remember();
  };
  const choose = key => {
    current = key;
    designation.value = draft.get(key).designation;
    refresh();
  };
  // Puts one version directly above or below another in the list. An origin never comes above what is based on it.
  const place = (key, target, above) => {
    const before = sequence(), after = before.filter(other => other !== key);
    after.splice(after.indexOf(target) + (above ? 1 : 0), 0, key);
    if (key === target || after.every((other, index) => other === before[index])) return;
    const wrong = after.find(child => [child, parentOf(child)].includes(key) && after.indexOf(parentOf(child)) > after.indexOf(child));
    if (wrong) {
      const marks = marksOf(before);
      fault = true;
      formError(form, t("version_order_origin", {version: marks.get(wrong), origin: marks.get(parentOf(wrong))}));
      $(".form-error", form).scrollIntoView({block: "nearest"});
      return;
    }
    formError(form);
    order = after;
    refresh();
    $(`[data-entry="${key}"]`, rows).scrollIntoView({block: "nearest"});
  };
  rows.onchange = event => {
    choose(event.target.value);
    $("input:checked", rows).focus();
  };
  rows.onclick = event => {
    const button = event.target.closest("[data-step]");
    if (!button) return;
    const key = button.closest(".version-row").dataset.entry, up = button.dataset.step === "up", ids = sequence();
    place(key, ids[ids.indexOf(key) + (up ? 1 : -1)], up);
    const row = $(`[data-entry="${key}"]`, rows), same = $(`[data-step="${button.dataset.step}"]`, row);
    (same.disabled ? $("[data-step]:not(:disabled)", row) : same)?.focus();
  };
  const dropSpot = event => {
    const row = event.target.closest?.(".version-row");
    if (!dragged || !row) return null;
    const box = row.getBoundingClientRect();
    return {row, above: event.clientY < box.top + box.height / 2};
  };
  const clearDrop = () => $$(".drop-above,.drop-below", rows).forEach(row => row.classList.remove("drop-above", "drop-below"));
  rows.ondragstart = event => {
    dragged = event.target.closest?.(".version-row")?.dataset.entry || null;
    if (!dragged) return;
    event.dataTransfer.setData("application/x-whfm-version", dragged);
    event.dataTransfer.effectAllowed = "move";
  };
  rows.ondragover = event => {
    const spot = dropSpot(event);
    clearDrop();
    if (!spot) return;
    event.preventDefault();
    if (spot.row.dataset.entry !== dragged) spot.row.classList.add(spot.above ? "drop-above" : "drop-below");
  };
  rows.ondrop = event => {
    const spot = dropSpot(event), key = dragged;
    clearDrop();
    if (!spot || event.dataTransfer.getData("application/x-whfm-version") !== key) return;  // from another window
    event.preventDefault();
    place(key, spot.row.dataset.entry, spot.above);
  };
  rows.ondragend = () => { dragged = null; clearDrop(); };
  $("#version-sort-date").onclick = () => {
    order = null;
    formError(form);
    refresh();
    $("input:checked", rows).focus();
  };
  rows.scrollTop = 0;
  choose(id);
  designation.oninput = () => { draft.get(current).designation = designation.value; refresh(); };
  parent.onchange = () => {
    draft.get(current).parent_id = parent.value || null;
    if (fault && ![...draft.keys()].some(looped)) {  // what the note is about is put right
      fault = false;
      formError(form);
    }
    refresh();
  };
  form.onsubmit = async event => {
    event.preventDefault();
    fault = false;
    const onInvalid = entry_id => {
      fault = true;
      if (!draft.has(entry_id)) return;
      choose(entry_id);
      parent.focus();
    };
    // Noted before it goes out: a reload can come before the answer. After a refusal nothing of it is on its way.
    const request = () => { sent = left(); remember(); return sent; };
    if (await saveVersions(form, request, {onInvalid, adopt})) keepVersions(key, null);
    else if (!unanswered.has(form)) { sent = null; remember(); }
  };
  // A question names what is stored, so what was sent without an answer is looked up first. When the state cannot be asked for,
  // there is no question: it would name something else than what goes. Whether to ask: what is done already is not asked again, the window closes as after
  // any such answer, unless something typed is still in it.
  const stillToAsk = async there => {
    if (!unanswered.has(form)) return true;
    const fits = questionFits();
    try { await settleVersions(form, adopt); } catch (error) {
      if (fits()) formError(form, error.message);
      return false;
    }
    sent = null;
    formError(form);
    remember();
    const gone = !state.version_groups.some(one => one.id === group.id);
    if (!fits() || !gone && there()) return fits();
    if (gone || !edited()) {
      keepVersions(key, null);
      dialog.close();
    }
    return false;
  };
  $("#remove-version").onclick = async () => {
    const entry_id = current;  // the one the question names, whatever is chosen after it
    if (!await stillToAsk(() => draft.has(entry_id))) return;
    const {revision} = group.members.find(member => member.entry_id === entry_id);  // the answer counts for what the question shows
    if (await ask(t("version_remove_confirm", {name: versionTitle(entry_id, index)}) + discardWarning(), {ok: t("version_remove")}))
      if (await saveVersions(form, () => ({operation: "remove", group_id: group.id, entry_id, revision}), {adopt})) keepVersions(key, null);
  };
  $("#dissolve-versions").onclick = async () => {
    if (!await stillToAsk(() => true)) return;
    const {revision} = group;
    if (await ask(t("version_dissolve_confirm", {group: group.name}) + discardWarning(), {ok: t("version_dissolve"), danger: true}))
      if (await saveVersions(form, () => ({operation: "dissolve", group_id: group.id, revision}), {adopt})) keepVersions(key, null);
  };
  openWindow(dialog);
  const checked = $("input:checked", rows);
  checked.scrollIntoView({block: "nearest"});
  checked.focus();
}
