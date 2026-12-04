import { describe, expect, it } from "vitest";

import { exportMeeting, exportName } from "@/lib/export";
import type { MeetingDetail, Transcript } from "@/lib/types";

const meeting = { id: "m1", title: "Sync", created_at: "2026-11-26T10:00:00Z", duration_ms: 65_000 } as MeetingDetail;
const transcript: Transcript = {
  meeting_id: "m1",
  revision: 1,
  source: "final",
  speakers: [],
  silences: [],
  segments: [
    { id: "b", seq: 1, start_ms: 61_000, end_ms: 62_000, status: "final", asr_text: "second", normalized_text: null, language: "hi", avg_logprob: null, speaker_id: null, revision: 1 },
    { id: "a", seq: 0, start_ms: 0, end_ms: 1000, status: "final", asr_text: "frist", normalized_text: "first", language: "en", avg_logprob: null, speaker_id: null, revision: 1 },
    { id: "c", seq: 2, start_ms: 63_000, end_ms: 63_500, status: "final", asr_text: "", normalized_text: null, language: null, avg_logprob: null, speaker_id: null, revision: 1 },
  ],
};

describe("export", () => {
  it("writes plain text in meeting order, without speakers when diarization is off", () => {
    const lines = exportMeeting({ meeting, transcript, notes: null }, "txt").split("\n");
    expect(lines[0]).toBe("Sync");
    expect(lines.slice(3)).toEqual(["[0:00] first", "[1:01] second", ""]);
  });

  it("keeps every stored field in JSON, verbatim ASR included", () => {
    const parsed = JSON.parse(exportMeeting({ meeting, transcript, notes: null }, "json"));
    expect(parsed.transcript.segments[1].asr_text).toBe("frist");
    expect(parsed.notes).toBeNull();
  });

  it("makes a safe file name", () => {
    expect(exportName('Q4: plan / "final"?', "md")).toBe("Q4_ plan _ _final_.md");
    expect(exportName("  ", "txt")).toBe("meeting.txt");
  });
});
