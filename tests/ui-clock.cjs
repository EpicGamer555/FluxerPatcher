const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const timers=new Set(),tracks=new Set();let visibility,reads=0,paints=0;
const document={hidden:true,addEventListener(event,fn){assert.equal(event,'visibilitychange');visibility=fn}};
vm.runInNewContext(fs.readFileSync('patches/rx-ui-clock.js','utf8'),{document,tracks,updateMeters(){reads++},refreshUI(){paints++},setInterval(fn,ms){assert.equal(ms,400);timers.add(fn);return fn},clearInterval(fn){timers.delete(fn)}});
assert.equal(timers.size,0);document.hidden=false;visibility();visibility();assert.equal(timers.size,1);
const tick=[...timers][0];for(let i=0;i<4;i++)tick();assert.equal(reads,0);assert.equal(paints,2);
tracks.add({});tick();assert.equal(reads,1);document.hidden=true;visibility();tick();assert.equal(reads,1);assert.equal(timers.size,0);
document.hidden=false;visibility();assert.equal(reads,2);assert.equal(timers.size,1);console.log('visibility, idle, stale tick and resume passed');
