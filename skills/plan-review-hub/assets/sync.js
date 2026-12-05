/* Saves that survive a slow or unreachable hub, and news that the open plan changed.

   HubSync.send(op) queues a save in localStorage, sends the queue in order, retries
   with backoff, and gives each save a client id the server de-duplicates on. This
   file also draws the "Saving…" toast, the offline banner and the "plan updated"
   toast; their styles are the "sync" block in hub.css, and hub.js follows along
   with HubSync.on.

   Every key is under this hub's id (data-hub on <body>), which also goes with each
   save, so a different hub later at the same address never sees or takes them. Each
   queued save is its own key, prh:<hub>:op:<seq>-<cid>, so tabs never overwrite
   each other's queue; key order is send order.

   Loaded on every hub page, before hub.js. The hub is plain http on a LAN, so no
   secure-context APIs (crypto.randomUUID is one). */
window.HubSync = (function(){
  var HUB = document.body.getAttribute('data-hub') || '';
  var PREFIX = 'prh:'+HUB+':', OPS = PREFIX+'op:';
  var RELOAD = 'prh-reload';
  var memory = {};  // what localStorage refused (denied or full): this tab only

  function read(name){
    var key=PREFIX+name;
    if(key in memory){ return memory[key]; }
    try{ return JSON.parse(localStorage.getItem(key)); }catch(e){ return null; }
  }
  function write(name, value){
    var key=PREFIX+name;
    try{
      if(value==null){ localStorage.removeItem(key); } else { localStorage.setItem(key, JSON.stringify(value)); }
      delete memory[key];
    }catch(e){ if(value==null){ delete memory[key]; } else { memory[key]=value; } }
  }
  function newId(){
    return Array.prototype.map.call(crypto.getRandomValues(new Uint8Array(12)), function(b){
      return ('0'+b.toString(16)).slice(-2);
    }).join('');
  }
  // this tab's id: it survives a reload, and each tab has its own
  var TAB=(function(){
    try{ var t=sessionStorage.getItem('prh-tab'); if(!t){ t=newId(); sessionStorage.setItem('prh-tab', t); } return t; }
    catch(e){ return newId(); }
  })();
  function request(url, opts, ms){
    if(window.AbortController){
      var ctl=new AbortController(); opts.signal=ctl.signal;
      setTimeout(function(){ ctl.abort(); }, ms);
    }
    return fetch(url, opts);
  }

  // ---- the outbox ----
  // op: {key, cid, rid (the record it changes), from (the tab), page, url, body, json, error}
  var listeners=[], busy=false, sending='', offline='', delay=1, due=0, timer=null, last=0;
  function queue(){
    var keys={};
    try{ for(var i=0; i<localStorage.length; i++){ keys[localStorage.key(i)]=1; } }catch(e){}
    Object.keys(memory).forEach(function(k){ keys[k]=1; });
    return Object.keys(keys).filter(function(k){ return k.indexOf(OPS)===0; }).sort().map(function(k){
      var op=read(k.slice(PREFIX.length)); if(op){ op.key=k.slice(PREFIX.length); } return op;
    }).filter(Boolean);
  }
  function put(op){ if(read(op.key)){ write(op.key, op); } }  // unless another tab has settled it
  function unsaved(){ return queue().filter(function(o){ return PREFIX+o.key in memory; }).length; }
  function emit(event, op, reply){ listeners.forEach(function(fn){ fn(event, op, reply); }); }
  function changed(){ draw(); emit('change'); }

  // {ok, reply} when the hub has answered for good, {retry: why} to send again later
  function post(op){
    var body=Object.assign({}, op.body, {hub:HUB}), type, data;
    if(op.json){
      body.clientId=op.cid;
      type='application/json'; data=JSON.stringify(body);
    } else {
      body.cid=op.cid;
      var form=new URLSearchParams();
      Object.keys(body).forEach(function(k){ form.append(k, body[k]==null?'':body[k]); });
      type='application/x-www-form-urlencoded'; data=form.toString();
    }
    return request(op.url, {method:'POST', headers:{'Content-Type':type}, body:data}, 20000).then(function(r){
      if(r.status===401){ return {retry:'auth'}; }
      if(r.status===408 || r.status===429 || r.status>=500){ return {retry:'offline'}; }
      // a 200 with ok false is a refusal too: an edit of a note removed in another tab
      return r.json().then(function(reply){ return {ok:r.ok && !(reply && reply.ok===false), reply:reply}; });
    }).catch(function(){ return {retry:'offline'}; });
  }
  function flush(){
    if(busy){ return; }
    var op=queue().filter(function(o){ return !o.error; })[0];
    if(!op){ offline=''; clearTimeout(timer); changed(); return; }
    busy=true; sending=op.key; clearTimeout(timer);
    post(op).then(function(res){
      busy=false; sending='';
      if(res.retry){ offline=res.retry; wait(); changed(); return; }
      offline=''; delay=1;
      if(res.ok){
        write(op.key, null);
        // the draft is saved now, unless the reviewer has typed on since sending it
        if(op.draft && JSON.stringify(read(op.draft))===JSON.stringify(op.draftValue)){ write(op.draft, null); }
        // a later review queued by the same page builds on this one
        queue().forEach(function(o){
          if(o.rid===op.rid && o.from===op.from && o.body.rev && o.body.rev===op.body.rev){ o.body.rev=res.reply.rev; put(o); }
        });
      } else {  // refused: keep it, and let the reviewer retry or discard it
        op.error=(res.reply&&res.reply.error)||'refused by the hub'; put(op);
      }
      emit(res.ok?'saved':'failed', op, res.reply);
      changed(); flush();
    });
  }
  function wait(){
    clearTimeout(timer);
    due=Date.now()+delay*1000;
    timer=setTimeout(probe, delay*1000);
    delay=Math.min(delay*2, 16);
  }
  function probe(){
    clearTimeout(timer); due=0; draw();
    request('/healthz', {cache:'no-store'}, 5000).then(function(r){
      if(!r.ok){ throw new Error(); }
      flush();
    }).catch(function(){ wait(); draw(); });
  }
  function retryNow(){
    queue().forEach(function(o){ if(o.error){ delete o.error; put(o); } });
    delay=1; changed();
    if(offline){ probe(); } else { flush(); }
  }
  function discardRefused(){
    queue().filter(function(o){ return o.error; }).forEach(function(o){ write(o.key, null); emit('discarded', o); });
    changed();
  }
  function send(op){
    op.cid=op.cid||newId();
    // replace: drop what this tab queued for the same record and has not sent yet,
    // and a refused one only when replace names its key. Another tab's stays queued.
    queue().forEach(function(o){
      if(op.replace && o.rid===op.rid && (o.key===op.replace || (o.from===op.from && !o.error && o.key!==sending))){ write(o.key, null); }
    });
    last=Math.max(last+1, Date.now());
    op.key='op:'+('00000000000000'+last).slice(-15)+'-'+op.cid;
    write(op.key, op);
    changed(); flush();
  }
  function drop(rid){
    queue().forEach(function(o){ if(o.rid===rid){ write(o.key, null); } });
    changed();
  }
  // {record id: 'saving' | 'waiting' | 'failed' (its add was refused, so it exists
  // only here) | 'change-failed' (a later edit or removal was refused)}
  function statuses(){
    var out={};
    queue().forEach(function(o){
      var was=out[o.rid];
      if(o.error){ out[o.rid]=(was==='failed' || /-add$/.test(o.url)) ? 'failed' : 'change-failed'; }
      else if(!was){ out[o.rid]=offline?'waiting':'saving'; }
    });
    return out;
  }

  // ---- banner and toasts ----
  function el(tag, cls, text){
    var e=document.createElement(tag); e.className=cls||''; if(text){ e.textContent=text; } return e;
  }
  function button(label, cls, fn){
    var b=el('button', cls, label); b.type='button'; b.addEventListener('click', fn); return b;
  }
  function setText(e, text){ if(e.textContent!==text){ e.textContent=text; } }
  function changes(n){ return n+(n===1?' change':' changes'); }

  var bar=document.querySelector('.topbar')||document.body;
  var banner=el('div','sync-banner'); banner.hidden=true; banner.setAttribute('role','status');
  var bannerText=el('span'), countdown=el('span'); countdown.setAttribute('aria-hidden','true');
  var discard=button('Discard', 'sync-btn', discardRefused);
  [bannerText, countdown, button('Retry now', 'sync-btn sync-retry', retryNow), discard].forEach(function(e){ banner.appendChild(e); });
  bar.appendChild(banner);
  var toasts=el('div','sync-toasts'); document.body.appendChild(toasts);
  var status=el('div','sync-toast sync-status'); status.hidden=true; status.setAttribute('role','status');
  var spin=el('span','sync-spin'), statusText=el('span');
  status.appendChild(spin); status.appendChild(statusText); toasts.appendChild(status);
  var saving=false, fade=null;

  function draw(){
    var ops=queue(), refused=ops.filter(function(o){ return o.error; });
    var waiting=ops.length-refused.length, down=!!(offline && waiting), parts=[];
    if(down){ parts.push(offline==='auth'?'Sign in again with the hub link':'Offline', changes(waiting)+' waiting'); }
    if(refused.length){ parts.push(changes(refused.length)+' not saved: '+refused[0].error); }
    if((down || refused.length) && unsaved()){ parts.push('Not saved on this device: keep this tab open'); }
    banner.hidden=!parts.length;
    bar.classList.toggle('has-banner', !!parts.length);
    setText(bannerText, parts.join(' · '));
    var left=Math.ceil((due-Date.now())/1000);
    setText(countdown, down ? '· '+(left>0?'Retrying in '+left+'s':'Retrying…') : '');
    discard.hidden=!refused.length;
    if(waiting && !offline){
      clearTimeout(fade); saving=true;
      status.hidden=false; spin.hidden=false; setText(statusText, 'Saving…');
    } else if(saving){
      saving=false;
      if(ops.length){ status.hidden=true; return; }
      spin.hidden=true; setText(statusText, '✓ Saved');
      fade=setTimeout(function(){ status.hidden=true; }, 2000);
    }
  }
  setInterval(function(){ if(offline){ draw(); } }, 1000);
  window.addEventListener('online', function(){ if(offline){ retryNow(); } });
  document.addEventListener('visibilitychange', function(){ if(offline && !document.hidden){ probe(); } });
  window.addEventListener('storage', function(e){ if(!e.key || e.key.indexOf(OPS)===0){ changed(); } });
  // with localStorage denied or full, closing the tab would lose what is still queued
  window.addEventListener('beforeunload', function(e){ if(unsaved()){ e.preventDefault(); e.returnValue=''; } });

  // ---- "this plan was updated", and a reload that keeps the reader's place ----
  var BLOCKS='.hero, .main-col > .card > h2, .spec-section > summary, .spec-section > div > *, .fb form > *';
  function sections(){ return Array.prototype.slice.call(document.querySelectorAll('.spec-section')); }
  function reload(){
    var anchor=null, blocks=Array.prototype.slice.call(document.querySelectorAll(BLOCKS));
    for(var y=bar.offsetHeight+4; y<window.innerHeight && !anchor; y+=12){
      var hit=document.elementFromPoint(window.innerWidth/3, y), block=hit&&hit.closest(BLOCKS);
      if(block){ anchor={text:block.textContent.slice(0,200), n:blocks.indexOf(block), top:block.getBoundingClientRect().top}; }
    }
    try{
      sessionStorage.setItem(RELOAD, JSON.stringify({path:location.pathname, y:window.scrollY, anchor:anchor,
        open:sections().map(function(d){ return [d.firstElementChild.textContent, d.open]; })}));
      history.scrollRestoration='manual';
    }catch(e){}
    location.reload();
  }
  function restore(){
    var saved=null;
    try{ saved=JSON.parse(sessionStorage.getItem(RELOAD)); sessionStorage.removeItem(RELOAD); }catch(e){}
    if(!saved || saved.path!==location.pathname){ return; }
    saved.open.forEach(function(pair){
      sections().forEach(function(d){ if(d.firstElementChild.textContent===pair[0]){ d.open=pair[1]; } });
    });
    // by the block that was at the top, as the update may have added text above it
    function place(){
      var a=saved.anchor, blocks=document.querySelectorAll(BLOCKS), best=-1;
      for(var i=0; a && i<blocks.length; i++){
        if(blocks[i].textContent.slice(0,200)===a.text && (best<0 || Math.abs(i-a.n)<Math.abs(best-a.n))){ best=i; }
      }
      if(best<0){ window.scrollTo(0, saved.y); } else { window.scrollBy(0, blocks[best].getBoundingClientRect().top-a.top); }
    }
    // again once the sections now on screen have their real height (content-visibility)
    place();
    requestAnimationFrame(function(){ requestAnimationFrame(place); });
    setTimeout(function(){ place(); history.scrollRestoration='auto'; }, 300);
  }
  window.addEventListener('load', restore);

  function watch(plan, version){
    var card=el('div','sync-toast sync-update'); card.hidden=true; card.setAttribute('role','status');
    var acts=el('span','sync-acts');
    acts.appendChild(button('Reload', 'sync-btn sync-primary', reload));
    acts.appendChild(button('Later', 'sync-btn', function(){ card.hidden=true; }));
    card.appendChild(el('span','','This plan was updated by the agent'));
    card.appendChild(acts);
    card.appendChild(el('small','','Your scroll position and draft notes are kept.'));
    toasts.appendChild(card);
    function check(){
      if(document.hidden){ return; }
      request('/version?plan='+encodeURIComponent(plan), {cache:'no-store'}, 4000)
        .then(function(r){ return r.ok ? r.json() : null; })
        .then(function(j){ if(j && j.version!==version){ version=j.version; card.hidden=false; } })
        .catch(function(){});
    }
    setInterval(check, 5000);
    document.addEventListener('visibilitychange', check);
  }
  var field=document.getElementById('plan-version');
  if(field){ watch(field.form.elements.planId.value, field.value); }

  draw();
  setTimeout(flush, 0);  // after hub.js has subscribed

  return {id:newId, hub:HUB, tab:TAB, read:read, write:write, send:send, drop:drop, statuses:statuses, reload:reload,
          pending:function(page){ return queue().filter(function(o){ return o.page===page; }); },
          on:function(fn){ listeners.push(fn); }};
})();
