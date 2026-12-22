# The outbox and drafts (plan 05b): design

Status: revision 3, approved with the changes of Sol's second design check, which are
applied here, and brought in line with the build, including the fixes of the first code
review (findings 14 to 24) and of the second (25 to 37). Everything is per tab: there is no state
shared between tabs. Targets are WebKit 26 and current Chromium on a plain-HTTP LAN origin,
so no secure-context API is used.

## Shape

`assets/sync.js` loads with `defer` after `hub.js`, only on pages that save: plan, audit and
research pages. It is asserted at 16,000 B and measures 15,986 B: the first cap of 8,000 B
was set before the design checks added the checked removals, the stored pause, the choice
between a draft and a newer review, and the fallback card, and the conductor raised it to
13,000 B rather than drop those, then to 15,000 B for the fixes of the first code review
only, and to 16,000 B for those of the second, as the last raise. The index, style guide
and 404 get no tag and no new markup, so they neither send the queue nor add a leave prompt.

On a page whose hub id is not 16 hex digits, `sync.js` does nothing: nothing is queued and
nothing is kept, and each add is sent once, as on main. A hub never serves such a page
(see the server contract); the guard is for one that somehow did.

1. **Only comment and cut adds are queued.** Edits, removals, undo and the review are
   sent once and show only when the hub has them, as on main. Plan 03 citations belong
   to the review draft and are published on review submit. No queued add depends on
   another.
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
| `e:<cid>` | Why the hub refused that add | On Retry, once the removal is confirmed, or with its add |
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
- **A draft slot is written or removed only by the page that last saw it.** For each of
  `draft:`, `pop:` and `ed:` the page remembers the value storage held when it last read
  or wrote the slot. The slots are read once, at load. Before every write and every
  removal the page reads the slot again, whether or not it holds a value of its own in
  memory. If storage holds something else, a later page of the tab wrote it: this page
  leaves the slot alone from then on. The text it held, and each text it would have
  written, goes to one `lost:` record, updated as the reviewer types, which the fallback
  card shows; a removal it was asked for is reported as not done. If the slot cannot be
  read, nothing is written or removed: the text stays in memory, with the banner's
  warning, and what the page last saw stays as it was, even if a later read works: the
  next write compares again.
- **Storage's answers are checked by their type.** A read that is neither a string nor
  `null` counts as unreadable, and so does a listing of keys that are not all strings:
  the stored adds then wait, as below, and nothing is written or removed on the strength
  of it.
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
| queued | Add, or Retry | "Saving…" while its request is in flight or about to be sent; otherwise "Not saved: *the hub's refusal*", or "Not saved: waiting for the hub" with the reason in the banner, with Retry and Discard. A Retry that could not remove the stored refusal sends nothing and says "Not retried: this browser could not remove it" |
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

A reply settles an add only if it is a JSON object whose `id` is the add's own. Each field
is checked by its type before it is used: `id` is the add's own string, `deleted` and `ok`
are the booleans `true` and `false` themselves, and `error` is a non-empty string. A field
of any other type makes the reply unknown:

| Reply | Meaning |
|---|---|
| 200, the add's `id`, `deleted: true` | gone (read first) |
| 200, the add's `id`; a comment also has `ok: true`, a cut has no `ok` | saved |
| 400 or 404, or 200 with `ok: false`, with an `error` | refused: `e:<cid>` is stored; not sent again until Retry |
| 401 | signed out: stays queued |
| 409 whose `error` is main's "this page is from a different hub" | another hub: `pause` is stored |
| Anything else: no reply, a timeout, 408, any other 409, any 5xx (a 500 can follow the write), a 200 with no matching `id`, a body that is JSON but no object (`null`), a field of the wrong type (an `error` that is an object, a `deleted` that is `1`) | unknown: stays queued under the same `cid` |

**The loop always lets go.** An add whose attempt throws is unknown, like a reply of the
wrong shape, and the pass goes on to the next add. A reply that is no object at all
(`null`) is one that throws, so it needs no rule of its own. Whatever else a pass throws, the sender
is released, the banner says "The hub could not save", and the next pass follows the usual
wait. One reply can never stall the adds behind it, and none is skipped or sent twice in
a pass.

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
- **Another hub:** nothing is sent, the adds behind the refused one included: the pass
  ends at the 409. The pause is stored, so it holds across reloads and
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
  skip the wait. A wait belongs to the adds that were waiting: once none is left (a later
  page settled them, or they were discarded), it is dropped, and a new add is sent at once.

