#!/usr/bin/env python3
"""Tests for review mode: the diff engine (prh/diff.py) and review_branch.py.

Standard library only. Run: python3 -m unittest skills/plan-review-hub/scripts/test_review.py
"""

import contextlib
import copy
import difflib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from prh import diff  # noqa: E402
import review_branch  # noqa: E402

PERF_BUDGET_MS = 150   # plan 04 budget for a 1,000-line resume diff on 3.9

# Runs build_review and exits with status 9, as a kill would, right after
# file-system step number argv[2]: taking the lock (os.open), a folder made,
# the manifest or a file written (write_new), a rename, or a cleanup unlink
# or rmdir.
KILL_CHILD = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import review_branch
kill_at, done = int(sys.argv[2]), [0]

def counted(real):
    def call(*a, **kw):
        out = real(*a, **kw)
        done[0] += 1
        if done[0] == kill_at:
            os._exit(9)
        return out
    return call

for name in ("open", "mkdir", "replace", "unlink", "rmdir"):
    setattr(os, name, counted(getattr(os, name)))
if hasattr(review_branch, "write_new"):
    review_branch.write_new = counted(review_branch.write_new)
review_branch.build_review(*json.loads(sys.argv[3]))
"""

# Runs build_review but stops at its first write (write_new, or os.replace
# in older code), prints "ready" and waits for a line on stdin.
PAUSE_CHILD = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import review_branch
name = "write_new" if hasattr(review_branch, "write_new") else "replace"
owner = review_branch if name == "write_new" else os
real = getattr(owner, name)

def paused(*a, **kw):
    setattr(owner, name, real)
    print("ready", flush=True)
    sys.stdin.readline()
    return real(*a, **kw)

setattr(owner, name, paused)
review_branch.build_review(*json.loads(sys.argv[2]))
"""


def changed(ops):
    return [o for o in ops if o["op"] != "equal"]


def tags(tokens):
    return {t for t, _ in tokens}


# ─── markdown blocks ──────────────────────────────────────────────────────────

class ParseBlocksTests(unittest.TestCase):
    def test_block_types_and_wrapping(self):
        md = ("# Title\n\nFirst line of a paragraph\nwrapped onto two lines.\n\n"
              "- item one\n  continues here\n  - nested item\n3. third\n\n"
              "| a | b |\n|---|:-:|\n| 1 | 2 \\| x |\n\n```py title\ncode()\n```\n\n> quoted\n> more\n\n---\n")
        blocks = diff.parse_blocks(md)
        self.assertEqual([b["type"] for b in blocks],
                         ["heading", "paragraph", "list_item", "list_item", "list_item",
                          "table_row", "table_row", "table_row", "fence", "quote", "hr"])
        h, p, li, nested, num = blocks[:5]
        self.assertEqual((h["level"], h["content"]), (1, "Title"))
        self.assertEqual(p["content"], "First line of a paragraph wrapped onto two lines.")
        self.assertEqual((p["line"], p["end"]), (3, 4))
        self.assertEqual(li["content"], "item one continues here")
        self.assertEqual((nested["indent"], nested["ordered"]), (2, False))
        self.assertEqual((num["ordered"], num["start"], num["marker"]), (True, 3, "3."))
        self.assertTrue(blocks[6]["separator"])
        self.assertEqual(blocks[7]["cells"], ["1", "2 \\| x"])
        self.assertEqual((blocks[8]["lang"], blocks[8]["content"], blocks[8]["closed"]), ("py", "code()", True))
        self.assertEqual(blocks[9]["content"], "quoted more")
        # text is the exact source of each block
        lines = md.split("\n")
        for b in blocks:
            self.assertEqual(b["text"], "\n".join(lines[b["line"] - 1:b["end"]]))

    def test_unclosed_fence_runs_to_end(self):
        blocks = diff.parse_blocks("text\n\n~~~\nnot closed\n# not a heading\n")
        self.assertEqual(blocks[-1]["type"], "fence")
        self.assertFalse(blocks[-1]["closed"])
        self.assertEqual(blocks[-1]["content"], "not closed\n# not a heading")

    def test_frontmatter_block(self):
        blocks = diff.parse_blocks("---\ntitle: X\n---\n\nBody\n")
        self.assertEqual(blocks[0]["type"], "frontmatter")
        self.assertEqual(blocks[0]["pairs"], [("title", "X")])
        self.assertEqual(blocks[1]["content"], "Body")


class FrontmatterTests(unittest.TestCase):
    def test_simple_yaml(self):
        md = ('---\ntitle: "When your coding agent says it cost $0"\n'
              "date: 2026-12-03\ndraft: true\nsummary: 'It''s not free'\n"
              'tags: [agents, "cost, tracking", t3]\nauthors:\n  - Anthony\n  - "Claude"\n'
              "empty:\nurl: https://example.com/a:b # comment\n---\n# Body\n")
        pairs, body = diff.parse_frontmatter(md)
        self.assertEqual(pairs, [
            ("title", "When your coding agent says it cost $0"),
            ("date", "2026-12-03"), ("draft", "true"), ("summary", "It's not free"),
            ("tags", ["agents", "cost, tracking", "t3"]),
            ("authors", ["Anthony", "Claude"]), ("empty", ""),
            ("url", "https://example.com/a:b"),
        ])
        self.assertEqual(body, "# Body\n")

    def test_unknown_constructs_come_back_raw(self):
        md = "---\nnested:\n  a: 1\nblock: |\n  line\n# a comment\nflow: {a: 1}\n---\nx"
        pairs, body = diff.parse_frontmatter(md)
        self.assertEqual([k for k, _ in pairs], ["nested", "block", None, "flow"])
        for _, v in pairs:
            self.assertIsInstance(v, diff.RawText)
        self.assertEqual(pairs[0][1], "nested:\n  a: 1")
        self.assertEqual(body, "x")

    def test_no_frontmatter(self):
        for md in ("# Title\n", "---\nno closing line\n", ""):
            self.assertEqual(diff.parse_frontmatter(md), ([], md))


# ─── alignment goldens ────────────────────────────────────────────────────────

BULLETS = ["Led the %s migration across %d services with zero downtime" % (w, n)
           for w, n in zip(["auth", "billing", "search", "mobile", "payments", "reporting",
                            "inventory", "shipping", "identity", "analytics", "pricing", "support"],
                           range(3, 15))]


