package vn.goldenfarm.nghe2

import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.media.MediaPlayer
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.AdapterView
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.File
import java.io.FileOutputStream
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.util.concurrent.Executors

/**
 * Panel Nghé — ban gop cua NghePanel NATIVE v2.0.5 vao Nghe2 v2.0.0:
 * toan bo man hinh quan tri nam trong PanelActivity, mo tu khu vuc
 * Cai dat (banh rang) cua Nghe2; man hinh chinh Nghe2 khong doi.
 * App goi thang HTTP API cua xiaozhi-panel (panel.py):
 *  - Dang nhap: POST /login (form password) -> cookie panel_session.
 *  - Trang thai + Cai dat: doc form HTML o GET / roi POST /save nhu
 *    trinh duyet (giu nguyen cfg_mtime, prompt_text, language_*).
 *  - Thu vien: GET /library (doc the libcard + MP3_PROVIDERS),
 *    /library/audio, /library/render, /library/voice, /library/add,
 *    /library/import, /library/delete.
 *  - Tao MP3: /library/mp3 + /library/mp3/url (lay bai tu URL) +
 *    /library/mp3/status + /library/mp3/parts + /library/mp3/part
 *    (nghe tung doan trong luc render) + /library/mp3/list +
 *    /library/mp3/file (nghe thu bang MediaPlayer, tai bang
 *    DownloadManager) + /library/mp3/delete.
 */

// ---------------------------------------------------------------- theme
object PanelTh {
    val BG = Color.parseColor("#0a0f1e")
    val BG2 = Color.parseColor("#0f1730")
    val SURFACE = 0x0EFFFFFF
    val BORDER = 0x1AFFFFFF
    val TEXT = Color.parseColor("#eef2ff")
    val MUTED = Color.parseColor("#94a3c4")
    val GREEN = Color.parseColor("#22c55e")
    val EMERALD = Color.parseColor("#10b981")
    val CYAN = Color.parseColor("#06b6d4")
    val BLUE = Color.parseColor("#3b82f6")
    val VIOLET = Color.parseColor("#8b5cf6")
    val PINK = Color.parseColor("#ec4899")
    val AMBER = Color.parseColor("#f59e0b")
    val RED = Color.parseColor("#ef4444")
    val AURORA = intArrayOf(GREEN, CYAN, VIOLET)

    fun glass(radiusPx: Float) = GradientDrawable().apply {
        setColor(SURFACE); cornerRadius = radiusPx; setStroke(1, BORDER)
    }

    fun gradBtn(colors: IntArray, radiusPx: Float) = GradientDrawable(
        GradientDrawable.Orientation.TL_BR, colors
    ).apply { cornerRadius = radiusPx }
}

// ---------------------------------------------------------------- http
data class PanelResp(val code: Int, val body: String, val location: String, val setCookie: String)

class PanelApi(var base: String) {
    @Volatile var cookie: String = ""

    private fun open(path: String, method: String, form: Map<String, String>?, readMs: Int): PanelResp {
        val conn = URL(base + path).openConnection() as HttpURLConnection
        conn.instanceFollowRedirects = false
        conn.connectTimeout = 15000
        conn.readTimeout = readMs
        conn.requestMethod = method
        if (cookie.isNotEmpty()) conn.setRequestProperty("Cookie", cookie)
        if (form != null) {
            val data = form.entries.joinToString("&") {
                URLEncoder.encode(it.key, "UTF-8") + "=" + URLEncoder.encode(it.value, "UTF-8")
            }
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/x-www-form-urlencoded")
            val bytes = data.toByteArray(Charsets.UTF_8)
            conn.setRequestProperty("Content-Length", bytes.size.toString())
            conn.outputStream.use { it.write(bytes) }
        }
        val code = conn.responseCode
        val stream = try {
            if (code >= 400) conn.errorStream else conn.inputStream
        } catch (e: Exception) {
            null
        }
        val body = try {
            stream?.let {
                BufferedReader(InputStreamReader(it, Charsets.UTF_8)).use { r -> r.readText() }
            } ?: ""
        } catch (e: Exception) {
            ""
        }
        val loc = conn.getHeaderField("Location") ?: ""
        val sc = conn.getHeaderField("Set-Cookie") ?: ""
        conn.disconnect()
        return PanelResp(code, body, loc, sc)
    }

    fun get(path: String, readMs: Int = 30000): PanelResp = open(path, "GET", null, readMs)
    fun post(path: String, form: Map<String, String>, readMs: Int = 30000): PanelResp =
        open(path, "POST", form, readMs)

    fun login(password: String): String? {
        val r = post("/login", mapOf("password" to password))
        if ((r.code == 302 || r.code == 303) && r.setCookie.contains("panel_session=")) {
            cookie = r.setCookie.split(";")[0].trim()
            return null
        }
        return if (r.code == 401) "Sai mật khẩu." else "Đăng nhập thất bại (HTTP ${r.code})."
    }

    fun authed(): Boolean = try {
        get("/admin").code == 200
    } catch (e: Exception) {
        false
    }
}

// ---------------------------------------------------------------- scrape
fun unesc(s: String): String {
    var out = s.replace("&lt;", "<").replace("&gt;", ">")
        .replace("&quot;", "\"").replace("&#39;", "'").replace("&apos;", "'")
        .replace("&nbsp;", " ")
    out = Regex("&#(\\d+);").replace(out) { m ->
        val n = m.groupValues[1].toIntOrNull()
        if (n != null && n in 0..0xFFFF) n.toChar().toString() else m.value
    }
    return out.replace("&amp;", "&")
}

fun stripTags(s: String): String {
    var out = s
    // Never surface CSS/JS/head content as an error message.
    for (tag in listOf("style", "script", "head", "title")) {
        out = out.replace(Regex("(?is)<$tag\\b[^>]*>.*?</$tag>"), " ")
    }
    return unesc(out.replace(Regex("<[^>]+>"), " "))
        .replace(Regex("\\s+"), " ").trim()
}

fun panelResultText(body: String): String {
    val trimmed = body.trim()
    if (trimmed.startsWith("{")) {
        try {
            val j = org.json.JSONObject(trimmed)
            j.optString("error").takeIf { it.isNotBlank() }?.let { return it }
            val lines = j.optJSONArray("lines")
            if (lines != null && lines.length() > 0) {
                return (0 until lines.length()).joinToString("\n") { lines.optString(it) }
            }
        } catch (_: Exception) { }
    }
    val marked = Regex("(?is)data-panel-result=['\"][^'\"]+['\"][^>]*>(.*?)</div>").find(body)?.groupValues?.get(1)
    if (marked != null) {
        val items = Regex("(?is)<li>(.*?)</li>").findAll(marked).map { stripTags(it.groupValues[1]) }.filter { it.isNotBlank() }.toList()
        if (items.isNotEmpty()) return items.joinToString("\n")
        stripTags(marked).takeIf { it.isNotBlank() }?.let { return it }
    }
    return stripTags(body).take(600)
}

class Field(val name: String) {
    var value: String = ""                 // text/hidden/textarea/password
    var options: MutableList<Pair<String, String>> = mutableListOf()  // select/radio: value->label
    var selected: String = ""              // select/radio current
    var kind: String = "text"              // hidden|text|password|select|radio|textarea
}

class FormModel {
    val fields = LinkedHashMap<String, Field>()
    fun get(name: String): Field? = fields[name]
}

private fun attr(tag: String, name: String): String {
    val m = Regex("""$name\s*=\s*(?:'([^']*)'|"([^"]*)")""").find(tag) ?: return ""
    return unesc(m.groupValues[1].ifEmpty { m.groupValues[2] })
}

fun parseSaveForm(html: String): FormModel {
    val model = FormModel()
    val formStart = html.indexOf("action='/save'")
    if (formStart < 0) return model
    val start = html.lastIndexOf("<form", formStart)
    val end = html.indexOf("</form>", formStart)
    if (start < 0 || end < 0) return model
    val region = html.substring(start, end)

    // preset-name spans in order of appearance (labels for radio cards)
    val presetNames = Regex("""<span class='preset-name'>(.*?)</span>""")
        .findAll(region).map { stripTags(it.groupValues[1]) }.toList()
    var presetIdx = 0

    // Moi loai the mot mau rieng: input la the don (chi toi dau '>'),
    // select/textarea gom ca noi dung toi the dong tuong ung. Mau gop
    // chung truoc day khien the <input> "nuot" moi thu cho toi </select>
    // hoac </textarea> ke tiep, lam mat cac field dung sau no trong form
    // (tts_provider, voice_sel_*, llm_model, prompt_text...).
    val tagRe = Regex("""<input\b[^>]*>|<select\b[^>]*>.*?</select>|<textarea\b[^>]*>.*?</textarea>""",
        RegexOption.DOT_MATCHES_ALL)
    for (m in tagRe.findAll(region)) {
        val tag = m.value
        val kind = when {
            tag.startsWith("<input") -> "input"
            tag.startsWith("<select") -> "select"
            else -> "textarea"
        }
        when (kind) {
            "input" -> {
                val name = attr(tag, "name")
                if (name.isEmpty()) continue
                val type = attr(tag, "type").ifEmpty { "text" }
                if (type == "submit" || type == "button") continue
                if (type == "radio") {
                    val f = model.fields.getOrPut(name) { Field(name).apply { this.kind = "radio" } }
                    val v = attr(tag, "value")
                    var label = v
                    val after = region.substring(m.range.last + 1)
                    if (after.startsWith("<span class='preset-name'>")) {
                        // Radio trong preset-card: nhan nam o span ngay sau the input
                        if (presetIdx < presetNames.size) {
                            label = presetNames[presetIdx]; presetIdx++
                        }
                    } else {
                        // Radio thuong (vd tts_provider): nhan la text ngay sau the input
                        val txt = Regex("""^\s*([^<]+)""").find(after)
                            ?.groupValues?.get(1)?.trim().orEmpty()
                        if (txt.isNotEmpty()) label = txt
                    }
                    f.options.add(v to label)
                    if (tag.contains("checked")) f.selected = v
                } else {
                    val f = model.fields.getOrPut(name) { Field(name) }
                    f.kind = type
                    f.value = attr(tag, "value")
                }
            }
            "select" -> {
                val name = attr(tag, "name")
                if (name.isEmpty()) continue
                val f = model.fields.getOrPut(name) { Field(name) }
                f.kind = "select"
                val optRe = Regex("""<option value='([^']*)'( selected)?>(.*?)</option>""",
                    RegexOption.DOT_MATCHES_ALL)
                for (om in optRe.findAll(tag)) {
                    val v = unesc(om.groupValues[1])
                    val lab = stripTags(om.groupValues[3])
                    f.options.add(v to lab)
                    if (om.groupValues[2].isNotEmpty()) f.selected = v
                }
                // KHONG tu mac dinh selected = option dau tien khi HTML
                // khong danh dau option nao: lam vay se khien mot lan Luu
                // khong cham vao field nay cung ghi de gia tri dau danh
                // sach len cau hinh (thay the im lang). regSpinner se chen
                // gia tri da parse len dau danh sach de round-trip nguyen ven.
            }
            "textarea" -> {
                val name = attr(tag, "name")
                if (name.isEmpty()) continue
                val f = model.fields.getOrPut(name) { Field(name) }
                f.kind = "textarea"
                val inner = Regex("""<textarea\b[^>]*>(.*?)</textarea>""",
                    RegexOption.DOT_MATCHES_ALL).find(tag)
                f.value = unesc(inner?.groupValues?.get(1) ?: "")
            }
        }
    }
    return model
}

