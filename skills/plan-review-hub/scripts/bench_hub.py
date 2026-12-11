#!/usr/bin/env python3
"""Speed budgets for the hub, on a synthetic project (stdlib only, Python 3.9+).

Builds 30 plans of 5 documents (about 600 lines each), gives plan-00 a 1,000-line
diff document and 60 saved annotations, then times what a request does. Render
times are cold: the markdown and outline caches are emptied before every run. Exits 1 when a
budget is missed. Run directly or through `validate_skill.py --bench`.

A second project holds one review plan: its summary and a 1,000-line resume with
about a tenth of its lines edited. Single files are timed through the review
renderer, read from snapshots on disk: the costliest generated file of each kind that
still shows its views, files whose budget of work (prh/diff.py) runs out at each step
and so fall back to plain text (among them every input that ran long in review),
files past the 5,000-changed-line threshold, and files over the size limit, which
get only a notice. A file's budget is counted in units of work, not time, so what
each file shows is the same on every machine; the times are checked against
budgets, and the worst of each kind is printed against its target. The files
whose fallbacks cost most (one that spends the whole budget, and those that make
the largest pages) are then fetched from a server on a loopback port, with gzip
and without: a fallback's budget is for the whole request.

Pass --version to measure warm /version requests at several asset counts.
Pass --deleted to measure a review page with many deleted files.
"""
import contextlib
import gzip
import http.client
import json
import os
import random
import shutil
import statistics
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from prh import handler, markdown, pages, review  # noqa: E402
from prh.config import CFG  # noqa: E402
from prh.loader import load_plans  # noqa: E402
from prh.pages import render_index, render_plan  # noqa: E402
from prh.shell import load_theme_css  # noqa: E402
from unittest import mock

RUNS = 15
# what a single file may take, by what it shows: (the budget this script fails on, the
# target the budget of work is set for on Python 3.9), in ms
FILE_BUDGETS = {"views": (1000, 700), "fallback": (500, 350), "notice": (500, 350)}

WORDS = """the a of to and in is it that for on with as this be by not or at from plan hub page
server reviewer agent note save slow phone link request reply file folder state branch change test
budget render cache document section comment decision verdict feedback queue retry offline update
reload scroll draft token cookie header asset script style browser network connection thread timeout
every each when while before after without keeps sends shows reads writes fails passes needs waits
small large first last next same new old open closed local remote fast simple whole single""".split()


def sentence(rng, low=7, high=13):
    words = [rng.choice(WORDS) for _ in range(rng.randint(low, high))]
    return " ".join(words).capitalize() + "."


def document(rng, title, lines=600):
    """Markdown shaped like a plan document: headings, prose, lists, tables, code."""
    out = [f"# {title}", ""]
    while len(out) < lines:
        out += [f"## {sentence(rng, 3, 6)[:-1]}", ""]
        out += [sentence(rng) for _ in range(rng.randint(3, 6))] + [""]
        out += [f"- {sentence(rng)}" for _ in range(rng.randint(3, 7))] + [""]
        if rng.random() < 0.3:
            out += ["| Item | Detail |", "|---|---|"]
            out += [f"| `{rng.choice(WORDS)}` | {sentence(rng, 4, 8)} |" for _ in range(4)] + [""]
        if rng.random() < 0.3:
            out += ["```python"]
            out += [f"    {rng.choice(WORDS)} = {rng.choice(WORDS)}({rng.randint(0, 99)})" for _ in range(8)]
            out += ["```", ""]
    return "\n".join(out[:lines]) + "\n"


def diff_document(rng, lines=1000):
    body = [rng.choice(" +- ") + "    " + sentence(rng, 5, 10) for _ in range(lines)]
    return "# Code changes\n\n```diff\n" + "\n".join(body) + "\n```\n"


