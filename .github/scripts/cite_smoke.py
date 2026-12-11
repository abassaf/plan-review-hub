"""Cite acceptance on the pinned test-only Chromium and WebKit."""
import argparse
import json
import os
from pathlib import Path
import tempfile

from playwright.sync_api import sync_playwright

from outbox_smoke import Hub, build_project


INTRO = "Intro line that ends here."
ITEM = "Confirm the rollback plan with the on-call engineer"
QUOTED = "The selected passage keeps its context."
MARGIN = "Keep these words on both sides of the selected passage for the context."
LONG = ("long word " * 850).rstrip() + "."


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
        if (i < 0 || !n.parentElement.closest('[data-cite]')) continue;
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
    page.goto(hub.base + "/plan/alpha?token=" + hub.token)
    navigate(page, hub)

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
    assert not data["citations"]["c1"]["anchor"]["apart"], name
    assert data["citations"]["c2"]["anchor"]["exact"] == QUOTED, name
    write_doc(plans, copies=2, moved=True)
    navigate(page, hub)
    page.evaluate("location.hash = '#cite=c1'")
    page.get_by_text("Text changed", exact=True).wait_for()
    assert not page.evaluate("Boolean(CSS.highlights?.get('prh-cite'))"), name
    page.evaluate("location.hash = '#cite=c2'")
    page.wait_for_function("() => Boolean(CSS.highlights?.get('prh-cite') || document.querySelector('.cite-pulse'))")
    assert not errors, (name, errors)
    context.close()




def legacy(browser, name, hub, plans, fallback):
    write_doc(plans)
    path = Path(plans) / "alpha" / "a.md"
    doc = path.read_text()
    path.write_text(doc.replace(LONG, LONG[:4250] + "**" + LONG[4250:] + "**"))
    pinned = Path(__file__).resolve().parents[2] / "skills/plan-review-hub/scripts/testdata/hub_324bf89.js"
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    context.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    if fallback:
        context.add_init_script("window.Highlight = undefined")
    assert hub.post("/anno-feedback-add", {"page": "alpha", "srckey": "alpha", "text": QUOTED,
                                          "comment": "old", "cid": ("c" if fallback else "d") * 24})[0] == 200
    base = browser.new_context()
    base.add_cookies([{"name": "prh_token", "value": hub.token, "url": hub.base}])
    base.route("**/assets/hub.js?*", lambda route: route.fulfill(path=pinned, content_type="text/javascript"))
    base.route("**/assets/*?*", lambda route: (route.fulfill(status=200, body="", content_type="text/javascript")
              if any("/" + f + ".js?" in route.request.url for f in ("anchors", "anno-anchors", "cite-editor", "cite-chips", "sync"))
              else route.fallback()))
    old = base.new_page()
    navigate(old, hub)
    segments = """() => [...document.querySelectorAll('span.anno')].map(s =>
      [s.dataset.annoId, s.dataset.annoKind, s.textContent])"""
    ids = {x["id"] for route in ("/anno-feedback", "/anno-removed")
           for x in base.request.get(hub.base + route + "?page=alpha").json()["items"] if "anchor" not in x}
    expected = [x for x in old.evaluate(segments) if x[0] in ids]
    assert expected, (name, "legacy fixture")
    base.close()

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
    page.evaluate("() => sheet('cut-tray')")
    row = page.locator(".fb-item").filter(has_text="old").first
    with page.expect_response(lambda r: r.url.endswith("/anno-feedback-remove") and r.ok):
        row.get_by_role("button", name="Remove").click()
    paint = """([id, fallback]) => fallback
      ? [...document.querySelectorAll('[data-anno-id="' + id + '"]')].map(s => s.textContent).join('')
      : [...(CSS.highlights.get('prh-comment') || [])].map(r => r.toString()).find(t => t.includes('selected passage'))"""
    assert page.evaluate(paint, [new["id"], fallback]) == QUOTED, (name, "overlap", fallback)

    page.evaluate("""() => {
      sheet('');
      const p = document.querySelector('[data-cite="md:a.md"] > p:last-child');
      p.scrollIntoView({block:'center'});
      const r = new Range();
      r.selectNodeContents(p);
      getSelection().removeAllRanges();
      getSelection().addRange(r);
      p.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
    }""")
    page.locator("#keep-pop:not([hidden])").wait_for()
    page.locator(".cite-toolbar").get_by_text("Cite", exact=True).click()
    page.get_by_text("Select 8,000 characters or fewer", exact=True).wait_for()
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
    submit(page)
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
    signed_out = browser.new_context()
    assert signed_out.new_page().goto(link).status == 401, name
    signed_out.close()
    context.close()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", choices=("chromium", "webkit"))
    args = parser.parse_args()
    with sync_playwright() as pw:
        for name in (args.browser,) if args.browser else ("chromium", "webkit"):
            with tempfile.TemporaryDirectory() as scratch:
                plans = build_project(scratch)
                hub = Hub(plans, os.path.join(scratch, "state"))
                browser = getattr(pw, name).launch()
                try:
                    core(browser, name, hub, plans)
                    legacy(browser, name, hub, plans, False)
                    legacy(browser, name, hub, plans, True)
                    rich(browser, name, hub, plans)
                    links(browser, name, hub, plans)
                finally:
                    browser.close()
                    hub.stop()
            print("CITE-DONE", name, flush=True)


if __name__ == "__main__":
    main()
