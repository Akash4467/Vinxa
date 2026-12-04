"use client";

import { useEffect, useState } from "react";

import { ErrorNotice } from "@/components/ErrorNotice";
import { MeetingList } from "@/components/MeetingList";
import { api } from "@/lib/api";
import { STATUS_LABELS } from "@/lib/format";
import type { MeetingSort, MeetingStatus } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";

const PAGE = 20;
const SORTS: Record<MeetingSort, string> = { newest: "Newest first", oldest: "Oldest first", title: "Title", longest: "Longest" };

export default function MeetingsPage() {
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState<MeetingStatus | "">("");
  const [sort, setSort] = useState<MeetingSort>("newest");
  const [offset, setOffset] = useState(0);

  useEffect(() => {
    const timer = setTimeout(() => {
      setQ(typed.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(timer);
  }, [typed]);

  const query = { q, status, sort, limit: PAGE, offset };
  const page = useLoad(() => api.meetings(query), JSON.stringify(query));

  return (
    <section className="card stack">
      <h1>Meetings</h1>
      <div className="filters">
        <input type="search" aria-label="Search titles" placeholder="Search titles" value={typed} maxLength={200} onChange={(e) => setTyped(e.target.value)} />
        <select aria-label="Status" value={status} onChange={(e) => { setStatus(e.target.value as MeetingStatus | ""); setOffset(0); }}>
          <option value="">Any status</option>
          {Object.entries(STATUS_LABELS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <select aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value as MeetingSort)}>
          {Object.entries(SORTS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </div>
      <ErrorNotice error={page.error} retry={() => void page.reload()} />
      {page.data && (
        <>
          <MeetingList meetings={page.data.items} empty={q || status ? "No meetings match." : "No meetings yet."} />
          {page.data.total > PAGE && (
            <div className="pager">
              <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
                Previous
              </button>
              <span className="muted">
                {offset + 1}–{Math.min(offset + PAGE, page.data.total)} of {page.data.total}
              </span>
              <button disabled={offset + PAGE >= page.data.total} onClick={() => setOffset(offset + PAGE)}>
                Next
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
