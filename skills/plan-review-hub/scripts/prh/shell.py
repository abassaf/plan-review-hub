"""The page frame every view shares: theme, linked assets, top bar, breadcrumbs,
icons, status chips, the progress card and the annotation overlay markup.

Styles live in assets/hub.css and behaviour in assets/hub.js. Page values reach
the script as data-* attributes on <body> and the content containers."""
import hashlib
import html
import locale
import os
import re

from .config import CFG, REPO, _abs, read_text
from .loader import hub_title, hub_url
from .state import hub_id, state_dir


# ─── theming ───────────────────────────────────────────────────────────────────

def load_theme_css():
    """The theme file, or nothing: assets/hub.css carries a built-in light palette.
    One that cannot be read or decoded counts as missing, with no log line: this
    runs for every page."""
    theme_path = _abs(CFG["themePath"])
    if os.path.isfile(theme_path):
        try:  # in the locale's encoding, as themes have always been read
            return read_text(theme_path, locale.getpreferredencoding(False))
        except (OSError, UnicodeDecodeError):
            pass
    return ""


# Runs before the first paint, so a stored Light or Dark choice never flashes the
# other theme. "System" stores nothing, and the theme's media query decides.
PRE_PAINT = ('<script>try{var t=localStorage.getItem("prh-theme");'
             'if(t=="light"||t=="dark")document.documentElement.dataset.theme=t}catch(e){}</script>')


# ─── icons ─────────────────────────────────────────────────────────────────────
# Drawn for this hub on a 24-unit grid, stroked in the text colour (see .icon).

ICONS = {
    "menu":     "<path d='M4 6h16M4 12h16M4 18h16'/>",
    "sun":      "<circle cx='12' cy='12' r='4'/><path d='M12 2v2M12 20v2M2 12h2M20 12h2"
                "M5 5l1.4 1.4M17.6 17.6L19 19M5 19l1.4-1.4M17.6 6.4L19 5'/>",
    "moon":     "<path d='M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5z'/>",
    "monitor":  "<rect x='3' y='4' width='18' height='12' rx='2'/><path d='M8 20h8M12 16v4'/>",
    "check":    "<path d='M5 12.5l4.5 4.5L19 7.5'/>",
    "x":        "<path d='M6 6l12 12M18 6L6 18'/>",
    "chevron":  "<path d='M9 6l6 6-6 6'/>",
    "arrow":    "<path d='M5 12h14M13 6l6 6-6 6'/>",
    "external": "<path d='M8 6h10v10M18 6L6 18'/>",
    "search":   "<circle cx='11' cy='11' r='6'/><path d='M20 20l-4.5-4.5'/>",
    "message":  "<path d='M4 5h16v11H9l-5 4z'/>",
    "file":     "<path d='M6 3h8l4 4v14H6zM14 3v4h4'/>",
    "folder":   "<path d='M3 6h6l2 2h10v11H3z'/>",
    "alert":    "<path d='M12 4l9 16H3zM12 10v4M12 17v.5'/>",
    "info":     "<circle cx='12' cy='12' r='9'/><path d='M12 11v5M12 7.5v.5'/>",
    "book":     "<path d='M5 4h13v16H5zM9 4v16'/>",
}


def sprite(markup):
    """A hidden <svg> holding the symbols for the icons the markup uses: the whole <use>
    that icon() writes, so text that only quotes one, escaped, adds no symbol."""
    used = set(re.findall(r"<use href='#i-([a-z]+)'/>", markup))
    symbols = "".join(f"<symbol id='i-{name}' viewBox='0 0 24 24'>{shape}</symbol>"
                      for name, shape in ICONS.items() if name in used)
    return f"<svg hidden width='0' height='0'>{symbols}</svg>"


def icon(name):
    return f"<svg class='icon' aria-hidden='true'><use href='#i-{name}'/></svg>"


# ─── breadcrumbs ───────────────────────────────────────────────────────────────

CRUMB_SEP = "<i aria-hidden='true'>/</i>"


def crumbs(*parts):
    """Breadcrumb trail from (label, href) pairs; a part with no href is plain text."""
    return CRUMB_SEP.join(
        f"<a href='{html.escape(href)}'>{html.escape(label)}</a>" if href
        else f"<span>{html.escape(label)}</span>" for label, href in parts)


def hub_crumbs(segments, leaf_label=None):
    """Breadcrumb trail: Root > Sub > ... (each level clickable), optional leaf label."""
    parts = [(CFG.get("title") or "Hub", "/")]
    for i in range(1, len(segments) + 1):
        seg = segments[:i]
        last = i == len(segments) and leaf_label is None
        parts.append((hub_title(seg), None if last else hub_url(seg)))
    if leaf_label is not None:
        parts.append((leaf_label, None))
    return crumbs(*parts)


