// Hardware check: can this machine capture system audio (Windows loopback) through Electron?
// Plays a quiet 1 kHz tone, records system audio for 2 s and checks that the tone is heard.
// Also checks that voice processing is off on it, as the app requests.
// Exit code 0 = heard and unprocessed, 1 = not heard, processed, or capture failed. Needs an output device that is not muted.
// `--silent` plays no tone: the check must then fail (proves it can tell).
const path = require("node:path");
const { app, BrowserWindow, desktopCapturer, session } = require("electron");

app.whenReady().then(async () => {
  session.defaultSession.setDisplayMediaRequestHandler(async (_request, callback) => {
    const [screen] = await desktopCapturer.getSources({ types: ["screen"] });
    callback({ video: screen, audio: "loopback" });
  });
  const window = new BrowserWindow({ show: false });
  await window.loadFile(path.join(__dirname, "loopback-check.html"));
  try {
    const result = await window.webContents.executeJavaScript(`measure(${process.argv.includes("--silent") ? 0 : 0.05})`, true);
    console.log(JSON.stringify(result));
    const heard = result.toneDb - result.otherDb > 15;
    const raw = Object.values(result.processing).every((on) => on === false); // nothing alters the call audio
    if (!raw) console.error("computer audio is still processed:", JSON.stringify(result.processing));
    app.exit(heard && raw ? 0 : 1);
  } catch (error) {
    console.error("capture failed:", error.message);
    app.exit(1);
  }
});
