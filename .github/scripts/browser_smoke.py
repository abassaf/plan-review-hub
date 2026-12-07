"""CI only: load the hub's pages in Chromium and WebKit and fail on any console error,
page error or failed request. Needs Playwright for Python, which never ships with the skill."""
import os
import re
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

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


def main():
    work = tempfile.mkdtemp(prefix="prh-browser-")
    bench_hub.build_hub(os.path.join(work, "bench"))
    examples = os.path.join(SKILL, "examples")
    hubs = [serve(os.path.join(examples, "plans"), os.path.join(work, "state"),
                  "--audits=" + os.path.join(examples, "audits")),
            serve(os.path.join(work, "bench", "plans"), os.path.join(work, "bench", "state"))]
    (_, base), (_, bench) = hubs
    pages = [base + "/", base + "/plan/api-versioning", base + "/plan/dark-mode",
             base + "/audit/operator-precedence-sweep", base + "/_styleguide",
             base + "/mock/dark-mode/-/mockups/toggle-navbar.html", bench + "/", bench + "/plan/plan-00"]
    problems = []
    try:
        with sync_playwright() as p:
            for kind in (p.chromium, p.webkit):
                browser = kind.launch()
                for url in pages:
                    page = browser.new_page()
                    where = "%s %s" % (kind.name, url)
                    page.on("console", lambda m, w=where: m.type == "error" and problems.append(
                        "%s: console error: %s" % (w, m.text)))
                    page.on("pageerror", lambda e, w=where: problems.append("%s: page error: %s" % (w, e)))
                    page.on("requestfailed", lambda r, w=where: problems.append(
                        "%s: request failed: %s %s" % (w, r.url, r.failure)))
                    page.on("response", lambda r, w=where: r.status >= 400 and problems.append(
                        "%s: HTTP %d for %s" % (w, r.status, r.url)))
                    response = page.goto(url, wait_until="load")
                    page.wait_for_timeout(500)  # let start-up scripts run
                    if response is None or not response.ok:
                        problems.append("%s: did not load" % where)
                    print("ok" if not any(x.startswith(where + ":") for x in problems) else "FAIL", where)
                    page.close()
                browser.close()
    finally:
        for proc, _ in hubs:
            proc.kill()
            proc.wait()
    print("\n".join(problems) or "no console errors or failed requests")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
