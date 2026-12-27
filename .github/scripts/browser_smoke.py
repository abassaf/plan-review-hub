"""CI only: load the hub's pages in Chromium and WebKit. Each must show its own heading,
hub pages must run hub.js, and any console error, page error or failed request fails.
Review pages check their views; one is read 360 px wide, where no text may clip.
A page that loads with a 200, still reads and fails one of those content checks prints
"PAGE-FAIL <browser> <path> <check>".

--stub serves empty 200s instead, the control: --check-stub FILE then passes only when that
run's output holds that line, once, for every page in both browsers. The run's exit status
says nothing there, as a browser that cannot start or dies on the way fails too.

Then the same plans are read from a hub on main's renderer and one on head's, at three widths
(#47). --mutant NAME makes one of MUTANTS in head's copy and runs only that comparison;
it exits 2 when the comparison finishes and reports problems.
--check-mutant NAME FILE passes only when its output fails each check the mutant targets.

Needs Playwright for Python, which never ships with the skill."""
import collections
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

SKILL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "skills", "plan-review-hub")
SCRIPTS = os.path.join(SKILL, "scripts")
sys.path.insert(0, SCRIPTS)
import bench_hub  # noqa: E402  (builds the synthetic bench project)


def serve(plans, state, *extra, scripts=SCRIPTS, log=None):
    """A hub on 127.0.0.1 and a free port; (process, base URL)."""
    log = log or state + ".log"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PLAN_HUB_")}
    with open(log, "w") as out:  # the child's own handle: reading never moves its offset
        proc = subprocess.Popen([sys.executable, "-u", os.path.join(scripts, "serve.py"),
                                 "--host=127.0.0.1", "--port=0", "--plans=" + plans,
                                 "--state=" + state, *extra], stdout=out, stderr=subprocess.STDOUT, env=env)
    deadline = time.time() + 10
    while time.time() < deadline:
        with open(log) as f:
            output = f.read()
        found = re.search(r"running on 127\.0\.0\.1:(\d+)\n", output)
        if found:
            return proc, "http://127.0.0.1:%s" % found.group(1)
        time.sleep(0.05)
    proc.kill()
    sys.exit("hub did not start:\n" + output)


def stub():
    """A stand-in that answers every request with an empty 200."""
    class Empty(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Empty)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return [], "http://127.0.0.1:%d" % server.server_address[1]


# colouring a diff fence leaves its text, which notes are anchored to, as the server sent it
SAME_TEXT = """async () => {
  const text = d => JSON.stringify([...d.querySelectorAll('pre.diff, .anno-content')].map(e => e.textContent));
  const sent = new DOMParser().parseFromString(await (await fetch(location.href)).text(), 'text/html');
  return !sent.querySelector('pre.diff') || text(sent) === text(document);
}"""


# hunk counts and an indented fence, which only hub.js reads: each line's element and sign
DIFFS = """```diff
--- a/x
+++ b/x
@@ -1,2 +1,2 @@
 same
--- sample
+++ sample
@@
--- gone
diff --git a/y b/y
--- a/y
```

  ```diff
  @@ -1 +1 @@
  -prior
  +after
  ```
"""
SIGNS = """ && [...document.querySelectorAll('pre.diff code>*')].map(
  l => l.nodeName[0] + l.firstChild.textContent.trim()).join() === 'S,S,S,S,D-,I+,S,D-,S,S,S,D-,I+'"""


# a review plan read on a phone: a long word in a paragraph, a table cell and a list item,
# a long path, and a long code line, which scrolls in its own box
LONG = "w" * 300
WRAP_TITLE = "Wrap cases " + "W" * 45
WRAP = {"before/docs/%s.md" % ("n" * 150): "# Wrap\n\nKeep the old word here.\n\n| Name | Value |\n|---|---|\n| a | x |\n\n- item\n",
        "after/docs/%s.md" % ("n" * 150): "# Wrap\n\nKeep the new word here %s.\n\n| Name | Value |\n|---|---|\n| a | %s |\n\n- item %s\n" % (LONG, LONG, LONG),
        "before/c.py": "a = 1\n", "after/c.py": "a = '%s'\n" % ("z" * 400)}
