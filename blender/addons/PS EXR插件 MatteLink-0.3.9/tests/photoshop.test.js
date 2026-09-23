const assert=require('node:assert/strict');
const fs=require('node:fs');const vm=require('node:vm');const path=require('node:path');
const calls=[];let fail=false;
const doc={layers:[],componentChannels:['RGB'],selection:{deselect:async()=>calls.push(['deselect'])},id:7,width:2,height:1,createLayer:async()=>({id:8}),createLayerGroup:async()=>({id:9})};
const mock={app:{activeDocument:doc},imaging:{
  createImageDataFromBuffer:async(data,options)=>{calls.push(['buffer',Array.from(data),options]);return {dispose:()=>calls.push(['dispose'])};},
  putSelection:async o=>{calls.push(['selection',o]);if(fail)throw Error('injected failure');},putPixels:async o=>calls.push(['pixels',o])},
  core:{executeAsModal:async fn=>fn({hostControl:{suspendHistory:async()=>1,resumeHistory:async(id,commit)=>calls.push(['history',commit])}})},
  action:{batchPlay:async a=>{calls.push(['batch',a]);return a.map(x=>x._obj==='get'?{hasUserMask:true}:{});}}};
const context={require:name=>{assert.equal(name,'photoshop');return mock;},module:{exports:{}},Uint16Array,Error};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../plugin/photoshop.js'),'utf8'),context);
const adapter=context.module.exports,scene={width:2,height:1,selected:[{name:'A'}]};
(async()=>{
  assert.equal(adapter.target(scene),7);
  await adapter.send('selection',new Float32Array([.25,.75]),scene,7);
  assert.deepEqual(calls.find(c=>c[0]==='buffer')[1],[16384,49151]);
  assert(calls.some(c=>c[0]==='selection'));assert(calls.some(c=>c[0]==='dispose'));
  calls.length=0;await adapter.send('group',new Float32Array([.25,.75]),scene,7);
  assert.equal(calls.find(c=>c[0]==='batch')[1][1].using._value,'revealSelection');
  assert(!calls.some(c=>c[0]==='batch'&&c[1].some(d=>d._obj==='refineSelectionEdge')));
  calls.length=0;fail=true;await assert.rejects(adapter.send('selection',new Float32Array([0,1]),scene,7));
  assert(calls.some(c=>c[0]==='history'&&c[1]===false));assert(calls.some(c=>c[0]==='dispose'));
  fail=false;await assert.rejects(adapter.send('selection',new Float32Array([0,1]),scene,99));
  assert.throws(()=>adapter.target({width:10,height:10}));
  console.log('PASS: Photoshop adapter contract tests (mock host, not a real Photoshop integration test)');
})().catch(e=>{console.error(e);process.exit(1);});
