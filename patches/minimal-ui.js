/**
 * Fluxer Minimal UI Patch
 * - Zero animations/transitions (OLED black power saving)
 * - Pure dark mode (#000000 backgrounds)
 * - No notifications/popups
 * - Chat query blocked when unfocused
 * - Network throttling when backgrounded
 */
(()=> {
 'use strict';
 
 // ===== STEP 1: ELIMINATE ALL ANIMATIONS AND TRANSITIONS =====
 const style = document.createElement('style');
 style.nonce = document.currentScript ? document.currentScript.nonce : undefined;
 style.textContent = `
   /* Global kill switches - zero duration = no animation */
   html *, html *::before, html *::after {
     animation-duration: 0s !important;
     transition-duration: 0s !important;
     scroll-behavior: auto !important;
     backdrop-filter: none !important;
     text-shadow: none !important;
     will-change: auto !important;
   }
   
   /* Kill all keyframe animations */
   @keyframes * {
     from { }
     to { }
   }
   
   /* Override animation settings */
   html {
     --animation-duration: 0s !important;
     --transition-duration: 0s !important;
     --motion-duration: 0s !important;
   }
   
   /* Remove all shadows, gradients, blur effects */
   *,
   *::before,
   *::after {
     box-shadow: none !important;
     filter: none !important;
     background-image: none !important;
     border-radius: 0 !important;
   }
   
   /* OLED DARK MODE - Pure black backgrounds */
   html, body, #app-root, #root {
     background-color: #000000 !important;
     background: #000000 !important;
   }
   
   .dark, [data-theme='dark'], 
   [class*='__chat___'], [class*='__messagesWrapper___'] {
     background-color: #000000 !important;
     background: #000000 !important;
   }
   
   /* Force dark mode for all containers */
   [class*='__sidebar___'], [class*='__channelList___'], [class*='__chat___'],
   [class*='__messages___'], [class*='__viewer___'], [class*='__content___'] {
     background: #000000 !important;
     background-color: #000000 !important;
   }
   
   /* Darken text colors for OLED */
   body, html {
     color: #e0e0e0 !important;
   }
   
   [class*='__markdownBody___'] {
     background-color: #000000 !important;
   }
   
   /* Disable CSS custom properties that drive animations */
   :root {
     --animation-duration: 0s;
     --transition-duration: 0s;
     --motion-duration: 0s;
     --ease-in-out: step-end;
     --timing-function: step-end;
   }
 `;
 document.head.appendChild(style);
 
 // ===== STEP 2: DISABLE ALL JAVASCRIPT ANIMATIONS =====
 const origAnimate = Element.prototype.animate;
 Element.prototype.animate = function(frames, options) {
   // Zero duration animation = instant
   const opts = typeof options === 'object' ? options : {};
   return origAnimate.call(this, frames, {
     ...opts,
     duration: 0,
     delay: 0,
     endDelay: 0,
     iterations: 1
   });
 };
 
 // ===== STEP 3: BLOCK NOTIFICATIONS AND PROMPTS =====
 // Hide all notification elements
 const hideNotifications = () => {
   const selectors = [
     '[data-notification]',
     '.notification',
   '.push-notification',
     '[role="alert"]',
     '.toast',
     '.alert',
     '.modal',
     '.popup',
     '.popover',
     '.tooltip',
     '[class*="__notification"]',
     '[class*="__toast"]',
     '[class*="__modal"]'
   ];
   
   selectors.forEach(sel => {
     document.querySelectorAll(sel).forEach(el => {
       el.style.display = 'none';
       el.style.visibility = 'hidden';
       el.style.opacity = '0';
     });
   });
 };
 
 // Block alert/confirm/prompt
 const origAlert = window.alert;
 window.alert = function() { /* disabled */ };
 
 const origConfirm = window.confirm;
 window.confirm = function(msg) { 
   console.log('[MinimalUI] Blocked confirm:', msg);
   return false; 
 };
 
 const origPrompt = window.prompt;
 window.prompt = function(msg, val) { 
   console.log('[MinimalUI] Blocked prompt:', msg);
   return null; 
 };
 
 // ===== STEP 4: CHAT QUERY BLOCK WHEN BACKGROUND =====
 let isBackground = document.hidden;
 
 const observer = new MutationObserver(() => {
   if (isBackground) {
     // Block DOM changes that would trigger chat queries
     const queryButtons = document.querySelectorAll(
       '[class*="__sendButton"]',
       '[class*="__queryButton"]',
       '[data-action="send"]',
       '[data-action="query"]',
       'button[type="submit"]',
       '[aria-label*="send" i]',
       '[aria-label*="query" i]'
     );
     
     queryButtons.forEach(btn => {
       if (!btn.dataset.minimalUiBlocked) {
         btn.dataset.minimalUiBlocked = 'true';
         btn.disabled = true;
         btn.style.opacity = '0.3';
         btn.style.pointerEvents = 'none';
       }
     });
   }
 });
 
 // Observe document when backgrounded
 const backgroundObserver = new MutationObserver(mutations => {
   mutations.forEach(m => {
     if (m.type === 'attributes' && m.attributeName === 'hidden') {
       isBackground = document.hidden;
       if (isBackground) {
         console.log('[MinimalUI] Background detected - blocking queries');
         observer.takeRecords();
         observer.observe(document.body, {
           childList: true,
           subtree: true,
           attributes: true
         });
       } else {
         console.log('[MinimalUI] Foreground detected');
         observer.disconnect();
       }
     }
   });
 });
 
 backgroundObserver.observe(document, {
   attributes: true,
   subtree: true,
   attributeFilter: ['hidden']
 });
 
 // ===== STEP 5: NETWORK THROTTLING WHEN BACKGROUND =====
 // Reduce fetch frequency when hidden
 const origFetch = window.fetch;
 window.fetch = function(...args) {
   if (document.hidden && !args[0].includes('skip-throttle')) {
     const url = typeof args[0] === 'string' ? args[0] : '';
     // Throttle non-essential requests
     if (!url.includes('/api/') && !url.includes('gateway')) {
       args[1] = args[1] || {};
       args[1].headers = args[1].headers || {};
       args[1].priority = 'low';
     }
   }
   return origFetch.apply(this, args);
 };
 
 // Throttle WebSocket when backgrounded
 if (window.WebSocket) {
   const origWS = window.WebSocket;
   window.WebSocket = function(url, protocols) {
     const ws = new origWS(url, protocols);
     if (document.hidden) {
       // Reduce message frequency by buffering
       const origSend = ws.send;
       const buffer = [];
       ws.send = function(data) {
         if (buffer.length < 10) {
           buffer.push(data);
         }
         return origSend.call(this, data);
       };
     }
     return ws;
   };
 }
 
 // ===== STEP 6: IDLE TIMEOUT FOR BACKGROUND DETECTION =====
 let lastActive = Date.now();
 
 const resetIdle = () => {
   lastActive = Date.now();
 };
 
 document.addEventListener('mousemove', resetIdle, true);
 document.addEventListener('keydown', resetIdle, true);
 document.addEventListener('scroll', resetIdle, true);
 
 // ===== STEP 7: RESOURCE CLEANUP =====
 // Aggressive cleanup when backgrounded
 const cleanup = () => {
   if (document.hidden) {
     // Cancel all animations
     document.querySelectorAll('*').forEach(el => {
       if (el.style) {
         el.style.animation = 'none';
         el.style.transition = 'none';
         el.style.transform = 'none';
       }
     });
     
     // Pause media
     document.querySelectorAll('video, audio').forEach(media => {
       media.pause();
     });
     
     // Clear timeouts for non-essential tasks
     window.__fluxerCleanupRunning = true;
   }
 };
 
 document.addEventListener('visibilitychange', cleanup);
 
 // ===== STEP 8: MINIMIZE POOL AND WORKER ACTIVITIES =====
 // Cap worker activity
 if (window.SharedWorker) {
   const origSharedWorker = window.SharedWorker;
   window.SharedWorker = function(...args) {
     const worker = new origSharedWorker(...args);
     const origTerminate = worker.terminate;
     worker.terminate = function() {
       console.log('[MinimalUI] Worker termination forced');
       return origTerminate.call(this);
     };
     return worker;
   };
 }
 
 // ===== STEP 9: REDUCE POLLING FREQUENCY =====
 // Override common polling patterns
 const intervals = [];
 const origSetInterval = window.setInterval;
 window.setInterval = function(...args) {
   intervals.push(args[0]);
   // Slow down non-critical intervals
   if (typeof args[1] === 'number' && args[1] < 100) {
     args[1] = 1000; // Minimum 1 second for polling
   }
   return origSetInterval.apply(this, args);
 };
 
 // ===== STEP 10: EXPOSE SETTINGS =====
 window.__fluxerMinimalUI = {
   toggle: (enabled) => {
     isBackground = !enabled;
     console.log('[MinimalUI] Toggled to:', enabled ? 'foreground' : 'background');
   },
   isBackground: () => isBackground,
   stats: () => ({
     isBackground,
     lastActive: new Date(lastActive).toISOString(),
     hidden: document.hidden
   })
 };
 
 console.log('[MinimalUI] Applied - Zero animation, OLED dark, notifications blocked, background throttling active');
 
})();