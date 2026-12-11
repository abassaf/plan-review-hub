/* Rich, inline citation chips over the Core-A textarea review model. */
(() => {
  const controls = new Map();
  const dialog = el('dialog', 'cite-dialog');
  dialog.setAttribute('aria-label', 'Cited passage');
  BODY.append(dialog);

  function read(root, state) {
    let text = '';
    const positions = new Map(), parts = [];
    function add(node, raw) {
      parts.push({node, start: text.length, end: text.length + raw.length});
      text += raw;
    }
    function visit(parent) {
      let previousBlock = false;
      [...parent.childNodes].forEach((node, i) => {
        const block = node.nodeName === 'DIV' || node.nodeName === 'P';
        if (i && (previousBlock || block)) add(node, '\n');
        previousBlock = block;
        if (node.nodeType === 3) add(node, node.data);
        else if (node.dataset?.citeChip && state.chips.has(node.dataset.citeChip)) {
          const id = node.dataset.citeChip;
          positions.set(id, text.length);
          add(node, state.chips.get(id).raw);
        } else if (node.nodeName === 'BR') {
          if (parent.childNodes.length > 1 && node !== parent.lastChild) add(node, '\n');
        } else visit(node);
      });
    }
    visit(root);
    return {text, positions, parts};
  }
  function caret(state) {
    const selection = getSelection();
    if (!selection?.rangeCount || !state.ui.contains(selection.focusNode)) return state.at;
    const range = doc.createRange();
    range.selectNodeContents(state.ui);
    range.setEnd(selection.focusNode, selection.focusOffset);
    return read(range.cloneContents(), state).text.length;
  }
  function place(state) {
    const {ui, at} = state, selection = getSelection(), range = doc.createRange();
    const part = read(ui, state).parts.find(p => p.end >= at);
    if (!part) { range.selectNodeContents(ui); range.collapse(false); }
    else if (part.node.nodeType === 3) range.setStart(part.node, Math.max(0, at - part.start));
    else if (at <= part.start) range.setStartBefore(part.node);
    else range.setStartAfter(part.node);
    range.collapse(true);
    selection.removeAllRanges();
    selection.addRange(range);
  }
  function commit(field, state) {
    const result = read(state.ui, state);
    state.at = caret(state);
    CiteEditor.accept(field, result.text, result.positions);
  }
  function remove(field, state, chip) {
    if (field.disabled || !chip.isConnected) return;
    const pos = read(state.ui, state).positions.get(chip.dataset.citeChip);
    chip.remove();
    commit(field, state);
    state.at = pos;
    state.ui.focus();
    place(state);
  }
  function open(field, state, chip, citation) {
    if (field.disabled) return;
    const changed = !CitePage.locate(citation.anchor);
    const title = el('h3', '', citation.label || 'Cited passage');
    const quote = el('blockquote', '', citation.anchor.exact);
    const go = btn('Go to source', 'btn btn-outline', () => {
      dialog.close();
      CitePage.jump(citation.anchor);
    });
    go.disabled = changed;
    const dismiss = btn('Close', 'btn btn-ghost', () => dialog.close());
    const drop = btn('Remove', 'btn btn-ghost', () => { dialog.close(); remove(field, state, chip); });
    const actions = el('div', 'cite-dialog-actions');
    actions.append(go, drop, dismiss);
    dialog.replaceChildren(title, changed ? el('p', 'cite-changed', 'Text changed') : '', quote, actions);
    dialog.showModal();
    (changed ? dismiss : go).focus();
  }
  function attach(field, focused) {
    const ui = el('div', 'cite-composer');
    ui.hidden = true;
    ui.contentEditable = 'plaintext-only';
    ui.setAttribute('role', 'textbox');
    ui.setAttribute('aria-multiline', 'true');
    ui.setAttribute('aria-label', field.getAttribute('aria-label') || 'Notes');
    field.after(ui);
    const state = {ui, at: field.value.length, chips: new Map()};
    controls.set(field, state);
    ui.onfocus = focused;
    ui.onfocusout = () => { state.at = caret(state); };
    ui.oninput = e => { e.stopPropagation(); if (!field.disabled) commit(field, state); };
    ui.onkeydown = e => {
      if (e.target !== ui || field.disabled || (e.key !== 'Backspace' && e.key !== 'Delete') || !getSelection()?.isCollapsed) return;
      const at = caret(state), part = read(ui, state).parts.find(p => p.node.dataset?.citeChip &&
        (e.key === 'Backspace' ? p.end === at : p.start === at));
      if (part) { e.preventDefault(); remove(field, state, part.node); }
    };
    for (const label of field.labels) label.addEventListener('click', e => {
      if (!ui.hidden && !field.disabled) { e.preventDefault(); ui.focus(); place(state); }
    });
  }
  function paint(field, citations, at) {
    const s = controls.get(field), {ui} = s;
    // Leave empty fields as native textareas. After editing a chip keep the
    // active editor mounted so deleting the last one preserves its caret.
    if (!citations.length && ui.hidden) return;
    const tokens = new Map([...Anchors.tokens(field.value)].map(t => [t.at, t]));
    const fragment = doc.createDocumentFragment();
    s.chips.clear();
    let through = 0;
    for (const [id, c] of citations.sort((a, b) => a[1].at - b[1].at)) {
      const token = tokens.get(c.at);
      if (!token || token.id !== id || c.at < through) continue;
      fragment.append(field.value.slice(through, c.at));
      const chip = el('span', 'cite-chip');
      chip.contentEditable = 'false';
      chip.dataset.citeChip = id;
      const label = (c.label || id) + ' · “' + Anchors.short(c.anchor.exact, 90) + '”';
      const button = btn(label, 'cite-chip-button', () => open(field, s, chip, c));
      button.setAttribute('aria-haspopup', 'dialog');
      if (!CitePage.locate(c.anchor)) chip.classList.add('cite-chip-changed');
      s.chips.set(id, {raw: field.value.slice(c.at, token.end)});
      chip.append(button);
      fragment.append(chip);
      through = token.end;
    }
    fragment.append(field.value.slice(through));
    const active = doc.activeElement === ui;
    ui.replaceChildren(fragment);
    s.at = Math.min(at ?? s.at, field.value.length);
    ui.hidden = false;
    field.hidden = true;
    if (active) place(s);
  }
  function lock(on) {
    if (on && dialog.open) dialog.close();
    for (const {ui} of controls.values()) {
      ui.contentEditable = on ? 'false' : 'plaintext-only';
      for (const button of ui.querySelectorAll('button')) button.disabled = on;
    }
  }
  on('selectionchange', () => {
    for (const state of controls.values()) {
      if (doc.activeElement === state.ui) state.at = caret(state);
    }
  });
  CiteEditor.use({
    attach, paint, lock,
    caret: field => controls.get(field).ui.hidden ? undefined : caret(controls.get(field)),
    focus(field) {
      const state = controls.get(field);
      if (state.ui.hidden) return false;
      state.ui.focus();
      place(state);
      return true;
    }
  });
})();
