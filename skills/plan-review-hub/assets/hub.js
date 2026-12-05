/* Plan review hub page script, loaded on plan, research-doc and audit pages.

   Every save is sent at once. One that fails says why, keeps what was typed and is
   never shown as saved; nothing is kept in the browser's storage. The hub is plain
   http on a LAN, so no secure-context APIs (crypto.randomUUID is one). */

const HUB = document.body.getAttribute('data-hub') || '';  // the hub refuses another hub's page
// a client id: the hub applies a save with the same id once, so sending it twice is harmless
function newId() {
  return Array.prototype.map.call(crypto.getRandomValues(new Uint8Array(12)), b => ('0' + b.toString(16)).slice(-2)).join('');
}
// resolves to [status, reply]; status 0 when the hub could not be reached
function send(url, type, body) {
  const ctl = new AbortController();
  setTimeout(() => ctl.abort(), 20000);
  return fetch(url, {method: 'POST', headers: {'Content-Type': type}, body: body, signal: ctl.signal})
    .then(r => r.json().catch(() => ({})).then(reply => [r.status, reply]), () => [0, {}]);
}
// why a save was not saved, or '' when it was (every hub reply to a save has ok or an id)
function problem(status, reply) {
  if (status === 200 && (reply.ok || reply.id) && reply.ok !== false) return '';
  if (status === 401) return 'sign in again with the hub link';
  if (status === 409 && !reply.rev) return 'this page is from a different hub';
  if (reply.error === 'could not save') return 'the hub could not write it';
  if (!status || status === 408 || status >= 500) return 'the hub is unreachable';
  return reply.error || 'refused by the hub';
}
// leaving the page asks first while any of these says something is not saved
const unsent = [];
window.addEventListener('beforeunload', e => {
  if (unsent.some(f => f())) { e.preventDefault(); e.returnValue = ''; }
});

// Feedback form (plan pages only). Sent once, with every field frozen until the reply.
if (document.getElementById('fbform')) {
  document.querySelectorAll('.opt input').forEach(i => i.addEventListener('change', e => {
    const name = e.target.name;
    if (e.target.type === 'radio') {
      document.querySelectorAll('input[name="' + name + '"]').forEach(x => x.closest('.opt').classList.remove('sel'));
    }
    e.target.closest('.opt').classList.toggle('sel', e.target.checked);
  }));
  const form = document.getElementById('fbform');
  const receipt = document.getElementById('receipt');
  const button = form.querySelector('button[type=submit]');
  const label = button.textContent;
  const say = (cls, ...parts) => {
    receipt.className = 'receipt' + cls; receipt.textContent = '';
    parts.forEach(p => receipt.append(p));
  };
  const values = () => {
    const v = {
      verdict:   (form.querySelector('input[name=verdict]:checked') || {}).value || null,
      decisions: {},
      decisionNotes: {},
      notes:     form.notes.value,
      priority:  form.priority.value,
      assignee:  form.assignee.value
    };
    form.querySelectorAll('input[type=radio]:checked').forEach(r => {
      if (r.name.startsWith('dec__')) v.decisions[r.name.slice(5)] = r.value;
    });
    // per-decision optional notes; only non-empty ones are persisted
    form.querySelectorAll('textarea[name^="decnote__"]').forEach(t => {
      if (t.value.trim()) v.decisionNotes[t.name.slice(9)] = t.value;
    });
    return v;
  };
  let saved = JSON.stringify(values()), busy = false;
  unsent.push(() => busy || JSON.stringify(values()) !== saved);
  const freeze = (on) => { busy = on; Array.prototype.forEach.call(form.elements, f => { f.disabled = on; }); };
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    if (busy) return;
    const v = values();
    const body = Object.assign({planId: form.planId.value, title: form.title.value, rev: form.rev.value, hub: HUB}, v,
                               {submittedAt: new Date().toISOString(), ua: navigator.userAgent});
    freeze(true); say('', 'Saving…');
    send('/submit', 'application/json', JSON.stringify(body)).then(([status, reply]) => {
      freeze(false);
      const why = problem(status, reply);
      if (!why) {
        form.rev.value = reply.rev;  // the review a resubmit from this form replaces
        saved = JSON.stringify(v); button.textContent = label;
        say(' ok', '✓ Saved — verdict: ' + (v.verdict || 'none') + '. You can revise and resubmit anytime.');
      } else if (status === 409 && reply.rev) {
        // the next submit replaces the review saved since, knowingly
        form.rev.value = reply.rev; button.textContent = 'Replace the saved review';
        const link = document.createElement('a');
        link.href = location.pathname; link.target = '_blank'; link.rel = 'noopener';
        link.textContent = 'Open it in a new tab';
        say(' err', 'Not saved: a newer review of this plan was saved since this page loaded. ', link,
            ' to compare. Your text is still here; submit again to replace the saved review with it.');
      } else if (status === 409) {
        say(' err', 'Not saved: this page came from a different hub (perhaps it was restarted with a new state folder). '
                  + 'Copy your notes, then open this plan from the hub\'s current link.');
      } else if (status === 401) {
        say(' err', 'Not saved: you are signed out. Sign in again with the hub link, then submit again. Your text is still here.');
      } else if (why === 'the hub is unreachable') {
        say(' err', 'Not saved: the hub is unreachable. Your text is still here; submit again when it\'s back.');
      } else {
        say(' err', 'Not saved: ' + why + '. Your text is still here; submit again.');
      }
    });
  });
  // the button ships disabled so a native submit can't run before this handler exists
  button.disabled = false;
}

