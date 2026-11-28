package vn.goldenfarm.nghepanel

import android.app.Activity
import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.view.KeyEvent
import android.webkit.CookieManager
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast

/**
 * Nghe Panel: vo WebView mo Panel quan tri Xiaozhi tren VPS (qua Tailscale).
 * Giao dien nam o phia server - sua Panel la app tu moi, khong can build lai APK.
 * Tai file audio: bat su kien download -> DownloadManager -> Downloads/NghePanel.
 */
class MainActivity : Activity() {

    private lateinit var web: WebView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this)
        setContentView(web)

        with(web.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            cacheMode = WebSettings.LOAD_DEFAULT
            builtInZoomControls = false
            displayZoomControls = false
        }
        CookieManager.getInstance().setAcceptCookie(true)

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, req: WebResourceRequest): Boolean {
                val u = req.url
                if (u.host == PANEL_HOST) return false
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, u))
                } catch (e: Exception) {
                    // Khong co ung dung nao mo duoc link nay: bo qua
                }
                return true
            }

            override fun onReceivedError(view: WebView, req: WebResourceRequest, err: WebResourceError) {
                if (req.isForMainFrame) showErrorPage()
            }
        }

        web.setDownloadListener { url, _, contentDisposition, mime, _ ->
            try {
                val name = guessFileName(url, contentDisposition)
                val req = DownloadManager.Request(Uri.parse(url))
                req.setMimeType(mime)
                req.addRequestHeader("Cookie", CookieManager.getInstance().getCookie(url) ?: "")
                req.setTitle(name)
                req.setDestinationInExternalPublicDir(
                    Environment.DIRECTORY_DOWNLOADS, "NghePanel/$name"
                )
                req.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED
                )
                (getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager).enqueue(req)
                Toast.makeText(this, "Đang tải: $name", Toast.LENGTH_SHORT).show()
            } catch (e: Exception) {
                Toast.makeText(this, "Lỗi tải file: ${e.message}", Toast.LENGTH_LONG).show()
            }
        }

        if (savedInstanceState == null) {
            web.loadUrl(PANEL_URL)
        } else {
            web.restoreState(savedInstanceState)
        }
    }

    private fun guessFileName(url: String, contentDisposition: String?): String {
        if (!contentDisposition.isNullOrBlank()) {
            val m = Regex("""filename="([^"]+)"""").find(contentDisposition)
            if (m != null) return m.groupValues[1]
        }
        val last = Uri.parse(url).lastPathSegment
        return if (!last.isNullOrBlank() && last.contains(".")) last else "audio.ogg"
    }

    private fun showErrorPage() {
        val html = """
            <html><head><meta charset='utf-8'>
            <meta name='viewport' content='width=device-width,initial-scale=1'>
            <style>body{font-family:sans-serif;background:#0f1420;color:#e8ecf3;padding:24px;text-align:center}
            a{display:inline-block;margin-top:18px;background:#2b6cb0;color:#fff;padding:14px 26px;
            border-radius:8px;text-decoration:none;font-size:17px}</style></head>
            <body><h2>Không kết nối được tới Panel</h2>
            <p>Kiểm tra Tailscale trên điện thoại đã bật chưa,<br>rồi bấm thử lại.</p>
            <a href='$PANEL_URL'>Thử lại</a></body></html>
        """.trimIndent()
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        if (keyCode == KeyEvent.KEYCODE_BACK && web.canGoBack()) {
            web.goBack()
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    companion object {
        const val PANEL_HOST = "100.93.33.84"
        const val PANEL_URL = "http://100.93.33.84:18090/"
    }
}
