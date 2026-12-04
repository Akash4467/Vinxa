"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useMemo, useRef, useState } from "react";

import { AskPanel } from "@/components/AskPanel";
import { CrmPanel } from "@/components/CrmPanel";
import { ErrorNotice } from "@/components/ErrorNotice";
import { meetingHref } from "@/components/MeetingList";
import { NotesPanel } from "@/components/NotesPanel";
import { SpeakerNames } from "@/components/SpeakerNames";
import { StatusBadge } from "@/components/StatusBadge";
import { TranscriptView } from "@/components/TranscriptView";
import { api, ApiError } from "@/lib/api";
import { dateTime, duration, isActive, jobLabel } from "@/lib/format";
import { exportMeeting, type ExportFormat, exportName } from "@/lib/export";
import { fromTranscript, ordered } from "@/lib/transcript";
import type { AudioTrack, MeetingDetail, Summary, Transcript } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";

export default function MeetingPage() {
  return (
    <Suspense>
      <Meeting />
    </Suspense>
  );
}

const FORMATS: ExportFormat[] = ["txt", "md", "json"];
const TYPES: Record<ExportFormat, string> = { txt: "text/plain", md: "text/markdown", json: "application/json" };

/** Built in the browser from what the page already loaded, so nothing extra is fetched. */
function save(meeting: MeetingDetail, transcript: Transcript, notes: Summary | null, format: ExportFormat) {
  const blob = new Blob([exportMeeting({ meeting, transcript, notes }, format)], { type: `${TYPES[format]};charset=utf-8` });
  const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: exportName(meeting.title, format) });
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000); // after the browser has read it
}

const busy = (meeting: MeetingDetail) => meeting.jobs.some(isActive) || meeting.status === "recording";

