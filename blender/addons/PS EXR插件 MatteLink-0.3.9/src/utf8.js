'use strict';
// UXP versions without the Web Encoding globals still decode UTF-8 metadata locally.
if(typeof globalThis.TextDecoder==='undefined')globalThis.TextDecoder=class {
 decode(input=new Uint8Array()){
  const a=input instanceof ArrayBuffer?new Uint8Array(input):new Uint8Array(input.buffer,input.byteOffset,input.byteLength);let out='';
  for(let i=0;i<a.length;){const b=a[i];let cp=b,n=1;
   if(b>=0xc2&&b<=0xdf){cp=b&31;n=2;}else if(b>=0xe0&&b<=0xef){cp=b&15;n=3;}else if(b>=0xf0&&b<=0xf4){cp=b&7;n=4;}else if(b>=128){out+='\ufffd';i++;continue;}
   let ok=i+n<=a.length;for(let j=1;j<n&&ok;j++){if((a[i+j]&192)!==128)ok=false;else cp=(cp<<6)|(a[i+j]&63);}
   if(!ok||(n===2&&cp<128)||(n===3&&cp<2048)||(n===4&&cp<65536)||cp>0x10ffff||(cp>=0xd800&&cp<=0xdfff)){out+='\ufffd';i++;}else{out+=String.fromCodePoint(cp);i+=n;}
  }return out;
 }
};
if(typeof globalThis.TextEncoder==='undefined')globalThis.TextEncoder=class {
 encode(s=''){const out=[];for(const c of String(s)){let n=c.codePointAt(0);if(n>=0xd800&&n<=0xdfff)n=0xfffd;if(n<128)out.push(n);else if(n<2048)out.push(192|(n>>6),128|(n&63));else if(n<65536)out.push(224|(n>>12),128|((n>>6)&63),128|(n&63));else out.push(240|(n>>18),128|((n>>12)&63),128|((n>>6)&63),128|(n&63));}return new Uint8Array(out);}
};
