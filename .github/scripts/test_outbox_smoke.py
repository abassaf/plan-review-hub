"""CI only: what the outbox checks' control accepts, and that each mutation still finds its
text in sync.js. Needs no Playwright."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import outbox_smoke  # noqa: E402

LAST = "OUTBOX-FAIL webkit 1280 bad-entry valid-add-sent"
DONE = ["OUTBOX-DONE chromium 360", "OUTBOX-DONE chromium 1280", "OUTBOX-DONE webkit 360", "OUTBOX-DONE webkit 1280"]


class StubControl(unittest.TestCase):
    def setUp(self):
        self.expected, self.passes = outbox_smoke.expected_from_stub(), outbox_smoke.passes_from_stub()

    def wrong(self, lines, passes=None, done=DONE):
        output = "\n".join((self.passes if passes is None else passes) + lines
                           + ["note webkit 1280 history: not seen", "136 assertions failed"] + done)
        return outbox_smoke.check_output(output, self.expected, self.passes)

    def test_every_check_but_the_editor_fix_names_the_assertion_an_empty_script_fails(self):
        names = [name for name, _ in outbox_smoke.CHECKS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(sorted(outbox_smoke.STUB), sorted(set(names) - {"editor-fix", "empty-hub"}))
        self.assertEqual(len(self.expected), 2 * 2 * (len(names) - 2))
        self.assertEqual(len(set(self.expected)), len(self.expected))
        self.assertEqual(self.expected[0], "OUTBOX-FAIL chromium 360 offline-two banner-offline-1")
        self.assertEqual(self.expected[-1], LAST)

    def test_exactly_the_expected_lines_pass_in_any_order(self):
        self.assertEqual(self.wrong(self.expected[::-1]), [])

    def test_a_missing_line_fails(self):
        self.assertEqual(self.wrong(self.expected[:-1]), ["missing: " + LAST])

    def test_no_lines_at_all_fail(self):  # a browser that never started
        self.assertEqual(len(self.wrong([])), len(self.expected))

    def test_a_failed_editor_fix_fails(self):  # hub.js's own fix holds with no sync.js
        extra = "OUTBOX-FAIL chromium 360 editor-fix typed-text-stays"
        self.assertEqual(self.wrong(self.expected + [extra]), ["not expected: " + extra])

    def test_the_editor_fix_must_pass_in_each_browser_at_each_width(self):
        self.assertEqual(self.passes, ["ok %s %s %s" % (b, w, check) for b in ("chromium", "webkit") for w in (360, 1280)
                                       for check in ("editor-fix", "empty-hub")])
        self.assertEqual(self.wrong(self.expected, self.passes[:-1]), ["missing: ok webkit 1280 empty-hub"])
        self.assertEqual(self.wrong(self.expected, []), ["missing: " + line for line in self.passes])

    def test_a_check_that_passes_with_no_script_fails(self):  # it would not be checking the script
        extra = "ok chromium 360 offline-two"
        self.assertEqual(self.wrong(self.expected + [extra]), ["not expected: " + extra])

    def test_a_browser_error_fails(self):
        error = "ERROR webkit 360 history: Page.click: Timeout 30000ms exceeded."
        self.assertEqual(self.wrong(self.expected + [error]), ["browser error: " + error])

    def test_a_browser_that_did_not_run_to_the_end_fails(self):  # the record comes after Playwright's shutdown
        self.assertEqual(self.wrong(self.expected, done=DONE[:3]), ["missing: OUTBOX-DONE webkit 1280"])
        self.assertEqual(self.wrong(self.expected, done=[]), ["missing: " + line for line in DONE])
        self.assertEqual(self.wrong(self.expected, done=DONE + DONE[:1]), ["not expected: OUTBOX-DONE chromium 360"])

    def test_a_traceback_after_every_expected_line_fails(self):
        error = "Traceback (most recent call last):"
        self.assertEqual(self.wrong(self.expected, done=DONE[:3] + [error, "IndexError: pop from empty list"]),
                         ["missing: OUTBOX-DONE webkit 1280", "browser error: " + error])
        self.assertEqual(self.wrong(self.expected + [error]), ["browser error: " + error])

    def test_another_assertion_of_the_same_check_fails(self):
        other = LAST.replace("valid-add-sent", "online-add")
        self.assertEqual(self.wrong(self.expected[:-1] + [other]), ["missing: " + LAST, "not expected: " + other])

    def test_a_wrong_width_or_browser_fails(self):
        for other in (LAST.replace("1280", "360"), LAST.replace("webkit", "chromium")):
            self.assertEqual(self.wrong(self.expected[:-1] + [other]), ["missing: " + LAST, "not expected: " + other])

    def test_a_duplicate_fails(self):
        self.assertEqual(self.wrong(self.expected + [LAST]), ["not expected: " + LAST])

    def test_the_command_exits_1_unless_the_output_is_right(self):
        whole = self.expected + self.passes
        for lines, code in ((whole + DONE, 0), (whole[1:] + DONE, 1), (self.expected + DONE, 1), (whole, 1), (whole + DONE[1:], 1),
                            (whole + DONE + ["ERROR chromium 360 discard: closed"], 1)):
            with tempfile.TemporaryDirectory() as folder:
                log = os.path.join(folder, "stub.log")
                with open(log, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
                done = subprocess.run([sys.executable, os.path.join(HERE, "outbox_smoke.py"), "--check-stub", log],
                                      capture_output=True)
            self.assertEqual(done.returncode, code, done.stdout)

    def test_both_shards_together_expect_the_full_control(self):
        whole = self.expected + self.passes
        for index in (0, 1):
            names = {name for name, _ in outbox_smoke.CHECKS[index::2]}
            lines = [line for line in whole if line.split()[3] in names]
            with tempfile.TemporaryDirectory() as folder:
                log = os.path.join(folder, "stub.log")
                command = [sys.executable, os.path.join(HERE, "outbox_smoke.py"), "--check-stub", log,
                           "--shard", "%d/2" % index]
                for output, code in ((lines, 0), (lines[1:], 1), (whole, 1)):
                    with open(log, "w", encoding="utf-8") as f:
                        f.write("\n".join(output + DONE) + "\n")
                    done = subprocess.run(command, capture_output=True)
                    self.assertEqual(done.returncode, code, done.stdout)

    def test_a_killed_process_fails_the_run(self):  # its negative code is below the other's 0
        for codes, want in (((0, 0), 0), ((-9, 0), 1), ((0, -9), 1), ((1, 0), 1)):
            runs = [mock.Mock(returncode=code, **{"communicate.return_value": ("", None)}) for code in codes]
            with mock.patch.object(outbox_smoke.subprocess, "Popen", side_effect=runs), \
                    mock.patch.object(sys, "argv", ["outbox_smoke.py"]):
                self.assertEqual(outbox_smoke.main(), want, codes)


class Mutations(unittest.TestCase):
    def test_each_breaks_one_place_in_the_script_and_names_a_check(self):
        with open(os.path.join(outbox_smoke.SKILL, "assets", "sync.js"), encoding="utf-8") as f:
            source = f.read()
        names = [name for name, _ in outbox_smoke.CHECKS]
        self.assertEqual(len(outbox_smoke.MUTATIONS), 28)
        for rule, old, new, check, *only_in in outbox_smoke.MUTATIONS:
            self.assertLessEqual(set(*only_in), set(outbox_smoke.BROWSERS))
            with self.subTest(rule=rule):
                changed = outbox_smoke.mutated(source, old, new)
                self.assertNotEqual(changed, source)
                self.assertIn(check, names)

    def test_text_that_is_missing_or_there_twice_stops_the_run(self):
        for source in ("nothing to see", "twice twice"):
            with self.assertRaises(SystemExit):
                outbox_smoke.mutated(source, "twice", "once")


if __name__ == "__main__":
    unittest.main()