// "This plan was updated" (plan pages only), and a reload that keeps the reader's place.
(function(){
  const field = document.getElementById('plan-version');
  const RELOAD = 'prh-reload';  // sessionStorage: the place to go back to after Reload
  const BLOCKS = '.hero, .main-col > .card > h2, .spec-section > summary, .spec-section > div > *, .fb form > *';
  const bar = document.querySelector('.topbar') || document.body;
  const sections = () => Array.prototype.slice.call(document.querySelectorAll('.spec-section'));
  function reload() {
    let anchor = null;
    const blocks = Array.prototype.slice.call(document.querySelectorAll(BLOCKS));
    for (let y = bar.offsetHeight + 4; y < window.innerHeight && !anchor; y += 12) {
      const hit = document.elementFromPoint(window.innerWidth / 3, y), block = hit && hit.closest(BLOCKS);
      if (block) anchor = {text: block.textContent.slice(0, 200), n: blocks.indexOf(block), top: block.getBoundingClientRect().top};
    }
    try {
      sessionStorage.setItem(RELOAD, JSON.stringify({path: location.pathname, y: window.scrollY, anchor: anchor,
        open: sections().map(d => [d.firstElementChild.textContent, d.open])}));
      history.scrollRestoration = 'manual';
    } catch (e) {}
    location.reload();  // asks first while something is not saved (see unsent)
  }
  function restore() {
    let saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(RELOAD)); sessionStorage.removeItem(RELOAD); } catch (e) {}
    if (!saved || saved.path !== location.pathname) return;
    saved.open.forEach(pair => sections().forEach(d => { if (d.firstElementChild.textContent === pair[0]) d.open = pair[1]; }));
    // by the block that was at the top, as the update may have added text above it
    function place() {
      const a = saved.anchor, blocks = document.querySelectorAll(BLOCKS);
      let best = -1;
      for (let i = 0; a && i < blocks.length; i++) {
        if (blocks[i].textContent.slice(0, 200) === a.text && (best < 0 || Math.abs(i - a.n) < Math.abs(best - a.n))) best = i;
      }
      if (best < 0) window.scrollTo(0, saved.y); else window.scrollBy(0, blocks[best].getBoundingClientRect().top - a.top);
    }
    // again once the sections now on screen have their real height (content-visibility)
    place();
    requestAnimationFrame(() => requestAnimationFrame(place));
    setTimeout(() => { place(); history.scrollRestoration = 'auto'; }, 300);
  }
  window.addEventListener('load', restore);
  if (!field) return;

  const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls || ''; if (text) e.textContent = text; return e; };
  const btn = (text, cls, fn) => { const b = el('button', cls, text); b.type = 'button'; b.addEventListener('click', fn); return b; };
  const toasts = el('div', 'sync-toasts'), card = el('div', 'sync-toast sync-update'), acts = el('span', 'sync-acts');
  card.hidden = true; card.setAttribute('role', 'status');
  acts.append(btn('Reload', 'sync-btn sync-primary', reload), btn('Later', 'sync-btn', () => { card.hidden = true; }));
  card.append(el('span', '', 'This plan was updated by the agent'), acts, el('small', '', 'Reload keeps your scroll position.'));
  toasts.appendChild(card); document.body.appendChild(toasts);
  const plan = field.form.elements.planId.value;
  let version = field.value;
  function check() {
    if (document.hidden) return;
    const ctl = new AbortController();
    setTimeout(() => ctl.abort(), 4000);
    fetch('/version?plan=' + encodeURIComponent(plan), {cache: 'no-store', signal: ctl.signal})
      .then(r => r.ok ? r.json() : null)
      .then(j => { if (j && j.version !== version) { version = j.version; card.hidden = false; } })
      .catch(() => {});
  }
  setInterval(check, 5000);
  document.addEventListener('visibilitychange', check);
})();


