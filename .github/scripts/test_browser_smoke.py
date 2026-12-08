"""CI only: what the browser smoke's negative control accepts. Needs no Playwright."""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import browser_smoke  # noqa: E402

LAST = "PAGE-FAIL webkit /bench/plan/wrap heading"  # the phone review page, last


class StubControl(unittest.TestCase):
    def setUp(self):
        self.expected = browser_smoke.expected_from_stub()

    def wrong(self, lines):
        output = "\n".join(["FAIL chromium http://127.0.0.1:1/"] + lines + ["chromium http://127.0.0.1:1/: late"])
        return browser_smoke.check_output(output, self.expected)

    def test_it_expects_every_page_once_in_each_browser(self):
        pages = browser_smoke.pages_for("", browser_smoke.STUB_BENCH)
        self.assertEqual(len(set(self.expected)), 2 * len(pages))
        self.assertEqual(len(self.expected), 2 * len(pages))
        self.assertEqual(self.expected[0], "PAGE-FAIL chromium / heading")
        self.assertEqual(self.expected[-1], LAST)
        for browser in browser_smoke.BROWSERS:  # the review pages, once in each browser
            for path in ("/bench/plan/rev", "/bench/plan/wrap"):
                self.assertEqual(self.expected.count("PAGE-FAIL %s %s heading" % (browser, path)), 1)

    def test_exactly_the_expected_lines_pass_in_any_order(self):
        self.assertEqual(self.wrong(self.expected[::-1]), [])

    def test_a_missing_line_fails(self):
        self.assertEqual(self.wrong(self.expected[:-1]), ["missing: " + LAST])

    def test_no_lines_at_all_fail(self):  # a browser that never started
        self.assertEqual(len(self.wrong([])), len(self.expected))

    def test_an_extra_line_fails(self):
        extra = "PAGE-FAIL chromium /another heading"
        self.assertEqual(self.wrong(self.expected + [extra]), ["not expected: " + extra])

    def test_a_wrong_check_name_fails(self):
        other = LAST.replace("heading", "script")
        self.assertEqual(self.wrong(self.expected[:-1] + [other]), ["missing: " + LAST, "not expected: " + other])

    def test_a_wrong_browser_fails(self):
        other = LAST.replace("webkit", "chromium")
        self.assertEqual(self.wrong(self.expected[:-1] + [other]), ["missing: " + LAST, "not expected: " + other])

    def test_a_duplicate_fails(self):
        self.assertEqual(self.wrong(self.expected + [LAST]), ["not expected: " + LAST])

    def test_the_command_exits_1_unless_the_output_is_right(self):
        for lines, code in ((self.expected, 0), (self.expected[1:], 1)):
            with tempfile.TemporaryDirectory() as folder:
                log = os.path.join(folder, "stub.log")
                with open(log, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
                done = subprocess.run([sys.executable, os.path.join(HERE, "browser_smoke.py"), "--check-stub", log],
                                      capture_output=True)
            self.assertEqual(done.returncode, code, done.stdout)


if __name__ == "__main__":
    unittest.main()
