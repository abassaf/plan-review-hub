"""CI only: browser_smoke.py's exit codes, against a stand-in for Playwright. Standard
library only. The --stub step in ci.yml relies on 3 meaning a page failed its checks."""
import os
import subprocess
import sys
import tempfile
import unittest

SMOKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_smoke.py")
# playwright/sync_api.py: FAKE names the steps that go wrong, in every page
PLAYWRIGHT = '''
import contextlib, os

class Error(Exception):
    pass

class TimeoutError(Error):
    pass

def wrong(name):
    return name in os.environ["FAKE"].split()

def step(name, kind=Error):
    if wrong(name):
        raise kind("fake " + name)

class Page:
    def __init__(self, browser):
        self.browser, self.handlers = browser, {}
    def on(self, event, handler):
        self.handlers[event] = handler
    def goto(self, url, **_):
        step("goto")
        step("goto-timeout", TimeoutError)
        if wrong("console"):
            self.handlers["console"](type("Message", (), {"type": "error", "text": "fake"})())
    def get_by_role(self, *args, **kw):
        return self
    def wait_for(self, **_):
        step("heading-timeout", TimeoutError)
        step("renderer-crash")
    def wait_for_function(self, *args, **_):
        step("script-timeout", TimeoutError)
    def close(self):  # news can arrive while it closes, and it raises nothing
        if wrong("crash-on-close"):
            self.handlers.get("crash", lambda page: None)(self)
        if wrong("lost-on-close"):
            self.browser.connected = False

class Browser:
    connected = True
    def new_page(self):
        return Page(self)
    def is_connected(self):
        return self.connected
    def close(self):
        pass

class Kind:
    def __init__(self, name):
        self.name = name
    def launch(self):
        step("launch")
        step("launch-" + self.name)
        return Browser()

@contextlib.contextmanager
def sync_playwright():
    yield type("Playwright", (), {"chromium": Kind("chromium"), "webkit": Kind("webkit")})
'''


class ExitCodes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="prh-smoke-codes-")
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        os.makedirs(os.path.join(self.tmp, "playwright"))
        for name, text in (("__init__.py", ""), ("sync_api.py", PLAYWRIGHT)):
            with open(os.path.join(self.tmp, "playwright", name), "w") as fh:
                fh.write(text)

    def assert_exit(self, code, *fakes):
        for fake in fakes:
            with self.subTest(fake=fake):
                # TMPDIR: the smoke leaves its work folder behind
                env = dict(os.environ, PYTHONPATH=self.tmp, TMPDIR=self.tmp, FAKE=fake,
                           PYTHONDONTWRITEBYTECODE="1")
                done = subprocess.run([sys.executable, SMOKE, "--stub"], env=env,
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)

    def test_pages_that_pass(self):
        self.assert_exit(0, "")

    def test_a_page_without_its_heading_or_script_signal_failed_its_checks(self):
        self.assert_exit(3, "heading-timeout", "script-timeout")

    def test_a_navigation_renderer_or_launch_error_is_not_a_failed_check(self):
        # also when pages had already failed their checks, as with only WebKit missing
        self.assert_exit(1, "goto", "goto-timeout", "renderer-crash", "launch",
                         "heading-timeout launch-webkit")

    def test_a_crash_or_lost_browser_after_a_wait_ran_out_is_not_a_failed_check(self):
        self.assert_exit(1, "heading-timeout crash-on-close", "heading-timeout lost-on-close")

    def test_an_error_on_the_page_is_not_the_expected_failure(self):
        self.assert_exit(1, "console", "console heading-timeout")


if __name__ == "__main__":
    unittest.main()