class AlignTests(unittest.TestCase):
    def test_one_edited_bullet_is_one_replace(self):
        before = "## Experience\n\n" + "\n".join("- " + b for b in BULLETS) + "\n"
        edited = list(BULLETS)
        edited[6] = "Led the inventory rebuild across 9 services with zero downtime and no rollbacks"
        after = "## Experience\n\n" + "\n".join("- " + b for b in edited) + "\n"
        r = diff.diff_markdown(before, after)
        ops = r["ops"]
        self.assertEqual(len(ops), 13)
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in changed(ops)], [("replace", 7, 7)])
        self.assertEqual(sum(1 for o in ops if o["op"] == "equal" and r["after"][o["b"]]["type"] == "list_item"), 11)
        words = changed(ops)[0]["words"]
        self.assertEqual(tags(words), {"equal", "del", "ins"})
        self.assertIn(("del", "migration"), words)
        self.assertIn(("ins", "rebuild"), words)
        self.assertIn(("ins", " and no rollbacks"), words)

    def test_reordered_list_is_moves(self):
        before = "\n".join("- " + b for b in BULLETS[:6]) + "\n"
        order = [0, 4, 1, 2, 5, 3]
        after = "\n".join("- " + BULLETS[i] for i in order) + "\n"
        r = diff.diff_markdown(before, after)
        kinds = [o["op"] for o in r["ops"]]
        self.assertNotIn("insert", kinds)
        self.assertNotIn("delete", kinds)
        self.assertNotIn("replace", kinds)
        moves = [o for o in r["ops"] if o["op"] == "move"]
        self.assertTrue(moves)
        for o in moves:
            self.assertEqual(o["score"], 1.0)
            self.assertEqual(r["before"][o["a"]]["content"], r["after"][o["b"]]["content"])
        # every after block appears exactly once, in order
        self.assertEqual([o["b"] for o in r["ops"]], list(range(6)))

    def test_moved_and_edited_paragraph(self):
        p1 = "The hub serves plans over the LAN with a token in every link."
        p2 = "Reviewers pick a verdict and answer each decision on the plan page."
        p3 = "Agents read feedback files and open one worktree per approved plan."
        before = "\n\n".join([p1, p2, p3]) + "\n"
        after = "\n\n".join([p3.replace("one worktree", "an isolated worktree"), p1, p2]) + "\n"
        ops = diff.diff_markdown(before, after)["ops"]
        self.assertEqual([o["op"] for o in ops], ["move", "equal", "equal"])
        self.assertLess(ops[0]["score"], 1.0)
        self.assertIn(("ins", "an isolated"), ops[0]["words"])

    def test_inserted_heading(self):
        before = "# Plan\n\nIntro text.\n\n## Risks\n\nNone.\n"
        after = "# Plan\n\nIntro text.\n\n## Rollout\n\n## Risks\n\nNone.\n"
        r = diff.diff_markdown(before, after)
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in changed(r["ops"])], [("insert", None, 2)])
        self.assertEqual(r["after"][2]["type"], "heading")
        self.assertEqual(r["after"][2]["level"], 2)

    def test_changed_table_row(self):
        before = "| Item | Cost |\n| --- | --- |\n| Hosting | $20 |\n| Domain | $15 |\n| Email | $6 |\n"
        after = before.replace("| Domain | $15 |", "| Domain | $18 |")
        r = diff.diff_markdown(before, after)
        ch = changed(r["ops"])
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in ch], [("replace", 3, 3)])
        self.assertEqual(r["after"][3]["type"], "table_row")
        self.assertEqual(r["after"][3]["cells"], ["Domain", "$18"])
        self.assertIn(("del", "15"), ch[0]["words"])
        self.assertIn(("ins", "18"), ch[0]["words"])

    def test_changed_fence(self):
        before = "Run it:\n\n```bash\npython3 serve.py --port 8770\necho done\n```\n"
        after = before.replace("--port 8770", "--port 8790 --host 127.0.0.1")
        r = diff.diff_markdown(before, after)
        ch = changed(r["ops"])
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in ch], [("replace", 1, 1)])
        code = ch[0]["code"]
        self.assertEqual((code["added"], code["removed"]), (1, 1))
        lines = code["hunks"][0]["lines"]
        self.assertEqual([l["tag"] for l in lines], ["-", "+", " "])
        self.assertTrue(lines[1]["words"])
        self.assertNotIn("words", ch[0])

    def test_deleted_block_and_renumbered_list(self):
        before = "1. one\n2. two\n3. three\n\nGone paragraph.\n"
        after = "1. one\n3. two\n4. three\n"
        ops = diff.diff_markdown(before, after)["ops"]
        self.assertEqual([o["op"] for o in ops], ["equal", "equal", "equal", "delete"])

    def test_identical_and_empty(self):
        self.assertEqual(changed(diff.diff_markdown("# A\n\ntext\n", "# A\n\ntext\n")["ops"]), [])
        self.assertEqual(diff.diff_markdown("", "")["ops"], [])
        self.assertEqual([o["op"] for o in diff.diff_markdown("", "new\n")["ops"]], ["insert"])


# ─── words ────────────────────────────────────────────────────────────────────

