"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";

import { ErrorNotice, SignIn } from "@/components/ErrorNotice";
import { StatusBadge } from "@/components/StatusBadge";
import { LANGUAGES } from "@/components/UploadForm";
import { TranscriptView } from "@/components/TranscriptView";
import { duration, jobLabel } from "@/lib/format";
import { desktopBridge, recordingStatus, runCommand } from "@/lib/desktop";
import { openBrowserMicrophone, openMicrophoneAndSystem, socketUrl } from "@/lib/microphone";
import { RecordingSession, type SessionState } from "@/lib/session";

export default function RecordPage() {
  return (
    <Suspense>
      <Recorder />
    </Suspense>
  );
}

function Recorder() {
  const meetingId = useSearchParams().get("id");
  const [session, setSession] = useState<RecordingSession | null>(null);

  useEffect(() => {
    const openMicrophone = desktopBridge() ? openMicrophoneAndSystem : openBrowserMicrophone;
    const created = new RecordingSession(meetingId, { openMicrophone, socketUrl });
    setSession(created);
    return () => created.dispose();
    // The page creates its own meeting and then only rewrites the address, so `meetingId` changing
    // because of that must not start a second session.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return session ? <RecorderView session={session} /> : null;
}

function RecorderView({ session }: { session: RecordingSession }) {
  const state = useSyncExternalStore(session.subscribe, session.snapshot, session.snapshot);
  const [title, setTitle] = useState(() => `Meeting ${new Date().toLocaleString()}`);
  const [language, setLanguage] = useState("en");
  const choices = useRef({ title, language });
  choices.current = { title: title.trim(), language };

  useEffect(() => {
    const bridge = desktopBridge();
    if (!bridge) return;
    const act = (command: "toggle" | "pause") => {
      if (!runCommand(session, command, choices.current.title, choices.current.language)) location.assign("/record/?start=1");
    };
    // Opened by the start hotkey from another page.
    if (new URLSearchParams(location.search).get("start") === "1") act("toggle");
    return bridge.onCommand(act);
  }, [session]);

  // Drives the desktop app's always-on-top recording popup.
  useEffect(() => {
    const bridge = desktopBridge();
    bridge?.report(recordingStatus(state));
  }, [state.capturing, state.paused, state.startedAt, state.transcript]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => desktopBridge()?.report({ recording: false, paused: false, startedAt: null, latest: "" }), []);

  useEffect(() => {
    if (state.meetingId && !location.search.includes(state.meetingId)) {
      history.replaceState(null, "", `?id=${state.meetingId}`);
    }
  }, [state.meetingId]);

  const recording = state.meetingStatus === "recording";
  const canStart = !state.capturing && (state.meetingStatus === null || state.meetingStatus === "created" || recording);
  const finished = state.meetingStatus === "processing" || state.meetingStatus === "completed" || state.meetingStatus === "failed";

  return (
    <div className="stack">
      <section className="card recorder">
        <div className="recorder-head">
          {state.meetingId ? <h1>{recording ? "Recording" : "Meeting"}</h1> : <h1>New recording</h1>}
          {state.meetingStatus && <StatusBadge status={state.meetingStatus} />}
        </div>

        {!state.meetingId && (
          <div className="new-meeting">
            <label className="title-field">
              Title
              <input value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
            </label>
            <label>
              Spoken language
              <select value={language} onChange={(e) => setLanguage(e.target.value)}>
                {LANGUAGES.map(({ code, name }) => (
                  <option key={code} value={code}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}

        <div className="controls">
          {canStart && (
            <button className="primary large" disabled={state.starting || !title.trim()} onClick={() => void session.start(title.trim(), language)}>
              {recording ? "Resume recording" : "Start recording"}
            </button>
          )}
          {state.capturing && state.attached && (
            <button onClick={() => session.togglePause()}>{state.paused ? "Continue" : "Pause"}</button>
          )}
          {recording && (
            <button className="danger" onClick={() => void session.stop()}>
              Stop
            </button>
          )}
          <Indicator state={state} />
        </div>

        <p className="muted status-line" role="status">
          Connection: {state.connection}. Live transcription: {state.transcription}.
        </p>
        {state.needsSignIn && <SignIn done={() => location.reload()} />}
        <ErrorNotice error={state.error || null} />
        {finished && <AfterRecording state={state} />}
      </section>

      <section className="card">
        <h2>Transcript</h2>
        <FollowingTranscript state={state} />
      </section>
    </div>
  );
}

function Indicator({ state }: { state: SessionState }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(timer);
  }, []);

  if (!state.capturing) {
    return state.meetingStatus === "recording" ? <span className="muted">This window&apos;s microphone is off.</span> : null;
  }
  return (
    <span className="indicator" aria-live="polite">
      <span className={state.paused ? "dot paused" : "dot live"} aria-hidden="true" />
      <span>{state.paused ? "Paused" : "Recording"}</span>
      {state.startedAt && <span className="tabular">{duration(Math.max(0, now - state.startedAt))}</span>}
      <span className="level" role="meter" aria-label="Microphone level" aria-valuemin={0} aria-valuemax={1} aria-valuenow={state.level}>
        <span style={{ width: `${Math.min(100, Math.sqrt(state.level) * 100)}%` }} />
      </span>
    </span>
  );
}

function AfterRecording({ state }: { state: SessionState }) {
  const link = state.meetingId ? `/meeting/?id=${state.meetingId}` : "/";
  return (
    <div className="notice">
      {state.meetingStatus === "processing" && (
        <p>{state.processing ? jobLabel(state.processing) : "The final transcript is queued."} It replaces the live one below when ready.</p>
      )}
      {state.meetingStatus === "completed" && <p>The final transcript is ready. Meeting notes follow shortly.</p>}
      {state.meetingStatus === "failed" && <p>Processing failed. The recording is kept; you can reprocess it from the meeting page.</p>}
      <Link href={link} className="button">
        Open meeting
      </Link>
    </div>
  );
}

/** Keeps the newest words in view, unless the reader has scrolled up to read something earlier. */
function FollowingTranscript({ state }: { state: SessionState }) {
  const box = useRef<HTMLDivElement>(null);
  const [following, setFollowing] = useState(true);

  useLayoutEffect(() => {
    if (following && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [state.transcript, following]);

  function onScroll() {
    const element = box.current;
    if (element) setFollowing(element.scrollHeight - element.scrollTop - element.clientHeight < 40);
  }

  return (
    <div className="follow">
      <div className="scroll" ref={box} onScroll={onScroll} aria-live="polite">
        <TranscriptView transcript={state.transcript} />
      </div>
      {!following && (
        <button className="jump" onClick={() => setFollowing(true)}>
          Jump to latest
        </button>
      )}
    </div>
  );
}