def resume_pair(n_lines=1000, seed=11, rate=0.08):
    """A generated ~1,000-line resume and an edited copy (bullets reworded at
    rate, inserted, deleted and moved; a table cell and a fence changed)."""
    rng = random.Random(seed)
    verbs = ["Led", "Built", "Shipped", "Designed", "Migrated", "Automated", "Mentored", "Reduced"]
    things = ["the billing platform", "a React Native app", "CI pipelines", "the data warehouse",
              "an agent orchestration layer", "on-call tooling", "the design system"]
    out = ["---", "title: Resume", "date: 2026-12-01", "tags: [resume, engineering]", "---", "",
           "# Anthony Example", "", "AI enablement specialist and full-stack developer.", ""]
    job = 0
    while len(out) < n_lines:
        job += 1
        out += ["## Role %d at Company %d" % (job, job), "",
                "Worked across product and platform teams on %s, with a focus on reliability"
                " and developer experience." % rng.choice(things), "wrapped second line of the intro.", ""]
        for _ in range(rng.randint(8, 14)):
            out.append("- %s %s for %d teams, cutting costs by %d%%." % (
                rng.choice(verbs), rng.choice(things), rng.randint(2, 40), rng.randint(5, 60)))
        out += ["", "| Year | Impact |", "| --- | --- |", "| 20%d | %d users |" % (job % 30, rng.randint(100, 9000)), ""]
        if job % 5 == 0:
            out += ["```bash", "make deploy ENV=prod", "```", ""]
    before = out[:n_lines]
    after = list(before)
    for k in range(len(after)):
        if after[k].startswith("- ") and rng.random() < rate:
            after[k] = after[k].replace("teams", "squads").replace("cutting", "trimming")
        elif after[k].startswith("| 20") and rng.random() < 0.3:
            after[k] = after[k].replace("users", "active users")
    for _ in range(10):
        k = rng.randrange(len(after))
        if after[k].startswith("- "):
            after.insert(k, "- Added a new bullet about %s." % rng.choice(things))
    for _ in range(8):
        k = rng.randrange(len(after))
        if after[k].startswith("- "):
            del after[k]
    bullets = [k for k, l in enumerate(after) if l.startswith("- ")]
    a, b = bullets[10], bullets[-10]
    after[a], after[b] = after[b], after[a]
    after = [l.replace("make deploy ENV=prod", "make deploy ENV=production") for l in after]
    return "\n".join(before) + "\n", "\n".join(after) + "\n"



def review_hub(root):
    """Write a project of one review plan under root: plans/ and state/."""
    before, after = resume_pair(rate=0.12)
    pdir = os.path.join(root, "plans", "rev")
    for rel, text in (("summary.md", "# Review summary\n\nOne file changed.\n"),
                      ("before/resume.md", before), ("after/resume.md", after)):
        os.makedirs(os.path.dirname(os.path.join(pdir, rel)), exist_ok=True)
        with open(os.path.join(pdir, rel), "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    entry = {"path": "resume.md", "status": "M", "before": "before/resume.md", "after": "after/resume.md",
             "added": 0, "removed": 0, "oldMode": "100644", "newMode": "100644", "generated": True}
    with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
        json.dump({"id": "rev", "kind": "review", "title": "Review: t3/resume", "tagline": "1 file changed.",
                   "branch": "t3/resume", "docs": ["summary.md", entry], "decisions": []}, fh)


def edited_lines(n, edit, prefix=""):
    """(before, after): n generated lines, and the same with edit(i, line) applied."""
    rng = random.Random(3)
    lines = [prefix + sentence(rng, 10, 16) for _ in range(n)]
    return "".join(l + "\n" for l in lines), "".join(edit(i, l) + "\n" for i, l in enumerate(lines))


def runs(count, size, heading):
    """count changed runs of size similar long lines, each after an unchanged heading."""
    rng = random.Random(4)
    before, after = [], []
    for r in range(count):
        before.append(heading % r)
        after.append(heading % r)
        for _ in range(size):
            line = sentence(rng, 10, 16)
            before.append("- %s\n" % line)
            after.append("- %s extra\n" % line.replace(" the ", " a "))
    return "".join(before), "".join(after)


def one_changed(items, at, changed):
    """(before, after): the items joined, and the same with item at replaced."""
    edited = list(items)
    edited[at] = changed
    return "".join(items), "".join(edited)


