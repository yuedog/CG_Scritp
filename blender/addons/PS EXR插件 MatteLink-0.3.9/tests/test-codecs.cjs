const path=require('path');const ROOT=path.resolve(__dirname,'..');
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const c={setTimeout,Uint8Array,Uint16Array,Uint32Array,Int32Array,Float32Array,ArrayBuffer,DataView};vm.createContext(c);vm.runInContext(fs.readFileSync(path.join(ROOT,'plugin/engine.js'),'utf8'),c);
(async()=>{for(const name of ['none','rle','zips','zip','piz','multipart']){
 const s=await c.MatteEngine.Scene.read(new Uint8Array(fs.readFileSync(path.join(ROOT,'samples/fixtures',name+'.exr'))));await s.pick([0,0,1,1],{point:true});
 assert.deepEqual([...s.matte()],[.75,.25,0,1,0,.5]);assert.equal(s.info().selected[0].name,'物体测试');console.log('PASS '+name+' FLOAT32, coverage and UTF-8');
}})().catch(e=>{console.error(e);process.exit(1)});
