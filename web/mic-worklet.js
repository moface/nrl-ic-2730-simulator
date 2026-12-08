class MicFrames extends AudioWorkletProcessor {
  constructor() {
    super();
    this.samples = new Int16Array(100);
    this.used = 0;
    this.session = null;
    this.port.onmessage = ({ data }) => {
      if (data.active) {
        this.session = data.session;
        this.samples = new Int16Array(100);
        this.used = 0;
      } else if (!data.session || this.session === data.session) {
        this.session = null;
        this.used = 0;
      }
    };
  }
  process(inputs) {
    if (!this.session) return true;
    for (const sample of inputs[0]?.[0] || []) {
      this.samples[this.used++] = Math.round(Math.max(-1, Math.min(0.99997, sample)) * 32768);
      if (this.used === this.samples.length) {
        this.port.postMessage({ session: this.session, samples: this.samples });
        if (this.samples.length === 100) this.samples = new Int16Array(400);
        this.used = 0;
      }
    }
    return true;
  }
}
registerProcessor('mic-frames', MicFrames);
