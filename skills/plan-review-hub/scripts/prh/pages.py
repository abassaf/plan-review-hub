"""The views: hub index, plan page, findings audit and research doc."""
import datetime
import functools
import hashlib
import html
import json
import os
import re
import sys

from .config import CFG, _abs
from .review import DeletedTextBudget
from .frontmatter import CARD
from .loader import (audit_counts, hub_plans_dir, hub_title, hub_url, load_audits,
                     load_research_docs, plan_doc_html, plan_url, plan_version, scoped_key)
from .markdown import (CACHE_MAX, _allowed_link, heading_ids, inline_md, md_file_to_html,
                       sanitise_html, slugify)
from .mockups import render_mock_frame, render_mockups_card
from .review import (file_entries, generation as review_generation, review_status, revision_fields,
                     section as review_section, tick as review_tick)
from .shell import (PROGRESS_STATE_CHIP, STATE_UNAVAILABLE, VERDICT_CHIP, chip, crumbs, hub_crumbs,
                    icon, page_hub_id, page_shell, render_progress_card)
from .state import (_IMPLEMENTATION_STATES, get_feedback, get_progress, load_annotations,
                    load_removed, review_rev)


# ─── page renderers ────────────────────────────────────────────────────────────

# The hub index's status filters, in order. A plan is in one of them.
FILTERS = [("needs", "Needs review"), ("approved", "Approved"), ("hold", "Hold"),
           ("progress", "In progress"), ("done", "Done"), ("rejected", "Rejected")]
_VERDICT_FILTER = {"approve": "approved", "approve_with_changes": "approved",
                   "hold": "hold", "reject": "rejected"}


def _filter_of(pr, verdict):
    """Implementation progress wins over the verdict, as on the row's badge."""
    state = (pr or {}).get("state")
    if state in ("done", "done_merged"):
        return "done"
    return "progress" if state == "in_progress" else _VERDICT_FILTER.get(verdict, "needs")


def _count(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}" if n else f"No {word}s"


def _row(href, num, title, text, aside, status="", small=""):
    small = f"<small>{html.escape(small)}</small>" if small else ""
    return (f"\n<a class='card index-row' href='{html.escape(href)}' data-s='{status}'>"
            f"<span class='num'>{num}</span>"
            f"<div><h2>{html.escape(title)}{small}</h2><p>{text}</p></div>"
            f"<div class='aside'>{aside}</div></a>")


