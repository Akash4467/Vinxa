import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import Home from "@/app/page";
import MeetingPage from "@/app/meeting/page";
import GlossaryPage from "@/app/glossary/page";
import MeetingsPage from "@/app/meetings/page";
import type { Job, MeetingDetail, MeetingListItem, Summary, Transcript, VocabularyTerm } from "@/lib/types";

const navigation = vi.hoisted(() => ({ push: vi.fn(), params: new URLSearchParams() }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: navigation.push }),
  useSearchParams: () => navigation.params,
}));

type Reply = { status?: number; body?: unknown };
let routes: Record<string, Reply | ((init?: RequestInit) => Reply)>;
let calls: { url: string; init?: RequestInit }[];

beforeEach(() => {
  calls = [];
  navigation.push.mockReset();
  navigation.params = new URLSearchParams();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      const key = Object.keys(routes).find((pattern) => `${init?.method ?? "GET"} ${url}`.startsWith(pattern));
      if (!key) return new Response(JSON.stringify({ detail: "Not found." }), { status: 404 });
      const route = routes[key];
      const { status = 200, body = null } = typeof route === "function" ? route(init) : route;
      return new Response(status === 204 ? null : JSON.stringify(body), { status });
    }),
  );
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const MEETING: MeetingListItem = {
  id: "m1",
  title: "Weekly sync",
  source: "upload",
  status: "completed",
  language: "en",
  created_at: "2026-11-26T10:00:00Z",
  started_at: null,
  ended_at: null,
  duration_ms: 95_000,
  revision: 7,
  has_transcript: true,
  has_summary: true,
};

function job(change: Partial<Job>): Job {
  return {
    id: "j1",
    meeting_id: "m1",
    kind: "transcribe",
    status: "completed",
    step: null,
    progress: 100,
    error: null,
    warnings: [],
    created_at: "",
    updated_at: "",
    ...change,
  };
}

const DETAIL: MeetingDetail = { ...MEETING, has_audio: true, jobs: [job({})] };

const TRANSCRIPT: Transcript = {
  meeting_id: "m1",
  revision: 7,
  source: "final",
  speakers: [{ id: "s1", label: "Speaker 1", display_name: "Asha" }],
  silences: [],
  segments: [
    { id: "a", seq: 0, start_ms: 0, end_ms: 2000, status: "final", asr_text: "We ship on friday.", normalized_text: "We ship on Friday.", language: "en", avg_logprob: null, speaker_id: "s1", revision: 7 },
    { id: "b", seq: 1, start_ms: 65_000, end_ms: 67_000, status: "final", asr_text: "Who checks the bug?", first_pass_text: "Who chex the bag?", normalized_text: null, language: "en", avg_logprob: null, speaker_id: null, revision: 7 },
  ],
};

const NOTES: Summary = {
  id: "n1",
  meeting_id: "m1",
  job_id: "j2",
  summary: "Release planning.",
  topics: ["Release"],
  decisions: [{ text: "Ship on Friday", segment_ids: ["a"] }],
  plans: [{ text: "Release on Friday", segment_ids: ["a"] }],
  questions: [
    { text: "Who checks the bug?", segment_ids: ["b"], answer: null, answer_segment_ids: [] },
    { text: "When do we ship?", segment_ids: ["b"], answer: "On Friday.", answer_segment_ids: ["a"] },
  ],
  action_items: [{ id: "t1", text: "Check the bug", owner: null, due_text: null, segment_id: "b", done: false }],
  model: "qwen3:4b",
  dropped_items: 1,
  created_at: "",
};