**History.** On `pagehide` the sender stops and every outstanding attempt loses its entry.
The restored page rereads its stored entries at its first wake-up, whichever that is
(`visibilitychange` or `pageshow`), before it sends anything:

- one that is no longer stored was settled or discarded by a later page in this tab: it is
  dropped and never sent, and its note leaves this page until the next load;
- one stored by a later page is taken up;
- text held only in memory is kept as it is;
- if storage cannot be read, the stored entries wait until it can.

**A page from the history cache behind a later page.** Back can bring a page back from
the browser's memory with the form, popup and editors as they were when it was left. If a
later page of the tab has since changed the draft, the popup slot or the editor slot, the
restored page never writes its older text over theirs: that is the compare of Storage,
which holds for every write and removal, whatever starts it, and is what keeps their text
safe whichever event comes first. On `pageshow` the page compares its three slots before
it wakes the sender, so the text it shows for a changed slot is in a `lost:` record by
then. That is not always the first thing to run: in Chromium `visibilitychange` fires
before `pageshow` on Back, so the queue may already have been reread and the tray redrawn.
A redraw that writes the editor slot compares it first, like any other write. Then:

- if nothing is held in memory only, the page loads again, and shows what is stored;
- if something is (an add or a text the browser could not store), a reload would lose it,
  so the page stays as it is. It still shows its older text, and cannot write it: what is
  typed there goes to the `lost:` record, and the later page's slot stays as it is.

**A page that Back loads again.** Playwright's WebKit does this every time, and Chromium
whenever the page is no longer in its history cache (after about nine other pages, say).
The scripts run afresh and fill in the stored draft, and the browser puts the form back
by itself, as it was when that page was left:

- **WebKit** does so while it parses the page, before any script. `sync.js` then fills the
  stored draft in over it.
- **Chromium** does so in a task of its own after `DOMContentLoaded`: just before `pageshow`
  on a quick load, well before `load` on a slow one. No event tells of it. The older text
  would then replace the newer draft on screen, and the next key would store it, with
  nothing for the compare to notice, as this page did read the newer draft.

The browser's copy may also be the only one, so the page never clears the form and never
sets its `autocomplete`. It corrects one case: a form that is no longer as `sync.js` left
it. It looks for that at the first `pageshow` and, until the page has loaded, before each
key and press. `#draftStored`, a hidden box outside the form, comes back with it and says
which text counts:

- **1**, storage or the hub had everything typed on that page: what `sync.js` filled in is
  as new or newer. It is filled in again, with the `rev` of the review shown.
- **0 or empty**, a write failed, the text was typed before the scripts ran, or `sync.js`
  never ran there: the browser's text may be the only copy. It stays in the form and is
  the draft now; a draft that storage held is set aside in a `lost:` record.
- **The slot cannot be read, or changed since the page read it:** nothing is done, as on
  main.

What main loses here is still lost:

- In WebKit, a last edit that storage did not take, if storage holds an older draft: that
  draft is filled in over it. WebKit also puts back a text that a later page has since
  submitted.
- In Chromium, the same edit if a newer review was saved since: the form is locked while
  the choice is on offer, and Chromium leaves locked fields alone.
- The record of a citation that was never stored: its link text stays, without its anchor.

The popup's box and the editors are outside the form; measured the same way, a slow load
included, they show the stored text.

**Pages.** Any page in the tab sends the whole queue, each add with its stored `page`. The
tray shows only this page's notes. The banner counts every page's and links to the page of
one that is waiting elsewhere, by its stored path, nested plans included.

## Drafts

**The review is never queued** (decided at 17cdc77): `/submit` is sent once, with every
control disabled until the reply.

