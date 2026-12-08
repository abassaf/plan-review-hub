#!/usr/bin/env python3
"""Tests for the review diff engine, prh/diff.py: markdown blocks, alignment,
word diffs, code diffs and the fallback.

Standard library only. Run: python3 -m unittest skills/plan-review-hub/scripts/test_diff.py
"""

import collections
import copy
import difflib
import itertools
import json
import os
import random
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from prh import diff  # noqa: E402
from bench_hub import resume_pair  # noqa: E402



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
        self.assertEqual((blocks[8]["lang"], blocks[8]["content"], blocks[8]["closed"]), ("py", "code()\n", True))
        self.assertEqual(blocks[9]["content"], "quoted more")
        # text is the exact source of each block
        lines = md.split("\n")
        for b in blocks:
            self.assertEqual(b["text"], "\n".join(lines[b["line"] - 1:b["end"]]))

    def test_unclosed_fence_runs_to_end(self):
        blocks = diff.parse_blocks("text\n\n~~~\nnot closed\n# not a heading\n")
        self.assertEqual(blocks[-1]["type"], "fence")
        self.assertFalse(blocks[-1]["closed"])
        self.assertEqual(blocks[-1]["content"], "not closed\n# not a heading\n")

    def test_a_control_character_is_text_and_only_a_cr_lf_ends_a_line(self):
        # Sol's cycle 2 fixture: a VT and a CR before a CR LF, and a CR that ends the file
        blocks = diff.parse_blocks("New\x0b\r\r\n\nTail\r")
        self.assertEqual([(b["type"], b["content"], b["line"]) for b in blocks],
                         [("paragraph", "New\x0b\r", 1), ("paragraph", "Tail\r", 3)])
        # only spaces and tabs are trimmed, in every kind of block
        text = ("# Head\x0b \n\n\x0c- one\x1f\n  \x1cmore\r\r\n\n> quote\x1d\n\n"
                "| a\x0b | \x0cb |\n|---|---|\n\nwrapped\x1e\n\x0b\nlines \t\n")
        self.assertEqual([(b["type"], b["content"]) for b in diff.parse_blocks(text)], [
            ("heading", "Head\x0b"), ("paragraph", "\x0c- one\x1f \x1cmore\r"), ("quote", "quote\x1d"),
            ("table_row", "| a\x0b | \x0cb |"), ("table_row", "|---|---|"), ("paragraph", "wrapped\x1e \x0b lines")])
        self.assertEqual(diff.parse_blocks(text)[3]["cells"], ["a\x0b", "\x0cb"])
        # a line of control characters alone is not blank: it is a paragraph
        self.assertEqual([b["content"] for b in diff.parse_blocks("a\n\n\x0b\n\n\r\r\n\nb\n")], ["a", "\x0b", "\r", "b"])
        # a line that is not shown can't hold one: with one, it is not a fence's opening
        # line, a table's delimiter row or the line that closes the frontmatter
        self.assertEqual([b["type"] for b in diff.parse_blocks("```py\x0b\ncode\n")], ["paragraph"])
        self.assertEqual([b["type"] for b in diff.parse_blocks("```\x7f\n")], ["paragraph"])
        self.assertEqual([b["separator"] for b in diff.parse_blocks("| a |\n|---\x0b|\n|---|\n")], [False, False, True])
        self.assertEqual([(b["type"], b["content"]) for b in diff.parse_blocks("---\nk: v\n---\r\r\nbody\n")],
                         [("hr", ""), ("paragraph", "k: v ---\r body")])
        self.assertEqual([b["type"] for b in diff.parse_blocks("---\r\nk: v\r\n---\r\nbody\r\n")], ["frontmatter", "paragraph"])
        # a file with CR LF line endings gives the blocks of the same file with LF ones
        # (a fence and the frontmatter keep their lines as written)
        text = "# T\n\npara one\nwraps\n\n- a\n  b\n1. c\n\n> q\n\n| a | b |\n|---|---|\n\n---\n"
        self.assertEqual([(b["type"], b["content"], b["text"], b.get("cells")) for b in diff.parse_blocks(text.replace("\n", "\r\n"))],
                         [(b["type"], b["content"], b["text"], b.get("cells")) for b in diff.parse_blocks(text)])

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
        words = changed(ops)[0]["words"][0]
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
        self.assertIn(("ins", "an isolated"), ops[0]["words"][0])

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
        # a table row's words are compared cell by cell
        self.assertEqual(ch[0]["words"], [[("equal", "Domain")], [("equal", "$"), ("del", "15"), ("ins", "18")]])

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



def rewritten_runs(runs, size, heading, words_per_line=(10, 16)):
    """runs changed runs of size similar lines (long, so pairing them is
    costly), each run after an unchanged heading line."""
    rng = random.Random(4)
    words = "the a of to and in plan hub page server note save branch change test budget render".split()
    before, after = [], []
    for r in range(runs):
        before.append(heading % r)
        after.append(heading % r)
        for _ in range(size):
            line = " ".join(rng.choice(words) for _ in range(rng.randint(*words_per_line)))
            before.append("- %s.\n" % line)
            after.append("- %s, edited.\n" % line.replace(" the ", " a "))
    return "".join(before), "".join(after)


