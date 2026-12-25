"""#86: notes saved on main stay on their table row once "\\|" no longer splits a cell.

The fixture holds notes that main (8b6ca16) saved through its own page in Chromium, and
where main painted each one, with the plan as saved and after an edit above it. Make it
again with a checkout of main:

    python table_pipes_smoke.py --record /path/to/main/skills/plan-review-hub/scripts

This script saves the same records on a hub at head and checks, in Chromium and WebKit,
with and without the Highlight API, and with anno-anchors.js arriving after the notes,
that each note is painted where main painted it, or is marked Text changed. Never
somewhere else.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import urllib.request
import zlib

from playwright.sync_api import sync_playwright

import outbox_smoke
from outbox_smoke import Gate, Hub

FIXTURE = Path(__file__).resolve().parents[2] / "skills/plan-review-hub/scripts/testdata/table_pipes_8b6ca16.json"
DOC = (
    "# Plan\n\nIntro paragraph.\n\n"
    # at the offsets main saved for the second ok, head's text has the first (review of #88)
    "|Env|Action|State|\n|---|---|---|\n"
    "|Ship| wait \\| stay \\| go | ok |\n"
    "|ok| ship it | no |\n\n"
    "|Env|Action|\n|---|---|\n"
    "|Prod| Before making any further changes \\| hold \\| until the last check has finished |\n"
    "|Test| Before making any further changes \\ [hold](a\\|b) \\ until the last check has finished |\n"
    "|Dup| q \\| z | z |\n"
    "|Gate| open |\n"
    "|open open| x \\| y |\n"
    "|Lock| shut |\n"
    "|shutshut| m \\| n |\n"
    "\nAfter the table.\n"
)
EDIT = "A paragraph added above the plan after the notes were saved.\n\n"
# (label, quote, anchored). A quote is [row, text, nth]: the nth copy of text in the row
# whose first cell is row ("" for the last paragraph), or two of them, where the note
# starts and where it ends, for one that spans cells or rows on main.
NOTES = (
    ("prod hold", ["Prod", "hold", 0], True),
    ("test until", ["Test", "until the last check", 0], True),
    ("after", ["", "After the table.", 0], True),
    ("prod across", [["Prod", "changes \\", 0], ["Prod", "hold", 0]], True),
    ("dup last z", ["Dup", "z", 1], True),
    ("gate into the next row", [["Gate", "open", 0], ["open open", "open", 0]], True),
    ("prod hold, no anchor", ["Prod", "hold", 0], False),
    ("test hold, no anchor", ["Test", "hold", 0], False),
    ("dup last z, no anchor", ["Dup", "z", 1], False),
    ("lock into the next row, no anchor", [["Lock", "shut", 0], ["shutshut", "shut", 0]], False),
    ("ok row, no anchor", ["ok", "ok", 0], False),
)
# Where head paints each, saved and after the edit: [row, text, the words after it in its
# row]. None is Text changed: main painted these, but their words are not shown now, or
# not once in their row. With no anchor, main's own rule after an edit takes the first copy.
REST = "untilthelastcheckhasfinished"
HEAD = {
    "prod hold": [["Prod", "hold", REST]] * 2,
    "test until": [["Test", "until the last check", "hasfinished"]] * 2,
    "after": [["", "After the table.", ""]] * 2,
    "prod across": [None] * 2,
    "dup last z": [None] * 2,
    "gate into the next row": [None] * 2,
    "prod hold, no anchor": [["Prod", "hold", REST]] * 2,
    "test hold, no anchor": [["Test", "hold", REST], ["Prod", "hold", REST]],
    "dup last z, no anchor": [None] * 2,
    "lock into the next row, no anchor": [None] * 2,
    "ok row, no anchor": [["ok", "ok", "shipitno"], ["Ship", "ok", ""]],
}


def project(root, edited=False):
    folder = Path(root) / "plans" / "alpha"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plan.json").write_text(json.dumps({"title": "Alpha plan", "docs": ["a.md"]}))
    (folder / "a.md").write_text((EDIT if edited else "") + DOC)
    return str(Path(root) / "plans")


def open_page(browser, hub, fallback, late=False):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    if fallback:
        context.add_init_script("window.Highlight = undefined")
    page = context.new_page()
    gate = Gate()
    if late:  # the notes arrive and hub.js paints them before anno-anchors.js runs
        gate.plan = ["hold"]
        page.route("**/assets/anno-anchors.js?*", gate.handle)
    page.goto(hub.base + "/plan/alpha", wait_until="commit" if late else "load")
    page.wait_for_function("typeof loaded !== 'undefined'")
    page.evaluate("() => loaded")
    if late:
        gate.release()
        page.wait_for_load_state("load")
    page.wait_for_function("typeof CitePage !== 'undefined' && typeof annoWire === 'function'")
    return context, page


# Text nodes and offsets for a quote, as in NOTES
FIND = """([row, text, nth]) => {
  const root = document.querySelector('[data-cite="md:a.md"]');
  const scope = row ? [...root.querySelectorAll('tr')].find(tr => tr.cells[0].textContent.trim() === row) : root.querySelector('p:last-of-type');
  const w = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT);
  for (let n; n = w.nextNode();) for (let i = n.data.indexOf(text); i >= 0; i = n.data.indexOf(text, i + 1)) if (!nth--) return [n, i];
  throw new Error('fixture text missing: ' + text);
}"""
SELECT = """quote => {
  const find = """ + FIND + """;
  const [a, b] = typeof quote[0] === 'string' ? [quote, quote] : quote;
  const [n1, i1] = find(a), [n2, i2] = find(b), r = new Range();
  r.setStart(n1, i1);
  r.setEnd(n2, i2 + b[1].length);
  getSelection().removeAllRanges();
  getSelection().addRange(r);
  n1.parentElement.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
}"""

# Where each note is painted: its row's first cell, the painted text, and the words after
# it to the end of its row (or paragraph), without spaces, pipes or backslashes. A note
# painted in another place, or the wrong copy of its words in the right row, differs.
PLACE = """(range) => {
  const node = range.endContainer, block = (node.nodeType === 3 ? node.parentElement : node).closest('tr, p');
  const rows = new Set(), w = document.createTreeWalker(document.querySelector('main'), NodeFilter.SHOW_TEXT);
  for (let n; n = w.nextNode();) if (range.intersectsNode(n) && n.data.trim()) rows.add(n.parentElement.closest('tr, p'));
  const rest = new Range();
  rest.setStart(range.endContainer, range.endOffset);
  rest.setEndAfter(block);
  return [rows.size > 1 ? 'several' : block.matches('tr') ? block.cells[0].textContent.trim() : '',
          range.toString(), rest.toString().replace(/[\\s|\\\\]/g, '')];
}"""
PAINTED = """() => {
  const place = """ + PLACE + """, spans = {}, out = {};
  for (const s of document.querySelectorAll('span.anno[data-anno-id]')) (spans[s.dataset.annoId] ||= []).push(s);
  for (const [id, list] of Object.entries(spans)) {
    const r = new Range();
    r.setStartBefore(list[0]);
    r.setEndAfter(list.at(-1));
    out[id] = place(r);
    out[id][1] = list.map(s => s.textContent).join('');
  }
  if (typeof Highlight === 'function') for (const item of notes) {
    if (!Object.hasOwn(item, 'anchor')) continue;
    const found = CitePage.locate(typeof item.anchor === 'string' ? JSON.parse(item.anchor) : item.anchor);
    if (found) out[item.id] = place(found.range);
  }
  return out;
}"""


def add_notes(page, hub, notes):
    for label, quote, anchored in notes:
        if anchored:
            page.evaluate(SELECT, quote)
            page.locator("#keep-pop:not([hidden])").wait_for()
            page.get_by_role("toolbar").get_by_text("Comment", exact=True).click()
            page.locator(".kp-comment").fill(label)
            with page.expect_response(lambda r: r.url.endswith("/anno-feedback-add") and r.ok):
                page.locator(".kp-feedback").click()
            continue
        # a note with no anchor, as hub.js saved them before Cite: offsets in the flat text
        start, end, text = page.evaluate("""quote => {
          const find = """ + FIND + """, c = one('[data-srckey="alpha"]');
          const [a, b] = typeof quote[0] === 'string' ? [quote, quote] : quote, [n1, i1] = find(a), [n2, i2] = find(b);
          const start = offsetOf(c, n1, i1), end = offsetOf(c, n2, i2 + b[1].length);
          return [start, end, textOf(c).slice(start, end)];
        }""", quote)
        assert hub.post("/anno-feedback-add", {"page": "alpha", "srckey": "alpha", "text": text, "comment": label,
                        "cid": "%020x" % zlib.crc32(label.encode()), "gstart": start, "gend": end})[0] == 200


def record(main_scripts):
    outbox_smoke.SCRIPTS = os.path.abspath(main_scripts)
    with tempfile.TemporaryDirectory() as scratch, sync_playwright() as pw:
        hub = Hub(project(scratch), os.path.join(scratch, "state"))
        browser = pw.chromium.launch()
        try:
            context, page = open_page(browser, hub, False)
            add_notes(page, hub, NOTES)
            items = context.request.get(hub.base + "/anno-feedback?page=alpha").json()["items"]
            context.close()
            paints = {}
            for edited in (False, True):
                project(scratch, edited)
                context, page = open_page(browser, hub, True)
                painted = page.evaluate(PAINTED)
                paints["edited" if edited else "saved"] = {x["text"]: painted.get(x["id"]) for x in items}
                context.close()
        finally:
            browser.close()
            hub.stop()
    FIXTURE.write_text(json.dumps({"main": "8b6ca16", "doc": DOC, "edit": EDIT, "items": items,
                                   "main_paints": paints}, indent=2, ensure_ascii=False) + "\n")
    print("recorded", FIXTURE)


def check(browser, name, scratch):
    fixture = json.loads(FIXTURE.read_text())
    assert fixture["doc"] == DOC and fixture["edit"] == EDIT, "the fixture is for another plan: record it again"
    # head paints each note on main's row, with main's words, or not at all
    for state, paints in enumerate((fixture["main_paints"]["saved"], fixture["main_paints"]["edited"])):
        assert sorted(paints) == sorted(HEAD), paints
        for label, main in paints.items():
            head = HEAD[label][state]
            assert main and (head is None or main[:2] == head[:2]), (label, state, main, head)
    hub = Hub(project(scratch), os.path.join(scratch, "state-" + name))
    made = {}
    try:
        for item in fixture["items"]:
            body = {"page": "alpha", "srckey": item["srckey"], "text": item["selection"], "comment": item["text"],
                    "cid": re.sub(r"^fb_", "", item["id"]), "gstart": item["gstart"], "gend": item["gend"]}
            if "anchor" in item:
                body["anchor"] = json.dumps(item["anchor"])
            assert hub.post("/anno-feedback-add", body)[0] == 200, item["text"]
        for edited in (False, True):
            project(scratch, edited)
            expected = {label: paint[edited] for label, paint in HEAD.items()} | made
            for fallback, late in ((False, False), (True, False), (False, True), (True, True)):
                where = (name, "edited" if edited else "saved", "spans" if fallback else "native", "late" if late else "")
                context, page = open_page(browser, hub, fallback, late)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                painted = page.evaluate(PAINTED)
                page.evaluate("() => sheet('cut-tray')")
                items = context.request.get(hub.base + "/anno-feedback?page=alpha").json()["items"]
                assert sorted(x["text"] for x in items) == sorted(expected), (where, items)
                for item in items:
                    label, got = item["text"], painted.get(item["id"])
                    row = page.locator(".fb-item").filter(has=page.get_by_text(label, exact=True))
                    changed = row.get_by_text("Text changed", exact=True).count()
                    want = expected[label]
                    assert got == want and changed == (got is None and "anchor" in item), (where, label, got, want, changed)
                    print("TABLE-PIPES", *where, repr(label), "->", got, flush=True)
                # notes made now are version 2, read in the cells as shown; the edit must not move them
                if not edited and not fallback and not late:
                    page.evaluate("() => sheet('')")
                    add_notes(page, hub, (("prod pipe now", [["Prod", "changes |", 0], ["Prod", "hold", 0]], True),
                                          ("test hold now", ["Test", "hold", 0], True)))
                    made = {"prod pipe now": ["Prod", "changes | hold", REST], "test hold now": ["Test", "hold", REST]}
                    expected |= made
                assert not errors, (where, errors)
                context.close()
        request = urllib.request.Request(hub.base + "/anno-feedback?page=alpha", headers={"Cookie": "prh_token=" + hub.token})
        with urllib.request.urlopen(request, timeout=10) as answer:
            reply = json.loads(answer.read())
        assert {x["text"]: x["anchor"]["v"] for x in reply["items"] if "anchor" in x} == {
            **{label: 1 for label, _, anchored in NOTES if anchored}, "prod pipe now": 2, "test hold now": 2}, reply
    finally:
        hub.stop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", metavar="MAIN_SCRIPTS")
    parser.add_argument("--browser", choices=("chromium", "webkit"))
    args = parser.parse_args()
    if args.record:
        return record(args.record)
    with sync_playwright() as pw:
        for name in (args.browser,) if args.browser else ("chromium", "webkit"):
            with tempfile.TemporaryDirectory() as scratch:
                browser = getattr(pw, name).launch()
                try:
                    check(browser, name, scratch)
                finally:
                    browser.close()
            print("TABLE-PIPES-DONE", name, flush=True)


if __name__ == "__main__":
    sys.exit(main())
