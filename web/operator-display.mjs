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
