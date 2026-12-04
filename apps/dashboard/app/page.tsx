"use client";

import Link from "next/link";

import { ErrorNotice } from "@/components/ErrorNotice";
import { MeetingList } from "@/components/MeetingList";
import { UploadForm } from "@/components/UploadForm";
import { api } from "@/lib/api";
import { duration } from "@/lib/format";
import { useLoad } from "@/lib/useLoad";

export default function Home() {
  const stats = useLoad(api.stats, "stats");
  const recent = useLoad(
    () => api.meetings({ limit: 6 }),
    "recent",
    (page) => (page.items.some((m) => m.status === "processing" || m.status === "recording") ? 3000 : null),
  );
  const processing = (stats.data?.by_status.processing ?? 0) + (stats.data?.by_status.recording ?? 0);

  return (
    <div className="stack">
      <section className="hero card">
        <div>
          <h1>Speak, and it is already writing.</h1>
          <p className="muted">Record a meeting with this computer&apos;s microphone and watch the transcript appear.</p>
        </div>
        <Link href="/record/" className="button primary large">
          Start recording
        </Link>
      </section>

      <ErrorNotice error={stats.error ?? recent.error} retry={() => void Promise.all([stats.reload(), recent.reload()])} />

      {stats.data && (
        <section className="tiles" aria-label="Totals">
          <div className="tile">
            <span className="tile-value">{stats.data.total_meetings}</span>
            <span className="muted">meetings</span>
          </div>
          <div className="tile">
            <span className="tile-value">{duration(stats.data.total_duration_ms)}</span>
            <span className="muted">recorded</span>
          </div>
          <div className="tile">
            <span className="tile-value">{processing}</span>
            <span className="muted">in progress</span>
          </div>
        </section>
      )}

      <div className="columns">
        <section className="card">
          <div className="section-head">
            <h2>Recent meetings</h2>
            <Link href="/meetings/">All meetings</Link>
          </div>
          {recent.data && <MeetingList meetings={recent.data.items} empty="No meetings yet. Start a recording or upload one." />}
        </section>
        <section className="card">
          <h2>Upload a recording</h2>
          <UploadForm />
        </section>
      </div>
    </div>
  );
}