PHONE = {"width": 360, "height": 740}
FITS_PHONE = " && document.documentElement.scrollWidth === 360"
# in each view, no text box (the outline's included) is wider than its box and the page
# does not scroll sideways;
# Before (checked last) keeps its deleted words struck through, on a tint
WRAPS = """ && (() => {
  const fits = e => e.scrollWidth <= e.clientWidth, bad = [];
  for (const v of ['c', 's', 'a', 'b']) {
    document.querySelectorAll('.rv input.v' + v).forEach(r => { r.checked = true; });
    if (!fits(document.documentElement)) bad.push(v + ' page');
    if (!fits(document.getElementById('outline'))) bad.push(v + ' outline');
    document.querySelectorAll('.rf, .rf>summary, .rf .rd:not(.code), .rf .rd:not(.code)>.rs').forEach(
      e => fits(e) || bad.push(v + ' ' + e.className));
    const code = document.querySelector('.rd.code');
    if (v !== 'b' && (fits(code) || getComputedStyle(code).overflowX !== 'auto'))
      bad.push(v + ' code cannot scroll');
    if (v === 's' && code.querySelector('.rb').getBoundingClientRect().bottom >
        code.querySelector('.ra').getBoundingClientRect().top)
      bad.push('code sides did not stack');
  }
  const del = getComputedStyle(document.querySelector('.rs.rb del'));
  return !bad.length && del.textDecorationLine.includes('line-through') && del.backgroundColor !== 'rgba(0, 0, 0, 0)';
})()"""


def wrap_plan(plans):
    """The phone page's review plan, at plans/wrap."""
    path = "docs/%s.md" % ("n" * 150)
    docs = [{"path": p, "before": "before/" + p, "after": "after/" + p} for p in (path, "c.py")]
    for rel, text in list(WRAP.items()) + [("plan.json", json.dumps({"kind": "review", "title": WRAP_TITLE,
                                                                  "tagline": "Branch " + "s" * 60, "docs": docs}))]:
        os.makedirs(os.path.dirname(os.path.join(plans, "wrap", rel)), exist_ok=True)
        with open(os.path.join(plans, "wrap", rel), "w", encoding="utf-8") as f:
            f.write(text)


def _again(then):
    """Clicks the outline's link to doc-1 again, with a listener that runs then in a task the
    click queues; window.kept says, 100 ms on, whether doc-1's summary was left unfocused."""
    return ("(window.kept = false, (a => (a.addEventListener('click', () => setTimeout(() => { " + then + "; "
            "setTimeout(() => window.kept = document.activeElement !== document.querySelector('#doc-1>summary'), 100); }), "
            "{once: true}), a.click(), true))(document.querySelector('.outline a[href=\"#doc-1\"]')))")


# choosing a document in the outline opens it and gives its summary the keyboard focus, but
# not once the page has moved focus, or the address, on
FOCUS = (""" && (window.chose ||= (document.querySelector('.outline a[href="#doc-1"]').click(), true))
  && (window.focused ||= document.querySelector('#doc-1').open
      && document.activeElement === document.querySelector('#doc-1>summary'))"""
         " && (window.moved ||= " + _again("document.querySelector('#doc-0>summary').focus()") + ")"
         " && (window.left ||= window.kept)"
         " && (window.went ||= " + _again("location.hash = '#doc-0'") + ") && window.kept")


BROWSERS = ("chromium", "webkit")


