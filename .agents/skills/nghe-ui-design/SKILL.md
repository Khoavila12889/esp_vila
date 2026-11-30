---
name: nghe-ui-design
description: >-
  Use this skill when the user asks to restyle, beautify, or make "professional"
  the UI of the Nghé system: the Nghé 2 voice APK (app/nghe2), the Nghé Panel
  APK (app/nghepanel), or the Xiaozhi admin Panel web UI (server/panel/panel.py,
  live at /home/ubuntu/xiaozhi-panel/panel.py). Covers the shared design tokens
  (vibrant dark palette, gradients), animated feedback icons (listening /
  speaking / connecting / success / error), GIF/WebP animations on Android,
  and the safe edit-deploy-verify procedure for each target.
---

# Nghé UI Design System

Three surfaces share one look. Always change them together so the brand stays
consistent:

| Target | Source | How UI is built | Deploy |
|---|---|---|---|
| Panel web (Cài đặt / Thư viện / Tạo MP3) | `server/panel/panel.py` → live copy `/home/ubuntu/xiaozhi-panel/panel.py` | One Python file; `CSS = """..."""` constant (≈ line 733) inlined by `page()`; HTML built as strings | restart panel service |
| Nghé Panel APK | `app/nghepanel/.../MainActivity.kt` | WebView of the Panel + native bottom tab bar (Kotlin, no XML layout) | `app/build-manual.sh` |
| Nghé 2 APK | `app/nghe2/.../MainActivity.kt` | 100% programmatic Views (`LinearLayout`, `GradientDrawable`), no XML layouts, no libraries | `app/build-manual-nghe2.sh` |

Restyling the Panel CSS automatically restyles the Nghé Panel APK (it is a
WebView). The APK only needs a rebuild when its native tab bar/colors change.

## Hard constraints (read before designing)

1. **No external dependencies in the APKs.** They are built by hand with
   aapt2 → kotlinc → d8 (Gradle is blocked). No AndroidX, no Material
   Components, no Lottie AAR. Use framework APIs only: `GradientDrawable`,
   `ValueAnimator`/`ObjectAnimator`, `AnimatedVectorDrawable` (XML in `res/`),
   `AnimatedImageDrawable` (GIF/animated WebP, API 28+; minSdk is 26 → static
   fallback).
2. **Panel must work offline over Tailscale/LAN.** Do not load CSS/JS/fonts
   from CDNs. Animations = pure CSS keyframes + inline SVG. If a third-party
   asset is truly needed, vendor it into the panel and serve it locally.
3. **Panel is a single file.** Keep CSS inside the `CSS` constant, keep the
   existing class names (`.card .chip .dot .btn .abtn .dlbtn .libtabs .libcard
   .audiorow .preset-card .savebar .ok .err .warn`) — the HTML generators and
   `LIB_JS` depend on them. Restyle, don't rename.
4. Keep the mobile rules already in place: `box-sizing` global, no horizontal
   overflow, inputs ≥ 16px on mobile (prevents zoom), touch targets ≥ 44px,
   `@media (max-width:768px)` block.
5. Respect `prefers-reduced-motion`; every animation must have a calm fallback.
6. Vietnamese UI text; keep existing strings unless asked.

## Procedure

1. Read [design-tokens.md](./references/design-tokens.md) — palette, gradients,
   radii, motion timings, and the state → animation mapping.
2. **Panel web**
   1. Backup: `cp panel.py panel.py.bak-ui-$(date +%Y%m%d%H%M%S)` in
      `/home/ubuntu/xiaozhi-panel/` (project convention: `.bak-<tag>-<ts>`).
   2. Replace/extend the `CSS` constant. Start from
      [nghe-theme.css](./resources/nghe-theme.css) (tokens + restyle of the
      existing classes) and [nghe-anim.css](./resources/nghe-anim.css)
      (animated feedback icons). Inline SVG snippets are in
      [panel-snippets.md](./references/panel-snippets.md).
   3. Note: `CSS` is a normal Python string — `%` is NOT used on it, but HTML
      bodies built with `"..." % (...)` need `%%` for literal percent signs.
   4. Verify: `bash .agents/skills/nghe-ui-design/scripts/check_panel.sh <path/to/panel.py>`.
   5. Apply live, then copy the same file back to `server/panel/panel.py` in the
      repo so both stay identical (`diff` must be empty).
3. **Nghé 2 APK (native)** — follow [android-native.md](./references/android-native.md):
   theme object with tokens, gradient buttons, animated status orb
   (idle breathe / listening pulse+rings / speaking equalizer / connecting
   spin / error shake), optional GIF/WebP via `AnimatedImageDrawable`.
   Bump `versionCode`/`versionName` in `AndroidManifest.xml` and the
   `APP START vX` string in `AppLog.init`.
4. **Nghé Panel APK** — only the native bar: apply tokens to the tab bar
   (`#0f2e1d` → gradient surface), active-tab pill, tap ripple
   (`RippleDrawable`), and the WebView progress bar tint. Bump version.
5. Build the APK(s) with the manual scripts (need `NGHE_STORE_PW`,
   `NGHE_KEY_PW`, keystore `~/nghe-panel.jks`; real home is `/home/ubuntu`).
   Success line: `BUILD_OK: .../Nghe2.apk` and `apksigner verify` silent.
6. Commit in `esp_vila` with a message like
   `UI vX: <what changed>` (never commit keystore, `build-manual/`).

## Verification checklist

- Panel: `check_panel.sh` passes; `curl -s http://127.0.0.1:18090/login`
  returns HTML containing the new `--ng-` variables; page renders at 360 px
  width without horizontal scroll (test via the remote Chromium at :3002).
- Animations stop when `prefers-reduced-motion: reduce`.
- APK: installs over the previous version (same signing key), state orb
  changes correctly through connect → listen → speak → idle, no jank while
  audio plays (animations must run on the UI thread only, never block audio
  threads).

## Where good ideas come from (reference only — copy patterns, not deps)

See [inspiration.md](./references/inspiration.md) for vetted open-source
sources (icons, CSS frameworks, animation sets) and their licenses.
