# plan-review-hub

A provider-agnostic coding-agent skill that turns multi-step work plans into a served
LAN hub for review, approval, feedback collection, and isolated worktree dispatch.

## What it is

You describe work to a coding agent. The agent breaks it into discrete plans. A local web
server renders each plan as a styled page with decision questions and a feedback form. You
review, answer the decisions, set a verdict (approve / approve with changes / hold /
reject), and submit. The agent reads the feedback and dispatches each approved plan to its
own git worktree and implementation agent. Nothing merges to `main` until you say so.

**Zero external dependencies.** There is one server, and it runs on Python 3.9 or newer
using only the standard library. No pip install.

## Install

```bash
npx skills add abassaf/plan-review-hub --copy
```

This installs the skill for your active agent (Codex, Claude Code, or any compatible
provider). The `--copy` flag copies the files so you can edit them locally.

### Manual install (fallback)

If `npx skills` is not available, clone the repository anywhere and copy its
`skills/plan-review-hub` folder into the provider's skills directory:

```bash
git clone https://github.com/abassaf/plan-review-hub.git /tmp/plan-review-hub
```

**Codex:**
```bash
mkdir -p "${CODEX_HOME:-$HOME/.codex}/skills"
cp -R /tmp/plan-review-hub/skills/plan-review-hub "${CODEX_HOME:-$HOME/.codex}/skills/"
```

**Claude Code:**
```bash
mkdir -p .claude/skills
cp -R /tmp/plan-review-hub/skills/plan-review-hub .claude/skills/
```

Codex reads `SKILL.md` for trigger metadata and `agents/openai.yaml` for optional UI
metadata.

## Quickstart

1. **Ask your coding agent to generate plans** from a brief:
   > "Use $plan-review-hub to create reviewable plans for [your work]"

   Claude Code users can also say:
   > "Read SKILL.md and create plans for [your work]"

