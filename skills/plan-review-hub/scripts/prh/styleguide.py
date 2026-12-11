"""/_styleguide: every component from assets/hub.css, in the light and the dark theme."""
from .shell import ICONS, crumbs, icon, page_shell

TOKENS = ("background", "foreground", "card", "popover", "primary", "primary-foreground",
          "secondary", "muted", "muted-foreground", "border", "input", "ring",
          "success", "success-soft", "warning", "warning-soft",
          "destructive", "destructive-soft", "info", "info-soft")


def _part(title, body):
    return f"<h3 class='md-h'>{title}</h3>{body}"


def _components(theme):
    """One copy of every component. theme keeps the radio group names apart."""
    swatches = "".join(
        f"<div class='kv'>--{t}<b style='height:24px;border-radius:4px;border:1px solid var(--border);"
        f"background:var(--{t})'></b></div>" for t in TOKENS)
    icons = "".join(f"<span class='badge'>{icon(name)}{name}</span> " for name in ICONS)
    return "".join((
        _part("Tokens", f"<div class='meta'>{swatches}</div>"),
        _part("Button", f"""<p>
  <button class='btn' type='button'>Primary</button>
  <button class='btn btn-secondary' type='button'>Secondary</button>
  <button class='btn btn-outline' type='button'>Outline</button>
  <button class='btn btn-ghost' type='button'>Ghost</button>
  <button class='btn btn-destructive' type='button'>Destructive</button>
  <button class='btn btn-outline btn-icon' type='button' aria-label='Search'>{icon('search')}</button>
  <button class='btn btn-sm' type='button'>Small</button>
  <button class='btn' type='button' disabled>Disabled</button>
  <a class='btn btn-outline' href='#main'>Link {icon('arrow')}</a></p>"""),
        _part("Badge", """<p>
  <span class='badge'>Default</span> <span class='badge badge-success'>Success</span>
  <span class='badge badge-warning'>Warning</span> <span class='badge badge-destructive'>Destructive</span>
  <span class='badge badge-info'>Info</span></p>"""),
        _part("Card", """<div class='card'><h2>Card title</h2>
  <p class='muted'>A card groups related content on the card surface.</p></div>"""),
        _part("Alert", f"""<div class='alert'>A note on the muted surface.</div>
<div class='alert alert-info'>{icon('info')} Information.</div>
<div class='alert alert-success'>{icon('check')} Saved.</div>
<div class='alert alert-warning'>{icon('alert')} 2 decisions unanswered. You can still submit.</div>
<div class='alert alert-destructive'>{icon('alert')} Not saved: the hub is unreachable.</div>"""),
        _part("Input", f"""<p><label class='q' for='sg-text-{theme}'>Text input</label>
  <input class='input' id='sg-text-{theme}' type='text' placeholder='Placeholder'></p>
<p><label class='q' for='sg-area-{theme}'>Textarea</label>
  <textarea id='sg-area-{theme}' placeholder='Notes'></textarea></p>"""),
        _part("Radio card", f"""<fieldset class='fs'><legend class='q'>Verdict</legend><div class='verdict-grid'>
  <label class='opt'><input type='radio' name='sg-verdict-{theme}' checked><span>Approve<small>build it</small></span></label>
  <label class='opt'><input type='radio' name='sg-verdict-{theme}'><span>Hold<small>discuss first</small></span></label>
</div></fieldset>
<fieldset class='fs todo'><legend class='q'>An unanswered decision</legend>
  <label class='opt'><input type='radio' name='sg-dec-{theme}'><span>One option <span class='badge badge-info'>Recommended</span></span></label>
  <label class='opt'><input type='radio' name='sg-dec-{theme}'><span>The other option</span></label>
</fieldset>"""),
        _part("Segmented control", f"""<div class='seg' role='radiogroup' aria-label='Example'>
  <label><input type='radio' name='sg-seg-{theme}' checked><span>Day</span></label>
  <label><input type='radio' name='sg-seg-{theme}'><span>Week</span></label>
  <label><input type='radio' name='sg-seg-{theme}'><span>Month</span></label></div>"""),
        _part("Tabs", """<div class='tabs'><button class='tab on' type='button'>Feedback <span class='badge'>2</span></button>
  <button class='tab' type='button'>Removed <span class='badge'>0</span></button></div>"""),
        _part("Heading link", f"<h4 class='md-h' id='sg-{theme}--rollout-plan' tabindex='-1'>Rollout plan</h4>"
                              f"<p><a href='#sg-{theme}--rollout-plan'>Link to this section</a></p>"),
        _part("Progress", "<div class='prog'><progress max='6' value='4' aria-label='Example progress'></progress>"
                          "<span>4 of 6 reviewed</span></div>"),
        _part("Breadcrumb", f"<nav class='breadcrumb' aria-label='Example breadcrumb'>"
                            f"{crumbs(('Hub', '#main'), ('Sub-hub', '#main'), ('Plan 02', None))}</nav>"),
        _part("Kbd", "<p><kbd>j</kbd> <kbd>k</kbd> headings &nbsp; <kbd>[</kbd> <kbd>]</kbd> plans &nbsp; <kbd>?</kbd> help</p>"),
        _part("Popover", f"""<div class='popover' style='max-width:280px;padding:8px'>
  <textarea placeholder='Feedback...' aria-label='Example comment'></textarea>
  <div class='kp-row'><button class='btn btn-sm' type='button'>{icon('check')}Comment</button>
  <button class='btn btn-sm btn-destructive' type='button'>{icon('x')}Cut</button></div></div>"""),
        _part("Tooltip", "<p><span class='tooltip' style='display:inline-block'>"
                         "<span class='anno-tip-kind'>Feedback</span>Who owns the audit?</span></p>"),
        _part("Selection actions", """<div class='cite-toolbar' role='toolbar' aria-label='Example selection actions'>
  <button class='btn btn-sm btn-ghost' type='button'>Comment</button>
  <button class='btn btn-sm btn-ghost' type='button'>Cite</button>
  <button class='btn btn-sm btn-ghost cite-cut' type='button'>Cut</button>
  <button class='btn btn-sm btn-ghost' type='button'>Copy link</button></div>"""),
        _part("Inline citation", """<span class='cite-chip'><button class='cite-chip-button' type='button'>
  Proposal › Rollout · “Keep the original setting for the first release.”</button></span>"""),
        _part("Toast", """<div class='popover toast' role='status' style='max-width:420px'><span>This plan was updated by the agent</span>
  <span class='spacer'><button class='btn btn-sm' type='button'>Reload</button>
  <button class='btn btn-sm btn-outline' type='button'>Later</button></span>
  <small>Reload keeps your scroll position.</small></div>"""),
        _part("Sheet", f"""<div class='card' style='padding:0;overflow:hidden;max-width:420px'>
  <div class='sheet-head'><strong>Notes</strong>
  <button class='btn btn-ghost btn-icon' type='button' aria-label='Close'>{icon('x')}</button></div>
  <div class='anno-pane'><div class='fb-item'><div class='fi-top'><span class='fi-src'>Dark mode support</span></div>
  <div class='fi-sel'>Token audit</div><div class='fi-note'>Who owns the audit?</div></div>
  <div class='fb-item' data-sync='failed'><div class='fi-sel'>FOUC prevention</div>
  <div class='anno-why'>Not saved: the hub is unreachable</div></div></div></div>
<p class='muted xs'>On a small screen a sheet rises from the bottom bar; on a wide one the notes sheet opens at the side.</p>"""),
        _part("Separator and skeleton", "<hr class='sep'><div class='skeleton' style='width:60%'></div>"
                                        "<div class='skeleton' style='width:40%'></div>"),
        _part("Prose", """<div class='prose'><p>Body text with <code>inline code</code>, a <a href='#main'>link</a>,
  <span class='anno anno-fb'>a comment highlight</span> and <span class='anno anno-cut'>a cut</span>.</p>
<blockquote class='md-quote'><p>A quotation.</p></blockquote>
<table class='md-table'><thead><tr><th>Token</th><th>Use</th></tr></thead>
<tbody><tr><td><code>--ring</code></td><td>Focus outline</td></tr></tbody></table>
<pre class='code-block'><code>def reading_width(viewport):
    return min(viewport - 32, 72 * 8)</code></pre></div>"""),
        _part("Diff", "<pre class='code-block diff' data-names='0 1'><code>--- a/width.py\n+++ b/width.py\n@@ -1,2 +1,2 @@\n"
                      " def reading_width(viewport):\n-    return viewport\n+    return min(viewport - 32, 576)</code></pre>"),
        _part("Icons", f"<p>{icons}</p>"),
    ))


def render_styleguide(theme_css):
    panes = "".join(
        f"<section class='card' data-theme='{theme}' style='background:var(--background);color:var(--foreground)'>"
        f"<h2>{theme.title()}</h2>{_components(theme)}</section>" for theme in ("light", "dark"))
    body = f"""
<main id='main' class='page wide'>
  <div class='hero'>
    <div class='eyebrow'>Design system</div>
    <h1 class='page-title'>Style guide</h1>
    <p class='lead'>Every component in <code>assets/hub.css</code>, drawn with the theme's tokens in light and in dark.
    A theme with one palette shows the same colours twice.</p>
  </div>
  <div class='sg'>{panes}</div>
</main>"""
    return page_shell("Style guide", crumbs(("Hub", "/"), ("Style guide", None)), body, theme_css,
                      cite_samples=True)