def render_index(plans, theme_css, segments=()):
    """Hub index for a level. segments=() is the root hub; a non-empty tuple
    renders that sub-hub's own isolated list."""
    progress = get_progress()
    leaves = [p for p in plans if not p.get("_is_hub")]
    subhubs = [p for p in plans if p.get("_is_hub")]
    total = len(leaves)
    this_title = hub_title(segments)

    if not plans:
        if segments:
            body = f"""
<main id='main' class='page'>
  <div class='empty-state'>
    <h2>No plans in this sub-hub</h2>
    <p>Add plan subfolders under <code>{html.escape(os.path.relpath(hub_plans_dir(segments), _abs(CFG['plansDir'])))}/</code> inside the plans directory.</p>
    <p><a href='{html.escape(hub_url(segments[:-1]))}'>&larr; Back up a level</a></p>
  </div>
</main>"""
            return page_shell(f"{this_title} — Plan Review Hub", hub_crumbs(segments), body, theme_css)
        body = """
<main id='main' class='page'>
  <div class='empty-state'>
    <h2>No plans found</h2>
    <p>Create a <code>plans/</code> directory with plan subfolders, or point the server at an existing directory:<br>
    <code>python3 scripts/serve.py --plans path/to/plans</code></p>
    <p>See <code>examples/plans/</code> for sample plans and <code>docs/plan-format.md</code> for the schema.</p>
  </div>
</main>"""
        return page_shell(CFG.get('title') or 'Plan Review Hub', crumbs(("Hub", None)), body, theme_css)

    rows = []
    reviewed = 0
    in_filter = dict.fromkeys((f for f, _ in FILTERS), 0)
    for p in plans:
        pid = p["id"]
        key = scoped_key(segments, pid)
        text = html.escape(p['tagline'] or p.get('headline') or '')

        # a sub-hub is a level, not a reviewable plan: it drills down instead
        if p.get("_is_hub"):
            n = p.get("_child_count", 0)
            sub = f"{n} sub-plan{'s' if n != 1 else ''}" if n else "empty"
            rows.append(_row(hub_url(segments + (pid,)), icon("folder"), p["title"], text,
                             f"{html.escape(sub)} &rarr;", small="sub-hub"))
            continue

        fb = get_feedback(key) or {}
        verdict = fb.get("verdict")
        reviewed += bool(verdict)

        # Badge precedence: active implementation progress > reviewer verdict >
        # leftover not_started progress entry. A seeded not_started must not hide
        # an Approve/Hold/etc. chip after feedback is submitted.
        pr = progress.get(key)
        state = (pr or {}).get("state") or "not_started"
        if pr and state in _IMPLEMENTATION_STATES:
            pcls, plabel = PROGRESS_STATE_CHIP.get(state, ("chip-none", state))
            if pr.get("label") and state not in PROGRESS_STATE_CHIP:
                plabel = pr["label"]
            ndone = len(pr.get("done", []))
            nrem = len(pr.get("remaining", []))
            sub = f"{ndone} done · {nrem} remaining" if pr.get("done") else (f"{nrem} steps" if nrem else "")
            aside_html = chip(pcls, plabel) + (f"<span>{html.escape(sub)}</span>" if sub else "")
        elif verdict:
            vcls, vlabel = VERDICT_CHIP.get(verdict, ("chip-none", verdict.replace("_", " ")))
            aside_html = chip(vcls, vlabel)
        elif pr and state != "not_started":
            pcls, plabel = PROGRESS_STATE_CHIP.get(state, ("chip-none", state))
            if pr.get("label"):
                plabel = pr["label"]
            aside_html = chip(pcls, plabel)
        else:
            aside_html = chip("chip-none", "No feedback yet")
        aside_html += f"<span>{_count(len(load_annotations(key)) + len(load_removed(key)), 'note')}</span>"

        status = _filter_of(pr, verdict)
        in_filter[status] += 1
        rows.append(_row(plan_url(segments, pid), html.escape(p['num']), p['title'], text,
                         aside_html, status, p.get('effort') or ''))

    # Audits and research docs are root-level artefacts: only surface them on the
    # root hub so sub-hub levels stay isolated to their own plans.
    audits = load_audits() if not segments else []
    audits_section = ""
    if audits:
        audit_rows = []
        for a in audits:
            fixed, bug, fine, atotal = audit_counts(a)
            audit_rows.append(_row(f"/audit/{a['id']}", icon("search"), a['title'],
                                   html.escape((a.get('summary') or '').strip()),
                                   f"{fixed} fixed · {bug} open · {atotal} scanned"))
        audits_section = "<h2 class='eyebrow section'>Findings audits</h2>" + "".join(audit_rows)

    research_docs = load_research_docs() if not segments else []
    research_section = ""
    if research_docs:
        research_section = "<h2 class='eyebrow section'>Research &amp; References</h2>" + "".join(
            _row(f"/docs/{d['id']}", icon("book"), d['title'], inline_md(d['tagline'], links=False), "reference")
            for d in research_docs)

    # the filters: one per status that can be reviewed into, and Rejected only when a plan is
    filters = "".join(
        f"<button class='filter' type='button' data-f='{f}' aria-pressed='false'>{label} <b>{in_filter[f]}</b></button>"
        for f, label in FILTERS if f != "rejected" or in_filter[f])
    controls = f"""
  <div class='prog'><progress max='{total}' value='{reviewed}' aria-label='Plans reviewed'></progress><span>{reviewed} of {total} reviewed</span></div>
  <div class='ctl'>
    <div class='filters' role='group' aria-label='Filter by status'><button class='filter' type='button' data-f='' aria-pressed='true'>All <b>{total}</b></button>{filters}</div>
    <input class='input search' type='search' placeholder='Search plans' aria-label='Search plans'>
  </div>""" if total else ""

    eyebrow = (
        f"Planning · {total} plan{'s' if total!=1 else ''}"
        + (f" · {len(subhubs)} sub-hub{'s' if len(subhubs)!=1 else ''}" if subhubs else "")
    )
    if segments:
        lead = ("This sub-hub is reviewed on its own: its plans, feedback and annotations are "
                "scoped to this level. Use the breadcrumbs to go back up.")
        up_link = f"\n    <p><a href='{html.escape(hub_url(segments[:-1]))}'>&larr; Back to {html.escape(hub_title(segments[:-1]))}</a></p>"
        how_card = ""
    else:
        lead = "Review each plan, answer the decisions, set a verdict, and submit feedback. Approved plans will be dispatched to implementation."
        up_link = ""
        how_card = """<div class='card section'>
    <h2>How this works</h2>
    <p class='muted'>
      Open a plan, read it, answer the decision questions, and submit your verdict + notes.
      Feedback is written to <code>.planning-hub/feedback/&lt;id&gt;.json</code>.
      When you are done, tell Claude <em>"read the feedback"</em> and it will: read every feedback file,
      apply your decisions, create a git worktree per approved plan on a fresh branch,
      and dispatch a dedicated subagent to each — nothing merges to <code>main</code> without you.
    </p>
  </div>
  """

    body = f"""
<main id='main' class='page'>
  <div class='hero'>
    <div class='eyebrow'>{eyebrow}</div>
    <h1 class='page-title'>{html.escape(this_title)}</h1>
    <p class='lead'>{lead}</p>{up_link}
  </div>{controls}
  <div id='list'>{''.join(rows)}</div>
  <p class='muted' id='none' role='status' hidden>No plans match.</p>
  {audits_section}
  {research_section}
  {how_card}<footer class='footer'>plan-review-hub · state in <code>.planning-hub/</code> · <a href='/feedback'>view raw feedback JSON</a></footer>
</main>"""
    trail = hub_crumbs(segments) if segments else crumbs(("Hub", None))
    shell_title = f"{this_title} — Plan Review Hub" if segments else "Plan Review Hub"
    return page_shell(shell_title, trail, body, theme_css)


