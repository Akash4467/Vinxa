"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useState } from "react";

import { ErrorNotice } from "@/components/ErrorNotice";
import { api, ApiError } from "@/lib/api";

export const LANGUAGES = [
  // English only for now; Hindi was unreliable on laptop microphones (2026-12-04). To bring it back,
  // restore { code: "", name: "English or Hindi (detect)" } and { code: "hi", name: "Hindi" }.
  { code: "en", name: "English" },
];

export function UploadForm() {
  const router = useRouter();
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [language, setLanguage] = useState("en");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      const name = title.trim() || file.name.replace(/\.[^.]+$/, "");
      const meeting = await api.upload(file, name, language || undefined);
      router.push(`/meeting/?id=${meeting.id}`);
    } catch (caught) {
      setError(caught instanceof ApiError ? caught : new ApiError("Upload failed.", 0));
      setBusy(false);
    }
  }

  return (
    <form className="upload" onSubmit={submit}>
      <label>
        Recording
        <input type="file" accept="audio/*,video/webm,.m4a,.mp3,.wav,.flac,.ogg,.webm" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      </label>
      <label>
        Title
        <input value={title} maxLength={200} placeholder="Taken from the file name" onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label>
        Language
        <select value={language} onChange={(e) => setLanguage(e.target.value)}>
          {LANGUAGES.map(({ code, name }) => (
            <option key={code} value={code}>
              {name}
            </option>
          ))}
        </select>
      </label>
      <button className="primary" disabled={!file || busy}>
        {busy ? "Uploading…" : "Upload"}
      </button>
      <ErrorNotice error={error} />
    </form>
  );
}
