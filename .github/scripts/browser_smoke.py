"""CI only: load the hub's pages in Chromium and WebKit. Each must show its own heading,
hub pages must run hub.js, and any console error, page error or failed request fails.
Review pages check their views; one is read 360 px wide, where no text may clip.
A page that loads with a 200, still reads and fails one of those content checks prints
"PAGE-FAIL <browser> <path> <check>".

--stub serves empty 200s instead, the control: --check-stub FILE then passes only when that
run's output holds that line, once, for every page in both browsers. The run's exit status
says nothing there, as a browser that cannot start or dies on the way fails too.

Needs Playwright for Python, which never ships with the skill."""
import collections
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

SKILL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "skills", "plan-review-hub")
SCRIPTS = os.path.join(SKILL, "scripts")
sys.path.insert(0, SCRIPTS)
import bench_hub  # noqa: E402  (builds the synthetic bench project)


def serve(plans, state, *extra):
    """A hub on 127.0.0.1 and a free port; (process, base URL)."""
    log = state + ".log"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PLAN_HUB_")}
    with open(log, "w") as out:  # the child's own handle: reading never moves its offset
        proc = subprocess.Popen([sys.executable, "-u", os.path.join(SCRIPTS, "serve.py"),
                                 "--host=127.0.0.1", "--port=0", "--plans=" + plans,
                                 "--state=" + state, *extra], stdout=out, stderr=subprocess.STDOUT, env=env)
    deadline = time.time() + 10
    while time.time() < deadline:
        with open(log) as f:
            output = f.read()
        found = re.search(r"running on 127\.0\.0\.1:(\d+)\n", output)
        if found:
            return proc, "http://127.0.0.1:%s" % found.group(1)
        time.sleep(0.05)
    proc.kill()
    sys.exit("hub did not start:\n" + output)


def stub():
    """A stand-in that answers every request with an empty 200."""
    class Empty(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Empty)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return [], "http://127.0.0.1:%d" % server.server_address[1]


# colouring a diff fence leaves its text, which notes are anchored to, as the server sent it
SAME_TEXT = """async () => {
  const text = d => JSON.stringify([...d.querySelectorAll('pre.diff, .anno-content')].map(e => e.textContent));
  const sent = new DOMParser().parseFromString(await (await fetch(location.href)).text(), 'text/html');
  return !sent.querySelector('pre.diff') || text(sent) === text(document);
}"""


# hunk counts and an indented fence, which only hub.js reads: each line's element and sign
DIFFS = """```diff
--- a/x
+++ b/x
@@ -1,2 +1,2 @@
 same
--- sample
+++ sample
@@
--- gone
diff --git a/y b/y
--- a/y
```

  ```diff
  @@ -1 +1 @@
  -prior
  +after
  ```
"""
SIGNS = """ && [...document.querySelectorAll('pre.diff code>*')].map(
  l => l.nodeName[0] + l.firstChild.textContent.trim()).join() === 'S,S,S,S,D-,I+,S,D-,S,S,S,D-,I+'"""


# a review plan read on a phone: a long word in a paragraph, a table cell and a list item,
# a long path, and a long code line, which scrolls in its own box
LONG = "w" * 300
WRAP = {"before/docs/%s.md" % ("n" * 150): "# Wrap\n\nKeep the old word here.\n\n| Name | Value |\n|---|---|\n| a | x |\n\n- item\n",
        "after/docs/%s.md" % ("n" * 150): "# Wrap\n\nKeep the new word here %s.\n\n| Name | Value |\n|---|---|\n| a | %s |\n\n- item %s\n" % (LONG, LONG, LONG),
        "before/c.py": "a = 1\n", "after/c.py": "a = '%s'\n" % ("z" * 400)}
