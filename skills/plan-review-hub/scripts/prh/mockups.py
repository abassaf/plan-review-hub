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


def mock_relative(rel):
    """The path the browser requests after removing dot segments from the iframe URL."""
    rel = str(rel).lstrip("/")
    if "\0" in rel:
        return ""
    parts = []
    for part in rel.split("/"):
        if part == "..":
            if not parts:
                return ""
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts).rstrip("/")


def mock_url(key, rel):
    rel = mock_relative(rel)
    if not rel:
        return ""
    try:
        return "/mock/" + urllib.parse.quote(key) + "/-/" + urllib.parse.quote(rel)
    except UnicodeEncodeError:
        return ""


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
    if not full or os.path.splitext(full)[1].lower() not in MOCK_TYPES or not os.access(full, os.R_OK):
        return None
    return full


def render_mock_frame(key, rel, label="", height=320):
    """Sandboxed iframe tile for one mockup file.

    sandbox='allow-scripts' ONLY — never add allow-same-origin next to it, or
    mockup JS runs in the hub's origin and can read its cookies and state.
    """
    url = mock_url(key, rel)
    if not url:
        return ""
    src = html.escape(url)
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
        frame = render_mock_frame(key, rel, title, 420)
        if frame:
            cells.append(f"<div class='mock-cell'>{head}{frame}{cap}</div>")
    if not cells:
        return ""
    return f"<div class='card'><h2>Proposed UI</h2><div class='mock-grid'>{''.join(cells)}</div></div>"
