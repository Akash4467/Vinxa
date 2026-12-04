import { fileURLToPath } from "node:url";

import { defineConfig } from "@playwright/test";

const fakeMicrophone = fileURLToPath(new URL("../../.local/samples/jfk-fake-mic.wav", import.meta.url));

// End-to-end acceptance tests against a running API and worker (see README). They use the installed
// Microsoft Edge, with a recording played as the microphone, so no browser is downloaded.
export default defineConfig({
  testDir: "e2e",
  timeout: 5 * 60_000,
  workers: 1,
  use: {
    baseURL: process.env.VINXA_URL ?? "http://127.0.0.1:8000",
    channel: "msedge",
    permissions: ["microphone"],
    launchOptions: {
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        `--use-file-for-fake-audio-capture=${fakeMicrophone}`,
      ],
    },
  },
});