// Annotation layer. Selection -> char offsets over a [data-srckey] container ->
// highlight; a floating two-button popup (blue tick = feedback, red cross = remove);
// a Feedback/Removed sidebar with live counts; hover tooltips; Cmd/Ctrl+Enter /
// Cmd+Option+Delete shortcuts. Plain-http safe (no clipboard-only / secure-context APIs).
(function(){
  var POP = document.getElementById('keep-pop');
  if(!POP){ return; }
  var TRAY = document.getElementById('cut-tray');
  var TOGGLE = document.getElementById('cut-toggle');
  var state = { feedback: [], removed: [] };
  var snap = null;
  var FB = POP.querySelector('.kp-feedback');
  var RM = POP.querySelector('.kp-remove');
  var COMMENT = POP.querySelector('.kp-comment');
  var PAGE = document.body.getAttribute('data-page')||'';
  // decision note: research-doc pages are feedback-only (no remove/cut action).
  var FEEDBACK_ONLY = (document.body.getAttribute('data-anno-mode')==='feedback-only');
  if(FEEDBACK_ONLY){
    if(RM){ RM.style.display='none'; }
    document.querySelectorAll('.anno-tab[data-tab="removed"],.anno-pane[data-pane="removed"]').forEach(function(x){ x.style.display='none'; });
  }

  function el(tag, cls){ var e=document.createElement(tag); if(cls){ e.className=cls; } return e; }

  // ---- offsets + highlight by character range over a container's text ----
  function nearestContainer(node){
    var n = (node && node.nodeType===3) ? node.parentNode : node;
    while(n && n!==document.body){
      if(n.nodeType===1 && n.hasAttribute && n.hasAttribute('data-srckey')){ return n; }
      n = n.parentNode;
    }
    return null;
  }
  function offsetOf(container, node, off){
    var r=document.createRange(); r.selectNodeContents(container);
    try{ r.setEnd(node, off); }catch(e){ return 0; }
    return r.toString().length;
  }
  function containerByKey(key){
    if(!key){ return null; }
    var list=document.querySelectorAll('[data-srckey]');
    for(var i=0;i<list.length;i++){ if(list[i].getAttribute('data-srckey')===key){ return list[i]; } }
    return null;
  }
  function highlightRange(container, gstart, gend, id, cls, kind, note){
    if(gstart==null||gend==null||gend<=gstart){ return; }
    var walker=document.createTreeWalker(container, NodeFilter.SHOW_TEXT, null);
    var pos=0, node, segs=[];
    while((node=walker.nextNode())){
      var len=node.nodeValue.length, nStart=pos, nEnd=pos+len; pos=nEnd;
      var s=Math.max(gstart,nStart), e=Math.min(gend,nEnd);
      if(e>s){ segs.push({node:node, from:s-nStart, to:e-nStart}); }
    }
    for(var i=segs.length-1;i>=0;i--){
      var seg=segs[i], range=document.createRange();
      try{
        range.setStart(seg.node, seg.from); range.setEnd(seg.node, seg.to);
        var sp=el('span','anno '+cls);
        sp.setAttribute('data-anno-id', id);
        sp.setAttribute('data-anno-kind', kind);
        sp.setAttribute('data-anno-note', note||'');
        range.surroundContents(sp);
      }catch(e){}
    }
  }
  function marked(id){ return document.querySelector('span.anno[data-anno-id="'+CSS.escape(id)+'"]'); }
  function applyFeedbackHighlight(item){
    var c=containerByKey(item.srckey); if(!c||marked(item.id)){ return; }
    var txt=c.textContent, gs=item.gstart, ge=item.gend, sel=item.selection||'';
    if(gs==null||ge==null||txt.substring(gs,ge)!==sel){
      var idx = sel ? txt.indexOf(sel) : -1;
      if(idx>=0){ gs=idx; ge=idx+sel.length; } else { return; }
    }
    highlightRange(c, gs, ge, item.id, 'anno-fb', 'Feedback', item.text||'');
  }
  function applyRemovedHighlight(item){
    var c=containerByKey(item.srckey); if(!c||marked(item.id)){ return; }
    var txt=c.textContent, gs=item.gstart, ge=item.gend, sel=item.text||'';
    if(gs==null||ge==null||txt.substring(gs,ge)!==sel){
      var idx = sel ? txt.indexOf(sel) : -1;
      if(idx>=0){ gs=idx; ge=idx+sel.length; } else { return; }
    }
    highlightRange(c, gs, ge, item.id, 'anno-cut', 'Removed/Cut', item.reason||'');
  }
  function unhighlight(id){
    document.querySelectorAll('span.anno[data-anno-id="'+id+'"]').forEach(function(sp){
      var p=sp.parentNode; while(sp.firstChild){ p.insertBefore(sp.firstChild, sp); }
      p.removeChild(sp); p.normalize();
    });
  }
  window.__clearAnno = unhighlight;

  // ---- floating popup ----
  function hidePop(){ POP.setAttribute('hidden',''); snap=null; }
  function isMobile(){ return !!(window.matchMedia && window.matchMedia('(max-width:640px)').matches); }
  function showPop(rect){
    POP.removeAttribute('hidden');
    COMMENT.value=''; COMMENT.placeholder='Feedback...';
    if(isMobile()){
      // On phones the popup is a fixed full-width bar pinned near the bottom (see mobile CSS);
      // clear any desktop inline position so it can never land off the top/edge of the screen.
      POP.style.top=''; POP.style.left='';
      return;
    }
    var top=rect.bottom+window.scrollY+8, left=rect.left+window.scrollX;
    var maxL=window.scrollX+document.documentElement.clientWidth-POP.offsetWidth-10;
    if(left>maxL){ left=maxL; } if(left<window.scrollX+8){ left=window.scrollX+8; }
    POP.style.top=top+'px'; POP.style.left=left+'px';
  }
  // Shared selection -> popup logic. Desktop fires on mouseup; touch selects via long-press +
  // drag handles (may not emit mouseup), so we also react to touchend and a debounced
  // selectionchange so the popup reliably appears on phones.
  function evaluateSelection(evTarget){
    // clicks in the popup, or on the update toast, leave an open popup alone
    if(evTarget && (POP.contains(evTarget) || (evTarget.closest && evTarget.closest('.sync-toasts')))){ return; }
    var ae=document.activeElement;
    if(ae && ae.closest && (ae.closest('#keep-pop') || ae.closest('#cut-tray'))){ return; }
    var sel=window.getSelection();
    if(!sel||sel.isCollapsed||!sel.rangeCount){ hidePop(); return; }
    var range=sel.getRangeAt(0), c=nearestContainer(range.commonAncestorContainer);
    if(!c){ hidePop(); return; }
    var a=offsetOf(c, range.startContainer, range.startOffset);
    var b=offsetOf(c, range.endContainer, range.endOffset);
    if(b<a){ var t=a; a=b; b=t; }
    var text=c.textContent.substring(a,b);
    if(!text.trim()){ hidePop(); return; }
    snap={srckey:c.getAttribute('data-srckey'),
          srclabel:c.getAttribute('data-srclabel')||c.getAttribute('data-srckey'),
          gstart:a, gend:b, text:text};
    var r; try{ r=range.getBoundingClientRect(); }catch(err){ r={bottom:0,left:0}; }
    showPop(r);
  }
  document.addEventListener('mouseup', function(e){ evaluateSelection(e.target); });
  document.addEventListener('touchend', function(e){ setTimeout(function(){ evaluateSelection(e.target); }, 60); });
  var _selTimer=null;
  document.addEventListener('selectionchange', function(){
    clearTimeout(_selTimer);
    _selTimer=setTimeout(function(){
      var sel=window.getSelection();
      if(!sel||sel.isCollapsed||!sel.rangeCount){ return; }
      if(nearestContainer(sel.getRangeAt(0).commonAncestorContainer)){ evaluateSelection(null); }
    }, 350);
  });
  document.addEventListener('keydown', function(e){
    if(e.key==='Escape'){ if(POP && !POP.hasAttribute('hidden')){ hidePop(); } return; }
    // Fire the popup shortcuts whenever the popup is open with a live selection (snap),
    // even if focus is still on the selection in the page rather than inside the popup.
    // (Previously this required focus inside the popup, so Cmd/Ctrl+Delete/Backspace only
    // worked after clicking the comment box - which feedback does and remove usually doesn't.)
    if(!POP || POP.hasAttribute('hidden') || !snap){ return; }
    // ...but don't steal the combo from other text fields (page feedback form, in-place editor).
    var _t = e.target;
    if(_t && _t !== COMMENT && (_t.tagName === 'TEXTAREA' || _t.tagName === 'INPUT' || _t.isContentEditable)){ return; }
    var mod = e.metaKey||e.ctrlKey;
    // Cmd/Ctrl+Enter = feedback (blue tick). Cmd+Option+Delete/Backspace (meta+alt) = remove
    // (red cross). Plain Cmd/Ctrl+Delete/Backspace is deliberately NOT captured, so it stays
    // free to clear a line in the comment textarea.
    if(mod && (e.key==='Enter'||e.keyCode===13)){ e.preventDefault(); if(FB){ FB.click(); } return; }
    if(mod && e.altKey && (e.key==='Delete'||e.key==='Backspace'||e.keyCode===46||e.keyCode===8)){ e.preventDefault(); if(FEEDBACK_ONLY){ return; } if(RM){ RM.click(); } return; }
  });
  function clearSel(){ var s=window.getSelection(); if(s){ s.removeAllRanges(); } }
  // ---- two actions: blue tick = feedback (default), red cross = remove/cut ----
  if(FB){ FB.addEventListener('click', function(){
    if(!snap){ return; }
    var s=snap, comment=COMMENT.value;
    hidePop(); saveFeedback(s, comment); clearSel(); openTray(); showTab('feedback');
  }); }
  if(RM){
    RM.addEventListener('mouseenter', function(){ COMMENT.placeholder='Reason (optional)'; });
    RM.addEventListener('mouseleave', function(){ COMMENT.placeholder='Feedback...'; });
    RM.addEventListener('click', function(){
      if(!snap){ return; }
      var s=snap, reason=COMMENT.value;
      hidePop(); recordCut(s, reason); clearSel();
    });
  }

  // ---- saves: an add is shown at once and marked until the hub has it ----
  function post(url, body){
    var form=new URLSearchParams(), all=Object.assign({page:PAGE, hub:HUB, cid:newId()}, body);
    Object.keys(all).forEach(function(k){ form.append(k, all[k]==null?'':all[k]); });
    return send(url, 'application/x-www-form-urlencoded', form.toString());
  }
  function rerender(){ renderFeedbackList(); renderRemoved(); }
  // an add's client id is its record id without the prefix, so Retry is harmless
  function sendAdd(item){
    var cut=item.id.indexOf('r_')===0;
    item._sync='saving'; delete item._why; rerender();
    post(cut?'/anno-removed-add':'/anno-feedback-add', cut
      ? {cid:item.id.slice(2), id:item.id, srckey:item.srckey, srclabel:item.srclabel, text:item.text,
         gstart:item.gstart, gend:item.gend, reason:item.reason}
      : {cid:item.id.slice(3), srckey:item.srckey, srclabel:item.srclabel, text:item.selection,
         comment:item.text, gstart:item.gstart, gend:item.gend}
    ).then(function(res){
      var why=problem(res[0], res[1]);
      // saved by an earlier try, then deleted in another tab: gone here too
      if(!why && res[1].deleted){ forget(item.id); return; }
      if(why){ item._sync='failed'; item._why='Not saved: '+why; } else { delete item._sync; }
      rerender();
    });
  }
  // an edit, removal or undo changes the page only once the hub has it
  function change(item, url, body, done){
    delete item._why;
    post(url, Object.assign({id:item.id}, body)).then(function(res){
      var why=problem(res[0], res[1]);
      if(why){ item._why='Not saved: '+why; } else { done(); }
      rerender();
    });
  }
  function saveFeedback(s, comment){
    var item={id:'fb_'+newId(), kind:'selection', srckey:s.srckey, srclabel:s.srclabel,
      gstart:s.gstart, gend:s.gend, selection:s.text, text:comment||''};
    state.feedback.push(item); applyFeedbackHighlight(item);
    sendAdd(item);
  }
  function recordCut(s, reason){
    var item={id:'r_'+newId(), srckey:s.srckey, srclabel:s.srclabel, text:s.text,
      gstart:s.gstart, gend:s.gend, reason:reason||''};
    state.removed.push(item); applyRemovedHighlight(item); openTray(); showTab('removed');
    sendAdd(item);
  }
  function forget(id){
    state.feedback=state.feedback.filter(function(x){ return x.id!==id; });
    state.removed=state.removed.filter(function(x){ return x.id!==id; });
    unhighlight(id); rerender();
  }
  function undoCut(item){ change(item, '/anno-removed-undo', {}, function(){ forget(item.id); }); }

  // ---- edit-in-place helpers (shared by feedback notes and removed reasons) ----
  function updateAnnoNote(id, note){
    document.querySelectorAll('[data-anno-id="'+id+'"]').forEach(function(sp){ sp.setAttribute('data-anno-note', note||''); });
  }
  function buildEditor(item, current, onSave, onCancel){
    var wrap=el('div','anno-editwrap');
    var ta=el('textarea','anno-edit'); ta.value=item._draft!=null?item._draft:(current||'');
    ta.addEventListener('input', function(){ item._draft=ta.value; });
    var row=el('div','anno-edit-row');
    var save=el('button','anno-edit-save'); save.type='button'; save.textContent='Save';
    var cancel=el('button','anno-edit-cancel'); cancel.type='button'; cancel.textContent='Cancel';
    save.addEventListener('click', function(){ onSave(ta.value); });
    cancel.addEventListener('click', function(){ onCancel(); });
    ta.addEventListener('keydown', function(e){
      if((e.metaKey||e.ctrlKey) && (e.key==='Enter'||e.keyCode===13)){ e.preventDefault(); onSave(ta.value); }
      else if(e.key==='Escape'){ e.preventDefault(); onCancel(); }
    });
    row.appendChild(save); row.appendChild(cancel);
    wrap.appendChild(ta); wrap.appendChild(row);
    setTimeout(function(){ ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }, 0);
    return wrap;
  }
  function stopEditing(item){ delete item._editing; delete item._draft; delete item._why; }
  // a failed edit keeps its editor open with the text in it
  function editFeedback(item, newText){
    change(item, '/anno-feedback-edit', {text:newText}, function(){
      item.text=newText; stopEditing(item); updateAnnoNote(item.id, newText);
    });
  }
  function editCut(item, newReason){
    change(item, '/anno-removed-edit', {reason:newReason}, function(){
      item.reason=newReason; stopEditing(item); updateAnnoNote(item.id, newReason);
    });
  }
  // Edit and remove for a saved record; Retry and Discard for an add that was not saved
  function actions(item, cls, edit, remove){
    var acts=el('span', cls);
    if(item._sync==='failed'){
      [['Retry', function(){ sendAdd(item); }], ['Discard', function(){ forget(item.id); }]].forEach(function(a){
        var b=el('button','sync-btn'); b.type='button'; b.textContent=a[0]; b.addEventListener('click', a[1]); acts.appendChild(b);
      });
    } else if(!item._sync){ acts.appendChild(edit); acts.appendChild(remove); }
    return acts;
  }
  function why(it, item){
    if(item._sync){ it.setAttribute('data-sync', item._sync); }
    if(item._why){ var w=el('div','anno-why'); w.textContent=item._why; it.appendChild(w); }
  }

  // ---- removed / cut panel rendering ----
  function buildCutItem(item){
    var it=el('div','cut-item'); it.setAttribute('data-id', item.id);
    var top=el('div','ci-top');
    var src=el('span','ci-src'); src.textContent=item.srclabel||item.srckey||'source';
    top.appendChild(src);
    var ed=el('button','ci-edit'); ed.type='button'; ed.textContent='Edit'; ed.title='Edit the reason';
    ed.addEventListener('click', function(){ item._editing=true; renderRemoved(); });
    var undo=el('button','ci-undo'); undo.type='button'; undo.textContent='Undo';
    undo.addEventListener('click', function(){ undoCut(item); });
    top.appendChild(actions(item, 'ci-actions', ed, undo));
    var tx=el('div','ci-text'); tx.textContent=item.text;
    it.appendChild(top); it.appendChild(tx);
    if(item._editing){
      it.appendChild(buildEditor(item, item.reason,
        function(val){ editCut(item, val); },
        function(){ stopEditing(item); renderRemoved(); }));
    } else if(item.reason){
      var rs=el('div','ci-reason'); rs.textContent='Reason: '+item.reason; it.appendChild(rs);
    }
    why(it, item);
    return it;
  }
  function renderRemoved(){
    document.querySelectorAll('.cut-list').forEach(function(listEl){
      listEl.innerHTML='';
      state.removed.forEach(function(item){ listEl.appendChild(buildCutItem(item)); });
    });
    document.querySelectorAll('.cut-empty').forEach(function(e){ e.style.display = state.removed.length ? 'none' : 'block'; });
    document.querySelectorAll('.cut-count').forEach(function(e){ e.textContent=state.removed.length; });
    updateTotal(); paint();
  }

  // ---- feedback panel rendering ----
  function removeFeedback(item){ change(item, '/anno-feedback-remove', {}, function(){ forget(item.id); }); }
  function buildFeedbackItem(item){
    var it=el('div','fb-item'); it.setAttribute('data-id', item.id);
    var top=el('div','fi-top');
    var src=el('span','fi-src'); src.textContent=item.srclabel||item.srckey||'general';
    top.appendChild(src);
    var ed=el('button','fi-edit'); ed.type='button'; ed.textContent='Edit'; ed.title='Edit this note';
    ed.addEventListener('click', function(){ item._editing=true; renderFeedbackList(); });
    var rm=el('button','fi-remove'); rm.type='button'; rm.textContent='\u00d7'; rm.title='Remove this feedback';
    rm.addEventListener('click', function(){ removeFeedback(item); });
    top.appendChild(actions(item, 'fi-actions', ed, rm));
    it.appendChild(top);
    if(item.selection){ var sl=el('div','fi-sel'); sl.textContent=item.selection; it.appendChild(sl); }
    if(item._editing){
      it.appendChild(buildEditor(item, item.text,
        function(val){ editFeedback(item, val); },
        function(){ stopEditing(item); renderFeedbackList(); }));
    } else {
      var nt=el('div','fi-note'); nt.textContent=item.text||'(no note)'; it.appendChild(nt);
    }
    why(it, item);
    return it;
  }
  function renderFeedbackList(){
    document.querySelectorAll('.fb-list').forEach(function(listEl){
      listEl.innerHTML='';
      state.feedback.forEach(function(item){ listEl.appendChild(buildFeedbackItem(item)); });
    });
    document.querySelectorAll('.fb-empty').forEach(function(e){ e.style.display = state.feedback.length ? 'none' : 'block'; });
    document.querySelectorAll('.fb-count').forEach(function(e){ e.textContent=state.feedback.length; });
    updateTotal(); paint();
  }
  function updateTotal(){
    document.querySelectorAll('.anno-total').forEach(function(e){ e.textContent=state.feedback.length+state.removed.length; });
  }
  // mark the highlights of adds the hub does not have
  function paint(){
    state.feedback.concat(state.removed).forEach(function(x){
      document.querySelectorAll('span.anno[data-anno-id="'+CSS.escape(x.id)+'"]').forEach(function(e){
        if(x._sync){ e.setAttribute('data-sync', x._sync); } else { e.removeAttribute('data-sync'); }
      });
    });
  }
  // a note being written, or one the hub does not have, makes leaving the page ask first
  unsent.push(function(){
    return !!(snap && !POP.hasAttribute('hidden') && COMMENT.value) ||
      state.feedback.concat(state.removed).some(function(x){ return x._sync || x._draft!=null; });
  });

  // ---- tray toggle + tabs ----
  function openTray(){ if(TRAY){ TRAY.removeAttribute('hidden'); } }
  function closeTray(){ if(TRAY){ TRAY.setAttribute('hidden',''); } }
  if(TOGGLE){ TOGGLE.addEventListener('click', function(){ if(TRAY.hasAttribute('hidden')){ openTray(); } else { closeTray(); } }); }
  var trayClose=document.querySelector('.keep-tray-close'); if(trayClose){ trayClose.addEventListener('click', closeTray); }
  function showTab(name){
    document.querySelectorAll('.anno-tab').forEach(function(t){ t.classList.toggle('on', t.getAttribute('data-tab')===name); });
    document.querySelectorAll('.anno-pane').forEach(function(p){
      if(p.getAttribute('data-pane')===name){ p.removeAttribute('hidden'); } else { p.setAttribute('hidden',''); }
    });
  }
  document.querySelectorAll('.anno-tab').forEach(function(t){
    t.addEventListener('click', function(){ showTab(t.getAttribute('data-tab')); });
  });

  // ---- annotation hover tooltip (feedback + removed; shows kind + note) ----
  var TIP=document.getElementById('anno-tip'), tipSig='';
  function annosAt(node){
    var out=[], seen={}, n=(node&&node.nodeType===3)?node.parentNode:node;
    while(n && n!==document.body){
      if(n.nodeType===1 && n.classList && n.classList.contains('anno')){
        var id=n.getAttribute('data-anno-id');
        if(!seen[id]){ seen[id]=1; out.push({kind:n.getAttribute('data-anno-kind')||'Note', note:n.getAttribute('data-anno-note')||''}); }
      }
      n=n.parentNode;
    }
    return out;
  }
  function buildTip(annos){
    if(!TIP){ return; }
    TIP.innerHTML='';
    annos.forEach(function(a){
      var row=el('div','anno-tip-row');
      var k=el('span','anno-tip-kind k-'+(a.kind||'').toLowerCase().replace(/[^a-z]+/g,'-')); k.textContent=a.kind;
      var t=el('span','anno-tip-note'); t.textContent=a.note?a.note:'(no note)';
      row.appendChild(k); row.appendChild(t); TIP.appendChild(row);
    });
    TIP.removeAttribute('hidden');
  }
  function positionTip(x,y){
    if(!TIP){ return; }
    var left=x+window.scrollX+12, top=y+window.scrollY+16;
    var maxL=window.scrollX+document.documentElement.clientWidth-TIP.offsetWidth-10;
    if(left>maxL){ left=maxL; } if(left<window.scrollX+8){ left=window.scrollX+8; }
    TIP.style.left=left+'px'; TIP.style.top=top+'px';
  }
  if(TIP){
    document.addEventListener('mousemove', function(e){
      var a=annosAt(e.target);
      if(!a.length){ if(tipSig){ TIP.setAttribute('hidden',''); tipSig=''; } return; }
      var sig=a.map(function(x){ return x.kind+':'+x.note; }).join('|');
      if(sig!==tipSig){ buildTip(a); tipSig=sig; }
      positionTip(e.clientX, e.clientY);
    });
    // Touch equivalent (no hover on phones): tap a highlight to reveal its note; tap
    // elsewhere to dismiss. Notes are also always visible in the Feedback/Removed panel.
    document.addEventListener('click', function(e){
      var a=annosAt(e.target);
      if(a.length){
        buildTip(a); tipSig=a.map(function(x){ return x.kind+':'+x.note; }).join('|');
        var rc=(e.target.getBoundingClientRect ? e.target.getBoundingClientRect() : {left:(e.clientX||0),bottom:(e.clientY||0)});
        positionTip(rc.left||e.clientX||0, rc.bottom||e.clientY||0);
      } else if(tipSig){ TIP.setAttribute('hidden',''); tipSig=''; }
    });
  }

  // ---- init: load feedback annotations + removed, render, re-highlight ----
  function load(url){
    return fetch(url+'?page='+encodeURIComponent(PAGE)).then(function(r){ return r.json(); })
      .then(function(data){ return (data&&data.items)||[]; }).catch(function(){ return []; });
  }
  // the hub's list, then any made on this page while it was loading
  function merge(theirs, ours){
    return theirs.concat(ours.filter(function(x){ return !theirs.some(function(y){ return y.id===x.id; }); }));
  }
  Promise.all([load('/anno-feedback'), load('/anno-removed')]).then(function(lists){
    state.feedback=merge(lists[0], state.feedback);
    state.removed=merge(lists[1], state.removed);
    state.feedback.forEach(applyFeedbackHighlight);
    state.removed.forEach(applyRemovedHighlight);
    renderFeedbackList(); renderRemoved();
  });
})();