# ─── HTML components ───────────────────────────────────────────────────────────

VERDICT_CHIP = {
    "approve":              ("chip-approve",   "Approve"),
    "approve_with_changes": ("chip-awc",       "Approve with changes"),
    "hold":                 ("chip-hold",      "Hold"),
    "reject":               ("chip-reject",    "Reject"),
}


PROGRESS_STATE_CHIP = {
    "done":         ("chip-done",        "Done"),
    "done_merged":  ("chip-done",        "Done - Merged"),
    "in_progress":  ("chip-in-progress", "In progress"),
    "not_started":  ("chip-none",        "Not started"),
    # Reviewer verdicts — written into progress.json on /submit so hub badges update
    **VERDICT_CHIP,
}


def chip(cls, label):
    return f"<span class='chip {html.escape(cls)}'>{html.escape(label)}</span>"


def progress_chip(pr):
    """(class, text) of a progress entry's badge. A state with no badge of its own
    (ready_to_ship, blocked, planned ...) shows the entry's label, or else its name.
    A verdict's name as the label is the review mirror's leftover, not the state's."""
    state = pr.get("state") or "not_started"
    if state in PROGRESS_STATE_CHIP:
        return PROGRESS_STATE_CHIP[state]
    label = pr.get("label")
    if not label or label in [text for _, text in VERDICT_CHIP.values()]:
        label = state
    return "chip-none", str(label)


def render_progress_card(plan_id, progress):
    pr = progress.get(plan_id)
    if not pr:
        return ""
    chip_cls, chip_label = progress_chip(pr)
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


def annotation_ui_html(anno_mode="full"):
    """Selection popup (comment / cut), hover tooltip, and the notes sheet. A research doc
    (anno_mode "feedback-only") takes comments only, so its cut controls are hidden."""
    cut = " hidden" if anno_mode == "feedback-only" else ""
    return f"""
<div id="keep-pop" class="keep-pop popover" hidden>
  <textarea class="kp-comment" placeholder="Feedback..." aria-label="Comment on the selected text"></textarea>
  <div class="kp-row">
    <button type="button" class="btn btn-sm kp-feedback" title="Save as feedback (Cmd/Ctrl+Enter)">{icon('check')}Comment</button>
    <button type="button" class="btn btn-sm btn-destructive kp-remove" title="Mark as removed/cut (Cmd+Option+Delete)"{cut}>{icon('x')}Cut</button>
  </div>
</div>
<div id="anno-tip" class="anno-tip tooltip" hidden></div>
<aside id="cut-tray" class="keep-tray sheet" aria-label="Notes" tabindex="-1">
  <div class="sheet-head"><strong>Notes</strong>
  <button type="button" class="btn btn-ghost btn-icon" data-sheet="" aria-label="Close notes">{icon('x')}</button></div>
  <div class="tabs">
    <button type="button" class="tab anno-tab on" data-tab="feedback">Feedback <span class="badge fb-count">0</span></button>
    <button type="button" class="tab anno-tab" data-tab="removed"{cut}>Removed <span class="badge cut-count">0</span></button>
  </div>
  <div class="anno-pane" data-pane="feedback">
    <div class="fb-list"></div>
    <p class="fb-empty">No feedback yet. Select text in a plan or audit and choose Comment.</p>
  </div>
  <div class="anno-pane" data-pane="removed" hidden>
    <div class="cut-list"></div>
    <p class="cut-empty">No removed sections yet. Select text and choose Cut.</p>
  </div>
</aside>
"""


THEME_TOGGLE = "<div class='seg theme' role='radiogroup' aria-label='Theme'>" + "".join(
    f"<label title='{label}'><input type='radio' name='theme' value='{value}' aria-label='{label} theme'"
    f"{'' if value else ' checked'}><span>{icon(name)}</span></label>"
    for value, label, name in (("light", "Light", "sun"), ("dark", "Dark", "moon"), ("", "System", "monitor"))
) + "</div>"

# Opened by "?" or its top-bar button. A native dialog: Escape and the Close button
# close it with no script, and focus returns to where it was.
SHORTCUTS = "<dialog id='keys' aria-labelledby='keys-h'><h2 id='keys-h'>Keyboard shortcuts</h2><dl class='keys'>" + "".join(
    f"<dt>{' '.join(f'<kbd>{k}</kbd>' for k in keys)}</dt><dd>{does}</dd>" for keys, does in (
        (("j", "k"), "Next and previous heading"),
        (("[", "]"), "Previous and next plan"),
        (("r",), "Go to the review panel"),
        (("Ctrl or ⌘", "Enter"), "Submit the review, or save the comment being written"),
        (("Esc",), "Close a popup, a sheet or this list"),
        (("?",), "Show this list"),
    )) + ("</dl><p class='muted xs'>Single keys do nothing while a field has the focus.</p>"
          "<form method='dialog'><button class='btn btn-outline'>Close</button></form></dialog>")
