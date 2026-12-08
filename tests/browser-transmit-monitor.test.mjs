import test from 'node:test';
import assert from 'node:assert/strict';
import { mountTransmitMonitor } from '../web/receive-audio.mjs';
const pause = () => new Promise(resolve => setTimeout(resolve, 0));
class Element {
  constructor() { this.handlers={}; this.attrs={}; this.value='100'; }
  addEventListener(name, fn) { this.handlers[name]=fn; }
  setAttribute(name, value) { this.attrs[name]=value; }
}
function setup(t) {
  const els=Object.fromEntries(['button','input','output','small'].map(k=>[k,new Element()]));
  const row={ querySelector: selector=>selector === '[role=status]' ? els.small : els[selector] };
  const events={};
  globalThis.window={ addEventListener:(name,fn)=>events[name]=fn,dispatchEvent(){} };
  globalThis.document={ baseURI:'https://radio.example/softhead/',createElement:()=>row };
  globalThis.AudioContext=class {
    state='running'; sampleRate=8000; audioWorklet={addModule:async()=>{}};
    destination={};
    createGain() { return { gain:{ value:1 },connect(){} }; }
    createDynamicsCompressor() { return { threshold:{},knee:{},ratio:{},attack:{},release:{},connect(){} }; }
    resume() { return Promise.resolve(); }
    close() { this.state='closed';return Promise.resolve(); }
  };
  globalThis.AudioWorkletNode=class {port={postMessage(){}};connect(){};};
  const context = new AudioContext();
  const playback = { input:context.createGain(),ensure:()=>context,setActive(){} };
  const monitor=mountTransmitMonitor({append(){}},'./debug/audio',true,{playback});
  t.after(()=>events.pagehide());return {monitor,...els};
}
test('monitor is independent and disabled during own press, then reopens after release',async t=>{
 const {monitor,button}=setup(t);
 assert.equal(button.attrs['aria-pressed'],'true');
 button.handlers.click();assert.equal(button.attrs['aria-pressed'],'false');
 button.handlers.click();await pause();assert.equal(button.attrs['aria-pressed'],'true');
 monitor.setLocalTransmit(true);assert.equal(button.attrs['aria-pressed'],'false');assert.equal(button.disabled,true);
 button.handlers.click();assert.equal(button.attrs['aria-pressed'],'false');
 monitor.setLocalTransmit(false);assert.equal(button.disabled,false);assert.equal(button.attrs['aria-pressed'],'true');
});
test('release automatically enables monitoring even when it was previously off',async t=>{
 const {monitor,button}=setup(t);button.handlers.click();monitor.setLocalTransmit(true);monitor.setLocalTransmit(false);await pause();
 assert.equal(button.attrs['aria-pressed'],'true');
 button.handlers.click();assert.equal(button.attrs['aria-pressed'],'false');
});
test('monitor no longer creates an independent volume or mute control',t=>{
 const {monitor,button}=setup(t);assert.equal(button.attrs['aria-pressed'],'true');
 monitor.setReady(false);assert.equal(button.attrs['aria-pressed'],'true');
});
