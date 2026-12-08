# The outbox and drafts (plan 05b): design

Status: revision 2, for review; no product code yet. Revision 1 shared a queue and a draft
slot between tabs. Sol's design check blocked both, and the conductor decided to drop
cross-tab state: **everything here is per tab.** Targets are WebKit 26 and current Chromium
on a plain-HTTP LAN origin, so no secure-context API is used.

## Shape

`assets/sync.js` (target 7,000 B, the conductor's cap 8,000 B) loads with `defer` after
`hub.js`, only on pages that save: plan, audit and research pages. The index, style guide and
404 get no tag and no new markup.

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
| `draft:<plan>` | `{"v": form values, "base": rev, "t": time}` | On a saved submit, when the form equals the saved review, or on Discard |
| `pop:<page>` | The popup's passage and text | When the popup closes or its note is added |
| `ed:<page>` | Open editors' text, by note id | When each editor closes |

- **Every access is guarded**, reads as well as writes. Each write is read back. If the
  value is not there, it stays in memory only, the banner says so at once, and leaving and
  the toast's Reload warn first (see "Leaving").
- **A stored add is checked before it is used:** `u` is an add endpoint, `b.cid` is 24 hex
  digits and matches the key, `b.hub` is this hub, `b.page` is a string, and a cut's `b.id`
  is `r_` plus the `cid`. One that fails is not sent and not removed.
- **PR #17's keys** are unversioned and in localStorage (`prh:<hub>:op:…`,
  `prh:<hub>:draft:<plan>`). `sync.js` never touches localStorage, and in sessionStorage it
  reads only keys under `2:`. A later format takes `3:` and must drain or migrate `2:`.

## One queued add

| State | Entered by | Shown as |
|---|---|---|
| queued | Add, or Retry | "Saving…" while its request is in flight; otherwise "Not saved: *why*" with Retry and Discard |
| saved | The hub's success reply, or the note's id in the page's annotation list | An ordinary note |
| gone | `deleted: true` (saved by an earlier try, deleted since) | Leaves the page; never "saved" |
| discarded | Discard on a note with no request in flight | Leaves the page |

Saved, gone and discarded are final, and the entry is removed from sessionStorage and
memory at once. **Settlement only moves up:** queued, then saved, then gone or discarded.
`deleted` moves a saved note to gone. Nothing moves a gone or discarded note back: the page
remembers those ids, drops them from an annotation list that arrives later, and ignores a
reply for an entry that is no longer queued.

Replies are read in this order, with main's shapes for each endpoint:

| Reply | Meaning |
|---|---|
| 200, JSON, `deleted: true` | gone (checked first, for both endpoints) |
| 200, JSON, comment: `ok: true` and `id` is `fb_<cid>`; cut: `id` is the cut's id (it has no `ok`) | saved |
| 400 or 404, or 200 with `ok: false`, with an `error` | refused: stays queued, not retried until Retry |
| 401 | signed out: stays queued |
| 409 with no `rev` | another hub: stays queued |
| Anything else: no reply, a timeout, 408, any 5xx (a 500 can follow the write), a 200 that is not JSON or has neither shape | unknown: stays queued |

Only one request for an add is in flight at a time, and a request that times out is
aborted, so its reply cannot arrive later.

## When the tab sends

A pass sends the queued adds one at a time, oldest first, starting after the add that ended
the previous pass, so one add that never gets an answer cannot hold the rest. A reply of
"unknown" from the hub skips that add for the pass; no reply at all ends the pass.

- **At once** when an add is made, at page load, on `pageshow`, when the tab becomes visible,
  on `online`, and on **Retry** or **Retry now**.
- **Unreachable or unknown:** a timer of 1, 2, 4, 8, then 16 s for as long as anything is
  queued. When it fires, `GET /healthz` must answer 200 before a pass starts.
- **Signed out:** the oldest add is sent again every 16 s, with no `/healthz` check, since
  that route is public and stays 200 when a token is rotated.
- **Another hub:** nothing is sent again until Retry now.

A page restored from the back-forward cache reloads in place (keeping scroll) and starts
again from sessionStorage, unless it holds text only in memory.

**The wrong-hub guarantee covers writes, not delivery.** A hub with another id refuses to
store the add. The request, with the note's text, still reaches whatever answers at that
address, as every save on main does. After that 409 the tab does not send it again by
itself. At load, queued adds in this tab for a different hub id are listed in the fallback
card (below), not sent.

## Drafts

**The review is never queued** (decided at 17cdc77): `/submit` is sent once, with every
control disabled until the reply.

- **Written** to `draft:<plan>` on each `input` and `change` in the form and at submit,
  whenever the form differs from the saved review. `base` is the `rev` of the saved review
  the text was written against. It is set when the draft is first written and **changes
  only when a submit succeeds**: not on a 409, a reload or Show my draft.
- **At load:**
  - a draft equal to what the page shows is removed;
  - `base` equals the page's `rev`: it is filled in, with "Unsent draft from 14:02
    restored" and **Discard draft**;
  - otherwise the saved review changed after the draft was written. The page shows the
    saved review with the form disabled, and says "You have an unsent draft from 14:02,
    written before the review shown here was saved", with **Show my draft** and **Discard
    the draft from 14:02**.
