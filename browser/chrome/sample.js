// Mono analysis branch only. The original stereo stream plays through unchanged.
class Sample extends AudioWorkletProcessor {
  constructor() {
    super();
    this.port.onmessage = () => {
      this.buffer = new Float32Array(sampleRate * 10);
      this.cursor = 0;
    };
  }
  process(inputs) {
    const mono = inputs[0]?.[0];
    if (!this.buffer || !mono) return true;
    const count = Math.min(mono.length, this.buffer.length - this.cursor);
    this.buffer.set(mono.subarray(0, count), this.cursor);
    this.cursor += count;
    if (this.cursor === this.buffer.length) {
      this.port.postMessage(this.buffer, [this.buffer.buffer]);
      this.buffer = null;
    }
    return true;
  }
}
registerProcessor("sample", Sample);
