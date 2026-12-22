"""Cite acceptance on the pinned test-only Chromium and WebKit."""
import argparse
import json
import os
from pathlib import Path
import tempfile
from statistics import median, quantiles

from playwright.sync_api import sync_playwright

from outbox_smoke import Gate, Hub, build_project


INTRO = "Intro line that ends here."
ITEM = "Confirm the rollback plan with the on-call engineer"
QUOTED = "The selected passage keeps its context."
MARGIN = "Keep these words on both sides of the selected passage for the context."
LONG = ("long word " * 850).rstrip() + "."
EVIDENCE = None


def write_doc(plans, copies=3, moved=False):
    prefix = "An unrelated paragraph was inserted above this document.\n\n" if moved else ""
    path = Path(plans) / "alpha" / "a.md"
    path.write_text(prefix + "# Plan\n\n" + INTRO + "\n\n" + ("- " + ITEM + "\n") * copies +
                    "\n" + MARGIN + "\n\n" + QUOTED + "\n\n" + MARGIN + "\n\n" + LONG + "\n")
    path.with_name("b.md").write_text("# Second document\n\nOne more paragraph.\n")


def select(page, quote):
    page.evaluate("""q => {
      sheet('');
      document.activeElement.blur();
      const w = document.createTreeWalker(document.querySelector('main'), NodeFilter.SHOW_TEXT);
      for (let n; n = w.nextNode();) {
        const i = n.data.indexOf(q);
        if (i < 0 || !n.parentElement.closest('[data-cite]') || !n.parentElement.getClientRects().length) continue;
        n.parentElement.scrollIntoView({block: 'center'});
        const r = new Range();
        r.setStart(n, i);
        r.setEnd(n, i + q.length);
        getSelection().removeAllRanges();
        getSelection().addRange(r);
        n.parentElement.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
        return;
      }
      throw new Error('fixture text missing');
    }""", quote)
    page.locator("#keep-pop:not([hidden])").wait_for()


def navigate(page, hub):
    page.goto(hub.base + "/plan/alpha")
    page.evaluate("() => loaded")


def add_cite(page, quote):
    select(page, quote)
    page.get_by_role("toolbar", name="Selection actions").get_by_text("Cite", exact=True).click()


def submit(page):
    page.locator("#fbform button[type=submit]").click()
    page.locator("#receipt.ok").wait_for()


def comment_scroll(browser, name, hub, plans, width):
    write_doc(plans)
    context = browser.new_context(viewport={"width": width, "height": 740})
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    page = context.new_page()
    navigate(page, hub)
    select(page, QUOTED)
    page.get_by_role("toolbar").get_by_text("Comment", exact=True).click()
    field = page.locator(".kp-comment")
    assert field.input_value() == "", name
    assert field.evaluate("f => f === document.activeElement"), name
    page.evaluate("""async () => {
      const scrolled = new Promise(resolve => addEventListener('scroll', resolve, {once: true}));
      scrollTo(0, scrollY > 0 ? 0 : 100);
      await scrolled;
    }""")
    assert field.is_visible(), (name, width, "scroll dismissed an expanded empty comment")
    context.close()


def landscape_cite(browser, name, hub):
    context = browser.new_context(viewport={"width": 874, "height": 402}, has_touch=True, is_mobile=True)
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    page = context.new_page()
    navigate(page, hub)
    select(page, QUOTED)
    toolbar = page.locator("#keep-pop")
    assert toolbar.evaluate("pop => getComputedStyle(pop).position") == "fixed", (name, "landscape toolbar must dock")
    toolbar.get_by_text("Cite", exact=True).tap()
    assert page.get_by_text("Citation added", exact=True).is_visible(), name
    select(page, LONG)
    for action in ("Cite", "Copy link"):
        toolbar.get_by_text(action, exact=True).tap()
        notice = page.get_by_text("Select 8,000 characters or fewer", exact=True)
        assert notice.evaluate("""async text => {
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          return text.closest('.cite-notice').getBoundingClientRect().bottom <= POP.getBoundingClientRect().top;
        }"""), (name, action, "refusal must stay above the landscape toolbar")
    context.close()


