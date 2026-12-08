import { transportFor } from './live-transport.mjs';
import { mountReceiveAudio } from './receive-audio.mjs';
import { mountPtt } from './ptt-controls.mjs';
import { machineStatus, mainDisplay, recordingStatus, renderNetworkStatus } from './operator-display.mjs';

const api = new URL('./', import.meta.url);
const $ = selector => document.querySelector(selector);
const headers = { 'X-Softhead-Audio': '1', 'Content-Type': 'application/json' };
let state = null, closed = false, polling = null, displayKey = '';
const notice = $('#operatorNotice');
let generalNotice = '', pttError = '', pttBlocked = '';
function renderNotice() {
  const text = pttError || pttBlocked || generalNotice;
  notice.textContent = text; notice.hidden = !text;
}
function warn(text = '') { generalNotice = text; renderNotice(); }
const receive = mountReceiveAudio($('#audioControls'), new URL('audio', api).href, {
  compact: true, followRadio: true, explicitUnlock: true, initialDenoise: !/iPhone|iPad|iPod/i.test(navigator.userAgent),
});
const transport = transportFor(new URL('live/action', api), () => ({ ...headers }));
async function httpSend(action, value) {
  const response = await fetch(new URL('live/action', api), {
    method: 'POST', headers: action === 'tx-stop' ? { ...headers, 'X-Softhead-Release': '1' } : headers,
    body: JSON.stringify({ action, value }), keepalive: action === 'tx-stop', signal: AbortSignal.timeout(700),
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result || result.error) throw new Error(response.status === 401 ? '登录已过期，请刷新页面重新登录' : result?.error || `请求失败（HTTP ${response.status}）`);
}
async function send(action, value, audio) {
  return transport.send(action, value, audio, httpSend);
}
const transmit = mountPtt({
  onLocalTransmit: active => receive.setLocalTransmit(active),
  buttons: [$('#operatorPtt')], send, worklet: new URL('mic-worklet.js', api).href,
  notify: warn,
  onDiagnostic: event => transport.report(event),
  onError: text => { pttError = text; renderNotice(); },
  onBlocked: text => { pttBlocked = text; renderNotice(); }, onLevel: receive.setTransmitLevel, spaceShortcut: true,
  onStatus(text, warning) {
    $('#pttStatus').textContent = text || '按住发射，松手停止';
    $('#pttStatus').classList.toggle('warning', Boolean(warning));
  },
  onActivity() { if (state?.network_enabled) send('activity', 'web').catch(() => {}); },
});
// Keep microphone readiness beside the shared transmit status.
$('.transmit-heading > span:first-child').replaceWith($('.ptt-mic-toggle'));
function render() {
  renderNetworkStatus($('#operatorNetwork'), state, transport.networkTiming());
  const status = machineStatus(state);
  $('#machineStatus').dataset.state = status.code;
  $('#machineStatus span').textContent = status.text;
  $('#station').textContent = state?.station || '';
  const recording = recordingStatus(state?.recording);
  $('#recordingStatus').dataset.state = recording.code;
  $('#recordingStatus span').textContent = recording.text;
  const display = mainDisplay(state);
  const lit = state?.online && state.power === 'on';
  $('#mainScreen').dataset.lit = String(Boolean(lit));
  $('#mainScreen').setAttribute('aria-label', display.summary || (lit ? '等待 MAIN 频道回显' : status.text));
  const key = display.svg;
  if (key !== displayKey) { $('#lcdContent').innerHTML = key; displayKey = key; }
  $('#mainLabel').textContent = display.side === null ? 'MAIN 频道' : `${display.side ? '右段' : '左段'} · MAIN`;
  $('#displayHint').textContent = !state?.network_enabled ? '等待主机联网' : !state.online ? '正在连接 NRL' :
    state.power === 'off' ? '机身未开机' : state.power !== 'on' ? '等待确认机身状态' : display.side === null ? '等待 MAIN 频道回显' : '跟随当前 MAIN 频道';
  const tx = state?.flags?.some(flags => flags.includes('TX')) || (state?.tx && state.tx_confirmed);
  $('#mainScreen').dataset.tx = String(Boolean(lit && tx));
  $('#txState').textContent = tx ? '发射中' : state?.tx ? '正在请求发射' : state?.tx_releasing ? '正在释放 PTT' : lit ? '待机' : '不可发射';
  $('#txState').dataset.tx = String(Boolean(tx));
  receive.setRadioReady(Boolean(lit));
  transmit.setState(state);
  if (state && !state.tx_enabled && state.network_enabled) warn('当前机头未启用发射，仍可监听。');
  else if (notice.textContent === '当前机头未启用发射，仍可监听。') warn();
}
async function refresh() {
  try {
    state = await transport.state();
    if (state.control_context) headers['X-Softhead-Context'] = state.control_context;
    else delete headers['X-Softhead-Context'];
    if (notice.textContent.startsWith('无法读取') || notice.textContent.startsWith('页面连接')) warn();
    render();
  } catch (error) {
    transmit.setState(null);receive.setRadioReady(false);state = null;
    renderNetworkStatus($('#operatorNetwork'), null, transport.networkTiming());
    $('#mainScreen').dataset.lit = 'false';$('#mainScreen').dataset.tx = 'false';$('#lcdContent').innerHTML = '';displayKey = '';
    $('#mainScreen').setAttribute('aria-label','回显连接中断');
    $('#displayHint').textContent = '等待恢复机身状态';
    $('#txState').textContent = '状态待确认';$('#txState').dataset.tx = 'false';
    $('#recordingStatus').dataset.state = 'unknown';$('#recordingStatus span').textContent = '录音状态待确认';
    $('#machineStatus').dataset.state = 'waiting';$('#machineStatus span').textContent = '页面连接中断';
    warn(error.message);
    if (/登录已过期/.test(error.message)) closed = true;
  }
  if (!closed) polling = setTimeout(refresh, transport.connected ? 0 : !document.hidden && state?.online && state.power === 'on' ? 80 : 500);
}
window.addEventListener('pagehide', () => { closed = true; clearTimeout(polling); }, { once: true });
for (const type of ['pointerdown', 'keydown']) document.addEventListener(type, event => {
  if (!event.isTrusted || event.repeat) return;
  if (state?.network_enabled) send('activity','web').catch(() => {});
}, { passive: true });
document.addEventListener('contextmenu', event => event.preventDefault());
document.addEventListener('selectstart', event => event.preventDefault());
render();refresh();
