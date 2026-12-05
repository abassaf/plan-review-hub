"""The views: hub index, plan page, findings audit and research doc."""
import datetime
import html
import os

from .config import CFG, _abs
from .loader import (audit_counts, hub_plans_dir, hub_title, hub_url, load_audits,
                     load_research_docs, plan_doc_html, plan_url, plan_version, scoped_key)
from .markdown import inline_md, md_file_to_html
from .mockups import render_mock_frame, render_mockups_card
from .shell import (PROGRESS_STATE_CHIP, VERDICT_CHIP, chip, crumbs, hub_crumbs, page_shell,
                    render_progress_card)
from .state import _IMPLEMENTATION_STATES, get_feedback, get_progress, review_rev


# ─── page renderers ────────────────────────────────────────────────────────────

def render_index(plans, theme_css, segments=()):
    """Hub index for a level. segments=() is the root hub (unchanged flat behaviour);
    a non-empty tuple renders that sub-hub's own isolated list."""
    progress = get_progress()
    leaves = [p for p in plans if not p.get("_is_hub")]
    subhubs = [p for p in plans if p.get("_is_hub")]
    total = len(leaves)
    decided = sum(1 for p in leaves if get_feedback(scoped_key(segments, p["id"])))
    done_count = sum(1 for p in leaves
                     if (progress.get(scoped_key(segments, p["id"])) or {}).get("state") in ("done", "done_merged"))
    this_title = hub_title(segments)

    if not plans:
        if segments:
            body = f"""
<main id='main' class='page wide'>
  <div class='empty-state'>
    <h2>No plans in this sub-hub</h2>
    <p>Add plan subfolders under <code>{html.escape(os.path.relpath(hub_plans_dir(segments), _abs(CFG['plansDir'])))}/</code> inside the plans directory.</p>
    <p><a href='{html.escape(hub_url(segments[:-1]))}'>&larr; Back up a level</a></p>
  </div>
</main>"""
            return page_shell(f"{this_title} — Plan Review Hub", hub_crumbs(segments), body, theme_css)
        body = """
<main id='main' class='page wide'>
  <div class='empty-state'>
    <h2>No plans found</h2>
    <p>Create a <code>plans/</code> directory with plan subfolders, or point the server at an existing directory:<br>
    <code>python3 scripts/serve.py --plans path/to/plans</code></p>
    <p>See <code>examples/plans/</code> for sample plans and <code>docs/plan-format.md</code> for the schema.</p>
  </div>
</main>"""
        return page_shell(CFG.get('title') or 'Plan Review Hub', crumbs(("Hub", None)), body, theme_css)

    rows = []
    for p in plans:
        pid = p["id"]
        key = scoped_key(segments, pid)

        # a sub-hub is a level, not a reviewable plan: it drills down instead
        if p.get("_is_hub"):
            n = p.get("_child_count", 0)
            sub = f"{n} sub-plan{'s' if n != 1 else ''}" if n else "empty"
            rows.append(f"""
<a class='index-row' href='{html.escape(hub_url(segments + (pid,)))}'>
  <div class='num'>&#128193;</div>
  <div class='body'>
    <h3>{html.escape(p['title'])}<span style='font-size:11.5px;color:var(--ink-500);margin-left:8px'>sub-hub</span></h3>
    <p>{html.escape(p['tagline'] or p.get('headline') or '')}</p>
  </div>
  <div class='aside'><div style='font-size:11px;color:var(--ink-500)'>{html.escape(sub)} &rarr;</div></div>
</a>""")
            continue

        fb = get_feedback(key) or {}
        verdict = fb.get("verdict")
        verdict_chip_html = ""
        if verdict:
            vcls, vlabel = VERDICT_CHIP.get(verdict, ("chip-none", verdict.replace("_", " ")))
            verdict_chip_html = chip(vcls, vlabel)

        # Badge precedence: active implementation progress > reviewer verdict >
        # leftover not_started progress entry. A seeded not_started must not hide
        # an Approve/Hold/etc. chip after feedback is submitted.
        pr = progress.get(key)
        aside_html = ""
        state = (pr or {}).get("state") or "not_started"
        if pr and state in _IMPLEMENTATION_STATES:
            pcls, plabel = PROGRESS_STATE_CHIP.get(state, ("chip-none", state))
            if pr.get("label") and state not in PROGRESS_STATE_CHIP:
                plabel = pr["label"]
            ndone = len(pr.get("done", []))
            nrem = len(pr.get("remaining", []))
            sub = f"{ndone} done · {nrem} remaining" if pr.get("done") else (f"{nrem} steps" if nrem else "")
            aside_html = f"<div style='margin-bottom:5px'>{chip(pcls, plabel)}</div>"
            if sub:
                aside_html += f"<div style='font-size:11px;color:var(--ink-500)'>{html.escape(sub)}</div>"
        elif verdict:
            aside_html = verdict_chip_html
        elif pr and state != "not_started":
            pcls, plabel = PROGRESS_STATE_CHIP.get(state, ("chip-none", state))
            if pr.get("label"):
                plabel = pr["label"]
            aside_html = chip(pcls, plabel)
        else:
            aside_html = chip("chip-none", "No feedback yet")

        effort_html = f"<span style='font-size:11.5px;color:var(--ink-500);margin-left:8px'>{html.escape(p['effort'])}</span>" if p.get('effort') else ""
        rows.append(f"""
<a class='index-row' href='{html.escape(plan_url(segments, pid))}'>
  <div class='num'>{html.escape(p['num'])}</div>
  <div class='body'>
    <h3>{html.escape(p['title'])}{effort_html}</h3>
    <p>{html.escape(p['tagline'] or p.get('headline') or '')}</p>
  </div>
  <div class='aside'>{aside_html}</div>
</a>""")

    # Audits and research docs are root-level artefacts: only surface them on the
    # root hub so sub-hub levels stay isolated to their own plans.
    audits = load_audits() if not segments else []
    # only emitted when this level actually has sub-hubs, so flat renders are unchanged
    subhub_stat = (f"\n  <div class='stat'><b>{len(subhubs)}</b> "
                   f"Sub-hub{'s' if len(subhubs) != 1 else ''}</div>") if subhubs else ""
    stats_html = f"""
<div class='hub-progress'>
  <div class='stat'><b>{total}</b> Plans</div>{subhub_stat}
  <div class='stat'><b>{decided}</b> Reviewed</div>
  <div class='stat'><b>{done_count}</b> Implemented</div>
  <div class='stat'><b>{total - done_count}</b> Remaining</div>
  {f"<div class='stat'><b>{len(audits)}</b> Audits</div>" if audits else ""}
</div>"""

    audits_section = ""
    if audits:
        audit_rows = []
        for a in audits:
            fixed, bug, fine, atotal = audit_counts(a)
            sub = f"{fixed} fixed · {bug} open · {atotal} scanned"
            audit_rows.append(f"""
<a class='index-row' href='/audit/{html.escape(a['id'])}'>
  <div class='num'>&#9670;</div>
  <div class='body'>
    <h3>{html.escape(a['title'])}</h3>
    <p>{html.escape((a.get('summary') or '').strip())}</p>
  </div>
  <div class='aside'><div style='font-size:11px;color:var(--ink-500)'>{html.escape(sub)}</div></div>
</a>""")
        audits_section = (
            "<div class='eyebrow' style='margin:26px 0 4px'>Findings audits</div>"
            + "".join(audit_rows)
        )

    research_docs = load_research_docs() if not segments else []
    research_section = ""
    if research_docs:
        doc_rows = []
        for d in research_docs:
            doc_rows.append(f"""
<a class='index-row' href='/docs/{html.escape(d['id'])}'>
  <div class='num'>&#128218;</div>
  <div class='body'>
    <h3>{html.escape(d['title'])}</h3>
    <p>{inline_md(d['tagline'], links=False)}</p>
  </div>
  <div class='aside'><div style='font-size:11px;color:var(--ink-500)'>reference</div></div>
</a>""")
        research_section = (
            "<div class='eyebrow' style='margin:26px 0 4px'>Research &amp; References</div>"
            + "".join(doc_rows)
        )

    eyebrow = (
        f"Planning · {total} plan{'s' if total!=1 else ''}"
        + (f" · {len(subhubs)} sub-hub{'s' if len(subhubs)!=1 else ''}" if subhubs else "")
    )
    if segments:
        lead = ("This sub-hub is reviewed on its own: its plans, feedback and annotations are "
                "scoped to this level. Use the breadcrumbs to go back up.")
        up_link = f"\n    <p style='margin-top:10px'><a href='{html.escape(hub_url(segments[:-1]))}'>&larr; Back to {html.escape(hub_title(segments[:-1]))}</a></p>"
        how_card = ""
    else:
        lead = "Review each plan, answer the decisions, set a verdict, and submit feedback. Approved plans will be dispatched to implementation."
        up_link = ""
        # kept inline (identical bytes to the pre-nesting flat render)
        how_card = """<div class='card' style='margin-top:20px'>
    <h2>How this works</h2>
    <p style='font-size:13.5px;color:var(--ink-700)'>
      Open a plan, read it, answer the decision questions, and submit your verdict + notes.
      Feedback is written to <code>.planning-hub/feedback/&lt;id&gt;.json</code>.
      When you are done, tell Claude <em>"read the feedback"</em> and it will: read every feedback file,
      apply your decisions, create a git worktree per approved plan on a fresh branch,
      and dispatch a dedicated subagent to each — nothing merges to <code>main</code> without you.
    </p>
  </div>
  """

    body = f"""
<main id='main' class='page wide'>
  <div class='hero'>
    <div class='eyebrow'>{eyebrow}</div>
    <h1 class='page-title'>{html.escape(this_title)}</h1>
    <p class='lead'>{lead}</p>{up_link}
  </div>
  {stats_html}
  {''.join(rows)}
  {audits_section}
  {research_section}
  {how_card}<div class='footer'>plan-review-hub · state in <code>.planning-hub/</code> · <a href='/feedback'>view raw feedback JSON</a></div>
</main>"""
    trail = hub_crumbs(segments) if segments else crumbs(("Hub", None))
    shell_title = f"{this_title} — Plan Review Hub" if segments else "Plan Review Hub"
    return page_shell(shell_title, trail, body, theme_css)