def core(browser, name, hub, plans):
    path = Path(plans) / "alpha" / "plan.json"
    plan = json.loads(path.read_text())
    plan["docs"] = ["a.md", "b.md"]
    path.write_text(json.dumps(plan))
    write_doc(plans)
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    context.route("**/assets/cite-chips.js?*", lambda route: route.fulfill(status=200, body="", content_type="text/javascript"))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())
    assert hub.post("/submit", {"planId": "alpha", "notes": "\nOriginal notes",
                                "decisionNotes": {"d1": "\nOriginal decision note"}}, as_json=True)[0] == 200
    page.goto(hub.base + "/plan/alpha?token=" + hub.token)
    navigate(page, hub)
    assert page.locator("#notes").input_value() == "\nOriginal notes", name
    assert page.locator("textarea[name=decnote__d1]").input_value() == "\nOriginal decision note", name

    add_cite(page, "rollback plan")
    assert "(#cite=c1)" in page.locator("#notes").input_value(), name
    add_cite(page, QUOTED)
    assert "(#cite=c2)" in page.locator("#notes").input_value(), name
    page.reload()
    page.get_by_text("Unsent draft from", exact=False).wait_for()
    assert "(#cite=c2)" in page.locator("#notes").input_value(), name
    page.evaluate("() => sheet('review')")
    submit(page)
    data = context.request.get(hub.base + "/feedback").json()["alpha"]
    if EVIDENCE and name == "chromium":
        page.screenshot(path=EVIDENCE / "saved-references.png")
    assert not data["citations"]["c1"]["anchor"]["apart"], name
    assert data["citations"]["c2"]["anchor"]["exact"] == QUOTED, name
    write_doc(plans, copies=2, moved=True)
    navigate(page, hub)
    page.evaluate("location.hash = '#cite=c1'")
    page.get_by_text("Text changed", exact=True).wait_for()
    if EVIDENCE and name == "chromium":
        page.screenshot(path=EVIDENCE / "deleted-twin.png")
    assert not page.evaluate("Boolean(CSS.highlights?.get('prh-cite'))"), name
    page.evaluate("location.hash = '#cite=c2'")
    page.wait_for_function("() => Boolean(CSS.highlights?.get('prh-cite') || document.querySelector('.cite-pulse'))")
    if EVIDENCE and name == "chromium":
        page.screenshot(path=EVIDENCE / "moved-passage.png")
        inputs = EVIDENCE / "agent-inputs"
        inputs.mkdir(exist_ok=True)
        (inputs / "feedback.json").write_text(json.dumps(data, indent=2))
        for file in ("plan.json", "a.md", "b.md"):
            (inputs / file).write_text((Path(plans) / "alpha" / file).read_text())
    assert not errors, (name, errors)
    context.close()




def late_annotations(browser, name, hub, plans, fallback):
    write_doc(plans)
    context = browser.new_context()
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    if fallback:
        context.add_init_script("window.Highlight = undefined")
    page = context.new_page()
    navigate(page, hub)
    for quote, label in (("rollback plan", "deleted twin"), (QUOTED, "stable source")):
        select(page, quote)
        page.get_by_role("toolbar").get_by_text("Comment", exact=True).click()
        page.locator(".kp-comment").fill(label)
        with page.expect_response(lambda r: r.url.endswith("/anno-feedback-add") and r.ok):
            page.locator(".kp-feedback").click()
    saved = {x["text"]: x for x in context.request.get(hub.base + "/anno-feedback?page=alpha").json()["items"]}
    twin, stable = saved["deleted twin"], saved["stable source"]
    assert not twin["anchor"]["apart"] and stable["anchor"]["apart"], name
    write_doc(plans, copies=2)

    gate = Gate()
    gate.plan = ["hold"]
    page.route("**/assets/anno-anchors.js?*", gate.handle)
    page.goto(hub.base + "/plan/alpha", wait_until="commit")
    page.wait_for_function("typeof loaded !== 'undefined'")
    page.evaluate("() => loaded")
    span = page.locator(f'span.anno[data-anno-id="{twin["id"]}"]')
    painted_early = span.count()
    page.evaluate("() => sheet('cut-tray')")
    page.get_by_text("deleted twin", exact=True).wait_for()
    row = page.locator(".fb-item").filter(has_text="deleted twin")
    changed = row.get_by_text("Text changed", exact=True)
    assert not changed.is_visible(), (name, "tray must open before the delayed script")
    gate.release()
    page.wait_for_load_state("domcontentloaded")
    assert painted_early == 0 and span.count() == 0, (name, "legacy paint landed on the surviving twin")
    assert changed.is_visible(), (name, "late script did not re-render the open tray")
    if fallback:
        painted = "".join(page.locator(f'span.anno[data-anno-id="{stable["id"]}"]').all_text_contents())
    else:
        painted = page.evaluate("""() => [...(CSS.highlights.get('prh-comment') || [])].map(r => r.toString()).join('')""")
    assert painted == QUOTED, (name, fallback, "late script did not paint the stable source")
    context.close()
    for item in (twin, stable):
        assert hub.post("/anno-feedback-remove", {"page": "alpha", "id": item["id"]})[0] == 200


