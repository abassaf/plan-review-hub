"""CI only: the outbox and drafts (references/outbox-design.md) in Chromium and WebKit, at
360 and 1,280 px, against real hubs. A gate in front of the hub can refuse a request, hold
it, lose or replace its reply, and counts every add by its client id.

A failed assertion prints "OUTBOX-FAIL <browser> <width> <check> <assertion>" and ends its
check. Every check starts with a comment added online, which must be saved with no script
error, sync.js or not.

--stub serves an empty sync.js, the control: --check-stub FILE passes only when that run's
output holds, once each and no other, the line of the one assertion each check names in
STUB, no browser error or traceback, and an "OUTBOX-DONE <browser> <width>" for each, which is
printed only after Playwright has shut down. The editor fix is in hub.js, so "editor-fix" has no line there:
it must pass, in each browser at each width.

--mutations serves sync.js with one rule broken at a time; each must fail its named check.

--only a,b  --browser chromium  --width 360 narrow a run. Without --browser, each browser
runs in a process of its own, at the same time, and in a --stub run each width too.
Use --shard 0/2 or --shard 1/2 with --stub and --check-stub to split the control's
checks across two runners, each covering both browsers and widths.

Needs Playwright for Python, which never ships with the skill."""
import collections
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(HERE, "..", "..", "skills", "plan-review-hub")
SCRIPTS = os.path.join(SKILL, "scripts")
BROWSERS = ("chromium", "webkit")
WIDTHS = (360, 1280)
TOKEN = "outbox-smoke-token"  # made up here, for hubs in a temporary folder
PASSAGES = ["Passage %s stays as written." % n for n in
            ("one", "two", "three", "four", "five", "six", "seven", "eight")]


class Failed(Exception):
    """An assertion of a check did not hold."""


def build_project(root):
    for pid in ("alpha", "beta"):
        folder = os.path.join(root, "plans", pid)
        os.makedirs(folder)
        with open(os.path.join(folder, "plan.json"), "w") as f:
            json.dump({"title": pid.title() + " plan", "docs": ["a.md"], "decisions": [
                {"id": "d%d" % n, "q": "Question %d?" % n,
                 "options": [{"v": "a", "label": "Option a"}, {"v": "b", "label": "Option b"}]}
                for n in (1, 2)]}, f)
        write_doc(root, pid, PASSAGES)
    return os.path.join(root, "plans")


def write_doc(root, pid, passages):
    with open(os.path.join(root, "plans", pid, "a.md"), "w") as f:
        f.write("# Notes\n\n" + "\n\n".join(passages) + "\n\n" + "Filler line.\n\n" * 40)


