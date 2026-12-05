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
  document.getElementById('fbform').addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = e.target;
    const data = {
      planId:    f.planId.value,
      title:     f.title.value,
      verdict:   (f.querySelector('input[name=verdict]:checked') || {}).value || null,
      decisions: {},
      decisionNotes: {},
      notes:     f.notes.value,
      priority:  f.priority.value,
      assignee:  f.assignee.value,
      submittedAt: new Date().toISOString(),
      ua: navigator.userAgent
    };
    f.querySelectorAll('input[type=radio]:checked').forEach(r => {
      if (r.name.startsWith('dec__')) data.decisions[r.name.slice(5)] = r.value;
    });
    // per-decision optional notes; only non-empty ones are persisted
    f.querySelectorAll('textarea[name^="decnote__"]').forEach(t => {
      if (t.value.trim()) data.decisionNotes[t.name.slice(9)] = t.value;
    });
    const receipt = document.getElementById('receipt');
    try {
      const resp = await fetch('/submit', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(data)
      });
      const j = await resp.json();
      receipt.className = j.ok ? 'receipt ok' : 'receipt err';
      receipt.textContent = j.ok
        ? '\u2713 Saved — verdict: ' + (data.verdict || 'none') + '. You can revise and resubmit anytime.'
        : 'Error: ' + j.error;
    } catch (err) {
      receipt.className = 'receipt err';
      receipt.textContent = 'Network error: ' + err;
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
  var NOTICE = POP.querySelector('.kp-notice');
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
  function applyFeedbackHighlight(item){
    var c=containerByKey(item.srckey); if(!c){ return; }
    var txt=c.textContent, gs=item.gstart, ge=item.gend, sel=item.selection||'';
    if(gs==null||ge==null||txt.substring(gs,ge)!==sel){
      var idx = sel ? txt.indexOf(sel) : -1;
      if(idx>=0){ gs=idx; ge=idx+sel.length; } else { return; }
    }
    highlightRange(c, gs, ge, item.id, 'anno-fb', 'Feedback', item.text||'');
  }
  function applyRemovedHighlight(item){
    var c=containerByKey(item.srckey); if(!c){ return; }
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
  function hidePop(){ POP.setAttribute('hidden',''); snap=null; hideNotice(); }
  function isMobile(){ return !!(window.matchMedia && window.matchMedia('(max-width:640px)').matches); }
  function showPop(rect){
    POP.removeAttribute('hidden');
    COMMENT.value=''; COMMENT.placeholder='Feedback...'; hideNotice();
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
    if(evTarget && POP.contains(evTarget)){ return; }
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
  function showNotice(msg){ if(!NOTICE){ return; } NOTICE.textContent=msg; NOTICE.removeAttribute('hidden'); }
  function hideNotice(){ if(!NOTICE){ return; } NOTICE.textContent=''; NOTICE.setAttribute('hidden',''); }
  function clearSel(){ var s=window.getSelection(); if(s){ s.removeAllRanges(); } }
  // ---- two actions: blue tick = feedback (default), red cross = remove/cut ----
  if(FB){ FB.addEventListener('click', function(){
    if(!snap){ return; }
    var s=snap, comment=COMMENT.value;
    saveFeedback(s, comment).then(function(res){
      if(res&&res.ok){ showNotice('Feedback saved'); clearSel(); openTray(); showTab('feedback'); setTimeout(hidePop, 800); }
      else { showNotice((res&&res.error)||'Could not save'); }
    }).catch(function(){ showNotice('Could not save'); });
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

  // ---- server calls ----
  function post(url, obj){
    var body=new URLSearchParams();
    for(var k in obj){ if(obj.hasOwnProperty(k)){ body.append(k, obj[k]==null?'':obj[k]); } }
    return fetch(url, {method:'POST', headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:body.toString()});
  }
  function saveFeedback(s, comment){
    var page=document.body.getAttribute('data-page')||'';
    return post('/anno-feedback-add', {page:page, srckey:s.srckey, srclabel:s.srclabel,
      text:s.text, comment:comment||'', gstart:s.gstart, gend:s.gend})
      .then(function(r){ return r.json(); })
      .then(function(res){
        if(res&&res.ok&&res.id){
          var item={id:res.id, kind:'selection', srckey:s.srckey, srclabel:s.srclabel,
            gstart:s.gstart, gend:s.gend, selection:s.text, text:comment||''};
          applyFeedbackHighlight(item);
          state.feedback.push(item); renderFeedbackList();
        }
        return res;
      });
  }
  function recordCut(s, reason){
    var id='r_'+Date.now().toString(36)+'_'+Math.floor(Math.random()*1e6).toString(36);
    var page=document.body.getAttribute('data-page')||'';
    post('/anno-removed-add', {page:page, id:id, srckey:s.srckey, srclabel:s.srclabel, text:s.text, gstart:s.gstart, gend:s.gend, reason:reason||''})
      .then(function(r){ return r.json(); })
      .then(function(item){
        if(!item||!item.id){ return; }
        state.removed.push(item); renderRemoved(); applyRemovedHighlight(item); openTray(); showTab('removed');
      }).catch(function(){});
  }
  function undoCut(id){
    var page=document.body.getAttribute('data-page')||'';
    post('/anno-removed-undo', {page:page, id:id}).then(function(){
      state.removed=state.removed.filter(function(x){ return x.id!==id; });
      unhighlight(id); renderRemoved();
    });
  }

  // ---- edit-in-place helpers (shared by feedback notes and removed reasons) ----
  function updateAnnoNote(id, note){
    document.querySelectorAll('[data-anno-id="'+id+'"]').forEach(function(sp){ sp.setAttribute('data-anno-note', note||''); });
  }
  function buildEditor(current, onSave, onCancel){
    var wrap=el('div','anno-editwrap');
    var ta=el('textarea','anno-edit'); ta.value=current||'';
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
  function editFeedback(id, newText){
    var page=document.body.getAttribute('data-page')||'';
    post('/anno-feedback-edit', {page:page, id:id, text:newText}).then(function(r){ return r.json(); }).then(function(res){
      if(res&&res.ok){
        state.feedback.forEach(function(x){ if(x.id===id){ x.text=newText; delete x._editing; } });
        updateAnnoNote(id, newText); renderFeedbackList();
      }
    }).catch(function(){});
  }
  function editCut(id, newReason){
    var page=document.body.getAttribute('data-page')||'';
    post('/anno-removed-edit', {page:page, id:id, reason:newReason}).then(function(r){ return r.json(); }).then(function(res){
      if(res&&res.ok){
        state.removed.forEach(function(x){ if(x.id===id){ x.reason=newReason; delete x._editing; } });
        updateAnnoNote(id, newReason); renderRemoved();
      }
    }).catch(function(){});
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
      it.appendChild(buildEditor(item.reason||'',
        function(val){ editCut(item.id, val); },
        function(){ delete item._editing; renderRemoved(); }));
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
    updateTotal();
  }

  // ---- feedback panel rendering ----
  function removeFeedback(id){
    var page=document.body.getAttribute('data-page')||'';
    post('/anno-feedback-remove', {page:page, id:id}).then(function(r){ return r.json(); }).then(function(res){
      if(res&&res.ok){
        state.feedback=state.feedback.filter(function(x){ return x.id!==id; });
        unhighlight(id); renderFeedbackList();
      }
    });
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
      it.appendChild(buildEditor(item.text||'',
        function(val){ editFeedback(item.id, val); },
        function(){ delete item._editing; renderFeedbackList(); }));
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
    updateTotal();
  }
  function updateTotal(){
    document.querySelectorAll('.anno-total').forEach(function(e){ e.textContent=state.feedback.length+state.removed.length; });
  }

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
  var __page=document.body.getAttribute('data-page')||'';
  fetch('/anno-feedback?page='+encodeURIComponent(__page)).then(function(r){ return r.json(); })
    .then(function(data){
      state.feedback=(data&&data.items)||[];
      state.feedback.forEach(applyFeedbackHighlight);
      renderFeedbackList();
    }).catch(function(){ renderFeedbackList(); });
  fetch('/anno-removed?page='+encodeURIComponent(__page)).then(function(r){ return r.json(); }).then(function(data){
    state.removed=(data&&data.items)||[];
    renderRemoved();
    state.removed.forEach(applyRemovedHighlight);
  }).catch(function(){ renderRemoved(); });
})();
