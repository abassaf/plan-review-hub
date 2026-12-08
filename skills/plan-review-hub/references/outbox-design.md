# The outbox and drafts (plan 05b): design

Status: revision 3, approved with the changes of Sol's second design check, which are
applied here, and brought in line with the build, including the fixes of the first code
review (findings 14 to 24). Everything is per tab: there is no state
shared between tabs. Targets are WebKit 26 and current Chromium on a plain-HTTP LAN origin,
so no secure-context API is used.

## Shape

`assets/sync.js` loads with `defer` after `hub.js`, only on pages that save: plan, audit and
research pages. It is asserted at 15,000 B and measures 14,833 B: the first cap of 8,000 B
was set before the design checks added the checked removals, the stored pause, the choice
between a draft and a newer review, and the fallback card, and the conductor raised it to
13,000 B rather than drop those, then to 15,000 B for the fixes of the first code review
only. The index, style guide and 404 get
no tag and no new markup, so they neither send the queue nor add a leave prompt.

1. **Only adds are queued:** a comment or a cut (and a citation once #35 lands). Edits,
   removals, undo and the review are sent once and show only when the hub has them, as on
   main. No queued add depends on another.
2. **A tab queues, sends and settles only its own adds.** There is no lease, no `storage`
   event and no shared record. Another tab sees a note once the hub has it, at its next load.
3. **A queued add is written once.** Every retry sends the stored endpoint, page, body and
   client id (`cid`), made once with main's 96-bit `newId`.
4. **Unsent text is removed only when the hub settles it or the reviewer discards it.**

## Storage

Everything is in **sessionStorage**, under `prh:<hub>:2:`, where `<hub>` is the page's
`data-hub`. It survives a reload of the same tab. The tab also holds each value in memory.

| Key (after the prefix) | Value | Removed |
|---|---|---|
| `q:<time, 15 digits>-<cid>` | `{"u": add endpoint, "b": form fields, "at": page path}` | When it settles, or on Discard |
| `e:<cid>` | Why the hub refused that add | On Retry, or with its add |
| `pause` | Set when the hub answered "this page is from a different hub" | On Retry now |
| `draft:<plan>` | `{"v": form values, "base": rev, "t": time}` | On a saved submit, when the form equals the saved review, or on Discard |
| `pop:<page>` | The popup's passage (source, offsets and quote) and text | When its note is queued, on Escape, or when the text is emptied |
| `ed:<page>` | Open editors' text, by note id | When each editor closes |
| `lost:<time and a count>` | Text whose popup or editor is gone, in the order it was lost | On Dismiss |

- **Every access is guarded**, reads and removals as well as writes, and each is read back.
  A write that is not there stays in memory only: the banner says so at once, and leaving
  and the toast's Reload warn first.
- **A removal counts only when it is confirmed:** storage then reads back as empty, or
  storage cannot be read and is known never to have taken the key. "Cannot say" is not
  "gone": the note, card or draft stays on screen, with the reason, and stays in the tab.
  An add the hub saved while its key could not be removed is not sent again by that page;
  the next load sends it once more under the same `cid`, the hub answers with the record
  it has, and the key goes then.
- **A stored add is checked before it is used:** `u` is an add endpoint, `b.cid` is 24 hex
  digits and matches the key, `b.hub` is this hub, `b.page` is a non-empty string, `at` is a
  path on this origin, and a cut's `b.id` is `r_` plus the `cid`. One that fails is not
  sent, shown or removed.
- **PR #17's keys** are unversioned and in localStorage. `sync.js` never touches
  localStorage, and in sessionStorage it reads only keys under `2:`. A later format takes
  `3:` and must drain or migrate `2:`.

## One queued add

| State | Entered by | Shown as |
|---|---|---|
| queued | Add, or Retry | "Saving…" while its request is in flight or about to be sent; otherwise "Not saved: *the hub's refusal*", or "Not saved: waiting for the hub" with the reason in the banner, with Retry and Discard |
| saved | The hub's success reply to its POST | An ordinary note |
| gone | The hub's `deleted: true` reply (saved by an earlier try, deleted since) | Leaves the page; never "saved" |
| discarded | Discard, once the entry's removal is confirmed | Leaves the page |

**Settlement comes from replies, never from a list.** The first annotation list fills the
tray, merged by id. A queued add stays as it is until its own POST settles it, whatever
the list holds; ids that this page has seen go or be discarded are filtered out of a list
before anything is highlighted or drawn. So a list released before or after "gone" can
neither mark an add as saved nor bring a note back.

**One attempt per add.** An attempt owns its entry until it completes, and there is no
Discard while it runs. When it completes, it acts only if it still owns the entry: a
reload, a `pagehide` or a later attempt takes that away. A request that times out is
aborted.

A reply settles an add only if it is a JSON object whose `id` is the add's own:

| Reply | Meaning |
|---|---|
| 200, the add's `id`, `deleted: true` | gone (read first) |
| 200, the add's `id`; a comment also has `ok: true`, a cut has no `ok` | saved |
| 400 or 404, or 200 with `ok: false`, with an `error` | refused: `e:<cid>` is stored; not sent again until Retry |
| 401 | signed out: stays queued |
| 409 whose `error` is main's "this page is from a different hub" | another hub: `pause` is stored |
| Anything else: no reply, a timeout, 408, any other 409, any 5xx (a 500 can follow the write), a 200 with no matching `id`, a body that is JSON but no object (`null`) | unknown: stays queued under the same `cid` |

**The loop always lets go.** Whatever a pass throws, the sender is released, the banner
says "The hub could not save", and the next pass follows the usual wait. One reply can
never stall the adds behind it.

## When the tab sends

An add **can be sent** when it passes the entry check, has no stored refusal, the hub is
not paused, and it is either readable in storage or held only in memory. That is decided
first; every wake-up below then asks the one drain loop, which has one timer.

- **Healthy:** a new add is sent at once, as are the stored ones at page load.
- **Unreachable or unknown:** the next pass waits 1, 2, 4, 8, then 16 s, and starts only
  once `GET /healthz` answers 200. An add that got no reply moves to the back, so one that
  is never answered cannot hold the rest.
- **Signed out:** one add is sent as a probe every 16 s, with no `/healthz` check, since
  that route is public and stays 200 when a token is rotated.
- **Another hub:** nothing is sent. The pause is stored, so it holds across reloads and
  navigation, and ends only through **Retry now**, once the pause's removal is confirmed;
  if it is not, the banner adds "Still paused: this browser could not remove it" and
  nothing is sent. This covers writes, not delivery: the one request that got the 409
  reached whatever answers at that address, as every save on main does, and that hub
  refuses it. So the pause guards against noise, not against a note in the wrong place.
  Two storage faults are covered:
  - *The pause cannot be written.* It holds in memory for the open page, with the banner's
    "Not saved on this device: keep this tab open". The adds stay in storage: dropping
    them at a reload would lose text, and a phone's browser can skip the leave prompt.
    After a reload one add is sent once more, under the same `cid`; the other hub refuses
    it with the same 409, which sets the pause again, and nothing else is sent until
    **Retry now**.
  - *The pause is stored but cannot be read at a later load.* A `pause` key that is listed
    counts as a pause whether or not its value can be read. If the keys cannot be listed
    at all, the stored adds wait until they can, as below.
- **Wake-ups** (`pageshow`, the tab becoming visible, `online`, a new add) never shorten a
  wait. They send at once only if the wait has already run out. **Retry** and **Retry now**
  skip the wait.

**History.** On `pagehide` the sender stops and every outstanding attempt loses its entry.
On `pageshow`, before any wake-up, the tab rereads its stored entries:

- one that is no longer stored was settled or discarded by a later page in this tab: it is
  dropped and never sent, and its note leaves this page until the next load;
- one stored by a later page is taken up;
- text held only in memory is kept as it is;
- if storage cannot be read, the stored entries wait until it can.

**A page from the history cache behind a later page.** Back can bring a page back from
the browser's memory with the form, popup and editors as they were when it was left. If a
later page of the tab has since changed the draft, the popup slot or the editor slot, the
restored page must not write its older text over theirs. So before it may write: every
text it shows that is in neither the stored slots nor the saved review moves to a `lost:`
record, and the page loads again, so that it shows what is stored. It loads again only if
every key reads back from storage; with text held in memory only it stays as it is.
WebKit loads the page again by itself on Back; the rule is the same there.

**Pages.** Any page in the tab sends the whole queue, each add with its stored `page`. The
tray shows only this page's notes. The banner counts every page's and links to the page of
one that is waiting elsewhere, by its stored path, nested plans included.

## Drafts

**The review is never queued** (decided at 17cdc77): `/submit` is sent once, with every
control disabled until the reply.

- **Written** to `draft:<plan>` on each `input` and `change` in the form and at submit,
  whenever the form differs from the saved review. `base` is the `rev` of the saved review
  the text was written against: the `rev` the page showed when the draft began. It
  **changes only when a submit succeeds**, or when a Discard returns the form to the
  saved review.
- **At load:**
  - a draft equal to what the page shows is removed;
  - `base` equals the page's `rev`: it is filled in, with "Unsent draft from 14:02
    restored" and **Discard draft**;
  - otherwise the saved review changed after the draft was written. The page shows the
    saved review with the form disabled, and says "You have an unsent draft from 14:02,
    written before the review shown here was saved", with **Show my draft** and **Discard
    the draft from 14:02**.
- **Show my draft** fills the form and renames the button "Replace the saved review". The
  submit sends the `rev` the page displayed: the form is disabled until then, so main
  cannot have rewritten its `rev` field on a conflict. If someone saved again in between,
  the hub answers 409 and main's conflict message shows; nothing is overwritten and the
  draft stays, still with its first `base`, so a reload offers the choice again.
- **Discard** removes the slot only if it still holds the exact record the button was
  drawn for, and then shows the saved review again without a reload. If the removal is not
  confirmed, the draft stays and the receipt says "Not discarded: this browser could not
  remove it".
- **A saved submit** removes the draft. "✓ Saved" goes at the first edit after it.
- Text for a decision the plan no longer has moves to the general notes.

**Popup text** is written to `pop:<page>` as it is typed.

- Adding the note puts it in the outbox first and removes the slot second.
- Main empties the popup's box whenever a selection is evaluated, even for the same
  passage. That reset is never taken as the reviewer's: if the popup is open on the slot's
  passage with an empty box, the text is put back. The passage is the same only if its
  source, its offset and its quote all match: the same words elsewhere are another passage.
- Escape, or emptying the box by hand, removes the slot. If that removal is not confirmed,
  the popup still closes, and the slot shows as a fallback card until Dismiss can remove it.
- If the popup closes or moves to another passage with text still in the slot, the text
  moves to a `lost:` record.
- At load the passage is selected again, at its stored offset if the quote is still there
  and otherwise where the quote first occurs, and the popup reopens with the text. If the
  passage is gone, the text moves to a `lost:` record.

**Editor text** is written to `ed:<page>` as it is typed and when an editor opens or
closes. At load each editor reopens on its note; if the note is gone, the text moves to a
`lost:` record. A successful save clears only the text it submitted: text typed while the
save was pending stays in the open editor. On main the reply closed the editor and erased
it; that is fixed in `hub.js`.

**Fallback card.** `lost:` records show one at a time in a card in the toast stack: "Unsent
text, 1 of 3", the passage's quote, the text in a read-only box that can be selected and
copied, and **Dismiss**. Dismiss removes the record shown and no other, whatever opens
meanwhile; if the removal is not confirmed, the card stays and says "Not dismissed: this
browser could not remove it".

A queued cut or comment whose passage changed is drawn as main draws a saved one: by its
offsets, else by its quote, else with no highlight. Its quote always shows in the tray.

## Leaving

`hub.js`'s leave prompt is unchanged: it asks while the form differs from the saved review,
the popup holds text, an editor is open or an add is unsaved. `sync.js` adds: an add is
queued, a fallback card is showing (a `lost:` record, or a closed popup's slot that could
not be removed), or a draft is kept, including one the form does not show while the choice
above is offered. A browser cannot tell a reload from a close, so both ask.

The "plan updated" toast's **Reload** goes through a check from the start: `reload()` itself
asks `sync.js` after it has written the scroll slot. If the scroll slot and every other slot
read back as exactly what the tab shows, it reloads with no prompt, and the queue, the
drafts and the scroll position return. If any does not, it does not reload, and the toast
says so.

## What the reviewer sees

The banner is one `role=status` card in the toast stack, above the tab bar. It is made
once and stays: when the count or the reason changes, its text changes, so a screen reader
hears the change in one live region. `sync.js` makes
the stack on audit and research pages, where `hub.js` does not, and bounds its height to the
viewport, so the banner, a fallback card and the update toast fit a short 360 px screen and
scroll inside the stack if they must. On a phone the comment popup is docked at the bottom,
where on main it covers the update toast; the stack now sits above an open popup, so the
banner and Reload stay in reach while text is being typed. Up to 900 px wide, where a
sheet (the Notes panel, the review form) spans the screen, the sheet ends above the stack,
so no card covers one of its buttons.

| Condition | Banner |
|---|---|
| Unreachable | Offline · 2 changes waiting · **Retry now** |
| The hub answered but could not save | The hub could not save · 2 changes waiting · **Retry now** |
| Signed out | Sign in again with the hub link · 2 changes waiting · **Retry now** |
| Another hub | 2 changes not sent: this page is from a different hub. Kept in this tab · **Retry now** |
| Refused | 1 change not saved |
| In memory only | … · Not saved on this device: keep this tab open |

The banner also links to the page of an add that waits elsewhere ("Open its page"). The
checks at 360 px assert no sideways scroll, the stack inside the viewport and clear of the
tab bar and of a docked popup, and every button reachable.

A note's state changes as the outbox tries again, and each change redraws the tray. On
main an editor takes focus whenever it is drawn, and puts the caret at the end of its text.
So at every retry an open editor would take the caret from a comment being typed, and an
editor being typed in would have its caret moved to the end. When the outbox redraws the
tray, the editor that had focus is found again by its note and given back its selection
(start, end and direction), and the editors that redraw draws take no focus of their own;
an editor the reviewer opens takes focus as on main.

## How it fits `hub.js`

`sync.js` runs after `hub.js` and uses its top-level names: `newId`, `timed`, `send`, `post`,
`el`, `btn`, `notes`, `highlight`, `forget`, `render`, `sheet` and `reload`. A waiting add
uses main's `failed` look, so the tray needs no change. With `sync.js` empty, `hub.js`
behaves as on main, but for the editor fix.

| Hook in `hub.js` | For |
|---|---|
| `skip`, called on each listed note before it is merged, highlighted or drawn | Settlement from replies only |
| `stay`, called by `reload()` after the scroll slot is written | The checked Reload |
| The submit handler returns its promise, resolved with why it failed | Clearing the draft only on a saved submit |
| `say`, `values` and `saved` are `var` | The form's snapshot and receipt, reused |
| `loaded`, the promise of the first lists, is `var` | Restoring the popup and editors once the notes are in |
| The editor's save closes it only if the text is still what was sent | The editor fix |

`sync.js` also replaces `sendAdd` and wraps `forget`, `render` and `evaluateSelection`,
which are function declarations, so `hub.js` needs no code for those. `hidePop` is a
`const`; no hook is needed there, as every close comes through `evaluateSelection`, Escape
or an add. The hooks add 181 B to `hub.js`, which leaves the shared budget at 50,390 B of
50,400 B; `hub.css` does not change.

## The server contract (already on main; no change needed)

| Relied on | Where |
|---|---|
| An add with a `cid` is applied once, concurrent retries included; a retry returns the same record, with `deleted: true` if it was deleted since | `append_annotation`, `_append_removed_event`, `GONE_ADD` |
| Pages carry the hub id; a save for another hub gets 409 with main's message and no `rev` | `data-hub`, `OTHER_HUB` |
| `/submit` takes `rev`; a stale one gets 409 with the stored `rev` | `save_feedback` |
| `GET /healthz` is public and answers 200 | `do_GET` |
| 401 when signed out, 408 for a cut-off body, 500 `could not save` | `_post` |

## Findings

Rows 1 to 7 are Sol's blockers on 17cdc77; 8 to 13 are from earlier cycles.

| # | Finding | Answered by | Check |
|---|---|---|---|
| 1 | A deleted add is shown as saved | Settlement from replies only; `deleted` read first; one attempt that must still own its entry | `reply-shapes`, `stale-list` |
| 2 | Cleanup drops an unrelated queued edit on another plan | No queued edits; a settlement removes one entry, by `cid` | `cross-page` |
| 3 | A stale Discard erases another tab's draft | No shared slot; Discard compares the record it was drawn for | `two-tab-drafts`, `submit-409` |
| 4 | Memory-only text is reported as kept | Written and read back as it is typed; the banner at once; the checked Reload | `stash-fails`, `no-storage` |
| 5 | Reload after a 409 overlays the draft and hides the newer review | `base` kept until a submit succeeds; the choice | `submit-409` |
| 6 | An earlier build's ops are replayed; Discard deletes the only copy | localStorage untouched; the `2:` prefix; the entry check | `old-keys`, `bad-entry` |
| 7 | "✓ Saved" beside text edited after the send | Controls disabled in flight; gone at the next edit | `receipt-edit` |
| 8 | The queue reaches the wrong hub | The stored pause, ended only by Retry now | `other-hub` |
| 9 | Tabs overwrite each other's queue | No shared queue | `two-tabs` |
| 10 | A refused edit shows as saved | Rule 1 | `offline-two` |
| 11 | A review draft is lost to another tab | A slot per tab | `two-tab-drafts` |
| 12 | A duplicated tab copies the tab id | No tab id; a copy resends under the same `cid` | `duplicate-tab` |
| 13 | Popup text is lost | The slot outlives main's resets; `lost:` records and the fallback card | `popup-reset`, `missing-target` |

Rows 14 to 24 are from Sol's first code review, at c0b25cf.

| # | Finding | Answered by | Check |
|---|---|---|---|
| 14 | A JSON `null` reply stalls the whole queue | A reply that is no object is unknown; the loop always lets go | `null-reply` |
| 15 | Discard can drop the row and still send after a reload | A removal counts only when confirmed; "cannot say" keeps the note, with the reason | `discard-unsure`, `discard-fails` |
| 16 | The wrong-hub pause can be bypassed by a reload | An unreadable pause still pauses; a pause that cannot be written holds in memory, and after a reload one refused request sets it again | `pause-faults` |
| 17 | Back can overwrite a newer draft | A page restored behind a later page sets its own text aside and loads again | `back-draft` |
| 18 | Hidden and cancelled drafts skip the safeguards | A kept draft asks before leaving; a failed cancel shows as a fallback card | `submit-409`, `popup-reset` |
| 19 | A retry moves the caret inside the note editor | The focused editor gets its selection back after the redraw | `retry-caret`, `signed-out` |
| 20 | The schedule and the health probe are not tested; the control accepts a missing pass and a browser error | `backoff` and its two mutations; `--check-stub` needs each pass and takes no `ERROR` | `backoff`, `test_outbox_smoke.py` |
| 21 | At 360 px the banner covers Discard in the open tray | A full-width sheet ends above the stack | `tray-reach` |
| 22 | The banner is replaced, not updated | One live region whose text changes | `offline-two` |
| 23 | A fresh draft has no base | `base` is the `rev` shown when the draft begins | `submit-409` |
| 24 | The popup's identity ignores offsets | Source, offset and quote must all match | `popup-reset` |

## Checks

`.github/scripts/outbox_smoke.py` runs each check in Chromium and WebKit at 360 and
1,280 px, against a real hub of its own, through a gate that can hold a request, hold, drop
or replace a reply, and count requests by `cid`. The page's clock is Playwright's, so a
check moves it past a wait instead of sleeping.

| Check | What it proves |
|---|---|
| `offline-two` | The hub process is stopped. Two comments give "Offline · 2 changes waiting", said by the same live region that said "1 change", and an edit says "Not saved" with the count still 2. Restarted: each is saved once, with no reload |
| `reply-shapes` | A queued cut settles on `200` with an `id` and no `ok`. A cut and a comment whose first try was stored and then deleted settle as gone, and never show as saved |
| `lost-reply` | A reply dropped after the write: the retry carries the same `cid`, and one record exists |
| `unknown-reply` | A 500 after the write, a truncated 200 and a bare 409 leave the add queued; it is saved once |
| `closed-after-commit` | The tab reloads after the hub stored the add and before the reply: a POST with the original `cid` follows, and one record exists |
| `stale-list` | The first list is held and released before an add settles as gone, and again after: the add is never saved by it and the note never returns |
| `discard` | A note with a request in flight offers no Discard. A stored waiting note discarded is gone after a reload and never sent |
| `discard-fails` | Discard with the removal failing: the note stays, with the reason, and is still there after a reload |
| `discard-unsure` | An add whose write could not be read back, then Discard with the removal failing: the note stays, with the reason, and the add is in storage. The hub then saves it while the removal still fails: it is not sent again by that page, and the next load clears its key with one record on the hub |
| `null-reply` | A 200 whose body is `null`: "The hub could not save", the add stays queued under its own `cid`, and the next add still drains. Saved once the hub answers properly |
| `tray-reach` | At each width, with the banner and the storage warning showing and the Notes panel open: every button of the panel can be scrolled clear of the stack and takes its own click, Discard included |
| `two-tabs` | Two tabs each queue 20 offline: 40 records, each once |
| `duplicate-tab` | A tab opened from the first copies its queue, and the two tabs' POSTs for the same `cid` overlap, for two comments and two cuts: one add of each in the log. With the success delivered before the note is deleted, and with the copy's "deleted" reply delivered before the first tab's held success, the tab that hears "deleted" never shows the note as saved. The tab whose own success was held shows it until its next load, as Limits says |
| `cross-page` | Page B sends an add queued on page A, with A's page; B's tray does not show it; B's banner counts it and links to A |
| `history` | A stores X and holds Y in memory. X's entry is removed as a later page would; after `pageshow`, X is not sent and Y is. Then the same through a real Back, after page B sent X |
| `submit-409` | A real 409 keeps the draft. Reload shows the saved review and the choice, and the page asks before leaving while the choice shows. Show my draft, then another reviewer's save: 409 again, nothing overwritten. Discard removes that draft. A draft begun after that carries the `rev` shown, and a reload restores it instead of offering it as older |
| `back-draft` | A draft on the plan page, another page, the plan page again with a newer draft, then Back twice: the page shows the newer draft, an edit builds on it, and where the page came back from the history cache its older text is in a fallback card. Chromium restores it from the cache and is counted; Playwright's WebKit loads it again, and the check prints which it saw |
| `two-tab-drafts` | Two tabs on one plan each keep their own draft through a reload and a Discard in the other |
| `reload-keeps` | A reload and the toast's Reload keep the form draft, popup text, editor text, queued notes and scroll |
| `popup-reset` | A restored popup keeps its text through delayed selection callbacks. Text typed for one passage is not carried to the same words elsewhere: it is set aside. Escape with the removal failing: the popup closes, the text shows in a fallback card, the page asks before leaving, Dismiss says why it cannot, and removes it once it can |
| `editor-typing` | Text typed after an editor's save has started is still in the open editor after the reply |
| `missing-target` | Popup text whose passage is gone, and editor text whose note is gone, show in the fallback card, survive a new editor opening, and stay stored until Dismiss |
| `fallback-stack` | Three fallback records, the banner and the update toast on a screen 260 px high, too short for the cards whatever the fonts: one card, "1 of 3", and a stack that scrolls inside the viewport |
| `receipt-edit` | "✓ Saved" describes what was sent and goes at the next edit |
| `stash-fails` | One failed slot write: the banner at once, Reload does not reload, the app cancels the leave |
| `no-storage` | Every read, write and removal throws: the queue runs from memory, and each add is saved once |
| `signed-out` | The token is rotated while `/healthz` stays 200: the banner, and a storm of wake-ups sends one probe per interval; a retry leaves the caret in a comment being typed beside an open editor, and the next keys reach the comment; saved once after sign-in |
| `retry-caret` | The caret is put in the middle of an open editor's text with the keyboard. A retry redraws the editor: the next key, typed with no help from the harness, lands at the caret, and so does one after the editor's own focus timer. A selection made backward is the same after another retry, and a key replaces it |
| `backoff` | With the page's clock stopped: after an add gets no reply, `/healthz` is asked after exactly 1, 2, 4, 8, 16 and 16 s and not a millisecond sooner. The probe gets no reply or a 503 each time, and no add is sent. Once it answers 200, the add is sent and saved once |
| `other-hub` | Another hub with the same accepted cookie: 409, nothing stored, one request only, still paused after a reload, saved once on the first hub after Retry now |
| `pause-faults` | The pause cannot be written, in the page or after a reload: the banner says memory only, the add stays stored, leaving asks, and a storm of wake-ups sends nothing. After a reload exactly one request goes out and is refused, the pause is back, the add is still stored, and nothing more is sent until Retry now, which resends under the same `cid`. With storage mended, Retry now saves it once on the first hub. Then a stored pause whose key cannot be removed: Retry now says "Still paused" and sends nothing. Then a stored pause that cannot be read at the next load: the stored add is held, and nothing reaches the other hub |
| `old-keys` | #17's localStorage keys and sessionStorage adds outside `2:` are not sent and stay byte for byte, while an add this build queued beside them is sent |
| `bad-entry` | `2:` entries naming `/submit`, with a `cid` that is not the key's, with no page, from another hub, with a path off this origin, a cut under another id, and one that is not JSON are not sent or shown and stay byte for byte, while a valid add beside them is sent |
| `editor-fix` | `hub.js`'s own fix, as `editor-typing` but with nothing asked of `sync.js`: it passes with `sync.js` empty too |

**The leave prompt.** The checks assert that the page cancels `beforeunload` after a user
action. Whether the browser then shows its dialog is its own choice; it is recorded, not
asserted.

**History cache.** `history` drives the reconciliation with `pagehide` and `pageshow`
events in both engines. It then goes through a real Back, and counts that run only when
`pageshow.persisted` was seen to be true. Playwright starts Chromium with its back-forward
cache off, and its headless shell has none, so the checks run the full Chromium in the new
headless mode with that flag left out: there the restore is seen and counted. Playwright's
WebKit build loads the page again instead, so there the real run is not counted, and the
check prints which it saw.

**The control.** `--stub` serves an empty `sync.js`. In both runs each check first adds a
comment online and asserts that it is saved with no script error. Each check then names the
one outbox assertion that must fail in the stub; `--check-stub` requires exactly that
`OUTBOX-FAIL <browser> <width> <check> <assertion>` line for every check, and no other.
`editor-fix` names none: it must pass, and `--check-stub` requires its `ok` line in each
browser at each width, takes no other `ok` line, and takes no `ERROR` line.

**Typing.** A check fills a field through a helper that first fires the page's due timers,
because an editor drawn just before takes focus on a timer of its own and Playwright's
`fill` focuses and inserts in two steps. `retry-caret` types with the keyboard across a
redraw without that helper.

**Mutations.**

| Mutation | Caught by |
|---|---|
| A new `cid` for each attempt after the first | `lost-reply` |
| `deleted` read after success | `reply-shapes` |
| A list may settle an add | `stale-list` |
| The Reload read-back skipped | `stash-fails` |
| A cached sender woken before it rereads storage | `history` |
| `2:` dropped from the prefix | `old-keys` |
| The entry check removed | `bad-entry` |
| The wrong-hub pause held in memory only | `other-hub` |
| A `null` reply read as an object | `null-reply` |
| A discard taken as done when storage cannot say | `discard-unsure` |
| A pause that cannot be read ignored | `pause-faults` |
| A pause held in memory dropped when storage is reread | `pause-faults` |
| A redrawn editor not given its caret back | `retry-caret` |
| A retry with no health probe first | `backoff` |
| A retry every second | `backoff` |

`--mutations` serves `sync.js` with each of these in turn and requires its check to fail in
both browsers.

Python: `test_css_and_js_stay_within_their_budget` lists `sync.js` at 15,000 B, the page
script test covers both files, a new test checks that only saving pages carry the tag,
another that `sync.js` names no storage shared between tabs and no key outside `2:`, and
the editor fix has a browser check of its own that passes with `sync.js` empty.

## Limits

- **A closed tab's queue and drafts are gone**, after the leave prompt. A leave prompt needs
  an earlier interaction with the page, and a mobile browser can skip it.
- **A tab copied by duplication, or opened from another tab,** gets its own copy of the
  session text. Its drafts are sent only when the reviewer submits them there. Its queued
  adds are resent under the same `cid`s, so the hub applies each once. After a held success
  the copies can disagree for a while about whether an add is still on the hub, and Discard
  in one leaves the other free to send.
- **Storage is per origin:** a change of host or port strands the tab's queue and drafts.
  So does a reload onto another hub's page: the first hub's adds stay in the tab, unseen,
  until a page of that hub is open again.
- **Applying an add once** depends on the page's logs being kept with the hub id. A hub
  that keeps its id but loses a log stores a resent add again.
- **Discard cannot recall a request already sent.** If an earlier try was stored, the note
  is there at the next load, and Remove deletes it.
- **On a page with no notes** (the index), the tab's queue waits and nothing asks before
  leaving; it resumes on the next plan page.
- **A page restored from history** drops an add that a later page settled, and shows it
  again, if the hub has it, at the next load.
- **A page restored from history behind a later page is not loaded again while any text is
  held in memory only.** It then still shows its older text, and an edit there is written
  over the later page's. Text it sets aside carries no quote of its passage.
- **A wrong-hub pause that the browser could not store** holds for the open page only.
  Each reload sends one stored add once more, which the other hub refuses, before the
  pause holds again.
- **Retry now cannot end a pause whose key the browser will not remove.** Nothing is sent,
  and the banner says so.
- **A removal that fails is not tried again by itself.** The reviewer presses Discard or
  Dismiss again; an add the hub saved is cleared at the next load.
- **With no storage at all**, nothing survives a reload; the banner and the prompts say so.
- **A waiting note says only "waiting for the hub".** Why the queue is waiting is in the
  banner, once, not on each note.
- **Retry on one note** does not end a wrong-hub pause; only **Retry now** does.
