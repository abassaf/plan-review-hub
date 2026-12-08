"""CI only: load the hub's pages in Chromium and WebKit. Each must show its own heading,
hub pages must run hub.js, and any console error, page error or failed request fails.
A page that loads with a 200, still reads and fails one of those content checks prints
"PAGE-FAIL <browser> <path> <check>".

--stub serves empty 200s instead, the control: --check-stub FILE then passes only when that
run's output holds that line, once, for every page in both browsers. The run's exit status
says nothing there, as a browser that cannot start or dies on the way fails too.

Needs Playwright for Python, which never ships with the skill."""
import collections
import html.parser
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
import urllib.request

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


# Nested lists 260 levels deep and back, and a quote and a fence in an item. Each browser's
# text must be the server's, which notes are anchored to: Chromium reparses nesting this
# deep and moves the newlines between the items coming back up, so lists stop at 8 levels.
LISTS = ("\n".join("  " * k + f"- node {k}" for k in range(260)) + "\n"
         + "\n".join("  " * k + f"- tail {k}" for k in range(258, -1, -1))
         + "\n\n3. three\n   > quoted\n\n   ```\n   code\n   ```\n4. four\n\n99. widest start\n\n2147483647. too wide\n")


def text_of(rendered):
    """The text a parser finds in HTML, every text node in order."""
    parts = []
    parser = html.parser.HTMLParser()
    parser.handle_data = parts.append
    parser.feed(rendered)
    parser.close()
    return "".join(parts)


LISTED = " && document.querySelector('#doc-1>div').textContent === " + json.dumps(
    text_of(bench_hub.markdown.md_to_html(LISTS)))


# Lists under 491 quotes stay flat, as their nesting took Chromium's parser past its limit,
# which moved a note saved across two items.
DEEP = "\n".join("> " * 491 + row for row in ["  " * k + f"- deep {k}" for k in range(15)]
                 + ["  " * k + f"- back {k}" for k in range(13, -1, -1)]) + "\n"
# So does a list whose eighth-level item holds 489 quotes and a list: once the quote moved
# into the item, Chromium read "leaf", "inner", "outer" and "tail" with no newlines between.
LEAF = "\n".join(["  " * k + f"- item {k}" for k in range(8)] + [
    " " * 16 + "> " * 489 + row for row in ("- leaf", "  - inner", "- outer", "- tail")] + ["- after"]) + "\n"
# a start whose last number is 99, and one that would reach 100 and so counts from 1
STARTS = "98. first\n1. last, at 99\n\n99. first\n1. would be 100\n"
# Notes saved across two items, where fd4a3fe's rendering of this page had them: each
# browser must still have that text there, and highlight just it.
NOTES = (("deep 7\ndeep 8", 4698, "#doc-2"), ("leaf\ninner", 4924, "#doc-3"))
NOTED = "".join(""" && (c => c.textContent.slice(%d, %d) === %s
  && [...c.querySelectorAll('%s span.anno')].map(e => e.textContent).join('') === %s)(
  document.querySelector('[data-srckey]'))"""
                % (start, start + len(note), json.dumps(note), doc, json.dumps(note)) for note, start, doc in NOTES)


# On a 320 px screen, as the same page in a frame that wide, every marker of a list with a
# start number is in view, 99 among them: a wider one is cut off at the document's edge. A
# probe of the marker's text can be 1.3 px narrower than its ink, and fonts differ: "99. "
# leaves 12 px here and "100. " 5, so 8 must be left. The check must also find a copy of the
# 99 list that goes on to 100 cut off.
WIDE = """ && (f => (d => {
  const v = d?.defaultView, at99 = d?.querySelector('ol[start="99"]');
  if (!at99 || v.innerWidth != 320) return false;
  const fits = ol => {
    let clip = 0;
    ol.closest('details').open = true;
    for (let e = ol; (e = e.parentElement);) {
      const s = v.getComputedStyle(e);
      if (s.overflowX != 'visible' || s.contentVisibility == 'auto') clip = Math.max(clip, e.getBoundingClientRect().left);
    }
    return [...ol.children].every((li, k) => {
      const probe = d.body.appendChild(d.createElement('span'));
      probe.style = 'position:absolute;white-space:pre;font:' + v.getComputedStyle(li).font;
      probe.textContent = ol.start + k + '. ';
      const left = li.getBoundingClientRect().left - probe.getBoundingClientRect().width;
      probe.remove();
      return left >= clip + 8;
    });
  };
  const to100 = at99.parentNode.insertBefore(at99.cloneNode(true), at99);
  to100.append(to100.firstElementChild.cloneNode(true));
  const cut = !fits(to100);
  to100.remove();
  return cut && [...d.querySelectorAll('ol[start]')].every(fits);
})(f.contentDocument))(window.narrow ||= Object.assign(document.body.appendChild(document.createElement('iframe')),
  {src: location.href, style: 'border:0;width:320px;height:400px'}))"""


def save_notes(url):
    """Saves NOTES on the page at url, as a reviewer would have before this run."""
    with urllib.request.urlopen(url) as reply:
        page = reply.read().decode("utf-8")
    key = re.search(r"<div class='anno-content' data-srckey='([^']*)'", page).group(1)
    for note, start, _ in NOTES:
        form = {"page": re.search(r'<body data-page="([^"]*)"', page).group(1), "srckey": key, "text": note,
                "comment": "saved before this run", "gstart": start, "gend": start + len(note)}
        with urllib.request.urlopen(urllib.parse.urljoin(url, "/anno-feedback-add"), urllib.parse.urlencode(form).encode()):
            pass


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
    # (the style guide's sample opens with "--- a/…", a file header that is no removed line)
    coloured = (" && !!document.querySelector('pre.diff ins') && !!document.querySelector('pre.diff del b')"
                " && !document.querySelector('pre.diff del').textContent.startsWith('--- ')")
    return [(base + "/", "Plan Review Hub", ran), (base + "/plan/api-versioning", "API versioning strategy", read + FOCUS),
            (base + "/plan/dark-mode", "Dark mode support", read),
            (base + "/audit/operator-precedence-sweep", "Operator-precedence guard", ran),
            (base + "/_styleguide", "Style guide", ran + coloured),
            (base + "/mock/dark-mode/-/mockups/toggle-navbar.html", "Dashboard", None),
            (bench + "/", "Plan Review Hub", ran), (bench + "/plan/plan-00", "Synthetic plan 00", read + coloured),
            (bench + "/plan/diffs", "Diff cases", read + SIGNS + LISTED + NOTED + WIDE)]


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
        plan = os.path.join(work, "bench", "plans", "diffs")
        os.mkdir(plan)
        docs = '"a.md", "lists.md", "deep.md", "leaf.md", "starts.md"'
        for name, text in (("plan.json", '{"title": "Diff cases", "docs": [%s]}' % docs), ("a.md", DIFFS),
                           ("lists.md", LISTS), ("deep.md", DEEP), ("leaf.md", LEAF), ("starts.md", STARTS)):
            with open(os.path.join(plan, name), "w") as f:
                f.write(text)
        hubs = [serve(os.path.join(examples, "plans"), os.path.join(work, "state"),
                      "--audits=" + os.path.join(examples, "audits")),
                serve(os.path.join(work, "bench", "plans"), os.path.join(work, "bench", "state"))]
        (_, base), (_, bench) = hubs
        save_notes(bench + "/plan/diffs")
    pages = pages_for(base, bench)
    problems = []
    with sync_playwright() as p:
        for kind in (getattr(p, name) for name in BROWSERS):
            browser = kind.launch()
            for url, heading, script in pages:
                page = browser.new_page()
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
