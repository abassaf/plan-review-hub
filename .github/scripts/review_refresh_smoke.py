"""Exercise a running review through refresh on desktop and phone."""
import json
import sys
import tempfile
from pathlib import Path

from outbox_smoke import BROWSERS, Hub, SCRIPTS

sys.path.insert(0, SCRIPTS)
from review_branch import build_review  # noqa: E402
from test_review import GeneratorTests, run_git  # noqa: E402


def check(browser):
    with tempfile.TemporaryDirectory(prefix="prh-refresh-browser-") as root:
        root = Path(root)
        repo, plans = root / "repo", root / "plans"
        repo.mkdir()
        GeneratorTests.build_repo(str(repo))
        ref, key = "t3/feature", "t3-feature"
        folder = Path(build_review(repo, "main", ref, None, plans))
        metadata = folder / "plan.json"
        plan = json.loads(metadata.read_text())
        old = plan["review"]["headSha"]
        base = plan["review"]["baseSha"]
        plan["decisions"] = [{"id": "go", "q": "Go?", "options": [{"v": "yes", "label": "Yes"}]}]
        metadata.write_text(json.dumps(plan))
        hub = Hub(str(plans), str(root / "state"))
        try:
            assert hub.post("/submit", {"planId": key, "verdict": "approve", "decisions": {"go": "yes"},
                                        "reviewGeneration": old, "reviewHeadSha": old, "reviewBaseSha": base}, as_json=True)[0] == 200
            anchor = {"page": key, "srckey": key + "#a:added.md", "srclabel": "added.md", "text": "new file"}
            assert hub.post("/anno-feedback-add", dict(anchor, comment="Saved note"))[0] == 200
            assert hub.post("/anno-removed-add", dict(anchor, id="cut-1", reason="Saved cut"))[0] == 200

            desktop = browser.new_page(viewport={"width": 1280, "height": 900})
            phone = browser.new_page(viewport={"width": 360, "height": 740})
            try:
                for page in (desktop, phone):
                    page.goto(f"{hub.base}/plan/{key}?token={hub.token}")
                    assert page.locator("input[name=reviewGeneration]").input_value() == old
                run_git(str(repo), "checkout", "-q", ref)
                (repo / "next.md").write_text("# Published after refresh\n")
                run_git(str(repo), "add", "next.md")
                run_git(str(repo), "commit", "-qm", "next")
                build_review(repo, "main", ref, None, plans)
                updated = json.loads(metadata.read_text())["review"]
                current = updated["generation"]["id"]
                notice = f"Given on head {old[:7]}; the head is now {updated['headSha'][:7]}."

                desktop.bring_to_front()
                desktop.locator("input[name=verdict][value=hold]").evaluate("e => e.click()")
                desktop.get_by_role("button", name="Submit feedback").click()
                desktop.get_by_text(notice).wait_for()
                saved = desktop.evaluate("async key => (await (await fetch('/feedback')).json())[key]", key)
                assert (saved["reviewGeneration"], saved["reviewHeadSha"], saved["reviewBaseSha"]) == (old, old, base)
                for page in (desktop, phone):
                    page.bring_to_front()
                    page.get_by_role("button", name="Reload", exact=True).click()
                    page.get_by_role("heading", name="Published after refresh").wait_for()
                    assert page.locator("input[name=reviewGeneration]").input_value() == current
                    assert page.locator("input[name=verdict][value=hold]").is_checked()
                    assert page.locator("input[name=dec__go][value=yes]").is_checked()
                    assert page.locator("#review-generation-notice").text_content() == notice
                    page.locator("[data-anno-id]").first.wait_for(state="attached")
                assert len(hub.records(key)) == len(hub.records(key, cut=True)) == 1
            finally:
                desktop.close()
                phone.close()
        finally:
            hub.stop()


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        for name in BROWSERS:
            with getattr(playwright, name).launch() as browser:
                check(browser)
            print(f"refresh reload, verdict and notes: {name} passed")