class WordDiffTests(unittest.TestCase):
    def test_round_trip(self):
        rng = random.Random(4)
        words = ["the", "agent", "cost", "$0", "—", "isn't", "450,000+", "  ", "\t", "\n",
                 "**bold**", "`code`", "naïve", "über", "日本語", "🙂", "a.b", "(x)", "", " "]
        samples = ["", " ", "same", "trailing space ", " leading", "a  b\n\nc",
                   "Hello, world!", "x" * 50]
        for _ in range(300):
            samples.append(" ".join(rng.choice(words) for _ in range(rng.randint(0, 25))))
        for a in samples:
            for b in (a, rng.choice(samples), a.replace("the", "a"), a + " more", a[: len(a) // 2],
                      "".join(rng.sample(a, len(a)))):
                out = diff.word_diff(a, b)
                self.assertEqual("".join(t for g, t in out if g != "ins"), a, (a, b, out))
                self.assertEqual("".join(t for g, t in out if g != "del"), b, (a, b, out))
                for i in range(1, len(out)):
                    self.assertNotEqual(out[i - 1][0], out[i][0])
                self.assertTrue(all(t for _, t in out))

    def test_change_reads_as_phrase(self):
        self.assertEqual(diff.word_diff("the quick brown fox", "a slow brown fox!"),
                         [("del", "the quick"), ("ins", "a slow"), ("equal", " brown fox"), ("ins", "!")])


# ─── code ─────────────────────────────────────────────────────────────────────

def render_hunks(result):
    out = []
    for h in result["hunks"]:
        out.append(h["header"])
        out.extend(l["tag"] + l["text"] for l in h["lines"])
    return out


class CodeDiffTests(unittest.TestCase):
    def test_matches_difflib_unified(self):
        rng = random.Random(7)
        base = ["line %d: %s" % (i, rng.choice(["alpha", "beta", "gamma"])) for i in range(120)]
        for trial in range(40):
            a = list(base)
            b = list(base)
            for _ in range(rng.randint(0, 8)):
                k = rng.randrange(len(b))
                choice = rng.random()
                if choice < 0.4:
                    b[k] = b[k] + " changed"
                elif choice < 0.7:
                    b.insert(k, "inserted %d" % trial)
                else:
                    del b[k]
            ta, tb = "\n".join(a) + "\n", "\n".join(b) + "\n"
            for ctx in (0, 1, 3, 5):
                expected = [l.rstrip("\n") for l in difflib.unified_diff(
                    ta.splitlines(True), tb.splitlines(True), n=ctx)][2:]
                result = diff.code_diff(ta, tb, context=ctx)
                self.assertEqual(render_hunks(result), expected)
                # line numbers count up through each hunk on both sides
                shown = 0
                for h in result["hunks"]:
                    o, n = h["old_start"], h["new_start"]
                    shown += h["hidden_before"]
                    self.assertEqual(o, shown + 1)
                    for l in h["lines"]:
                        if l["tag"] != "+":
                            self.assertEqual(l["old"], o)
                            o += 1
                        if l["tag"] != "-":
                            self.assertEqual(l["new"], n)
                            n += 1
                    self.assertEqual(o - h["old_start"], h["old_count"])
                    self.assertEqual(n - h["new_start"], h["new_count"])
                    shown = o - 1
                self.assertEqual(shown + result["hidden_after"], len(a))

    def test_collapsed_context_and_words(self):
        a = "".join("line %d\n" % i for i in range(1, 41))
        b = a.replace("line 20\n", "line twenty\n")
        r = diff.code_diff(a, b)
        self.assertEqual(len(r["hunks"]), 1)
        h = r["hunks"][0]
        self.assertEqual(h["header"], "@@ -17,7 +17,7 @@")
        self.assertEqual((h["hidden_before"], r["hidden_after"]), (16, 17))
        minus = [l for l in h["lines"] if l["tag"] == "-"][0]
        plus = [l for l in h["lines"] if l["tag"] == "+"][0]
        self.assertEqual(minus["text"][slice(*minus["words"][0])], "20")
        self.assertEqual(plus["text"][slice(*plus["words"][0])], "twenty")

    def test_reindented_block_pairs_line_for_line(self):
        r = diff.code_diff("x = 1\n  a()\n  b()\ny = 2\n", "x = 1\nif ok:\n    a()\n    b()\ny = 2\n")
        lines = r["hunks"][0]["lines"]
        self.assertEqual([(l["tag"], l["text"], l["words"]) for l in lines[1:-1]], [
            ("-", "  a()", [[0, 2]]), ("-", "  b()", [[0, 2]]),
            ("+", "if ok:", None), ("+", "    a()", [[0, 4]]), ("+", "    b()", [[0, 4]])])

    def test_unrelated_lines_get_no_word_ranges(self):
        r = diff.code_diff("import os\n", "completely different words here\n")
        self.assertEqual([l["words"] for l in r["hunks"][0]["lines"]], [None, None])

    def test_missing_final_newline(self):
        r = diff.code_diff("a\nb\n", "a\nb")
        lines = r["hunks"][0]["lines"]
        self.assertEqual([(l["tag"], l["text"], l["noeol"]) for l in lines if l["tag"] != " "],
                         [("-", "b", False), ("+", "b", True)])

    def test_new_and_deleted_files(self):
        r = diff.code_diff("", "x\ny\n")
        self.assertEqual(r["hunks"][0]["header"], "@@ -0,0 +1,2 @@")
        r = diff.code_diff("x\n", "")
        self.assertEqual(r["hunks"][0]["header"], "@@ -1 +0,0 @@")
        r = diff.code_diff("same\n", "same\n")
        self.assertEqual((r["hunks"], r["hidden_after"]), ([], 1))

    def test_too_large_falls_back(self):
        a = "".join("old %d\n" % i for i in range(3000))
        b = "".join("new %d\n" % i for i in range(3000))
        r = diff.code_diff(a, b)
        self.assertTrue(r["too_large"])
        self.assertEqual(r["hunks"], [])
        self.assertEqual((r["added"], r["removed"]), (3000, 3000))
        self.assertTrue(r["unified"].startswith("--- before\n+++ after\n@@ -1,3000 +1,3000 @@\n"))
        m = diff.diff_markdown(a, b)
        self.assertTrue(m["too_large"])
        self.assertEqual(m["ops"], [])
        self.assertIn("+new 2999\n", m["unified"])
        # 5,000 exactly is still structured
        small = diff.code_diff(a, a[: -len("old 2999\n")] + "".join("x %d\n" % i for i in range(4999)))
        self.assertEqual(small["added"] + small["removed"], 5000)
        self.assertFalse(small["too_large"])


# ─── review cycle 1 regressions (diff engine) ──────────────────────────────────

class DiffRegressionTests(unittest.TestCase):
    def test_fence_closure_and_list_start_are_changes(self):
        r = diff.diff_markdown("Text\n\n```py\ncode()\n```\n", "Text\n\n```py\ncode()\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace"])
        r = diff.diff_markdown("1. one\n2. two\n", "7. one\n8. two\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["replace", "equal"])
        # renumbering after the opening item is still not a change
        r = diff.diff_markdown("1. a\n2. b\n", "1. a\n5. b\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "equal"])
        # a nested ordered list has its own start number
        r = diff.diff_markdown("1. a\n   1. x\n   2. y\n2. b\n", "1. a\n   3. x\n   4. y\n2. b\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace", "equal", "equal"])

    def test_closed_fence_and_frontmatter_have_no_false_noeol(self):
        r = diff.diff_markdown("```\na\nb\n```\n", "```\na\nc\n```\n")
        lines = r["ops"][0]["code"]["hunks"][0]["lines"]
        self.assertEqual([(l["tag"], l["text"], l["noeol"]) for l in lines],
                         [(" ", "a", False), ("-", "b", False), ("+", "c", False)])
        r = diff.diff_markdown("---\ntitle: A\n---\n", "---\ntitle: B\n---\n")
        self.assertFalse(any(l["noeol"] for l in r["ops"][0]["code"]["hunks"][0]["lines"]))
        # an open fence's last line is the file's last line
        r = diff.diff_markdown("```\nprint(total)\nx = 1", "```\nprint(total)\nx = 2")
        self.assertTrue(r["ops"][0]["code"]["hunks"][0]["lines"][-1]["noeol"])
        r = diff.diff_markdown("```\nprint(total)\nx = 1\n", "```\nprint(total)\nx = 2\n")
        self.assertFalse(r["ops"][0]["code"]["hunks"][0]["lines"][-1]["noeol"])

    def test_code_pairs_similar_lines_not_offsets(self):
        r = diff.code_diff("def f():\n    return total\n    return count\n",
                           "def f():\n    import os\n    return total + tax\n    return count - 1\n")
        self.assertEqual([(l["tag"], l["text"], l["words"]) for l in r["hunks"][0]["lines"]], [
            (" ", "def f():", None),
            ("-", "    return total", []), ("-", "    return count", []),
            ("+", "    import os", None),
            ("+", "    return total + tax", [[16, 22]]), ("+", "    return count - 1", [[16, 20]])])

    def test_frontmatter_needs_a_key_value_block(self):
        md = "---\nJust some body text.\n---\n"
        self.assertEqual([b["type"] for b in diff.parse_blocks(md)], ["hr", "paragraph", "hr"])
        self.assertEqual(diff.parse_frontmatter(md), ([], md))
        fm = diff.parse_blocks("---\n# a comment\ntitle: X\ntags:\n  - a\n---\nBody\n")
        self.assertEqual([b["type"] for b in fm], ["frontmatter", "paragraph"])

    def test_table_without_leading_pipes(self):
        blocks = diff.parse_blocks("Name | Cost\n--- | ---\nHosting | $20\n\nAfter.\n")
        self.assertEqual([b["type"] for b in blocks], ["table_row"] * 3 + ["paragraph"])
        self.assertEqual((blocks[0]["cells"], blocks[1]["separator"], blocks[2]["cells"]),
                         (["Name", "Cost"], True, ["Hosting", "$20"]))
        self.assertEqual([b["type"] for b in diff.parse_blocks("a | b\nplain\n")], ["paragraph"])

    def test_align_leaves_the_callers_blocks_untouched(self):
        ba = diff.parse_blocks("- " + "\n- ".join(BULLETS[:5]) + "\n\nA paragraph here.\n")
        bb = diff.parse_blocks("- " + "\n- ".join(reversed(BULLETS[:5])) + "\n\nA paragraph there.\n")
        snap = copy.deepcopy((ba, bb))
        diff.align(ba, bb)
        self.assertEqual((ba, bb), snap)

    def test_repetitive_input_falls_back_fast(self):
        a = "".join("line %d\n" % (i % 10) for i in range(3300))
        b = "".join("line %d\n" % (i % 7) for i in range(3300))
        for fn in (diff.diff_markdown, diff.code_diff):
            t0 = time.perf_counter()
            r = fn(a, b)
            ms = (time.perf_counter() - t0) * 1000
            self.assertTrue(r["too_large"])
            self.assertIn("+line 6\n", r["unified"])
            self.assertLess(ms, 1500, fn.__name__)
        # a long file with one change in the middle stays structured
        big = ["unique line %d\n" % i for i in range(20000)]
        edited = list(big)
        edited[10000] = "changed\n"
        r = diff.code_diff("".join(big), "".join(edited))
        self.assertEqual([h["header"] for h in r["hunks"]], ["@@ -9998,7 +9998,7 @@"])
        self.assertEqual((r["hunks"][0]["hidden_before"], r["hidden_after"]), (9997, 9996))


# ─── review cycle 3 regressions (diff engine) ─────────────────────────────────

class DiffCycle3Tests(unittest.TestCase):
    def test_list_delimiter_change_starts_a_new_list(self):
        r = diff.diff_markdown("1. first\n7) second\n", "1. first\n8) second\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace"])
        r = diff.diff_markdown("1. a\n2. b\n", "1. a\n2) b\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace"])

    def test_empty_or_comment_only_block_is_not_frontmatter(self):
        for md in ("---\n---\nBody\n", "---\n\n# just a comment\n---\nBody\n"):
            self.assertEqual(diff.parse_frontmatter(md), ([], md))
            self.assertNotEqual(diff.parse_blocks(md)[0]["type"], "frontmatter")

    def test_repetitive_12000_lines_fall_back_within_budget(self):
        # every line occurs 120 times on each side: no count difference to stop
        # early, and too many candidates for the metered matcher
        a = "".join("l%d\n" % (i % 100) for i in range(12000))
        b = "".join("l%d\n" % ((i * 7) % 100) for i in range(12000))
        for fn in (diff.code_diff, diff.diff_markdown):
            t0 = time.perf_counter()
            r = fn(a, b)
            ms = (time.perf_counter() - t0) * 1000
            self.assertTrue(r["too_large"])
            self.assertTrue(r["unified"].startswith("--- before\n+++ after\n@@ -1,12000 +1,12000 @@\n l0\n-l1\n"))
            self.assertLess(ms, 1500, fn.__name__)

    def test_hunks_anchor_after_the_shared_prefix_and_suffix(self):
        # the shared suffix "x" is matched first, so the insertion is one hunk
        # before it; difflib anchors the old "x" first and splits it in two
        r = diff.code_diff("x\n", "y\nx\nx\n", context=0)
        self.assertEqual(render_hunks(r), ["@@ -0,0 +1,2 @@", "+y", "+x"])
        theirs = [l for l in difflib.unified_diff(["x\n"], ["y\n", "x\n", "x\n"], n=0) if l.startswith("@@")]
        self.assertEqual(len(theirs), 2)
        r = diff.code_diff("a\nx\nb\n", "a\nx\nx\nb\n", context=0)
        self.assertEqual(render_hunks(r), ["@@ -2,0 +3 @@", "+x"])

    def test_pair_cap_still_highlights_reindented_lines(self):
        old = "".join("old line number %d\n" % i for i in range(60)) + "  keep(total)\n"
        new = "".join("brand new text %d\n" % i for i in range(60)) + "    keep(total)\n"
        lines = diff.code_diff(old, new)["hunks"][0]["lines"]
        self.assertEqual([l["words"] for l in lines if "keep" in l["text"]], [[[0, 2]], [[0, 4]]])
        self.assertTrue(all(l["words"] is None for l in lines if "keep" not in l["text"]))


# ─── performance ──────────────────────────────────────────────────────────────