class Spy:
    """Patches the engine's Budget: each one made is kept in .budgets, every charge
    refused in .refused as (work, what was left), the units charged by each function
    in .by, and the matchers of the searches started in .searches. units, when given,
    replaces MAX_WORK."""

    def __init__(self, units=None):
        self.units = units
        self.budgets, self.refused, self.searches, self.by = [], [], [], {}

    def __enter__(self):
        spy = self
        init, charge, search = diff.Budget.__init__, diff.Budget.charge, diff._Matcher.find_longest_match

        def made(b, units=None):
            init(b, units)
            spy.budgets.append(b)

        def charged(b, work):
            step = sys._getframe(1).f_code.co_name
            try:
                charge(b, work)
            except diff.Spent:
                spy.refused.append((work, b.left))
                raise
            spy.by[step] = spy.by.get(step, 0) + work

        def counted(sm, *args):
            spy.searches.append(sm)
            return search(sm, *args)

        self.patches = [mock.patch.object(diff.Budget, "__init__", made),
                        mock.patch.object(diff.Budget, "charge", charged),
                        mock.patch.object(diff._Matcher, "find_longest_match", counted)]
        if self.units is not None:
            self.patches.append(mock.patch.object(diff, "MAX_WORK", self.units))
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()

    def check(self, case):
        """Every budget stayed within its units, and every refusal took nothing."""
        for b in self.budgets:
            case.assertGreaterEqual(b.left, 0)
            case.assertEqual(b.spent, sum(self.by.values()) if len(self.budgets) == 1 else b.spent)
        for work, left in self.refused:
            case.assertGreater(work, left)


def need(fn, *args, **kw):
    """The units fn(*args) charges with nothing to stop it."""
    with Spy(float("inf")) as spy:
        fn(*args, **kw)
    return spy.budgets[0].spent


