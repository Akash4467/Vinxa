"use client";

import { type FormEvent, useState } from "react";

import { ErrorNotice } from "@/components/ErrorNotice";
import { api, ApiError } from "@/lib/api";
import type { Speaker } from "@/lib/types";

interface Props {
  meetingId: string;
  speakers: Speaker[];
  saved: () => void; // reload the transcript
}

/** Each name is saved on Enter or when the field loses focus; an empty name restores "Speaker N". */
export function SpeakerNames({ meetingId, speakers, saved }: Props) {
  const [error, setError] = useState<ApiError | null>(null);
  if (!speakers.length) return null;

  async function rename(speaker: Speaker, value: string) {
    const name = value.trim() || null;
    if (name === speaker.display_name) return;
    setError(null);
    try {
      await api.renameSpeaker(meetingId, speaker.id, name);
      saved();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught : new ApiError("Something went wrong.", 0));
    }
  }

  return (
    <form className="speakers" aria-label="Speaker names" onSubmit={(e: FormEvent) => e.preventDefault()}>
      {speakers.map((speaker) => (
        <label key={`${speaker.id}:${speaker.display_name}`}>
          {speaker.label}
          <input
            defaultValue={speaker.display_name ?? ""}
            maxLength={100}
            placeholder={speaker.label}
            onBlur={(e) => void rename(speaker, e.currentTarget.value)}
            onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          />
        </label>
      ))}
      <ErrorNotice error={error} />
    </form>
  );
}