def pages_for(base, bench):
    """url, the heading only that page has, and what hub.js does there once it has run,
    for the examples hub at base and the bench hub at bench."""
    ran = "!!document.querySelector('input[name=theme]').onchange"
    read = ran + " && /docs read/.test(document.querySelector('.read-count').textContent)"
    # review.css hides the before text in Changes, the view a review page opens on
    review = (" && document.querySelector('.rv input.vc').checked"
              " && getComputedStyle(document.querySelector('.rs.rb')).display === 'none'"
              " && getComputedStyle(document.querySelector('.rs.ra')).display !== 'none'")
    # (the style guide's sample opens with "--- a/…", a file header that is no removed line)
    coloured = (" && !!document.querySelector('pre.diff ins') && !!document.querySelector('pre.diff del b')"
                " && !document.querySelector('pre.diff del').textContent.startsWith('--- ')")
    return [(base + "/", "Plan Review Hub", ran), (base + "/plan/api-versioning", "API versioning strategy", read + FOCUS),
            (base + "/plan/dark-mode", "Dark mode support", read),
            (base + "/audit/operator-precedence-sweep", "Operator-precedence guard", ran),
            (base + "/_styleguide", "Style guide", ran + coloured),
            (base + "/mock/dark-mode/-/mockups/toggle-navbar.html", "Dashboard", None),
            (bench + "/", "Plan Review Hub", ran + FITS_PHONE), (bench + "/plan/plan-00", "Synthetic plan 00", read + coloured),
            (bench + "/plan/diffs", "Diff cases", read + SIGNS),
            (bench + "/plan/rev", "Review: t3/resume", ran + review),
            (bench + "/plan/wrap", WRAP_TITLE, ran + WRAPS)]


STUB_BENCH = "/bench"  # one stub stands in for both hubs, so each page keeps its own path


def page_fail(browser, url, check):
    return "PAGE-FAIL %s %s %s" % (browser, urllib.parse.urlsplit(url).path, check)


def expected_from_stub():
    """What a --stub run must report: every page, in both browsers, has no heading."""
    return [page_fail(b, url, "heading") for b in BROWSERS for url, _, _ in pages_for("", STUB_BENCH)]


def check_output(output, expected):
    """What is wrong with a run's PAGE-FAIL lines: each expected one must appear once,
    and no other."""
    got = collections.Counter(line for line in output.splitlines() if line.startswith("PAGE-FAIL "))
    want = collections.Counter(expected)
    return (["missing: " + line for line in (want - got).elements()]
            + ["not expected: " + line for line in (got - want).elements()])


# ─── #47: a page from head keeps main's text ─────────────────────────────────
# Notes are anchored to a document's text. A hub on main's renderer (c4d3993's, from its byte
# copy in testdata) and one on head's serve the same plans and one state folder. Each pass,
# one browser at one width, reads a plan of its own, so its notes start from none.
WIDTHS = (320, 360, 1280)
NEST = {"plain.md": "# Plain\n\nA paragraph of words.\n\n- one\n- two\n\nA paragraph of words, again.\n"}  # each compared plan's documents
NOTES = [("paragraph of", "words")]  # a note from the first `from` to the end of the first `to` after it
LATER = [("paragraph of", "words", 1)]  # (from, to, n): a note as NOTES's, but from the nth `from`, counted from 0
CHECKS = {}  # name: JS that holds on every load of a head page
STEADY = {}  # name: JS whose value is the same on every load of a head page, before notes and after
MUTANTS = {}  # name: (file in the skill, its text, the replacement, the checks it must fail)
# a selection saved where its text first occurs: drawn where it was saved, so only the offsets the
# test asked for show that the second "paragraph of words" note is in the wrong place
MUTANTS["firstsave"] = ("assets/hub.js", "  const text = textOf(c).substring(a, b);\n",
                        "  const text = textOf(c).substring(a, b);\n  a = textOf(c).indexOf(text), b = a + text.length;\n",
                        ["notes"])

