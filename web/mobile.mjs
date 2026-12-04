const $ = selector => document.querySelector(selector);
const app = $('#mobileApp');
const loading = $('#mobileLoading');
if ('scrollRestoration' in history) history.scrollRestoration = 'manual';

// A moving touch scrolls ordinary controls. PTT owns its hold until release.
let panelTouch = null;
let suppressTouchClick = false;
document.addEventListener('pointerdown', event => {
  if (event.pointerType !== 'touch') return;
  if (panelTouch) cancelPanelTouch();
  suppressTouchClick = false;
  // Sliders and editable controls own their native drag gesture.
  if (event.target.closest('#ptt, #micPtt, input, select, textarea, [contenteditable]')) {
    panelTouch = null;
    return;
  }
  panelTouch = { id: event.pointerId, target: event.target, x: event.clientX, y: event.clientY, cancelled: false };
}, true);
function cancelPanelTouch() {
  if (!panelTouch || panelTouch.cancelled) return;
  panelTouch.cancelled = true;
  suppressTouchClick = true;
  const cancel = new PointerEvent('pointercancel', {
    bubbles: true, pointerId: panelTouch.id, pointerType: 'touch',
  });
  cancel.softheadReason = '手指滑动取消';
  panelTouch.target.dispatchEvent(cancel);
  releaseTouches();
}
document.addEventListener('pointermove', event => {
  if (panelTouch?.id === event.pointerId &&
      Math.hypot(event.clientX - panelTouch.x, event.clientY - panelTouch.y) > 8) cancelPanelTouch();
}, { capture: true, passive: true });
document.addEventListener('pointerup', event => {
  if (!panelTouch || panelTouch.id !== event.pointerId) return;
  if (panelTouch.cancelled) event.stopImmediatePropagation();
  panelTouch = null;
}, true);
document.addEventListener('pointercancel', event => {
  if (!panelTouch || panelTouch.id !== event.pointerId) return;
  panelTouch.cancelled = true;
  suppressTouchClick = true;
}, true);
document.addEventListener('click', event => {
  if (!suppressTouchClick || event.detail === 0) return;
  event.preventDefault();
  event.stopImmediatePropagation();
}, true);
// Native pointercancel and actual finger movement cancel a press. Browser-driven
// scrolling (focus/permission/toolbar adjustments) must not cancel a stationary hold.

// Android and iOS long presses must stay in the control gesture, not open a menu.
document.addEventListener('contextmenu', event => {
  if (!event.target.closest('input:not([type="range"]), textarea, [contenteditable]:not([contenteditable="false"])')) event.preventDefault();
});

// Keep this appliance-like mobile page at its fitted scale, including Safari
// versions that disregard viewport zoom limits. Single-finger scrolling remains native.
for (const type of ['gesturestart', 'gesturechange']) {
  document.addEventListener(type, event => event.preventDefault(), { passive: false });
}
let lastBlankTap = null;
document.addEventListener('touchmove', event => {
  lastBlankTap = null;
  if (event.touches.length > 1) event.preventDefault();
}, { passive: false });
document.addEventListener('touchend', event => {
  if (event.touches.length || event.changedTouches.length !== 1 ||
      event.target.closest('button, a, input, select, textarea, summary, [contenteditable], [role="slider"]')) {
    lastBlankTap = null;
    return;
  }
  const touch = event.changedTouches[0];
  const now = performance.now();
  if (lastBlankTap && now - lastBlankTap.time < 350 &&
      Math.hypot(touch.clientX - lastBlankTap.x, touch.clientY - lastBlankTap.y) < 32) event.preventDefault();
  lastBlankTap = { time: now, x: touch.clientX, y: touch.clientY };
}, { passive: false });

function loadScript(name) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = name;
    script.onload = resolve;
    script.onerror = () => reject(new Error('页面组件加载失败'));
    document.body.append(script);
  });
}

function releaseTouches() {
  // Hiding a captured pointer must have the same safety semantics as losing focus.
  for (const id of ['ptt', 'micPtt']) $( '#' + id)?.dispatchEvent(new Event('pointercancel'));
  window.dispatchEvent(new Event('blur'));
}

