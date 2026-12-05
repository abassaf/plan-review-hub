/* Plan review hub page script, loaded on plan, research-doc and audit pages. */

// Feedback form (plan pages only).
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
  const planId = form.planId.value;
  const draftKey = 'draft:' + planId;  // HubSync keeps it under this hub's id
  const submitId = 'submit:' + planId;
  // the reviews this tab sends, and those still waiting when it loaded, whose values
  // the restored draft shows: their replies are this form's to report and build on
  const mine = HubSync.pending(planId).filter(o => o.rid === submitId && !o.error).map(o => o.from).concat(HubSync.tab);
  let undo = null;  // "Discard draft", kept through status messages until a save lands
  const say = (cls, text) => {
    receipt.className = 'receipt' + cls; receipt.textContent = text;
    if (cls === ' ok') undo = null; else if (undo) receipt.appendChild(undo);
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
  const fill = (v) => {
    form.querySelectorAll('input[type=radio]').forEach(r => {
      if (r.value === (r.name === 'verdict' ? v.verdict : v.decisions[r.name.slice(5)])) r.checked = true;
    });
    form.querySelectorAll('textarea[name^="decnote__"]').forEach(t => { t.value = v.decisionNotes[t.name.slice(9)] || ''; });
    ['notes', 'priority', 'assignee'].forEach(n => { form[n].value = v[n]; });
    form.querySelectorAll('.opt input').forEach(i => i.closest('.opt').classList.toggle('sel', i.checked));
  };
  // drafts: kept in this browser as the reviewer types, until the hub has them
  // or, once another tab's save has cleared that, the review the hub refused
  const refusedReview = HubSync.pending(planId).filter(o => o.rid === submitId && o.error)[0];
  const draft = HubSync.read(draftKey) || (refusedReview && refusedReview.draftValue);
  let supersedes = refusedReview ? refusedReview.key : true;  // what the next submit replaces
  if (draft && JSON.stringify(draft) !== JSON.stringify(values())) {
    fill(draft);
    say('', 'Unsent draft restored. ');
    undo = document.createElement('button');
    undo.type = 'button'; undo.className = 'sync-btn'; undo.textContent = 'Discard draft';
    undo.addEventListener('click', () => {
      // only this draft: a review queued by another tab, or a refused one with other
      // values, stays
      const same = v => JSON.stringify(v) === JSON.stringify(draft);
      if (same(HubSync.read(draftKey))) HubSync.write(draftKey, null);
      HubSync.pending(planId).forEach(o => {
        if (o.rid === submitId && same(o.draftValue) && (o.error || o.from === HubSync.tab)) HubSync.write(o.key, null);
      });
      form.reset(); location.reload();
    });
    receipt.appendChild(undo);
  } else {
    HubSync.write(draftKey, null);
  }
  ['input', 'change'].forEach(type => form.addEventListener(type, () => HubSync.write(draftKey, values())));
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const v = values();
    HubSync.write(draftKey, v);
    HubSync.send({
      rid: submitId, from: HubSync.tab, replace: supersedes, page: planId, url: '/submit', json: true, draft: draftKey, draftValue: v,
      body: Object.assign({planId: planId, title: form.title.value, rev: form.rev.value}, v,
                          {submittedAt: new Date().toISOString(), ua: navigator.userAgent})
    });
  });
  HubSync.on((event, op, reply) => {
    if (event === 'change') {
      const s = HubSync.statuses()[submitId];
      if (s === 'saving') say('', 'Saving…');
      if (s === 'waiting') say('', 'Kept in this browser. It sends by itself when the hub is back.');
    } else if (op.rid === submitId && mine.includes(op.from)) {
      if (event === 'saved') {
        form.rev.value = reply.rev;  // the review a resubmit from this form replaces
        say(' ok', '✓ Saved — verdict: ' + (op.draftValue.verdict || 'none') + '. You can revise and resubmit anytime.');
      }
      if (event === 'failed') supersedes = op.key;
      if (event === 'failed') say(' err', 'Error: ' + ((reply && reply.error) || 'refused by the hub'));
    }
  });
  // the button ships disabled so a native submit can't run before this handler exists
  document.querySelector('#fbform button[type=submit]').disabled = false;
}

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
  function rangeAt(container, gstart, gend){
    var walker=document.createTreeWalker(container, NodeFilter.SHOW_TEXT, null);
    var pos=0, node, range=document.createRange(), started=false;
    while((node=walker.nextNode())){
      var end=pos+node.nodeValue.length;
      if(!started && gstart<end){ range.setStart(node, gstart-pos); started=true; }
      if(started && gend<=end){ range.setEnd(node, gend-pos); return range; }
      pos=end;
    }
    return null;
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
    // clicks in the popup, or on the sync banner and toasts, leave an open popup alone
    if(evTarget && (POP.contains(evTarget) || (evTarget.closest && evTarget.closest('.sync-toasts,.sync-banner')))){ return; }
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

  // ---- saves: shown at once, then sent through the outbox (sync.js) ----
  function queueSave(url, rid, body){
    HubSync.send({url:url, rid:rid, page:PAGE, body:Object.assign({page:PAGE}, body)});
  }
  // an add's client id is its record id without the prefix, so sending it again is harmless
  function sendFeedback(item){
    HubSync.send({cid:item.id.slice(3), url:'/anno-feedback-add', rid:item.id, page:PAGE,
      body:{page:PAGE, srckey:item.srckey, srclabel:item.srclabel, text:item.selection,
            comment:item.text, gstart:item.gstart, gend:item.gend}});
  }
  function sendCut(item){
    HubSync.send({cid:item.id.slice(2), url:'/anno-removed-add', rid:item.id, page:PAGE,
      body:{page:PAGE, id:item.id, srckey:item.srckey, srclabel:item.srclabel, text:item.text,
            gstart:item.gstart, gend:item.gend, reason:item.reason}});
  }
  // a record the hub refused only exists here: change or delete the queued add itself
  function refused(id){ return HubSync.statuses()[id]==='failed'; }
  function saveFeedback(s, comment){
    var item={id:'fb_'+HubSync.id(), kind:'selection', srckey:s.srckey, srclabel:s.srclabel,
      gstart:s.gstart, gend:s.gend, selection:s.text, text:comment||''};
    state.feedback.push(item); applyFeedbackHighlight(item); renderFeedbackList();
    sendFeedback(item);
  }
  function recordCut(s, reason){
    var item={id:'r_'+HubSync.id(), srckey:s.srckey, srclabel:s.srclabel, text:s.text,
      gstart:s.gstart, gend:s.gend, reason:reason||''};
    state.removed.push(item); applyRemovedHighlight(item); renderRemoved(); openTray(); showTab('removed');
    sendCut(item);
  }
  function forgetCut(id){
    state.removed=state.removed.filter(function(x){ return x.id!==id; });
    unhighlight(id); renderRemoved();
  }
  function undoCut(id){
    var unsaved=refused(id);
    forgetCut(id);
    if(unsaved){ HubSync.drop(id); } else { queueSave('/anno-removed-undo', id, {id:id}); }
  }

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
  function stopEditing(item){ delete item._editing; delete item._draft; }
  function editFeedback(item, newText){
    var unsaved=refused(item.id);
    item.text=newText; stopEditing(item); updateAnnoNote(item.id, newText); renderFeedbackList();
    if(unsaved){ HubSync.drop(item.id); sendFeedback(item); }
    else { queueSave('/anno-feedback-edit', item.id, {id:item.id, text:newText}); }
  }
  function editCut(item, newReason){
    var unsaved=refused(item.id);
    item.reason=newReason; stopEditing(item); updateAnnoNote(item.id, newReason); renderRemoved();
    if(unsaved){ HubSync.drop(item.id); sendCut(item); }
    else { queueSave('/anno-removed-edit', item.id, {id:item.id, reason:newReason}); }
  }

  // ---- removed / cut panel rendering ----
  function buildCutItem(item){
    var it=el('div','cut-item'); it.setAttribute('data-id', item.id);
    var top=el('div','ci-top');
    var src=el('span','ci-src'); src.textContent=item.srclabel||item.srckey||'source';
    top.appendChild(src);
    var acts=el('span','ci-actions');
    var ed=el('button','ci-edit'); ed.type='button'; ed.textContent='Edit'; ed.title='Edit the reason';
    ed.addEventListener('click', function(){ item._editing=true; renderRemoved(); });
    var undo=el('button','ci-undo'); undo.type='button'; undo.textContent='Undo';
    undo.addEventListener('click', function(){ undoCut(item.id); });
    acts.appendChild(ed); acts.appendChild(undo); top.appendChild(acts);
    var tx=el('div','ci-text'); tx.textContent=item.text;
    it.appendChild(top); it.appendChild(tx);
    if(item._editing){
      it.appendChild(buildEditor(item, item.reason,
        function(val){ editCut(item, val); },
        function(){ stopEditing(item); renderRemoved(); }));
    } else if(item.reason){
      var rs=el('div','ci-reason'); rs.textContent='Reason: '+item.reason; it.appendChild(rs);
    }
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
  function forgetFeedback(id){
    state.feedback=state.feedback.filter(function(x){ return x.id!==id; });
    unhighlight(id); renderFeedbackList();
  }
  function removeFeedback(id){
    var unsaved=refused(id);
    forgetFeedback(id);
    if(unsaved){ HubSync.drop(id); } else { queueSave('/anno-feedback-remove', id, {id:id}); }
  }
  function buildFeedbackItem(item){
    var it=el('div','fb-item'); it.setAttribute('data-id', item.id);
    var top=el('div','fi-top');
    var src=el('span','fi-src'); src.textContent=item.srclabel||item.srckey||'general';
    top.appendChild(src);
    var acts=el('span','fi-actions');
    var ed=el('button','fi-edit'); ed.type='button'; ed.textContent='Edit'; ed.title='Edit this note';
    ed.addEventListener('click', function(){ item._editing=true; renderFeedbackList(); });
    var rm=el('button','fi-remove'); rm.type='button'; rm.textContent='\u00d7'; rm.title='Remove this feedback';
    rm.addEventListener('click', function(){ removeFeedback(item.id); });
    acts.appendChild(ed); acts.appendChild(rm); top.appendChild(acts);
    it.appendChild(top);
    if(item.selection){ var sl=el('div','fi-sel'); sl.textContent=item.selection; it.appendChild(sl); }
    if(item._editing){
      it.appendChild(buildEditor(item, item.text,
        function(val){ editFeedback(item, val); },
        function(){ stopEditing(item); renderFeedbackList(); }));
    } else {
      var nt=el('div','fi-note'); nt.textContent=item.text||'(no note)'; it.appendChild(nt);
    }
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
  // mark highlights and tray items that the hub does not have yet
  function paint(){
    var s=HubSync.statuses();
    document.querySelectorAll('span.anno,.fb-item,.cut-item').forEach(function(e){
      var v=s[e.getAttribute('data-anno-id')||e.getAttribute('data-id')];
      if(v){ e.setAttribute('data-sync', v); } else { e.removeAttribute('data-sync'); }
    });
  }
  HubSync.on(function(event, op){
    if(event==='change'){ paint(); }
    else if(event==='discarded' && op.url==='/anno-feedback-add'){ forgetFeedback(op.rid); }
    else if(event==='discarded' && op.url==='/anno-removed-add'){ forgetCut(op.rid); }
    // a refused edit or removal was shown here as done: show the hub's own copy again
    else if(event==='discarded' && op.page===PAGE && op.url.indexOf('/anno-')===0){ HubSync.reload(); }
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

  // ---- what was typed but not sent survives a reload ----
  var UNSENT='prh-unsent:'+HubSync.hub+':'+location.pathname;
  window.addEventListener('pagehide', function(){
    var u={editing:[]};
    if(snap && !POP.hasAttribute('hidden') && COMMENT.value){
      var c=containerByKey(snap.srckey);
      // the words before the quote tell it apart from the same words elsewhere
      u.pop={snap:snap, comment:COMMENT.value,
             before:c?c.textContent.substring(Math.max(0,snap.gstart-32), snap.gstart):''};
    }
    state.feedback.concat(state.removed).forEach(function(x){ if(x._editing && x._draft!=null){ u.editing.push({id:x.id, draft:x._draft}); } });
    try{
      if(u.pop||u.editing.length){ sessionStorage.setItem(UNSENT, JSON.stringify(u)); } else { sessionStorage.removeItem(UNSENT); }
    }catch(e){}
  });
  function restoreUnsent(){
    var u=null;
    try{ u=JSON.parse(sessionStorage.getItem(UNSENT)); sessionStorage.removeItem(UNSENT); }catch(e){}
    if(!u){ return; }
    u.editing.forEach(function(saved){
      state.feedback.concat(state.removed).forEach(function(x){ if(x.id===saved.id){ x._editing=true; x._draft=saved.draft; openTray(); } });
    });
    renderFeedbackList(); renderRemoved();
    // after a "plan updated" reload has put the page back where it was
    if(u.pop){ setTimeout(function(){ reopenPop(u.pop); }, 400); }
  }
  function reopenPop(saved){
    if(snap){ return; }  // the reviewer has already selected something else
    var s=saved.snap, c=containerByKey(s.srckey), text=c?c.textContent:'';
    if(text.substring(s.gstart,s.gend)!==s.text){  // the plan moved under it
      var at=text.indexOf(saved.before+s.text);
      at=at<0?text.indexOf(s.text):at+saved.before.length;
      s.gstart=at<0?null:at; s.gend=at<0?null:at+s.text.length;
    }
    var range=s.gstart==null?null:rangeAt(c, s.gstart, s.gend);
    snap=s;
    showPop(range?range.getBoundingClientRect():{bottom:120, left:40});  // quote gone: keep the note
    COMMENT.value=saved.comment; COMMENT.focus({preventScroll:true});
  }

  // ---- init: load feedback annotations + removed, add what is still queued, re-highlight ----
  function find(list, id){ return list.filter(function(x){ return x.id===id; })[0]; }
  function without(list, id){ return list.filter(function(x){ return x.id!==id; }); }
  function replay(op){
    var b=op.body, id=op.rid, item;
    if(op.url==='/anno-feedback-add' && !find(state.feedback, id)){
      state.feedback.push({id:id, kind:'selection', srckey:b.srckey, srclabel:b.srclabel,
        gstart:b.gstart, gend:b.gend, selection:b.text, text:b.comment});
    } else if(op.url==='/anno-removed-add' && !find(state.removed, id)){
      state.removed.push({id:id, srckey:b.srckey, srclabel:b.srclabel, text:b.text,
        gstart:b.gstart, gend:b.gend, reason:b.reason});
    } else if(op.url==='/anno-feedback-edit' && (item=find(state.feedback, id))){ item.text=b.text; }
    else if(op.url==='/anno-removed-edit' && (item=find(state.removed, id))){ item.reason=b.reason; }
    else if(op.url==='/anno-feedback-remove'){ state.feedback=without(state.feedback, id); }
    else if(op.url==='/anno-removed-undo'){ state.removed=without(state.removed, id); }
  }
  function load(url){
    return fetch(url+'?page='+encodeURIComponent(PAGE)).then(function(r){ return r.json(); })
      .then(function(data){ return (data&&data.items)||[]; }).catch(function(){ return []; });
  }
  // the hub's list, then any made on this page while it was loading
  function merge(theirs, ours){ return theirs.concat(ours.filter(function(x){ return !find(theirs, x.id); })); }
  // read before asking the hub: a queued save may be confirmed while the lists load
  var queued=HubSync.pending(PAGE);
  Promise.all([load('/anno-feedback'), load('/anno-removed')]).then(function(lists){
    state.feedback=merge(lists[0], state.feedback);
    state.removed=merge(lists[1], state.removed);
    var seen={};
    queued.concat(HubSync.pending(PAGE)).forEach(function(op){ if(!seen[op.cid]){ seen[op.cid]=1; replay(op); } });
    state.feedback.forEach(applyFeedbackHighlight);
    state.removed.forEach(applyRemovedHighlight);
    renderFeedbackList(); renderRemoved(); restoreUnsent();
  });
})();
