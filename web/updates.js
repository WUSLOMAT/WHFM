let updateState, wantedUpdateChoice, updateRead = 0, updateTimer;
const updateChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("whfm-update-preferences") : null;
const pendingPreferences = new Map();
const requestingChecks = new Map();

function showUpdateSources() {
  const message = $("#updates-unconfigured");
  const unknown = updateState?.configured == null || galleryState?.configured == null;
  message.hidden = !unknown && (updateState.configured || galleryState.configured);
  message.textContent = t(unknown ? "update_status_unknown" : "gallery_unconfigured");
}

function canRefreshPreference(packs) {
  const pending = pendingPreferences.get(packs);
  return pending?.phase !== "start" || Date.now() - pending.since > 15_000;
}

function nextStatusDelay(packs, snapshot) {
  const pending = pendingPreferences.get(packs);
  if (pending) return Date.now() - pending.since < 15_000 ? 2000 : 30_000;
  if (snapshot?.running) return 1000;
  if (snapshot?.retry_after > 0) return Math.max(100, Math.ceil(snapshot.retry_after * 1000));
  return snapshot?.status === "waiting" ? 2000 : 30_000;
}

function showCheck(packs, snapshot, message) {
  const prefix = packs ? "#pack-update" : "#update";
  const button = $(prefix + "-check-now"), status = $(prefix + "-status");
  const enabled = snapshot?.configured && snapshot.preference === true;
  const pending = pendingPreferences.has(packs);
  const checking = snapshot?.running || requestingChecks.get(packs) === "manual";
  button.hidden = !enabled || pending;
  button.setAttribute("aria-disabled", String(button.hidden || checking || snapshot.retry_after > 0 || desktopOffline));
  if (enabled && !pending) {
    const parts = [checking ? t("update_checking") : message];
    if (!checking && snapshot.failed && snapshot.status !== "unavailable") parts.push(t("updates_status_unavailable"));
    if (Number.isFinite(snapshot.checked_at)) {
      const date = new Date(snapshot.checked_at * 1000);
      const today = date.toDateString() === new Date().toDateString();
      const time = date.toLocaleString(lang, {dateStyle:today ? undefined : "medium", timeStyle:"short"});
      parts.push(t("update_checked_at", {time}));
    }
    message = parts.filter(Boolean).join(" · ");
  }
  if (status.textContent !== message) status.textContent = message;
}

async function requestCheck(packs, trigger) {
  if (pendingPreferences.has(packs) || desktopOffline) return;
  const previous = requestingChecks.get(packs);
  if (previous && !(previous === "open" && trigger === "manual")) return;
  const snapshot = packs ? galleryState : updateState;
  const refresh = packs ? readGalleryStatus : readUpdateStatus;
  if (trigger === "manual" && (snapshot?.preference !== true || !snapshot.configured || snapshot.running || snapshot.retry_after > 0)) return;
  const renderStatus = packs ? showPackSettings : renderUpdates;
  requestingChecks.set(packs, trigger);
  if (trigger === "manual") renderStatus();
  try {
    // The service checks consent and elapsed time under its lock, also for a tab that has missed a change.
    await api("updates/check", {target:packs ? "packs" : "program", trigger});
  } catch (error) {
    if (trigger === "manual") toast(error.message, true);
  } finally {
    if (requestingChecks.get(packs) === trigger) {
      requestingChecks.delete(packs);
      if (!pendingPreferences.has(packs)) await refresh();
      renderStatus();
    }
  }
}

function refreshUpdateTab() {
  requestCheck(false, "open");
  requestCheck(true, "open");
}

function preferenceChange(packs, phase, id, value) {
  const pending = pendingPreferences.get(packs);
  if (phase !== "start" && pending && pending.id !== id) return;
  if (phase === "saved") pendingPreferences.delete(packs);
  else pendingPreferences.set(packs, {phase, id, since:Date.now()});
  if (packs) {
    galleryRequest++;
    galleryState = {...galleryState, items:[], status:"waiting", checked_at:null};
    if (phase === "saved") galleryState.preference = value;
    showPackSettings();
    if (packView) renderPackView();
  } else {
    updateRead++;
    updateState = {...updateState, release:null, status:"waiting", checked_at:null};
    if (phase === "saved") updateState.preference = value;
    renderUpdates();
  }
}

