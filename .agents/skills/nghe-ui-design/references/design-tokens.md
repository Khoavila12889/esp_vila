# Nghé design tokens

Brand: "Nghé" (con nghé — baby buffalo), Golden Farm. Mood: friendly, vivid,
modern dark UI with an "aurora" accent. Green stays the primary brand color.

## Palette (dark)

| Token | Hex | Use |
|---|---|---|
| `--ng-bg` | `#0a0f1e` | page background |
| `--ng-bg-2` | `#0f1730` | gradient end of background |
| `--ng-surface` | `rgba(255,255,255,.055)` | glass cards |
| `--ng-surface-solid` | `#141c33` | cards where blur is too costly |
| `--ng-border` | `rgba(255,255,255,.10)` | hairlines |
| `--ng-text` | `#eef2ff` | body text |
| `--ng-muted` | `#94a3c4` | labels, meta |
| `--ng-green` | `#22c55e` | brand / success / primary |
| `--ng-emerald` | `#10b981` | gradient partner |
| `--ng-cyan` | `#06b6d4` | info / speaking |
| `--ng-blue` | `#3b82f6` | links / secondary |
| `--ng-violet` | `#8b5cf6` | accent / AI |
| `--ng-pink` | `#ec4899` | listening / recording |
| `--ng-amber` | `#f59e0b` | warning / connecting |
| `--ng-red` | `#ef4444` | error / danger |

Kotlin equivalents: same hex via `Color.parseColor("#22c55e")`; translucent
surfaces as ARGB, e.g. `0x0EFFFFFF` (≈ 5.5% white).

## Gradients

- **Aurora (brand)**: `linear-gradient(135deg,#22c55e 0%,#06b6d4 50%,#8b5cf6 100%)`
- **Primary button**: `linear-gradient(135deg,#22c55e,#10b981)`
- **Secondary button**: `linear-gradient(135deg,#3b82f6,#8b5cf6)`
- **Danger**: `linear-gradient(135deg,#ef4444,#ec4899)`
- **Background glow**: two radial blobs — green top-left, violet bottom-right,
  12–18% opacity, fixed (no scroll repaint).

## Shape, depth, type

- Radius: 10 (inputs), 14 (buttons), 18 (cards), 999 (chips/pills).
- Shadow: `0 8px 24px rgba(0,0,0,.35)`; glow on primary:
  `0 6px 20px rgba(34,197,94,.35)`.
- Glass: `backdrop-filter: blur(14px) saturate(140%)` — only on sticky bars
  and cards; fall back to `--ng-surface-solid` via `@supports not`.
- Font: `system-ui` stack (no web fonts). Weights 500/700/800.
  Title 22/20 px, section 18 px, body 15–16 px, meta 12–13 px.

## Motion

| Token | Value | Use |
|---|---|---|
| `--ng-fast` | 150 ms | hover, press |
| `--ng-mid` | 280 ms | tab switch, toast in |
| `--ng-slow` | 600 ms | page enter |
| easing | `cubic-bezier(.2,.8,.2,1)` | everything |

Press feedback: scale `.97` on `:active` (CSS) / `animate().scaleX(.97)` (Kotlin).

## State → feedback animation (same on all surfaces)

| App state | Color | Animation |
|---|---|---|
| DISCONNECTED | red/grey | static dot + slow shake once on drop |
| CONNECTING | amber | rotating arc spinner (1 s linear infinite) |
| IDLE (ready) | green | "breathing" glow, scale 1 → 1.06, 2.4 s |
| LISTENING | pink | expanding rings (pulse) + mic icon, 1.2 s |
| SPEAKING | cyan→violet | 5-bar equalizer, bars staggered 0.1 s |
| SUCCESS (saved, MP3 done) | green | checkmark stroke-draw 500 ms + pop |
| ERROR | red | shake 400 ms |
| LOADING (render, import) | aurora | shimmer skeleton / progress stripe |
