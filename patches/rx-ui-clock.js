// Presentation only: never pause the audio graph, admission or stall recovery.
let uiClock=null;
function syncUiClock(){
 if(document.hidden){
  if(uiClock!==null)clearInterval(uiClock);
  uiClock=null;
  return;
 }
 if(uiClock!==null)return;
 let ticks=0;
 uiClock=setInterval(()=>{
  if(document.hidden)return;
  if(tracks.size)updateMeters();
  if(++ticks===4){ticks=0;refreshUI()}
 },400);
 refreshUI();
 if(tracks.size)updateMeters();
}
document.addEventListener('visibilitychange',syncUiClock);
syncUiClock();