- **Show my draft** fills the form and renames the button "Replace the saved review". The
  submit sends the `rev` this page showed. If someone saved again in between, the hub
  answers 409 and main's conflict message shows; nothing is overwritten and the draft stays.
  A reload before a successful submit shows the choice again.
- **Discard** removes the draft it names, only if the slot still holds that one.
- **A saved submit** removes the draft. "✓ Saved" goes at the first edit after it.
- Text for a decision the plan no longer has moves to the general notes.

**Popup and editor text** is written to `pop:<page>` and `ed:<page>` at each keystroke and
whenever a popup or editor opens or closes. At load the popup reopens on its passage and each
editor reopens on its note, and the slot goes on mirroring it. If the passage or the note is
gone, the text is shown in a **fallback card** in the toast stack: the text in a read-only
box that can be selected and copied, and **Dismiss**. The slot is kept until Dismiss.

A queued cut or comment whose passage changed is drawn as main draws a saved one: by its
offsets, else by its quote, else with no highlight. Its quote always shows in the tray.

## Leaving

`hub.js`'s leave prompt is unchanged: it asks while the form differs from the saved review,
the popup holds text, an editor is open or an add is unsaved. `sync.js` adds "an add is
queued". A browser cannot tell a reload from a close, so both ask.

The "plan updated" toast's **Reload** is the exception. It reads every slot back first. If
each holds exactly what the tab shows, it reloads with no prompt, and the queue, the drafts
and the scroll position return. If any does not, it does not reload: the toast says "Not
reloaded: something you typed is held only in this tab. Send or copy it first."

## What the reviewer sees

The banner is a `role=status` card in the toast stack, above the tab bar. `sync.js` makes
the stack on audit and research pages, where `hub.js` does not.

| Condition | Banner |
|---|---|
| Unreachable | Offline · 2 changes waiting · **Retry now** |
| The hub answered but could not save | 2 changes waiting: the hub could not write them · **Retry now** |
| Signed out | Sign in again with the hub link · 2 changes waiting · **Retry now** |
| Another hub | 2 changes not sent: this page is from a different hub. They stay in this tab · **Retry now** |
| Refused | 1 change not saved |
| In memory only | … · Not saved on this device: keep this tab open |

The count is this tab's queue, for every page of the hub; an add made on another page links
to it. At 360 px the stack is at most the viewport less 32 px and wraps. The checks assert no
sideways scroll, each card inside the viewport and clear of the tab bar, and every button
reachable.

## How it fits `hub.js`

`sync.js` runs after `hub.js` and uses its top-level names: `newId`, `timed`, `send`, `post`,
`problem`, `el`, `btn`, `notes`, `highlight`, `forget`, `render`, `sheet`, `under` and
`reload`. It replaces `sendAdd` (so Retry reaches the queue) and wraps `forget` (so Discard
drops the entry), and `render`, `hidePop` and `evaluateSelection` (so the popup and editor
slots follow every open and close). A waiting add uses main's `failed` look, so the tray
needs no change.

`hub.js` changes in three places: `say`, `values` and `saved` become `var`; the submit
handler returns its promise, resolved with why it failed; and the annotation load keeps its
promise in `loaded`. That is about +30 B of code and +60 B of comments, and `hub.css` gains
about 30 B for the gap between cards: roughly 120 of the 191 B free. With `sync.js` empty,
`hub.js` behaves as main does.

## The server contract (already on main; no change needed)

| Relied on | Where |
|---|---|
| An add with a `cid` is applied once; a retry returns the same record, with `deleted: true` if it was deleted since | `append_annotation`, `_append_removed_event`, `GONE_ADD` |
| Pages carry the hub id; a save for another hub gets 409 with no `rev` | `data-hub`, `OTHER_HUB` |
| `/submit` takes `rev`; a stale one gets 409 with the stored `rev` | `save_feedback` |
| `GET /healthz` is public and answers 200 | `do_GET` |
| 401 when signed out, 408 for a cut-off body, 500 `could not save` | `_post` |

## Findings

Rows 1 to 7 are Sol's blockers on 17cdc77; 8 to 13 are from earlier cycles. Sol's design
check left 1, 3, 4, 8, 11 and 13 open.

