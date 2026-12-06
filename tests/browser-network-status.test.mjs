import test from 'node:test';
import assert from 'node:assert/strict';
import { networkIndicators } from '../web/network-status.mjs';
test('three metrics use explicit scope and color thresholds', () => {
 const state={online:true,network_enabled:true,network_metrics:{nrl:{ms:120,at:98},host:{ms:1250,at:90}}};
 const rows=networkIndicators(state,{connected:true,browserMs:35,browserAge:1,serverNow:100});
 assert.deepEqual(rows.map(x=>[x.text,x.tone]),[['35ms','good'],['120ms','slow'],['1250ms','bad']]);
 assert.equal(rows[2].title,'软机头后端经 NRL 到机身的整体应答耗时，空闲时约每 15 秒更新');
});
test('offline, expired and absent measurements never become zero or stale green', () => {
 const timing={connected:false,browserMs:10,browserAge:1,serverNow:100};
 const state={online:false,network_metrics:{nrl:{ms:5,at:99},host:{ms:10,at:99}}};
 assert.ok(networkIndicators(state,timing).every(x=>x.text==='—'&&x.tone==='unknown'));
 state.online=true;state.network_metrics.nrl.at=90;state.network_metrics.host.at=50;
 assert.ok(networkIndicators(state,{...timing,connected:true,browserAge:20}).every(x=>x.text==='—'));
 assert.ok(networkIndicators(null).every(x=>x.text==='—'));
});