def check_unified(test, unified, before, after):
    """Fail unless unified is a valid unified diff of before -> after: each
    header's counts match its lines, the lines are the files' own lines (split
    on "\\n" only), and "\\ No newline" follows only an unterminated last line."""
    def lines(text):
        out = [l + "\n" for l in text.split("\n")]
        out[-1] = out[-1][:-1]
        return out if out[-1] else out[:-1]
    a, b = lines(before), lines(after)
    rows = unified.split("\n")
    test.assertEqual(rows[:2], ["--- before", "+++ after"])
    test.assertEqual(rows.pop(), "")
    i = 2
    while i < len(rows):
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@$", rows[i])
        test.assertTrue(m, rows[i])
        os_, oc, ns, nc = (int(x) if x is not None else 1 for x in m.groups())
        old, new, last = [], [], []
        i += 1
        while i < len(rows) and not rows[i].startswith("@@"):
            row = rows[i]
            if row.startswith("\\"):
                test.assertEqual(row, "\\ No newline at end of file")
                test.assertTrue(last)
                for side in last:
                    side[-1] = side[-1][:-1]
            else:
                test.assertIn(row[:1], (" ", "-", "+"), repr(row))
                last = [side for side, tags in ((old, " -"), (new, " +")) if row[0] in tags]
                for side in last:
                    side.append(row[1:] + "\n")
            i += 1
        oi, ni = (os_ - 1 if oc else os_), (ns - 1 if nc else ns)
        test.assertEqual(old, a[oi:oi + oc])
        test.assertEqual(new, b[ni:ni + nc])


class DiffRedesignTests(unittest.TestCase):
    def test_line_separators_inside_a_line_keep_diffs_valid(self):
        # Sol's finding 6: splitlines() split on U+2028 and friends, so the
        # fallback gained lines and a false "No newline" marker mid-hunk.
        before = "one\ntwo \u2028 still two\nthree \x0c \x1c \x85 \r still three\r\nfour\n"
        after = before.replace("one", "ONE").replace("four", "FOUR") + "five"
        for context in (0, 1, 3):
            res = diff.code_diff(before, after, context=context, max_changed=0)
            self.assertTrue(res["too_large"])
            check_unified(self, res["unified"], before, after)
        res = diff.diff_markdown(before, after, max_changed=0)
        self.assertTrue(res["too_large"])
        check_unified(self, res["unified"], before, after)
        # the structured diff sees the same five lines; only the last lacks "\n"
        res = diff.code_diff(before, after)
        rows = [l for h in res["hunks"] for l in h["lines"]]
        self.assertEqual([(l["tag"], l["old"], l["new"]) for l in rows],
                         [("-", 1, None), ("+", None, 1), (" ", 2, 2), (" ", 3, 3),
                          ("-", 4, None), ("+", None, 4), ("+", None, 5)])
        self.assertEqual([l["noeol"] for l in rows], [False] * 6 + [True])
        self.assertEqual(rows[2]["text"], "two \u2028 still two")


def resume_pair(n_lines=1000, seed=11):
    """A generated ~1,000-line resume and an edited copy (bullets reworded,
    inserted, deleted and moved; a table cell and a fence changed)."""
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
        if after[k].startswith("- ") and rng.random() < 0.08:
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


class PerformanceTests(unittest.TestCase):
    def test_resume_diff_budget(self):
        before, after = resume_pair()
        self.assertGreaterEqual(before.count("\n"), 1000)
        runs = []
        for _ in range(5):
            t0 = time.perf_counter()
            full = diff.diff_markdown(before, after)
            runs.append((time.perf_counter() - t0) * 1000)
        best = min(runs)
        counts = {}
        for o in full["ops"]:
            counts[o["op"]] = counts.get(o["op"], 0) + 1
        sys.stderr.write("\n[perf] Python %s: 1,000-line resume diff_markdown best %.1f ms, "
                         "median %.1f ms; ops %s\n" % (
                             sys.version.split()[0], best, sorted(runs)[2],
                             json.dumps(counts, sort_keys=True)))
        self.assertFalse(full["too_large"])
        self.assertGreater(counts.get("replace", 0), 5)
        self.assertGreater(counts.get("move", 0), 0)
        self.assertLess(best, PERF_BUDGET_MS)


# ─── generator ────────────────────────────────────────────────────────────────

def run_git(repo, *args, input=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.com",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", repo, *args], input=input, capture_output=True,
                          check=True, env=env).stdout.decode()