def _doc_prefixes(docs):
    """{doc name: the start of its heading ids}, from its name alone, so no other doc
    moves them: "<slug>.md" keeps its slug; any other name adds "_", which no slug
    holds, and six hex of the name's sha1. Should two hashes meet, the later name
    takes -2, -3 …, so the ids stay unique."""
    out, used = {}, set()
    for name in sorted({d for d in docs if isinstance(d, str)}):
        slug = slugify(html.escape(re.sub(r"\.md$", "", name)))  # a name is text, not HTML
        digest = hashlib.sha1(name.encode("utf-8", "surrogatepass")).hexdigest()
        base = prefix = slug if name == slug + ".md" else f"{slug}_{digest[:6]}"
        n = 1
        while prefix in used:
            n += 1
            prefix = f"{base}-{n}"
        used.add(prefix)
        out[name] = prefix
    return out


def _outline(rendered, prefix):
    """_outlined, remembered only when its input, the rendered document, takes up to
    CACHE_MAX in memory. This limits what goes into the cache, not the cache's total
    size: an outlined document is larger than its input."""
    cached = sys.getsizeof(rendered) <= CACHE_MAX
    return (_outlined if cached else _outlined.__wrapped__)(rendered, prefix)


@functools.lru_cache(maxsize=256)  # rendered is usually the markdown cache's own string
def _outlined(rendered, prefix):
    """A rendered document with an id on every heading (see heading_ids), and the
    outline's links to its top two levels."""
    rendered, heads = heading_ids(rendered, prefix)
    links = "".join(f"<li><a href='#{hid}'>{text}</a></li>" for level, hid, text in heads if level < 5)
    return rendered, f"<ul class='heads'>{links}</ul>" if links else ""


# A review plan's verdicts, as a pull request names them
REVIEW_VERDICTS = [
    ("approve",              "Approve", "merge it"),
    ("approve_with_changes", "Approve with changes", "see notes"),
    ("hold",                 "Request changes", "needs work"),
    ("reject",               "Close", "do not merge"),
]


