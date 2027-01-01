// The update that WHFM installs itself after start.command on macOS. The Windows app has its own window for this.
// The page asks for it and shows how far it is. macOS asks for the confirmation, see whfm/program_update.py.
let programState = {phase: "off"}, programRead = 0, programTimer, programRestart = null, programAsking = false;
const programChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("whfm-program") : null;
const programAnswers = new Map();

function programActive() { return ["confirm", "download", "install", "restart"].includes(programState.phase); }

function renderProgram(release) {
  const {phase, version} = programState;
  const done = phase === "ready" && (!release || release.version === version), active = programActive() || programRestart !== null;
  const size = release?.download_size, failed = phase === "failed" && !active && (!release || release.version === version);
  const offered = release && !active && !done && !["off", "unavailable"].includes(phase) && !desktopOffline &&
    !pendingPreferences.has(false) && wantedUpdateChoice === undefined &&
    Number.isSafeInteger(size) && size > 0 && size <= 256 * 1024 * 1024;
  const working = active && phase !== "restart" && programRestart === null;
  const text = programRestart !== null ? programRestart
    : phase === "download" ? t("program_phase_download", {percent: Math.floor(100 * programState.count / programState.total)})
    : active || done ? t("program_phase_" + phase, {version})
    : failed ? errorText(programState.error, programState.values) : "";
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

async function readProgram() {
  clearTimeout(programTimer);
  const read = ++programRead;
  try {
    const snapshot = await api("program");
    if (read !== programRead || programRestart !== null) return;
    programState = snapshot;
    renderUpdates();
  } catch { /* The next request shows whether the service is there again. */ }
  if (read === programRead && programState.phase !== "off" && !document.hidden) programTimer = setTimeout(readProgram, programActive() ? 500 : 30_000);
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
  programAnswers.set(id, answers);
  programChannel.postMessage({ask: id});
  await new Promise(done => setTimeout(done, 700));
  programAnswers.delete(id);
  return answers.every(answer => answer === "ready");
}

async function restartProgram() {
  if (programAsking) return;
  programAsking = true;
  renderUpdates();
  try {
    if (!await programReady()) { toast(t("program_restart_open"), true); return; }
    const answer = await api("program/restart", {});
    programChannel?.postMessage({restart: answer});
    await waitForProgram(answer);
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
      const answer = await (await fetch("/api/program", {cache: "no-store"})).json();
      if (answer.phase !== "restart") return location.reload();
    } catch { /* not there yet */ }
  }
}

async function startProgram() {
  if (window.whfmDesktop) return;
  await readProgram();
  if (programState.phase === "off") return;
  const actions = {install: () => programAction("start", {language: lang}), cancel: () => programAction("cancel"), restart: restartProgram};
  for (const [name, action] of Object.entries(actions)) for (const button of $$(`[data-program=${name}]`)) button.onclick = action;
  if (programChannel) programChannel.onmessage = ({data}) => {
    if (data.ask) programChannel.postMessage({answer: data.ask, state: desktopCloseState()});
    else if (data.answer) programAnswers.get(data.answer)?.push(data.state);
    else if (data.restart && desktopCloseState() === "ready") waitForProgram(data.restart);
  };
  document.addEventListener("visibilitychange", () => { if (!document.hidden && programRestart === null) readProgram(); });
}
