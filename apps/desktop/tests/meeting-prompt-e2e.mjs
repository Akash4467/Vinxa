// End-to-end check of "offer to record when a meeting starts" on this machine (manual run):
// Edge opens the real microphone, standing in for Google Meet in a browser: once before Vinxa starts
// (a meeting already running), then twice more. Needs Microsoft Edge.
// Run from the repository root: node apps/desktop/tests/meeting-prompt-e2e.mjs
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const DESKTOP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ROOT = path.resolve(DESKTOP, "..", "..");
const require = createRequire(path.join(ROOT, "apps", "dashboard", "package.json"));
const { _electron, chromium } = require("@playwright/test");

const results = [];
function check(name, ok, detail = "") {
  results.push(ok);
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? `  (${detail})` : ""}`);
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const hotkey = (keys) =>
  execFileSync("powershell", ["-NoProfile", "-Command", `Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('${keys}')`]);
async function until(test, seconds) {
  for (let i = 0; i < seconds * 2; i += 1) {
    if (await test()) return true;
    await sleep(500);
  }
  return false;
}

/** A meeting in Edge: the page holds the real microphone until `end()`. */
async function meetingInEdge() {
  const edge = await chromium.launch({ channel: "msedge", args: ["--use-fake-ui-for-media-stream"] });
  const page = await edge.newPage();
  await page.goto(pathToFileURL(path.join(DESKTOP, "tests", "loopback-check.html")).href); // a file page may use the microphone
  await page.evaluate(async () => {
    window.call = await navigator.mediaDevices.getUserMedia({ audio: true });
  });
  return { end: () => edge.close() };
}

// 0. A meeting is already running when Vinxa starts: it is offered at once.
let call = await meetingInEdge();
const electron = await _electron.launch({ executablePath: path.join(DESKTOP, "node_modules", "electron", "dist", "electron.exe"), args: [DESKTOP] });
const main = await electron.firstWindow({ timeout: 120_000 });
await main.waitForLoadState("load");
const findPrompt = () => electron.windows().find((w) => !w.isClosed() && w.url().includes("prompt.html"));
const atStart = await until(() => Boolean(findPrompt()), 20);
check("popup appears for a meeting already running when Vinxa starts", atStart);
if (atStart) await findPrompt().locator("#dismiss").click();
await call.end();
await sleep(8000);

// 1. A call starts: the popup names the app and Record starts recording.
call = await meetingInEdge();
const appeared = await until(() => Boolean(findPrompt()), 20);
let prompt = findPrompt();
const text = appeared ? await prompt.locator("#message").innerText() : "";
check("popup appears when a meeting app opens the microphone", appeared && text.includes("Edge"), text);

const focused = await electron.evaluate(({ BrowserWindow }) => BrowserWindow.getFocusedWindow()?.webContents.getURL() ?? "none");
check("popup does not take focus from the meeting", !focused.includes("prompt.html"), `focused: ${focused}`);

if (prompt) await prompt.locator("#record").click();
const recording = await until(() => main.locator(".indicator", { hasText: "Recording" }).isVisible(), 30);
check("Record starts a recording", recording, recording ? main.url() : (await main.locator(".recorder").innerText()).replace(/\s+/g, " "));
check("popup closes after Record", await until(() => !findPrompt(), 5));

await sleep(12_000);
check("no new popup while recording", !findPrompt());

if (recording) hotkey("^%r"); // the same key would start a recording otherwise
await until(async () => !(await main.locator(".indicator").isVisible()), 15);
const recorded = new URL(main.url()).searchParams.get("id");
if (recorded) {
  await sleep(3000);
  await main.evaluate((id) => fetch(`/api/meetings/${id}`, { method: "DELETE" }), recorded); // leave no test meeting behind
}
await call.end();
await sleep(8000);

// 2. The next call: Not now closes it without recording, and it is not asked again in that call.
call = await meetingInEdge();
const again = await until(() => Boolean(findPrompt()), 20);
check("popup appears again for the next call", again);
prompt = findPrompt();
if (prompt) await prompt.locator("#dismiss").click();
check("Not now closes the popup", await until(() => !findPrompt(), 5));
await sleep(12_000);
check("not asked again during the same call", !findPrompt());
check("Not now does not record", !(await main.locator(".indicator").isVisible()));
await call.end();

await electron.evaluate(({ app }) => app.quit());
const passed = results.filter(Boolean).length;
console.log(`\n${passed}/${results.length} passed`);
process.exit(passed === results.length ? 0 : 1);
