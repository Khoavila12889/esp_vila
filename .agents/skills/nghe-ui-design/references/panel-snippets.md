# Panel HTML snippets (paste into panel.py string builders)

Remember: inside Python strings formatted with `%`, write `%%` for a literal
`%` (e.g. `style='--p:40%%'`). Icons are inline SVG (Lucide-style, 24×24,
`stroke="currentColor"`), so no network fetch is needed.

## Icons (stroke icons, Lucide geometry, ISC license)

```html
<!-- mic -->
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 19v3"/></svg>
<!-- settings (gear) -->
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>
<!-- book (library) -->
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V2H6.5A2.5 2.5 0 0 0 4 4.5v15zM4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5"/></svg>
<!-- music -->
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
<!-- activity (status) -->
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>
```

## Animated feedback blocks

```html
<!-- status orb; switch class: idle | listening | speaking | connecting | error -->
<span class="ng-orb idle"><!-- mic svg here --></span>

<!-- equalizer while audio plays (toggle .paused on audio pause) -->
<span class="ng-eq"><i></i><i></i><i></i><i></i><i></i></span>

<!-- success check (insert after save / MP3 done) -->
<svg class="ng-check" viewBox="0 0 52 52"><circle cx="26" cy="26" r="21"/><path d="M15 27l7 7 15-15"/></svg>

<!-- progress (render audio, import URL) -->
<div class="ng-progress"><b style="--p:40%"></b></div>

<!-- skeleton while lazy-loading audio list -->
<div class="ng-skel" style="height:44px;margin:8px 0"></div>
```

## JS helpers (append to LIB_JS or a small `<script>`)

```js
function ngToast(msg, ok){var t=document.createElement('div');t.className='ng-toast';
  t.innerHTML=(ok===false?'\u26a0\ufe0f ':'\u2705 ')+msg;document.body.appendChild(t);
  setTimeout(function(){t.remove()},2700);}
function ngBusy(btn,on){if(!btn)return;if(on){btn.dataset.l=btn.innerHTML;
  btn.setAttribute('aria-busy','true');btn.innerHTML='<span class="ng-spin"></span> '+btn.dataset.l;}
  else{btn.removeAttribute('aria-busy');if(btn.dataset.l)btn.innerHTML=btn.dataset.l;}}
// Equalizer follows <audio> elements automatically
document.addEventListener('play',function(e){var q=e.target.closest('.audiorow,.mp3done');
  q&&q.querySelectorAll('.ng-eq').forEach(function(x){x.classList.remove('paused')})},true);
document.addEventListener('pause',function(e){var q=e.target.closest('.audiorow,.mp3done');
  q&&q.querySelectorAll('.ng-eq').forEach(function(x){x.classList.add('paused')})},true);
```

Wire `ngBusy(this,true)` into existing handlers like `startMp3(this)` and
call `ngToast('Đã lưu')` where the panel currently shows `.ok` banners via JS.
