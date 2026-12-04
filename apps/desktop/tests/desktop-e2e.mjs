// End-to-end check of the real desktop app on this machine (manual run, needs speakers on):
// cold start (database, API, worker), sign-in, global hotkeys sent as real key presses, a speech
// recording played by a *separate* program standing in for a meeting app, live and final transcript,
// float mode, and quit stopping the server it started.
// Run with no Vinxa server running: node apps/desktop/tests/desktop-e2e.mjs
import { execFileSync, spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const DESKTOP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ROOT = path.resolve(DESKTOP, "..", "..");
const BASE = "http://127.0.0.1:8000";
const SAMPLE = path.join(ROOT, ".local", "samples", "jfk-fake-mic.wav");
const require = createRequire(path.join(ROOT, "apps", "dashboard", "package.json"));
const { _electron } = require("@playwright/test");

const results = [];
function check(name, ok, detail = "") {
  results.push(ok);
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? `  (${detail})` : ""}`);
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const hotkey = (keys) =>
  execFileSync("powershell", ["-NoProfile", "-Command", `Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('${keys}')`]);
async function serverAnswers() {
  try {
    await fetch(BASE, { signal: AbortSignal.timeout(2000) });
    return true;
  } catch {
    return false;
  }
}
async function until(test, seconds) {
  for (let i = 0; i < seconds * 2; i += 1) {
    if (await test()) return true;
    await sleep(500);
  }
  return false;
}

if (await serverAnswers()) throw new Error("Stop the running Vinxa server first: this test checks a cold start.");
const token = /^VINXA_ACCESS_TOKEN=(.*)$/m.exec(readFileSync(path.join(ROOT, ".env"), "utf8"))?.[1]?.trim();

const started = Date.now();
const electron = await _electron.launch({ executablePath: path.join(DESKTOP, "node_modules", "electron", "dist", "electron.exe"), args: [DESKTOP] });
const page = await electron.firstWindow({ timeout: 120_000 });
await page.waitForLoadState("load");
check("cold start opens the dashboard", page.url().startsWith(BASE), `${Math.round((Date.now() - started) / 1000)} s`);

if (token) {
  const status = await page.evaluate(async (value) => {
    const reply = await fetch("/api/session", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token: value }) });
    return reply.status;
  }, token);
  check("sign in with the access token", status === 204, `HTTP ${status}`);
  await page.reload();
}

/** The record page's recording indicator text, read even while floating mode hides it ("" = not recording). */
const indicator = async () => ((await page.locator(".indicator").count()) ? await page.locator(".indicator").first().textContent() : "") ?? "";

// Start from the home page: the hotkey must open the record page and start by itself.
hotkey("^%r");
const recording = await until(async () => (await indicator()).includes("Recording"), 30);
check("Ctrl+Alt+R from the home page starts recording", recording, page.url());

const findPill = () => electron.windows().find((w) => !w.isClosed() && w.url().includes("pill.html"));
const pillShown = await until(() => Boolean(findPill()), 5);
await sleep(1000); // after the app's on-top re-assert
const pillState = await electron.evaluate(({ BrowserWindow }) => {
  const pill = BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().includes("pill.html"));
  return pill ? { ...pill.getBounds(), top: pill.isAlwaysOnTop(), visible: pill.isVisible() } : null;
});
check("recording shows the translucent popup, on top", pillShown && pillState?.top && pillState?.visible, JSON.stringify(pillState));

const mainWindow = () =>
  electron.evaluate(({ BrowserWindow }) => {
    const window = BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().startsWith("http"));
    return { ...window.getBounds(), top: window.isAlwaysOnTop() };
  });

const pill = findPill();
if (pill) {
  await pill.locator("#pause").click();
  const pausedFromPill = await until(async () => (await indicator()).includes("Paused"), 5);
  const pillSaysPaused = await until(async () => (await pill.locator("#label").innerText()) === "Paused", 5);
  await pill.locator("#pause").click();
  const resumedFromPill = await until(async () => (await indicator()).includes("Recording"), 5);
  check("popup Pause and Continue work and show the state", pausedFromPill && pillSaysPaused && resumedFromPill);
  const time = await pill.locator("#time").innerText();
  check("popup shows the elapsed time", /^\d+:\d\d$/.test(time) && time !== "0:00", time);

  await pill.locator("#float").click();
  await sleep(1000);
  const viaBar = await mainWindow();
  const barSaysUnfloat = (await pill.locator("#float").innerText()).includes("Unfloat");
  await pill.locator("#float").click();
  await sleep(500);
  const backViaBar = await mainWindow();
  check("bar's Float button floats and unfloats the window", viaBar.top && viaBar.width === 420 && barSaysUnfloat && !backViaBar.top && backViaBar.width !== 420, `${JSON.stringify(viaBar)} -> ${JSON.stringify(backViaBar)}`);

}

hotkey("^%f");
// After the app's re-assert (0.5 s), before Playwright's own effect: under Playwright only, Windows
// minimizes the floated window about 2 s later (without Playwright it stays; checked 2026-12-04).
await sleep(1000);
const floated = await electron.evaluate(({ BrowserWindow }) => {
  const window = BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().startsWith("http"));
  return { ...window.getBounds(), top: window.isAlwaysOnTop() };
});
check("Ctrl+Alt+F floats a small window on top", floated.top && floated.width === 420, JSON.stringify(floated));
const compact = await page.evaluate(() => ({
  marked: document.documentElement.dataset.floating === "true",
  sidebar: getComputedStyle(document.querySelector(".sidebar")).display,
  transcript: getComputedStyle(document.querySelector(".follow")).display,
}));
check("floating window shows only the transcript", compact.marked && compact.sidebar === "none" && compact.transcript !== "none", JSON.stringify(compact));

// A separate program plays the speech, as a meeting app would.
const player = spawn("powershell", ["-NoProfile", "-Command", `(New-Object System.Media.SoundPlayer '${SAMPLE}').PlaySync()`]);
await new Promise((resolve) => player.on("exit", resolve));
await sleep(8000);
const live = (await page.locator(".follow .scroll").innerText()).replace(/\s+/g, " ");
check("live transcript has the speech played by another program", /country/i.test(live), live.slice(0, 160));

const barPill = findPill();
const barText = barPill ? await barPill.locator("#latest").innerText() : "";
check("bar shows the latest transcript lines", /country/i.test(barText), barText);
if (barPill) {
  await barPill.locator("#hide").click();
  const hidden = await until(() => !findPill(), 5);
  await sleep(2000);
  const stillRecording = (await indicator()).includes("Recording");
  check("bar's ✕ hides the bar and recording continues", hidden && stillRecording && !findPill());
}

hotkey("^%p");
const paused = await until(async () => (await indicator()).includes("Paused"), 5);
hotkey("^%p");
const resumed = await until(async () => (await indicator()).includes("Recording"), 5);
check("Ctrl+Alt+P pauses and continues", paused && resumed);

hotkey("^%r");
const stopped = await until(async () => (await indicator()) === "", 15);
const meetingId = new URL(page.url()).searchParams.get("id");
check("Ctrl+Alt+R stops recording", stopped && Boolean(meetingId), `meeting ${meetingId}`);
check("no bar after recording stops", await until(() => !findPill(), 5));

hotkey("^%f");
await sleep(500);
const restored = await electron.evaluate(({ BrowserWindow }) => {
  const window = BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().startsWith("http"));
  return { ...window.getBounds(), top: window.isAlwaysOnTop() };
});
check("Ctrl+Alt+F again restores the window", !restored.top && restored.width !== 420, JSON.stringify(restored));
check("normal window shows the full page again", await page.evaluate(() => document.documentElement.dataset.floating === undefined));

let final = null;
await until(async () => {
  final = await page.evaluate(async (id) => {
    const meeting = await (await fetch(`/api/meetings/${id}`)).json();
    if (meeting.status !== "completed") return null;
    const transcript = await (await fetch(`/api/meetings/${id}/transcript`)).json();
    return { source: meeting.source, text: transcript.segments.map((s) => s.asr_text).join(" ") };
  }, meetingId);
  return final !== null;
}, 180);
const tracks = await page.evaluate(async (id) => {
  const meeting = await (await fetch(`/api/meetings/${id}`)).json();
  const level = async (track) => {
    const bytes = await (await fetch(`/api/meetings/${id}/audio?track=${track}`)).arrayBuffer();
    const samples = new Int16Array(bytes, 44);
    let sum = 0;
    for (const s of samples) sum += s * s;
    return Math.round(20 * Math.log10(Math.sqrt(sum / Math.max(1, samples.length)) / 32768 + 1e-9));
  };
  return { has_tracks: meeting.has_tracks, mic: await level("mic"), computer: await level("computer") };
}, meetingId);
check("recording keeps the microphone and computer audio as separate tracks", tracks.has_tracks && tracks.computer > -60, JSON.stringify(tracks));
check("final transcript has the speech", /ask not what your country/i.test(final?.text ?? ""), final?.text?.slice(0, 160) ?? "not completed in 3 min");

const keep = process.env.VINXA_E2E_KEEP === "1"; // keep the recording to inspect it
if (meetingId && !keep) await page.evaluate((id) => fetch(`/api/meetings/${id}`, { method: "DELETE" }), meetingId); // leave no test meeting behind

// A second, short recording: the bar is back (✕ lasted only one recording) and its own Stop ends it.
hotkey("^%r");
const second = await until(async () => (await indicator()).includes("Recording"), 30);
const barBack = await until(() => Boolean(findPill()), 5);
check("bar is back for the next recording", second && barBack);
const secondPill = findPill();
if (secondPill) await secondPill.locator("#stop").click();
const stoppedByBar = await until(async () => (await indicator()) === "", 15);
check("bar's Stop button stops the recording", stoppedByBar && (await until(() => !findPill(), 5)));
const secondId = new URL(page.url()).searchParams.get("id");
if (secondId && secondId !== meetingId) {
  await sleep(3000);
  await page.evaluate((id) => fetch(`/api/meetings/${id}`, { method: "DELETE" }), secondId);
}

const closed = new Promise((resolve) => electron.process().on("exit", resolve));
await electron.evaluate(({ app }) => app.quit());
await closed;
const down = await until(async () => !(await serverAnswers()), 20);
check("quitting stops the server the app started", down);

const passed = results.filter(Boolean).length;
console.log(`\n${passed}/${results.length} passed`);
process.exit(passed === results.length ? 0 : 1);
