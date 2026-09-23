(function(root){
 class Registry {
  constructor(saved={}){this.saved=saved;this.live=new Map();}
  session(doc){
   if(!doc)return null;
   let s=this.live.get(doc.id);
   if(!s){s={docId:doc.id,docPath:doc.path,docName:doc.name,...(doc.path&&this.saved[doc.path]||{})};this.live.set(doc.id,s);}
   s.docPath=doc.path;s.docName=doc.name;return s;
  }
  remember(s){if(s&&s.docPath&&s.source){this.saved[s.docPath]={source:s.source,pass:s.pass,selected:s.selected,view:s.view};}}
 }
 if(typeof module!=='undefined')module.exports={Registry};else root.MatteSessions={Registry};
})(this);
