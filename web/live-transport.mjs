// One control/state socket and a separate binary microphone socket per page/API.
const transports = new Map();
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

export function transportFor(actionEndpoint, headers) {
  const base = new URL('./', new URL(actionEndpoint, document.baseURI));
  if (!transports.has(base.href)) transports.set(base.href, new LiveTransport(base, headers));
  return transports.get(base.href);
}

export function transportOwner(actionEndpoint) {
  const base = new URL('./', new URL(actionEndpoint, document.baseURI));
  return transports.get(base.href)?.connection || null;
}

export function reportDiagnostic(endpoint, event) {
  const base = new URL('./', new URL(endpoint, document.baseURI));
  transports.get(base.href)?.report(event);
}

export function networkTimingFor(endpoint) {
  const base = new URL('./', new URL(endpoint, document.baseURI));
  return transports.get(base.href)?.networkTiming() || {};
}

export class LiveTransport {
  constructor(base, headers) {
    this.base = base; this.headers = headers;
    this.pending = new Map(); this.id = 0; this.version = 0; this.seen = 0;
    this.waiters = new Set(); this.retryMs = 1000; this.closed = false;
    this.connect();
    this.watchdog = setInterval(() => {
      if (this.socket?.readyState === 1 && performance.now() - this.lastMessage > 12000) this.disconnect();
    }, 1000);
    window.addEventListener('pagehide', () => this.close());
    window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
  }

  get connected() { return this.socket?.readyState === 1 && !!this.connection; }
  wake() { for (const wake of this.waiters) wake(); this.waiters.clear(); }
  wait(ms) {
    return new Promise(resolve => {
      const wake = () => { clearTimeout(timer); this.waiters.delete(wake); resolve(); };
      const timer = setTimeout(wake, ms); this.waiters.add(wake);
    });
  }
  url(query = '') {
    const url = new URL('socket' + query, this.base);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    return url;
  }
  connect() {
    if (this.closed || !globalThis.WebSocket) return;
    const socket = new WebSocket(this.url()); this.socket = socket;
    this.lastMessage = performance.now();
    socket.onmessage = event => {
      if (socket !== this.socket) return;
      try {
        const message = JSON.parse(event.data); this.lastMessage = performance.now();
        if (Number.isFinite(message.server_time)) { this.serverTime = message.server_time; this.serverSeen = performance.now(); }
        if (message.type === 'ready') {
          this.connection = message.connection; this.retryMs = 1000; this.openAudio(); this.probeNetwork();
        } else if (message.type === 'heartbeat') {
          this.probeNetwork();
        } else if (message.type === 'probe') {
          if (this.probe && message.id === this.probe.id) {
            this.browserMs = performance.now() - this.probe.at; this.browserAt = performance.now(); this.probe = null;
          }
        } else if (message.type === 'state') {
          this.snapshot = message.state; this.version++; this.wake();
        } else if (message.type === 'reply') {
          const request = this.pending.get(message.id);
          if (request) {
            this.pending.delete(message.id); clearTimeout(request.timer);
            if (message.status >= 400 || message.error) {
              const error = new Error(message.error || `操作失败（${message.status}）`);
              error.confirmNetwork = !!message.confirm_network; error.confirmShutdown = !!message.confirm_shutdown;
              request.reject(error);
            } else request.resolve();
          }
        }
      } catch { this.disconnect(); }
    };
    socket.onclose = () => {
      if (socket !== this.socket) return;
      this.browserMs = this.browserAt = this.serverTime = this.serverSeen = this.probe = null;
      this.connection = null; this.snapshot = null; this.version++; this.wake();
      this.audio?.close(); this.audioReady = false;
      for (const request of this.pending.values()) { clearTimeout(request.timer); request.reject(new Error('控制连接中断，操作未重放')); }
      this.pending.clear();
      if (!this.closed) {
        this.retry = setTimeout(() => this.connect(), this.retryMs);
        this.retryMs = Math.min(15000, this.retryMs * 2);
      }
    };
    socket.onerror = () => socket.close();
  }
  openAudio() {
    this.audio?.close(); this.audioReady = false;
    const audio = new WebSocket(this.url(`?channel=audio&owner=${encodeURIComponent(this.connection)}`));
    audio.binaryType = 'arraybuffer'; this.audio = audio;
    audio.onmessage = event => {
      if (this.audio !== audio) return;
      try {
        const message = JSON.parse(event.data);
        if (message.type === 'ready') this.audioReady = true;
        if (message.type === 'audio-error') audio.close();
      } catch { audio.close(); }
    };
    audio.onclose = () => {
      if (this.audio !== audio) return;
      this.audioReady = false;
      // Closing control immediately cancels this page's PTT; reconnect never replays it.
      if (this.connected) this.disconnect();
    };
    audio.onerror = () => audio.close();
  }
  disconnect() { this.connection = null; this.audioReady = false; this.audio?.close(); this.socket?.close(); }
  close() { this.closed = true; clearTimeout(this.retry); clearInterval(this.watchdog); this.disconnect(); }

