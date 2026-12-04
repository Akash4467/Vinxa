// Binary audio frame, see docs/ARCHITECTURE.md section 5: a 24-byte little-endian header, then 16-bit PCM.

export const SAMPLE_RATE = 16000;
export const BLOCK = 1600; // 100 ms
export const HEADER_BYTES = 24;

export const Flags = { USER_PAUSE: 2 } as const;

export interface Block {
  offset: number; // first sample's position in the recording
  flags: number;
  pcm: Int16Array; // interleaved when there are two channels
  channels?: 1 | 2; // 2: microphone left, computer audio right
}

export function encodeFrame(block: Block, sequence: number, captureMicros: number): ArrayBuffer {
  const frame = new ArrayBuffer(HEADER_BYTES + block.pcm.byteLength);
  const view = new DataView(frame);
  view.setUint8(0, 1); // protocol version
  view.setUint8(1, block.channels === 2 ? 2 : 1); // 1: mono; 2: microphone and computer audio
  view.setUint16(2, block.flags, true);
  view.setUint32(4, sequence >>> 0, true);
  view.setBigUint64(8, BigInt(block.offset), true);
  view.setBigUint64(16, BigInt(Math.round(captureMicros)), true);
  new Int16Array(frame, HEADER_BYTES).set(block.pcm);
  return frame;
}
