# Inspiration sources (patterns to copy — do NOT add as runtime deps)

All are well-known, actively maintained open-source projects. Check the
license before copying artwork; CSS patterns/ideas are free to reimplement.

| Source | What to take | License |
|---|---|---|
| Lucide icons — github.com/lucide-icons/lucide | Stroke SVG icons (inline them; 24×24, `currentColor`) | ISC |
| Tabler Icons — github.com/tabler/tabler-icons | 5k+ stroke icons, same style as Lucide | MIT |
| Open Props — github.com/argyleink/open-props | Token naming, easing curves, ready keyframes (fade, shake, pulse) | MIT |
| Animate.css — github.com/animate-css/animate.css | Keyframe recipes (bounceIn, headShake, pulse) | Hippocratic 2.1 — reimplement, don't copy file |
| Pico CSS — github.com/picocss/pico | Clean classless form/button styling on dark theme | MIT |
| daisyUI — github.com/saadeghi/daisyui | Vivid theme palettes, component visual ideas (Tailwind-based; copy look only) | MIT |
| SpinKit — github.com/tobiasahlin/SpinKit | Pure-CSS loaders | MIT |
| Lottie (lottie-web / LottieFiles) | Animated icons; export to GIF/animated WebP for the APK | Apache-2.0 (player); per-animation license on LottieFiles |
| Lordicon — lordicon.com | Animated icons; free tier requires attribution | Lordicon license |
| Material Design 3 — m3.material.io | Motion durations, touch targets, state layers | Guidelines |

Rules for this project:
- Panel: inline SVG + CSS only (offline, single file).
- APK: framework APIs only; animated assets as WebP/GIF in `res/raw`.
- Keep total panel HTML small (it is sent on every page load over Tailscale).