KEYS_BTN = ("<button class='btn btn-ghost btn-icon keys-open' type='button' "
            "aria-label='Keyboard shortcuts' title='Keyboard shortcuts'><kbd>?</kbd></button>")

# Small screens: the plan page's bottom bar. Review and Notes open as sheets above it.
TAB_BAR = """<nav class="tabbar" aria-label="Plan sections">
  <button type="button" data-sheet="" aria-pressed="true">Read</button>
  <button type="button" data-sheet="review" aria-pressed="false">Review</button>
  {notes}
</nav>"""
NOTES_TAB = ('<button type="button" data-sheet="cut-tray" aria-pressed="false">'
             'Notes (<span class="anno-total">0</span>)</button>')


def asset_url(name):
    """URL of a bundled asset. /assets/ is cached for an hour, so the content hash
    in the query is what makes an updated stylesheet or script load at once."""
    with open(os.path.join(REPO, "assets", name), "rb") as f:
        return f"/assets/{name}?v={hashlib.sha1(f.read()).hexdigest()[:8]}"


STATE_UNAVAILABLE = "Notes and verdicts cannot be saved. The hub's state folder is unavailable."


def page_hub_id():
    try:
        identity = hub_id()
    except OSError:
        print("  [state] could not load or create the hub identity")
        return ""
    return identity if os.access(state_dir(), os.W_OK) else ""


def page_shell(title, crumbs_html, body_html, theme_css, page_key="", anno_mode="full",
               menu=False, bar=False, review=False, card=False, hub_identity=None, cite_samples=False):
    """menu: the page has an #outline that folds into a menu on a small screen.
    bar: the page has a review panel, so a small screen gets the bottom bar.
    review: a review plan's page, which alone loads the diff views' style and script.
    card: a document on the page opens with a frontmatter card, so it loads its style."""
    hub = html.escape(CFG.get('title') or 'Plan Review Hub')
    identity = page_hub_id() if hub_identity is None else hub_identity
    notice = ("" if identity else
              "<p class='alert alert-warning' role='status' style='margin-inline:var(--space-4)'>"
              f"{STATE_UNAVAILABLE}</p>")
    annotations = bool(page_key and identity)
    menu_btn = ("<button class='btn btn-ghost btn-icon menu' type='button' data-sheet='outline' "
                f"aria-pressed='false' aria-label='Outline'>{icon('menu')}</button>") if menu else ""
    scripts = ["hub.js"]
    if annotations:
        scripts.append("anchors.js")
        if bar:
            scripts.extend(("cite-editor.js", "cite-chips.js"))
        scripts.extend(("anno-anchors.js", "cite-link.js", "sync.js"))
    if review:
        scripts.append("review.js")
    script_tags = "\n".join(f'<script src="{asset_url(name)}" defer></script>' for name in scripts)
    # a narrow screen hides the label; the button is still named "Notes" and its count
    notes_btn = ("<button class='btn btn-ghost btn-sm notes' type='button' data-sheet='cut-tray' "
                 f"aria-pressed='false' aria-labelledby='notes-label notes-total'>{icon('message')}"
                 "<span id='notes-label'>Notes</span> <span class='anno-total' id='notes-total'>0</span></button>") if annotations else ""
    content = f"""<header class="topbar">
  {menu_btn}<a class="brand" href="/"><span class="brand-mark" aria-hidden="true">P</span><span>{hub}</span></a>
  <nav class="breadcrumb" aria-label="Breadcrumb">{crumbs_html}</nav>
  <span class="spacer"></span>
  {notes_btn}{KEYS_BTN}{THEME_TOGGLE}
</header>
{notice}
{body_html}
{annotation_ui_html(anno_mode) if annotations else ""}
{TAB_BAR.format(notes=NOTES_TAB if annotations else "") if bar else ""}
{SHORTCUTS}"""
    review_css = f"\n<link rel=\"stylesheet\" href=\"{asset_url('review.css')}\">" if review else ""
    card_css = f"\n<link rel=\"stylesheet\" href=\"{asset_url('card.css')}\">" if card else ""
    cite_css = f'\n<link rel="stylesheet" href="{asset_url("cite.css")}">' if page_key or cite_samples else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{html.escape(title)}</title>
{PRE_PAINT}
<style>
{theme_css}
</style>
<link rel="stylesheet" href="{asset_url('hub.css')}">{review_css}{card_css}{cite_css}
</head>
<body data-page="{html.escape(page_key)}" data-anno-mode="{html.escape(anno_mode)}" data-hub="{html.escape(identity)}"{' class="has-bar"' if bar else ''}>
<a class="skip" href="#main">Skip to content</a>
{sprite(content)}
{content}
{script_tags}
</body>
</html>"""
