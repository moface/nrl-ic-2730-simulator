import { lcdFrequency, lcdFineMarks, lcdBandMarks, lcdNumber } from './lcd-render.mjs';
import { parseDisplayText, displayMeterLevel } from './head-protocol.mjs';

export function machineStatus(state) {
  if (!state?.network_enabled) return { code: 'offline', text: '未联网' };
  if (!state.online) return { code: 'waiting', text: '连接中' };
  if (state.host_nrl_online === false) return { code: 'waiting', text: '机身盒子离线' };
  if (state.power_confirmed === false && state.power_query === 'timeout') return { code: 'waiting', text: '状态未确认 · 自动重试中' };
  if (state.power === 'off') return { code: 'off', text: '联网未开机' };
  if (state.power === 'on') return { code: 'on', text: '开机' };
  return { code: 'waiting', text: '联网 · 状态待确认' };
}

export function mainSide(state) {
  const sides = (state?.flags || []).map((flags, index) => flags.includes('MAIN') ? index : -1).filter(index => index >= 0);
  return sides.length === 1 ? sides[0] : null;
}

export function mainDisplay(state) {
  const side = mainSide(state);
  if (!state?.online || state.power !== 'on' || side === null) return { side, svg: '', summary: '' };
  const raw = state.lcd?.[side] || '';
  const labels = state.flags[side] || [];
  const { frequency, fullFrequency, fine, channel } = parseDisplayText(raw);
  const text = frequency || raw.replace(/[^A-Z0-9 .+-]/g, ' ').trimEnd();
  const level = displayMeterLevel(labels, state.meter?.[side], state.meter_bytes?.[side]);
  const bars = Array.from({ length: 12 }, (_, i) => `<rect x="${i * 24}" y="228" width="20" height="24" opacity="${i < (level ?? 0) ? 1 : .16}"/>`).join('');
  const summary = [fullFrequency ? fullFrequency + ' MHz' : text, channel && '信道 ' + channel, ...labels].filter(Boolean).join('，');
  return { side, summary, svg: `<svg class="lcd-drawing" viewBox="0 0 520 280" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
    ${lcdBandMarks(labels)}${lcdFrequency(text)}${lcdFineMarks(fine)}${bars}
    ${channel ? lcdNumber(channel, 366, 198, 150, 60) : ''}
    ${state.locked ? '<path d="M479 72a7 7 0 1 1 13 0 7 7 0 0 1-7 5v11h5v-4h-5" fill="none" stroke="currentColor" stroke-width="3"/>' : ''}
  </svg>` };
}

export function recordingStatus(recording) {
  if (!recording) return { code: 'unknown', text: '录音状态待确认' };
  if (recording.error) return { code: 'error', text: '录音异常' };
  if (!recording.enabled) return { code: 'off', text: '录音已关闭' };
  return recording.active ? { code: 'active', text: '正在录音' } : { code: 'waiting', text: '录音已开启 · 等待音频' };
}


export function networkIndicators(state, timing = {}) {
  const browser = Number.isFinite(timing.browserMs) && timing.browserAge < 15 && timing.connected ? timing.browserMs : null;
  const metric = (name, expiry) => {
    const sample = state?.network_metrics?.[name];
    const age = Number.isFinite(timing.serverNow) && Number.isFinite(sample?.at) ? timing.serverNow - sample.at : Infinity;
    return state?.online && state?.network_enabled !== false && age >= -1 && age < expiry && Number.isFinite(sample?.ms) ? sample.ms : null;
  };
  return [
    [browser, '浏览器 ↔ 软机头后端往返延迟，约每 5 秒更新', 50, 500],
    [metric('nrl', 6), '软机头后端 ↔ NRL 心跳应答耗时，约每 2 秒更新', 50, 500],
    [metric('host', 45), '软机头后端经 NRL 到机身的整体应答耗时，空闲时约每 15 秒更新', 50, 500],
  ].map(([ms, label, good, slow]) => ({ text: ms === null ? '—' : `${Math.round(ms)}ms`,
    tone: ms === null ? 'unknown' : Math.round(ms) < good ? 'good' : Math.round(ms) < slow ? 'slow' : 'bad',
    title: label }));
}
export function renderNetworkStatus(element, state, timing) {
  if (!element) return;
  if (!element.classList.contains('network-status')) {
    element.classList.add('network-status'); element.replaceChildren();
    for (let i = 0; i < 3; i++) { const item = document.createElement('span'); item.tabIndex = 0; element.append(item); }
  }
  networkIndicators(state, timing).forEach((metric, i) => {
    const item = element.children[i]; item.textContent = metric.text;
    item.dataset.quality = metric.tone; item.title = metric.title; item.setAttribute('aria-label', metric.title);
  });
}
