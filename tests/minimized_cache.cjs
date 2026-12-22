// Exercise the actual injected timer, without loading Electron or waiting five minutes.
const patches=require('../patches/manifest.json').patches;
const source=patches.find(p=>p.id==='main-memory-minimize').replacements[0].new;
const {EventEmitter}=require('events'),assert=require('assert/strict'),vm=require('vm');
const xt=new EventEmitter(),win=new EventEmitter();let n=0,fire;
win.isDestroyed=()=>false;win.isMinimized=()=>true;win.webContents={isDestroyed:()=>false,session:{clearCache(){n++}}};
vm.runInNewContext(source.slice(source.lastIndexOf(";xt.on('browser-window-created'")),{xt,setTimeout(f,t){assert.equal(t,300000);return fire=f},clearTimeout(){fire=null}});
assert(source.includes('--expose-gc --max-old-space-size=512'));
xt.emit('browser-window-created',null,win);
win.emit('minimize');
assert(fire);
win.emit('restore');
assert(!fire);
win.emit('minimize');
fire();
assert.equal(n,1);
win.emit('minimize');
win.emit('closed');
assert(!fire);console.log('timer PASS');