def render_plan(plan, plans, theme_css, segments=()):
    """Render a leaf plan in three zones: the outline, the documents and the review
    panel. segments is the hub path it lives under; () = root hub, which keeps the
    original bare-id state keys and /plan/<id> links."""
    pid = plan["id"]
    key = scoped_key(segments, pid)
    # taken before any document is read, so an edit made while rendering still shows
    version = plan_version(plan)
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

    # decisions: radio cards in the review panel. One whose options carry mockups
    # also gets a card in the document column, where the frames have room. The
    # decision says where they are in words: a link to the card needs an id, and
    # a fragment could match another element first.
    dec_blocks = []
    preview_cards = []
    for d in plan.get("decisions", []):
        saved = (fb.get("decisions") or {}).get(d["id"], d.get("default"))
        dec_id = html.escape(d["id"])
        d_question = html.escape(d.get("q") or d.get("question", ""))
        opts_html = []
        frames = []
        for o in d.get("options", []):
            opt_val = o.get("v") or o.get("value", "")
            checked = "checked" if saved == opt_val else ""
            rec_badge = " <span class='badge badge-info'>Recommended</span>" if o.get("recommended") else ""
            opts_html.append(
                "<label class='opt'>"
                f"<input type='radio' name='dec__{dec_id}' value='{html.escape(opt_val)}' {checked}>"
                f"<span>{html.escape(o['label'])}{rec_badge}</span></label>"
            )
            if o.get("preview"):
                frame = render_mock_frame(key, o["preview"], o.get("label", ""))
                if frame:
                    frames.append(f"<div class='mock-cell'><div class='mock-title'>{html.escape(o['label'])}</div>"
                                  f"{frame}</div>")
        mocks_at = ""
        if frames:
            mocks_at = "<div class='help-text'>Its mockups are near the top of the plan.</div>"
            preview_cards.append(f"<div class='card'><h2>{d_question}</h2>"
                                 f"<div class='mock-grid'>{''.join(frames)}</div></div>")
        # optional per-decision note, scoped to this plan's feedback under decisionNotes
        dnotes = fb.get("decisionNotes")
        dnote = dnotes.get(d["id"]) if isinstance(dnotes, dict) else None
        saved_dnote = html.escape(dnote if isinstance(dnote, str) else "")
        if saved_dnote.startswith("\n"):
            saved_dnote = "\n" + saved_dnote  # HTML consumes the first textarea newline
        dnote_ph = html.escape(d.get("notePlaceholder") or "Why this choice / notes on this decision (optional)")
        dec_blocks.append(
            f"<fieldset class='fs dec'><legend class='q'>{d_question}</legend>"
            f"<div class='help-text'>{html.escape(d.get('help',''))}</div>{mocks_at}"
            + "".join(opts_html)
            + f"<textarea class='dec-note' name='decnote__{dec_id}' rows='2' "
              f"aria-label='Note on this decision' placeholder='{dnote_ph}'>{saved_dnote}</textarea></fieldset>"
        )

    # how many decisions have an answer; hub.js keeps the count as the reviewer chooses
    ndec = len(dec_blocks)
    answered = sum(1 for d in plan.get("decisions", [])
                   if (fb.get("decisions") or {}).get(d["id"], d.get("default")) is not None)
    dec_count = (f"<p class='xs muted' id='dec-count'>{answered} of {ndec} decisions answered</p>"
                 f"<progress id='dec-bar' max='{ndec}' value='{answered}' aria-label='Decisions answered'></progress>"
                 ) if ndec else ""

    # after a submit: the next plan at this level that has no verdict yet. With none
    # waiting, hub.js says all are reviewed only once this plan's verdict is saved too.
    leaves = [p["id"] for p in plans if not p.get("_is_hub")]
    at = leaves.index(pid) if pid in leaves else 0
    waiting = next((p for p in leaves[at + 1:] + leaves[:at]
                    if not (get_feedback(scoped_key(segments, p)) or {}).get("verdict")), None)
    if waiting:
        next_plan = (f"<a class='btn btn-outline' id='next-plan' href='{html.escape(plan_url(segments, waiting))}' hidden>"
                     f"Next plan to review {icon('arrow')}</a>")
    else:
        next_plan = (f"<a class='btn btn-outline' id='next-plan' href='{html.escape(hub_url(segments))}' "
                     "data-done='All plans reviewed: back to the hub' hidden>Back to the hub</a>")

    # verdict radios; a review takes a pull request's wording, and stores the same values
    review = plan.get("kind") == "review"
    verdicts = REVIEW_VERDICTS if review else [
        ("approve",              "Approve", "build it"),
        ("approve_with_changes", "Approve with changes", "see notes"),
        ("hold",                 "Hold", "discuss first"),
        ("reject",               "Reject", "do not build"),
    ]
    saved_v = fb.get("verdict")
    generation_notice = ""
    if review:
        notice = review_status(plan, fb)["reviewRevisionNotice"]
        generation_notice = "".join(f"<input type='hidden' data-review-revision name='{name}' value='{value}'>"
                                    for name, value in revision_fields(plan).items() if value)
        generation_notice += (f"<p class='xs muted' id='review-generation-notice'{'' if notice else ' hidden'}>"
                              f"{html.escape(notice)}</p>")
    verdict_html = "".join(
        "<label class='opt'>"
        f"<input type='radio' name='verdict' value='{v}' {'checked' if saved_v==v else ''}>"
        f"<span>{lbl}<small>{sub}</small></span></label>"
        for v, lbl, sub in verdicts
    )

    # rendered docs, and the outline's entry for each
    doc_sections = []
    doc_links = []
    prefixes = _doc_prefixes(plan.get("docs", []))
    summary_path = review_generation(plan).get("summary")
    for doc_file in plan.get("docs", []):
        rendered = plan_doc_html(plan, doc_file)
        if rendered is None:
            continue
        n = len(doc_sections)
        rendered, heads = _outline(rendered, prefixes[doc_file])
        section_name = ("Branch summary" if doc_file == summary_path
                        else html.escape(doc_file.replace(".md", "").replace("-", " ").title()))
        # first doc open by default; rest collapsed
        open_attr = " open" if not doc_sections else ""
        doc_sections.append(
            f"<details class='spec-section card' id='doc-{n}'{open_attr}>"
            f"<summary>{section_name}</summary>"
            f"<div data-cite='md:{html.escape(doc_file)}'>{rendered}</div>"
            f"</details>"
        )
        doc_links.append(
            f"<li><div class='doc'><label class='tick'><input type='checkbox' value='{html.escape(doc_file)}' "
            f"data-doc='doc-{n}' aria-label='{section_name} read' autocomplete='off'></label>"
            f"<a href='#doc-{n}'>{section_name}</a></div>{heads}</li>")
    # a review's changed files, after its documents, each with two text roots of its own
    files = []
    deleted_budget = DeletedTextBudget() if review else None
    for entry in file_entries(plan) if review else ():
        n = len(doc_sections) + len(files)
        label, section_html = review_section(plan, entry, n, key, deleted_budget)
        files.append(section_html)
        doc_links.append(
            f"<li><div class='doc'><label class='tick'><input type='checkbox' value='{html.escape(review_tick(entry))}' "
            f"data-doc='doc-{n}' aria-label='{label} read' autocomplete='off'></label><a href='#doc-{n}'>{label}</a></div></li>")
    files_html = f"<div class='rfs'>{''.join(files)}</div>" if files else ""
    ndocs = len(doc_sections) + len(files)
    read_count = f"0 of {ndocs} docs read"
    docs_outline = f"""<div class='hint xs muted'><span>Plan {html.escape(plan['num'])}</span><span class='read-count'>{read_count}</span></div>
    <progress class='read-bar' max='{ndocs}' value='0' aria-label='Documents read'></progress>
    <ul>{''.join(doc_links)}</ul>
    <hr class='sep'>""" if ndocs else ""

    # status badges and metadata
    if saved_v:
        vcls, vlabel = VERDICT_CHIP.get(saved_v, ("chip-none", saved_v.replace("_", " ")))
        if review:
            vlabel = {v: label for v, label, _ in REVIEW_VERDICTS}.get(saved_v, vlabel)
        status_html = chip(vcls, vlabel)
    else:
        status_html = chip("chip-none", "No feedback yet")
    if ndocs:
        status_html += f"<span class='badge read-count'>{read_count}</span>"
    meta_items = []
    if plan.get("effort"):
        meta_items.append(f"<div class='kv'>Effort<b>{html.escape(plan['effort'])}</b></div>")
    if plan.get("risk"):
        meta_items.append(f"<div class='kv'>Risk<b>{html.escape(plan['risk'])}</b></div>")
    if plan.get("branch"):
        meta_items.append(f"<div class='kv'>Branch<b><code>{html.escape(plan['branch'])}</code></b></div>")
    meta_items.append(f"<div class='kv'>Plan ID<b><code>{html.escape(pid)}</code></b></div>")

    headline_html = ""
    if plan.get("headline"):
        headline_html = f"<div class='card'><h2>Overview</h2><div class='headline-box'>{sanitise_html(plan['headline'])}</div></div>"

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
                f"<span class='muted xs'>— {fixed} fixed · {bug} open · {atotal} scanned</span></li>"
            )
        audits_card = (
            "<div class='card'><h2>Findings audits</h2>"
            f"<ul class='md-ul'>{''.join(links)}</ul></div>"
        )

    saved_notes = html.escape(fb.get("notes", ""))
    if saved_notes.startswith("\n"):
        saved_notes = "\n" + saved_notes
    cite_state = json.dumps({k: fb[k] for k in ("citations", "citationSeq") if k in fb}).replace("<", r"\u003c")
    saved_priority = html.escape(str(fb.get("priority", "")))
    saved_assignee = html.escape(fb.get("assignee", ""))
    identity = page_hub_id()
    disabled_fields = "<fieldset class='fs' disabled style='opacity:.55;cursor:not-allowed'>"

    body = f"""
<div class='zones'>
  <nav class='outline sheet' id='outline' aria-label='Plan outline' tabindex='-1'>
    {docs_outline}
    <div class='eyebrow'>All plans</div>
    <div class='side-nav'>{''.join(nav_items)}</div>
  </nav>
  <main id='main' class='centre'>
    <div class='hero'>
      <div class='eyebrow'>Plan {html.escape(plan['num'])}</div>
      <h1 class='page-title'>{html.escape(plan['title'])}</h1>
      <p class='lead'>{html.escape(plan['tagline'])}</p>
      <div class='meta'>{status_html}</div>
      <div class='meta'>{''.join(meta_items)}</div>
    </div>
    {headline_html}
    {mockups_card}
    {''.join(preview_cards)}
    {progress_card}
    {audits_card}
    <div class='anno-content' data-srckey='{html.escape(key)}' data-srclabel='{html.escape(plan['title'])}'>{''.join(doc_sections)}</div>{files_html}
    <footer class='footer'>plan-review-hub · <a href='/'>hub</a> · <a href='/feedback'>feedback JSON</a></footer>
  </main>
  <aside class='panel sheet' id='review' aria-label='Review' tabindex='-1'>
    <input id='draftStored' name='draftStored' hidden>
    <form id='fbform' method='post'>
      <script type="application/json" id="cite-state">{cite_state}</script>
      <div class='ph'><h2>Review</h2>{dec_count}</div>
      <div class='pb'>
        <input type='hidden' name='planId' value='{html.escape(key)}'>
        <input type='hidden' id='plan-version' value='{version}'>
        <input type='hidden' name='rev' value='{rev}'>
        <input type='hidden' name='title' value='{html.escape(plan['title'])}'>
        {"" if identity else disabled_fields}
        <fieldset class='fs'><legend class='q'>Verdict</legend>
          <div class='verdict-grid'>{verdict_html}</div>{generation_notice}</fieldset>
        {''.join(dec_blocks)}
        <label class='q' for='notes'>Notes</label>
        <textarea id='notes' name='notes' placeholder='Guidance, caveats, decision rationale…'>{saved_notes}</textarea>
        <div class='field-row'>
          <label class='q'>Priority
            <input type='text' name='priority' value='{saved_priority}' placeholder='e.g. high, 1, urgent'></label>
          <label class='q'>Assignee
            <input type='text' name='assignee' value='{saved_assignee}' placeholder='e.g. alice'></label>
        </div>
        {"" if identity else "</fieldset>"}
      </div>
      <div class='pf'>
        <p class='xs muted' id='dec-warn' hidden></p>
        <button class='btn' type='submit' disabled>Submit feedback</button>
        {next_plan}
        <div id='receipt' class='receipt' role='status'>{"" if identity else STATE_UNAVAILABLE}</div>
      </div>
    </form>
  </aside>
</div>"""

    trail = (hub_crumbs(segments, leaf_label=f"Plan {plan['num']}") if segments
             else crumbs(("Hub", "/"), (f"Plan {plan['num']}", None)))
    return page_shell(f"{plan['title']} — Plan Review Hub", trail, body, theme_css, page_key=key,
                      menu=True, bar=True, review=review, hub_identity=identity,
                      card=CARD in files_html or any(CARD in s for s in doc_sections))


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
    ref_html = ""
    if ref:  # a link only for a scheme the markdown renderer allows; any other stays text
        ref_html = (f"<span class='ac-ref'><a href='{html.escape(ref)}' target='_blank' rel='noopener'>reference &#8599;</a></span>"
                    if _allowed_link(ref) else f"<span class='ac-ref'>reference: {html.escape(ref)}</span>")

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
    <span class='badge {badge_cls}'>{html.escape(str(badge_label))}</span>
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

    why_html = f"<div class='alert alert-info'>{sanitise_html(audit['why'])}</div>" if audit.get("why") else ""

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
  <div class='anno-content' data-cite='audit:{html.escape(aid)}' data-srckey='{html.escape(aid)}' data-srclabel='{html.escape(audit['title'])}'>{''.join(sections_html) or "<div class='empty-state'><h2>No findings</h2><p>This audit has no findings yet.</p></div>"}</div>
  <footer class='footer'>Generated {today} · audit <code>{html.escape(aid)}</code> · {summary}</footer>
