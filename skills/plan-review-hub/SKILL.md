---
name: plan-review-hub
description: >
  Serve a set of work plans as a styled LAN hub so a human reviewer can approve,
  decide, and give structured feedback on each one, then dispatch each approved
  plan to its own isolated git-worktree implementation agent and track progress
  live. Use this skill in Codex, Claude Code, or another local coding-agent
  workflow when the user wants to plan multi-step work, review proposals via a
  browser, approve individual plans, and have each plan implemented in isolation
  before merging.
---

# plan-review-hub - workflow instructions

This skill packages a complete plan → review → approve → dispatch → track cycle.
Follow the numbered steps in order. All paths are relative to the project root unless stated.

---

## 1. Generate plans from a brief

When the user gives you a brief (a problem to solve, a set of features to build, or an
existing set of changes):

**From a brief:**
1. Break the work into discrete, independently implementable plans (typically 2–6).
2. For each plan, create a folder under `plans/<id>/` (or the configured `--plans` path):
   - `plan.json` — metadata + decision questions (see `docs/plan-format.md` for the schema)
   - `proposal.md` — what the plan does, why, and what changes
   - `tasks.md` — a Markdown checklist (`- [ ]` / `- [x]`) broken into phases
3. Use clear, URL-safe IDs (`api-versioning`, `dark-mode`, `rate-limiting`).
4. Keep plans independent where possible; note explicit dependencies in `proposal.md`.
5. Populate `decisions` in `plan.json` for any fork-in-the-road choices the reviewer must make.
6. If a decision is about **what the UI looks like**, attach a mockup to each option so the
   reviewer compares designs instead of descriptions — see §8.
7. An inline SVG figure in a plan document (`<svg>` or `<figure>`) must be on a single line.

**From OpenSpec changes (auto-detected):**
If `openspec/changes/` exists and no `plans/` directory is present, the hub auto-detects
it (source `auto` only runs the openspec loader when the generic loader finds nothing).

**Warning — `plan.json` + OpenSpec docs can go blank:** the openspec loader auto-fills
`docs` from `proposal.md` / `design.md` / `tasks.md`. The generic loader does **not** —
it renders only what `plan.json` lists under `docs`, and with no `docs` field the plan
page shows progress + feedback form but **zero documents** (no error). That happens when:

- you pass `--plans <repo>/openspec/changes` (forces generic mode on those folders), or
- a change dir has `plan.json` and is loaded via generic (e.g. non-empty `plans/` wins in `auto`)

When enriching an OpenSpec change with `plan.json`, **always include an explicit `docs`
list** (paths relative to the change dir; subdirs like `specs/<name>/spec.md` are fine):

```json
{
  "id": "my-change",
  "title": "My change",
  "docs": ["proposal.md", "design.md", "tasks.md", "specs/foo/spec.md"],
  "decisions": []
}
```

Prefer leaving `--plans` at the default and letting `auto`/`openspec` load
`openspec/changes/`. See `examples/openspec-note.md` for details.

---

## 2. Serve the hub

Start the hub with `scripts/hubctl.py`. It runs the server under launchd (macOS) or
`systemd-run --user` (Linux), or as its own detached process where neither works, so the
hub outlives the agent session. On Windows, run `serve.py` directly (below). It needs
Python 3.9 or newer and nothing else. Without running git, `start` creates
`<state>/.gitignore`, readable by you, with `/token`, `/token.for` and `/token.tmp-*`
when there isn't one; while those lines end it, git ignores the token files. It never
changes one that is already there. If it warns, it couldn't confirm the lines are there:
until you add the lines the warning names, the token files may be offered to git. In a
git repository, still add the state folder to the project's `.gitignore`, for its
feedback and logs. A token that was committed before stays tracked: untrack it with
`git rm --cached --ignore-unmatch -- <state>/token <state>/token.for`, check that
`git ls-files -- <state>/token <state>/token.for` prints nothing, then rotate it
(`references/remote-review.md`). Use absolute paths:

```bash
HUBCTL=/abs/path/to/skills/plan-review-hub/scripts/hubctl.py
STATE=/abs/path/to/project/.planning-hub

python3 "$HUBCTL" start --plans /abs/path/to/project/plans --state "$STATE" --port 8770
python3 "$HUBCTL" status --state "$STATE"   # must report "health:     ok"
python3 "$HUBCTL" url --state "$STATE"      # give the reviewer this link
```

