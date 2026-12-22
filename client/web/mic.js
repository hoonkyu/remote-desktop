class Microphone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Int16Array(480);
    this.count = 0;
    this.phase = 0;
    this.sum = 0;
    this.n = 0;
  }
  process(inputs) {
    const data = inputs[0]?.[0];
    if (!data) return true;
    for (const v of data) {
      this.sum += v;
      this.n++;
      this.phase += 24000;
      if (this.phase < sampleRate) continue;
      this.phase -= sampleRate;
      this.buf[this.count++] = Math.max(-1, Math.min(1, this.sum / this.n)) * 32767;
      this.sum = this.n = 0;
      if (this.count === 480) {
        this.port.postMessage(this.buf);
        this.count = 0;
      }
    }
    return true;
  }
}
registerProcessor('rd-microphone', Microphone);