describe("home", () => {
  it("shows totals and recent meetings, and uploads a file", async () => {
    routes = {
      "GET /api/stats": { body: { total_meetings: 3, total_duration_ms: 3_725_000, by_status: { processing: 1 }, recent_jobs: [] } },
      "GET /api/meetings?limit=6": { body: { items: [MEETING], total: 1 } },
      "POST /api/meetings/upload": { status: 201, body: { ...MEETING, id: "new" } },
    };
    render(<Home />);
    expect(await screen.findByText("1:02:05")).toBeTruthy();
    const link = await screen.findByRole("link", { name: /Weekly sync/ });
    expect(link.getAttribute("href")).toMatch(/^\/meeting\/?\?id=m1$/); // the build adds the slash

    const user = userEvent.setup();
    const file = new File(["RIFF"], "board call.wav", { type: "audio/wav" });
    await user.upload(screen.getByLabelText("Recording"), file);
    await user.click(screen.getByRole("button", { name: "Upload" }));
    await waitFor(() => expect(navigation.push).toHaveBeenCalledWith("/meeting/?id=new"));
    const upload = calls.find((call) => call.init?.method === "POST");
    expect(upload?.url).toBe("/api/meetings/upload?title=board+call&language=en"); // English is the default and only choice
    expect(screen.queryByRole("option", { name: "Hindi" })).toBeNull();
    expect(upload?.init?.body).toBe(file);
  });

  it("explains an unreachable server", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    render(<Home />);
    expect((await screen.findByRole("alert")).textContent).toBe("The Vinxa server cannot be reached.");
  });
});

