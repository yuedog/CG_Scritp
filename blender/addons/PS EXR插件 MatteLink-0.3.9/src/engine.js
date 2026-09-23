'use strict';
const {parseExr,decodeExrPart}=require('@bb-studio/exr');
const clamp=x=>Number.isFinite(x)?Math.max(0,Math.min(1,x)):0;
function headerText(value){if(typeof value!=='string'||[...value].some(c=>c.charCodeAt(0)>255))return value;const decoded=new TextDecoder().decode(Uint8Array.from(value,c=>c.charCodeAt(0)));return decoded.includes('\ufffd')?value:decoded;}
const tick=()=>new Promise(r=>setTimeout(r,0));
function hashBits(hex){let n=parseInt(hex,16)>>>0;const e=(n>>>23)&255;return (e===0||e===255?n^(1<<23):n)>>>0;}
function color(id){let n=Math.imul(id^(id>>>16),0x45d9f3b)>>>0;n=Math.imul(n^(n>>>16),0x45d9f3b)>>>0;return [0.22+(n&255)/340,0.22+((n>>>8)&255)/340,0.22+((n>>>16)&255)/340];}
// Scanline even-odd fill: supports concave and self-crossing freehand paths.
function polygonRegion(points,x0,y0,x1,y1){
 if(points.length<3||points.some(p=>!Number.isFinite(p.x)||!Number.isFinite(p.y)))throw Error('自由选区至少需要三个有效点');
 const width=x1-x0,out=new Uint8Array(width*(y1-y0));
 for(let y=y0;y<y1;y++){const scan=y+.5,cross=[];for(let i=0,j=points.length-1;i<points.length;j=i++){
  const a=points[j],b=points[i];if((a.y>scan)!==(b.y>scan))cross.push(a.x+(scan-a.y)*(b.x-a.x)/(b.y-a.y));
 }cross.sort((a,b)=>a-b);for(let i=0;i+1<cross.length;i+=2){const left=Math.max(x0,Math.ceil(cross[i]-.5)),right=Math.min(x1,Math.ceil(cross[i+1]-.5));if(right>left)out.fill(1,(y-y0)*width+left-x0,(y-y0)*width+right-x0);}}
 return out;
}
class Scene {
 static async read(buffer){
  const structure=parseExr(buffer),groups=new Map(),indexes=[],metadata=[];
  for(const part of structure.parts){const metas={};for(const [k,v] of Object.entries(part.attributes)){const m=/^cryptomatte\/([^/]+)\/(.+)$/.exec(k);if(m)(metas[m[1]]||(metas[m[1]]={}))[m[2]]=v;}metadata.push(...Object.values(metas));}
  for(const meta of metadata)for(const key of Object.keys(meta))meta[key]=headerText(meta[key]);
  let geometry=null;
  for(const part of structure.parts){
   const dw=part.dataWindow,display=part.displayWindow||dw;
   if(!dw||!display)throw Error('EXR 缺少图像窗口');
   if(part.type&&part.type!=='scanlineimage')throw Error('纯插件版暂只支持 scanline EXR，请输出扫描线格式');
   const width=display.xMax-display.xMin+1,height=display.yMax-display.yMin+1;
   if(!Number.isSafeInteger(width*height)||width<=0||height<=0)throw Error('EXR 图像尺寸无效');
   if(dw.xMin<display.xMin||dw.yMin<display.yMin||dw.xMax>display.xMax||dw.yMax>display.yMax)throw Error('暂不支持超出 displayWindow 的 overscan');
   const key=JSON.stringify(display);if(geometry&&geometry.key!==key)throw Error('多 part 的 displayWindow 必须一致');geometry={key,width,height,display};
   const metas={};for(const [k,v] of Object.entries(part.attributes)){const m=/^cryptomatte\/([^/]+)\/(.+)$/.exec(k);if(m)(metas[m[1]]||(metas[m[1]]={}))[m[2]]=v;}
   metadata.push(...Object.values(metas));
   for(const c of part.channels){
    const effective=/^[RGBAXrgba]$/.test(c.name)&&typeof part.attributes.name==='string'?part.attributes.name+'.'+c.name:c.name;
    const m=/^(.*?)(\d{2,})\.([RGBArgba])$/.exec(effective);
    if(m && (/crypto/i.test(m[1])||metadata.some(v=>v.name===m[1]))){
     if(!groups.has(m[1]))groups.set(m[1],new Map());
     const ranks=groups.get(m[1]),rank=Number(m[2]);if(!ranks.has(rank))ranks.set(rank,{});
     if(ranks.get(rank)[m[3].toUpperCase()])throw Error('重复 Cryptomatte rank：'+effective);
     ranks.get(rank)[m[3].toUpperCase()]={part,c};
    }else if(/(^|\.)(IndexOB|IndexMA|ObjectIndex|MaterialIndex)(\.[XxRr])?$/.test(effective))indexes.push({name:effective,part,c});
   }
  }
  const passes=[];
  for(const [prefix,ranks] of groups){
   const meta=metadata.find(m=>m.name===headerText(prefix))||{},names=new Map();
   if(meta.hash&&meta.hash!=='MurmurHash3_32')throw Error('不支持的 Cryptomatte hash');
   if(meta.conversion&&meta.conversion!=='uint32_to_float32')throw Error('不支持的 Cryptomatte conversion');
   if(meta.manifest)for(const [name,hex] of Object.entries(JSON.parse(meta.manifest)))names.set(hashBits(hex),name);
   const pairs=[];for(const rank of [...ranks.keys()].sort((a,b)=>a-b)){
    const r=ranks.get(rank);if(!'RGBA'.split('').every(c=>r[c]))throw Error(prefix+' 缺少 RGBA rank');
    if([r.R,r.B].some(v=>[5,8,9].includes(v.part.compression)))throw Error('Cryptomatte 请使用无损 ZIP/PIZ/RLE 压缩，当前有损压缩可能破坏 ID');
    if(r.R.c.pixelType!==2||r.B.c.pixelType!==2)throw Error('Cryptomatte ID 必须使用 FLOAT32，不能用 HALF');
    pairs.push([r.R,r.G],[r.B,r.A]);
   }
   passes.push({name:headerText(prefix),pairs,names,warning:meta.manif_file&&!meta.manifest?'外部 manifest 未导入，显示数字 ID；覆盖率不受影响':''});
  }
  for(const index of indexes)passes.push({name:index.name,index,names:new Map(),warning:'普通 Index 通道没有原始抗锯齿覆盖率，请优先使用 Cryptomatte'});
  if(!passes.length)throw Error('没有找到 Cryptomatte / IndexOB / IndexMA 通道');
  const s=new Scene();Object.assign(s,{buffer,structure,passes,...geometry});await s.activate(0);return s;
 }
 async activate(index){
  if(!Number.isInteger(index)||!this.passes[index])throw Error('通道无效');
  const p=this.passes[index],decoded=new Map(),n=this.width*this.height;
  const get=ref=>{
   if(!decoded.has(ref.part.id)){
    decoded.set(ref.part.id,decodeExrPart(this.buffer,this.structure,{partId:ref.part.id}));
   }
   const c=decoded.get(ref.part.id).channels[ref.c.name];
   if(c.xSampling!==1||c.ySampling!==1)throw Error('ID 通道不支持子采样');
   const d=ref.part.dataWindow,sw=d.xMax-d.xMin+1,sh=d.yMax-d.yMin+1;
   if(c.data.length!==sw*sh)throw Error('EXR 通道尺寸不匹配');
   if(sw===this.width&&sh===this.height&&d.xMin===this.display.xMin&&d.yMin===this.display.yMin)return c.data;
   const data=new Float32Array(n),ox=d.xMin-this.display.xMin,oy=d.yMin-this.display.yMin;
   for(let y=0;y<sh;y++)data.set(c.data.subarray(y*sw,(y+1)*sw),(y+oy)*this.width+ox);
   return data;
  };
  const ids=[],weights=[];
  if(p.index){const data=get(p.index),id=new Uint32Array(n),w=new Float32Array(n);for(let i=0;i<n;i++){id[i]=Math.max(0,Math.round(data[i]))>>>0;w[i]=id[i]?1:0;}ids.push(id);weights.push(w);}
  else for(const [a,b] of p.pairs){await tick();const raw=get(a),w=get(b);for(let i=0;i<n;i++)w[i]=clamp(w[i]);ids.push(new Uint32Array(raw.buffer,raw.byteOffset,raw.length));weights.push(w);}
  Object.assign(this,{index,p,ids,weights,selected:new Map(),cache:new Map(),undo:[]});
 }
 coverage(id){const out=new Float32Array(this.width*this.height);for(let r=0;r<this.ids.length;r++){const ids=this.ids[r],w=this.weights[r];for(let i=0;i<out.length;i++)if(ids[i]===id)out[i]+=w[i];}for(let i=0;i<out.length;i++)out[i]=clamp(out[i]);return out;}
 components(id){
  if(this.cache.has(id))return this.cache.get(id);
  const cov=this.coverage(id),labels=new Int32Array(cov.length),queue=new Int32Array(cov.length);let count=0;
  for(let i=0;i<cov.length;i++)if(cov[i]>0&&!labels[i]){
   count++;let head=0,tail=1;queue[0]=i;labels[i]=count;
   while(head<tail){const k=queue[head++],x=k%this.width,y=Math.floor(k/this.width);
    for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++){
     const xx=x+dx,yy=y+dy;if(xx<0||yy<0||xx>=this.width||yy>=this.height)continue;
     const q=yy*this.width+xx;if(cov[q]>0&&!labels[q]){labels[q]=count;queue[tail++]=q;}
    }
   }
  }
  const result={cov,labels,count};this.cache.set(id,result);while(this.cache.size>2)this.cache.delete(this.cache.keys().next().value);return result;
 }
 snapshot(){this.undo.push(new Map([...this.selected].map(([k,v])=>[k,new Set(v)])));if(this.undo.length>20)this.undo.shift();}
 async pick(rect,{mode='replace',connected=false,contain=false,threshold=0,point=false,polygon=null}={}){
  if(!['replace','add','subtract'].includes(mode)||!Number.isFinite(threshold)||threshold<0||threshold>1)throw Error('选择参数无效');
  let [x0,y0,x1,y1]=rect.map(Math.floor);[x0,x1]=[x0,x1].sort((a,b)=>a-b).map(x=>Math.max(0,Math.min(this.width,x)));[y0,y1]=[y0,y1].sort((a,b)=>a-b).map(y=>Math.max(0,Math.min(this.height,y)));
  if(x1<=x0||y1<=y0)return;
  const region=polygon?polygonRegion(polygon,x0,y0,x1,y1):null;
  const inside=(x,y)=>x>=x0&&x<x1&&y>=y0&&y<y1&&(!region||region[(y-y0)*(x1-x0)+x-x0]!==0);
  const candidates=new Map();
  for(let r=0;r<this.ids.length;r++)for(let y=y0;y<y1;y++)for(let x=x0;x<x1;x++){
   if(!inside(x,y))continue;
   const i=y*this.width+x,id=this.ids[r][i],weight=this.weights[r][i];if(id&&weight>threshold)candidates.set(id,(candidates.get(id)||0)+weight);
  }
  if(point&&candidates.size){let best=0,total=-1;for(const id of candidates.keys()){let value=0;for(let r=0;r<this.ids.length;r++)if(this.ids[r][y0*this.width+x0]===id)value+=this.weights[r][y0*this.width+x0];if(value>total){best=id;total=value;}}candidates.clear();candidates.set(best,total);}
  if(candidates.size>4096)throw Error('单次最多选择 4096 个 ID');
  const hits=new Map();
  for(const id of candidates.keys()){
   await tick();const {cov,labels,count}=this.components(id),touched=new Set(),outside=new Set();
   for(let y=y0;y<y1;y++)for(let x=x0;x<x1;x++){const i=y*this.width+x;if(inside(x,y)&&cov[i]>threshold)touched.add(labels[i]);}
   touched.delete(0);
   if(contain&&!point)for(let i=0;i<labels.length;i++){const x=i%this.width,y=Math.floor(i/this.width);if(labels[i]&&!inside(x,y))outside.add(labels[i]);}
   const chosen=connected?touched:new Set(Array.from({length:count},(_,i)=>i+1));
   if(contain&&!point){if(connected){for(const c of outside)chosen.delete(c);}else if(outside.size)chosen.clear();}
   if(chosen.size)hits.set(id,chosen);
  }
  this.snapshot();if(mode==='replace')this.selected=hits;else for(const [id,labels] of hits){const old=this.selected.get(id)||new Set();for(const c of labels){if(mode==='add')old.add(c);else old.delete(c);}if(old.size)this.selected.set(id,old);else this.selected.delete(id);}
 }
 matte(){const out=new Float32Array(this.width*this.height);for(const [id,chosen] of this.selected){const {cov,labels}=this.components(id);for(let i=0;i<out.length;i++)if(chosen.has(labels[i]))out[i]+=cov[i];}for(let i=0;i<out.length;i++)out[i]=clamp(out[i]);return out;}
 rgb(){const n=this.width*this.height,out=new Float32Array(n*3),colors=new Map();for(let r=0;r<this.ids.length;r++){const ids=this.ids[r],w=this.weights[r];for(let i=0;i<n;i++)if(ids[i]&&w[i]){let c=colors.get(ids[i]);if(!c){c=color(ids[i]);colors.set(ids[i],c);}for(let k=0;k<3;k++)out[i*3+k]+=c[k]*w[i];}}for(let i=0;i<out.length;i++)out[i]=clamp(out[i]);return out;}
 preview(view='ids',matte=null,region=null){
  const left=region?Math.max(0,Math.min(this.width-1,Math.floor(region.left))):0,top=region?Math.max(0,Math.min(this.height-1,Math.floor(region.top))):0;
  const right=region?Math.max(left+1,Math.min(this.width,Math.ceil(region.right))):this.width,bottom=region?Math.max(top+1,Math.min(this.height,Math.ceil(region.bottom))):this.height;
  const ratio=region?Math.max(.001,Math.min(1,region.ratio)):Math.min(1,1600/Math.max(this.width,this.height)),width=Math.max(1,Math.ceil((right-left)*ratio)),height=Math.max(1,Math.ceil((bottom-top)*ratio));
  const data=new Uint8Array(width*height*3),m=matte||this.matte(),colors=new Map();
  for(let y=0;y<height;y++)for(let x=0;x<width;x++){
   const i=Math.min(this.height-1,top+Math.floor(y*(bottom-top)/height))*this.width+Math.min(this.width-1,left+Math.floor(x*(right-left)/width)),o=(y*width+x)*3;
   if(view==='ids' && m[i]>0){data[o]=data[o+1]=data[o+2]=255;continue;}
   if(view==='matte'){data[o]=data[o+1]=data[o+2]=Math.round(m[i]*255);continue;}
   const rgb=[0,0,0];for(let r=0;r<this.ids.length;r++){const id=this.ids[r][i],w=this.weights[r][i];if(id&&w){let c=colors.get(id);if(!c){c=color(id);colors.set(id,c);}for(let k=0;k<3;k++)rgb[k]+=c[k]*w;}}
   const factor=1;for(let k=0;k<3;k++)data[o+k]=Math.round(clamp(rgb[k])*factor*255);
  }return {data,width,height,left,top,right,bottom};
 }
 info(){return {width:this.width,height:this.height,origin:[this.display.xMin,this.display.yMin],active:this.index,passes:this.passes.map(p=>p.name),warning:this.p.warning,selected:[...this.selected].map(([id,c])=>({id:id.toString(16).padStart(8,'0'),name:this.p.names.get(id)||'ID '+id.toString(16).padStart(8,'0'),components:c.size}))};}
}
module.exports={Scene,hashBits,color};
const {zlibSync}=require('fflate');
function png16(pixels,width,height){
 const raw=new Uint8Array((width*2+1)*height),dv=new DataView(raw.buffer);
 for(let y=0;y<height;y++)for(let x=0;x<width;x++)dv.setUint16(y*(width*2+1)+1+x*2,Math.round(clamp(pixels[y*width+x])*65535),false);
 const table=new Uint32Array(256);for(let i=0;i<256;i++){let c=i;for(let j=0;j<8;j++)c=c&1?0xedb88320^(c>>>1):c>>>1;table[i]=c>>>0;}
 function chunk(name,data){const out=new Uint8Array(data.length+12),v=new DataView(out.buffer);v.setUint32(0,data.length);for(let i=0;i<4;i++)out[i+4]=name.charCodeAt(i);out.set(data,8);let c=0xffffffff;for(let i=4;i<out.length-4;i++)c=table[(c^out[i])&255]^(c>>>8);v.setUint32(out.length-4,(c^0xffffffff)>>>0);return out;}
 const header=new Uint8Array(13),h=new DataView(header.buffer);h.setUint32(0,width);h.setUint32(4,height);header[8]=16;
 const parts=[new Uint8Array([137,80,78,71,13,10,26,10]),chunk('IHDR',header),chunk('IDAT',zlibSync(raw)),chunk('IEND',new Uint8Array())];
 const out=new Uint8Array(parts.reduce((a,p)=>a+p.length,0));let offset=0;for(const p of parts){out.set(p,offset);offset+=p.length;}return out;
}
module.exports.png16=png16;