READY = "!!document.querySelector('input[name=theme]').onchange"
OPEN = "document.querySelectorAll('details').forEach(d => { d.open = true; })"
TEXT = "[...document.querySelectorAll('[data-srckey]')].map(e => e.textContent)"
# selects [from, to) of the documents' text, with a range as a reader's would be, and saves it
SAVE = """([from, to]) => {
  // This comparison pins the legacy matcher and the saved flat offsets.
  if (typeof annoWire !== 'undefined') annoWire = undefined;
  const c = document.querySelector('.anno-content'), walk = document.createTreeWalker(c, NodeFilter.SHOW_TEXT);
  const r = document.createRange();
  for (let pos = 0, n, started = false; (n = walk.nextNode()); pos += n.nodeValue.length) {
    if (!started && from < pos + n.nodeValue.length) r.setStart(n, from - pos), started = true;
    if (to <= pos + n.nodeValue.length) { r.setEnd(n, to - pos); break; }
  }
  getSelection().removeAllRanges();
  getSelection().addRange(r);
  document.body.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
  document.querySelector('#keep-pop .kp-feedback').click();
}"""
SAVED = "!document.querySelector('[data-sync]')"
# each note is drawn over exactly its saved text, at the offset the test asked for: not at another
# place that holds the same text, as the server's own offset would allow. And it can be seen.
RESTORED = """async ([page, asked]) => {
  const items = (await (await fetch('/anno-feedback?page=' + encodeURIComponent(page))).json()).items || [];
  const c = document.querySelector('.anno-content'), bad = [], want = asked.map(([at, text]) => at + ' ' + text);
  if (items.length !== asked.length) bad.push(items.length + ' notes saved, not ' + asked.length);
  for (const it of items) {
    const spans = [...document.querySelectorAll('span.anno[data-anno-id="' + CSS.escape(it.id) + '"]')];
    const text = spans.map(s => s.textContent).join(''), before = document.createRange();
    const seen = s => getComputedStyle(s).visibility !== 'hidden'
      && [...s.getClientRects()].some(b => b.width > 0 && b.height > 0);
    if (!spans.length || text !== it.selection) { bad.push('not drawn over its text: ' + JSON.stringify(it.selection)); continue; }
    if (spans.some(s => s.textContent.trim() && !seen(s))) bad.push('not seen: ' + JSON.stringify(it.selection));
    before.setStart(c, 0), before.setEndBefore(spans[0]);
    const drawn = (before.toString().length + text.length - text.trimStart().length) + ' ' + text.trim();
    const k = want.indexOf(drawn);
    if (k < 0) bad.push('drawn where none was asked for: ' + JSON.stringify(drawn));
    else want.splice(k, 1);
  }
  return bad.concat(want.map(w => 'not drawn where asked: ' + JSON.stringify(w)));
}"""


# Nested lists and start numbers: #47's deep, mixed and wide cases. Each run nests only while its
# quotes and levels come to at most 8, and only while each numbered list ends by 99.
QUOTED = lambda n, text: "\n".join("> " * n + line for line in text.splitlines())  # noqa: E731
STAIRS = lambda levels, word: "\n".join("  " * k + "- %s %d" % (word, k) for k in range(levels))  # noqa: E731
NEST["lists.md"] = "\n\n".join([
    "# Lists", "- step 0\n  - step 1\n    1. step 2\n       - step 3\n         3. step 4\n            - step 5\n"
    "              - step 6\n                - step 7", STAIRS(9, "flat"), QUOTED(14, STAIRS(8, "quoted")),
    QUOTED(6, "- six quotes\n  3. three\n  4. four"), QUOTED(7, "- seven quotes\n  3. three"),
    "98. top ninety-eight\n99. top ninety-nine", "- x\n  98. ninety-eight\n  99. ninety-nine",
    "1. top\n  - child\n" * 100, "- digits\n  \u06600\uff17. seven\n  8. eight",
    "- an image\n![alt](/hub-assets/deep.svg?inline)\n  \u0667. after it", "![figure](/hub-assets/deep.svg?inline)"])
NEST_ASSETS = {"deep.svg": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">' + "<g>" * 40
               + '<rect width="10" height="10"/>' + "</g>" * 40 + "</svg>"}
