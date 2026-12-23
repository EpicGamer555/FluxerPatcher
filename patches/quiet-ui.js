(()=>{
 const style=document.createElement('style');style.nonce=document.currentScript.nonce;
 style.textContent=`
 html *,html *::before,html *::after,html,html *::backdrop{animation:none!important;transition:none!important;scroll-behavior:auto!important;backdrop-filter:none!important;text-shadow:none!important;will-change:auto!important}
 [class*='__typing'],[class*='__channelTyping'],[class*='__statusTyping'],[class*='__unreadPill'],[class*='__mentionBadge']{display:none!important}
 [class*='__sidebar___'],[class*='__channelList___'],[class*='__messagesWrapper___'],[class*='__chat___']{background-image:none!important;box-shadow:none!important}
 [class*='__sidebar___']{border-inline-end:1px solid color-mix(in srgb,currentColor 15%,transparent)}
 [class*='__channelItem___']{border-radius:3px!important;box-shadow:none!important}
 [aria-selected=true],[aria-current=page]{outline:1px solid currentColor;outline-offset:-2px}
 :focus-visible{outline:2px solid #679eff!important;outline-offset:-2px}
 #fp-open{position:fixed;top:42px;left:50%;z-index:2147483646;background:#15335d;color:white;border:1px solid #85b8ff;border-radius:5px;padding:7px 14px;font:600 14px system-ui;cursor:pointer;-webkit-app-region:no-drag}`;
 document.head.append(style);
 const animate=Element.prototype.animate;
 Element.prototype.animate=function(frames,options){const a=animate.call(this,frames,{...(typeof options==='object'?options:{}),duration:0,delay:0,endDelay:0,iterations:1});return a};
 let nav,enabled=false,gesture=false,button,store;
 const dirty=new Set();
 const active=id=>!!id&&(id===window._mediaEngineFacade?.channelId||enabled&&(id===nav?.channelId||id===nav?.threadId));
 function enable(){enabled=true;button?.remove();button=null}
 function prompt(){
  if(enabled||!nav?.channelId){button?.remove();button=null;return}
  if(button)return;
  button=document.createElement('button');button.id='fp-open';button.textContent='Load current chat';
  button.onclick=()=>{enable();for(const channelId of new Set([nav.channelId,nav.threadId]))if(channelId)store?.handleChannelSelect({channelId,guildId:nav.guildId})};
  document.body.append(button);
 }
 function arm(e){if(!e.isTrusted||enabled)return;gesture=true;setTimeout(()=>gesture=false,1000)}
 document.addEventListener('click',arm,true);document.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' ')arm(e)},true);
 window.__fpQuiet={active,dirty,bind(s){store=s},reset(){enabled=false;dirty.clear();prompt()},route(n){nav=n;if(gesture&&n.channelId)enable();if(document.body)prompt();else document.addEventListener('DOMContentLoaded',prompt,{once:true})},
 select(s,id){store=s;if(!active(id))return false;if(dirty.delete(id))s.clearMessages(id);return true},
 event(t){const d=t.data,k=t.type;if(k==='TYPING_START'||k==='FORUM_UNREADS')return false;
 if(k==='PASSIVE_UPDATES'&&d?.channels){const channels={};for(const id in d.channels){if(active(id))channels[id]=d.channels[id];else dirty.add(id)}return {...t,data:{...d,channels}}}
 if(d?.channel_id&&(/^(MESSAGE_(CREATE|UPDATE|DELETE|REACTION|POLL)|CHANNEL_PINS_UPDATE|CALL_CREATE)/.test(k))&&!active(d.channel_id)){dirty.add(d.channel_id);return false}
 return t}
 };
})();
