"""Builder testing, not a CI step: one fault at a time, at every storage call sync.js makes
and in every field of a hub's reply, in each of the outbox's main flows. The fault is on for
the step the flow is named after, then over; the hub answers again, the reviewer presses
Retry now where it is offered, and the page is loaded again. Each time, all of this must hold:

  no-new-cid    nothing is sent under a second client id, and the hub stores no add twice
  add-kept      no add is lost without a note or a card that shows it
  newer-kept    no draft slot a later page wrote is written over
  removal-true  a discard, a clear or a cancel the page showed as done is gone from storage
  caret-kept    a redraw the outbox makes by itself leaves an editor's selection where it is
  queue-drains  once the fault is over, every add that can be sent is sent
  retry-says-why  a refused note's Retry that could not take says so on the note
  text-kept     typed text that was stored is shown again after a reload
  script-error  and no error escapes the page's script

Storage faults, by call and by the kind of key (q, e, pause, draft, pop, ed, lost):
  get     throws; a number
  set     throws; does nothing
  remove  throws; does nothing
  keys    throws; null; numbers
Reply faults: each of id, ok, deleted and error, set to a value of every other type or left out.

--lies runs three more kinds instead, which are neither a failure nor a wrong type: get answers
null for a key that is there, or a string that is not the one stored, and keys lists none
while some are. The page cannot tell these from a later page of the tab having removed or
rewritten the key, so those cases show what such a storage does; they are not expected to hold.

Prints "SWEEP-FAIL <browser> <flow> <fault> <what>" for each case that fails, then the size
of the matrix. --browser, --only flow,flow, --faults storage|reply, --shard I/N and --limit N
narrow a run.
Needs Playwright for Python, as outbox_smoke.py does."""
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import outbox_smoke as smoke  # noqa: E402
from outbox_smoke import Failed, PASSAGES  # noqa: E402

OTHER_HUB = "this page is from a different hub"
OTHER = json.dumps({"ok": False, "error": OTHER_HUB})
CLASSES = ("q", "e", "pause", "draft", "pop", "ed", "lost")
STORAGE = ([("get", kind, c) for kind in ("throw", "number") for c in CLASSES]
           + [(call, kind, c) for call in ("set", "remove") for kind in ("throw", "silent") for c in CLASSES]
           + [("keys", kind, "") for kind in ("throw", "null", "numbers")])
LIES = [("get", kind, c) for kind in ("null", "garbage") for c in CLASSES] + [("keys", "empty", "")]
MISSING = "<left out>"
WRONG = [None, 0, 1, "", "x", [], {}, True, False, {"toString": None}, MISSING]
ID = "fb_<cid>"  # the gate fills in the request's client id
SAVED = (200, {"ok": True, "id": ID})
BASES = {"add": ("after", SAVED), "refusal": ("reply", (400, {"ok": False, "error": "no such passage"})),
         "retry": ("after", SAVED), "settle": ("after", SAVED),
         "delete": ("after", (200, {"ok": True, "id": ID, "deleted": True})),
         "pause": ("reply", (409, {"ok": False, "error": OTHER_HUB})), "retry-now": ("after", SAVED)}

