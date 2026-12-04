// Mirrors shared/schemas on the server. Keep the two in step.

export type MeetingStatus = "created" | "recording" | "processing" | "completed" | "failed";

export interface Job {
  id: string;
  meeting_id: string;
  kind: "transcribe" | "summarize";
  status: "queued" | "running" | "completed" | "failed";
  step: string | null;
  progress: number;
  error: string | null;
  warnings: string[];
  created_at: string;
  updated_at: string;
}

export interface Meeting {
  id: string;
  title: string;
  source: "browser" | "upload";
  status: MeetingStatus;
  language: string | null;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  duration_ms: number | null;
  revision: number;
}

export interface MeetingListItem extends Meeting {
  has_transcript: boolean;
  has_summary: boolean;
}

export interface MeetingDetail extends MeetingListItem {
  has_audio: boolean;
  has_tracks?: boolean; // microphone and computer audio can be played apart (desktop recordings)
  jobs: Job[];
}

export interface MeetingPage {
  items: MeetingListItem[];
  total: number;
}

export interface Stats {
  total_meetings: number;
  total_duration_ms: number;
  by_status: Partial<Record<MeetingStatus, number>>;
  recent_jobs: Job[];
}

export interface Segment {
  id: string;
  seq: number;
  start_ms: number;
  end_ms: number;
  status: "provisional" | "final";
  asr_text: string;
  first_pass_text?: string | null; // first decoding, when the final pass listened again
  normalized_text: string | null;
  language: string | null;
  avg_logprob: number | null;
  speaker_id: string | null;
  revision: number;
}

export interface Speaker {
  id: string;
  label: string;
  display_name: string | null;
}

export interface Silence {
  start_ms: number;
  end_ms: number;
  kind: "pause" | "gap" | "user_pause" | "device_skip";
}

export interface Transcript {
  meeting_id: string;
  revision: number;
  source: "live" | "final";
  segments: Segment[];
  speakers: Speaker[];
  silences: Silence[];
}

export interface Cited {
  text: string;
  segment_ids: string[];
}

export interface Question extends Cited {
  answer: string | null; // null when the meeting did not answer it
  answer_segment_ids: string[];
}

export interface ActionItem {
  id: string;
  text: string;
  owner: string | null;
  due_text: string | null;
  segment_id: string | null;
  done: boolean;
}

export interface Summary {
  id: string;
  meeting_id: string;
  job_id: string;
  summary: string;
  topics: string[];
  decisions: Cited[]; // agreed or resolved
  plans: Cited[];
  questions: Question[];
  action_items: ActionItem[];
  model: string;
  dropped_items: number;
  created_at: string;
}

export interface Asked {
  id: string;
  question: string;
  answer: string;
  found: boolean; // false when the transcript does not answer it
  segment_ids: string[];
  model: string;
  created_at: string;
}

export type VocabularyCategory = "company" | "product" | "technical" | "acronym" | "domain";

export interface VocabularyTermIn {
  term: string;
  category: VocabularyCategory;
  variants: string[]; // misrecognitions replaced with `term` in the normalized transcript
}

export interface VocabularyTerm extends VocabularyTermIn {
  id: string;
  created_at: string;
}

/** Which part of a desktop recording to play. */
export type AudioTrack = "mixed" | "mic" | "computer";

export type CrmObjectType = "contacts" | "companies" | "deals";

export interface CrmStatus {
  provider: "hubspot";
  configured: boolean;
}

export interface CrmRecord {
  id: string;
  label: string;
  detail: string | null;
}

/** Meeting notes sent to one CRM record. */
export interface CrmNote {
  id: string;
  provider: string;
  object_type: CrmObjectType;
  object_id: string;
  label: string;
  note_id: string;
  created_at: string;
}

export type MeetingSort ="newest" | "oldest" | "title" | "longest";