def native_sheet_paint(browser, hub):
    context = browser.new_context(viewport={"width": 393, "height": 740}, has_touch=True, is_mobile=True)
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    page = context.new_page()
    navigate(page, hub)
    select(page, QUOTED)
    with page.expect_response(lambda r: r.url.endswith("/anno-removed-add") and r.ok) as saved:
        page.locator(".cite-cut").tap()
    tray = page.locator("#cut-tray")
    assert tray.get_by_text("Notes", exact=True).is_visible()
    assert tray.get_by_text(QUOTED, exact=True).is_visible()
    assert page.evaluate("""() => ['prh-comment', 'prh-cut', 'prh-pending'].every(name => !CSS.highlights.has(name))"""), (
        "WebKit must clear native paint while the Notes heading is visible")
    tray.get_by_role("button", name="Close notes").tap()
    assert page.evaluate("""q => [...(CSS.highlights.get('prh-cut') || [])].some(range =>
      range.toString() === q && range.startContainer.parentElement.closest('main') !== null)""", QUOTED), (
        "WebKit must restore native paint on the source after closing Notes")
    assert hub.post("/anno-removed-undo", {"page": "alpha", "id": saved.value.json()["id"]})[0] == 200
    context.close()


def legacy(browser, name, hub, plans, fallback, width=1280):
    write_doc(plans)
    path = Path(plans) / "alpha" / "a.md"
    doc = path.read_text()
    path.write_text(doc.replace(LONG, LONG[:4250] + "**" + LONG[4250:] + "**"))
    pinned = Path(__file__).resolve().parents[2] / "skills/plan-review-hub/scripts/testdata/hub_324bf89.js"
    context = browser.new_context(viewport={"width": width, "height": 900})
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    if fallback:
        context.add_init_script("window.Highlight = undefined")
    base = browser.new_context()
    base.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    def legacy_only(route):
        reply = route.fetch()
        data = reply.json()
        data["items"] = [item for item in data["items"] if "anchor" not in item]
        route.fulfill(response=reply, json=data)

    for feed in ("feedback", "removed"):
        base.route(f"**/anno-{feed}?page=alpha", legacy_only)
    base.route("**/assets/hub.js?*", lambda route: route.fulfill(path=pinned, content_type="text/javascript"))
    base.route("**/assets/*?*", lambda route: (route.fulfill(status=200, body="", content_type="text/javascript")
              if any("/" + f + ".js?" in route.request.url for f in (
                  "anchors", "anno-anchors", "cite-editor", "cite-chips", "cite-link", "sync"))
              else route.fallback()))
    old = base.new_page()
    navigate(old, hub)
    duplicate = old.evaluate("""() => textOf(one('[data-srckey="alpha"]')).lastIndexOf('rollback plan')""")
    assert duplicate > 0, name
    for i, (quote, label, start) in enumerate((
            (QUOTED, "old", 0), ("rollback plan with", "overlapping legacy", 0),
            ("rollback plan", "last duplicate", duplicate), ("rollback plan", "stale duplicate", 0))):
        cid = ("c" if fallback else "d") * 19 + str(i) + f"{width:04x}"
        assert hub.post("/anno-feedback-add", {"page": "alpha", "srckey": "alpha", "text": quote,
                        "comment": label, "cid": cid, "gstart": start, "gend": start + len(quote)})[0] == 200
    navigate(old, hub)
    segments = """() => [...document.querySelectorAll('span.anno')].map(s =>
      [s.dataset.annoId, s.dataset.annoKind, s.textContent, offsetOf(container(s), s, 0)])"""
    ids = {x["id"] for route in ("/anno-feedback", "/anno-removed")
           for x in base.request.get(hub.base + route + "?page=alpha").json()["items"] if "anchor" not in x}
    expected = [x for x in old.evaluate(segments) if x[0] in ids]
    assert expected, (name, "legacy fixture")

    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    navigate(page, hub)
    # There may be an anchored fallback from an earlier fixture in this process.
    before = [x for x in page.evaluate(segments) if x[0] in {y[0] for y in expected}]
    assert before == expected, (name, "pinned legacy paint")

    select(page, QUOTED)
    page.locator(".cite-toolbar").get_by_text("Comment", exact=True).click()
    page.locator(".kp-comment").fill("new anchored note")
    with page.expect_response(lambda r: r.url.endswith("/anno-feedback-add") and r.ok):
        page.locator(".kp-feedback").click()
    new = next(x for x in context.request.get(hub.base + "/anno-feedback?page=alpha").json()["items"]
               if x["text"] == "new anchored note")
    assert new["anchor"]["exact"] == QUOTED
    old.route("**/anno-feedback-remove", lambda route: route.fulfill(json={"ok": True}))
    for tab in (old, page):
        tab.evaluate("() => sheet('cut-tray')")
        row = tab.locator(".fb-item").filter(has=tab.get_by_text("old", exact=True))
        with tab.expect_response(lambda r: r.url.endswith("/anno-feedback-remove") and r.ok):
            row.get_by_role("button", name="Remove").click()
        row.wait_for(state="detached")
    assert [x for x in page.evaluate(segments) if x[0] in ids] == [
        x for x in old.evaluate(segments) if x[0] in ids], (name, "pinned legacy paint after Remove")
    base.close()
    page.evaluate("() => { sheet(''); document.activeElement.blur(); }")
    paint = """([id, fallback]) => fallback
      ? [...document.querySelectorAll('[data-anno-id="' + id + '"]')].map(s => s.textContent).join('')
      : [...(CSS.highlights.get('prh-comment') || [])].map(r => r.toString()).find(t => t.includes('selected passage'))"""
    assert page.evaluate(paint, [new["id"], fallback]) == QUOTED, (name, "overlap", fallback)

    long_paragraph = page.locator('[data-cite="md:a.md"] > p:last-child')
    long_paragraph.scroll_into_view_if_needed()
    long_paragraph.evaluate("""p => {
      const r = new Range();
      r.selectNodeContents(p);
      getSelection().removeAllRanges();
      getSelection().addRange(r);
      p.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
    }""")
    assert page.evaluate("!POP.hidden"), (name, "long range selection toolbar")
    for label in ("Cite", "Copy link"):
        page.locator(".cite-toolbar").get_by_text(label, exact=True).click()
        assert page.get_by_text("Select 8,000 characters or fewer", exact=True).is_visible(), (name, label, "long range limit")
    with page.expect_response(lambda r: r.url.endswith("/anno-removed-add") and r.ok):
        page.locator(".cite-cut").click()
    cut = context.request.get(hub.base + "/anno-removed?page=alpha").json()["items"][-1]
    assert len(cut["text"]) == 8500 and "anchor" not in cut, (name, "long cut")
    path.write_text("An edit above the long range.\
\
" + path.read_text())
    navigate(page, hub)
    painted = "".join(x[2] for x in page.evaluate(segments) if x[0] == cut["id"])
    assert painted == LONG, (name, "full legacy interval after edit", len(painted))
    assert not errors, (name, errors)
    context.close()



