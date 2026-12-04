const assert = require("node:assert/strict");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { describe, it } = require("node:test");

const { MeetingWatcher, includesExecutable, meetingApps } = require("../meetings");

const ZOOM = { pid: 1, name: "Zoom.exe", path: "C:\\Users\\me\\AppData\\Roaming\\Zoom\\bin\\Zoom.exe" };
const EDGE = { pid: 2, name: "msedge.exe", path: "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe" };
const OBS = { pid: 3, name: "obs64.exe", path: "C:\\Program Files\\obs-studio\\bin\\64bit\\obs64.exe" };
const VINXA = { pid: 4, name: "electron.exe", path: "D:\\Vinxa\\electron.exe" };

describe("processes recording from a microphone", () => {
  it("names the meeting apps among them, case-insensitively", () => {
    assert.deepEqual([...meetingApps([ZOOM, EDGE, OBS])].sort(), ["Edge", "Zoom"]);
  });

  it("ignores apps that are not meeting apps, and nothing recording", () => {
    assert.equal(meetingApps([OBS, VINXA]).size, 0);
    assert.equal(meetingApps([]).size, 0);
  });

  it("counts two windows of one app once", () => {
    assert.deepEqual([...meetingApps([EDGE, { ...EDGE, pid: 9 }])], ["Edge"]);
  });

  it("knows when this app itself is recording", () => {
    assert.equal(includesExecutable([ZOOM, VINXA], "d:\\vinxa\\ELECTRON.exe"), true);
    assert.equal(includesExecutable([ZOOM, { ...VINXA, path: null }], "D:\\Vinxa\\electron.exe"), false);
  });
});

describe("meeting watcher", () => {
  it("asks once when an app starts, not again during the same call", () => {
    const asked = [];
    const watcher = new MeetingWatcher((app) => asked.push(app));
    watcher.update(new Set(["Zoom"]));
    watcher.update(new Set(["Zoom"]));
    watcher.update(new Set(["Zoom", "Chrome"]));
    assert.deepEqual(asked, ["Zoom", "Chrome"]);
  });

  it("asks again for the next call", () => {
    const asked = [];
    const watcher = new MeetingWatcher((app) => asked.push(app));
    watcher.update(new Set(["Zoom"]));
    watcher.update(new Set());
    watcher.update(new Set(["Zoom"]));
    assert.deepEqual(asked, ["Zoom", "Zoom"]);
  });
});

describe("mic-sessions.ps1 (Windows)", { skip: process.platform !== "win32" }, () => {
  it("prints a JSON list and stops when its parent exits", { timeout: 60_000 }, async () => {
    const parent = spawn(process.execPath, ["-e", "setTimeout(() => {}, 30000)"]);
    const helper = spawn("powershell", [
      "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path.join(__dirname, "..", "mic-sessions.ps1"),
      "-ParentId", String(parent.pid), "-IntervalSeconds", "1",
    ]);
    const firstLine = await new Promise((resolve, reject) => {
      helper.stdout.once("data", (chunk) => resolve(chunk.toString().split(/\r?\n/)[0]));
      helper.stderr.once("data", (chunk) => reject(new Error(chunk.toString())));
    });
    const processes = JSON.parse(firstLine);
    assert.ok(Array.isArray(processes));
    for (const entry of processes) assert.equal(typeof entry.name, "string");

    parent.kill();
    const code = await new Promise((resolve) => helper.on("exit", resolve));
    assert.equal(code, 0);
  });
});
