// Collects 16-bit PCM into 100 ms blocks: mono, or interleaved channels when
// `processorOptions.channels` is 2 (the desktop app: microphone left, computer audio right).
const BLOCK = 1600;

class Recorder extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.channels = options?.processorOptions?.channels === 2 ? 2 : 1;
    this.block = new Int16Array(BLOCK * this.channels);
    this.filled = 0; // frames
  }

  process([input]) {
    const frames = input?.[0]?.length ?? 0;
    for (let i = 0; i < frames; i++) {
      for (let c = 0; c < this.channels; c++) {
        const sample = input[c]?.[i] ?? 0;
        this.block[this.filled * this.channels + c] = Math.max(-1, Math.min(1, sample)) * 32767;
      }
      if (++this.filled === BLOCK) {
        this.port.postMessage(this.block.buffer, [this.block.buffer]);
        this.block = new Int16Array(BLOCK * this.channels);
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("recorder", Recorder);