PHONE = {"width": 360, "height": 740}
# in each view, no text box (the outline's included) is wider than its box and the page
# does not scroll sideways;
# Before (checked last) keeps its deleted words struck through, on a tint
WRAPS = """ && (() => {
  const fits = e => e.scrollWidth <= e.clientWidth, bad = [];
  for (const v of ['c', 's', 'a', 'b']) {
    document.querySelectorAll('.rv input.v' + v).forEach(r => { r.checked = true; });
    if (!fits(document.documentElement)) bad.push(v + ' page');
    if (!fits(document.getElementById('outline'))) bad.push(v + ' outline');
    document.querySelectorAll('.rf, .rf>summary, .rf .rd:not(.code), .rf .rd:not(.code)>.rs').forEach(
      e => fits(e) || bad.push(v + ' ' + e.className));
  }
  const del = getComputedStyle(document.querySelector('.rs.rb del'));
  return !bad.length && del.textDecorationLine.includes('line-through') && del.backgroundColor !== 'rgba(0, 0, 0, 0)';
})()"""


def wrap_plan(plans):
    """The phone page's review plan, at plans/wrap."""
    path = "docs/%s.md" % ("n" * 150)
    docs = [{"path": p, "before": "before/" + p, "after": "after/" + p} for p in (path, "c.py")]
    for rel, text in list(WRAP.items()) + [("plan.json", json.dumps({"kind": "review", "title": "Wrap cases",
                                                                       "docs": docs}))]:
        os.makedirs(os.path.dirname(os.path.join(plans, "wrap", rel)), exist_ok=True)
        with open(os.path.join(plans, "wrap", rel), "w", encoding="utf-8") as f:
            f.write(text)


def _again(then):
    """Clicks the outline's link to doc-1 again, with a listener that runs then in a task the
    click queues; window.kept says, 100 ms on, whether doc-1's summary was left unfocused."""
    return ("(window.kept = false, (a => (a.addEventListener('click', () => setTimeout(() => { " + then + "; "
            "setTimeout(() => window.kept = document.activeElement !== document.querySelector('#doc-1>summary'), 100); }), "
            "{once: true}), a.click(), true))(document.querySelector('.outline a[href=\"#doc-1\"]')))")


# choosing a document in the outline opens it and gives its summary the keyboard focus, but
# not once the page has moved focus, or the address, on
FOCUS = (""" && (window.chose ||= (document.querySelector('.outline a[href="#doc-1"]').click(), true))
  && (window.focused ||= document.querySelector('#doc-1').open
      && document.activeElement === document.querySelector('#doc-1>summary'))"""
         " && (window.moved ||= " + _again("document.querySelector('#doc-0>summary').focus()") + ")"
         " && (window.left ||= window.kept)"
         " && (window.went ||= " + _again("location.hash = '#doc-0'") + ") && window.kept")


BROWSERS = ("chromium", "webkit")


def pages_for(base, bench):
    """url, the heading only that page has, and what hub.js does there once it has run,
    for the examples hub at base and the bench hub at bench."""
    ran = "!!document.querySelector('input[name=theme]').onchange"
    read = ran + " && /docs read/.test(document.querySelector('.read-count').textContent)"
    # review.css hides the before text in Changes, the view a review page opens on
    review = (" && document.querySelector('.rv input.vc').checked"
              " && getComputedStyle(document.querySelector('.rs.rb')).display === 'none'"
              " && getComputedStyle(document.querySelector('.rs.ra')).display !== 'none'")
    # (the style guide's sample opens with "--- a/…", a file header that is no removed line)
    coloured = (" && !!document.querySelector('pre.diff ins') && !!document.querySelector('pre.diff del b')"
                " && !document.querySelector('pre.diff del').textContent.startsWith('--- ')")
    return [(base + "/", "Plan Review Hub", ran), (base + "/plan/api-versioning", "API versioning strategy", read + FOCUS),
            (base + "/plan/dark-mode", "Dark mode support", read),
            (base + "/audit/operator-precedence-sweep", "Operator-precedence guard", ran),
            (base + "/_styleguide", "Style guide", ran + coloured),
            (base + "/mock/dark-mode/-/mockups/toggle-navbar.html", "Dashboard", None),
            (bench + "/", "Plan Review Hub", ran), (bench + "/plan/plan-00", "Synthetic plan 00", read + coloured),
            (bench + "/plan/diffs", "Diff cases", read + SIGNS),
            (bench + "/plan/rev", "Review: t3/resume", ran + review),
            (bench + "/plan/wrap", "Wrap cases", ran + WRAPS)]


