const RATE = 16000;
const BLOCK = 1600;
const USER_PAUSE = 2;
const MAX_BUFFERED_BLOCKS = 5 * 60 * 10; // five minutes of audio while disconnected

const $ = (id) => document.getElementById(id);

const state = {
  meetingId: location.hash.slice(1) || null,
  meetingStatus: null,
  startedAt: null, // local clock time of sample zero
  socket: null,
  revision: 0,
  segments: new Map(), // id -> segment; PostgreSQL is the source of truth
  speakers: new Map(), // id -> name, filled only by the final transcript
  source: "live",
  audio: null, // { context, stream } while the microphone is open
  starting: false,
  attached: false, // the server accepted this connection as the audio source
  resuming: false, // continuing a recording this window did not start
  paused: false,
  pausedSince: 0,
  pendingFlags: 0,
  nextOffset: 0,
  sequence: 0,
  unsent: [], // blocks not yet acknowledged: { offset, flags, pcm }
  retryMs: 500,
};

// Server

async function request(path, options = {}) {
  const response = await fetch(path, options);
  if (response.status === 401) $("sign-in").hidden = false;
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `Request failed (${response.status}).`);
  }
  return response.status === 204 ? null : response.json();
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const url = `${scheme}://${location.host}/ws/meetings/${state.meetingId}?after=${state.revision}`;
  const socket = new WebSocket(url);
  state.socket = socket;
  state.attached = false;
  $("connection").textContent = "connecting";
  socket.onopen = () => {
    state.retryMs = 500;
    if (state.audio) command("recording.start");
  };
  socket.onmessage = ({ data }) => onEvent(JSON.parse(data));
  socket.onclose = ({ code }) => {
    if (socket !== state.socket) return;
    state.attached = false;
    if (code === 4404) return end("This meeting no longer exists.");
    if (code === 4409) return end("Another window is now recording this meeting.");
    $("connection").textContent = "reconnecting";
    render();
    request(`/api/meetings/${state.meetingId}`).catch(() => {}); // shows the sign-in form if needed
    setTimeout(connect, state.retryMs);
    state.retryMs = Math.min(state.retryMs * 2, 8000);
  };
}

function end(message) {
  closeMicrophone();
  $("connection").textContent = "closed";
  showError(message);
  render();
}

function command(type) {
  state.socket.send(JSON.stringify({ type }));
}

function onEvent({ type, seq, payload, error }) {
  switch (type) {
    case "audio.ack":
      return onAck(payload.next_sample_offset);
    case "connection.status":
      $("connection").textContent = "connected";
      $("transcription").textContent = payload.transcription.detail ?? payload.transcription.state;
      state.meetingStatus = payload.meeting_status;
      if (payload.elapsed_samples) state.startedAt = Date.now() - (payload.elapsed_samples / RATE) * 1000;
      return render();
    case "recording.started":
      state.meetingStatus = "recording";
      return render();
    case "recording.stopped":
      state.meetingStatus = payload.status;
      closeMicrophone();
      return render();
    case "processing.progress":
      $("transcription").textContent = `final transcript: ${payload.step ?? "queued"} ${payload.progress}%`;
      return;
    case "processing.completed":
    case "processing.failed":
      state.meetingStatus = payload.status;
      return render();
    case "transcript.partial":
    case "transcript.final": {
      state.revision = Math.max(state.revision, seq);
      const known = state.segments.get(payload.id);
      if (!known || payload.revision > known.revision) state.segments.set(payload.id, payload);
      return renderSegment(payload.id);
    }
    case "transcript.updated":
      return reload();
    case "error":
      showError(error.message);
      if (error.retryable) return void setTimeout(() => state.audio && command("recording.start"), 1000);
      if (!state.attached) closeMicrophone();
      return render();
  }
}

async function reload() {
  const transcript = await request(`/api/meetings/${state.meetingId}/transcript`);
  state.segments = new Map(transcript.segments.map((segment) => [segment.id, segment]));
  state.speakers = new Map(transcript.speakers.map((s) => [s.id, s.display_name ?? s.label]));
  state.source = transcript.source;
  state.revision = transcript.revision;
  $("transcript").replaceChildren();
  for (const id of state.segments.keys()) renderSegment(id);
}

// Audio

async function start() {
  state.starting = true;
  state.resuming = state.meetingStatus === "recording";
  state.nextOffset = 0;
  showError("");
  render();
  try {
    await openMicrophone();
    if (!state.meetingId) {
      const title = `Meeting ${new Date().toLocaleString()}`;
      const meeting = await request("/api/meetings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title }),
      });
      state.meetingId = meeting.id;
      history.replaceState(null, "", `#${meeting.id}`);
      connect();
    } else if (state.socket?.readyState === WebSocket.OPEN) {
      command("recording.start");
    }
  } catch (error) {
    closeMicrophone();
    showError(error.name === "NotAllowedError" ? "Microphone access was refused." : error.message);
  }
  state.starting = false;
  render();
}

async function openMicrophone() {
  if (!navigator.mediaDevices) throw new Error("The browser allows the microphone only on localhost or HTTPS.");
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
  const context = new AudioContext({ sampleRate: RATE });
  state.audio = { context, stream };
  await context.audioWorklet.addModule("recorder-worklet.js");
  const recorder = new AudioWorkletNode(context, "recorder", { channelCount: 1, channelCountMode: "explicit" });
  recorder.port.onmessage = ({ data }) => onBlock(new Int16Array(data));
  context.createMediaStreamSource(stream).connect(recorder);
  stream.getAudioTracks()[0].onended = () => {
    closeMicrophone();
    showError("The microphone was disconnected. Resume when it is back.");
    render();
  };
}

