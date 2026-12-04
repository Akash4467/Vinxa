// Vinxa Desktop: a tray app around the local Vinxa server. It starts the API and worker if they are
// not running, shows the dashboard, lets the record page capture computer audio (Windows loopback)
// next to the microphone, and adds global hotkeys and an always-on-top floating mode.
const fs = require("node:fs");
const path = require("node:path");
const { spawn, execFile, spawnSync } = require("node:child_process");
const { app, BrowserWindow, Menu, Tray, desktopCapturer, globalShortcut, ipcMain, nativeImage, screen, session } = require("electron");
const { MeetingWatcher, includesExecutable, meetingApps, watchMicrophones } = require("./meetings");

const ROOT = path.resolve(__dirname, "..", "..");
const BASE = process.env.VINXA_URL || "http://127.0.0.1:8000";
const ORIGIN = new URL(BASE).origin;
const HOTKEYS = { toggle: "Control+Alt+R", pause: "Control+Alt+P", float: "Control+Alt+F" };

const started = []; // server processes this app started, stopped again on quit
let window = null;
let tray = null;
let quitting = false;
let floating = null; // window bounds before floating, while floating
let offerToRecord = true;
let recording = false; // this app is using the microphone, per Windows
let prompt = null;
const PROMPT_SECONDS = 30;

async function serverAnswers() {
  try {
    await fetch(BASE, { signal: AbortSignal.timeout(2000) });
    return true;
  } catch {
    return false;
  }
}

function startPython(module) {
  fs.mkdirSync(path.join(ROOT, ".local", "logs"), { recursive: true });
  const log = fs.openSync(path.join(ROOT, ".local", "logs", `desktop-${module.split(".").pop()}.log`), "a");
  const child = spawn("uv", ["run", "python", "-m", module], { cwd: ROOT, stdio: ["ignore", log, log], windowsHide: true });
  child.on("error", (error) => console.error(`could not start ${module}:`, error.message));
  started.push(child);
}

async function ensureServer() {
  if (await serverAnswers()) return true;
  // Starts the project's own PostgreSQL; fails harmlessly when it is already running.
  await new Promise((resolve) => execFile("uv", ["run", "python", "scripts/db.py", "start"], { cwd: ROOT, windowsHide: true }, resolve));
  startPython("apps.api");
  startPython("apps.worker");
  for (let waited = 0; waited < 90; waited += 1) {
    if (await serverAnswers()) return true;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  return false;
}

function stopServer() {
  // uv starts python as a child, so the whole tree is ended; synchronously, or the app exits first.
  for (const child of started) if (child.pid) spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { windowsHide: true });
}

function trayIcon() {
  const size = 32;
  const pixels = Buffer.alloc(size * size * 4); // BGRA
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const inside = Math.hypot(x - 15.5, y - 15.5) <= 14;
      pixels.set(inside ? [0xa0, 0x78, 0x14, 0xff] : [0, 0, 0, 0], (y * size + x) * 4);
    }
  }
  return nativeImage.createFromBitmap(pixels, { width: size, height: size });
}

function onRecordPage() {
  return new URL(window.webContents.getURL()).pathname.startsWith("/record");
}

function command(name) {
  if (!window) return;
  if (!window.isVisible()) window.showInactive(); // keep focus in the meeting app
  if (onRecordPage()) window.webContents.send("command", name);
  else if (name === "toggle") window.loadURL(`${BASE}/record/?start=1`);
}

function toggleFloating() {
  if (floating) {
    window.setAlwaysOnTop(false);
    window.setBounds(floating);
    floating = null;
  } else {
    floating = window.getBounds();
    const area = screen.getDisplayMatching(floating).workArea;
    const width = 420;
    const height = 600;
    window.setBounds({ x: area.x + area.width - width - 16, y: area.y + area.height - height - 16, width, height });
    if (!window.isVisible()) window.showInactive();
    keepOnTop(window, () => Boolean(floating));
  }
  updateTrayMenu();
  window.webContents.send("floating", Boolean(floating));
  if (pillStatus) showPill(pillStatus);
}

/**
 * While recording, Windows drops the topmost flag right after it is set (cause not found, measured
 * 2026-12-04) while Electron still reports it; switching it off and on again a moment later sticks.
 */
function keepOnTop(target, stillWanted) {
  target.setAlwaysOnTop(true, "floating");
  setTimeout(() => {
    if (target.isDestroyed() || !stillWanted()) return;
    target.setAlwaysOnTop(false);
    target.setAlwaysOnTop(true, "floating");
  }, 500);
}

let pill = null; // the translucent bar shown while recording
let pillStatus = null;
let pillHidden = false; // closed with its ✕ until this recording ends

function showPill(status) {
  pillStatus = status;
  if (!status.recording) {
    pillHidden = false;
    pill?.destroy();
    return;
  }
  if (pillHidden) return;
  const shownStatus = () => JSON.stringify({ ...pillStatus, floating: Boolean(floating) });
  if (pill) {
    pill.webContents.executeJavaScript(`update(${shownStatus()})`).catch(() => {});
    return;
  }
  const width = 470;
  const height = 96;
  const area = screen.getPrimaryDisplay().workArea;
  const shown = new BrowserWindow({
    x: Math.round(area.x + (area.width - width) / 2),
    y: area.y + 12,
    width,
    height,
    frame: false,
    transparent: true,
    resizable: false,
    skipTaskbar: true,
    show: false,
    title: "Vinxa recording",
    webPreferences: { sandbox: true },
  });
  pill = shown;
  shown.webContents.on("did-navigate-in-page", (_event, url) => {
    const action = new URL(url).hash.slice(1).split("-")[0];
    if (action === "stop") command("toggle");
    if (action === "pause") command("pause");
    if (action === "open") window?.show();
    if (action === "float") toggleFloating();
    if (action === "hide") {
      pillHidden = true;
      shown.destroy();
    }
  });
  shown.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  shown.on("closed", () => {
    if (pill === shown) pill = null;
  });
  shown.loadFile(path.join(__dirname, "pill.html")).then(() => {
    if (shown.isDestroyed()) return;
    shown.webContents.executeJavaScript(`update(${shownStatus()})`).catch(() => {});
    shown.showInactive();
    keepOnTop(shown, () => pill === shown);
  });
}

