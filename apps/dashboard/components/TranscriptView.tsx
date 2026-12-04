"use client";

import { memo } from "react";

import { duration } from "@/lib/format";
import { ordered, speakerName, textOf, type TranscriptState } from "@/lib/transcript";

interface Props {
  transcript: TranscriptState;
  activeId?: string | null; // segment under the audio player's position
  highlighted?: ReadonlySet<string>; // segments cited by a selected note
  onSeek?: (ms: number) => void;
  query?: string; // shows only lines whose text or speaker contains it, ignoring case
}

/** Live segments not yet final are shown in italics; the final pass replaces the whole list. */
export const TranscriptView = memo(function TranscriptView({ transcript, activeId, highlighted, onSeek, query = "" }: Props) {
  const all = ordered(transcript);
  if (!all.length) return <p className="muted">No speech yet.</p>;
  const needle = query.trim().toLocaleLowerCase();
  const segments = needle
    ? all.filter((segment) => `${speakerName(segment, transcript)} ${textOf(segment)}`.toLocaleLowerCase().includes(needle))
    : all;
  if (!segments.length) return <p className="muted">No lines match “{query.trim()}”.</p>;
  return (
    <ol className="transcript" aria-label="Transcript">
      {segments.map((segment) => {
        const speaker = speakerName(segment, transcript);
        const classes = [
          segment.status,
          segment.id === activeId ? "active" : "",
          highlighted?.has(segment.id) ? "cited" : "",
        ];
        return (
          <li key={segment.id} id={`segment-${segment.id}`} className={classes.join(" ").trim()}>
            <div className="segment-meta">
              {onSeek ? (
                <button className="time" onClick={() => onSeek(segment.start_ms)} title="Play from here">
                  {duration(segment.start_ms)}
                </button>
              ) : (
                <span className="time">{duration(segment.start_ms)}</span>
              )}
              {speaker && <span className="speaker">{speaker}</span>}
              {segment.first_pass_text && (
                <span className="relistened" title={`First heard as: ${segment.first_pass_text}`}>
                  re-listened
                  <span className="visually-hidden">; first heard as: {segment.first_pass_text}</span>
                </span>
              )}
            </div>
            <p className="segment-text">{textOf(segment)}</p>
          </li>
        );
      })}
    </ol>
  );
});