function announcePreference(packs, phase, id, value) {
  preferenceChange(packs, phase, id, value);
  updateChannel?.postMessage({packs, phase, id, value});
}

function renderUpdates() {
  const choice = $("#update-choice"), settings = $("#update-settings"), notice = $("#update-notice");
  const configured = updateState?.configured === true;
  const preference = updateState?.preference;
  choice.hidden = !configured || preference !== null;
  settings.hidden = !configured;
  showUpdateSources();
  const checkbox = settings.querySelector("input");
  checkbox.checked = (wantedUpdateChoice ?? preference) === true;
  checkbox.indeterminate = pendingPreferences.get(false)?.phase === "unknown";
  for (const control of [checkbox, $("#updates-offline"), $("#updates-enable")]) control.disabled = wantedUpdateChoice !== undefined;
  const release = configured && preference === true ? updateState.release : null;
  const program = renderProgram(release);
  notice.hidden = !program && !release;
  const message = release ? t("updates_available", {version: release.version}) : "";
  const messageNode = $("#update-message");
  if (messageNode.textContent !== message) messageNode.textContent = message;
  $("#settings-update-links").hidden = !program && !release;
  for (const link of $$("#update-release, #settings-update-release")) {
    if (release) link.href = release.url;
    else link.removeAttribute("href");
  }
  const pending = pendingPreferences.get(false);
  const size = release?.download_size;
  const available = window.whfmDesktop === true && window.whfmCanUpdate === true &&
    !pending && wantedUpdateChoice === undefined && !desktopOffline &&
    Number.isSafeInteger(size) && size > 0 && size <= 256 * 1024 * 1024;
  for (const install of $$("#update-install, #settings-update-install")) {
    install.hidden = !available;
    if (available) install.href = "/desktop/update";
    else install.removeAttribute("href");
    $("span:last-child", install).textContent = available ? packageSize(size) : "";
  }
  const statusText = pending ? t(pending.phase === "unknown" ? "update_unconfirmed" : "updates_status_waiting")
    : program === "busy" ? "" : configured && preference === true ? message || t(`updates_status_${updateState.status}`) : "";
  showCheck(false, updateState, statusText);
}

async function readUpdateStatus() {
  clearTimeout(updateTimer);
  const read = ++updateRead;
  try {
    const snapshot = await api("updates");
    if (read !== updateRead) return;
    if (canRefreshPreference(false)) {
      pendingPreferences.delete(false);
      updateState = snapshot;
      renderUpdates();
    }
  } catch { /* The library stays usable when update status is unavailable. */ }
  if (read === updateRead && updateState?.configured !== false && !document.hidden) {
    updateTimer = setTimeout(readUpdateStatus, nextStatusDelay(false, updateState));
  }
}

async function saveUpdateChoice(preference) {
  if (wantedUpdateChoice !== undefined) return;
  wantedUpdateChoice = preference;
  const id = crypto.randomUUID();
  announcePreference(false, "start", id, preference);
  clearTimeout(updateTimer);
  updateRead++;  // a reply with the old preference must not replace the new choice
  renderUpdates();
  try {
    take(await api("settings", {check_updates: preference}));
    announcePreference(false, "saved", id, preference);
  } catch (error) {
    announcePreference(false, "unknown", id, preference);
    toast(error.message, true);
  } finally {
    wantedUpdateChoice = undefined;
    renderUpdates();
    await readUpdateStatus();
  }
}

async function startUpdates() {
  if (updateChannel) updateChannel.onmessage = ({data}) => {
    preferenceChange(data.packs, data.phase, data.id, data.value);
    if (data.packs) readGalleryStatus();
    else readUpdateStatus();
  };
  $("#updates-enable").onclick = () => saveUpdateChoice(true);
  $("#updates-offline").onclick = () => saveUpdateChoice(false);
  $("#update-settings input").onchange = event => saveUpdateChoice(event.target.checked);
  $("#update-check-now").onclick = () => requestCheck(false, "manual");
  $("#pack-update-check-now").onclick = () => requestCheck(true, "manual");
  await readUpdateStatus();
  startProgram();
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(updateTimer);
    else if (wantedUpdateChoice === undefined && updateState?.configured !== false) readUpdateStatus();
  });
}