def single_files():
    """[(label, path, before, after, shown)]: files that show the views, files whose
    budget runs out or that are past the changed-line threshold, which fall back to
    plain text, and files over the size limit, which only get a notice. before is
    None for a new file."""
    in_runs = lambda i, l: l.replace("the", "a") + " more" if i // 50 % 2 else l
    every_other = lambda i, l: l.replace("the", "a") + " more" if i % 2 else l
    every_third = lambda i, l: l + " x" if i % 3 == 0 else l
    rng = random.Random(6)
    words = lambda n: " ".join(rng.choice(WORDS) for _ in range(n))
    paragraphs = [words(650) for _ in range(40)]
    blocks = [words(330)[:1990] for _ in range(900)]
    bullets = ["- %s\n" % words(8) for _ in range(19990)]
    nested = "".join("%s- %s\n> %s\n" % ("  " * (i % 5), words(5), words(6)) for i in range(9000))
    code = ["    %s = %s(%d)\n" % (rng.choice(WORDS), rng.choice(WORDS), i) for i in range(19999)]
    data = json.dumps({"k%d" % i: [words(3), i] for i in range(4000)}, indent=1) + "\n"
    tall = "| a | b |\n|---|---|\n" + "".join("| %s | %s |\n" % (words(3), words(4)) for _ in range(9000))
    wide = "|h" * 1000 + "|\n" + "|-" * 1000 + "|\n" + "".join(
        "|" + "|".join(str((i * 7 + j) % 1000) for j in range(1000)) + "|\n" for i in range(400))
    prose = ["".join(words(12) + "\n" for _ in range(3)) + "\n" for _ in range(3750)]
    fence = [words(6) + "\n" for _ in range(9000)]
    escaped = ["<&>" * 30 + "\n"] * 19999
    section = "## Section\n\nSame text here.\n\n- one\n- two\n- three\n\n" * 2400
    spaces = ["# a%sb\n\nc%sd\n\n" % (" " * 1900, "\t" * 1900) for _ in range(450)]
    resume = resume_pair(n_lines=4000, rate=0.15, seed=3)
    moved = ["- duplicate\n# moved %d\n" % i for i in range(1250)]
    anchors = ["# anchor %d\n" % i for i in range(2503)]
    rng56 = random.Random(56)
    entities = ["".join("".join(rng56.choices("&><", k=99)) + "\n" for _ in range(20000)) for _ in range(2)]
    controls = "".join(chr(c) for c in range(32) if c != 10) + "\x7f" + "&<>" * 10
    pictures = ["".join("".join(rng56.choices(controls, k=99)) + "\n" for _ in range(20000)) for _ in range(2)]
    letters = ["".join(rng56.choices("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ", k=79)) + "\n" for _ in range(20000)]
    ends = lambda text: "".join(l[:-4] + "!!!!\n" if i % 8 == 0 else l + "\n" for i, l in enumerate(text.split("\n")[:-1]))

    def tailed(alphabet, tail):
        # the review's slowest whole requests: two files of 20,000 random lines, each ending in tail
        rng = random.Random(5904)
        for _ in range(2):
            text = "".join("".join(rng.choices(alphabet, k=99)) + "\n" for _ in range(20000))
            yield text[:-(len(tail.encode("utf-8")) + 1)] + tail + "\n"

    every = "".join(chr(c) for c in range(32) if c not in (9, 10)) + "\x7f"
    views = [
        ("the costliest of the 64 resumes (4,000 lines, 15% of bullets edited)", "a.md") + resume,
        ("4,000 equal list items, one replaced", "a.md") + one_changed(["- item\n"] * 4000, 2000, "- changed item\n"),
        ("a 22.5 KB JSON array on one line, one value changed", "a.json",
         json.dumps(["x"] * 4500 + ["a"]) + "\n", json.dumps(["x"] * 4500 + ["b"]) + "\n"),
        ("a 35 KB paragraph on one line, its last word changed", "a.md",
         "review sample " * 2500 + "pending\n", "review sample " * 2500 + "approved\n"),
        # inline parsing: a paragraph over the cap is shown as written, not parsed
        ("two lines of 7,200 '[', a word changed in each", "a.md",
         ("[" * 7200 + " old\n\n") * 2, ("[" * 7200 + " new\n\n") * 2),
        ("a new file of three paragraphs of 7,200 '['", "a.md", None, ("[" * 7200 + "\n\n") * 3),
        ("a new file of 15,000 bullets", "a.md", None, "".join(bullets[:15000])),
        ("a new file of 18,000 lines of nested lists and quotes", "a.md", None, nested),
        ("a new file of 15,000 lines of prose", "a.md", None, "".join(prose)),
        ("a new file of a 9,000-row table", "a.md", None, tall),
        ("a new file of 2,000 lines of 180 spans of emphasis and code", "a.md", None,
         ("**a** *b* `c` " * 60 + "\n") * 2000),
        ("a new file of 900 paragraphs of 1,990 characters", "a.md", None, "\n\n".join(blocks) + "\n"),
        ("450 headings and paragraphs with runs of 1,900 spaces and tabs, one edited", "a.md")
        + one_changed(spaces, 200, "# a b\n\nc d\n\n"),
        ("19,999 code lines, 100 edited", "a.py", "".join(code),
         "".join(l[:-1] + "  # x\n" if i % 199 == 7 else l for i, l in enumerate(code))),
        ("a JSON file of 16,000 lines, 60 values changed", "a.json", data, data.replace('"the ', '"THE ', 60)),
        ("19,999 one-character lines, one changed", "a.txt") + one_changed(["a\n"] * 19999, 9999, "b\n"),
        # a changed line is stripped of its indentation once, not for each line it is weighed against
        ("a line indented by 1,999,998 spaces, against 2,500 lines", "a.py", " " * 1999998 + "x\n", "y\n" * 2500),
        ("a line indented by 666,666 em spaces, against 2,500 lines", "a.py", "\u2003" * 666666 + "x\n", "y\n" * 2500),
        ("1,250 equal bullets and 1,250 headings moved past 2,503 headings", "a.md",
         "".join(moved) + "".join(anchors), "".join(anchors) + "".join(moved)),
    ]
    spent = [  # the budget runs out: while matching, pairing, parsing, drawing or writing the HTML
        ("5,000 bullets, 2,500 edited in runs of 50", "a.md") + edited_lines(5000, in_runs, "- "),
        ("5,000 code lines, 2,500 edited in runs of 50", "a.py") + edited_lines(5000, in_runs, "    "),
        ("5,000 bullets, every other edited", "a.md") + edited_lines(5000, every_other, "- "),
        ("5,000 code lines, every other edited", "a.py") + edited_lines(5000, every_other, "    "),
        ("6,000 lines, every third edited", "a.txt") + edited_lines(6000, every_third),
        ("24 regions of 100 edited bullets", "a.md") + runs(24, 100, "## Part %d\n"),
        ("50 runs of 50 edited code lines", "a.py") + runs(50, 50, "def part_%d():\n"),
        ("40 paragraphs of 650 words, each edited", "a.md", "\n\n".join(paragraphs) + "\n",
         "\n\n".join(p.replace(" hub ", " HUB ", 30) for p in paragraphs) + "\n"),
        ("900 paragraphs of 1,990 characters, each edited", "a.md", "\n\n".join(blocks) + "\n",
         "\n\n".join(b.replace(" hub ", " HUB ", 1) + " x" for b in blocks) + "\n"),
        ("989 lines of 2,000 characters, nearly all '[', and one edited", "a.md") + one_changed(
            ["%s %d\n\n" % ("[" * 1990, i) for i in range(989)] + ["last old\n"], 989, "last new\n"),
        ("a new file of 900 lines of 1,998 characters of mixed markup", "a.md", None, ("`*[a](" * 333 + "\n\n") * 900),
        ("a 400 x 1,000 table, one cell changed", "a.md", wide.replace("|500|", "|x|", 1), wide),
        ("a new file of a 400 x 1,000 table", "a.md", None, wide),
        ("a 9,000-row table, one row added", "a.md", tall, tall.replace("|---|---|\n", "|---|---|\n| new | row |\n")),
        (BULLETS, "a.md") + one_changed(bullets, 9000, "- changed\n"),
        ("15,000 lines of prose, 200 paragraphs edited", "a.md", "".join(prose),
         "".join(p.replace("\n", " more\n", 1) if i % 19 == 5 else p for i, p in enumerate(prose))),
        ("a 9,000-line fence, 300 lines edited", "a.md", "```\n" + "".join(fence) + "```\n",
         "```\n" + "".join(l[:-1] + " x\n" if i % 30 == 9 else l for i, l in enumerate(fence)) + "```\n"),
        ("an 8-line section repeated 2,400 times, one line added", "a.md", section, section[:5000] + "extra\n" + section[5000:]),
        ("19,999 code lines of escaped characters, one changed", "a.py") + one_changed(escaped, 9999, "x\n"),
        ("a line of 2,000,000 bytes, its end changed", "a.md", "x" * 1999990 + " old\n", "x" * 1999990 + " new\n"),
        ("a line indented by 333,332 em spaces against 1,249 lines, and 3 MB of '&'", "a.py",
         "\u2003" * 333332 + "x\n" + "&" * 1000001 + "\n", "y\n" * 1249 + "&" * 1997499 + "\n"),
        # each paragraph is weighed against 180: its long word is one object, read once
        ("180 paragraphs of a 2,300-character word and two more, each edited", "a.md")
        + tuple("".join("\U00020000" * 2300 + f" steady {side}{i:03d}\n\n" for i in range(180)) for side in ("old", "new")),
        # the work and then a large fallback: the fallback's share of the budget is set aside first
        (LETTERS, "a.py", "".join(letters), ends("".join(letters))),
        (EDITED_ENTITIES, "a.py", entities[0], ends(entities[0])),
        (EDITED_CONTROLS, "a.txt", pictures[0], ends(pictures[0])),
    ]
    past = [  # past the 5,000-changed-line threshold
        ("6,000 bullets rewritten", "a.md") + edited_lines(6000, lambda i, l: l[::-1], "- "),
        ("20,000 code lines rewritten", "a.py") + edited_lines(20000, lambda i, l: l[::-1]),
        ("4,000 bullets of 50 kinds, reordered", "a.md", "".join("- l%d\n" % (i % 50) for i in range(4000)),
         "".join("- l%d\n" % (i * 3 % 50) for i in range(4000))),
        ("12,000 lines of 100 kinds, reordered", "a.txt", "".join("l%d\n" % (i % 100) for i in range(12000)),
         "".join("l%d\n" % (i * 7 % 100) for i in range(12000))),
        (ENTITIES, "a.py", entities[0], entities[1]),
        (CONTROLS, "a.txt", pictures[0], pictures[1]),
        (TAILED_ENTITIES, "a.txt") + tuple(tailed("&<>", "\U0001f600" + every)),
        (TAILED_CONTROLS, "a.txt") + tuple(tailed(every + "&<>" * 10, "\U0001f600")),
    ]
    notices = [("one line changed above 720,000 equal lines", "a.txt", "old\n" + "a\n" * 720000, "new\n" + "a\n" * 720000),
               ("1,000,000 lines changed", "a.txt", "old\n" * 1000000, "new\n" * 1000000)]
    return ([c + ("views",) for c in views] + [c + ("fallback",) for c in spent + past]
            + [c + ("notice",) for c in notices])