function pngRGB(pixels,width,height){
 const raw=new Uint8Array((width*3+1)*height);
 for(let y=0;y<height;y++)raw.set(pixels.subarray(y*width*3,(y+1)*width*3),y*(width*3+1)+1);
 const table=new Uint32Array(256);for(let i=0;i<256;i++){let c=i;for(let j=0;j<8;j++)c=c&1?0xedb88320^(c>>>1):c>>>1;table[i]=c>>>0;}
 function chunk(name,data){const out=new Uint8Array(data.length+12),v=new DataView(out.buffer);v.setUint32(0,data.length);for(let i=0;i<4;i++)out[i+4]=name.charCodeAt(i);out.set(data,8);let c=0xffffffff;for(let i=4;i<out.length-4;i++)c=table[(c^out[i])&255]^(c>>>8);v.setUint32(out.length-4,(c^0xffffffff)>>>0);return out;}
 const header=new Uint8Array(13),h=new DataView(header.buffer);h.setUint32(0,width);h.setUint32(4,height);header[8]=8;header[9]=2;
 const parts=[new Uint8Array([137,80,78,71,13,10,26,10]),chunk('IHDR',header),chunk('IDAT',zlibSync(raw,{level:1})),chunk('IEND',new Uint8Array())];
 const out=new Uint8Array(parts.reduce((a,p)=>a+p.length,0));let offset=0;for(const p of parts){out.set(p,offset);offset+=p.length;}return out;
}

module.exports.pngRGB=pngRGB;
