/* Plan review hub page script, loaded on every page.

   Every save is sent at once. One that fails says why, keeps what was typed and is
   never shown as saved; no save waits in the browser's storage. The hub is plain
   http on a LAN, so no secure-context APIs (crypto.randomUUID is one). */

const all = q => document.querySelectorAll(q), byId = id => document.getElementById(id);
const HUB = document.body.dataset.hub;  // the hub refuses another hub's page
// a client id: the hub applies a save with the same id once, so sending it twice is harmless
function newId() {
  return [...crypto.getRandomValues(new Uint8Array(12))].map(b => ('0' + b.toString(16)).slice(-2)).join('');
}
const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls || ''; if (text) e.textContent = text; return e; };
const btn = (text, cls, fn) => { const b = el('button', cls, text); b.type = 'button'; b.addEventListener('click', fn); return b; };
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
addEventListener('beforeunload', e => {
  if (unsent.some(f => f())) { e.preventDefault(); e.returnValue = ''; }
});

// Theme: Light and Dark are kept in this browser, and System forgets the choice.
// A snippet in the page head applies a kept choice before the first paint.
const ROOT = document.documentElement;
all('input[name=theme]').forEach(r => {
  r.checked = r.value === (ROOT.dataset.theme || '');
  r.addEventListener('change', () => {
    try {
      if (r.value) { ROOT.dataset.theme = r.value; localStorage.setItem('prh-theme', r.value); }
      else { delete ROOT.dataset.theme; localStorage.removeItem('prh-theme'); }
    } catch (e) {}
  });
});

// Sheets: the notes on any screen, and the outline and review panel on a small one.
// One is open at a time. Its button, the Read tab or Escape closes it.
let opener = null;
function sheet(id) {
  let open = null;
  all('.sheet').forEach(s => { if (s.classList.toggle('open', !!id && s.id === id)) open = s; });
  document.body.classList.toggle('sheet-open', !!open);
  all('[data-sheet][aria-pressed]').forEach(b => b.setAttribute('aria-pressed', b.dataset.sheet === (open ? id : '')));
  return open;
}
document.addEventListener('click', e => {
  const b = e.target.closest('[data-sheet]');
  if (!b) return;
  const s = sheet(b.getAttribute('aria-pressed') === 'true' ? '' : b.dataset.sheet);
  opener = s && b;
  if (s) s.focus();
});
document.addEventListener('keydown', e => {
  // an open popup, editor or dialog takes Escape first
  if (e.key !== 'Escape' || e.defaultPrevented || document.querySelector('#keep-pop:not([hidden]), dialog[open]')) return;
  sheet('');
  if (opener) opener.focus();
  opener = null;
});

// Hub index: the status filters and the search box narrow the list of plans.
const list = byId('list'), search = document.querySelector('.search');
if (search) {
  let status = '';
  const show = () => {
    const q = search.value.trim().toLowerCase();
    let n = 0;
    list.querySelectorAll('.index-row').forEach(r => {
      r.hidden = !((!status || r.dataset.s === status) && r.textContent.toLowerCase().includes(q));
      n += !r.hidden;
    });
    byId('none').hidden = n > 0;
  };
  search.addEventListener('input', show);
  all('.filter').forEach(b => b.addEventListener('click', () => {
    status = b.dataset.f;
    all('.filter').forEach(x => x.setAttribute('aria-pressed', x === b));
    show();
  }));
}

// A link in a sheet closes it and opens its target's document: a browser does not scroll to what is hidden.
all('.sheet a[href^="#"]').forEach(a => a.addEventListener('click', () => {
  const to = byId(a.getAttribute('href').slice(1)), doc = to.closest('details');
  if (doc) doc.open = true;
  opener = sheet('');
  to.focus();
  to.scrollIntoView();
}));

// Read ticks (plan pages), kept in this browser. A document is ticked by hand, or
// when its end scrolls into view while it is open.
const ticks = all('.tick input');
if (ticks.length) {
  const KEY = 'prh-read-' + document.body.dataset.page;
  let read = [];
  try { read = [].concat(JSON.parse(localStorage.getItem(KEY)) || []); } catch (e) {}
  const paint = () => {
    let n = 0;
    ticks.forEach(t => { t.checked = read.includes(t.value); n += t.checked; });
    all('.read-count').forEach(c => { c.textContent = n + ' of ' + ticks.length + ' docs read'; });
    document.querySelector('.read-bar').value = n;
    try { localStorage.setItem(KEY, JSON.stringify(read)); } catch (e) {}
  };
  ticks.forEach(t => t.addEventListener('change', () => {
    read = read.filter(v => v !== t.value);
    if (t.checked) read.push(t.value);
    paint();
  }));
  addEventListener('scroll', () => ticks.forEach(t => {
    const doc = byId(t.dataset.doc), end = doc.getBoundingClientRect().bottom;
    if (doc.open && !t.checked && end > 0 && end < innerHeight) { read.push(t.value); paint(); }
  }), {passive: true});
  paint();
}

