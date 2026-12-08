import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mountPtt } from '../web/ptt-controls.mjs';
const pause = () => new Promise(resolve => setTimeout(resolve, 0));
class Button {
  handlers = {}; disabled = false; title = ''; attrs = {};
  classList = { toggle() {} };
  addEventListener(type, fn) { this.handlers[type] = fn; }
  setAttribute(k, v) { this.attrs[k] = v; }
  setPointerCapture() {}
}
function fixture(t, { deny = false, rejectStart = false, delayed = false } = {}) {
  const events = {}, notices = [], statuses = [], sent = [], nodes = [], constraints = [], tracks = [];
  let allow = !deny, startFails = rejectStart, resolveMic;
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {
    userAgent: 'Mozilla/5.0 Chrome/150.0.0.0',
    mediaDevices: { getUserMedia: async options => {
      constraints.push(options);
      if (!allow) throw new DOMException('permission denied', 'NotAllowedError');
      if (delayed) await new Promise(resolve => { resolveMic = resolve; });
      const track = { stopped: false, stop() { this.stopped = true; }, addEventListener() {} }; tracks.push(track);
      return { getTracks: () => [track], getAudioTracks: () => [track] };
    } },
  } });
  globalThis.isSecureContext = true;
  globalThis.document = { hidden: false, addEventListener() {} };
  globalThis.window = { addEventListener(type, fn) { events[type] = fn; }, dispatchEvent() {} };
  globalThis.AudioContext = class {
    state = 'running'; sampleRate = 8000; destination = {}; audioWorklet = { addModule: async () => {} };
    resume() { return Promise.resolve(); }
    close() { this.state = 'closed'; return Promise.resolve(); }
    createGain() { return { gain: { value: 1 }, connect() {} }; }
    createMediaStreamSource() { return { connect() {} }; }
  };
  globalThis.AudioWorkletNode = class {
    port = { postMessage(data) { this.session = data.active ? data.session : null; } }; constructor() { nodes.push(this); } connect() { return { connect() {} }; }
  };
  const button = new Button();
  const control = mountPtt({ buttons: [button], worklet: 'test-worklet', notify: () => assert.fail('Error escaped its own channel'),
    onError: text => notices.push(text), onStatus: text => statuses.push(text),
    send: async (action, token) => { sent.push({ action, token }); if (action === 'tx-start' && startFails) throw new Error('transport failed'); },
  });
  const state = { tx_enabled: true, online: true, power: 'on', host_fresh: true, busy: false, tx: false, flags: [[], []] };
  control.setState(state);
  const press = () => button.handlers.pointerdown({ button: 0, pointerId: 1, preventDefault() {} });
  const release = () => button.handlers.pointerup({});
  const samples = async () => { await pause(); await pause(); nodes.at(-1).port.onmessage({ data: {session: nodes.at(-1).port.session, samples: new Int16Array(100)} }); await pause(); };
  t.after(() => { events.pagehide(); });
  return { press, release, samples, notices, statuses, sent, constraints, tracks, control, state,
    allow() { allow = true; startFails = false; }, resolveMic() { resolveMic(); } };
}
test('microphone failure clears on a valid retry and stays clear after confirmed TX', async t => {
  const f = fixture(t, { deny: true }); f.press(); await pause();
  assert.deepEqual(f.constraints[0], {audio: {channelCount: 1}, video: false});
  assert.match(f.notices.at(-1), /NotAllowedError/); assert.equal(f.sent.length, 0);
  f.allow(); f.press(); assert.equal(f.notices.at(-1), ''); await f.samples();
  const token = f.sent.find(x => x.action === 'tx-start').token;
  f.control.setState({ ...f.state, tx: true, tx_confirmed: true, tx_session: createHash('sha256').update(token).digest('hex'), flags: [['TX'], []] });
  assert.equal(f.statuses.at(-1), '机身已确认 TX'); assert.equal(f.notices.at(-1), '');
  f.release(); await pause(); assert.equal(f.sent.at(-1).action, 'tx-stop'); assert.ok(f.tracks.every(x => !x.stopped));
});
test('failed start still sends stop, then recovery does not restore the old warning', async t => {
  const f = fixture(t, { rejectStart: true }); f.press(); await f.samples(); await pause();
  assert.match(f.notices.at(-1), /transport failed/); assert.ok(f.sent.some(x => x.action === 'tx-stop'));
  f.allow(); f.press(); await f.samples(); assert.equal(f.notices.at(-1), '');
  assert.equal(f.sent.filter(x => x.action === 'tx-start').length, 2); f.release(); await pause(); assert.equal(f.notices.at(-1), '');
});
test('release while permission is pending closes a late stream and never starts TX', async t => {
  const f = fixture(t, { delayed: true }); f.press(); await pause(); f.release(); f.resolveMic(); await pause();
  assert.ok(f.tracks.every(x => x.stopped)); assert.equal(f.sent.length, 0);
});

test('readback expiry during microphone setup waits for a new sync before TX', async t => {
  const f = fixture(t, { delayed: true }); f.press(); await pause();
  f.control.setState({ ...f.state, host_fresh: false }); f.resolveMic(); await f.samples();
  assert.ok(f.sent.some(x => x.action === 'ptt-sync'));
  assert.ok(!f.sent.some(x => x.action === 'tx-start'));
  f.control.setState(f.state); await pause(); await pause();
  assert.equal(f.sent.filter(x => x.action === 'tx-start').length, 1);
  f.release();
});
test('release while awaiting refreshed readback never sends a late TX start', async t => {
  const f = fixture(t); f.press(); f.control.setState({ ...f.state, host_fresh: false });
  await f.samples(); assert.ok(f.sent.some(x => x.action === 'ptt-sync'));
  f.release(); f.control.setState(f.state); await pause(); await pause();
  assert.ok(!f.sent.some(x => x.action === 'tx-start')); assert.ok(f.tracks.every(x => !x.stopped));
});

test('a prepared microphone stays warm across presses and stops on disconnect', async t => {
 const f=fixture(t); await f.control.prepareMicrophone(); assert.equal(f.constraints.length,1);
 assert.equal(f.sent.length,0); f.press(); await f.samples(); f.release(); await pause();
 assert.ok(f.tracks.every(x=>!x.stopped));
 f.press(); await f.samples(); f.release(); await pause();
 assert.equal(f.constraints.length,1); assert.equal(f.sent.filter(x=>x.action==='tx-start').length,2);
 f.control.setState({...f.state,online:false}); assert.ok(f.tracks.every(x=>x.stopped));
});
