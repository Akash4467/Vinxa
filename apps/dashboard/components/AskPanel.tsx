"use client";

import { type FormEvent, useState } from "react";

import { ErrorNotice } from "@/components/ErrorNotice";
import { api, ApiError } from "@/lib/api";
import type { Asked } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";

interface Props {
  meetingId: string;
  onSource: (segmentIds: string[]) => void;
}

/** Questions about the meeting, answered from its transcript by the local model; history is kept. */
export function AskPanel({ meetingId, onSource }: Props) {
  const history = useLoad(() => api.questions(meetingId), meetingId);
  const [added, setAdded] = useState<Asked[]>([]);
  const [question, setQuestion] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  async function send(event: FormEvent) {
    event.preventDefault();
    const text = question.trim();
    if (!text || pending) return;
    setPending(text);
    setError(null);
    try {
      const answer = await api.ask(meetingId, text);
      setAdded((list) => [...list, answer]);
      setQuestion("");
    } catch (caught) {
      setError(caught instanceof ApiError ? caught : new ApiError("Something went wrong.", 0));
    } finally {
      setPending(null);
    }
  }

  const known = new Set(history.data?.map((item) => item.id));
  const items = [...(history.data ?? []), ...added.filter((item) => !known.has(item.id))];

  return (
    <div className="ask">
      <ErrorNotice error={history.error} retry={() => void history.reload()} />
      {(items.length > 0 || pending) && (
        <ol className="chat" aria-label="Questions about this meeting">
          {items.map((item) => (
            <li key={item.id}>
              <p className="asked">{item.question}</p>
              <p className={item.found ? "reply" : "reply muted"}>
                {item.answer}{" "}
                {item.segment_ids.length > 0 && (
                  <button className="link" onClick={() => onSource(item.segment_ids)}>
                    Source
                  </button>
                )}
              </p>
            </li>
          ))}
          {pending && (
            <li>
              <p className="asked">{pending}</p>
              <p className="reply muted" role="status">
                Reading the transcript…
              </p>
            </li>
          )}
        </ol>
      )}
      <form className="ask-form" onSubmit={(e) => void send(e)}>
        <label>
          Ask about this meeting
          <input value={question} maxLength={500} placeholder="Who agreed to do what by Friday?" onChange={(e) => setQuestion(e.target.value)} />
        </label>
        <button className="primary" disabled={!question.trim() || !!pending}>
          Ask
        </button>
      </form>
      <ErrorNotice error={error} />
      <p className="muted small">Answers come only from this meeting&apos;s transcript, on this computer. Each answer links to its source lines.</p>
    </div>
  );
}
