import { SAMPLE_RATE } from "@/lib/frames";
import type { Microphone, OpenMicrophone } from "@/lib/session";

function requireMediaDevices(): MediaDevices {
  if (!navigator.mediaDevices) throw new Error("The browser allows the microphone only on localhost or HTTPS.");
  return navigator.mediaDevices;
}

const microphoneStream = () => requireMediaDevices().getUserMedia({ audio: { channelCount: 1 } });

/**
 * Mixes the given streams, resampled by the browser to 16 kHz, into one mono track cut into 100 ms
 * blocks. `onEnded` fires when any of them ends (microphone unplugged, capture revoked).
 */
async function openStreams(streams: MediaStream[], onBlock: (pcm: Int16Array) => void, onEnded: () => void): Promise<Microphone> {
  const context = new AudioContext({ sampleRate: SAMPLE_RATE });
  const microphone: Microphone = {
    close() {
      for (const track of streams.flatMap((stream) => stream.getTracks())) track.stop();
      void context.close();
    },
  };
  try {
    await context.audioWorklet.addModule("/recorder-worklet.js");
    const recorder = new AudioWorkletNode(context, "recorder", { channelCount: 1, channelCountMode: "explicit" });
    recorder.port.onmessage = ({ data }) => onBlock(new Int16Array(data as ArrayBuffer));
    for (const stream of streams) {
      context.createMediaStreamSource(stream).connect(recorder); // inputs to one node are summed
      for (const track of stream.getAudioTracks()) track.onended = onEnded;
    }
  } catch (error) {
    microphone.close();
    throw error;
  }
  return microphone;
}

/** The browser microphone only. */
export const openBrowserMicrophone: OpenMicrophone = async (onBlock, onEnded) =>
  openStreams([await microphoneStream()], onBlock, onEnded);

/**
 * Microphone plus everything the computer plays (any meeting app). Only the desktop app can do this
 * without a screen picker: it answers getDisplayMedia with Windows loopback audio.
 */
export const openMicrophoneAndSystem: OpenMicrophone = async (onBlock, onEnded) => {
  const voice = await microphoneStream();
  let system: MediaStream;
  try {
    system = await requireMediaDevices().getDisplayMedia({ audio: true, video: true });
  } catch (error) {
    for (const track of voice.getTracks()) track.stop();
    throw error;
  }
  for (const track of system.getVideoTracks()) track.stop();
  if (system.getAudioTracks().length === 0) {
    for (const track of [...voice.getTracks(), ...system.getTracks()]) track.stop();
    throw new Error("Computer audio could not be captured.");
  }
  return openStreams([voice, system], onBlock, onEnded);
};

export function socketUrl(meetingId: string, afterRevision: number): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/ws/meetings/${meetingId}?after=${afterRevision}`;
}
