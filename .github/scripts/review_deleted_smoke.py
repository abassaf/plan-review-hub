"""Read deleted files and restore a note on the before text on a phone."""
import json
import sys
import tempfile
from pathlib import Path

from outbox_smoke import BROWSERS, Hub, SCRIPTS

sys.path.insert(0, SCRIPTS)
from review_branch import build_review  # noqa: E402
from test_review import run_git  # noqa: E402


def check(browser):
    with tempfile.TemporaryDirectory(prefix="prh-deleted-browser-") as root:
        root = Path(root)
        repo, plans = root / "repo", root / "plans"
        repo.mkdir()
        git = lambda *args: run_git(str(repo), *args)
        git("init", "-q", "-b", "main")
        texts = {"gone.md": "# Removed section\n\nBefore **words**.\n",
                 "gone.py": "a = '" + "x" * 500 + "'\x07\r",
                 "large.txt": "x\n" * 20001}
        for name, text in texts.items():
            (repo / name).write_bytes(text.encode("utf-8"))
        git("add", "-A")
        git("commit", "-qm", "base")
        git("checkout", "-qb", "remove")
        git("rm", *texts)
        git("commit", "-qm", "remove")
        build_review(repo, "main", "remove", None, plans)
        hub = Hub(str(plans), str(root / "state"))
        page = browser.new_page(viewport={"width": 360, "height": 740})
        try:
            page.goto(f"{hub.base}/plan/remove?token={hub.token}")
            for name in texts:
                page.locator("details.rf > summary", has_text=name).click()
            before = page.locator("[data-srckey='remove#b:gone.md']")
            before.get_by_role("heading", name="Removed section").wait_for()
            assert page.get_by_text("This file was deleted.").count() == 3
            assert page.locator("[data-srckey^='remove#a:']").count() == 0
            assert "Before words." in before.text_content()
            assert before.evaluate("""element => {
                const range = document.createRange();
                range.selectNodeContents(element);
                return range.toString().includes('Before words.');
            }""")
            code = page.locator("[data-srckey='remove#b:gone.py']")
            assert "␇␍" in code.text_content()
            assert code.evaluate("element => element.scrollWidth > element.clientWidth")
            assert page.evaluate("document.documentElement.scrollWidth === 360")
            page.get_by_text("Too large to review here: 20,001 lines before", exact=False).wait_for()
            status, saved = hub.post("/anno-feedback-add", {
                "page": "remove", "srckey": "remove#b:gone.md", "srclabel": "gone.md",
                "text": "Before words.", "comment": "Retain the explanation"})
            assert status == 200
            page.reload()
            page.locator("details.rf > summary", has_text="gone.md").click()
            page.locator("[data-anno-id=" + json.dumps(saved["id"]) + "]").first.wait_for()
        finally:
            page.close()
            hub.stop()


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        for name in BROWSERS:
            with getattr(playwright, name).launch() as browser:
                check(browser)
            print(f"deleted text, phone and note: {name} passed")