data class LibItem(val id: String, val title: String, val meta: String)
data class Mp3Provider(val name: String, val cur: String, val voices: List<String>)

data class LibData(
    val items: List<LibItem>,
    val provs: List<Mp3Provider>,
    val types: List<Pair<String, String>>,
    val mp3Selected: String
)

fun parseLibrary(html: String): LibData {
    val items = mutableListOf<LibItem>()
    val cardRe = Regex(
        """<div class='libcard'><b>(.*?)</b> <span class='meta'>\[(.*?)\]</span>(.*?)</div>""",
        RegexOption.DOT_MATCHES_ALL
    )
    for (m in cardRe.findAll(html)) {
        val idm = Regex("""name='id' value='([^']+)'""").find(m.groupValues[3])
        val id = idm?.groupValues?.get(1) ?: continue
        items.add(LibItem(id, stripTags(m.groupValues[1]), stripTags(m.groupValues[2])))
    }
    // Provider TTS dang duoc bot dung (server cong bo MP3_SELECTED) — form
    // Tao MP3 phai chon san dung provider nay nhu panel web, khong mac
    // dinh ve provider dau tien trong danh sach.
    val mp3Selected = Regex("""var MP3_SELECTED="([^"]*)"""").find(html)
        ?.groupValues?.get(1) ?: ""
    var provs: List<Mp3Provider> = emptyList()
    val pm = Regex("""var MP3_PROVIDERS=(\[.*?\]);""", RegexOption.DOT_MATCHES_ALL).find(html)
    if (pm != null) {
        try {
            val arr = JSONArray(pm.groupValues[1])
            provs = (0 until arr.length()).map { i ->
                val o = arr.getJSONObject(i)
                val vs = o.optJSONArray("voices")
                Mp3Provider(
                    o.optString("name"), o.optString("cur"),
                    if (vs != null) (0 until vs.length()).map { vs.optString(it) } else emptyList()
                )
            }
        } catch (e: Exception) {
            provs = emptyList()
        }
    }
    val types = mutableListOf<Pair<String, String>>()
    val tm = Regex("""<select name='type'>(.*?)</select>""", RegexOption.DOT_MATCHES_ALL).find(html)
    if (tm != null) {
        for (om in Regex("""<option value='([^']*)'>(.*?)</option>""").findAll(tm.groupValues[1])) {
            types.add(unesc(om.groupValues[1]) to stripTags(om.groupValues[2]))
        }
    }
    return LibData(items, provs, types, mp3Selected)
}

// ---------------------------------------------------------------- activity
class PanelActivity : Activity() {

    private lateinit var api: PanelApi
    private lateinit var content: LinearLayout
    private lateinit var tabBar: LinearLayout
    private var tabButtons: List<Button> = emptyList()
    private var currentTab = 0
    private var pendingTab = 0

    // Van ban nhan qua Chia se / PROCESS_TEXT tu app khac (web, Zalo...)
    // — duong dua chu vao app KHONG qua clipboard, vi HyperOS chan app
    // cai ngoai doc clipboard (ke ca qua menu Dan cua he thong).
    private var pendingImport: String? = null
    private val io = Executors.newCachedThreadPool()
    private val ui = Handler(Looper.getMainLooper())
    private var player: MediaPlayer? = null
    private var playingLabel: String = ""
    @Volatile private var pollToken = 0

    // Nghe song song trong luc tao MP3: job render tung doan (part),
    // doan nao xong nghe doan do; render xong thi file MP3 nam o danh sach.
    private var streamJob: String = ""
    private var streamNext: Int = 0
    private var streamAvail: Int = 0
    private var streamTotal: Int = 0
    private var streamRenderDone: Boolean = false
    private var streamStatus: TextView? = null
    private var streamListHolder: LinearLayout? = null

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        handleImportIntent(intent)
        val prefs = getSharedPreferences("nghe2_panel", Context.MODE_PRIVATE)
        val base = prefs.getString("base_url", "http://13.238.115.254:18090")!!
        api = PanelApi(base)
        api.cookie = prefs.getString("cookie", "") ?: ""
        // Tab Giong mo khong mat khau; cac tab quan tri moi can dang nhap.
        showTabs(if (pendingImport != null) 4 else 0)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleImportIntent(intent)
        if (pendingImport != null && ::content.isInitialized) {
            selectTab(4)
        }
    }

    private fun handleImportIntent(intent: Intent?) {
        if (intent == null) return
        val text = when (intent.action) {
            Intent.ACTION_SEND -> intent.getStringExtra(Intent.EXTRA_TEXT)
            Intent.ACTION_PROCESS_TEXT ->
                intent.getStringExtra(Intent.EXTRA_PROCESS_TEXT)
            else -> null
        }?.trim()
        if (!text.isNullOrEmpty()) {
            pendingImport = text
            if (intent.action == Intent.ACTION_PROCESS_TEXT) {
                // Tra lai nguyen van cho app nguon — chi lay ban sao.
                val res = Intent()
                res.putExtra(Intent.EXTRA_PROCESS_TEXT, text)
                try {
                    setResult(RESULT_OK, res)
                } catch (e: Exception) {
                }
            }
        }
    }

    override fun onDestroy() {
        stopPlayer()
        pollToken++
        io.shutdownNow()
        super.onDestroy()
    }

    private fun bg(block: () -> Unit) {
        io.execute { try { block() } catch (e: Exception) { /* loi mang: man hinh tu xu ly */ } }
    }

    private fun runUi(block: () -> Unit) {
        ui.post { if (!isFinishing && !isDestroyed) block() }
    }

    private fun toast(msg: String) {
        runUi { Toast.makeText(this, msg, Toast.LENGTH_LONG).show() }
    }

    private fun clipboardText(): String {
        return try {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
            val clip = cm.primaryClip
            if (clip != null && clip.itemCount > 0) {
                clip.getItemAt(0).coerceToText(this)?.toString() ?: ""
            } else {
                ""
            }
        } catch (e: Exception) {
            ""
        }
    }

    private fun pasteInto(e: EditText) {
        e.requestFocus()
        // Duong 1: dan qua framework nhu app Ghi chu (onTextContextMenuItem)
        val before = e.text.length
        val ok = try {
            e.onTextContextMenuItem(android.R.id.paste)
        } catch (ex: Exception) {
            false
        }
        if (ok && e.text.length > before) {
            toast("Đã dán xong")
            return
        }
        // Duong 2: doc thang ClipboardManager
        val t = clipboardText()
        if (t.isNotEmpty()) {
            e.setText(t)
            e.setSelection(e.text.length)
            toast("Đã dán ${t.length} ký tự")
        } else {
            toast("App vẫn không đọc được clipboard. Hãy chạm-giữ vào ô chữ rồi chọn 'Dán' trong menu hiện lên.")
        }
    }

    private fun pasteButton(e: EditText): Button {
        val b = smallButton("📋 Dán văn bản đã sao chép") { pasteInto(e) }
        val lp = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(6)
        b.layoutParams = lp
        return b
    }

    private fun savePrefs() {
        getSharedPreferences("nghe2_panel", Context.MODE_PRIVATE).edit()
            .putString("base_url", api.base).putString("cookie", api.cookie).apply()
    }

    // ------------------------------------------------------------ widgets
    private fun rootLayout(): LinearLayout {
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.background = GradientDrawable(
            GradientDrawable.Orientation.TOP_BOTTOM, intArrayOf(PanelTh.BG, PanelTh.BG2)
        )
        return root
    }

    private fun label(text: String, size: Float = 14f, color: Int = PanelTh.TEXT, bold: Boolean = false): TextView {
        val t = TextView(this)
        t.text = text
        t.textSize = size
        t.setTextColor(color)
        if (bold) t.setTypeface(t.typeface, android.graphics.Typeface.BOLD)
        return t
    }

    private fun sectionTitle(text: String): TextView {
        val t = label(text, 16f, PanelTh.TEXT, true)
        t.setPadding(0, dp(14), 0, dp(6))
        return t
    }

    private fun fieldLabel(text: String): TextView {
        val t = label(text, 12.5f, PanelTh.MUTED)
        t.setPadding(0, dp(8), 0, dp(2))
        return t
    }

    private fun input(hint: String, value: String, password: Boolean = false, multi: Boolean = false): EditText {
        val e = EditText(this)
        e.hint = hint
        e.setText(value)
        e.textSize = 14.5f
        e.setTextColor(PanelTh.TEXT)
        e.setHintTextColor(PanelTh.MUTED)
        e.background = PanelTh.glass(dp(10).toFloat())
        e.setPadding(dp(10), dp(8), dp(10), dp(8))
        if (password) {
            e.inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        } else if (multi) {
            e.inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE
            e.minLines = 5
            e.gravity = Gravity.TOP
        }
        return e
    }

    private fun spinner(options: List<Pair<String, String>>, selected: String): Spinner {
        val s = Spinner(this)
        val labels = options.map { it.second }
        val ad = ArrayAdapter(this, android.R.layout.simple_spinner_item, labels)
        ad.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
        s.adapter = ad
        s.background = PanelTh.glass(dp(10).toFloat())
        val idx = options.indexOfFirst { it.first == selected }
        if (idx >= 0) s.setSelection(idx)
        return s
    }

    private fun spinnerValue(s: Spinner, options: List<Pair<String, String>>): String {
        val i = s.selectedItemPosition
        return if (i in options.indices) options[i].first else ""
    }

    private fun bigButton(text: String, colors: IntArray, onClick: () -> Unit): Button {
        val b = Button(this)
        b.text = text
        b.isAllCaps = false
        b.textSize = 15.5f
        b.setTextColor(Color.WHITE)
        b.background = PanelTh.gradBtn(colors, dp(14).toFloat())
        b.setOnClickListener { onClick() }
        val lp = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(50)
        )
        lp.topMargin = dp(12)
        b.layoutParams = lp
        return b
    }

    private fun smallButton(text: String, onClick: () -> Unit): Button {
        val b = Button(this)
        b.text = text
        b.isAllCaps = false
        b.textSize = 13.5f
        b.setTextColor(PanelTh.TEXT)
        b.background = PanelTh.glass(dp(10).toFloat())
        b.setOnClickListener { onClick() }
        return b
    }

    private fun card(): LinearLayout {
        val c = LinearLayout(this)
        c.orientation = LinearLayout.VERTICAL
        c.background = PanelTh.glass(dp(14).toFloat())
        c.setPadding(dp(12), dp(10), dp(12), dp(12))
        val lp = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(10)
        c.layoutParams = lp
        return c
    }

    private fun scrollOf(inner: LinearLayout): ScrollView {
        val sc = ScrollView(this)
        inner.setPadding(dp(14), dp(10), dp(14), dp(16))
        sc.addView(inner)
        return sc
    }

    private fun showLoading(msg: String) {
        val root = rootLayout()
        val t = label(msg, 15f, PanelTh.MUTED)
        t.gravity = Gravity.CENTER
        root.addView(t, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        setContentView(root)
    }

    // ------------------------------------------------------------ login
    private fun showLogin(error: String?) {
        val root = rootLayout()
        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.setPadding(dp(22), dp(30), dp(22), dp(22))
        col.addView(smallButton("← Giọng nói (không mật khẩu)") { showTabs(0) })
        col.addView(label("🐮 Nghé Panel", 24f, PanelTh.TEXT, true))
        col.addView(label("Quản trị bot Xiaozhi — chỉ khu vực này cần mật khẩu", 13f, PanelTh.MUTED))
        col.addView(fieldLabel("Địa chỉ panel"))
        val urlIn = input("", api.base)
        col.addView(urlIn)
        col.addView(fieldLabel("Mật khẩu panel"))
        val pwIn = input("", "", password = true)
        col.addView(pwIn)
        if (error != null) {
            val e = label(error, 13.5f, PanelTh.RED)
            e.setPadding(0, dp(10), 0, 0)
            col.addView(e)
        }
        val btn = bigButton("Đăng nhập", PanelTh.AURORA) {
            var base = urlIn.text.toString().trim().trimEnd('/')
            if (base.isNotEmpty() && !base.startsWith("http")) base = "http://$base"
            if (base.isNotEmpty()) api.base = base
            val pw = pwIn.text.toString()
            if (pw.isEmpty()) {
                toast("Chưa nhập mật khẩu")
            } else {
                showLoading("Đang đăng nhập…")
                bg {
                    val err = try {
                        api.login(pw)
                    } catch (e: Exception) {
                        "Không nối được panel: ${e.message}"
                    }
                    runUi {
                        if (err == null) {
                            savePrefs()
                            showTabs(pendingTab)
                        } else {
                            showLogin(err)
                        }
                    }
                }
            }
        }
        col.addView(btn)
        root.addView(col)
        setContentView(root)
    }

    // ------------------------------------------------------------ tabs
    private fun showTabs(initial: Int = 0) {
        val root = rootLayout()
        // Thanh dau trang: quay lai Nghe2 + tieu de khu vuc Panel.
        val header = LinearLayout(this)
        header.orientation = LinearLayout.HORIZONTAL
        header.setPadding(dp(10), dp(8), dp(10), dp(2))
        val backBtn = smallButton("← Nghe2") { finish() }
        header.addView(backBtn)
        val ttl = label("🐮 Panel Nghé", 16f, PanelTh.TEXT, true)
        ttl.setPadding(dp(10), dp(6), 0, 0)
        header.addView(ttl)
        root.addView(header)
        content = LinearLayout(this)
        content.orientation = LinearLayout.VERTICAL
        root.addView(content, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))

        tabBar = LinearLayout(this)
        tabBar.orientation = LinearLayout.HORIZONTAL
        tabBar.setBackgroundColor(0xCC0B1226.toInt())
        tabBar.setPadding(dp(6), dp(6), dp(6), dp(8))
        val names = listOf("Giọng", "Trạng thái", "Cài đặt", "Thư viện", "Tạo MP3")
        val icons = listOf(
            R.drawable.ic_tab_voice, R.drawable.ic_tab_status,
            R.drawable.ic_tab_settings, R.drawable.ic_tab_library,
            R.drawable.ic_tab_mp3
        )
        tabButtons = names.mapIndexed { i, name ->
            val b = Button(this)
            b.text = name
            b.textSize = 11.5f
            b.isAllCaps = false
            try {
                val d = resources.getDrawable(icons[i], theme)
                d?.setTint(PanelTh.TEXT)
                b.setCompoundDrawablesWithIntrinsicBounds(null, d, null, null)
            } catch (e: Exception) { /* icon loi thi chi hien chu */ }
            b.setOnClickListener { selectTab(i) }
            tabBar.addView(b, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            b
        }
        root.addView(tabBar)
        setContentView(root)
        selectTab(if (pendingImport != null) 4 else initial)
    }

    private fun selectTab(i: Int) {
        if (i > 0 && api.cookie.isEmpty()) {
            pendingTab = i
            showLogin(null)
            return
        }
        currentTab = i
        pollToken++
        stopPlayer()
        tabButtons.forEachIndexed { idx, b ->
            if (idx == i) {
                b.background = PanelTh.gradBtn(intArrayOf(PanelTh.GREEN, PanelTh.EMERALD), dp(10).toFloat())
                b.setTextColor(Color.WHITE)
            } else {
                b.background = PanelTh.glass(dp(10).toFloat())
                b.setTextColor(PanelTh.TEXT)
            }
        }
        when (i) {
            0 -> showVoice()
            1 -> showStatus()
            2 -> showSettings()
            3 -> showLibrary()
            4 -> showMp3()
        }
    }

    private fun setContent(view: View) {
        content.removeAllViews()
        content.addView(view, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
    }


    // ------------------------------------------------------------ voice tab (no password)
    data class VoiceProvider(val name: String, val label: String, val desc: String,
                             val voice: String, val voices: List<String>, val speed: Double)

    private fun showVoice() {
        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.addView(label("🎙 Giọng nói Nghé", 20f, PanelTh.TEXT, true))
        col.addView(label("Đổi giọng và tốc độ đọc ngay, không cần mật khẩu. Lưu xong áp dụng cho câu tiếp theo.", 13f, PanelTh.MUTED))
        val holder = LinearLayout(this)
        holder.orientation = LinearLayout.VERTICAL
        holder.addView(label("Đang tải giọng…", 13f, PanelTh.MUTED))
        col.addView(holder)
        setContent(scrollOf(col))
        bg {
            val r = try { api.get("/") } catch (e: Exception) { null }
            runUi {
                holder.removeAllViews()
                if (r == null || r.code != 200) {
                    holder.addView(label("Không nối được máy Nghé (AWS). Kiểm tra mạng rồi mở lại tab Giọng.", 13.5f, PanelTh.RED))
                    return@runUi
                }
                val pm = Regex("""const PROVIDERS=(\[.*?\]);""", RegexOption.DOT_MATCHES_ALL).find(r.body)
                val providers = mutableListOf<VoiceProvider>()
                if (pm != null) {
                    try {
                        val arr = JSONArray(pm.groupValues[1])
                        for (i in 0 until arr.length()) {
                            val o = arr.getJSONObject(i)
                            val vs = o.optJSONArray("voices")
                            providers.add(VoiceProvider(
                                o.optString("name"), o.optString("label", o.optString("name")),
                                o.optString("desc"), o.optString("voice"),
                                if (vs != null) (0 until vs.length()).map { vs.optString(it) } else emptyList(),
                                o.optDouble("speed", 1.0)))
                        }
                    } catch (e: Exception) { }
                }
                if (providers.isEmpty()) {
                    holder.addView(label("Máy Nghé chưa trả danh sách giọng.", 13.5f, PanelTh.RED))
                    return@runUi
                }
                val currentName = Regex("""value='([^']+)' checked""").find(r.body)?.groupValues?.get(1)
                    ?: providers[0].name
                val currentText = Regex("""id='vsCurrent'>([^<]*)<""").find(r.body)?.groupValues?.get(1) ?: ""
                val cur = label(currentText, 13.5f, PanelTh.GREEN, true)
                cur.setPadding(0, dp(8), 0, dp(2))
                holder.addView(cur)

                val card = card()
                holder.addView(card)
                card.addView(sectionTitle("1. Máy giọng"))
                val provOptions = providers.map { it.name to (it.label + if (it.desc.isNotEmpty()) " — " + it.desc else "") }
                val provSp = spinner(provOptions, currentName)
                card.addView(provSp)
                card.addView(sectionTitle("2. Giọng đọc"))
                val voiceHolder = LinearLayout(this)
                voiceHolder.orientation = LinearLayout.VERTICAL
                card.addView(voiceHolder)
                var voiceSp: Spinner? = null
                var voiceOptions: List<Pair<String, String>> = emptyList()

                card.addView(sectionTitle("3. Tốc độ đọc"))
                val speedVal = label("1.00×", 24f, PanelTh.GREEN, true)
                card.addView(speedVal)
                val seek = SeekBar(this)
                seek.max = 100
                seek.progress = 50
                card.addView(seek)
                fun speedNow(): Double = 0.5 + seek.progress / 100.0
                fun syncSpeed() { speedVal.text = String.format("%.2f×", speedNow()) }
                seek.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                    override fun onProgressChanged(sb: SeekBar?, pr: Int, fromUser: Boolean) {
                        // Buoc 0.05 nhu panel web
                        val snapped = (pr / 5) * 5
                        if (snapped != pr) sb?.progress = snapped
                        syncSpeed()
                    }
                    override fun onStartTrackingTouch(sb: SeekBar?) {}
                    override fun onStopTrackingTouch(sb: SeekBar?) {}
                })
                val presetRow = LinearLayout(this)
                presetRow.orientation = LinearLayout.HORIZONTAL
                for (v in listOf(0.75, 0.85, 1.0, 1.15, 1.3)) {
                    val b = smallButton(String.format("%.2f×", v)) {
                        seek.progress = ((v - 0.5) * 100).toInt(); syncSpeed()
                    }
                    presetRow.addView(b, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                }
                card.addView(presetRow)

                fun currentProvider(): VoiceProvider =
                    providers.firstOrNull { it.name == spinnerValue(provSp, provOptions) } ?: providers[0]
                fun rebuildVoices() {
                    val p = currentProvider()
                    voiceHolder.removeAllViews()
                    voiceOptions = (listOf(p.voice) + p.voices).distinct().filter { it.isNotEmpty() }
                        .map { it to it }
                    val vs = spinner(voiceOptions, p.voice)
                    voiceSp = vs
                    voiceHolder.addView(vs)
                    seek.progress = ((p.speed - 0.5) * 100).toInt().coerceIn(0, 100)
                    syncSpeed()
                }
                provSp.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                    override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) { rebuildVoices() }
                    override fun onNothingSelected(parent: AdapterView<*>?) {}
                }
                rebuildVoices()

                fun payload(): Map<String, String> = mapOf(
                    "provider" to currentProvider().name,
                    "voice" to (voiceSp?.let { spinnerValue(it, voiceOptions) } ?: ""),
                    "speed" to String.format(java.util.Locale.US, "%.2f", speedNow())
                )
                val previewBtn = bigButton("▶ Nghe thử", intArrayOf(PanelTh.BLUE, PanelTh.CYAN)) {
                    toast("Đang tạo giọng thử…")
                    val form = payload()
                    bg {
                        try {
                            val conn = URL(api.base + "/voice/preview").openConnection() as HttpURLConnection
                            conn.requestMethod = "POST"
                            conn.connectTimeout = 15000
                            conn.readTimeout = 60000
                            conn.doOutput = true
                            conn.setRequestProperty("Content-Type", "application/x-www-form-urlencoded")
                            val data = form.entries.joinToString("&") {
                                URLEncoder.encode(it.key, "UTF-8") + "=" + URLEncoder.encode(it.value, "UTF-8")
                            }
                            conn.outputStream.use { it.write(data.toByteArray(Charsets.UTF_8)) }
                            if (conn.responseCode != 200) throw Exception("HTTP ${conn.responseCode}")
                            val f = File(cacheDir, "voice-preview.wav")
                            conn.inputStream.use { inp -> FileOutputStream(f).use { inp.copyTo(it) } }
                            conn.disconnect()
                            runUi {
                                stopPlayer()
                                val mp = MediaPlayer()
                                player = mp
                                mp.setDataSource(f.absolutePath)
                                mp.setOnPreparedListener { it.start() }
                                mp.setOnCompletionListener { stopPlayer() }
                                mp.prepareAsync()
                                toast("Đang nghe thử ${form["voice"]} · ${form["speed"]}× (chưa lưu)")
                            }
                        } catch (e: Exception) {
                            toast("Không nghe thử được: ${e.message}")
                        }
                    }
                }
                card.addView(previewBtn)
                val saveBtn = bigButton("Lưu & áp dụng", intArrayOf(PanelTh.GREEN, PanelTh.EMERALD)) {
                    val form = payload()
                    bg {
                        val r2 = try { api.post("/voice/save", form) } catch (e: Exception) { null }
                        runUi {
                            val ok = r2 != null && r2.code == 200 &&
                                try { JSONObject(r2.body).optBoolean("ok") } catch (e: Exception) { false }
                            if (ok) {
                                cur.text = "Đang dùng: ${currentProvider().label} · ${form["voice"]} · ${form["speed"]}×"
                                toast("Đã áp dụng: ${form["voice"]} · ${form["speed"]}×. Câu tiếp theo Nghé dùng giọng này.")
                            } else {
                                toast("Lưu thất bại (HTTP ${r2?.code ?: 0}). Thử lại sau ít phút.")
                            }
                        }
                    }
                }
                card.addView(saveBtn)
            }
        }
    }

    // ------------------------------------------------------------ status tab
    private fun showStatus() {
        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.addView(label("📊 Trạng thái hệ thống", 18f, PanelTh.TEXT, true))
        val holder = LinearLayout(this)
        holder.orientation = LinearLayout.VERTICAL
        holder.addView(label("Đang tải…", 13f, PanelTh.MUTED))
        col.addView(holder)
        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        val refresh = smallButton("↻ Làm mới") { showStatus() }
        val logs = smallButton("📜 Xem log") { showLogs() }
        val out = smallButton("Đăng xuất") {
            bg { try { api.get("/logout") } catch (e: Exception) { } }
            api.cookie = ""
            savePrefs()
            showTabs(0)
        }
        row.addView(refresh, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(logs, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(out, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        col.addView(row)
        setContent(scrollOf(col))

        bg {
            val r = try { api.get("/admin") } catch (e: Exception) { null }
            runUi {
                holder.removeAllViews()
                if (r == null) {
                    holder.addView(label("Không nối được panel.", 13.5f, PanelTh.RED))
                    return@runUi
                }
                if (r.code != 200) {
                    holder.addView(label("Phiên đăng nhập hết hạn — hãy đăng xuất rồi đăng nhập lại.", 13.5f, PanelTh.RED))
                    return@runUi
                }
                val chips = Regex("""<span class='ctext'>(.*?)</span>""", RegexOption.DOT_MATCHES_ALL)
                    .findAll(r.body).map { stripTags(it.groupValues[1]) }.toList()
                for (c in chips) {
                    val t = label("• $c", 14f, PanelTh.TEXT)
                    t.setPadding(0, dp(3), 0, dp(3))
                    holder.addView(t)
                }
                val rows = Regex("""<tr><td>(.*?)</td><td>(.*?)</td></tr>""", RegexOption.DOT_MATCHES_ALL)
                    .findAll(r.body).toList()
                val c2 = card()
                for (m in rows) {
                    val k = stripTags(m.groupValues[1])
                    val v = stripTags(m.groupValues[2])
                    val line = LinearLayout(this@PanelActivity)
                    line.orientation = LinearLayout.HORIZONTAL
                    val kt = label(k, 12.5f, PanelTh.MUTED)
                    line.addView(kt, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 2f))
                    val vt = label(v, 12.5f, PanelTh.TEXT)
                    line.addView(vt, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 3f))
                    line.setPadding(0, dp(3), 0, dp(3))
                    c2.addView(line)
                }
                if (rows.isNotEmpty()) holder.addView(c2)
            }
        }
    }

    private fun showLogs() {
        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.addView(smallButton("← Quay lại") { showStatus() })
        val txt = label("Đang tải log…", 11.5f, PanelTh.TEXT)
        txt.typeface = android.graphics.Typeface.MONOSPACE
        col.addView(txt)
        setContent(scrollOf(col))
        bg {
            val r = try { api.get("/logs") } catch (e: Exception) { null }
            runUi {
                if (r != null && r.code == 200) {
                    val m = Regex("""<pre>(.*?)</pre>""", RegexOption.DOT_MATCHES_ALL).find(r.body)
                    txt.text = if (m != null) unesc(m.groupValues[1]) else "(không có log)"
                } else {
                    txt.text = "Không tải được log."
                }
            }
        }
    }

    // ------------------------------------------------------------ player
    private fun playUrl(url: String, labelText: String, onDone: () -> Unit) {
        stopPlayer()
        try {
            val mp = MediaPlayer()
            player = mp
            playingLabel = labelText
            mp.setDataSource(this, Uri.parse(url), mapOf("Cookie" to api.cookie))
            mp.setOnPreparedListener { it.start(); toast("▶ $labelText") }
            mp.setOnCompletionListener { stopPlayer(); onDone() }
            mp.setOnErrorListener { _, _, _ -> stopPlayer(); toast("Lỗi phát audio"); true }
            mp.prepareAsync()
        } catch (e: Exception) {
            toast("Lỗi phát: ${e.message}")
        }
    }

    private fun stopPlayer() {
        try {
            player?.stop()
        } catch (e: Exception) { }
        try {
            player?.release()
        } catch (e: Exception) { }
        player = null
        playingLabel = ""
    }

    // ------------------------------------------------------------ settings tab
    private var formModel: FormModel? = null
    private var personaEdit: EditText? = null

    private fun showSettings() {
        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.addView(label("⚙️ Cài đặt bot", 18f, PanelTh.TEXT, true))
        val holder = LinearLayout(this)
        holder.orientation = LinearLayout.VERTICAL
        holder.addView(label("Đang tải cấu hình…", 13f, PanelTh.MUTED))
        col.addView(holder)
        setContent(scrollOf(col))
        bg {
            val r = try { api.get("/admin") } catch (e: Exception) { null }
            runUi {
                holder.removeAllViews()
                if (r == null || r.code != 200) {
                    holder.addView(label("Không tải được cấu hình (phiên hết hạn?).", 13.5f, PanelTh.RED))
                    return@runUi
                }
                val model = parseSaveForm(r.body)
                formModel = model
                buildSettingsForm(holder, model)
            }
        }
    }

    private fun radioGroupOf(
        parent: LinearLayout, f: Field, title: String
    ): RadioGroup {
        parent.addView(sectionTitle(title))
        val g = RadioGroup(this)
        g.orientation = RadioGroup.VERTICAL
        for ((v, lab) in f.options) {
            val rb = RadioButton(this)
            rb.text = lab
            rb.tag = v
            rb.setTextColor(PanelTh.TEXT)
            rb.textSize = 14.5f
            rb.id = View.generateViewId()
            g.addView(rb)
            if (v == f.selected) g.check(rb.id)
        }
        parent.addView(g)
        return g
    }

    private fun radioValue(g: RadioGroup): String {
        val id = g.checkedRadioButtonId
        if (id < 0) return ""
        return (g.findViewById<RadioButton>(id)?.tag as? String) ?: ""
    }

    private fun buildSettingsForm(holder: LinearLayout, model: FormModel) {
        val getters = mutableMapOf<String, () -> String>()

        fun regText(parent: LinearLayout, name: String, title: String, hint: String, password: Boolean = false) {
            val f = model.get(name) ?: return
            parent.addView(fieldLabel(title))
            val e = input(hint, f.value, password)
            parent.addView(e)
            getters[name] = { e.text.toString() }
        }

        fun regSpinner(parent: LinearLayout, name: String, title: String) {
            val f = model.get(name) ?: return
            parent.addView(fieldLabel(title))
            // Logic chon lanh manh (v2.0.2): gia tri da parse ma khong nam
            // trong danh sach option thi chen len dau lam option rieng —
            // widget hien dung gia tri goc va gui lai dung gia tri do khi
            // nguoi dung khong cham vao. Khong bao gio tu thay bang option
            // dau tien cua danh sach.
            val eff = if (f.options.any { it.first == f.selected }) f.options
                else listOf(f.selected to f.selected.ifEmpty { "— chưa đặt —" }) + f.options
            val s = spinner(eff, f.selected)
            parent.addView(s)
            getters[name] = { spinnerValue(s, eff) }
        }

        // Moi module (ASR / LLM / TTS) mot khoi card rieng, tach biet ro rang
        fun moduleCard(): LinearLayout {
            val card = LinearLayout(this)
            card.orientation = LinearLayout.VERTICAL
            card.background = PanelTh.glass(dp(14).toFloat())
            card.setPadding(dp(12), dp(4), dp(12), dp(12))
            val lp = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            )
            lp.setMargins(0, dp(6), 0, dp(10))
            holder.addView(card, lp)
            return card
        }

        // ASR — khoi rieng
        val asrCard = moduleCard()
        val asrPreset = model.get("asr_preset")
        if (asrPreset != null) {
            val g = radioGroupOf(asrCard, asrPreset, "🎙 Nghe (ASR)")
            getters["asr_preset"] = { radioValue(g) }
        }
        regSpinner(asrCard, "asr_model", "Model ASR (khi Tùy chỉnh)")
        regText(asrCard, "asr_model_custom", "hoặc model ASR khác", "")
        regText(asrCard, "asr_base_url", "base_url ASR", "")
        regText(asrCard, "asr_apikey", "Thay API key ASR (để trống = giữ nguyên)", "", password = true)

        // LLM — khoi rieng
        if (model.get("llm_model") != null) {
            val llmCard = moduleCard()
            llmCard.addView(sectionTitle("🧠 Bộ não (LLM)"))
            // Preset la nguon su that: chon OpenAI GPT-6 Luna thi panel tu doi
            // du model+base+key rieng. Thieu truong nay app gui ngam preset cu
            // va key OpenAI bi ghi de vao cau hinh Gemini (31/12/2026).
            regSpinner(llmCard, "llm_preset", "Preset LLM (đang dùng hiện ở lựa chọn đầu)")
            // [2.1.3] Ba o key rieng tung nha + panel tu nhan dien loai
            // key theo dinh dang: nhap key vao o nao cung tu keo dung
            // preset/model/route, khong lech duong nhu 31/12/2026.
            regText(llmCard, "llm_gemini_pro_apikey", "Gemini cá nhân API key riêng (AQ.…/AIza…; để trống = dùng key đã lưu)", "", password = true)
            regText(llmCard, "llm_openai_apikey", "OpenAI API key riêng (chỉ khi chọn Luna; để trống = dùng key đã lưu)", "", password = true)
            regSpinner(llmCard, "llm_model", "Model LLM")
            regText(llmCard, "llm_model_custom", "hoặc model LLM khác", "")
            regSpinner(llmCard, "llm_base_url", "base_url (route)")
            regText(llmCard, "llm_base_url_custom", "hoặc base_url khác", "")
            regText(llmCard, "llm_apikey", "API key 9Router riêng (sk-… ngắn; để trống = giữ nguyên)", "", password = true)
        } else {
            holder.addView(label("🧠 LLM không phải loại openai — panel chỉ hiển thị, xem ở tab Trạng thái.", 13f, PanelTh.MUTED))
        }

        // TTS — khoi rieng (giong doc cua BOT; khac voi giong o tab Tao MP3)
        val ttsProvider = model.get("tts_provider")
        if (ttsProvider != null) {
            val ttsCard = moduleCard()
            val g = radioGroupOf(ttsCard, ttsProvider, "🔊 Giọng nói (TTS) — chọn provider đang dùng")
            getters["tts_provider"] = { radioValue(g) }
            val blockNames = model.fields.keys
                .filter { it.startsWith("voice_sel_") }
                .map { it.removePrefix("voice_sel_") }
            for (name in blockNames) {
                ttsCard.addView(fieldLabel("— Provider: $name"))
                regSpinner(ttsCard, "voice_sel_$name", "Giọng đọc — $name")
                regText(ttsCard, "voice_$name", "hoặc nhập giọng khác — $name", "")
                regText(ttsCard, "language_$name", "language (BẮT BUỘC) — $name", "")
                regText(ttsCard, "apikey_$name", "Thay API key — $name (để trống = giữ nguyên)", "", password = true)
            }
        }

        // Search
        val searchPreset = model.get("search_preset")
        if (searchPreset != null) {
            val g = radioGroupOf(holder, searchPreset, "🔎 Nguồn tìm kiếm web")
            getters["search_preset"] = { radioValue(g) }
        }

        // VAD
        regText(holder, "vad_min_silence", "VAD — im lặng tối thiểu (ms, 300–1000)", "")

        // Persona
        val prompt = model.get("prompt_text")
        if (prompt != null) {
            holder.addView(sectionTitle("📝 Persona (prompt hệ thống)"))
            val pe = input("", prompt.value, multi = true)
            pe.minLines = 8
            holder.addView(pe)
            holder.addView(pasteButton(pe))
            personaEdit = pe
            getters["prompt_text"] = { pe.text.toString() }
        }

        val save = bigButton("💾 Lưu & Áp dụng (server khởi động lại)", PanelTh.AURORA) {
            // Kiem tra language bat buoc
            val missingLang = model.fields.keys
                .filter { it.startsWith("language_") }
                .firstOrNull { (getters[it]?.invoke() ?: "").trim().isEmpty() }
            if (missingLang != null) {
                toast("Trường language của ${missingLang.removePrefix("language_")} đang trống — bot sẽ nói tiếng Trung, không lưu được.")
            } else {
                AlertDialog.Builder(this)
                    .setTitle("Lưu & Áp dụng?")
                    .setMessage("Server Xiaozhi sẽ khởi động lại để áp dụng (khoảng 10–30 giây).")
                    .setPositiveButton("Lưu") { _, _ -> doSave(model, getters) }
                    .setNegativeButton("Huỷ", null)
                    .show()
            }
        }
        holder.addView(save)
        holder.addView(label(
            "Các trường không hiện ở đây được giữ nguyên theo cấu hình hiện tại.",
            11.5f, PanelTh.MUTED
        ))
    }

    private fun doSave(model: FormModel, getters: Map<String, () -> String>) {
        val payload = LinkedHashMap<String, String>()
        // Truong an + truong khong render: gui lai nguyen gia tri da doc
        for ((name, f) in model.fields) {
            payload[name] = when {
                getters.containsKey(name) -> getters[name]!!.invoke()
                f.kind == "select" || f.kind == "radio" -> f.selected
                else -> f.value
            }
        }
        showLoading("Đang lưu & khởi động lại server…")
        bg {
            val r = try {
                api.post("/save", payload + ("api" to "1"), readMs = 150000)
            } catch (e: Exception) {
                null
            }
            runUi {
                showTabs(2)
                selectTab(1)
                when {
                    r == null -> toast("Không nối được panel khi lưu.")
                    r.body.contains("Đã lưu và áp dụng xong") -> {
                        val lines = listOf(panelResultText(r.body))
                        AlertDialog.Builder(this@PanelActivity)
                            .setTitle("✅ Đã lưu & áp dụng")
                            .setMessage(lines.joinToString("\n").ifEmpty { "Đã lưu xong." })
                            .setPositiveButton("OK", null)
                            .show()
                    }
                    else -> {
                        val text = panelResultText(r.body)
                        AlertDialog.Builder(this@PanelActivity)
                            .setTitle("Lưu thất bại")
                            .setMessage(text)
                            .setPositiveButton("OK", null)
                            .show()
                    }
                }
            }
        }
    }

    // ------------------------------------------------------------ library tab
    private var libProviders: List<Mp3Provider> = emptyList()
    private var libTypes: List<Pair<String, String>> = emptyList()
    private var libSelectedProvider: String = ""

    private fun showLibrary() {
        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.addView(label("📚 Thư viện mẫu", 18f, PanelTh.TEXT, true))
        val holder = LinearLayout(this)
        holder.orientation = LinearLayout.VERTICAL
        holder.addView(label("Đang tải…", 13f, PanelTh.MUTED))
        col.addView(holder)
        setContent(scrollOf(col))
        loadLibrary(holder)
    }

    private fun loadLibrary(holder: LinearLayout) {
        bg {
            val r = try { api.get("/library") } catch (e: Exception) { null }
            runUi {
                holder.removeAllViews()
                if (r == null || r.code != 200) {
                    holder.addView(label("Không tải được thư viện.", 13.5f, PanelTh.RED))
                    return@runUi
                }
                val (items, provs, types) = parseLibrary(r.body)
                libProviders = provs
                libTypes = types
                buildAddForms(holder)
                holder.addView(sectionTitle("Đang có ${items.size} mẫu"))
                if (items.isEmpty()) {
                    holder.addView(label("Thư viện đang trống.", 13f, PanelTh.MUTED))
                }
                for (it in items) {
                    holder.addView(libCard(holder, it))
                }
            }
        }
    }

    private fun buildAddForms(holder: LinearLayout) {
        val addBtn = smallButton("➕ Thêm truyện/thơ (dán văn bản)") { }
        val formBox = LinearLayout(this)
        formBox.orientation = LinearLayout.VERTICAL
        formBox.visibility = View.GONE
        val titleIn = input("Tiêu đề", "")
        val typeSp = spinner(
            if (libTypes.isNotEmpty()) libTypes else listOf("khac" to "Văn bản"), "khac"
        )
        val contentIn = input("Dán nguyên văn truyện / thơ…", "", multi = true)
        formBox.addView(fieldLabel("Tiêu đề"))
        formBox.addView(titleIn)
        formBox.addView(fieldLabel("Loại"))
        formBox.addView(typeSp)
        formBox.addView(fieldLabel("Nội dung (ít nhất 20 ký tự)"))
        formBox.addView(contentIn)
        formBox.addView(pasteButton(contentIn))
        formBox.addView(bigButton("Thêm vào thư viện", intArrayOf(PanelTh.GREEN, PanelTh.EMERALD)) {
            val title = titleIn.text.toString().trim()
            val content = contentIn.text.toString().trim()
            if (title.isEmpty() || content.length < 20) {
                toast("Cần tiêu đề và nội dung ít nhất 20 ký tự")
            } else {
                bg {
                    val rr = try {
                        api.post("/library/add", mapOf(
                            "title" to title,
                            "type" to spinnerValue(typeSp, libTypes),
                            "content" to content
                        ))
                    } catch (e: Exception) { null }
                    runUi {
                        if (rr != null && (rr.code == 302 || rr.code == 303)) {
                            toast("Đã thêm: $title")
                            showLibrary()
                        } else {
                            toast("Thêm thất bại")
                        }
                    }
                }
            }
        })
        val urlBtn = smallButton("🔗 Thêm bằng URL") { }
        val urlBox = LinearLayout(this)
        urlBox.orientation = LinearLayout.VERTICAL
        urlBox.visibility = View.GONE
        val urlIn = input("https://…", "")
        val urlTitleIn = input("Tiêu đề (để trống = lấy tiêu đề trang)", "")
        urlBox.addView(fieldLabel("URL bài viết"))
        urlBox.addView(urlIn)
        urlBox.addView(pasteButton(urlIn))
        urlBox.addView(fieldLabel("Tiêu đề (tuỳ chọn)"))
        urlBox.addView(urlTitleIn)
        urlBox.addView(bigButton("Tải về và thêm", intArrayOf(PanelTh.CYAN, PanelTh.BLUE)) {
            val u = urlIn.text.toString().trim()
            if (!u.startsWith("http")) {
                toast("URL phải bắt đầu bằng http:// hoặc https://")
            } else {
                toast("Đang tải trang…")
                bg {
                    val rr = try {
                        api.post("/library/import", mapOf(
                            "url" to u,
                            "title" to urlTitleIn.text.toString().trim(),
                            "type" to "khac"
                        ), readMs = 90000)
                    } catch (e: Exception) { null }
                    runUi {
                        if (rr != null && (rr.code == 302 || rr.code == 303)) {
                            toast("Đã thêm từ URL")
                            showLibrary()
                        } else {
                            toast("Không thêm được: " + (rr?.let { stripTags(it.body).take(160) } ?: "lỗi mạng"))
                        }
                    }
                }
            }
        })
        addBtn.setOnClickListener {
            formBox.visibility = if (formBox.visibility == View.GONE) View.VISIBLE else View.GONE
        }
        urlBtn.setOnClickListener {
            urlBox.visibility = if (urlBox.visibility == View.GONE) View.VISIBLE else View.GONE
        }
        holder.addView(addBtn)
        holder.addView(formBox)
        holder.addView(urlBtn)
        holder.addView(urlBox)
    }

    private fun libCard(holder: LinearLayout, it: LibItem): LinearLayout {
        val c = card()
        c.addView(label(it.title, 15f, PanelTh.TEXT, true))
        c.addView(label(it.meta, 12f, PanelTh.MUTED))
        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        val playBtn = smallButton("🔊 Nghe") { }
        val voiceBtn = smallButton("🎙 Giọng") { showVoiceDialog(it) }
        val delBtn = smallButton("Xoá") {
            AlertDialog.Builder(this)
                .setTitle("Xoá mẫu này?")
                .setMessage(it.title)
                .setPositiveButton("Xoá") { _, _ ->
                    bg {
                        try { api.post("/library/delete", mapOf("id" to it.id)) } catch (e: Exception) { }
                        runUi { toast("Đã xoá"); showLibrary() }
                    }
                }
                .setNegativeButton("Huỷ", null)
                .show()
        }
        playBtn.setOnClickListener { _ -> toggleLibPlay(it, playBtn) }
        row.addView(playBtn, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(voiceBtn, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(delBtn, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        c.addView(row)
        return c
    }

    private fun toggleLibPlay(it: LibItem, btn: Button) {
        if (player != null && playingLabel == "lib:${it.id}") {
            stopPlayer()
            btn.text = "🔊 Nghe"
            return
        }
        btn.text = "⏳ Đang kiểm tra…"
        bg {
            val info = try {
                val r = api.get("/library/audio?item=${it.id}")
                if (r.code == 200) JSONObject(r.body) else null
            } catch (e: Exception) { null }
            if (info == null) {
                runUi { btn.text = "🔊 Nghe"; toast("Không lấy được thông tin audio") }
                return@bg
            }
            val total = info.optInt("total_chunks", 0)
            val have = info.optInt("have", 0)
            if (total == 0) {
                runUi { btn.text = "🔊 Nghe"; toast("Mẫu này chưa chia được audio") }
                return@bg
            }
            if (have < total) {
                try { api.post("/library/render", mapOf("item" to it.id)) } catch (e: Exception) { }
                val token = ++pollToken
                pollRender(it, btn, token)
            } else {
                runUi { playChunks(it, 0, total, btn) }
            }
        }
    }

    private fun pollRender(it: LibItem, btn: Button, token: Int) {
        ui.postDelayed({
            if (token != pollToken || currentTab != 3) return@postDelayed
            bg {
                val st = try {
                    val r = api.get("/library/render/status?item=${it.id}")
                    if (r.code == 200) JSONObject(r.body) else null
                } catch (e: Exception) { null }
                runUi {
                    if (token != pollToken) return@runUi
                    if (st == null) {
                        btn.text = "🔊 Nghe"
                        return@runUi
                    }
                    val state = st.optString("state")
                    val done = st.optInt("done", 0)
                    val total = st.optInt("total", 0)
                    when (state) {
                        "done" -> playChunks(it, 0, total, btn)
                        "error" -> {
                            btn.text = "🔊 Nghe"
                            toast("Tạo audio lỗi: ${st.optString("error")}")
                        }
                        else -> {
                            btn.text = "⏳ Đang tạo $done/$total…"
                            pollRender(it, btn, token)
                        }
                    }
                }
            }
        }, 2000)
    }

    private fun playChunks(it: LibItem, idx: Int, total: Int, btn: Button) {
        if (idx >= total) {
            btn.text = "🔊 Nghe"
            return
        }
        btn.text = "⏹ Dừng (${idx + 1}/$total)"
        val url = "${api.base}/library/audio/file?item=${it.id}&chunk=$idx"
        stopPlayer()
        try {
            val mp = MediaPlayer()
            player = mp
            playingLabel = "lib:${it.id}"
            mp.setDataSource(this, Uri.parse(url), mapOf("Cookie" to api.cookie))
            mp.setOnPreparedListener { p -> p.start() }
            mp.setOnCompletionListener { _ ->
                stopPlayer()
                if (currentTab == 2) playChunks(it, idx + 1, total, btn) else btn.text = "🔊 Nghe"
            }
            mp.setOnErrorListener { _, _, _ ->
                stopPlayer(); btn.text = "🔊 Nghe"; toast("Lỗi phát đoạn ${idx + 1}"); true
            }
            mp.prepareAsync()
        } catch (e: Exception) {
            btn.text = "🔊 Nghe"
            toast("Lỗi phát: ${e.message}")
        }
        btn.setOnClickListener { _ ->
            if (player != null && playingLabel == "lib:${it.id}") {
                stopPlayer()
                btn.text = "🔊 Nghe"
                btn.setOnClickListener { _ -> toggleLibPlay(it, btn) }
            }
        }
    }

    private fun showVoiceDialog(it: LibItem) {
        if (libProviders.isEmpty()) {
            toast("Chưa tải được danh sách giọng")
            return
        }
        // Lay giong rieng DA LUU cua mau nay truoc (endpoint /library/audio
        // tra tts_provider + tts_voice cua item va giong hieu luc). Ban cu
        // mo dialog o trang thai "Mac dinh" bat ke item dang dat giong gi —
        // mo ra xem roi bam Luu la xoa mat giong rieng ma khong hay biet.
        bg {
            val info = try {
                val r = api.get("/library/audio?item=${it.id}")
                if (r.code == 200) JSONObject(r.body) else null
            } catch (e: Exception) { null }
            runUi { showVoiceDialogLoaded(it, info) }
        }
    }

    private fun showVoiceDialogLoaded(it: LibItem, info: JSONObject?) {
        val curProv = info?.optString("tts_provider") ?: ""
        val curVoice = info?.optString("tts_voice") ?: ""
        val effVoice = info?.optString("voice") ?: ""
        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.setPadding(dp(16), dp(8), dp(16), dp(8))
        col.addView(label(
            "Hiện tại: " + (if (curProv.isEmpty()) "mặc định của bot" else "$curProv / $curVoice") +
                (if (curProv.isEmpty() && effVoice.isNotEmpty()) " (giọng: $effVoice)" else ""),
            12.5f, PanelTh.MUTED))
        var provOptions = listOf("" to "Mặc định của bot") + libProviders.map { p -> p.name to p.name }
        if (curProv.isNotEmpty() && provOptions.none { o -> o.first == curProv }) {
            provOptions = provOptions + (curProv to curProv)
        }
        val provSp = spinner(provOptions, curProv)
        col.addView(fieldLabel("Nhà cung cấp"))
        col.addView(provSp)
        val voiceHolder = LinearLayout(this)
        voiceHolder.orientation = LinearLayout.VERTICAL
        col.addView(voiceHolder)
        var voiceSp: Spinner? = null
        var voiceOptions: List<Pair<String, String>> = emptyList()
        fun fillVoices() {
            voiceHolder.removeAllViews()
            val pName = spinnerValue(provSp, provOptions)
            val p = libProviders.firstOrNull { x -> x.name == pName }
            // Dang o dung provider da luu cua item -> chon san giong rieng
            // da luu; provider khac -> giong hien tai cua provider do.
            val want = if (pName == curProv && curVoice.isNotEmpty()) curVoice else (p?.cur ?: "")
            voiceOptions = if (p == null) {
                emptyList()
            } else {
                (listOf(want, p.cur) + p.voices).distinct().filter { v -> v.isNotEmpty() }
                    .map { v -> v to v }
            }
            if (voiceOptions.isNotEmpty()) {
                voiceHolder.addView(fieldLabel("Giọng đọc"))
                val vs = spinner(voiceOptions, want)
                voiceSp = vs
                voiceHolder.addView(vs)
            } else {
                voiceSp = null
            }
        }
        provSp.onItemSelectedListener = object : android.widget.AdapterView.OnItemSelectedListener {
            override fun onItemSelected(
                parent: android.widget.AdapterView<*>?, view: View?, position: Int, id: Long
            ) { fillVoices() }

            override fun onNothingSelected(parent: android.widget.AdapterView<*>?) { }
        }
        fillVoices()
        AlertDialog.Builder(this)
            .setTitle("Giọng riêng cho: ${it.title}")
            .setView(col)
            .setPositiveButton("Lưu") { _, _ ->
                val prov = spinnerValue(provSp, provOptions)
                val voice = if (voiceSp != null) spinnerValue(voiceSp!!, voiceOptions) else ""
                bg {
                    val r = try {
                        api.post("/library/voice", mapOf(
                            "id" to it.id, "provider" to prov, "voice" to voice
                        ))
                    } catch (e: Exception) { null }
                    runUi {
                        if (r != null && r.code == 200) {
                            toast("Đã đặt giọng riêng (audio cũ sẽ được tạo lại khi nghe)")
                        } else {
                            toast("Đặt giọng thất bại")
                        }
                    }
                }
            }
            .setNegativeButton("Huỷ", null)
            .show()
    }

    // ------------------------------------------------------------ mp3 tab
    private fun showMp3() {
        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.addView(label("🎙 Tạo MP3 từ văn bản", 18f, PanelTh.TEXT, true))
        val holder = LinearLayout(this)
        holder.orientation = LinearLayout.VERTICAL
        holder.addView(label("Đang tải…", 13f, PanelTh.MUTED))
        col.addView(holder)
        setContent(scrollOf(col))
        bg {
            val r = try { api.get("/library") } catch (e: Exception) { null }
            runUi {
                holder.removeAllViews()
                if (r == null || r.code != 200) {
                    holder.addView(label("Không tải được dữ liệu giọng.", 13.5f, PanelTh.RED))
                    return@runUi
                }
                val libData = parseLibrary(r.body)
                libProviders = libData.provs
                libSelectedProvider = libData.mp3Selected
                buildMp3Form(holder, libData.provs)
            }
        }
    }

    private fun buildMp3Form(holder: LinearLayout, provs: List<Mp3Provider>) {
        val titleIn = input("vd: Thong bao hop phu huynh", "")
        holder.addView(fieldLabel("Tiêu đề (tên file)"))
        holder.addView(titleIn)
        val textIn = input("Dán văn bản cần đọc…", "", multi = true)
        holder.addView(fieldLabel("Văn bản"))
        holder.addView(textIn)
        holder.addView(pasteButton(textIn))
        val urlIn = input("https://… (báo, truyện)", "")
        holder.addView(fieldLabel("Hoặc URL bài viết — có URL thì ưu tiên URL"))
        holder.addView(urlIn)
        val imp = pendingImport
        if (imp != null) {
            pendingImport = null
            textIn.setText(imp)
            textIn.setSelection(textIn.text.length)
            toast("Đã nhận ${imp.length} ký tự được chia sẻ — kiểm tra rồi bấm Chuyển thành MP3")
        }
        val provOptions = provs.map { it.name to it.name }
        // Chon san provider bot dang dung (MP3_SELECTED) nhu panel web;
        // truoc day mac dinh ve provider dau tien trong danh sach -> tao
        // MP3 sai nguoi doc khi nguoi dung khong cham vao o nay.
        val provSp = spinner(provOptions,
            if (provOptions.any { it.first == libSelectedProvider }) libSelectedProvider
            else provOptions.firstOrNull()?.first ?: "")
        holder.addView(fieldLabel("Nhà cung cấp giọng"))
        holder.addView(provSp)
        val voiceHolder = LinearLayout(this)
        voiceHolder.orientation = LinearLayout.VERTICAL
        holder.addView(voiceHolder)
        var voiceSp: Spinner? = null
        var voiceOptions: List<Pair<String, String>> = emptyList()
        fun fillVoices() {
            voiceHolder.removeAllViews()
            val p = provs.firstOrNull { it.name == spinnerValue(provSp, provOptions) }
            voiceOptions = if (p == null) {
                emptyList()
            } else {
                (listOf(p.cur) + p.voices).distinct().filter { it.isNotEmpty() }.map { v -> v to v }
            }
            if (voiceOptions.isNotEmpty()) {
                voiceHolder.addView(fieldLabel("Giọng đọc"))
                val vs = spinner(voiceOptions, p?.cur ?: "")
                voiceSp = vs
                voiceHolder.addView(vs)
            } else {
                voiceSp = null
            }
        }
        provSp.onItemSelectedListener = object : android.widget.AdapterView.OnItemSelectedListener {
            override fun onItemSelected(
                parent: android.widget.AdapterView<*>?, view: View?, position: Int, id: Long
            ) { fillVoices() }

            override fun onNothingSelected(parent: android.widget.AdapterView<*>?) { }
        }
        fillVoices()
        val speedOptions = listOf(
            "" to "Mặc định theo Cài đặt", "0.75" to "0.75× — chậm rãi", "0.85" to "0.85×",
            "1" to "1× — bình thường", "1.15" to "1.15×", "1.3" to "1.3×", "1.5" to "1.5× — nhanh"
        )
        val speedSp = spinner(speedOptions, "")
        holder.addView(fieldLabel("Tốc độ đọc"))
        holder.addView(speedSp)
        val status = label("", 13f, PanelTh.MUTED)
        val listHolder = LinearLayout(this)
        listHolder.orientation = LinearLayout.VERTICAL
        val genBtn = bigButton("🎙 Chuyển thành MP3", PanelTh.AURORA) {
            val url = urlIn.text.toString().trim()
            val content = textIn.text.toString().trim()
            if (url.isEmpty() && content.length < 20) {
                toast("Văn bản quá ngắn (tối thiểu 20 ký tự)")
            } else {
                val form = mapOf(
                    "title" to titleIn.text.toString().trim(),
                    "content" to content,
                    "url" to url,
                    "provider" to spinnerValue(provSp, provOptions),
                    "voice" to (if (voiceSp != null) spinnerValue(voiceSp!!, voiceOptions) else ""),
                    "speed" to spinnerValue(speedSp, speedOptions)
                )
                status.text = if (url.isNotEmpty()) "Đang tải bài từ URL…" else "Đang tạo MP3…"
                bg {
                    val r = try {
                        api.post(if (url.isNotEmpty()) "/library/mp3/url" else "/library/mp3", form)
                    } catch (e: Exception) { null }
                    runUi {
                        val obj = try {
                            if (r != null && r.code == 200) JSONObject(r.body) else null
                        } catch (e: Exception) { null }
                        val job = obj?.optString("job") ?: ""
                        if (job.isEmpty()) {
                            val err = obj?.optString("error") ?: ""
                            status.text = if (err.isNotEmpty()) "Lỗi: $err" else "Tạo MP3 thất bại."
                            toast("Tạo MP3 thất bại")
                        } else {
                            if (url.isNotEmpty()) {
                                val t = obj?.optString("title") ?: ""
                                if (t.isNotEmpty() && titleIn.text.isEmpty()) titleIn.setText(t)
                                status.text = "Đã lấy bài ${obj?.optInt("chars") ?: 0} ký tự — đang tạo, đoạn nào xong nghe đoạn đó…"
                            }
                            startStream(job, status, listHolder)
                        }
                    }
                }
            }
        }
        holder.addView(genBtn)
        holder.addView(status)
        holder.addView(smallButton("⏹ Dừng nghe") {
            stopStream()
            status.text = "Đã dừng nghe. File vẫn đang tạo trên server, xong sẽ hiện ở danh sách."
        })
        holder.addView(listHolder)
        loadMp3List(listHolder)
    }

    // ------------------------------------------------- nghe song song MP3
    private fun startStream(job: String, status: TextView, listHolder: LinearLayout) {
        stopStream()
        streamJob = job
        streamStatus = status
        streamListHolder = listHolder
        watchJob(job)
    }

    private fun stopStream() {
        streamJob = ""
        streamNext = 0
        streamAvail = 0
        streamTotal = 0
        streamRenderDone = false
        if (playingLabel.startsWith("part:")) stopPlayer()
    }

    private fun watchJob(job: String) {
        val token = ++pollToken
        fun step() {
            ui.postDelayed({
                if (token != pollToken || currentTab != 4 || streamJob != job) return@postDelayed
                bg {
                    val st = try {
                        val r = api.get("/library/mp3/parts?job=$job")
                        if (r.code == 200) JSONObject(r.body) else null
                    } catch (e: Exception) { null }
                    runUi {
                        if (token != pollToken || streamJob != job) return@runUi
                        if (st == null) {
                            streamStatus?.text = "Mất kết nối khi chờ tạo MP3."
                            return@runUi
                        }
                        streamAvail = st.optInt("done")
                        streamTotal = st.optInt("total")
                        when (st.optString("state")) {
                            "done" -> {
                                streamRenderDone = true
                                streamAvail = streamTotal
                                when {
                                    streamNext >= streamTotal && player == null ->
                                        finishStream(st.optString("file"))
                                    player != null && !playingLabel.startsWith("part:") -> step()
                                    else -> {
                                        streamStatus?.text =
                                            "Đã tạo xong $streamTotal đoạn — đang nghe đoạn ${(streamNext + 1).coerceAtMost(streamTotal)}/$streamTotal"
                                        advanceStream()
                                    }
                                }
                            }
                            "error" -> {
                                streamStatus?.text = "Lỗi: ${st.optString("error")}"
                                streamJob = ""
                            }
                            else -> {
                                val listening = if (streamNext < streamAvail) streamNext + 1 else streamAvail
                                streamStatus?.text =
                                    "Đang tạo… $streamAvail/$streamTotal đoạn · đang nghe đoạn $listening"
                                advanceStream()
                                step()
                            }
                        }
                    }
                }
            }, 1500)
        }
        step()
    }

    private fun advanceStream() {
        if (streamJob.isEmpty() || player != null) return
        if (streamNext >= streamAvail) return
        val job = streamJob
        val idx = streamNext
        val url = "${api.base}/library/mp3/part?job=$job&i=$idx"
        playPart(url, "part:$idx") {
            if (streamJob != job) return@playPart
            streamNext = idx + 1
            when {
                streamNext < streamAvail -> advanceStream()
                streamRenderDone -> finishStream("")
                else -> streamStatus?.text = "Đang chờ đoạn tiếp theo… $streamNext/$streamTotal"
            }
        }
    }

    private fun playPart(url: String, labelText: String, onDone: () -> Unit) {
        stopPlayer()
        try {
            val mp = MediaPlayer()
            player = mp
            playingLabel = labelText
            mp.setDataSource(this, Uri.parse(url), mapOf("Cookie" to api.cookie))
            mp.setOnPreparedListener { it.start() }
            mp.setOnCompletionListener { stopPlayer(); onDone() }
            mp.setOnErrorListener { _, _, _ -> stopPlayer(); onDone(); true }
            mp.prepareAsync()
        } catch (e: Exception) {
            onDone()
        }
    }

    private fun finishStream(file: String) {
        streamJob = ""
        streamStatus?.text = if (file.isNotEmpty()) {
            "✅ Xong: $file"
        } else {
            "✅ Đã nghe hết — file MP3 ở danh sách bên dưới"
        }
        toast("✅ MP3 đã tạo xong")
        streamListHolder?.let { h ->
            h.removeAllViews()
            loadMp3List(h)
        }
    }

    private fun loadMp3List(listHolder: LinearLayout) {
        listHolder.addView(sectionTitle("File MP3 đã tạo"))
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        listHolder.addView(box)
        bg {
            val r = try { api.get("/library/mp3/list") } catch (e: Exception) { null }
            runUi {
                box.removeAllViews()
                if (r == null || r.code != 200) {
                    box.addView(label("Không tải được danh sách file.", 13f, PanelTh.RED))
                    return@runUi
                }
                val files = try {
                    val arr = JSONObject(r.body).optJSONArray("files")
                    (0 until (arr?.length() ?: 0)).map { i ->
                        val o = arr!!.getJSONObject(i)
                        Triple(o.optString("name"), o.optInt("size_kb"),
                               o.optString("created"))
                    }
                } catch (e: Exception) {
                    emptyList()
                }
                if (files.isEmpty()) {
                    box.addView(label("Chưa có file MP3 nào.", 13f, PanelTh.MUTED))
                }
                for ((name, kb, created) in files) {
                    box.addView(mp3Row(name, kb, created))
                }
            }
        }
    }

    private fun mp3Row(name: String, kb: Int, created: String = ""): LinearLayout {
        val c = card()
        c.addView(label(name, 13.5f, PanelTh.TEXT, true))
        c.addView(label(
            if (created.isNotEmpty()) "$kb KB • Tạo lúc $created" else "$kb KB",
            11.5f, PanelTh.MUTED))
        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        val playBtn = smallButton("▶ Nghe") { }
        playBtn.setOnClickListener {
            if (player != null && playingLabel == "mp3:$name") {
                stopPlayer()
                playBtn.text = "▶ Nghe"
            } else {
                val url = "${api.base}/library/mp3/file?name=${URLEncoder.encode(name, "UTF-8")}&inline=1"
                playBtn.text = "⏹ Dừng"
                playUrl(url, name) { playBtn.text = "▶ Nghe" }
            }
        }
        val dlBtn = smallButton("⬇ Tải") {
            try {
                // Server tra ban .mp3 khi tai ve (nghe truc tiep van la
                // .ogg) — luu dung ten .mp3 trong thu muc Download
                val dlName = if (name.endsWith(".ogg"))
                    name.dropLast(4) + ".mp3" else name
                val req = DownloadManager.Request(
                    Uri.parse("${api.base}/library/mp3/file?name=${URLEncoder.encode(name, "UTF-8")}")
                )
                req.addRequestHeader("Cookie", api.cookie)
                req.setTitle(dlName)
                req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, dlName)
                (getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager).enqueue(req)
                toast("Đang tải $dlName về thư mục Download")
            } catch (e: Exception) {
                toast("Tải thất bại: ${e.message}")
            }
        }
        val delBtn = smallButton("Xoá") {
            AlertDialog.Builder(this)
                .setTitle("Xoá file MP3?")
                .setMessage(name)
                .setPositiveButton("Xoá") { _, _ ->
                    bg {
                        try { api.post("/library/mp3/delete", mapOf("name" to name)) } catch (e: Exception) { }
                        runUi { toast("Đã xoá"); showMp3() }
                    }
                }
                .setNegativeButton("Huỷ", null)
                .show()
        }
        row.addView(playBtn, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(dlBtn, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(delBtn, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        c.addView(row)
        return c
    }
}
