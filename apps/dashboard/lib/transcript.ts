import type { Segment, Speaker, Transcript } from "@/lib/types";

export interface TranscriptState {
  source: Transcript["source"];
  revision: number;
  segments: Map<string, Segment>; // by id; PostgreSQL is the source of truth
  speakers: Map<string, string>; // id -> shown name
}

export function emptyTranscript(): TranscriptState {
  return { source: "live", revision: 0, segments: new Map(), speakers: new Map() };
}

export function fromTranscript(transcript: Transcript): TranscriptState {
  return {
    source: transcript.source,
    revision: transcript.revision,
    segments: new Map(transcript.segments.map((segment) => [segment.id, segment])),
    speakers: new Map(transcript.speakers.map((speaker: Speaker) => [speaker.id, speaker.display_name ?? speaker.label])),
  };
}

/** A segment event; an older revision of a known segment is ignored, so replays never go backwards. */
export function applySegment(state: TranscriptState, segment: Segment, revision: number): TranscriptState {
  const known = state.segments.get(segment.id);
  const segments = !known || segment.revision > known.revision ? new Map(state.segments).set(segment.id, segment) : state.segments;
  return { ...state, segments, revision: Math.max(state.revision, revision) };
}

/** Segments in meeting order, without empty ones. */
export function ordered(state: TranscriptState): Segment[] {
  return [...state.segments.values()].filter((segment) => textOf(segment)).sort((a, b) => a.seq - b.seq);
}

export function textOf(segment: Segment): string {
  return segment.normalized_text ?? segment.asr_text;
}

/** Empty when speaker labels are turned off. */
export function speakerName(segment: Segment, state: TranscriptState): string {
  if (segment.speaker_id) return state.speakers.get(segment.speaker_id) ?? "Speaker";
  if (state.source === "live") return "Speaker pending";
  return state.speakers.size ? "Speaker unclear" : "";
}
