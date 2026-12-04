// What the dashboard page shares with the desktop app: hotkey commands and the floating state in,
// recording state out.
const { contextBridge, ipcRenderer } = require("electron");

function subscribe(channel, callback) {
  const listener = (_event, value) => callback(value);
  ipcRenderer.on(channel, listener);
  return () => ipcRenderer.removeListener(channel, listener);
}

contextBridge.exposeInMainWorld("vinxaDesktop", {
  onCommand: (callback) => subscribe("command", callback),
  onFloating: (callback) => subscribe("floating", (floating) => callback(Boolean(floating))),
  report(status) {
    ipcRenderer.send("recording-status", {
      recording: Boolean(status.recording),
      paused: Boolean(status.paused),
      startedAt: typeof status.startedAt === "number" ? status.startedAt : null,
      latest: typeof status.latest === "string" ? status.latest.slice(0, 300) : "",
    });
  },
});