# in the page, before its scripts: the fault that is on, kept in localStorage so that it holds through a reload
INJECT = """(() => {
  const P = Storage.prototype, get = P.getItem, set = P.setItem, remove = P.removeItem, keys = Object.keys;
  const cls = k => (/^prh:[0-9a-f]{16}:2:(q|e|pause|draft|pop|ed|lost)(:|$)/.exec(k) || [])[1];
  const fault = (call, k) => {
    let f; try { f = JSON.parse(get.call(localStorage, 'sweep')); } catch {}
    if (!f || f.call !== call || call !== 'keys' && cls(k) !== f.cls) return;
    set.call(localStorage, 'sweepHits', +(get.call(localStorage, 'sweepHits') || 0) + 1);
    return f.kind;
  };
  P.getItem = function (k) {
    const kind = this === sessionStorage && fault('get', k);
    if (kind === 'throw') throw new DOMException('unreadable');
    return kind === 'number' ? 7 : kind === 'garbage' ? '{"u":' : kind === 'null' ? null : get.call(this, k);
  };
  P.setItem = function (k, v) {
    const kind = this === sessionStorage && fault('set', k);
    if (kind === 'throw') throw new DOMException('full');
    if (!kind) set.call(this, k, v);
  };
  P.removeItem = function (k) {
    const kind = this === sessionStorage && fault('remove', k);
    if (kind === 'throw') throw new DOMException('blocked');
    if (!kind) remove.call(this, k);
  };
  Object.keys = o => {
    const kind = o === sessionStorage && fault('keys');
    if (kind === 'throw') throw new DOMException('unlistable');
    return kind === 'null' ? null : kind === 'numbers' ? [7] : kind === 'empty' ? [] : keys(o);
  };
})();"""
CARET = ("() => { const a = document.activeElement;"
         " return a.matches('.fb-list .anno-edit') && [a.value, a.selectionStart, a.selectionEnd, a.selectionDirection]; }")
SHOWN = "() => typeof T !== 'undefined' && document.readyState === 'complete' && typeof loaded !== 'undefined'"

gate_act = smoke.Gate.act


def act(self, route, action, reply=None):
    """A reply made here names the add it answers."""
    if isinstance(action, tuple) and action[0] in ("reply", "after"):
        cid = dict(urllib.parse.parse_qsl(route.request.post_data or "")).get("cid", "")
        action = (action[0], action[1], action[2].replace("<cid>", cid))
    gate_act(self, route, action, reply)


smoke.Gate.act = act


def means(status, body):
    """What a page may take a reply to mean; anything else is unknown, and the add is sent again."""
    ok, rid, deleted, error = (body.get(k, MISSING) for k in ("ok", "id", "deleted", "error"))
    if status == 200 and rid == ID and deleted is True:
        return "deleted"
    if status == 200 and rid == ID and ok is True:
        return "saved"
    if status == 409 and error == OTHER_HUB:
        return "paused"
    if isinstance(error, str) and error and (status in (400, 404) or status == 200 and ok is False):
        return "refused"
    return "unknown"