// Feedback form (plan pages only). Sent once, with every field frozen until the reply.
if (byId('fbform')) {
  const form = byId('fbform');
  const receipt = byId('receipt');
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
  // Decisions answered: a count, and a warning that never blocks the submit.
  const decs = form.querySelectorAll('.dec'), warn = byId('dec-warn');
  const tally = () => {
    let n = 0;
    decs.forEach(d => { n += !d.classList.toggle('todo', !d.querySelector(':checked')); });
    byId('dec-count').textContent = n + ' of ' + decs.length + ' decisions answered';
    byId('dec-bar').value = n;
    n = decs.length - n;
    warn.hidden = !n;
    warn.textContent = n + (n > 1 ? ' decisions' : ' decision') + ' unanswered. You can still submit.';
  };
  if (decs.length) { form.addEventListener('change', tally); tally(); }
  let saved = JSON.stringify(values()), busy = false;
  unsent.push(() => busy || JSON.stringify(values()) !== saved);
  const freeze = (on) => { busy = on; [...form.elements].forEach(f => { f.disabled = on; }); };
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
        const next = byId('next-plan');
        if (v.verdict && next.dataset.done) next.textContent = next.dataset.done;
        next.hidden = false; next.focus();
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
(() => {
  const field = byId('plan-version');
  const RELOAD = 'prh-reload';  // sessionStorage: the place to go back to after Reload
  const BLOCKS = '.hero, .centre > .card > h2, .spec-section > summary, .spec-section > div > *';
  const bar = document.querySelector('.topbar') || document.body;
  const sections = () => [...all('.spec-section')];
  function reload() {
    // the first laid-out block that ends below the top bar. Not a hit test: a sheet may cover it
    const blocks = [...all(BLOCKS)], y = bar.offsetHeight + 4, below = e => e.getBoundingClientRect().bottom > y;
    const block = blocks.find(b => {
      const d = b.closest('details');
      return (!d || below(d) && (d.open || b.parentNode === d)) && below(b);
    });
    const anchor = block && {text: block.textContent.slice(0, 200), n: blocks.indexOf(block), top: block.getBoundingClientRect().top};
    try {
      sessionStorage.setItem(RELOAD, JSON.stringify({path: location.pathname, y: scrollY, anchor: anchor,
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
      const a = saved.anchor, blocks = all(BLOCKS);
      let best = -1;
      for (let i = 0; a && i < blocks.length; i++) {
        if (blocks[i].textContent.slice(0, 200) === a.text && (best < 0 || Math.abs(i - a.n) < Math.abs(best - a.n))) best = i;
      }
      if (best < 0) scrollTo(0, saved.y); else scrollBy(0, blocks[best].getBoundingClientRect().top - a.top);
    }
    // again once the sections now on screen have their real height (content-visibility)
    place();
    requestAnimationFrame(() => requestAnimationFrame(place));
    setTimeout(() => { place(); history.scrollRestoration = 'auto'; }, 300);
  }
  addEventListener('load', restore);
  if (!field) return;

  const toasts = el('div', 'toasts'), card = el('div', 'popover toast'), acts = el('span', 'spacer');
  card.hidden = true; card.setAttribute('role', 'status');
  acts.append(btn('Reload', 'btn btn-sm', reload), ' ', btn('Later', 'btn btn-sm btn-outline', () => { card.hidden = true; }));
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


// Notes. A selection inside a [data-srckey] container becomes character offsets and a
// highlight; a popup saves it as a comment or a cut, and the notes sheet lists both.
(() => {
  var POP = byId('keep-pop');
  if(!POP){ return; }
  var state = { feedback: [], removed: [] };
  var snap = null;
  var FB = POP.querySelector('.kp-feedback');
  var RM = POP.querySelector('.kp-remove');
  var COMMENT = POP.querySelector('.kp-comment');
  var PAGE = document.body.dataset.page;
  // research docs take comments only: no cuts
  var FEEDBACK_ONLY = document.body.dataset.annoMode==='feedback-only';
  if(FEEDBACK_ONLY){
    RM.style.display='none';
    all('.anno-tab[data-tab="removed"],.anno-pane[data-pane="removed"]').forEach(x => { x.style.display='none'; });
  }

  // Offsets + highlight by character range over a container's text.
  function nearestContainer(node){
    var n = node && node.nodeType===3 ? node.parentNode : node;
    return n && n.closest ? n.closest('[data-srckey]') : null;
  }
  function offsetOf(container, node, off){
    var r=document.createRange(); r.selectNodeContents(container);
    try{ r.setEnd(node, off); }catch(e){ return 0; }
    return r.toString().length;
  }
  function containerByKey(key){
    return key ? document.querySelector('[data-srckey="'+CSS.escape(key)+'"]') : null;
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
        sp.dataset.annoId=id; sp.dataset.annoKind=kind; sp.dataset.annoNote=note||'';
        range.surroundContents(sp);
      }catch(e){}
    }
  }
  function marked(id){ return document.querySelector('span.anno[data-anno-id="'+CSS.escape(id)+'"]'); }
  // a note quotes its selection and a cut its text; the saved offsets are used while they still match it
  function applyHighlight(item, cut){
    var c=containerByKey(item.srckey); if(!c||marked(item.id)){ return; }
    var txt=c.textContent, gs=item.gstart, ge=item.gend, sel=(cut?item.text:item.selection)||'';
    if(gs==null||ge==null||txt.substring(gs,ge)!==sel){
      var idx = sel ? txt.indexOf(sel) : -1;
      if(idx>=0){ gs=idx; ge=idx+sel.length; } else { return; }
    }
    highlightRange(c, gs, ge, item.id, cut?'anno-cut':'anno-fb', cut?'Removed/Cut':'Feedback', (cut?item.reason:item.text)||'');
  }
  function unhighlight(id){
    all('span.anno[data-anno-id="'+id+'"]').forEach(sp => {
      var p=sp.parentNode; while(sp.firstChild){ p.insertBefore(sp.firstChild, sp); }
      p.removeChild(sp); p.normalize();
    });
  }

  // Floating popup.
  // puts a popup under a rectangle, inside the page's width
  function under(node, rect, gap){
    var maxL=scrollX+document.documentElement.clientWidth-node.offsetWidth-10;
    node.style.left=Math.max(scrollX+8, Math.min(rect.left+scrollX, maxL))+'px';
    node.style.top=rect.bottom+scrollY+gap+'px';
  }
  function hidePop(){ POP.hidden=true; snap=null; }
  function showPop(rect){
    POP.hidden=false;
    COMMENT.value=''; COMMENT.placeholder='Feedback...';
    if(matchMedia('(max-width:640px)').matches){
      // on a phone the stylesheet docks the popup above the bottom bar
      POP.style.top=''; POP.style.left='';
      return;
    }
    under(POP, rect, 8);
  }
  // A mouse selection ends on mouseup. A touch one may not, so touchend and a
  // debounced selectionchange open the popup as well.
  function evaluateSelection(evTarget){
    // clicks in the popup, or on the update toast, leave an open popup alone
    if(evTarget && (POP.contains(evTarget) || (evTarget.closest && evTarget.closest('.toasts')))){ return; }
    var ae=document.activeElement;
    if(ae && ae.closest && (ae.closest('#keep-pop') || ae.closest('#cut-tray'))){ return; }
    var sel=getSelection();
    if(!sel||sel.isCollapsed||!sel.rangeCount){ hidePop(); return; }
    var range=sel.getRangeAt(0), c=nearestContainer(range.commonAncestorContainer);
    if(!c){ hidePop(); return; }
    var a=offsetOf(c, range.startContainer, range.startOffset);
    var b=offsetOf(c, range.endContainer, range.endOffset);
    if(b<a){ var t=a; a=b; b=t; }
    var text=c.textContent.substring(a,b);
    if(!text.trim()){ hidePop(); return; }
    snap={srckey:c.dataset.srckey, srclabel:c.dataset.srclabel||c.dataset.srckey,
          gstart:a, gend:b, text:text};
    var r; try{ r=range.getBoundingClientRect(); }catch(err){ r={bottom:0,left:0}; }
    showPop(r);
  }
  document.addEventListener('mouseup', e => { evaluateSelection(e.target); });
  document.addEventListener('touchend', e => { setTimeout(() => { evaluateSelection(e.target); }, 60); });
  var _selTimer=null;
  document.addEventListener('selectionchange', () => {
    clearTimeout(_selTimer);
    _selTimer=setTimeout(() => {
      var sel=getSelection();
      if(!sel||sel.isCollapsed||!sel.rangeCount){ return; }
      if(nearestContainer(sel.getRangeAt(0).commonAncestorContainer)){ evaluateSelection(null); }
    }, 350);
  });
  document.addEventListener('keydown', e => {
    if(e.key==='Escape'){ if(!POP.hidden){ hidePop(); } return; }
    // The popup's shortcuts work while it is open over a selection, wherever the focus
    // is, except in another text field (the review form, a note's editor).
    if(POP.hidden || !snap){ return; }
    var _t = e.target;
    if(_t && _t !== COMMENT && (_t.tagName === 'TEXTAREA' || _t.tagName === 'INPUT' || _t.isContentEditable)){ return; }
    var mod = e.metaKey||e.ctrlKey;
    // Cmd/Ctrl+Enter comments. Cmd+Option+Delete cuts; without Option, Cmd+Delete is
    // left alone to clear a line of the comment.
    if(mod && e.key==='Enter'){ e.preventDefault(); FB.click(); return; }
    if(mod && e.altKey && (e.key==='Delete'||e.key==='Backspace')){ e.preventDefault(); if(!FEEDBACK_ONLY){ RM.click(); } }
  });
  function clearSel(){ var s=getSelection(); if(s){ s.removeAllRanges(); } }
  // The popup's two actions: comment, and cut.
  FB.addEventListener('click', () => {
    if(!snap){ return; }
    var s=snap, comment=COMMENT.value;
    hidePop(); saveFeedback(s, comment); clearSel(); openTray(); showTab('feedback');
  });
  RM.addEventListener('mouseenter', () => { COMMENT.placeholder='Reason (optional)'; });
  RM.addEventListener('mouseleave', () => { COMMENT.placeholder='Feedback...'; });
  RM.addEventListener('click', () => {
    if(!snap){ return; }
    var s=snap, reason=COMMENT.value;
    hidePop(); recordCut(s, reason); clearSel();
  });

  // Saves: an add is shown at once and marked until the hub has it.
  function post(url, body){
    var form=new URLSearchParams(), fields=Object.assign({page:PAGE, hub:HUB, cid:newId()}, body);
    Object.keys(fields).forEach(k => { form.append(k, fields[k]==null?'':fields[k]); });
    return send(url, 'application/x-www-form-urlencoded', form.toString());
  }
  function rerender(){ render(false); render(true); }
  // an add's client id is its record id without the prefix, so Retry is harmless
  function sendAdd(item){
    var cut=item.id.indexOf('r_')===0;
    item._sync='saving'; delete item._why; rerender();
    post(cut?'/anno-removed-add':'/anno-feedback-add', cut
      ? {cid:item.id.slice(2), id:item.id, srckey:item.srckey, srclabel:item.srclabel, text:item.text,
         gstart:item.gstart, gend:item.gend, reason:item.reason}
      : {cid:item.id.slice(3), srckey:item.srckey, srclabel:item.srclabel, text:item.selection,
         comment:item.text, gstart:item.gstart, gend:item.gend}
    ).then(res => {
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
    post(url, Object.assign({id:item.id}, body)).then(res => {
      var why=problem(res[0], res[1]);
      if(why){ item._why='Not saved: '+why; } else { done(); }
      rerender();
    });
  }
  function saveFeedback(s, comment){
    var item={id:'fb_'+newId(), kind:'selection', srckey:s.srckey, srclabel:s.srclabel,
      gstart:s.gstart, gend:s.gend, selection:s.text, text:comment||''};
    state.feedback.push(item); applyHighlight(item);
    sendAdd(item);
  }
  function recordCut(s, reason){
    var item={id:'r_'+newId(), srckey:s.srckey, srclabel:s.srclabel, text:s.text,
      gstart:s.gstart, gend:s.gend, reason:reason||''};
    state.removed.push(item); applyHighlight(item, true); openTray(); showTab('removed');
    sendAdd(item);
  }
  function forget(id){
    state.feedback=state.feedback.filter(x => x.id!==id);
    state.removed=state.removed.filter(x => x.id!==id);
    unhighlight(id); rerender();
  }

  // Edit-in-place helpers (shared by feedback notes and removed reasons).
  function updateAnnoNote(id, note){
    all('[data-anno-id="'+id+'"]').forEach(sp => { sp.setAttribute('data-anno-note', note||''); });
  }
  function buildEditor(item, current, onSave, onCancel){
    var wrap=el('div','anno-editwrap');
    var ta=el('textarea','anno-edit'); ta.value=item._draft!=null?item._draft:(current||'');
    ta.addEventListener('input', () => { item._draft=ta.value; });
    var row=el('div','anno-edit-row');
    var save=btn('Save', 'btn btn-sm anno-edit-save', () => { onSave(ta.value); });
    var cancel=btn('Cancel', 'btn btn-outline btn-sm anno-edit-cancel', onCancel);
    ta.addEventListener('keydown', e => {
      if((e.metaKey||e.ctrlKey) && e.key==='Enter'){ e.preventDefault(); onSave(ta.value); }
      else if(e.key==='Escape'){ e.preventDefault(); onCancel(); }
    });
    row.append(save, cancel); wrap.append(ta, row);
    setTimeout(() => { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }, 0);
    return wrap;
  }
  function stopEditing(item){ delete item._editing; delete item._draft; delete item._why; }
  // a failed edit keeps its editor open with the text in it
  function edit(item, cut, val){
    change(item, cut?'/anno-removed-edit':'/anno-feedback-edit', cut?{reason:val}:{text:val}, () => {
      if(cut){ item.reason=val; } else { item.text=val; }
      stopEditing(item); updateAnnoNote(item.id, val);
    });
  }
  // Edit and remove for a saved record; Retry and Discard for an add that was not saved
  function actions(item, cls, edit, remove){
    var acts=el('span', cls);
    if(item._sync==='failed'){
      acts.append(btn('Retry', 'btn btn-outline btn-sm', () => { sendAdd(item); }),
                  btn('Discard', 'btn btn-outline btn-sm', () => { forget(item.id); }));
    } else if(!item._sync){ acts.append(edit, remove); }
    return acts;
  }
  function why(it, item){
    if(item._sync){ it.setAttribute('data-sync', item._sync); }
    if(item._why){ it.appendChild(el('div','anno-why',item._why)); }
  }

  // The lists in the notes sheet.
  // an item: its source, the quoted text, then the note (a cut's reason) or its editor
  function buildItem(item, cut){
    var p=cut?'ci':'fi', it=el('div',cut?'cut-item':'fb-item'); it.setAttribute('data-id', item.id);
    var top=el('div',p+'-top');
    var ed=btn('Edit', 'btn btn-ghost btn-sm '+p+'-edit', () => { item._editing=true; render(cut); });
    var rm=btn(cut?'Undo':'Remove', 'btn btn-ghost btn-sm '+(cut?'ci-undo':'fi-remove'), () => {
      change(item, cut?'/anno-removed-undo':'/anno-feedback-remove', {}, () => { forget(item.id); });
    });
    top.append(el('span',p+'-src',item.srclabel||item.srckey||(cut?'source':'general')), actions(item, p+'-actions', ed, rm));
    it.appendChild(top);
    var quote=cut?item.text:item.selection, note=cut?item.reason:item.text;
    if(cut||quote){ it.appendChild(el('div',cut?'ci-text':'fi-sel',quote)); }
    if(item._editing){
      it.appendChild(buildEditor(item, note,
        val => { edit(item, cut, val); },
        () => { stopEditing(item); render(cut); }));
    } else if(!cut||note){
      it.appendChild(el('div',cut?'ci-reason':'fi-note',cut?'Reason: '+note:(note||'(no note)')));
    }
    why(it, item);
    return it;
  }
  function render(cut){
    var items=cut?state.removed:state.feedback, name=cut?'.cut':'.fb';
    all(name+'-list').forEach(listEl => {
      listEl.textContent='';
      items.forEach(item => { listEl.appendChild(buildItem(item, cut)); });
    });
    all(name+'-empty').forEach(e => { e.hidden=items.length>0; });
    all(name+'-count').forEach(e => { e.textContent=items.length; });
    all('.anno-total').forEach(e => { e.textContent=state.feedback.length+state.removed.length; });
    paint();
  }
  // mark the highlights of adds the hub does not have
  function paint(){
    state.feedback.concat(state.removed).forEach(x => {
      all('span.anno[data-anno-id="'+CSS.escape(x.id)+'"]').forEach(e => {
        if(x._sync){ e.setAttribute('data-sync', x._sync); } else { e.removeAttribute('data-sync'); }
      });
    });
  }
  // a note being written, or one the hub does not have, makes leaving the page ask first
  unsent.push(() => {
    return !!(snap && !POP.hidden && COMMENT.value) ||
      state.feedback.concat(state.removed).some(x => x._sync || x._draft!=null);
  });

  // The notes sheet and its tabs.
  function openTray(){ sheet('cut-tray'); }
  function showTab(name){
    all('.anno-tab').forEach(t => { t.classList.toggle('on', t.dataset.tab===name); });
    all('.anno-pane').forEach(p => { p.hidden=p.dataset.pane!==name; });
  }
  all('.anno-tab').forEach(t => {
    t.addEventListener('click', () => { showTab(t.dataset.tab); });
  });

  // A highlight's kind and note, shown under it on hover or a tap.
  var TIP=byId('anno-tip'), tipFor=null;
  function annosAt(node){
    var out=[], seen={};
    for(var n=node.closest && node.closest('.anno'); n; n=n.parentElement.closest('.anno')){
      var d=n.dataset;
      if(!seen[d.annoId]){ seen[d.annoId]=1; out.push({kind:d.annoKind, note:d.annoNote}); }
    }
    return out;
  }
  function tip(e){
    var annos=annosAt(e.target);
    if(!annos.length){ TIP.hidden=true; tipFor=null; return; }
    if(tipFor===e.target){ return; }
    tipFor=e.target; TIP.textContent='';
    annos.forEach(a => {
      var row=el('div','anno-tip-row');
      row.append(el('span','anno-tip-kind',a.kind), el('span','anno-tip-note',a.note||'(no note)'));
      TIP.appendChild(row);
    });
    TIP.hidden=false;
    under(TIP, e.target.getBoundingClientRect(), 6);
  }
  document.addEventListener('mouseover', tip);
  document.addEventListener('click', tip);

  // Init: load feedback annotations + removed, render, re-highlight.
  function load(url){
    return fetch(url+'?page='+encodeURIComponent(PAGE)).then(r => r.json())
      .then(data => (data&&data.items)||[]).catch(() => []);
  }
  // the hub's list, then any made on this page while it was loading
  function merge(theirs, ours){
    return theirs.concat(ours.filter(x => { return !theirs.some(y => y.id===x.id); }));
  }
  Promise.all([load('/anno-feedback'), load('/anno-removed')]).then(lists => {
    state.feedback=merge(lists[0], state.feedback);
    state.removed=merge(lists[1], state.removed);
    state.feedback.forEach(x => { applyHighlight(x); });
    state.removed.forEach(x => { applyHighlight(x, true); });
    rerender();
  });
})();

// Keyboard shortcuts. This listener is the last one added, so the notes popup and
// a note's editor have taken their own keys first.
const keys = byId('keys');
all('.keys-open').forEach(b => b.addEventListener('click', () => keys.showModal()));
document.addEventListener('keydown', e => {
  const t = e.target, k = e.key, form = byId('fbform');
  if (e.defaultPrevented || keys.open) return;
  if ((e.metaKey || e.ctrlKey) && k === 'Enter') {
    if (form && form.contains(t)) form.querySelector('[type=submit]').click();
    return;
  }
  // a single key does nothing in a field; AltGr (Ctrl+Alt) may be needed to type "["
  if (e.metaKey || (e.ctrlKey && !e.altKey) || t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
  const top = h => h.getBoundingClientRect().top;
  if (k === '?') {
    keys.showModal();
  } else if (k === 'r' && form) {
    sheet('review');
    (form.querySelector('[name=verdict]:checked') || form.verdict[0]).focus();
  } else if (k === '[' || k === ']') {
    const plans = [...all('.side-nav a[href*="/plan/"]')];
    const to = plans[plans.findIndex(a => a.matches('.active')) + (k === ']' ? 1 : -1)];
    if (to) location.href = to.href;
  } else if (k === 'j' || k === 'k') {
    // headings in an open document; one that was scrolled to sits just under the top bar
    const heads = [...all('main .md-h')].filter(h => h.getClientRects().length);
    const to = k === 'j' ? heads.find(h => top(h) > 70) : heads.reverse().find(h => top(h) < 60);
    if (to) to.scrollIntoView();
  }
});
