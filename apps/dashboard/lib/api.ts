import type {
  Asked,
  AudioTrack,
  CrmNote,
  CrmObjectType,
  CrmRecord,
  CrmStatus,
  Meeting,
  MeetingDetail,
  MeetingPage,
  MeetingSort,
  MeetingStatus,
  Speaker,
  Stats,
  Summary,
  Transcript,
  VocabularyTerm,
  VocabularyTermIn,
} from "@/lib/types";

/** The server's message, safe to show. `status` 401 means the user must sign in. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { ...init, credentials: "same-origin" });
  } catch {
    throw new ApiError("The Vinxa server cannot be reached.", 0);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : `Request failed (${response.status}).`;
    throw new ApiError(detail, response.status);
  }
  return (response.status === 204 ? null : await response.json()) as T;
}

function json(method: string, body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

export const api = {
  signIn: (token: string) => request<null>("/api/session", json("POST", { token })),
  stats: () => request<Stats>("/api/stats"),
  meetings(query: { q?: string; status?: MeetingStatus | ""; sort?: MeetingSort; limit?: number; offset?: number }) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) if (value !== undefined && value !== "") params.set(key, String(value));
    return request<MeetingPage>(`/api/meetings?${params}`);
  },
  meeting: (id: string) => request<MeetingDetail>(`/api/meetings/${id}`),
  create: (title: string, language?: string) =>
    request<Meeting>("/api/meetings", json("POST", { title, ...(language ? { language } : {}) })),
  upload(file: File, title: string, language?: string) {
    const params = new URLSearchParams({ title, ...(language ? { language } : {}) });
    return request<Meeting>(`/api/meetings/upload?${params}`, { method: "POST", body: file });
  },
  stop: (id: string) => request<Meeting>(`/api/meetings/${id}/stop`, { method: "POST" }),
  reprocess: (id: string) => request<Meeting>(`/api/meetings/${id}/reprocess`, { method: "POST" }),
  remove: (id: string) => request<null>(`/api/meetings/${id}`, { method: "DELETE" }),
  transcript: (id: string) => request<Transcript>(`/api/meetings/${id}/transcript`),
  /** Null until the worker has written notes. */
  async summary(id: string): Promise<Summary | null> {
    try {
      return await request<Summary>(`/api/meetings/${id}/summary`);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404 && error.message === "No summary yet.") return null;
      throw error;
    }
  },
  audioUrl: (id: string, track: AudioTrack = "mixed") =>
    `/api/meetings/${id}/audio${track === "mixed" ? "" : `?track=${track}`}`,
  /** `null` goes back to the automatic label. */
  renameSpeaker: (meetingId: string, speakerId: string, displayName: string | null) =>
    request<Speaker>(`/api/meetings/${meetingId}/speakers/${speakerId}`, json("PUT", { display_name: displayName })),
  questions: (id: string) => request<Asked[]>(`/api/meetings/${id}/questions`),
  ask: (id: string, question: string) => request<Asked>(`/api/meetings/${id}/questions`, json("POST", { question })),
  terms: () =>request<VocabularyTerm[]>("/api/vocabulary"),
  addTerm: (term: VocabularyTermIn) => request<VocabularyTerm>("/api/vocabulary", json("POST", term)),
  removeTerm: (id: string) => request<null>(`/api/vocabulary/${id}`, { method: "DELETE" }),
  crmStatus: () => request<CrmStatus>("/api/crm"),
  crmRecords: (type: CrmObjectType, q: string) =>
    request<CrmRecord[]>(`/api/crm/records?${new URLSearchParams({ type, q })}`),
  crmNotes: (meetingId: string) => request<CrmNote[]>(`/api/meetings/${meetingId}/crm`),
  sendToCrm: (meetingId: string, record: { object_type: CrmObjectType; object_id: string; label: string }) =>
    request<CrmNote>(`/api/meetings/${meetingId}/crm`, json("POST", record)),
};
