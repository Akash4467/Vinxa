import { api, ApiError } from "@/lib/api";
import { BLOCK, type Block, encodeFrame, Flags, SAMPLE_RATE } from "@/lib/frames";
import { applySegment, emptyTranscript, fromTranscript, type TranscriptState } from "@/lib/transcript";
import type { Job, MeetingStatus, Segment } from "@/lib/types";

const MAX_BUFFERED_BLOCKS = 5 * 60 * 10; // five minutes of audio while disconnected

export type Connection = "idle" | "connecting" | "connected" | "reconnecting" | "closed";

export interface SessionState {
  meetingId: string | null;
  meetingStatus: MeetingStatus | null;
  connection: Connection;
  transcription: string; // live transcription health, from the server
  processing: Job | null; // the final pass, while it runs
  capturing: boolean; // this window's microphone is open
  attached: boolean; // the server accepted this window as the audio source
  starting: boolean;
  paused: boolean;
  level: number; // 0..1, peak of the last block
  startedAt: number | null; // local clock time of sample zero
  error: string;
  needsSignIn: boolean;
  transcript: TranscriptState;
}

export interface Microphone {
  close(): void;
}

/** Opens the microphone and delivers 100 ms blocks of 16 kHz PCM. */
export type OpenMicrophone = (onBlock: (pcm: Int16Array, channels?: 1 | 2) => void, onEnded: () => void) => Promise<Microphone>;

export interface SessionOptions {
  openMicrophone: OpenMicrophone;
  socketUrl: (meetingId: string, afterRevision: number) => string;
  makeSocket?: (url: string) => WebSocket;
  now?: () => number; // wall clock, ms
  monotonic?: () => number; // ms
}

interface ServerEvent {
  type: string;
  seq: number;
  payload: Record<string, unknown>;
  error: { message: string; retryable: boolean } | null;
}

/**
 * One meeting's recording and live transcript, independent of any UI framework.
 * Audio blocks are kept until the server acknowledges them, so a dropped connection loses nothing.
 */
export class RecordingSession {
  private state: SessionState;
  private listeners = new Set<() => void>();
  private socket: WebSocket | null = null;
  private microphone: Microphone | null = null;
  private resuming = false; // continuing a recording this window did not start
  private pausedSince = 0;
  private pendingFlags = 0;
  private nextOffset = 0;
  private sequence = 0;
  private unsent: Block[] = [];
  private retryMs = 500;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  private disposed = false;
  private readonly options: Required<SessionOptions>;

  constructor(meetingId: string | null, options: SessionOptions) {
    this.options = {
      makeSocket: (url) => new WebSocket(url),
      now: () => Date.now(),
      monotonic: () => performance.now(),
      ...options,
    };
    this.state = {
      meetingId,
      meetingStatus: null,
      connection: "idle",
      transcription: "idle",
      processing: null,
      capturing: false,
      attached: false,
      starting: false,
      paused: false,
      level: 0,
      startedAt: null,
      error: "",
      needsSignIn: false,
      transcript: emptyTranscript(),
    };
    if (meetingId) this.connect();
  }

