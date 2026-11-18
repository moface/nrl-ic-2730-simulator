import { mountRecordingCalendar } from './recording-calendar.mjs';
const endpoint = './debug/recordings/';
const requestHeaders = { 'X-Softhead-Audio': '1' };
const toggle = document.querySelector('#recording-toggle');
const status = document.querySelector('#recording-status');
const list = document.querySelector('#recording-files');
const empty = document.querySelector('#recording-empty');

list.addEventListener('play', event => {
  if (!(event.target instanceof HTMLAudioElement)) return;
  for (const audio of list.querySelectorAll('audio')) {
    if (audio !== event.target) audio.pause();
  }
}, true);


let enabled = false;
let busy = false;
let selectedStation;
let filterVersion = 0;
const stationFilter = document.querySelector('#filter-station');
const durationFilter = document.querySelector('#filter-duration');
const dateFilter = mountRecordingCalendar(() => {
  filterVersion++;
  update();
});
const selectAll = document.querySelector('#select-all');
const selectedCount = document.querySelector('#selection-count');
const deleteSelected = document.querySelector('#delete-selected');
let deleting = false;

function selectionState() {
  const boxes = [...list.querySelectorAll('.recording-check')];
  const selected = boxes.filter(box => box.checked).length;
  selectAll.checked = boxes.length > 0 && selected === boxes.length;
  selectAll.indeterminate = selected > 0 && selected < boxes.length;
  selectAll.disabled = deleting || !boxes.length;
  selectedCount.textContent = `已选 ${selected} 项`;
  deleteSelected.disabled = deleting || !selected;
}
function fileKey(file) { return file.name; }
function fileStation(file) { return file.name.match(/^([A-Z0-9]{1,6}-[0-9]{1,3})_/)?.[1] || 'legacy'; }