def rich(browser, name, hub, plans):
    write_doc(plans)
    context = browser.new_context(viewport={"width": 360, "height": 740})
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    navigate(page, hub)
    field = page.locator("textarea[name=decnote__d1]")
    page.evaluate("() => sheet('review')")
    field.fill("Use this reference: ")
    add_cite(page, QUOTED)
    chip = page.locator("textarea[name=decnote__d1] + .cite-composer .cite-chip")
    chip.wait_for()
    assert "(#cite=c3)" in field.input_value(), name

    page.reload()
    page.evaluate("() => sheet('review')")
    page.get_by_text("Unsent draft from", exact=False).wait_for()
    chip.get_by_role("button").click()
    page.get_by_role("button", name="Go to source").click()
    page.wait_for_function("Boolean(CSS.highlights?.get('prh-cite') || document.querySelector('.cite-pulse'))")

    source = Path(plans) / "alpha" / "a.md"
    original = source.read_text()
    source.write_text(original.replace(QUOTED, "This passage was rewritten."))
    page.reload()
    page.evaluate("() => sheet('review')")
    chip.get_by_role("button").press("Enter")
    dialog = page.get_by_role("dialog")
    assert dialog.get_by_role("button", name="Go to source").is_disabled(), name
    assert dialog.get_by_role("button", name="Close").evaluate("b => b === document.activeElement"), (
        name, "changed citation must focus Close")
    page.keyboard.press("Enter")
    assert not dialog.is_visible() and chip.count() == 1, (name, "Enter closes without removing the citation")
    source.write_text(original)
    page.reload()
    page.evaluate("() => sheet('review')")
    composer = page.locator("textarea[name=decnote__d1] + .cite-composer")
    composer.focus()
    page.evaluate("""() => {
      const node = document.querySelector('textarea[name=decnote__d1] + .cite-composer .cite-chip');
      const r = new Range();
      r.setStartAfter(node); r.collapse(true);
      getSelection().removeAllRanges(); getSelection().addRange(r);
    }""")
    page.keyboard.press("Backspace")
    assert chip.count() == 0 and field.input_value() == "Use this reference: ", name
    page.keyboard.insert_text("Typed text")
    assert field.input_value() == "Use this reference: Typed text", name
    gate = Gate()
    gate.plan = ["hold"]
    page.route("**/submit", gate.handle)
    page.locator("#fbform button[type=submit]").click()
    page.get_by_text("Saving…", exact=True).wait_for()
    previous = page.evaluate("values().citations")
    add_cite(page, QUOTED)
    assert page.get_by_text("Open the draft before citing", exact=True).is_visible(), name
    assert page.evaluate("values().citations") == previous and chip.count() == 0, (name, "Cite while saving")
    assert field.input_value() == "Use this reference: Typed text", name
    gate.release()
    page.evaluate("() => sheet('review')")
    page.locator("#receipt.ok").wait_for()
    assert not errors, (name, errors)
    context.close()