# Files fetched from a server too: one that spends the whole budget and then sends
# a small plain diff, and the plain diffs that make the largest pages, rewritten
# (no work is done first) and with the end of every eighth line edited (the lines
# are matched and paired, if the budget allows); the last two were the slowest
# whole requests of the second review
BULLETS = "19,990 bullets, one changed"
ENTITIES = "20,000 lines of 99 random '&', '<' and '>' rewritten (two files of 2,000,000 bytes)"
CONTROLS = "20,000 lines of 99 random control characters, '&', '<' and '>' rewritten"
EDITED_ENTITIES = "20,000 lines of 99 random '&', '<' and '>', the end of every eighth edited"
EDITED_CONTROLS = "20,000 lines of 99 random control characters, '&', '<' and '>', the end of every eighth edited"
LETTERS = "20,000 lines of 79 random letters, the end of every eighth edited"
TAILED_ENTITIES = "20,000 lines of 99 random '&', '<' and '>' rewritten, the last ending in an emoji and every control character"
TAILED_CONTROLS = "20,000 lines of 99 random control characters, '&', '<' and '>' rewritten, the last ending in an emoji"
SERVED = (BULLETS, ENTITIES, CONTROLS, EDITED_ENTITIES, EDITED_CONTROLS, LETTERS, TAILED_ENTITIES, TAILED_CONTROLS)


