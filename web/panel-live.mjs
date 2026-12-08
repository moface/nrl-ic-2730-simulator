import { renderNetworkStatus } from './network-status.mjs';
import { reportDiagnostic, networkTimingFor } from './live-transport.mjs';
import { mountExtension } from './extensions.mjs';
import { displayMeterLevel, parseDisplayText } from './head-protocol.mjs';
import { mountReceiveAudio } from './receive-audio.mjs';
import { command, controlHeaders, setControlContext, watchPanelActivity, readLiveState, liveConnected } from './live-head.mjs';
import { mountPtt } from './ptt-controls.mjs';

const debug = './debug/';
const sideName = ['left', 'right'];
const knobScales = {
  vol: { field: 'volume', count: 10, rawMax: 74, travel: 270, defaultLevel: 5 },
  sql: { field: 'sql', count: 32, rawMax: 255, travel: 300, defaultLevel: 15 },
};
for (const scale of Object.values(knobScales)) {
  scale.values = Array.from({ length: scale.count }, (_, index) =>
    1 + Math.round(index * (scale.rawMax - 1) / (scale.count - 1)));
}

export function knobLevel(kind, raw) {
  const {count, rawMax} = knobScales[kind];
  return 1 + Math.min(count - 1, Math.max(0, Math.round((raw - 1) * (count - 1) / (rawMax - 1))));
}

export function stepKnob(kind, raw, direction) {
  const {values} = knobScales[kind];
  if (direction > 0) return values.find(value => value > raw) ?? raw;
  return values.findLast(value => value < raw) ?? raw;
}

const panelKeys = ['main', 'vfo', 'mr', 'moni', 'low', 'mw', 'menu'];
const supportedMic = new Set(['main', 'vfo', 'up', 'down', 'volup', 'voldown',
  'sqlup', 'sqldown', 'ent', 'clr', 'decimal', 'ce', 'f1', 'f2', 'home', ...'0123456789']);
const screenFlags = new Set(['MAIN', 'TX', 'BUSY', 'LOW', 'MID', 'NAR', 'AM', 'MR', 'SKIP',
  'DUP+', 'DUP−', 'T', 'TSQL', 'DTCS', 'TSQL-R', 'DTCS-R']);

const idlePollMs = 250;
const scanPollMs = 40;
const scanActivityMs = 2000;

const meterPairWindowMs = 85;

function pairReceiveMeters(state, frequencies, previous, now) {
  const values = state?.meter || [];
  const [left, right] = state?.flags || [];
  const sameMode = left && right && ['AM', 'NAR'].every(flag => left.includes(flag) === right.includes(flag));
  const canPair = state?.online && state.power === 'on' && !state.tx &&
    left && right && !left.includes('TX') && !right.includes('TX') &&
    frequencies[0] && frequencies[0] === frequencies[1] && sameMode &&
    values[0] != null && values[1] != null;
  const key = canPair ? frequencies[0] : null;
  if (!key || key !== previous?.key || values[0] === values[1] ||
      (values[0] === previous.values[0] && values[1] === previous.values[1])) {
    return { key, values, until: 0 };
  }
  // The two meter fields can arrive in consecutive patches. Bound the wait so real differences still display.
  const until = previous.until || now + meterPairWindowMs;
  return now < until ? { key, values: previous.values, until } : { key, values, until: 0 };
}

function scanOptionCells(raw) {
  // Bytes 0–5 are the large LCD cells. Scan selection can leave old data in the trailing cells.
  const cells = raw.slice(0, 6);
  return /^(?:ALL|BAND|MODE|DUP|TONE|HAM|B-LINK|BANK-[A-J]|PROG ?[0-9]{1,2}|PL[0-9O])$/.test(cells.trim())
    ? cells : null;
}

export function displayRows(lcd) {
  const ham = lcd.some(raw => scanOptionCells(raw)?.trim() === 'HAM');
  return lcd.map(raw => {
    const range = raw.slice(7).trim().match(/^P[0O][12]$/) ||
      (ham && raw.trim().match(/^P[0O][12]$/));
    const scanRange = range ? range[0].replace('O', '0') : null;
    const standalone = ham && /^P[0O][12]$|^PL[0O]$/.test(raw.trim());
    return { raw: standalone ? '' : raw, scanRange };
  });
}