NOTES += [("step 1", "step 2"), ("step 3", "step 6"), ("ninety-eight", "ninety-nine"), ("seven", "eight")]
# every marker of a numbered list (as wide as its number and ". ") sits 8 px inside the box
# that clips it, the document's <details>
CHECKS["markers"] = """(() => {
  const ctx = document.createElement('canvas').getContext('2d');
  return [...document.querySelectorAll('.anno-content ol')].every(ol => {
    const clip = ol.closest('details'), edge = clip.getBoundingClientRect().left + clip.clientLeft;
    return [...ol.querySelectorAll(':scope>li')].every((li, k) => {  // a note's span may sit between two
      const s = getComputedStyle(li);
      ctx.font = s.fontStyle + ' ' + s.fontWeight + ' ' + s.fontSize + ' ' + s.fontFamily;
      return li.getBoundingClientRect().left - ctx.measureText((ol.start + k) + '. ').width >= edge + 8;
    });
  });
})()"""
# no nested item sits under more than 8 lists and quotes
CHECKS["cap"] = """[...document.querySelectorAll('.anno-content li')].every(li => {
  let lists = 0, quotes = 0;
  for (let e = li.parentElement; !e.matches('.anno-content'); e = e.parentElement)
    e.matches('ul, ol') ? lists++ : e.matches('blockquote') && quotes++;
  return lists < 2 || lists + quotes <= 8;
})"""
MUTANTS["nocap"] = ("scripts/prh/markdown.py", "    if deepest > room:\n        return entries\n", "", ["cap"])
MUTANTS["no99"] = ("scripts/prh/markdown.py", "first + lst[2] - 1 > 99:", "first + lst[2] - 1 > 10 ** 9:", ["markers"])


def nest_fail(browser, width, check):
    return "PAGE-FAIL %s /plan/nest@%d %s" % (browser, width, check)


def expected_from_mutant(name):
    """What a --mutant run must report: each check it targets fails at every width, in both browsers."""
    return [nest_fail(b, w, c) for b in BROWSERS for w in WIDTHS for c in MUTANTS[name][3]]


def skill_copy(dest, edits):
    """A copy of the skill, with each (file, text, replacement) made; its scripts folder. A text
    that is not there exactly once stops the run, so a mutant can never quietly test nothing."""
    shutil.copytree(SKILL, dest, ignore=shutil.ignore_patterns("__pycache__", "examples"))
    for rel, old, new in edits:
        with open(os.path.join(dest, rel), encoding="utf-8") as f:
            text = f.read()
        if text.count(old) != 1:
            sys.exit("%s holds %r %d times, not once" % (rel, old, text.count(old)))
        with open(os.path.join(dest, rel), "w", encoding="utf-8") as f:
            f.write(text.replace(old, new))
    return os.path.join(dest, "scripts")


def nest_hubs(work, mutant):
    """Main's hub and head's (with the mutant made, if any), over one plan per pass."""
    plans = os.path.join(work, "nest", "plans")
    for browser in BROWSERS:
        for width in WIDTHS:
            docs = dict(NEST, **{"plan.json": json.dumps({"title": "Nest", "docs": list(NEST)})})
            for name, text in docs.items():
                os.makedirs(os.path.join(plans, "nest-%s-%d" % (browser, width)), exist_ok=True)
                with open(os.path.join(plans, "nest-%s-%d" % (browser, width), name), "w", encoding="utf-8") as f:
                    f.write(text)
    os.makedirs(os.path.join(work, "nest", "assets"))
    for name, text in NEST_ASSETS.items():
        with open(os.path.join(work, "nest", "assets", name), "w", encoding="utf-8") as f:
            f.write(text)
    main = skill_copy(os.path.join(work, "main-skill"), [])
    shutil.copyfile(os.path.join(SCRIPTS, "testdata", "markdown_c4d3993.py"), os.path.join(main, "prh", "markdown.py"))
    head = skill_copy(os.path.join(work, "head-skill"), [MUTANTS[mutant][:3]]) if mutant else SCRIPTS
    state = os.path.join(work, "nest", "state")
    return [serve(plans, state, scripts=s, log=os.path.join(work, n + ".log")) for n, s in (("main", main), ("head", head))]


# The frontmatter card: main's text, every character of it visible, one field a line. Notes sit
# inside it, on a key, entering it, leaving it, crossing it, and after it on the second "repeat".
# The notes that enter it start in a document of the card's own, so this block needs no other.
NEST["lead.md"] = "Words just before the card.\n"
NEST["card.md"] = ('---\ntitle: "Baton: a relay"\ndate: "2026-06-19"\ntags: ["a a", "b"]\nrepo: plan-review-hub\n'
                   "---\n# Field note\n\nA repeat, then another repeat.\n")
NOTES += [("Baton", "relay"), ("title:", "title:"), ("before the card", "date:"), ("plan-review-hub", "Field note"),
          ("before the card", "Field"), ("relay", "tags:"), ("another |repeat", "repeat")]
