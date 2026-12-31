package vn.goldenfarm.nghe2

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.animation.AnimatorSet
import android.animation.ObjectAnimator
import android.animation.ValueAnimator
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.PorterDuff
import android.graphics.PorterDuffXfermode
import android.graphics.RadialGradient
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.view.MotionEvent
import android.view.animation.AccelerateDecelerateInterpolator
import android.view.animation.LinearInterpolator
import android.widget.ImageView
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.net.wifi.WifiManager
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.media.AudioRecord
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.AudioEffect
import android.media.audiofx.NoiseSuppressor
import android.media.AudioTrack
import android.media.MediaCodec
import android.media.MediaFormat
import android.media.MediaRecorder
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.provider.Settings
import android.text.InputType
import android.util.Base64
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.File
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URL
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.security.SecureRandom
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID
import java.util.concurrent.LinkedBlockingQueue

// ---------------------------------------------------------------------------
// WsClient: WebSocket RFC6455 toi gian tren java.net.Socket (khong dung
// thu vien ngoai vi build tay khong co Gradle). Client frame bat buoc mask.
// ---------------------------------------------------------------------------
class WsClient(
    private val onText: (String) -> Unit,
    private val onBinary: (ByteArray) -> Unit,
    private val onClosed: (String) -> Unit
) {
    private var socket: Socket? = null
    private var out: OutputStream? = null
    @Volatile private var running = false
    private val sendLock = Object()
    private val rnd = SecureRandom()
    @Volatile private var lastRxMs = 0L
    @Volatile private var lastPingMs = 0L
    // v2.0.0 (gom tu fix 1.9.6): MainActivity dat true sau khi server tra
    // hello — phien da song (IDLE/LISTENING/SPEAKING). Khi sessionLive,
    // heartbeat KHONG tu ngat chi vi im lang: o che do nghe "auto" server
    // im lang la binh thuong (chi noi sau VAD/ASR), ban 1.9.5 cu 50s
    // khong frame la forceDead -> noi lai moi 1-3 phut, den nhap nhay,
    // hands-free bi reset. Loi socket that (server dong, loi doc/ghi)
    // van di duong onClosed nhu cu.
    @Volatile var sessionLive: Boolean = false
    @Volatile private var sendFailStreak = 0
    private val writeQueue = LinkedBlockingQueue<Pair<Int, ByteArray>>()
    private var writerThread: Thread? = null

    fun connect(host: String, port: Int, path: String, headers: Map<String, String>) {
        val s = Socket()
        s.keepAlive = true
        s.connect(InetSocketAddress(host, port), 12000)
        socket = s
        val input = s.getInputStream()
        val output = s.getOutputStream()
        out = output
        val keyBytes = ByteArray(16)
        rnd.nextBytes(keyBytes)
        val key = Base64.encodeToString(keyBytes, Base64.NO_WRAP)
        val sb = StringBuilder()
        sb.append("GET ").append(path).append(" HTTP/1.1\r\n")
        sb.append("Host: ").append(host).append(":").append(port).append("\r\n")
        sb.append("Upgrade: websocket\r\n")
        sb.append("Connection: Upgrade\r\n")
        sb.append("Sec-WebSocket-Key: ").append(key).append("\r\n")
        sb.append("Sec-WebSocket-Version: 13\r\n")
        for ((k, v) in headers) sb.append(k).append(": ").append(v).append("\r\n")
        sb.append("\r\n")
        output.write(sb.toString().toByteArray(Charsets.US_ASCII))
        output.flush()
        val pat = intArrayOf(13, 10, 13, 10)
        val head = StringBuilder()
        var matched = 0
        while (true) {
            val b = input.read()
            if (b < 0) throw IOException("Server đóng kết nối khi bắt tay")
            head.append(b.toChar())
            matched = if (b == pat[matched]) matched + 1 else if (b == 13) 1 else 0
            if (matched == 4) break
            if (head.length > 16384) throw IOException("Header phản hồi quá dài")
        }
        val statusLine = head.toString().lineSequence().firstOrNull() ?: ""
        if (!statusLine.contains("101")) throw IOException("Bắt tay WebSocket thất bại: $statusLine")
        running = true
        sessionLive = false
        lastRxMs = System.currentTimeMillis()
        lastPingMs = 0L
        startHeartbeat()
        val wt = Thread { writerLoop() }
        wt.isDaemon = true
        writerThread = wt
        wt.start()
        val t = Thread { readLoop(input) }
        t.isDaemon = true
        t.start()
    }

    private fun readN(input: InputStream, n: Int): ByteArray {
        val buf = ByteArray(n)
        var off = 0
        while (off < n) {
            val r = input.read(buf, off, n - off)
            if (r < 0) throw IOException("EOF")
            off += r
        }
        return buf
    }

    private fun readLoop(input: InputStream) {
        var fragOpcode = -1
        val fragBuf = ByteArrayOutputStream()
        try {
            while (running) {
                val b0 = input.read()
                if (b0 < 0) break
                val b1 = input.read()
                if (b1 < 0) break
                val fin = b0 and 0x80 != 0
                val opcode = b0 and 0x0F
                val masked = b1 and 0x80 != 0
                var len = (b1 and 0x7F).toLong()
                if (len == 126L) {
                    val e = readN(input, 2)
                    len = ((e[0].toInt() and 0xFF) shl 8 or (e[1].toInt() and 0xFF)).toLong()
                } else if (len == 127L) {
                    val e = readN(input, 8)
                    len = 0
                    for (bb in e) len = (len shl 8) or (bb.toInt() and 0xFF).toLong()
                }
                if (len > 4_000_000L) throw IOException("Frame quá lớn")
                val maskKey = if (masked) readN(input, 4) else null
                val payload = readN(input, len.toInt())
                if (maskKey != null) {
                    for (i in payload.indices) {
                        payload[i] = (payload[i].toInt() xor maskKey[i % 4].toInt()).toByte()
                    }
                }
                lastRxMs = System.currentTimeMillis()
                when (opcode) {
                    0, 1, 2 -> {
                        if (opcode != 0) {
                            fragOpcode = opcode
                            fragBuf.reset()
                        }
                        fragBuf.write(payload)
                        if (fin) {
                            val data = fragBuf.toByteArray()
                            fragBuf.reset()
                            if (fragOpcode == 1) onText(String(data, Charsets.UTF_8))
                            else if (fragOpcode == 2) onBinary(data)
                            fragOpcode = -1
                        }
                    }
                    8 -> {
                        onClosed("Server đóng kết nối")
                        return
                    }
                    9 -> sendFrame(10, payload)
                    else -> { }
                }
            }
        } catch (e: Exception) {
            if (running) onClosed("Lỗi đọc dữ liệu: ${e.message}")
            return
        }
        if (running) onClosed("Kết nối bị ngắt")
    }

    fun sendText(text: String) = sendFrame(1, text.toByteArray(Charsets.UTF_8))

    fun sendBinary(data: ByteArray) = sendFrame(2, data)

    // Moi ghi socket deu qua MOT luong ghi duy nhat: caller (ke ca UI
    // thread) chi day vao hang doi roi quay ra ngay. Day la fix goc cua
    // "go chu khong phan hoi": lenh go/Gui chay tren UI thread bi Android
    // chan ghi mang (NetworkOnMainThreadException) — ban <=1.8.6 nuot loi
    // nen lenh mat hut, 1.8.7 bien no thanh ngat phien. Ca lenh listen
    // start (op=1, UI thread) cung bi tuong tu; nhac van chay vi stop gui
    // tu luong nen va server tu ASR khi nhan stop + am thanh da stream.
    fun sendFrame(opcode: Int, payload: ByteArray) {
        if (!running) return
        writeQueue.offer(opcode to payload)
    }

    private fun writerLoop() {
        while (running) {
            val item = try {
                writeQueue.take()
            } catch (e: Exception) {
                break
            }
            writeFrameNow(item.first, item.second)
        }
    }

    private fun writeFrameNow(opcode: Int, payload: ByteArray) {
        val o = out ?: return
        try {
            val mask = ByteArray(4)
            rnd.nextBytes(mask)
            val head = ByteArrayOutputStream()
            head.write(0x80 or opcode)
            val len = payload.size
            when {
                len < 126 -> head.write(0x80 or len)
                len < 65536 -> {
                    head.write(0x80 or 126)
                    head.write(len ushr 8)
                    head.write(len)
                }
                else -> {
                    head.write(0x80 or 127)
                    for (i in 7 downTo 0) head.write((len.toLong() ushr (8 * i)).toInt())
                }
            }
            head.write(mask)
            val masked = ByteArray(payload.size) { i -> (payload[i].toInt() xor mask[i % 4].toInt()).toByte() }
            synchronized(sendLock) {
                o.write(head.toByteArray())
                o.write(masked)
                o.flush()
            }
            sendFailStreak = 0
        } catch (e: Exception) {
            // 1.8.7 giet ket noi ngay o loi gui dau tien -> mot loi gui
            // thoang qua (vd viet vao socket vua bi server dong) lam chet
            // ca phien khoe. 1.8.8: chi ghi log + dem; 5 loi lien tiep
            // moi coi la chet, con lai de heartbeat (50s khong nhan,
            // chi ap dung khi chua co phien song) quyet dinh.
            sendFailStreak++
            AppLog.log("WS SEND FAIL op=$opcode ${e::class.simpleName}: ${e.message} streak=$sendFailStreak")
            RemoteDiag.log("WS SEND FAIL op=$opcode ${e::class.simpleName}: ${e.message} streak=$sendFailStreak")
            if (sendFailStreak >= 5) forceDead("Gửi lỗi $sendFailStreak lần liên tiếp")
        }
    }

    fun close() {
        running = false
        writerThread?.interrupt()
        try {
            socket?.close()
        } catch (e: Exception) {
        }
    }

    // Nhip tim: ping moi 20s; qua 50s khong nhan duoc bat ky frame nao
    // (ke ca pong) thi coi nhu ket noi da chet — dong han va bao onClosed
    // de lop tren noi lai tu dau, tranh trang thai "xanh gia" khi duong
    // mang chet im lang (socket cu van mo cuc bo nhung goi khong di duoc).
    // NGOAI LE v2.0.0: khi phien da song (sessionLive — da qua hello,
    // dang nghe/tro chuyen) thi bo qua muc 50s nay: im lang luc nghe la
    // binh thuong, cu ngat la vo phien. Ket noi chet that van lo qua
    // loi doc socket/server dong (onClosed) hoac 5 loi gui lien tiep.
    private fun startHeartbeat() {
        val t = Thread {
            while (running) {
                try {
                    Thread.sleep(5000)
                } catch (e: Exception) {
                }
                if (!running) break
                val now = System.currentTimeMillis()
                if (now - lastPingMs >= 20000) {
                    lastPingMs = now
                    sendFrame(9, ByteArray(0))
                }
                if (!sessionLive && now - lastRxMs > 50000) {
                    forceDead("Mất phản hồi server quá 50s — nối lại")
                    break
                }
            }
        }
        t.isDaemon = true
        t.start()
    }

    private fun forceDead(reason: String) {
        if (!running) return
        running = false
        writerThread?.interrupt()
        AppLog.log("WS DEAD: $reason")
        RemoteDiag.log("WS DEAD: $reason")
        try {
            socket?.close()
        } catch (e: Exception) {
        }
        onClosed(reason)
    }
}

// ---------------------------------------------------------------------------
// Opus qua MediaCodec cua Android (khong can libopus/JNI).
// ---------------------------------------------------------------------------
fun buildOpusHead(sampleRate: Int, channels: Int): ByteArray {
    val b = ByteArrayOutputStream()
    b.write("OpusHead".toByteArray(Charsets.US_ASCII))
    b.write(1)
    b.write(channels)
    b.write(0)
    b.write(0)
    b.write(sampleRate and 0xFF)
    b.write(sampleRate ushr 8 and 0xFF)
    b.write(sampleRate ushr 16 and 0xFF)
    b.write(sampleRate ushr 24 and 0xFF)
    b.write(0)
    b.write(0)
    b.write(0)
    return b.toByteArray()
}

