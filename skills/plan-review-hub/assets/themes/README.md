# Theme tokens

The hub's colours are CSS custom properties, set by the theme file. To re-skin the hub, copy
`default.css`, change the values, and launch with:

```
python3 scripts/serve.py --theme path/to/my-theme.css
# or env var:
PLAN_HUB_THEME=path/to/my-theme.css python3 scripts/serve.py
```

`/_styleguide` on a running hub shows every component in the light and the dark palette.

## How a theme is read

- The theme file is placed in the page ahead of `assets/hub.css`.
- `hub.css` carries a built-in light palette, on `html`. A theme's `:root` outranks it, so a theme
  only needs to set the tokens it changes.
- `default.css` sets each colour once, as `light-dark(<light>, <dark>)` on `:root`, with
  `color-scheme: light dark`. The browser picks the side that matches the system, and the
  Light / Dark / System toggle in the top bar sets `color-scheme` to `light` or `dark` on
  `[data-theme=light]` or `[data-theme=dark]` to force one. `light-dark()` needs Chrome 123,
  Safari 17.5 or Firefox 120. A theme written in the older style, with a light block and two
  dark blocks, still works.
- The toggle shows only when the theme sets `--theme-toggle: inline-flex`. A theme with one
  palette leaves it out, and the hub then stays in that palette whatever the system says.
- `color-scheme` also makes native scrollbars and form controls follow the palette.

## Colour tokens

| Token | Light | Dark | Purpose |
|-------|-------|------|---------|
| `--background` | `#fff` | `#09090b` | Page canvas, inputs |
| `--foreground` | `#09090b` | `#fafafa` | Body text |
| `--card` | `#fff` | `#111113` | Cards, the review panel, sheets |
| `--popover` | `#fff` | `#18181b` | Popups, toasts, dialogs |
| `--primary` | `#18181b` | `#fafafa` | Primary buttons, selected radio cards and segments, active tabs |
| `--primary-foreground` | `#fafafa` | `#18181b` | Text on `--primary` |
| `--secondary` | `#f4f4f5` | `#27272a` | Secondary buttons, hover and current-item tint |
| `--muted` | `#f4f4f5` | `#1f1f23` | Code, table headers, progress tracks, plain badges |
| `--muted-foreground` | `#52525b` | `#a1a1aa` | Secondary text |
| `--border` | `#e4e4e7` | `#27272a` | Separators and card edges (decorative) |
| `--input` | `#8a8a93` | `#71717a` | The edge of fields, filters and outline buttons (3:1 on the page) |
| `--ring` | `#2563eb` | `#60a5fa` | The 2 px focus outline |
| `--success`, `--success-soft` | `#15803d`, `#dcfce7` | `#4ade80`, `#052e16` | Approved, done, added lines |
| `--warning`, `--warning-soft` | `#a16207`, `#fef9c3` | `#facc15`, `#2d2305` | Hold, unanswered decisions |
| `--destructive`, `--destructive-soft` | `#b91c1c`, `#fee2e2` | `#f87171`, `#3b0d0d` | Reject, cuts, failed saves, removed lines |
| `--info`, `--info-soft` | `#1d4ed8`, `#dbeafe` | `#93c5fd`, `#0c1f45` | Comments, in progress, recommended |
| `--shadow`, `--shadow-lg` | soft | deeper | Tooltip; popups and sheets |

`scripts/test_hub.py` checks the WCAG contrast of every text and control pair in both palettes
(4.5:1 for text, 3:1 for control edges and the focus ring). If you change the default theme, run it.

## Scales and type

These are set once in `assets/hub.css` and can be overridden by a theme.

| Token | Default | Purpose |
|-------|---------|---------|
| `--font-sans` | system UI stack | Every typeface except code |
| `--font-mono` | system monospace stack | Code |
| `--text-xs` … `--text-2xl` | 12, 13, 15, 17, 21, 28 px | Type scale |
| `--space-1` … `--space-6` | 4, 8, 12, 16, 24, 32 px | Layout gaps and gutters |
| `--radius-sm`, `--radius`, `--radius-lg` | 6, 10, 14 px | Corner radii |
| `--shadow-sm` | subtle | Card shadow |

## Themes written for earlier versions

Earlier versions used other names: `--bg`, `--surface`, `--surface-warm`, `--line`, `--line-2`,
`--ink-900`, `--ink-700`, `--ink-500`, `--accent`, `--accent-soft`, `--accent-dark`, `--green`,
`--yellow`, `--red` and `--blue` (each with a `-bg`), `--diff-*`, `--font-body`, `--font-display`
and `--radius-pill`.

- **An old theme file still works.** The built-in palette reads each old name where one is set,
  so `--theme old.css` renders in the old colours. An old theme has one palette, so it has no
  dark mode and no toggle.
- **`--accent` keeps its old meaning**, the interactive colour. It maps to `--primary`. It is
  not a hover tint, as it is in some other token sets; the hub uses `--secondary` for that.
- **Plan content that uses the old names still works** under the default theme, which defines
  each old name as an alias of the new token.

## Example: a teal primary

```css
:root { --primary: #0f766e; --ring: #0f766e; }
```

Only the tokens that differ need to be set; the rest come from the built-in light palette.
A short theme like this has one palette, so the toggle is hidden. For a theme with a dark
palette as well, copy `default.css` whole and edit both sides of each `light-dark()`.