class Case:
    """One flow with one fault."""

    def __init__(self, run, fault, bad, meaning):
        self.run, self.tab, self.fault, self.bad, self.means = run, run.tab, fault, bad, meaning
        self.adds, self.gone, self.removed = [], set(), set()
        self.hits, self.discarded, self.newer, self.texts = 0, None, False, None

    def on(self):
        if self.fault:
            self.tab.js("f => { localStorage.setItem('sweep', JSON.stringify(f)); localStorage.removeItem('sweepHits'); }",
                        dict(zip(("call", "kind", "cls"), self.fault)))

    def off(self):
        if self.fault:
            self.hits += self.tab.js("() => { const n = +localStorage.getItem('sweepHits');"
                                     " localStorage.removeItem('sweep'); localStorage.removeItem('sweepHits'); return n; }")

    def add(self, text):
        self.tab.comment(PASSAGES[1], text)
        self.adds.append(text)
        self.run.must("add-shown", lambda: self.tab.note(text))

    def select(self):
        """The first note's editor, with offsets 1 to 4 selected backward by the keyboard."""
        tab = self.tab
        tab.js("() => sheet('cut-tray')")
        if not tab.editors():
            tab.page.click(".fb-item:has-text('Online first.') .fi-edit")
        tab.fill(".fb-list .anno-edit", "abcdef")
        for key, times in (("ArrowLeft", 2), ("Shift+ArrowLeft", 3)):
            for _ in range(times):
                tab.page.keyboard.press(key)
        self.run.must("selected", tab.js(CARET) == ["abcdef", 1, 4, "backward"])

    def still(self):
        self.run.must("caret-kept", self.tab.js(CARET) == ["abcdef", 1, 4, "backward"])
        self.tab.page.keyboard.type("X")
        self.run.must("caret-kept", (self.tab.js(CARET) or [""])[0] == "aXef")

    def state(self, text):
        n = self.tab.note(text)
        if n and not n["sync"] and not n["why"]:
            return "saved"
        if n and n["why"].startswith(("Not saved: ", "Not retried: ")) and "waiting for the hub" not in n["why"]:
            return "refused"
        return "waiting" if n else "card" if text in self.tab.banner() else "absent"

    def stored_by_the_hub(self, text):
        return sum(text in json.dumps(r) for r in self.run.hub.records("alpha") if r.get("op", "add") == "add")

    def settled(self, text):
        state = self.state(text)
        # a note the hub deleted shows as saved until the next load, if the reply did not say so
        return (state == "saved" and (self.stored_by_the_hub(text) == 1 or text in self.gone)
                or state == "refused" and self.means == "refused"
                or state == "absent" and (text in self.gone or self.means == "deleted"))

    def settles(self, ms=1500):
        """Whether every add settles within a moment."""
        for _ in range(ms // 100):
            if all(self.settled(t) for t in self.adds):
                return True
            self.run.settle(100)
        return False

    def check(self, reloaded=False):
        run, tab = self.run, self.tab
        states = [self.state(t) for t in self.adds]
        if "waiting" in states:
            raise Failed("queue-drains")
        run.must("add-kept", all(self.settled(t) for t in self.adds))
        run.must("no-new-cid", len({f["cid"] for f in run.gate.seen}) <= len(self.adds)
                 and all(n == 1 for n in run.hub.added("alpha").values())
                 and all(self.stored_by_the_hub(t) <= 1 for t in self.adds))
        if self.newer:
            run.must("newer-kept", newer_kept(tab))
        if reloaded:
            shown = tab.editors() + [tab.popup() or "", tab.field("notes"), tab.banner()]
            run.must("removal-true", not any(text in part for text in self.removed for part in shown))
            if self.discarded and self.state(self.adds[0]) == "absent":
                cid, tries = self.discarded
                run.must("removal-true", len(run.gate.sent(cid)) == tries and not self.stored_by_the_hub(self.adds[0]))
            if self.texts:
                run.must("text-kept", [tab.field("notes"), tab.editors(), tab.popup()] == self.texts)
        run.must("script-error", not tab.errors)


def newer_kept(tab):
    slots = [v for k, v in tab.stored().items() if re.search(":(draft|ed):", k)]
    return len(slots) == 2 and all("A newer" in v and "An older" not in v for v in slots)


def finish(c):
    run, tab = c.run, c.tab
    c.off()
    # storage answers again, and the page hears of it as it would at its next wake-up
    tab.js("() => { dispatchEvent(new Event('online')); }")
    run.settle(150)
    run.must("add-kept", all(c.state(t) != "absent" or t in c.gone or c.means == "deleted" for t in c.adds))
    for reloaded in (False, True):
        # the fault is over and the hub answers; the reviewer presses Retry now where it is offered
        run.gate.plan, run.gate.rest = [], "pass"
        while run.gate.held:
            run.gate.release()
        if reloaded:
            tab.reload()
        for _ in range(4):
            if c.settles():
                break
            if "Retry now" in tab.banner():
                tab.page.click(".toasts button:has-text('Retry now')")
            for text in c.adds:  # and a refused note's Retry, where the fault kept an earlier press from taking
                if c.state(text) == "refused" and c.means != "refused":
                    tab.js("() => sheet('cut-tray')")
                    tab.page.click(".fb-item:has-text('%s') button:has-text('Retry')" % text)
            if c.settles(600):  # a request in flight ends before the clock moves: WebKit's own timeout follows it
                break
            run.skip(20)
            tab.js("() => T.wake(1)")
        c.check(reloaded)


def add(c):
    c.run.gate.plan = [c.bad] if c.bad else []
    c.on()
    c.add("Sweep add.")
    c.run.settle(250)
    c.off()


def refusal(c):
    """The hub refuses an add; the reviewer presses the note's Retry, and it is taken."""
    run, tab, text = c.run, c.tab, "Sweep refused."
    run.gate.plan = [c.bad or ("reply", 400, json.dumps({"ok": False, "error": "no such passage"}))]
    c.on()
    c.add(text)
    run.settle(250)
    # with the keys unlistable a stored add waits, so no refusal has come yet
    if not c.bad and c.state(text) == "refused":
        tab.page.click(".fb-item:has-text('%s') button:has-text('Retry')" % text)
        run.settle(250)
        run.must("retry-says-why", c.state(text) != "refused" or "Not retried: " in tab.note(text)["why"])
    c.off()


def retry(c):
    run = c.run
    run.gate.plan = ["down"] + ([c.bad] if c.bad else [])
    c.add("Sweep retry.")
    run.must("offline", lambda: "Offline · 1 change waiting" in c.tab.banner())
    c.select()
    c.on()
    run.skip(1.2)
    run.settle(250)
    c.off()
    c.still()


def settle(c):
    run = c.run
    run.gate.plan = ["stored"]
    c.add("Sweep settle.")
    run.must("held", lambda: run.gate.held)
    c.select()
    c.on()
    run.gate.release(("reply",) + c.bad[1:] if c.bad else "pass")
    run.settle(250)
    c.off()
    c.still()


def delete(c):
    """The hub stored the add and its reply was lost; the note is deleted elsewhere; the next try hears so."""
    run, tab, text = c.run, c.tab, "Sweep deleted."
    run.gate.plan = ["lost"] + ([c.bad] if c.bad else [])
    c.add(text)
    run.must("stored-by-the-hub", lambda: len(run.hub.records("alpha")) == 2)
    removed = run.hub.post("/anno-feedback-remove", dict(run.hub_fields(), id="fb_" + run.gate.seen[0]["cid"]))
    run.must("deleted-elsewhere", removed[0] == 200)
    run.must("offline", lambda: "Offline · 1 change waiting" in tab.banner())
    c.gone.add(text)
    c.select()
    c.on()
    run.skip(1.2)
    run.settle(250)
    c.off()
    c.still()


def discard(c):
    run, tab, text = c.run, c.tab, "Sweep discarded."
    run.gate.rest = "down"
    c.add(text)
    run.must("waiting", lambda: tab.waiting(text))
    cid = run.gate.seen[0]["cid"]
    run.context.clock.run_for(600)  # the page's clock is paused here, and the button must have shown for a while
    c.on()
    tab.drop(".fb-item:has-text('%s') button:has-text('Discard')" % text)
    run.settle(200)
    c.off()
    c.gone.add(text)  # the reviewer asked for it to go: it may, but then it is never sent
    c.discarded = (cid, len(run.gate.sent(cid)))
    if not tab.note(text):  # the page shows it as discarded
        c.removed.add(text)


def pause(c):
    run, tab = c.run, c.tab
    run.gate.plan = ["hold"]
    c.add("Sweep paused.")
    run.must("held", lambda: run.gate.held)
    c.select()
    run.gate.rest = ("reply", 409, OTHER)  # another hub, until the reviewer's Retry now
    c.on()
    run.gate.release(c.bad or ("reply", 409, OTHER))
    run.settle(250)
    sent = len(run.gate.seen)
    if c.means in (None, "paused"):
        # no pageshow: a page that comes back to a changed slot loads again, which is the back flow's
        tab.js("() => { for (let i = 0; i < 5; i++) dispatchEvent(new Event('online')), document.dispatchEvent(new Event('visibilitychange')); }")
        run.skip(60)
        run.settle(200)
    c.off()
    c.still()
    if c.means in (None, "paused"):
        run.must("pause-holds", "not sent: this page is from a different hub" in tab.banner() and len(run.gate.seen) == sent)


def retry_now(c):
    run, tab = c.run, c.tab
    run.gate.plan = [("reply", 409, OTHER)]
    c.add("Sweep retried now.")
    run.must("paused", lambda: "not sent: this page is from a different hub" in tab.banner())
    run.gate.plan = [c.bad] if c.bad else []
    c.on()
    tab.page.click(".toasts button:has-text('Retry now')")
    run.settle(300)
    c.off()


def draft_write(c):
    tab = c.tab
    c.on()
    tab.review("Sweep draft.")
    c.run.settle(150)
    c.off()
    c.run.must("text-kept", tab.field("notes") == "Sweep draft.")


def draft_clear(c):
    run, tab, text = c.run, c.tab, "Sweep cleared draft."
    tab.review(text)
    run.must("draft-stored", lambda: len(tab.stored(":draft:")) == 1)
    tab.reload()
    tab.review()
    run.must("draft-restored", "restored" in tab.receipt())
    run.context.clock.run_for(600)  # the page's clock is paused here, and the button must have shown for a while
    c.on()
    tab.drop("#receipt button:has-text('Discard draft')")
    run.settle(150)
    c.off()
    if "Not discarded" not in tab.receipt() and tab.field("notes") == "":
        c.removed.add(text)


def editor_cancel(c):
    run, tab, text = c.run, c.tab, "Sweep cancelled edit."
    tab.edit("Online first.", text)
    run.must("slot-stored", lambda: len(tab.stored(":ed:")) == 1)
    c.on()
    tab.page.press(".fb-list .anno-edit", "Escape")
    run.settle(150)
    c.off()
    if not tab.editors() and text not in tab.banner():
        c.removed.add(text)


def popup_cancel(c):
    run, tab, text = c.run, c.tab, "Sweep cancelled comment."
    tab.select(PASSAGES[3])
    tab.fill(".kp-comment", text)
    run.must("slot-stored", lambda: len(tab.stored(":pop:")) == 1)
    c.on()
    tab.page.keyboard.press("Escape")
    run.settle(150)
    c.off()
    if tab.popup() is None and text not in tab.banner():
        c.removed.add(text)


def back(c):
    """The page comes back from the history cache (the events, in both engines) after a later page of the tab
    sent its queued add and wrote newer text in its draft and its editor."""
    run, tab, text = c.run, c.tab, "Sweep queued."
    run.gate.rest = "down"
    c.add(text)
    run.must("waiting", lambda: tab.waiting(text))
    tab.review("An older draft.")
    tab.edit("Online first.", "An older edit.")
    run.must("stored", lambda: len(tab.stored(":draft:")) + len(tab.stored(":ed:")) + len(tab.stored(":q:")) == 3)
    tab.js("() => { dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true})); }")
    sent = run.hub.post("/anno-feedback-add", json.loads(list(tab.stored(":q:").values())[0])["b"])
    run.must("sent-by-the-later-page", sent[0] == 200)
    tab.js("""() => { for (const k of Object.keys(sessionStorage)) {
      if (/:2:q:/.test(k)) sessionStorage.removeItem(k);
      if (/:2:(draft|ed):/.test(k)) sessionStorage.setItem(k, sessionStorage.getItem(k).replace('An older', 'A newer'));
    } }""")
    c.gone.add(text)  # until the page is loaded again
    c.newer = True
    c.on()
    tab.js("() => { dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})); }")
    for _ in range(2):  # the page may load itself again; then a reviewer types in both
        run.settle(300)
        tab.page.wait_for_function(SHOWN)
        tab.js("() => loaded")
        smoke.type_in_notes(tab, " More.")
        if tab.js("() => { sheet('cut-tray'); const t = document.querySelector('.fb-list .anno-edit'); t?.focus(); return !!t; }"):
            tab.page.keyboard.type(" More.")
    c.off()
    smoke.type_in_notes(tab, " Again.")
    run.settle(200)
    run.must("newer-kept", newer_kept(tab))


def reload(c):
    run, tab = c.run, c.tab
    run.gate.rest = "down"
    c.add("Sweep queued.")
    run.must("waiting", lambda: tab.waiting("Sweep queued."))
    tab.review("A stored draft.")
    tab.edit("Online first.", "A stored edit.")
    tab.select(PASSAGES[3])
    tab.fill(".kp-comment", "A stored comment.")
    run.must("stored", lambda: len(tab.stored()) == 4)
    c.texts = ["A stored draft.", ["A stored edit."], "A stored comment."]
    c.on()
    tab.reload()
    run.settle(300)
    c.off()


FLOWS = [("add", add), ("refusal", refusal), ("retry", retry), ("settle", settle), ("delete", delete), ("discard", discard),
         ("pause", pause), ("retry-now", retry_now), ("draft-write", draft_write), ("draft-clear", draft_clear),
         ("editor-cancel", editor_cancel), ("popup-cancel", popup_cancel), ("back", back), ("reload", reload)]


def cases(only, faults):
    """(flow's name, flow, the fault's name, storage fault, the gate's action, what that reply means)"""
    for name, flow in FLOWS:
        if only and name not in only.split(","):
            continue
        if faults != "reply":
            for fault in LIES if "--lies" in sys.argv else STORAGE:
                yield name, flow, "-".join(fault).rstrip("-"), fault, None, None
        if faults != "storage" and name in BASES and "--lies" not in sys.argv:
            how, (status, base) = BASES[name]
            for field in ("id", "ok", "deleted", "error"):
                for value in WRONG:
                    was = base.get(field, MISSING)
                    if was == value and type(was) is type(value):
                        continue
                    body = {k: v for k, v in dict(base, **{field: value}).items() if v is not MISSING}
                    label = "reply-%s-%s" % (field, "left-out" if value is MISSING else json.dumps(value).replace(" ", ""))
                    yield name, flow, label, None, (how, status, json.dumps(body)), means(status, body)


def main():
    option = smoke.option
    if not option("--browser"):  # one process for each browser, side by side
        runs = [subprocess.Popen([sys.executable, os.path.abspath(__file__), *sys.argv[1:], "--browser", name],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for name in smoke.BROWSERS]
        for run in runs:
            print(run.communicate()[0], end="", flush=True)
        return max(run.returncode for run in runs)
    from playwright.sync_api import Error, sync_playwright
    shard, of = map(int, option("--shard", "0/1").split("/"))
    todo = list(cases(option("--only"), option("--faults")))[shard::of][:int(option("--limit", 0)) or None]
    work, name = tempfile.mkdtemp(prefix="prh-sweep-"), option("--browser")
    failed, reached, kinds = [], 0, {"storage": 0, "reply": 0}
    with sync_playwright() as p:
        browser = smoke.launch(getattr(p, name))
        for flow_name, flow, label, fault, bad, meaning in todo:
            run = smoke.Run(browser, int(option("--width", 1280)), work, "real", None)
            run.context.add_init_script(INJECT)
            c = Case(run, fault, bad, meaning)
            try:
                run.online_add()
                # the page's clock stands still: a timer fires only when the flow moves it
                run.context.clock.pause_at(run.tab.js("() => Date.now()") / 1000 + 1)
                flow(c)
                finish(c)
            except (Failed, Error) as exc:
                what = exc if isinstance(exc, Failed) else "ERROR " + str(exc).splitlines()[0]
                failed.append("SWEEP-FAIL %s %s %s %s" % (name, flow_name, label, what))
                print(failed[-1], flush=True)
            finally:
                run.close()
            kinds["storage" if fault else "reply"] += 1
            reached += bool(c.hits)
        browser.close()
    print("%s: %d cases (%d flows; %d with a storage fault, reached by the page in %d; %d with a reply fault), %d failed"
          % (name, len(todo), len({t[0] for t in todo}), kinds["storage"], reached, kinds["reply"], len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
