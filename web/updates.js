let updateState, wantedUpdateChoice, updateRead = 0, updateTimer;
const updateChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("whfm-update-preferences") : null;
const pendingPreferences = new Map();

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
  return snapshot?.status === "waiting" ? 2000 : 30_000;
}

function preferenceChange(packs, phase, id, value) {
  const pending = pendingPreferences.get(packs);
  if (phase !== "start" && pending && pending.id !== id) return;
  if (phase === "saved") pendingPreferences.delete(packs);
  else pendingPreferences.set(packs, {phase, id, since:Date.now()});
  if (packs) {
    galleryRequest++;
    galleryState = {...galleryState, items:[], status:"waiting"};
    if (phase === "saved") galleryState.preference = value;
    showPackSettings();
    if (packView) renderPackView();
  } else {
    updateRead++;
    updateState = {...updateState, release:null, status:"waiting"};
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
  const status = preference === true ? updateState.status : "offline";
  notice.hidden = !release;
  const message = release ? t("updates_available", {version: release.version}) : "";
  const messageNode = $("#update-message");
  if (messageNode.textContent !== message) messageNode.textContent = message;
  const link = $("#update-release");
  if (release) link.href = release.url;
  else link.removeAttribute("href");
  const pending = pendingPreferences.get(false);
  const install = $("#update-install");
  const size = release?.download_size;
  const available = window.whfmDesktop === true && window.whfmCanUpdate === true &&
    !pending && wantedUpdateChoice === undefined && !desktopOffline &&
    Number.isSafeInteger(size) && size > 0 && size <= 256 * 1024 * 1024;
  install.hidden = !available;
  if (available) install.href = "/desktop/update";
  else install.removeAttribute("href");
  $("#update-size").textContent = available ? packageSize(size) : "";
  const statusNode = $("#update-status");
  const statusText = pending ? t(pending.phase === "unknown" ? "update_unconfirmed" : "updates_status_waiting")
    : configured ? message || t(`updates_status_${status}`) : "";
  if (statusNode.textContent !== statusText) statusNode.textContent = statusText;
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
  await readUpdateStatus();
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(updateTimer);
    else if (wantedUpdateChoice === undefined && updateState?.configured !== false) readUpdateStatus();
  });
}
