import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required")
class CallAudioTests(unittest.TestCase):
    def test_deadlines_and_silence(self):
        subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict'), fs = require('node:fs');
const src = JSON.parse(fs.readFileSync('patches/manifest.json')).patches
  .find(p=>p.id==='rx-busy-cost').replacements[0].new;
assert.ok(src.includes('overlay v16 init'), 'overlay is v16');
const logs=[], armed=[], T=[];
const STUB={
  CHAIN_GRACE_MS:6000, CHAIN_RETRY_MS:20000, CHAIN_ADMIT_MS:4.0, CHAIN_BUDGET_MS:8,
  STAGE_MS:{dfn:3.12,gtcrn:2.86,dtln:3.62},
  settings:{stages:{dfn:true,gtcrn:true,dtln:true}},
  normStages:s=>({dfn:!s||s.dfn!==false,gtcrn:!s||s.gtcrn!==false,dtln:!s||s.dtln!==false}),
  trackTag:t=>String(t), log:(...a)=>logs.push(a.join(' ')), chainOps:{stats:()=>[]}, chainTrackCount:()=>1,
  chainName:()=>'DFN3+GTCRN+DTLN', dropSession:()=>{}, refreshUI:()=>{}, arm:(t)=>armed.push(t),
  allowed:()=>true, tracks:T,
};
const names=Object.keys(STUB);
const api=Function('performance',...names,
  src.slice(src.indexOf('function chainStatsSnapshot('),src.indexOf('function guardChains'))+';return {chainStatsCheck,planSends,schedBusy,stagesLabel,lighterStagesFor,trackCostMs,schedSnapshot}')({now:()=>9000},...names.map(k=>STUB[k]));
const {chainStatsCheck,planSends,schedBusy,stagesLabel,lighterStagesFor,trackCostMs,schedSnapshot}=api;

// 1) all stages on: a slow track is trimmed to the cheapest neural stage (DFN3), not RNNoise.
const t1={audioContext:{state:'running'},attachedElements:[1]};
const slot1={}, n1={__rxSlot:slot1,__rxStages:{dfn:true,gtcrn:true,dtln:true},__rxWatch:{t0:0,prevQ:0,prevUr:0,bad:0},__rxStats:{}};
for(let i=1;i<=6;i++){
  chainStatsCheck(t1,n1,{q:i*100,underruns:[0,30,30,60,90,120][i-1],msAvg:10});
  assert.equal(t1.__fluxerRxDemoted, undefined, 'never demoted to RNNoise at i='+i);
  assert.equal(armed.length, i>=6?1:0);
}
assert.deepEqual(t1.__fluxerRxTrim,{dfn:true,gtcrn:false,dtln:false});
assert.equal(slot1.retryAfter, 11500);
assert.deepEqual(lighterStagesFor({dfn:true,gtcrn:true,dtln:true}),{dfn:true,gtcrn:false,dtln:false});
assert.deepEqual(lighterStagesFor({dfn:false,gtcrn:true,dtln:true}),{dfn:false,gtcrn:true,dtln:false});
assert.equal(lighterStagesFor({dfn:true,gtcrn:false,dtln:false}), null);
assert.equal(stagesLabel({dfn:true,gtcrn:true,dtln:true}), 'DFN3+GTCRN+DTLN');
assert.equal(trackCostMs({__rxStats:{msAvg:2.2}}), 2.2);
assert.ok(Math.abs(trackCostMs({__rxStages:{dfn:true,gtcrn:true,dtln:false}})-5.98)<1e-9);
assert.ok(Math.abs(trackCostMs({__rxStages:{dfn:false,gtcrn:true,dtln:true}})-6.48)<1e-9);

// 2) single stage and still slow: RNNoise temporarily, with a retry deadline.
const t2={audioContext:{state:'running'},attachedElements:[1]};
const slot2={}, n2={__rxSlot:slot2,__rxStages:{dfn:true,gtcrn:false,dtln:false},__rxWatch:{t0:0,prevQ:0,prevUr:0,bad:0},__rxStats:{}};
for(let i=1;i<=6;i++) chainStatsCheck(t2,n2,{q:i*100,underruns:[0,30,30,60,90,120][i-1],msAvg:10});
assert.equal(t2.__fluxerRxDemoted,'slow');
assert.equal(t2.__fluxerRxRetryAt, 9000+20000);
assert.equal(n2.__rxSlow, true);
assert.equal(armed.length, 2);

// 3) admission plan: per worker only speaking tracks whose combined cost fits the budget; loudest first.
const k1={},k2={},k3={},k4={},sA={},sB={};
const list=[
  {k:k1,slot:sA,open:true,active:true,rms:0.1,cost:2.6},
  {k:k2,slot:sA,open:true,active:true,rms:0.2,cost:2.6},
  {k:k3,slot:sA,open:false,active:true,rms:0.05,cost:2.6},
  {k:k4,slot:sB,open:false,active:true,rms:0.01,cost:2.6},
];
const want=planSends(list);
assert.ok(want.has(k2)); assert.ok(want.has(k4));
assert.ok(!want.has(k1)); assert.ok(!want.has(k3));
assert.equal(want.size,2);
const heavy=planSends([{k:k1,slot:sA,open:false,active:true,rms:0.01,cost:9}]);
assert.ok(heavy.has(k1),'a lone speaker is always admitted');