def links(browser, name, hub, plans):
    write_doc(plans)
    context = browser.new_context(viewport={"width": 360, "height": 740})
    context.add_init_script("""(() => {
      window.clipboardAccepted = true;
      Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
        writeText(text) {
          if (!window.clipboardAccepted) return Promise.reject(new Error('clipboard refused'));
          window.copied = text;
          return Promise.resolve();
        }
      }});
    })()""")
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    page = context.new_page()
    page.goto(hub.base + "/plan/alpha?source=plain")
    select(page, "rollback plan")
    page.get_by_role("button", name="Copy link").click()
    page.get_by_text("Link copied", exact=True).wait_for()
    link = page.evaluate("window.copied")
    assert link.startswith(hub.base + "/plan/alpha#q="), (name, "clean URL")
    page.evaluate("window.clipboardAccepted = false")
    select(page, QUOTED)
    page.get_by_role("button", name="Copy link").click()
    field = page.get_by_role("textbox", name="Passage link")
    field.wait_for()
    assert field.evaluate("(f) => f.readOnly && f.selectionStart === 0 && f.selectionEnd === f.value.length"), name
    fallback = field.input_value()
    page.goto(fallback)
    page.wait_for_function("Boolean(CSS.highlights?.get('prh-cite') || document.querySelector('.cite-pulse'))")
    page.evaluate("location.hash = '#q=invalid='")
    page.get_by_text("This link names no passage here", exact=True).wait_for()
    write_doc(plans, copies=2, moved=True)
    page.goto(link)
    page.reload()
    notice = page.locator(".cite-notice").filter(has_text="Text changed")
    notice.wait_for()
    assert notice.inner_text() == "Text changed", (name, "unresolved fragment must omit its own quote")
    signed_out = browser.new_context()
    assert signed_out.new_page().goto(link).status == 401, name
    signed_out.close()
    context.close()

