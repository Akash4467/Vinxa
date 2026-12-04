// Detects when a meeting app starts recording from a microphone. mic-sessions.ps1 reports the active
// capture sessions (what Windows shows as the taskbar microphone icon); the registry record of
// microphone use was tried first but is not updated for Chromium-based apps on this laptop.
const path = require("node:path");
const { spawn } = require("node:child_process");

// Process names, lower case. Browsers stand for Google Meet, Teams or Zoom on the web.
const MEETING_APPS = {
  "zoom.exe": "Zoom",
  "ms-teams.exe": "Microsoft Teams",
  "teams.exe": "Microsoft Teams",
  "webex.exe": "Webex",
  "ciscocollabhost.exe": "Webex",
  "atmgr.exe": "Webex",
  "slack.exe": "Slack",
  "discord.exe": "Discord",
  "skype.exe": "Skype",
  "telegram.exe": "Telegram",
  "whatsapp.exe": "WhatsApp",
  "whatsapp.root.exe": "WhatsApp",
  "chrome.exe": "Chrome",
  "msedge.exe": "Edge",
  "opera.exe": "Opera",
  "firefox.exe": "Firefox",
  "brave.exe": "Brave",
};

/** Meeting apps among the processes recording from a microphone. */
function meetingApps(processes) {
  return new Set(processes.map((process) => MEETING_APPS[process.name.toLowerCase()]).filter(Boolean));
}

function includesExecutable(processes, executablePath) {
  return processes.some((process) => process.path?.toLowerCase() === executablePath.toLowerCase());
}

/** Calls `onStart(app)` once each time a meeting app starts using the microphone. */
class MeetingWatcher {
  constructor(onStart) {
    this.onStart = onStart;
    this.active = new Set();
  }

  update(apps) {
    for (const app of apps) if (!this.active.has(app)) this.onStart(app);
    this.active = new Set(apps);
  }
}

/** Calls `onUpdate(processes)` every few seconds with the processes recording from a microphone. */
function watchMicrophones(onUpdate) {
  const helper = spawn(
    "powershell",
    ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path.join(__dirname, "mic-sessions.ps1"), "-ParentId", String(process.pid)],
    { windowsHide: true },
  );
  let pending = "";
  helper.stdout.on("data", (chunk) => {
    const lines = (pending + chunk).split(/\r?\n/);
    pending = lines.pop();
    for (const line of lines) {
      try {
        onUpdate(JSON.parse(line));
      } catch {
        console.error("microphone watcher sent an unreadable line:", line.slice(0, 200));
      }
    }
  });
  helper.stderr.on("data", (chunk) => console.error("microphone watcher:", chunk.toString().trim()));
  helper.on("exit", (code) => {
    if (code === null) return; // killed on quit; it also ends by itself once this app has exited
    console.error(`microphone watcher stopped (exit ${code}); restarting in 10 s`);
    setTimeout(() => watchMicrophones(onUpdate), 10_000);
  });
  return helper;
}

module.exports = { MeetingWatcher, includesExecutable, meetingApps, watchMicrophones };