fun longLe(v: Long): ByteArray {
    val b = ByteArray(8)
    for (i in 0..7) b[i] = (v ushr (8 * i)).toByte()
    return b
}

fun isOpusHeadPacket(d: ByteArray): Boolean {
    if (d.size < 8) return false
    val magic = "OpusHead"
    for (i in 0..7) if (d[i] != magic[i].code.toByte()) return false
    return true
}

// ---------------------------------------------------------------------------
// AppLog: log bao tri ghi ra file trong thu muc rieng cua app + Logcat.
// Bam nut "Log" trong app de chep toan bo log gui di chan doan.
// ---------------------------------------------------------------------------
// [GF DIAG] Day log chan doan len panel server de doc tu xa khi app
// chay tren may that — khong con doan mo qua anh chup man hinh.
object RemoteDiag {
    private const val ENDPOINT =
        "http://13.238.115.254:18090/diag?k=nghe2diag-a0072d76a957f2ab"
    private val queue = java.util.concurrent.ConcurrentLinkedQueue<String>()

    @Volatile
    private var started = false

    fun log(msg: String) {
        if (queue.size > 300) return
        queue.add(System.currentTimeMillis().toString() + " " + msg)
        start()
    }

    @Synchronized
    private fun start() {
        if (started) return
        started = true
        val t = Thread {
            while (true) {
                try {
                    val lines = mutableListOf<String>()
                    while (true) {
                        val l = queue.poll() ?: break
                        lines.add(l)
                    }
                    if (lines.isNotEmpty()) post(lines.joinToString("\n"))
                    Thread.sleep(1200)
                } catch (e: Exception) {
                    try {
                        Thread.sleep(3000)
                    } catch (x: Exception) {
                    }
                }
            }
        }
        t.isDaemon = true
        t.start()
    }

    private fun post(body: String) {
        try {
            val conn = URL(ENDPOINT).openConnection() as HttpURLConnection
            conn.requestMethod = "POST"
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "text/plain; charset=utf-8")
            conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
            conn.responseCode
            conn.disconnect()
        } catch (e: Exception) {
            try {
                AppLog.log("DIAG POST FAIL: ${e::class.simpleName} ${e.message}")
            } catch (x: Exception) {
            }
        }
    }
}

object AppLog {
    @Volatile private var file: File? = null
    private val lock = Any()

    fun init(dir: File) {
        file = File(dir, "nghe2-log.txt")
        log("=== APP START v1.9.5 model=${android.os.Build.MODEL} sdk=${android.os.Build.VERSION.SDK_INT} ===")
        RemoteDiag.log("APP START v1.9.5 model=${android.os.Build.MODEL} sdk=${android.os.Build.VERSION.SDK_INT}")
    }

    fun log(msg: String) {
        android.util.Log.d("Nghe2", msg)
        val f = file ?: return
        val line = SimpleDateFormat("MM-dd HH:mm:ss.SSS", Locale.US).format(Date()) + " " + msg + "\n"
        synchronized(lock) {
            try {
                if (f.length() > 200_000) f.writeText("")
                f.appendText(line)
            } catch (e: Exception) {
            }
        }
    }

    fun readAll(): String {
        val f = file ?: return "(log chua san sang)"
        return try {
            if (f.exists()) f.readText() else "(chua co log)"
        } catch (e: Exception) {
            "(loi doc log: ${e.message})"
        }
    }
}

// Song nhac: 5 cot nhay theo muc am luong PCM that cua decoder — hien
// khi Nghe dang phat (nhac/doc truyen/noi) kem nut tat tieng.
class EqView(context: android.content.Context) : View(context) {
    var levelProvider: () -> Float = { 0f }
    private val eqPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = NgTheme.CYAN }
    private val barCount = 5
    private val phases = doubleArrayOf(0.0, 1.3, 2.1, 0.7, 1.8)
    private var tick = 0
    private val runner = object : Runnable {
        override fun run() {
            if (visibility == View.VISIBLE) {
                tick++
                invalidate()
                postDelayed(this, 90)
            }
        }
    }

    override fun onVisibilityChanged(changedView: View, vis: Int) {
        super.onVisibilityChanged(changedView, vis)
        if (vis == View.VISIBLE) {
            post(runner)
        } else {
            removeCallbacks(runner)
        }
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val level = levelProvider().coerceIn(0f, 1f)
        val barW = width / (barCount * 2f)
        val maxH = height * 0.92f
        for (i in 0 until barCount) {
            val wobble = 0.78f + 0.22f * kotlin.math.sin(tick * 0.55 + phases[i]).toFloat()
            val h = (maxH * (0.12f + 0.88f * level) * wobble).coerceAtLeast(3f)
            val x = barW * (i * 2f + 0.5f)
            canvas.drawRoundRect(
                x, (height - h) / 2f, x + barW, (height + h) / 2f,
                barW / 2f, barW / 2f, eqPaint
            )
        }
    }
}

class OpusEncoder(private val onPacket: (ByteArray) -> Unit) {
    private var codec: MediaCodec? = null
    @Volatile var running = false
    val pcmQueue = LinkedBlockingQueue<ByteArray>()
    var codecName: String = ""

    fun start(): Boolean {
        return try {
            val format = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_OPUS, 24000, 1)
            format.setInteger(MediaFormat.KEY_BIT_RATE, 32000)
            format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 8192)
            val c = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS)
            codecName = c.name
            c.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            c.start()
            codec = c
            running = true
            val t = Thread { loop(c) }
            t.isDaemon = true
            t.start()
            true
        } catch (e: Exception) {
            false
        }
    }

    private fun loop(c: MediaCodec) {
        val info = MediaCodec.BufferInfo()
        while (running) {
            try {
                val inIdx = c.dequeueInputBuffer(5000)
                if (inIdx >= 0) {
                    val buf = c.getInputBuffer(inIdx)
                    if (buf != null) {
                        buf.clear()
                        val chunk = pcmQueue.poll()
                        var n = 0
                        if (chunk != null) {
                            n = minOf(chunk.size, buf.remaining())
                            buf.put(chunk, 0, n)
                            if (n < chunk.size) pcmQueue.offer(chunk.copyOfRange(n, chunk.size))
                        }
                        c.queueInputBuffer(inIdx, 0, n, System.nanoTime() / 1000, 0)
                    }
                }
                var outIdx = c.dequeueOutputBuffer(info, 5000)
                while (outIdx >= 0) {
                    val ob = c.getOutputBuffer(outIdx)
                    if (ob != null && info.size > 0) {
                        val data = ByteArray(info.size)
                        ob.position(info.offset)
                        ob.limit(info.offset + info.size)
                        ob.get(data)
                        if (!isOpusHeadPacket(data)) onPacket(data)
                    }
                    c.releaseOutputBuffer(outIdx, false)
                    outIdx = c.dequeueOutputBuffer(info, 0)
                }
            } catch (e: Exception) {
                if (!running) break
            }
        }
    }

    fun stop() {
        running = false
        try {
            codec?.stop()
        } catch (e: Exception) {
        }
        try {
            codec?.release()
        } catch (e: Exception) {
        }
        codec = null
    }
}

class OpusDecoder(private val sampleRate: Int, private val channels: Int) {
    private var codec: MediaCodec? = null
    private var track: AudioTrack? = null
    @Volatile var running = false
    val packetQueue = LinkedBlockingQueue<ByteArray>()
    var codecName: String = ""
    @Volatile var outRate: Int = sampleRate
    @Volatile var framesIn = 0
    @Volatile var framesDecoded = 0
    @Volatile var oversizeDrops = 0
    // Dem chong giat (jitter buffer): gom du so goi moi dua vao giai ma,
    // tao "goi dem" ~360ms hap thu rung mang; het sach goi >1.5s thi
    // dem lai cho luong tieng tiep theo. Cau ngan thi cho toi da 350ms.
    private val prebufferPackets = 6
    private val primeTimeoutMs = 350L
    private val reprimeEmptyMs = 1500L
    @Volatile var priming = true
    @Volatile var primeEvents = 0
    @Volatile var lastLevel: Float = 0f
    @Volatile var framesWritten = 0L
    // [1.9.3] Dem goi am thanh NHAN DUOC tu server (o dau vao, truoc ca
    // hang doi giai ma) + moc thoi gian goi cuoi — phan biet "server
    // khong gui" voi "app nhan du nhung khong phat duoc".
    @Volatile var packetsReceived = 0
    @Volatile var lastPacketRxMs = 0L
    private val levelQueue = java.util.concurrent.ConcurrentLinkedQueue<Pair<Long, Float>>()
    private var lastDecayMs = 0L
    private var primeStartMs = 0L
    private var lastPacketMs = System.currentTimeMillis()