def render_plan(plan, plans, theme_css, segments=()):
    """Render a leaf plan. segments is the hub path it lives under; () = root hub,
    which keeps the original bare-id state keys and /plan/<id> links."""
    pid = plan["id"]
    key = scoped_key(segments, pid)
    # taken before any document is read, so an edit made while rendering still shows
    version = plan_version(plan["_dir"])
    progress = get_progress()
    fb = get_feedback(key)
    rev = review_rev(fb)  # /submit refuses the form once another review replaces this one
    fb = fb or {}

    # side nav (siblings within this hub level only; sub-hubs link to their level)
    nav_items = []
    for p in plans:
        active = " active" if p["id"] == pid and not p.get("_is_hub") else ""
        href = hub_url(segments + (p["id"],)) if p.get("_is_hub") else plan_url(segments, p["id"])
        label = p["title"] + (" /" if p.get("_is_hub") else "")
        nav_items.append(
            f"<a class='{active}' href='{html.escape(href)}'>"
            f"<span>{html.escape(label)}</span>"
            f"<span class='n'>{html.escape(p['num'])}</span></a>"
        )

    # decision HTML
    dec_blocks = []
    for d in plan.get("decisions", []):
        saved = (fb.get("decisions") or {}).get(d["id"], d.get("default"))
        dec_id = html.escape(d["id"])
        # any option carrying a mockup turns the whole question into a visual grid
        visual = any(o.get("preview") for o in d.get("options", []))
        opts_html = []
        for o in d.get("options", []):
            opt_val = o.get("v") or o.get("value", "")
            is_sel = (saved == opt_val)
            sel_cls = " sel" if is_sel else ""
            checked = "checked" if is_sel else ""
            rec_badge = " <span style='font-size:10.5px;color:var(--green);font-weight:700'>recommended</span>" if o.get("recommended") else ""
            opt_v = html.escape(opt_val)
            opt_html = (
                f"<label class='opt{sel_cls}'>"
                f"<input type='radio' name='dec__{dec_id}' value='{opt_v}' {checked}>"
                f"<span>{html.escape(o['label'])}{rec_badge}</span></label>"
            )
            if visual:
                frame = render_mock_frame(key, o["preview"], o.get("label", "")) if o.get("preview") else ""
                opt_html = f"<div class='mock-cell'>{opt_html}{frame}</div>"
            opts_html.append(opt_html)
        if visual:
            opts_html = [f"<div class='mock-grid'>{''.join(opts_html)}</div>"]
        d_question = d.get("q") or d.get("question", "")
        # optional per-decision note, scoped to this plan's feedback under decisionNotes
        dnotes = fb.get("decisionNotes")
        dnote = dnotes.get(d["id"]) if isinstance(dnotes, dict) else None
        saved_dnote = html.escape(dnote if isinstance(dnote, str) else "")
        dnote_ph = html.escape(d.get("notePlaceholder") or "Why this choice / notes on this decision (optional)")
        dec_blocks.append(
            f"<label class='q'>{html.escape(d_question)}</label>"
            f"<div class='help-text'>{html.escape(d.get('help',''))}</div>"
            + "".join(opts_html)
            + f"<textarea class='dec-note' name='decnote__{dec_id}' rows='2' "
              f"placeholder='{dnote_ph}'>{saved_dnote}</textarea>"
        )

    # verdict radios
    verdicts = [
        ("approve",              "Approve — build it"),
        ("approve_with_changes", "Approve with changes (see notes)"),
        ("hold",                 "Hold — discuss first"),
        ("reject",               "Reject — do not build"),
    ]
    saved_v = fb.get("verdict")
    verdict_html = "".join(
        f"<label class='opt{' sel' if saved_v==v else ''}'>"
        f"<input type='radio' name='verdict' value='{v}' {'checked' if saved_v==v else ''}>"
        f"<span>{html.escape(lbl)}</span></label>"
        for v, lbl in verdicts
    )

    # rendered docs
    doc_sections = []
    for doc_file in plan.get("docs", []):
        rendered = plan_doc_html(plan, doc_file)
        if rendered is None:
            continue
        section_name = doc_file.replace(".md", "").replace("-", " ").title()
        # first doc open by default; rest collapsed
        open_attr = " open" if not doc_sections else ""
        doc_sections.append(
            f"<details class='spec-section card'{open_attr}>"
            f"<summary>{html.escape(section_name)}</summary>"
            f"<div style='margin-top:12px'>{rendered}</div>"
            f"</details>"
        )

    # metadata chips
    meta_items = []
    if plan.get("effort"):
        meta_items.append(f"<div class='kv'>Effort<b>{html.escape(plan['effort'])}</b></div>")
    if plan.get("risk"):
        meta_items.append(f"<div class='kv'>Risk<b>{html.escape(plan['risk'])}</b></div>")
    if plan.get("branch"):
        meta_items.append(f"<div class='kv'>Branch<b><code>{html.escape(plan['branch'])}</code></b></div>")
    meta_items.append(f"<div class='kv'>Plan ID<b><code>{html.escape(pid)}</code></b></div>")
    meta_html = f"<div class='meta'>{''.join(meta_items)}</div>" if meta_items else ""

    headline_html = ""
    if plan.get("headline"):
        headline_html = f"<div class='card'><h2>Overview</h2><div class='headline-box'>{plan['headline']}</div></div>"

    progress_card = render_progress_card(key, progress)
    mockups_card = render_mockups_card(key, plan.get("mockups"))

    # audits linked to this plan (root-level artefacts, as on the index)
    linked_audits = [a for a in load_audits() if a.get("planId") == pid] if not segments else []
    audits_card = ""
    if linked_audits:
        links = []
        for a in linked_audits:
            fixed, bug, fine, atotal = audit_counts(a)
            links.append(
                f"<li><a href='/audit/{html.escape(a['id'])}'>{html.escape(a['title'])}</a> "
                f"<span style='color:var(--ink-500);font-size:12px'>— {fixed} fixed · {bug} open · {atotal} scanned</span></li>"
            )
        audits_card = (
            "<div class='card'><h2>Findings audits</h2>"
            f"<ul class='md-ul'>{''.join(links)}</ul></div>"
        )

    saved_notes = html.escape(fb.get("notes", ""))
    saved_priority = html.escape(str(fb.get("priority", "")))
    saved_assignee = html.escape(fb.get("assignee", ""))

    body = f"""
<main id='main' class='page wide'>
  <div class='hero'>
    <div class='eyebrow'>Plan {html.escape(plan['num'])}</div>
    <h1 class='page-title'>{html.escape(plan['title'])}</h1>
    <p class='lead'>{html.escape(plan['tagline'])}</p>
    {meta_html}
  </div>
  <div class='two-col'>
    <div class='main-col'>
      {headline_html}
      {mockups_card}
      {progress_card}
      {audits_card}
      <div class='anno-content' data-srckey='{html.escape(key)}' data-srclabel='{html.escape(plan['title'])}'>{''.join(doc_sections)}</div>
      <div class='card fb'>
        <h2>Your feedback</h2>
        <form id='fbform' method='post'>
          <input type='hidden' name='planId' value='{html.escape(key)}'>
          <input type='hidden' id='plan-version' value='{version}'>
          <input type='hidden' name='rev' value='{rev}'>
          <input type='hidden' name='title' value='{html.escape(plan['title'])}'>
          <label class='q'>Verdict</label>
          <div class='verdict-grid'>{verdict_html}</div>
          {''.join(dec_blocks)}
          <label class='q' style='margin-top:18px'>Notes</label>
          <textarea name='notes' placeholder='Guidance, caveats, decision rationale…'>{saved_notes}</textarea>
          <div class='field-row'>
            <div>
              <div class='field-label'>Priority</div>
              <input type='text' name='priority' value='{saved_priority}' placeholder='e.g. high, 1, urgent'>
            </div>
            <div>
              <div class='field-label'>Assignee</div>
              <input type='text' name='assignee' value='{saved_assignee}' placeholder='e.g. alice'>
            </div>
          </div>
          <div style='margin-top:16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap'>
            <button class='btn' type='submit' disabled>Submit feedback</button>
            <a class='btn btn-ghost' href='/'>All plans</a>
          </div>
          <div id='receipt' class='receipt'></div>
        </form>
      </div>
    </div>
    <div class='sticky-side'>
      <div class='card'>
        <h2 style='font-size:13px;margin-bottom:8px'>All plans</h2>
        <div class='side-nav'>{''.join(nav_items)}</div>
      </div>
    </div>
  </div>
  <div class='footer'>plan-review-hub · <a href='/'>hub</a> · <a href='/feedback'>feedback JSON</a></div>
</main>"""

    trail = (hub_crumbs(segments, leaf_label=f"Plan {plan['num']}") if segments
             else crumbs(("Hub", "/"), (f"Plan {plan['num']}", None)))
    return page_shell(f"{plan['title']} — Plan Review Hub", trail, body, theme_css, page_key=key)