STUB_BENCH = "/bench"  # one stub stands in for both hubs, so each page keeps its own path


def page_fail(browser, url, check):
    return "PAGE-FAIL %s %s %s" % (browser, urllib.parse.urlsplit(url).path, check)


def expected_from_stub():
    """What a --stub run must report: every page, in both browsers, has no heading."""
    return [page_fail(b, url, "heading") for b in BROWSERS for url, _, _ in pages_for("", STUB_BENCH)]


def check_output(output, expected):
    """What is wrong with a run's PAGE-FAIL lines: each expected one must appear once,
    and no other."""
    got = collections.Counter(line for line in output.splitlines() if line.startswith("PAGE-FAIL "))
    want = collections.Counter(expected)
    return (["missing: " + line for line in (want - got).elements()]
            + ["not expected: " + line for line in (got - want).elements()])


def main():
    if sys.argv[1:2] == ["--check-stub"]:
        with open(sys.argv[2], encoding="utf-8") as f:
            wrong = check_output(f.read(), expected_from_stub())
        print("\n".join(wrong) or "the control holds: every stub page failed its heading check in both browsers")
        return 1 if wrong else 0
    from playwright.sync_api import Error, TimeoutError as WaitedTooLong, sync_playwright
    work = tempfile.mkdtemp(prefix="prh-browser-")
    examples = os.path.join(SKILL, "examples")
    if "--stub" in sys.argv:
        hubs, base = stub()
        bench = base + STUB_BENCH
    else:
        bench_hub.build_hub(os.path.join(work, "bench"))
        bench_hub.review_hub(os.path.join(work, "bench"))
        wrap_plan(os.path.join(work, "bench", "plans"))
        plan = os.path.join(work, "bench", "plans", "diffs")
        os.mkdir(plan)
        for name, text in (("plan.json", '{"title": "Diff cases", "docs": ["a.md"]}'), ("a.md", DIFFS)):
            with open(os.path.join(plan, name), "w") as f:
                f.write(text)
        hubs = [serve(os.path.join(examples, "plans"), os.path.join(work, "state"),
                      "--audits=" + os.path.join(examples, "audits")),
                serve(os.path.join(work, "bench", "plans"), os.path.join(work, "bench", "state"))]
        (_, base), (_, bench) = hubs
    pages = pages_for(base, bench)
    problems = []
    with sync_playwright() as p:
        for kind in (getattr(p, name) for name in BROWSERS):
            browser = kind.launch()
            for url, heading, script in pages:
                page = browser.new_page(**({"viewport": PHONE} if url.endswith("/plan/wrap") else {}))
                where = "%s %s" % (kind.name, url)
                say = lambda what, w=where: problems.append("%s: %s" % (w, what))
                page.on("console", lambda m: m.type == "error" and say("console error: " + m.text))
                page.on("pageerror", lambda e: say("page error: %s" % e))
                page.on("requestfailed", lambda r: say("request failed: %s %s" % (r.url, r.failure)))
                page.on("response", lambda r: r.status >= 400 and say("HTTP %d for %s" % (r.status, r.url)))
                response = check = None  # the content check under way, once the page has loaded

                def failed():
                    try:
                        if response.status == 200:
                            page.content()  # a crashed page or lost browser raises: no line
                            print(page_fail(kind.name, url, check), flush=True)
                    except Error as exc:
                        say(str(exc).splitlines()[0])

                try:
                    response = page.goto(url, wait_until="load")
                    check = "heading"
                    page.get_by_role("heading", level=1, name=heading).wait_for(timeout=5000)
                    if script:
                        check = "script"
                        page.wait_for_function(script, timeout=5000)
                        check = "same-text"
                        if not page.evaluate(SAME_TEXT):
                            say("a diff fence's text is not what the server sent")
                            failed()
                except Error as exc:
                    say(str(exc).splitlines()[0])
                    if check and isinstance(exc, WaitedTooLong):  # the check itself ran out
                        failed()
                print("ok" if not any(x.startswith(where + ":") for x in problems) else "FAIL", where)
                page.close()
            browser.close()
    for proc, _ in hubs:
        proc.kill()
    print("\n".join(problems) or "every page rendered, with no console errors or failed requests")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
