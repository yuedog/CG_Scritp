'use strict';
const {app,imaging,core,action} = require('photoshop');
function target(scene) {
  const doc=app.activeDocument;
  if(!doc)throw Error('请先在 Photoshop 打开目标文档');
  if(Number(doc.width)!==scene.width||Number(doc.height)!==scene.height)
    throw Error('目标文档必须与 EXR displayWindow 尺寸一致：'+scene.width+' × '+scene.height+'，请勿裁切或缩放目标文档');
  return doc.id;
}
async function send(kind,pixels,scene,documentID,options={}) {
  if(!['selection','group','color'].includes(kind))throw Error('发送类型无效');
  const components=kind==='color'?3:1;
  if(pixels.length!==scene.width*scene.height*components)throw Error('像素长度不匹配，已取消发送');
  await core.executeAsModal(async context=>{
    if(target(scene)!==documentID)throw Error('活动文档已切换，请重新发送');
    const doc=app.activeDocument;
    const history=await context.hostControl.suspendHistory({documentID,name:'MatteLink '+kind});
    let imageData=null,stage='准备像素';
    async function report(text){stage=text;if(context.isCancelled)throw Error('用户已取消');if(context.reportProgress)context.reportProgress({commandName:'MatteLink · '+text});if(options.onProgress)await options.onProgress(text);}

    try {
      // Quantize only at the Photoshop boundary; 16-bit full range preserves fractional edges.
      if(doc.quickMaskMode)doc.quickMaskMode=false;
      doc.activeChannels=doc.componentChannels;
      await report('准备原分辨率像素');
      await report('转换原分辨率像素');
      const data=new Uint16Array(pixels.length);
      for(let i=0;i<data.length;i++)data[i]=Math.round(Math.max(0,Math.min(1,pixels[i]))*65535);
      imageData=await imaging.createImageDataFromBuffer(data,{width:scene.width,height:scene.height,components,fullRange:true,colorSpace:components===1?'Grayscale':'RGB',colorProfile:components===1?'Gray Gamma 2.2':'sRGB IEC61966-2.1'});
      if(kind==='color') {
        const layer=await doc.createLayer({name:'MatteLink · Color IDs'});
        await imaging.putPixels({documentID,layerID:layer.id,imageData,replace:true,targetBounds:{left:0,top:0}});
      } else {
        await report('写入 Photoshop 文档选区');
        await imaging.putSelection({documentID,imageData,replace:true,targetBounds:{left:0,top:0}});
        if(kind==='group') {
          await report('创建组和组蒙版');
          const group=await doc.createLayerGroup({name:'MatteLink · '+scene.selected.map(x=>x.name).join(' + ').slice(0,180)});
          await action.batchPlay([
            {_obj:'select',_target:[{_ref:'layer',_id:group.id}],makeVisible:false},
            {_obj:'make',new:{_class:'channel'},at:{_ref:'channel',_enum:'channel',_value:'mask'},using:{_enum:'userMaskEnabled',_value:'revealSelection'}}
          ],{}).then(results=>{for(const r of results)if(r._obj==='error')throw Error(r.message||'创建组蒙版失败');});
          const mask=await action.batchPlay([{_obj:'get',_target:[{_property:'hasUserMask'},{_ref:'layer',_id:group.id},{_ref:'document',_id:documentID}]}],{});
          if(mask[0]._obj==='error'||mask[0].hasUserMask!==true)throw Error('组蒙版未创建成功');
          await doc.selection.deselect();
        }
        if(doc.quickMaskMode)doc.quickMaskMode=false;
        doc.activeChannels=doc.componentChannels;
      }
      await report('完成发送，提交历史记录');
      await context.hostControl.resumeHistory(history,true);
    } catch(e) {await context.hostControl.resumeHistory(history,false);throw Error(stage+'失败：'+(e.message||String(e)));}
    finally {if(imageData)imageData.dispose();}
  },{commandName:'MatteLink — Send to Photoshop'});
}
function documentContext(){
  const d=app.activeDocument;if(!d)return null;let path=null;
  try{if(typeof d.path==='string'&&d.path)path=d.path;}catch(_){}
  return {id:String(d.id),path,name:d.title||d.name||String(d.id)};
}
function subscribe(fn){return action.addNotificationListener(['select','open','close','save'],fn);}
module.exports={target,send,documentContext,subscribe};
