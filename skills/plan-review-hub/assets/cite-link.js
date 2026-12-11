/* Shareable passage hints. Fragments carry evidence, never credentials. */
const CiteLinks = (() => {
  const A = typeof module === 'undefined' ? Anchors : require('./anchors.js');
  const encodedLimit = 48000, byteLimit = 36000;
  const base64 = bytes => btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  function valid(hub, page, anchor) {
    return typeof hub === 'string' && hub.length === 16 && /^[0-9a-f]{16}$/.test(hub) &&
      A.string(page, 4096) && page.length > 0 && A.valid(anchor);
  }
  function encode(hub, page, anchor) {
    if (!valid(hub, page, anchor)) return null;
    const bytes = new TextEncoder().encode(JSON.stringify({hub, page, anchor}));
    return bytes.length <= byteLimit ? '#q=' + base64(bytes) : null;
  }
  function decode(hash, hub, page) {
    if (!hash.startsWith('#q=') || hash.length > encodedLimit + 3) return null;
    const raw = hash.slice(3);
    if (!raw || /[^0-9A-Za-z_-]/.test(raw)) return null;
    try {
      const decoded = atob(raw.replace(/-/g, '+').replace(/_/g, '/'));
      const bytes = Uint8Array.from(decoded, c => c.charCodeAt(0));
      if (bytes.length > byteLimit || base64(bytes) !== raw) return null;
      const o = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes));
      return A.fields(o, ['hub', 'page', 'anchor']) && o.hub === hub && o.page === page &&
        valid(hub, page, o.anchor) ? o.anchor : null;
    } catch { return null; }
  }
  function forLocation({origin, pathname}, hash) {
    const url = new URL(origin);
    url.pathname = pathname;
    url.hash = hash;
    return url.href;
  }
  return {encode, decode, forLocation};
})();
if (typeof module !== 'undefined') module.exports = CiteLinks;

if (typeof document !== 'undefined') {
  const selectedLink = link => {
    const field = el('textarea', 'cite-copy-field');
    field.readOnly = true;
    field.rows = 2;
    field.value = link;
    field.setAttribute('aria-label', 'Passage link');
    const panel = el('div', 'cite-copy');
    const close = btn('Close', 'btn btn-sm btn-ghost', () => { card.hidden = true; });
    panel.append(field, close);
    const card = CitePage.message('Copy this passage link', panel);
    field.focus();
    field.select();
  };
  const copy = ({anchor}) => {
    const hash = CiteLinks.encode(HUB, PAGE, anchor);
    if (!hash) return CitePage.message(form ? 'Use Cite to save this passage' : 'This passage is too large for a link');
    const link = CiteLinks.forLocation(location, hash);
    hidePop();
    if (isSecureContext && navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(link).then(() => CitePage.message('Link copied'), () => selectedLink(link));
    } else selectedLink(link);
  };
  const fragment = () => {
    if (!location.hash.startsWith('#q=')) return;
    const hint = CiteLinks.decode(location.hash, HUB, PAGE);
    if (hint) CitePage.jump(hint, null);
    else CitePage.message('This link names no passage here');
  };
  CitePage.tools.append(btn('Copy link', 'btn btn-sm btn-ghost', () => CitePage.withAnchor(copy)));
  addEventListener('hashchange', fragment);
  if (location.hash.startsWith('#q=')) setTimeout(fragment, 0);
}
