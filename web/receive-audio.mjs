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

class Playout {
  #sources = new Set();
  #next = 0;
  #warmSource = null;
  #warmTimer = null;
  #warmUntil = 0;

  constructor(context) {
    this.context = context;
    const boost = context.createGain();
    boost.gain.value = DEFAULT_PLAYBACK_GAIN;
    const compressor = context.createDynamicsCompressor();
    compressor.threshold.value = -10;
    compressor.knee.value = 6;
    compressor.ratio.value = 12;
    compressor.attack.value = 0.003;
    compressor.release.value = 0.12;
    this.input = boost;
    this.gain = context.createGain();
    boost.connect(compressor);
    compressor.connect(this.gain);
    this.gain.connect(context.destination);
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

export function mountReceiveAudio(parent, endpoint = 'audio', { compact = false, followRadio = false, initialDenoise = compact } = {}) {
  const section = document.createElement('section');
  section.className = compact ? 'panel-audio' : 'protocol-audio';
  section.setAttribute('aria-label', '电台接收音频');
  section.innerHTML = compact ? `
    <button type="button" aria-pressed="false">开始监听</button>
    <p role="status">已停止</p>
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
    <button type="button">开始监听</button>
    <label>播放音量 <input type="range" data-playback-volume min="0" max="100" value="100"></label>
    <fieldset>
      <legend>SpeexDSP 接收降噪</legend>
      <button type="button" data-playback-denoise aria-pressed="false">降噪</button>
      <label>最大噪声衰减（dB） <input data-noise-suppression type="number" min="-40" max="0" step="1" value="-18"></label>
      <button type="button" data-apply-suppression>应用</button>
    </fieldset>
    <p role="status">已停止</p>
  `;
  if (compact) parent.append(section);
  else parent.prepend(section);
  const button = section.querySelector('button');
  const volume = section.querySelector('input');
  const status = section.querySelector('[role=status]');
  const [receiveMeter, transmitMeter] = section.querySelectorAll('meter');
  const showReceiveLevel = receiveMeter ? levelMeter(receiveMeter) : null;
  const showTransmitLevel = transmitMeter ? levelMeter(transmitMeter) : null;
  let controller = null;
  let context;
  let playout;
  let playbackMuted = false;
  let playbackGain = DEFAULT_PLAYBACK_GAIN;
  let radioReady = false;
  let retry = null;
  let streamConnected = false;
  let receivedAudio = false;
  let releasePlaybackSession = null;
  const preferenceKey = 'softhead.receive-audio.enabled';
  let enabled = true;
  if (followRadio) {
    try { enabled = localStorage.getItem(preferenceKey) !== 'false'; } catch {}
  }
  function setEnabled(value) {
    enabled = value;
    if (followRadio) {
      try { localStorage.setItem(preferenceKey, String(value)); } catch {}
    }
  }
  const setGain = () => {
    if (playout) playout.gain.gain.value = playbackMuted ? 0 : Number(volume.value) / 100;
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
    if (playbackMuted) showReceiveLevel?.(0);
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
    showReceiveLevel?.(0);
    button.textContent = '开始监听';
    if (compact) button.setAttribute('aria-pressed', 'false');
    status.textContent = '已停止';
  }

  function waitForRadio() {
    button.textContent = '停止监听';
    if (compact) button.setAttribute('aria-pressed', 'true');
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
    const label = running ? '停止监听' : '点击播放';
    if (button.textContent !== label) button.textContent = label;
    const message = !running
      ? receivedAudio ? '已收到机身音频，点击播放以恢复声音' : '浏览器暂停了声音，点击播放以允许音频'
      : receivedAudio ? '正在接收机身音频' : streamConnected ? '已连接，等待机身音频' : '正在连接音频';
    if (status.textContent !== message) status.textContent = message;
  }

  function ensureContext() {
    releasePlaybackSession ??= claimAudioSession('playback');
    applyAudioSession();
    if (!context || context.state === 'closed') {
      context = new AudioContext({ latencyHint: 'interactive' });
      playout = new Playout(context);
      playout.input.gain.value = playbackGain;
      context.addEventListener('statechange', renderPlayback);
    }
    setGain();
  }

  function resumePlayback() {
    try {
      ensureContext();
      // A blocked resume can remain pending on mobile. Keep the stream alive and
      // show an explicit unlock action rather than awaiting it indefinitely.
      const expected = context;
      const resumed = () => {
        if (context === expected && context.state === 'running' && enabled && (controller || radioReady)) playout?.keepWarm();
        renderPlayback();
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
    if (!event.isTrusted || !enabled) return;
    // Prime audio during the connection/power gesture too, before async state
    // polling discovers the powered radio and the browser activation expires.
    if (event.type === 'pointerdown' || event.type === 'keydown' && [' ', 'Enter'].includes(event.key)) {
      unlockButtonGesture = event.target.closest('button') === button && !!controller && context?.state !== 'running';
    }
    if (event.type === 'click' && event.target.closest('button') === button && controller &&
        (unlockButtonGesture || context?.state !== 'running' || button.textContent === '点击播放')) {
      unlockClicks.add(event);
    }
    if (event.type === 'click') unlockButtonGesture = false;
    resumePlayback();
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
    const current = new AbortController();
    controller = current;
    button.textContent = '停止监听';
    if (compact) button.setAttribute('aria-pressed', 'true');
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
      streamConnected = true;
      renderPlayback();
      while (true) {
        const { done, value } = await reader.read();
        if (done || current.signal.aborted) break;
        records.push(value, frame => {
          receivedAudio = true;
          const level = context.state === 'running' ? playout.push(frame, !!showReceiveLevel) : pcmRms(decodeALaw(frame));
          showReceiveLevel?.(level);
          renderPlayback();
        });
      }
      if (!current.signal.aborted) throw new Error('监听已结束，可重新开始');
    } catch (error) {
      if (controller === current) {
        stop();
        status.textContent = error.message;
        if (followRadio && enabled && radioReady) {
          button.textContent = '停止监听';
          if (compact) button.setAttribute('aria-pressed', 'true');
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
  return {
    setTransmitLevel: showTransmitLevel,
    prepareForOperation() {
      if (!enabled || followRadio && !radioReady) return;
      resumePlayback();
    },
    setRadioReady(ready) {
      if (!followRadio || radioReady === ready) return;
      radioReady = ready;
      if (!ready) stop();
      startWhenReady();
    },
    toggleMute: togglePlaybackMute,
  };
}