AUDIT_BADGE = {
    "fixed": ("badge-fixed", "Fixed"),
    "bug":   ("badge-bug",   "Bug"),
    "fine":  ("badge-fine",  "Fine"),
}


AUDIT_SECTIONS = [
    ("fixed", "&#9989; Fixed"),
    ("bug",   "&#9888;&#65039; Needs fixing"),
    ("fine",  "&#128064; Reviewed &mdash; confirmed fine"),
]


def _render_diff_lines(lines, default_kind):
    """Render code lines for one diff pane. A line is a string (uses default_kind)
    or a dict {"text":..., "kind": "removed"|"added"|"neutral"}."""
    out = []
    for ln in lines or []:
        if isinstance(ln, dict):
            text = ln.get("text", "")
            kind = ln.get("kind", default_kind)
        else:
            text, kind = ln, default_kind
        if kind not in ("removed", "added", "neutral"):
            kind = default_kind
        out.append(f"<span class='line line-{kind}'>{html.escape(text)}</span>")
    return "".join(out) or "<span class='line line-neutral'></span>"


def _render_finding(f):
    status = f.get("status", "bug")
    badge_cls, badge_label = AUDIT_BADGE.get(status, ("badge-bug", status))
    file_html = html.escape(f.get("file", "(unknown file)"))
    line_html = f"<span class='ac-line'>line {html.escape(str(f.get('line')))}</span>" if f.get("line") is not None else ""
    ref = f.get("ref")
    ref_html = f"<span class='ac-ref'><a href='{html.escape(ref)}' target='_blank' rel='noopener'>reference &#8599;</a></span>" if ref else ""

    before_html = _render_diff_lines(f.get("before"), "removed")
    after_html = _render_diff_lines(f.get("after"), "added")

    # verdict pill: explicit text wins, else derived from status (+ commit)
    if status == "fixed":
        commit = f.get("commit")
        vtext = f.get("verdict") or (f"Fixed in {commit}" if commit else "Fixed")
        vcls = "verdict-fixed"
    elif status == "fine":
        vtext = f.get("verdict") or "No change needed"
        vcls = "verdict-fine"
    else:
        vtext = f.get("verdict") or "To fix"
        vcls = "verdict-todo"

    explanation = html.escape(f.get("explanation", ""))
    return f"""
<div class='audit-card'>
  <div class='ac-head'>
    <span class='badge {badge_cls}'>{badge_label}</span>
    <span class='ac-file'>{file_html}</span>
    {line_html}
    {ref_html}
  </div>
  <div class='diff-wrap'>
    <div class='diff-pane'><h4>Before</h4><pre>{before_html}</pre></div>
    <div class='diff-pane'><h4>After</h4><pre>{after_html}</pre></div>
  </div>
  <div class='audit-explain'>
    <span class='text'>{explanation}</span>
    <span class='verdict {vcls}'>{html.escape(vtext)}</span>
  </div>
</div>"""