    fun start(): Boolean {
        return try {
            val format = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_OPUS, sampleRate, channels)
            format.setByteBuffer("csd-0", ByteBuffer.wrap(buildOpusHead(sampleRate, channels)))
            format.setByteBuffer("csd-1", ByteBuffer.wrap(longLe(0)))
            format.setByteBuffer("csd-2", ByteBuffer.wrap(longLe(80000000L)))
            format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 65536)
            val c = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS)
            codecName = c.name
            c.configure(format, null, null, 0)
            c.start()
            codec = c
            outRate = try {
                c.outputFormat.getInteger(MediaFormat.KEY_SAMPLE_RATE)
            } catch (e: Exception) {
                sampleRate
            }
            AppLog.log("DEC start codec=$codecName negotiated=$sampleRate outRate=$outRate")
            val t = buildTrack(outRate)
            track = t
            running = true
            val th = Thread { loop(c, t) }
            th.isDaemon = true
            th.start()
            true
        } catch (e: Exception) {
            false
        }
    }

    private fun buildTrack(rate: Int): AudioTrack {
        val minBuf = AudioTrack.getMinBufferSize(
            rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        val t = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(rate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setBufferSizeInBytes(maxOf(minBuf * 4, rate * 4))
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        t.play()
        AppLog.log("TRACK rate=$rate buf=${maxOf(minBuf * 4, rate * 4)}")
        return t
    }

    private fun loop(c: MediaCodec, t: AudioTrack) {
        val info = MediaCodec.BufferInfo()
        while (running) {
            try {
                val inIdx = c.dequeueInputBuffer(5000)
                if (inIdx >= 0) {
                    val buf = c.getInputBuffer(inIdx)
                    if (buf != null) {
                        buf.clear()
                        if (priming) {
                            val q = packetQueue.size
                            if (q >= prebufferPackets) {
                                priming = false
                                primeEvents++
                                AppLog.log("DEC primed q=$q")
                            } else if (q > 0 && primeStartMs > 0L &&
                                System.currentTimeMillis() - primeStartMs > primeTimeoutMs
                            ) {
                                priming = false
                                primeEvents++
                                AppLog.log("DEC prime timeout q=$q")
                            }
                            if (q == 0) primeStartMs = 0L
                            else if (primeStartMs == 0L) primeStartMs = System.currentTimeMillis()
                        } else if (packetQueue.isEmpty() &&
                            System.currentTimeMillis() - lastPacketMs > reprimeEmptyMs
                        ) {
                            priming = true
                            primeStartMs = 0L
                            AppLog.log("DEC re-prime: queue rong >${reprimeEmptyMs}ms")
                            RemoteDiag.log("DEC re-prime: queue rong >${reprimeEmptyMs}ms | ${diagStats()}")
                        }
                        val pkt = if (priming) null else packetQueue.poll()
                        if (pkt != null) lastPacketMs = System.currentTimeMillis()
                        var n = 0
                        if (pkt != null) {
                            if (pkt.size <= buf.remaining()) {
                                buf.put(pkt, 0, pkt.size)
                                n = pkt.size
                                framesIn++
                            } else {
                                oversizeDrops++
                                if (oversizeDrops <= 3) {
                                    AppLog.log("DEC oversize pkt=${pkt.size} cap=${buf.remaining()} -> dropped whole")
                                }
                            }
                        }
                        c.queueInputBuffer(inIdx, 0, n, System.nanoTime() / 1000, 0)
                    }
                }
                var outIdx = c.dequeueOutputBuffer(info, 5000)
                while (outIdx >= 0) {
                    val ob = c.getOutputBuffer(outIdx)
                    if (ob != null && info.size > 0) {
                        val data = ByteArray(info.size)
                        ob.position(info.offset)
                        ob.limit(info.offset + info.size)
                        ob.get(data)
                        framesDecoded++
                        // Muc am luong cua khoi PCM nay — gan voi vi tri
                        // cuoi cua no trong dong phat; song nhac se lay
                        // theo playback head o cuoi vong lap (dong bo thoi
                        // gian phat that, khong phai luc giai ma).
                        var sumSqL = 0.0
                        var iL = 0
                        while (iL + 1 < data.size) {
                            val svL = (data[iL].toInt() and 0xFF) or (data[iL + 1].toInt() shl 8)
                            val sL = svL.toShort().toInt()
                            sumSqL += sL.toDouble() * sL
                            iL += 2
                        }
                        val nL = data.size / 2
                        val chunkLevel = if (nL > 0) {
                            (Math.sqrt(sumSqL / nL) / 32768.0 * 2.2).coerceIn(0.0, 1.0).toFloat()
                        } else 0f
                        try {
                            track?.write(data, 0, data.size)
                        } catch (e: Exception) {
                        }
                        framesWritten += data.size / 2
                        levelQueue.offer(framesWritten to chunkLevel)
                    }
                    c.releaseOutputBuffer(outIdx, false)
                    outIdx = c.dequeueOutputBuffer(info, 0)
                }
                if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    val r = try {
                        c.outputFormat.getInteger(MediaFormat.KEY_SAMPLE_RATE)
                    } catch (e: Exception) {
                        outRate
                    }
                    AppLog.log("DEC format changed: outRate $outRate -> $r")
                    RemoteDiag.log("DEC format changed: outRate $outRate -> $r")
                    if (r > 0 && r != outRate) {
                        outRate = r
                        try {
                            track?.stop()
                            track?.release()
                        } catch (e: Exception) {
                        }
                        track = buildTrack(r)
                        framesWritten = 0L
                        levelQueue.clear()
                    }
                }
                // Dong bo song nhac theo vi tri PHAT that (playback head):
                // giai ma chay truoc tieng nghe duoc ca doan dem ~2s, nen
                // muc am chi duoc "nha" khi head phat toi dung khoi do.
                try {
                    val head = track?.playbackHeadPosition?.toLong() ?: 0L
                    var lv = levelQueue.peek()
                    while (lv != null && head >= lv.first) {
                        levelQueue.poll()
                        lastLevel = lv.second
                        lv = levelQueue.peek()
                    }
                    if (head >= framesWritten) {
                        val nowD = System.currentTimeMillis()
                        if (nowD - lastDecayMs > 120) {
                            lastLevel *= 0.75f
                            lastDecayMs = nowD
                        }
                    }
                } catch (ex: Exception) {
                }
            } catch (e: Exception) {
                if (!running) break
            }
        }
    }

    // [1.9.3] Anh chup trang thai phat am gui kem log chan doan.
    fun headFrames(): Long = try {
        track?.playbackHeadPosition?.toLong() ?: -1L
    } catch (e: Exception) {
        -1L
    }

    fun trackPlayState(): Int = try {
        track?.playState ?: -1
    } catch (e: Exception) {
        -1
    }

    fun underrunCount(): Int = try {
        track?.underrunCount ?: -1
    } catch (e: Exception) {
        -1
    }

    fun diagStats(): String =
        "rx=$packetsReceived in=$framesIn dec=$framesDecoded wr=$framesWritten head=${headFrames()} q=${packetQueue.size} priming=$priming primes=$primeEvents under=${underrunCount()} tstate=${trackPlayState()} oversize=$oversizeDrops"

    fun flushPlayback() {
        packetQueue.clear()
        priming = true
        primeStartMs = 0L
        framesWritten = 0L
        levelQueue.clear()
        lastLevel = 0f
        try {
            track?.pause()
            track?.flush()
            track?.play()
        } catch (e: Exception) {
        }
    }

    // Cat tieng dang phat MOT CACH EM: ha am luong dan xuong 0 trong
    // ~130ms roi moi flush. Flush thang khi dang phat (nhat la nhac, bien
    // do lon) cat cut song am giua chung -> tieng "bup" o loa (anh phan
    // anh 2026-12-02: bam noi khi dang phat nhac thi loa bup).
    fun fadeOutAndFlush() {
        val t = track
        if (t == null) {
            flushPlayback()
            return
        }
        Thread {
            try {
                val steps = 6
                for (i in 1..steps) {
                    t.setVolume(1f - i.toFloat() / steps)
                    Thread.sleep(22)
                }
            } catch (e: Exception) {
            }
            flushPlayback()
            try {
                t.setVolume(1f)
            } catch (e: Exception) {
            }
        }.start()
    }

    fun stop() {
        running = false
        try {
            codec?.stop()
        } catch (e: Exception) {
        }
        try {
            codec?.release()
        } catch (e: Exception) {
        }
        codec = null
        AppLog.log("DEC stop framesIn=$framesIn decoded=$framesDecoded oversize=$oversizeDrops outRate=$outRate")
        RemoteDiag.log("DEC stop | ${diagStats()}")
        try {
            track?.stop()
        } catch (e: Exception) {
        }
        try {
            track?.release()
        } catch (e: Exception) {
        }
        track = null
    }
}

// ---------------------------------------------------------------------------
// NgheService: Foreground Service (type microphone, Android 14+) giu tien
// trinh + ket noi song khi app xuong nen — doc truyen dai khong dut giua
// chung khi chuyen app / tat man hinh.
// ---------------------------------------------------------------------------
class NgheService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        try {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (Build.VERSION.SDK_INT >= 26) {
                nm.createNotificationChannel(
                    NotificationChannel("nghe2", "Nghé 2", NotificationManager.IMPORTANCE_LOW)
                )
            }
            val builder = if (Build.VERSION.SDK_INT >= 26) {
                Notification.Builder(this, "nghe2")
            } else {
                @Suppress("DEPRECATION") Notification.Builder(this)
            }
            val notif = builder
                .setContentTitle("Nghé 2 đang chạy nền")
                .setContentText("Giữ kết nối tới server Nghé")
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .build()
            if (Build.VERSION.SDK_INT >= 34) {
                var types = ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                val micOk = checkSelfPermission(Manifest.permission.RECORD_AUDIO) ==
                    PackageManager.PERMISSION_GRANTED
                if (micOk) types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
                try {
                    startForeground(1, notif, types)
                } catch (e: Exception) {
                    startForeground(1, notif)
                }
            } else {
                startForeground(1, notif)
            }
        } catch (e: Exception) {
            android.util.Log.d("Nghe2", "FGS onStartCommand FAIL: ${e.message}")
        }
        return START_STICKY
    }
}

// ---------------------------------------------------------------------------
// MainActivity: client Xiaozhi "Nghe 2" - noi tren dien thoai, Nghe tra loi
// ngay tren dien thoai, dung chung server voi board ESP32 (qua Tailscale).
// ---------------------------------------------------------------------------
object NgTheme {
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
    val GRAY = Color.parseColor("#546e7a")
    val AURORA = intArrayOf(GREEN, CYAN, VIOLET)

    fun grad(colors: IntArray, radiusPx: Float) = GradientDrawable(
        GradientDrawable.Orientation.TL_BR, colors
    ).apply { cornerRadius = radiusPx }

    fun glass(radiusPx: Float, strokePx: Int) = GradientDrawable().apply {
        setColor(SURFACE); cornerRadius = radiusPx; setStroke(strokePx, BORDER)
    }

    fun button(colors: IntArray, radiusPx: Float): Drawable =
        RippleDrawable(ColorStateList.valueOf(0x40FFFFFF), grad(colors, radiusPx), null)

    fun ring(colors: IntArray) = GradientDrawable(
        GradientDrawable.Orientation.TL_BR, colors
    ).apply { shape = GradientDrawable.OVAL }
}

fun View.pressable() = setOnTouchListener { v, e ->
    when (e.actionMasked) {
        MotionEvent.ACTION_DOWN -> v.animate().scaleX(.97f).scaleY(.97f).setDuration(120).start()
        MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL ->
            v.animate().scaleX(1f).scaleY(1f).setDuration(160).start()
    }
    false
}

class MainActivity : Activity() {

    companion object {
        const val HOST = "13.238.115.254"
        const val PORT = 18000
        const val PATH = "/xiaozhi/v1/"
    }

    enum class State { DISCONNECTED, CONNECTING, IDLE, LISTENING, SPEAKING }

    @Volatile private var state = State.DISCONNECTED
    @Volatile private var destroyed = false
    @Volatile private var reconnectScheduled = false
    @Volatile private var connGen = 0
    @Volatile private var musicPlaying = false
    // [1.9.5] Che do tro chuyen lien tuc kieu Gemini Live: bam nut 1
    // lan -> nghe che do "auto" (server tu nhan biet khi noi xong),
    // Nghe tra loi xong app tu mo nghe tiep; bam nut lan nua moi ket
    // thuc. hfGen chan cac lich mo-nghe-lai cu sau khi da ket thuc.
    @Volatile private var handsFree = false
    @Volatile private var hfGen = 0
    private var ws: WsClient? = null
    @Volatile private var sessionId: String? = null
    private var encoder: OpusEncoder? = null
    private var decoder: OpusDecoder? = null
    private var encoderOk = false
    private var decoderOk = false
    private var recorder: AudioRecord? = null
    @Volatile private var recording = false
    private var replyOpen = false
    @Volatile private var uplinkOpen = false
    private var listenSeq = 0
    private var micFrames = 0
    private var micPeak = 0
    private var micSumSq = 0.0
    private var micSamples = 0L
    private var micGain = 1.0f
    private var micPcmBytes = 0L
    private var encPackets = 0
    private var encBytes = 0L
    // Cai dat Mic (SharedPreferences): nguon thu + gain co dinh do nguoi dung chon.
    // [2.1.2] Mac dinh VOICE_COMMUNICATION (duong cuoc goi: may tu xu ly
    // chong on/AEC) + loc on NoiseSuppressor/AEC bat san — moi truong xe on.
    private var prefSource = MediaRecorder.AudioSource.VOICE_COMMUNICATION
    private var prefGain = 1.0f
    private var prefNoiseFilter = true
    private var micEffects: List<AudioEffect> = emptyList()
    @Volatile private var noiseFloorDb = -55.0
    @Volatile private var testRunning = false
    private var testFx: List<AudioEffect> = emptyList()
    private var audioManager: AudioManager? = null
    private var focusRequest: AudioFocusRequest? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private val lockHandler = Handler(Looper.getMainLooper())