2. **Start the hub** from your project folder. When `.planning-hub/.gitignore` doesn't
   exist, the hub creates it with lines that make git ignore the token files. If the hub
   warns instead, it couldn't confirm those lines are there: add the lines it names (see
   [State](#state)). If the project uses git, still add
   `.planning-hub/` to its `.gitignore`: that folder also holds your reviews and the
   server log. The loop finds the folder the skill was installed into:
   ```bash
   for SKILL in .claude/skills/plan-review-hub .agents/skills/plan-review-hub \
       "$HOME/.claude/skills/plan-review-hub" "$HOME/.agents/skills/plan-review-hub" \
       "${CODEX_HOME:-$HOME/.codex}/skills/plan-review-hub"; do
     [ -d "$SKILL" ] && break
   done
   python3 "$SKILL/scripts/hubctl.py" start --plans "$PWD/plans" --state "$PWD/.planning-hub"
   python3 "$SKILL/scripts/hubctl.py" url --state "$PWD/.planning-hub"
   ```
   Open a printed link. It carries the access token, so treat it as a password.

   `hubctl.py` runs on macOS and Linux. On Windows, run the server itself, which listens
   on this computer only, and open `http://127.0.0.1:8770/`. In PowerShell:
   ```powershell
   $SKILL = ".claude\skills\plan-review-hub", ".agents\skills\plan-review-hub",
     "$HOME\.claude\skills\plan-review-hub", "$HOME\.agents\skills\plan-review-hub",
     "$HOME\.codex\skills\plan-review-hub" |
     Where-Object { Test-Path $_ } | Select-Object -First 1
   python "$SKILL\scripts\serve.py" --plans "$PWD\plans" --state "$PWD\.planning-hub"
   ```
   The server reads a relative path from the skill folder, so give it absolute paths.

3. **Review each plan**, answer the decision questions, set a verdict, submit.

4. **Tell the agent to read the feedback** and dispatch approved plans:
   > "Read the feedback and dispatch the approved plans."

5. **Track progress** - the hub shows live implementation status as the agent works.

## Reviewing in the browser

- **Hub index.** A bar shows how many plans are reviewed ("4 of 6 reviewed"). Filter the
  list by status (All, Needs review, Approved, Hold, In progress, Done) or search it. Each
  plan shows its status and how many notes it has.
- **Plan page.** Three zones: an outline on the left (documents, headings and a "read" tick
  for each document), the documents in the centre, and a review panel on the right that
  stays in view while you read. A document is ticked when you reach its end, or by hand.
- **Review panel.** The verdict, the decisions, notes and Submit. It counts the decisions
  answered ("2 of 4 decisions answered") and warns when one is not, but never blocks the
  submit. After a submit, **Next plan to review** opens the next plan with no verdict.
- **Notes.** Select text in a document to comment on it or cut it. The Notes button lists
  the comments and cuts for the page.
- **Small screens.** Below 900 px the outline folds into a menu, and a bottom bar offers
  **Read · Review · Notes**. Review and Notes open as sheets, with Submit pinned.
- **Theme.** Light and dark follow the system. The Light / Dark / System control in the top
  bar overrides it, and the choice is kept in that browser.
- **Keyboard.** `j` / `k` next and previous heading, `[` / `]` previous and next plan,
  `r` review panel, `?` the list of shortcuts, Ctrl or Cmd + Enter to submit, Esc to close
  a popup or sheet. Single keys do nothing while a field has the focus.

## Try the examples

The `skills/plan-review-hub/examples/plans/` directory contains 3 realistic plans (API versioning, dark mode,
rate limiting) that render out-of-the-box:

```bash
python3 skills/plan-review-hub/scripts/serve.py --plans examples/plans --port 8770
# open http://localhost:8770/
```

The server reads a relative path from the skill folder, so `examples/plans` works from any
folder. The `skills/plan-review-hub/examples/audits/` directory contains a sample findings
audit that renders at `/audit/<id>`:

```bash
python3 skills/plan-review-hub/scripts/serve.py --audits examples/audits --port 8770
# open http://localhost:8770/audit/operator-precedence-sweep
```

## Findings audits

Alongside plans, the hub renders **findings audits**: cross-file code findings (the same
bug or anti-pattern repeated across many files) shown as before/after diffs with a status
badge per finding (`Bug` / `Fixed` / `Fine`), headline stat cards, and a "why this is a
bug" box. A plan answers *what should we build?*; an audit answers *where does this problem
already exist and which instances are fixed?*

Each audit is a single JSON file under `<auditsDir>/<id>.json` (default
`.planning-hub/audits/`). Set `planId` to attach it to a plan, or omit it for a standalone
audit. The stat cards are derived from the findings, so they never drift. As fixes land,
flip a finding's `status` from `bug` to `fixed` and add its `commit` — the card moves to the
Fixed section and the counts recompute. See `docs/plan-format.md` for the schema.

## Plan format

Each plan is a folder under `plans/<id>/` (or a custom `--plans` path):

```
plans/
└── api-versioning/
    ├── plan.json      # metadata + decision questions
    ├── proposal.md    # what the plan does and why
    └── tasks.md       # checklist of implementation steps
```

See `docs/plan-format.md` for the full schema.

## OpenSpec adapter

If your project uses [OpenSpec](https://github.com/Fission-AI/OpenSpec) and has an
`openspec/changes/` directory, the hub auto-detects it when no `plans/` directory exists.
Set `--source openspec` to force it. See `examples/openspec-note.md` for details.

## Configuration

**Config file** (`plan-review-hub.config.json` in the repo root):

```json
{
  "port":      8770,
  "host":      null,
  "plansDir":  "plans",
  "source":    "auto",
  "themePath": "assets/themes/default.css",
  "stateDir":  ".planning-hub",
  "auditsDir": null,
  "token":     null
}
```

**Environment variables** override the config file, and command-line flags override both.
`hubctl.py start` reads `host` and `port` in the same order; without any of them it listens
on `0.0.0.0:8770` with a token, or `127.0.0.1:8770` with `--no-token`. A configured `host`
applies with `--no-token` too, and then anyone who can reach it can use the hub.

| Env var | Description |
|---------|-------------|
| `PLAN_HUB_PORT` | TCP port (default: `8770`) |
| `PLAN_HUB_HOST` | Bind address (default: `0.0.0.0` with a token or `--lan`, else `127.0.0.1`) |
| `PLAN_HUB_PLANS_DIR` | Plans directory path |
| `PLAN_HUB_SOURCE` | `auto` / `generic` / `openspec` |
| `PLAN_HUB_THEME` | Path to CSS theme file |
| `PLAN_HUB_STATE_DIR` | Feedback + progress state dir (default: `.planning-hub`) |
| `PLAN_HUB_AUDITS_DIR` | Findings-audit JSON dir (default: `<state>/audits`) |
| `PLAN_HUB_TOKEN` | Shared-secret access token (`auto` keeps a generated one in `<state>/token`) |

**CLI flags:**

```
--port    TCP port
--host    Bind address
--lan     Listen on all interfaces, even without a token
--plans   Plans directory
--source  auto | generic | openspec
--theme   CSS theme file path
--state   State directory path
--audits  Findings-audit JSON directory
--token   Shared-secret token, or auto to generate one into <state>/token
--token-file  Read the token from a file, keeping it out of process arguments
```

## Theming

Colours are semantic CSS custom properties (`--background`, `--foreground`, `--primary`,
`--border` and so on) in `assets/themes/default.css`, each with a light and a dark value.
To re-skin the hub, copy the file, change the token values, and pass `--theme`:

```bash
python3 skills/plan-review-hub/scripts/serve.py --theme path/to/my-theme.css
```

`/_styleguide` on a running hub shows every component in both palettes. A theme file
written for an earlier version (with `--bg`, `--accent`, `--ink-900` and so on) still
works; it has one palette, so the hub hides the Light / Dark / System control.

See `skills/plan-review-hub/assets/themes/README.md` for a description of every token.

## State

Feedback, progress and the access token are written to `.planning-hub/`.

Whenever the hub writes or reuses a token (`hubctl.py start`, or `serve.py --token auto`)
and `.planning-hub/.gitignore` doesn't exist, it creates that file, readable by you, with
a comment and the token's files. While these lines end that file, git ignores the token
files. The hub never runs git.

```
# written by plan-review-hub: keep the hub's token out of git
/token
/token.for
/token.tmp-*
```

Only those names are ignored, so a `--state` that is the project folder itself hides
nothing else. Git's last matching rule wins, so as the file's last lines they win over a
negation such as `!/token` in a parent `.gitignore`, in `.git/info/exclude` or in your
global excludes.

The hub never changes a `.gitignore` that is already there. On every start it checks
that the file ends with those four lines. If it doesn't, or the file is over 1 MiB, or it
is a link, a folder or a file the hub can't read, the hub warns and prints the lines to
add at the end. **A warning means the hub couldn't confirm the lines are there: until you
add them, the token files may be offered to git.** This happens, for example, when
`--state` points at your project folder, which has its own `.gitignore`.

`/token.tmp-*` is reserved for a temporary token file. The hub writes `token` in place, so
a start killed while writing it can leave an empty `token`, which the next start refuses
(delete it and start again).

Still add `.planning-hub/` to your project's `.gitignore`, so git also leaves your
reviews, progress and the server log out of your commits.

A `.gitignore` doesn't untrack a file that git already tracks. If a token was committed
before, untrack it with
`git rm --cached --ignore-unmatch -- .planning-hub/token .planning-hub/token.for`, check
that `git ls-files -- .planning-hub/token .planning-hub/token.for` prints nothing, then
rotate the token with a fresh start (see "Rotating the token" in `skills/plan-review-hub/references/remote-review.md`).

```
.planning-hub/
├── .gitignore          # created by the hub when missing: ignores the token's files
├── token               # the access token (0600), when the hub uses one
├── feedback/
│   ├── api-versioning.json
│   └── dark-mode.json
├── hub-id              # random, made once (again if emptied): a page from another hub is refused
└── progress.json
```

Update `progress.json` manually or have the implementing agent update it as plans land.

## Pages

| Route | Description |
|-------|-------------|
| `/` | Hub index — all plans with status, note counts, filters and search (plus any findings audits) |
| `/plan/<id>` | Single plan — outline, docs, progress card, review panel |
| `/audit/<id>` | Findings audit — before/after report with a status badge per finding |
| `/feedback` | JSON dump of all collected feedback |
| `/audits` | JSON dump of all findings audits |
| `/assets/...` | The hub's stylesheet and script |
| `/hub-assets/...` | Shared assets in the `assets/` folder beside the plans folder. The hub skips folders it cannot open or list. |
| `/_styleguide` | Every component, in the light and the dark palette |
| `/healthz` | Health check — `{"status":"ok"}`; with the token, also version, uptime and plan count |
| `/version?plan=<id>` | A value that changes when plan metadata or files the page can show change |

## Slow or unreachable hub

A new comment or cut shows at once, marked until the hub has it. If the hub cannot take
it, it waits in the tab and is sent again by itself, under the same id, so the hub stores
it once. A banner says how many changes are waiting and why (offline, the hub could not
save, you need to sign in again with the hub link, or the page came from a different hub),
with **Retry now**. A waiting note keeps Retry and Discard in the Notes panel and is never
shown as saved. Only new comments and cuts wait like this: an edit, a removal and the
review are each sent once, and say "Not saved" and keep their text if that fails.

If the page came from a different hub, nothing more is sent until you choose **Retry
now**. That pause is stored, so it holds through a reload in the same tab. If the browser
cannot store it, the banner says so and the waiting changes stay stored: after a reload
one of them is sent once more, the other hub refuses it, and the pause is back.

What you type is kept as you type it, and comes back after a reload: the review form, the
text in the comment popup, and the text in an open note editor. If the review was saved
again after your draft was written, the page shows the saved review and offers **Show my
draft** or to discard it. Text whose passage or note has gone shows in an "Unsent text"
card until you dismiss it.

If you go Back to a page after a later page in the same tab changed one of those drafts,
the older page never writes over the later text. What the older page showed goes to the
"Unsent text" card, and so does anything you type into that draft there. The page then
loads again with the later text, unless it holds something the browser could not store:
then it stays as it is, so that nothing is lost.

Discard, Dismiss and Cancel remove text only once the browser confirms the removal. If it
cannot, the note, draft or card stays and says why; a cancelled popup or editor closes,
and its text shows in the "Unsent text" card until it can be dismissed.

All of this is kept per tab, in the browser's session storage. Another tab does not see
it, and closing the tab loses it. So the page asks before you leave or reload while a
change is waiting, a draft is kept or unsent text is showing. The browser decides whether
to show that prompt: it needs an earlier tap or key on the page, and a phone's browser can
skip it. If the browser cannot store your text, the banner says "Not saved on this device:
keep this tab open".

The feedback form is frozen while it is being sent. If a newer review of the plan was
saved after the page loaded, the form links to it in a new tab and asks you to submit
again to replace it.

An open plan checks for changes every five seconds while its tab is visible, and offers a
reload that keeps your place and what you typed. The design is in
`skills/plan-review-hub/references/outbox-design.md`.

## Validation

Run the repository-local validation script before publishing skill changes:

```bash
python3 skills/plan-review-hub/scripts/validate_skill.py --smoke
python3 skills/plan-review-hub/scripts/validate_skill.py --bench
```

The validator checks skill metadata, Codex UI metadata, JSON plan files and server syntax.
With `--smoke` it also starts the server for a smoke test and runs the tests
(`scripts/run_tests.py`, which runs every `scripts/test_*.py` side by side, standard library
only). Add `--no-tests` to leave them out. `--bench` checks the speed budgets on a synthetic
project (`scripts/bench_hub.py`).

GitHub Actions (`.github/workflows/ci.yml`) runs the tests once, with `-X dev` and
`ResourceWarning`s shown, then `--smoke --no-tests`, on every pull request: on Linux with
Python 3.9 and 3.15, and on macOS. It also loads the example pages
in Chromium and WebKit and fails on any console error or failed request
(`.github/scripts/browser_smoke.py`). Playwright is installed in CI only; the skill itself
stays standard library only.

## Provider notes

The workflow is intentionally provider-neutral. Provider-specific install and dispatch
details live in `references/provider-notes.md` so `SKILL.md` can stay focused on the core
plan-review-dispatch cycle.

## Feedback fields

Each submitted plan captures:

- **Verdict** — approve / approve with changes / hold / reject
- **Decisions** — answers to per-plan decision questions
- **Notes** — free-text guidance for the implementation
- **Priority** — e.g. `high`, `1`, `urgent`
- **Assignee** — optional routing hint

## Security

> **Without a token the hub listens on `127.0.0.1` only.** `hubctl start` creates a token
> and listens on your network. Traffic is plain HTTP, so use it directly only on a
> **trusted LAN** (home or office). **Never expose it to the public internet** without the
> token and a TLS-terminating tunnel or reverse proxy.

The first request carries `?token=<secret>`; the hub stores it in a cookie and redirects to
the address without it. See `skills/plan-review-hub/references/remote-review.md` for review
from a phone or another network.

## License

MIT — Copyright (c) 2026 Anthony Assaf

## Acknowledgements & disclaimers

plan-review-hub is a provider-agnostic, independent open-source project. It is designed
to work with a range of third-party coding agents and tools, but it is **not affiliated
with, sponsored by, or endorsed by** any of them. Product names are used only to
describe compatibility.

- **Claude** and **Claude Code** are products of Anthropic. This project is not
  affiliated with or endorsed by Anthropic.
- **Codex** is a product of OpenAI. This project is not affiliated with or endorsed by
  OpenAI.
- **OpenSpec** is an independent, MIT-licensed open-source project
  ([Fission-AI/OpenSpec](https://github.com/Fission-AI/OpenSpec)); plan-review-hub
  interoperates with its convention but is not affiliated with or endorsed by it.

All other product names, logos, and trademarks are the property of their respective
owners. Their mention here denotes compatibility only and implies no affiliation or
endorsement.