/** A small corner popup that does not take focus from the meeting app. */
function offerRecording(meetingApp) {
  if (!offerToRecord || recording || !window) return;
  prompt?.destroy();
  const width = 380;
  const height = 150;
  const area = screen.getPrimaryDisplay().workArea;
  prompt = new BrowserWindow({
    x: area.x + area.width - width - 16,
    y: area.y + area.height - height - 16,
    width,
    height,
    frame: false,
    resizable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    show: false,
    title: "Record this meeting?",
    webPreferences: { sandbox: true },
  });
  const shown = prompt;
  shown.webContents.on("did-navigate-in-page", (_event, url) => {
    const choice = new URL(url).hash;
    if (choice === "#record" && !recording) command("toggle");
    if (choice === "#record" || choice === "#dismiss") shown.destroy();
  });
  shown.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  shown.on("closed", () => {
    if (prompt === shown) prompt = null;
  });
  shown.loadFile(path.join(__dirname, "prompt.html"), { query: { app: meetingApp } }).then(() => shown.isDestroyed() || shown.showInactive());
  setTimeout(() => shown.isDestroyed() || shown.destroy(), PROMPT_SECONDS * 1000);
}

function watchMeetings() {
  const watcher = new MeetingWatcher(offerRecording);
  const helper = watchMicrophones((processes) => {
    recording = includesExecutable(processes, process.execPath);
    if (recording) prompt?.destroy();
    watcher.update(meetingApps(processes)); // apps already in a call when recording ends are not asked about again
  });
  app.on("will-quit", () => helper.kill());
}

function updateTrayMenu() {
  tray.setContextMenu(
    Menu.buildFromTemplate([
      { label: "Open Vinxa", click: () => window.show() },
      { type: "separator" },
      { label: "Start or stop recording", accelerator: HOTKEYS.toggle, click: () => command("toggle") },
      { label: "Pause or continue", accelerator: HOTKEYS.pause, click: () => command("pause") },
      { label: "Float on top", type: "checkbox", checked: Boolean(floating), accelerator: HOTKEYS.float, click: toggleFloating },
      {
        label: "Offer to record when a meeting starts",
        type: "checkbox",
        checked: offerToRecord,
        click: (item) => {
          offerToRecord = item.checked;
          if (!offerToRecord) prompt?.destroy();
        },
      },
      { type: "separator" },
      { label: "Quit", click: () => app.quit() },
    ]),
  );
}

function createWindow() {
  window = new BrowserWindow({
    width: 1200,
    height: 820,
    title: "Vinxa",
    icon: trayIcon(),
    webPreferences: { preload: path.join(__dirname, "preload.js"), backgroundThrottling: false },
  });
  window.removeMenu();
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  // A full page load or a crash ends the page's recording without its own clean-up running.
  window.webContents.on("did-navigate", () => showPill({ recording: false }));
  window.webContents.on("did-finish-load", () => window.webContents.send("floating", Boolean(floating)));
  window.webContents.on("render-process-gone", () => showPill({ recording: false }));
  window.webContents.on("will-navigate", (event, url) => {
    if (new URL(url).origin !== ORIGIN) event.preventDefault();
  });
  window.on("close", (event) => {
    if (quitting) return;
    event.preventDefault(); // closing keeps the app (and any recording) running in the tray
    if (floating) toggleFloating(); // the next open is the normal window, not the small floating one
    window.hide();
  });
  return window.loadURL(BASE);
}

function allowComputerAudio() {
  session.defaultSession.setDisplayMediaRequestHandler(async (request, callback) => {
    if (new URL(request.securityOrigin).origin !== ORIGIN) return callback({});
    const [display] = await desktopCapturer.getSources({ types: ["screen"] });
    callback({ video: display, audio: "loopback" }); // the page drops the video track at once
  });
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => window?.show());
  app.on("before-quit", () => {
    quitting = true;
  });
  app.on("will-quit", () => {
    globalShortcut.unregisterAll();
    stopServer();
  });
  app.on("window-all-closed", () => {}); // stays in the tray

  app.whenReady().then(async () => {
    tray = new Tray(trayIcon());
    tray.setToolTip("Vinxa: starting the local server");
    updateTrayMenu();
    tray.on("click", () => window?.show());

    if (!(await ensureServer())) {
      tray.setToolTip("Vinxa: the server did not start, see .local/logs");
      console.error(`The Vinxa server did not answer at ${BASE}; see .local/logs/desktop-api.log.`);
      return;
    }
    allowComputerAudio();
    // The page is local; an old cached copy could mix old and new recording code. Cookies stay.
    await session.defaultSession.clearCache();
    ipcMain.on("recording-status", (event, status) => {
      if (event.sender === window?.webContents) showPill(status);
    });
    await createWindow();
    tray.setToolTip("Vinxa");
    for (const [name, accelerator] of Object.entries(HOTKEYS)) {
      const ok = globalShortcut.register(accelerator, name === "float" ? toggleFloating : () => command(name));
      if (!ok) console.error(`Hotkey ${accelerator} is taken by another app.`);
    }
    watchMeetings();
  });
}