# each key starts a line of its own at the card's left edge, below the one before
CHECKS["card"] = """[...document.querySelectorAll('.fm')].every(p => {
  const left = p.getBoundingClientRect().left + p.clientLeft + parseFloat(getComputedStyle(p).paddingLeft);
  return [...p.querySelectorAll('.fm-k')].every((k, n, keys) => {
    const r = k.getBoundingClientRect();
    return r.width > 0 && Math.abs(r.left - left) < 1 && (!n || r.top > keys[n - 1].getBoundingClientRect().bottom - 1);
  });
}) && !!document.querySelector('.fm')"""
# where each key and value sits in the card: notes drawn over them never move one
STEADY["fields"] = """[...document.querySelectorAll('.fm-k, .fm-v')].map(e => {
  const r = e.getBoundingClientRect(), p = e.closest('.fm').getBoundingClientRect();
  return r.width || r.height ? [Math.round(r.left - p.left), Math.round(r.top - p.top)] : null;  // no box: hidden
})"""
MUTANTS["cardtext"] = ("scripts/prh/markdown.py", 'frontmatter.spans(fields, " <br>")', 'frontmatter.spans(fields, "<br>")',
                       ["text", "notes"])
MUTANTS["cardhide"] = ("assets/card.css", ".fm-hr{display:none}", ".fm-hr,.fm-k{display:none}", ["notes", "card"])
MUTANTS["cardmove"] = ("assets/card.css", ".fm{padding", ".fm{display:grid;grid-template-columns:auto 1fr;padding",
                       ["fields", "card"])
# Sol's two documents (#61, cycle 1): after a card, an unclosed fence keeps its last empty line,
# so a note on the second "same needle", in later.md, stays there on both pages
NEST["fence.md"] = "---\ntitle: x\n---\n```\nsame needle\n\n"
NEST["later.md"] = "same needle\n"
LATER += [("same needle", "needle", 1)]
MUTANTS["cardjoin"] = ("scripts/prh/markdown.py", "text[len(prefix):])", '"\\n".join(lines[end + 1:]))',
                       ["text", "notes"])
# the same two, rendered uncached as text with hub assets is (Sol, #61 cycle 2), and a control
# that rejoins the text after the card on that branch alone
NEST["assets.md"] = "---\ntitle: /hub-assets/name\n---\n```\nsame needle\n\n"
NEST["after.md"] = "same needle\n"
LATER += [("same needle", "needle", 3)]
MUTANTS["cardjoinassets"] = ("scripts/prh/markdown.py", "        return _with_card(card, md_to_html(rest))\n",
                             '        return _with_card(card, md_to_html("\\n".join(rest.splitlines())))\n', ["text", "notes"])