async function removeFile(name) {
  const response = await fetch(endpoint + 'delete', {
    method: 'POST',
    headers: { ...requestHeaders, 'Content-Type': 'application/json' },
    body: JSON.stringify({name}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok && response.status !== 404) throw new Error(data.error || '无法删除录音文件');
  const key = fileKey({name});
  const row = rows.get(key);
  row?.querySelector('audio')?.pause();
  row?.remove();
  rows.delete(key);
  empty.hidden = rows.size > 0;
  selectionState();
}
selectAll.addEventListener('change', () => {
  for (const box of list.querySelectorAll('.recording-check')) box.checked = selectAll.checked;
  selectionState();
});
deleteSelected.addEventListener('click', async () => {
  const files = [...list.querySelectorAll('.recording-check:checked')].map(box => JSON.parse(box.dataset.key));
  if (!files.length || !window.confirm(`删除所选的 ${files.length} 份录音？删除后无法恢复。`)) return;
  deleting = true;
  selectionState();
  let failed = 0;
  for (const name of files) {
    try { await removeFile(name); } catch { failed++; }
  }
  deleting = false;
  selectionState();
  if (failed) window.alert(`${failed} 份录音未能删除，可能正在写入；其余文件已删除。`);
  update();
});

function matchesFilters(file) {
  if (selectedStation && selectedStation !== 'all' && fileStation(file) !== selectedStation) return false;
  const date = file.name.match(/(?:^|_)(\d{4}-\d{2}-\d{2})_/);
  if (dateFilter.value && date?.[1] !== dateFilter.value) return false;
  switch (durationFilter.value) {
    case 'short': return file.duration < 60;
    case 'medium': return file.duration >= 60 && file.duration < 600;
    case 'long': return file.duration >= 600 && file.duration < 1200;
    case 'extended': return file.duration >= 1200;
    default: return true;
  }
}
const rows = new Map();

function formatDuration(duration) {
  if (!Number.isFinite(duration)) return '—';
  const total = Math.floor(duration);
  const seconds = String(total % 60).padStart(2, '0');
  const minutes = String(Math.floor(total / 60) % 60).padStart(2, '0');
  const hours = Math.floor(total / 3600);
  return hours ? `${hours}:${minutes}:${seconds}` : `${minutes}:${seconds}`;
}

async function deleteRecording(name, button) {
  if (!window.confirm(`删除录音「${name}」？删除后无法恢复。`)) return;
  button.disabled = true;
  try {
    await removeFile(name);
    update();
  } catch (error) {
    window.alert(error.message);
    button.disabled = false;
  }
}

async function update(wanted) {
  if (busy || deleting) return;
  busy = true;
  const version = filterVersion;
  if (wanted !== undefined) toggle.disabled = true;
  try {
    const response = await fetch(endpoint + 'state', wanted === undefined ? {
      cache: 'no-store', headers: requestHeaders,
    } : {
      method: 'POST',
      headers: { ...requestHeaders, 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: wanted }),
    });
    if (response.status === 401) throw new Error('登录已过期，请刷新页面');
    if (!response.headers.get('Content-Type')?.startsWith('application/json')) {
      throw new Error(`录音接口返回异常（HTTP ${response.status}），请刷新页面重试`);
    }
    const state = await response.json();
    if (!response.ok) throw new Error(state.error || '无法读取录音状态');
    enabled = state.enabled;
    toggle.textContent = enabled ? '停止录音' : '开启录音';
    toggle.setAttribute('aria-pressed', String(enabled));
    const target = [state.station, state.host && `机身 ${state.host}`].filter(Boolean).join(' · ');
    let message = '录音已停止';
    if (enabled) {
      if (!state.network_enabled) message = '录音已开启，等待软机头联网';
      else if (!state.online) message = '录音已开启，等待 NRL 连接';
      else if (state.frequencies.length) message = `接收 ${state.frequencies.join(' / ')} MHz`;
      else message = '录音已开启，等待可确认频率的来音';
    }
    status.textContent = [target, state.error || message].filter(Boolean).join(' · ');
    if (version !== filterVersion) return;
    const stations = [...new Set(state.files.map(fileStation))];
    if (JSON.stringify(stations) !== stationFilter.dataset.options) {
      stationFilter.replaceChildren(new Option('全部', 'all'), ...stations.map(id => new Option(id === 'legacy' ? '旧录音（无前缀）' : id, id)));
      stationFilter.dataset.options = JSON.stringify(stations);
    }
    stationFilter.disabled = !stations.length;
    if (selectedStation !== 'all' && !stations.includes(selectedStation)) {
      selectedStation = stations.includes(state.station) ? state.station : stations[0];
    }
    stationFilter.value = selectedStation || 'all';
    dateFilter.setDates([...new Set(state.files.filter(file => !selectedStation || selectedStation === 'all' || fileStation(file) === selectedStation).map(file => file.name.match(/(?:^|_)(\d{4}-\d{2}-\d{2})_/)?.[1]).filter(Boolean))]);
    const visibleFiles = state.files.filter(matchesFilters);
    const files = new Set(visibleFiles.map(fileKey));
    for (const [name, row] of rows) {
      if (!files.has(name)) {
        row.remove();
        rows.delete(name);
      }
    }
    for (const file of [...visibleFiles].reverse()) {
      const {name, duration} = file;
      const key = fileKey(file);
      const durationText = formatDuration(duration);
      if (rows.has(key)) {
        rows.get(key).querySelector('.recording-duration').textContent = durationText;
        continue;
      }
      const row = document.createElement('li');
      const label = document.createElement('span');
      label.textContent = name;
      const audio = document.createElement('audio');
      audio.controls = true;
      audio.preload = 'none';
      audio.src = endpoint + 'file/' + encodeURIComponent(name);
      const length = document.createElement('span');
      length.className = 'recording-duration';
      length.title = '总时长';
      length.textContent = durationText;
      const menu = document.createElement('details');
      menu.className = 'recording-menu';
      const summary = document.createElement('summary');
      summary.textContent = '⋯';
      summary.setAttribute('aria-label', `${name} 的录音操作`);
      const menuItems = document.createElement('div');
      menuItems.className = 'recording-menu-items';
      const share = document.createElement('button');
      share.type = 'button';
      share.textContent = '复制 MP3 链接';
      share.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(audio.src);
          share.textContent = '已复制链接';
          window.setTimeout(() => { share.textContent = '复制 MP3 链接'; }, 2000);
        } catch {
          window.prompt('复制 MP3 链接（访问需要登录）', audio.src);
        }
      });
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = '删除录音';
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.className = 'recording-check';
      checkbox.setAttribute('aria-label', `选择 ${name}`);
      checkbox.dataset.key = JSON.stringify(key);
      checkbox.addEventListener('change', selectionState);
      remove.addEventListener('click', () => {
        menu.open = false;
        deleteRecording(name, remove);
      });
      menuItems.append(share, remove);
      menu.append(summary, menuItems);
      const actions = document.createElement('div');
      actions.className = 'recording-actions';
      actions.append(length, audio, menu);
      const filename = document.createElement('label');
      filename.className = 'recording-filename';
      filename.append(checkbox, label);
      row.append(filename, actions);
      list.prepend(row);
      rows.set(key, row);
    }
    empty.hidden = files.size > 0;
    empty.textContent = '没有符合筛选条件的录音';
    selectionState();
    toggle.disabled = false;
  } catch (error) {
    status.textContent = error.message;
  } finally {
    busy = false;
    if (version !== filterVersion) update();
  }
}

stationFilter.addEventListener('change', () => {
  selectedStation = stationFilter.value || undefined;
  filterVersion++;
  update();
});
durationFilter.addEventListener('change', () => {
  filterVersion++;
  update();
});

toggle.addEventListener('click', () => update(!enabled));
update();
setInterval(update, 3000);
