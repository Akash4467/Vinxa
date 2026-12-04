import { describe, expect, it, vi } from "vitest";

import { recordingStatus, runCommand } from "@/lib/desktop";
import type { SessionState } from "@/lib/session";
import { applySegment, emptyTranscript } from "@/lib/transcript";
import type { Segment } from "@/lib/types";

function fakeSession(state: Partial<SessionState>) {
  return {
    snapshot: () => ({ capturing: false, attached: false, starting: false, meetingStatus: null, ...state }) as SessionState,
    start: vi.fn(async () => {}),
    stop: vi.fn(async () => {}),
    togglePause: vi.fn(),
  };
}

describe("desktop hotkeys", () => {
  it("starts a new recording with the chosen title and language", () => {
    const session = fakeSession({});
    expect(runCommand(session, "toggle", "Client call", "hi")).toBe(true);
    expect(session.start).toHaveBeenCalledWith("Client call", "hi");
  });

  it("stops a recording this window is capturing", () => {
    const session = fakeSession({ capturing: true, attached: true, meetingStatus: "recording" });
    runCommand(session, "toggle", "t", "");
    expect(session.stop).toHaveBeenCalled();
    expect(session.start).not.toHaveBeenCalled();
  });

  it("does not start twice while starting", () => {
    const session = fakeSession({ starting: true });
    expect(runCommand(session, "toggle", "t", "")).toBe(true);
    expect(session.start).not.toHaveBeenCalled();
  });

  it("resumes a recording whose microphone is off (after a refresh)", () => {
    const session = fakeSession({ meetingStatus: "recording" });
    runCommand(session, "toggle", "t", "");
    expect(session.start).toHaveBeenCalled();
  });

  it("asks for a new page when the meeting is already over", () => {
    for (const meetingStatus of ["processing", "completed", "failed"] as const) {
      const session = fakeSession({ meetingStatus });
      expect(runCommand(session, "toggle", "t", "")).toBe(false);
      expect(session.start).not.toHaveBeenCalled();
    }
  });

  it("reports the recording popup's state from the session", () => {
    const state = { capturing: true, paused: true, startedAt: 1234, transcript: emptyTranscript() } as SessionState;
    expect(recordingStatus(state)).toEqual({ recording: true, paused: true, startedAt: 1234, latest: "" });
    expect(recordingStatus({ ...state, capturing: false } as SessionState).recording).toBe(false);
  });

  it("shows the last two transcript lines in meeting order, shortened from the start", () => {
    const segment = (id: string, seq: number, text: string, normalized: string | null = null): Segment => ({
      id, seq, start_ms: seq * 1000, end_ms: seq * 1000 + 900, status: "final", asr_text: text,
      normalized_text: normalized, language: "en", avg_logprob: null, speaker_id: null, revision: 1,
    });
    let transcript = emptyTranscript();
    for (const s of [segment("c", 2, "Third."), segment("a", 0, "First."), segment("b", 1, "second", "Second."), segment("e", 3, "  ")]) {
      transcript = applySegment(transcript, s, 1);
    }
    const state = { capturing: true, paused: false, startedAt: 0, transcript } as SessionState;
    expect(recordingStatus(state).latest).toBe("Second. Third."); // normalized text, empty lines skipped

    const long = applySegment(transcript, segment("z", 9, "word ".repeat(100)), 2);
    const latest = recordingStatus({ ...state, transcript: long } as SessionState).latest;
    expect(latest.startsWith("…")).toBe(true);
    expect(latest.length).toBeLessThanOrEqual(241);
  });

  it("pauses only while capturing and attached", () => {
    const idle = fakeSession({});
    runCommand(idle, "pause", "t", "");
    expect(idle.togglePause).not.toHaveBeenCalled();

    const live = fakeSession({ capturing: true, attached: true, meetingStatus: "recording" });
    runCommand(live, "pause", "t", "");
    expect(live.togglePause).toHaveBeenCalledOnce();
  });
});
