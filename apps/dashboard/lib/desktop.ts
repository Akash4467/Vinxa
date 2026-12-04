import type { SessionState } from "@/lib/session";
import { ordered, textOf } from "@/lib/transcript";

/** Global hotkeys from the desktop app: start/stop and pause/continue. */
export type DesktopCommand = "toggle" | "pause";

/** What the desktop app's always-on-top recording popup shows. */
export interface RecordingStatus {
  recording: boolean;
  paused: boolean;
  startedAt: number | null; // wall clock ms of sample zero
  latest: string; // the last transcript lines
}

/** Exposed by apps/desktop/preload.js; absent in a normal browser. */
export interface DesktopBridge {
  onCommand(callback: (command: DesktopCommand) => void): () => void;
  onFloating(callback: (floating: boolean) => void): () => void;
  report(status: RecordingStatus): void;
}

const LATEST_SEGMENTS = 2;
const LATEST_CHARACTERS = 240;

export function recordingStatus(state: SessionState): RecordingStatus {
  const lines = ordered(state.transcript)
    .map((segment) => textOf(segment).trim())
    .filter(Boolean)
    .slice(-LATEST_SEGMENTS);
  const latest = lines.join(" ").trim();
  return {
    recording: state.capturing,
    paused: state.paused,
    startedAt: state.startedAt,
    latest: latest.length > LATEST_CHARACTERS ? `…${latest.slice(-LATEST_CHARACTERS)}` : latest,
  };
}

declare global {
  interface Window {
    vinxaDesktop?: DesktopBridge;
  }
}

export function desktopBridge(): DesktopBridge | undefined {
  return typeof window === "undefined" ? undefined : window.vinxaDesktop;
}

interface Controllable {
  snapshot(): SessionState;
  start(title: string, language: string): Promise<void>;
  stop(): Promise<void>;
  togglePause(): void;
}

/** Applies a hotkey to the session. Returns false when this session cannot act (its meeting is over). */
export function runCommand(session: Controllable, command: DesktopCommand, title: string, language: string): boolean {
  const state = session.snapshot();
  if (command === "pause") {
    if (state.capturing && state.attached) session.togglePause();
    return true;
  }
  if (state.capturing) {
    void session.stop();
    return true;
  }
  if (state.starting) return true;
  if (state.meetingStatus === null || state.meetingStatus === "created" || state.meetingStatus === "recording") {
    void session.start(title, language);
    return true;
  }
  return false;
}