class Hub:
    """A hub on 127.0.0.1. It can be stopped and started again on the same port."""

    def __init__(self, plans, state, token=TOKEN):
        self.plans, self.state, self.token, self.port, self.proc = plans, state, token, 0, None
        self.start()

    def start(self, token=None):
        self.token = token or self.token
        log = self.state + ".log"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PLAN_HUB_")}
        with open(log, "w") as out:
            self.proc = subprocess.Popen(
                [sys.executable, "-u", os.path.join(SCRIPTS, "serve.py"), "--host=127.0.0.1", "--port=%d" % self.port,
                 "--plans=" + self.plans, "--state=" + self.state, "--token=" + self.token],
                stdout=out, stderr=subprocess.STDOUT, env=env)
        deadline = time.time() + 10
        while time.time() < deadline:
            with open(log) as f:
                found = re.search(r"running on 127\.0\.0\.1:(\d+)\n", f.read())
            if found:
                self.port = int(found.group(1))
                self.base = "http://127.0.0.1:%d" % self.port
                return
            time.sleep(0.03)
        self.proc.kill()
        sys.exit("hub did not start")

    def stop(self):
        self.proc.terminate()
        self.proc.wait()

    def records(self, page, cut=False):
        """The page's log, as written."""
        path = os.path.join(self.state, "annotations-removed" if cut else "annotations", page + ".jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def added(self, page, cut=False):
        """How many times each id was added to the page's log."""
        return collections.Counter(r.get("id") for r in self.records(page, cut) if r.get("op", "add") == "add")

    def post(self, path, body, as_json=False):
        """A request from somewhere else: another tab, or another reviewer. (status, reply)"""
        data = json.dumps(body).encode() if as_json else urllib.parse.urlencode(body).encode()
        request = urllib.request.Request(self.base + path, data, {
            "Cookie": "prh_token=" + self.token,
            "Content-Type": "application/json" if as_json else "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read() or b"{}")


class Gate:
    """The requests of one kind pass through here. `plan` holds what to do with the next
    ones, in order; after that, `rest` applies. An action is:
      "pass"                  to the hub, and its reply back
      "down"                  refused before the hub sees it
      "lost"                  the hub handles it; the reply never arrives
      ("reply", status, body) answered here; the hub never sees it
      ("after", status, body) the hub handles it; this reply goes back instead of its own
      ("to", base)            handled by the hub at base
      "hold"                  kept in `held` until release()
      "stored"                the hub handles it; its reply is kept in `held` until release()
    `cids` holds an action for every request of one client id, ahead of both.
    """

    def __init__(self):
        self.seen, self.plan, self.rest, self.held, self.cids = [], [], "pass", [], {}

    def handle(self, route):
        fields = dict(urllib.parse.parse_qsl(route.request.post_data or "", keep_blank_values=True))
        self.seen.append(fields)
        self.act(route, self.cids.get(fields.get("cid")) or (self.plan.pop(0) if self.plan else self.rest))

    def act(self, route, action, reply=None):
        if action == "pass":
            # on to an earlier route, as a patched sync.js
            route.fulfill(response=reply) if reply else route.fallback()
        elif action == "down":
            route.abort("connectionrefused")
        elif action == "lost":
            route.fetch()
            route.abort("connectionreset")
        elif action == "hold":
            self.held.append((route, None))
        elif action == "stored":
            self.held.append((route, route.fetch()))
        elif action[0] == "reply":
            route.fulfill(status=action[1], content_type="application/json", body=action[2])
        elif action[0] == "after":
            route.fetch()
            route.fulfill(status=action[1], content_type="application/json", body=action[2])
        elif action[0] == "to":
            url = action[1] + urllib.parse.urlsplit(route.request.url).path
            route.fulfill(response=route.fetch(url=url))

    def release(self, action="pass", index=0):
        route, reply = self.held.pop(index)
        self.act(route, action, reply)

    def held_cids(self):
        return [dict(urllib.parse.parse_qsl(route.request.post_data or "")).get("cid") for route, _ in self.held]

    def sent(self, cid=None):
        return [f for f in self.seen if cid is None or f.get("cid") == cid]


# in the page: what a check reads, and a selection made as a reviewer's
HELPERS = """
window.T = {
  seen: new Set(),
  select(text, nth = 0) {
    document.activeElement?.blur();
    document.querySelectorAll('details').forEach(d => { d.open = true; });
    const w = document.createTreeWalker(document.querySelector('main'), NodeFilter.SHOW_TEXT);
    for (let n; n = w.nextNode();) {
      const i = n.nodeValue.indexOf(text);
      if (i < 0 || !n.parentNode.closest('[data-srckey]') || nth--) continue;
      const r = document.createRange(), s = getSelection();
      r.setStart(n, i); r.setEnd(n, i + text.length);
      s.removeAllRanges(); s.addRange(r);
      n.parentNode.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
      return true;
    }
    return false;
  },
  // a click on the page's text, which ends a selection
  away() {
    document.activeElement?.blur();
    getSelection().removeAllRanges();
    document.querySelector('main h1').dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
  },
  notes() {
    const rows = [...document.querySelector('.fb-list').children, ...document.querySelector('.cut-list').children];
    return rows.map(e => ({id: e.dataset.id, sync: e.dataset.sync || '', why: e.querySelector('.anno-why')?.textContent || '',
      text: e.textContent, buttons: [...e.querySelectorAll('button')].map(b => b.textContent)}));
  },
  cards() {
    return [...document.querySelectorAll('.toasts [role=status]')].filter(c => !c.hidden)
      .map(c => c.textContent + [...c.querySelectorAll('textarea')].map(t => ' [' + t.value + ']').join(''));
  },
  stored() { const o = {}; for (const k of Object.keys(sessionStorage)) o[k] = sessionStorage.getItem(k); return o; },
  leaves() { const e = new Event('beforeunload', {cancelable: true}); dispatchEvent(e); return e.defaultPrevented; },
  wake(n) {
    for (let i = 0; i < n; i++) {
      dispatchEvent(new Event('online'));
      document.dispatchEvent(new Event('visibilitychange'));
      dispatchEvent(new PageTransitionEvent('pageshow'));
    }
  },
  // the stack and its buttons: inside the viewport, above the tab bar and a docked popup, and within reach
  layout() {
    const top = e => e?.getClientRects().length ? e.getBoundingClientRect().top : innerHeight;
    const low = Math.min(top(document.querySelector('.tabbar')), innerWidth > 640 ? innerHeight : top(document.querySelector('#keep-pop')));
    const inside = r => r.top >= 0 && r.left >= 0 && r.right <= innerWidth + 0.5 && r.bottom <= low + 0.5;
    const cards = [...document.querySelectorAll('.toasts .toast')].filter(c => !c.hidden);
    return {sideways: document.documentElement.scrollWidth > innerWidth,
      stack: inside(document.querySelector('.toasts').getBoundingClientRect()), cards: cards.length,
      reach: cards.flatMap(c => [...c.querySelectorAll('button')]).every(b => {
        b.scrollIntoView({block: 'nearest'});
        const r = b.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return inside(r) && b.contains(hit);
      })};
  },
  // where an element is, and whether it is drawn whole: not scrolled out, nor under the toasts or the tab bar
  at(e) {
    const r = e.getBoundingClientRect();
    return {top: r.top, seen: [r.top + 3, r.top + r.height / 2, r.bottom - 3].every(y => e.contains(document.elementFromPoint(r.left + r.width / 2, y)))};
  },
};
// every note the tray has shown as saved
new MutationObserver(() => {
  for (const e of document.querySelectorAll('.fb-item:not([data-sync]), .cut-item:not([data-sync])')) T.seen.add(e.textContent);
}).observe(document, {childList: true, subtree: true});
addEventListener('pageshow', e => {
  (window.shows ||= []).push(e.persisted);
  // which pages came back from the history cache, kept past a reload
  if (e.persisted) sessionStorage.setItem('cached-pages', (sessionStorage.getItem('cached-pages') || '') + location.pathname + ' ');
});
"""
NO_STORAGE = """Object.defineProperty(window, 'sessionStorage', {get() { throw new DOMException('blocked', 'SecurityError'); }});"""


class Tab:
    """One browser tab on a hub, and what a reviewer does in it."""

    def __init__(self, run, page=None):
        self.run, self.page = run, page or run.context.new_page()
        self.errors, self.dialogs, self.replies, self.leave = [], [], [], True
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("dialog", lambda d: (self.dialogs.append(d.type), d.accept() if self.leave else d.dismiss()))
        self.page.on("response", self.reply)

    def reply(self, response):
        if response.url.endswith("-add") and response.status == 200:
            try:
                self.replies.append(response.json())
            except Exception:  # cut off, or never delivered
                pass

    def open(self, path="/plan/alpha", wait=True):
        self.page.goto(self.run.hub.base + path, wait_until="load")
        if wait:
            self.page.evaluate("() => loaded")

    def reload(self, wait=True):
        self.page.reload(wait_until="load")
        if wait:
            self.page.evaluate("() => loaded")

    def js(self, source, arg=None):
        return self.page.evaluate(source, arg)

    def fill(self, selector, text):
        """Types into a field. Playwright focuses it, then inserts the text as a second step, and an
        editor drawn just before takes focus on a timer of its own: the timers that are due fire first."""
        self.run.context.clock.run_for(1)
        if selector == ".kp-comment" and not self.page.locator(selector).is_visible():
            self.page.locator(".cite-toolbar").get_by_text("Comment", exact=True).click()
        self.page.fill(selector, text)

    def select(self, passage, nth=0):
        if not self.js("([t, nth]) => T.select(t, nth)", [passage, nth]):
            raise Failed("select")
        self.page.wait_for_selector("#keep-pop:not([hidden])", timeout=self.run.wait)

    def comment(self, passage, text="A comment."):
        self.select(passage)
        self.fill(".kp-comment", text)
        self.page.click(".kp-feedback")

    def cut(self, passage, reason="A reason."):
        self.select(passage)
        self.fill(".kp-comment", reason)
        self.page.click(".cite-cut")

    def edit(self, text, new):
        """Opens the note's editor and types; nothing is saved."""
        self.js("() => sheet('cut-tray')")
        self.page.click(".fb-item:has-text('%s') .fi-edit" % text)
        self.fill(".anno-edit", new)

    def drop(self, selector, **kw):
        """Presses a button that drops text, once it has shown for long enough to be meant."""
        self.page.wait_for_selector(selector, timeout=self.run.wait)
        self.run.settle(600)
        self.page.click(selector, **kw)

    def notes(self):
        return self.js("() => T.notes()")

    def note(self, text):
        return next((n for n in self.notes() if text in n["text"] or text == n["id"]), None)

    def saved(self, text):
        n = self.note(text)
        return bool(n) and not n["sync"] and not n["why"]

    def waiting(self, text):
        return (self.note(text) or {}).get("sync") == "failed"

    def ever_saved(self, text):
        return self.js("t => [...T.seen].some(x => x.includes(t))", text)

    def banner(self):
        return " | ".join(self.js("() => T.cards()"))

    def stored(self, part=""):
        return {k: v for k, v in self.js("() => T.stored()").items() if k.startswith("prh:") and part in k}

    def popup(self):
        """The popup's text, or None while it is closed."""
        return self.js("() => document.querySelector('#keep-pop').hidden ? null : document.querySelector('.kp-comment').value")

    def editors(self):
        return self.js("() => [...document.querySelector('.fb-list').querySelectorAll('.anno-edit')].map(t => t.value)")

    def field(self, name):
        return self.js("n => document.querySelector('#fbform').elements[n].value", name)

    def receipt(self):
        return self.js("() => document.querySelector('#receipt').textContent")

    def review(self, notes=None):
        """Opens the review form; types the notes, if given."""
        self.js("() => sheet('review')")
        if notes is not None:
            self.fill("#notes", notes)

    def toast(self):
        """Waits for "This plan was updated", after the plan's file changed."""
        self.run.skip(5)
        self.page.wait_for_selector(".toast:has-text('This plan was updated')", timeout=self.run.wait)


class Run:
    """One check in one browser at one width: its project, its hub, its gates and its tabs."""

    def __init__(self, browser, width, work, mode, patch):
        self.width, self.mode, self.browser = width, mode, browser.browser_type.name
        self.wait = 1500 if mode == "stub" else 5000
        self.root = tempfile.mkdtemp(prefix="run-", dir=work)
        self.plans = build_project(self.root)
        self.hubs, self.gates = [], []
        self.hub = self.new_hub()
        self.context = browser.new_context(viewport={"width": width, "height": 480 if width == 360 else 800})
        self.context.add_init_script(HELPERS)
        self.context.clock.install()
        self.gate = self.gate_for(r"/anno-(feedback|removed)-add$")
        if mode == "stub" or patch:
            self.context.route(re.compile(r"/assets/sync\.js"), lambda r: r.fulfill(
                content_type="text/javascript", body="" if mode == "stub" else patch))
        self.sign_in()
        self.tab = Tab(self)

    def new_hub(self, token=TOKEN):
        hub = Hub(self.plans, tempfile.mkdtemp(prefix="state-", dir=self.root), token)
        self.hubs.append(hub)
        return hub

    def gate_for(self, pattern):
        gate = Gate()
        self.gates.append(gate)
        self.context.route(re.compile(pattern), gate.handle)
        return gate

    def sign_in(self, token=TOKEN):
        self.context.add_cookies([{"name": "prh_token", "value": token, "url": self.hub.base}])

    def must(self, name, test):
        """test() must come true within the wait; a plain value is checked once."""
        deadline = time.time() + self.wait / 1000
        while True:
            if test() if callable(test) else test:
                return
            if not callable(test) or time.time() > deadline:
                raise Failed(name)
            self.tab.page.wait_for_timeout(40)

    def skip(self, seconds):
        """The page's clock moves on; timers that came due fire."""
        self.context.clock.fast_forward(int(seconds * 1000))
        self.tab.page.wait_for_timeout(60)

    def settle(self, ms=400):
        """Let the page run, as a reviewer waiting would."""
        self.tab.page.wait_for_timeout(ms)

    def quiet(self, name, count, ms=300):
        """count() must not change while the page runs for a while."""
        before = count()
        self.tab.page.wait_for_timeout(ms)
        self.must(name, count() == before)

    def note(self, text):
        print("note %s %s %s" % (self.browser, self.width, text), flush=True)

    def online_add(self, tab=None, passage=PASSAGES[0]):
        """Every check starts here: a comment added online is saved, with no script error."""
        tab = tab or self.tab
        if not tab.page.url.startswith("http"):
            tab.open()
        tab.comment(passage, "Online first.")
        self.must("online-add", lambda: tab.saved("Online first.")
                  and sum(self.hub.added(tab.js("() => PAGE")).values()) == 1)
        self.must("no-script-error", not tab.errors)
        self.gate.seen.clear()

    def hub_fields(self, page="alpha"):
        return {"page": page, "hub": self.tab.js("() => HUB")}

    def review_by_another(self, rev, notes):
        """Another reviewer saves the plan's review; the new rev."""
        status, reply = self.hub.post("/submit", {
            "planId": "alpha", "title": "Alpha plan", "rev": rev, "hub": self.tab.js("() => HUB"), "verdict": "approve",
            "decisions": {}, "decisionNotes": {}, "notes": notes, "priority": "", "assignee": "",
            "submittedAt": "2026-01-01T00:00:00.000Z", "ua": "another reviewer"}, as_json=True)
        if status != 200:
            raise Failed("another-reviewer-saved")
        return reply["rev"]

    def close(self):
        for gate in self.gates:  # a request still held is let go
            for route, _ in gate.held:
                try:
                    route.abort()
                except Exception:
                    pass
        self.context.close()
        for hub in self.hubs:
            hub.proc.kill()
            hub.proc.wait()


# ─── the checks ──────────────────────────────────────────────────────────────

def offline_two(run):
    tab = run.tab
    run.online_add()
    run.hub.stop()
    tab.comment(PASSAGES[1], "First offline.")
    run.must("banner-offline-1", lambda: "Offline · 1 change waiting" in tab.banner())
    tab.js("() => { window.live = [...document.querySelectorAll('.toasts [role=status]')].find(c => !c.hidden); window.said = live.firstChild; }")
    tab.comment(PASSAGES[2], "Second offline.")
    run.must("banner-offline-2", lambda: "Offline · 2 changes waiting" in tab.banner())
    # the same live region says so: its text changed, and no other card took its place
    run.must("one-live-region", tab.js("() => said.parentNode === live && live.isConnected && said.textContent === 'Offline · 2 changes waiting'"
                                       " && [...document.querySelectorAll('.toasts [role=status]')].filter(c => !c.hidden).length === 1"))
    # an edit is never queued: it says so, and the count stays
    first = tab.note("Online first.")["id"]
    tab.edit("Online first.", "Edited offline.")
    tab.page.click(".anno-edit-save")
    run.must("edit-not-saved", lambda: "Not saved" in tab.note(first)["why"])
    run.must("count-still-2", "Offline · 2 changes waiting" in tab.banner())
    run.hub.start()
    run.skip(1)
    run.must("saved-without-reload", lambda: tab.saved("First offline.") and tab.saved("Second offline."))
    run.must("banner-gone", lambda: "waiting" not in tab.banner())
    run.must("each-once", sorted(run.hub.added("alpha").values()) == [1, 1, 1])
    run.must("no-script-error", not tab.errors)


def reply_shapes(run):
    tab = run.tab
    run.online_add()
    # a comment and a cut whose first try was stored, its reply lost, and then deleted elsewhere
    for cut, text, undo in ((False, "Deleted comment.", "/anno-feedback-remove"), (True, "Deleted cut.", "/anno-removed-undo")):
        kind = "cut" if cut else "comment"
        run.gate.plan = ["lost"]
        (tab.cut if cut else tab.comment)(PASSAGES[1 + cut], text)
        run.must(kind + "-stored", lambda: len(run.hub.records("alpha", cut)) == 2 - cut)
        cid = run.gate.seen[-1]["cid"]
        run.must(kind + "-deleted-elsewhere",
                 run.hub.post(undo, dict(run.hub_fields(), id=("r_" if cut else "fb_") + cid))[0] == 200)
        run.skip(1)
        run.must(kind + "-replayed", lambda: len(run.gate.sent(cid)) == 2)
        run.must(kind + "-gone", lambda: not tab.note(text))
        run.must(kind + "-reply-says-deleted", tab.replies[-1].get("deleted") is True)
        run.must(kind + "-never-saved", not tab.ever_saved(text))
    # a queued cut settles on a 200 with its id and no "ok"
    run.gate.rest = "down"
    tab.cut(PASSAGES[3], "Kept cut.")
    run.must("cut-waiting", lambda: tab.waiting("Kept cut."))
    run.gate.rest = "pass"
    run.skip(1)
    run.must("cut-saved", lambda: tab.saved("Kept cut."))
    run.must("cut-reply-has-no-ok", "ok" not in tab.replies[-1] and tab.replies[-1]["id"].startswith("r_"))
    run.must("no-script-error", not tab.errors)


def lost_reply(run):
    tab = run.tab
    run.online_add()
    run.gate.plan = ["lost"]
    tab.comment(PASSAGES[1], "Reply lost.")
    run.must("stored-by-first-try", lambda: len(run.hub.records("alpha")) == 2)
    run.skip(1)
    run.must("replayed", lambda: len(run.gate.seen) == 2)
    run.must("same-request", run.gate.seen[0] == run.gate.seen[1])
    sent = run.gate.seen[0].get("anchor")
    run.must("full-anchor-replayed", bool(sent) and json.loads(sent)["exact"] == PASSAGES[1])
    run.must("saved", lambda: tab.saved("Reply lost."))
    run.must("one-record", sorted(run.hub.added("alpha").values()) == [1, 1])
    run.must("no-script-error", not tab.errors)


def unknown_reply(run):
    tab = run.tab
    run.online_add()
    cases = (("500-after-write", ("after", 500, '{"ok": false, "error": "could not save"}')),
             ("cut-off-200", ("after", 200, '{"ok": tr')), ("bare-409", ("reply", 409, "{}")))
    for n, (name, action) in enumerate(cases):
        text = "Unknown %d." % n
        run.gate.plan = [action]
        tab.comment(PASSAGES[1 + n], text)
        run.must(name + "-banner", lambda: "The hub could not save · 1 change waiting" in tab.banner())
        run.must(name + "-still-queued", tab.waiting(text) and len(tab.stored(":q:")) == 1)
        run.skip(1)
        run.must(name + "-saved", lambda: tab.saved(text))
        run.must(name + "-same-cid", len(run.gate.sent(run.gate.seen[-1]["cid"])) == 2)
    run.must("each-once", sorted(run.hub.added("alpha").values()) == [1, 1, 1, 1])
    run.must("no-script-error", not tab.errors)


def closed_after_commit(run):
    tab = run.tab
    run.online_add()
    run.gate.plan = ["stored"]  # the hub has it; the tab never hears
    tab.comment(PASSAGES[1], "Closed early.")
    run.must("stored-by-hub", lambda: len(run.hub.records("alpha")) == 2)
    cid = run.gate.seen[0]["cid"]
    tab.reload()
    run.must("replayed-with-the-cid", lambda: len(run.gate.sent(cid)) == 2)
    run.must("saved", lambda: tab.saved("Closed early."))
    run.must("one-record", sorted(run.hub.added("alpha").values()) == [1, 1])
    run.must("nothing-left", not tab.stored(":q:"))
    run.must("no-script-error", not tab.errors)


def stale_list(run):
    tab = run.tab
    run.online_add()
    lists = run.gate_for(r"/anno-feedback\?")
    for when in ("before", "after"):
        text = "Listed %s gone." % when
        lists.rest = "hold"
        tab.reload(wait=False)
        run.must("list-held", lambda: len(lists.held) == 1)
        run.gate.plan = ["lost"]
        tab.comment(PASSAGES[1], text)
        run.must("stored-by-hub", lambda: any(r.get("text") == text for r in run.hub.records("alpha")))
        cid = run.gate.seen[-1]["cid"]
        route = lists.held.pop()[0]
        stale = route.fetch()  # the list as it was while the hub had the note
        run.must("deleted-elsewhere", run.hub.post("/anno-feedback-remove", dict(run.hub_fields(), id="fb_" + cid))[0] == 200)
        if when == "before":
            route.fulfill(response=stale)
            tab.js("() => loaded")
            run.must("not-saved-by-the-list", tab.waiting(text) and not tab.ever_saved(text))
        run.skip(1)
        run.must("gone-" + when, lambda: not tab.note(text) and len(run.gate.sent(cid)) == 2)
        if when == "after":
            route.fulfill(response=stale)
            tab.js("() => loaded")
            run.settle()
            run.must("never-returns", not tab.note(text))
        run.must("never-saved-" + when, not tab.ever_saved(text))
    run.must("no-script-error", not tab.errors)


def refusal(run):
    """The hub refuses an add: it is not sent again until the note's Retry, which says so if it cannot take."""
    tab, text = run.tab, "Refused by the hub."
    run.online_add()
    run.gate.plan = [("reply", 400, json.dumps({"ok": False, "error": "no such passage"}))]
    tab.comment(PASSAGES[1], text)
    refused = lambda: (tab.note(text) or {}).get("why") == "Not saved: no such passage"
    run.must("refusal-is-stored", lambda: len(tab.stored(":e:")) == 1 and len(tab.stored(":q:")) == 1)
    run.must("refusal-shown", lambda: refused() and tab.banner().startswith("1 change not saved"))
    sent = lambda: len(run.gate.seen)
    for when in ("", "-after-a-reload"):
        tab.js("() => T.wake(40)")
        run.skip(60)
        tab.js("() => T.wake(40)")
        run.quiet("not-sent-again" + when, sent)
        run.must("still-refused" + when, sent() == 1 and refused() and tab.js("() => T.leaves()"))
        tab.reload()
    tab.js(NO_REMOVAL)
    retry = lambda: tab.page.click(".fb-item:has-text('%s') button:has-text('Retry')" % text)
    tab.js("() => sheet('cut-tray')")
    retry()
    run.must("retry-says-why", lambda: tab.note(text)["why"] == "Not retried: this browser could not remove it")
    run.quiet("nothing-sent-by-that-retry", sent)
    tab.js(REMOVAL)
    retry()
    run.must("saved-by-the-next-retry", lambda: tab.saved(text) and not tab.stored(":e:") and not tab.stored(":q:"))
    run.must("once", sent() == 2 and sorted(run.hub.added("alpha").values()) == [1, 1])
    run.must("no-script-error", not tab.errors)


def discard(run):
    tab = run.tab
    run.online_add()
    run.gate.rest = "down"
    tab.comment(PASSAGES[1], "To discard.")
    run.must("waiting-is-stored", lambda: tab.waiting("To discard.") and len(tab.stored(":q:")) == 1)
    cid = run.gate.seen[0]["cid"]
    tab.drop(".fb-item:has-text('To discard.') button:has-text('Discard')")
    run.must("removed", lambda: not tab.note("To discard.") and not tab.stored(":q:"))
    tries = len(run.gate.sent(cid))
    run.gate.rest = "pass"
    tab.reload()
    run.skip(20)
    run.must("absent-after-reload", not tab.note("To discard.") and not tab.stored(":q:"))
    run.must("never-sent-again", len(run.gate.sent(cid)) == tries and len(run.hub.records("alpha")) == 1)
    # none while its request is in flight
    run.gate.plan = ["hold"]
    tab.comment(PASSAGES[2], "In flight.")
    run.must("in-flight", lambda: len(run.gate.held) == 1 and tab.note("In flight.")["sync"] == "saving")
    run.must("no-discard-in-flight", tab.note("In flight.")["buttons"] == [])
    run.gate.release()
    run.must("saved", lambda: tab.saved("In flight."))
    run.must("no-script-error", not tab.errors)


def discard_fails(run):
    tab = run.tab
    run.online_add()
    run.gate.rest = "down"
    tab.comment(PASSAGES[1], "Cannot discard.")
    run.must("waiting-is-stored", lambda: tab.waiting("Cannot discard.") and len(tab.stored(":q:")) == 1)
    entry = tab.stored(":q:")
    tab.js("() => { Storage.prototype.removeItem = () => { throw new DOMException('blocked'); }; }")
    tab.drop(".fb-item:has-text('Cannot discard.') button:has-text('Discard')")
    run.must("note-stays-with-the-reason", lambda: "Not discarded" in (tab.note("Cannot discard.") or {}).get("why", ""))
    tab.reload()
    run.must("there-after-reload", lambda: tab.waiting("Cannot discard.") and tab.stored(":q:") == entry)
    run.must("no-script-error", not tab.errors)


# storage that fails in one way at a time
UNREADABLE = ("part => { window.get0 ||= Storage.prototype.getItem; Storage.prototype.getItem = function (k) {"
              " if (k.includes(part)) throw new DOMException('unreadable'); return get0.call(this, k); }; }")
READABLE = "() => { Storage.prototype.getItem = window.get0; }"
NO_REMOVAL = ("() => { window.remove0 ||= Storage.prototype.removeItem;"
              " Storage.prototype.removeItem = () => { throw new DOMException('blocked'); }; }")
REMOVAL = "() => { Storage.prototype.removeItem = window.remove0; }"


def discard_unsure(run):
    tab, text = run.tab, "Written, not read back."
    run.online_add()
    run.gate.rest = "down"
    # the add is written, but its read-back fails: storage may hold it
    tab.js(UNREADABLE, ":q:")
    tab.comment(PASSAGES[1], text)
    run.must("says-not-saved-on-this-device", lambda: "Not saved on this device: keep this tab open" in tab.banner())
    cid = run.gate.seen[0]["cid"]
    tab.js(NO_REMOVAL)
    tab.drop(".fb-item:has-text('%s') button:has-text('Discard')" % text)
    run.must("discard-says-why", lambda: "Not discarded" in (tab.note(text) or {}).get("why", ""))
    tab.js(READABLE)
    run.must("the-add-is-in-storage", len(tab.stored(":q:")) == 1)
    # the hub saves it while the removal still fails: saved here, not sent again, and cleared at the next load
    run.gate.rest = "pass"
    tab.page.click(".toasts button:has-text('Retry now')")
    run.must("saved-while-the-removal-fails", lambda: tab.saved(text))
    sends = len(run.gate.sent(cid))
    tab.js(REMOVAL)
    tab.js("() => T.wake(5)")
    run.skip(20)
    run.quiet("not-sent-again-in-this-page", lambda: len(run.gate.sent(cid)))
    run.must("its-key-is-still-stored", len(tab.stored(":q:")) == 1 and len(run.gate.sent(cid)) == sends)
    tab.reload()
    run.must("cleared-at-the-next-load", lambda: not tab.stored(":q:") and tab.saved(text))
    run.must("one-record", sorted(run.hub.added("alpha").values()) == [1, 1] and len(run.gate.sent(cid)) == sends + 1)
    run.must("no-script-error", not tab.errors)


def null_reply(run):
    tab, null = run.tab, ("reply", 200, "null")
    run.online_add()
    run.gate.plan = [null]
    tab.comment(PASSAGES[1], "Answered with null.")
    run.must("banner-could-not-save", lambda: "The hub could not save · 1 change waiting" in tab.banner())
    cid = run.gate.seen[0]["cid"]
    run.gate.cids[cid] = null  # and at every later try
    tab.comment(PASSAGES[2], "The next one.")
    run.skip(1.1)
    run.must("next-add-drains", lambda: tab.saved("The next one."))
    run.must("null-add-still-queued", tab.waiting("Answered with null.") and len(tab.stored(":q:")) == 1)
    run.must("under-its-own-cid", {f["cid"] for f in run.gate.seen if f["comment"] == "Answered with null."} == {cid})
    del run.gate.cids[cid]
    run.skip(20)
    run.must("saved-once-answered", lambda: tab.saved("Answered with null."))
    run.must("each-once", sorted(run.hub.added("alpha").values()) == [1, 1, 1])
    run.must("no-script-error", not tab.errors)


# a value of every JSON type for a field of a reply, with ones a script could trip on. None is the add's own id,
# and none is the wrong-hub error, so no reply here settles the add or pauses the queue
SHAPES = [None, True, False, 0, 1, -1, 1.5, "", "x", "fb_0", "this page is from a different hub!", [], [1], ["x"], [[]],
          {}, {"toString": None}, {"valueOf": None, "toString": None}, {"length": 1}, {"id": "x", "ok": True}]


def reply_fuzz(run):
    """One add gets replies of every shape while a second waits behind it: each pass sends each of them once,
    none is skipped, and in the end both are saved once."""
    tab, first, second = run.tab, "Gets every shape.", "Waits behind it."
    run.online_add()
    unknown = ("reply", 500, '{"ok": false, "error": "could not save"}')
    run.gate.rest = unknown
    # the page's clock stands still: no retry fires by itself
    run.context.clock.pause_at(tab.js("() => Date.now()") / 1000 + 1)
    tab.comment(PASSAGES[1], first)
    run.must("banner-could-not-save", lambda: "The hub could not save · 1 change waiting" in tab.banner())
    tab.comment(PASSAGES[2], second)
    run.must("two-waiting", lambda: "2 changes waiting" in tab.banner())
    cids = {json.loads(v)["b"]["comment"]: k[-24:] for k, v in tab.stored(":q:").items()}
    a, b = cids[first], cids[second]
    sends = lambda: [len(run.gate.sent(a)), len(run.gate.sent(b))]
    retry = lambda: tab.page.click(".fb-item:has-text('%s') button:has-text('Retry')" % first)
    over = lambda: tab.waiting(first) and tab.waiting(second)
    rng, want = random.Random(59), sends()
    replies = [(400, {"error": {"toString": None}})]  # the one that starved the queue: coercing it throws
    for _ in range(24):
        body = rng.choice(SHAPES) if rng.random() < 0.2 else {
            field: rng.choice(SHAPES) for field in ("id", "ok", "deleted", "error", "rev") if rng.random() < 0.7}
        replies.append((rng.choice([200, 200, 400, 404, 409, 500, 503]), body))
    for n, (status, body) in enumerate(replies):
        run.gate.cids[a] = ("reply", status, json.dumps(body))
        retry()
        want = [want[0] + 1, want[1] + 1]
        try:
            run.must("each-sent-once-in-pass", lambda: sends() == want and over())
        except Failed:
            raise Failed("each-sent-once-after-reply-%d-of-%d-%s" % (n, status, re.sub(r"\W+", "-", json.dumps(body))))
        run.must("the-first-is-still-queued", len(tab.stored(":q:")) == 2)
    # an add whose request throws in the page is not sent, and the one behind it still is
    tab.js("cid => { const real = fetch; window.fetch = (u, o) => {"
           " if (String(o && o.body).includes(cid)) throw new Error('thrown in the page'); return real(u, o); }; window.mend = () => { window.fetch = real; }; }", a)
    retry()
    want = [want[0], want[1] + 1]
    run.must("an-add-that-throws-does-not-hold-the-next", lambda: sends() == want and over())
    tab.js("() => mend()")
    del run.gate.cids[a]
    run.gate.rest = "pass"
    retry()
    run.must("both-saved", lambda: tab.saved(first) and tab.saved(second))
    run.must("each-once", sorted(run.hub.added("alpha").values()) == [1, 1, 1] and not tab.stored(":q:"))
    run.must("under-one-cid-each", {f["cid"] for f in run.gate.seen} == {a, b})
    run.must("no-script-error", not tab.errors)


def tray_reach(run):
    tab = run.tab
    run.online_add()
    run.gate.rest = "down"
    tab.js(BREAK_WRITES)
    tab.comment(PASSAGES[1], "Under the banner?")
    tab.js(MEND_WRITES)
    run.must("banner-with-the-storage-warning", lambda: "Offline · 1 change waiting · Not saved on this device" in tab.banner())
    tab.js("() => sheet('cut-tray')")
    run.settle(300)
    # every button of the open tray can be scrolled clear of the stack and takes its own click
    covered = tab.js("""() => [...document.querySelectorAll('#cut-tray button')].filter(b => b.getClientRects().length).filter(b => {
      b.scrollIntoView({block: 'nearest'});
      const r = b.getBoundingClientRect();
      return !b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
    }).map(b => b.textContent || b.ariaLabel)""")
    run.must("tray-buttons-clear-of-the-stack", covered == [])
    tab.drop(".fb-item:has-text('Under the banner?') button:has-text('Discard')", timeout=run.wait)
    run.must("discard-takes-its-click", lambda: not tab.note("Under the banner?"))
    run.must("no-script-error", not tab.errors)


def two_tabs(run):
    one, two = run.tab, Tab(run)
    run.online_add()
    two.open()
    run.gate.rest = "down"
    for tab, name in ((one, "One"), (two, "Two")):
        tab.page.bring_to_front()  # a tab behind another is slow to act in
        for n in range(20):
            tab.comment(PASSAGES[n % 8], "%s %02d." % (name, n))
    run.must("first-tab-20-waiting", lambda: "20 changes waiting" in one.banner())
    run.must("second-tab-20-waiting", lambda: "20 changes waiting" in two.banner())
    run.must("own-queue-each", len(one.stored(":q:")) == 20 and len(two.stored(":q:")) == 20)
    run.gate.rest = "pass"
    run.skip(20)
    run.must("all-saved", lambda: one.saved("One 19.") and two.saved("Two 19.")
             and not one.stored(":q:") and not two.stored(":q:"))
    added = run.hub.added("alpha")
    run.must("41-records-each-once", len(added) == 41 and set(added.values()) == {1})
    run.must("no-script-error", not one.errors and not two.errors)


def duplicate_tab(run):
    first = run.tab
    run.online_add()
    run.gate.rest = "down"
    texts = ["Comment i.", "Cut i.", "Comment ii.", "Cut ii."]
    for n, text in enumerate(texts):
        (first.cut if n % 2 else first.comment)(PASSAGES[1 + n], text)
    run.must("queued-in-first", lambda: len(first.stored(":q:")) == 4)
    cids = [json.loads(v)["b"]["cid"] for _, v in sorted(first.stored(":q:").items())]
    run.gate.rest = "hold"
    with first.page.expect_popup() as opened:
        first.js("() => { window.open(location.href); }")
    copy = Tab(run, opened.value)
    copy.page.wait_for_load_state("load")
    # the copy sends the first tab's adds, under the same client ids
    run.must("copy-sends", lambda: len(run.gate.held) == 1 and run.gate.seen[-1]["cid"] == cids[0])
    first.page.click(".toasts button:has-text('Retry now')")
    for n, (text, cid) in enumerate(zip(texts, cids)):
        cut, kind = n % 2, ("cut-" if n % 2 else "comment-") + ("deleted-first" if n > 1 else "success-first")
        undo = "/anno-removed-undo" if cut else "/anno-feedback-remove"
        run.must(kind + "-overlap", lambda: run.gate.held_cids() == [cid, cid])
        mine = next(i for i, (r, _) in enumerate(run.gate.held) if r.request.frame.page == first.page)
        if n < 2:
            # the first tab's success arrives, the note is deleted, then the copy hears "deleted"
            run.gate.release(index=mine)
            run.must(kind + "-saved-in-first", lambda: first.saved(text))
            run.must(kind + "-deleted", run.hub.post(undo, dict(run.hub_fields(), id=("r_" if cut else "fb_") + cid))[0] == 200)
            run.gate.release()
        else:
            # the first tab's success is held; the note is deleted; the copy hears "deleted" first
            route = run.gate.held.pop(mine)[0]
            success = route.fetch()
            run.must(kind + "-deleted", run.hub.post(undo, dict(run.hub_fields(), id=("r_" if cut else "fb_") + cid))[0] == 200)
            run.gate.release()
        run.must(kind + "-gone-in-copy", lambda: not copy.note(text))
        run.must(kind + "-never-saved-in-copy", not copy.ever_saved(text))
        if n > 1:
            route.fulfill(response=success)
        run.must(kind + "-one-add", run.hub.added("alpha", cut)[("r_" if cut else "fb_") + cid] == 1)
    # the limit: a success that was held shows until that tab loads again
    run.gate.rest = "pass"
    run.must("held-success-shows", lambda: first.saved(texts[3]))
    first.reload()
    run.must("gone-at-the-next-load", not any(first.note(t) for t in texts))
    run.must("no-script-error", not first.errors and not copy.errors)


def cross_page(run):
    tab = run.tab
    run.online_add()
    run.gate.rest = "down"
    tab.comment(PASSAGES[1], "From alpha one.")
    tab.comment(PASSAGES[2], "From alpha two.")
    run.must("queued-on-alpha", lambda: len(tab.stored(":q:")) == 2)
    tab.open("/plan/beta")
    run.must("banner-counts-and-links", lambda: "2 changes waiting" in tab.banner()
             and tab.js("() => document.querySelector('.toasts [role=status] a')?.getAttribute('href')") == "/plan/alpha")
    run.must("not-in-this-tray", tab.notes() == [])
    tab.comment(PASSAGES[1], "From beta.")
    run.must("three-waiting", lambda: "3 changes waiting" in tab.banner())
    # one settles: the other two stay stored
    run.gate.rest = ("reply", 500, "{}")
    run.gate.plan = ["pass"]
    run.skip(20)
    run.must("one-settled", lambda: len(tab.stored(":q:")) == 2 and len(run.hub.records("alpha")) == 2)
    run.gate.rest = "pass"
    run.skip(20)
    run.must("all-sent", lambda: not tab.stored(":q:") and tab.saved("From beta."))
    sent = {f["comment"]: f["page"] for f in run.gate.seen}
    run.must("each-with-its-page", sent == {"From alpha one.": "alpha", "From alpha two.": "alpha", "From beta.": "beta"})
    run.must("logs", sorted(run.hub.added("alpha").values()) == [1, 1, 1] and sorted(run.hub.added("beta").values()) == [1])
    run.must("banner-gone", lambda: "waiting" not in tab.banner())
    run.must("no-script-error", not tab.errors)


BREAK_WRITES = "() => { window.setItem0 = Storage.prototype.setItem; Storage.prototype.setItem = () => { throw new DOMException('full'); }; }"
MEND_WRITES = "() => { Storage.prototype.setItem = window.setItem0; }"


def history(run):
    tab = run.tab
    run.online_add()
    run.gate.rest = "down"
    tab.comment(PASSAGES[1], "Stored one.")
    tab.js(BREAK_WRITES)
    tab.comment(PASSAGES[2], "Memory one.")
    tab.js(MEND_WRITES)
    run.must("memory-only-says-so", lambda: "Not saved on this device: keep this tab open" in tab.banner())
    run.must("one-stored", len(tab.stored(":q:")) == 1)
    cid = json.loads(list(tab.stored(":q:").values())[0])["b"]["cid"]
    tries = len(run.gate.sent(cid))
    # the page goes into the history cache; a later page settles the stored add; the page comes back
    tab.js("() => { dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true})); }")
    tab.js("() => { for (const k of Object.keys(sessionStorage)) if (k.includes(':q:')) sessionStorage.removeItem(k); }")
    run.gate.rest = "pass"
    run.skip(20)
    tab.js("() => { dispatchEvent(new Event('online')); dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})); }")
    run.must("memory-add-sent", lambda: tab.saved("Memory one."))
    run.must("settled-add-not-sent", len(run.gate.sent(cid)) == tries)
    run.must("its-note-left", not tab.note("Stored one."))
    run.must("no-script-error", not tab.errors)
    # the same through a real back and forward: Chromium must bring the page back from its cache
    run.gate.rest = "down"
    tab.reload()
    tab.comment(PASSAGES[3], "Stored two.")
    tab.js(BREAK_WRITES)
    tab.comment(PASSAGES[4], "Memory two.")
    tab.js(MEND_WRITES)
    run.must("one-stored-again", lambda: len(tab.stored(":q:")) == 1)
    cid = json.loads(list(tab.stored(":q:").values())[0])["b"]["cid"]
    tab.open("/plan/beta")
    run.gate.rest = "pass"
    run.skip(20)
    run.must("later-page-settled-it", lambda: not tab.stored(":q:"))
    tries = len(run.gate.sent(cid))
    tab.page.go_back(wait_until="commit")  # a page from the cache fires no load event
    tab.page.wait_for_function("() => window.shows && document.readyState === 'complete' && typeof loaded !== 'undefined'")
    cached = tab.js("() => window.shows.at(-1)")
    if run.browser == "chromium" and not cached:
        raise Failed("a-real-history-restore-in-chromium")
    if cached:
        run.skip(20)
        run.must("restored-memory-add-sent", lambda: tab.saved("Memory two."))
        run.must("restored-settled-add-not-sent", len(run.gate.sent(cid)) == tries and not tab.note("Stored two."))
    run.note("history: a real back-forward restore was %s" % ("seen (pageshow.persisted) and counted" if cached else "not seen; not counted"))


def submit_409(run):
    tab = run.tab
    run.online_add()
    first = tab.field("rev")
    tab.review("My draft notes.")
    run.must("draft-stored", lambda: len(tab.stored(":draft:")) == 1)
    second = run.review_by_another(first, "Their first review.")
    tab.page.click("#fbform button[type=submit]")
    run.must("real-409", lambda: "a newer review of this plan was saved" in tab.receipt())
    draft = json.loads(list(tab.stored(":draft:").values())[0])
    run.must("draft-kept-with-its-base", draft["v"]["notes"] == "My draft notes." and draft["base"] == first)
    tab.reload()
    run.must("shows-the-saved-review", tab.field("notes") == "Their first review." and tab.field("rev") == second)
    run.must("the-choice", "You have an unsent draft from" in tab.receipt()
             and tab.js("() => document.querySelector('#notes').disabled"))
    run.must("the-choice-asks-before-leaving", tab.js("() => T.leaves()"))
    tab.review()
    run.settle(300)
    run.must("the-choice-in-view", tab.js("() => [...document.querySelectorAll('#receipt button')].map(b => T.at(b).seen)") == [True, True])
    tab.drop("#receipt button:has-text('Show my draft')")
    run.must("draft-shown", tab.field("notes") == "My draft notes."
             and tab.js("() => document.querySelector('#fbform [type=submit]').textContent") == "Replace the saved review")
    run.review_by_another(second, "Their second review.")
    tab.page.click("#fbform button[type=submit]")
    run.must("409-again", lambda: "a newer review of this plan was saved" in tab.receipt())
    with open(os.path.join(run.hub.state, "feedback", "alpha.json")) as f:
        run.must("nothing-overwritten", json.load(f)["notes"] == "Their second review.")
    run.must("draft-still-stored", len(tab.stored(":draft:")) == 1)
    tab.reload()
    tab.js("() => sheet('review')")
    tab.drop("#receipt button:has-text('Discard the draft')")
    run.must("draft-removed", lambda: not tab.stored(":draft:") and tab.field("notes") == "Their second review."
             and not tab.js("() => document.querySelector('#notes').disabled"))
    # a draft begun now is written against the review shown now
    tab.review("A fresh draft.")
    run.must("fresh-draft-has-the-rev-shown", lambda: [json.loads(v)["base"] for v in tab.stored(":draft:").values()] == [tab.field("rev")])
    tab.reload()
    run.must("fresh-draft-not-offered-as-older", lambda: tab.field("notes") == "A fresh draft." and "restored" in tab.receipt()
             and not tab.js("() => document.querySelector('#notes').disabled"))
    run.must("no-script-error", not tab.errors)


def held_touch(run):
    """The page draws a button that drops text under a finger: held since before it, back 60 ms after it lifts, or down
    100 ms after the draw. None of these may press it; a tap once it has shown a while, a key, or a click with no press does."""
    run.online_add()
    middle = """e => { const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }"""
    for height, tab in screens(run):
        touch = None
        if run.browser == "chromium":  # Playwright's WebKit has no way to hold a touch: there it is the mouse
            touch = run.context.new_cdp_session(tab.page)
            touch.send("Emulation.setTouchEmulationEnabled", {"enabled": True})

        def down(x, y, hand):
            if hand == "touch":
                touch.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
            else:
                tab.page.mouse.move(x, y)
                tab.page.mouse.down()

        def up(hand):
            if hand == "touch":
                touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            else:
                tab.page.mouse.up()

        # the review saved by another since the draft began, then the draft of the review shown
        for label, says in (("Discard the draft", "You have an unsent draft from"), ("Discard draft", "Unsent draft from")):
            tab.review("My draft for %s." % label)
            run.must("draft-stored", lambda: len(tab.stored(":draft:")) == 1)
            if label == "Discard the draft":
                run.review_by_another(tab.field("rev"), "Their review, %d." % height)
            button = tab.page.locator("#receipt button:has-text('%s')" % label)
            kept = lambda: len(tab.stored(":draft:")) == 1 and says in tab.receipt()
            for hand in ("touch", "mouse") if touch else ("mouse",):
                for when in ("held", "again", "early"):
                    where = "%s-%s-%s-%d" % (when, hand, label.replace(" ", "-").lower(), height)
                    sync = run.gate_for(r"/assets/sync\.js")
                    sync.plan = ["hold"]
                    tab.page.reload(wait_until="commit")
                    run.must("sync-js-held", lambda: sync.held)
                    run.must("hub-js-ran", lambda: tab.js("() => typeof sheet === 'function' && !form.querySelector('[type=submit]').disabled"))
                    tab.review()
                    run.settle(300)
                    tab.js("() => { window.clicks = 0; addEventListener('click', e => { clicks += e.isTrusted; }, true); }")
                    # the page's clock stands still from here, so a slow run is no slower for the page
                    run.context.clock.pause_at(tab.js("() => Date.now()") / 1000 + 1)
                    if when != "early":
                        down(*tab.page.locator("#fbform [type=submit]").evaluate(middle), hand)
                    sync.release()
                    run.must("the-choice", lambda: says in tab.receipt())
                    if when == "held":
                        run.context.clock.run_for(700)  # so the click comes late enough and only its press is early
                    if when != "early":
                        up(hand)
                        # a long press sends no click, and would prove nothing
                        run.must("a-click-came-" + where, lambda: tab.js("() => clicks") == 1)
                    if when != "held":
                        run.context.clock.run_for(60 if when == "again" else 100)
                        button.evaluate("b => b.scrollIntoView({block: 'nearest'})")
                        down(*button.evaluate(middle), hand)
                        up(hand)
                        run.must("a-click-came-" + where, lambda: tab.js("() => clicks") == (1 if when == "early" else 2))
                    run.must("draft-kept-" + where, kept())
                    run.context.clock.run_for(700)
                    run.context.clock.resume()
            # shown for a while: a tap counts, and so does a key
            if label == "Discard draft":
                down(*button.evaluate(middle), hand)
                up(hand)
            else:
                button.press("Enter")
            run.must("then-discards-%s-%d" % (label.replace(" ", "-").lower(), height), lambda: not tab.stored(":draft:") and says not in tab.receipt())
        # the same rule on a button of its own, by events no browser here sends by itself
        tab.js("""() => { window.hits = 0; window.dropper = aim('Drop', 'btn', () => hits++); const near = el('i', '', 'near');
          document.querySelector('#receipt').append(near, dropper);
          window.fire = (e, type, detail) => e.dispatchEvent(new (type === 'click' ? MouseEvent : PointerEvent)(type, {bubbles: true, detail}));
          window.near_miss = () => { fire(near, 'pointerdown'); fire(near, 'pointerup'); fire(dropper, 'click', 1); return hits; }; }""")
        run.must("a-click-as-it-is-drawn-is-early", tab.js("() => { fire(dropper, 'click', 1); return hits; }") == 0)
        run.must("a-key-is-never-early", tab.js("() => { fire(dropper, 'click', 0); return hits; }") == 1)
        run.settle(700)
        run.must("a-press-beside-the-button-counts", tab.js("near_miss") == 2)
        run.settle(700)
        run.must("a-click-with-no-press-counts", tab.js("() => { fire(dropper, 'click', 1); return hits; }") == 3)
        tab.js("() => fire(document.body, 'pointerdown')")
        run.must("a-press-that-never-ends-stops-nothing", tab.js("() => { fire(dropper, 'click', 1); return hits; }") == 4)
        tab.js("() => { sheet(''); sheet('review'); }")
        run.must("early-as-its-sheet-opens", tab.js("near_miss") == 4)
        run.must("no-script-error", not tab.errors)


def back_twice(run, tab, shows):
    """Back twice, to the plan's first page, until the script `shows` holds there. True if the page came back from the
    history cache, which Chromium's must; Playwright's WebKit loads it again."""
    from playwright.sync_api import Error
    for _ in range(2):
        tab.page.go_back(wait_until="commit")
        tab.page.wait_for_function("() => window.T && document.readyState === 'complete' && typeof loaded !== 'undefined'")
    try:
        tab.page.wait_for_function(shows, timeout=run.wait)
    except Error:
        raise Failed("the-page-back-shows-what-is-stored")
    tab.js("() => loaded")
    cached = "/plan/alpha" in (tab.js("() => sessionStorage.getItem('cached-pages')") or "")
    if run.browser == "chromium" and not cached:
        raise Failed("a-real-history-restore-in-chromium")
    run.note("%s: the plan's first page %s" % (run.name, "came back from the history cache, and was counted" if cached
                                               else "was loaded again, not restored"))
    return cached


NOTES_ARE = "t => document.querySelector('#notes')?.value === %s"


def type_in_notes(tab, text):
    tab.js("() => { sheet('review'); const t = document.querySelector('#notes'); t.focus(); t.setSelectionRange(t.value.length, t.value.length); }")
    tab.page.keyboard.type(text)


def draft_notes(tab):
    return [json.loads(v)["v"]["notes"] for v in tab.stored(":draft:").values()]


def back_draft(run):
    tab, newer = run.tab, "The newer draft, typed on the later page."
    run.online_add()
    tab.review("An older draft.")
    run.must("older-draft-stored", lambda: len(tab.stored(":draft:")) == 1)
    tab.open("/plan/beta")
    tab.open()
    run.must("draft-on-the-later-page", lambda: tab.field("notes") == "An older draft.")
    tab.review(newer)
    run.must("newer-draft-stored", lambda: draft_notes(tab) == [newer])
    # Back twice, to the plan's first page: from the history cache it comes back showing the older text
    cached = back_twice(run, tab, "() => document.querySelector('#notes')?.value === %s" % json.dumps(newer))
    type_in_notes(tab, " And more.")
    run.must("an-edit-builds-on-the-newer-draft", lambda: draft_notes(tab) == [newer + " And more."])
    run.must("older-text-set-aside", not cached or "[An older draft.]" in tab.banner())
    run.must("no-script-error", not tab.errors)


FILL_FORM = """([word, n]) => { const f = document.querySelector('#fbform');
  for (const e of [f.notes, f.priority, f.assignee, f.elements.decnote__d1]) e.value = word + ' ' + e.name, e.dispatchEvent(new Event('input', {bubbles: true}));
  f.verdict[n].click(); f.elements.dec__d1[n].click(); return JSON.stringify(values()); }"""
WAITS = "() => /put back/.test(document.querySelector('#receipt').textContent) && document.querySelector('#notes').disabled"


def back_past_the_cache(run, tab, steps, plan="alpha", wait="load"):
    """Nine more pages, then back to a plan's page, which has left the history cache by then and is loaded again."""
    for n in range(9):
        tab.page.goto(run.hub.base + "/healthz?%d" % n)
    with tab.page.expect_navigation(url="**/plan/" + plan, wait_until=wait):
        tab.js("n => { setTimeout(() => history.go(-n)); }", steps)
    if wait != "load":
        return
    tab.js("() => loaded")
    run.settle(150)
    run.must("loaded-again", tab.js("() => !window.shows.at(-1)"))


def choose(tab, label):
    tab.review()
    tab.drop("#receipt button:has-text('%s')" % label)


def saved_review(run):
    with open(os.path.join(run.hub.state, "feedback", "alpha.json")) as f:
        return json.load(f)


def back_load(run):
    """The steps in #85: Back loads the plan's first page again, as later pages have pushed it out of the history cache,
    and Chromium puts back that page's older form over the newer draft. The form says so and waits; both copies stay."""
    tab = run.tab
    run.online_add()
    older = tab.js(FILL_FORM, ["Older", 0])
    run.must("older-draft-stored", lambda: draft_notes(tab) == ["Older notes"])
    tab.open("/plan/beta")
    tab.open()
    newer = tab.js(FILL_FORM, ["Newer", 1])
    run.must("newer-draft-stored", lambda: draft_notes(tab) == ["Newer notes"])
    back_past_the_cache(run, tab, 11)
    if run.browser == "chromium":
        run.must("the-form-shows-what-chromium-put-back", tab.js("() => JSON.stringify(values())") == older)
        run.must("it-says-so-and-waits", tab.js(WAITS))
        run.must("the-newer-draft-is-not-written-over", draft_notes(tab) == ["Newer notes"])
        choose(tab, "Show my draft")
        run.must("the-older-text-is-set-aside", lambda: "[Older notes\nOlder decnote__d1]" in tab.banner())
    else:  # WebKit puts it back before the scripts run, and the stored draft is filled in over it, as on main
        run.must("no-choice-to-make", "restored" in tab.receipt() and "Unsent text" not in tab.banner())
    run.must("every-field-shows-the-newer-draft", tab.js("() => JSON.stringify(values())") == newer)
    type_in_notes(tab, " And more.")
    run.must("an-edit-builds-on-the-newer-draft", lambda: draft_notes(tab) == ["Newer notes And more."])
    tab.js("() => document.querySelector('#fbform button[type=submit]').click()")
    run.must("submit-saves-the-newer-draft", lambda: "Saved" in tab.receipt() and not tab.stored(":draft:"))
    saved = saved_review(run)
    run.must("submit-saves-the-newer-draft", {k: saved[k] for k in ("verdict", "decisions", "decisionNotes", "priority", "assignee")}
             == {k: v for k, v in json.loads(newer).items() if k != "notes"} and saved["notes"] == "Newer notes And more.")
    run.must("no-script-error", not tab.errors)


def back_partial(run):
    """The plan's first page had no draft: Chromium puts back only its choices, as the page had them, which are the
    saved review's. The newer draft is filled in again, with nothing to choose."""
    tab = run.tab
    run.online_add()
    tab.review()
    tab.fill('textarea[name="decnote__d1"]', " ")  # whitespace alone is omitted from drafts
    tab.open("/plan/beta")
    tab.open()
    newer = tab.js(FILL_FORM, ["Newer", 1])
    run.must("newer-draft-stored", lambda: draft_notes(tab) == ["Newer notes"])
    back_past_the_cache(run, tab, 11)
    run.must("every-field-shows-the-newer-draft", tab.js("() => JSON.stringify(values())") == newer)
    run.must("no-choice-to-make", "restored" in tab.receipt() and "Unsent text" not in tab.banner()
             and not tab.js("() => document.querySelector('#notes').disabled"))
    run.must("no-script-error", not tab.errors)


def back_unstored(run):
    """Back loads the page again, and storage does not have the text: writes failed, or it cannot be read by then.
    What the browser put back stays, with its citations."""
    tab = run.tab
    run.context.add_init_script("if (localStorage.blocked) " + NO_STORAGE)
    run.online_add()
    tab.review("See ")
    tab.select(PASSAGES[2])
    tab.page.click(".cite-toolbar button:has-text('Cite')")
    run.must("older-draft-stored", ["#cite=c1" in n for n in draft_notes(tab)] == [True])
    older = tab.field("notes")
    tab.js(BREAK_WRITES)
    type_in_notes(tab, " The last edit.")
    run.must("last-edit-in-memory-only", draft_notes(tab) == [older] and "Not saved on this device" in tab.banner())
    last = tab.field("notes")
    back_past_the_cache(run, tab, 9)
    if run.browser == "chromium":
        run.must("the-last-edit-shows-and-it-waits", tab.field("notes") == last and tab.js(WAITS))
        run.must("visible-editor-has-the-last-edit", tab.js("() => document.querySelector('#notes + .cite-composer').textContent.includes('The last edit.')"))
        choose(tab, "Keep the text shown")
        run.must("the-last-edit-is-the-draft", lambda: draft_notes(tab) == [last])
        run.must("the-older-draft-is-set-aside", "Unsent text, 1 of 1" in tab.banner() and "[%s]" % older in tab.banner())
    else:  # as on main: sync.js fills in the stored draft over what WebKit put back
        run.must("the-stored-draft-shows", tab.field("notes") == older)
    tab.js("() => document.querySelector('#fbform button[type=submit]').click()")
    run.must("saved", lambda: "Saved" in tab.receipt())
    saved = saved_review(run)
    run.must("saved-with-its-citation", list(saved.get("citations", {})) == ["c1"])
    run.must("saved-what-was-shown", saved["notes"] == (last if run.browser == "chromium" else older))
    tab.js(BREAK_WRITES)
    last = tab.js(FILL_FORM, ["Last", 1])
    run.must("nothing-stored", not tab.stored(":draft:"))
    back_past_the_cache(run, tab, 9)
    run.must("every-field-shows-the-last-edit", json.loads(tab.js("() => JSON.stringify(values())")) == {**json.loads(last), "citations": {}})
    stored = tab.js(FILL_FORM, ["Stored", 0])
    run.must("draft-stored", draft_notes(tab) == ["Stored notes"])
    tab.js("() => { localStorage.blocked = 1; }")
    back_past_the_cache(run, tab, 9)
    run.must("the-text-shows-with-storage-unreadable", tab.js("() => JSON.stringify(values())") == stored)
    run.must("no-script-error", not tab.errors)


def slow_load(run):
    """Typing before the scripts have run, and again before `load`: the text and the caret stay. Then a Back that is
    still loading: Chromium has put the older text back by then, and the first key waits for a choice."""
    tab, image = run.tab, run.gate_for(r"/slow\.png")
    # an image in the page, so that `load` and pageshow wait for it
    run.context.add_init_script("if (localStorage.slow && location.pathname === '/plan/alpha') document.addEventListener('DOMContentLoaded', "
                                "() => document.body.append(Object.assign(new Image(), {src: '/slow.png?' + Math.random()})))")
    notes = "() => { const t = document.querySelector('#notes'); return [t.value, t.selectionStart]; }"
    run.online_add()
    tab.review("An older draft.")
    run.must("older-draft-stored", draft_notes(tab) == ["An older draft."])
    # hub.js, then sync.js, is late; at 360 px the form opens only once hub.js has run
    hub, sync = run.gate_for(r"/assets/hub\.js"), run.gate_for(r"/assets/sync\.js")
    hub.plan, sync.plan = ["hold"], ["hold"]
    tab.page.goto(run.hub.base + "/plan/beta", wait_until="commit")
    run.must("hub-js-held", lambda: hub.held)
    text = "Typed early."
    if run.width > 900:
        run.must("form-there", lambda: tab.js("() => !!document.querySelector('#notes')"))
        tab.js("() => document.querySelector('#notes').focus()")
        tab.page.keyboard.type(text)
        text += " More."
    hub.release()
    run.must("sync-js-held", lambda: sync.held)
    run.must("hub-js-ran", lambda: tab.js("() => typeof sheet === 'function' && typeof CiteEditor === 'object'"))
    type_in_notes(tab, " More." if run.width > 900 else text)
    tab.page.keyboard.press("ArrowLeft")
    sync.release()
    tab.js("() => loaded")
    run.must("beta-loaded", lambda: tab.js("() => window.shows?.length === 1"))
    run.must("text-and-caret-stay", tab.js(notes) == [text, len(text) - 1])
    back_past_the_cache(run, tab, 9, "beta")
    run.must("still-there-after-back", lambda: tab.js(notes)[0] == text and not tab.js(WAITS))
    tab.open()
    tab.review("A newer draft.")
    run.must("newer-draft-stored", "A newer draft." in draft_notes(tab))
    tab.js("() => { localStorage.slow = 1; }")
    image.rest = "hold"
    back_past_the_cache(run, tab, 11, wait="commit")
    run.must("still-loading", lambda: image.held and tab.js("() => document.readyState") == "interactive" and not tab.js("() => window.shows"))
    # Chromium's restore has come, after the scripts; WebKit's came before them
    run.must("scripts-ran", lambda: tab.js("() => !!window.loaded")
             and tab.field("notes") == ("An older draft." if run.browser == "chromium" else "A newer draft."))
    type_in_notes(tab, " X")
    if run.browser == "chromium":
        run.must("the-key-waits-for-a-choice", lambda: tab.js(WAITS) and tab.field("notes") == "An older draft."
                 and draft_notes(tab) == ["A newer draft."])
        choose(tab, "Show my draft")
        tab.page.click("#notes")
        tab.page.keyboard.press("End")
    tab.page.keyboard.type(" More.")
    run.must("builds-on-the-newer-draft", lambda: draft_notes(tab) == ["A newer draft. More." if run.browser == "chromium" else "A newer draft. X More."])
    image.release()
    run.must("loaded", lambda: tab.js("() => document.readyState") == "complete")
    run.settle(100)
    run.must("and-stays", tab.field("notes") == draft_notes(tab)[0] and not tab.js(WAITS))
    # a load that is slow, not from Back: what is typed before it ends is the draft, with nothing to choose
    image.rest, draft = "hold", draft_notes(tab)[0]
    tab.open("/plan/beta")
    tab.page.goto(run.hub.base + "/plan/alpha", wait_until="commit")
    run.must("held-again", lambda: image.held and tab.js("() => !!window.loaded && !window.shows"))
    type_in_notes(tab, " Y")
    image.release()
    run.must("loaded-again", lambda: tab.js("() => window.shows?.length === 1"))
    run.settle(100)
    run.must("typed-while-loading-is-the-draft", tab.field("notes") == draft + " Y" and draft_notes(tab) == [draft + " Y"] and not tab.js(WAITS))
    if run.browser == "chromium":
        # The Cite toolbar can edit the draft without a key or pointer event inside the form.
        image.rest = "hold"
        back_past_the_cache(run, tab, 11, wait="commit")
        run.must("older-form-back", lambda: image.held and tab.field("notes") == draft and not tab.js("() => window.shows"))
        tab.select(PASSAGES[2])
        tab.page.click(".cite-toolbar button:has-text('Cite')")
        run.must("cite-waits-for-a-choice", tab.js(WAITS) and draft_notes(tab) == [draft + " Y"])
        image.release()
    run.must("no-script-error", not tab.errors)


def back_memory_draft(run):
    """The older draft was never stored, so the page holds it in memory when it comes back."""
    tab, newer = run.tab, "The newer draft, typed on the later page."
    run.online_add()
    tab.js(BREAK_WRITES)
    tab.review("An older draft.")
    run.must("older-draft-in-memory-only", lambda: "Not saved on this device: keep this tab open" in tab.banner()
             and not tab.stored(":draft:"))
    tab.js(MEND_WRITES)
    tab.open("/plan/beta")
    tab.open()
    tab.review(newer)
    run.must("newer-draft-stored", lambda: draft_notes(tab) == [newer])
    cached = back_twice(run, tab, "() => document.querySelector('#notes')?.value === %s" % json.dumps(newer))
    type_in_notes(tab, " And more.")
    run.must("an-edit-builds-on-the-newer-draft", lambda: draft_notes(tab) == [newer + " And more."])
    run.must("older-text-set-aside", not cached or "[An older draft.]" in tab.banner())
    run.must("no-script-error", not tab.errors)


def back_memory_add(run):
    """An add held in memory keeps the page from loading again: it shows its older text, and cannot write it."""
    tab, newer = run.tab, "The newer draft, typed on the later page."
    run.online_add()
    run.gate.rest = "down"
    tab.js(BREAK_WRITES)
    tab.comment(PASSAGES[1], "Held in memory.")
    tab.js(MEND_WRITES)
    run.must("add-in-memory-only", lambda: "Not saved on this device: keep this tab open" in tab.banner() and not tab.stored(":q:"))
    tab.review("An older draft.")
    run.must("older-draft-stored", lambda: draft_notes(tab) == ["An older draft."])
    tab.open("/plan/beta")
    tab.open()
    tab.review(newer)
    run.must("newer-draft-stored", lambda: draft_notes(tab) == [newer])
    cached = back_twice(run, tab, "() => ['An older draft.', %s].includes(document.querySelector('#notes')?.value)" % json.dumps(newer))
    if cached:
        run.must("the-page-kept-what-it-held", tab.field("notes") == "An older draft." and tab.waiting("Held in memory."))
        for typed in (" And more.", " Again."):
            type_in_notes(tab, typed)
            run.settle(150)
            run.must("newer-draft-not-written-over", draft_notes(tab) == [newer])
        run.must("its-text-is-set-aside-as-typed", lambda: "Unsent text, 1 of 1" in tab.banner()
                 and "[An older draft. And more. Again.]" in tab.banner())
        run.must("leave-asks", tab.js("() => T.leaves()"))
        run.gate.rest = "pass"
        run.skip(20)
        run.must("the-add-in-memory-is-sent", lambda: tab.saved("Held in memory."))
    run.must("newer-draft-still-stored", draft_notes(tab) == [newer])
    run.must("no-script-error", not tab.errors)


def back_editor(run):
    """With storage healthy: the page that comes back drops a settled add, and that redraw must not store its older editor text."""
    tab, older, newer = run.tab, "An older editor draft.", "The newer editor text."
    run.online_add()
    run.gate.rest = "down"
    tab.comment(PASSAGES[1], "Queued on alpha.")
    run.must("queued-and-stored", lambda: tab.waiting("Queued on alpha.") and len(tab.stored(":q:")) == 1)
    tab.edit("Online first.", older)
    run.must("older-editor-text-stored", lambda: older in "".join(tab.stored(":ed:").values()))
    tab.open("/plan/beta")
    run.gate.rest = "pass"
    run.skip(20)
    run.must("settled-on-the-later-page", lambda: not tab.stored(":q:") and len(run.hub.records("alpha")) == 2)
    tab.open()
    run.must("editor-reopened", lambda: tab.editors() == [older])
    tab.fill(".anno-edit", newer)
    run.must("newer-editor-text-stored", lambda: newer in "".join(tab.stored(":ed:").values()))
    cached = back_twice(run, tab, "() => document.querySelector('.fb-list .anno-edit')?.value === %s" % json.dumps(newer))
    run.settle()
    stored = "".join(tab.stored(":ed:").values())
    run.must("newer-editor-text-not-written-over", newer in stored and older not in stored and tab.editors() == [newer])
    run.must("older-text-set-aside", not cached or "[%s]" % older in tab.banner())
    run.must("no-script-error", not tab.errors)


def slot_cas(run):
    """A later page of the tab wrote each draft slot (done here by hand, in both engines): this page never writes
    over one or removes one, and what it holds goes to the Unsent text card."""
    tab = run.tab
    run.online_add()
    run.gate.rest = "down"
    tab.js(BREAK_WRITES)
    tab.comment(PASSAGES[1], "Held in memory.")  # so the page cannot simply load again
    tab.js(MEND_WRITES)
    run.must("add-in-memory-only", lambda: "Not saved on this device: keep this tab open" in tab.banner())
    tab.review("An older draft.")
    tab.edit("Online first.", "An older edit.")
    tab.select(PASSAGES[3])
    tab.fill(".kp-comment", "An older comment.")
    slots = lambda: {k: v for k, v in tab.stored().items() if re.search(":(draft|ed|pop):", k)}
    run.must("three-slots-stored", lambda: len(slots()) == 3)
    tab.js("() => { dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true})); }")
    newer = tab.js("""() => { const o = {}; for (const k of Object.keys(sessionStorage)) if (/:(draft|ed|pop):/.test(k)) {
      o[k] = sessionStorage.getItem(k).replace('An older', 'A newer'); sessionStorage.setItem(k, o[k]); } return o; }""")
    tab.js("() => { dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})); }")
    run.must("set-aside-at-once", lambda: "Unsent text, 1 of 3" in tab.banner() and "[An older draft.]" in tab.banner())
    run.must("not-written-over-on-return", slots() == newer)
    # typing in each field
    type_in_notes(tab, " More.")
    tab.js("() => { sheet('cut-tray'); document.querySelector('.fb-list .anno-edit').focus(); }")
    tab.page.keyboard.type(" More.")
    tab.js("() => document.querySelector('.kp-comment').focus()")
    tab.page.keyboard.type(" More.")
    run.settle(200)
    run.must("not-written-over-by-typing", slots() == newer)
    run.must("what-was-typed-is-set-aside", lambda: "Unsent text, 1 of 3" in tab.banner() and "[An older draft. More.]" in tab.banner()
             and len(tab.stored(":lost:")) == 3 and "An older comment. More." in "".join(tab.stored(":lost:").values())
             and "An older edit. More." in "".join(tab.stored(":lost:").values()))
    # nor removed: Escape in the popup, Cancel in the editor, the form set back to what is saved
    tab.page.keyboard.press("Escape")
    tab.js("() => document.querySelector('.fb-list .anno-edit-cancel').click()")  # under the cards at 360 px
    tab.review("")
    run.settle(200)
    run.must("not-removed", slots() == newer and tab.popup() is None and tab.editors() == [])
    run.must("leave-asks", tab.js("() => T.leaves()"))
    tab.reload()
    run.must("the-later-page's-text-after-a-reload", lambda: tab.field("notes") == "A newer draft." and tab.editors() == ["A newer edit."]
             and tab.popup() == "A newer comment." and "Unsent text, 1 of 3" in tab.banner())
    run.must("no-script-error", not tab.errors)


def editor_cancel(run):
    """Editors cancelled while their slot cannot be removed: the text shows until it can be dismissed, and leaving asks."""
    tab = run.tab
    run.online_add()
    tab.comment(PASSAGES[1], "A second note.")
    run.must("second-saved", lambda: tab.saved("A second note."))
    one, two = tab.note("Online first.")["id"], tab.note("A second note.")["id"]
    item = lambda nid, part: '.fb-list [data-id="%s"] %s' % (nid, part)
    slot = lambda: "".join(tab.stored(":ed:").values())
    tab.js("() => sheet('cut-tray')")
    for nid, text in ((one, "First cancelled text."), (two, "Second cancelled text.")):
        tab.page.click(item(nid, ".fi-edit"))
        tab.fill(item(nid, ".anno-edit"), text)
    run.must("both-editors-stored", lambda: "First cancelled text." in slot() and "Second cancelled text." in slot())
    tab.js(NO_REMOVAL)
    # the first goes by Escape: the slot is written again with the one that is left
    tab.page.press(item(one, ".anno-edit"), "Escape")
    run.must("one-editor-left-in-the-slot", lambda: "First cancelled text." not in slot() and "Second cancelled text." in slot()
             and "Unsent text" not in tab.banner())
    # the last goes by Cancel: the slot cannot be removed
    tab.drop(item(two, ".anno-edit-cancel"))
    run.must("failed-cancel-shows", lambda: tab.editors() == [] and "Unsent text, 1 of 1" in tab.banner()
             and "[Second cancelled text.]" in tab.banner())
    run.must("failed-cancel-asks-before-leaving", tab.js("() => T.leaves()"))
    tab.drop(".toasts button:has-text('Dismiss')")
    run.must("dismiss-says-why", lambda: "Not dismissed" in tab.banner())
    tab.js(REMOVAL)
    tab.drop(".toasts button:has-text('Dismiss')")
    run.must("dismissed-once-it-can-be", lambda: "Unsent text" not in tab.banner() and not tab.stored(":ed:"))
    run.must("leave-does-not-ask", not tab.js("() => T.leaves()"))
    tab.reload()
    run.must("no-editor-comes-back", lambda: tab.editors() == [] and "Unsent text" not in tab.banner())
    run.must("no-script-error", not tab.errors)


def draft_revert(run):
    """A shown older draft set back by hand to what is saved is removed, and a draft begun after that is written
    against the saved review, not the older one."""
    tab = run.tab
    run.online_add()
    first = tab.field("rev")
    tab.review("My draft notes.")
    run.must("draft-stored", lambda: len(tab.stored(":draft:")) == 1)
    second = run.review_by_another(first, "Their review.")
    tab.reload()
    tab.review()
    tab.drop("#receipt button:has-text('Show my draft')")
    run.must("draft-shown", tab.field("notes") == "My draft notes.")
    tab.fill("#notes", "Their review.")
    tab.js("() => document.querySelector('#fbform input[name=verdict][value=approve]').click()")
    run.must("removed-once-it-equals-what-is-saved", lambda: not tab.stored(":draft:"))
    tab.fill("#notes", "A fresh draft.")
    run.must("fresh-draft-has-the-saved-review's-rev", lambda: [json.loads(v)["base"] for v in tab.stored(":draft:").values()] == [second])
    tab.reload()
    run.must("fresh-draft-not-offered-as-older", lambda: tab.field("notes") == "A fresh draft." and "restored" in tab.receipt()
             and not tab.js("() => document.querySelector('#notes').disabled"))
    run.must("no-script-error", not tab.errors)


def two_tab_drafts(run):
    one, two = run.tab, Tab(run)
    run.online_add()
    two.open()
    one.review("Draft one.")
    two.review("Draft two.")
    run.must("first-tab-draft-stored", lambda: len(one.stored(":draft:")) == 1)
    run.must("second-tab-draft-stored", len(two.stored(":draft:")) == 1)
    one.reload()
    two.reload()
    run.must("each-its-own", one.field("notes") == "Draft one." and two.field("notes") == "Draft two."
             and "Unsent draft from" in one.receipt())
    two.js("() => sheet('review')")
    two.drop("#receipt button:has-text('Discard draft')")
    run.must("discarded-in-second", lambda: two.field("notes") == "" and not two.stored(":draft:"))
    one.reload()
    run.must("first-keeps-its-draft", one.field("notes") == "Draft one.")
    run.must("no-script-error", not one.errors and not two.errors)


def reload_keeps(run):
    tab = run.tab
    run.online_add()
    run.gate.rest = "down"
    tab.comment(PASSAGES[1], "Queued note.")
    tab.review("Form draft.")
    tab.edit("Online first.", "Editor text.")
    tab.select(PASSAGES[4])
    tab.fill(".kp-comment", "Popup text.")

    def kept(name):
        run.must(name + "-form-draft", lambda: tab.field("notes") == "Form draft.")
        run.must(name + "-popup-text", lambda: tab.popup() == "Popup text.")
        run.must(name + "-editor-text", lambda: tab.editors() == ["Editor text."])
        run.must(name + "-queued-note", lambda: tab.waiting("Queued note."))

    tab.reload()
    kept("reload")
    # the toast's Reload: no prompt, and the scroll position too
    write_doc(run.root, "alpha", PASSAGES + ["A passage the agent added."])
    tab.toast()
    tab.js("() => { sheet(''); scrollTo(0, 700); }")
    asked = len(tab.dialogs)
    tab.page.click(".toast button:has-text('Reload')")
    tab.page.wait_for_selector("text=A passage the agent added.", state="attached", timeout=run.wait)  # behind the tray on a phone
    tab.js("() => loaded")
    kept("toast")
    run.must("toast-no-prompt", len(tab.dialogs) == asked)
    run.must("toast-scroll", lambda: abs(tab.js("() => scrollY") - 700) < 80)
    run.must("no-script-error", not tab.errors)


def popup_reset(run):
    tab = run.tab
    run.online_add()
    tab.select(PASSAGES[2])
    tab.fill(".kp-comment", "Typed, not added.")
    run.must("slot-written", lambda: len(tab.stored(":pop:")) == 1)
    tab.reload()
    run.must("popup-restored", lambda: tab.popup() == "Typed, not added.")
    # main's delayed callbacks empty the box; the text comes back
    tab.js("() => document.dispatchEvent(new Event('selectionchange'))")
    run.skip(1)
    tab.js("() => document.querySelector('[data-srckey]').dispatchEvent(new Event('touchend', {bubbles: true}))")
    run.skip(1)
    run.must("kept-through-callbacks", tab.popup() == "Typed, not added.")
    tab.page.click(".kp-feedback")
    run.must("added-with-the-text", lambda: tab.saved("Typed, not added.") and not tab.stored(":pop:"))
    # the same words elsewhere in the source are another passage: the text is set aside, not carried over
    tab.select("stays as written")
    tab.fill(".kp-comment", "For the first place.")
    tab.select("stays as written", 1)
    run.must("not-carried-to-the-same-words-elsewhere", lambda: tab.popup() == "" and "[For the first place.]" in tab.banner())
    tab.drop(".toasts button:has-text('Dismiss')")
    # Escape while the slot cannot be removed: the popup closes, and its text shows until it can be dismissed
    tab.fill(".kp-comment", "Cancel fails.")
    tab.js(NO_REMOVAL)
    tab.page.keyboard.press("Escape")
    run.must("failed-cancel-shows", lambda: tab.popup() is None and "Unsent text, 1 of 1" in tab.banner()
             and "[Cancel fails.]" in tab.banner())
    run.must("failed-cancel-asks-before-leaving", tab.js("() => T.leaves()"))
    tab.drop(".toasts button:has-text('Dismiss')")
    run.must("dismiss-says-why", lambda: "Not dismissed" in tab.banner())
    tab.js(REMOVAL)
    tab.drop(".toasts button:has-text('Dismiss')")
    run.must("dismissed-once-it-can-be", lambda: "Unsent text" not in tab.banner() and not tab.stored(":pop:"))
    run.must("no-script-error", not tab.errors)


def editor_fix(run, slot=False):
    """hub.js's own fix: a save's reply closes the editor only if its text is what was sent."""
    tab = run.tab
    run.online_add()
    edits = run.gate_for(r"/anno-feedback-edit$")
    edits.plan = ["hold"]
    tab.edit("Online first.", "Sent text.")
    tab.page.click(".anno-edit-save")
    run.must("save-in-flight", lambda: len(edits.held) == 1)
    tab.fill(".anno-edit", "Sent text, and more typed since.")
    edits.release()
    run.must("hub-has-what-was-sent", lambda: run.hub.records("alpha")[0]["text"] == "Sent text.")
    run.settle(200)
    run.must("typed-text-stays", tab.editors() == ["Sent text, and more typed since."])
    if slot:
        run.must("typed-text-stored", lambda: "more typed since" in "".join(tab.stored(":ed:").values()))
        tab.reload()
        run.must("typed-text-after-reload", lambda: tab.editors() == ["Sent text, and more typed since."])
    run.must("no-script-error", not tab.errors)


def editor_typing(run):
    editor_fix(run, slot=True)


def missing_target(run):
    tab = run.tab
    run.online_add()
    tab.comment(PASSAGES[1], "A second note.")
    run.must("second-saved", lambda: tab.saved("A second note."))
    gone = tab.note("A second note.")["id"]
    tab.edit("A second note.", "Editor orphan.")
    tab.select(PASSAGES[5])
    tab.fill(".kp-comment", "Popup orphan.")
    run.must("slots-written", lambda: len(tab.stored(":pop:")) == 1 and len(tab.stored(":ed:")) == 1)
    # sized once the scripts have run: a first size set by the stack's own observer can be a page error (WebKit)
    run.context.add_init_script("document.addEventListener('DOMContentLoaded', () => { window.sized = document.querySelector('.toasts').style.maxHeight; })")
    # the passage and the note go
    write_doc(run.root, "alpha", [p for p in PASSAGES if p != PASSAGES[5]])
    run.must("note-deleted-elsewhere", run.hub.post("/anno-feedback-remove", dict(run.hub_fields(), id=gone))[0] == 200)
    tab.reload()
    run.must("fallback-card", lambda: "Unsent text, 1 of 2" in tab.banner() and "[Popup orphan.]" in tab.banner()
             and PASSAGES[5] in tab.banner())
    run.must("stack-sized-before-it-is-watched", tab.js("() => !!sized"))
    tab.edit("Online first.", "A new editor.")
    run.must("survives-a-new-editor", "Unsent text, 1 of 2" in tab.banner() and "[Popup orphan.]" in tab.banner())
    run.must("leave-asks", tab.js("() => T.leaves()"))
    tab.reload()
    run.must("stored-until-dismiss", lambda: len(tab.stored(":lost:")) == 2 and "Unsent text, 1 of 2" in tab.banner())
    tab.drop(".toasts button:has-text('Dismiss')")
    run.must("the-other-shows", lambda: "Unsent text, 1 of 1" in tab.banner() and "[Editor orphan.]" in tab.banner()
             and len(tab.stored(":lost:")) == 1)
    tab.drop(".toasts button:has-text('Dismiss')")
    run.must("all-dismissed", lambda: "Unsent text" not in tab.banner() and not tab.stored(":lost:"))
    run.must("no-script-error", not tab.errors)


def fallback_stack(run):
    tab = run.tab
    run.online_add()
    for n in range(3):
        tab.select(PASSAGES[1 + n])
        tab.fill(".kp-comment", "Abandoned %d." % n)
        tab.js("() => T.away()")
        if not n:
            run.must("first-fallback", lambda: "Unsent text, 1 of 1" in tab.banner() and "[Abandoned 0.]" in tab.banner())
    run.must("one-of-three", lambda: "Unsent text, 1 of 3" in tab.banner())
    run.gate.rest = "down"
    tab.comment(PASSAGES[5], "Waiting too.")
    run.must("banner-too", lambda: "Offline · 1 change waiting" in tab.banner())
    write_doc(run.root, "alpha", PASSAGES + ["A passage the agent added."])
    tab.toast()
    tab.js("() => sheet('')")
    # too short for three cards, whatever the fonts: the stack must scroll, not leave the screen
    tab.page.set_viewport_size({"width": run.width, "height": 260})
    run.settle(300)
    layout = tab.js("() => T.layout()")
    run.must("stack-scrolls", tab.js("() => { const s = document.querySelector('.toasts'); return s.scrollHeight > s.clientHeight; }"))
    run.must("three-cards", layout["cards"] == 3)
    run.must("no-sideways-scroll", not layout["sideways"])
    run.must("stack-in-view-above-the-bar", layout["stack"])
    run.must("buttons-within-reach", layout["reach"])
    run.must("no-script-error", not tab.errors)


def screens(run):
    """A tab with the review form open at each height: at the narrow width a short screen's, then an ordinary phone's."""
    for height in (480, 915) if run.width == 360 else (800,):
        run.tab = Tab(run)  # with no draft of the last one's
        run.tab.page.set_viewport_size({"width": 412 if height == 915 else run.width, "height": height})
        run.tab.open()
        yield height, run.tab


def unsent_text(run):
    """Shows an "Unsent text" card, for a review draft set aside earlier."""
    run.tab.js("""() => sessionStorage.setItem('prh:' + HUB + ':2:lost:1',
      JSON.stringify({v: {notes: 'Older notes', decisionNotes: {}}}))""")
    run.tab.reload()
    run.must("unsent-text-visible", lambda: "[Older notes]" in run.tab.banner())


def write_notes(run, text):
    """Notes typed as by hand: a click, which brings the field into view, then the keys."""
    run.tab.review()
    run.settle(300)
    run.tab.page.click("#notes", timeout=run.wait)
    run.tab.page.keyboard.type(text)


def submit_with_unsent_text(run):
    for height, tab in screens(run):
        unsent_text(run)
        run.gate.rest = "down" if height == 480 else "pass"
        if height == 480:  # three cards, which would leave the form no room if they took all they ask for
            tab.comment(PASSAGES[0], "Waiting.")
            run.must("banner-too", lambda: "Offline · 1 change waiting" in tab.banner())
            write_doc(run.root, "alpha", PASSAGES + ["A passage the agent added."])
            tab.toast()
        write_notes(run, "Current notes, %d." % height)
        run.must("notes-in-view-%d" % height, tab.js("() => T.at(form.notes).seen"))
        tab.js("() => document.querySelector('#fbform input[name=verdict]').click()")
        tab.page.locator("#fbform button[type=submit]").click(timeout=run.wait)
        run.must("review-saved", lambda: "✓ Saved" in tab.receipt())
        run.settle(300)
        run.must("receipt-in-view-%d" % height, tab.js("() => T.at(document.querySelector('#receipt')).seen"))
        run.must("unsent-text-kept", "[Older notes]" in tab.banner() and len(tab.stored(":lost:")) == 1)
        run.must("no-script-error", not tab.errors)


def toast_while_typing(run):
    notes = lambda: run.tab.js("() => ({...T.at(form.notes), focused: document.activeElement === form.notes})")
    for height, tab in screens(run):
        short = height == 480  # too short for the field to stay where it was
        unsent_text(run)
        write_notes(run, "Typing at %d." % height)
        run.must("draft-stored", lambda: len(tab.stored(":draft:")) == 1)
        before = notes()
        run.must("in-view-first-%d" % height, before["seen"] and before["focused"])
        write_doc(run.root, "alpha", PASSAGES + ["Added at %d." % height])
        tab.toast()
        run.settle(300)
        now = notes()
        run.must("in-view-under-the-toast-%d" % height, now["seen"] and now["focused"])
        run.must("not-moved-by-the-toast-%d" % height, short or abs(now["top"] - before["top"]) < 1)
        tab.page.keyboard.type(" More.")
        run.must("in-view-while-typing-%d" % height, notes()["seen"])
        before = notes()
        tab.page.click(".toast button:has-text('Later')", timeout=run.wait)
        run.settle(300)
        now = notes()
        run.must("in-view-once-dismissed-%d" % height, now["seen"])
        run.must("not-moved-by-the-dismissal-%d" % height, short or abs(now["top"] - before["top"]) < 1)
        write_doc(run.root, "alpha", PASSAGES + ["Added again at %d." % height])
        tab.toast()
        tab.page.click("#notes", timeout=run.wait)
        # the keyboard reaches Submit (WebKit's Tab, as Safari's, takes in no buttons)
        for _ in range(3):
            tab.page.keyboard.press("Tab")
        if run.browser == "chromium":
            run.must("tab-shows-submit-%d" % height, tab.js("""() => document.activeElement.type === 'submit'
              && T.at(document.activeElement).seen"""))
        run.must("no-script-error", not tab.errors)


def receipt_edit(run):
    tab = run.tab
    run.online_add()
    submits = run.gate_for(r"/submit$")
    submits.plan = ["hold"]
    tab.review("Reviewed.")
    tab.js("() => document.querySelector('#fbform input[name=verdict]').click()")
    tab.page.click("#fbform button[type=submit]")
    run.must("controls-off-in-flight", lambda: len(submits.held) == 1 and tab.js("() => document.querySelector('#notes').disabled"))
    submits.release()
    run.must("saved-receipt", lambda: "✓ Saved" in tab.receipt())
    run.must("draft-gone-once-saved", not tab.stored(":draft:"))
    tab.review("Reviewed, then edited.")
    run.must("receipt-goes-at-the-next-edit", lambda: "✓ Saved" not in tab.receipt())
    run.must("no-script-error", not tab.errors)


def stash_fails(run):
    tab = run.tab
    run.online_add()
    tab.js("() => { const set = Storage.prototype.setItem;"
           " Storage.prototype.setItem = function (k, v) { if (k.includes(':pop:')) throw new DOMException('full'); set.call(this, k, v); }; }")
    tab.select(PASSAGES[2])
    tab.fill(".kp-comment", "Not stored.")
    run.must("says-so-at-once", lambda: "Not saved on this device: keep this tab open" in tab.banner())
    write_doc(run.root, "alpha", PASSAGES + ["A passage the agent added."])
    tab.toast()
    layout = tab.js("() => (sheet(''), T.layout())")
    run.must("stack-clear-of-the-popup", layout["stack"] and layout["reach"] and layout["cards"] == 2 and not layout["sideways"])
    tab.js("() => { window.here = 1; }")
    tab.page.click(".toast button:has-text('Reload')")
    run.settle()
    run.must("not-reloaded", tab.js("() => window.here === 1") and tab.popup() == "Not stored.")
    run.must("toast-says-so", "Not reloaded" in tab.banner())
    run.must("no-scroll-slot-left", "prh-reload" not in tab.js("() => T.stored()"))
    # leaving: the page cancels it; whether the browser then asks is its own choice
    run.must("leave-cancelled", tab.js("() => T.leaves()"))
    tab.leave = False
    asked = len(tab.dialogs)
    tab.js("() => { setTimeout(() => location.reload()); }")
    run.settle()
    run.note("stash-fails: the browser's own leave prompt was %s" % ("shown" if len(tab.dialogs) > asked else "not shown"))
    run.must("no-script-error", not tab.errors)
    tab.leave = True


def no_storage(run):
    tab = run.tab
    tab.page.add_init_script(NO_STORAGE)
    run.online_add()
    run.gate.rest = "down"
    tab.comment(PASSAGES[1], "From memory one.")
    tab.comment(PASSAGES[2], "From memory two.")
    run.must("runs-from-memory", lambda: "Offline · 2 changes waiting · Not saved on this device: keep this tab open" in tab.banner())
    run.must("leave-asks", tab.js("() => T.leaves()"))
    run.gate.rest = "pass"
    run.skip(20)
    run.must("saved", lambda: tab.saved("From memory one.") and tab.saved("From memory two."))
    run.must("each-once", sorted(run.hub.added("alpha").values()) == [1, 1, 1])
    run.must("banner-gone", lambda: tab.banner() == "")
    run.must("no-script-error", not tab.errors)


def signed_out(run):
    tab = run.tab
    run.online_add()
    health = run.gate_for(r"/healthz")
    run.hub.stop()
    run.hub.start(token="rotated-" + TOKEN)
    tab.comment(PASSAGES[1], "While signed out.")
    run.must("banner-signed-out", lambda: "Sign in again with the hub link · 1 change waiting" in tab.banner())
    probes = lambda: len(run.gate.seen)
    run.must("one-probe", probes() == 1)
    # a reviewer types a comment beside an open editor: a retry redraws the editor, and the caret stays put
    tab.edit("Online first.", "An edit, open.")
    tab.select(PASSAGES[2])
    tab.fill(".kp-comment", "Typed while signed out.")
    typing = lambda: tab.js("() => document.activeElement.matches('.kp-comment')")
    run.must("typing-in-the-popup", typing())
    # a storm of wake-ups sends nothing before the interval is up
    tab.js("() => T.wake(40)")
    run.quiet("storm-sends-nothing", probes)
    run.skip(15)
    tab.js("() => T.wake(40)")
    run.quiet("still-nothing-at-15s", probes)
    run.skip(1.2)
    run.must("one-probe-per-interval", lambda: probes() == 2)
    run.context.clock.run_for(1)
    run.must("retry-leaves-the-caret", typing())
    tab.page.keyboard.type(" More.")
    run.must("the-keys-reach-the-popup", tab.popup() == "Typed while signed out. More." and tab.editors() == ["An edit, open."])
    tab.js("() => T.wake(40)")
    run.quiet("and-no-more", probes)
    run.must("healthz-not-asked", len(health.seen) == 0)
    run.sign_in("rotated-" + TOKEN)
    run.skip(16.2)
    run.must("saved-after-sign-in", lambda: tab.saved("While signed out."))
    run.must("once", sorted(run.hub.added("alpha").values()) == [1, 1] and probes() == 3)
    run.must("no-script-error", not tab.errors)


def retry_caret(run):
    """A retry redraws the tray under an editor being typed in: its caret, its selection and the keys that follow stay."""
    tab = run.tab
    run.online_add()
    run.hub.stop()
    run.hub.start(token="rotated-" + TOKEN)
    tab.comment(PASSAGES[1], "While signed out.")
    run.must("banner-signed-out", lambda: "Sign in again with the hub link · 1 change waiting" in tab.banner())
    tab.edit("Online first.", "abcdef")
    def keys(key, times):  # the caret moves as a reviewer's does, by the keyboard
        for _ in range(times):
            tab.page.keyboard.press(key)
        tab.js("() => { window.was = document.querySelector('.anno-edit'); }")
    caret = lambda: tab.js("() => { const a = document.activeElement;"
                           " return a.matches('.fb-list .anno-edit') && [a.value, a.selectionStart, a.selectionEnd, a.selectionDirection]; }")
    # the retry draws the row as sending, then as waiting again: the editor on screen is a new one
    retried = lambda n: lambda: len(run.gate.seen) == n and tab.waiting("While signed out.") and tab.js("() => !was.isConnected")
    keys("ArrowLeft", 4)
    run.must("caret-after-ab", (caret() or [])[:3] == ["abcdef", 2, 2])
    run.skip(16.2)
    run.must("retry-redraws-the-editor", retried(2))
    # typed with the keyboard, with no help: nothing here fires the page's due timers first
    tab.page.keyboard.type("X")
    run.must("typed-at-the-caret", (caret() or [])[:3] == ["abXcdef", 3, 3])
    run.context.clock.run_for(1)
    tab.page.keyboard.type("Y")
    run.must("typed-there-after-the-editor's-own-timer", (caret() or [""])[0] == "abXYcdef")
    keys("Shift+ArrowLeft", 3)
    run.must("selected-backward", caret() == ["abXYcdef", 1, 4, "backward"])
    run.skip(16.2)
    run.must("second-retry-redraws-it", retried(3))
    run.must("selection-kept-with-its-direction", caret() == ["abXYcdef", 1, 4, "backward"])
    tab.page.keyboard.type("Z")
    run.must("typed-over-the-selection", (caret() or [""])[0] == "aZcdef")
    run.must("text-stored", lambda: "aZcdef" in "".join(tab.stored(":ed:").values()))
    run.must("no-script-error", not tab.errors)


def redraw_caret(run):
    """Every redraw the outbox makes by itself leaves an editor's selection where it is: an add that settles, one
    deleted meanwhile, one a later page settled, and the pause. (A retry: retry-caret.)"""
    tab = run.tab
    run.online_add()
    tab.edit("Online first.", "abcdef")
    caret = lambda: tab.js("() => { const a = document.activeElement;"
                           " return a.matches('.fb-list .anno-edit') && [a.value, a.selectionStart, a.selectionEnd, a.selectionDirection]; }")

    def add(action, text):
        """An add whose reply is held, then offsets 1 to 4 of the editor selected backward, by the keyboard."""
        run.gate.plan = [action]
        tab.comment(PASSAGES[1], text)
        run.must("add-waiting", lambda: len(tab.stored(":q:")) == 1)
        tab.js("() => sheet('cut-tray')")
        tab.fill(".fb-list .anno-edit", "abcdef")
        for key, times in (("ArrowLeft", 2), ("Shift+ArrowLeft", 3)):
            for _ in range(times):
                tab.page.keyboard.press(key)
        tab.js("() => { window.was = document.querySelector('.fb-list .anno-edit'); }")
        run.must("selected-backward", caret() == ["abcdef", 1, 4, "backward"])

    def kept(name):
        run.must(name + "-redraws-the-editor", lambda: tab.js("() => !was.isConnected") and not tab.stored(":q:"))
        run.must(name + "-keeps-the-selection", caret() == ["abcdef", 1, 4, "backward"])
        tab.page.keyboard.type("X")  # typed with no help: nothing fires the page's due timers first
        run.must(name + "-typed-over-the-selection", (caret() or [""])[0] == "aXef")
        run.context.clock.run_for(1)
        tab.page.keyboard.type("Y")
        run.must(name + "-typed-there-after-the-editor's-own-timer", (caret() or [""])[0] == "aXYef")

    add("hold", "Settles.")
    run.gate.release()
    kept("a-settlement")
    add("hold", "Deleted meanwhile.")
    run.gate.release(("reply", 200, json.dumps({"ok": True, "id": "fb_" + run.gate.held_cids()[0], "deleted": True})))
    kept("a-deletion")
    # signed out: the next try is 16 s away, and a later page of the tab settles the add first
    add(("reply", 401, "{}"), "Settled by a later page.")
    tab.js("""() => { for (const k of Object.keys(sessionStorage)) if (k.includes(':q:')) sessionStorage.removeItem(k);
      dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})); }""")
    kept("a-later-page's-settlement")
    add("hold", "For another hub.")
    run.gate.release(("reply", 409, json.dumps({"ok": False, "error": "this page is from a different hub"})))
    run.must("the-pause-redraws-the-editor", lambda: tab.js("() => !was.isConnected") and len(tab.stored(":pause")) == 1)
    run.must("the-pause-keeps-the-selection", caret() == ["abcdef", 1, 4, "backward"])
    tab.page.keyboard.type("X")
    run.must("the-pause-typed-over-the-selection", (caret() or [""])[0] == "aXef")
    run.must("no-script-error", not tab.errors)


# every request of the page: when it was made by the page's clock, and how many are over
RECORD = ("() => { const real = fetch; window.calls = []; window.over = 0; window.fetch = (u, o) => {"
          " calls.push([Date.now(), u.split('?')[0]]); return real(u, o).finally(() => { over++; }); }; }")


def backoff(run):
    """Offline, the hub is asked again after 1, 2, 4, 8 and 16 s, then every 16 s: /healthz first, and no add while it fails."""
    tab = run.tab
    run.online_add()
    health = run.gate_for(r"/healthz")
    run.gate.rest = "down"
    health.plan = ["down", ("reply", 503, "{}")] * 3  # no reply, or one that is not a 200
    # the page's clock stands still from here: each wait is exact, and a timer fires only when the check moves it
    run.context.clock.pause_at(tab.js("() => Date.now()") / 1000 + 1)
    tab.js(RECORD)
    tab.comment(PASSAGES[1], "Sent once, then probes.")
    run.must("banner-offline", lambda: "Offline · 1 change waiting" in tab.banner())
    tries = lambda: tab.js("() => over === calls.length && calls.filter(c => /healthz|-add$/.test(c[1]))") or []
    for n, secs in enumerate((1, 2, 4, 8, 16, 16), 1):
        run.context.clock.run_for(secs * 1000 - 1)
        run.settle(150)
        run.must("nothing-before-wait-%d-of-%ds-is-up" % (n, secs), len(tries()) == n)
        run.context.clock.run_for(1)
        run.must("probe-%d-asked" % n, lambda: len(tries()) == n + 1)
        run.must("a-failed-probe-sends-no-add", len(health.seen) == n and len(run.gate.seen) == 1)
    seen = tries()
    run.must("an-add-then-six-probes", [c[1] for c in seen] == ["/anno-feedback-add"] + ["/healthz"] * 6)
    run.must("waits-of-1-2-4-8-16-16-s", [b[0] - a[0] for a, b in zip(seen, seen[1:])] == [1000, 2000, 4000, 8000, 16000, 16000])
    run.must("still-waiting", "Offline · 1 change waiting" in tab.banner() and tab.waiting("Sent once, then probes."))
    run.gate.rest = "pass"
    run.context.clock.run_for(16000)
    run.must("sent-once-the-probe-passes", lambda: tab.saved("Sent once, then probes."))
    run.must("once", sorted(run.hub.added("alpha").values()) == [1, 1] and len(run.gate.seen) == 2 and len(health.seen) == 7)
    run.must("banner-gone", lambda: tab.banner() == "")
    run.must("no-script-error", not tab.errors)


def empty_hub(run):
    """A page with no hub id, as a hub whose id file was emptied once served: the outbox queues nothing,
    each add is sent once as on main, and another hub refuses it."""
    tab = run.tab
    run.online_add()
    first = tab.js("() => HUB")
    # the hub mends an emptied id file, so its pages carry an id
    run.hub.stop()
    with open(os.path.join(run.hub.state, "hub-id"), "w"):
        pass
    run.hub.start()
    tab.reload()
    run.must("an-emptied-id-is-made-again", re.fullmatch("[0-9a-f]{16}", tab.js("() => HUB")) and tab.js("() => HUB") != first)
    # a page that has none all the same
    run.context.route(re.compile(r"/plan/alpha$"), lambda route: (lambda reply: route.fulfill(
        response=reply, body=re.sub(r'data-hub="[^"]*"', 'data-hub=""', reply.text())))(route.fetch()))
    tab.reload()
    run.must("page-with-no-hub-id", tab.js("() => HUB") == "")
    other = run.new_hub()
    run.gate.rest = ("to", other.base)
    tab.comment(PASSAGES[1], "From a page with no id.")
    tab.cut(PASSAGES[2], "Cut from a page with no id.")
    run.must("both-refused-and-shown-as-not-saved", lambda: tab.waiting("From a page with no id.") and tab.waiting(PASSAGES[2]))
    run.must("nothing-stored-on-the-other-hub", other.records("alpha") == [] and other.records("alpha", cut=True) == [])
    run.must("nothing-queued-or-kept", not tab.stored() and tab.banner() == "")
    tab.js("() => T.wake(40)")
    run.skip(60)
    run.quiet("each-sent-once-as-on-main", lambda: len(run.gate.seen))
    run.must("two-requests", [f.get("hub") for f in run.gate.seen] == ["", ""])
    run.must("no-script-error", not tab.errors)


def other_hub(run):
    tab = run.tab
    run.online_add()
    other = run.new_hub()
    run.gate.rest = ("to", other.base)
    tab.comment(PASSAGES[1], "For the first hub.")
    run.must("banner-other-hub", lambda: "1 change not sent: this page is from a different hub. Kept in this tab" in tab.banner())
    sent = lambda: len(run.gate.seen)
    run.must("nothing-stored-there", other.records("alpha") == [])
    tab.js("() => T.wake(40)")
    run.skip(60)
    tab.js("() => T.wake(40)")
    run.quiet("one-request-only", sent)
    run.must("one-request", sent() == 1)
    run.must("pause-is-stored", len(tab.stored(":pause")) == 1)
    tab.reload()
    run.skip(60)
    tab.js("() => T.wake(40)")
    run.quiet("still-paused-after-reload", sent)
    run.must("still-one-request", sent() == 1 and "not sent: this page is from a different hub" in tab.banner())
    run.gate.rest = "pass"
    tab.page.click(".toasts button:has-text('Retry now')")
    run.must("saved-on-the-first-hub", lambda: tab.saved("For the first hub."))
    run.must("once", sorted(run.hub.added("alpha").values()) == [1, 1] and other.records("alpha") == [] and sent() == 2)
    run.must("no-script-error", not tab.errors)


def pause_backlog(run):
    """Two adds are waiting when the hub turns out to be another: one is refused, and the other is never sent."""
    tab = run.tab
    run.online_add()
    other = run.new_hub()
    run.gate.rest = "down"
    tab.comment(PASSAGES[1], "First in line.")
    tab.comment(PASSAGES[2], "Second in line.")
    run.must("two-waiting", lambda: "Offline · 2 changes waiting" in tab.banner() and len(tab.stored(":q:")) == 2)
    before = len(run.gate.seen)
    run.gate.rest = ("to", other.base)
    paused = lambda: "2 changes not sent: this page is from a different hub. Kept in this tab" in tab.banner()
    after = lambda: len(run.gate.seen) - before

    def storm(name):
        tab.js("() => T.wake(40)")
        run.skip(60)
        tab.js("() => T.wake(40)")
        run.quiet(name, after)

    run.skip(20)
    run.must("paused-with-both-kept", lambda: paused() and len(tab.stored(":q:")) == 2 and len(tab.stored(":pause")) == 1)
    storm("nothing-after-the-refusal")
    run.must("one-request-and-the-other-add-never-sent", after() == 1 and other.records("alpha") == [])
    tab.reload()
    storm("nothing-after-a-reload")
    run.must("still-one-request", after() == 1 and paused())
    run.gate.rest = "pass"
    tab.page.click(".toasts button:has-text('Retry now')")
    run.must("both-saved-on-the-first-hub", lambda: tab.saved("First in line.") and tab.saved("Second in line."))
    run.must("once-each", sorted(run.hub.added("alpha").values()) == [1, 1, 1] and other.records("alpha") == [] and after() == 3)
    run.must("no-script-error", not tab.errors)


def pause_faults(run):
    tab = run.tab
    # while the page says so, the pause cannot be written, in this page or after a reload
    tab.page.add_init_script("{ const set = Storage.prototype.setItem; Storage.prototype.setItem = function (k, v) {"
                             " if (k.endsWith(':pause') && localStorage.noPause) throw new DOMException('full'); set.call(this, k, v); }; }")
    run.online_add()
    other = run.new_hub()
    run.gate.rest = ("to", other.base)
    sent = lambda: len(run.gate.seen)
    paused = lambda: "not sent: this page is from a different hub" in tab.banner()
    retry = lambda: tab.page.click(".toasts button:has-text('Retry now')")
    memory = "Not saved on this device: keep this tab open"

    def storm(name):
        tab.js("() => T.wake(40)")
        run.skip(60)
        tab.js("() => T.wake(40)")
        run.quiet(name, sent)

    # the pause cannot be written: it holds in memory for this page, and the add stays stored
    tab.js("() => { localStorage.noPause = 1; }")
    tab.comment(PASSAGES[1], "Pause not stored.")
    run.must("paused-and-says-memory-only", lambda: paused() and memory in tab.banner())
    cid = run.gate.seen[0]["cid"]
    run.must("the-add-stays-stored", len(tab.stored(":q:")) == 1 and not tab.stored(":pause"))
    run.must("leave-asks", tab.js("() => T.leaves()"))
    storm("held-in-memory-for-this-page")
    run.must("one-request", sent() == 1)
    # a reload: one request goes out, is refused, and sets the pause again
    tab.reload()
    run.must("one-request-after-the-reload-and-paused-again", lambda: sent() == 2 and paused() and memory in tab.banner())
    run.must("the-add-is-still-stored", len(tab.stored(":q:")) == 1 and not tab.stored(":pause"))
    storm("no-second-request-without-retry-now")
    run.must("two-requests", sent() == 2)
    retry()
    run.must("retry-now-resends", lambda: sent() == 3 and paused())
    run.must("under-the-same-cid", [f["cid"] for f in run.gate.seen] == [cid] * 3)
    run.must("nothing-stored-there", other.records("alpha") == [])
    tab.js("() => { delete localStorage.noPause; }")
    run.gate.rest = "pass"
    retry()
    run.must("saved-on-the-first-hub", lambda: tab.saved("Pause not stored.") and sent() == 4)
    run.must("once", sorted(run.hub.added("alpha").values()) == [1, 1])
    # a stored pause whose key cannot be removed: Retry now says so, and sends nothing
    run.gate.rest = ("to", other.base)
    tab.comment(PASSAGES[2], "Pause unreadable.")
    run.must("paused-and-stored", lambda: paused() and len(tab.stored(":pause")) == 1 and len(tab.stored(":q:")) == 1)
    tab.js(NO_REMOVAL)
    retry()
    run.must("retry-now-says-it-is-still-paused", lambda: "Still paused: this browser could not remove it" in tab.banner())
    run.quiet("and-sends-nothing", sent)
    tab.js(REMOVAL)
    # a stored pause that cannot be read at the next load still holds the stored add
    tab.page.add_init_script("{ const get = Storage.prototype.getItem; Storage.prototype.getItem = function (k) {"
                             " if (k.endsWith(':pause')) throw new DOMException('unreadable'); return get.call(this, k); }; }")
    tab.reload()
    storm("held-while-the-pause-is-unreadable")
    run.must("still-five-requests", sent() == 5 and paused())
    run.must("nothing-stored-there", other.records("alpha") == [])
    run.must("no-script-error", not tab.errors)


OLD_ADD = json.dumps({"u": "/anno-feedback-add", "at": "/plan/alpha", "b": {
    "page": "alpha", "hub": "HUB", "cid": "aaaaaaaaaaaaaaaaaaaaaaaa", "srckey": "alpha", "text": PASSAGES[4], "comment": "From an old build."}})


def old_keys(run):
    tab = run.tab
    run.online_add()
    submits = run.gate_for(r"/submit$")
    run.gate.rest = "down"
    tab.comment(PASSAGES[3], "Queued by this build.")
    run.must("queued", lambda: tab.waiting("Queued by this build."))
    cid, hub = run.gate.seen[0]["cid"], tab.js("() => HUB")
    # an earlier build's keys: unversioned, and in localStorage
    old = {"local": {"prh:outbox": '[{"url": "/anno-feedback-add", "body": "page=alpha&comment=Old+op"}]',
                     "prh:HUB:q:000000000000002-aaaaaaaaaaaaaaaaaaaaaaaa": OLD_ADD, "prh:HUB:draft:alpha": '{"notes": "An old draft."}'},
           "session": {"prh:HUB:q:000000000000002-aaaaaaaaaaaaaaaaaaaaaaaa": OLD_ADD,
                       "prh:HUB:1:q:000000000000002-aaaaaaaaaaaaaaaaaaaaaaaa": OLD_ADD,
                       "prh:HUB:draft:alpha": '{"v": {"notes": "An old draft."}, "base": "x", "t": 1}'}}
    old = {where: {k.replace("HUB", hub): v.replace("HUB", hub) for k, v in keys.items()} for where, keys in old.items()}
    tab.js("old => { for (const k in old.local) localStorage.setItem(k, old.local[k]);"
           " for (const k in old.session) sessionStorage.setItem(k, old.session[k]); }", old)
    run.gate.rest = "pass"
    tab.reload()
    run.must("valid-add-sent", lambda: tab.saved("Queued by this build.") and run.hub.added("alpha")["fb_" + cid] == 1)
    run.skip(20)
    run.settle()
    run.must("only-the-valid-add-sent", {f["cid"] for f in run.gate.seen} == {cid} and not submits.seen
             and len(run.hub.records("alpha")) == 2)
    now = tab.js("() => T.stored()")
    run.must("session-keys-untouched", all(now.get(k) == v for k, v in old["session"].items()))
    run.must("local-keys-untouched", old["local"] == tab.js(
        "() => Object.fromEntries(Object.entries(localStorage).filter(([k]) => k.startsWith('prh:')))"))
    run.must("no-old-draft-shown", tab.field("notes") == "")
    run.must("no-script-error", not tab.errors)


def bad_entry(run):
    tab = run.tab
    run.online_add()
    submits = run.gate_for(r"/submit$")
    hub, cid = tab.js("() => HUB"), "0123456789abcdef01234567"
    body = lambda cid, **more: dict({"page": "alpha", "hub": hub, "cid": cid, "srckey": "alpha", "srclabel": "Alpha plan",
                                     "text": PASSAGES[4], "comment": "Must not be sent."}, **more)
    key = lambda n, cid: "prh:%s:2:q:%015d-%s" % (hub, n, cid)
    add = lambda cid, at="/plan/alpha", u="/anno-feedback-add", **more: json.dumps({"u": u, "b": body(cid, **more), "at": at})
    good = {key(1, cid): add(cid, comment="Seeded and valid.", text=PASSAGES[3])}
    bad = {key(2, "b" * 24): add("b" * 24, u="/submit"),              # not an add
           key(3, "c" * 24): add("d" * 24),                           # the cid is not the key's
           key(4, "e" * 24): add("e" * 24, page=""),                  # no page
           key(5, "f" * 24): add("f" * 24, hub="another"),            # another hub's
           key(6, "9" * 24): add("9" * 24, at="//elsewhere.example/"),  # a path off this origin
           key(7, "8" * 24): add("8" * 24, u="/anno-removed-add", id="r_other"),  # a cut under another id
           key(8, "7" * 24): "not json"}
    tab.js("keys => { for (const k in keys) sessionStorage.setItem(k, keys[k]); }", dict(good, **bad))
    tab.reload()
    run.must("valid-add-sent", lambda: tab.saved("Seeded and valid.") and run.hub.added("alpha")["fb_" + cid] == 1)
    run.skip(20)
    run.settle()
    run.must("only-the-valid-add-sent", [f["cid"] for f in run.gate.seen] == [cid] and not submits.seen
             and len(run.hub.records("alpha")) == 2 and not run.hub.records("alpha", cut=True))
    now = tab.js("() => T.stored()")
    run.must("bad-entries-untouched", all(now.get(k) == v for k, v in bad.items()))
    run.must("not-shown", not tab.note("Must not be sent.") and "waiting" not in tab.banner())
    run.must("no-script-error", not tab.errors)


CHECKS = [
    ("offline-two", offline_two), ("reply-shapes", reply_shapes), ("lost-reply", lost_reply),
    ("unknown-reply", unknown_reply), ("closed-after-commit", closed_after_commit), ("stale-list", stale_list),
    ("refusal", refusal), ("discard", discard), ("discard-fails", discard_fails), ("discard-unsure", discard_unsure), ("null-reply", null_reply), ("reply-fuzz", reply_fuzz),
    ("tray-reach", tray_reach), ("two-tabs", two_tabs), ("duplicate-tab", duplicate_tab),
    ("cross-page", cross_page), ("history", history), ("submit-409", submit_409), ("held-touch", held_touch), ("back-draft", back_draft), ("back-load", back_load), ("back-partial", back_partial),
    ("back-unstored", back_unstored), ("slow-load", slow_load), ("back-memory-draft", back_memory_draft),
    ("back-memory-add", back_memory_add), ("back-editor", back_editor), ("slot-cas", slot_cas), ("editor-cancel", editor_cancel),
    ("draft-revert", draft_revert), ("two-tab-drafts", two_tab_drafts),
    ("reload-keeps", reload_keeps), ("popup-reset", popup_reset), ("editor-typing", editor_typing),
    ("editor-fix", editor_fix), ("missing-target", missing_target), ("fallback-stack", fallback_stack),
    ("submit-with-unsent-text", submit_with_unsent_text), ("toast-while-typing", toast_while_typing),
    ("receipt-edit", receipt_edit), ("stash-fails", stash_fails), ("no-storage", no_storage),
    ("signed-out", signed_out), ("retry-caret", retry_caret), ("redraw-caret", redraw_caret), ("backoff", backoff), ("empty-hub", empty_hub), ("other-hub", other_hub), ("pause-backlog", pause_backlog), ("pause-faults", pause_faults), ("old-keys", old_keys), ("bad-entry", bad_entry)]
# with an empty sync.js, the one assertion of each check that must fail; hub.js's own editor fix has none,
# nor has a page with no hub id, where sync.js does nothing
STUB = {
    "offline-two": "banner-offline-1", "reply-shapes": "comment-replayed", "lost-reply": "replayed",
    "unknown-reply": "500-after-write-banner", "closed-after-commit": "replayed-with-the-cid",
    "stale-list": "not-saved-by-the-list", "refusal": "refusal-is-stored", "discard": "waiting-is-stored", "discard-fails": "waiting-is-stored",
    "two-tabs": "first-tab-20-waiting", "duplicate-tab": "queued-in-first", "cross-page": "queued-on-alpha",
    "history": "memory-only-says-so", "submit-409": "draft-stored", "held-touch": "draft-stored", "two-tab-drafts": "first-tab-draft-stored",
    "reload-keeps": "reload-form-draft", "popup-reset": "slot-written", "editor-typing": "typed-text-stored",
    "missing-target": "slots-written", "fallback-stack": "first-fallback", "receipt-edit": "receipt-goes-at-the-next-edit",
    "submit-with-unsent-text": "unsent-text-visible", "toast-while-typing": "unsent-text-visible",
    "stash-fails": "says-so-at-once", "no-storage": "runs-from-memory", "signed-out": "banner-signed-out",
    "retry-caret": "banner-signed-out", "redraw-caret": "add-waiting", "backoff": "banner-offline",
    "other-hub": "banner-other-hub", "pause-backlog": "two-waiting", "discard-unsure": "says-not-saved-on-this-device", "null-reply": "banner-could-not-save", "reply-fuzz": "banner-could-not-save",
    "pause-faults": "paused-and-says-memory-only", "tray-reach": "banner-with-the-storage-warning", "back-draft": "older-draft-stored", "back-load": "older-draft-stored", "back-partial": "newer-draft-stored",
    "back-unstored": "older-draft-stored", "slow-load": "older-draft-stored", "back-memory-draft": "older-draft-in-memory-only",
    "back-memory-add": "add-in-memory-only", "back-editor": "queued-and-stored", "slot-cas": "add-in-memory-only",
    "editor-cancel": "both-editors-stored", "draft-revert": "draft-stored", "old-keys": "valid-add-sent", "bad-entry": "valid-add-sent"}
# (the rule broken, the text of sync.js it replaces, with what, and the check that must fail)
MUTATIONS = [
    ("a new cid for each attempt after the first", "await post(e.u, e.b)",
     "await post(e.u, e.tried ? {...e.b, cid: newId()} : (e.tried = 1, e.b))", "lost-reply"),
    ("deleted read after success", "if (r.deleted === true) still(forget0, e.id);", "if (0) forget0(e.id);", "reply-shapes"),
    ("a list may settle an add", "skip = x => done.has(x.id) || es().some(e => e.id === x.id);",
     "skip = x => done.has(x.id);", "stale-list"),
    ("the Reload read-back skipped", "for (const [k, v] of kept) ok &&= raw(K + k) === v;", "", "stash-fails"),
    ("a cached sender woken before it rereads storage", "sync(); clearTimeout(timer);",
     "epoch || sync(); clearTimeout(timer);", "history"),
    ("2: dropped from the prefix", "HUB + ':2:'", "HUB + ':'", "old-keys"),
    ("the entry check removed", re.compile(r"if \(/\^q:.*?\) return \{k,", re.S), "return {k,", "bad-entry"),
    ("the wrong-hub pause held in memory only", "put('pause', '1')",
     "(kept.set('pause', '1'), mem.set('pause', 0))", "other-hub"),
    ("the adds behind a wrong-hub refusal still sent", "return put('pause', '1'), rest('');", "put('pause', '1');", "pause-backlog"),
    ("a refused add sent again by itself", "put('e:' + e.cid, r.error);", "bad = SAVE;", "refusal"),
    ("a Retry that cannot clear the refusal says nothing", "e.why = del('e:' + cid) ? 0 : 'Not retried: ' + CANT;",
     "e.why = (del('e:' + cid), 0);", "refusal"),
    ("a discard taken as done when storage cannot say", "got === undefined && mem.get(k) === 0", "mem.has(k)", "discard-unsure"),
    ("a pause that cannot be read ignored", "(raw(key) ?? k === 'pause')", "raw(key)", "pause-faults"),
    ("a pause held in memory dropped when storage is reread", "if (!mem.has(k) && !at.has(k) && !keys.includes(K + k))",
     "if (!at.has(k) && !keys.includes(K + k))", "pause-faults"),
    ("a draft slot written without comparing it", "const cur = at.has(k) ? raw(K + k) : at;", "const cur = at;", "slot-cas"),
    ("a redrawn editor not given its caret back", "if (t) t.focus(), ", "if (0) t.focus(), ", "retry-caret"),
    ("a settled add's redraw moves the caret", "drawn = s, still(render);", "drawn = s, render();", "redraw-caret"),
    ("a deleted add's redraw moves the caret", "if (r.deleted === true) still(forget0, e.id);",
     "if (r.deleted === true) forget0(e.id);", "redraw-caret"),
    ("a later page's settlement moves the caret", "done.add(e.id), still(forget0, e.id);", "done.add(e.id), forget0(e.id);", "redraw-caret"),
    ("a retry with no health probe first", "state && state !== AUTH && !await timed(", "0 && !await timed(", "backoff"),
    ("a retry every second", "wait * 2 || 1", "1", "backoff"),
    ("a page with no hub id queues", "if (/^[0-9a-f]{16}$/.test(HUB)) {", "{", "empty-hub"),
    ("an add that throws ends the pass", "      e.on = 0; bad = SAVE;", "      throw 0;", "reply-fuzz"),
    ("the form a page tracks not moved on by its edits", "    mine = shot();\n    if (form.notes.disabled) return;",
     "    if (form.notes.disabled) return;", "slow-load"),
    # Chromium's alone: WebKit puts the form back before the scripts run (a fifth item names the browsers)
    ("a form put back over the draft not noticed at pageshow", "addEventListener('pageshow', () => { check(); early = 0; });",
     "addEventListener('pageshow', () => { early = 0; });", "back-load", ["chromium"]),
    ("a key after the form was put back not checked first", "for (const t of ['keydown', 'pointerdown', 'beforeinput'])",
     "for (const t of [])", "slow-load", ["chromium"]),
    ("the saved review's choices put back offered as a choice", "if (now.every((x, i) => x === mine[i] || x === first[i])) return fill(dd.v);",
     "", "back-partial", ["chromium"]),
    ("the copy not chosen dropped", "put('lost:' + stamp(), other); ", "", "back-load", ["chromium"])]


def fail_line(browser, width, check, assertion):
    return "OUTBOX-FAIL %s %s %s %s" % (browser, width, check, assertion)


def expected_from_stub(checks=CHECKS):
    return [fail_line(b, w, check, STUB[check]) for b in BROWSERS for w in WIDTHS for check, _ in checks if check in STUB]


def passes_from_stub(checks=CHECKS):
    return ["ok %s %s %s" % (b, w, check) for b in BROWSERS for w in WIDTHS for check, _ in checks if check not in STUB]


def done_line(browser, width):
    return "OUTBOX-DONE %s %s" % (browser, width)


def check_output(output, expected, passes):
    """What is wrong with a control run's output: each expected OUTBOX-FAIL line and each expected
    pass once, no other of either, no browser error or traceback, and the record that each browser
    ran to the end at each width."""
    lines = output.splitlines()
    got = collections.Counter(line for line in lines if line.startswith(("OUTBOX-FAIL ", "ok ", "OUTBOX-DONE ")))
    want = collections.Counter(expected + passes + [done_line(b, w) for b in BROWSERS for w in WIDTHS])
    return (["missing: " + line for line in (want - got).elements()]
            + ["not expected: " + line for line in (got - want).elements()]
            + ["browser error: " + line for line in lines if line.startswith(("ERROR ", "Traceback "))])


TIMES = collections.Counter()  # seconds in each check, over a run


def option(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def launch(kind):
    # "history" wants a real back-forward cache. Playwright turns Chromium's off, and its headless
    # shell has none: so the full Chromium, in the new headless mode, with that flag left out.
    # Playwright's WebKit build does not restore pages from its cache; "history" says what it saw.
    if kind.name == "chromium":
        return kind.launch(channel="chromium", ignore_default_args=["--disable-back-forward-cache"])
    return kind.launch()


def run_checks(browser, mode, work, checks, widths, patch=None):
    """Runs them; (the OUTBOX-FAIL lines, what else went wrong)."""
    from playwright.sync_api import Error
    lines, problems = [], []
    engine = browser.browser_type.name
    for width in widths:
        for name, fn in checks:
            run, began = Run(browser, width, work, mode, patch), time.time()
            run.name = name
            try:
                fn(run)
                print("ok", engine, width, name, flush=True)
            except Failed as failed:
                lines.append(fail_line(engine, width, name, failed))
                print(lines[-1], flush=True)
                run.tab.errors and run.note("%s script errors: %s" % (name, run.tab.errors))
            except Error as exc:
                problems.append("%s %s %s: %s" % (engine, width, name, str(exc).splitlines()[0]))
                print("ERROR", problems[-1], flush=True)
                if option("--shots"):
                    run.tab.page.screenshot(path=os.path.join(option("--shots"), "%s-%s-%s.png" % (engine, width, name)))
            finally:
                run.close()
                TIMES[name] += time.time() - began
    return lines, problems


def mutated(source, old, new):
    """sync.js with one rule broken; the text to replace must be there exactly once."""
    found = old.findall(source) if hasattr(old, "findall") else [old] * source.count(old)
    if len(found) != 1:
        sys.exit("a mutation's text is in sync.js %d times: %r" % (len(found), old))
    return source.replace(found[0], new)


def main():
    checks = CHECKS
    shard = option("--shard")
    if shard:
        if shard not in ("0/2", "1/2") or not {"--stub", "--check-stub"}.intersection(sys.argv):
            sys.exit("--shard 0/2 or 1/2 requires --stub or --check-stub")
        checks = CHECKS[int(shard[0])::2]
    if sys.argv[1:2] == ["--check-stub"]:
        expected, passes = expected_from_stub(checks), passes_from_stub(checks)
        with open(sys.argv[2], encoding="utf-8") as f:
            wrong = check_output(f.read(), expected, passes)
        print("\n".join(wrong) or "the control holds with an empty sync.js: %d expected failures and %d passes"
              % (len(expected), len(passes)))
        return 1 if wrong else 0
    engine = option("--browser")
    if not engine:  # one process for each browser, side by side
        # A --stub run mostly waits, so there each width has its own as well. The others work the
        # CPU: four at once on CI's four cores ran late, and failed checks that count seconds.
        apart = [["--width", str(w)] for w in WIDTHS] if "--stub" in sys.argv and not option("--width") else [[]]
        runs = [subprocess.Popen([sys.executable, os.path.abspath(__file__), *sys.argv[1:], "--browser", name, *width],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for name in BROWSERS for width in apart]
        for run in runs:
            print(run.communicate()[0], end="", flush=True)
        return 1 if any(run.returncode for run in runs) else 0  # a killed process has a negative one
    from playwright.sync_api import sync_playwright
    only = option("--only")
    if only:
        checks = [c for c in checks if c[0] in only.split(",")]
    widths = [int(option("--width"))] if option("--width") else WIDTHS[-1:] if "--mutations" in sys.argv else WIDTHS
    work = tempfile.mkdtemp(prefix="prh-outbox-")
    with sync_playwright() as p, launch(getattr(p, engine)) as browser:
        if "--mutations" in sys.argv:
            with open(os.path.join(SKILL, "assets", "sync.js"), encoding="utf-8") as f:
                source = f.read()
            missed = []
            for rule, old, new, check, *names in MUTATIONS:
                if only and check not in only.split(",") or names and engine not in names[0]:
                    continue
                lines, problems = run_checks(browser, "real", work, [c for c in CHECKS if c[0] == check], widths[-1:],
                                             mutated(source, old, new))
                caught = len(lines) == 1 and not problems
                print("%s: %s, by %s" % ("MUTATION-CAUGHT" if caught else "MUTATION-MISSED", rule, check), flush=True)
                missed += [] if caught else [rule]
            print("every mutation was caught by its check" if not missed else "%d mutations missed" % len(missed))
            lines, problems = missed, []
        else:
            lines, problems = run_checks(browser, "stub" if "--stub" in sys.argv else "real", work, checks, widths)
            print("slowest: " + ", ".join("%s %.0fs" % t for t in TIMES.most_common(6)))
            print("\n".join(problems) or ("%d assertions failed" % len(lines) if lines else "every outbox check passed"))
    # only here has Playwright shut down: an error in a check, or in the shutdown, never reaches this line
    print("\n".join(done_line(engine, width) for width in widths), flush=True)
    return 1 if lines or problems else 0


if __name__ == "__main__":
    sys.exit(main())
