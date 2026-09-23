/* Presentation only: native-looking flat controls and truthful indeterminate progress. */
'use strict';
for(const button of document.querySelectorAll('.ui-button')){
 Object.defineProperty(button,'disabled',{get(){return this.getAttribute('aria-disabled')==='true';},set(value){this.setAttribute('aria-disabled',value?'true':'false');this.classList.toggle('disabled',!!value);}});
 button.addEventListener('click',e=>{if(button.disabled){e.preventDefault();e.stopImmediatePropagation();}},true);
 button.addEventListener('keydown',e=>{if(e.key===' '&&!button.disabled){e.preventDefault();button.dispatchEvent(new Event('click',{bubbles:true}));}});
}
var MatteUI=(()=>{
 let timer=null,position=0,running=false;
 const track=document.getElementById('progress-track'),fill=document.getElementById('progress-fill'),label=document.getElementById('progress-label'),dot=document.getElementById('status-dot');
 function begin(){running=true;position=0;clearInterval(timer);track.className='working';dot.className='working';fill.style.width='25%';fill.style.left='0%';label.textContent='处理中';track.removeAttribute('aria-valuenow');timer=setInterval(()=>{position=(position+7)%76;fill.style.left=position+'%';},140);}
 async function stage(text){if(!running)return;document.getElementById('status').textContent=text;document.getElementById('status').title=text;track.setAttribute('aria-valuetext',text);await new Promise(resolve=>setTimeout(resolve,24));}
 function finish(failed){running=false;clearInterval(timer);timer=null;track.className=failed?'error':'complete';dot.className=failed?'error':'';fill.style.left='0%';fill.style.width=failed?'0%':'100%';label.textContent=failed?'失败':'已就绪';track.setAttribute('aria-valuetext',failed?'操作失败':'操作结束');}
 return {begin,stage,finish};
})();
