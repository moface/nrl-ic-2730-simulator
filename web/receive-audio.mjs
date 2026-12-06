import { transportOwner } from './live-transport.mjs';
const SAMPLE_RATE = 8000;
const FRAME_BYTES = 100;
const START_BUFFER = 0.075;
const MAX_BUFFER = 0.25;
const DEFAULT_PLAYBACK_GAIN = 10;
const OUTPUT_HOLD_SECONDS = 1;

// iOS treats a default Web Audio context as ambient audio, which obeys the
// ringer switch. Declare media playback, while keeping microphone use compatible.
const audioSessionClaims = new Map();
let previousAudioSessionType;

function applyAudioSession() {
  try {
    const session = navigator.audioSession;
    if (!session) return;
    if (previousAudioSessionType === undefined && audioSessionClaims.size) previousAudioSessionType = session.type;
    const kinds = [...audioSessionClaims.values()];
    const desired = kinds.includes('microphone') ? 'play-and-record' :
      kinds.includes('playback') ? 'playback' : previousAudioSessionType;
    if (desired !== undefined && session.type !== desired) session.type = desired;
    if (!audioSessionClaims.size) previousAudioSessionType = undefined;
  } catch {
    // Browsers without a writable Audio Session API keep their existing path.
  }
}

export function refreshAudioSession() {
  applyAudioSession();
  if (![...audioSessionClaims.values()].includes('microphone')) {
    window.dispatchEvent(new Event('softhead-playback-resume'));
  }
}

export function claimAudioSession(kind) {
  const token = {};
  audioSessionClaims.set(token, kind);
  applyAudioSession();
  return () => {
    if (!audioSessionClaims.delete(token)) return;
    if (kind === 'microphone') refreshAudioSession();
    else applyAudioSession();
  };
}

export function pcmRms(samples) {
  let sum = 0;
  for (const sample of samples) sum += sample * sample;
  return samples.length ? Math.sqrt(sum / samples.length) / 32768 : 0;
}

function levelMeter(element) {
  let decay;
  return level => {
    clearTimeout(decay);
    // Display a 60 dB range, so normal speech remains visible at modest playback volume.
    const scaled = level > 0 ? Math.min(1, Math.max(0, 1 + Math.log10(level) / 3)) : 0;
    element.value = scaled;
    if (scaled > 0) decay = setTimeout(() => { element.value = 0; }, 150);
  };
}

export function decodeALaw(payload) {
  return Int16Array.from(payload, code => {
    const value = code ^ 0x55;
    const segment = (value >> 4) & 7;
    const low = (value & 15) << 4;
    const magnitude = segment === 0 ? low + 8 : (low + 264) << (segment - 1);
    return value & 0x80 ? magnitude : -magnitude;
  });
}

// A fetch chunk can begin or end anywhere inside a bridge record.
export class AudioRecords {
  #frame = new Uint8Array(FRAME_BYTES);
  #filled = null;