def cold_file(pdir, path, new=False):
    """A changed file's section body, read from its snapshots in pdir, caches emptied."""
    markdown._render_text.cache_clear()
    review._views.cache_clear()
    review._new.cache_clear()
    return review.body(pdir, {"path": path, "status": "A" if new else "M", "before": None if new else "before/" + path,
                              "after": "after/" + path}, "rev", 1)


def shows(body):
    """What a file's section shows: its views, the plain fallback or the notice."""
    if "Too large to review here" in body:
        return "notice"
    return "fallback" if "class='rs " not in body else "views"


def build_hub(root):
    """Write the synthetic project under root: plans/ and state/."""
    rng = random.Random(5)

    def write(rel, content):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)

    names = ["proposal.md", "design.md", "tasks.md", "risks.md", "notes.md"]
    for n in range(30):
        pid = f"plan-{n:02d}"
        docs = names + (["changes.md"] if n == 0 else [])
        write(f"plans/{pid}/plan.json", json.dumps({
            "num": f"{n:02d}", "title": f"Synthetic plan {n:02d}", "tagline": sentence(rng),
            "docs": docs,
            "decisions": [{"id": f"d{d}", "q": sentence(rng), "options": [
                {"v": "a", "label": sentence(rng)}, {"v": "b", "label": sentence(rng)}]}
                for d in range(2)]}))
        for name in names:
            write(f"plans/{pid}/{name}", document(rng, name[:-3].title()))
    diff = diff_document(rng)
    write("plans/plan-00/changes.md", diff)
    # notes on phrases that really are in the first document
    with open(os.path.join(root, "plans/plan-00/proposal.md"), encoding="utf-8") as fh:
        quotes = [line for line in fh.read().split("\n") if line.endswith(".") and line[0].isupper()]
    write("state/annotations/plan-00.jsonl", "".join(json.dumps({
        "id": f"fb_bench{i:02d}", "ts": "2026-01-01 00:00:00", "kind": "selection",
        "srckey": "plan-00", "srclabel": "Synthetic plan 00", "selection": quote,
        "text": sentence(rng), "gstart": None, "gend": None}) + "\n"
        for i, quote in enumerate(quotes[:60])))


