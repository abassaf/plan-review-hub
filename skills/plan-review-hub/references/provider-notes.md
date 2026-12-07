# Provider notes

Keep the core workflow provider-neutral. Use these notes only when a task requires a
provider-specific install or dispatch detail.

The hub has one server, `scripts/serve.py`. It needs Python 3.9 or newer and nothing else.

## Codex

- Install with `npx skills add abassaf/plan-review-hub --copy` (recommended).
  Manual fallback: clone or copy into `${CODEX_HOME:-$HOME/.codex}/skills/plan-review-hub`.
- Codex reads `SKILL.md` frontmatter for trigger metadata and can also use
  `agents/openai.yaml` for UI-facing metadata.
- Serve with `scripts/hubctl.py`, so the hub outlives the agent session (SKILL.md §2).
  Absolute paths:

  ```bash
  HUBCTL=/abs/path/to/skills/plan-review-hub/scripts/hubctl.py
  STATE=/abs/path/to/project/.planning-hub
  python3 "$HUBCTL" start --plans /abs/path/to/project/plans --state "$STATE" --port 8770
  python3 "$HUBCTL" status --state "$STATE"   # must report "health:     ok"
  python3 "$HUBCTL" url --state "$STATE"      # give the reviewer this link
  ```

- Annotation POST endpoints (`/anno-feedback-add`, etc.) take **form-encoded** bodies, not
  JSON (`400 {"error": "empty feedback"}` on JSON is a body-format miss, not a dead server).
  The smoke test, with the token, is in SKILL.md §2.
- If the reviewer reports "Not saved: the hub is unreachable" or "could not save", run
  `hubctl status` first, then `hubctl restart`. Nothing waits in the browser: the page keeps
  the unsaved text, and the reviewer presses Retry or submits the form again.
- When background agent tools are available and explicitly permitted, assign one approved
  plan per worktree. If not, implement manually in the approved worktree and keep
  `.planning-hub/progress.json` current.

## Claude Code

- Install with `npx skills add abassaf/plan-review-hub --copy`.
- Use the same plan files, `hubctl start` → `status` → `url` flow, feedback files, and
  progress state as Codex. Do not run the hub as a harness background task: it ends with
  the session.
- When launching Claude Code subagents, keep one approved plan per worktree and include the
  plan folder plus feedback file in the prompt.

---

## GitHub Copilot CLI

Install the skill:

```bash
npx skills add abassaf/plan-review-hub --copy
```

Manual fallback — clone directly into Copilot CLI's skills directory:

```bash
mkdir -p "$HOME/.agents/skills"
git clone https://github.com/abassaf/plan-review-hub.git \
  "$HOME/.agents/skills/plan-review-hub"
```

### Serving the hub

Use the same flow as the other providers, in ordinary `bash` calls. **Always use absolute
paths:** each call starts in a fresh shell.

```python
bash(command='python3 /abs/skills/plan-review-hub/scripts/hubctl.py start '
             '--plans /abs/project/plans --state /abs/project/.planning-hub --port 8770')
bash(command='python3 /abs/skills/plan-review-hub/scripts/hubctl.py status '
             '--state /abs/project/.planning-hub')   # must report "health:     ok"
bash(command='python3 /abs/skills/plan-review-hub/scripts/hubctl.py url '
             '--state /abs/project/.planning-hub')   # local and LAN links, with the token
```

Stop the hub with `hubctl.py stop --state /abs/project/.planning-hub` (no `pkill` or
`lsof` needed).

### If the pidfile hub does not survive

Copilot CLI ends processes a `bash` call leaves behind. A launchd or systemd hub does not
belong to that call. If `status` shows `supervisor: pidfile` and the hub is gone in the next
call, run `hubctl.py stop` to clear its record, then run `serve.py` itself in a `bash` call
with `mode="async"` and `detach=true`. This flow has not been tried inside Copilot CLI.

```python
bash(command='python3 /abs/skills/plan-review-hub/scripts/serve.py '
             '--plans /abs/project/plans --state /abs/project/.planning-hub '
             '--port 8770 --token auto', mode="async", detach=True)
```

This hub has a separate lifecycle. It writes no `server.json` and no launchd, systemd or
pidfile job, so `hubctl.py stop`, `status` and `url` cannot operate it:

- **Status:** `curl -s http://127.0.0.1:8770/healthz` shows that something is answering. To
  check that it is this hub, send the token as the `auth` function in SKILL.md §2 does, in
  its form for a hub run with `serve.py` itself (`TOKEN_FILE` is the path after `kept in`): only
  the right token adds the version, uptime and plan count.
- **Link:** take an address from the start-up output and add `?token=` followed by the
  contents of the file it names after `kept in` (outside the project, or the state folder's
  `token` when it warned that it kept an older version's file there; `hubctl.py url` has no
  record of this hub). Send it privately.
- **Stop:** find the process with `ps -ax -ww -o pid=,args=` (look for `serve.py` with this
  `--state`), then run `kill <PID>`.

### Plan ordering

The hub sorts plan folders alphabetically by folder name (`sorted(os.listdir(...))`).
The `"num"` field in `plan.json` controls the display number shown on the page but does
**not** affect sort order. To control the order plans appear on the hub index, prefix folder
names with a zero-padded number:

```
plans/
├── 01-e2e-orchestration/
├── 02-web-testing/
├── 03-mobile-testing/
└── 04-backend-mocking/
```

### Markdown table rendering

The built-in `md_to_html` renderer in `scripts/prh/markdown.py` does not include GFM table
support by default. If your `proposal.md` or `tasks.md` files use Markdown tables
(`| col | col |` syntax), add the following patch to `scripts/prh/markdown.py`:

**1. Add helpers alongside the other `is_*` lambdas (around line 239):**

```python
is_table_row = lambda s: s.strip().startswith("|") and s.strip().endswith("|")
is_table_sep = lambda s: bool(re.match(r"^\s*\|[\s\|\-:]+\|\s*$", s))
```

**2. Include `is_table_row` in `block_starts`:**

```python
def block_starts(raw_line):
    cs = raw_line.strip()
    return (is_bullet(raw_line) or is_olist(raw_line) or is_heading(cs)
            or is_quote(raw_line) or is_fence(raw_line) or is_table_row(raw_line))
```

**3. Add the table rendering block just before the paragraph fallback:**

```python
# GFM table: header row | separator row | data rows
if is_table_row(line) and i + 1 < n and is_table_sep(lines[i + 1]):
    def split_row(r):
        return [c.strip() for c in r.strip().strip("|").split("|")]
    headers = split_row(lines[i])
    i += 2  # skip header + separator
    cells = []
    while i < n and is_table_row(lines[i]):
        cells.append(split_row(lines[i]))
        i += 1
    thead = "".join(f"<th>{inline(h)}</th>" for h in headers)
    tbody = "".join(
        "<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>"
        for row in cells
    )
    out.append(f"<table class='md-table'><thead><tr>{thead}</tr></thead>"
               f"<tbody>{tbody}</tbody></table>")
    continue
```

**4. Add table CSS alongside the other `.md-*` rules in `assets/hub.css`:**

```css
.md-table{display:block;max-width:100%;margin:12px 0;overflow-x:auto;border-collapse:collapse;font-size:14px}
.md-table th,.md-table td{padding:6px 10px;border:1px solid var(--border);text-align:left;vertical-align:top}
.md-table th{background:var(--muted);font-weight:600}
```

> Note: this patch has already been applied to the copy in this repository.
> It is documented here so it is not accidentally lost if the renderer is regenerated or
> replaced.