def render_audit(audit, theme_css):
    aid = audit["id"]
    fixed, bug, fine, total = audit_counts(audit)

    pattern = audit.get("pattern") or {}
    pat_html = ""
    if pattern.get("buggy") or pattern.get("correct"):
        parts = []
        if pattern.get("buggy"):
            parts.append(f"buggy <code>{html.escape(pattern['buggy'])}</code>")
        if pattern.get("correct"):
            parts.append(f"correct <code>{html.escape(pattern['correct'])}</code>")
        pat_html = " &rarr; ".join(parts)

    why_html = f"<div class='why-box'>{audit['why']}</div>" if audit.get("why") else ""

    stats_html = f"""
<div class='audit-stats'>
  <div class='stat stat-fixed'><b>{fixed}</b><span>Fixed</span></div>
  <div class='stat stat-bug'><b>{bug}</b><span>Needs fixing</span></div>
  <div class='stat stat-total'><b>{total}</b><span>Total scanned</span></div>
</div>"""

    # group findings into sections by status, preserving file order within each
    by_status = {"fixed": [], "bug": [], "fine": []}
    for f in audit.get("findings", []):
        by_status.get(f.get("status", "bug"), by_status["bug"]).append(f)

    sections_html = []
    for status, label in AUDIT_SECTIONS:
        items = by_status.get(status, [])
        if not items:
            continue
        cards = "".join(_render_finding(f) for f in items)
        sections_html.append(
            f"<div class='audit-section-title'>{label} <span class='n'>{len(items)}</span></div>{cards}"
        )

    today = datetime.date.today().isoformat()
    summary = html.escape(audit.get("summary", "")) or f"{fixed} fixed · {bug} open · {total} scanned"

    plan_link = ""
    if audit.get("planId"):
        plan_link = f"<div class='kv'>Plan<b><a href='/plan/{html.escape(audit['planId'])}'>{html.escape(audit['planId'])}</a></b></div>"

    body = f"""
<main id='main' class='page wide'>
  <div class='hero'>
    <div class='eyebrow'>Findings audit</div>
    <h1 class='page-title'>{html.escape(audit['title'])}</h1>
    {f"<p class='lead'>{pat_html}</p>" if pat_html else ""}
    <div class='meta'>
      <div class='kv'>Audit ID<b><code>{html.escape(aid)}</code></b></div>
      {plan_link}
    </div>
  </div>
  {stats_html}
  {why_html}
  <div class='anno-content' data-srckey='{html.escape(aid)}' data-srclabel='{html.escape(audit['title'])}'>{''.join(sections_html) or "<div class='empty-state'><h2>No findings</h2><p>This audit has no findings yet.</p></div>"}</div>
  <div class='footer'>Generated {today} · audit <code>{html.escape(aid)}</code> · {summary}</div>
</main>"""

    return page_shell(f"{audit['title']} — Findings audit", crumbs(("Hub", "/"), ("Audit", None)), body,
                      theme_css, page_key=aid)


