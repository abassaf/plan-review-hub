/* Saves that survive a slow or unreachable hub, and news that the open plan changed.

   HubSync.send(op) queues a save in localStorage (so one queue per hub origin),
   sends the queue in order, retries with backoff, and gives each save a client id
   the server de-duplicates on. This file also draws the "Saving…" toast, the
   offline banner and the "plan updated" toast; their styles are the "sync" block
   in hub.css, and hub.js follows along with HubSync.on.

   Loaded on every hub page, before hub.js. The hub is plain http on a LAN, so no
   secure-context APIs (crypto.randomUUID is one). */
window.HubSync = (function(){
  var QUEUE = 'prh-outbox';
  var RELOAD = 'prh-reload';
  var memory = {};  // stands in when localStorage is unavailable or full

  function read(key){
    if(key in memory){ return memory[key]; }
    try{ return JSON.parse(localStorage.getItem(key)); }catch(e){ return null; }
  }
  function write(key, value){
    try{
      if(value==null){ localStorage.removeItem(key); } else { localStorage.setItem(key, JSON.stringify(value)); }
      delete memory[key];
    }catch(e){ memory[key]=value; }
  }
  function newId(){
    return Array.prototype.map.call(crypto.getRandomValues(new Uint8Array(12)), function(b){
      return ('0'+b.toString(16)).slice(-2);
    }).join('');
  }
  function request(url, opts, ms){
    if(window.AbortController){
      var ctl=new AbortController(); opts.signal=ctl.signal;
      setTimeout(function(){ ctl.abort(); }, ms);
    }
    return fetch(url, opts);
  }

  // ---- the outbox ----
  // op: {cid, rid (the record it changes), page, url, body, json, at, error}
  var listeners=[], busy=false, offline='', delay=1, due=0, timer=null;
  function queue(){ return read(QUEUE) || []; }
  function keep(ops){ write(QUEUE, ops.length ? ops : null); }
  function emit(event, op, reply){ listeners.forEach(function(fn){ fn(event, op, reply); }); }
  function changed(){ draw(); emit('change'); }

  // {ok, reply} when the hub has answered for good, {retry: why} to send again later
  function post(op){
    var body=Object.assign({}, op.body), type, data;
    if(op.json){
      body.clientId=op.cid; body.ageMs=Math.max(0, Date.now()-op.at);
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
      return r.json().then(function(reply){ return {ok:r.ok, reply:reply}; });
    }).catch(function(){ return {retry:'offline'}; });
  }
  function flush(){
    if(busy){ return; }
    var op=queue().filter(function(o){ return !o.error; })[0];
    if(!op){ offline=''; clearTimeout(timer); changed(); return; }
    busy=true; clearTimeout(timer);
    post(op).then(function(res){
      busy=false;
      if(res.retry){ offline=res.retry; wait(); changed(); return; }
      offline=''; delay=1;
      var ops=queue();
      if(res.ok){
        ops=ops.filter(function(o){ return o.cid!==op.cid; });
        // the draft is saved now, unless the reviewer has typed on since sending it
        if(op.draft && JSON.stringify(read(op.draft))===JSON.stringify(op.draftValue)){ write(op.draft, null); }
      } else {  // refused: keep the text, and let the reviewer retry or discard it
        ops.forEach(function(o){ if(o.cid===op.cid){ o.error=(res.reply&&res.reply.error)||'refused by the hub'; } });
      }
      keep(ops);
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
    var ops=queue(); ops.forEach(function(o){ delete o.error; }); keep(ops);
    delay=1; changed();
    if(offline){ probe(); } else { flush(); }
  }
  function discardRefused(){
    var ops=queue();
    keep(ops.filter(function(o){ return !o.error; }));
    ops.filter(function(o){ return o.error; }).forEach(function(o){ emit('discarded', o); });
    changed();
  }
  function send(op){
    op.cid=op.cid||newId(); op.at=Date.now();
    var ops=queue().filter(function(o){ return !(op.replace && o.rid===op.rid); });
    ops.push(op); keep(ops);
    changed(); flush();
  }
  function drop(rid){ keep(queue().filter(function(o){ return o.rid!==rid; })); changed(); }
  // {record id: 'saving' | 'waiting' | 'failed'} for everything still queued
  function statuses(){
    var out={};
    queue().forEach(function(o){
      if(o.error){ out[o.rid]='failed'; }
      else if(out[o.rid]!=='failed'){ out[o.rid]=offline?'waiting':'saving'; }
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
  window.addEventListener('storage', function(e){ if(e.key===QUEUE){ changed(); } });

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

  return {id:newId, read:read, write:write, send:send, drop:drop, statuses:statuses,
          pending:function(page){ return queue().filter(function(o){ return o.page===page; }); },
          on:function(fn){ listeners.push(fn); }};
})();
