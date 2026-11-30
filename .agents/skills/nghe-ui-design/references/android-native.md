# Android native styling (no libraries)

Applies to `app/nghe2` (fully programmatic UI) and the native tab bar of
`app/nghepanel`. Everything below uses only `android.*` framework APIs so it
compiles with the manual aapt2/kotlinc/d8 scripts.

## 1. Theme object (put near the top of MainActivity.kt)

```kotlin
object NgTheme {
    val BG = Color.parseColor("#0a0f1e");     val BG2 = Color.parseColor("#0f1730")
    val SURFACE = 0x0EFFFFFF;                 val BORDER = 0x1AFFFFFF
    val TEXT = Color.parseColor("#eef2ff");   val MUTED = Color.parseColor("#94a3c4")
    val GREEN = Color.parseColor("#22c55e");  val EMERALD = Color.parseColor("#10b981")
    val CYAN = Color.parseColor("#06b6d4");   val BLUE = Color.parseColor("#3b82f6")
    val VIOLET = Color.parseColor("#8b5cf6"); val PINK = Color.parseColor("#ec4899")
    val AMBER = Color.parseColor("#f59e0b");  val RED = Color.parseColor("#ef4444")
    val AURORA = intArrayOf(GREEN, CYAN, VIOLET)

    fun grad(colors: IntArray, radiusPx: Float) = GradientDrawable(
        GradientDrawable.Orientation.TL_BR, colors).apply { cornerRadius = radiusPx }

    fun glass(radiusPx: Float, strokePx: Int) = GradientDrawable().apply {
        setColor(SURFACE); cornerRadius = radiusPx; setStroke(strokePx, BORDER) }

    /** Gradient button with ripple feedback (API 21+). */
    fun button(colors: IntArray, radiusPx: Float): Drawable =
        RippleDrawable(ColorStateList.valueOf(0x40FFFFFF), grad(colors, radiusPx), null)
}
```

Root background: `root.background = GradientDrawable(TOP_BOTTOM, intArrayOf(NgTheme.BG, NgTheme.BG2))`.
Title: aurora text via `paint.shader = LinearGradient(0f,0f,w,0f, NgTheme.AURORA, null, Shader.TileMode.CLAMP)`
set in `doOnLayout`/`post {}` once width is known.

Press feedback for any view:

```kotlin
fun View.pressable() = setOnTouchListener { v, e ->
    when (e.actionMasked) {
        MotionEvent.ACTION_DOWN -> v.animate().scaleX(.97f).scaleY(.97f).setDuration(120).start()
        MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL ->
            v.animate().scaleX(1f).scaleY(1f).setDuration(160).start()
    }
    false // let click listeners still fire
}
```

## 2. Animated status orb (custom View, Canvas only)

Replace the plain `statusView` emoji text with an orb above the talk button.
Drive it from `setState()`; all animation runs on the UI thread via
`ValueAnimator` — never touch it from audio/socket threads except through
`runOnUiThread`.

