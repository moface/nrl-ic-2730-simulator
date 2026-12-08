import { pcmRms, claimAudioSession, refreshAudioSession } from './receive-audio.mjs';

export function encodeALaw(sample) {
  const sign = sample >= 0 ? 0x80 : 0;
  const magnitude = Math.min(32767, sample >= 0 ? sample : -sample - 1);
  let segment = 0;
  for (let bound = 256; segment < 7 && magnitude >= bound; bound *= 2) segment++;
  const step = (magnitude >> (segment ? segment + 3 : 4) & 15);
  return (sign | (segment << 4) | step) ^ 0x55;
}

export function mountPtt({ buttons, send, worklet, notify, onError, onDiagnostic, onBlocked, onLevel, onActivity, onStatus, onLocalTransmit, spaceShortcut = false }) {
  let state, gesture, lastStop;
  let statusRevision = 0;
  let monitorRevision = 0;
  let requestedWhileBlocked = false;
  let requestingMic = false;
  let closed = false;
  const supported = globalThis.isSecureContext && !!navigator.mediaDevices?.getUserMedia;
  let microphone = null, preparing = null, micGeneration = 0;
  const micButton = typeof document.createElement === 'function' && buttons[0]?.before ? document.createElement('button') : null;
  if (micButton) {
    micButton.type = 'button'; micButton.className = 'ptt-mic-toggle';
    buttons[0].before(micButton);
    micButton.addEventListener('click', () => {
      if (microphone?.ready) { stopMicrophone('麦克风已关闭'); return; }
      prepareMicrophone().catch(error => {
        if (error.name !== 'AbortError') (onError || notify)?.(`麦克风准备失败：${error.message}`);
      });
    });
  }

  function stopMicrophone(reason = '', cancelPress = true) {
    const previous = microphone;
    microphone = preparing = null; micGeneration++; requestingMic = false;
    if (cancelPress) release(reason);
    if (previous) {
      previous.node && (previous.node.port.onmessage = null);
      previous.node?.disconnect?.(); previous.source?.disconnect?.();
      previous.stream?.getTracks().forEach(track => track.stop());
      const restore = () => previous.releaseAudioSession?.();
      if (previous.context?.state !== 'closed') previous.context?.close().then(restore, restore);
      else restore();
    }
    updateControls();
  }

  function prepareMicrophone() {
    if (microphone?.ready && microphone.context.state !== 'closed') {
      const resource = microphone;
      return resource.context.resume().then(() => {
        if (resource !== microphone) throw new DOMException('麦克风已停止', 'AbortError');
        return resource;
      });
    }
    if (preparing) return preparing;
    const generation = ++micGeneration;
    const resource = {};
    microphone = resource; requestingMic = true;
    const promise = (async () => {
      try {
        // Create/resume synchronously in the user's gesture, retaining this
        // capture graph between presses. Idle samples never leave the worklet.
        resource.releaseAudioSession = claimAudioSession('microphone');
        resource.context = new AudioContext({ sampleRate: 8000, latencyHint: 'interactive' });
        if (resource.context.sampleRate !== 8000) throw new Error('浏览器未提供 8 kHz 麦克风采样');
        const resumed = resource.context.resume();
        const module = resource.context.audioWorklet.addModule(worklet);
        const opened = navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 }, video: false }).then(stream => {
          if (generation !== micGeneration || closed) {
            stream.getTracks().forEach(track => track.stop());
            throw new DOMException('麦克风准备已取消', 'AbortError');
          }
          resource.stream = stream; return stream;
        });
        await Promise.all([resumed, module, opened]);
        if (generation !== micGeneration || closed) throw new DOMException('麦克风准备已取消', 'AbortError');
        const node = resource.node = new AudioWorkletNode(resource.context, 'mic-frames');
        const silent = resource.context.createGain(); silent.gain.value = 0;
        node.connect(silent).connect(resource.context.destination);
        resource.source = resource.context.createMediaStreamSource(resource.stream);
        resource.source.connect(node);
        node.port.onmessage = ({ data }) => {
          const current = gesture;
          if (current && resource === microphone && data.session === current.token) sendFrame(current, data.samples);
        };
        resource.stream.getAudioTracks()[0].addEventListener('ended', () => {
          if (microphone === resource) stopMicrophone('麦克风设备已断开');
        }, { once: true });
        resource.ready = true;
        return resource;
      } catch (error) {
        if (generation === micGeneration) stopMicrophone('', false);
        throw error;
      } finally {
        if (generation === micGeneration) { preparing = null; requestingMic = false; updateControls(); }
      }
    })();
    preparing = promise;
    promise.then(() => { if (preparing === promise) preparing = null; },
      () => { if (preparing === promise) preparing = null; });
    updateControls();
    return promise;
  }


  function diagnostic(event, details = {}, current = gesture) {
    try {
      onDiagnostic?.({ event, ...details, elapsed_ms: current ? Math.round(performance.now() - current.at) : 0,
        session: current?.sessionId?.slice(0, 8) || '', control: current?.button?.id || '',
        online: !!state?.online, host_fresh: !!state?.host_fresh, busy: !!state?.busy,
        tx: !!state?.tx, tx_confirmed: !!state?.tx_confirmed,
        mic_state: current?.context?.state || '', end_reason: state?.tx_end_reason || '' });
    } catch {}
  }

  function radioReady() {
    return state?.page_control?.owned !== false && state?.tx_enabled && state.online && state.power === 'on';
  }

  function available() {
    return supported && radioReady() && !state.busy && (!state.tx || state.tx_session === lastStop?.sessionId) && !requestingMic;
  }

  function updateControls() {
    if (micButton) {
      micButton.textContent = requestingMic ? '正在准备麦克风…' : microphone?.ready ? '麦克风已就绪' : '启用麦克风';
      micButton.setAttribute('aria-pressed', String(!!microphone?.ready));
      micButton.disabled = !!gesture || requestingMic || !supported || !radioReady();
      micButton.title = microphone?.ready ? '本页麦克风保持开启，待机不上传；点击关闭' : '预先启用麦克风，减少 PTT 等待';
    }
    for (const button of buttons) {
      const held = gesture?.button === button;
      const blocked = !gesture && !available();
      button.disabled = !onStatus && blocked;
      if (onStatus) button.setAttribute('aria-disabled', String(blocked));
      button.title = !supported ? '麦克风需要 HTTPS' :
        !state?.tx_enabled ? '桥接尚未启用实机发射' :
        requestingMic ? '等待麦克风授权' :
        !state.online ? '软机头未联网，请先联网' :
        state.power === 'off' ? '机身已关机，请先开机' :
        (!radioReady() || !state.host_fresh) ? '正在等待机身回传。若持续无法恢复，请检查机身盒子是否在线' :
        !gesture && !available() ? '机身正在处理上一条操作，请稍等，再重新按下 PTT' :
        '按住发射，松手停止上传；麦克风保持就绪';
      button.setAttribute('aria-pressed', String(held));
      button.classList.toggle('pressed', held);
    }
    if (requestedWhileBlocked) {
      requestedWhileBlocked = !available();
      onBlocked(requestedWhileBlocked ? buttons[0].title : '');
    }
  }

  function showStatus(message, warn) {
    diagnostic('stage', {phase: message});
    statusRevision++;
    onStatus?.(message, warn);
  }

  function hasRadioTx() {
    return state?.flags?.some(labels => labels.includes('TX'));
  }

  function release(reason = '') {
    const previous = gesture;
    if (!previous) return;
    diagnostic('release', {reason: reason || 'pointerup'}, previous);
    gesture = null;
    clearTimeout(previous.startupTimer);
    previous.finishSync?.();
    onLevel?.(0);
    if (previous.started) {
      const done = send('tx-stop', previous.token).then(() => true, () => false);
      lastStop = { sessionId: previous.sessionId, done };
    }
    if (onStatus) {
      const result = (reason ? previous.started ? reason : `未发送 PTT · ${reason} · ${previous.pendingStage}` : '') || (previous.radioConfirmed ? '机身已确认 TX' :
        previous.ready ? '本次未收到机身 TX 回显' :
        previous.started ? '按下请求未确认' : `未发送 PTT · 松手时${previous.pendingStage}`);
      if (previous.started) {
        const stop = lastStop;
        showStatus(`正在释放 · ${result}`);
        const revision = statusRevision;
        stop.done.then(ok => {
          if (!gesture && lastStop === stop && statusRevision === revision) {
            showStatus(`${ok ? '桥接已处理释放' : '释放请求失败'} · ${result}`, !ok || !previous.radioConfirmed);
          }
        });
      } else {
        showStatus(result, true);
      }
    }
    onActivity?.();
    microphone?.node?.port.postMessage?.({ active: false, session: previous.token });
    if (microphone && !microphone.ready) stopMicrophone('', false);
    const revision = monitorRevision;
    const pttStopped = previous.started ? lastStop.done : Promise.resolve();
    pttStopped.then(() => {
      if (!gesture && revision === monitorRevision) onLocalTransmit?.(false);
    });
    updateControls();
  }

  function setState(next) {
    state = next;
    if (gesture) {
      const ownsTx = gesture.sessionId && state?.tx_session === gesture.sessionId;
      if (ownsTx) gesture.confirmed = true;
      if (!hasRadioTx()) gesture.waitForTxClear = false;
      if (ownsTx && hasRadioTx() && !gesture.waitForTxClear && !gesture.radioConfirmed) {
        gesture.radioConfirmed = true;
        onError?.('');
        showStatus('机身已确认 TX');
      }
      if (state?.host_fresh) gesture.finishSync?.();
      if (!radioReady() ||
          (!gesture.started && (state.busy || (state.tx && state.tx_session !== lastStop?.sessionId))) ||
          (gesture.started && !state.host_fresh && !(ownsTx && state.tx_confirmed)) || (gesture.confirmed && !ownsTx)) {
        const ended = {
          'audio-timeout': '麦克风音频上传超时，桥接已释放 PTT',
          'host-feedback-timeout': '机身回传超时，桥接已释放 PTT',
          'nrl-offline': 'NRL 连接中断',
          'tx-limit': '已达到连续发射时限',
        }[state?.tx_end_reason];
        release(ended || (!state ? '网页状态查询中断' : !state.online ? '连接中断' :
          !state.host_fresh ? '机身回传中断' : gesture.confirmed && !ownsTx ? 'PTT 会话已结束或被替换' :
          !radioReady() ? '机身已关机或当前配置禁止发射' : '机身正在处理其他操作'));
      }
    }
    if (!state?.online || !state.tx_enabled || state.power === 'off') stopMicrophone('连接或机身状态已变化');
    updateControls();
  }

  function fail(current, error) {
    if (gesture !== current) return;
    const detail = error.name === 'NotAllowedError' ? '请允许浏览器使用麦克风，再按住 PTT' : error.message;
    const message = `${current.pendingStage}失败 [${error.name || 'Error'}]：${detail}`;
    diagnostic('failure', {reason: message, error: error.name || 'Error'}, current);
    release(message);
    (onError || notify)?.(message);
  }

  function syncHost(current) {
    if (gesture !== current || state?.host_fresh) return Promise.resolve();
    if (!current.sync) {
      current.sync = new Promise(resolve => {
        current.finishSync = () => { current.finishSync = null; current.sync = null; resolve(); };
      });
      send('ptt-sync', 'display').catch(error => fail(current, error));
    }
    return current.sync;
  }

  async function press(button) {
    if (gesture || closed || document.hidden) return;
    if (!available()) {
      diagnostic('blocked', {reason: button.title});
      showStatus(`未发出 · ${button.title}`, true);
      return;
    }
    onError?.('');
    const current = { token: crypto.randomUUID().replaceAll('-', ''), button, frames: [], at: performance.now() };
    gesture = current;
    diagnostic('press');
    monitorRevision++;
    onLocalTransmit?.(true);
    current.pendingStage = microphone?.ready ? '正在准备发射' : '正在打开麦克风';
    showStatus(current.pendingStage);
    onActivity?.(); updateControls();
    if (!state.host_fresh) syncHost(current);
    current.startupTimer = setTimeout(() => {
      fail(current, new Error(`PTT 准备超时 · ${current.pendingStage}`));
    }, 5000);
    try {
      const sessionId = crypto.subtle.digest('SHA-256', new TextEncoder().encode(current.token)).then(hash => {
        current.sessionId = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
      });
      const mic = await prepareMicrophone();
      await sessionId;
      if (gesture !== current) return;
      current.context = mic.context;
      current.pendingStage = '正在等待麦克风首帧'; showStatus(current.pendingStage);
      mic.node.port.postMessage({ active: true, session: current.token });
    } catch (error) { fail(current, error); }
  }

  async function sendFrame(current, data) {
    if (gesture !== current) return;
    if (!current.framesSeen) { current.framesSeen = true; diagnostic('first-mic-frame', {}, current); }
    if (onLevel) {
      current.level = pcmRms(data);
      if (current.ready) onLevel(current.level);
    }
    for (let offset = 0; offset < data.length; offset += 100) {
      const frame = data.subarray(offset, offset + 100);
      if (frame.length !== 100) break;
      current.frames.push(Uint8Array.from(frame, encodeALaw));
    }
    // Retain at most 75 ms so a slow connection cannot build a speech backlog.
    if (current.frames.length > 6) current.frames.splice(0, current.frames.length - 6);
    if (current.busy || !current.frames.length) return;
    current.busy = true;
    try {
      if (!current.started) {
        // Permission/worklet setup may outlive the fresh readback observed at
        // pointerdown. Recheck when the first actual microphone frame is ready.
        while (gesture === current && !state?.host_fresh) {
          current.pendingStage = '正在等待机身状态同步';
          showStatus(current.pendingStage);
          await syncHost(current);
        }
        if (gesture !== current) return;
        if (lastStop && !await lastStop.done && state?.tx) {
          throw new Error('上一轮 PTT 释放尚未确认，请重新按下');
        }
        if (gesture !== current) return;
        clearTimeout(current.startupTimer);
        current.started = true;
        current.waitForTxClear = hasRadioTx();
        showStatus('正在发送 PTT 按下请求');
        current.pendingStage = '正在发送 PTT 按下请求';
        await send('tx-start', current.token);
        if (gesture !== current) {
          send('tx-stop', current.token).catch(() => {});
          return;
        }
        current.ready = true;
        if (!current.radioConfirmed) showStatus('桥接已接受请求，等待机身 TX 回显');
        onLevel?.(current.level);
      }
      while (gesture === current && current.frames.length) {
        current.pendingStage = '正在上传麦克风音频';
        const frames = current.frames.splice(0, 6);
        const payload = new Uint8Array(frames.length * 100);
        frames.forEach((frame, i) => payload.set(frame, i * 100));
        await send('tx-audio', current.token, payload);
      }
    } catch (error) {
      fail(current, error);
    } finally {
      current.busy = false;
    }
  }

  for (const button of buttons) {
    button.addEventListener('pointerdown', event => {
      if (event.button !== 0 || button.disabled) return;
      // Capture the hold even if the finger drifts outside the PTT button.
      event.preventDefault();
      button.setPointerCapture(event.pointerId);
      press(button);
    });
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture', 'blur']) {
      button.addEventListener(type, event => release(type === 'pointerup' ? '' :
        event.softheadReason || (type === 'blur' ? '按钮失焦' : type === 'pointercancel' ? '浏览器取消触摸' : '触摸捕获结束')));
    }
    button.addEventListener('keydown', event => {
      if (![' ', 'Enter'].includes(event.key)) return;
      event.preventDefault();
      if (!event.repeat) press(button);
    });
  }
  if (spaceShortcut) {
    document.addEventListener('keydown', event => {
      if (event.code !== 'Space' || document.querySelector('dialog[open]')) return;
      const target = event.target;
      const playbackVolume = target.closest('input[type="range"][data-playback-volume]');
      if (!playbackVolume && target.closest('input, select, textarea, a, [contenteditable], dialog')) return;
      const focusedButton = target.closest('button');
      const panelButton = focusedButton?.matches('[data-action], [data-mic], .audio-mute, .ptt-mic-toggle, [data-playback-gain], [data-playback-denoise]');
      if (focusedButton && !panelButton && !buttons.includes(focusedButton)) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat) return;
      if (panelButton) focusedButton.blur();
      playbackVolume?.blur();
      if (!available() && !gesture) {
        showStatus(`未发出 · ${buttons[0].title}`, true);
        if (onBlocked) {
          requestedWhileBlocked = true;
          updateControls();
        } else {
          notify(buttons[0].title);
        }
        return;
      }
      press(buttons[0]);
    }, { capture: true });
  }
  window.addEventListener('keyup', event => {
    if ([' ', 'Enter', 'Escape'].includes(event.key)) release();
  });
  window.addEventListener('blur', () => release('页面失焦'));
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopMicrophone('页面进入后台'); });
  window.addEventListener('pagehide', () => {
    closed = true;
    stopMicrophone('页面已关闭');
  }, { once: true });
  updateControls();
  return { setState, prepareMicrophone, stopMicrophone };
}
