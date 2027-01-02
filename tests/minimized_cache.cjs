// Exercise the actual injected timer, without loading Electron or waiting five minutes.
const patches=require('../patches/manifest.json').patches;
const source=patches.find(p=>p.id==='main-memory-minimize').replacements[0].new;
const {EventEmitter}=require('events'),assert=require('assert/strict'),vm=require('vm');
const xt=new EventEmitter(),win=new EventEmitter();let n=0,fire;
win.isDestroyed=()=>false;win.isMinimized=()=>true;win.webContents={isDestroyed:()=>false,session:{clearCache(){n++}}};
// The Electron module handle is a minified variable; read its name from the injected text.
const found=source.match(/;([A-Za-z_$][\w$]*)\.on\('browser-window-created'/);
assert(found,'minimize block not found in main-memory-minimize');
const start=source.lastIndexOf(';'+found[1]+".on('browser-window-created'")+1;
vm.runInNewContext(source.slice(start),{[found[1]]:xt,setTimeout(f,t){assert.equal(t,300000);return fire=f},clearTimeout(){fire=null}});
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