async function mount() {
  const response = await fetch('./?mode=live', { cache: 'no-store', credentials: 'same-origin' });
  if (!response.ok) throw new Error('登录已过期，请刷新页面重新登录');
  const pc = new DOMParser().parseFromString(await response.text(), 'text/html');
  if (!pc.querySelector('#radio')) throw new Error('登录已过期，请刷新页面重新登录');
  for (const node of [...pc.body.children]) {
    if (!['SCRIPT', 'HEADER', 'FOOTER'].includes(node.tagName)) $('#mobileLegacy').append(document.importNode(node, true));
  }
  // Keep the shared renderer's dialogs and IDs, without displaying the desktop layout.
  $('#mobileLegacy').querySelectorAll('a').forEach(link => link.remove());
  $('#mobileLegacy #notice')?.remove();
  const radio = $('#mobileLegacy #radio');
  const display = $('#mobileDisplay');
  const primary = $('#mobilePrimary');
  const secondary = $('#mobileSecondary');
  const lcd = radio.querySelector('.screen-bezel');
  const power = radio.querySelector('.power-button');
  const lamp = radio.querySelector('#powerLamp');
  const groups = [0, 1].map(band => {
    const controls = {};
    for (const kind of ['vol', 'dial', 'sql']) controls[kind] = radio.querySelector(`[data-knob="${kind}"][data-band="${band}"]`).closest('.knob-unit');
    controls.keys = [...radio.querySelectorAll(`[data-action][data-band="${band}"]`)];
    return controls;
  });
  const functions = [...radio.querySelectorAll('.function-keys button')];
  $('#mobileLcdSlot').append(lcd);
  $('#mobilePowerSlot').append(power, lamp);
  groups.forEach((controls, band) => {
    const group = $(`[data-mobile-band="${band}"]`);
    group.querySelector('.mobile-vol-slot').append(controls.vol);
    group.querySelector('.mobile-dial-slot').append(controls.dial);
    group.querySelector('.mobile-band-keys').append(...controls.keys);
    controls.sql.querySelector('span').textContent = band ? '右 SQL' : '左 SQL';
    $('.mobile-sql-row').append(controls.sql);
    for (const kind of ['vol', 'sql']) {
      const knob = controls[kind].querySelector('[data-knob]');
      const label = controls[kind].querySelector('span');
      const output = document.createElement('output');
      label.append(output);
      const update = () => { output.textContent = knob.getAttribute('aria-valuenow') || (kind === 'vol' ? '5' : '15'); };
      new MutationObserver(update).observe(knob, { attributes: true, attributeFilter: ['aria-valuenow'] });
      update();
    }
  });
  $('.mobile-function-row').append(...functions);
  radio.className = 'mobile-radio';
  radio.replaceChildren(display, primary, secondary);
  $('#mobileRadioSlot').replaceWith(radio);
  const mic = $('#mobileLegacy #handmic');
  $('#mobileMicSlot').append(mic);
  const controls = $('#mobileLegacy .controls-bar');
  const ptt = controls.querySelector('#ptt');
  $('#mobilePttSlot').append(ptt);
  controls.querySelector('.sim-controls').hidden = true;
  $('#mobileReadbackSlot').append(controls.querySelector('.readback'));
  $('#mobileAudioSlot').append(controls);
  $('.mobile-nav').append($('#recordingLink'));
  // Both deployed versions insert connection controls before this same anchor.
  $('#recordingLink').classList.add('debug-link');
  await loadScript('./app.js');
  await loadScript('./microphone.js');
  const { mountRealPanel } = await import('./debug/panel-live.mjs');
  mountRealPanel();
  // Connection controls have been inserted into the nav; return recording to the toolbar.
  $('.mobile-display-actions').prepend($('#recordingLink'));
  // Each listening status stays directly below its own toggle.
  $('#mobileAudioStatusSlot').hidden = true;
  // Mobile keeps the tuned defaults; desktop retains all audio controls.
  controls.querySelector('.audio-gain')?.remove();
  // Show the actual OS lock state, rather than assuming a request was granted.
  const listenButtons = [...controls.querySelectorAll('.listen-controls .listen-toggle')];
  const wakeButton = document.createElement('button');
  wakeButton.id = 'mobileWakeLock';
  wakeButton.type = 'button';
  $('#mobilePowerSlot').append(wakeButton);
  let screenLock = null, lockPending = false, pageLeaving = false, keepAwake = true, lockError = '';
  const wantsScreen = () => keepAwake && !pageLeaving && !document.hidden && listenButtons.some(button => button.getAttribute('aria-pressed') === 'true');
  function renderScreenLock() {
    const active = !!screenLock && !screenLock.released;
    wakeButton.textContent = !navigator.wakeLock ? '常亮不可用' : active ? '常亮中' :
      lockPending ? '申请常亮' : !keepAwake ? '常亮关闭' : lockError ? '常亮重试' : '常亮待机';
    wakeButton.setAttribute('aria-pressed', String(active));
    wakeButton.classList.toggle('is-active', active);
    wakeButton.title = lockError || (active ? '已获得系统常亮许可，点击关闭' : '监听时保持屏幕常亮，点击重试');
  }
  async function updateScreenLock() {
    if (!navigator.wakeLock) { renderScreenLock(); return; }
    if (!wantsScreen()) {
      const old = screenLock;
      screenLock = null;
      if (old) await old.release().catch(() => {});
      renderScreenLock();
      return;
    }
    if (screenLock && !screenLock.released || lockPending) return;
    lockPending = true;
    renderScreenLock();
    try {
      const next = await navigator.wakeLock.request('screen');
      if (!wantsScreen()) await next.release();
      else {
        screenLock = next;
        lockError = '';
        next.addEventListener('release', () => {
          if (screenLock === next) {
            screenLock = null;
            if (wantsScreen()) lockError = '系统已取消常亮许可，点击重试。';
            renderScreenLock();
          }
        });
      }
    } catch (error) {
      lockError = `Safari未允许保持常亮：${error.message || error.name || '系统拒绝'}。可点击重试。`;
    } finally { lockPending = false; renderScreenLock(); }
  }
  wakeButton.addEventListener('click', async () => {
    releaseTouches();
    if (!navigator.wakeLock) {
      alert('此浏览器没有提供屏幕常亮接口。可以在 iPhone 设置 → 显示与亮度 → 自动锁定中调整锁屏时间。');
      return;
    }
    keepAwake = !(screenLock && !screenLock.released);
    lockError = '';
    await updateScreenLock();
    if (lockError) alert(lockError);
  });
  const listenObserver = new MutationObserver(updateScreenLock);
  for (const button of listenButtons) listenObserver.observe(button, { attributes: true, attributeFilter: ['aria-pressed'] });
  document.addEventListener('visibilitychange', updateScreenLock);
  document.addEventListener('pointerdown', event => {
    if (!event.target.closest('#mobileWakeLock')) updateScreenLock();
  }, { passive: true });
  window.addEventListener('pagehide', () => { pageLeaving = true; updateScreenLock(); });
  window.addEventListener('pageshow', () => { pageLeaving = false; updateScreenLock(); });
  updateScreenLock();
  const notice = $('#notice');
  const noticeDetails = document.createElement('dialog');
  noticeDetails.className = 'mobile-notice-dialog';
  noticeDetails.setAttribute('aria-labelledby', 'mobileNoticeTitle');
  noticeDetails.innerHTML = '<form method="dialog"><h2 id="mobileNoticeTitle">状态提示</h2><p></p><button type="submit" class="confirm">关闭</button></form>';
  document.body.append(noticeDetails);
  const fullNotice = noticeDetails.querySelector('p');
  const showNotice = () => {
    if (!notice.classList.contains('notice-warning')) return;
    releaseTouches();
    fullNotice.textContent = notice.textContent;
    if (!noticeDetails.open) noticeDetails.showModal();
  };
  $('.mobile-notice-info').addEventListener('click', showNotice);
  notice.addEventListener('click', showNotice);
  new MutationObserver(() => {
    notice.title = notice.textContent;
    if (noticeDetails.open) fullNotice.textContent = notice.textContent;
  }).observe(notice, { childList: true, subtree: true, characterData: true });
  for (const band of [0, 1]) {
    const target = $(`[data-mobile-band="${band}"]`);
    const update = () => {
      const main = $(`#band${band}`).classList.contains('is-main') && !document.body.classList.contains('power-off');
      target.classList.toggle('is-main', main);
      target.querySelector('em').hidden = !main;
    };
    new MutationObserver(update).observe($(`#band${band}`), { attributes: true, attributeFilter: ['class'] });
    update();
  }
  app.hidden = false;
  loading.hidden = true;
  document.title = 'IC-2730E · 手机机头';
  let micOpen = false;
  const micToggle = $('#mobileMicToggle');
  const drawer = $('#mobileMicDrawer');
  const dock = $('#mobilePttDock');
  const tray = $('#mobilePttTray');
  const pttToggle = $('#mobilePttToggle');
  let expanded = false;
  function geometry() {
    const viewport = window.visualViewport;
    const viewportTop = viewport?.offsetTop || 0;
    const viewportBottom = viewportTop + (viewport?.height || window.innerHeight);
    const nav = $('.mobile-nav');
    const navBottom = nav.getBoundingClientRect().bottom;
    const root = document.documentElement;
    document.body.classList.toggle('mobile-nav-hidden', navBottom <= viewportTop + 1);
    const stickyTop = parseFloat(getComputedStyle(display).top) || 0;
    root.style.setProperty('--mobile-warning-offset', `${Math.max(0, 52 - Math.max(0, navBottom - viewportTop - stickyTop))}px`);
    const top = Math.max(viewportTop, Math.min(lcd.getBoundingClientRect().bottom, viewportBottom));
    const height = Math.max(0, viewportBottom - top);
    root.style.setProperty('--mobile-display-bottom', `${top}px`);
    root.style.setProperty('--mobile-mic-height', `${height}px`);
    root.style.setProperty('--mobile-dock-height', `${dock.getBoundingClientRect().height}px`);
    root.style.setProperty('--mobile-network-width', `${$('.network-button').getBoundingClientRect().width}px`);
    root.style.setProperty('--mobile-nav-height', `${nav.getBoundingClientRect().height}px`);
    const scroll = $('.mobile-mic-scroll');
    const style = getComputedStyle(scroll);
    const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    const frameStyle = getComputedStyle(drawer);
    const border = parseFloat(frameStyle.borderTopWidth) + parseFloat(frameStyle.borderBottomWidth);
    const available = height - $('.mobile-drawer-heading').getBoundingClientRect().height - padding - border;
    const maxWidth = Math.max(0, drawer.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight));
    // Grow with the available space; shorter screens scroll instead of shrinking keys.
    const bodyHeight = Math.max(495, Math.min(available, maxWidth * 495 / 270));
    root.style.setProperty('--mobile-handmic-height', `${bodyHeight}px`);
    root.style.setProperty('--mobile-handmic-width', `${Math.min(maxWidth, bodyHeight * 270 / 495)}px`);
  }
  function setMic(open) {
    releaseTouches();
    micOpen = open;
    drawer.classList.toggle('is-open', open);
    drawer.inert = !open;
    drawer.setAttribute('aria-hidden', String(!open));
    micToggle.setAttribute('aria-expanded', String(open));
    micToggle.classList.toggle('is-active', open);
    primary.inert = open;
    secondary.inert = open;
    $('.mobile-audio-host').inert = open;
    dock.inert = open;
    dock.setAttribute('aria-hidden', String(open));
    geometry();
    if (!open) micToggle.focus({ preventScroll: true });
  }
  function setExpanded(open) {
    releaseTouches();
    expanded = open;
    dock.classList.toggle('is-collapsed', !open);
    tray.inert = !open;
    tray.setAttribute('aria-hidden', String(!open));
    pttToggle.setAttribute('aria-expanded', String(open));
    pttToggle.setAttribute('aria-label', open ? '收起 PTT' : '展开 PTT');
    pttToggle.querySelector('span').textContent = open ? '收起' : 'PTT';
    document.body.classList.toggle('mobile-ptt-collapsed', !open);
    geometry();
  }
  micToggle.addEventListener('click', () => setMic(!micOpen));
  $('#mobileMicClose').addEventListener('click', () => setMic(false));
  pttToggle.addEventListener('click', () => setExpanded(!expanded));
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && micOpen) setMic(false); });
  // A rightward gesture dismisses the drawer without consuming a microphone key press.
  let swipe;
  drawer.addEventListener('pointerdown', event => {
    if (!event.target.closest('button')) swipe = { x: event.clientX, y: event.clientY };
  });
  drawer.addEventListener('pointerup', event => {
    if (swipe && event.clientX - swipe.x > 75 && Math.abs(event.clientY - swipe.y) < 65) setMic(false);
    swipe = null;
  });
  drawer.addEventListener('pointercancel', () => { swipe = null; });
  new ResizeObserver(geometry).observe(display);
  new ResizeObserver(geometry).observe(dock);
  new ResizeObserver(geometry).observe($('.network-button'));
  window.addEventListener('resize', geometry);
  window.visualViewport?.addEventListener('resize', geometry);
  window.visualViewport?.addEventListener('scroll', geometry);
  window.addEventListener('scroll', geometry, { passive: true });
  window.addEventListener('orientationchange', () => { releaseTouches(); geometry(); });
  setExpanded(expanded);
  geometry();
  const navBottom = window.scrollY + $('.mobile-nav').getBoundingClientRect().bottom;
  window.scrollTo(0, Math.round(navBottom));
  geometry();
  document.body.dataset.mobileReady = '1';
}

mount().catch(error => {
  loading.replaceChildren();
  const text = document.createElement('p');
  text.textContent = error.message || '手机面板暂时无法加载';
  const retry = document.createElement('button');
  retry.type = 'button'; retry.textContent = '刷新重试'; retry.onclick = () => location.reload();
  loading.append(text, retry);
});