- **Written** to `draft:<plan>` on each `input` event in the form (a radio's choice fires
  one too) and at submit, whenever the form differs from the saved review. `base` is the
  `rev` of the saved review the text was written against. It **changes only when the
  draft is over**: a submit succeeds, a Discard returns the form to the saved review, or
  the reviewer sets the form back to the saved review by hand and the slot's removal is
  confirmed. A draft begun after that is written against the `rev` of the saved review
  the page shows, whatever older draft was shown before.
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
closes. When the last editor closes, by Cancel, Escape or a save, the slot is removed. If
that removal is not confirmed, the editor still closes, and the slot shows as a fallback
card until Dismiss can remove it: the text would otherwise come back at the next load
without a word. At load each editor reopens on its note; if the note is gone, the text
moves to a `lost:` record. A successful save clears only the text it submitted: text typed while the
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
queued, a fallback card is showing (a `lost:` record, or the slot of a closed popup or of
closed editors that could not be removed), or a draft is kept, including one the form does not show while the choice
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
editor being typed in would have its caret moved to the end. Every redraw the outbox
makes by itself goes through one path: a retry, an add that settles, one the hub says was
deleted, one a later page of the tab settled, and the pause. There the editor that had
focus is found again by its note and given back its selection (start, end and direction),
and the editors that redraw draws take no focus of their own. A redraw the reviewer
starts is main's: an editor they open takes focus as on main.

## How it fits `hub.js`

`sync.js` runs after `hub.js` and uses its top-level names: `newId`, `timed`, `send`, `post`,
`el`, `btn`, `notes`, `highlight`, `forget`, `render`, `sheet` and `reload`. A waiting add
uses main's `failed` look, so the tray needs no change. With `sync.js` empty, `hub.js`
queues and keeps nothing, as on main. Its own fixes stay: the editor's, the read ticks after
Back, and a Reload that stops putting the page back once the reviewer moves.

| Hook in `hub.js` | For |
|---|---|
| `skip`, called on each listed note before it is merged, highlighted or drawn | Settlement from replies only |
| `stay`, called by `reload()` after the scroll slot is written | The checked Reload |
| The submit handler returns its promise, resolved with why it failed | Clearing the draft only on a saved submit |
| `say`, `values`, `saved`, `receipt`, `button` and `lock` are `var` | The form's snapshot, receipt and controls, reused |
| `typed()`, whether the form differs from the page as sent | Text typed before the scripts ran |
| `loaded`, the promise of the first lists, is `var` | Restoring the popup and editors once the notes are in |
| The editor's save closes it only if the text is still what was sent | The editor fix |

`sync.js` also replaces `sendAdd` and wraps `forget`, `render` and `evaluateSelection`,
which are function declarations, so `hub.js` needs no code for those. `hidePop` is a
`const`; no hook is needed there, as every close comes through `evaluateSelection`, Escape
or an add. The hooks added 181 B to `hub.js` at first. The shared budget now stands at 51,269 B
of 51,642 B.

## The server contract

All of it was on main but for the two rows marked new, which close the one way a page
could carry no hub id.

| Relied on | Where |
|---|---|
| An add with a `cid` is applied once, concurrent retries included; a retry returns the same record, with `deleted: true` if it was deleted since | `append_annotation`, `_append_removed_event`, `GONE_ADD` |
| Pages carry the hub id; a save for another hub gets 409 with main's message and no `rev` | `data-hub`, `OTHER_HUB` |
| **New:** a hub's id is always 16 hex digits. A stored `hub-id` that is empty or anything else is replaced, under the same lock and with the same read-back as a missing one | `state.hub_id` |
| **New:** a note or cut request (add, edit, remove, undo) whose `hub` value is there but is not this hub's id, an empty one included, gets that 409. Every page sends the field. A request with no `hub` field at all is taken as before: it is no page's, but a script's (`curl`, an agent), and it names no hub to be wrong about | `_post` |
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

Rows 25 to 37 are from Sol's second code review, at b8f2437, and from the fault sweep
that followed it.