```kotlin
class StatusOrb(ctx: Context) : View(ctx) {
    enum class Mode { DISCONNECTED, CONNECTING, IDLE, LISTENING, SPEAKING, ERROR }
    var mode = Mode.DISCONNECTED; private set
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private var t = 0f
    private val anim = ValueAnimator.ofFloat(0f, 1f).apply {
        duration = 1200; repeatCount = ValueAnimator.INFINITE; interpolator = LinearInterpolator()
        addUpdateListener { t = it.animatedValue as Float; invalidate() }
    }
    fun set(m: Mode) {
        mode = m
        anim.duration = when (m) { Mode.IDLE -> 2400; Mode.CONNECTING -> 1000; else -> 1200 }
        if (m == Mode.DISCONNECTED) anim.cancel() else if (!anim.isStarted) anim.start()
        if (m == Mode.ERROR) animate().translationX(0f).setDuration(0).withEndAction {
            ObjectAnimator.ofFloat(this, "translationX", 0f, -14f, 14f, -8f, 8f, 0f)
                .setDuration(400).start() }.start()
        invalidate()
    }
    override fun onDetachedFromWindow() { anim.cancel(); super.onDetachedFromWindow() }
    override fun onDraw(c: Canvas) {
        val cx = width / 2f; val cy = height / 2f; val r = minOf(width, height) * .28f
        val col = when (mode) {
            Mode.IDLE -> NgTheme.GREEN; Mode.LISTENING -> NgTheme.PINK
            Mode.SPEAKING -> NgTheme.CYAN; Mode.CONNECTING -> NgTheme.AMBER
            Mode.ERROR -> NgTheme.RED; Mode.DISCONNECTED -> NgTheme.MUTED }
        p.style = Paint.Style.FILL
        when (mode) {
            Mode.LISTENING -> for (k in 0..1) {            // expanding rings
                val f = (t + k * .5f) % 1f
                p.color = col; p.alpha = ((1 - f) * 200).toInt()
                p.style = Paint.Style.STROKE; p.strokeWidth = 4f
                c.drawCircle(cx, cy, r * (1 + f * .9f), p); p.style = Paint.Style.FILL }
            Mode.CONNECTING -> {                            // rotating arc
                p.style = Paint.Style.STROKE; p.strokeWidth = r * .22f; p.strokeCap = Paint.Cap.ROUND
                p.color = col; p.alpha = 60; c.drawCircle(cx, cy, r, p); p.alpha = 255
                c.drawArc(cx - r, cy - r, cx + r, cy + r, t * 360f, 100f, false, p); return }
            else -> {}
        }
        val scale = if (mode == Mode.IDLE) 1f + .06f * Math.sin(t * 2 * Math.PI).toFloat() else 1f
        p.alpha = 255
        p.shader = RadialGradient(cx - r * .3f, cy - r * .3f, r * 1.4f * scale,
            Color.WHITE, col, Shader.TileMode.CLAMP)
        c.drawCircle(cx, cy, r * scale, p); p.shader = null
        if (mode == Mode.SPEAKING) {                        // 5-bar equalizer on the orb
            p.color = Color.WHITE; val bw = r * .14f
            for (i in 0 until 5) {
                val ph = (t * 2 * Math.PI + i * .8).toFloat()
                val h = r * (.25f + .45f * Math.abs(Math.sin(ph.toDouble())).toFloat())
                val x = cx + (i - 2) * bw * 1.8f
                c.drawRoundRect(x - bw / 2, cy - h, x + bw / 2, cy + h, bw, bw, p)
            }
        }
    }
}
```

Hook-up in `MainActivity`: `private lateinit var orb: StatusOrb`, add it in
`buildUi()` (`LayoutParams(MATCH_PARENT, dp(140))`), and in `refreshUi()`
map `State` → `StatusOrb.Mode`. Show ERROR briefly on `WS CONNECT FAIL`
then fall back to DISCONNECTED.

Respect reduced motion: if
`Settings.Global.getFloat(contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f`
draw the static orb only (ValueAnimator is already disabled by the system,
but avoid the shake).

## 3. GIF / animated WebP feedback (optional, "icon động")

Prefer **animated WebP** (much smaller than GIF). Put the file in
`src/main/res/raw/` (e.g. `res/raw/nghe_listen.webp`) — `aapt2 compile --dir res`
packs it untouched. Keep each file < 150 KB, ≤ 256 px.

```kotlin
fun ImageView.playAnimated(resId: Int, fallback: Int? = null) {
    if (Build.VERSION.SDK_INT >= 28) {
        val d = ImageDecoder.decodeDrawable(ImageDecoder.createSource(resources, resId))
        setImageDrawable(d); (d as? AnimatedImageDrawable)?.apply { repeatCount = AnimatedImageDrawable.REPEAT_INFINITE; start() }
    } else if (fallback != null) setImageResource(fallback)   // API 26–27: static vector
}
```

Decode on a background thread if the file is big, then `post { }` to set it.
Stop (`(drawable as? AnimatedImageDrawable)?.stop()`) when the state changes
and in `onPause` to save battery during long background reads.

Where to get them: export Lottie/LottieFiles or Lordicon animations to GIF or
animated WebP (respect their license/attribution), or record a CSS
animation from the panel. Never add the Lottie AAR — the manual build cannot
merge AAR resources.

## 4. Nghé Panel tab bar

- Bar background: `GradientDrawable(TOP_BOTTOM, intArrayOf(0xF20f1730.toInt(), 0xFF0a0f1e.toInt()))`
  plus a 1 px top line using `BORDER`.
- Active tab: pill `NgTheme.grad(NgTheme.AURORA, dp(14f))` behind icon+label,
  animate with `animate().scaleX(1.06f).scaleY(1.06f)` then back to 1.
- Inactive alpha `.65f`; icons tinted via `compoundDrawableTintList`
  (`ColorStateList.valueOf(TEXT)`).
- WebView progress: `progressDrawable.setTint(NgTheme.CYAN)`.
- Offline error page (`onReceivedError` HTML): reuse the panel CSS tokens
  inline + `.ng-orb.error` so it matches the web UI.
