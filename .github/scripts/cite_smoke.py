"""Cite acceptance on the pinned test-only Chromium and WebKit."""
import argparse
import os
from pathlib import Path
import tempfile

from playwright.sync_api import sync_playwright

from outbox_smoke import Hub, build_project


INTRO = "Intro line that ends here."
ITEM = "Confirm the rollback plan with the on-call engineer"
QUOTED = "The selected passage keeps its context."
MARGIN = "Keep these words on both sides of the selected passage for the context."
LONG = "x" * 8500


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
    import json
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
                finally:
                    browser.close()
                    hub.stop()
            print("CITE-DONE", name, flush=True)


if __name__ == "__main__":
    main()