| # | Finding | Answered by | Check |
|---|---|---|---|
| 25 | A reply with a field of the wrong type (`{"error": {"toString": null}}`) is sent again for ever, and the adds behind it never go | Each field checked by its type; an attempt that throws is unknown, and the pass goes on | `reply-fuzz` |
| 26 | Back can still overwrite a newer draft: after a failed write, behind an unrelated add held in memory, and with healthy storage when a redraw stores the older editor text first | Compare-and-set on every draft slot, at every write and removal; the slots compared first on `pageshow` | `back-memory-draft`, `back-memory-add`, `back-editor`, `slot-cas` |
| 27 | An editor cancelled while its slot cannot be removed comes back at the next load without a word | The slot shows as a fallback card and asks before leaving | `editor-cancel` |
| 28 | A deleted add's settlement moves the selection in another editor | One path for every redraw the outbox makes by itself | `redraw-caret` |
| 29 | The gate misses a sender that keeps draining after a wrong-hub 409, a history restore that did not happen, and a traceback after a complete log | A two-add backlog with its mutation; Chromium must restore from its cache; a completion record for each browser | `pause-backlog`, `history`, the four `back-` checks, `test_outbox_smoke.py` |
| 30 | The README and this note promise more than the build does | Both follow the compare rule; drafts are written on `input` | |
| 31 | A page with an empty hub id is taken by a second hub that accepts the same cookie | A hub never serves an empty id and refuses an empty `hub` value; such a page queues nothing | `empty-hub`, `test_hub.py` |
| 32 | A draft begun after an older one was set back by hand keeps the older `base` | `base` moves to the saved review's `rev` once the clear is confirmed | `draft-revert` |
| 33 | Once a later page had settled a signed-out add, a new add waited out the old 16 s wait with no banner (found by `redraw-caret`) | A wait is dropped when nothing is waiting | `redraw-caret` |
| 34 | A refused note's Retry did nothing, and said nothing, while the stored refusal could not be removed; and no check covered a refusal at all (found by the sweep) | The note says "Not retried", with the reason | `refusal` |
| 35 | A Discard, a Cancel or an Escape on a slot that read back as something else was shown as done, and the text was back at the next load (found by the sweep) | A removal that meets another value is reported as not done, and the page's text goes to the fallback card | the sweep |
| 36 | A key listing of numbers dropped the pause and the stored adds from the page's memory before it failed, so the banner said "The hub could not save" until storage mended; nothing was sent (found by the sweep) | A listing that is not of strings counts as unreadable | the sweep |
| 37 | A read that answered a number for the popup's or the editors' slot at load removed the stored text, or stopped the page's script (found by the sweep) | A read that is neither a string nor `null` counts as unreadable | the sweep |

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
| `refusal` | The hub refuses an add with a 400 and a reason: the note says "Not saved" with it, the banner counts it, and it is not sent again through a storm of wake-ups, a minute and a reload, while the page asks before leaving. Retry with the removal failing sends nothing and says why on the note; the next Retry saves it once |
| `discard` | A note with a request in flight offers no Discard. A stored waiting note discarded is gone after a reload and never sent |
| `discard-fails` | Discard with the removal failing: the note stays, with the reason, and is still there after a reload |
| `discard-unsure` | An add whose write could not be read back, then Discard with the removal failing: the note stays, with the reason, and the add is in storage. The hub then saves it while the removal still fails: it is not sent again by that page, and the next load clears its key with one record on the hub |
| `null-reply` | A 200 whose body is `null`: "The hub could not save", the add stays queued under its own `cid`, and the next add still drains. Saved once the hub answers properly |
| `reply-fuzz` | Two adds wait. The first gets 25 replies in turn, the first of them a 400 whose `error` is `{"toString": null}` and the rest drawn with a fixed seed: a random status, and each of `id`, `ok`, `deleted`, `error` and `rev` left out or set to a value of any JSON type. In every pass each add that can go is sent exactly once, the second always goes, and the queue drains. Then a `fetch` that throws for the first add: the second is still sent in that pass |
| `tray-reach` | At each width, with the banner and the storage warning showing and the Notes panel open: every button of the panel can be scrolled clear of the stack and takes its own click, Discard included |
| `two-tabs` | Two tabs each queue 20 offline: 40 records, each once |
| `duplicate-tab` | A tab opened from the first copies its queue, and the two tabs' POSTs for the same `cid` overlap, for two comments and two cuts: one add of each in the log. With the success delivered before the note is deleted, and with the copy's "deleted" reply delivered before the first tab's held success, the tab that hears "deleted" never shows the note as saved. The tab whose own success was held shows it until its next load, as Limits says |
| `cross-page` | Page B sends an add queued on page A, with A's page; B's tray does not show it; B's banner counts it and links to A |
| `history` | A stores X and holds Y in memory. X's entry is removed as a later page would; after `pageshow`, X is not sent and Y is. Then the same through a real Back, after page B sent X: in Chromium the page must come back from the history cache |
| `submit-409` | A real 409 keeps the draft. Reload shows the saved review and the choice, and the page asks before leaving while the choice shows. Show my draft, then another reviewer's save: 409 again, nothing overwritten. Discard removes that draft. A draft begun after that carries the `rev` shown, and a reload restores it instead of offering it as older |
| `back-draft` | A draft on the plan page, another page, the plan page again with a newer draft, then Back twice: the page shows the newer draft, an edit builds on it, and where the page came back from the history cache its older text is in a fallback card. In Chromium it must come back from the cache; Playwright's WebKit loads it again, and the check prints which it saw. The same holds for the next three |
| `back-memory-draft` | As `back-draft`, but the older draft's write failed, so the first page holds it in memory when it comes back: the newer draft is not written over, and the older text is in the card |
| `back-memory-add` | The first page holds an unrelated add in memory, so it cannot load again. Back in Chromium, it shows its older draft and its add, and a read tick made on the later page. Typing there, twice, leaves the newer draft as stored; the card shows the older text as typed; the page asks before leaving; and the add in memory is sent |
| `back-editor` | Storage healthy. The first page has an older editor draft and a queued add. The next page sends the add; the plan page, opened again, stores newer editor text. Back twice, with no typing: the redraw that drops the settled add does not store the older editor text, which is in the card |
| `back-load` | As `back-draft`, but nine later pages push the first out of the history cache, so going back loads the plan again: every field of the form shows the newer draft, an edit builds on it, and Submit saves it. A read tick made on the later page shows too. |
| `back-unstored` | The same Back when storage lacks the text. A last edit whose write failed, over an older stored draft with a citation: in Chromium it is the draft, with the older one in a card; in WebKit the older one shows, as on main; Submit saves the citation in both. With no older draft, every field shows the last edit. With a stored draft and storage unreadable on return, every field shows it |
| `slow-load` | `hub.js` and `sync.js` come late: text typed before each stays, with the caret, and is there after Back. Then a Back that has not finished loading: a click and typing build on the newer draft |
| `one-read-fails` | A later page wrote the draft slot, and the read that compares it throws once: typing on does not write over it, and what was typed is in the card. The popup's slot likewise, with another passage selected next: its text is set aside once, not twice |
| `slot-cas` | The same rule in both engines, by the `pagehide` and `pageshow` events: a later page's text is written into the draft, popup and editor slots of a page that holds an add in memory. At once, after typing in each field, and after Escape, Cancel and setting the form back, the three slots are byte for byte the later page's; the card shows what this page typed, in one record per slot; the page asks before leaving; and a reload shows the later page's text |
| `editor-cancel` | Two editors hold text and removals fail. Escape in the first rewrites the slot with the one that is left. Cancel in the second: the editor closes, its text shows in a fallback card, the page asks before leaving, Dismiss says why it cannot, and removes it once it can; a reload then reopens no editor |
| `draft-revert` | An older draft is shown beside a newer saved review, then every field is set back by hand to the saved values: the slot is removed. A draft typed after that carries the saved review's `rev`, and a reload restores it instead of offering it as older |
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
| `redraw-caret` | Offsets 1 to 4 of `abcdef` are selected backward in an open editor, by the keyboard, while another add's reply is held. The reply then settles the add; says it was deleted; a later page settles it instead; and the hub turns out to be another. Each redraws the editor, the selection is the same after it, and `X` gives `aXef` |
| `backoff` | With the page's clock stopped: after an add gets no reply, `/healthz` is asked after exactly 1, 2, 4, 8, 16 and 16 s and not a millisecond sooner. The probe gets no reply or a 503 each time, and no add is sent. Once it answers 200, the add is sent and saved once |
| `empty-hub` | A hub whose `hub-id` file is emptied while it runs makes a new id, and its pages carry it. A page that does carry no id (served by a stand-in) queues and keeps nothing; its comment and its cut, sent to a second hub that accepts the same cookie, are refused with the 409, and nothing is stored there. It passes with `sync.js` empty too |
| `other-hub` | Another hub with the same accepted cookie: 409, nothing stored, one request only, still paused after a reload, saved once on the first hub after Retry now |
| `pause-backlog` | Two adds are waiting offline when the address starts to answer as another hub: one request gets the 409, the other add is never sent, through a storm of wake-ups and a reload. After Retry now on the first hub each is saved once |
| `pause-faults` | The pause cannot be written, in the page or after a reload: the banner says memory only, the add stays stored, leaving asks, and a storm of wake-ups sends nothing. After a reload exactly one request goes out and is refused, the pause is back, the add is still stored, and nothing more is sent until Retry now, which resends under the same `cid`. With storage mended, Retry now saves it once on the first hub. Then a stored pause whose key cannot be removed: Retry now says "Still paused" and sends nothing. Then a stored pause that cannot be read at the next load: the stored add is held, and nothing reaches the other hub |
| `old-keys` | #17's localStorage keys and sessionStorage adds outside `2:` are not sent and stay byte for byte, while an add this build queued beside them is sent |
| `bad-entry` | `2:` entries naming `/submit`, with a `cid` that is not the key's, with no page, from another hub, with a path off this origin, a cut under another id, and one that is not JSON are not sent or shown and stay byte for byte, while a valid add beside them is sent |
| `editor-fix` | `hub.js`'s own fix, as `editor-typing` but with nothing asked of `sync.js`: it passes with `sync.js` empty too |

