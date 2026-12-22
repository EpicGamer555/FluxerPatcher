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
  .find(p=>p.id==='rx-group-call').replacements[0].new;
const CHAIN_GRACE_MS=6000, calls=[];
function chainDropToRNNoise(t){calls.push(t)}
const check=Function('performance','CHAIN_GRACE_MS','chainDropToRNNoise',
 src.slice(src.indexOf('function chainSlow('),src.indexOf('function guardChains'))+';return chainStatsCheck')({now:()=>9000},6000,chainDropToRNNoise);
const slot={}, n={__rxSlot:slot,__rxWatch:{t0:0,prevQ:0,prevUr:0,bad:0}};
for(let i=1;i<=6;i++){
 check('A',n,{q:i*100,underruns:[0,30,30,60,90,120][i-1],msAvg:10});
 assert.equal(calls.length,i===6?1:0);
}
let Processor;
global.AudioWorkletProcessor=class {constructor(){this.port={postMessage(){}}}};
global.registerProcessor=(_,c)=>Processor=c;
require('./patches/rx/rx-chain.worklet.js');
const p=new Processor({processorOptions:{delayQuanta:6,blockQuanta:3}});
let sent=0;p.wired=true;p.data={postMessage(){sent++}};
for(let q=0;q<90;q++){
 const out=new Float32Array(128);
 p.process([[new Float32Array(128).fill(q<30?0:q)]],[[out]]);
 assert.equal(out[0],q<36?0:q-6);
 if(q<30)assert.equal(sent,0);
}
assert.equal(sent,2);
"""], cwd=Path(__file__).resolve().parents[1], check=True)