function menuIsActive(lcd, wasActive) {
  const left = lcd[0] || '';
  const title = left.slice(0, 5).trim();
  if (/^MENU(?: |$)/.test(left)) return true;
  if (!/^[A-Z][A-Z0-9 ]*$/.test(title)) return false;
  // The sixth cell blinks between a dash and a space in the captured menus.
  return left[5] === '-' || (wasActive && (left[5] === ' ' || left.length === 5));
}

function drawBand(raw, labels, level, meterBytes, lcdMuted, scanRange) {
  const { frequency, fullFrequency, fine, channel } = parseDisplayText(raw);
  const text = scanOptionCells(raw) ?? raw.replace(/[^A-Z0-9 .+-]/g, ' ').trimEnd();
  const frequencyText = lcdMuted ? 'MUTE' : frequency || text;
  const cells = window.lcdFrequency(frequencyText);
  const meterLevel = displayMeterLevel(labels, level, meterBytes);
  const meter = Array.from({ length: 12 }, (_, index) => {
    const lit = index < (meterLevel ?? 0);
    return `<rect x="${index * 24}" y="228" width="20" height="24" opacity="${lit ? 1 : .16}"/>`;
  }).join('');
  const summary = [lcdMuted ? 'MUTE' : fullFrequency ? `${fullFrequency} MHz` : text, channel && `信道 ${channel}`, ...labels].filter(Boolean).join('，');
  return `<svg class="lcd-drawing" viewBox="0 0 520 280" preserveAspectRatio="none" role="img" aria-label="${summary || '无回显'}">
    ${window.lcdBandMarks(labels)}${cells}${window.lcdFineMarks(lcdMuted ? null : fine)}
    ${meter}${scanRange && !lcdMuted ? `<g class="scan-range-blink">${window.lcdNumber(scanRange, 366, 198, 150, 60)}</g>` : channel ? window.lcdNumber(channel, 366, 198, 150, 60) : ''}
    </svg>`;
}

// Keep the page header reachable, but open directly at the radio title.
export function positionPanelOnOpen() {
  if (document.body.classList.contains('mobile-page')) return;
  const panel = document.getElementById('ic2730-panel');
  if (!panel || location.hash && location.hash !== '#ic2730-panel') return;
  if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
  const url = new URL(location.href); url.hash = 'ic2730-panel';
  history.replaceState(history.state, '', url);
  let interacted = false;
  const userInteraction = () => { interacted = true; };
  for (const type of ['wheel', 'touchstart', 'pointerdown', 'keydown']) {
    window.addEventListener(type, userInteraction, { once: true, passive: true });
  }
  const align = () => {
    if (interacted) return;
    const top = Math.max(0, Math.round(window.scrollY + panel.getBoundingClientRect().top - 16));
    // Short desktop pages still need enough scroll range to move the header out.
    document.body.style.minHeight = `calc(100svh + ${top}px)`;
    window.scrollTo({ top, left: 0, behavior: 'instant' });
  };
  requestAnimationFrame(() => requestAnimationFrame(align));
  window.addEventListener('load', align, { once: true });
  document.fonts?.ready.then(align).catch(() => {});
}