**The leave prompt.** The checks assert that the page cancels `beforeunload` after a user
action. Whether the browser then shows its dialog is its own choice; it is recorded, not
asserted.

**History cache.** `history` and `slot-cas` drive the rules with `pagehide` and `pageshow`
events in both engines. `history` and the six `back-` checks then go through a real Back.
Playwright starts Chromium with its back-forward cache off, and its headless shell has
none, so the checks run the full Chromium in the new headless mode with that flag left
out. There the restore is required: a check fails if `pageshow.persisted` was not true for
the page it went back to. `back-load` and `back-unstored` are the opposite: they fail
if the page did come from the cache. Playwright's WebKit build loads the page again
instead, so there the real run is not counted, and the check prints which it saw.

**The control.** `--stub` serves an empty `sync.js`. In both runs each check first adds a
comment online and asserts that it is saved with no script error. Each check then names the
one outbox assertion that must fail in the stub; `--check-stub` requires exactly that
`OUTBOX-FAIL <browser> <width> <check> <assertion>` line for every check, and no other.
`editor-fix` and `empty-hub` name none: they must pass, and `--check-stub` requires their
`ok` lines in each browser at each width, takes no other `ok` line, and takes no `ERROR`
or `Traceback` line. Each browser's run prints `OUTBOX-DONE <browser>` as its last act,
after Playwright has shut down; `--check-stub` requires one for each browser, so a run
that stopped part of the way, or after its last check, does not pass.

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
| A refused add sent again by itself | `refusal` |
| A Retry that cannot clear the refusal says nothing | `refusal` |
| A discard taken as done when storage cannot say | `discard-unsure` |
| A pause that cannot be read ignored | `pause-faults` |
| A pause held in memory dropped when storage is reread | `pause-faults` |
| A draft slot written without comparing it | `slot-cas` |
| A slot taken as seen though its compare could not read it | `one-read-fails` |
| A redrawn editor not given its caret back | `retry-caret` |
| A settled add's redraw moves the caret | `redraw-caret` |
| A deleted add's redraw moves the caret | `redraw-caret` |
| A later page's settlement moves the caret | `redraw-caret` |
| A retry with no health probe first | `backoff` |
| A retry every second | `backoff` |
| A page with no hub id queues | `empty-hub` |
| An add that throws ends the pass | `reply-fuzz` |
| The adds behind a wrong-hub refusal still sent | `pause-backlog` |

