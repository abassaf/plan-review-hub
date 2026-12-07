"""CI only: load the hub's pages in Chromium and WebKit. Each must show its own heading,
hub pages must run hub.js, and any console error, page error or failed request fails.
--stub serves empty 200s instead, which must fail. Needs Playwright for Python, which
never ships with the skill.

Exits 0 when every page passed, and PAGE_FAILED only when all that went wrong is pages
without their heading or hub.js signal in time. Anything else exits 1: an error on a
page, a navigation, renderer, protocol or launch error, or a crash. 2 is a bad command
line. So the --stub run can require PAGE_FAILED and no breakage can pass for it."""
import http.server
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

from playwright.sync_api import Error, TimeoutError as WaitedTooLong, sync_playwright

SKILL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "skills", "plan-review-hub")
SCRIPTS = os.path.join(SKILL, "scripts")
PAGE_FAILED = 3  # ci.yml requires exactly this from the --stub run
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


def main():
    if sys.argv[1:] not in ([], ["--stub"]):
        print("usage: browser_smoke.py [--stub]", file=sys.stderr)
        return 2
    work = tempfile.mkdtemp(prefix="prh-browser-")
    examples = os.path.join(SKILL, "examples")
    if "--stub" in sys.argv:
        hubs, base = stub()
        bench = base
    else:
        bench_hub.build_hub(os.path.join(work, "bench"))
        hubs = [serve(os.path.join(examples, "plans"), os.path.join(work, "state"),
                      "--audits=" + os.path.join(examples, "audits")),
                serve(os.path.join(work, "bench", "plans"), os.path.join(work, "bench", "state"))]
        (_, base), (_, bench) = hubs
    # url, the heading only that page has, and what hub.js does there once it has run
    ran = "!!document.querySelector('input[name=theme]').onchange"
    read = ran + " && /docs read/.test(document.querySelector('.read-count').textContent)"
    pages = [(base + "/", "Plan Review Hub", ran), (base + "/plan/api-versioning", "API versioning strategy", read),
             (base + "/plan/dark-mode", "Dark mode support", read),
             (base + "/audit/operator-precedence-sweep", "Operator-precedence guard", ran),
             (base + "/_styleguide", "Style guide", ran),
             (base + "/mock/dark-mode/-/mockups/toggle-navbar.html", "Dashboard", None),
             (bench + "/", "Plan Review Hub", ran), (bench + "/plan/plan-00", "Synthetic plan 00", read)]
    missed, errors = [], []  # pages without what they should show; all else that went wrong
    with sync_playwright() as p:
        for kind in (p.chromium, p.webkit):
            browser = kind.launch()
            for url, heading, script in pages:
                page = browser.new_page()
                where = "%s %s" % (kind.name, url)
                say = lambda what, to=errors, w=where: to.append("%s: %s" % (w, what))
                page.on("console", lambda m: m.type == "error" and say("console error: " + m.text))
                page.on("pageerror", lambda e: say("page error: %s" % e))
                page.on("crash", lambda _: say("the page crashed"))  # page.close() won't raise
                page.on("requestfailed", lambda r: say("request failed: %s %s" % (r.url, r.failure)))
                page.on("response", lambda r: r.status >= 400 and say("HTTP %d for %s" % (r.status, r.url)))
                try:
                    page.goto(url, wait_until="load")
                    try:  # the checks: only these two waits running out is a failed page
                        page.get_by_role("heading", level=1, name=heading).wait_for(timeout=5000)
                        if script:
                            page.wait_for_function(script, timeout=5000)
                    except WaitedTooLong as exc:
                        say(str(exc).splitlines()[0], missed)
                except Error as exc:  # navigation (its timeout too), renderer or protocol
                    say(str(exc).splitlines()[0])
                print("ok" if not any(x.startswith(where + ":") for x in missed + errors) else "FAIL", where)
                page.close()
            # nor will it for a lost browser. Our own close disconnects too, so look before it
            if not browser.is_connected():
                errors.append("%s: the browser was lost" % kind.name)
            browser.close()
    for proc, _ in hubs:
        proc.kill()
    print("\n".join(errors + missed) or "every page rendered, with no console errors or failed requests")
    return 1 if errors else PAGE_FAILED if missed else 0


if __name__ == "__main__":
    sys.exit(main())