def render_doc(doc, theme_css):
    body = f"""
<main id='main' class='page wide'>
  <div class='with-sidebar'>
    <div class='sidebar'>
      <div class='eyebrow' style='margin-bottom:8px'>Research &amp; References</div>
{''.join(
    f"<a class='{'active' if d['id']==doc['id'] else ''}' href='/docs/{html.escape(d['id'])}'>"
    f"<span>{html.escape(d['title'])}</span></a>"
    for d in load_research_docs()
)}
    </div>
    <div class='main-col'>
      <div class='eyebrow'>Reference document</div>
      <h1 class='page-title'>{html.escape(doc['title'])}</h1>
      {'<p class="lead">'+inline_md(doc['tagline'])+'</p>' if doc['tagline'] else ''}
      <div class='card' style='margin-top:16px'>
        <div class='prose anno-content' data-srckey='{html.escape(doc['id'])}' data-srclabel='{html.escape(doc['title'])}'>{md_file_to_html(doc['path'], "utf-8")}</div>
      </div>
    </div>
  </div>
  <div class='footer'>{html.escape(CFG.get('title') or 'Plan Review Hub')} · <a href='/'>hub</a></div>
</main>"""
    # decision: scope_pages = plus_docs; note: research docs are feedback-only (no remove)
    return page_shell(doc['title'], crumbs(("Hub", "/"), ("Research", None)), body, theme_css,
                      page_key=doc['id'], anno_mode="feedback-only")
