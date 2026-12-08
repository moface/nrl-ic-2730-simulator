import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
function processor(file) {
 let Type; const scope={Float32Array,Int16Array,AudioWorkletProcessor:class{port={postMessage(){}};},registerProcessor(_name,C){Type=C;}};
 vm.runInNewContext(fs.readFileSync(new URL('../web/'+file,import.meta.url),'utf8'),scope);
 return new Type();
}
function render(node,count){const out=new Float32Array(count);node.process([],[[out]]);return out;}
test('continuous playback preserves every sample across packet boundaries and plays short tails',()=>{
 const p=processor('playback-worklet.js');const pcm=Int16Array.from({length:1500},(_,i)=>((i*197)%60000)-30000);
 for(let i=0;i<pcm.length;i+=100)p.port.onmessage({data:{pcm:pcm.slice(i,i+100)}});
 assert.ok(render(p,600).every(x=>x===0));
 const output=render(p,1500);for(let i=0;i<1500;i++)assert.equal(output[i],pcm[i]/32768);
 assert.ok(render(p,128).every(x=>x===0));
 p.port.onmessage({data:{pcm:new Int16Array(100).fill(2000)}});
 render(p,600);assert.ok(render(p,100).every(x=>x===2000/32768));
});
test('reset and overflow never replay an obsolete audio queue',()=>{
 const p=processor('playback-worklet.js');p.port.onmessage({data:{pcm:new Int16Array(100).fill(1)}});p.port.onmessage({data:{reset:true}});
 assert.ok(render(p,800).every(x=>x===0));
 for(let i=0;i<21;i++)p.port.onmessage({data:{pcm:new Int16Array(100).fill(i+1)}});
 render(p,600);assert.ok(render(p,100).every(x=>x===21/32768));assert.ok(render(p,128).every(x=>x===0));
});
test('warm microphone produces no idle frames and rejects stale stop generations',()=>{
 const p=processor('mic-worklet.js');const messages=[];p.port.postMessage=x=>messages.push(structuredClone(x));
 const input=()=>p.process([[new Float32Array(128).fill(.25)]]);
 for(let i=0;i<10;i++)input();assert.equal(messages.length,0);
 p.port.onmessage({data:{active:true,session:'a'}});input();assert.equal(messages[0].session,'a');assert.equal(messages[0].samples.length,100);
 p.port.onmessage({data:{active:false,session:'a'}});for(let i=0;i<10;i++)input();assert.equal(messages.length,1);
 p.port.onmessage({data:{active:true,session:'b'}});p.port.onmessage({data:{active:false,session:'a'}});input();assert.equal(messages[1].session,'b');assert.equal(messages[1].samples.length,100);
});