def main():
    global EVIDENCE
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", choices=("chromium", "webkit"))
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    EVIDENCE = args.evidence
    if EVIDENCE:
        EVIDENCE.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for name in (args.browser,) if args.browser else ("chromium", "webkit"):
            with tempfile.TemporaryDirectory() as scratch:
                plans = build_project(scratch)
                hub = Hub(plans, os.path.join(scratch, "state"))
                browser = getattr(pw, name).launch()
                try:
                    for width in (360, 1280):
                        comment_scroll(browser, name, hub, plans, width)
                    landscape_cite(browser, name, hub)
                    core(browser, name, hub, plans)
                    for fallback in (False, True):
                        late_annotations(browser, name, hub, plans, fallback)
                    if name == "webkit":
                        native_sheet_paint(browser, hub)
                    for width in (360, 1280):
                        legacy(browser, name, hub, plans, False, width)
                        legacy(browser, name, hub, plans, True, width)
                    rich(browser, name, hub, plans)
                    links(browser, name, hub, plans)
                    keyboard_and_selection(browser, name, hub, plans)
                    review_sources(browser, name, hub, plans)
                    beside(browser, name, hub, plans)
                    if EVIDENCE:
                        typing(browser, name, hub)
                finally:
                    browser.close()
                    hub.stop()
            print("CITE-DONE", name, flush=True)


def keyboard_and_selection(browser, name, hub, plans):
    path = Path(plans) / "alpha" / "a.md"
    last_text = "Last paragraph stays inside this document."
    path.write_text("# " + "字" * 2001 + "\n\n" + last_text + "\n")
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    page = context.new_page()
    navigate(page, hub)
    last = page.locator('[data-cite="md:a.md"] > p')
    last.click(click_count=3, position={"x": 50, "y": 10})
    toolbar = page.get_by_role("toolbar", name="Selection actions")
    toolbar.wait_for()
    for key, label in (("Tab", "Comment"), ("ArrowLeft", "Copy link"), ("ArrowRight", "Comment")):
        page.keyboard.press(key)
        assert toolbar.get_by_text(label, exact=True).evaluate("b => b === document.activeElement"), (name, key)
    toolbar.get_by_text("Cite", exact=True).click()
    captures = page.evaluate("values().citations")
    captured = next(c for c in captures.values() if c["anchor"]["exact"] == last_text)
    assert len(captured["anchor"]["section"]) == 256 and len(captured["label"]) <= 320, name
    submit(page)

    select(page, "Last paragraph")
    page.evaluate("""() => {
      document.body.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowLeft',bubbles:true}));
      getSelection().collapseToStart();
      document.dispatchEvent(new Event('selectionchange'));
    }""")
    toolbar.wait_for(state="hidden")
    select(page, "Last paragraph")
    page.evaluate("""() => {
      document.body.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true}));
      getSelection().collapseToStart();
      document.dispatchEvent(new Event('selectionchange'));
    }""")
    assert toolbar.is_visible(), name
    page.keyboard.press("Escape")
    source, target = page.locator("#doc-0 > summary"), page.locator('[data-cite="md:a.md"] > .md-h')
    source.evaluate("""s => {
      s.parentElement.open = true;
      s.style.userSelect = 'text';
      s.textContent = 'Selection starts in the document title';
    }""")
    source.scroll_into_view_if_needed()
    head = source.evaluate("""s => {
      const r = new Range();
      r.setStart(s.firstChild, 1); r.setEnd(s.firstChild, 2);
      const b = r.getBoundingClientRect(); return {x:b.x, y:b.y, height:b.height};
    }""")
    body = target.bounding_box()
    page.mouse.move(head["x"], head["y"] + head["height"] / 2)
    page.mouse.down()
    page.mouse.move(body["x"] + 70, body["y"] + 15, steps=12)
    page.mouse.up()
    assert page.evaluate("POP.hidden || !CitePage.selectedAnchor()"), (name, "title drag")
    context.close()