def requests(root, plan, path=None):
    """{encoding: (median ms, bytes sent)} of the whole request for the review page
    of one changed file, whose snapshots are in root/plan: the page read, drawn,
    tagged, packed and sent over a loopback port, with nothing cached."""
    if path is not None:
        for name, text in (("summary.md", "# Review summary\n\nOne file changed.\n"), ("plan.json", json.dumps({
                "id": plan, "kind": "review", "title": "Review: t3/file", "docs": ["summary.md", {
                    "path": path, "status": "M", "before": "before/" + path, "after": "after/" + path}]}))):
            with open(os.path.join(root, plan, name), "w", encoding="utf-8") as fh:
                fh.write(text)
    quiet = type("Quiet", (handler.HubHandler,), {"log_message": lambda *args: None})
    sent = {}

    def fetch(encoding):
        for cache in (markdown._render_text, pages._outlined, review._views, review._new, handler._gzipped_page):
            cache.cache_clear()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)
        with contextlib.closing(conn):
            conn.request("GET", "/plan/" + plan, headers={"Accept-Encoding": encoding})
            reply = conn.getresponse()
            body = reply.read()
        assert reply.status == 200 and reply.getheader("Content-Encoding", "identity") == encoding, reply.status
        sent[encoding] = len(body)

    with handler.HubServer(("127.0.0.1", 0), quiet) as server:
        loop = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        loop.start()
        try:
            return {encoding: (median_ms(lambda: fetch(encoding), 5), sent[encoding]) for encoding in ("gzip", "identity")}
        finally:
            server.shutdown()
            loop.join()


def median_ms(fn, runs=RUNS):
    times = []
    for _ in range(runs):
        started = time.perf_counter()
        fn()
        times.append((time.perf_counter() - started) * 1000)
    return statistics.median(times)


