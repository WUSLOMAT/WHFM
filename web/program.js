// The update that WHFM installs itself after start.command on macOS. The Windows app has its own window for this.
// The page asks for it and shows how far it is. macOS asks for the confirmation, see whfm/program_update.py.
let programState = {phase: "unknown"}, programRead = 0, programTimer, programRestart = null, programAsking = false;
const programChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("whfm-program") : null;
const programAnswers = new Map();
// Each open tab holds a lock of its own, so that one that restarts WHFM knows how many answers to wait for.
if (navigator.locks) navigator.locks.request("whfm-tab-" + crypto.randomUUID(), () => new Promise(() => {}));
// From the start, whatever the first request says: a tab with open texts must be able to say so.
if (programChannel) programChannel.onmessage = ({data}) => {
  const own = typeof desktopCloseState === "function" ? desktopCloseState() : "ready";
  if (data.ask) programChannel.postMessage({answer: data.ask, state: own});
  else if (data.answer) programAnswers.get(data.answer)?.push(data.state);
  else if (data.restart && own === "ready") waitForProgram(data.restart);
};

function programActive() { return ["confirm", "download", "install", "restart"].includes(programState.phase); }

function renderProgram(release) {
  const {phase, version} = programState;
  const done = phase === "ready" && (!release || release.version === version), active = programActive() || programRestart !== null;
  const size = release?.download_size, failed = phase === "failed" && !active && (!release || release.version === version);
  const offered = release && !active && !done && !["unknown", "off", "unavailable"].includes(phase) && !desktopOffline &&
    !pendingPreferences.has(false) && wantedUpdateChoice === undefined &&
    Number.isSafeInteger(size) && size > 0 && size <= 256 * 1024 * 1024;
  const working = active && phase !== "restart" && programRestart === null;
  const text = programRestart !== null ? programRestart
    : phase === "download" ? t("program_phase_download", {percent: Math.floor(100 * programState.count / programState.total)})
    : active || done ? t("program_phase_" + phase, {version})
    : failed ? errorText(programState.error, programState.values)
    : release && phase === "unavailable" ? t("program_phase_unavailable") : "";
  const shown = {install: offered, size: offered, status: !!text, progress: phase === "download", cancel: working, restart: done && !active};
  for (const box of $$(".program-update")) {
    for (const part of $$("[data-program]", box)) {
      const name = part.dataset.program;
      part.hidden = !shown[name];
      if (name === "size") part.textContent = offered ? packageSize(size) : "";
      else if (name === "status" && part.textContent !== text) part.textContent = text;
      else if (name === "progress" && shown.progress) { part.max = programState.total; part.value = programState.count; }
      else if (name === "restart") part.disabled = programAsking || desktopOffline;
    }
    box.hidden = !Object.values(shown).some(Boolean);
  }
  $("#update-message").hidden = active || done || !release;
  for (const link of $$("#update-release, #settings-update-release")) link.hidden = active || done || !release;
  return active || done ? "busy" : failed ? "failed" : "";
}

async function askProgram() {
  const response = await fetch("/api/program", {cache: "no-store", signal: AbortSignal.timeout(5000)});
  if (!response.ok) throw new Error(response.status);
  return response.json();
}

async function readProgram() {
  clearTimeout(programTimer);
  const read = ++programRead;
  try {
    const snapshot = await askProgram();
    if (read !== programRead || programRestart !== null) return;
    programState = snapshot;
    renderUpdates();
  } catch { /* The next request shows whether the service is there again. */ }
  if (read === programRead && programState.phase !== "off" && !document.hidden)
    programTimer = setTimeout(readProgram, programActive() ? 500 : programState.phase === "unknown" ? 2000 : 30_000);
}

async function programAction(action, values = {}) {
  programRead++;  // a reply on its way shows the time before this click
  try {
    programState = await api("program/" + action, values);
  } catch (error) { toast(error.message, true); }
  renderUpdates();
  await readProgram();
}

// As when the Windows window closes: what is being saved may finish, and open texts stay.
async function programReady() {
  for (let waits = 0; desktopCloseState() === "pending"; waits++) {
    if (waits === 4) toast(t("program_restart_open"));
    await new Promise(done => setTimeout(done, 250));
  }
  const own = desktopCloseState();
  if (own === "failure") { toast(desktopSaveWarning(), true); return false; }
  if (own !== "ready") return false;
  if (!programChannel) return true;
  const id = crypto.randomUUID(), answers = [];
  const tabs = navigator.locks ? (await navigator.locks.query()).held.filter(lock => lock.name.startsWith("whfm-tab-")).length - 1 : Infinity;
  programAnswers.set(id, answers);
  programChannel.postMessage({ask: id});
  // A tab the browser has put to sleep does not answer. It keeps its texts, so it does not hold up the restart.
  for (const until = Date.now() + (tabs === Infinity ? 700 : 3000); answers.length < tabs && Date.now() < until;)
    await new Promise(done => setTimeout(done, 50));
  programAnswers.delete(id);
  return answers.every(answer => answer === "ready") && desktopCloseState() === "ready";  // also what was typed meanwhile
}

async function restartProgram() {
  if (programAsking) return;
  programAsking = true;
  renderUpdates();
  try {
    if (!await programReady()) { toast(t("program_restart_open"), true); return; }
    const next = {version: programState.version, previous: programState.previous};
    try {
      await api("program/restart", {}, false, AbortSignal.timeout(15_000));
    } catch (error) {
      // An answer can get lost after WHFM accepted. Only a service that still says "ready" has not.
      if (!error.unanswered || (await askProgram().catch(() => null))?.phase === "ready") throw error;
    }
    programChannel?.postMessage({restart: next});
    await waitForProgram(next);
  } catch (error) {
    toast(error.message, true);
    await readProgram();
  } finally {
    programAsking = false;
    renderUpdates();
  }
}

async function waitForProgram({version, previous}) {
  programRead++;
  clearTimeout(programTimer);
  programRestart = t("program_phase_restart", {version});
  desktopDisconnected();
  renderUpdates();
  for (const until = Date.now() + 90_000; ;) {
    const late = Date.now() >= until;
    if (late) {
      programRestart = t("program_restart_missing", {version, path: previous});
      renderUpdates();
    }
    await new Promise(done => setTimeout(done, late ? 3000 : 500));
    try {
      // Until it ends, the old service says "restart". Then the new version answers, or the old one again with the reason.
      if ((await askProgram()).phase !== "restart") return location.reload();
    } catch { /* not there yet */ }
  }
}

async function startProgram() {
  if (window.whfmDesktop) return;
  const actions = {install: () => programAction("start", {language: lang}), cancel: () => programAction("cancel"), restart: restartProgram};
  for (const [name, action] of Object.entries(actions)) for (const button of $$(`[data-program=${name}]`)) button.onclick = action;
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && programRestart === null && programState.phase !== "off") readProgram();
  });
  await readProgram();
}