  async state() {
    // Local wakeups keep existing UI timers working, without network polling.
    if (this.connected && this.snapshot) {
      if (this.version === this.seen) await this.wait(80);
      if (!this.connected || !this.snapshot) throw new Error('控制连接中断');
      this.seen = this.version;
      return this.snapshot;
    }
    if (this.socket?.readyState === 0 || this.connected) {
      await Promise.race([this.wait(800), sleep(800)]);
      if (this.connected && this.snapshot) { this.seen = this.version; return this.snapshot; }
    }
    const response = await fetch(new URL('state', this.base), { headers: this.headers(), cache: 'no-store', signal: AbortSignal.timeout(1500) });
    if (!response.ok) {
      const error = new Error(response.status === 401 ? '登录已过期，请刷新页面重新登录' : '无法读取机身状态');
      error.status = response.status; throw error;
    }
    return response.json();
  }
  probeNetwork() {
    if (!this.connected || this.socket.bufferedAmount > 4096) return;
    const now = performance.now();
    if (this.probe && now - this.probe.at < 4000) return;
    const probe = { id: ++this.id, at: now };
    this.probe = probe;
    try { this.socket.send(JSON.stringify({ id: probe.id, probe: true })); } catch { this.probe = null; }
  }
  networkTiming() {
    const now = performance.now();
    return { connected: this.connected, browserMs: this.browserMs, browserAge: Number.isFinite(this.browserAt) ? (now - this.browserAt) / 1000 : Infinity,
      serverNow: Number.isFinite(this.serverTime) ? this.serverTime + (now - this.serverSeen) / 1000 : null };
  }
  report(event) {
    if (!this.connected || this.socket.bufferedAmount > 4096) return;
    try { this.socket.send(JSON.stringify({ id: ++this.id, diagnostic: event })); } catch {}
  }
  request(action, value) {
    if (!this.connected) return Promise.reject(new Error('控制长连接尚未就绪，请稍后重试'));
    if (this.socket.bufferedAmount > 4096) { this.disconnect(); return Promise.reject(new Error('控制链路拥堵，已停止发送')); }
    return new Promise((resolve, reject) => {
      const id = ++this.id;
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error('操作确认超时，未自动重复操作')); }, 1800);
      this.pending.set(id, { resolve, reject, timer });
      try { this.socket.send(JSON.stringify({ id, action, value, context: this.headers()['X-Softhead-Context'] })); }
      catch (error) { clearTimeout(timer); this.pending.delete(id); reject(error); }
    });
  }
  async send(action, value, audio, http) {
    if (action === 'tx-audio') {
      if (!this.connected || !this.audioReady || this.audio.readyState !== 1) throw new Error('麦克风长连接中断，PTT 已释放');
      if (!(audio instanceof Uint8Array) || !/^[a-f0-9]{32}$/.test(value) || !audio.length || audio.length % 100 || audio.length > 600) throw new Error('无效音频帧');
      if (this.audio.bufferedAmount > 1200) { this.disconnect(); throw new Error('音频上传积压，已释放 PTT'); }
      const packet = new Uint8Array(16 + audio.length);
      for (let i = 0; i < 16; i++) packet[i] = parseInt(value.slice(i * 2, i * 2 + 2), 16);
      packet.set(audio, 16); this.audio.send(packet); return;
    }
    if (action === 'tx-stop') {
      if (this.connected && !this.closed) {
        const result = this.request(action, value).then(() => true, () => false);
        if (await Promise.race([result, sleep(100).then(() => false)])) return;
      }
      return http(action, value); // Independent HTTP release remains usable during socket failure.
    }
    if (action === 'tx-start') {
      const deadline = performance.now() + 1800;
      while (this.connected && !this.audioReady && performance.now() < deadline) await sleep(20);
      if (!this.connected || !this.audioReady) throw new Error('音频长连接未就绪，未发送 PTT');
    }
    if (action === 'network') return http(action, value); // Deliberate shutdown may take 20 seconds.
    if (this.connected) return this.request(action, value);
    if (action === 'tx-start') throw new Error('控制连接中断，未发送 PTT');
    return http(action, value);
  }
}
