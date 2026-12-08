"""CI only: load the hub's pages in Chromium and WebKit. Each must show its own heading,
hub pages must run hub.js, and any console error, page error or failed request fails.
--stub serves empty 200s instead, which must fail. Needs Playwright for Python, which
never ships with the skill."""
import http.server
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

from playwright.sync_api import Error, sync_playwright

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


def main():
    work = tempfile.mkdtemp(prefix="prh-browser-")
    examples = os.path.join(SKILL, "examples")
    if "--stub" in sys.argv:
        hubs, base = stub()
        bench = base
    else:
        bench_hub.build_hub(os.path.join(work, "bench"))
        bench_hub.review_hub(os.path.join(work, "bench"))
        plan = os.path.join(work, "bench", "plans", "diffs")
        os.mkdir(plan)
        for name, text in (("plan.json", '{"title": "Diff cases", "docs": ["a.md"]}'), ("a.md", DIFFS)):
            with open(os.path.join(plan, name), "w") as f:
                f.write(text)
        hubs = [serve(os.path.join(examples, "plans"), os.path.join(work, "state"),
                      "--audits=" + os.path.join(examples, "audits")),
                serve(os.path.join(work, "bench", "plans"), os.path.join(work, "bench", "state"))]
        (_, base), (_, bench) = hubs
    # url, the heading only that page has, and what hub.js does there once it has run
    ran = "!!document.querySelector('input[name=theme]').onchange"
    read = ran + " && /docs read/.test(document.querySelector('.read-count').textContent)"
    # review.css hides the before text in Changes, the view a review page opens on
    review = (" && document.querySelector('.rv input.vc').checked"
              " && getComputedStyle(document.querySelector('.rs.rb')).display === 'none'"
              " && getComputedStyle(document.querySelector('.rs.ra')).display !== 'none'")
    # (the style guide's sample opens with "--- a/…", a file header that is no removed line)
    coloured = (" && !!document.querySelector('pre.diff ins') && !!document.querySelector('pre.diff del b')"
                " && !document.querySelector('pre.diff del').textContent.startsWith('--- ')")
    pages = [(base + "/", "Plan Review Hub", ran), (base + "/plan/api-versioning", "API versioning strategy", read),
             (base + "/plan/dark-mode", "Dark mode support", read),
             (base + "/audit/operator-precedence-sweep", "Operator-precedence guard", ran),
             (base + "/_styleguide", "Style guide", ran + coloured),
             (base + "/mock/dark-mode/-/mockups/toggle-navbar.html", "Dashboard", None),
             (bench + "/", "Plan Review Hub", ran), (bench + "/plan/plan-00", "Synthetic plan 00", read + coloured),
             (bench + "/plan/diffs", "Diff cases", read + SIGNS),
             (bench + "/plan/rev", "Review: t3/resume", ran + review)]
    problems = []
    with sync_playwright() as p:
        for kind in (p.chromium, p.webkit):
            browser = kind.launch()
            for url, heading, script in pages:
                page = browser.new_page()
                where = "%s %s" % (kind.name, url)
                say = lambda what, w=where: problems.append("%s: %s" % (w, what))
                page.on("console", lambda m: m.type == "error" and say("console error: " + m.text))
                page.on("pageerror", lambda e: say("page error: %s" % e))
                page.on("requestfailed", lambda r: say("request failed: %s %s" % (r.url, r.failure)))
                page.on("response", lambda r: r.status >= 400 and say("HTTP %d for %s" % (r.status, r.url)))
                try:
                    page.goto(url, wait_until="load")
                    page.get_by_role("heading", level=1, name=heading).wait_for(timeout=5000)
                    if script:
                        page.wait_for_function(script, timeout=5000)
                        if not page.evaluate(SAME_TEXT):
                            say("a diff fence's text is not what the server sent")
                except Error as exc:
                    say(str(exc).splitlines()[0])
                print("ok" if not any(x.startswith(where + ":") for x in problems) else "FAIL", where)
                page.close()
            browser.close()
    for proc, _ in hubs:
        proc.kill()
    print("\n".join(problems) or "every page rendered, with no console errors or failed requests")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
