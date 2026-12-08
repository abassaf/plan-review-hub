"""UI mockup files: types, security headers, path containment and the tiles that frame them."""
import html
import os
import urllib.parse

from .config import CFG, REPO, _abs
from .markdown import _within, contained_file


# ─── UI mockups ────────────────────────────────────────────────────────────────
# A mockup is a self-contained HTML file inside a plan folder, rendered in a
# sandboxed iframe so the reviewer SEES the UI a decision is choosing between
# instead of reading a description of it. Attach one to a decision option
# (option.preview) and/or list them under plan.mockups. Files are served from
# the plan folder only.
#
# URL: /mock/<scoped-key>/-/<relpath>. The '/-/' separates the (slash-bearing)
# plan key from the (slash-bearing) file path.

MOCK_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css":  "text/css; charset=utf-8",
    ".svg":  "image/svg+xml",
    ".png":  "image/png",
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif":  "image/gif",
}


# /hub-assets/ serves images and stylesheets only, never documents
HUB_ASSET_TYPES = {k: v for k, v in MOCK_TYPES.items() if k != ".html"}


# The iframe sandbox attribute does not apply when a file is opened directly
# ("Open full", or an SVG's own URL), so active types carry the sandbox as a
# response header too: without it their scripts would run in the hub's origin.
_ACTIVE_CSP = {
    ".html": "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
             "style-src 'unsafe-inline'; img-src data:; font-src data:",
    ".svg":  "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:",
}


def file_security_headers(ext):
    headers = {"X-Content-Type-Options": "nosniff"}
    if ext in _ACTIVE_CSP:
        headers["Content-Security-Policy"] = _ACTIVE_CSP[ext]
    return headers


def mock_url(key, rel):
    # surrogatepass: a name with a lone surrogate gets a link (to a 404), not an error
    return "/mock/" + urllib.parse.quote(key) + "/-/" + urllib.parse.quote(str(rel).lstrip("/"), errors="surrogatepass")


def resolve_mock_path(plan_dir, rel):
    """Absolute path of a mockup file, or None if it is missing, of a disallowed
    type, or resolves outside the plan folder (traversal / symlink escape), or the
    plan folder itself resolves outside the plans directory it was listed from."""
    if not plan_dir:
        return None
    openspec_dir = os.path.join(REPO, "openspec", "changes")
    root = openspec_dir if os.path.dirname(plan_dir) == openspec_dir else _abs(CFG["plansDir"])
    base = os.path.realpath(plan_dir)
    if not _within(os.path.realpath(root), os.path.dirname(base)):  # strictly inside it
        return None
    full = contained_file(base, str(rel or ""))
    if not full or os.path.splitext(full)[1].lower() not in MOCK_TYPES:
        return None
    return full


def mock_file(path, folder_of):
    """(file, None) for the request path /mock/<key>/-/<file>, where folder_of(key) is
    that plan's folder, else (None, why). The route and the version poll both resolve
    a mockup here."""
    key, sep, rel = urllib.parse.unquote(path.rstrip("/")[len("/mock/"):]).partition("/-/")
    if not sep:
        return None, "Malformed mockup URL (expected /mock/<plan>/-/<file>)"
    folder = folder_of(key)
    if not folder:
        return None, f"Unknown plan '{key}'"
    full = resolve_mock_path(folder, rel)
    return (full, None) if full else (None, f"No mockup '{rel}' in plan '{key}'")


def browser_path(path):
    """An absolute URL path as a browser sends it: the dot segments removed (WHATWG),
    with "\\" read as "/" and "%2e" as "."."""
    segments, kept = path.replace("\\", "/").split("/")[1:], []
    for i, segment in enumerate(segments):
        dots = segment.lower().replace("%2e", ".")
        if dots not in (".", ".."):
            kept.append(segment)
            continue
        if dots == ".." and kept:
            kept.pop()
        if i == len(segments) - 1:
            kept.append("")
    return "/" + "/".join(kept)


def shown_mock(plan_dir, key, rel):
    """The file the page of plan key shows for its mockup rel, or None: the URL the
    page writes, as a browser sends it, resolved as the route does. A URL that leaves
    the plan's own /mock/<key>/-/ is not one of its mockups."""
    path = browser_path(mock_url(key, rel))
    return mock_file(path, {key: plan_dir}.get)[0] if path.startswith(mock_url(key, "")) else None


def render_mock_frame(key, rel, label="", height=320):
    """Sandboxed iframe tile for one mockup file.

    sandbox='allow-scripts' ONLY — never add allow-same-origin next to it, or
    mockup JS runs in the hub's origin and can read its cookies and state.
    """
    src = html.escape(mock_url(key, rel))
    return (
        "<div class='mock-frame'>"
        f"<iframe src='{src}' sandbox='allow-scripts' loading='lazy' "
        f"title='{html.escape(label or str(rel))} mockup' style='height:{int(height)}px'></iframe>"
        f"<a class='mock-open' href='{src}' target='_blank' rel='noopener'>Open full &#8599;</a>"
        "</div>"
    )


def render_mockups_card(key, mockups):
    """'Proposed UI' card for plan-level mockups (screens with no decision fork)."""
    cells = []
    for m in mockups or []:
        rel = m.get("file") if isinstance(m, dict) else m
        if not rel:
            continue
        title = (m.get("title") or "") if isinstance(m, dict) else ""
        caption = (m.get("caption") or "") if isinstance(m, dict) else ""
        head = f"<div class='mock-title'>{html.escape(title)}</div>" if title else ""
        cap = f"<div class='mock-cap'>{html.escape(caption)}</div>" if caption else ""
        cells.append(f"<div class='mock-cell'>{head}{render_mock_frame(key, rel, title, 420)}{cap}</div>")
    if not cells:
        return ""
    return f"<div class='card'><h2>Proposed UI</h2><div class='mock-grid'>{''.join(cells)}</div></div>"
