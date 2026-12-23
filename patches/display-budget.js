// Limit only high-rate display captures while hidden. No camera or mic hooks.
(()=>{try{
 const media=navigator.mediaDevices, capture=media?.getDisplayMedia;
 if(!capture || window.__fluxerDisplayBudget)return;
 const active=new Set();
 let enabled=true, timer=null, hidden=false;
 function reconcile(s){
  s.pending=s.pending.then(async()=>{
   const t=s.track.deref();
   if(!active.has(s)||t?.readyState!=='live'){active.delete(s);return}
   const current=t.getConstraints();
   if(s.saved){
    // Do not overwrite constraints changed by the app during the share.
    if(JSON.stringify(current)!==s.applied){s.saved=null;active.delete(s);return}
    if(!hidden){await t.applyConstraints(s.saved);s.saved=null}
    return;
   }
   if(!hidden || !(t.getSettings().frameRate>30))return;
   const f=current.frameRate;
   if(f?.exact!=null || f?.min>30 || f?.max<=30 || typeof f==='number'&&f<=30)return;
   await t.applyConstraints({...current,frameRate:{max:30}});
   s.saved=current;s.applied=JSON.stringify(t.getConstraints());
  }).catch(()=>{});
 }
 function update(){
  clearTimeout(timer);
  if(enabled&&document.hidden){timer=setTimeout(()=>{
   if(enabled&&document.hidden){hidden=true;active.forEach(reconcile)}
  },2000)}else{hidden=false;active.forEach(reconcile)}
 }
 media.getDisplayMedia=async function(...args){
  const stream=await Reflect.apply(capture,this,args);
  try{for(const track of stream.getVideoTracks()){
   const s={track:new WeakRef(track),pending:Promise.resolve(),saved:null};
   track.addEventListener('ended',()=>active.delete(s),{once:true});
   active.add(s);if(hidden)reconcile(s);
  }}catch{}
  return stream;
 };
 document.addEventListener('visibilitychange',update);
 window.__fluxerDisplayBudget={setEnabled(value){enabled=!!value;update()}};
 update();
}catch{}})();