    // [1.9.3] Watchdog cho trang thai SPEAKING: neu server ngung gui goi
    // am thanh >6s ma app van o "Dang noi" (keo theo hang doi da rong),
    // hoac dau phat AudioTrack dung im >4s du van con goi cho giai ma,
    // thi tu thoat ve IDLE + ghi log day du — thay vi dung o nut "Dung"
    // mai khong phat duoc tieng (su co cau "blue" 2026-12-02 21:03).
    // [1.9.4] SUA LAI DIEU KIEN: ban 1.9.3 ban nham 3 luot lien tiep
    // (21:53-21:55) vi server gui "tts start" TRUOC khi LLM/tool chay
    // xong — chua co goi nao trong >6s la BINH THUONG khi LLM cham, va
    // sau khi phat xong cung khong con goi nao trong luc cho "stop".
    // Chi cuu khi: (a) DA tung nhan goi trong luot nay roi dung han
    // >20s, hang doi rong va loa da phat het du lieu; hoac (b) dau phat
    // dung im >4s du con goi cho giai ma (ket decoder/track that).
    private val watchdogHandler = Handler(Looper.getMainLooper())
    @Volatile private var speakingSinceMs = 0L
    @Volatile private var speakingStartRx = 0
    @Volatile private var lastHeadPos = -1L
    @Volatile private var headStuckTicks = 0
    private val watchdogRunnable = object : Runnable {
        override fun run() {
            if (state != State.SPEAKING) return
            val d = decoder
            val now = System.currentTimeMillis()
            if (d != null && speakingSinceMs > 0L) {
                val noFrameMs = now - maxOf(d.lastPacketRxMs, speakingSinceMs)
                val head = d.headFrames()
                if (head >= 0L && head == lastHeadPos &&
                    d.framesWritten - head > d.outRate && !d.packetQueue.isEmpty()
                ) {
                    headStuckTicks++
                } else {
                    headStuckTicks = 0
                    lastHeadPos = head
                }
                val framesThisTurn = d.packetsReceived - speakingStartRx
                val stalledAfterFrames = framesThisTurn > 0 &&
                    noFrameMs > 20000L && d.packetQueue.isEmpty() &&
                    d.framesWritten > 0L && head >= d.framesWritten
                val stuckHead = headStuckTicks >= 4
                if (stalledAfterFrames || stuckHead) {
                    val reason = if (stalledAfterFrames) {
                        "stalled-after-frames ${noFrameMs}ms"
                    } else {
                        "head-stuck head=$head wr=${d.framesWritten}"
                    }
                    AppLog.log("WATCHDOG RECOVER stuck SPEAKING: $reason | ${d.diagStats()}")
                    RemoteDiag.log("WATCHDOG RECOVER: $reason | ${d.diagStats()}")
                    abortSpeaking()
                    return
                }
            }
            watchdogHandler.postDelayed(this, 1000)
        }
    }
    private val releaseLocksRunnable = Runnable { releasePlaybackLocksNow() }

