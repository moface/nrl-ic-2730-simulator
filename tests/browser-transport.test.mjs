import test from 'node:test';
import assert from 'node:assert/strict';
import { LiveTransport } from '../web/live-transport.mjs';

globalThis.document = { baseURI: 'https://radio.example/softhead/' };
globalThis.window = { addEventListener() {} };
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
class Socket {
  static all = [];
  constructor(url) {
    this.url = String(url); this.readyState = 0; this.bufferedAmount = 0; this.sent = [];
    Socket.all.push(this);
    queueMicrotask(() => {
      if (this.readyState === 3) return;
      this.readyState = 1;
      this.message({ type: 'ready', connection: 'test-owner' });
      if (!this.url.includes('channel=audio')) this.message({ type: 'state', state: { online: true, power: 'on' } });
    });
  }
  message(value) { this.onmessage?.({ data: JSON.stringify(value) }); }
  send(value) {
    this.sent.push(value);
    if (typeof value === 'string' && !this.silent) {
      const data = JSON.parse(value);
      queueMicrotask(() => this.message({ type: 'reply', id: data.id, status: 200 }));
    }
  }
  close() { if (this.readyState === 3) return; this.readyState = 3; queueMicrotask(() => this.onclose?.()); }
}
globalThis.WebSocket = Socket;
async function client(t) {
  const transport = new LiveTransport(new URL('https://radio.example/softhead/debug/live/'), () => ({ 'X-Softhead-Context': 'test' }));
  t.after(() => transport.close()); await pause(1); return transport;
}
test('state push uses cached snapshots without HTTP polling', async t => {
  const transport = await client(t);
  const original = globalThis.fetch;globalThis.fetch = () => { throw new Error('Unexpected HTTP'); };
  t.after(() => { globalThis.fetch = original; });
  assert.deepEqual(await transport.state(), { online: true, power: 'on' });
  transport.socket.message({ type: 'state', state: { online: true, power: 'off' } });
  assert.equal((await transport.state()).power, 'off');
  await transport.state();
});
test('microphone sends token and exact A-law bytes, not text encoding', async t => {
  const transport = await client(t); const http = () => { throw new Error('Unexpected HTTP'); };
  await transport.send('tx-start', 'ab'.repeat(16), undefined, http);
  const frame = Uint8Array.from({ length: 400 }, (_, i) => i & 255);
  await transport.send('tx-audio', 'ab'.repeat(16), frame, http);
  const packet = transport.audio.sent[0];assert.ok(packet instanceof Uint8Array);assert.equal(packet.length, 416);
  assert.deepEqual(packet.slice(16), frame);assert.equal(packet[0], 0xab);
});
test('release HTTP fallback works when control acknowledgement is blocked', async t => {
  const transport = await client(t);transport.socket.silent = true;const calls=[];
  await transport.send('tx-stop','aa'.repeat(16),undefined,async (...args)=>calls.push(args));
  assert.deepEqual(calls,[['tx-stop','aa'.repeat(16)]]);
});
test('audio backlog closes both channels rather than queueing stale speech', async t => {
  const transport=await client(t);transport.audio.bufferedAmount=1300;
  await assert.rejects(transport.send('tx-audio','aa'.repeat(16),new Uint8Array(100),()=>{}),/积压/);
  assert.equal(transport.socket.readyState,3);assert.equal(transport.audio.readyState,3);
});
test('lost control never silently replays a possibly accepted operation', async t => {
  const transport=await client(t);transport.socket.silent=true;const fallback=[];
  const result=transport.send('key','left-main',undefined,async()=>fallback.push(true));
  transport.socket.close();await assert.rejects(result,/未重放/);assert.deepEqual(fallback,[]);
});
test('audio failure immediately removes transmit availability', async t => {
  const transport=await client(t);transport.audio.close();await pause(1);
  await assert.rejects(transport.send('tx-start','ab'.repeat(16),undefined,()=>{}),/未发送 PTT/);
});

test('network probes use the existing control socket and never replay radio actions', async t => {
 const transport=await client(t);
 const sent=transport.socket.sent.map(x=>JSON.parse(x));
 const probe=sent.find(x=>x.probe===true);assert.ok(probe);assert.equal(probe.action,undefined);
 transport.socket.message({type:'probe',id:probe.id,server_time:1234});
 const timing=transport.networkTiming();assert.ok(timing.browserMs>=0);assert.ok(timing.serverNow>=1234);
 transport.socket.message({type:'heartbeat',server_time:1235});
 assert.equal(transport.socket.sent.map(x=>JSON.parse(x)).filter(x=>x.probe).length,2);
 transport.disconnect();assert.equal(transport.networkTiming().connected,false);
});