def compare(browser, name, main_base, head_base, say):
    """At each width: main's page and head's hold the same text; notes saved on each are drawn
    on both where they were asked for, and seen; and the checks hold on every load of head's."""
    from playwright.sync_api import Error
    for width in WIDTHS:
        failed = set()

        def fail(check, why, width=width, failed=failed):
            say("%s at %d px: %s" % (check, width, why))
            if check not in failed:
                failed.add(check)
                print(nest_fail(name, width, check), flush=True)

        pid = "nest-%s-%d" % (name, width)
        main, head = (browser.new_page(viewport={"width": width, "height": 800}) for _ in "mh")
        for page in (main, head):
            page.on("pageerror", lambda e: say("page error: %s" % e))
            page.on("console", lambda m: m.type == "error" and say("console error: " + m.text))
        steady = {}

        def load(page, url):
            page.goto(url)
            page.wait_for_function(READY, timeout=5000)
            page.evaluate(OPEN)

        def look():  # the checks, on head's page as it now is
            for check, script in CHECKS.items():
                if not head.evaluate(script):
                    fail(check, "does not hold")
            for check, script in STEADY.items():
                value = head.evaluate(script)
                if steady.setdefault(check, value) != value:
                    fail(check, "moved: %s, then %s" % (steady[check], value))

        def save(page, text, at, to):  # selects [at, to) on page and saves it; [where its text starts, its text]
            note = text[at:to]
            page.evaluate(SAVE, [at, to])
            page.wait_for_function(SAVED, timeout=5000)
            return [at + len(note) - len(note.lstrip()), note.strip()]

        def notes(page):  # saves each note of NOTES and LATER on page; what save returns for each
            text, asked = page.evaluate(TEXT)[0], []
            for start, end in NOTES:  # a "|" in start marks where the note starts, if not at its start
                at = text.index(start.replace("|", "")) + max(start.find("|"), 0)
                to = text.index(end, at) + len(end)
                asked.append(save(page, text, at, to))
            for start, end, nth in LATER:
                at = -1
                for _ in range(nth + 1):
                    at = text.index(start, at + 1)
                asked.append(save(page, text, at, text.index(end, at) + len(end)))
            return asked

        def restored(asked):  # on both pages, main's and head's
            for page, which in ((main, "main"), (head, "head")):
                load(page, page.url)
                try:
                    page.wait_for_function("n => document.querySelectorAll('span.anno').length >= n", arg=len(asked), timeout=5000)
                except Error:
                    pass  # RESTORED says which notes were not drawn
                for why in page.evaluate(RESTORED, [pid, asked]):
                    fail("notes", "on %s's page, %s" % (which, why))
            look()

        try:
            load(head, head_base + "/plan/" + pid)
            look()
            load(main, main_base + "/plan/" + pid)
            if main.evaluate(TEXT) != head.evaluate(TEXT):
                fail("text", "head's text is not main's")
            asked = notes(main)  # offsets from main's page
            restored(asked)
            asked += notes(head)
            look()
            restored(asked)
        except (Error, ValueError) as exc:
            fail("run", str(exc).splitlines()[0])
        print("FAIL" if failed else "ok", "%s /plan/nest@%d" % (name, width), flush=True)
        main.close()
        head.close()


def outline_click(browser, name, url, say):
    """With every document open, read from the top after the hub's own Reload, so that most have not been
    on screen yet: the first click on the outline's last document stops at that document."""
    page = browser.new_page(viewport=PHONE)
    page.goto(url)
    for link in page.query_selector_all(".outline a[href^='#doc-']"):
        link.evaluate("a => a.click()")
        page.wait_for_timeout(120)
    page.evaluate("scrollTo(0, 0)")
    page.wait_for_timeout(120)
    page.add_init_script("""(() => {
      const select = document.querySelectorAll;
      window.reloadSectionScans = 0;
      document.querySelectorAll = function (selector) {
        if (selector === '.spec-section') window.reloadSectionScans++;
        return select.call(this, selector);
      };
    })()""")
    with page.expect_navigation():
        page.evaluate("() => { setTimeout(reload); }")
    scans = page.evaluate("() => window.reloadSectionScans")
    if scans != 1:
        say("Reload scanned the document sections %s times; expected once" % scans)
    off = page.evaluate("""async () => {
      const wait = () => new Promise(done => setTimeout(done, 500));
      await wait();  // Reload puts the page back in its place for 300 ms after load
      [...document.querySelectorAll('.outline a[href^="#doc-"]')].at(-1).click();
      await wait();
      const docs = [...document.querySelectorAll('.spec-section')], to = docs.at(-1);
      return docs.every(d => d.open) ? to.getBoundingClientRect().top - parseFloat(getComputedStyle(to).scrollMarginTop) : 'a document is closed';
    }""")
    if off == "a document is closed" or abs(off) > 2:
        say("the first click on the outline's last document stopped short of it: %s" % off)
    print("%s %s outline click, off by %s" % (name, url, off), flush=True)
    page.close()