class BudgetTests(unittest.TestCase):
    """One budget bounds a whole file's work, and each step is charged before it
    runs: a step the balance can't pay for never runs, and the file is then the
    plain unified diff, whatever step that was. No test here times anything:
    bench_hub.py does."""

    def test_a_charge_past_the_balance_is_refused_and_takes_nothing(self):
        b = diff.Budget(100)
        with self.assertRaises(diff.Spent):
            b.charge(101)
        self.assertEqual((b.left, b.spent), (100, 0))
        b.charge(100)
        with self.assertRaises(diff.Spent):
            b.charge(1)
        self.assertEqual((b.left, b.spent), (0, 100))
        self.assertEqual((diff.Budget().left, diff.Budget(0).left), (diff.MAX_WORK, 0))

    def test_a_search_charges_each_step_before_taking_it(self):
        theirs = lambda a, b, *r: difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(*r)  # noqa: E731
        # no pair of a is in b: its pairs are one stretch, taken in one step, and the
        # search for one item stops at the first item of a that b holds
        a, b = ["x\n", "gone\n", "y\n"], ["y\n", "y\n", "x\n"]
        setup = diff._CALL + diff._ITEM * 6
        first = diff._GROUPS * (6 + 4) + diff._SEARCH + 2 * diff._SCAN  # (+ 4: the groups' set-up)
        budget = diff.Budget()
        sm = diff._Matcher(a, b, budget)
        self.assertEqual(budget.spent, setup)
        self.assertEqual(sm.find_longest_match(0, 3, 0, 3), theirs(a, b, 0, 3, 0, 3))
        self.assertEqual(budget.spent, setup + first)
        # the groups are made once; in b[0:2] "x\n" has no place, so "gone\n" and "y\n" are scanned too
        self.assertEqual(sm.find_longest_match(0, 3, 0, 2), theirs(a, b, 0, 3, 0, 2))
        self.assertEqual(budget.spent, setup + first + diff._SEARCH + 4 * diff._SCAN)
        with Spy() as spy:
            budget = diff.Budget(setup + first - 1)
            with self.assertRaises(diff.Spent):
                diff._Matcher(a, b, budget).find_longest_match(0, 3, 0, 3)
        # charged for the stretch it took, and refused the item
        self.assertEqual((budget.left, budget.spent), (diff._SCAN - 1, setup + first - diff._SCAN))
        self.assertEqual(spy.refused, [(diff._SCAN, diff._SCAN - 1)])
        with self.assertRaises(diff.Spent):
            diff._Matcher(a, b, diff.Budget(setup - 1))
        # a pair with several places costs _OCC for each place in the range searched
        a, b = [1, 2, 1, 2], [1, 2, 1, 2, 1, 2]
        budget = diff.Budget()
        sm = diff._Matcher(a, b, budget)
        self.assertEqual(sm.find_longest_match(0, 4, 0, 6), theirs(a, b, 0, 4, 0, 6))
        self.assertEqual(budget.spent, diff._CALL + diff._ITEM * 10 + diff._GROUPS * 14 + diff._SEARCH
                         + 3 * diff._SCAN + 8 * diff._OCC)
        # pairs at 2 and 3 only: each of the three pairs of a has its places cut to that range
        self.assertEqual(sm.find_longest_match(0, 4, 2, 5), theirs(a, b, 0, 4, 2, 5))
        self.assertEqual(budget.spent, diff._CALL + diff._ITEM * 10 + diff._GROUPS * 14 + 2 * diff._SEARCH
                         + 6 * diff._SCAN + 11 * diff._OCC + 3 * diff._CUT)
        # a range that holds no pair costs no place, and no pair costs less than its scan:
        # three pairs scanned and cut, then two items looked up
        self.assertEqual(sm.find_longest_match(0, 4, 3, 4), theirs(a, b, 0, 4, 3, 4))
        self.assertEqual(budget.spent, diff._CALL + diff._ITEM * 10 + diff._GROUPS * 14 + 3 * diff._SEARCH
                         + 11 * diff._SCAN + 11 * diff._OCC + 6 * diff._CUT)
        # one it can't pay for is refused, after the items scanned so far are charged
        some = diff._CALL + diff._ITEM * 10 + diff._GROUPS * 14 + diff._SEARCH + diff._SCAN + 3 * diff._OCC
        budget = diff.Budget(some + 1)
        with self.assertRaises(diff.Spent):
            diff._Matcher(a, b, budget).find_longest_match(0, 4, 0, 6)
        self.assertEqual((budget.left, budget.spent), (1, some))
        # nothing in common: every item of a is looked up
        budget = diff.Budget()
        self.assertEqual(diff._Matcher([1, 2, 3], [4, 5], budget).find_longest_match(0, 3, 0, 2), theirs([1, 2, 3], [4, 5], 0, 3, 0, 2))
        self.assertEqual(budget.spent, diff._CALL + diff._ITEM * 5 + diff._GROUPS * 9 + diff._SEARCH + 4 * diff._SCAN)
        # a long sequence is searched by fours first, then by pairs: two sizes of group
        a, b = list(range(120)), list(range(60, 180))
        budget = diff.Budget()
        self.assertEqual(diff._Matcher(a, b, budget).find_longest_match(0, 120, 0, 120), theirs(a, b, 0, 120, 0, 120))
        # by fours: one stretch b lacks, then one run of 57 fours, each a place after the last
        self.assertEqual(budget.spent, diff._CALL + diff._ITEM * 240 + diff._GROUPS * (2 * 240 + 4) + diff._SEARCH
                         + 2 * diff._SCAN)
        # a range too short for a four holds no place of one: each of the 117 fours of a
        # costs its scan and its cut, and each of the 119 pairs those and its one place
        a = b = [0] * 120
        budget = diff.Budget()
        self.assertEqual(diff._Matcher(a, b, budget).find_longest_match(0, 120, 60, 62), theirs(a, b, 0, 120, 60, 62))
        self.assertEqual(budget.spent, diff._CALL + diff._ITEM * 240 + diff._GROUPS * (2 * 240 + 4) + diff._SEARCH
                         + (117 + 119) * (diff._SCAN + diff._CUT) + 119 * diff._OCC)

    def test_the_search_matches_difflib(self):
        rng = random.Random(2)
        for long in (diff._LONG, 3):  # 3: short sequences are searched by fours too
            with mock.patch.object(diff, "_LONG", long):
                for case in range(1500):
                    if case % 3:
                        k = rng.randint(1, 6)
                        a = [rng.randint(0, k) for _ in range(rng.randint(0, 40))]
                        b = [rng.randint(0, k) for _ in range(rng.randint(0, 40))]
                    else:  # mostly distinct items, with parts moved, dropped and repeated: long runs
                        a = list(range(rng.randint(0, 60)))
                        b = list(a)
                        for _ in range(rng.randint(0, 5)):
                            i, j, at = (rng.randint(0, len(b)) for _ in range(3))
                            part = b[min(i, j):max(i, j)]
                            b = b[:min(i, j)] + b[max(i, j):] if rng.random() < .5 else b
                            b[at:at] = part if rng.random() < .7 else [-1]
                    theirs = difflib.SequenceMatcher(None, a, b, autojunk=False)
                    ours = diff._Matcher(a, b, diff.Budget(float("inf")))
                    self.assertEqual(ours.get_opcodes(), theirs.get_opcodes(), (a, b))
                    (alo, ahi), (blo, bhi) = (sorted(rng.randint(0, len(s)) for _ in range(2)) for s in (a, b))
                    self.assertEqual(ours.find_longest_match(alo, ahi, blo, bhi),
                                     theirs.find_longest_match(alo, ahi, blo, bhi), (a, b, alo, ahi, blo, bhi))

    def test_a_ratio_the_balance_cant_pay_for_is_not_scored(self):
        a, b = list("abcdefgh"), list("abcdxfgh")
        setup = diff._CALL + (diff._ITEM + diff._QUICK) * 16
        self.assertEqual(diff._ratio(a, b, diff.Budget()), 0.875)
        with Spy() as spy:
            with self.assertRaises(diff.Spent):
                diff._ratio(a, b, diff.Budget(setup))
        self.assertEqual((len(spy.searches), spy.refused), (1, [(diff._GROUPS * 20, 0)]))
        # nor is its quick_ratio, when the balance pays only for the set-up
        with Spy() as spy, mock.patch.object(difflib.SequenceMatcher, "quick_ratio",
                                             side_effect=AssertionError("unpaid quick_ratio")):
            with self.assertRaises(diff.Spent):
                diff._ratio(a, b, diff.Budget(diff._CALL + diff._ITEM * 16))
        self.assertEqual(spy.refused, [(diff._QUICK * 16, 0)])

    def test_a_changed_line_is_stripped_once_and_charged_for_it_first(self):
        # a line's indentation costs its length once, however many lines the line is
        # weighed against: without it the same file costs _STRIP less for each character
        # (and _SAME less, for the line as one of the file's)
        after = "y\n" * 50
        plain = need(diff.code_diff, "x\n", after)
        for space in (" ", "\t", "\u2003", "\u3000"):
            for line in (space * 4000 + "x\n", "x" + space * 4000 + "\n"):
                self.assertEqual(need(diff.code_diff, line, after) - plain, (diff._STRIP + diff._SAME) * 4000, repr(line[:3]))
        # the charge comes before the stripping, and before the lines are matched or paired
        a, b = [" " * 4000 + "x\n"], ["y\n"] * 50
        rows, strip = diff._ROW * 51, diff._STRIP * 4051
        with Spy() as spy:
            budget = diff.Budget(rows + strip - 1)
            with self.assertRaises(diff.Spent):
                diff._hunks(a, b, [("replace", 0, 1, 0, 50)], 3, budget)
        self.assertEqual((budget.spent, spy.refused, spy.searches), (rows, [(strip, strip - 1)], []))
        total = need(diff.code_diff, "".join(a), "".join(b))
        with Spy(total - 1):
            self.assertTrue(diff.code_diff("".join(a), "".join(b))["too_large"])
        with Spy(total):
            self.assertFalse(diff.code_diff("".join(a), "".join(b))["too_large"])

    def test_exact_twins_are_taken_from_their_queue_in_one_step_each(self):
        # 1,250 equal bullets and 1,250 headings moved past 2,503 other headings. Each
        # moved block is taken from the front of its key's queue in one step: taking it
        # from a list (pop(0)) moved every twin still queued, 780,625 moves for the bullets
        taken = []

        class Queue(collections.deque):
            def popleft(self):
                taken.append(len(self))
                return super().popleft()

        moved = [line for i in range(1250) for line in ("- duplicate\n", "# moved %d\n" % i)]
        anchors = ["# anchor %d\n" % i for i in range(2503)]
        ba, bb = diff.parse_blocks("".join(moved + anchors)), diff.parse_blocks("".join(anchors + moved))
        with mock.patch.object(diff.collections, "deque", Queue):
            ops = diff.align(ba, bb)
        self.assertEqual([o["op"] for o in ops].count("move"), 2500)
        self.assertEqual([(o["a"], o["score"]) for o in ops if o["op"] == "move"], [(i, 1.0) for i in range(2500)])
        # 2,500 steps: the bullets' queue from 1,250 down to 1, and 1,250 queues of one heading
        self.assertEqual(sorted(taken), sorted(list(range(1, 1251)) + [1] * 1250))

    def test_equal_items_are_made_one_object_and_charged_by_length_first(self):
        a, b, seen = ["x" * 50, "y"], ["".join(["x"] * 50), "z"], {}
        self.assertIsNot(a[0], b[0])
        budget = diff.Budget()
        sa, sb = diff._shared(budget, a, seen), diff._shared(budget, b, seen)
        self.assertEqual((sa, sb), (a, b))
        self.assertIs(sa[0], sb[0])
        self.assertEqual(budget.spent, 2 * (diff._EACH * 2 + diff._SAME * 51))
        # one unit short, nothing is read
        budget, seen = diff.Budget(diff._EACH * 2 + diff._SAME * 51 - 1), {}
        with self.assertRaises(diff.Spent):
            diff._shared(budget, a, seen)
        self.assertEqual((budget.spent, seen), (0, {}))

    def test_every_matcher_is_given_equal_items_as_one_object(self):
        # lines, block keys, words, tokens and stripped lines: two equal items of the two
        # sequences are the same object, so a matcher's look-ups never read their text.
        # (A line weighed by its characters is a str: its items are single characters.)
        # The blocks' keys hold their texts as one object each, before they are matched
        made, keyed = [], []
        init, opcodes = diff._Matcher.__init__, diff._opcodes

        def spy(sm, a, b, budget):
            made.append((a, b))
            init(sm, a, b, budget)

        def matched(a, b, *rest):
            keyed.extend(k[-1] for k in a + b if isinstance(k, tuple))
            return opcodes(a, b, *rest)

        long = "word " * 30
        before = ("# T\n\n" + long + "one\n\n" + long + "two\n\n- " + long + "\n- " + long + "\n\n| a | " + long + " |\n\n"
                  "```\n    " + long + "\nx = 1\n" + long + "\n```\n\nmoved " + long + "\n")
        after = ("# T\n\nmoved " + long + "\n\n" + long + "three\n\n" + long + "four\n\n- " + long + "\n\n| a | " + long
                 + " | b |\n\n```\n" + long + "\nx = 2\n  " + long + "\n```\n")
        with mock.patch.object(diff._Matcher, "__init__", spy), mock.patch.object(diff, "_opcodes", matched):
            self.assertFalse(diff.diff_markdown(before, after)["too_large"])
            self.assertFalse(diff.code_diff(before, after)["too_large"])
        lists = [a + b for a, b in made if not isinstance(a, str)]
        self.assertGreater(len(lists), 12)
        self.assertGreater(len(made), len(lists))
        self.assertGreater(len(keyed), len(set(keyed)))
        for items in lists + [keyed]:
            seen = {}
            for item in items:
                self.assertIs(seen.setdefault(item, item), item, repr(item)[:60])

    def test_equal_long_words_are_read_once_however_many_blocks_they_are_weighed_against(self):
        # Sol's cycle 2 fixture: 180 paragraphs, each one long word and two short ones, all
        # edited, so each is weighed against 180 others. The long words are equal but were
        # 360 objects, and each look-up of one in a matcher read it again: 32,400 times
        # its length. Each is read once now, when the file's equal words are made one
        # object, whatever the words' length; that pass is charged for each character.
        read = []

        class Word(str):
            __hash__ = str.__hash__

            def __eq__(self, other):
                read.append(len(self))
                return str.__eq__(self, other)

        tokens = diff._tokens
        results = []
        for length in (2300, 4600):
            before, after = ("".join("\U00020000" * length + f" steady {side}{i:03d}\n\n" for i in range(180))
                             for side in ("old", "new"))
            ba, bb = diff.parse_blocks(before), diff.parse_blocks(after)
            del read[:]
            with Spy(float("inf")) as spy, mock.patch.object(diff, "_tokens", lambda s: [Word(t) for t in tokens(s)]):
                ops = diff.align(ba, bb, diff.Budget(float("inf")))
            self.assertEqual([o["op"] for o in ops], ["replace"] * 180)
            # 1,080 words: the long one and "steady" are each read 359 times, once for
            # each copy after the first, and no word is read again
            self.assertEqual(sorted(read), [6] * 359 + [length] * 359)
            results.append((spy.budgets[0].spent, dict(spy.by)))
        (small, by_small), (large, by_large) = results
        # twice the length costs what its characters cost to split and to share (as words,
        # and as block texts), and nothing more: no step's cost is the pairs times the length
        self.assertEqual(large - small, 360 * 2300 * (diff._WORDS + 2 * diff._SAME))
        self.assertEqual({k for k in by_small if by_small[k] != by_large[k]}, {"words", "_shared"})

    def test_each_step_is_charged_its_units(self):
        # one edited paragraph between unchanged blocks, and one edited fence line
        before = "# T\n\nalpha beta gamma\n\n- one\n\n```\nx = 1\ny = 2\n```\n"
        after = "# T\n\nalpha beta delta\n\n- one\n\n```\nx = 1\ny = 3\n```\n"
        with Spy() as spy:
            r = diff.diff_markdown(before, after)
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "replace", "equal", "replace"])
        d = diff
        self.assertEqual(spy.by.pop("find_longest_match") > 0, True)  # counted in the search test
        self.assertEqual(spy.by, {
            # two texts of 10 lines (and the text after the last "\n") and 50 characters
            "parse_blocks": 2 * (d._LINE * 11 + d._CHAR * 50),
            "align": d._ROW * 8,
            # nine matchers: the lines (3 to 9 of each side), the block keys (2 to 4), the
            # paragraphs' three words and the fences' six, the paragraphs' five tokens, the
            # fences' second lines twice (once stripped, to pair them), and the lines "y = 2"
            # and "y = 3" by character, then by their five tokens
            "__init__": 9 * d._CALL + d._ITEM * (14 + 6 + 6 + 12 + 10 + 2 + 2 + 10 + 10),
            # each side's paragraph and fence, to pair them
            "words": d._WORDS * 2 * (len("alpha beta gamma") + len("x = 1\ny = 2\n")),
            "_ratio": d._QUICK * (6 + 12 + 10),
            # the paragraphs, the fences, and the fence's lines: one pair each
            "_pair_in_order": 3 * (d._CALL + d._CELL * 2),
            # every list a matcher is given, its equal items made one object first: the
            # lines (7 of each side, 41 characters), the blocks' texts (4, 32) and three
            # keys of each side, the words of both paragraphs (3, 14) and fences (6, 6),
            # the paragraphs' tokens (5, 16), the fences' second lines (1, 6), those lines
            # stripped (1, 5) and their tokens (5, 5)
            "_shared": d._EACH * 2 * (7 + 4 + 3 + 3 + 6 + 5 + 1 + 1 + 5)
                       + d._SAME * 2 * (41 + 32 + 11 + 14 + 6 + 16 + 6 + 5 + 5),
            "_block_words": d._ROW,
            "_word_diff": d._WORDS * (2 * len("alpha beta gamma") + 2 * len("y = 2")),
            "_hunks": d._ROW * 4 + d._STRIP * 10,  # the fence's lines, and its two changed ones stripped
        })
        with Spy() as spy:
            diff.code_diff("a\nb = 1\nc\n", "a\nb = 2\nc\n")
        self.assertEqual({k: v for k, v in spy.by.items() if k != "find_longest_match"}, {
            "__init__": 4 * d._CALL + d._ITEM * (2 + 2 + 10 + 10), "_hunks": d._ROW * 6 + d._STRIP * 10,
            "_pair_in_order": d._CALL + d._CELL * 2, "_ratio": d._QUICK * 10, "_word_diff": d._WORDS * 10,
            # the changed line of each side, then stripped, then its five tokens
            "_shared": d._EACH * 2 * (1 + 1 + 5) + d._SAME * 2 * (6 + 5 + 5)})
        # blocks left over in two regions are weighed against each other, to find one moved and edited
        before = "# A\n\nThe quick brown fox jumps.\n\n# B\n\nOther words here.\n"
        after = "# A\n\n# B\n\nOther words here.\n\nThe quick brown fox leaps.\n"
        with Spy() as spy:
            r = diff.diff_markdown(before, after)
        self.assertEqual([o["op"] for o in r["ops"]], ["equal", "equal", "equal", "move"])
        self.assertEqual(spy.by["align"], d._ROW * 8 + d._CELL)
        # a table cell and frontmatter cost more to parse, and are charged for it
        budget = diff.Budget()
        diff.parse_blocks("---\nk: v\n---\n|a|b|\n", budget)
        self.assertEqual(budget.spent, d._LINE * 5 + d._CHAR * 19 + d._BAR * 3 + d._FM * 13)

    def test_when_the_budget_runs_out_the_whole_file_is_the_plain_diff(self):
        # at any step: matching lines or blocks, pairing, word diffs, a fence's lines
        body = ["l%d\n" % (i % 50) for i in range(150)]
        fence = ("```\n" + "".join(body) + "```\n",
                 "```\n" + "".join("x\n" if i % 10 == 0 else line for i, line in enumerate(body)) + "```\n")
        for name, fn, (a, b) in (("code", diff.code_diff, rewritten_runs(4, 8, "def section_%d():\n")),
                                 ("md", diff.diff_markdown, rewritten_runs(3, 8, "## Section %d\n")),
                                 ("one region", diff.diff_markdown, rewritten_runs(1, 6, "## Section %d\n", (60, 80))),
                                 ("fence", diff.diff_markdown, fence),
                                 ("words", diff.diff_markdown, ("- the quick brown fox\n", "- the slow brown fox\n"))):
            total = need(fn, a, b)
            with Spy(total) as spy:
                full = fn(a, b)
            self.assertEqual((full["too_large"], spy.refused), (False, []), name)
            matched = diff.unified(a, b, full["line_ops"])
            coarse = fn(a, b, max_changed=0)["unified"]
            for units in [total - 1] + [total * k // 40 for k in (30, 20, 10, 3, 1, 0)]:
                with Spy(units) as spy:
                    r = fn(a, b)
                spy.check(self)
                self.assertTrue(r["too_large"] and spy.refused, (name, units))
                self.assertLessEqual(spy.budgets[0].spent, units)
                self.assertIn(r["unified"], (matched, coarse), (name, units))
                self.assertFalse(r.get("hunks") or r.get("ops"), (name, units))
                # the lines' matching is kept when it was paid for, and one replace when not
                if units in (total - 1, 0):
                    self.assertEqual(r["unified"], matched if units else coarse, (name, units))
            self.assertNotEqual(matched, coarse, name) if name in ("code", "md", "fence") else None

    def test_blocks_that_cant_be_matched_are_never_aligned_coarsely(self):
        # 250 delimiter rows against 250 others: blocks that are never paired or moved, so
        # nothing after their matching is charged. The budget pays for the rows and for
        # sharing the 500 texts (5 characters) and then the 500 keys (3 parts), but can't
        # set up their matcher: align refuses, and does not give 250 deletes and 250
        # inserts for nothing
        ba, bb = diff.parse_blocks("|---|\n" * 250), diff.parse_blocks("|:--|\n" * 250)
        self.assertEqual(len(diff.align(ba, bb)), 500)
        shared = 500 * (2 * diff._EACH + diff._SAME * (5 + 3))
        with Spy() as spy, self.assertRaises(diff.Spent):
            diff.align(ba, bb, diff.Budget(diff._ROW * 500 + shared + diff._CALL + diff._ITEM * 500 - 1))
        self.assertEqual(spy.refused, [(diff._CALL + diff._ITEM * 500, diff._CALL + diff._ITEM * 500 - 1)])

    def test_repetitive_lines_are_matched_or_fall_back_within_the_budget(self):
        # every line occurs 120 times on each side: no count difference to stop early
        a = "".join("l%d\n" % (i % 100) for i in range(12000))
        b = "".join("l%d\n" % ((i * 7) % 100) for i in range(12000))
        c = "".join("line %d\n" % (i % 10) for i in range(3300))
        d = "".join("line %d\n" % (i % 7) for i in range(3300))
        for before, after in ((a, b), (c, d)):
            for fn in (diff.code_diff, diff.diff_markdown):
                with Spy() as spy:
                    r = fn(before, after)
                spy.check(self)
                self.assertTrue(r["too_large"])
                check_unified(self, r["unified"], before, after)
                with Spy(diff.MAX_WORK // 100) as spy:
                    r = fn(before, after)
                spy.check(self)
                self.assertTrue(r["too_large"] and spy.refused)
                check_unified(self, r["unified"], before, after)
        # a long file with one change in the middle stays structured
        big = ["unique line %d\n" % i for i in range(20000)]
        edited = list(big)
        edited[10000] = "changed\n"
        r = diff.code_diff("".join(big), "".join(edited))
        self.assertEqual([h["header"] for h in r["hunks"]], ["@@ -9998,7 +9998,7 @@"])
        self.assertEqual((r["hunks"][0]["hidden_before"], r["hidden_after"]), (9997, 9996))

    def test_align_alone_is_not_bounded(self):
        ba, bb = (diff.parse_blocks(t) for t in rewritten_runs(1, 3, "## Section %d\n"))
        self.assertEqual([o["op"] for o in diff.align(ba, bb)], ["equal"] + ["replace"] * 3)
        with self.assertRaises(diff.Spent):
            diff.align(ba, bb, diff.Budget(0))
        # it pays for matching the blocks (sharing their 8 texts, then the 6 keys of 3 parts
        # that differ), not for pairing them: the first block's words are refused
        shared = diff._EACH * (8 + 6) + diff._SAME * (sum(len(b["content"]) for b in ba + bb) + 6 * 3)
        with Spy() as spy, self.assertRaises(diff.Spent):
            diff.align(ba, bb, diff.Budget(diff._ROW * 8 + shared + diff._CALL + diff._ITEM * 6 + diff._GROUPS * 10
                                           + diff._SEARCH + 4 * diff._SCAN))
        self.assertEqual(spy.refused, [(diff._WORDS * len(ba[1]["content"]), 0)])
        self.assertEqual(diff.word_diff("a b", "a c"), [("equal", "a "), ("del", "b"), ("ins", "c")])


class RecogniserTests(unittest.TestCase):
    r"""The parser reads each line in one pass. These are the patterns it used before,
    which could take time in the square of a long line's length (a run of spaces
    matched at two places): each recogniser gives exactly what its pattern gave,
    but for white space. A block's lines are trimmed of spaces and tabs alone now,
    so the patterns here have "[ \t]" where they had "\s": a control character is
    text that a reader is shown, and a fence's opening line can't hold one."""

    OLD = {
        "heading": re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$"),
        "fence": re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*([^`\s]*)[^`\x0b]*$"),
        "list": re.compile(r"^([ \t]*)([-*+]|(\d{1,9})[.)])(?:[ \t]+(.*)|[ \t]*$)"),
        "hr": re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$"),
        "table": re.compile(r"^[ \t]*\|"),
        "sep": re.compile(r"^[ \t]*\|?[ \t]*:?-{1,}:?[ \t]*(\|[ \t]*:?-{1,}:?[ \t]*)*\|?[ \t]*$"),
        "key": re.compile(r"^([A-Za-z0-9_][\w .-]*?)\s*:(?:\s+(.*?))?\s*$"),
        "item": re.compile(r"^\s*-(?:\s+(.*?))?\s*$"),
    }

    @staticmethod
    def old_cells(line):
        s = line.strip(" \t")
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|") and not s.endswith("\\|"):
            s = s[:-1]
        cells, buf, i = [], "", 0
        while i < len(s):
            if s[i] == "\\" and s[i + 1:i + 2] == "|":
                buf, i = buf + "\\|", i + 2
                continue
            if s[i] == "|":
                cells.append(buf.strip(" \t"))
                buf = ""
            else:
                buf += s[i]
            i += 1
        return cells + [buf.strip(" \t")]

    @staticmethod
    def old_openers(blocks):
        out = set()
        for idx, b in enumerate(blocks):
            if b["type"] != "list_item" or not b["ordered"]:
                continue
            k = idx - 1
            while k >= 0 and blocks[k]["type"] == "list_item" and blocks[k]["indent"] > b["indent"]:
                k -= 1
            prev = blocks[k] if k >= 0 else None
            if not (prev and prev["type"] == "list_item" and prev["ordered"]
                    and prev["indent"] == b["indent"] and prev["marker"][-1] == b["marker"][-1]):
                out.add(idx)
        return out

    def test_each_recogniser_gives_what_its_pattern_gave(self):
        old = self.OLD
        match = lambda name, line, groups: (lambda m: m and groups(m))(old[name].match(line))  # noqa: E731
        checks = (
            (" \t#ax\x0b\\", lambda l: match("heading", l, lambda m: (len(m.group(1)), (m.group(2) or "").strip(" \t"))), diff._heading),
            (" \t`~a\x0bx", lambda l: match("fence", l, lambda m: (m.group(2), m.group(3))), diff._fence),
            (" \t-1.)a\x0b", lambda l: match("list", l, lambda m: m.groups()), diff._list),
            (" \t*+9)-", lambda l: match("list", l, lambda m: m.groups()), diff._list),
            (" \t-*_a", lambda l: bool(old["hr"].match(l)), diff._hr),
            (" \t|a\x0b\x1c\xa0 　", lambda l: bool(old["table"].match(l)), diff._table),
            (" \t|:-x\x0b", lambda l: "|" in l and "-" in l and bool(old["sep"].match(l)), diff._is_table_sep),
            (" |\\a\t\x0b", self.old_cells, diff._table_cells),
            (" \t:a-.#\x0b_", lambda l: match("key", l, lambda m: (m.group(1), m.group(2))), diff._fm_key),
            (" \t-a\x0b", lambda l: match("item", l, lambda m: m.group(1) or ""), diff._fm_item),
            (" \t#a\x0b", lambda v: re.sub(r"\s+#.*$", "", v),
             lambda v: (lambda m: v[:m.start()].rstrip() if m else v)(diff._FM_COMMENT.search(v))),
            (" \t`~a", lambda l: bool(re.match(r"^ {0,3}`{3,}[ \t]*$", l)), lambda l: diff._closes(l, "```")),
            (" \t`~a", lambda l: bool(re.match(r"^ {0,3}~{4,}[ \t]*$", l)), lambda l: diff._closes(l, "~~~~")),
        )
        rng = random.Random(1)
        for alphabet, was, now in checks:
            lines = ["".join(chars) for size in range(5) for chars in itertools.product(alphabet, repeat=size)]
            lines += ["".join(rng.choice(alphabet) for _ in range(rng.randint(5, 30))) for _ in range(3000)]
            for line in lines:
                self.assertEqual(now(line) or None, was(line) or None, (line, now.__name__))

    def test_list_openers_match_the_search_they_replace(self):
        rng = random.Random(3)
        for _ in range(300):
            text = "".join(rng.choice(["  " * rng.randint(0, 3) + rng.choice(["1. a", "2) b", "- c", "7. d"]), "", "para"]) + "\n"
                           for _ in range(rng.randint(0, 25)))
            blocks = diff.parse_blocks(text)
            self.assertEqual(diff._list_openers(blocks), self.old_openers(blocks), text)


class AdversarialTests(unittest.TestCase):
    """Sol's cycle 1 inputs that ran unpaid matching for seconds: each now stays
    within the budget, and a text over _MAX_CHARS gets no word diff."""

    def test_a_4000_item_list_with_one_replacement(self):
        items = ["- item\n"] * 4000
        edited = list(items)
        edited[2000] = "- changed item\n"
        with Spy() as spy:
            r = diff.diff_markdown("".join(items), "".join(edited))
        spy.check(self)
        self.assertEqual([(o["op"], o["a"], o["b"]) for o in changed(r["ops"])], [("replace", 2000, 2000)])
        self.assertEqual(r["ops"][2000]["words"], [[("ins", "changed "), ("equal", "item")]])

    def test_a_one_line_paragraph_over_the_cap_is_one_whole_replace(self):
        before, after = "review sample " * 2500 + "pending\n", "review sample " * 2500 + "approved\n"
        with Spy() as spy:
            r = diff.diff_markdown(before, after)
        spy.check(self)
        self.assertEqual([o["op"] for o in r["ops"]], ["replace"])
        self.assertEqual(r["ops"][0]["words"], [[("del", before[:-1]), ("ins", after[:-1])]])
        self.assertFalse([sm for sm in spy.searches if len(sm.a) > diff._MAX_CHARS])

    def test_a_one_line_json_array_over_the_cap_gets_no_highlights(self):
        before = json.dumps(["x"] * 4500 + ["a"]) + "\n"
        after = json.dumps(["x"] * 4500 + ["b"]) + "\n"
        with Spy() as spy:
            r = diff.code_diff(before, after)
        spy.check(self)
        lines = r["hunks"][0]["lines"]
        self.assertEqual([(l["tag"], l["words"]) for l in lines], [("-", None), ("+", None)])
        self.assertFalse([sm for sm in spy.searches if len(sm.a) > diff._MAX_CHARS])

    def test_text_at_the_cap_still_gets_words(self):
        line = " ".join("w%d" % i for i in range(1000))[:diff._MAX_CHARS - 2] + " "
        r = diff.code_diff(line + "a\n", line + "b\n")
        self.assertEqual([l["words"] for l in r["hunks"][0]["lines"]], [[[diff._MAX_CHARS - 1, diff._MAX_CHARS]]] * 2)

    def test_repeated_lists_fall_back_within_the_budget(self):
        a = "".join("- l%d\n" % (i % 50) for i in range(4000))
        b = "".join("- l%d\n" % ((i * 3) % 50) for i in range(4000))
        with Spy() as spy:
            r = diff.diff_markdown(a, b)
        spy.check(self)
        self.assertTrue(r["too_large"])

    def test_a_fence_marker_change_is_a_change(self):
        r = diff.diff_markdown("```\nx = 1\n```\n", "~~~\nx = 1\n~~~\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["replace"])
        r = diff.diff_markdown("```\nx = 1\n```\n", "````\nx = 1\n````\n")
        self.assertEqual([o["op"] for o in r["ops"]], ["replace"])


class MovedAndEditedTests(unittest.TestCase):
    """The finding left open in #15: a block that moved and changed only in what
    its words do not see (a line ending, a blank line, spacing) was a move with
    score 1.0 and no diff, so the edit was lost. 1.0 is now for exact keys only."""

    def ops(self, before, after):
        return [(o["op"], o.get("score"), "code" in o, "words" in o)
                for o in diff.diff_markdown(before, after)["ops"] if o["op"] != "equal"]

    def test_a_moved_fence_with_an_edited_blank_line_carries_its_code_diff(self):
        before = "# A\n\nIntro one here.\n\n```sh\nmake build\n\nmake test\n```\n\n# B\n\nOther words.\n"
        after = "# A\n\nIntro one here.\n\n# B\n\nOther words.\n\n```sh\nmake build\nmake test\n```\n"
        [(op, score, code, words)] = self.ops(before, after)
        self.assertEqual((op, code, words), ("move", True, False))
        self.assertLess(score, 1.0)
        res = diff.diff_markdown(before, after)
        rows = [l for o in res["ops"] if "code" in o for h in o["code"]["hunks"] for l in h["lines"]]
        self.assertEqual([(l["tag"], l["text"]) for l in rows if l["tag"] != " "], [("-", "")])

    def test_a_moved_fence_with_an_edited_line_ending_carries_its_code_diff(self):
        before = "Para one.\n\n```\r\nx = 1\r\ny = 2\r\n```\n\n# H\n"
        after = "Para one.\n\n# H\n\n```\r\nx = 1\ny = 2\r\n```\n"
        [(op, score, code, _)] = self.ops(before, after)
        self.assertEqual((op, code), ("move", True))
        self.assertLess(score, 1.0)

    def test_a_moved_paragraph_with_edited_spacing_carries_its_word_diff(self):
        [(op, score, _, words)] = self.ops("Top a , b here.\n\n# H\n", "# H\n\nTop a, b here.\n")
        self.assertEqual((op, words), ("move", True))
        self.assertLess(score, 1.0)

    def test_an_edited_frontmatter_scores_below_one(self):
        [(op, score, code, _)] = self.ops("---\ntitle: x\r\n---\n# T\n", "---\ntitle: x\n---\n# T\n")
        self.assertEqual((op, code), ("replace", True))
        self.assertLess(score, 1.0)

    def test_an_exact_move_keeps_score_one_and_no_diff(self):
        fence = "```sh\nmake build\n\nmake test\n```"
        before = "# A\n\nIntro one here.\n\n%s\n\n# B\n\nOther words.\n" % fence
        after = "# A\n\nIntro one here.\n\n# B\n\nOther words.\n\n%s\n" % fence
        self.assertEqual(self.ops(before, after), [("move", 1.0, False, False)])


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


class LineEndingTests(unittest.TestCase):
    """A change to a line's ending or to a fence's blank lines is a change."""

    def test_a_cr_change_shows_in_code_rows(self):
        rows = [l for h in diff.code_diff("foo\r\nbar\n", "foo\nbar\n")["hunks"] for l in h["lines"]]
        changed = [(r["tag"], r["text"], r["words"]) for r in rows if r["tag"] != " "]
        self.assertEqual(changed, [("-", "foo\r", [[3, 4]]), ("+", "foo", [])])
        lone = [l for h in diff.code_diff("foo\r", "foo")["hunks"] for l in h["lines"]]
        self.assertEqual([(r["text"], r["words"]) for r in lone], [("foo\r", [[3, 4]]), ("foo", [])])

    def test_fence_bodies_keep_their_line_endings(self):
        cases = [("```\n```\n", "```\n\n```\n"),              # a blank line in an empty fence
                 ("text\n\n```\nx", "text\n\n```\nx\n"),       # a final LF in an unclosed fence
                 ("```\r\nx\r\n```\r\n", "```\r\nx\n```\r\n"),  # CRLF to LF inside a fence
                 ("---\na: 1\r\n---\n# T\n", "---\na: 1\n---\n# T\n")]  # and inside frontmatter
        for before, after in cases:
            res = diff.diff_markdown(before, after)
            self.assertNotEqual([op["op"] for op in res["ops"] if op["op"] != "equal"], [], (before, after))
            code = [op["code"] for op in res["ops"] if "code" in op]
            if code:
                rows = [l for h in code[0]["hunks"] for l in h["lines"] if l["tag"] != " "]
                self.assertTrue(rows, (before, after))
        self.assertEqual([op["op"] for op in diff.diff_markdown("```\nx\n```\n", "```\nx\n```\n")["ops"]],
                         ["equal"])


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


class ResumeTests(unittest.TestCase):
    """The 1,000-line resume that bench_hub.py times (no test here times anything)."""

    def test_the_budget_does_not_change_a_resume(self):
        # Sol's cycle 1 corpus is 64 of these (1,000 to 4,000 lines, rates .02 to
        # .15, seeds 0 to 3): all identical; these are its quickest
        for lines, rate, seed in ((1000, .02, 0), (1000, .15, 3), (2000, .05, 1), (2000, .10, 2)):
            before, after = resume_pair(n_lines=lines, rate=rate, seed=seed)
            with Spy(float("inf")):
                free = diff.diff_markdown(before, after)
            with Spy() as spy:
                self.assertEqual(diff.diff_markdown(before, after), free, (lines, rate, seed))
            self.assertEqual(spy.refused, [])
            self.assertLess(spy.budgets[0].spent, diff.MAX_WORK * 3 // 4)

    def test_resume_diff(self):
        before, after = resume_pair()
        self.assertGreaterEqual(before.count("\n"), 1000)
        full = diff.diff_markdown(before, after)
        counts = {}
        for o in full["ops"]:
            counts[o["op"]] = counts.get(o["op"], 0) + 1
        self.assertFalse(full["too_large"])
        self.assertGreater(counts.get("replace", 0), 5)
        self.assertGreater(counts.get("move", 0), 0)


if __name__ == "__main__":
    unittest.main()
