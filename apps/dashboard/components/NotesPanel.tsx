import type { ReactNode } from "react";

import type { Cited, Summary } from "@/lib/types";

interface Props {
  notes: Summary;
  onSource: (segmentIds: string[]) => void;
}

/** Every item links to the transcript lines it was taken from. */
export function NotesPanel({ notes, onSource }: Props) {
  const source = (ids: string[], label = "Source") =>
    ids.length ? (
      <button className="link" onClick={() => onSource(ids)}>
        {label}
      </button>
    ) : null;

  return (
    <div className="notes">
      <h3>Summary</h3>
      <p>{notes.summary || <span className="muted">No summary.</span>}</p>
      {notes.topics.length > 0 && (
        <ul className="chips" aria-label="Topics">
          {notes.topics.map((topic) => (
            <li key={topic} className="chip">
              {topic}
            </li>
          ))}
        </ul>
      )}

      <h3>Questions and answers</h3>
      {notes.questions.length ? (
        <ul className="items qa" aria-label="Questions and answers">
          {notes.questions.map((item, index) => (
            <li key={index}>
              <span className="question">{item.text}</span>
              {source(item.segment_ids, "Asked")}
              <span className={item.answer ? "answer" : "answer muted"}>{item.answer ?? "Not answered in the meeting."}</span>
              {source(item.answer_segment_ids, "Answered")}
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">No questions recorded.</p>
      )}

      <CitedList title="Plans discussed" items={notes.plans} source={source} empty="No plans recorded." />
      <CitedList title="Decided and resolved" items={notes.decisions} source={source} empty="No decisions recorded." />

      <h3>Action items</h3>
      {notes.action_items.length ? (
        <ul className="items">
          {notes.action_items.map((item) => (
            <li key={item.id}>
              <span>{item.text}</span>
              <span className="muted">
                {item.owner ?? "No owner stated"} · {item.due_text ?? "no deadline stated"}
              </span>
              {source(item.segment_id ? [item.segment_id] : [])}
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">No action items recorded.</p>
      )}
      <p className="muted small">
        Written by {notes.model} on this computer from the transcript. Check important details against the
        source lines.
        {notes.dropped_items > 0 && ` ${notes.dropped_items} suggestion(s) without a source in the transcript were discarded.`}
      </p>
    </div>
  );
}

function CitedList({ title, items, source, empty }: { title: string; items: Cited[]; source: (ids: string[]) => ReactNode; empty: string }) {
  return (
    <>
      <h3>{title}</h3>
      {items.length ? (
        <ul className="items">
          {items.map((item, index) => (
            <li key={index}>
              <span>{item.text}</span>
              {source(item.segment_ids)}
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">{empty}</p>
      )}
    </>
  );
}
