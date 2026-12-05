"""The page frame every view shares: theme, linked assets, top bar, breadcrumbs,
status chips, the progress card and the annotation overlay markup.

Styles live in assets/hub.css and behaviour in assets/hub.js. Page values reach
the script as data-* attributes on <body> and the content containers."""
import hashlib
import html
import os

from .config import CFG, REPO, _abs
from .loader import hub_title, hub_url
from .state import hub_id


# ─── theming ───────────────────────────────────────────────────────────────────

def load_theme_css():
    theme_path = _abs(CFG["themePath"])
    if os.path.isfile(theme_path):
        with open(theme_path) as f:
            return f.read()
    # minimal built-in fallback (neutral indigo palette)
    with open(os.path.join(REPO, "assets", "fallback-theme.css"), encoding="utf-8") as f:
        return f.read()


def hub_crumbs(segments, leaf_label=None):
    """Breadcrumb trail: Root > Sub > ... (each level clickable), optional leaf label."""
    root_label = html.escape(CFG.get("title") or "Hub")
    parts = [f"<a href='/'>{root_label}</a>"]
    for i in range(1, len(segments) + 1):
        seg = segments[:i]
        label = html.escape(hub_title(seg))
        if i == len(segments) and leaf_label is None:
            parts.append(f"<span>{label}</span>")
        else:
            parts.append(f"<a href='{html.escape(hub_url(seg))}'>{label}</a>")
    if leaf_label is not None:
        parts.append(f"<span>{html.escape(leaf_label)}</span>")
    return " &rsaquo; ".join(parts)


# ─── HTML components ───────────────────────────────────────────────────────────

PROGRESS_STATE_CHIP = {
    "done":         ("chip-done",        "Done"),
    "done_merged":  ("chip-done",        "Done - Merged"),
    "in_progress":  ("chip-in-progress", "In progress"),
    "not_started":  ("chip-none",        "Not started"),
    # Reviewer verdicts — written into progress.json on /submit so hub badges update
    "approve":              ("chip-approve",   "Approve"),
    "approve_with_changes": ("chip-awc",       "Approve with changes"),
    "hold":                 ("chip-hold",      "Hold"),
    "reject":               ("chip-reject",    "Reject"),
}


VERDICT_CHIP = {
    "approve":              ("chip-approve",   "Approve"),
    "approve_with_changes": ("chip-awc",       "Approve with changes"),
    "hold":                 ("chip-hold",      "Hold"),
    "reject":               ("chip-reject",    "Reject"),
}


def chip(cls, label):
    return f"<span class='chip {html.escape(cls)}'>{html.escape(label)}</span>"


def render_progress_card(plan_id, progress):
    pr = progress.get(plan_id)
    if not pr:
        return ""
    state = pr.get("state", "not_started")
    chip_cls, chip_label = PROGRESS_STATE_CHIP.get(state, ("chip-none", state))
    done_items = pr.get("done", [])
    rem_items = pr.get("remaining", [])
    branch = html.escape(pr.get("branch", ""))

    done_rows = "".join(
        f"<li><span class='chk chk-done'>&#9745;</span> {html.escape(x)}</li>"
        for x in done_items
    )
    rem_rows = "".join(
        f"<li><span class='chk'>&#9744;</span> {html.escape(x)}</li>"
        for x in rem_items
    )
    done_col = f"<div class='prog-col'><div class='prog-h prog-done'>Completed</div><ul class='md-ul'>{done_rows}</ul></div>" if done_items else ""
    rem_col = f"<div class='prog-col'><div class='prog-h prog-rem'>Remaining</div><ul class='md-ul'>{rem_rows}</ul></div>" if rem_items else ""
    branch_note = f"<div class='branch-note'>Branch <code>{branch}</code></div>" if branch else ""
    return f"""
<div class='card'>
  <h2>Implementation progress {chip(chip_cls, chip_label)}</h2>
  {branch_note}
  <div class='prog-grid'>{done_col}{rem_col}</div>
</div>"""


def annotation_ui_html():
    """Selection popup (feedback / remove), hover tooltip, and the Feedback/Removed tray."""
    return """
<div id="keep-pop" class="keep-pop" hidden>
  <textarea class="kp-comment" placeholder="Feedback..."></textarea>
  <div class="kp-row">
    <button type="button" class="kp-feedback" title="Submit feedback (Cmd/Ctrl+Enter)">&#10003;</button>
    <button type="button" class="kp-remove" title="Mark as removed/cut (Cmd+Option+Delete)">&times;</button>
  </div>
</div>
<div id="anno-tip" class="anno-tip" hidden></div>
<button id="cut-toggle" class="keep-toggle" type="button">Feedback / Removed <span class="keep-count anno-total">0</span></button>
<aside id="cut-tray" class="keep-tray" hidden>
  <div class="keep-tray-head"><strong>Feedback / Removed</strong>
  <button type="button" class="keep-tray-close" title="Close">&times;</button></div>
  <div class="anno-tabs">
    <button type="button" class="anno-tab on" data-tab="feedback">Feedback <span class="fb-count">0</span></button>
    <button type="button" class="anno-tab" data-tab="removed">Removed <span class="cut-count">0</span></button>
  </div>
  <div class="anno-pane" data-pane="feedback">
    <div class="fb-list"></div>
    <p class="fb-empty">No feedback yet. Select text in a plan or audit and press the blue tick.</p>
  </div>
  <div class="anno-pane" data-pane="removed" hidden>
    <div class="cut-list"></div>
    <p class="cut-empty">No removed sections yet. Select text and press the red cross.</p>
  </div>
</aside>
"""


def asset_url(name):
    """URL of a bundled asset. /assets/ is cached for an hour, so the content hash
    in the query is what makes an updated stylesheet or script load at once."""
    with open(os.path.join(REPO, "assets", name), "rb") as f:
        return f"/assets/{name}?v={hashlib.sha1(f.read()).hexdigest()[:8]}"


def page_shell(title, crumbs_html, body_html, theme_css, page_key="", anno_mode="full"):
    # sync.js runs on every page, so queued saves send from wherever the reviewer is
    script = "".join(f'<script src="{asset_url(name)}" defer></script>'
                     for name in (("sync.js", "hub.js") if page_key else ("sync.js",)))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
{theme_css}
</style>
<link rel="stylesheet" href="{asset_url('hub.css')}">
</head>
<body data-page="{html.escape(page_key)}" data-anno-mode="{html.escape(anno_mode)}" data-hub="{html.escape(hub_id())}">
<div class="topbar">
  <div class="logo">&#9646;</div>
  <div class="title-block"><b>{html.escape(CFG.get('title') or 'Plan Review Hub')}</b><span class="sub">plan-review-hub</span></div>
  <div class="crumbs">{crumbs_html}</div>
</div>
{body_html}
{annotation_ui_html() if page_key else ""}
{script}
</body>
</html>"""