def version_bench():
    """Warm /version over loopback, with and without a shared asset inventory."""
    quiet = type("Quiet", (handler.HubHandler,), {"log_message": lambda *args: None})
    with tempfile.TemporaryDirectory(prefix="prh-version-") as root:
        build_hub(root)
        CFG.update(plansDir=os.path.join(root, "plans"), stateDir=os.path.join(root, "state"),
                   source="generic", token=None)
        directory = os.path.join(root, "assets")
        assets = sys.modules.get("prh.hub_assets")
        now = 0
        with handler.HubServer(("127.0.0.1", 0), quiet) as server:
            loop = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            loop.start()
            conn = http.client.HTTPConnection(*server.server_address, timeout=5)

            def poll():
                conn.request("GET", "/version?plan=plan-00")
                response = conn.getresponse()
                assert response.status == 200, response.status
                response.read()
                conn.close()

            def cold_poll():
                nonlocal now
                now += 2
                poll()

            try:
                with contextlib.ExitStack() as stack:
                    cached = assets is not None and hasattr(assets, "monotonic")
                    if cached:
                        stack.enter_context(mock.patch.object(assets, "monotonic", lambda: now))
                    for count, folders in ((0, 0), (40, 0), (2000, 0), (2000, 100), (20000, 0)):
                        shutil.rmtree(directory, ignore_errors=True)
                        os.mkdir(directory)
                        for n in range(folders):
                            os.mkdir(os.path.join(directory, str(n)))
                        for n in range(count):
                            folder = os.path.join(directory, str(n % folders)) if folders else directory
                            with open(os.path.join(folder, f"{n:05d}.png"), "wb"):
                                pass
                        cold_poll()
                        warm = median_ms(poll, 51)
                        label = f"{count:5} assets, {folders:3} subfolders"
                        if cached:
                            cold = median_ms(cold_poll, 31)
                            print(f"{label}: warm {warm:.3f} ms, scan {cold - warm:.3f} ms, "
                                  f"total on expiry {cold:.3f} ms", flush=True)
                        else:
                            print(f"{label}: {warm:.3f} ms", flush=True)
            finally:
                conn.close()
                server.shutdown()
                loop.join()