describe("meeting details", () => {
  beforeEach(() => {
    navigation.params = new URLSearchParams("id=m1");
    routes = {
      "GET /api/meetings/m1/transcript": { body: TRANSCRIPT },
      "GET /api/meetings/m1/summary": { body: NOTES },
      "GET /api/meetings/m1/questions": { body: [] },
      "GET /api/meetings/m1": { body: DETAIL }, // last: routes match by prefix
    };
  });

  it("offers the separate tracks of a desktop recording", async () => {
    routes["GET /api/meetings/m1"] = { body: { ...DETAIL, has_tracks: true } };
    const { container } = render(<MeetingPage />);
    const choice = await screen.findByLabelText("Listen to");
    const audio = () => container.querySelector("audio")?.getAttribute("src");
    expect(audio()).toBe("/api/meetings/m1/audio");
    await userEvent.selectOptions(choice, "mic");
    expect(audio()).toBe("/api/meetings/m1/audio?track=mic");
    await userEvent.selectOptions(choice, "computer");
    expect(audio()).toBe("/api/meetings/m1/audio?track=computer");
  });

  it("has no track choice without separate tracks", async () => {
    render(<MeetingPage />);
    await screen.findByRole("list", { name: "Transcript" });
    expect(screen.queryByLabelText("Listen to")).toBeNull();
  });

  it("shows the final transcript with speakers and grounded notes", async () => {
    render(<MeetingPage />);
    const transcript = await screen.findByRole("list", { name: "Transcript" });
    const lines = within(transcript).getAllByRole("listitem");
    expect(lines.map((line) => line.textContent)).toEqual([
      "0:00AshaWe ship on Friday.",
      "1:05Speaker unclearre-listened; first heard as: Who chex the bag?Who checks the bug?",
    ]);
    expect(within(lines[1]).getByTitle("First heard as: Who chex the bag?")).toBeTruthy();
    expect(screen.getByText("Final")).toBeTruthy();
    expect(await screen.findByText("Release planning.")).toBeTruthy();
    expect(screen.getByText("No owner stated · no deadline stated")).toBeTruthy();
    expect(screen.getByText(/1 suggestion\(s\) without a source/)).toBeTruthy();

    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();
    const decision = screen.getByText("Ship on Friday").closest("li") as HTMLElement;
    await user.click(within(decision).getByRole("button", { name: "Source" }));
    expect(document.getElementById("segment-a")?.className).toContain("cited");
    expect(document.getElementById("segment-b")?.className).not.toContain("cited");

    const qa = within(screen.getByRole("list", { name: "Questions and answers" })).getAllByRole("listitem");
    expect(qa[0].textContent).toContain("Not answered in the meeting.");
    expect(within(qa[0]).queryByRole("button", { name: "Answered" })).toBeNull();
    await user.click(within(qa[1]).getByRole("button", { name: "Answered" }));
    expect(document.getElementById("segment-a")?.className).toContain("cited");
    expect(screen.getByText("Release on Friday")).toBeTruthy();
  });

  it("shows progress and warnings, and says notes are on their way", async () => {
    routes["GET /api/meetings/m1/summary"] = { status: 404, body: { detail: "No summary yet." } };
    routes["GET /api/meetings/m1"] = {
      body: {
        ...DETAIL,
        status: "completed",
        jobs: [job({ warnings: ["Speaker labels failed."] }), job({ id: "j2", kind: "summarize", status: "running", step: "summarizing", progress: 50 })],
      },
    };
    render(<MeetingPage />);
    expect(await screen.findByText("Writing notes 50%")).toBeTruthy();
    expect(screen.getByText(/Speaker labels failed\./)).toBeTruthy();
    expect(await screen.findByText("Writing notes…")).toBeTruthy();
  });

  it("asks for the access token when the server requires it", async () => {
    routes["GET /api/meetings/m1"] = { status: 401, body: { detail: "Sign in required." } };
    routes["POST /api/session"] = { status: 204 };
    render(<MeetingPage />);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Access token"), "secret-token");
    routes["GET /api/meetings/m1"] = { body: DETAIL };
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Weekly sync" })).toBeTruthy();
    expect(JSON.parse(String(calls.find((c) => c.url === "/api/session")?.init?.body))).toEqual({ token: "secret-token" });
  });

  it("searches inside the transcript, by text or speaker", async () => {
    render(<MeetingPage />);
    const user = userEvent.setup();
    const search = await screen.findByLabelText("Search transcript");
    const shown = () => within(screen.getByRole("list", { name: "Transcript" })).getAllByRole("listitem").map((li) => li.id);
    await user.type(search, "BUG");
    expect(shown()).toEqual(["segment-b"]);
    await user.clear(search);
    await user.type(search, "asha");
    expect(shown()).toEqual(["segment-a"]);
    await user.type(search, "zzz");
    expect(screen.getByText("No lines match “ashazzz”.")).toBeTruthy();
  });

  it("downloads the transcript with its notes", async () => {
    const blobs: Blob[] = [];
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: (blob: Blob) => (blobs.push(blob), "blob:x"), revokeObjectURL: vi.fn() }));
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("Weekly sync.md");
    });
    render(<MeetingPage />);
    await screen.findByText("Release planning.");
    await userEvent.setup().click(screen.getByRole("button", { name: ".md" }));
    expect(clicked).toHaveBeenCalledOnce();
    const text = await blobs[0].text();
    expect(text).toContain("# Weekly sync");
    expect(text).toContain("- [ ] Check the bug");
    expect(text).toContain("- **When do we ship?**  \n  On Friday.");
    expect(text).toContain("[0:00] Asha: We ship on Friday.");
    expect(text).toContain("[1:05] Speaker unclear: Who checks the bug?");
    clicked.mockRestore();
  });

  it("renames a speaker, and an empty name restores the label", async () => {
    const TRANSCRIPT_NOW = structuredClone(TRANSCRIPT);
    routes["PUT /api/meetings/m1/speakers/s1"] = (init) => {
      const name = JSON.parse(String(init?.body)).display_name;
      TRANSCRIPT_NOW.speakers = [{ id: "s1", label: "Speaker 1", display_name: name }];
      return { body: TRANSCRIPT_NOW.speakers[0] };
    };
    routes["GET /api/meetings/m1/transcript"] = () => ({ body: TRANSCRIPT_NOW });
    render(<MeetingPage />);
    const user = userEvent.setup();
    const field = await screen.findByLabelText("Speaker 1");
    await user.clear(field);
    await user.type(field, "Ravi{Enter}");
    expect(await screen.findByText("Ravi")).toBeTruthy(); // the transcript was reloaded
    await user.clear(screen.getByLabelText("Speaker 1"));
    await user.tab();
    await waitFor(() => expect(TRANSCRIPT_NOW.speakers[0].display_name).toBeNull());
    const puts = calls.filter((c) => c.init?.method === "PUT").map((c) => JSON.parse(String(c.init?.body)));
    expect(puts).toEqual([{ display_name: "Ravi" }, { display_name: null }]);
  });

  it("asks about the meeting, shows the history, and links answers to their source", async () => {
    const asked = (id: string, question: string, answer: string, found: boolean, segment_ids: string[]) => ({
      id,
      question,
      answer,
      found,
      segment_ids,
      model: "qwen3:4b",
      created_at: "",
    });
    let answer!: (reply: Reply) => void;
    routes["GET /api/meetings/m1/questions"] = { body: [asked("q1", "What did we decide?", "To ship on Friday.", true, ["a"])] };
    routes["POST /api/meetings/m1/questions"] = { status: 201, body: null };
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
      init?.method === "POST" && url.endsWith("/questions")
        ? new Promise<Response>((resolve) => {
            calls.push({ url, init });
            answer = ({ status = 201, body }) => resolve(new Response(JSON.stringify(body), { status }));
          })
        : realFetch(url, init),
    );
    render(<MeetingPage />);
    const chat = await screen.findByRole("list", { name: "Questions about this meeting" });
    expect(within(chat).getByText("What did we decide?")).toBeTruthy();

    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();
    await user.click(within(chat).getByRole("button", { name: "Source" }));
    expect(document.getElementById("segment-a")?.className).toContain("cited");

    await user.type(screen.getByLabelText("Ask about this meeting"), "What is the budget?");
    await user.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText("Reading the transcript…")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Ask" }) as HTMLButtonElement).disabled).toBe(true);
    answer({ body: asked("q2", "What is the budget?", "The transcript does not answer this.", false, []) });
    expect(await screen.findByText("The transcript does not answer this.")).toBeTruthy();
    expect(screen.queryByText("Reading the transcript…")).toBeNull();
    expect((screen.getByLabelText("Ask about this meeting") as HTMLInputElement).value).toBe("");
    expect(JSON.parse(String(calls.at(-1)?.init?.body))).toEqual({ question: "What is the budget?" });

    await user.type(screen.getByLabelText("Ask about this meeting"), "Why?");
    await user.click(screen.getByRole("button", { name: "Ask" }));
    answer({ status: 503, body: { detail: "Ollama is not running. Start it and try again." } });
    expect((await screen.findByText("Ollama is not running. Start it and try again.")).textContent).toBeTruthy();
    expect((screen.getByLabelText("Ask about this meeting") as HTMLInputElement).value).toBe("Why?"); // kept to retry
  });

  it("reprocesses on request", async () => {
    routes["POST /api/meetings/m1/reprocess"] = { body: { ...MEETING, status: "processing" } };
    render(<MeetingPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Process again" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/meetings/m1/reprocess")).toBe(true));
  });
});

