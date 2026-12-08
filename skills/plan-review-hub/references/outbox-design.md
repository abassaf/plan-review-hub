# The outbox and drafts (plan 05b): design

Status: for review; no product code yet. Targets are WebKit 26 and current Chromium on a
plain-HTTP LAN origin, so no secure-context API is used.

## Shape

`assets/sync.js` (under 7,000 B, `defer`, after `hub.js`) loads only on pages that save: plan,
audit and research pages. It uses `hub.js`'s top-level helpers, and `hub.js` hands it each new
note instead of sending it. The index, style guide and 404 get no tag and no new markup.

Four rules keep it small. Each one removes a class of PR #17's findings.

1. **Only adds are queued:** a comment or a cut (and a citation once #35 lands). Edits,
   removals, undo and the review are sent once and show only when the hub has them, as on
   main. No queued change depends on another, so order and cascades cannot go wrong.
2. **A queued change's key is written once.** Its only later write turns it into a tombstone.
3. **Tabs share storage and nothing else.** Each tab redraws from storage; no outcome travels
   as an event inside one tab.
4. **A tab removes or overwrites only text it is showing.**

## Storage

Every key starts `prh:<hub>:2:`, where `<hub>` is the page's `data-hub`.

| Key (after the prefix) | Where | Value |
|---|---|---|
| `q:<time, 15 digits>-<cid>` | localStorage | The add: `{"u": endpoint, "b": form fields}`. Once saved, the tombstone `ok <time>` |
| `e:<cid>` | localStorage | Why the hub refused it |
| `lock` | localStorage | The sender's lease: `<tab id> <expiry>` |
| `draft:<plan>` | localStorage | `{"v": form values, "base": rev, "t": time}` |
| `u:<page>` | sessionStorage | Popup and editor text, across one reload |

PR #17's branch wrote `prh:<hub>:op:…` and `prh:<hub>:draft:<plan>`, with no version. No code
here names a key outside `prh:<hub>:2:`, so those are never read, sent or deleted: one may hold
the only copy of someone's text, and no released build wrote them. A `2:` record that fails
its shape check (`u` is an add endpoint and `b` an object; `v` is an object) is skipped and
left. A later format takes `3:` and must drain or migrate `2:` first.

## One queued change

| State | In storage | Entered by | Shown as |
|---|---|---|---|
| queued | `q:` holds the add | Add, or Retry | "Saving…", or "Waiting for the hub" while the queue is stopped |
| saved | `q:` holds a tombstone | 200 with `ok` | An ordinary note |
| gone | `q:` removed | 200 with `ok` and `deleted` (saved earlier, deleted since) | Leaves the page; never "saved" |
| refused | `q:` and `e:` | Any other final answer: 400, `ok: false`, 500 `could not save` | "Not saved: *reason*", Retry, Discard |
| discarded | `q:` and `e:` removed | Discard, on the note's own page | Leaves the page |

Three answers stop the queue and leave the key untouched:

- **Unreachable** (no reply, 408, another 5xx): retry after 1, 2, 4, 8, then every 16 s, each
  time once `GET /healthz` answers 200; at once on `online`, on return to the tab and on
  **Retry now**.
- **Signed out** (401): the head is sent again every 16 s, as public `/healthz` cannot show
  that the cookie is back.
- **Another hub** (409 with no `rev`): nothing is sent again until **Retry now** or a page
  load, so a note's text does not keep going to a hub that is not its own.

"Sending" is never written: a tab that dies mid-send leaves the change queued, and the hub
applies the resend once. After a reply, a tab acts only if the key still holds the add.

## Which tab sends

A **lease key** in localStorage, with `storage` events as the wake-up. Web Locks would be
exact, but `navigator.locks` exists only in secure contexts and the hub's usual address is
`http://<LAN address>`; a second path for HTTPS would leave the common one untested.
`BroadcastChannel` adds nothing that `storage` events lack.

- Before each send a tab reads `lock`. Another tab's unexpired lease means it does not send.
- Otherwise it writes its own (30 s, longer than the 20 s request timeout) and looks again
  150 ms later. It sends only if the lease is still its own, so of two tabs that take a free
  lease together, the later write wins and the other stands down.
- The holder renews before each send, sends the queue in key order for every page of the
  hub, and removes the lease when it stops or on `pagehide`. A frozen or closed holder's lease
  runs out.
- Other tabs redraw on `storage`, `pageshow`, return to the tab and their own retry timer, so
  a missed event costs time only.

A lease is not atomic. Two tabs can send the same change if their writes cross for longer
than 150 ms; the client id makes the hub apply it once, and each tab then finds the key
settled. **Nothing rests on the lease but economy.** If the lease write is refused the tab
sends without one: with no storage its queue is in memory, where no other tab sees it.

## Tombstones

Saving replaces the add with `ok <time>` under the same key. The value is shorter, so a full
store has room for it. Discard and "gone" remove the key.

- **Never resent:** the sender reads the key just before each send and sends only an add.
- **Never resurrected:** no path writes an add except its creation (rule 2). Retry removes
  only `e:<cid>`.
- **Never misreported:** a tab holding an unsaved note reads its key: an add means waiting, a
  tombstone means saved, and no key means it is not on the hub, so the note leaves the page.

Tombstones older than a day are removed at page load. A page replays queued adds for itself
at load only.

## Drafts

**The review is never queued** (decided at 17cdc77): `/submit` is sent once, with every
control disabled until the reply. Its draft is what survives.

- **Written** on each `input` or `change` in the form, and at submit: `v` is the form,
  `base` the `rev` of the saved review this page showed (or of this tab's last successful
  submit). A form equal to the saved review removes the draft. A 409 does not change `base`.
- **Restored** at load:
  - equal to what the page shows: removed silently;
  - `base` equals the page's `rev`: filled in, "Unsent draft restored" with **Discard draft**;
  - otherwise the saved review changed since the draft was written (a 409, then a reload).
    The page shows the saved review, the form is disabled, and the reviewer chooses **Show my
    draft** (the button becomes "Replace the saved review") or **Discard draft**.
  - Text for a decision the plan no longer has moves to the general notes.
- **Cleared** by a 200, only if the stored draft equals what was sent. The receipt
  describes what was sent, and "✓ Saved" goes at the first edit after it. Discard draft
  removes the stored draft only if it equals the form (rule 4), then reloads.
- **Two tabs on one plan** share the key; the last to type writes it. A tab whose text is no
  longer the stored draft asks before leaving.

**Popup and editor text** goes to `u:<page>` on `pagehide` and is restored and removed at the
next load: the popup reopens on its passage, and an editor reopens with its text.

The "plan updated" toast's **Reload** keeps scroll position (as now), queued notes, the form
draft and popup text, with no prompt.

## No storage

When `setItem` throws (refused or full), the value stays in the tab's memory: #17's
behaviour. The queue still sends and retries. The banner adds "Not saved on this device: keep
this tab open", and no message says anything is kept.

Leaving asks first only when storage does not hold what the tab shows: something is in
memory; the form differs from the saved review and from the stored draft; popup or editor
text exists and sessionStorage is refused; or changes wait for another hub.

## What the reviewer sees

The banner is a `role=status` card in the existing toast stack, above the tab bar, so it
needs no new layout. It counts every page of the hub and links to a refused note's page.

| Condition | Banner |
|---|---|
| Unreachable | Offline · 2 changes waiting · **Retry now** |
| Signed out | Sign in again with the hub link · 2 changes waiting · **Retry now** |
| Another hub | 2 changes not sent: this page is from a different hub. They stay in this browser · **Retry now** |
| Refused | 1 change not saved |
| In memory | … · Not saved on this device: keep this tab open |

In the notes tray a waiting note is dashed with **Discard**; a refused one is red with "Not
saved: *reason*", **Retry** and **Discard**, as on main. The toast's small print reads
"Reload keeps your scroll position and drafts." unless something cannot be kept.

At 360 px the stack is at most the viewport less 32 px and wraps. The checks assert no
sideways scroll, the card inside the viewport and clear of the tab bar, and every button
reachable.

## The server contract (already on main; no change needed)

| Relied on | Where |
|---|---|
| An add with a `cid` is applied once; a retry returns the same record, with `deleted: true` if it was deleted since | `append_annotation`, `_append_removed_event` |
| Pages carry the hub id; a save for another hub gets 409 with no `rev` | `data-hub`, `OTHER_HUB` |
| `/submit` takes `rev`; a stale one gets 409 with the stored `rev` | `save_feedback` |
| `GET /healthz` is public and answers 200 | `do_GET` |
| 401 when signed out, 408 for a cut-off body, 500 `could not save` | `_post` |

## Findings

Rows 1 to 7 are Sol's outbox and draft blockers on 17cdc77; the rest are from earlier cycles.
Checks are browser checks unless marked (py).

| # | Finding | Answered by | Check |
|---|---|---|---|
| 1 | A tombstone retry handled in another tab shows "✓ Saved"; the first tab keeps the deleted note | Rule 3; "gone" removes the key, and no key means the note leaves every tab | `gone-elsewhere` |
| 2 | Tombstone cleanup drops an unrelated queued edit with the same id on another plan | Rule 1: no queued edits and no cascade; changes are matched by `cid` only | `two-tabs` |
| 3 | A stale Discard draft erases another tab's newer draft | Rule 4 | `stale-discard` |
| 4 | A memory-only draft is reported as kept, and a reload loses it | No message claims it; the banner and the leave prompt | `no-storage` |
| 5 | Reload after a 409 overlays the draft and hides the newer review | `base`, and the choice before the form is usable | `submit-409` |
| 6 | An earlier build's review ops are replayed as form data; Discard deletes the only copy | The `2:` prefix; adds only; old keys untouched | `old-keys` |
| 7 | "✓ Saved" beside form text edited after the send | Controls disabled in flight; cleared only if equal; gone at the next edit | `receipt-edit` |
| 8 | The queue reaches the wrong hub | Keys under the hub id; 409 stops the queue | `other-hub` |
| 9 | Tabs overwrite each other's queue | One write-once key per change | `two-tabs` |
| 10 | A refused edit shows as saved | Rule 1: an edit is never queued, and shows only once the hub has it | `offline-two` (an edit made while the banner shows says "Not saved" and the count stays at 2) |
| 11 | A review is lost to another tab; a receipt is adopted from another tab | Reviews are never queued; a form takes `rev` only from its own reply | `submit-409` |
| 12 | A duplicated tab copies the tab id | No tab id is stored; `u:<page>` lives across one reload | `reload-keeps` |
| 13 | Popup text is lost on navigation | `u:<page>` | `reload-keeps` |

The bar's other checks: `offline-two` (the acceptance test), `lost-reply` (a dropped reply
saves once), `one-sender` (a second tab's add waits while the first tab's request is in
flight), `discard-other-tab`, `overwritten-draft` and `signed-out`. They run in
`.github/scripts/outbox_smoke.py` in Chromium and WebKit at 360 and 1,280 px. `--stub`
serves an empty `sync.js`, and `--check-stub` requires every check's `OUTBOX-FAIL` line.

| Mutation | Caught by |
|---|---|
| The lease is always granted | `one-sender` |
| Saving removes the key and leaves no tombstone | `two-tabs` (each tab still shows its 20 notes as saved) |
| `2:` dropped from the prefix | `old-keys` (the seeded draft key is overwritten) |
| A new client id for each attempt | `lost-reply` |

Python: `test_css_and_js_stay_within_their_budget` lists `sync.js` under 7,000 B, the page
script test covers both files, and a new test checks that only saving pages carry the tag.

## Limits, and decisions to confirm

- **Adds only (rule 1).** An edit or removal made offline says "Not saved: the hub is
  unreachable" and is retried by hand, as on main.
- **Discard cannot recall a request already sent**, as on main. If the hub stored it, the
  note is there at the next load and Remove deletes it.
- **A change the hub never answers** holds those behind it until it is discarded.
- **One draft per plan and browser.** A browser can evict site storage; Safari can after
  seven days without a visit.
- **The banner is a card in the toast stack**, not a bar under the top bar: `hub.css` has
  191 B left.
- **7,000 B is tight.** If it does not fit, editor-text restore goes first, then the link to
  another page's refused note.