| # | Finding | Answered by | Check |
|---|---|---|---|
| 1 | A deleted add is shown as saved | No second sender; `deleted` is read first and beats saved; a late list or reply cannot reverse gone | `reply-shapes`, `stale-list` |
| 2 | Cleanup drops an unrelated queued edit on another plan | No queued edits; a settlement removes one entry, by `cid` | `reply-shapes` (an add queued on another page is still saved) |
| 3 | A stale Discard erases another tab's draft | No shared slot; Discard names its draft and removes only that one | `two-tab-drafts`, `submit-409` |
| 4 | Memory-only text is reported as kept | Written and read back at each keystroke; banner at once; Reload does not reload | `stash-fails`, `no-storage` |
| 5 | Reload after a 409 overlays the draft and hides the newer review | `base` kept until a submit succeeds; the choice | `submit-409` |
| 6 | An earlier build's ops are replayed; Discard deletes the only copy | localStorage untouched; the `2:` prefix; the entry check | `old-keys` |
| 7 | "✓ Saved" beside text edited after the send | Controls disabled in flight; gone at the next edit | `receipt-edit` |
| 8 | The queue reaches the wrong hub | Stated as a write guarantee; no resend after the 409 | `other-hub` |
| 9 | Tabs overwrite each other's queue | No shared queue | `two-tabs` |
| 10 | A refused edit shows as saved | Rule 1 | `offline-two` |
| 11 | A review draft is lost to another tab | A slot per tab | `two-tab-drafts` |
| 12 | A duplicated tab copies the tab id | No tab id; a copy resends under the same `cid` | `duplicate-tab` |
| 13 | Popup text is lost when its passage is removed | The slot is kept until the text shows; the fallback card | `missing-target` |

## Checks

`.github/scripts/outbox_smoke.py` runs each check in Chromium and WebKit at 360 and
1,280 px, through a gate that can hold a request, hold, drop or replace a reply, and count
requests by `cid`.

| Check | What it proves |
|---|---|
| `offline-two` | The hub process is stopped. Two comments give "Offline · 2 changes waiting", and an edit says "Not saved" with the count still 2. Restarted: each is saved once, with no reload |
| `reply-shapes` | A queued cut settles on `200` with an `id` and no `ok`. A cut and a comment whose first try was stored and then deleted settle as gone, and never show as saved |
| `lost-reply` | A reply dropped after the write: the retry carries the same `cid`, and one record exists |
| `unknown-reply` | A 500 after the write and a truncated 200 leave the add queued; it is saved once |
| `closed-after-commit` | The tab reloads after the hub stored the add and before the reply: restored, saved once |
| `stale-list` | The first annotation list is held until an add has settled as gone: the note does not return |
| `discard` | A note with a request in flight offers no Discard. A waiting note discarded is never sent again |
| `two-tabs` | Two tabs each queue 20 offline: 40 records, each once |
| `duplicate-tab` | A copied tab resends the same `cid`s: one record each |
| `submit-409` | A real 409 keeps the draft. Reload shows the saved review and the choice. Show my draft, then another reviewer's save: 409 again, nothing overwritten. Discard removes the named draft |
| `two-tab-drafts` | Two tabs on one plan each keep their own draft through a reload and a Discard in the other |
| `reload-keeps` | A reload and the toast's Reload keep the form draft, popup text, editor text, queued notes and scroll |
| `missing-target` | Popup text whose passage is gone, and editor text whose note is gone, show in the fallback card and stay stored until Dismiss |
| `receipt-edit` | "✓ Saved" describes what was sent and goes at the next edit |
| `stash-fails` | One failed slot write: the banner at once, Reload does not reload, leaving asks |
| `no-storage` | Every read and write throws: the queue runs from memory, and each add is saved once |
| `signed-out` | The token is rotated while `/healthz` stays 200: the banner, a spaced retry, saved once after sign-in |
| `other-hub` | Another hub with the same accepted cookie: 409, nothing stored, one request only, saved once on the first hub after Retry now |
| `old-keys` | #17's localStorage keys and a sessionStorage add outside `2:` are not sent, changed or shown |
| `bad-entry` | A `2:` entry naming `/submit`, or with a `cid` that does not match its key, is not sent or removed |

**The control.** `--stub` serves an empty `sync.js`. In both runs each check first asserts
that `hub.js` works (the page loads, a comment can be added and shows in the tray) with no
script error. Each check then names the one assertion that must fail in the stub;
`--check-stub` requires exactly that `OUTBOX-FAIL <browser> <width> <check> <assertion>`
line for every check, and no other.

**Mutations.** The brief named the lock and the tombstone; neither exists now, so the
settlement rules take their place.

| Mutation | Caught by |
|---|---|
| A new `cid` for each attempt | `lost-reply` |
| `deleted` read after success | `reply-shapes` |
| A later list or reply may reverse gone | `stale-list` |
| `2:` dropped from the prefix | `old-keys` |
| The entry check removed | `bad-entry` |

Python: `test_css_and_js_stay_within_their_budget` lists `sync.js` with its own limit, the
page script test covers both files, and a new test checks that only saving pages carry the
tag.

## Limits

- **A closed tab's queue and drafts are gone**, after the leave prompt. Leave prompts are
  best effort: a browser may not show one, and iOS often does not.
- **A duplicated tab** gets its own copy of the session text. Its drafts are sent only when
  the reviewer submits them there. Its queued adds are resent under the same `cid`s, so the
  hub applies each once.
- **Storage is per origin:** a change of host or port strands the tab's queue and drafts.
- **Applying an add once** depends on the page's logs being kept with the hub id. A hub
  that keeps its id but loses a log stores a resent add again.
- **Discard cannot recall a request already sent.** If an earlier try was stored, the note
  is there at the next load, and Remove deletes it.
- **On a page with no notes** (the index), the tab's queue waits; it resumes on the next
  plan page.
- **With no storage at all**, nothing survives a reload; the banner and the prompts say so.