  push(chunk, onFrame) {
    for (let offset = 0; offset < chunk.length;) {
      if (this.#filled === null) {
        const kind = chunk[offset++];
        if (kind === 0) continue;
        if (kind !== 1) throw new Error('无效音频流');
        this.#filled = 0;
      }
      const length = Math.min(FRAME_BYTES - this.#filled, chunk.length - offset);
      this.#frame.set(chunk.subarray(offset, offset + length), this.#filled);
      offset += length;
      this.#filled += length;
      if (this.#filled === FRAME_BYTES) {
        onFrame(this.#frame);
        this.#filled = null;
      }
    }
  }
}

export class Playout {
  #sources = new Set();
  #next = 0;
  #warmSource = null;
  #warmTimer = null;
  #warmUntil = 0;

  constructor(context, { boostGain = DEFAULT_PLAYBACK_GAIN, compress = true, destination = context.destination } = {}) {
    this.context = context;
    const boost = context.createGain();
    boost.gain.value = boostGain;
    const compressor = context.createDynamicsCompressor();
    compressor.threshold.value = -10;
    compressor.knee.value = 6;
    compressor.ratio.value = 12;
    compressor.attack.value = 0.003;
    compressor.release.value = 0.12;
    this.input = boost;
    this.gain = context.createGain();
    if (compress) { boost.connect(compressor); compressor.connect(this.gain); }
    else boost.connect(this.gain);
    this.gain.connect(destination);
  }

  keepWarm(seconds = OUTPUT_HOLD_SECONDS) {
    if (!this.#warmSource) {
      const source = this.context.createBufferSource();
      // Digital silence holds the output route open; it never fabricates a beep.
      source.buffer = this.context.createBuffer(1, 800, SAMPLE_RATE);
      source.loop = true;
      source.connect(this.input);
      source.start();
      this.#warmSource = source;
    }
    this.#warmUntil = Math.max(this.#warmUntil, performance.now() + seconds * 1000);
    clearTimeout(this.#warmTimer);
    this.#warmTimer = setTimeout(() => this.#stopWarm(), Math.max(0, this.#warmUntil - performance.now()));
  }

  #stopWarm() {
    clearTimeout(this.#warmTimer);
    this.#warmTimer = null;
    const source = this.#warmSource;
    this.#warmSource = null;
    this.#warmUntil = 0;
    if (source) {
      source.stop();
      source.disconnect();
    }
  }

  reset() {
    this.#stopWarm();
    for (const source of this.#sources) source.stop();
    this.#sources.clear();
    this.#next = 0;
  }

  push(payload, measureLevel) {
    const now = this.context.currentTime;
    if (this.#next - now > MAX_BUFFER) this.reset();
    if (this.#next < now + 0.005) this.#next = now + START_BUFFER;
    const pcm = decodeALaw(payload);
    const buffer = this.context.createBuffer(1, pcm.length, SAMPLE_RATE);
    const samples = buffer.getChannelData(0);
    let energy = 0;
    for (let i = 0; i < pcm.length; i++) {
      const sample = pcm[i] / 32768;
      samples[i] = sample;
      if (measureLevel) energy += samples[i] * samples[i];
    }
    const source = this.context.createBufferSource();
    source.buffer = buffer;
    source.connect(this.input);
    source.onended = () => {
      this.#sources.delete(source);
      source.disconnect();
    };
    this.#sources.add(source);
    source.start(this.#next);
    this.#next += buffer.duration;
    this.keepWarm(OUTPUT_HOLD_SECONDS + Math.max(0, this.#next - this.context.currentTime));
    if (measureLevel) return Math.min(1, Math.sqrt(energy / samples.length) * this.input.gain.value) * this.gain.gain.value;
  }
}

// Independent decoders feed one local output bus. The analyser measures the
// summed waveform after the shared volume/mute, rather than adding RMS values.
export class PlaybackBus {
  constructor(onLevel) { this.onLevel = onLevel; this.lanes = new Set(); this.volume = 1; }
  unlock(event) {
    if (!event?.isTrusted) return;
    const activation = navigator.userActivation;
    if (activation) {
      if (activation.isActive || activation.hasBeenActive) this.unlocked = true;
    } else if (['click', 'touchend', 'pointerup'].includes(event.type) ||
        event.type === 'pointerdown' && event.pointerType === 'mouse' ||
        event.type === 'keydown' && !['Escape', 'Control', 'Alt', 'Meta', 'Shift'].includes(event.key)) {
      this.unlocked = true;
    }
  }
  mayStart() { return !!this.unlocked || navigator.userActivation?.hasBeenActive === true; }
  needsUnlockPrompt() {
    // Safari can briefly suspend/interrupt output while switching microphone
    // sessions. A running output has already passed this page's initial gate.
    if (this.context?.state === 'running') this.outputStarted = true;
    return !this.outputStarted;
  }
  ensure() {
    if ((!this.context || this.context.state === 'closed') && !this.mayStart()) return null;
    if (!this.context || this.context.state === 'closed') {
      this.context = new AudioContext({ latencyHint: 'interactive' });
      this.context.addEventListener?.('statechange', () => this.onState?.());
      this.input = this.context.createGain();
      this.analyser = this.context.createAnalyser();
      this.analyser.fftSize = 512;
      this.samples = new Float32Array(this.analyser.fftSize);
      this.input.connect(this.analyser); this.analyser.connect(this.context.destination);
      this.input.gain.value = this.volume;
    }
    return this.context;
  }
  setVolume(value) { this.volume = value; if (this.input) this.input.gain.value = value; }
  setActive(lane, active) {
    if (active) this.lanes.add(lane); else this.lanes.delete(lane);
    if (this.lanes.size && this.onLevel && this.animation === undefined) this.measure();
    if (!this.lanes.size) { cancelAnimationFrame(this.animation); this.animation = undefined; this.onLevel?.(0); }
  }
  measure = () => {
    this.animation = undefined;
    if (!this.lanes.size) return;
    let energy = 0;
    if (this.context?.state === 'running') {
      this.analyser.getFloatTimeDomainData(this.samples);
      for (const value of this.samples) energy += value * value;
    }
    this.onLevel?.(Math.sqrt(energy / (this.samples?.length || 1)));
    this.animation = requestAnimationFrame(this.measure);
  };
  close() { this.lanes.clear(); cancelAnimationFrame(this.animation); this.animation = undefined; this.onLevel?.(0); this.context?.close().catch(() => {}); }
}

export function mountReceiveAudio(parent, endpoint = 'audio', { compact = false, followRadio = false, initialDenoise = compact, explicitUnlock = true } = {}) {
  const section = document.createElement('section');
  section.className = compact ? 'panel-audio' : 'protocol-audio';
  section.setAttribute('aria-label', '电台接收音频');
  const listeners = `<div class="listen-controls"><div class="listen-channel receive-listener">
    <button type="button" class="listen-toggle" data-receive-listen aria-pressed="false">接收监听</button>
    <p class="listen-status" data-receive-status role="status">已停止</p>
  </div></div>`;
  section.innerHTML = compact ? `
    ${listeners}
    <div class="audio-levels">
      <label>接收电平 <meter min="0" max="1" value="0"></meter></label>
      <label>发射电平 <meter min="0" max="1" value="0"></meter></label>
    </div>
    <div class="audio-volume">
      <label for="playback-volume">播放音量</label>
      <input id="playback-volume" type="range" data-playback-volume min="0" max="100" value="100">
      <output for="playback-volume">100%</output>
      <button class="audio-mute" type="button" aria-pressed="false">静音</button>
      <div class="audio-gain" role="group" aria-label="播放增益">
        <span>增益</span>
        ${[1, 5, 10, 20].map(gain =>
          `<button type="button" data-playback-gain="${gain}" aria-pressed="${gain === DEFAULT_PLAYBACK_GAIN}">${gain} 倍</button>`
        ).join('')}
        <button type="button" data-playback-denoise aria-pressed="true">降噪</button>
      </div>
    </div>
  ` : `
    <h3>电台接收音频</h3>
    ${listeners}
    <label>播放音量 <input type="range" data-playback-volume min="0" max="100" value="100"></label>
    <fieldset>
      <legend>SpeexDSP 接收降噪</legend>
      <button type="button" data-playback-denoise aria-pressed="false">降噪</button>
      <label>最大噪声衰减（dB） <input data-noise-suppression type="number" min="-40" max="0" step="1" value="-18"></label>
      <button type="button" data-apply-suppression>应用</button>
    </fieldset>
  `;
  if (compact) parent.append(section);
  else parent.prepend(section);
  const button = section.querySelector('[data-receive-listen]');
  const volume = section.querySelector('input');
  const status = section.querySelector('[data-receive-status]');
  const [receiveMeter, transmitMeter] = section.querySelectorAll('meter');
  const showReceiveLevel = receiveMeter ? levelMeter(receiveMeter) : null;
  const showTransmitLevel = transmitMeter ? levelMeter(transmitMeter) : null;
  const playback = new PlaybackBus(showReceiveLevel);
  let controller = null;
  let context;
  let playout;
  let playbackMuted = false;
  let playbackGain = DEFAULT_PLAYBACK_GAIN;
  let radioReady = false;
  let retry = null;
  let streamConnected = false;
  let receivedAudio = false;
  let needsGesture = false;
  let unlockNotice = null, localTransmitting = false;
  let releasePlaybackSession = null;
  // Each newly opened page starts with both listeners enabled.
  // Manual changes remain local to this page and survive radio power cycles.
  let enabled = true;
  function setEnabled(value) { enabled = value; }
  const setGain = () => {
    playback.setVolume(playbackMuted ? 0 : Number(volume.value) / 100);
  };
  const volumeReadout = section.querySelector('output');
  const muteButton = section.querySelector('.audio-mute');
  const gainButtons = section.querySelectorAll('[data-playback-gain]');
  for (const gainButton of gainButtons) {
    gainButton.addEventListener('click', () => {
      playbackGain = Number(gainButton.dataset.playbackGain);
      if (playout) playout.input.gain.value = playbackGain;
      for (const option of gainButtons) {
        option.setAttribute('aria-pressed', String(option === gainButton));
      }
    });
  }
  const denoiseButton = section.querySelector('[data-playback-denoise]');
  let denoise = initialDenoise;
  denoiseButton?.setAttribute('aria-pressed', String(denoise));
  let suppression = -18;
  const suppressionInput = section.querySelector('[data-noise-suppression]');
  section.querySelector('[data-apply-suppression]')?.addEventListener('click', () => {
    if (!suppressionInput.value || !suppressionInput.reportValidity()) return;
    suppression = suppressionInput.valueAsNumber;
    if (denoise && controller) {
      stop();
      start();
    }
  });
  denoiseButton?.addEventListener('click', () => {
    denoise = !denoise;
    denoiseButton.setAttribute('aria-pressed', String(denoise));
    if (controller || retry !== null) {
      stop();
      startWhenReady();
    }
  });
  let volumeBeforeMute = volume.value;
  function updateVolume() {
    setGain();
    if (volumeReadout) volumeReadout.textContent = `${volume.value}%`;
    muteButton?.setAttribute('aria-pressed', String(playbackMuted));
  }
  volume.addEventListener('input', () => {
    playbackMuted = false;
    updateVolume();
  });
  function togglePlaybackMute() {
    playbackMuted = !playbackMuted;
    if (playbackMuted) volumeBeforeMute = volume.value;
    volume.value = playbackMuted ? '0' : volumeBeforeMute;
    updateVolume();

    return playbackMuted;
  }
  muteButton?.addEventListener('click', togglePlaybackMute);

  function stop() {
    clearTimeout(retry);
    retry = null;
    controller?.abort();
    controller = null;
    streamConnected = false;
    receivedAudio = false;
    playout?.reset();
    releasePlaybackSession?.();
    releasePlaybackSession = null;
    playback.setActive('receive', false);
    button.textContent = '接收监听';
    button.setAttribute('aria-pressed', 'false');
    status.textContent = '已停止';
  }

  function waitForRadio() {
    button.textContent = '接收监听';
    button.setAttribute('aria-pressed', 'true');
    status.textContent = '等待机身开机或上线';
  }

  function startWhenReady() {
    if (!enabled || controller || retry !== null) return;
    if (followRadio && !radioReady) {
      waitForRadio();
      return;
    }
    start();
  }

  function renderPlayback() {
    if (!controller) return;
    const running = context?.state === 'running';
    const label = '接收监听';
    if (button.textContent !== label) button.textContent = label;
    const message = !running
      ? receivedAudio ? '点击接收监听恢复声音' : '点击接收监听启用声音'
      : receivedAudio ? '正在接收机身音频' : streamConnected ? '已连接，等待机身音频' : '正在连接音频';
    if (status.textContent !== message) status.textContent = message;
    updateUnlockPrompt();
  }

  function ensureContext() {
    if (!playback.mayStart()) return false;
    releasePlaybackSession ??= claimAudioSession('playback');
    applyAudioSession();
    if (!context || context.state === 'closed') {
      context = playback.ensure();
      playout = new Playout(context, { destination: playback.input });
      playout.input.gain.value = playbackGain;
      context.addEventListener('statechange', renderPlayback);
    }
    setGain();
    return true;
  }

  function resumePlayback() {
    try {
      if (!ensureContext()) {
        needsGesture = true; status.textContent = '点击接收监听启用声音'; updateUnlockPrompt(); return;
      }
      needsGesture = false;
      // A blocked resume can remain pending on mobile. Keep the stream alive and
      // show an explicit unlock action rather than awaiting it indefinitely.
      const expected = context;
      const resumed = () => {
        if (context === expected && context.state === 'running' && enabled && (controller || radioReady)) playout?.keepWarm();
        renderPlayback();
        updateUnlockPrompt();
      };
      if (context.state !== 'running') context.resume().then(resumed).catch(renderPlayback);
      else resumed();
    } catch (error) {
      status.textContent = '无法启用声音：' + error.message;
    }
  }

  const unlockClicks = new WeakSet();
  let unlockButtonGesture = false;
  function unlockPlayback(event) {
    if (!event.isTrusted) return;
    playback.unlock(event);
    transmitMonitor.wake();
    if (!enabled) return;
    // Prime audio during the connection/power gesture too, before async state
    // polling discovers the powered radio and the browser activation expires.
    if (event.type === 'pointerdown' || event.type === 'keydown' && [' ', 'Enter'].includes(event.key)) {
      unlockButtonGesture = event.target.closest('button') === button && (needsGesture || !!controller && context?.state !== 'running');
    }
    if (event.type === 'click' && event.target.closest('button') === button &&
        (unlockButtonGesture || needsGesture || controller && context?.state !== 'running')) {
      unlockClicks.add(event);
    }
    if (event.type === 'click') unlockButtonGesture = false;
    resumePlayback();
    if (!controller) startWhenReady();
  }

  window.addEventListener('softhead-playback-resume', () => {
    if (enabled && controller) {
      playout?.reset();
      resumePlayback();
    }
  });
  window.addEventListener('pagehide', stop);
  if (followRadio) {
    window.addEventListener('pageshow', startWhenReady);
    for (const type of ['pointerdown', 'touchend', 'click', 'keydown']) {
      window.addEventListener(type, unlockPlayback, { capture: true, passive: true });
    }
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && enabled && controller) resumePlayback();
    });
    if (enabled) waitForRadio();
  }
  button.addEventListener('click', event => {
    playback.unlock(event);
    if (needsGesture) { resumePlayback(); startWhenReady(); return; }
    if (unlockClicks.has(event) || controller && context?.state !== 'running') { resumePlayback(); return; }
    if (followRadio) {
      setEnabled(!enabled);
      if (enabled) startWhenReady();
      else stop();
    } else if (controller) {
      stop();
    } else {
      start();
    }
  });

  async function start() {
    if (!playback.mayStart()) {
      needsGesture = true; button.setAttribute('aria-pressed', 'true');
      status.textContent = '点击接收监听启用声音'; updateUnlockPrompt(); return;
    }
    needsGesture = false;
    const current = new AbortController();
    controller = current;
    button.textContent = '接收监听';
    button.setAttribute('aria-pressed', 'true');
    status.textContent = '正在连接音频';
    let reader;
    try {
      ensureContext();
      streamConnected = false;
      receivedAudio = false;
      resumePlayback();
      renderPlayback();
      if (current.signal.aborted) return;
      const response = await fetch(denoise ? endpoint + `?denoise=speex&suppression=${suppression}` : endpoint, {
        headers: { 'X-Softhead-Audio': '1' },
        signal: current.signal,
        cache: 'no-store',
      });
      if (response.status === 501 && denoise) {
        denoise = false;
        denoiseButton.disabled = true;
        denoiseButton.setAttribute('aria-pressed', 'false');
        denoiseButton.title = '服务端未安装 SpeexDSP';
        stop();
        startWhenReady();
        return;
      }
      if (!response.ok) {
        if (response.status === 401) {
          stop();
          status.textContent = '登录已过期，请刷新页面重新登录';
          return;
        }
        throw new Error(response.status === 409 ? '已有监听窗口，请稍后重试' : '无法打开 接收音频监听');
      }
      reader = response.body.getReader();
      const records = new AudioRecords();
      playback.setActive('receive', true);
      streamConnected = true;
      renderPlayback();
      while (true) {
        const { done, value } = await reader.read();
        if (done || current.signal.aborted) break;
        records.push(value, frame => {
          receivedAudio = true;
          if (context.state === 'running') playout.push(frame, false);
          renderPlayback();
        });
      }
      if (!current.signal.aborted) throw new Error('监听已结束，可重新开始');
    } catch (error) {
      if (controller === current) {
        stop();
        status.textContent = error.message;
        if (followRadio && enabled && radioReady) {
          button.textContent = '接收监听';
          button.setAttribute('aria-pressed', 'true');
          retry = setTimeout(() => {
            retry = null;
            startWhenReady();
          }, 5000);
        }
      }
    } finally {
      reader?.releaseLock();
    }
  }
  function updateUnlockPrompt() {
    if (!unlockNotice) return;
    const wanted = enabled || transmitMonitor.wantsPlayback();
    unlockNotice.hidden = !playback.needsUnlockPrompt() || localTransmitting || !wanted;
  }
  const transmitMonitor = mountTransmitMonitor(section.querySelector('.listen-controls'), endpoint, !followRadio, { playback, onChange: updateUnlockPrompt });
  playback.onState = updateUnlockPrompt;
  if (explicitUnlock) {
    unlockNotice = document.createElement('div');
    unlockNotice.className = 'audio-unlock'; unlockNotice.hidden = true;
    unlockNotice.innerHTML = '<span role="status">声音尚未启用，点击按钮或页面启用声音。</span><button type="button">启用声音</button>';
    const overlayHost = document.querySelector('.mobile-display') ||
      document.querySelector('.radio-wrap') || document.querySelector('.radio-card');
    if (overlayHost) {
      overlayHost.classList.add('audio-unlock-host');
      unlockNotice.classList.add('audio-unlock-overlay');
      unlockNotice.innerHTML = '<span role="status"><strong>声音尚未启用</strong><small>点击按钮或页面启用声音</small></span><button type="button">启用声音</button>';
      overlayHost.append(unlockNotice);
    } else section.append(unlockNotice);
    unlockNotice.querySelector('button').addEventListener('click', event => {
      playback.unlock(event);
      if (enabled) { resumePlayback(); startWhenReady(); }
      transmitMonitor.wake(); updateUnlockPrompt();
    });
  }
  updateUnlockPrompt();
  window.addEventListener('pagehide', () => playback.close());
  return {
    setLocalTransmit(active) { localTransmitting = active; transmitMonitor.setLocalTransmit(active); updateUnlockPrompt(); },
    setTransmitLevel: showTransmitLevel,
    prepareForOperation() {
      if (!enabled || followRadio && !radioReady) return;
      resumePlayback();
    },
    setRadioReady(ready) {
      transmitMonitor.setReady(ready);
      if (!followRadio || radioReady === ready) return;
      radioReady = ready;
      if (!ready) stop();
      startWhenReady();
      updateUnlockPrompt();
    },
    toggleMute: togglePlaybackMute,
  };
}


export function mountTransmitMonitor(parent, audioEndpoint, initialReady = false, { playback = new PlaybackBus(), onChange } = {}) {
  const row = document.createElement('div');
  row.className = 'listen-channel transmit-listener';
  row.innerHTML = `<button type="button" class="listen-toggle" aria-pressed="false">发射监听</button>
    <p class="listen-status" role="status">已停止</p>`;
  parent.append(row);
  const button = row.querySelector('button'), status = row.querySelector('[role=status]');
  const base = new URL(audioEndpoint, document.baseURI);
  const action = new URL('live/action', base);
  let enabled = true, localTransmit = false, ready = initialReady, closed = false;
  let controller, retry, context, playout, releaseSession, needsGesture = false;
  function halt() {
    clearTimeout(retry); retry = undefined;
    controller?.abort(); controller = undefined;
    playout?.reset(); playback.setActive('transmit-monitor', false); releaseSession?.(); releaseSession = undefined;
  }
  function audioContext() {
    if (playback.mayStart?.() === false) { needsGesture = true; status.textContent = '点击发射监听启用声音'; return Promise.resolve(); }
    needsGesture = false;
    if (!context || context.state === 'closed') {
      context = playback.ensure();
      playout = new Playout(context, { boostGain: 1, compress: false, destination: playback.input });
    }
    if (!releaseSession) releaseSession = claimAudioSession('playback');
    onChange?.();
    const resumed = context.state === 'running' ? Promise.resolve() : context.resume();
    return resumed.then(() => onChange?.());
  }
  function reconnect() {
    if (retry !== undefined || closed) return;
    retry = setTimeout(() => { retry = undefined; start(); }, 1000);
  }
  async function start() {
    if (closed || !enabled || localTransmit || !ready || controller || retry !== undefined) return;
    if (playback.mayStart?.() === false) { needsGesture = true; status.textContent = '点击发射监听启用声音'; return; }
    const owner = transportOwner(action);
    if (!owner) { status.textContent = '等待控制连接'; reconnect(); return; }
    const current = new AbortController(); controller = current;
    let reader;
    try {
      await audioContext();
      if (current.signal.aborted) return;
      const url = new URL('tx-monitor', base); url.searchParams.set('owner', owner);
      const response = await fetch(url, { headers: { 'X-Softhead-Audio': '1' }, cache: 'no-store', signal: current.signal });
      if (!response.ok) throw new Error('监听连接失败');
      reader = response.body.getReader();
      const records = new AudioRecords(); playback.setActive('transmit-monitor', true); status.textContent = '已启动，等待发射话音';
      while (!current.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        records.push(value, frame => {
          if (!enabled || localTransmit || current.signal.aborted) return;
          playout.push(frame, false); status.textContent = '正在监听发射话音';
        });
      }
    } catch (error) {
      if (!current.signal.aborted) status.textContent = '监听中断，正在重连';
    } finally {
      reader?.releaseLock();
      if (controller === current) {
        controller = undefined; playout?.reset(); playback.setActive('transmit-monitor', false);
        if (enabled && ready && !localTransmit) reconnect();
      }
    }
  }
  function render() {
    button.setAttribute('aria-pressed', String(enabled));
    button.disabled = localTransmit;
    button.title = localTransmit ? '本页正在发射，发射监听已自动关闭' : '监听桥接发送到 NRL 的话音';
    if (!enabled) status.textContent = localTransmit ? '本页发射，已自动关闭' : '已停止';
    else if (!ready) status.textContent = '等待联网开机';
    onChange?.();
  }
  button.addEventListener('click', event => {
    if (localTransmit) return;
    playback.unlock?.(event);
    if (needsGesture && enabled) { audioContext().catch(() => {}); start(); return; }
    enabled = !enabled;
    if (enabled) {
      // Resume in the tap gesture for Safari; never request the microphone.
      audioContext().catch(() => { status.textContent = '请再次点击以允许播放'; });
      start();
    } else halt();
    render();
  });
  window.addEventListener('pagehide', () => { closed = true; enabled = false; halt(); });
  render();
  return {
    wantsPlayback() { return enabled && !localTransmit; },
    wake() { if (enabled && !localTransmit) { audioContext().catch(() => {}); start(); } },
    setReady(value) { if (ready === value) return; ready = value; if (!ready) halt(); else start(); render(); },
    setLocalTransmit(value) {
      if (closed) return;
      const wasTransmitting = localTransmit;
      localTransmit = value;
      if (value) {
        // Unlock playback in the PTT gesture, so Safari can resume after release.
        try { audioContext().catch(() => {}); } catch {}
        enabled = false; halt();
      } else if (wasTransmitting) {
        enabled = true; status.textContent = '正在恢复发射监听'; start();
      }
      render();
    },
  };
}
