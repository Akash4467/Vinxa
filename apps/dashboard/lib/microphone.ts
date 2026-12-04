import { BLOCK, SAMPLE_RATE } from "@/lib/frames";
import type { Microphone, OpenMicrophone } from "@/lib/session";

function requireMediaDevices(): MediaDevices {
  if (!navigator.mediaDevices) throw new Error("The browser allows the microphone only on localhost or HTTPS.");
  return navigator.mediaDevices;
}

type OnBlock = (pcm: Int16Array, channels: 1 | 2) => void;

/** Versioned so a cached older worklet is never used with newer page code; bump when it changes. */
const WORKLET = "/recorder-worklet.js?v=2";

/**
 * Computer audio is taken as it is: voice processing meant for a microphone (noise suppression,
 * echo cancellation, gain control) would distort the other people's voices.
 */
export const COMPUTER_AUDIO: MediaTrackConstraints = {
  echoCancellation: false,
  noiseSuppression: false,
  autoGainControl: false,
};

const microphoneStream = () => requireMediaDevices().getUserMedia({ audio: { channelCount: 1 } });

/**
 * Records the given streams, resampled by the browser to 16 kHz, in 100 ms blocks. One stream gives
 * mono blocks; two give interleaved two-channel blocks, the first stream left and the second right.
 * `onEnded` fires when any of them ends (microphone unplugged, capture revoked).
 */
async function openStreams(streams: MediaStream[], onBlock: OnBlock, onEnded: () => void): Promise<Microphone> {
  const channels = streams.length === 2 ? 2 : 1;
  const context = new AudioContext({ sampleRate: SAMPLE_RATE });
  const microphone: Microphone = {
    close() {
      for (const track of streams.flatMap((stream) => stream.getTracks())) track.stop();
      void context.close();
    },
  };
  try {
    await context.audioWorklet.addModule(WORKLET);
    const recorder = new AudioWorkletNode(context, "recorder", {
      channelCount: channels,
      channelCountMode: "explicit",
      processorOptions: { channels },
    });
    recorder.port.onmessage = ({ data }) => {
      const pcm = new Int16Array(data as ArrayBuffer);
      if (pcm.length !== BLOCK * channels) {
        // An out-of-date worklet would interleave wrongly; stop rather than store damaged audio.
        console.error("Recorder worklet does not match the page; reload the page.");
        microphone.close();
        onEnded();
        return;
      }
      onBlock(pcm, channels);
    };
    // Each merger input is folded to mono, so a stereo computer stream still fills one channel.
    const merger = channels === 2 ? context.createChannelMerger(2) : null;
    streams.forEach((stream, index) => {
      const source = context.createMediaStreamSource(stream);
      if (merger) source.connect(merger, 0, index);
      else source.connect(recorder);
      for (const track of stream.getAudioTracks()) track.onended = onEnded;
    });
    merger?.connect(recorder);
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
 * Microphone plus everything the computer plays (any meeting app), as two channels so they can be
 * told apart later; the server mixes them for transcription. Only the desktop app can do this
 * without a screen picker: it answers getDisplayMedia with Windows loopback audio.
 */
export const openMicrophoneAndSystem: OpenMicrophone = async (onBlock, onEnded) => {
  const voice = await microphoneStream();
  let system: MediaStream;
  try {
    system = await requireMediaDevices().getDisplayMedia({ audio: COMPUTER_AUDIO, video: true });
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