- `start` creates a token (`<state>/token`, mode 0600; it never appears in process
  arguments) and listens on all interfaces, so LAN and phone review work. With
  `--no-token` it listens on `127.0.0.1` by default.
- The address comes from `--host` and `--port`, then `PLAN_HUB_HOST` and `PLAN_HUB_PORT`,
  then the config file, then those defaults (port 8770): the order `serve.py` uses. So
  with `--no-token`, a `host` set in `PLAN_HUB_HOST` or the config file still applies:
  anyone who can reach that address can then use the hub with no token.
- The links from `url` carry the token, so treat them as passwords and send them
  privately. The first visit stores a cookie and redirects to the address without the
  token. A reviewer who taps the link inside another web page may see "401"; the
  **Continue to the hub** link on that page signs them in.
- The hub runs until `stop`, logout or reboot. `start --persist` also brings it back after
  a reboot (`stop --persist` removes that). On Linux, `loginctl enable-linger` keeps it
  running after logout.
- `restart` and `logs [-f]` take the same `--state`.
- For review away from the LAN, follow `references/remote-review.md`. Never share a bare
  public URL.

The hub reloads plan data on every request, so you can edit plans without restarting.

**Smoke-test the annotation save path** (form-encoded bodies only — JSON returns
`400 {"error": "empty feedback"}` and can mislead debugging). `auth` hands curl the token
on stdin, which keeps it out of process arguments:

```bash
auth() { printf 'header = "Cookie: prh_token=%s"\n' "$(cat "$STATE/token")"; }

# add (expect {"ok": true, "id": ...})
auth | curl -s -K - -X POST http://127.0.0.1:8770/anno-feedback-add \
  --data-urlencode 'page=<plan-id>' \
  --data-urlencode 'text=q' \
  --data-urlencode 'comment=smoke'

# remove with the returned id
auth | curl -s -K - -X POST http://127.0.0.1:8770/anno-feedback-remove \
  --data-urlencode 'page=<plan-id>' \
  --data-urlencode 'id=<id-from-add>'
```

**What the reviewer sees.** The index lists the plans with status filters, search and a
"4 of 6 reviewed" bar. A plan page has an outline (documents, headings, read ticks), the
documents, and a review panel with the verdict, the decisions, notes and Submit; on a
phone the panel and the notes open from a bottom bar. `?` lists the keyboard shortcuts.
Light and dark follow the reviewer's system, with a control in the top bar. `/_styleguide`
shows every component in both palettes.

**Troubleshooting**

- Reviewer reports **"Offline"**, **"could not save"** or a dead link: run `hubctl status`.
  If health is not `ok`, read `hubctl logs`, then `hubctl restart`. New comments and cuts
  wait in the reviewer's open tab and send themselves once the hub answers.
- Reviewer sees **401**: send the link from `hubctl url` again.
- Blank plan documents under OpenSpec: see the `plan.json` / `docs` warning in §1 — do not
  point `--plans` at `openspec/changes` unless every change has an explicit `docs` list.

**Running `serve.py` directly** keeps it in the foreground, and it ends with the shell:

```bash
python3 /abs/path/to/skills/plan-review-hub/scripts/serve.py \
  --plans /abs/path/to/project/plans --state /abs/path/to/project/.planning-hub --token auto
```

- `--token auto` keeps a generated token in `<state>/token`; `--token-file PATH` reads one
  from a file. Both keep it out of process arguments, unlike `--token <secret>`.
- Without a token the server listens on `127.0.0.1` only. `--lan` opens it to the network
  without one (it prints a warning); `--host` or `PLAN_HUB_HOST` overrides both.
- `GET /healthz` answers `{"status":"ok"}` to anyone; with the token it adds the version,
  uptime and plan count.

**Config file:** edit `plan-review-hub.config.json` to set permanent defaults.
**Env vars:** `PLAN_HUB_PORT`, `PLAN_HUB_HOST`, `PLAN_HUB_PLANS_DIR`, `PLAN_HUB_SOURCE`,
`PLAN_HUB_THEME`, `PLAN_HUB_STATE_DIR`, `PLAN_HUB_TOKEN`.

For provider-specific notes, see `references/provider-notes.md`.

---

## 3. Collect and interpret feedback

After the reviewer submits feedback via the hub, each plan's feedback is written to
`.planning-hub/feedback/<id>.json`. Read all of them:

