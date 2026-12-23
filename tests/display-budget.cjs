const vm=require('node:vm'),assert=require('node:assert/strict');
const src=require('fs').readFileSync('patches/display-budget.js','utf8');
(async()=>{
 let timer,change,end,c={width:1920,frameRate:60},writes=0;
 const t={readyState:'live',getConstraints:()=>c,getSettings:()=>({frameRate:60}),applyConstraints:async v=>{writes++;c=v},addEventListener:(_,f)=>end=f};
 const stream={getVideoTracks:()=>[t]},mediaDevices={getDisplayMedia:async()=>stream};
 const document={hidden:false,addEventListener:(_,f)=>change=f},window={};
 vm.runInNewContext(src,{document,window,navigator:{mediaDevices},setTimeout:(f,n)=>{assert.equal(n,2000);timer=f},clearTimeout:()=>{timer=null}});
 const tick=()=>new Promise(setImmediate);
 assert.equal(await mediaDevices.getDisplayMedia(),stream);
 document.hidden=true;change();assert.equal(writes,0);timer();await tick();assert.equal(c.frameRate.max,30);assert.equal(c.width,1920);
 document.hidden=false;change();await tick();assert.equal(c.frameRate,60);
 document.hidden=true;change();timer();await tick();window.__fluxerDisplayBudget.setEnabled(false);await tick();assert.equal(c.frameRate,60);
 window.__fluxerDisplayBudget.setEnabled(true);timer();await tick();c={frameRate:24};document.hidden=false;change();await tick();assert.equal(c.frameRate,24);end();console.log('display capture, delay, restore, disable and app override passed');
})();
