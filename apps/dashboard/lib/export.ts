import { dateTime, duration } from "@/lib/format";
import { fromTranscript, ordered, speakerName, textOf, type TranscriptState } from "@/lib/transcript";
import type { Cited, MeetingDetail, Summary, Transcript } from "@/lib/types";

export type ExportFormat = "txt" | "md" | "json";

interface Exported {
  meeting: MeetingDetail;
  transcript: Transcript;
  notes: Summary | null;
}

/** "[1:05] Asha: We ship on Friday." */
function lines(state: TranscriptState): string[] {
  return ordered(state).map((segment) => {
    const speaker = speakerName(segment, state);
    return `[${duration(segment.start_ms)}] ${speaker ? `${speaker}: ` : ""}${textOf(segment)}`;
  });
}

function notesMarkdown(notes: Summary): string[] {
  const cited = (title: string, items: Cited[]) => (items.length ? [`### ${title}`, ...items.map((item) => `- ${item.text}`), ""] : []);
  const actions = notes.action_items.map((item) => {
    const details = [item.owner && `owner: ${item.owner}`, item.due_text && `due: ${item.due_text}`].filter(Boolean);
    return `- [${item.done ? "x" : " "}] ${item.text}${details.length ? ` (${details.join(", ")})` : ""}`;
  });
  const questions = notes.questions.map((item) => `- **${item.text}**  \n  ${item.answer ?? "_Not answered in the meeting._"}`);
  return [
    "## Notes",
    "",
    notes.summary,
    "",
    ...(notes.topics.length ? [`Topics: ${notes.topics.join(", ")}`, ""] : []),
    ...(questions.length ? ["### Questions and answers", ...questions, ""] : []),
    ...cited("Plans discussed", notes.plans),
    ...cited("Decided and resolved", notes.decisions),
    ...(actions.length ? ["### Action items", ...actions, ""] : []),
    `_Written by ${notes.model}. Check against the transcript._`,
    "",
  ];
}

export function exportMeeting({ meeting, transcript, notes }: Exported, format: ExportFormat): string {
  if (format === "json") return JSON.stringify({ meeting, transcript, notes }, null, 2);
  const state = fromTranscript(transcript);
  const heading = `${dateTime(meeting.created_at)} · ${duration(meeting.duration_ms)} · ${transcript.source} transcript`;
  if (format === "txt") return [meeting.title, heading, "", ...lines(state), ""].join("\n");
  return [`# ${meeting.title}`, "", heading, "", ...(notes ? notesMarkdown(notes) : []), "## Transcript", "", ...lines(state).map((line) => `${line}  `), ""].join("\n");
}

/** A file name without characters Windows refuses. */
export function exportName(title: string, format: ExportFormat): string {
  return `${title.replace(/[\\/:*?"<>|]+/g, "_").trim() || "meeting"}.${format}`;
}