function closeMicrophone() {
  if (!state.audio) return;
  for (const track of state.audio.stream.getTracks()) track.stop();
  state.audio.context.close();
  state.audio = null;
  state.attached = false;
  state.paused = false;
  state.unsent = [];
}

function onBlock(pcm) {
  if (!state.audio || state.paused) return;
  $("level").value = Math.max(...pcm) / 32768;
  const block = { offset: state.nextOffset, flags: state.pendingFlags, pcm };
  state.pendingFlags = 0;
  state.nextOffset += pcm.length;
  state.unsent.push(block);
  if (state.unsent.length > MAX_BUFFERED_BLOCKS) state.unsent.shift(); // becomes a marked gap
  if (state.attached) sendBlock(block);
}

function sendBlock({ offset, flags, pcm }) {
  const frame = new ArrayBuffer(24 + pcm.byteLength);
  const view = new DataView(frame);
  view.setUint8(0, 1);
  view.setUint8(1, 1);
  view.setUint16(2, flags, true);
  view.setUint32(4, state.sequence++ >>> 0, true);
  view.setBigUint64(8, BigInt(offset), true);
  view.setBigUint64(16, BigInt(Math.round(performance.now() * 1000)), true);
  new Int16Array(frame, 24).set(pcm);
  state.socket.send(frame);
}

function onAck(serverOffset) {
  if (!state.attached) {
    state.attached = true;
    if (state.resuming) {
      // Audio since the last stored sample was never captured: continue at the present time.
      const elapsed = Math.round(((Date.now() - state.startedAt) / 1000) * RATE);
      const captured = state.unsent.length * BLOCK;
      const shift = Math.max(serverOffset, elapsed - captured) - (state.nextOffset - captured);
      for (const block of state.unsent) block.offset += shift;
      state.nextOffset += shift;
      state.resuming = false;
    }
    state.unsent = state.unsent.filter(({ offset }) => offset + BLOCK > serverOffset);
    state.unsent.forEach(sendBlock);
    return render();
  }
  while (state.unsent.length && state.unsent[0].offset + BLOCK <= serverOffset) state.unsent.shift();
}

function togglePause() {
  state.paused = !state.paused;
  if (state.paused) {
    state.pausedSince = performance.now();
  } else {
    state.nextOffset += Math.round(((performance.now() - state.pausedSince) / 1000) * RATE);
    state.pendingFlags = USER_PAUSE;
  }
  render();
}

async function stop() {
  try {
    if (state.attached) command("recording.stop");
    else if (state.audio) showError("Reconnecting: some audio is not saved yet. Try again in a moment.");
    else await request(`/api/meetings/${state.meetingId}/stop`, { method: "POST" });
  } catch (error) {
    showError(error.message);
  }
}

// Display

function showError(message) {
  $("alert").textContent = message;
}

function render() {
  const recording = state.meetingStatus === "recording";
  const capturing = Boolean(state.audio);
  $("start").hidden = capturing || (state.meetingStatus && !["created", "recording"].includes(state.meetingStatus));
  $("start").disabled = state.starting;
  $("start").textContent = recording ? "Resume recording" : "Start recording";
  $("pause").hidden = !capturing || !state.attached;
  $("pause").textContent = state.paused ? "Continue" : "Pause";
  $("stop").hidden = !recording;
  $("level").hidden = !capturing;
  $("recording").textContent = capturing
    ? state.paused ? "Paused" : "● Recording"
    : recording ? "Recording is open, but this window's microphone is off" : state.meetingStatus ?? "";
}

function clock(ms) {
  if (state.startedAt) return new Date(state.startedAt + ms).toLocaleTimeString();
  return new Date(ms).toISOString().slice(11, 19);
}

function speakerName(segment) {
  if (segment.speaker_id) return state.speakers.get(segment.speaker_id) ?? "Speaker";
  if (state.source === "live") return "Speaker pending";
  return state.speakers.size ? "Speaker unclear" : ""; // empty: speaker labels are turned off
}

function renderSegment(id) {
  const segment = state.segments.get(id);
  let item = document.getElementById(`segment-${id}`);
  if (!item) {
    item = document.createElement("li");
    item.id = `segment-${id}`;
    item.dataset.seq = segment.seq;
    item.append(document.createElement("time"), document.createElement("span"));
    const after = [...$("transcript").children].find((other) => Number(other.dataset.seq) > segment.seq);
    $("transcript").insertBefore(item, after ?? null);
  }
  const [time, text] = item.children;
  const speaker = speakerName(segment);
  time.textContent = `[${clock(segment.start_ms)}]${speaker ? ` ${speaker}:` : ""}`;
  text.textContent = segment.normalized_text ?? segment.asr_text;
  text.className = segment.status;
  item.hidden = !text.textContent;
}

setInterval(() => {
  if (state.startedAt && state.meetingStatus === "recording") {
    $("elapsed").textContent = new Date(Date.now() - state.startedAt).toISOString().slice(11, 19);
  }
}, 500);

$("start").onclick = start;
$("pause").onclick = togglePause;
$("stop").onclick = stop;
$("sign-in").onsubmit = async (event) => {
  event.preventDefault();
  try {
    await request("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: $("token").value }),
    });
    $("sign-in").hidden = true;
    showError("");
  } catch (error) {
    showError(error.message);
  }
};
window.addEventListener("hashchange", () => location.reload());

render();
if (state.meetingId) connect();
