import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "@/lib/api";
import { BLOCK, encodeFrame, Flags, HEADER_BYTES } from "@/lib/frames";
import { RecordingSession } from "@/lib/session";
import type { Meeting, Segment, Transcript } from "@/lib/types";

class FakeSocket {
  readyState = 0;
  binaryType = "blob";
  sent: (string | ArrayBuffer)[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  constructor(readonly url: string) {}
  send(data: string | ArrayBuffer) {
    this.sent.push(data);
  }
  close() {}
  open() {
    this.readyState = WebSocket.OPEN;
    this.onopen?.();
  }
  event(type: string, payload: object = {}, seq = 0) {
    this.onmessage?.({ data: JSON.stringify({ v: 1, type, seq, payload, error: null }) });
  }
  ack(offset: number) {
    this.event("audio.ack", { next_sample_offset: offset });
  }
  drop(code = 1006) {
    this.readyState = WebSocket.CLOSED;
    this.onclose?.({ code });
  }
  commands() {
    return this.sent.filter((item): item is string => typeof item === "string").map((item) => JSON.parse(item).type);
  }
  frames() {
    return this.sent.filter((item): item is ArrayBuffer => item instanceof ArrayBuffer).map(decode);
  }
}

function decode(frame: ArrayBuffer) {
  const view = new DataView(frame);
  return {
    kind: view.getUint8(1),
    flags: view.getUint16(2, true),
    sequence: view.getUint32(4, true),
    offset: Number(view.getBigUint64(8, true)),
    samples: (frame.byteLength - HEADER_BYTES) / 2,
  };
}

const MEETING: Meeting = {
  id: "m1",
  title: "Standup",
  source: "browser",
  status: "created",
  language: null,
  created_at: "",
  started_at: null,
  ended_at: null,
  duration_ms: null,
  revision: 0,
};

function segment(id: string, seq: number, revision: number, text: string, status = "provisional"): Segment {
  return {
    id,
    seq,
    start_ms: seq * 1000,
    end_ms: seq * 1000 + 900,
    status: status as Segment["status"],
    asr_text: text,
    normalized_text: null,
    language: "en",
    avg_logprob: null,
    speaker_id: null,
    revision,
  };
}

let sockets: FakeSocket[];
let onBlock: (pcm: Int16Array, channels?: 1 | 2) => void;
let onEnded: () => void;
let microphoneClosed: number;
let clock: number;

function session(meetingId: string | null = null, open = vi.fn()) {
  return new RecordingSession(meetingId, {
    openMicrophone: async (block, ended) => {
      open();
      onBlock = block;
      onEnded = ended;
      return { close: () => void microphoneClosed++ };
    },
    socketUrl: (id, after) => `ws://test/ws/meetings/${id}?after=${after}`,
    makeSocket: (url) => {
      sockets.push(new FakeSocket(url));
      return sockets.at(-1) as unknown as WebSocket;
    },
    now: () => clock,
    monotonic: () => clock,
  });
}

const block = (value = 1000) => new Int16Array(BLOCK).fill(value);

beforeEach(() => {
  sockets = [];
  microphoneClosed = 0;
  clock = 1_000_000;
  vi.spyOn(api, "create").mockResolvedValue(MEETING);
});
afterEach(() => vi.useRealTimers());

describe("recording", () => {
  it("sends the desktop app's two channels as type 2 frames, offsets counting per channel", async () => {
    const recording = session();
    await recording.start("Call");
    const [socket] = sockets;
    socket.open();
    socket.ack(0);
    const stereo = new Int16Array(2 * BLOCK).fill(500);
    onBlock(stereo, 2);
    onBlock(stereo, 2);
    expect(socket.frames().map((f) => [f.kind, f.offset, f.samples])).toEqual([
      [2, 0, 2 * BLOCK],
      [2, BLOCK, 2 * BLOCK],
    ]);
    recording.dispose();
  });

  it("creates the meeting, buffers audio until the server accepts it, then streams", async () => {
    const recording = session();
    await recording.start("Standup", "hi");
    expect(api.create).toHaveBeenCalledWith("Standup", "hi");
    const [socket] = sockets;
    expect(socket.url).toBe("ws://test/ws/meetings/m1?after=0");

    onBlock(block(16384));
    expect(recording.snapshot().level).toBe(0.5);
    socket.open();
    onBlock(block());
    expect(socket.commands()).toEqual(["recording.start"]);
    expect(socket.frames()).toEqual([]); // nothing is sent before the server accepts this window

    socket.ack(0);
    onBlock(block());
    expect(recording.snapshot().attached).toBe(true);
    expect(socket.frames().map((f) => [f.offset, f.sequence, f.samples])).toEqual([
      [0, 0, BLOCK],
      [BLOCK, 1, BLOCK],
      [2 * BLOCK, 2, BLOCK],
    ]);
  });

  it("resends only unacknowledged audio after a reconnect", async () => {
    vi.useFakeTimers();
    const recording = session();
    await recording.start("Standup");
    sockets[0].open();
    sockets[0].ack(0);
    for (let i = 0; i < 4; i++) onBlock(block());
    sockets[0].ack(2 * BLOCK); // the server stored the first two blocks
    vi.spyOn(api, "meeting").mockResolvedValue({} as never);

    sockets[0].drop();
    expect(recording.snapshot().connection).toBe("reconnecting");
    onBlock(block()); // spoken while disconnected
    vi.advanceTimersByTime(500);
    const second = sockets[1];
    second.open();
    second.ack(3 * BLOCK); // the third block arrived before the drop
    expect(second.commands()).toEqual(["recording.start"]);
    expect(second.frames().map((f) => f.offset)).toEqual([3 * BLOCK, 4 * BLOCK]);
    recording.dispose();
  });

  it("stops for good when another window takes over", async () => {
    const recording = session();
    await recording.start("Standup");
    sockets[0].open();
    sockets[0].drop(4409);
    const state = recording.snapshot();
    expect([state.connection, state.capturing, state.error]).toEqual([
      "closed",
      false,
      "Another window is now recording this meeting.",
    ]);
    expect(microphoneClosed).toBe(1);
    expect(sockets).toHaveLength(1);
  });

  it("marks the gap left by a pause and keeps time running", async () => {
    const recording = session();
    await recording.start("Standup");
    sockets[0].open();
    sockets[0].ack(0);
    onBlock(block());
    recording.togglePause();
    clock += 2000;
    onBlock(block()); // ignored while paused
    recording.togglePause();
    onBlock(block());
    onBlock(block());
    expect(sockets[0].frames().map((f) => [f.offset, f.flags])).toEqual([
      [0, 0],
      [BLOCK + 32000, Flags.USER_PAUSE],
      [2 * BLOCK + 32000, 0],
    ]);
  });

  it("resuming in a new window continues at the present time", async () => {
    const recording = session("m1");
    const [socket] = sockets;
    socket.open();
    // The recording began 10 s ago; the server stored 6 s of it.
    socket.event("connection.status", {
      meeting_status: "recording",
      elapsed_samples: 160000,
      transcription: { state: "ok", detail: null },
    });
    await recording.start("unused");
    expect(api.create).not.toHaveBeenCalled();
    onBlock(block());
    socket.ack(96000);
    expect(socket.frames().map((f) => f.offset)).toEqual([160000 - BLOCK]);
  });

  it("explains a refused microphone and creates nothing", async () => {
    const recording = new RecordingSession(null, {
      openMicrophone: async () => {
        throw new DOMException("denied", "NotAllowedError");
      },
      socketUrl: () => "",
    });
    await recording.start("Standup");
    expect(recording.snapshot().error).toBe("Microphone access was refused.");
    expect(recording.snapshot().capturing).toBe(false);
    expect(api.create).not.toHaveBeenCalled();
  });

  it("reports a disconnected microphone", async () => {
    const recording = session();
    await recording.start("Standup");
    onEnded();
    expect(recording.snapshot().capturing).toBe(false);
    expect(recording.snapshot().error).toMatch(/microphone was disconnected/);
  });

  it("asks for sign-in when the server needs it", async () => {
    vi.useFakeTimers();
    const recording = session("m1");
    vi.spyOn(api, "meeting").mockRejectedValue(new ApiError("Sign in.", 401));
    sockets[0].drop();
    await vi.waitFor(() => expect(recording.snapshot().needsSignIn).toBe(true));
    recording.dispose();
  });
});

describe("live transcript", () => {
  it("keeps the newest revision of each segment, whatever order events arrive in", () => {
    const recording = session("m1");
    const [socket] = sockets;
    socket.event("transcript.partial", segment("a", 0, 3, "hello wor"), 3);
    socket.event("transcript.final", segment("a", 0, 5, "hello world", "final"), 5);
    socket.event("transcript.partial", segment("a", 0, 4, "hello wo"), 4); // late replay
    socket.event("transcript.partial", segment("b", 1, 6, "next"), 6);
    const { transcript } = recording.snapshot();
    expect([...transcript.segments.values()].map((s) => s.asr_text)).toEqual(["hello world", "next"]);
    expect(transcript.revision).toBe(6);
  });

  it("reloads when the final transcript replaces the live one", async () => {
    const final: Transcript = {
      meeting_id: "m1",
      revision: 9,
      source: "final",
      segments: [{ ...segment("f", 0, 9, "final words", "final"), speaker_id: "s1" }],
      speakers: [{ id: "s1", label: "Speaker 1", display_name: null }],
      silences: [],
    };
    vi.spyOn(api, "transcript").mockResolvedValue(final);
    const recording = session("m1");
    sockets[0].event("transcript.partial", segment("a", 0, 3, "live words"), 3);
    sockets[0].event("transcript.updated", {}, 9);
    await vi.waitFor(() => expect(recording.snapshot().transcript.source).toBe("final"));
    const { transcript } = recording.snapshot();
    expect([...transcript.segments.keys()]).toEqual(["f"]);
    expect(transcript.speakers.get("s1")).toBe("Speaker 1");
  });

  it("tracks the final pass and the meeting status", () => {
    const recording = session("m1");
    const job = { id: "j", kind: "transcribe", status: "running", step: "transcribing", progress: 40 };
    sockets[0].event("recording.stopped", { status: "processing" });
    sockets[0].event("processing.progress", job);
    expect(recording.snapshot().processing?.progress).toBe(40);
    sockets[0].event("processing.completed", { status: "completed" });
    expect([recording.snapshot().meetingStatus, recording.snapshot().processing]).toEqual(["completed", null]);
  });
});

describe("frames", () => {
  it("mark two-channel frames as type 2", () => {
    const pcm = new Int16Array([1, 2, 3, 4]);
    const view = new DataView(encodeFrame({ offset: 0, flags: 0, pcm, channels: 2 }, 0, 0));
    expect(view.getUint8(1)).toBe(2);
    expect(Array.from(new Int16Array(view.buffer, HEADER_BYTES))).toEqual([1, 2, 3, 4]);
  });

  it("follow the audio frame header", () => {
    const pcm = new Int16Array([1, -2, 32767]);
    const view = new DataView(encodeFrame({ offset: 2 ** 40, flags: 2, pcm }, 2 ** 32 + 5, 1_500_000.4));
    expect([view.getUint8(0), view.getUint8(1), view.getUint16(2, true), view.getUint32(4, true)]).toEqual([1, 1, 2, 5]);
    expect(view.getBigUint64(8, true)).toBe(BigInt(2 ** 40));
    expect(view.getBigUint64(16, true)).toBe(1_500_000n);
    expect(Array.from(new Int16Array(view.buffer, HEADER_BYTES))).toEqual([1, -2, 32767]);
  });
});