export function mountRealPanel() {
  const $ = selector => document.querySelector(selector);
  const notice = $('#notice');
  const syncButton = document.createElement('button');
  syncButton.type = 'button';
  syncButton.className = 'sync-radio';
  syncButton.textContent = '一键关机再开';
  syncButton.hidden = true;
  notice.after(syncButton);
  let refreshSyncPending = true;
  let message = '';
  let operationError = '';
  let restartFailure = null;
  let pttBlocked = '';
  let pttError = '';
  let loginExpired = false;
  let hasPolled = false;
  const show = text => {
    message = text;
    operationError = '';
    renderNotice();
  };
  const warn = text => {
    operationError = text;
    renderNotice();
  };

  function renderNotice() {
    const backgroundSync = state?.dial_sync_phase === '等待调谐计数确认';
    if (hasPolled && state && message === '正在读取软机头状态…') message = '';
    if (state?.power_confirmed) {
      if (message.startsWith('已联网')) message = '';
      if (operationError.startsWith('已联网，但未确认机身电源状态')) operationError = '';
    }
    let issue = '';
    if (state?.page_control?.owned === false) issue = state.page_control.message;
    else if (loginExpired) issue = '登录已过期，请刷新页面重新登录。';
    else if (hasPolled && !state) issue = '网页与桥接连接中断。请检查网络，连接恢复后再操作。';
    else if (state?.live_available === false) issue = '尚未配置 NRL 实机连接。请检查服务端的 NRL 配置。';
    else if (!networkPending && state?.network_enabled) {
      if (!state.online) issue = 'NRL 连接暂时中断，正在重连；恢复后将自动同步机身状态。';
      else if (state.host_nrl_online === false) {
        issue = 'NRL 确认机身盒子已离线，正在等待恢复；不能据此判断机身电源。';
      } else if (state.power_query === 'timeout') {
        issue = state.power === 'unknown' ? 'NRL 已连接，但尚未收到有效机身显示；正在自动重试，请检查机身盒子及网络。' :
          '尚未确认机身的新显示，正在自动重试；当前保留上次显示。';
      } else if (state.power === 'unknown' && !state.wake_phase) {
        issue = 'NRL 已连接，正在同步机身显示状态…';
      } else if (state.wake_result === 'no-handshake' || state.wake_result === 'no-display') {
        issue = '机身开机回显不完整。请确认机身盒子在线，再长按电源重试。';
      } else if (state.power === 'on' && (state.locked || !state.dial_ready)) {
        const fixes = [];
        if (state.locked) fixes.push('面板已锁定，请长按 MENU 解锁。');
        if (!state.dial_ready && !backgroundSync) fixes.push(state.dial_sync_result && state.dial_sync_result !== 'ok'
          ? '调谐旋钮未同步。点击「一键关机再开」恢复。'
          : '调谐旋钮未同步。点击「一键关机再开」，确认机身重启后再调谐。');
        issue = fixes.join(' ');
      }
    }
    if (state && restartFailure && (state.dial_ready || !state.network_enabled || state.station !== restartFailure.station)) restartFailure = null;
    const warning = (state && restartFailure && restartFailure.station === state.station ? restartFailure.message : '') || issue || operationError || pttError || pttBlocked;
    const text = restarting ? message : state?.dial_sync_phase && !backgroundSync ? '正在同步机身显示与调谐计数…' : warning || message;
    if (notice.textContent !== text) notice.textContent = text;
    notice.classList.toggle('notice-warning', !!warning || restarting);
    syncButton.hidden = !!state?.dial_sync_phase || !(state?.network_enabled && state?.online && state.power === 'on' && !state.dial_ready) && !restarting;
    syncButton.disabled = state?.page_control?.owned === false || restarting || networkPending || !!state?.busy || !!state?.tx || !!state?.tx_releasing || state?.power_confirmed === false;
    syncButton.textContent = restarting ? '重启中…' : '一键关机再开';
  }
  const controls = $('.controls-bar');
  controls.setAttribute('aria-label', '实机控制');
  const receive = mountReceiveAudio(controls, debug + 'audio', { compact: true, followRadio: true, initialDenoise: !document.body.classList.contains('mobile-page') });
  const liveBadge = $('.mock-badge');
  const networkButton = document.createElement('button');
  networkButton.type = 'button';
  networkButton.className = 'network-button';
  networkButton.textContent = '联网';
  networkButton.disabled = true;
  $('#recordingLink').before(networkButton);
  let networkPending = false;
  let restarting = false;
  const displayCache = [null, null];
  let menuActive = false;
  let fastPollUntil = 0;
  let pttPollUntil = 0;
  let refreshTimer;
  let previousFrequencies = [];
  let receiveMeters = null;
  const pending = [];
  const angles = [0, 0];
  const knobPositions = Object.fromEntries(Object.values(knobScales).flatMap(scale =>
    sideName.map(side => [`${scale.field}-${side}`, scale.values[scale.defaultLevel - 1]])));
  let state = null;
  let extension = null;
  watchPanelActivity(() => state, debug + 'live/action');
  let running = false;
  let closed = false;

  document.title = 'IC-2730E · 实机面板';
  $('.mic-settings').hidden = true;
  for (const button of document.querySelectorAll('[data-mic]')) {
    button.disabled = !supportedMic.has(button.dataset.mic);
  }
  const pttStatus = document.createElement('span');
  pttStatus.className = 'ptt-status';
  pttStatus.setAttribute('role', 'status');
  pttStatus.textContent = 'PTT 待命';
  $('#ptt').before(pttStatus);
  const transmit = mountPtt({
    buttons: [$('#ptt'), $('#micPtt')], send: (action, value, audio) =>
      command(action, value, audio, debug + 'live/action'),
    onLocalTransmit: active => receive?.setLocalTransmit(active),
    worklet: debug + 'mic-worklet.js', notify: warn, onLevel: receive?.setTransmitLevel, spaceShortcut: true,
    onDiagnostic: event => reportDiagnostic(debug + 'live/action', event),
    onError: text => { pttError = text; renderNotice(); },
    onStatus: (text, warn) => {
      pttStatus.textContent = text;
      pttStatus.classList.toggle('ptt-status-warning', !!warn);
    },
    onActivity: () => {
      pttPollUntil = performance.now() + 1800;
      if (refreshTimer !== undefined) {
        clearTimeout(refreshTimer);
        refresh();
      }
    },
    onBlocked: text => {
      pttBlocked = text;
      renderNotice();
    },
  });
  const networkDialog = document.createElement('dialog');
  networkDialog.innerHTML = `
    <form method="dialog">
      <h2></h2>
      <p></p>
      <div class="network-options">
        <button type="submit" value="cancel" autofocus>取消</button>
        <button type="submit" value="direct" hidden>直接脱网</button>
        <button type="submit" value="confirm">确定</button>
      </div>
    </form>`;
  document.body.append(networkDialog);

  function confirmNetwork(title, message, cancel, confirm) {
    networkDialog.querySelector('[value=direct]').hidden = true;
    networkDialog.querySelector('[value=confirm]').hidden = false;
    networkDialog.querySelector('h2').textContent = title;
    networkDialog.querySelector('p').textContent = message;
    networkDialog.querySelector('[value=cancel]').textContent = cancel;
    networkDialog.querySelector('[value=confirm]').textContent = confirm;
    networkDialog.returnValue = 'cancel';
    networkDialog.showModal();
    return new Promise(resolve => networkDialog.addEventListener('close', () => {
      resolve(networkDialog.returnValue === 'confirm');
    }, { once: true }));
  }

  function chooseDisconnect(shutdownAllowed, detail = '') {
    networkDialog.querySelector('h2').textContent = '选择脱网方式';
    networkDialog.querySelector('p').textContent = shutdownAllowed
      ? '机身当前开着。可先关机再脱网，也可直接脱网保留机身开机。'
      : detail + ' 可取消等待回显，或直接脱网；不会发送电源指令。';
    networkDialog.querySelector('[value=confirm]').hidden = !shutdownAllowed;
    networkDialog.querySelector('[value=cancel]').textContent = '取消';
    networkDialog.querySelector('[value=direct]').hidden = false;
    networkDialog.querySelector('[value=confirm]').textContent = '关机后脱网';
    networkDialog.returnValue = 'cancel';
    networkDialog.showModal();
    return new Promise(resolve => networkDialog.addEventListener('close', () => {
      resolve(networkDialog.returnValue);
    }, { once: true }));
  }

  async function connectNetwork() {
    const endpoint = debug + 'live/action';
    try {
      await command('network', 'on', undefined, endpoint);
    } catch (error) {
      if (!error.confirmNetwork) throw error;
      if (!await confirmNetwork('机头联网检查', error.message, '取消', '确认联网')) {
        show('软机头保持脱网。关闭机头后可再次点击联网。');
        return false;
      }
      await command('network', 'force-on', undefined, endpoint);
    }
    return true;
  }

  async function waitForRadio(predicate, timeout) {
    const deadline = performance.now() + timeout;
    while (!closed && performance.now() < deadline) {
      if (state?.online && predicate(state)) return state;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    return null;
  }

  syncButton.addEventListener('click', async () => {
    if (state?.page_control?.owned === false || networkPending || powerPending || !state?.online || state.power !== 'on' ||
        state.busy || state.tx || state.tx_releasing || state.flags?.some(flags => flags.includes('TX'))) return;
    const station = state.station;
    const levels = { ...knobPositions };
    restartFailure = null;
    restarting = true;
    networkPending = true;
    pending.length = 0;
    show('正在关机，等待屏幕熄灭…');
    render();
    try {
      await command('power', 'off', undefined, debug + 'live/action');
      const off = await waitForRadio(radio => radio.station === station && radio.power === 'off' && !radio.busy, 15000);
      if (closed) return;
      if (!off) throw new Error('未确认机身关机，已停止重启。请检查连接后再试。');
      show('已确认关机，准备重新开机…');
      await new Promise(resolve => setTimeout(resolve, 900));
      if (closed) return;
      if (state?.station !== station || !state?.online || state.power !== 'off' || state.tx || state.tx_releasing) {
        throw new Error('机身状态已变化，未发送开机指令，请核对屏幕。');
      }
      await command('power-on-levels', levels, undefined, debug + 'live/action');
      show('正在开机，等待调谐基线和屏幕回显…');
      const result = await waitForRadio(radio => radio.station === station &&
        (radio.power === 'on' && radio.dial_ready && !radio.busy || ['no-handshake', 'no-display'].includes(radio.wake_result)), 30000);
      if (closed) return;
      if (!result?.dial_ready || result.power !== 'on') throw new Error('未确认完整开机回显，请检查机身盒子及网络后再试。');
      show('机身已重新开机，左右调谐旋钮已同步');
    } catch (error) {
      restartFailure = { station, message: error.message };
      warn(error.message);
    } finally {
      restarting = false;
      networkPending = false;
      render();
    }
  });

  async function connectAndPowerOn() {
    if (!await confirmNetwork('联网并开机', '软机头已脱网。要联网并开启机身吗？', '取消', '联网并开机')) return;
    networkPending = true;
    render();
    try {
      if (!await connectNetwork()) return;
      show('正在联网，等待读取机身电源状态…');
      const known = await waitForRadio(current => current.power === 'on' || current.power === 'off', 4500);
      if (closed) return;
      const current = known ?? (state?.online ? state : null);
      if (!current) throw new Error('尚未连上 NRL，机身开机请求未发送');
      if (current.power === 'on') {
        show('软机头已联网，机身已开机');
        return;
      }
      if (current.busy || current.tx || current.tx_releasing) throw new Error('软机头已联网，机身正在操作，请稍后再开机');
      await command('power-on-levels', { ...knobPositions }, undefined, debug + 'live/action');
      show('已联网，等待机身开机回显…');
      const result = await waitForRadio(radio => radio.power === 'on' || ['no-handshake', 'no-display'].includes(radio.wake_result), 15000);
      if (closed) return;
      show(result?.power === 'on' ? '软机头已联网，机身已开机' : '软机头已联网，未收到机身开机回显');
    } catch (error) {
      warn(error.message);
    } finally {
      networkPending = false;
      render();
    }
  }

  networkButton.addEventListener('click', async () => {
    if (networkPending || networkDialog.open || !state) return;
    const enable = !state.network_enabled;
    networkPending = true;
    render();
    try {
      const endpoint = debug + 'live/action';
      if (!enable) {
        pending.length = 0;
        transmit.setState(null);
        let shutdownAllowed = false;
        let detail = '';
        show('正在确认机身电源状态…');
        try {
          await command('network', 'off-if-powered-off', undefined, endpoint);
          state = null;
          show('机身已关机或离线，软机头已脱网');
          return;
        } catch (error) {
          shutdownAllowed = error.confirmShutdown === true;
          detail = error.message;
        }
        const choice = await chooseDisconnect(shutdownAllowed, detail);
        if (!['direct', 'confirm'].includes(choice) || choice === 'confirm' && !shutdownAllowed) return;
        if (choice === 'direct') {
          await command('network', 'off', undefined, endpoint);
        } else {
          show('正在关机，等待机身回显…');
          await command('network', 'shutdown-and-off', undefined, endpoint);
        }
        state = null;
        show(choice === 'direct' ? '已直接脱网，未发送机身关机指令' : '机身已关机，软机头已脱网');
        return;
      }
      if (await connectNetwork()) {
        show('正在连接并查询机身电源状态…');
        const known = await waitForRadio(radio => ['on', 'off'].includes(radio.power) || radio.power_query === 'timeout', 5000);
        if (closed) return;
        if (known?.power === 'on') show('已联网，已确认机身开机');
        else if (known?.power === 'off') show('已联网，已确认机身关机');
        else warn('已联网，但未确认机身电源状态，未发送开机指令。');
      }
    } catch (error) {
      warn(error.message);
    } finally {
      networkPending = false;
      render();
    }
  });
  show('正在读取软机头状态…');

  function mainSide() {
    const index = state?.flags?.findIndex(flags => flags.includes('MAIN')) ?? -1;
    return index < 0 ? null : index;
  }

  function renderRecordingLink() {
    const link = $('#recordingLink');
    if (!link) return;
    const recording = state?.recording;
    const status = !recording ? 'unknown' : recording.error ? 'error' : recording.enabled ? 'on' : 'off';
    const text = {on: '开启中', off: '已关闭', error: '异常', unknown: '状态未知'}[status];
    const caption = `录音${text}`;
    if (link.textContent !== caption) link.textContent = caption;
    link.dataset.recordingStatus = status;
    link.title = status === 'on' ? '录音已开启，有可归属的音频时自动保存；点击打开录音页' :
      status === 'off' ? '录音已关闭；点击打开录音页' :
      status === 'error' ? '录音异常；点击录音页查看详情' : '暂未取得录音状态；点击打开录音页';
    link.setAttribute('aria-label', `录音${text}，新窗口打开录音页`);
  }

  function render() {
    renderRecordingLink();
    renderNotice();
    extension?.render?.(state);
    const online = !!state?.online;
    const on = state?.power === 'on';
    const networkEnabled = !!state?.network_enabled;
    const readOnly = state?.page_control?.owned === false;
    $('#radio').inert = readOnly;
    $('#handmic').inert = readOnly;
    if (readOnly) pending.length = 0;
    networkButton.dataset.actionTone = networkEnabled ? 'disconnect' : 'connect';
    networkButton.textContent = networkPending ? '切换中…' : networkEnabled ? '脱网' : '联网';
    networkButton.disabled = state?.page_control?.owned === false || networkPending || !state || state.live_available === false;
    receive?.setRadioReady(!networkPending && online && on);
    const main = mainSide();
    const rows = displayRows(state?.lcd || []);
    const lcd = rows.map(row => row.raw);
    menuActive = online && on && menuIsActive(lcd, menuActive);
    window.showMenuSoftKeys(menuActive);
    const flags = state?.flags || [];
    const tx = flags.some(values => values.includes('TX'));
    document.body.classList.toggle('power-off', !online || !on);
    $('#powerLamp').classList.toggle('on', on);
    $('#radio').classList.toggle('tx', tx);
    $('#micPowerLed').classList.toggle('lit', on);
    $('#micTxLed').classList.toggle('lit', tx);
    $('#lockIcon').style.opacity = on && state.locked ? 1 : 0;
    $('#status-main').textContent = main === null ? '主段待同步' : `${main ? '右' : '左'}段 MAIN`;
    const frequency = main === null ? null : parseDisplayText(lcd[main] || '').fullFrequency;
    $('#status-freq').textContent = frequency ? `${frequency} MHz` : '—';
    const phases = { handshake: '等待开机握手', pressing: '开机长按', waiting: '等待机身回显' };
    $('#status-mode').textContent = state && !networkEnabled ? '已脱网' : !online ? '连接中或离线' :
      phases[state.wake_phase] || (state.host_nrl_online === false ? '机身盒子离线' : on ? '机身开机' : state.power === 'off' ? '机身关机' : state.power_query === 'timeout' ? '机身电源未确认' : '正在查询机身电源');
    renderNetworkStatus(liveBadge, state, networkTimingFor(debug + 'live/action'));
    for (let i = 0; i < 2; i++) {
      const raw = lcd[i] || '';
      const scanRange = rows[i]?.scanRange;
      const labels = (flags[i] || []).filter(label => screenFlags.has(label));
      const level = receiveMeters?.values[i] ?? null;
      const meterBytes = state?.meter_bytes?.[i];
      const lcdMuted = on && tx && !labels.includes('TX');
      const signature = JSON.stringify([raw, labels, level, meterBytes?.[1] & 0x40, lcdMuted, scanRange]);
      if (signature !== displayCache[i]) {
        const band = $(`#band${i}`);
        band.innerHTML = drawBand(raw, labels, level, meterBytes, lcdMuted, scanRange);
        band.classList.toggle('is-main', main === i);
        displayCache[i] = signature;
      }
      const dial = $(`[data-knob="dial"][data-band="${i}"]`);
      dial.setAttribute('aria-valuetext', parseDisplayText(raw).fullFrequency || '未同步');
      for (const [kind, {field, count: maximum, travel}] of Object.entries(knobScales)) {
        const knob = $(`[data-knob="${kind}"][data-band="${i}"]`);
        const level = knobLevel(kind, knobPositions[`${field}-${sideName[i]}`]);
        knob.setAttribute('aria-valuemin', '1');
        knob.setAttribute('aria-valuemax', String(maximum));
        knob.setAttribute('aria-valuenow', String(level));
        knob.setAttribute('aria-valuetext', `${level} / ${maximum}`);
        knob.title = `${level} / ${maximum} · 左半减，右半加`;
        knob.style.setProperty('--angle', `${(level - 1) * travel / (maximum - 1) - travel / 2}deg`);
      }
    }
  }

  async function refresh() {
    refreshTimer = undefined;
    if (closed) return;
    const started = performance.now();
    try {
      const previous = state;
      state = await readLiveState(debug + 'live/state');
      if (previous && (previous.network_enabled !== state.network_enabled ||
          previous.online !== state.online || previous.power !== state.power ||
          previous.control_context !== state.control_context || previous.station !== state.station)) {
        window.dispatchEvent(new Event('panel-input-cancel'));
      }
      if (!previous?.online || previous.station !== state.station) refreshSyncPending = true;
      setControlContext(state.control_context);
      if (state.live_available === false) {
        closed = true;
        show('尚未配置 NRL 实机连接，可返回仿真页使用');
      }
      if (!state.network_enabled && (previous === null || previous.network_enabled)) {
        show(state.offline_reason === 'host-offline-idle' ? '机身盒子离线且超过闲置时限，软机头已自动脱网' :
          state.offline_reason === 'power-off-idle' ?
          '机身关机且超过闲置时限，软机头已自动脱网' : '软机头已脱网');
      }
      const frequencies = (state.lcd || []).map(raw => parseDisplayText(raw).fullFrequency);
      receiveMeters = pairReceiveMeters(state, frequencies, receiveMeters, performance.now());
      if (state.online && state.power === 'on' && frequencies.some((frequency, side) =>
        frequency && previousFrequencies[side] && frequency !== previousFrequencies[side])) {
        fastPollUntil = Math.max(fastPollUntil, performance.now() + scanActivityMs);
      }
      previousFrequencies = frequencies;

    } catch (error) {
      if (error.status === 401) { closed = true; loginExpired = true; }
      state = null;
      window.dispatchEvent(new Event('panel-input-cancel'));
      refreshSyncPending = true;
      fastPollUntil = 0;
      previousFrequencies = [];
      receiveMeters = null;
      pending.length = 0;
    }
    hasPolled = true;
    transmit.setState(networkPending || state?.page_control?.owned === false ? null : state);
    render();
    if (state?.key_release_error) show(state.key_release_error, true);
    if (refreshSyncPending && state?.network_enabled && state.online && !networkPending &&
        !state.busy && !state.tx && !state.tx_releasing) {
      refreshSyncPending = false;
      command('display-poll', 'status', undefined, debug + 'live/action').catch(() => { refreshSyncPending = true; });
    }
    const now = performance.now();
    const fast = !document.hidden && state?.online && state.power === 'on' &&
      (now < Math.max(fastPollUntil, pttPollUntil) || state.tx || state.tx_releasing || !!receiveMeters?.until);
    if (!closed) refreshTimer = setTimeout(refresh, liveConnected(debug + 'live/action') ? 0 : fast ? Math.max(12, scanPollMs - (now - started)) : idlePollMs);
  }

  function ready() {
    if (state?.page_control?.owned !== false && !networkPending && state?.online && !state.busy && !state.tx && !state.tx_releasing && state.power === 'on') return true;
    warn('机身暂时无法操作。请确认已联网、已开机，并等待当前操作完成。');
    return false;
  }

  async function send(action, value) {
    try {
      receive?.prepareForOperation?.();
      await command(action, value, undefined, debug + 'live/action');
      receive?.prepareForOperation?.();
      operationError = '';
      renderNotice();
      return true;
    } catch (error) {
      warn(error.message || '操作未送达，请检查连接后重试');
      return false;
    }
  }

  function canStageLevels(kind) {
    return state?.page_control?.owned !== false && kind in knobScales && !networkPending && !powerPending && !state?.busy &&
      (!state?.network_enabled || state.power === 'off');
  }

  async function drain() {
    if (running) return;
    running = true;
    try {
      while (pending.length && !closed) {
        const { kind, band, delta, time, key } = pending.shift();
        if (performance.now() - time > (kind === 'mic' ? 1400 : 500)) continue;
        if (kind === 'mic' && state?.online && state.busy && !state.wake_phase && !state.tx) {
          pending.unshift({ kind, key, time });
          await new Promise(resolve => setTimeout(resolve, 50));
          continue;
        }
        const staging = canStageLevels(kind);
        if (!staging && !ready()) continue;
        if (kind === 'mic') {
          if (await send('mic', key)) await new Promise(resolve => setTimeout(resolve, 175));
          continue;
        }
        const side = sideName[band];
        if (kind === 'dial') {
          if (state.locked) { renderNotice(); continue; }
          if (!state.dial_ready) { renderNotice(); continue; }
          if (await send('dial', `${side}-${delta > 0 ? 'up' : 'down'}`)) {
            angles[band] += delta * 12;
            $(`[data-knob="dial"][data-band="${band}"]`).style.setProperty('--angle', `${angles[band]}deg`);
          }
        } else {
          const {field, count} = knobScales[kind];
          const action = `${field}-${side}`;
          const current = knobPositions[action];
          const next = stepKnob(kind, current, delta);
          if (next !== current && (staging || await send(action, next))) {
            knobPositions[action] = next;
            const description = `${band ? '右' : '左'}段${kind === 'sql' ? '静噪' : '音量'} ${knobLevel(kind, next)}/${count}`;
            show(staging ? `${description}，开机时应用` : description);
            render();
          }
        }
      }
    } finally {
      running = false;
    }
  }

  let powerPending = false;
  window.realPanel = {
    async key(key, band, held) {
      if (state?.page_control?.owned === false || networkPending || networkDialog.open) return;
      if (key === 'power') {
        if (!held) {
          if (state?.power === 'on') { receive?.toggleMute(); }
          return;
        }
        if (state?.network_enabled === false) {
          await connectAndPowerOn();
          return;
        }
        if (!state?.online || state.busy || state.tx || state.tx_releasing || powerPending) return;
        powerPending = true;
        pending.length = 0;
        try {
          const sent = state.power === 'on' ? await send('power', 'off') : await send('power-on-levels', { ...knobPositions });
          if (sent) {
            show('电源请求已送出，等待机身回显');
          }
        } finally { powerPending = false; }
        return;
      }
      if (key === 'menu' && held && state?.locked && state.online && state.power === 'on' && !state.busy) {
        await send('key-hold', 'menu');
        return;
      }
      if (!panelKeys.includes(key) || !ready()) return;
      const value = ['main', 'vfo', 'mr'].includes(key) ? `${sideName[band]}-${key}` : key;
      pending.length = 0;
      if (held && key === 'vfo') fastPollUntil = performance.now() + 4000;
      if (await send(held ? 'key-hold' : 'key', value)) show('按键已送出，等待机身回显');
    },
    turn(kind, band, delta, repeat = false) {
      if (repeat && (running || pending.length)) return;
      if (powerPending || (!canStageLevels(kind) && !ready()) || pending.length >= 6) return;
      pending.push({ kind, band, delta, time: performance.now() });
      drain();
    },
    mic(key, held) {
      if (state?.page_control?.owned === false || networkPending || !supportedMic.has(key)) return;
      if (key === 'clr' && state?.online && state.power === 'on' && !state.dial_ready &&
          !state.busy && !state.tx && !state.tx_releasing) {
        send('mic', 'clr');
        return;
      }
      if (key === 'home') {
        if (!held) { show('HOME 短按键码待确认'); return; }
        const main = mainSide();
        if (main !== null) return this.key('mr', main, true);
        show('等待 MAIN 回显');
        return;
      }
      if (key === 'vfo' && held) return this.key('menu', 0, true);
      if (!state?.online || state.power !== 'on' || state.tx || state.tx_releasing || pending.length >= 6) return;
      pending.push({ kind: 'mic', key, time: performance.now() });
      drain();
    },
  };
  window.addEventListener('pagehide', () => { closed = true; pending.length = 0; }, { once: true });
  document.addEventListener('visibilitychange', () => { if (document.hidden) pending.length = 0; });
  render();
  document.body.dataset.panelReady = '1';
  refresh();
  mountExtension('panel', {
    api: debug, getState: () => state, getBusy: () => networkPending,
    setBusy: value => { networkPending = value; render(); },
    networkButton, notify: warn,
  }).then(value => { extension = value; extension?.render?.(state); }).catch(error => warn(error.message));

}
