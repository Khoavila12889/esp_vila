package vn.goldenfarm.nghepanel

import android.app.Activity
import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.DownloadListener
import android.webkit.URLUtil
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast

/**
 * Nghe Panel - vo WebView mong mo Admin Panel cua xiaozhi-esp32-server
 * qua Tailscale (100.93.33.84:18090). Panel la nguon giao dien duy nhat;
 * app chi them thanh tab duoi cung de cham nhanh: Cai dat / Thu vien /
 * Tao MP3 / Trang thai, va tai file bang DownloadManager.
 */
class MainActivity : Activity() {

    private lateinit var web: WebView
    private lateinit var progressBar: android.widget.ProgressBar
    private var tabViews: List<TextView> = emptyList()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // [GF-APK110] Edge-to-edge day du theo chuan Android 15: cua so
        // tran canh, thanh he thong trong suot, TAT lop phu tuong phan
        // (contrast scrim) — lop den ma he thong phu len vung cu chi.
        window.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS)
        if (Build.VERSION.SDK_INT >= 30) {
            window.setDecorFitsSystemWindows(false)
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility =
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE or
                    View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION or
                    View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
        }
        window.navigationBarColor = Color.TRANSPARENT
        window.statusBarColor = Color.TRANSPARENT
        if (Build.VERSION.SDK_INT >= 29) {
            window.isNavigationBarContrastEnforced = false
            window.isStatusBarContrastEnforced = false
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#0f1420"))
        }
        progressBar = android.widget.ProgressBar(
            this, null, android.R.attr.progressBarStyleHorizontal
        ).apply {
            max = 100
            visibility = android.view.View.GONE
            progressDrawable?.setTint(Color.parseColor("#22c55e"))
        }
        root.addView(progressBar, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, dp(3)))
        web = WebView(this)
        root.addView(web, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))

        val divider = android.view.View(this).apply {
            setBackgroundColor(Color.parseColor("#2a5a3c"))
        }
        root.addView(divider, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, dp(1)))
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            // [GF-APK19b] Tat can baseline: nut Dan co 2 dong TEXT (emoji +
            // chu) trong khi tab dung icon + 1 dong chu — LinearLayout mac
            // dinh can theo baseline nen day nut Dan lech xuong khoi thanh.
            setBaselineAligned(false)
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(Color.parseColor("#0f2e1d"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT)
        }
        val labels = listOf("Cài đặt", "Thư viện", "Tạo MP3", "Trạng thái")
        val icons = listOf(
            R.drawable.ic_tab_settings, R.drawable.ic_tab_library,
            R.drawable.ic_tab_mp3, R.drawable.ic_tab_status
        )
        val urls = listOf(
            PANEL_URL,
            PANEL_URL + "library",
            PANEL_URL + "library?tab=3",
            PANEL_URL
        )
        tabViews = labels.mapIndexed { i, label ->
            TextView(this).apply {
                text = label
                setTextColor(Color.WHITE)
                textSize = 12.5f
                gravity = Gravity.CENTER
                setCompoundDrawablesWithIntrinsicBounds(
                    null, getDrawable(icons[i]), null, null)
                compoundDrawablePadding = dp(3)
                setPadding(dp(2), dp(9), dp(2), dp(8))
                layoutParams = LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                setOnClickListener {
                    selectTab(i)
                    if (web.url != urls[i]) web.loadUrl(urls[i])
                }
            }
        }
        tabViews.forEach { bar.addView(it) }
        val pasteBtn = TextView(this).apply {
            text = "📋\nDán"
            setTextColor(Color.WHITE)
            textSize = 12.5f
            gravity = Gravity.CENTER
            setPadding(dp(2), dp(9), dp(2), dp(8))
            setBackgroundColor(Color.parseColor("#14532d"))
            layoutParams = LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            setOnClickListener { pasteFromClipboard() }
        }
        bar.addView(pasteBtn)
        root.addView(bar)
        // Dem tren cho thanh trang thai, dem duoi cua thanh tab bang
        // chieu cao vung dieu huong: nen xanh phu toi tan day man hinh,
        // nut bam nam tren vung cu chi.
        root.setOnApplyWindowInsetsListener { _, insets ->
            val topInset: Int
            val navInset: Int
            if (Build.VERSION.SDK_INT >= 30) {
                topInset = insets.getInsets(WindowInsets.Type.statusBars()).top
                navInset = insets.getInsets(WindowInsets.Type.navigationBars()).bottom
            } else {
                @Suppress("DEPRECATION") topInset = insets.systemWindowInsetTop
                @Suppress("DEPRECATION") navInset = insets.systemWindowInsetBottom
            }
            root.setPadding(0, topInset, 0, 0)
            bar.setPadding(0, 0, 0, navInset)
            insets
        }
        setContentView(root)

        with(web.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            useWideViewPort = true
            loadWithOverviewMode = true
            mediaPlaybackRequiresUserGesture = false
            cacheMode = android.webkit.WebSettings.LOAD_DEFAULT
            setSupportZoom(false)
            builtInZoomControls = false
        }
        CookieManager.getInstance().setAcceptCookie(true)

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView, request: WebResourceRequest
            ): Boolean {
                val url = request.url
                if (url.host == PANEL_HOST) return false
                startActivity(Intent(Intent.ACTION_VIEW, url))
                return true
            }

            override fun onReceivedError(
                view: WebView, request: WebResourceRequest, error: WebResourceError
            ) {
                if (request.isForMainFrame) {
                    view.loadDataWithBaseURL(
                        null,
                        "<html><body style='font-family:sans-serif;padding:24px'>" +
                            "<h2>Không mở được Panel</h2>" +
                            "<p>Kiểm tra Tailscale đã bật trên điện thoại chưa, " +
                            "rồi bấm Thử lại.</p>" +
                            "<p><a href='" + PANEL_URL + "'>Thử lại</a></p>" +
                            "</body></html>",
                        "text/html", "utf-8", null
                    )
                }
            }
        }

        web.webChromeClient = object : android.webkit.WebChromeClient() {
            override fun onProgressChanged(view: WebView, newProgress: Int) {
                progressBar.progress = newProgress
                progressBar.visibility =
                    if (newProgress in 1..99) android.view.View.VISIBLE
                    else android.view.View.GONE
            }

            override fun onJsConfirm(
                view: WebView, url: String, message: String,
                result: android.webkit.JsResult
            ): Boolean {
                android.app.AlertDialog.Builder(this@MainActivity)
                    .setMessage(message)
                    .setPositiveButton("Đồng ý") { _, _ -> result.confirm() }
                    .setNegativeButton("Huỷ") { _, _ -> result.cancel() }
                    .setOnCancelListener { result.cancel() }
                    .show()
                return true
            }

            override fun onJsAlert(
                view: WebView, url: String, message: String,
                result: android.webkit.JsResult
            ): Boolean {
                android.app.AlertDialog.Builder(this@MainActivity)
                    .setMessage(message)
                    .setPositiveButton("OK") { _, _ -> result.confirm() }
                    .setOnCancelListener { result.confirm() }
                    .show()
                return true
            }
        }

        web.setDownloadListener(DownloadListener { url, _, contentDisposition, mimeType, _ ->
            try {
                val name = fileNameFrom(url, contentDisposition)
                val req = DownloadManager.Request(Uri.parse(url))
                req.setMimeType(mimeType)
                val cookie = CookieManager.getInstance().getCookie(url)
                if (cookie != null) req.addRequestHeader("Cookie", cookie)
                req.setTitle(name)
                req.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                req.setDestinationInExternalPublicDir(
                    Environment.DIRECTORY_DOWNLOADS, "NghePanel/$name")
                val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
                dm.enqueue(req)
                Toast.makeText(this, "Đang tải: $name", Toast.LENGTH_SHORT).show()
            } catch (e: Exception) {
                Toast.makeText(this, "Lỗi tải: ${e.message}", Toast.LENGTH_LONG).show()
            }
        })

        if (savedInstanceState == null) {
            selectTab(0)
            web.loadUrl(PANEL_URL)
        } else {
            web.restoreState(savedInstanceState)
        }
    }

    private fun pasteFromClipboard() {
        val cm = getSystemService(Context.CLIPBOARD_SERVICE)
            as android.content.ClipboardManager
        val clip = cm.primaryClip
        val text = if (clip != null && clip.itemCount > 0)
            clip.getItemAt(0).coerceToText(this)?.toString() else null
        if (text.isNullOrEmpty()) {
            Toast.makeText(
                this, "Clipboard đang trống — hãy copy văn bản trước",
                Toast.LENGTH_LONG).show()
            return
        }
        val js = "(function(){var el=document.activeElement;" +
            "if(!el||(el.tagName!=='TEXTAREA'&&" +
            "!(el.tagName==='INPUT'&&(el.type==='text'||el.type===''))))" +
            "return 'nofield';" +
            "var t=" + org.json.JSONObject.quote(text) + ";" +
            "var s=el.selectionStart||0,e=el.selectionEnd||0;" +
            "el.value=el.value.slice(0,s)+t+el.value.slice(e);" +
            "var p=s+t.length;try{el.setSelectionRange(p,p);}catch(x){}" +
            "el.dispatchEvent(new Event('input',{bubbles:true}));" +
            "el.dispatchEvent(new Event('change',{bubbles:true}));" +
            "return 'ok';})()"
        web.evaluateJavascript(js) { r ->
            if (r != null && r.contains("ok")) {
                Toast.makeText(
                    this, "Đã dán ${text.length} ký tự",
                    Toast.LENGTH_SHORT).show()
            } else {
                Toast.makeText(
                    this, "Hãy chạm vào ô cần dán trước",
                    Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun selectTab(active: Int) {
        tabViews.forEachIndexed { i, tv ->
            tv.setBackgroundColor(
                if (i == active) Color.parseColor("#1d5c38") else Color.TRANSPARENT)
            tv.alpha = if (i == active) 1f else 0.72f
            tv.setTypeface(
                null,
                if (i == active) android.graphics.Typeface.BOLD
                else android.graphics.Typeface.NORMAL
            )
        }
    }

    private fun fileNameFrom(url: String, contentDisposition: String?): String {
        if (!contentDisposition.isNullOrBlank()) {
            val m = Regex("""filename="([^"]+)"""").find(contentDisposition)
            if (m != null) return m.groupValues[1]
        }
        val guess = URLUtil.guessFileName(url, contentDisposition, null)
        return if (!guess.isNullOrBlank()) guess else "audio.ogg"
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else super.onBackPressed()
    }

    companion object {
        const val PANEL_HOST = "100.93.33.84"
        const val PANEL_URL = "http://100.93.33.84:18090/"
    }
}
