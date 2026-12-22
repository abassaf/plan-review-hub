"""The same v1 shapes are verified in the browser's validator and the hub."""
import json
from pathlib import Path
import random
import shutil
import subprocess
import unittest

from prh import cite


HERE = Path(__file__).parent
FIXTURE = json.loads((HERE / "testdata" / "anchor_cases.json").read_text())
NODE = shutil.which("node")


def expanded(case):
    anchor = dict(FIXTURE["base"])
    for field, value in case.get("set", {}).items():
        anchor[field] = value["repeat"] * value["count"] if isinstance(value, dict) else value
    for field in case.get("drop", ()):
        anchor.pop(field)
    return anchor


class CitationContract(unittest.TestCase):
    def test_anchor_cases(self):
        for case in FIXTURE["anchors"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(cite.valid_anchor(expanded(case)), case["valid"])

    def test_token_cases(self):
        for case in FIXTURE["tokens"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(list(cite.tokens(case["text"])), [tuple(t) for t in case["expected"]])

    def test_integer_offsets_are_stored_for_annotations_and_reviews(self):
        anchor = dict(FIXTURE["base"], v=1.0, start=1.0, end=6.0, prefix="a")
        annotation = cite.annotation_anchor(json.dumps(anchor))
        review = {"notes": "[Passage](#cite=c1)", "citations": {
            "c1": dict(anchor=anchor, target="notes", label="Passage", at=0.0)}}
        cite.validate_review(review, ())
        for saved in (annotation["anchor"], review["citations"]["c1"]["anchor"]):
            for key in ("start", "end"):
                self.assertIs(type(saved[key]), int)
                self.assertEqual(saved[key], anchor[key])

    @unittest.skipUnless(NODE, "Node is a test-time dependency")
    def test_browser_pure_functions(self):
        subprocess.run([NODE, "--test", str(HERE / "test_anchors.js")], check=True, cwd=HERE)

    @unittest.skipUnless(NODE, "Node is a test-time dependency")
    def test_seeded_differential(self):
        seed = 19
        rng = random.Random(seed)
        mixed = [None, False, True, 0, 1.0, -1, 32, 37, 100000001, [],
                 {"a": 1}, "", 'c1', "\x1c", "\x85", "\u200b", "\ufeff", "\ud800", "😀",
                 "a" * 32, "😀" * 129, "字" * 8001]
        anchors = [expanded(case) for case in FIXTURE["anchors"]]
        texts = [case["text"] for case in FIXTURE["tokens"]]
        for _ in range(200):
            a = dict(FIXTURE["base"])
            a[rng.choice([*a, "sole"])] = rng.choice(mixed)
            anchors.append(a)
            texts.append("[%s](#cite=%s)" % (rng.choice(mixed), rng.choice(mixed)))
        job = """
const A = require('../assets/anchors.js');
const [anchors,texts] = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
console.log(JSON.stringify([anchors.map(a => Boolean(A.valid(a))),
  texts.map(s => [...A.tokens(s)].map(t => [t.id,t.at]))]));
"""
        result = subprocess.run([NODE, "-e", job], cwd=HERE, input=json.dumps([anchors, texts]),
                                capture_output=True, check=True, text=True)
        valid, parsed = json.loads(result.stdout)
        for i, (anchor, js) in enumerate(zip(anchors, valid)):
            self.assertEqual(cite.valid_anchor(anchor), js, (seed, "anchor", i))
        for i, (s, js) in enumerate(zip(texts, parsed)):
            self.assertEqual([list(t) for t in cite.tokens(s)], js, (seed, "tokens", i))
