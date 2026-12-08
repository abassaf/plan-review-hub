#!/usr/bin/env python3
"""Speed budgets for the hub, on a synthetic project (stdlib only, Python 3.9+).

Builds 30 plans of 5 documents (about 600 lines each), gives plan-00 a 1,000-line
diff document and 60 saved annotations, then times what a request does. Render
times are cold: the markdown and outline caches are emptied before every run. Exits 1 when a
budget is missed. Run directly or through `validate_skill.py --bench`.

A second project holds one review plan: its summary and a 1,000-line resume with
about a tenth of its lines edited. Single files are timed through the review
renderer, read from snapshots on disk: files at the 5,000-changed-line threshold,
files that spend the matching meter or the inline-parsing budget (among them inputs
that ran for seconds in review cycles 1 and 2), files past the threshold or the
meter's fallback stage, and files over the size limit, which get only a notice.
"""
import gzip
import json
import os
import random
import shutil
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from prh import markdown, pages, review  # noqa: E402
from prh.config import CFG  # noqa: E402
from prh.loader import load_plans  # noqa: E402
from prh.pages import render_index, render_plan  # noqa: E402
from prh.shell import load_theme_css  # noqa: E402

RUNS = 15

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
    """({label: (path, before, after)}, ...) for files that show the views (at the
    threshold, spending the meter, or costly to parse as inline markdown), files past
    the threshold or the meter's fallback stage, which fall back, and files over the
    size limit, which only get a notice."""
    in_runs = lambda i, l: l.replace("the", "a") + " more" if i // 50 % 2 else l
    every_other = lambda i, l: l.replace("the", "a") + " more" if i % 2 else l
    rng = random.Random(6)
    paragraphs = [" ".join(rng.choice(WORDS) for _ in range(650)) for _ in range(40)]
    views = {"5,000 bullets, 2,500 edited in runs of 50": ("a.md",) + edited_lines(5000, in_runs, "- "),
             "5,000 code lines, 2,500 edited in runs of 50": ("a.py",) + edited_lines(5000, in_runs, "    "),
             "24 regions of 100 edited bullets": ("a.md",) + runs(24, 100, "## Part %d\n"),
             "50 runs of 50 edited code lines": ("a.py",) + runs(50, 50, "def part_%d():\n"),
             "4,000 equal list items, one replaced": ("a.md",) + one_changed(["- item\n"] * 4000, 2000,
                                                                             "- changed item\n"),
             "a 22.5 KB JSON array on one line, one value changed": (
                 "a.json", json.dumps(["x"] * 4500 + ["a"]) + "\n", json.dumps(["x"] * 4500 + ["b"]) + "\n"),
             "a 35 KB paragraph on one line, its last word changed": (
                 "a.md", "review sample " * 2500 + "pending\n", "review sample " * 2500 + "approved\n"),
             "40 paragraphs of 650 words, each edited": (
                 "a.md", "\n\n".join(paragraphs) + "\n",
                 "\n\n".join(p.replace(" hub ", " HUB ", 30) for p in paragraphs) + "\n"),
             # inline parsing: these paragraphs are over the cap; 989 under it spend the budget
             "two lines of 7,200 '[', a word changed in each": (
                 "a.md", ("[" * 7200 + " old\n\n") * 2, ("[" * 7200 + " new\n\n") * 2),
             "989 lines of 2,000 characters, nearly all '[', and one edited": ("a.md",) + one_changed(
                 ["%s %d\n\n" % ("[" * 1990, i) for i in range(989)] + ["last old\n"], 989, "last new\n")}
    fallbacks = {"6,000 bullets rewritten": ("a.md",) + edited_lines(6000, lambda i, l: l[::-1], "- "),
                 "20,000 code lines rewritten": ("a.py",) + edited_lines(20000, lambda i, l: l[::-1]),
                 "5,000 bullets, every other edited (meter)": ("a.md",) + edited_lines(5000, every_other, "- "),
                 "5,000 code lines, every other edited (meter)": ("a.py",) + edited_lines(5000, every_other, "    "),
                 "4,000 bullets of 50 kinds, reordered (meter)": (
                     "a.md", "".join("- l%d\n" % (i % 50) for i in range(4000)),
                     "".join("- l%d\n" % (i * 3 % 50) for i in range(4000))),
                 "12,000 lines of 100 kinds, reordered (meter)": (
                     "a.txt", "".join("l%d\n" % (i % 100) for i in range(12000)),
                     "".join("l%d\n" % (i * 7 % 100) for i in range(12000)))}
    notices = {"one line changed above 720,000 equal lines": ("a.txt", "old\n" + "a\n" * 720000,
                                                               "new\n" + "a\n" * 720000),
               "1,000,000 lines changed": ("a.txt", "old\n" * 1000000, "new\n" * 1000000)}
    return views, fallbacks, notices


def cold_file(pdir, path):
    """A changed file's section body, read from its snapshots in pdir, caches emptied."""
    markdown._render_text.cache_clear()
    review._views.cache_clear()
    return review.body(pdir, {"path": path, "status": "M", "before": "before/" + path,
                              "after": "after/" + path}, "rev", 1)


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


def median_ms(fn, runs=RUNS):
    times = []
    for _ in range(runs):
        started = time.perf_counter()
        fn()
        times.append((time.perf_counter() - started) * 1000)
    return statistics.median(times)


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
    views, fallbacks, notices = single_files()
    marks = {"views": "class='rv'", "fallback": "plain unified diff", "notice": "Too large to review here"}
    root = tempfile.mkdtemp(prefix="prh-bench-files-")
    try:
        CFG.update(plansDir=root)
        for n, (label, (path, before, after), budget, shown) in enumerate(
                [(k, v, 1000, "views") for k, v in views.items()] + [(k, v, 500, "fallback") for k, v in fallbacks.items()]
                + [(k, v, 500, "notice") for k, v in notices.items()]):
            pdir = os.path.join(root, str(n))
            for side, text in (("before", before), ("after", after)):
                os.makedirs(os.path.join(pdir, side))
                with open(os.path.join(pdir, side, path), "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
            assert marks[shown] in cold_file(pdir, path), f"{label} should show the {shown}"
            results.append((f"one file, {label} ({shown}), cold", median_ms(lambda: cold_file(pdir, path), 5),
                            budget, "ms"))
    finally:
        shutil.rmtree(root, ignore_errors=True)

    print(f"Python {sys.version.split()[0]}, median of {RUNS} runs")
    missed = 0
    for label, value, budget, unit in results:
        ok = value < budget
        missed += not ok
        print(f"  {'ok  ' if ok else 'MISS'} {label}: {value:.1f} {unit} (budget {budget} {unit})")
    print(f"       large plan page from the cache: {warm:.1f} ms; uncompressed: {len(page) / 1024:.0f} KB")
    return 1 if missed else 0


if __name__ == "__main__":
    raise SystemExit(main())