`--mutations` serves `sync.js` with each of these in turn and requires its check to fail in
both browsers.

**The fault sweep.** `.github/scripts/outbox_sweep.py` is builder testing: it is run by
hand, not in CI. It puts one fault at a time at every storage call `sync.js` makes and in
every field of a hub's reply, in each of 14 flows: an add, a refusal and its Retry, a
retry, a held reply that settles, an add deleted elsewhere, Discard, the pause, Retry
now, a draft written, a draft discarded, an editor and a popup cancelled, a page back
from the history cache behind a later page, and a reload.

- **Storage faults,** each by the kind of key (`q`, `e`, `pause`, `draft`, `pop`, `ed`,
  `lost`): `getItem` throws or answers a number; `setItem` throws or does nothing;
  `removeItem` throws or does nothing; the listing of keys throws, or answers `null` or
  numbers. That is 45 faults in 14 flows, 630 cases.
- **Reply faults:** in the seven flows that turn on a reply, each of `id`, `ok`, `deleted`
  and `error` is set to a value of every other JSON type, or left out: 287 cases.

The fault is on for the step the flow is named after. Then the hub answers again, the
reviewer presses Retry now or a note's Retry where it is offered, and the page is loaded
again. Each time: nothing was sent under a second `cid` and the hub stored no add twice;
no add is gone without a note or a card that shows it; no draft slot a later page wrote
was written over; no discard, clear or cancel the page showed as done is still in
storage; the selection in an open editor did not move; every add that can be sent was;
stored text is shown again; and no error escaped the page's script.

