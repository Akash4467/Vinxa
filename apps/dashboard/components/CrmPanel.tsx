"use client";

import { type FormEvent, useState } from "react";

import { ErrorNotice } from "@/components/ErrorNotice";
import { api, ApiError } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { CrmNote, CrmObjectType, CrmRecord } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";

const TYPES: { value: CrmObjectType; name: string }[] = [
  { value: "deals", name: "Deal" },
  { value: "companies", name: "Company" },
  { value: "contacts", name: "Contact" },
];

/**
 * Sends the meeting's decisions and action items to a HubSpot record, only when the user asks.
 * Hidden when no HubSpot token is set up.
 */
export function CrmPanel({ meetingId }: { meetingId: string }) {
  const status = useLoad(() => api.crmStatus(), "crm");
  const sent = useLoad(() => api.crmNotes(meetingId), meetingId);
  const [type, setType] = useState<CrmObjectType>("deals");
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<CrmRecord[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [done, setDone] = useState<CrmNote | null>(null);

  if (!status.data?.configured) return null;

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught : new ApiError("Something went wrong.", 0));
    } finally {
      setBusy(false);
    }
  }

  function search(event: FormEvent) {
    event.preventDefault();
    const text = query.trim();
    if (!text || busy) return;
    setDone(null);
    void run(async () => setFound(await api.crmRecords(type, text)));
  }

  function send(record: CrmRecord) {
    void run(async () => {
      const note = await api.sendToCrm(meetingId, { object_type: type, object_id: record.id, label: record.label });
      setDone(note);
      setFound(null);
      await sent.reload();
    });
  }

  return (
    <section className="card crm">
      <h2>Send to HubSpot</h2>
      <p className="muted">Adds the summary, decisions and action items as a note on the record you pick.</p>
      <form className="crm-search" onSubmit={search}>
        <label>
          Record type
          <select value={type} onChange={(e) => (setType(e.target.value as CrmObjectType), setFound(null))}>
            {TYPES.map((option) => (
              <option key={option.value} value={option.value}>
                {option.name}
              </option>
            ))}
          </select>
        </label>
        <label className="grow">
          Search HubSpot
          <input value={query} maxLength={100} onChange={(e) => setQuery(e.target.value)} placeholder="Name, email or deal" />
        </label>
        <button disabled={busy || !query.trim()}>{busy ? "Working…" : "Search"}</button>
      </form>
      <ErrorNotice error={error} />
      {done && (
        <p className="notice" role="status">
          Sent to {done.label}.
        </p>
      )}
      {found && found.length === 0 && <p className="muted">Nothing found in HubSpot.</p>}
      {found && found.length > 0 && (
        <ul className="crm-results" aria-label="HubSpot records">
          {found.map((record) => (
            <li key={record.id}>
              <span>
                {record.label}
                {record.detail && <span className="muted"> · {record.detail}</span>}
              </span>
              <button className="primary" disabled={busy} onClick={() => send(record)} aria-label={`Send to ${record.label}`}>
                Send
              </button>
            </li>
          ))}
        </ul>
      )}
      {sent.data && sent.data.length > 0 && (
        <>
          <h3>Already sent</h3>
          <ul className="crm-sent">
            {sent.data.map((note) => (
              <li key={note.id}>
                {note.label} <span className="muted">({TYPES.find((t) => t.value === note.object_type)?.name ?? note.object_type}, {dateTime(note.created_at)})</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