// 4) schedBusy drives {t:'send'} to the worklet nodes.
const sent=[];
const mkNode=(slot,name,act,ms)=>({__rxChain:true,__rxSlot:slot,__rxStages:{dfn:true,gtcrn:false,dtln:false},__rxSend:false,__rxAct:act,__rxStats:{msAvg:ms},port:{postMessage:m=>sent.push([name,m])}});
const na=mkNode(sA,'A',{a:1,rms:0.1},2.6), nb=mkNode(sA,'B',{a:1,rms:0.2},2.6), nc=mkNode(sB,'C',{a:0,rms:0.0},2.6);
T.push({__fluxerRxSession:{node:na}},{__fluxerRxSession:{node:nb}},{__fluxerRxSession:{node:nc}});
schedBusy();
assert.equal(nb.__rxSend,true); assert.equal(na.__rxSend,false); assert.equal(nc.__rxSend,false);
assert.deepEqual(sent,[['B',{t:'send',on:true}]]);
assert.deepEqual(schedSnapshot(),{neural:3,admitted:1});

// 5) worklet admission gate: closed = no blocks sent, delayed dry through the idle expander, zero underruns.
let Processor;
global.sampleRate=48000;
const posted=[];
global.AudioWorkletProcessor=class {constructor(){this.port={postMessage:m=>posted.push(m)}}};
global.registerProcessor=(_,c)=>Processor=c;
require('./patches/rx/rx-chain.worklet.js');
const p=new Processor({processorOptions:{delayQuanta:6,blockQuanta:3,actHold:25}});
let blocks=0;p.wired=true;p.data={postMessage:(m)=>{if(m.t==='in')blocks++}};
p.port.onmessage({data:{t:'send',on:false}});
const run=(proc,from,to,amp)=>{let last;for(let q=from;q<to;q++){const out=new Float32Array(128);proc.process([[new Float32Array(128).fill(amp)]],[[out]]);last=out[127];}return last;};
const last=run(p,0,800,0.1);
assert.equal(blocks,0,'no blocks while admission is closed');
// constant 0.1 noise through the idle gate: floor=0.1, gate target=1-0.85 -> -16.5 dB
const expect=0.1*0.15;
assert.ok(Math.abs(last-expect)<1e-3,'idle expander attenuates steady noise ('+last+' vs '+expect+')');
const st1=posted.filter(m=>m.t==='stats').pop();
assert.equal(st1.underruns,0,'closed window is not an underrun');
assert.equal(st1.gated,794,'quanta after priming count as gated');
assert.equal(st1.send,0);
assert.equal(st1.act,0,'steady noise is not flagged as speech');
// loud speech passes the idle expander at full level once the gain has opened
const burst=run(p,800,808,0.5);
assert.equal(p.act,1,'speech-like level flagged active');
assert.ok(burst>0.49,'loud input passes the idle expander at unity ('+burst+')');
// open the gate: blocks go out; missing results inside the admitted window count as underruns
p.port.onmessage({data:{t:'send',on:true}});
run(p,808,1000,0.5);
assert.ok(blocks>0,'blocks sent once admission opens');
const st2=posted.filter(m=>m.t==='stats').pop();
assert.ok(st2.underruns>0,'missing results inside an admitted window count as underruns');
// open -> closed again: quanta after close are gated again
p.port.onmessage({data:{t:'send',on:false}});
assert.equal(p.send,false);
assert.equal(p.neuralTo,p.q);
// legacy timing path: send stays on, missing results play time-aligned dry input
const p2=new Processor({processorOptions:{delayQuanta:6,blockQuanta:3}});
let sent2=0;p2.wired=true;p2.data={postMessage:(m)=>{if(m.t==='in')sent2++}};
for(let q=0;q<90;q++){
  const out=new Float32Array(128);
  p2.process([[new Float32Array(128).fill(q<30?0:q)]],[[out]]);
  assert.equal(out[0],q<36?0:q-6);
  if(q<30)assert.equal(sent2,0);
}
assert.equal(sent2,2);
"""], cwd=Path(__file__).resolve().parents[1], check=True)

    def test_overlay_scheduler_source(self):
        subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict'), fs = require('node:fs');
const m = JSON.parse(fs.readFileSync('patches/manifest.json'));
const busy = m.patches.find(p=>p.id==='rx-busy-cost'), prev = m.patches.find(p=>p.id==='rx-busy-call'), group = m.patches.find(p=>p.id==='rx-group-call');
const src = busy.replacements[0].new;
assert.ok(prev.replacements[0].old === group.replacements[0].new, 'v16 patch chains on the v15 overlay');
assert.ok(busy.replacements[0].old === prev.replacements[0].new, 'v17 patch chains on the v16 overlay');
assert.equal(prev.sha256, group.post_sha256, 'v16 pre hash');
assert.equal(busy.sha256, prev.post_sha256, 'v17 pre hash');
assert.ok(src.includes('dfn:3.12,gtcrn:2.86,dtln:3.62'), 'benchmarked stage costs');
for (const needle of [
  'setInterval(schedBusy,CHAIN_SCHED_MS)',
  "chainOps.create(ctx,t.__fluxerRxTrim||null)",
  "t.__fluxerRxRetryAt=now+CHAIN_RETRY_MS",
  "node.port.postMessage({t:'send',on:!!on})",
  "if(trackStages)w.postMessage({t:'stages',id,stages:trackStages})",
  'function lighterStagesFor(',
  'overlay v16 init',
]) assert.ok(src.includes(needle), 'overlay missing: '+needle);
const wsrc = fs.readFileSync('patches/rx/rx-chain.worklet.js','utf8');
assert.ok(wsrc.includes("d.t === 'send'"), 'worklet handles send');
const ksrc = fs.readFileSync('patches/rx/rx-chain-worker.js','utf8');
assert.ok(ksrc.includes('perStages'), 'worker keeps per-track stages');
"""], cwd=Path(__file__).resolve().parents[1], check=True)