With the fixes of findings 34 to 37 in, all 917 cases hold in Chromium and in WebKit, at
1,280 px. A fault is on for one step, and many flows do not touch every kind of key in
that step: the page's script reached the storage fault in 142 of the 630 storage cases
in each browser. The rest ran the flow with the fault armed and unused.

`--lies` runs 210 more cases of three kinds that are neither a failure nor a wrong type:
`getItem` answers `null` for a key that is there, or a string that is not the one
stored, and the listing leaves out keys that are there. These are not expected to hold,
and 11 do not, in each browser: a listing that leaves out a queued add drops its note from
the page until the next load (four cases) or drops the pause from the page's memory
(one); a slot that reads as empty or as another string when the page loads is then
written over (four) or removed (two). Limits says why.

Python: `test_css_and_js_stay_within_their_budget` lists `sync.js` at 16,000 B, the page
script test covers both files, a new test checks that only saving pages carry the tag,
another that `sync.js` names no storage shared between tabs and no key outside `2:`, and
the editor fix has a browser check of its own that passes with `sync.js` empty. Three
more cover the hub id: a stored id that is empty or not an id is replaced, a new one that
is emptied in turn is made once more and no further, and a note or cut request with an
empty `hub` value gets the 409 while one with no `hub` field is taken.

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
- **A page restored from history behind a later page is not loaded again while anything is
  held in memory only.** It then still shows its older text. It cannot write it: what is
  typed there goes to the fallback card, and the slot keeps the later page's text. The
  card's record carries no quote of its passage.
- **A draft slot that a later page changed stays closed to the older page** until that
  page is loaded again, even if the later page's text is then removed.
- **A slot that could not be read when the page loaded** is not shown, and is taken as a
  later page's once it can be read: text typed on that page goes to the fallback card.
- **A save that closes the last editor while its slot cannot be removed** shows the saved
  text in a fallback card, as a failed Cancel does, until Dismiss can remove it.
- **A page with no hub id** has no outbox and keeps no drafts. No hub serves one.
- **A request with no `hub` field** is taken by any hub that accepts its cookie or token,
  as on main: scripts send none. `/submit` also still takes an empty `hub` value, as on
  main; no page of a hub that has an id sends one.
- **A wrong-hub pause that the browser could not store** holds for the open page only.
  Each reload sends one stored add once more, which the other hub refuses, before the
  pause holds again.
- **Retry now cannot end a pause whose key the browser will not remove.** Nothing is sent,
  and the banner says so.
- **A removal whose read-back fails is reported as not done, even if the key did go.** The
  note, card or pause stays on screen with the reason. At the page's next reread of
  storage the key is missing, which reads as a later page's removal: the note or card
  then leaves, as the reviewer asked, and a pause ends, as Retry now asked.
- **A removal that fails is not tried again by itself.** The reviewer presses Discard,
  Dismiss or a refused note's Retry again; an add the hub saved is cleared at the next
  load.
- **With no storage at all**, nothing survives a reload; the banner and the prompts say so.
- **A storage that answers wrongly without failing** cannot be told from a later page of
  the tab. If it says a key is not there while it is, the page takes the key as removed
  by a later page: a queued note leaves the page until the next load, when it is back
  and is sent. If it answers another string for a slot when the page loads, the page
  takes that as what is stored, and its next write or removal replaces the slot. No
  browser is known to do either.
- **A waiting note says only "waiting for the hub".** Why the queue is waiting is in the
  banner, once, not on each note.
- **Retry on one note** does not end a wrong-hub pause; only **Retry now** does.