RENAMED = "".join("Line %d of a long document that keeps its content when renamed.\n" % i for i in range(30))


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="prh-review-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, "repo")
        self.plans = os.path.join(self.tmp, "plans")
        os.makedirs(self.repo)
        run_git(self.repo, "init", "-q", "-b", "main")
        self.write("keep.md", "# Keep\n")
        self.write("edit.md", "# Edit\n\n- one\n- two\n")
        self.write("gone.md", "bye\n")
        self.write("docs/old-name.md", RENAMED)
        self.write("img.bin", b"\x89PNG\x00\x01\x02")
        self.commit("base")
        run_git(self.repo, "checkout", "-q", "-b", "t3/feature")
        self.write("edit.md", "# Edit\n\n- one\n- two, edited\n")
        os.remove(os.path.join(self.repo, "gone.md"))
        os.makedirs(os.path.join(self.repo, "notes"))
        os.rename(os.path.join(self.repo, "docs/old-name.md"), os.path.join(self.repo, "notes/new-name.md"))
        self.write("added.md", "new file\n")
        self.write("img.bin", b"\x89PNG\x00\x09")
        self.commit("feature work")
        run_git(self.repo, "checkout", "-q", "main")
        self.write("keep.md", "# Keep\n\nmain moved on\n")
        self.commit("main moves")

    def write(self, rel, data):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(path, mode) as f:
            f.write(data)

    def commit(self, msg):
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "-m", msg)

    def repo_state(self):
        files = sorted(os.path.relpath(os.path.join(d, f), self.repo)
                       for d, dirs, fs in os.walk(self.repo) if ".git" not in d.split(os.sep) for f in fs)
        return (run_git(self.repo, "rev-parse", "HEAD"), run_git(self.repo, "for-each-ref"),
                run_git(self.repo, "status", "--porcelain", "--ignored"),
                run_git(self.repo, "stash", "list"), files)

    def build(self, **kw):
        args = dict(repo=self.repo, base="main", head="t3/feature", pr="https://github.com/o/r/pull/17",
                    plans=self.plans)
        args.update(kw)
        return review_branch.build_review(args.pop("repo"), args.pop("base"), args.pop("head"),
                                          args.pop("pr"), args.pop("plans"), **args)

    def load(self, plan_dir):
        with open(os.path.join(plan_dir, "plan.json")) as f:
            return json.load(f)

    def read(self, plan_dir, rel, mode="r"):
        with open(os.path.join(plan_dir, rel), mode) as f:
            return f.read()

    def snap(self, plan_dir, path, side="after"):
        """The snapshot plan.json points at for path's side."""
        entry = [e for e in self.load(plan_dir)["docs"] if isinstance(e, dict) and e["path"] == path][0]
        return self.read(plan_dir, entry[side])

    def test_statuses_snapshots_and_contract(self):
        state = self.repo_state()
        plan_dir = self.build()
        self.assertEqual(state, self.repo_state(), "the repository must be left untouched")
        self.assertEqual(os.path.basename(plan_dir), "t3-feature")
        plan = self.load(plan_dir)
        self.assertEqual(plan["kind"], "review")
        self.assertEqual(plan["id"], "t3-feature")
        self.assertEqual(plan["decisions"], [])
        self.assertTrue(plan["title"] and plan["tagline"])
        rv = plan["review"]
        self.assertEqual(rv["headSha"], run_git(self.repo, "rev-parse", "t3/feature").strip())
        self.assertEqual(rv["baseSha"], run_git(self.repo, "rev-parse", "main").strip())
        self.assertEqual(rv["mergeBase"], run_git(self.repo, "merge-base", "main", "t3/feature").strip())
        self.assertEqual((rv["base"], rv["head"], rv["pr"]), ("main", "t3/feature", "https://github.com/o/r/pull/17"))
        self.assertEqual(rv["repo"], os.path.realpath(self.repo))
        snap = rv["snapshot"]
        self.assertRegex(snap, r"^snapshots/[0-9TZ]+-[0-9a-f]{8}$")
        self.assertEqual(os.listdir(os.path.join(plan_dir, "snapshots")), [snap.split("/")[1]])
        with open(os.path.join(plan_dir, snap, ".prh-snapshot")) as f:
            self.assertEqual(json.load(f), sorted([
                "before/edit.md", "after/edit.md", "before/gone.md", "after/added.md",
                "before/docs/old-name.md", "after/notes/new-name.md", "plan.json.tmp", "summary.md.tmp"]))
        self.assertEqual(plan["docs"][0], "summary.md")
        entries = {e["path"]: e for e in plan["docs"][1:]}
        self.assertEqual(entries["added.md"], {"path": "added.md", "status": "A", "before": None,
                                               "after": snap + "/after/added.md", "added": 1, "removed": 0,
                                               "oldMode": None, "newMode": "100644", "generated": True})
        self.assertEqual(entries["edit.md"]["status"], "M")
        self.assertEqual(entries["gone.md"], {"path": "gone.md", "status": "D",
                                              "before": snap + "/before/gone.md",
                                              "after": None, "added": 0, "removed": 1,
                                              "oldMode": "100644", "newMode": None, "generated": True})
        ren = entries["notes/new-name.md"]
        self.assertEqual((ren["status"], ren["old"], ren["before"], ren["after"]),
                         ("R", "docs/old-name.md", snap + "/before/docs/old-name.md",
                          snap + "/after/notes/new-name.md"))
        self.assertEqual(entries["img.bin"], {"path": "img.bin", "status": "binary", "change": "M",
                                              "before": None, "after": None, "oldMode": "100644",
                                              "newMode": "100644", "generated": True})
        self.assertNotIn("keep.md", entries, "changes on main after the merge-base are not part of the review")
        # snapshots are exact
        self.assertEqual(self.snap(plan_dir, "edit.md", "before"), "# Edit\n\n- one\n- two\n")
        self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- one\n- two, edited\n")
        self.assertEqual(self.snap(plan_dir, "notes/new-name.md"), RENAMED)
        self.assertEqual(sorted(self.tree(os.path.join(plan_dir, snap))), sorted([
            ".prh-snapshot", "before", "after", "before/edit.md", "after/edit.md", "before/gone.md",
            "after/added.md", "before/docs", "before/docs/old-name.md", "after/notes",
            "after/notes/new-name.md"]), "no binary snapshots, no leftover temp files")
        summary = self.read(plan_dir, "summary.md")
        self.assertIn("feature work", summary)
        self.assertIn("| M, binary | `img.bin` | – | – |", summary)
        self.assertIn("`docs/old-name.md` → `notes/new-name.md`", summary)
        self.assertEqual([n for n in os.listdir(plan_dir) if n.startswith(".")], [])

    def test_rerun_keeps_id_and_removes_stale_snapshots(self):
        plan_dir = self.build()
        plan = self.load(plan_dir)
        plan["title"] = "Feature review"
        plan["num"] = "07"
        plan["decisions"] = [{"id": "merge", "q": "Merge?", "options": [{"v": "yes", "label": "Yes"}]}]
        plan["docs"].insert(1, "notes.md")
        with open(os.path.join(plan_dir, "plan.json"), "w") as f:
            json.dump(plan, f)
        with open(os.path.join(plan_dir, "notes.md"), "w") as f:
            f.write("my notes\n")
        # the branch drops added.md and edits edit.md again
        run_git(self.repo, "checkout", "-q", "t3/feature")
        os.remove(os.path.join(self.repo, "added.md"))
        self.write("edit.md", "# Edit\n\n- one\n- two, edited twice\n")
        self.commit("second pass")
        run_git(self.repo, "checkout", "-q", "main")
        state = self.repo_state()
        again = self.build(pr=None)
        self.assertEqual(state, self.repo_state())
        self.assertEqual(again, plan_dir)
        plan2 = self.load(again)
        self.assertEqual((plan2["id"], plan2["num"], plan2["title"]), ("t3-feature", "07", "Feature review"))
        self.assertEqual(plan2["decisions"][0]["id"], "merge")
        self.assertEqual(plan2["docs"][:2], ["summary.md", "notes.md"])
        self.assertIsNone(plan2["review"]["pr"])
        self.assertNotEqual(plan2["review"]["headSha"], plan["review"]["headSha"])
        self.assertNotIn("added.md", [e["path"] for e in plan2["docs"][2:]])
        self.assertEqual(os.listdir(os.path.join(again, "snapshots")),
                         [plan2["review"]["snapshot"].split("/")[1]], "stale snapshot left behind")
        self.assertEqual(self.snap(again, "edit.md"), "# Edit\n\n- one\n- two, edited twice\n")
        self.assertEqual(self.read(again, "notes.md"), "my notes\n")
        self.assertIn("second pass", self.read(again, "summary.md"))

    def test_refuses_path_escape(self):
        # A crafted tree with a ".." directory: git diff reports "../escape.md".
        blob = run_git(self.repo, "hash-object", "-w", "--stdin", input=b"pwned\n").strip()
        inner = run_git(self.repo, "mktree", input=("100644 blob %s\tescape.md\n" % blob).encode()).strip()
        base_tree = run_git(self.repo, "rev-parse", "main^{tree}").strip()
        listing = run_git(self.repo, "ls-tree", base_tree)
        tree = run_git(self.repo, "mktree", input=(listing + "040000 tree %s\t..\n" % inner).encode()).strip()
        evil = run_git(self.repo, "commit-tree", tree, "-p", "main", "-m", "evil").strip()
        run_git(self.repo, "update-ref", "refs/heads/evil", evil)
        state = self.repo_state()
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(head="evil")
        self.assertIn("escape", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape.md")))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "escape.md")))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "evil")))
        self.assertEqual(state, self.repo_state())

    def test_safe_rel_path(self):
        for bad in ("", "/etc/passwd", "../x", "a/../../x", "a/./b", "a//b", "a\\..\\b", "a\0b", "a/"):
            with self.assertRaises(review_branch.ReviewError):
                review_branch.safe_rel_path(bad)
        for good in ("a.md", "docs/a b.md", "..hidden", "a/..b/c", "ünï/çødé.md"):
            self.assertEqual(review_branch.safe_rel_path(good), good)

    def test_refuses_to_overwrite_other_plans(self):
        os.makedirs(os.path.join(self.plans, "t3-feature"))
        with open(os.path.join(self.plans, "t3-feature", "plan.json"), "w") as f:
            json.dump({"id": "t3-feature", "title": "Hand-written plan", "docs": []}, f)
        with self.assertRaises(review_branch.ReviewError):
            self.build()

    def test_cli_heads_branches_file_and_id(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self._cli_checks()
        self.assertIn("site-refresh", out.getvalue())
        self.assertIn("'nope' is not a commit", err.getvalue())

    def _cli_checks(self):
        branches = os.path.join(self.tmp, "branches.txt")
        with open(branches, "w") as f:
            f.write("# heads\nt3/feature https://github.com/o/r/pull/9\n\n")
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--branches", branches,
                                 "--plans", self.plans])
        self.assertEqual(rc, 0)
        self.assertEqual(self.load(os.path.join(self.plans, "t3-feature"))["review"]["pr"],
                         "https://github.com/o/r/pull/9")
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--head",
                                 "t3/feature=https://github.com/o/r/pull/10", "--plans", self.plans,
                                 "--id", "site-refresh"])
        self.assertEqual(rc, 0)
        plan = self.load(os.path.join(self.plans, "site-refresh"))
        self.assertEqual((plan["id"], plan["title"], plan["review"]["pr"]),
                         ("site-refresh", "Review: t3/feature", "https://github.com/o/r/pull/10"))
        self.assertEqual(review_branch.main(["--repo", self.repo, "--base", "main", "--head", "nope",
                                             "--plans", self.plans]), 1)
        self.assertEqual(review_branch.parse_head("a=b=https://x/y"), ("a=b", "https://x/y"))
        self.assertEqual(review_branch.parse_head("weird=name"), ("weird=name", None))

    # ─── review cycle 1 regressions (generator) ──────────────────────────────

    def tree(self, root):
        """Every file and folder under root, with file bytes."""
        out = {}
        for d, dirs, fs in os.walk(root):
            for name in dirs + fs:
                path = os.path.join(d, name)
                rel = os.path.relpath(path, root)
                if os.path.isdir(path):
                    out[rel] = None
                else:
                    with open(path, "rb") as f:
                        out[rel] = f.read()
        return out

    def save(self, plan_dir, plan):
        with open(os.path.join(plan_dir, "plan.json"), "w") as f:
            json.dump(plan, f)

    def on_feature(self, files, msg="more work"):
        run_git(self.repo, "checkout", "-q", "t3/feature")
        for rel, data in files.items():
            if data is None:
                os.remove(os.path.join(self.repo, rel))
            else:
                self.write(rel, data)
        self.commit(msg)
        run_git(self.repo, "checkout", "-q", "main")

    def plumbing_commit(self, ref, entries, parent="main"):
        """Commit parent's tree with top-level entries [(mode, type, data or sha,
        name bytes)] added or replaced (mode None removes name), built with git plumbing so names the file
        system would reject still work."""
        listing = subprocess.run(["git", "-C", self.repo, "ls-tree", "-z", parent],
                                 capture_output=True, check=True).stdout
        rows = {r.split(b"\t", 1)[1]: r for r in listing.split(b"\0") if r}
        for mode, kind, data, name in entries:
            if mode is None:
                del rows[name]
                continue
            sha = data if kind != "blob" else run_git(self.repo, "hash-object", "-w", "--stdin", input=data).strip()
            rows[name] = b"%s %s %s\t%s" % (mode, kind.encode(), sha.encode(), name)
        tree = run_git(self.repo, "mktree", "-z", input=b"".join(r + b"\0" for r in rows.values())).strip()
        sha = run_git(self.repo, "commit-tree", tree, "-p", parent, "-m", "plumbing").strip()
        run_git(self.repo, "update-ref", "refs/heads/" + ref, sha)
        return sha

    def test_refresh_keeps_hand_written_work(self):
        plan_dir = self.build()
        os.makedirs(os.path.join(plan_dir, "before"))
        with open(os.path.join(plan_dir, "before", "manual.md"), "w") as f:
            f.write("written by hand\n")
        manual = {"path": "manual.md", "before": "before/manual.md", "after": None}
        plan = self.load(plan_dir)
        plan["docs"].append(manual)
        plan["review"]["notes"] = {"by": "reviewer", "tags": ["copy"]}
        self.save(plan_dir, plan)
        self.on_feature({"added.md": None})
        again = self.load(self.build())
        self.assertEqual(self.read(plan_dir, "before/manual.md"), "written by hand\n")
        self.assertIn(manual, again["docs"])
        self.assertEqual(again["review"]["notes"], {"by": "reviewer", "tags": ["copy"]})
        self.assertEqual(again["docs"].count("summary.md"), 1)
        generated = [d["path"] for d in again["docs"] if isinstance(d, dict) and d.get("generated")]
        self.assertEqual(sorted(generated), ["edit.md", "gone.md", "img.bin", "notes/new-name.md"])

    def test_hand_entry_keeps_the_snapshot_it_points_at(self):
        plan_dir = self.build()
        plan = self.load(plan_dir)
        first = plan["review"]["snapshot"]
        mine = {"path": "edit.md", "before": first + "/before/edit.md", "after": first + "/after/edit.md"}
        plan["docs"].append(mine)
        self.save(plan_dir, plan)
        self.on_feature({"edit.md": "# Edit\n\n- later\n"})
        again = self.load(self.build())
        self.assertIn(mine, again["docs"])
        self.assertEqual(self.read(plan_dir, mine["after"]), "# Edit\n\n- one\n- two, edited\n")
        self.assertEqual(sorted(os.listdir(os.path.join(plan_dir, "snapshots"))),
                         sorted(s.split("/")[1] for s in (first, again["review"]["snapshot"])))

    def test_malformed_plan_json_refuses_with_nothing_changed(self):
        plan_dir = self.build()
        good = self.load(plan_dir)
        self.on_feature({"edit.md": "# Edit\n\n- one\n- changed again\n"})
        bad_plans = [dict(good, docs=None), dict(good, decisions={}), dict(good, review=[]),
                     dict(good, review=dict(good["review"], snapshot=5)),
                     dict(good, docs=[42])]
        for bad in bad_plans + ["{not json"]:
            with open(os.path.join(plan_dir, "plan.json"), "w") as f:
                f.write(bad if isinstance(bad, str) else json.dumps(bad))
            state = self.tree(plan_dir)
            with self.assertRaises(review_branch.ReviewError, msg=str(bad)[:60]):
                self.build()
            self.assertEqual(self.tree(plan_dir), state)

    def test_plan_from_an_earlier_layout_is_refused(self):
        plan_dir = self.build()
        plan = self.load(plan_dir)
        del plan["review"]["snapshot"]
        plan["review"]["written"] = ["summary.md"]
        self.save(plan_dir, plan)
        state = self.tree(plan_dir)
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("delete it or use a new --id", str(cm.exception))
        self.assertEqual(self.tree(plan_dir), state)

    # ─── refresh redesign: snapshot folders, lock, cleanup ───────────────────

    def hand_files(self, plan_dir):
        """Everything in the plan folder that is not the generator's."""
        return {k: v for k, v in self.tree(plan_dir).items()
                if k.split(os.sep)[0] not in ("snapshots", "plan.json", "summary.md", ".review-lock")}

    def snapshot_problem(self, plan_dir):
        """None when plan.json points at a run folder holding every file it
        lists and every generated entry names, else what is wrong."""
        plan = self.load(plan_dir)
        snap = plan["review"].get("snapshot")
        if not snap:
            return "plan.json names no snapshot"
        run_dir = os.path.join(plan_dir, snap)
        try:
            with open(os.path.join(run_dir, ".prh-snapshot")) as f:
                listed = json.load(f)
        except OSError:
            return "no manifest in " + snap
        missing = [r for r in listed if not r.endswith(".tmp") and not os.path.isfile(os.path.join(run_dir, r))]
        missing += [e[side] for e in plan["docs"] if isinstance(e, dict) and e.get("generated")
                    for side in ("before", "after")
                    if e[side] and not os.path.isfile(os.path.join(plan_dir, e[side]))]
        return "missing: %s" % missing if missing else None

    def comparable(self, plan_dir):
        """The folder with the run folder's random name and generatedAt taken
        out. The current run folder must be the only one."""
        snap = self.load(plan_dir)["review"]["snapshot"]
        out = {}
        for rel, data in self.tree(plan_dir).items():
            rel = rel.replace(os.sep, "/")
            if rel.startswith("snapshots/"):
                self.assertTrue(rel.startswith(snap), "another run folder is left: " + rel)
                rel = "snapshots/RUN" + rel[len(snap):]
            out[rel] = data
        plan = json.loads(out.pop("plan.json").decode().replace(snap, "snapshots/RUN"))
        plan.pop("generatedAt")
        return out, plan

    def swap_scenario(self):
        """A built plan with a hand-written file, then a branch update that
        turns folder flip/ into a file, file swap into a folder, drops
        added.md, edits edit.md and adds a deep new file."""
        self.on_feature({"flip/child.md": "child\n", "swap": "a file\n"})
        plan_dir = self.build()
        os.makedirs(os.path.join(plan_dir, "before"), exist_ok=True)
        with open(os.path.join(plan_dir, "before", "manual.md"), "w") as f:
            f.write("by hand\n")
        run_git(self.repo, "checkout", "-q", "t3/feature")
        for rel in ("flip/child.md", "swap", "added.md"):
            os.remove(os.path.join(self.repo, rel))
        os.rmdir(os.path.join(self.repo, "flip"))
        self.write("flip", "now a file\n")
        self.write("swap/inner.md", "now a folder\n")
        self.write("edit.md", "# Edit\n\n- three\n")
        self.write("deep/new/file.md", "x\n")
        self.commit("swap places")
        run_git(self.repo, "checkout", "-q", "main")
        return plan_dir

    def test_folder_and_file_swap_places(self):
        plan_dir = self.swap_scenario()
        self.build()
        self.assertEqual(self.snap(plan_dir, "flip"), "now a file\n")
        self.assertEqual(self.snap(plan_dir, "swap/inner.md"), "now a folder\n")
        self.assertEqual(self.read(plan_dir, "before/manual.md"), "by hand\n")
        self.assertIsNone(self.snapshot_problem(plan_dir))

    def test_hardlinked_note_survives_a_refresh_that_adds_its_name(self):
        # Sol's finding 1: a hand-written note hardlinked to a generated
        # snapshot, at a name the branch then adds.
        plan_dir = self.build()
        entry = [e for e in self.load(plan_dir)["docs"] if isinstance(e, dict) and e["path"] == "edit.md"][0]
        note = os.path.join(plan_dir, "after", "later.md")
        os.makedirs(os.path.dirname(note), exist_ok=True)
        os.link(os.path.join(plan_dir, entry["after"]), note)
        with open(note, "rb") as f:
            kept = f.read()
        hand = self.hand_files(plan_dir)
        self.on_feature({"later.md": "theirs\n", "edit.md": "# Edit\n\n- rewritten\n"})
        self.build()
        with open(note, "rb") as f:
            self.assertEqual(f.read(), kept, "the hand-written note was overwritten")
        self.assertEqual(self.hand_files(plan_dir), hand)
        self.assertEqual(self.snap(plan_dir, "later.md"), "theirs\n")
        self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- rewritten\n")

    def test_hand_written_files_outside_snapshots_are_never_touched(self):
        # Sol's finding 4: an old run's .review-staging/ cleanup deleted
        # whatever was in it.
        plan_dir = self.build()
        for rel, data in (("notes.md", b"mine\n"), ("before/manual.md", b"by hand\n"),
                          ("deep/x/y.md", b"y\n"), (".review-staging/junk.bin", b"\0junk")):
            path = os.path.join(plan_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        hand = self.hand_files(plan_dir)
        self.on_feature({"manual.md": "theirs\n", "notes.md": "theirs too\n", "added.md": None})
        self.build()
        self.assertEqual(self.hand_files(plan_dir), hand)
        self.assertEqual(self.snap(plan_dir, "manual.md"), "theirs\n")

    def test_unknown_things_under_snapshots_are_left_alone_with_a_warning(self):
        plan_dir = self.build()
        snaps = os.path.join(plan_dir, "snapshots")
        old_run = self.load(plan_dir)["review"]["snapshot"].split("/")[1]
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        mine = {os.path.join(outside, "keep.md"): "outside\n", os.path.join(snaps, "mine", "x.md"): "x\n",
                os.path.join(snaps, "loose.md"): "loose\n",
                os.path.join(snaps, old_run, "after", "extra.md"): "extra\n"}
        for path, text in mine.items():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        os.symlink(outside, os.path.join(snaps, "link"))
        for run in range(2):  # every later run leaves them too, and says so again
            self.on_feature({"edit.md": "# Edit\n\n- pass %d\n" % run})
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.build()
            for path, text in mine.items():
                self.assertEqual(self.read(plan_dir, path), text)
            self.assertTrue(os.path.islink(os.path.join(snaps, "link")))
            self.assertEqual(os.listdir(os.path.join(snaps, old_run)), ["after"], "its own files are gone")
            self.assertEqual(os.listdir(os.path.join(snaps, old_run, "after")), ["extra.md"])
            for name in ("mine", "loose.md", "link", old_run):
                self.assertIn(name, err.getvalue())
            self.assertIsNone(self.snapshot_problem(plan_dir))

    def test_a_manifest_never_reaches_outside_its_folder(self):
        plan_dir = self.build()
        snaps = os.path.join(plan_dir, "snapshots")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        keep = {os.path.join(outside, "target.md"): "outside\n", os.path.join(plan_dir, "hand.md"): "hand\n",
                os.path.join(outside, "listed.json"): json.dumps(["x.md"])}
        for path, text in keep.items():
            with open(path, "w") as f:
                f.write(text)
        evil = os.path.join(snaps, "evil")
        os.makedirs(evil)
        os.symlink(outside, os.path.join(evil, "via"))
        with open(os.path.join(evil, "ok.md"), "w") as f:
            f.write("listed and inside\n")
        with open(os.path.join(evil, ".prh-snapshot"), "w") as f:
            json.dump(["../../hand.md", "../../../outside/target.md", "via/target.md", "via",
                       os.path.join(outside, "target.md"), "ok.md", 5, None, "a\\..\\b"], f)
        # a manifest that is itself a link is not a manifest
        linked = os.path.join(snaps, "linked")
        os.makedirs(linked)
        os.symlink(os.path.join(outside, "listed.json"), os.path.join(linked, ".prh-snapshot"))
        with open(os.path.join(linked, "x.md"), "w") as f:
            f.write("x\n")
        self.on_feature({"edit.md": "# Edit\n\n- again\n"})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.build()
        for path, text in keep.items():
            self.assertEqual(self.read(plan_dir, path), text)
        self.assertTrue(os.path.islink(os.path.join(evil, "via")))
        self.assertEqual(sorted(os.listdir(evil)), ["via"], "only the listed file inside goes")
        self.assertEqual(sorted(os.listdir(linked)), [".prh-snapshot", "x.md"])
        self.assertIn("evil", err.getvalue())
        self.assertIn("linked", err.getvalue())

    def test_killed_refresh_leaves_a_complete_snapshot_and_the_next_run_finishes(self):
        # Sol's findings 2 and 3 and partial crash recovery: kill the run
        # right after each file-system step, then check plan.json, the
        # hand-written files, and that the next run gives the clean result.
        plan_dir = self.swap_scenario()
        saved = os.path.join(self.tmp, "saved")
        shutil.copytree(plan_dir, saved)
        ref_plans = os.path.join(self.tmp, "plans-ref")
        shutil.copytree(saved, os.path.join(ref_plans, "t3-feature"))
        ref_dir = self.build(plans=ref_plans)
        hand = self.hand_files(saved)
        args = json.dumps([self.repo, "main", "t3/feature", "https://github.com/o/r/pull/17", self.plans])
        lock = os.path.join(plan_dir, ".review-lock")
        late = ["after", "deep", "new", "file.md"]  # a name the branch adds
        for kill_at in range(1, 400):
            where = "killed after step %d" % kill_at
            shutil.rmtree(plan_dir)
            shutil.copytree(saved, plan_dir)
            proc = subprocess.run([sys.executable, "-c", KILL_CHILD, HERE, str(kill_at), args],
                                  capture_output=True)
            if proc.returncode == 0:
                break
            self.assertEqual(proc.returncode, 9, proc.stderr.decode())
            self.assertEqual(self.hand_files(plan_dir), hand, where)
            problem = self.snapshot_problem(plan_dir)
            # a hand-written file put, after the kill, at a name the killed
            # run meant to write (Sol's finding 2: the retry overwrote it)
            top = next((n for n in range(1, len(late) + 1)
                        if not os.path.lexists(os.path.join(plan_dir, *late[:n]))), None)
            if top:
                os.makedirs(os.path.join(plan_dir, *late[:-1]), exist_ok=True)
                with open(os.path.join(plan_dir, *late), "w") as f:
                    f.write("by hand\n")
            if os.path.exists(lock):
                with self.assertRaises(review_branch.ReviewError) as cm:
                    self.build()
                self.assertIn("if no run is active", str(cm.exception))
                os.unlink(lock)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.build()
            if top:
                self.assertEqual(self.read(plan_dir, os.path.join(*late)), "by hand\n", where)
                if top < len(late):
                    shutil.rmtree(os.path.join(plan_dir, *late[:top]))
                else:
                    os.unlink(os.path.join(plan_dir, *late))
            self.assertIsNone(problem, where)
            self.assertEqual(err.getvalue(), "", where)
            self.assertEqual(self.comparable(plan_dir), self.comparable(ref_dir), where)
        self.assertGreater(kill_at, 30)
        expected = self.comparable(ref_dir)
        self.assertEqual(self.comparable(plan_dir), expected)
        # a failure part way says to run again, and the next run finishes
        shutil.rmtree(plan_dir)
        shutil.copytree(saved, plan_dir)
        with mock.patch("os.replace", side_effect=OSError("disk full")), \
                self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("Run the same command again", str(cm.exception))
        self.assertIsNone(self.snapshot_problem(plan_dir))
        self.assertEqual(self.hand_files(plan_dir), hand)
        self.build()
        self.assertEqual(self.comparable(plan_dir), expected)

    def test_a_second_run_is_refused_while_the_first_holds_the_lock(self):
        # Sol's finding 3: two refreshes at once used to share .review-staging/.
        plan_dir = self.build()
        self.on_feature({"edit.md": "# Edit\n\n- first run\n"})
        args = json.dumps([self.repo, "main", "t3/feature", None, self.plans])
        proc = subprocess.Popen([sys.executable, "-c", PAUSE_CHILD, HERE, args], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline().strip(), b"ready")
            state = self.tree(plan_dir)
            with self.assertRaises(review_branch.ReviewError) as cm:
                self.build()
            self.assertIn("locked by another run (pid %d, started " % proc.pid, str(cm.exception))
            self.assertIn("if no run is active", str(cm.exception))
            self.assertEqual(self.tree(plan_dir), state, "the refused run changed the folder")
            _, err = proc.communicate(b"\n", timeout=120)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        self.assertEqual(proc.returncode, 0, err.decode())
        self.assertIsNone(self.snapshot_problem(plan_dir))
        self.assertEqual(self.snap(plan_dir, "edit.md"), "# Edit\n\n- first run\n")
        self.assertEqual(len(os.listdir(os.path.join(plan_dir, "snapshots"))), 1)
        self.assertFalse(os.path.exists(os.path.join(plan_dir, ".review-lock")))
        self.build()  # the lock is gone, so the next run goes ahead
        self.assertIsNone(self.snapshot_problem(plan_dir))

    def test_repo_identity_is_exact(self):
        plan_dir = self.build()
        spaced = self.repo + " "   # another repository, one space longer
        run_git(self.tmp, "clone", "-q", self.repo, spaced)
        run_git(spaced, "branch", "t3/feature", "origin/t3/feature")
        state = self.tree(plan_dir)
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(repo=spaced, base="origin/main")
        self.assertIn("--id", str(cm.exception))
        self.assertEqual(self.tree(plan_dir), state)
        # a plan whose identity is missing is refused, not adopted
        good = self.load(plan_dir)
        for key in ("repo", "head"):
            plan = copy.deepcopy(good)
            del plan["review"][key]
            self.save(plan_dir, plan)
            state = self.tree(plan_dir)
            with self.assertRaises(review_branch.ReviewError) as cm:
                self.build()
            self.assertIn("review.%s is missing" % key, str(cm.exception))
            self.assertEqual(self.tree(plan_dir), state)

    def test_repo_path_that_is_not_utf8_is_refused(self):
        # Sol's finding 5: the path was decoded with replacement characters,
        # so two such repositories could share one identity. APFS will not
        # create such a folder, so git's answer is replaced with one.
        real_run = subprocess.run

        def fake(cmd, **kw):
            proc = real_run(cmd, **kw)
            if "--show-toplevel" in cmd:
                proc.stdout = b"/srv/r\xe9po\n"
            return proc

        with mock.patch.object(review_branch.subprocess, "run", fake), \
                self.assertRaises(review_branch.ReviewError) as cm:
            self.build()
        self.assertIn("not valid UTF-8", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))

    def test_non_utf8_names_are_refused(self):
        # a deleted name and a different added name that would both read as "x\ufffd.md"
        self.plumbing_commit("nu-base", [(b"100644", "blob", b"old\n", b"x\xe9.md")])
        self.plumbing_commit("nu-head", [(None, None, None, b"x\xe9.md"),
                                         (b"100644", "blob", b"new\nlines\n", b"x\xe8.md")], parent="nu-base")
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(base="nu-base", head="nu-head")
        self.assertIn("not valid UTF-8", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.plans, "nu-head")))

    def test_distinct_heads_never_share_a_plan(self):
        run_git(self.repo, "branch", "notes/new", "t3/feature")
        run_git(self.repo, "branch", "notes-new", "main")
        first = self.build(head="notes/new")
        plan = self.load(first)
        plan["title"] = "Notes rewrite"
        plan["decisions"] = [{"id": "merge"}]
        self.save(first, plan)
        state = self.tree(first)
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(head="notes-new")
        self.assertIn("--id", str(cm.exception))
        self.assertEqual(self.tree(first), state)
        other = self.load(self.build(head="notes-new", plan_id="notes-new-2"))
        self.assertEqual((other["title"], other["decisions"]), ("Review: notes-new", []))
        # the same head in another repository is a different plan too
        clone = os.path.join(self.tmp, "clone")
        run_git(self.tmp, "clone", "-q", self.repo, clone)
        run_git(clone, "branch", "notes/new", "origin/notes/new")
        with self.assertRaises(review_branch.ReviewError):
            self.build(repo=clone, base="origin/main", head="notes/new")
        self.assertEqual(self.tree(first), state)

    def test_partial_clone_is_never_fetched_from(self):
        run_git(self.repo, "config", "uploadpack.allowFilter", "true")
        clone = os.path.join(self.tmp, "partial")
        run_git(self.tmp, "clone", "-q", "--no-local", "--filter=blob:none", "--no-checkout",
                "file://" + self.repo, clone)
        run_git(clone, "branch", "t3/feature", "origin/t3/feature")
        objects = lambda: self.tree(os.path.join(clone, ".git", "objects"))
        state = objects()
        with self.assertRaises(review_branch.ReviewError) as cm:
            self.build(repo=clone, base="origin/main")
        self.assertIn("partial clone", str(cm.exception))
        self.assertIn("fetch", str(cm.exception))
        self.assertEqual(objects(), state, "the generator fetched objects")
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))
        # a git that ignores GIT_NO_LAZY_FETCH (before 2.45.1) still cannot
        # fetch: GIT_ALLOW_PROTOCOL is set and empty, so no transport is allowed
        env = {k: v for k, v in review_branch.GIT_ENV.items() if k != "GIT_NO_LAZY_FETCH"}
        with mock.patch.object(review_branch, "GIT_ENV", env):
            with self.assertRaises(review_branch.ReviewError):
                self.build(repo=clone, base="origin/main")
        self.assertEqual(objects(), state, "the generator fetched objects")
        self.assertFalse(os.path.exists(os.path.join(self.plans, "t3-feature")))

    def test_awkward_filenames(self):
        self.plumbing_commit("odd", [
            (b"100644", "blob", b"# Tab\n\ntext\n", b"tab\there.md")])
        plan_dir = self.build(head="odd")
        entries = {e["path"]: e for e in self.load(plan_dir)["docs"][1:]}
        self.assertEqual(entries["tab\there.md"]["status"], "A")
        self.assertEqual(self.snap(plan_dir, "tab\there.md"), "# Tab\n\ntext\n")
        summary = self.read(plan_dir, "summary.md")
        self.assertIn("`tab\\x09here.md`", summary)
        self.assertNotIn("\t", summary)
        # names that would land on one file on APFS are refused
        nfc, nfd = "café.md".encode(), "cafe\u0301.md".encode()
        inner = run_git(self.repo, "mktree", input=("100644 blob %s\tb.md\n" % run_git(
            self.repo, "hash-object", "-w", "--stdin", input=b"two\n").strip()).encode()).strip()
        two = lambda name: (b"100644", "blob", b"two\n", name)
        for first, second in ((nfc, two(nfd)), (nfc, two("CAFÉ.md".encode())),
                              (b"x\xe9.md", two(b"x\xe8.md")),  # not UTF-8: refused
                              (nfc, (b"040000", "tree", inner, "Café.md".encode()))):
            self.plumbing_commit("alias", [(b"100644", "blob", b"one\n", first), second])
            with self.assertRaises(review_branch.ReviewError, msg=repr(second[3])):
                self.build(head="alias")
            self.assertFalse(os.path.exists(os.path.join(self.plans, "alias")))

    def test_gitlink_and_mode_changes_are_listed(self):
        run_git(self.repo, "config", "diff.ignoreSubmodules", "all")
        main_sha = run_git(self.repo, "rev-parse", "main").strip()
        feature_sha = run_git(self.repo, "rev-parse", "t3/feature").strip()
        script = b"#!/bin/sh\necho hi\n"
        self.plumbing_commit("gl-base", [(b"160000", "commit", main_sha, b"sub"),
                                         (b"100644", "blob", script, b"run.sh")])
        self.plumbing_commit("gl-head", [(b"160000", "commit", feature_sha, b"sub"),
                                         (b"100755", "blob", script, b"run.sh")], parent="gl-base")
        plan_dir = self.build(base="gl-base", head="gl-head")
        entries = {e["path"]: e for e in self.load(plan_dir)["docs"][1:]}
        self.assertEqual((entries["sub"]["status"], entries["sub"]["oldMode"], entries["sub"]["newMode"]),
                         ("binary", "160000", "160000"))
        self.assertEqual((entries["run.sh"]["status"], entries["run.sh"]["oldMode"], entries["run.sh"]["newMode"]),
                         ("M", "100644", "100755"))

    def test_binary_blobs_are_not_read(self):
        calls = []
        real = review_branch.blob

        def spy(*args):
            calls.append(args)
            return real(*args)

        with mock.patch.object(review_branch, "blob", spy):
            self.build()
        ids = {run_git(self.repo, "rev-parse", ref + ":img.bin").strip() for ref in ("main", "t3/feature")}
        self.assertTrue(calls)
        for args in calls:
            self.assertFalse(ids & set(args) or "img.bin" in args, args)

    def test_cli_pr_flag(self):
        rc = review_branch.main(["--repo", self.repo, "--base", "main", "--head", "t3/feature",
                                 "--pr", "https://github.com/o/r/pull/17", "--plans", self.plans])
        self.assertEqual(rc, 0)
        self.assertEqual(self.load(os.path.join(self.plans, "t3-feature"))["review"]["pr"],
                         "https://github.com/o/r/pull/17")
        for extra in (["--head", "t3/feature=https://x.test/1", "--pr", "https://x.test/2"],
                      ["--head", "a", "--head", "b", "--pr", "https://x.test/3"],
                      ["--head", "t3/feature", "--title", "Gone"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                review_branch.main(["--repo", self.repo, "--base", "main", "--plans", self.plans] + extra)


if __name__ == "__main__":
    unittest.main()
