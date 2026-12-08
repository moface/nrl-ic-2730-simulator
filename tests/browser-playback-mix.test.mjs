import test from 'node:test';
import assert from 'node:assert/strict';
import { PlaybackBus, Playout, decodeALaw } from '../web/receive-audio.mjs';

function fixture(t) {
  const callbacks=new Map();let next=0;const levels=[];
  globalThis.requestAnimationFrame=fn=>{callbacks.set(++next,fn);return next;};
  globalThis.cancelAnimationFrame=id=>callbacks.delete(id);
  class Node { constructor(){this.gain={value:1};} connect(target){this.target=target;} disconnect(){} }
  class Context {
    state='running';sampleRate=8000;audioWorklet={addModule:async()=>{}};currentTime=0;destination=new Node();sources=[];
    createGain(){return new Node();}
    createDynamicsCompressor(){const n=new Node();for(const k of ['threshold','knee','ratio','attack','release'])n[k]={};return n;}
    createAnalyser(){
      const analyser=new Node();analyser.fftSize=512;
      analyser.getFloatTimeDomainData=output=>{
        output.fill(0);
        for(const source of this.sources.filter(s=>!s.stopped&&!s.loop)){
          let node=source.target,gain=1;
          while(node&&node!==analyser){gain*=node.gain?.value??1;node=node.target;}
          if(node!==analyser)continue;
          for(let i=0;i<output.length;i++)output[i]+=source.buffer.data[i%source.buffer.data.length]*gain;
        }
      };return analyser;
    }
    createBuffer(_,size){const data=new Float32Array(size);return {data,duration:size/8000,getChannelData:()=>data};}
    createBufferSource(){const node=new Node();node.start=()=>this.sources.push(node);node.stop=()=>{node.stopped=true;};return node;}
    close(){this.state='closed';return Promise.resolve();}
  }
  globalThis.AudioContext=Context;
  globalThis.AudioWorkletNode=class extends Node {
    constructor(context){super();this.buffer={data:new Float32Array(100)};context.sources.push(this);
      this.port={postMessage:message=>{if(message.reset){this.stopped=true;return;}this.stopped=false;this.buffer.data=Float32Array.from(message.pcm,x=>x/32768);}};}
  };
  const bus=new PlaybackBus(level=>levels.push(level));bus.unlock({isTrusted:true,type:'click'});const context=bus.ensure();
  const rx=new Playout(context,{boostGain:1,compress:false,destination:bus.input});
  const tx=new Playout(context,{boostGain:1,compress:false,destination:bus.input});
  const tick=()=>{for(const [id,fn] of [...callbacks]){callbacks.delete(id);fn();}};
  t.after(()=>{rx.reset();tx.reset();bus.close();});
  return {bus,rx,tx,levels,tick,ready:Promise.all([rx.ready,tx.ready])};
}
test('the meter measures the summed waveform of two independently decoded streams',async t=>{
 const f=fixture(t); await f.ready; const {bus,rx,tx,levels,tick}=f;const frame=new Uint8Array(100).fill(0x85);
 rx.push(frame,false);bus.setActive('receive',true);tick();const single=levels.at(-1);
 tx.push(frame,false);bus.setActive('monitor',true);tick();const mixed=levels.at(-1);
 assert.ok(single>0);assert.ok(Math.abs(mixed-2*single)<1e-6);
 rx.reset();bus.setActive('receive',false);tick();assert.ok(Math.abs(levels.at(-1)-single)<1e-6);
});
test('one volume and mute scale both streams without changing their decoding or connections',async t=>{
 const f=fixture(t); await f.ready; const {bus,rx,tx,levels,tick}=f;const frame=new Uint8Array(100).fill(0x85);
 rx.push(frame,false);tx.push(frame,false);bus.setActive('receive',true);bus.setActive('monitor',true);tick();const full=levels.at(-1);
 bus.setVolume(.35);tick();assert.ok(Math.abs(levels.at(-1)-full*.35)<1e-6);
 bus.setVolume(0);tick();assert.equal(levels.at(-1),0);
 bus.setVolume(1);tick();assert.ok(Math.abs(levels.at(-1)-full)<1e-6);
});
test('mixed metering follows actual phase cancellation rather than adding separate RMS values',async t=>{
 const f=fixture(t); await f.ready; const {bus,rx,tx,levels,tick}=f;
 const positive=new Uint8Array(100).fill(0x85),negative=new Uint8Array(100).fill(0x05);
 assert.equal(decodeALaw(positive)[0],-decodeALaw(negative)[0]);
 rx.push(positive,false);tx.push(negative,false);bus.setActive('receive',true);bus.setActive('monitor',true);tick();assert.equal(levels.at(-1),0);
});

test('no AudioContext is created before a trusted user activation',t=>{
 const {bus}=fixture(t);bus.close();bus.context=undefined;bus.unlocked=false;
 assert.equal(bus.mayStart(),false);assert.equal(bus.ensure(),null);
 bus.unlock({isTrusted:false,type:'click'});assert.equal(bus.ensure(),null);
 bus.unlock({isTrusted:true,type:'pointerdown',pointerType:'touch'});assert.equal(bus.ensure(),null);
 bus.unlock({isTrusted:true,type:'click'});assert.ok(bus.ensure());
});


test('initial sound overlay stays dismissed after Safari output interruptions', t => {
 const {bus}=fixture(t);
 bus.context.state='suspended';
 assert.equal(bus.needsUnlockPrompt(),true);
 bus.unlock({isTrusted:true,type:'click'});
 assert.equal(bus.needsUnlockPrompt(),true); // A gesture alone is not successful playback.
 bus.context.state='running';
 assert.equal(bus.needsUnlockPrompt(),false);
 for(const state of ['interrupted','suspended','running','closed']) {
  bus.context.state=state;
  assert.equal(bus.needsUnlockPrompt(),false);
 }
 const fresh=new PlaybackBus();
 assert.equal(fresh.needsUnlockPrompt(),true); // A new page still needs initial activation.
});
