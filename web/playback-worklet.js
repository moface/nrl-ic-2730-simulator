// One continuous 8 kHz PCM source. The audio context resamples the output bus
// continuously, rather than restarting a resampler for every network packet.
class NrlPlayback extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ring = new Float32Array(4096);
    this.clear();
    this.port.onmessage = ({ data }) => {
      if (data.reset) { this.clear(); return; }
      const pcm = data.pcm;
      if (!pcm?.length) return;
      if (this.count + pcm.length > 2000) this.clear();
      if (!this.count && this.wait < 0) this.wait = 600;
      for (const sample of pcm) {
        this.ring[this.write] = sample / 32768;
        this.write = (this.write + 1) % this.ring.length;
        this.count++;
      }
    };
  }
  clear() { this.read = this.write = this.count = 0; this.wait = -1; }
  process(_inputs, outputs) {
    const output = outputs[0]?.[0];
    if (!output) return true;
    output.fill(0);
    for (let i = 0; i < output.length; i++) {
      if (this.wait > 0) { this.wait--; continue; }
      if (this.count) {
        output[i] = this.ring[this.read];
        this.read = (this.read + 1) % this.ring.length;
        if (!--this.count) this.wait = -1;
      }
    }
    return true;
  }
}
registerProcessor('nrl-playback', NrlPlayback);
