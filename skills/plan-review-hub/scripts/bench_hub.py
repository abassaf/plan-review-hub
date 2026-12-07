#!/usr/bin/env python3
"""Speed budgets for the hub, on a synthetic project (stdlib only, Python 3.9+).

Builds 30 plans of 5 documents (about 600 lines each), gives plan-00 a 1,000-line
diff document and 60 saved annotations, then times what a request does. Render
times are cold: the markdown and outline caches are emptied before every run. Exits 1 when a
budget is missed. Run directly or through `validate_skill.py --bench`.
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
from prh import markdown, pages  # noqa: E402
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
