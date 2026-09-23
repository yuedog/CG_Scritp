const path=require('path');const ROOT=path.resolve(__dirname,'..');
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const context={TextDecoder,TextEncoder,setTimeout,Uint8Array,Uint16Array,Uint32Array,Int32Array,Float32Array,ArrayBuffer,DataView,console};vm.createContext(context);vm.runInContext(fs.readFileSync(path.join(ROOT,'plugin/engine.js'),'utf8'),context);
const E=context.MatteEngine;
(async()=>{
 const s=await E.Scene.read(new Uint8Array(fs.readFileSync(path.join(ROOT,'samples/antialias-demo.exr'))));
 assert.equal(s.width,800);assert.equal(s.passes.length,2);
 await s.pick([285,255,286,256],{point:true});assert.equal(s.selected.size,1);let m=s.matte();assert(m.some(v=>v>0&&v<1));assert(m[425*800+135]===1);
 await s.pick([285,255,286,256],{point:true,connected:true});assert.equal(s.matte()[425*800+135],0);
 await s.pick([135,425,136,426],{point:true,connected:true,mode:'add'});assert.equal(s.matte()[425*800+135],1);
 await s.pick([285,255,286,256],{point:true,connected:true,mode:'subtract'});assert.equal(s.matte()[255*800+285],0);
 await s.pick([0,0,800,520],{contain:true});assert.equal(s.selected.size,2);
 assert.equal(E.png16(s.matte(),800,520)[0],137);
 const ids=s.preview('ids'),matte=s.preview('matte');assert.equal(ids.data[425*800*3+135*3],255);assert(matte.data.some(v=>v>0&&v<255));
 const id=s.ids[0][255*800+285];s.selected.clear();for(const weights of s.weights)weights[255*800+285]=0; s.weights[0][255*800+285]=1e-8;s.cache.clear();await s.pick([285,255,286,256]);assert(s.selected.has(id),'touch includes arbitrarily small positive coverage');
 await s.activate(1);assert(s.info().warning.includes('抗锯齿'));
 console.log('PASS pure JS: real EXR decode, antialias, connected add/subtract, strict box, index warning, PNG16');
})().catch(e=>{console.error(e);process.exit(1)});
