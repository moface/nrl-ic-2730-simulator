import test from 'node:test';import assert from 'node:assert/strict';import fs from 'node:fs';import vm from 'node:vm';
const src=fs.readFileSync(new URL('../web/app.js',import.meta.url),'utf8');
const code=src.slice(src.indexOf('const panelPressCancels'),src.indexOf('const knobStops'));
function fixture(key){
 const handlers={},we={},de={},timers=new Map(),sent=[];let id=0;
 const button={dataset:{action:key,band:'0'},setPointerCapture(){},classList:{add(){},remove(){}},addEventListener(k,fn){handlers[k]=fn;}};
 const document={hidden:false,body:{classList:{contains(){return false;}}},addEventListener(k,fn){(de[k]??=[]).push(fn);}};
 const window={panelIsLive:true,addEventListener(k,fn){(we[k]??=[]).push(fn);},dispatchEvent(e){for(const fn of we[e.type]??[])fn(e);}};
 const ctx={document,window,state:{main:0},$$:()=>[button],action:(...args)=>sent.push(args),setTimeout(fn){timers.set(++id,fn);return id;},clearTimeout(i){timers.delete(i);},Event:class{constructor(type){this.type=type;}}};vm.runInNewContext(code,ctx);
 return{sent,document,ctx,down(){handlers.pointerdown({button:0,pointerId:1,timeStamp:0,pointerType:'mouse'});},up(){handlers.pointerup({pointerId:1,timeStamp:1200});},tick(){for(const fn of [...timers.values()])fn();timers.clear();},cancel(k){if(k==='visibilitychange'){document.hidden=true;for(const fn of de[k]??[])fn({});}else for(const fn of we[k]??[])fn({});}};
}
for(const key of ['vfo','mw','main','power'])for(const event of ['blur','pagehide','visibilitychange','panel-input-cancel'])test(`${key} cancels hold and later short action on ${event}`,()=>{const f=fixture(key);f.down();f.cancel(event);f.tick();f.up();assert.deepEqual(f.sent,[]);});
test('normal short press sends once',()=>{const f=fixture('mw');f.down();f.up();f.tick();assert.deepEqual(f.sent,[['mw',0]]);});
test('normal long press sends once',()=>{const f=fixture('vfo');f.down();f.tick();f.up();assert.deepEqual(f.sent,[['vfo',0,true]]);});
test('hidden timer guard cancels even without visibility event',()=>{const f=fixture('mw');f.down();f.document.hidden=true;f.tick();f.up();assert.deepEqual(f.sent,[]);});
test('stable off snapshots still allow a power long press; state transition cancels it',()=>{
 const panel=fs.readFileSync(new URL('../web/panel-live.mjs',import.meta.url),'utf8');const a=panel.indexOf('      if (previous && (previous.network_enabled');const b=panel.indexOf('      if (!previous?.online',a);const condition=panel.slice(a,b);
 const f=fixture('power');f.down();f.ctx.previous={network_enabled:true,online:true,power:'off',control_context:'a',station:'test'};f.ctx.state={...f.ctx.previous};vm.runInNewContext(condition,f.ctx);f.tick();assert.deepEqual(f.sent,[['power',0,true]]);
 const g=fixture('mw');g.down();g.ctx.previous={network_enabled:true,online:true,power:'on',control_context:'a',station:'test'};g.ctx.state={...g.ctx.previous,network_enabled:false};vm.runInNewContext(condition,g.ctx);g.tick();g.up();assert.deepEqual(g.sent,[]);
});