```bash
# quick JSON dump of all feedback (while the hub is running; `auth` is defined in §2)
auth | curl -s -K - http://127.0.0.1:8770/feedback | python3 -m json.tool

# or read directly from disk (flat hubs only)
cat .planning-hub/feedback/*.json
```

**Nested hubs:** read reviews only from the `/feedback` export (start the server if it is
stopped), keyed `<sub>/<id>`; `null` means not reviewed. Don't read them from disk: older
files can sit beside current ones and carry stale approvals.

Interpret each file:
- `verdict`: `approve` | `approve_with_changes` | `hold` | `reject`
- `decisions`: map of decision-id → chosen option value
- `decisionNotes`: optional map of decision-id → the reviewer's note on that decision
- `notes`: free-text guidance; apply these instructions to the implementation
- `priority`: ordering hint (e.g. `high`, `1`, `urgent`)
- `assignee`: optional routing hint

For a `#cite=cN` token in Notes or a decision note, read the corresponding
`citations.cN` entry and resolve its anchor in the named document. Apply feedback
to a passage only when the saved snapshot or both clips identify it under the
[citation rules](docs/plan-format.md#citations). For an unresolved citation, use
the saved quote as context and ask the reviewer if the exact location matters.

Plans with `approve` or `approve_with_changes` proceed to dispatch.
For a `kind: "review"` plan, read `/feedback` even in a flat hub. Dispatch an
approval only when its entry has `reviewMatchesCurrent: true`. Otherwise report
that the plan needs re-review and keep it out of dispatch. Use
`reviewRevisionNotice` for the reason when present, or say the approval lacks
commit provenance. See [the review feedback fields](docs/plan-format.md#review-feedback).
Plans with `hold` wait for further discussion.
Plans with `reject` are dropped from the queue.

---

## 4. Dispatch approved plans to worktree implementation agents

For each approved plan, create an isolated git worktree on a new branch and launch,
resume, or manually continue a dedicated implementation agent scoped to that directory.
This keeps the base branch untouched until each plan is explicitly merged.

```bash
# 1. Identify base branch
BASE=$(git symbolic-ref --short HEAD)   # e.g. main

# 2. For each approved plan (replace <branch> from plan.json):
git worktree add ../worktrees/<id> -b <branch>

# 3. Copy the plan into the worktree for the implementation agent's reference
cp -r plans/<id> ../worktrees/<id>/.plan-context/
# (or the agent can read it from the main worktree via relative path)
```

**Dependency setup note:** if the project uses a bundler (Vite, Turbopack, webpack),
do a real `npm install` (or `pnpm install`) inside each worktree rather than symlinking
`node_modules` from the main tree — some bundlers reject symlinked module directories.
For type-check-only or test-only worktrees, a symlink is fine.

**Launch one implementation agent per plan** with a prompt that includes:
- The plan folder (`plans/<id>/`) and feedback file (`.planning-hub/feedback/<id>.json`);
  for a nested plan, `plans/<sub>/plans/<id>/` and its entry from the `/feedback` export
- The reviewer's `decisions`, `decisionNotes` and `notes` from that feedback
- The instruction: implement everything in this worktree; do not touch the base branch
- The rule: **commits must NOT add a `Co-Authored-By` trailer**

Keep one implementation agent per plan. Do not share worktrees between plans.

If the current provider does not expose background agents or delegation tools, keep the
same isolation guarantees by doing the work manually in the relevant worktree. If plans
overlap heavily and the reviewer approves a combined implementation, record that choice in
`.planning-hub/progress.json` before proceeding.

For provider-specific install and dispatch notes, read `references/provider-notes.md` only
when you need Codex or Claude Code details.

---

## 5. Track progress

As each implementation agent completes phases, update `.planning-hub/progress.json`:

```json
{
  "api-versioning": {
    "state":     "in_progress",
    "label":     "In progress",
    "branch":    "feat/api-versioning",
    "done":      ["Version middleware added", "Unit tests pass"],
    "remaining": ["OpenAPI spec update", "Integration tests", "Merge"]
  }
}
```

States: `not_started` | `in_progress` | `done` (extend with project-specific states as
needed, e.g. `planned`, `ready_to_ship`, `blocked` — each mapped to a status badge).
`ready_to_ship` and `blocked` count as in progress and show their `label`, so set it when
you change `state`.

The hub reflects this live — the hub index shows a progress chip per plan, and each plan
page shows a "Completed / Remaining" card. The reviewer can watch progress through the
link from `hubctl url`.

### Keep the hub current — update it after EVERY status change (not just at the end)

The hub is the reviewer's single source of truth, so it must never drift from reality.
**Whenever a plan's real state changes, immediately update its entry on the hub** — treat
this as part of the action, not an afterthought. The hub reads plan and progress files on
every request, so no restart is needed. Update on each of these transitions:

- **approved** → reflect the verdict/decisions the reviewer submitted
- **work started** → flip the plan from its `backlogged`/`planned`/`not_started` state to
  `in_progress` **the moment you begin, before writing code** — not when you finish. This
  applies even when you implement directly in the main repo with no separate worktree (set
  `branch` to e.g. `main (combined local implementation)`). A plan that is being worked on
  must never still read `backlogged` on the hub.
- **dispatched** → `in_progress` with the worktree branch + agent
- **implemented / committed** → record what landed + the commit
- **PR opened / CI green** → e.g. a `ready_to_ship` state with the PR number
- **merged / deployed / shipped** → `done`; if the project separates "open proposals"
  from "past reviews", **move the shipped plan into the past-reviews/completed section**
- **backlogged or deferred** → mark it so, with the reason
- **plan fully fleshed out** (design + spec written) → e.g. a `planned` state

Also surface each plan's **open decisions** on its page (don't leave the decisions block
empty) so the reviewer always has something actionable. After any edit, verify that the index
and the affected plan page render. After a change to the hub's code, also re-run the server's
syntax check and `hubctl restart`.

If you find yourself reporting progress to the user without having updated the hub, that's
the signal you've drifted — update the hub first, then report.

---

## 6. Merge helper

Once one or more plans reach `done` state, suggest a merge order:

1. **Check file overlap** between branches to identify conflicts:
   ```bash
   for branch in feat/plan-a feat/plan-b feat/plan-c; do
     git diff --name-only main..."$branch"
   done
   ```
2. **Suggest an order**: merge plans with no shared files first; flag overlapping branches
   as requiring manual conflict resolution.
3. **Before merging each branch**: run the project's quality gate (tests, lint, type-check).
4. **Merge**: open a PR or merge directly per the project's workflow.
5. **Clean up worktrees** after merge:
   ```bash
   git worktree remove ../worktrees/<id>
   git branch -d <branch>
   ```

Common patterns:
- Plans that touch different layers (API vs UI vs DB) are usually safe to merge in any order.
- Plans that both touch shared config, middleware, or schema files must be merged sequentially;
  merge the simpler one first and rebase the other onto the updated base.

---

## 7. Findings audits (optional visual report)

A **findings audit** is a sibling artefact to a plan. A plan answers *what should we build?*;
an audit answers *where does this problem already exist, what does the fix look like, and
which instances are done?* It renders cross-file code findings — the same bug, anti-pattern,
deprecated call, or risky idiom repeated across many files — as before/after diffs with a
status badge per finding, headline stat cards, and a "why this is a bug" box. The hub serves
it at `/audit/<id>` using the active theme.

**Create an audit when** a scan/search has turned up the same shape in **3+ files**, when the
reviewer asks for "an overview of where this pattern appears" or "an audit report", or when a
set of before/after fixes is clearer visually than as a wall of text. **Do not** create one
for a single-file finding (just show the diff inline) or for planning/proposal content (that
is a plan, not an audit). This is **not a linter or scanner** — it renders findings some other
step produced; it never runs analysis on its own, and never posts to any external code host.

**Steps:**

1. Gather findings (run the search). For each hit record: repo-relative file path, line, the
   buggy code and its fix, a plain-English reason **specific to that instance**, and whether
   it is `bug` (needs fixing), `fixed`, or `fine` (a false positive that matched but is
   correct).
2. Write one JSON file to `<auditsDir>/<id>.json` (default `.planning-hub/audits/<id>.json`).
   See `docs/plan-format.md` for the schema. Set `planId` to attach it to a plan; omit it for
   a standalone audit. The stat cards are derived from the findings, so never hand-maintain
   counts. Quality bar: real file paths and line numbers, real commit SHAs, no placeholder
   text, and a `why` box that names the exact failure mode.
3. Point the reviewer at `http://<ip>:<port>/audit/<id>` (it is also linked from the hub index
   and from any plan it names).
4. **Update in place as fixes land** — same discipline as progress: change the finding's
   `status` from `bug` to `fixed` and add its `commit`; the card moves to the Fixed section and
   the counts recompute on the next request. Drop the "confirmed fine" findings once the
   reviewer has reviewed them. Do this after each fix, not only at the end.

To preview the bundled example: `python3 scripts/serve.py --audits examples/audits`
(or `--state examples` if you keep audits under a state dir).

---

## 8. UI mockups (visualise the UI decisions in a plan)

A reviewer cannot judge "filters in a sidebar vs a top bar" from prose. A **mockup** is a
self-contained HTML file in the plan folder that the hub renders in a sandboxed iframe, so
the reviewer *sees* the design and picks it with the same radio button that records the
decision. Two places to attach one:

- **`options[].preview`** — one mockup per option of a decision question. If any option in a
  question has one, the whole question renders as a side-by-side grid of frames.
- **`plan.mockups[]`** — a "Proposed UI" card for screens the plan introduces or redraws
  when there is no fork to choose between.

**Create mockups when** the plan changes a user-visible screen *and* either the reviewer must
choose between layouts/flows, or the screen is new or substantially redrawn. **Do not** create
them for backend/API/schema/infra decisions, copy tweaks, a single colour or spacing value, or
a change that alters no visible layout. When in doubt, skip it — a wrong mockup is worse than
none, because the reviewer approves the picture, not the plan.

**Steps:**

1. Write one file per option under `plans/<id>/mockups/<name>.html`. Rules:
   - **Self-contained**: inline `<style>` and `<script>`, images and fonts as `data:` URIs;
     no CDN, no external fonts, no fetch, no sibling files — the browser blocks them.
   - **Real content**: the actual field labels, statuses, and copy the plan specifies. Never
     lorem ipsum, never invented data that the plan does not describe.
   - **Wireframe fidelity is enough** — boxes, type scale, and layout. It communicates the
     decision; it is not a design deliverable and not production code.
   - **Readable at 320px** and inside a ~300px-wide frame; the reviewer is often on a phone.
   - **JS is allowed** for demonstrating an interaction (a toggle, tabs, a hover state), but
     keep it under ~30 lines, no frameworks, no build step.

   What the hub enforces: frames are sandboxed with scripts allowed and no same-origin
   access, and subresources are limited to inline and `data:` content. A mockup opened
   directly ("Open full") gets the same limits from its `Content-Security-Policy` header.
   This limits subresources only: a script can still navigate its own frame to another URL.
2. Register them in `plan.json` (`preview` per option and/or `mockups`) — see
   `docs/plan-format.md`. Nothing renders until they are listed.
3. **Keep them honest**: when the plan's UI changes, update the mockup in the same edit. A
   mockup that no longer matches the plan is worse than no mockup. When a decision is settled,
   delete the losing option's file. Mockups are throwaway review artefacts — never port one
   into the application.

To preview the bundled example: `python3 scripts/serve.py --plans examples/plans` and open
the `dark-mode` plan (toggle placement, two live mockups + a "Proposed UI" card).

---

## Configuration reference

| Config key | Env var | Default | Description |
|------------|---------|---------|-------------|
| `port` | `PLAN_HUB_PORT` | `8770` | TCP port |
| `host` | `PLAN_HUB_HOST` | `0.0.0.0` with a token or `--lan`, else `127.0.0.1` | Bind address |
| `plansDir` | `PLAN_HUB_PLANS_DIR` | `plans` | Directory containing plan folders |
| `source` | `PLAN_HUB_SOURCE` | `auto` | `auto` / `generic` / `openspec` |
| `themePath` | `PLAN_HUB_THEME` | `assets/themes/default.css` | CSS theme file path |
| `stateDir` | `PLAN_HUB_STATE_DIR` | `.planning-hub` | Feedback + progress state directory |
| `auditsDir` | `PLAN_HUB_AUDITS_DIR` | `<stateDir>/audits` | Findings-audit JSON directory |
| `token` | `PLAN_HUB_TOKEN` | _(none)_ | Shared secret; `auto` keeps a generated one in `<stateDir>/token` |

---

## Security note

Without a token the hub listens on `127.0.0.1` only. With one, which `hubctl start` creates
by default, it listens on your network and every route except the bare `/healthz` needs it.
Traffic is plain HTTP, so use it directly only on a **trusted LAN** (home or office).
**Never expose it to the public internet** without the token and a TLS-terminating tunnel or
reverse proxy; see `references/remote-review.md`.