def review_sources(browser, name, hub, plans):
    folder = Path(plans) / "review"
    folder.mkdir()
    docs = ["summary.md"]
    (folder / "summary.md").write_text("# Review summary\n")
    lines = [f"line {i}\n" for i in range(40)]
    lines[4] = "hiddencontextmarker\n"
    for file, before, after in (
        ("small.txt", "".join(lines[:20]) + "beforemarker\n" + "".join(lines[21:]),
         "".join(lines[:20]) + "aftermarker\n" + "".join(lines[21:])),
        ("large.txt", "".join(f"old {i}\n" for i in range(2600)), "".join(f"new {i}\n" for i in range(2600))),
    ):
        (folder / ("before-" + file)).write_text(before)
        (folder / ("after-" + file)).write_text(after)
        docs.append({"path": file, "before": "before-" + file, "after": "after-" + file})
    (folder / "plan.json").write_text(json.dumps({"kind": "review", "title": "Review fixtures", "docs": docs}))
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    page = context.new_page()
    url = hub.base + "/plan/review"
    page.goto(url)
    small, large = page.locator(".rf").nth(0), page.locator(".rf").nth(1)
    if small.locator(":scope:not([open])").count():
        small.locator(":scope > summary").click()
    small.get_by_text("Before", exact=True).click()
    add_cite(page, "beforemarker")
    small.get_by_text("After", exact=True).click()
    add_cite(page, "aftermarker")
    small.locator(".ra details.hid").filter(has_text="hiddencontextmarker").locator("summary").click()
    add_cite(page, "hiddencontextmarker")
    if large.locator(":scope:not([open])").count():
        large.locator(":scope > summary").click()
    large.get_by_text("Show the unified diff", exact=True).click()
    add_cite(page, "new 0")
    submit(page)

    saved = context.request.get(hub.base + "/feedback").json()["review"]["citations"]
    assert [(c["anchor"]["doc"], c["anchor"]["exact"]) for c in saved.values()] == [
        ("diff:review#b:small.txt", "beforemarker"), ("diff:review#a:small.txt", "aftermarker"),
        ("diff:review#a:small.txt", "hiddencontextmarker"), ("diff:review#u:large.txt", "new 0"),
    ], (name, "review roots")
    for cid, view, opened in (
        ("c1", ".vb", ".rf[open] .rb"), ("c2", ".va", ".rf[open] .ra"),
        ("c3", ".va", ".rf[open] .ra details.hid[open]"), ("c4", None, ".rf[open] details.fb[open] pre"),
    ):
        page.goto(url + "?citation=" + cid + "#cite=" + cid)
        page.wait_for_function("""() => CSS.highlights.has('prh-cite')""")
        assert page.locator(opened).filter(has_text=saved[cid]["anchor"]["exact"]).first.is_visible(), (name, cid)
        if view:
            assert small.locator(view).is_checked(), (name, cid, "review view")
        assert page.evaluate("""() => [...CSS.highlights.get('prh-cite')][0].toString()""") == saved[cid]["anchor"]["exact"], (
            name, cid, "review pulse")
    context.close()


