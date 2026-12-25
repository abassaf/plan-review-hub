#!/usr/bin/env python3
"""Nested lists and ordered start numbers (#47), against main's renderer.

Notes are anchored to a document's text, so the renderer may move tags but never a
character of text. Every check compares with main's renderer, loaded from its byte copy
at c4d3993 (testdata/markdown_c4d3993.py), never with the code under test.
"""
import concurrent.futures
import html
import html.parser
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unicodedata

from test_hub import HERE, MAIN_MARKDOWN, ProjectCase, fetch, launch, main_markdown, write
from prh import markdown

MAIN = main_markdown()


class Parsed(html.parser.HTMLParser):
    """A page's text, as a browser's textContent reads it; whether its elements nest; and the
    rules every nested list or kept start number must keep."""
    VOID = {"img", "hr", "br", "input"}

    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.text, self.open, self.bad = [], [], []
        self.ols = []  # each open <ol>: [its start, its items, whether it is or holds a nested list]
        self.feed(page)
        self.close()
        if self.open:
            self.bad.append("left open: %s" % self.open)

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        lists = sum(t in ("ul", "ol") for t in self.open)
        if tag in ("ul", "ol"):
            for ol in self.ols:
                ol[2] = True  # a list inside it: it is part of a nested run
            if tag == "ol":
                self.ols.append([int(dict(attrs).get("start", 1)), 0, "li" in self.open])
            lists += 1
        if tag == "li":
            if self.ols and self.open[-1] == "ol":
                self.ols[-1][1] += 1
            if lists > 1 and lists + self.open.count("blockquote") > markdown.NEST_MAX:
                self.bad.append("an item under %d lists and %d quotes" % (lists, self.open.count("blockquote")))
        self.open.append(tag)

    def handle_endtag(self, tag):
        if not self.open or self.open.pop() != tag:
            self.bad.append("</%s> closes nothing open" % tag)
        if tag == "ol":
            start, count, nested = self.ols.pop()
            if (nested or start != 1) and start + count - 1 > 99:
                self.bad.append("an ordered list ends at %d" % (start + count - 1))

    def handle_data(self, data):
        self.text.append(data)


LIST_TAG = re.compile(r"<(?:ul|ol)[^>]*>|</(?:ul|ol)>|</?li>")


def problems(source, quotes=0):
    """What is wrong with head's rendering of source, compared with main's: [] when nothing is."""
    head, main = markdown.md_to_html(source), MAIN.md_to_html(source)
    got, want = Parsed(head), Parsed(main)
    bad = got.bad[:]
    if "".join(got.text) != "".join(want.text):
        bad.append("the text is not main's")
    if LIST_TAG.sub("", head) != LIST_TAG.sub("", main):
        bad.append("more than list tags differ")
    return bad


# ─── fuzzed documents ─────────────────────────────────────────────────────────

SPACES = (" ", " ", " ", "\t", "\xa0")
NUMBERS = ("1", "1", "2", "0", "7", "01", "10", "12", "98", "99", "100", "٧", "٠0７", "１", "9" * 60, "1" + "0" * 40)
WORDS = ("word", "two words", "**bold**", "*it*", "`code`", "[link](/u)", "![i](/i.png)", "<b>&amp;</b>",
         "a\xa0b", "[*`**x**`*](https://example.com)", "&#9745;", "")


def indent(rng, most=10):
    return "".join(rng.choice(SPACES) for _ in range(rng.randint(0, most) if rng.random() < 0.6 else 0))


def item_line(rng):
    marker = rng.choice(("-", "*", "-")) if rng.random() < 0.5 else rng.choice(NUMBERS) + "."
    box = rng.choice(("", "", "[ ] ", "[x] ")) if marker in "-*" else ""
    return indent(rng) + marker + rng.choice(" \t\xa0") + box + rng.choice(WORDS)


def continuation(rng):
    return indent(rng, 6) + rng.choice(WORDS[:-1])


OTHER = ("", "", "```", "```diff", "# Heading", "---", "***", "| a | b |", "|---|---|", "plain words",
         "![alt](/hub-assets/deep.svg?inline)", "> quoted", "- - -", "1.5 not an item", "#### deep")


def document(rng):
    """Lines of items, continuations and other blocks, some of them quoted."""
    lines, quote = [], ""
    for _ in range(rng.randint(1, 30)):
        if rng.random() < 0.15:
            quote = "".join(rng.choice((">", "> ", ">\t", " > ")) for _ in range(rng.randint(0, 12)))
        pick = rng.random()
        line = item_line(rng) if pick < 0.55 else continuation(rng) if pick < 0.75 else rng.choice(OTHER)
        lines.append(quote + line)
    return "\n".join(lines)


# ─── an independent oracle, for one run of lists ──────────────────────────────

class Item:
    def __init__(self, indent, kind, number, text):
        self.indent, self.kind, self.number, self.text = indent, kind, number, text
        self.lists, self.parent = [], None  # its own lists; the list it is in