</main>"""

    return page_shell(f"{audit['title']} — Findings audit", crumbs(("Hub", "/"), ("Audit", None)), body,
                      theme_css, page_key=aid)


def render_doc(doc, theme_css):
    rendered, heads = _outline(md_file_to_html(doc['path'], "utf-8"), slugify(html.escape(doc['id'])))
    nav = "".join(
        f"<a class='{'active' if d['id']==doc['id'] else ''}' href='/docs/{html.escape(d['id'])}'>"
        f"<span>{html.escape(d['title'])}</span></a>"
        for d in load_research_docs())
    body = f"""
<div class='zones two'>
  <nav class='outline sheet' id='outline' aria-label='Research documents' tabindex='-1'>
    <div class='eyebrow'>Research &amp; References</div>
    <div class='side-nav'>{nav}</div>
    <hr class='sep'>
    <div class='eyebrow'>On this page</div>
    {heads}
  </nav>
  <main id='main' class='centre'>
    <div class='hero'>
      <div class='eyebrow'>Reference document</div>
      <h1 class='page-title'>{html.escape(doc['title'])}</h1>
      {'<p class="lead">'+inline_md(doc['tagline'])+'</p>' if doc['tagline'] else ''}
    </div>
    <div class='prose anno-content' data-cite='research:{html.escape(doc['id'])}' data-srckey='{html.escape(doc['id'])}' data-srclabel='{html.escape(doc['title'])}'>{rendered}</div>
    <footer class='footer'>{html.escape(CFG.get('title') or 'Plan Review Hub')} · <a href='/'>hub</a></footer>
  </main>
</div>"""
    # decision: scope_pages = plus_docs; note: research docs are feedback-only (no remove)
    return page_shell(doc['title'], crumbs(("Hub", "/"), ("Research", None)), body, theme_css,
                      page_key=doc['id'], anno_mode="feedback-only", menu=True, card=CARD in rendered)
