import type { Job, MeetingStatus } from "@/lib/types";

/** 75_000 -> "1:15", 3_725_000 -> "1:02:05". */
export function duration(ms: number | null): string {
  if (ms === null) return "–";
  const seconds = Math.floor(ms / 1000);
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = String(seconds % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

export function dateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export const STATUS_LABELS: Record<MeetingStatus, string> = {
  created: "Not started",
  recording: "Recording",
  processing: "Processing",
  completed: "Ready",
  failed: "Failed",
};

const STEPS: Record<string, string> = {
  starting: "Starting",
  transcribing: "Transcribing",
  "identifying speakers": "Identifying speakers",
  saving: "Saving",
  summarizing: "Writing notes",
};

/** "Transcribing 40%", "Notes queued", or the failure. */
export function jobLabel(job: Job): string {
  const name = job.kind === "transcribe" ? "Final transcript" : "Notes";
  if (job.status === "queued") return `${name} queued`;
  if (job.status === "failed") return `${name} failed: ${job.error ?? "unknown error"}`;
  if (job.status === "completed") return `${name} ready`;
  return `${STEPS[job.step ?? "starting"] ?? job.step} ${job.progress}%`;
}

export function isActive(job: Job): boolean {
  return job.status === "queued" || job.status === "running";
}