describe("glossary", () => {
  it("adds a term with its misrecognitions, shows refusals, and removes it", async () => {
    const stored: VocabularyTerm[] = [];
    routes = {
      "GET /api/vocabulary": () => ({ body: stored }),
      "POST /api/vocabulary": (init) => {
        const body = JSON.parse(String(init?.body));
        if (stored.some((t) => t.term.toLowerCase() === body.term.toLowerCase())) return { status: 409, body: { detail: "This term already exists." } };
        stored.push({ ...body, id: "t1", created_at: "" });
        return { status: 201, body: stored[0] };
      },
      "DELETE /api/vocabulary/t1": () => (stored.pop(), { status: 204 }),
    };
    render(<GlossaryPage />);
    expect(await screen.findByText("No terms yet.")).toBeTruthy();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Term"), " Vinxa ");
    await user.type(screen.getByLabelText("Heard as (comma separated)"), "vinksa, , vin xa");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("vinksa, vin xa")).toBeTruthy();
    expect(JSON.parse(String(calls.find((c) => c.init?.method === "POST")?.init?.body))).toEqual({
      term: "Vinxa",
      category: "product",
      variants: ["vinksa", "vin xa"],
    });

    await user.type(screen.getByLabelText("Term"), "VINXA");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect((await screen.findByRole("alert")).textContent).toBe("This term already exists.");
    expect((screen.getByLabelText("Term") as HTMLInputElement).value).toBe("VINXA"); // kept to fix

    await user.click(screen.getByRole("button", { name: "Remove Vinxa" }));
    expect(await screen.findByText("No terms yet.")).toBeTruthy();
  });
});

describe("history", () => {
  it("searches, filters and sorts through the API", async () => {
    routes = { "GET /api/meetings": { body: { items: [MEETING], total: 1 } } };
    render(<MeetingsPage />);
    await screen.findByText("Weekly sync");
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Search titles"), "sync");
    await user.selectOptions(screen.getByLabelText("Status"), "failed");
    await user.selectOptions(screen.getByLabelText("Sort"), "longest");
    await waitFor(() =>
      expect(calls.at(-1)?.url).toBe("/api/meetings?q=sync&status=failed&sort=longest&limit=20&offset=0"),
    );
  });
});