def main():
    root = tempfile.mkdtemp(prefix="prh-bench-")
    try:
        build_hub(root)
        CFG.update(plansDir=os.path.join(root, "plans"), stateDir=os.path.join(root, "state"),
                   auditsDir=None, source="generic", token=None, title=None,
                   themePath="assets/themes/default.css")

        def plan_page():
            plans = load_plans()
            return render_plan(plans[0], plans, load_theme_css())

        def cold_plan_page():
            markdown._render_text.cache_clear()
            pages._outlined.cache_clear()
            plan_page()

        with open(os.path.join(root, "plans/plan-00/changes.md"), encoding="utf-8") as fh:
            diff = fh.read()
        page = plan_page().encode("utf-8")
        results = [
            ("large plan page (5 docs + 1,000-line diff), cold", median_ms(cold_plan_page), 40, "ms"),
            ("1,000-line diff document", median_ms(lambda: markdown.md_to_html(diff)), 150, "ms"),
            ("hub index, 30 plans", median_ms(lambda: render_index(load_plans(), load_theme_css())), 10, "ms"),
            ("plan-00 page, gzipped", len(gzip.compress(page, 6)) / 1024, 60, "KB"),
        ]
        warm = median_ms(plan_page)
    finally:
        shutil.rmtree(root, ignore_errors=True)

    root = tempfile.mkdtemp(prefix="prh-bench-review-")
    try:
        review_hub(root)
        CFG.update(plansDir=os.path.join(root, "plans"), stateDir=os.path.join(root, "state"))

        def cold_review_page():
            markdown._render_text.cache_clear()
            pages._outlined.cache_clear()
            review._views.cache_clear()
            plan_page()

        review_page = plan_page().encode("utf-8")
        assert "class='rv'" in review_page.decode("utf-8"), "the resume should show its views"
        results += [
            ("resume review page (1,000 lines, a tenth edited), cold", median_ms(cold_review_page), 150, "ms"),
            ("resume review page, from the cache", median_ms(plan_page), 10, "ms"),
            ("resume review page, gzipped", len(gzip.compress(review_page, 6)) / 1024, 48, "KB"),
            ("resume review page, uncompressed", len(review_page) / 1024, 400, "KB"),
        ]
    finally:
        shutil.rmtree(root, ignore_errors=True)
    worst, served, sizes, slowest = {}, {}, [], (0, "")
    root = tempfile.mkdtemp(prefix="prh-bench-files-")
    try:
        CFG.update(plansDir=root)
        files = single_files()
        for n, (label, path, before, after, shown) in enumerate(files):
            pdir = os.path.join(root, str(n))
            for side, text in (("before", before), ("after", after)):
                os.makedirs(os.path.join(pdir, side))
                if text is not None:
                    with open(os.path.join(pdir, side, path), "w", encoding="utf-8", newline="") as fh:
                        fh.write(text)
            assert shows(cold_file(pdir, path, before is None)) == shown, f"{label} should show the {shown}"
            took = median_ms(lambda: cold_file(pdir, path, before is None), 5)
            results.append((f"one file, {label} ({shown}), cold", took, FILE_BUDGETS[shown][0], "ms"))
            worst[shown] = max(worst.get(shown, (0, "")), (took, label))
            if label in SERVED:
                served[label] = n, path
        for label in SERVED:
            n, path = served[label]
            for encoding, (took, sent) in requests(root, str(n), path).items():
                results.append((f"the whole request, {encoding}: {label}", took, FILE_BUDGETS["fallback"][0], "ms"))
                slowest = max(slowest, (took, f"{label}, {encoding}"))
                sizes.append(f"{sent / 1024:,.0f} KB sent as {encoding}")
            if label in (ENTITIES, CONTROLS):  # what level 6 would have sent, for comparison
                plans = load_plans()
                large = render_plan([p for p in plans if p["id"] == str(n)][0], plans, load_theme_css()).encode()
                sizes.append(f"{len(gzip.compress(large, 6)) / 1024:,.0f} KB at gzip level 6")
    finally:
        shutil.rmtree(root, ignore_errors=True)

    print(f"Python {sys.version.split()[0]}, median of {RUNS} runs")
    missed = 0
    for label, value, budget, unit in results:
        ok = value < budget
        missed += not ok
        print(f"  {'ok  ' if ok else 'MISS'} {label}: {value:.1f} {unit} (budget {budget} {unit})")
    print(f"       large plan page from the cache: {warm:.1f} ms; uncompressed: {len(page) / 1024:.0f} KB")
    for shown, (took, label) in worst.items():
        print(f"       slowest file that shows the {shown}: {took:.1f} ms (target {FILE_BUDGETS[shown][1]} ms): {label}")
    print(f"       slowest whole request: {slowest[0]:.1f} ms (target {FILE_BUDGETS['fallback'][1]} ms): {slowest[1]}")
    print(f"       the whole requests' pages, in order: {'; '.join(sizes)}")
    return 1 if missed else 0


def deleted_bench():
    cases = (("200 Markdown files of 600 lines", 600, 0), ("200 small and three at-cap deletions", 25, 3))
    worst = 0
    for label, lines, large in cases:
        with tempfile.TemporaryDirectory(prefix="prh-bench-deleted-") as root:
            CFG.update(plansDir=root, stateDir=os.path.join(root, "state"), source="generic", token=None)
            pdir = os.path.join(root, "many")
            os.makedirs(os.path.join(pdir, "before"))
            entries = []
            rng = random.Random(5)
            at_cap = "&" * (review.MAX_BYTES - 4) + "😀"
            for n in range(200 + large):
                name = f"{n:03}.md"
                text = at_cap if n < large else document(rng, name, lines)
                rel = "before/" + name
                with open(os.path.join(pdir, rel), "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
                entries.append({"path": name, "status": "D", "before": rel, "after": None})
            with open(os.path.join(pdir, "plan.json"), "w", encoding="utf-8") as fh:
                json.dump({"id": "many", "kind": "review", "title": "Many deleted files", "docs": entries}, fh)
            results = requests(root, "many")
            print(f"Python {sys.version.split()[0]}, {label}, median of five requests")
            for encoding, (elapsed, size) in results.items():
                worst = max(worst, elapsed)
                print(f"  {encoding}: {elapsed:.1f} ms, {size:,} bytes (target 350 ms, ceiling 500 ms)")
    return int(worst > 500)


if __name__ == "__main__":
    bench = {"--version": version_bench, "--deleted": deleted_bench}.get(" ".join(sys.argv[1:]), main)
    raise SystemExit(bench())