def main():
    if sys.argv[1:2] == ["--check-stub"]:
        with open(sys.argv[2], encoding="utf-8") as f:
            wrong = check_output(f.read(), expected_from_stub())
        print("\n".join(wrong) or "the control holds: every stub page failed its heading check in both browsers")
        return 1 if wrong else 0
    if sys.argv[1:2] == ["--list-mutants"]:
        print(" ".join(MUTANTS))
        return 0
    if sys.argv[1:2] == ["--check-mutant"]:
        with open(sys.argv[3], encoding="utf-8") as f:
            wrong = check_output(f.read(), expected_from_mutant(sys.argv[2]))
        print("\n".join(wrong) or "the control holds: mutant %s failed its checks at every width" % sys.argv[2])
        return 1 if wrong else 0
    from playwright.sync_api import Error, TimeoutError as WaitedTooLong, sync_playwright
    work = tempfile.mkdtemp(prefix="prh-browser-")
    examples = os.path.join(SKILL, "examples")
    mutant = sys.argv[2] if sys.argv[1:2] == ["--mutant"] else None
    if mutant:
        hubs, base, bench = [], None, None
    elif "--stub" in sys.argv:
        hubs, base = stub()
        bench = base + STUB_BENCH
    else:
        bench_hub.build_hub(os.path.join(work, "bench"))
        bench_hub.review_hub(os.path.join(work, "bench"))
        wrap_plan(os.path.join(work, "bench", "plans"))
        plan = os.path.join(work, "bench", "plans", "diffs")
        os.mkdir(plan)
        for name, text in (("plan.json", '{"title": "Diff cases", "docs": ["a.md"]}'), ("a.md", DIFFS)):
            with open(os.path.join(plan, name), "w") as f:
                f.write(text)
        hubs = [serve(os.path.join(examples, "plans"), os.path.join(work, "state"),
                      "--audits=" + os.path.join(examples, "audits")),
                serve(os.path.join(work, "bench", "plans"), os.path.join(work, "bench", "state"))]
        (_, base), (_, bench) = hubs
    pages = pages_for(base, bench) if not mutant else []
    nest = nest_hubs(work, mutant) if "--stub" not in sys.argv else []
    hubs += nest
    problems = []
    wait = 1000 if "--stub" in sys.argv else 5000  # an empty page never gains its heading: do not wait long for it
    with sync_playwright() as p:
        for kind in (getattr(p, name) for name in BROWSERS):
            browser = kind.launch()
            if nest:
                compare(browser, kind.name, nest[0][1], nest[1][1],
                        lambda what, w=kind.name + " /plan/nest": problems.append("%s: %s" % (w, what)))
            if pages and nest:
                outline_click(browser, kind.name, bench + "/plan/plan-00",
                              lambda what, w=kind.name + " /plan/plan-00": problems.append("%s: %s" % (w, what)))
            for url, heading, script in pages:
                phone = url in (bench + "/", bench + "/plan/wrap")
                page = browser.new_page(**({"viewport": PHONE} if phone else {}))
                where = "%s %s" % (kind.name, url)
                say = lambda what, w=where: problems.append("%s: %s" % (w, what))
                page.on("console", lambda m: m.type == "error" and say("console error: " + m.text))
                page.on("pageerror", lambda e: say("page error: %s" % e))
                page.on("requestfailed", lambda r: say("request failed: %s %s" % (r.url, r.failure)))
                page.on("response", lambda r: r.status >= 400 and say("HTTP %d for %s" % (r.status, r.url)))
                response = check = None  # the content check under way, once the page has loaded

                def failed():
                    try:
                        if response.status == 200:
                            page.content()  # a crashed page or lost browser raises: no line
                            print(page_fail(kind.name, url, check), flush=True)
                    except Error as exc:
                        say(str(exc).splitlines()[0])

                try:
                    response = page.goto(url, wait_until="load")
                    check = "heading"
                    page.get_by_role("heading", level=1, name=heading).wait_for(timeout=wait)
                    if script:
                        check = "script"
                        page.wait_for_function(script, timeout=5000)
                        check = "same-text"
                        if not page.evaluate(SAME_TEXT):
                            say("a diff fence's text is not what the server sent")
                            failed()
                except Error as exc:
                    say(str(exc).splitlines()[0])
                    if check and isinstance(exc, WaitedTooLong):  # the check itself ran out
                        failed()
                print("ok" if not any(x.startswith(where + ":") for x in problems) else "FAIL", where)
                page.close()
            browser.close()
    for proc, _ in hubs:
        proc.kill()
    print("\n".join(problems) or "every page rendered, with no console errors or failed requests")
    if problems:
        return 2 if mutant else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