  // For React's useSyncExternalStore: a new object after every change.
  readonly subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };
  readonly snapshot = () => this.state;

  /** `language` (ISO code) applies only when this starts a new meeting; empty means detect it. */
  async start(title: string, language = ""): Promise<void> {
    this.update({ starting: true, error: "" });
    this.resuming = this.state.meetingStatus === "recording";
    this.nextOffset = 0;
    try {
      this.microphone = await this.options.openMicrophone(
        (pcm, channels) => this.onBlock(pcm, channels),
        () => this.closeMicrophone("The microphone was disconnected. Resume when it is back."),
      );
      this.update({ capturing: true });
      if (!this.state.meetingId) {
        const meeting = await api.create(title, language || undefined);
        this.update({ meetingId: meeting.id, meetingStatus: meeting.status });
        this.connect();
      } else if (this.socket?.readyState === WebSocket.OPEN) {
        this.command("recording.start");
      }
    } catch (error) {
      this.closeMicrophone(describe(error));
    }
    this.update({ starting: false });
  }

  togglePause(): void {
    const paused = !this.state.paused;
    if (paused) {
      this.pausedSince = this.options.monotonic();
    } else {
      this.nextOffset += Math.round(((this.options.monotonic() - this.pausedSince) / 1000) * SAMPLE_RATE);
      this.pendingFlags = Flags.USER_PAUSE;
    }
    this.update({ paused });
  }

  async stop(): Promise<void> {
    try {
      if (this.state.attached) this.command("recording.stop");
      else if (this.microphone) this.update({ error: "Reconnecting: some audio is not saved yet. Try again in a moment." });
      else if (this.state.meetingId) await api.stop(this.state.meetingId);
    } catch (error) {
      this.update({ error: describe(error) });
    }
  }

  dispose(): void {
    this.disposed = true;
    clearTimeout(this.retryTimer);
    this.closeMicrophone();
    this.socket?.close();
    this.listeners.clear();
  }

  private connect(): void {
    const { meetingId, transcript } = this.state;
    if (!meetingId || this.disposed) return;
    const socket = this.options.makeSocket(this.options.socketUrl(meetingId, transcript.revision));
    this.socket = socket;
    this.update({ attached: false, connection: "connecting" });
    socket.binaryType = "arraybuffer";
    socket.onopen = () => {
      this.retryMs = 500;
      if (this.microphone) this.command("recording.start");
    };
    socket.onmessage = ({ data }) => this.onEvent(JSON.parse(data as string) as ServerEvent);
    socket.onclose = ({ code }) => {
      if (socket !== this.socket || this.disposed) return;
      this.update({ attached: false });
      if (code === 4404) return this.end("This meeting no longer exists.");
      if (code === 4409) return this.end("Another window is now recording this meeting.");
      this.update({ connection: "reconnecting" });
      api.meeting(meetingId).catch((error) => this.onRequestError(error)); // reveals a needed sign-in
      this.retryTimer = setTimeout(() => this.connect(), this.retryMs);
      this.retryMs = Math.min(this.retryMs * 2, 8000);
    };
  }

  private end(message: string): void {
    this.closeMicrophone(message);
    this.update({ connection: "closed" });
  }

  private command(type: string): void {
    this.socket?.send(JSON.stringify({ type }));
  }

  private onEvent({ type, seq, payload, error }: ServerEvent): void {
    switch (type) {
      case "audio.ack":
        return this.onAck(payload.next_sample_offset as number);
      case "connection.status": {
        const transcription = payload.transcription as { state: string; detail: string | null };
        const elapsed = payload.elapsed_samples as number;
        return this.update({
          connection: "connected",
          transcription: transcription.detail ?? transcription.state,
          meetingStatus: payload.meeting_status as MeetingStatus,
          ...(elapsed ? { startedAt: this.options.now() - (elapsed / SAMPLE_RATE) * 1000 } : {}),
        });
      }
      case "recording.started":
        return this.update({ meetingStatus: "recording" });
      case "recording.stopped":
        this.closeMicrophone();
        return this.update({ meetingStatus: payload.status as MeetingStatus });
      case "processing.progress":
        return this.update({ processing: payload as unknown as Job });
      case "processing.completed":
      case "processing.failed":
        return this.update({ meetingStatus: payload.status as MeetingStatus, processing: null });
      case "transcript.partial":
      case "transcript.final":
        return this.update({ transcript: applySegment(this.state.transcript, payload as unknown as Segment, seq) });
      case "transcript.updated":
        return void this.reload();
      case "error":
        if (!error) return;
        this.update({ error: error.message });
        if (error.retryable) {
          setTimeout(() => this.microphone && this.command("recording.start"), 1000);
        } else if (!this.state.attached) {
          this.closeMicrophone(error.message);
        }
    }
  }

  private async reload(): Promise<void> {
    if (!this.state.meetingId) return;
    try {
      this.update({ transcript: fromTranscript(await api.transcript(this.state.meetingId)) });
    } catch (error) {
      this.onRequestError(error);
    }
  }

  private onBlock(pcm: Int16Array, channels: 1 | 2 = 1): void {
    if (!this.microphone || this.state.paused) return;
    let peak = 0;
    for (const sample of pcm) peak = Math.max(peak, Math.abs(sample));
    const block: Block = { offset: this.nextOffset, flags: this.pendingFlags, pcm, channels };
    this.pendingFlags = 0;
    this.nextOffset += pcm.length / channels; // offsets count samples per channel
    this.unsent.push(block);
    if (this.unsent.length > MAX_BUFFERED_BLOCKS) this.unsent.shift(); // becomes a marked gap
    if (this.state.attached) this.send(block);
    this.update({ level: peak / 32768 });
  }

  private send(block: Block): void {
    this.socket?.send(encodeFrame(block, this.sequence++, this.options.monotonic() * 1000));
  }

  private onAck(serverOffset: number): void {
    if (this.state.attached) {
      while (this.unsent.length && this.unsent[0].offset + BLOCK <= serverOffset) this.unsent.shift();
      return;
    }
    if (this.resuming && this.state.startedAt !== null) {
      // Audio since the last stored sample was never captured: continue at the present time.
      const elapsed = Math.round(((this.options.now() - this.state.startedAt) / 1000) * SAMPLE_RATE);
      const captured = this.unsent.length * BLOCK;
      const shift = Math.max(serverOffset, elapsed - captured) - (this.nextOffset - captured);
      for (const block of this.unsent) block.offset += shift;
      this.nextOffset += shift;
    }
    this.resuming = false;
    this.unsent = this.unsent.filter(({ offset }) => offset + BLOCK > serverOffset);
    this.update({ attached: true });
    this.unsent.forEach((block) => this.send(block));
  }

  private closeMicrophone(error?: string): void {
    this.microphone?.close();
    this.microphone = null;
    this.unsent = [];
    this.update({ capturing: false, attached: false, paused: false, level: 0, ...(error ? { error } : {}) });
  }

  private onRequestError(error: unknown): void {
    if (error instanceof ApiError && error.status === 401) this.update({ needsSignIn: true });
  }

  private update(change: Partial<SessionState>): void {
    this.state = { ...this.state, ...change };
    for (const listener of this.listeners) listener();
  }
}

function describe(error: unknown): string {
  if (error instanceof DOMException && error.name === "NotAllowedError") return "Microphone access was refused.";
  return error instanceof Error ? error.message : "Something went wrong.";
}