function Meeting() {
  const id = useSearchParams().get("id") ?? "";
  const router = useRouter();
  const meeting = useLoad(() => api.meeting(id), id, (m) => (busy(m) ? 3000 : null));
  // The transcript and notes are refetched whenever the meeting's revision or jobs change.
  const version = meeting.data ? `${meeting.data.revision}:${meeting.data.jobs.map((j) => j.status).join()}` : "";
  const transcript = useLoad(() => api.transcript(id), `${id}:${version}`);
  const notes = useLoad(() => api.summary(id), `${id}:${version}`);
  const player = useRef<HTMLAudioElement>(null);
  const [track, setTrack] = useState<AudioTrack>("mixed");
  const resumeAt = useRef(0); // keeps the position when switching tracks
  const [position, setPosition] = useState(0);
  const [cited, setCited] = useState<ReadonlySet<string>>(new Set());
  const [actionError, setActionError] = useState<ApiError | null>(null);
  const [query, setQuery] = useState("");

  const state = useMemo(() => (transcript.data ? fromTranscript(transcript.data) : null), [transcript.data]);
  const activeId = useMemo(() => {
    if (!state || !position) return null;
    return ordered(state).findLast((segment) => segment.start_ms <= position)?.id ?? null;
  }, [state, position]);

  if (!id) return <p>No meeting selected.</p>;
  if (meeting.error) return <ErrorNotice error={meeting.error} retry={() => void meeting.reload()} />;
  const detail = meeting.data;
  if (!detail) return <p className="muted">Loading…</p>;

  function seek(ms: number) {
    if (!player.current) return;
    player.current.currentTime = ms / 1000;
    void player.current.play();
  }

  function showSource(segmentIds: string[]) {
    setCited(new Set(segmentIds));
    document.getElementById(`segment-${segmentIds[0]}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  async function act(action: () => Promise<unknown>) {
    setActionError(null);
    try {
      await action();
      await meeting.reload();
    } catch (error) {
      setActionError(error instanceof ApiError ? error : new ApiError("Something went wrong.", 0));
    }
  }

  async function remove() {
    if (!confirm(`Delete "${detail?.title}" with its audio, transcript and notes? This cannot be undone.`)) return;
    await act(() => api.remove(id));
    router.push("/meetings/");
  }

  const jobs = detail.jobs.filter((job) => isActive(job) || job.status === "failed" || job.warnings.length);
  const canReprocess = detail.has_audio && (detail.status === "completed" || detail.status === "failed");

  return (
    <div className="stack">
      <section className="card">
        <div className="section-head">
          <div>
            <h1>{detail.title}</h1>
            <p className="muted">
              {dateTime(detail.created_at)} · {duration(detail.duration_ms)} · {detail.source === "upload" ? "Uploaded" : "Recorded"}
            </p>
          </div>
          <StatusBadge status={detail.status} />
        </div>
        {(detail.status === "recording" || detail.status === "created") && (
          <p>
            This meeting has not been stopped. <Link href={meetingHref(detail)}>Open the recorder</Link>.
          </p>
        )}
        {jobs.map((job) => (
          <p key={job.id} className={job.status === "failed" ? "notice error" : "notice"}>
            {jobLabel(job)}
            {job.warnings.map((warning) => (
              <span key={warning} className="warning">
                {" "}
                {warning}
              </span>
            ))}
          </p>
        ))}
        {detail.has_audio && (
          <div className="player-row">
            <audio
              ref={player}
              controls
              preload="metadata"
              src={api.audioUrl(id, track)}
              onTimeUpdate={(e) => setPosition(e.currentTarget.currentTime * 1000)}
              onLoadedMetadata={(e) => {
                if (resumeAt.current) e.currentTarget.currentTime = resumeAt.current;
                resumeAt.current = 0;
              }}
              className="player"
            />
            {detail.has_tracks && (
              <label className="track-choice">
                Listen to
                <select
                  value={track}
                  onChange={(e) => {
                    resumeAt.current = player.current?.currentTime ?? 0;
                    setTrack(e.target.value as AudioTrack);
                  }}
                >
                  <option value="mixed">Everything</option>
                  <option value="mic">Your microphone</option>
                  <option value="computer">Computer audio (the call)</option>
                </select>
              </label>
            )}
          </div>
        )}
        <div className="actions">
          {canReprocess && <button onClick={() => void act(() => api.reprocess(id))}>Process again</button>}
          <button className="danger" onClick={() => void remove()}>
            Delete
          </button>
        </div>
        <ErrorNotice error={actionError} />
      </section>

      <div className="columns wide-left">
        <section className="card">
          <div className="section-head">
            <h2>Transcript</h2>
            {state && <span className="chip">{state.source === "final" ? "Final" : "Live draft"}</span>}
          </div>
          <ErrorNotice error={transcript.error} retry={() => void transcript.reload()} />
          {transcript.data?.source === "final" && (
            <SpeakerNames meetingId={id} speakers={transcript.data.speakers} saved={() => void transcript.reload()} />
          )}
          {transcript.data && (
            <div className="transcript-tools">
              <label>
                Search transcript
                <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} />
              </label>
              <div className="actions" role="group" aria-label="Download">
                {FORMATS.map((format) => (
                  <button key={format} className="small" onClick={() => transcript.data && save(detail, transcript.data, notes.data ?? null, format)}>
                    .{format}
                  </button>
                ))}
              </div>
            </div>
          )}
          {state && <TranscriptView transcript={state} activeId={activeId} highlighted={cited} onSeek={detail.has_audio ? seek : undefined} query={query} />}
        </section>
        <div className="stack">
          <section className="card">
            <h2>Meeting insights</h2>
            <ErrorNotice error={notes.error} retry={() => void notes.reload()} />
            {notes.data === null && <p className="muted">{detail.jobs.some((j) => j.kind === "summarize" && isActive(j)) ? "Writing notes…" : "No notes for this meeting."}</p>}
            {notes.data && <NotesPanel notes={notes.data} onSource={showSource} />}
          </section>
          {notes.data && <CrmPanel meetingId={id} />}
          {detail.has_transcript && (
            <section className="card">
              <h2>Ask</h2>
              <AskPanel meetingId={id} onSource={showSource} />
            </section>
          )}
        </div>
      </div>
    </div>
  );
}