class List:
    def __init__(self, kind, parent):
        self.kind, self.parent, self.items = kind, parent, []  # parent: the item it is in, or None


def columns(space):
    col = 0
    for c in space:
        col = (col // 4 + 1) * 4 if c == "\t" else col + 1
    return col


def read_run(lines):
    """The items of one run: [Item], each with its text as main would render it."""
    items = []
    for line in lines:
        k = len(line) - len(line.lstrip())
        rest = line[k:]
        m = re.match(r"[-*]\s|(\d+)\.\s", rest)
        if not m:
            items[-1].text += " " + line.strip()
            continue
        number = m.group(1)
        items.append(Item(columns(line[:k]), "ol" if number is not None else "ul", number, rest[m.end():].strip()))
    for it in items:  # main's inline rendering of the item's text, and a bullet's checkbox
        it.html = MAIN.inline_md(it.text)
        if it.kind == "ul":
            it.html = MAIN._CHECKBOX.sub(lambda m: "<span class='chk chk-done'>&#9745;</span> " if m.group(1) in "xX"
                                         else "<span class='chk'>&#9744;</span> ", it.html)
    return items


def tree(items):
    """The run's top lists: each item goes in a list inside the item above it when it is indented
    2 or more columns past it, after climbing out of every list it is not indented into."""
    top, above = [], None
    for it in items:
        cur = above
        while cur is not None and cur.parent.parent is not None and it.indent < cur.parent.parent.indent + 2:
            cur = cur.parent.parent
        if cur is not None and cur is above and it.indent >= cur.indent + 2:
            home = List(it.kind, cur)
            cur.lists.append(home)
        elif cur is not None and cur.parent.kind == it.kind:
            home = cur.parent
        else:
            owner = cur.parent.parent if cur is not None else None
            home = List(it.kind, owner)
            (owner.lists if owner else top).append(home)
        it.parent = home
        home.items.append(it)
        above = it
    return top


def walk(lists, depth=1):
    for lst in lists:
        yield lst, depth
        for it in lst.items:
            yield from walk(it.lists, depth + 1)


def value(number):
    return int("".join(str(unicodedata.decimal(c)) for c in number))


def oracle(lines, quotes):
    """What head must render for one run of lists under quotes, or None for main's bytes."""
    items = read_run(lines)
    top = tree(items)
    if max(d for _, d in walk(top)) + quotes > markdown.NEST_MAX:
        return None
    starts = {}
    for lst, _ in walk(top):
        if lst.kind == "ol":
            n, start = len(lst.items), value(lst.items[0].number)
            starts[lst] = start if start != 1 and start + n - 1 <= 99 else 1
            if starts[lst] + n - 1 > 99:
                return None
    tokens = []

    def emit(lst):
        tokens.append("<%s class='md-%s'%s>" % (lst.kind, lst.kind, " start='%d'" % starts[lst]
                                                 if starts.get(lst, 1) != 1 else ""))
        for it in lst.items:
            tokens.extend(["<li>", it])
            for inner in it.lists:
                emit(inner)
            tokens.append("</li>")
        tokens.append("</%s>" % lst.kind)

    for lst in top:
        emit(lst)
    out, tags, before = [], [], None
    for t in tokens + [None]:
        if isinstance(t, str):
            tags.append(t)
            continue
        k = 1 if before is None or t is None or before.parent.kind == t.parent.kind else 3
        for at, tag in enumerate(tags):
            out.append("\n" * (max(k - len(tags) + 1, 0) if at == 0 else at >= max(len(tags) - k, 1)) + tag)
        if t is not None:
            out.append(t.html)
        tags, before = [], t
    return "".join(out)


def run_lines(rng):
    """One run: items and continuations, never a blank line or another block. Some are long,
    so that regrouping would number an ordered list past 99, implicitly or not."""
    if rng.random() < 0.05:
        return [rng.choice(("1. top", "2. top", "\u0661. top")), "  - child"] * rng.randint(95, 105)
    lines = [item_line(rng)]
    for _ in range(rng.randint(1, 14)):
        lines.append(item_line(rng) if rng.random() < 0.8 else continuation(rng))
    return lines


def oracle_case(rng):
    """(source, what head must render) for one fuzzed run of lists, inside 0 to 12 quotes."""
    quotes = rng.randint(0, 12)
    marks = "".join(rng.choice(("> ", ">")) for _ in range(quotes))
    while True:
        source = "\n".join(marks + line for line in run_lines(rng))
        inner = source.splitlines()
        for _ in range(quotes):  # a quote's mark takes a space or tab after it too
            inner = [MAIN._QUOTE_MARK.sub("", line) for line in inner]
        if MAIN.md_to_html("\n".join(inner)).count("<li>") == sum(bool(markdown._LIST_ITEM.match(x)) for x in inner):
            break  # every item line is an item: one run, as main reads it
    body = oracle(inner, quotes)
    want = MAIN.md_to_html(source) if body is None else (
        "<blockquote class='md-quote'>" * quotes + body + "</blockquote>" * quotes)
    return source, want


class FuzzedLists(unittest.TestCase):
    def test_fuzzed_documents_keep_main_s_text_and_nest_within_bounds(self):
        rng = random.Random(4700)
        for _ in range(5000):
            source = document(rng)
            self.assertEqual(problems(source), [], source)

    def test_fuzzed_runs_render_as_an_independent_oracle_says(self):
        rng = random.Random(4701)
        nested = 0
        for _ in range(3000):
            source, want = oracle_case(rng)
            got = markdown.md_to_html(source)
            self.assertEqual(got, want, source)
            nested += got != MAIN.md_to_html(source)
        self.assertGreater(nested, 1000)  # most runs nest or keep a start, so the oracle is tested

    def test_the_item_pattern_is_main_s_two(self):
        rng = random.Random(4702)
        for line in [item_line(rng) for _ in range(3000)] + [continuation(rng) for _ in range(1000)] + list(OTHER):
            main = bool(MAIN._BULLET.match(line) or MAIN._OLIST.match(line))
            self.assertEqual(bool(markdown._LIST_ITEM.match(line)), main, line)



# ─── no stack frame added on the quote path ───────────────────────────────────

# Renders a block inside quotes in a fresh process, with caches warmed inside 3 quotes first;
# exits 3 on a RecursionError. A probe in a shared process can move the limit by one.
DEPTH_CHILD = r"""
import importlib.util, sys
folder, which, block, depth = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
sys.path.insert(0, folder)
import prh.markdown
render = prh.markdown
if which != "head":
    spec = importlib.util.spec_from_file_location("prh.markdown_c4d3993", which)
    render = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(render)
quoted = lambda n: "\n".join("> " * n + line for line in block.split("\n"))
render.md_to_html(quoted(3))
try:
    render.md_to_html(quoted(depth))
except RecursionError:
    sys.exit(3)
"""
BLOCKS = {"fence": "```\ncode\n```", "diff fence": "```diff\n-a\n+b\n```", "paragraph": "some **words**",
          "heading": "# Heading", "table": "| a | b |\n|---|---|\n| 1 | 2 |", "table with no rows": "| a \\| b | c |\n|---|---|", "table with a pipe": "| a | b |\n|---|---|\n| 1 \\| 2 | 3 |",
          "rule": "---",
          "item with a link": "- [a](https://example.com)", "item with a checkbox": "- [x] done",
          "numbered item with a start": "3. three\n4. four", "nested list": "- a\n  - b"}


def renders(which, block, depth):
    done = subprocess.run([sys.executable, "-c", DEPTH_CHILD, HERE, which, block, str(depth)], capture_output=True)
    if done.returncode not in (0, 3):
        raise AssertionError(done.stderr.decode())
    return done.returncode == 0


def deepest(render, low=500, high=1200):
    """The most quotes render(depth) takes, by bisection: it renders at low and fails at high."""
    assert render(low) and not render(high)
    while high - low > 1:
        mid = (low + high) // 2
        low, high = (mid, high) if render(mid) else (low, mid)
    return low


class QuoteDepth(ProjectCase):
    def test_no_block_renders_less_deep_than_on_main(self):
        def check(name):
            limit = deepest(lambda d: renders(MAIN_MARKDOWN, BLOCKS[name], d))
            return name, limit, renders("head", BLOCKS[name], limit), renders("head", BLOCKS[name], limit + 1)

        with concurrent.futures.ThreadPoolExecutor(len(BLOCKS)) as pool:
            for name, limit, at, past in pool.map(check, BLOCKS):
                with self.subTest(block=name, limit=limit):
                    self.assertEqual((at, past), (True, False))

    def test_a_fence_as_deep_as_main_serves_it_is_served_cold(self):
        # each probe a fresh hub, its first page: cold, as a reader's first visit
        main = os.path.join(self.root, "main-skill")
        shutil.copytree(os.path.join(HERE, ".."), main, ignore=shutil.ignore_patterns("__pycache__", "examples"))
        shutil.copyfile(MAIN_MARKDOWN, os.path.join(main, "scripts", "prh", "markdown.py"))
        block = "<pre class='code-block'><code>code</code></pre>"

        def served(script, depth):
            root = tempfile.mkdtemp(prefix="prh-deep-", dir=self.root)
            write(root, "plans/deep/plan.json", {"title": "Deep", "docs": ["a.md"]})
            write(root, "plans/deep/a.md", "\n".join("> " * depth + line for line in ("```", "code", "```")))
            proc, port, _ = launch(self, root, "--host", "127.0.0.1", script=script)
            try:
                status, _, page = fetch(port, "/plan/deep")
            except OSError:  # too deep: the hub closes the connection
                return False
            finally:
                proc.kill()
                proc.wait()
            return status == 200 and block in page

        limit = deepest(lambda d: served(os.path.join(main, "scripts", "serve.py"), d), 900, 1000)
        self.assertEqual((served(os.path.join(HERE, "serve.py"), limit), served(os.path.join(HERE, "serve.py"), limit + 1)),
                         (True, False), limit)


if __name__ == "__main__":
    unittest.main()