def beside(browser, name, hub, plans):
    """A lone quote outlives an edit to its neighbour (#79), and SVG labels stay apart."""
    lone, before = "The queue drains before each deploy.", "Freeze the main branch on Monday."
    figure = ("<figure><svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 200 40'><text x='4' y='12'>Planner</text>"
              "<text x='90' y='12'><tspan x='90'>Code</tspan><tspan x='90' dy='14'>Reviewer</tspan></text></svg>"
              "<figcaption>Who signs off</figcaption></figure>")
    folder = Path(plans) / "beside"
    folder.mkdir()
    (folder / "plan.json").write_text(json.dumps({"title": "Beside", "docs": ["a.md"]}))
    source = folder / "a.md"
    source.write_text(f"# Plan\n\n{before}\n\n{lone}\n\nThen tell the on-call engineer.\n\n{figure}\n")
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    page = context.new_page()
    page.goto(hub.base + "/plan/beside")
    page.evaluate("() => loaded")
    exact = page.evaluate("""() => {
      const r = new Range(), root = document.querySelector('.md-svg');
      r.setStart(root.querySelector('text').firstChild, 0);
      r.setEnd(root.querySelector('figcaption').firstChild, 3);
      return CitePage.capture(r).anchor.exact;
    }""")
    assert exact == "Planner Code Reviewer Who", (name, "figure labels", exact)
    for kind, button in (("feedback", ".kp-feedback"), ("removed", ".cite-cut")):
        select(page, lone)
        with page.expect_response(lambda r: r.url.endswith(f"/anno-{kind}-add") and r.ok) as saved:
            page.locator(button).evaluate("b => b.click()")
        assert saved.value.json()["anchor"]["sole"] is True, (name, kind)
    add_cite(page, lone)
    submit(page)
    select(page, lone)
    page.get_by_role("toolbar").get_by_text("Comment", exact=True).click()
    page.locator(".kp-comment").fill("half typed")

    source.write_text(source.read_text().replace(before, "This paragraph was rewritten."))
    page.reload()
    page.evaluate("() => loaded")
    page.wait_for_function("() => !POP.hidden && COMMENT.value === 'half typed'")
    assert page.get_by_text("Unsent text", exact=False).count() == 0, (name, "the open comment was set aside")
    assert page.get_by_text("Text changed", exact=True).count() == 0, name
    assert page.locator(".cite-chip").count() == 1 and page.locator(".cite-chip-changed").count() == 0, name
    painted = page.evaluate("""() => ['prh-comment', 'prh-cut'].map(k => [...(CSS.highlights.get(k) || [])].join())""")
    assert painted == [lone, lone], (name, "highlights", painted)
    # a draft from before the flag cannot reuse the published id, which the hub would refuse
    ids = page.evaluate("""() => {
      const v = values(), {sole, ...anchor} = v.citations.c1.anchor;
      CiteEditor.fill({...v, citations: {c1: {...v.citations.c1, anchor}}}, true);
      return Object.keys(values().citations);
    }""")
    assert ids == ["c2"], (name, "renumbered draft", ids)
    context.close()


def typing(browser, name, hub):
    path = hub.base + "/plan/beta"

    def open_page():
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        ctx.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
        p = ctx.new_page()
        p.goto(path)
        p.evaluate("() => sheet('review')")
        return ctx, p

    def measure(page, selector):
        page.locator(selector).focus()
        page.evaluate("""sel => {
          window.timings = [];
          const field = document.querySelector(sel);
          field.addEventListener('input', () => {
            const began = performance.now();
            requestAnimationFrame(() => window.timings.push(performance.now() - began));
          }, true);
        }""", selector)
        for i in range(50):
            page.keyboard.insert_text("x")
            page.wait_for_function("(count) => window.timings.length >= count", arg=i + 1)
        return page.evaluate("window.timings")

    context, page = open_page()
    anchor = page.evaluate("""() => {
      const r = new Range();
      r.selectNodeContents(document.querySelector('[data-cite] p'));
      return CitePage.capture(r).anchor;
    }""")
    assert anchor, name
    plain = measure(page, "#notes")
    context.close()

    tokens, data = "", {}
    for i in range(1, 201):
        name_id = f"c{i}"
        data[name_id] = dict(anchor=anchor, label="Fixture", target="notes", at=len(tokens))
        tokens += f"[Fixture](#cite={name_id}) "
    assert hub.post("/submit", {"planId": "beta", "notes": tokens, "citations": data,
                                "citationSeq": 200}, as_json=True)[0] == 200
    context, page = open_page()
    assert page.locator(".cite-chip").count() == 200, name
    chips = measure(page, "#notes + .cite-composer")
    print(f"CITE-TYPING {name} plain median={median(plain):.1f} p95={quantiles(plain,n=20)[18]:.1f} ms "
          f"200 chips median={median(chips):.1f} p95={quantiles(chips,n=20)[18]:.1f} ms", flush=True)
    context.close()


if __name__ == "__main__":
    main()