    private lateinit var buffaloView: ImageView
    private var buffaloAnim: AnimatorSet? = null
    private lateinit var statusView: TextView
    private lateinit var diagView: TextView
    private lateinit var transcriptView: TextView
    private lateinit var scrollView: ScrollView
    private lateinit var talkButton: Button
    private lateinit var playBar: LinearLayout
    private lateinit var eqView: EqView
    private lateinit var stopBtn: Button
    private lateinit var inputField: EditText

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    // [GF DIAG] Dump toa do that cua tung lop giao dien len server.
    private fun dumpGeom(root: View, tag: String) {
        try {
            val g = root as? ViewGroup ?: return
            val sb = StringBuilder()
            sb.append("GEOM ").append(tag)
                .append(" rootH=").append(g.height)
                .append(" rootW=").append(g.width)
                .append(" padT=").append(g.paddingTop)
                .append(" padB=").append(g.paddingBottom)
            for (i in 0 until g.childCount) {
                val c = g.getChildAt(i)
                sb.append(" | [").append(i).append("] ")
                    .append(c::class.simpleName)
                    .append(" t=").append(c.top)
                    .append(" b=").append(c.bottom)
                    .append(" h=").append(c.height)
                    .append(" vis=").append(c.visibility)
            }
            RemoteDiag.log(sb.toString())
        } catch (e: Exception) {
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        buildUi()
        AppLog.init(filesDir)
        val sp = getSharedPreferences("nghe2_settings", Context.MODE_PRIVATE)
        // [2.1.2] Migration mot lan: ban cu mac dinh VOICE_RECOGNITION +
        // gain tay cao (2.5x) khuech dai on xe. Chuyen sang
        // VOICE_COMMUNICATION + gain 1.0 + loc on bat; anh doi lai duoc
        // trong Cai dat Mic, lua chon sau do duoc giu nguyen.
        if (!sp.getBoolean("noise_fix_v212", false)) {
            sp.edit()
                .putInt("audio_source", MediaRecorder.AudioSource.VOICE_COMMUNICATION)
                .putFloat("mic_gain", 1.0f)
                .putBoolean("noise_filter", true)
                .putBoolean("noise_fix_v212", true)
                .apply()
            AppLog.log("SETTINGS migrated noise_fix_v212: VOICE_COMMUNICATION gain=1.0 noiseFilter=true")
        }
        prefSource = sp.getInt("audio_source", MediaRecorder.AudioSource.VOICE_COMMUNICATION)
        prefGain = sp.getFloat("mic_gain", 1.0f)
        prefNoiseFilter = sp.getBoolean("noise_filter", true)
        AppLog.log("SETTINGS source=$prefSource (${sourceName(prefSource)}) gain=$prefGain noiseFilter=$prefNoiseFilter")
        val micGranted = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        AppLog.log("PERM mic=" + if (micGranted) "GRANTED" else "DENIED")
        if (!micGranted) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 7)
        } else {
            startNgheService()
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 8)
        }
        appendTranscript("Mở app là app tự kết nối tới server Nghé.\nBấm nút để nói, hoặc gõ lệnh chữ ở ô dưới.\n")
        connectAsync()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        val granted = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
        AppLog.log("PERM result code=$requestCode granted=$granted")
        if (requestCode == 7 && granted) startNgheService()
    }

    private fun startNgheService() {
        try {
            val i = Intent(this, NgheService::class.java)
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(i) else startService(i)
            AppLog.log("FGS start requested")
        } catch (e: Exception) {
            AppLog.log("FGS start FAIL: ${e.message}")
        }
    }

    override fun onResume() {
        super.onResume()
        // Covers the case where mic permission was granted via system Settings
        // (onCreate/onRequestPermissionsResult never see it): make sure the
        // foreground service is actually running so playback survives backgrounding.
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            startNgheService()
        }
        try {
            val pm = getSystemService(Context.POWER_SERVICE) as android.os.PowerManager
            AppLog.log("BATTERY ignoringOptimizations=" + pm.isIgnoringBatteryOptimizations(packageName))
        } catch (e: Exception) {
        }
    }

    private fun requestAudioFocus() {
        try {
            val am = getSystemService(Context.AUDIO_SERVICE) as AudioManager
            audioManager = am
            if (Build.VERSION.SDK_INT >= 26) {
                val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                    .setAudioAttributes(
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_MEDIA)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                            .build()
                    )
                    .setOnAudioFocusChangeListener { change ->
                        AppLog.log("AUDIOFOCUS change=$change")
                    }
                    .build()
                focusRequest = req
                val r = am.requestAudioFocus(req)
                AppLog.log("AUDIOFOCUS request -> $r")
            } else {
                @Suppress("DEPRECATION")
                val r = am.requestAudioFocus(null, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN)
                AppLog.log("AUDIOFOCUS request(legacy) -> $r")
            }
        } catch (e: Exception) {
            AppLog.log("AUDIOFOCUS ERR: ${e.message}")
        }
    }

    private fun abandonAudioFocus() {
        try {
            val am = audioManager ?: return
            if (Build.VERSION.SDK_INT >= 26) {
                focusRequest?.let { am.abandonAudioFocusRequest(it) }
            } else {
                @Suppress("DEPRECATION")
                am.abandonAudioFocus(null)
            }
        } catch (e: Exception) {
        }
    }

    // Music-app recipe (Android Developers, "Play media in the background"):
    // while streaming, hold a PARTIAL_WAKE_LOCK so the CPU does not suspend
    // when the screen turns off, plus a WifiLock so the radio does not sleep.
    // Without these the socket/decoder threads stall at screen-off and the
    // server drops the session, which is exactly how reads used to die.
    private fun acquirePlaybackLocks() {
        lockHandler.removeCallbacks(releaseLocksRunnable)
        try {
            if (wakeLock == null) {
                val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "nghe2:playback").apply {
                    setReferenceCounted(false)
                }
            }
            if (wakeLock?.isHeld != true) {
                wakeLock?.acquire()
                AppLog.log("WAKELOCK acquired")
            }
        } catch (e: Exception) {
            AppLog.log("WAKELOCK ERR: ${e.message}")
        }
        try {
            if (wifiLock == null) {
                val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
                val mode = if (Build.VERSION.SDK_INT >= 29) {
                    WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                } else {
                    @Suppress("DEPRECATION")
                    WifiManager.WIFI_MODE_FULL
                }
                wifiLock = wm.createWifiLock(mode, "nghe2:stream").apply {
                    setReferenceCounted(false)
                }
            }
            if (wifiLock?.isHeld != true) {
                wifiLock?.acquire()
                AppLog.log("WIFILOCK acquired")
            }
        } catch (e: Exception) {
            AppLog.log("WIFILOCK ERR: ${e.message}")
        }
    }

    private fun scheduleLocksRelease() {
        // TTS stop fires per sentence during a library read; keep the locks
        // through the short gaps between sentences.
        lockHandler.removeCallbacks(releaseLocksRunnable)
        lockHandler.postDelayed(releaseLocksRunnable, 20000)
    }

    private fun releasePlaybackLocksNow() {
        lockHandler.removeCallbacks(releaseLocksRunnable)
        try {
            if (wakeLock?.isHeld == true) {
                wakeLock?.release()
                AppLog.log("WAKELOCK released")
            }
        } catch (e: Exception) {
        }
        try {
            if (wifiLock?.isHeld == true) {
                wifiLock?.release()
                AppLog.log("WIFILOCK released")
            }
        } catch (e: Exception) {
        }
    }

    private fun sourceName(src: Int): String = when (src) {
        MediaRecorder.AudioSource.VOICE_RECOGNITION -> "VOICE_RECOGNITION"
        MediaRecorder.AudioSource.MIC -> "MIC"
        MediaRecorder.AudioSource.VOICE_COMMUNICATION -> "VOICE_COMMUNICATION"
        MediaRecorder.AudioSource.UNPROCESSED -> "UNPROCESSED"
        else -> "SRC_$src"
    }

    private fun buildUi() {
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.background = GradientDrawable(
            GradientDrawable.Orientation.TOP_BOTTOM, intArrayOf(NgTheme.BG, NgTheme.BG2)
        )
        root.setPadding(dp(16), dp(16), dp(16), dp(16))

        val header = LinearLayout(this)
        header.orientation = LinearLayout.HORIZONTAL
        // KHONG dung View tho lam spacer o day: View tho khi do voi
        // AT_MOST se tra ve TOAN BO chieu cao duoc cap (getDefaultSize),
        // lam thanh header phong len bang ca man hinh va day moi thu
        // con lai ra ngoai — loi nay lam hong giao dien tu v1.8 toi
        // 1.8.5. Day nut sang phai bang gravity END, va khoa cung chieu
        // cao header khi addView de khong bao gio lap lai.
        header.gravity = Gravity.CENTER_VERTICAL or Gravity.END
        val gearBtn = Button(this)
        gearBtn.text = "⚙️"
        gearBtn.textSize = 17f
        gearBtn.isAllCaps = false
        gearBtn.background = NgTheme.glass(dp(10).toFloat(), 1)
        gearBtn.pressable()
        gearBtn.setOnClickListener { showSettingsMenu() }
        header.addView(gearBtn, LinearLayout.LayoutParams(dp(52), dp(44)))
        root.addView(
            header,
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(44)
            )
        )

        buffaloView = ImageView(this)
        try {
            val bmp = BitmapFactory.decodeResource(resources, R.drawable.nghe_buffalo)
            if (bmp != null) buffaloView.setImageBitmap(circleBitmap(bmp))
        } catch (e: Exception) {
            AppLog.log("UI buffalo load fail: ${e.message}")
        }
        buffaloView.setPadding(dp(4), dp(4), dp(4), dp(4))
        buffaloView.background = NgTheme.ring(NgTheme.AURORA)
        val buffaloLp = LinearLayout.LayoutParams(dp(136), dp(136))
        buffaloLp.gravity = Gravity.CENTER_HORIZONTAL
        buffaloLp.topMargin = dp(2)
        root.addView(buffaloView, buffaloLp)
        // Android 15 ep app ve tran vien (edge-to-edge): ban phim DE LEN
        // giao dien chu khong day cua so nhu truoc, adjustResize khong
        // con tac dung. Xu ly dung chuan moi: nghe WindowInsets —
        // ban phim mo thi nang day giao dien len bang chieu cao ban phim
        // va an con nghe de nut Noi + o go luon noi tren ban phim.
        val lastInsets = intArrayOf(-1, -1, -1)
        root.setOnApplyWindowInsetsListener { v, insets ->
            val imeBottom: Int
            val topInset: Int
            val barBottom: Int
            if (Build.VERSION.SDK_INT >= 30) {
                imeBottom = insets.getInsets(WindowInsets.Type.ime()).bottom
                val bars = insets.getInsets(WindowInsets.Type.systemBars())
                topInset = bars.top
                barBottom = bars.bottom
            } else {
                imeBottom = insets.systemWindowInsetBottom
                topInset = insets.systemWindowInsetTop
                barBottom = 0
            }
            val kbOpen = imeBottom > dp(80)
            v.setPadding(
                dp(16), dp(16) + topInset, dp(16),
                dp(16) + maxOf(barBottom, imeBottom)
            )
            if (::buffaloView.isInitialized) {
                buffaloView.visibility = if (kbOpen) View.GONE else View.VISIBLE
            }
            if (lastInsets[0] != imeBottom || lastInsets[1] != topInset ||
                lastInsets[2] != barBottom
            ) {
                lastInsets[0] = imeBottom
                lastInsets[1] = topInset
                lastInsets[2] = barBottom
                val dm = resources.displayMetrics
                RemoteDiag.log(
                    "INSETS ime=$imeBottom top=$topInset barBottom=$barBottom " +
                        "kb=$kbOpen rootH=${v.height} rootW=${v.width} " +
                        "padT=${v.paddingTop} padB=${v.paddingBottom} " +
                        "density=${dm.density} disp=${dm.widthPixels}x${dm.heightPixels}"
                )
                v.postDelayed({ dumpGeom(v, "insets") }, 400)
            }
            insets
        }

        statusView = TextView(this)
        // [1.9.5] Trang thai chi con den LED: xanh = da ket noi,
        // do = mat ket noi, vang = dang ket noi. Bo han dong chu trang
        // thai va dong thong so Opus/Hz theo yeu cau giao dien gon.
        statusView.text = "●"
        statusView.textSize = 26f
        statusView.setTextColor(Color.parseColor("#ef4444"))
        statusView.gravity = Gravity.CENTER
        statusView.setPadding(0, dp(8), 0, 0)
        root.addView(statusView)

        diagView = TextView(this)
        diagView.text = ""
        diagView.visibility = View.GONE
        diagView.textSize = 11f
        diagView.setTextColor(NgTheme.MUTED)
        diagView.gravity = Gravity.CENTER
        root.addView(diagView)

        scrollView = ScrollView(this)
        val scrollLp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f
        )
        scrollLp.topMargin = dp(12)
        transcriptView = TextView(this)
        transcriptView.textSize = 15f
        transcriptView.setTextColor(NgTheme.TEXT)
        transcriptView.setLineSpacing(0f, 1.25f)
        transcriptView.setPadding(dp(10), dp(10), dp(10), dp(10))
        transcriptView.background = NgTheme.glass(dp(16).toFloat(), 1)
        scrollView.addView(transcriptView)
        root.addView(scrollView, scrollLp)

        // Thanh "dang phat": song nhac theo am luong that + nut tat tieng.
        // Chi hien khi SPEAKING (Nghe dang noi / phat nhac / doc truyen).
        playBar = LinearLayout(this)
        playBar.orientation = LinearLayout.HORIZONTAL
        playBar.gravity = Gravity.CENTER_VERTICAL
        val playBarLp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, dp(44)
        )
        playBarLp.topMargin = dp(10)
        eqView = EqView(this)
        eqView.levelProvider = { decoder?.lastLevel ?: 0f }
        playBar.addView(eqView, LinearLayout.LayoutParams(0, dp(36), 1f))
        stopBtn = Button(this)
        stopBtn.text = "🔇"
        stopBtn.textSize = 18f
        stopBtn.isAllCaps = false
        stopBtn.background = NgTheme.glass(dp(12).toFloat(), 1)
        stopBtn.pressable()
        stopBtn.setOnClickListener { abortSpeaking() }
        val stopLp = LinearLayout.LayoutParams(dp(56), dp(44))
        stopLp.leftMargin = dp(8)
        playBar.addView(stopBtn, stopLp)
        playBar.visibility = View.GONE
        root.addView(playBar, playBarLp)

        talkButton = Button(this)
        talkButton.text = "🎙 Bấm để nói"
        talkButton.textSize = 19f
        talkButton.setTextColor(Color.WHITE)
        talkButton.isAllCaps = false
        val talkLp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, dp(84)
        )
        talkLp.topMargin = dp(12)
        talkButton.pressable()
        talkButton.setOnClickListener { onTalkButton() }
        root.addView(talkButton, talkLp)

        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        val rowLp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        )
        rowLp.topMargin = dp(10)
        inputField = EditText(this)
        inputField.hint = "hoặc gõ lệnh chữ…"
        inputField.setHintTextColor(NgTheme.MUTED)
        inputField.setTextColor(NgTheme.TEXT)
        inputField.textSize = 15f
        inputField.inputType = InputType.TYPE_CLASS_TEXT
        inputField.imeOptions = EditorInfo.IME_ACTION_SEND
        inputField.setSingleLine(true)
        inputField.background = NgTheme.glass(dp(12).toFloat(), 1)
        inputField.setPadding(dp(10), dp(8), dp(10), dp(8))
        inputField.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_SEND) {
                sendTextCommand()
                true
            } else false
        }
        row.addView(inputField, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        val sendBtn = Button(this)
        sendBtn.text = "Gửi"
        sendBtn.isAllCaps = false
        sendBtn.setTextColor(Color.WHITE)
        sendBtn.background = NgTheme.button(intArrayOf(NgTheme.GREEN, NgTheme.EMERALD), dp(12).toFloat())
        sendBtn.pressable()
        sendBtn.setOnClickListener { sendTextCommand() }
        val sendLp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
        )
        sendLp.leftMargin = dp(8)
        row.addView(sendBtn, sendLp)
        root.addView(row, rowLp)

        setContentView(root)
        root.postDelayed({ dumpGeom(root, "built") }, 800)
        root.postDelayed({ dumpGeom(root, "built3s") }, 3000)
        refreshUi()
        startBuffaloAnim()
    }

    private fun circleBitmap(src: Bitmap): Bitmap {
        val size = minOf(src.width, src.height)
        val out = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(out)
        val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        val rect = RectF(0f, 0f, size.toFloat(), size.toFloat())
        canvas.drawOval(rect, paint)
        paint.xfermode = PorterDuffXfermode(PorterDuff.Mode.SRC_IN)
        val srcRect = Rect(
            (src.width - size) / 2, (src.height - size) / 2,
            (src.width + size) / 2, (src.height + size) / 2
        )
        canvas.drawBitmap(src, srcRect, rect, paint)
        return out
    }

    private fun startBuffaloAnim() {
        val scale = try {
            Settings.Global.getFloat(contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f)
        } catch (e: Exception) {
            1f
        }
        if (scale == 0f) return
        val bob = ObjectAnimator.ofFloat(buffaloView, "translationY", 0f, -7f, 0f).apply {
            duration = 2600; repeatCount = ValueAnimator.INFINITE
            interpolator = AccelerateDecelerateInterpolator()
        }
        val breatheX = ObjectAnimator.ofFloat(buffaloView, "scaleX", 1f, 1.03f, 1f).apply {
            duration = 2600; repeatCount = ValueAnimator.INFINITE
            interpolator = AccelerateDecelerateInterpolator()
        }
        val breatheY = ObjectAnimator.ofFloat(buffaloView, "scaleY", 1f, 1.03f, 1f).apply {
            duration = 2600; repeatCount = ValueAnimator.INFINITE
            interpolator = AccelerateDecelerateInterpolator()
        }
        val sway = ObjectAnimator.ofFloat(buffaloView, "rotation", -1.3f, 1.3f, -1.3f).apply {
            duration = 3900; repeatCount = ValueAnimator.INFINITE
            interpolator = AccelerateDecelerateInterpolator()
        }
        buffaloAnim = AnimatorSet().apply {
            playTogether(bob, breatheX, breatheY, sway)
            start()
        }
    }

    private fun refreshUi() {
        val (status, btnText, btnColors, ringColors) = when (state) {
            State.DISCONNECTED -> Quad(
                "⚪ Mất kết nối — kiểm tra mạng rồi bấm nút dưới", "↻ Kết nối lại",
                intArrayOf(Color.parseColor("#455a64"), Color.parseColor("#263238")),
                intArrayOf(NgTheme.GRAY, NgTheme.GRAY)
            )
            State.CONNECTING -> Quad(
                "🟡 Đang kết nối server…", "🎙 Bấm để nói",
                intArrayOf(NgTheme.AMBER, Color.parseColor("#d97706")),
                intArrayOf(NgTheme.AMBER, NgTheme.AMBER)
            )
            State.IDLE -> Quad(
                "", if (handsFree) "⏹ Kết thúc trò chuyện" else "🎙 Bấm để nói",
                NgTheme.AURORA, NgTheme.AURORA
            )
            State.LISTENING -> Quad(
                "", if (handsFree) "🔴 Đang nghe… chạm để kết thúc" else "⏹ Gửi câu lệnh",
                intArrayOf(NgTheme.PINK, NgTheme.RED),
                intArrayOf(NgTheme.PINK, NgTheme.PINK)
            )
            State.SPEAKING -> Quad(
                "🔊 Nghé đang nói…", "⏸ Dừng",
                intArrayOf(NgTheme.CYAN, NgTheme.BLUE),
                intArrayOf(NgTheme.CYAN, NgTheme.CYAN)
            )
        }
        // [1.9.5] LED trang thai: do = mat ket noi, vang = dang ket
        // noi, xanh = da ket noi (moi trang thai con lai).
        statusView.setTextColor(
            when (state) {
                State.DISCONNECTED -> Color.parseColor("#ef4444")
                State.CONNECTING -> NgTheme.AMBER
                else -> Color.parseColor("#22c55e")
            }
        )
        talkButton.text = btnText
        talkButton.background = NgTheme.button(btnColors, dp(18).toFloat())
        if (::buffaloView.isInitialized) {
            buffaloView.background = NgTheme.ring(ringColors)
        }
        if (::playBar.isInitialized) {
            playBar.visibility = if (state == State.SPEAKING) View.VISIBLE else View.GONE
        }
        if (::stopBtn.isInitialized) {
            stopBtn.visibility =
                if (state == State.SPEAKING && musicPlaying) View.VISIBLE else View.GONE
        }
    }

    private data class Quad(
        val status: String, val btnText: String,
        val btnColors: IntArray, val ringColors: IntArray
    )

    private fun setState(s: State) {
        state = s
        if (s == State.SPEAKING) {
            speakingSinceMs = System.currentTimeMillis()
            speakingStartRx = decoder?.packetsReceived ?: 0
            lastHeadPos = -1L
            headStuckTicks = 0
            watchdogHandler.removeCallbacks(watchdogRunnable)
            watchdogHandler.postDelayed(watchdogRunnable, 1000)
        } else {
            watchdogHandler.removeCallbacks(watchdogRunnable)
        }
        runOnUiThread { refreshUi() }
    }

    private fun setDiag(text: String) {
        // [1.9.5] Dong thong so ky thuat khong con hien tren giao dien;
        // giu lai trong log cuc bo de chan doan khi can.
        AppLog.log("DIAG: $text")
    }

    private fun appendTranscript(text: String) {
        runOnUiThread {
            if (transcriptView.text.length > 20000) {
                transcriptView.text = transcriptView.text.subSequence(10000, transcriptView.text.length)
            }
            transcriptView.append(text)
            scrollView.post { scrollView.fullScroll(View.FOCUS_DOWN) }
        }
    }

    private fun appendUserLine(text: String) {
        replyOpen = false
        appendTranscript("\n🗣 Anh: $text\n")
    }

    private fun appendReplySentence(text: String) {
        runOnUiThread {
            if (!replyOpen) {
                transcriptView.append("🐮 Nghé: ")
                replyOpen = true
            }
            transcriptView.append(text + " ")
            scrollView.post { scrollView.fullScroll(View.FOCUS_DOWN) }
        }
    }

    private fun closeReply() {
        if (replyOpen) {
            replyOpen = false
            appendTranscript("\n")
        }
    }

    // ------------------------------------------------------------------
    // Cai dat Mic: chon AudioSource + Mic Gain (luu SharedPreferences),
    // Test Mic xem muc am truc tiep + Nghe lai 3 giay kiem tra tieng tho.
    // ------------------------------------------------------------------
    // Menu Cai dat (banh rang) v2.0.0: hai muc — Cai dat Mic (dialog cu,
    // giu nguyen) va Panel Nghe (PanelActivity gop tu NghePanel).
    // Man hinh chinh khong doi: banh rang van o cho cu, chi mo menu nay.
    private fun showSettingsMenu() {
        val ctx = this
        val layout = LinearLayout(ctx)
        layout.orientation = LinearLayout.VERTICAL
        layout.setPadding(dp(20), dp(16), dp(20), dp(8))

        val micBtn = Button(ctx)
        micBtn.text = "🎙 Cài đặt Mic"
        micBtn.isAllCaps = false
        layout.addView(micBtn)

        val panelBtn = Button(ctx)
        panelBtn.text = "🐮 Panel Nghé — cấu hình bot & MP3"
        panelBtn.isAllCaps = false
        val pLp = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        )
        pLp.topMargin = dp(10)
        panelBtn.layoutParams = pLp
        layout.addView(panelBtn)

        val dialog = AlertDialog.Builder(ctx)
            .setTitle("Cài đặt")
            .setView(layout)
            .setNegativeButton("Đóng", null)
            .create()
        micBtn.setOnClickListener {
            dialog.dismiss()
            showMicSettings()
        }
        panelBtn.setOnClickListener {
            dialog.dismiss()
            startActivity(Intent(ctx, PanelActivity::class.java))
        }
        dialog.show()
    }

    private fun showMicSettings() {
        if (state == State.LISTENING) {
            Toast.makeText(this, "Đang nghe lệnh — bấm Gửi câu lệnh trước khi test mic", Toast.LENGTH_SHORT).show()
            return
        }
        val ctx = this
        val layout = LinearLayout(ctx)
        layout.orientation = LinearLayout.VERTICAL
        layout.setPadding(dp(20), dp(14), dp(20), dp(6))

        val srcLabel = TextView(ctx)
        srcLabel.text = "Nguồn thu âm (AudioSource):"
        layout.addView(srcLabel)
        val srcValues = intArrayOf(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            MediaRecorder.AudioSource.MIC,
            MediaRecorder.AudioSource.UNPROCESSED
        )
        val srcNames = arrayOf(
            "VOICE_COMMUNICATION (chống ồn xe)",
            "VOICE_RECOGNITION",
            "MIC",
            "UNPROCESSED (không lọc)"
        )
        val spinner = Spinner(ctx)
        spinner.adapter = ArrayAdapter(ctx, android.R.layout.simple_spinner_dropdown_item, srcNames)
        val curIdx = srcValues.indexOf(prefSource)
        spinner.setSelection(if (curIdx >= 0) curIdx else 0)
        layout.addView(spinner)

        val gainLabel = TextView(ctx)
        gainLabel.setPadding(0, dp(14), 0, 0)
        layout.addView(gainLabel)
        val seek = SeekBar(ctx)
        seek.max = 350
        seek.progress = ((prefGain - 0.5f) * 100).toInt().coerceIn(0, 350)
        fun gainOf(p: Int) = 0.5f + p / 100f
        gainLabel.text = "Độ khuếch đại mic (Mic Gain): ${"%.1f".format(gainOf(seek.progress))}x"
        seek.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(sb: SeekBar?, p: Int, fromUser: Boolean) {
                gainLabel.text = "Độ khuếch đại mic (Mic Gain): ${"%.1f".format(gainOf(p))}x"
            }
            override fun onStartTrackingTouch(sb: SeekBar?) { }
            override fun onStopTrackingTouch(sb: SeekBar?) { }
        })
        layout.addView(seek)

        val noiseCheck = CheckBox(ctx)
        noiseCheck.text = "Lọc ồn + khử vọng loa (NoiseSuppressor/AEC)"
        noiseCheck.isChecked = prefNoiseFilter
        noiseCheck.setPadding(0, dp(10), 0, 0)
        layout.addView(noiseCheck)
        val noiseNote = TextView(ctx)
        noiseNote.text = "Bật khi ở xe/nơi ồn. Mức test khi nói nên quanh -24 đến -18 dB; im lặng càng thấp càng tốt."
        noiseNote.textSize = 12f
        layout.addView(noiseNote)

        val levelLabel = TextView(ctx)
        levelLabel.text = "Mức âm test: -- dB"
        levelLabel.setPadding(0, dp(14), 0, 0)
        layout.addView(levelLabel)
        val levelBar = ProgressBar(ctx, null, android.R.attr.progressBarStyleHorizontal)
        levelBar.max = 60
        levelBar.progress = 0
        layout.addView(levelBar)

        val btnRow = LinearLayout(ctx)
        btnRow.orientation = LinearLayout.HORIZONTAL
        btnRow.setPadding(0, dp(12), 0, 0)
        val testBtn = Button(ctx)
        testBtn.text = "▶ Test Mic"
        testBtn.isAllCaps = false
        val playBtn = Button(ctx)
        playBtn.text = "🔊 Nghe lại (3s)"
        playBtn.isAllCaps = false
        btnRow.addView(testBtn)
        btnRow.addView(playBtn)
        layout.addView(btnRow)

        val dialog = AlertDialog.Builder(ctx)
            .setTitle("Cài đặt Mic")
            .setView(layout)
            .setPositiveButton("Lưu") { _, _ ->
                val newSrc = srcValues[spinner.selectedItemPosition]
                val newGain = gainOf(seek.progress)
                prefSource = newSrc
                prefGain = newGain
                prefNoiseFilter = noiseCheck.isChecked
                getSharedPreferences("nghe2_settings", Context.MODE_PRIVATE)
                    .edit().putInt("audio_source", newSrc).putFloat("mic_gain", newGain)
                    .putBoolean("noise_filter", prefNoiseFilter).apply()
                AppLog.log("SETTINGS saved source=$newSrc (${sourceName(newSrc)}) gain=$newGain noiseFilter=$prefNoiseFilter")
                Toast.makeText(ctx, "Đã lưu cài đặt mic", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("Đóng", null)
            .create()

        testBtn.setOnClickListener {
            if (testRunning) {
                testRunning = false
                testBtn.text = "▶ Test Mic"
            } else {
                testRunning = true
                testBtn.text = "⏹ Dừng test"
                runMicMeter(
                    srcValues[spinner.selectedItemPosition], gainOf(seek.progress),
                    levelBar, levelLabel, testBtn
                )
            }
        }
        playBtn.setOnClickListener {
            if (testRunning) {
                Toast.makeText(ctx, "Đang test — bấm Dừng test trước", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            playBtn.isEnabled = false
            testBtn.isEnabled = false
            recordAndPlay(srcValues[spinner.selectedItemPosition], gainOf(seek.progress), levelLabel) {
                playBtn.isEnabled = true
                testBtn.isEnabled = true
            }
        }
        dialog.setOnDismissListener { testRunning = false }
        dialog.show()
    }

    private fun runMicMeter(src: Int, gain: Float, bar: ProgressBar, label: TextView, btn: Button) {
        val t = Thread {
            var rec: AudioRecord? = null
            var fx: List<AudioEffect> = emptyList()
            try {
                val minBuf = AudioRecord.getMinBufferSize(
                    16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
                )
                rec = AudioRecord(
                    src, 16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                    maxOf(minBuf, 3840)
                )
                if (rec.state != AudioRecord.STATE_INITIALIZED) {
                    throw IllegalStateException("AudioRecord init fail src=${sourceName(src)}")
                }
                fx = attachNoiseEffects(rec, prefNoiseFilter)
                rec.startRecording()
                AppLog.log("TEST MIC start src=$src (${sourceName(src)}) gain=$gain fx=${fx.size}")
                val buf = ByteArray(960)
                while (testRunning) {
                    val n = rec.read(buf, 0, buf.size)
                    if (n <= 0) continue
                    var sumSq = 0.0
                    val cnt = n / 2
                    for (i in 0 until cnt) {
                        val v = (buf[2 * i].toInt() and 0xFF) or (buf[2 * i + 1].toInt() shl 8)
                        val s = v.toShort().toInt() * gain
                        sumSq += s * s
                    }
                    val rms = if (cnt > 0) Math.sqrt(sumSq / cnt) else 0.0
                    val db = if (rms > 0) 20 * Math.log10(rms / 32768.0) else -60.0
                    runOnUiThread {
                        bar.progress = (db + 60).toInt().coerceIn(0, 60)
                        label.text = "Mức âm test: ${"%.1f".format(db)} dB"
                    }
                }
            } catch (e: Exception) {
                AppLog.log("TEST MIC ERR: ${e.message}")
                runOnUiThread {
                    Toast.makeText(this, "Test mic lỗi: ${e.message}", Toast.LENGTH_LONG).show()
                }
            } finally {
                try {
                    rec?.stop()
                } catch (e: Exception) {
                }
                try {
                    rec?.release()
                } catch (e: Exception) {
                }
                for (e in fx) { try { e.release() } catch (ex: Exception) { } }
                testRunning = false
                runOnUiThread { btn.text = "▶ Test Mic" }
            }
        }
        t.isDaemon = true
        t.start()
    }

    private fun recordAndPlay(src: Int, gain: Float, label: TextView, done: () -> Unit) {
        val t = Thread {
            var rec: AudioRecord? = null
            var track: AudioTrack? = null
            try {
                val minBuf = AudioRecord.getMinBufferSize(
                    16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
                )
                rec = AudioRecord(
                    src, 16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                    maxOf(minBuf, 3840)
                )
                if (rec.state != AudioRecord.STATE_INITIALIZED) {
                    throw IllegalStateException("AudioRecord init fail src=${sourceName(src)}")
                }
                val fx = attachNoiseEffects(rec, prefNoiseFilter)
                rec.startRecording()
                AppLog.log("TEST REC fx=${fx.size}")
                // fx giai phong cung luc voi rec o duoi qua bien cuc bo nay
                testFx = fx
                runOnUiThread { label.text = "Đang ghi thử 3 giây — nói gì đó đi…" }
                val out = ByteArrayOutputStream()
                val buf = ByteArray(960)
                val deadline = System.currentTimeMillis() + 3000
                while (System.currentTimeMillis() < deadline) {
                    val n = rec.read(buf, 0, buf.size)
                    if (n > 0) {
                        val cnt = n / 2
                        val chunk = ByteArray(cnt * 2)
                        for (i in 0 until cnt) {
                            val v = (buf[2 * i].toInt() and 0xFF) or (buf[2 * i + 1].toInt() shl 8)
                            var s = (v.toShort().toInt() * gain).toInt()
                            if (s > 32767) s = 32767
                            if (s < -32768) s = -32768
                            chunk[2 * i] = (s and 0xFF).toByte()
                            chunk[2 * i + 1] = ((s ushr 8) and 0xFF).toByte()
                        }
                        out.write(chunk)
                    }
                }
                try {
                    rec.stop()
                } catch (e: Exception) {
                }
                try {
                    rec.release()
                } catch (e: Exception) {
                }
                rec = null
                for (e in testFx) { try { e.release() } catch (ex: Exception) { } }
                testFx = emptyList()
                val pcm = out.toByteArray()
                AppLog.log("TEST REC src=$src (${sourceName(src)}) gain=$gain pcmBytes=${pcm.size}")
                runOnUiThread { label.text = "Đang phát lại đoạn vừa ghi…" }
                val minOut = AudioTrack.getMinBufferSize(
                    16000, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT
                )
                track = AudioTrack.Builder()
                    .setAudioAttributes(
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_MEDIA)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                            .build()
                    )
                    .setAudioFormat(
                        AudioFormat.Builder()
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .setSampleRate(16000)
                            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                            .build()
                    )
                    .setBufferSizeInBytes(maxOf(minOut * 2, 8192))
                    .setTransferMode(AudioTrack.MODE_STREAM)
                    .build()
                track.play()
                track.write(pcm, 0, pcm.size)
                Thread.sleep((pcm.size / 32 + 400).toLong())
                runOnUiThread { label.text = "Mức âm test: -- dB" }
            } catch (e: Exception) {
                AppLog.log("TEST PLAY ERR: ${e.message}")
                runOnUiThread {
                    Toast.makeText(this, "Nghe lại lỗi: ${e.message}", Toast.LENGTH_LONG).show()
                }
            } finally {
                try {
                    rec?.release()
                } catch (e: Exception) {
                }
                try {
                    track?.stop()
                } catch (e: Exception) {
                }
                try {
                    track?.release()
                } catch (e: Exception) {
                }
                runOnUiThread { done() }
            }
        }
        t.isDaemon = true
        t.start()
    }

    // ------------------------------------------------------------------
    // Ket noi WebSocket + hello
    // ------------------------------------------------------------------
    private fun deviceId(): String {
        val aid = Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID) ?: "nghe2-phone"
        val digest = MessageDigest.getInstance("SHA-256").digest(aid.toByteArray(Charsets.UTF_8))
        val sb = StringBuilder("02")
        for (i in 1..5) sb.append(":%02x".format(digest[i].toInt() and 0xFF))
        return sb.toString()
    }

    private fun clientId(): String {
        val prefs = getSharedPreferences("nghe2", Context.MODE_PRIVATE)
        var id = prefs.getString("client_id", null)
        if (id == null) {
            id = UUID.randomUUID().toString()
            prefs.edit().putString("client_id", id).apply()
        }
        return id
    }

    private fun connectAsync() {
        if (state == State.CONNECTING || state == State.IDLE || state == State.LISTENING || state == State.SPEAKING) return
        setState(State.CONNECTING)
        val gen = synchronized(this) { ++connGen }
        try {
            ws?.close()
        } catch (e: Exception) {
        }
        val t = Thread {
            try {
                val client = WsClient(
                    onText = { if (gen == connGen) handleText(it) },
                    onBinary = { data ->
                        if (gen == connGen) {
                            val d = decoder
                            if (d != null) {
                                d.packetsReceived++
                                d.lastPacketRxMs = System.currentTimeMillis()
                                d.packetQueue.offer(data)
                            }
                        }
                    },
                    onClosed = { reason ->
                        if (gen != connGen) {
                            // Ket noi cu bao dong tre: tuyet doi khong dung
                            // vao phien cua ket noi moi (1.8.7 thieu chan nay
                            // nen phien moi vua len da bi xoa sessionId).
                            AppLog.log("WS CLOSED (ket noi cu, bo qua): $reason")
                        } else {
                            sessionId = null
                            musicPlaying = false
                            handsFree = false
                            hfGen++
                            AppLog.log("WS CLOSED: $reason")
                            RemoteDiag.log("WS CLOSED: $reason")
                            releasePlaybackLocksNow()
                            if (!destroyed) {
                                setState(State.DISCONNECTED)
                                appendTranscript("\n[Ngắt kết nối: $reason]\n")
                                scheduleReconnect()
                            }
                        }
                    }
                )
                ws = client
                val headers = mapOf(
                    "Device-Id" to deviceId(),
                    "Client-Id" to clientId(),
                    "Protocol-Version" to "1"
                )
                client.connect(HOST, PORT, PATH, headers)
                val hello = JSONObject()
                hello.put("type", "hello")
                hello.put("version", 1)
                hello.put("features", JSONObject().put("mcp", false))
                hello.put("transport", "websocket")
                val ap = JSONObject()
                ap.put("format", "opus")
                ap.put("sample_rate", 24000)
                ap.put("channels", 1)
                ap.put("frame_duration", 60)
                hello.put("audio_params", ap)
                client.sendText(hello.toString())
            } catch (e: Exception) {
                AppLog.log("WS CONNECT FAIL: ${e.message}")
                if (!destroyed && gen == connGen) {
                    setState(State.DISCONNECTED)
                    appendTranscript("\n[Không nối được server: ${e.message}]\n")
                    scheduleReconnect()
                }
            }
        }
        t.isDaemon = true
        t.start()
    }

    private fun scheduleReconnect() {
        synchronized(this) {
            if (reconnectScheduled || destroyed) return
            reconnectScheduled = true
        }
        val t = Thread {
            Thread.sleep(3000)
            synchronized(this) { reconnectScheduled = false }
            if (!destroyed && state == State.DISCONNECTED) connectAsync()
        }
        t.isDaemon = true
        t.start()
    }

    private fun handleText(msg: String) {
        try {
            val o = JSONObject(msg)
            when (o.optString("type")) {
                "hello" -> {
                    sessionId = o.optString("session_id")
                    // Phien da song: tu day heartbeat khong tu ngat vi
                    // im lang nua (xem WsClient.sessionLive).
                    ws?.sessionLive = true
                    AppLog.log("HELLO session=$sessionId")
                    RemoteDiag.log("HELLO session=$sessionId")
                    val ap = o.optJSONObject("audio_params")
                    val sr = ap?.optInt("sample_rate", 24000) ?: 24000
                    val ch = ap?.optInt("channels", 1) ?: 1
                    initDecoder(sr, ch)
                    setState(State.IDLE)
                }
                "stt" -> {
                    val text = o.optString("text")
                    if (text.isNotBlank()) {
                        if (text.trimStart().startsWith("%")) {
                            AppLog.log("STT marker skipped: $text")
                            // Marker phat nhac/radio: icon loa tat tieng chi
                            // hien khi dang phat cac luong nay.
                            if (text.contains("play_music") || text.contains("play_radio")) {
                                musicPlaying = true
                                runOnUiThread { refreshUi() }
                            }
                        } else {
                            AppLog.log("STT: $text")
                            appendUserLine(text)
                        }
                    }
                }
                "tts" -> {
                    when (o.optString("state")) {
                        "start" -> {
                            AppLog.log("TTS START")
                            RemoteDiag.log("TTS START | ${decoder?.diagStats() ?: "no-dec"}")
                            requestAudioFocus()
                            acquirePlaybackLocks()
                            if (state == State.LISTENING) stopMicOnly()
                            if (state == State.IDLE || state == State.LISTENING) setState(State.SPEAKING)
                        }
                        "sentence_start" -> {
                            val text = o.optString("text")
                            if (text.isNotBlank()) appendReplySentence(text)
                        }
                        "stop" -> {
                            musicPlaying = false
                            closeReply()
                            AppLog.log("TTS STOP framesIn=${decoder?.framesIn} decoded=${decoder?.framesDecoded} oversize=${decoder?.oversizeDrops} primes=${decoder?.primeEvents}")
                            RemoteDiag.log("TTS STOP | ${decoder?.diagStats() ?: "no-dec"}")
                            abandonAudioFocus()
                            scheduleLocksRelease()
                            if (state == State.SPEAKING) setState(State.IDLE)
                            // [1.9.5] Tro chuyen lien tuc: Nghe noi xong
                            // thi tu mo nghe lai sau 700ms (neu anh chua
                            // bam ket thuc — hfGen doi la huy lich nay).
                            if (handsFree) {
                                val gen = ++hfGen
                                lockHandler.postDelayed({
                                    if (handsFree && gen == hfGen &&
                                        state == State.IDLE && sessionId != null
                                    ) {
                                        AppLog.log("HANDSFREE: tu mo nghe lai")
                                        startListening(auto = true)
                                    }
                                }, 700)
                            }
                        }
                    }
                }
                else -> { }
            }
        } catch (e: Exception) {
        }
    }

    private fun initDecoder(sampleRate: Int, channels: Int) {
        if (decoder == null) {
            // Server khai 24000 trong hello nhung stream TTS thuc te la
            // 48000 (codec bao format-change o moi phien chay) — mo thang
            // 48000 de khoi dung lai AudioTrack giua chung gay giat dau cau.
            val d = OpusDecoder(48000, channels)
            decoderOk = d.start()
            decoder = d
            AppLog.log("DECODER init ok=$decoderOk name=${d.codecName} outRate=${d.outRate}")
            setDiag(
                "Opus nghe: " + (if (decoderOk) "OK (${d.codecName})" else "KHÔNG DÙNG ĐƯỢC") +
                    " • 48000 Hz (server khai $sampleRate)"
            )
        }
    }

    private fun sendJson(o: JSONObject) {
        try {
            ws?.sendText(o.toString())
        } catch (e: Exception) {
        }
    }

    // [2.1.2] Loc on co san cua Android (khong them thu vien):
    // NoiseSuppressor (loc on nen xe) + AcousticEchoCanceler (khu vong
    // loa vao mic), gan dung audioSessionId cua AudioRecord dang thu.
    // May khong ho tro (isAvailable=false) thi bo qua, ghi log ro.
    private fun attachNoiseEffects(rec: AudioRecord, enabled: Boolean): List<AudioEffect> {
        if (!enabled) {
            AppLog.log("FX noise filter OFF (user setting)")
            return emptyList()
        }
        val out = mutableListOf<AudioEffect>()
        val sid = rec.audioSessionId
        try {
            if (NoiseSuppressor.isAvailable()) {
                val ns = NoiseSuppressor.create(sid)
                if (ns != null) {
                    ns.enabled = true
                    out.add(ns)
                    AppLog.log("FX NoiseSuppressor ON session=$sid")
                }
            } else {
                AppLog.log("FX NoiseSuppressor NOT available on this device")
            }
        } catch (e: Exception) {
            AppLog.log("FX NoiseSuppressor ERR: ${e.message}")
        }
        try {
            if (AcousticEchoCanceler.isAvailable()) {
                val aec = AcousticEchoCanceler.create(sid)
                if (aec != null) {
                    aec.enabled = true
                    out.add(aec)
                    AppLog.log("FX AcousticEchoCanceler ON session=$sid")
                }
            } else {
                AppLog.log("FX AcousticEchoCanceler NOT available on this device")
            }
        } catch (e: Exception) {
            AppLog.log("FX AcousticEchoCanceler ERR: ${e.message}")
        }
        return out
    }

    private fun releaseNoiseEffects() {
        for (fx in micEffects) {
            try {
                fx.enabled = false
            } catch (e: Exception) {
            }
            try {
                fx.release()
            } catch (e: Exception) {
            }
        }
        micEffects = emptyList()
    }

    // AGC mem + noise gate [2.1.2]: ban cu nang gain toi 10x nhan gain
    // tay 2.5x = 25x, keo ca on nen xe len -14 dB va vo tran. Ban moi:
    // - chi nang gain khi khung co tieng noi (RMS > -38 dBFS);
    // - khung im/on nen (RMS < -48 dBFS hoac duoi san on +6 dB) bi gate
    //   giam 0.15x va gain tu ha ve 1, khong keo on len khi im lang;
    // - tran tong gain 3.5x, dich RMS -20 dBFS, soft-clip chong vo.
    private fun processFrame(frame: ByteArray): ByteArray {
        val n = frame.size / 2
        var sumSq = 0.0
        var peak = 0
        for (i in 0 until n) {
            val v = (frame[2 * i].toInt() and 0xFF) or (frame[2 * i + 1].toInt() shl 8)
            val s = v.toShort().toInt()
            sumSq += s.toDouble() * s
            if (Math.abs(s) > peak) peak = Math.abs(s)
        }
        val rms = if (n > 0) Math.sqrt(sumSq / n) else 0.0
        micSumSq += sumSq
        micSamples += n
        if (peak > micPeak) micPeak = peak
        micFrames++
        val rmsDb = if (rms > 0) 20 * Math.log10(rms / 32768.0) else -99.0
        // San on nen: hoc cham tu khung yeu, khong hoc tu tieng noi.
        if (rmsDb < noiseFloorDb + 3.0) {
            noiseFloorDb += (rmsDb - noiseFloorDb) * 0.05
            noiseFloorDb = noiseFloorDb.coerceIn(-70.0, -35.0)
        }
        val isNoiseOnly = rmsDb < -48.0 || rmsDb < noiseFloorDb + 6.0
        val hasSpeech = rmsDb > -38.0 && rmsDb > noiseFloorDb + 10.0
        if (hasSpeech) {
            val target = (0.10 * 32768) / Math.max(rms, 1.0)
            val clamped = target.coerceIn(0.5, 3.0)
            micGain += (clamped.toFloat() - micGain) * 0.08f
        } else if (isNoiseOnly) {
            // Im lang/on nen: ha gain ve 1, khong bom on len.
            micGain += (1.0f - micGain) * 0.10f
        }
        var effGain = (micGain * prefGain).coerceIn(0.3f, 3.5f)
        if (isNoiseOnly) effGain *= 0.15f
        if (Math.abs(effGain - 1.0f) < 0.01f) return frame
        val out = ByteArray(frame.size)
        for (i in 0 until n) {
            val v = (frame[2 * i].toInt() and 0xFF) or (frame[2 * i + 1].toInt() shl 8)
            var x = v.toShort().toInt() * effGain / 32768.0f
            // Soft-clip: nen mem tren 0.85 thay vi vo tran cung.
            if (x > 0.85f) x = 0.85f + (x - 0.85f) * 0.3f
            if (x < -0.85f) x = -0.85f + (x + 0.85f) * 0.3f
            var s = (x * 32768.0f).toInt()
            if (s > 32767) s = 32767
            if (s < -32768) s = -32768
            out[2 * i] = (s and 0xFF).toByte()
            out[2 * i + 1] = ((s ushr 8) and 0xFF).toByte()
        }
        return out
    }

    private fun micStatsLine(): String {
        val rmsDb = if (micSamples > 0) 20 * Math.log10(Math.sqrt(micSumSq / micSamples) / 32768.0) else -99.0
        val peakDb = if (micPeak > 0) 20 * Math.log10(micPeak / 32768.0) else -99.0
        return "frames=$micFrames rmsDb=${"%.1f".format(rmsDb)} peakDb=${"%.1f".format(peakDb)} gain=${"%.2f".format(micGain * prefGain)} (agc=${"%.2f".format(micGain)} x user=$prefGain)"
    }

    // ------------------------------------------------------------------
    // Noi bang giong (bam de noi, che do manual)
    // ------------------------------------------------------------------
    private fun onTalkButton() {
        when (state) {
            State.IDLE -> {
                // Bam 1 lan: vao che do tro chuyen lien tuc (nghe auto).
                handsFree = true
                startListening(auto = true)
            }
            State.LISTENING -> {
                handsFree = false
                hfGen++
                stopListening()
            }
            State.SPEAKING -> {
                handsFree = false
                hfGen++
                abortSpeaking()
            }
            State.DISCONNECTED -> connectAsync()
            State.CONNECTING -> AppLog.log("TALK: bo qua vi dang CONNECTING")
        }
    }

    private fun ensureEncoder(): Boolean {
        if (encoder == null) {
            val e = OpusEncoder { packet ->
                encPackets++
                encBytes += packet.size
                if (uplinkOpen) ws?.sendBinary(packet)
            }
            encoderOk = e.start()
            encoder = e
            AppLog.log("ENC start ok=$encoderOk name=${e.codecName} rate=24000 ch=1 bitrate=32000")
            if (!encoderOk) {
                setDiag("Máy không có bộ mã hoá Opus cho micro — tạm dùng ô gõ chữ ở dưới")
            }
        }
        return encoderOk
    }

    private fun startListening(auto: Boolean = false) {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 7)
            Toast.makeText(this, "Cần quyền micro để ra lệnh bằng giọng nói", Toast.LENGTH_SHORT).show()
            return
        }
        if (!ensureEncoder()) {
            Toast.makeText(this, "Máy thiếu bộ mã hoá Opus — hãy gõ lệnh chữ", Toast.LENGTH_LONG).show()
            return
        }
        val sid = sessionId ?: run {
            AppLog.log("LISTEN blocked: sessionId null (chua co phien)")
            RemoteDiag.log("LISTEN blocked: sessionId null")
            Toast.makeText(this, "Mất phiên — app đang nối lại, thử lại sau vài giây", Toast.LENGTH_SHORT).show()
            setState(State.DISCONNECTED)
            connectAsync()
            return
        }
        val enc = encoder ?: return
        listenSeq++
        uplinkOpen = false
        micFrames = 0
        micPeak = 0
        micSumSq = 0.0
        micSamples = 0L
        micGain = 1.0f
        micPcmBytes = 0L
        encPackets = 0
        encBytes = 0L
        val minBuf = AudioRecord.getMinBufferSize(
            24000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        // Nguon uu tien lay tu Cai dat Mic (mac dinh [2.1.2]
        // VOICE_COMMUNICATION — duong cuoc goi co chong on/AEC cua may,
        // hop moi truong xe; VOICE_RECOGNITION bypass phan lon xu ly nay).
        val sources = intArrayOf(
            prefSource,
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            MediaRecorder.AudioSource.MIC
        ).distinct()
        var rec: AudioRecord? = null
        var usedSource = -1
        for (src in sources) {
            val r = AudioRecord(
                src, 24000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                maxOf(minBuf, 3840)
            )
            if (r.state == AudioRecord.STATE_INITIALIZED) {
                rec = r
                usedSource = src
                break
            }
            AppLog.log("MIC src FAIL: ${sourceName(src)} ($src)")
            try {
                r.release()
            } catch (e: Exception) {
            }
        }
        if (rec == null) {
            AppLog.log("MIC start FAIL: tat ca nguon thu deu loi")
            Toast.makeText(this, "Không mở được micro", Toast.LENGTH_SHORT).show()
            return
        }
        recorder = rec
        noiseFloorDb = -55.0
        micEffects = attachNoiseEffects(rec, prefNoiseFilter)
        AppLog.log("MIC start source=$usedSource (${sourceName(usedSource)}) rate=24000 ch=1 fmt=PCM16 userGain=$prefGain noiseFilter=$prefNoiseFilter fx=${micEffects.size}")
        recording = true
        rec.startRecording()
        val t = Thread {
            val readBuf = ByteArray(960)
            var acc = ByteArray(0)
            while (recording) {
                val n = try {
                    rec.read(readBuf, 0, readBuf.size)
                } catch (e: Exception) {
                    AppLog.log("MIC READ ERR: ${e.message}")
                    break
                }
                if (n <= 0) continue
                micPcmBytes += n
                acc += readBuf.copyOf(n)
                while (acc.size >= 1920) {
                    val frame = acc.copyOfRange(0, 1920)
                    acc = acc.copyOfRange(1920, acc.size)
                    enc.pcmQueue.offer(processFrame(frame))
                }
            }
            if (acc.isNotEmpty()) {
                val padded = ByteArray(1920)
                System.arraycopy(acc, 0, padded, 0, minOf(acc.size, 1920))
                enc.pcmQueue.offer(processFrame(padded))
            }
        }
        t.isDaemon = true
        t.start()
        val start = JSONObject()
        start.put("session_id", sid)
        start.put("type", "listen")
        start.put("state", "start")
        start.put("mode", if (auto) "auto" else "manual")
        sendJson(start)
        uplinkOpen = true
        AppLog.log("LISTEN START sent")
        setState(State.LISTENING)
    }

    // [1.9.5] Tat mic cuc bo KHONG gui listen stop: dung khi server da
    // tu ket thuc luot (che do auto) va bat dau tra loi — gui stop nua
    // se danh nhau voi luot dang chay. Mic tat trong luc Nghe noi cung
    // tranh vong tieng loa vao mic (dien thoai khong co AEC).
    private fun stopMicOnly() {
        recording = false
        try {
            recorder?.stop()
        } catch (e: Exception) {
        }
        try {
            recorder?.release()
        } catch (e: Exception) {
        }
        recorder = null
        releaseNoiseEffects()
        uplinkOpen = false
        AppLog.log("MIC off (server da nhan luot, che do auto)")
    }

    private fun stopListening() {
        recording = false
        try {
            recorder?.stop()
        } catch (e: Exception) {
        }
        try {
            recorder?.release()
        } catch (e: Exception) {
        }
        recorder = null
        releaseNoiseEffects()
        val sid = sessionId
        val seq = listenSeq
        setState(State.IDLE)
        if (sid == null) return
        // Cho 450ms de bo ma hoa day not am cuoi len server roi moi gui
        // stop — tranh cat mat chu cuoi cua cau lenh.
        val t = Thread {
            Thread.sleep(450)
            if (seq == listenSeq) {
                val stop = JSONObject()
                stop.put("session_id", sid)
                stop.put("type", "listen")
                stop.put("state", "stop")
                sendJson(stop)
                uplinkOpen = false
                AppLog.log("LISTEN STOP sent (delay 450ms) " + micStatsLine())
                AppLog.log(
                    "TX pcmBytes=$micPcmBytes opusPackets=$encPackets opusBytes=$encBytes avgPkt=" +
                        if (encPackets > 0) (encBytes / encPackets).toString() else "0"
                )
            }
        }
        t.isDaemon = true
        t.start()
    }

    private fun abortSpeaking() {
        musicPlaying = false
        val o = JSONObject()
        sessionId?.let { o.put("session_id", it) }
        o.put("type", "abort")
        sendJson(o)
        decoder?.fadeOutAndFlush()
        closeReply()
        setState(State.IDLE)
    }

    // ------------------------------------------------------------------
    // Len chu (listen detect) - duong di da probe chung minh chay tot
    // ------------------------------------------------------------------
    private fun sendTextCommand() {
        val text = inputField.text.toString().trim()
        if (text.isEmpty()) return
        if (state != State.IDLE && state != State.SPEAKING) {
            Toast.makeText(this, "Chưa kết nối được server", Toast.LENGTH_SHORT).show()
            return
        }
        if (state == State.SPEAKING) abortSpeaking()
        val sid = sessionId ?: run {
            AppLog.log("TEXT blocked: sessionId null (chua co phien)")
            RemoteDiag.log("TEXT blocked: sessionId null")
            Toast.makeText(this, "Mất phiên — app đang nối lại, gửi lại sau vài giây", Toast.LENGTH_SHORT).show()
            setState(State.DISCONNECTED)
            connectAsync()
            return
        }
        val o = JSONObject()
        o.put("session_id", sid)
        o.put("type", "listen")
        o.put("state", "detect")
        o.put("text", text)
        sendJson(o)
        appendUserLine(text)
        inputField.text.clear()
    }

    override fun onDestroy() {
        destroyed = true
        releasePlaybackLocksNow()
        recording = false
        testRunning = false
        try {
            stopService(Intent(this, NgheService::class.java))
        } catch (e: Exception) {
        }
        try {
            recorder?.release()
        } catch (e: Exception) {
        }
        encoder?.stop()
        decoder?.stop()
        ws?.close()
        super.onDestroy()
    }
}
