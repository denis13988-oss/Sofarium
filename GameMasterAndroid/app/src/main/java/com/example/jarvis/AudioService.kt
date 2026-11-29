package com.example.jarvis

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.Process
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import org.json.JSONObject
import java.io.DataInputStream
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * Фоновый сервис «телефон = колонки ПК».
 * Принимает PCM-звук с ПК (UDP, запасной TCP) и играет его через AudioTrack.
 * Работает с погашенным экраном: foreground-сервис + WakeLock + WifiLock.
 */
class AudioService : Service() {

    companion object {
        const val ACTION_START = "com.example.jarvis.AUDIO_START"
        const val ACTION_STOP = "com.example.jarvis.AUDIO_STOP"
        const val EXTRA_HOST = "host"
        const val EXTRA_PIN = "pin"
        const val EXTRA_MODE = "mode"        // auto | udp | tcp
        const val EXTRA_BUFFER = "buffer_ms" // целевой буфер (задержка) в мс
        const val AUDIO_PORT = 5051
        const val USB_HOST = "127.0.0.1"
        private const val CHANNEL_ID = "jarvis_audio"
        private const val NOTIF_ID = 51
        private const val PACKET_MS = 5   // ПК шлёт пакеты по 5 мс
        private const val IDLE_STOP_MS = 10 * 60 * 1000L   // ПК молчит 10 минут (уснул, выключен) — не держим телефон бодрым

        // Состояние для интерфейса (читается из MainActivity)
        @Volatile var running = false
        @Volatile var state = "stopped"       // stopped | connecting | playing | waiting | pin_error | error
        @Volatile var transport = ""
        @Volatile var packets = 0L
        @Volatile var lost = 0L
        @Volatile var dropped = 0L
        @Volatile var queueMs = 0
        @Volatile var sampleRate = 0
        @Volatile var host = ""
        @Volatile var lastError = ""
        @Volatile var targetMs = 0          // текущий запас (в авто-режиме подстраивается сам)
        @Volatile var underruns = 0L        // сколько раз звук «кончался» (заикания)
        @Volatile var concealed = 0L        // сколько потерянных пакетов закрыто повтором
        @Volatile var trackMs = 0           // буфер самого проигрывателя Android
        @Volatile var bluetooth = false     // звук уходит в Bluetooth-наушники (сами добавляют 150–250 мс)

        fun stateJson(): String = JSONObject().apply {
            put("running", running); put("state", state); put("transport", transport)
            put("packets", packets); put("lost", lost); put("dropped", dropped)
            put("queueMs", queueMs); put("sampleRate", sampleRate); put("host", host)
            put("error", lastError); put("targetMs", targetMs); put("underruns", underruns)
            put("concealed", concealed); put("trackMs", trackMs); put("bluetooth", bluetooth)
        }.toString()
    }

    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLocks = mutableListOf<WifiManager.WifiLock>()
    @Volatile private var active = false
    @Volatile private var generation = 0
    private var netThread: Thread? = null
    private var playThread: Thread? = null
    private val queue = ArrayBlockingQueue<ByteArray>(400)
    @Volatile private var udpSocket: DatagramSocket? = null
    @Volatile private var tcpSocket: Socket? = null
    @Volatile private var targetPackets = 8    // запас в пакетах по 5 мс
    @Volatile private var adaptive = true      // «Авто»: запас сам ищет минимум без заиканий
    @Volatile private var trackRate = 0
    @Volatile private var needFade = false     // после разрыва в звуке следующий пакет начинаем плавно (без щелчка)
    private var lastPcm: ByteArray? = null     // для заполнения потерь (только сетевой поток)
    private var startKey = ""                  // с какими параметрами сейчас запущено (повторный такой же запуск игнорируем)
    private var noisyRegistered = false

    /** Наушники выдернули / Bluetooth отвалился: без этого игра внезапно заорала бы из динамика телефона. */
    private val noisyReceiver = object : BroadcastReceiver() {
        override fun onReceive(c: Context?, i: Intent?) {
            if (i?.action == AudioManager.ACTION_AUDIO_BECOMING_NOISY && running) {
                lastError = Lang.t("Наушники отключились — звук остановлен", "Headphones disconnected — sound stopped", "Навушники від'єдналися — звук зупинено")
                stopEverything()
                state = "off"
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> { stopEverything(); return START_NOT_STICKY }
            ACTION_START -> {
                val h = intent.getStringExtra(EXTRA_HOST) ?: return START_NOT_STICKY
                val pin = intent.getStringExtra(EXTRA_PIN) ?: ""
                val mode = intent.getStringExtra(EXTRA_MODE) ?: "auto"
                // 0 = «Авто»: начинаем с 40 мс и подстраиваемся под сеть
                val bufferMs = intent.getIntExtra(EXTRA_BUFFER, 0).let { if (it <= 0) 0 else it.coerceIn(20, 400) }
                try {
                    startForegroundNow(h)
                } catch (e: Exception) {
                    // Android 12+ не даёт запустить звук, пока приложение не на экране
                    lastError = Lang.t("Открой GameMaster на телефоне, чтобы включить звук", "Open GameMaster on the phone to turn the sound on", "Відкрий GameMaster на телефоні, щоб увімкнути звук")
                    state = "error"
                    stopSelf()
                    return START_NOT_STICKY
                }
                val key = "$h|$pin|$mode|$bufferMs"
                // Кнопка «Телефон» присылает запуск дважды (ответ сервера + команда по сокету) — второй раз не перезапускаем
                if (running && key == startKey && netThread?.isAlive == true && playThread?.isAlive == true) return START_REDELIVER_INTENT
                startKey = key
                startStreaming(h, pin, mode, bufferMs)
                return START_REDELIVER_INTENT   // система убила сервис ради памяти — поднимет заново с теми же параметрами
            }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        stopEverything()
        super.onDestroy()
    }

    // ------------------------------------------------------------------ foreground

    private fun startForegroundNow(h: String) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CHANNEL_ID) == null) {
            val ch = NotificationChannel(CHANNEL_ID, Lang.t("Звук с ПК", "PC sound", "Звук з ПК"), NotificationManager.IMPORTANCE_LOW)
            ch.description = Lang.t("Трансляция звука компьютера на телефон", "Streaming PC sound to the phone", "Трансляція звуку комп'ютера на телефон")
            ch.setShowBadge(false)
            nm.createNotificationChannel(ch)
        }
        val piFlags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        val openApp = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP), piFlags)
        val stop = PendingIntent.getService(this, 1, Intent(this, AudioService::class.java)
            .setAction(ACTION_STOP), piFlags)
        val notif: Notification = NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_lock_silent_mode_off)
            .setContentTitle(Lang.t("GameMaster: звук с ПК", "GameMaster: PC sound", "GameMaster: звук з ПК"))
            .setContentText(Lang.t("Телефон работает как колонки", "The phone works as speakers", "Телефон працює як колонки") + " ($h)")
            .setOngoing(true)
            .setContentIntent(openApp)
            .addAction(android.R.drawable.ic_media_pause, Lang.t("Остановить", "Stop", "Зупинити"), stop)
            .setCategory(NotificationCompat.CATEGORY_TRANSPORT)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .build()
        val type = if (Build.VERSION.SDK_INT >= 29) ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK else 0
        ServiceCompat.startForeground(this, NOTIF_ID, notif, type)
    }

    private fun acquireLocks() {
        releaseLocks()   // прошлые замки отпускаем: иначе при каждом перезапуске звука копился бы «вечный» WakeLock
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Jarvis:audio").apply {
            setReferenceCounted(false); acquire()
        }
        val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        @Suppress("DEPRECATION")
        val modes = mutableListOf(WifiManager.WIFI_MODE_FULL_HIGH_PERF)
        if (Build.VERSION.SDK_INT >= 29) modes.add(WifiManager.WIFI_MODE_FULL_LOW_LATENCY)
        for (m in modes) {
            try {
                wm.createWifiLock(m, "Jarvis:audio:$m").apply { setReferenceCounted(false); acquire() }
                    .also { wifiLocks.add(it) }
            } catch (_: Exception) {}
        }
    }

    private fun releaseLocks() {
        try { wakeLock?.let { if (it.isHeld) it.release() } } catch (_: Exception) {}
        wakeLock = null
        for (l in wifiLocks) try { if (l.isHeld) l.release() } catch (_: Exception) {}
        wifiLocks.clear()
    }

    // ------------------------------------------------------------------ streaming

    private fun startStreaming(h: String, pin: String, mode: String, bufferMs: Int) {
        stopThreads()
        host = h; packets = 0; lost = 0; dropped = 0; lastError = ""; underruns = 0; concealed = 0
        adaptive = bufferMs == 0
        targetPackets = if (adaptive) 8 else (bufferMs / PACKET_MS).coerceAtLeast(4)
        targetMs = targetPackets * PACKET_MS
        queue.clear()
        lastPcm = null
        needFade = true
        generation++          // новый запуск: потоки прошлого запуска увидят это и завершатся
        active = true
        running = true
        state = "connecting"
        UsbNet.start()
        acquireLocks()
        if (!noisyRegistered) {
            try {
                val f = IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY)
                if (Build.VERSION.SDK_INT >= 33) registerReceiver(noisyReceiver, f, Context.RECEIVER_NOT_EXPORTED)
                else registerReceiver(noisyReceiver, f)
                noisyRegistered = true
            } catch (_: Exception) {}
        }
        val g = generation
        netThread = thread(name = "jarvis-audio-net") { networkLoop(h, pin, mode, g) }
        playThread = thread(name = "jarvis-audio-play") { playLoop(g) }
    }

    private fun stopThreads() {
        active = false
        generation++
        try { sendBye() } catch (_: Exception) {}
        try { udpSocket?.close() } catch (_: Exception) {}
        try { tcpSocket?.close() } catch (_: Exception) {}
        netThread?.interrupt(); playThread?.interrupt()
        try { netThread?.join(500) } catch (_: Exception) {}
        try { playThread?.join(500) } catch (_: Exception) {}
        netThread = null; playThread = null
    }

    private fun stopEverything() {
        stopThreads()
        releaseLocks()
        if (noisyRegistered) { try { unregisterReceiver(noisyReceiver) } catch (_: Exception) {}; noisyRegistered = false }
        startKey = ""
        running = false
        state = "stopped"
        transport = ""
        queueMs = 0
        try { ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE) } catch (_: Exception) {}
        stopSelf()
    }

    private fun sendBye() {
        val s = udpSocket ?: return
        thread {
            try {
                val bye = "JBYE".toByteArray()
                s.send(DatagramPacket(bye, bye.size))   // сокет «привязан» к ПК (connect), адрес уже известен
            } catch (_: Exception) {}
        }.join(300)
    }

    /**
     * Кабель воткнули/выдернули по сравнению с тем, на чём сейчас играем
     * (UsbNet проверяет это в своём потоке, здесь только читаем переменную — без задержек звука).
     */
    private fun usbChanged(current: String?): Boolean = UsbNet.host != current

    private fun networkLoop(h: String, pin: String, mode: String, g: Int) {
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
        var useUdp = mode != "tcp"
        var udpWorks = false            // ПК хоть раз ответил по UDP — значит, UDP в этой сети проходит
        var waitingSince = System.currentTimeMillis()
        while (live(g)) {
            if (state == "playing") waitingSince = System.currentTimeMillis()
            else if (System.currentTimeMillis() - waitingSince > IDLE_STOP_MS) {
                lastError = Lang.t("ПК долго не отвечает — звук остановлен", "The PC is not responding — sound stopped", "ПК довго не відповідає — звук зупинено")
                android.os.Handler(mainLooper).post { if (live(g)) { stopEverything(); state = "off" } }
                return
            }
            // 1) Кабель — всегда в приоритете.
            //    adb-туннель умеет только TCP; USB-модем — обычная сеть, там быстрее UDP.
            val usb = UsbNet.host
            if (usb != null) {
                try {
                    if (usb == UsbNet.ADB_HOST) runTcp(usb, pin, usb, g) else runUdp(usb, pin, false, usb, g)
                } catch (e: Exception) { if (live(g)) lastError = e.message ?: e.toString() }
                if (!live(g) || state == "pin_error" || state == "off") break
                state = "waiting"
                try { Thread.sleep(300) } catch (_: InterruptedException) { break }
                continue
            }
            // 2) Wi-Fi
            if (h.isBlank()) {
                state = "waiting"; transport = "USB?"
                try { Thread.sleep(1000) } catch (_: InterruptedException) { break }
                continue
            }
            val res = try {
                if (useUdp) runUdp(h, pin, mode == "auto" && !udpWorks, null, g) else runTcp(h, pin, null, g)
            } catch (e: Exception) {
                if (live(g)) lastError = e.message ?: e.toString()
                if (useUdp) -1 else 0    // сбой сети посреди UDP — это не повод уходить на TCP: просто пробуем ещё раз
            }
            if (!live(g) || state == "pin_error" || state == "off") break
            if (mode == "auto") {
                if (useUdp) {
                    if (res > 0) udpWorks = true
                    // ПК по UDP вообще не ответил за 3 с (роутер или брандмауэр режет UDP) — пробуем TCP
                    if (res == 0) useUdp = false
                } else {
                    useUdp = true   // после любого обрыва TCP снова начинаем с UDP: он быстрее и не «залипает»
                }
            }
            state = "waiting"
            try { Thread.sleep(800) } catch (_: InterruptedException) { break }
        }
        if (live(g) && (state == "pin_error" || state == "off")) {
            // Неверный PIN или на ПК выбраны наушники/колонки — выключаем сервис
            val finalState = state
            val err = lastError
            android.os.Handler(mainLooper).post {
                stopEverything()
                state = finalState
                lastError = err
            }
        }
    }

    /** Поток относится к текущему запуску (старые потоки после перезапуска сами завершаются). */
    private fun live(g: Int) = active && g == generation

    /** @return 0 — ПК по UDP не ответил вовсе; 1 — ответил (JOK), но звука не было; 2 — звук шёл. */
    private fun runUdp(h: String, pin: String, autoFallback: Boolean, usbTarget: String?, g: Int): Int {
        transport = if (usbTarget != null) "USB" else "UDP"
        val addr = InetSocketAddress(h, AUDIO_PORT)
        val sock = DatagramSocket()
        udpSocket = sock
        sock.receiveBufferSize = 1 shl 18
        sock.soTimeout = 500
        sock.connect(addr)               // принимаем пакеты только от своего ПК: чужой в сети не подсунет звук или «стоп»
        val hello = "JHELLO $pin".toByteArray()
        val buf = ByteArray(4096)
        val pkt = DatagramPacket(buf, buf.size)
        var lastHello = 0L
        var lastAudio = System.currentTimeMillis()
        val started = lastAudio
        var hadAudio = false
        var gotOk = false
        var lastSeq = -1L
        try {
            while (live(g)) {
                val now = System.currentTimeMillis()
                if (now - lastHello > 1000) {
                    lastHello = now
                    try { sock.send(DatagramPacket(hello, hello.size)) } catch (_: IOException) {}
                }
                if (usbChanged(usbTarget)) return if (hadAudio) 2 else 1
                try {
                    pkt.length = buf.size
                    sock.receive(pkt)
                } catch (_: SocketTimeoutException) {
                    val t = System.currentTimeMillis()
                    if (!hadAudio && !gotOk && autoFallback && t - started > 3000) return 0
                    if (hadAudio && t - lastAudio > 3000) { state = "waiting"; return 2 }
                    if (!hadAudio && gotOk && t - started > 20000) return 1   // ПК ответил, но звука нет: захват не запустился
                    continue
                } catch (_: java.net.PortUnreachableException) {
                    // ПК есть, но порт закрыт (сервер перезапускается) — подождём и спросим снова
                    try { Thread.sleep(300) } catch (_: InterruptedException) { return if (hadAudio) 2 else 0 }
                    if (!hadAudio && !gotOk && autoFallback && System.currentTimeMillis() - started > 3000) return 0
                    continue
                }
                val n = pkt.length
                if (n == 3 && buf[0] == 'J'.code.toByte() && buf[1] == 'O'.code.toByte() && buf[2] == 'K'.code.toByte()) {
                    gotOk = true
                    continue
                }
                if (n == 4 && buf[0] == 'J'.code.toByte() && buf[1] == 'P'.code.toByte()) {
                    state = "pin_error"; lastError = Lang.t("Неверный PIN", "Wrong PIN", "Неправильний PIN"); return 1
                }
                if (n == 4 && buf[0] == 'J'.code.toByte() && buf[1] == 'O'.code.toByte() && buf[2] == 'F'.code.toByte()) {
                    state = "off"; lastError = Lang.t("На ПК выбран другой выход звука", "Another sound output is selected on the PC", "На ПК вибрано інший вихід звуку"); return 1
                }
                if (n > 12 && buf[0] == 'J'.code.toByte() && buf[1] == 'A'.code.toByte()) {
                    lastSeq = handlePacket(buf, n, lastSeq)
                    lastAudio = System.currentTimeMillis()
                    hadAudio = true
                }
            }
        } finally {
            try { sock.close() } catch (_: Exception) {}
            if (udpSocket === sock) udpSocket = null   // не затираем сокет уже нового запуска
        }
        return if (hadAudio) 2 else if (gotOk) 1 else 0
    }

    /** @return 0 — не подключились / звука не было; 2 — звук шёл. */
    private fun runTcp(h: String, pin: String, usbTarget: String?, g: Int): Int {
        transport = if (usbTarget != null) "USB" else "TCP"
        val sock = Socket()
        tcpSocket = sock
        var hadAudio = false
        try {
            sock.tcpNoDelay = true
            sock.receiveBufferSize = 1 shl 16
            sock.connect(InetSocketAddress(h, AUDIO_PORT), 3000)
            sock.soTimeout = 3000
            sock.getOutputStream().write("JHELLO $pin\n".toByteArray())
            val input = DataInputStream(sock.getInputStream().buffered(1 shl 15))
            val head = ByteArray(4)
            input.readFully(head, 0, 3)
            if (head[0] == 'J'.code.toByte() && head[1] == 'P'.code.toByte()) {
                state = "pin_error"; lastError = Lang.t("Неверный PIN", "Wrong PIN", "Неправильний PIN"); return 0
            }
            if (head[0] == 'J'.code.toByte() && head[1] == 'O'.code.toByte() && head[2] == 'F'.code.toByte()) {
                state = "off"; lastError = Lang.t("На ПК выбран другой выход звука", "Another sound output is selected on the PC", "На ПК вибрано інший вихід звуку"); return 0
            }
            input.readByte() // '\n' после JOK
            sock.soTimeout = 8000   // ПК может несколько секунд открывать захват звука
            val buf = ByteArray(8192)
            var lastSeq = -1L
            while (live(g)) {
                val lo = input.readUnsignedByte()
                val hi = input.readUnsignedByte()
                val len = lo or (hi shl 8)
                if (len <= 0 || len > buf.size) throw IllegalStateException("bad frame $len")
                input.readFully(buf, 0, len)
                lastSeq = handlePacket(buf, len, lastSeq)
                hadAudio = true
                if (usbChanged(usbTarget)) return 2
            }
        } finally {
            try { sock.close() } catch (_: Exception) {}
            if (tcpSocket === sock) tcpSocket = null
        }
        return if (hadAudio) 2 else 0
    }

    private fun handlePacket(buf: ByteArray, n: Int, lastSeq: Long): Long {
        val bb = ByteBuffer.wrap(buf, 0, n).order(ByteOrder.LITTLE_ENDIAN)
        bb.position(4)
        val rate = bb.int
        val seq = bb.int.toLong() and 0xFFFFFFFFL
        if (rate < 8000 || rate > 192000 || (n - 12) % 4 != 0) return lastSeq   // мусор вместо пакета
        if (lastSeq >= 0 && seq <= lastSeq && lastSeq - seq < 1000) return lastSeq // дубликат/опоздавший
        if (lastSeq >= 0 && seq > lastSeq + 1 && seq - lastSeq < 1000) {
            val gap = (seq - lastSeq - 1).toInt()
            lost += gap
            // Короткую дыру (до 20 мс) закрываем затухающим повтором последнего пакета:
            // ритм не сбивается, вместо щелчка — незаметная «склейка»
            val prev = lastPcm
            if (prev != null && gap <= 4) {
                var gain = 0.6f
                repeat(gap) { enqueue(scaled(prev, gain)); gain *= 0.5f; concealed++ }
            }
            needFade = true   // после дыры звук возвращается плавно
        }
        sampleRate = rate
        packets++
        if (state != "playing") state = "playing"
        val pcm = buf.copyOfRange(12, n)
        lastPcm = pcm
        enqueue(pcm)
        return seq
    }

    private fun enqueue(pcm: ByteArray) {
        if (!queue.offer(pcm)) { queue.poll(); queue.offer(pcm); dropped++ }
    }

    private fun sample(pcm: ByteArray, i: Int): Int =
        ((pcm[i].toInt() and 0xFF) or (pcm[i + 1].toInt() shl 8)).toShort().toInt()

    private fun put(out: ByteArray, i: Int, v: Int) {
        val c = v.coerceIn(-32768, 32767)
        out[i] = (c and 0xFF).toByte(); out[i + 1] = ((c shr 8) and 0xFF).toByte()
    }

    /** Копия пакета с другой громкостью (PCM 16 бит). */
    private fun scaled(pcm: ByteArray, gain: Float): ByteArray {
        val out = ByteArray(pcm.size)
        var i = 0
        while (i + 1 < pcm.size) { put(out, i, (sample(pcm, i) * gain).toInt()); i += 2 }
        return out
    }

    /** Плавное нарастание за первые ~3 мс пакета: после паузы или разрыва звук не «щёлкает». */
    private fun fadedIn(pcm: ByteArray, rate: Int): ByteArray {
        val frames = pcm.size / 4
        val n = minOf(frames, maxOf(16, rate * 3 / 1000))
        val out = pcm.copyOf()
        for (f in 0 until n) {
            val g = f.toFloat() / n
            put(out, f * 4, (sample(pcm, f * 4) * g).toInt())
            put(out, f * 4 + 2, (sample(pcm, f * 4 + 2) * g).toInt())
        }
        return out
    }

    /**
     * Плавная подстройка под разницу часов ПК и телефона: пакет чуть растягивается или сжимается на один кадр
     * (1/240 длины) пересчётом с интерполяцией. На слух незаметно — в отличие от выкидывания или повтора кадра,
     * которое на ровном тоне даёт «песок».
     */
    private fun resampled(pcm: ByteArray, delta: Int): ByteArray {
        val n = pcm.size / 4
        val m = n + delta
        if (n < 8 || m < 4) return pcm
        val out = ByteArray(m * 4)
        val step = (n - 1).toFloat() / (m - 1)
        for (i in 0 until m) {
            val p = i * step
            val k = p.toInt().coerceAtMost(n - 1)
            val k1 = minOf(k + 1, n - 1)
            val f = p - k
            val l0 = sample(pcm, k * 4); val l1 = sample(pcm, k1 * 4)
            val r0 = sample(pcm, k * 4 + 2); val r1 = sample(pcm, k1 * 4 + 2)
            put(out, i * 4, (l0 + (l1 - l0) * f).toInt())
            put(out, i * 4 + 2, (r0 + (r1 - r0) * f).toInt())
        }
        return out
    }

    // ------------------------------------------------------------------ playback

    private fun burstFrames(rate: Int): Int {
        return try {
            val am = getSystemService(Context.AUDIO_SERVICE) as AudioManager
            (am.getProperty(AudioManager.PROPERTY_OUTPUT_FRAMES_PER_BUFFER) ?: "").toInt().coerceIn(48, 4096)
        } catch (_: Exception) { rate / 100 }
    }

    private fun bluetoothOutput(): Boolean {
        return try {
            val am = getSystemService(Context.AUDIO_SERVICE) as AudioManager
            @Suppress("DEPRECATION")
            am.isBluetoothA2dpOn
        } catch (_: Exception) { false }
    }

    private fun buildTrack(rate: Int): AudioTrack {
        val minBuf = AudioTrack.getMinBufferSize(rate, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT)
        if (minBuf <= 0) throw IllegalStateException("частота $rate Гц не поддерживается")
        val bytesPerMs = rate * 4 / 1000
        // ёмкость с запасом (её можно только уменьшать): рабочий размер ниже ставим маленьким и растим, если заикается
        val size = maxOf(minBuf, bytesPerMs * 80)
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
            .build()
        val fmt = AudioFormat.Builder()
            .setSampleRate(rate)
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
            .build()
        val t = if (Build.VERSION.SDK_INT >= 26) {
            AudioTrack.Builder()
                .setAudioAttributes(attrs)
                .setAudioFormat(fmt)
                .setBufferSizeInBytes(size)
                .setTransferMode(AudioTrack.MODE_STREAM)
                .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY)
                .build()
        } else {
            @Suppress("DEPRECATION")
            AudioTrack(AudioManager.STREAM_MUSIC, rate, AudioFormat.CHANNEL_OUT_STEREO,
                AudioFormat.ENCODING_PCM_16BIT, size, AudioTrack.MODE_STREAM)
        }
        if (t.state != AudioTrack.STATE_INITIALIZED) {
            try { t.release() } catch (_: Exception) {}
            throw IllegalStateException("проигрыватель не открылся ($rate Гц)")
        }
        // Раньше буфер проигрывателя (20–40 мс) всегда был полон — это чистая лишняя задержка.
        // Держим в нём ~2 «порции» звуковой карты телефона (обычно 8–20 мс); мало — сам вырастет.
        try {
            val want = maxOf(burstFrames(rate) * 2, rate * 12 / 1000)
            t.setBufferSizeInFrames(want.coerceAtMost(t.bufferCapacityInFrames))
            trackMs = t.bufferSizeInFrames * 1000 / rate
        } catch (_: Exception) { trackMs = size / bytesPerMs }
        return t
    }

    private fun setTarget(p: Int) {
        targetPackets = p.coerceIn(5, 40)
        targetMs = targetPackets * PACKET_MS
    }

    private fun playLoop(g: Int) {
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
        var track: AudioTrack? = null
        var prebuffering = true
        var avgQueue = targetPackets.toFloat()        // сглаженный уровень очереди
        var winStart = System.currentTimeMillis()     // окно наблюдения за запасом (15 с)
        var minQ = Int.MAX_VALUE                      // самый низкий уровень очереди за окно
        var holdUntil = 0L                            // после заикания минуту не уменьшаем запас
        var trackUnderruns = 0
        var trackFails = 0
        try {
            while (live(g)) {
                queueMs = queue.size * PACKET_MS
                if (prebuffering) {
                    // Копим небольшой запас, чтобы не было заиканий
                    if (queue.size < targetPackets) { Thread.sleep(2); continue }
                    prebuffering = false
                    needFade = true
                    avgQueue = queue.size.toFloat()
                    minQ = Int.MAX_VALUE; winStart = System.currentTimeMillis()
                }
                val pcm = queue.poll(40, TimeUnit.MILLISECONDS)
                val now = System.currentTimeMillis()
                if (pcm == null) {
                    // Звук кончился (сеть запнулась). В «Авто» — запас побольше, чтобы не повторялось
                    if (state == "playing") {
                        underruns++
                        if (adaptive) setTarget(targetPackets + 3)
                        holdUntil = now + 60000
                    }
                    prebuffering = true
                    continue
                }

                val rate = sampleRate
                if (track == null || rate != trackRate) {
                    try { track?.release() } catch (_: Exception) {}
                    track = try { buildTrack(rate).also { it.play() } } catch (e: Exception) {
                        // раньше одна такая ошибка навсегда оставляла телефон без звука с надписью «играет»
                        lastError = Lang.t("Телефон не смог открыть звук", "The phone could not open audio", "Телефон не зміг відкрити звук") + ": ${e.message ?: e}"
                        null
                    }
                    if (track == null) {
                        trackFails++
                        if (trackFails > 20) { state = "error"; return }
                        queue.clear(); prebuffering = true
                        Thread.sleep(300)
                        continue
                    }
                    trackFails = 0
                    trackRate = rate
                    trackUnderruns = 0
                    needFade = true
                    bluetooth = bluetoothOutput()
                }

                val q = queue.size
                if (q < minQ) minQ = q
                avgQueue += (q - avgQueue) * 0.02f
                // Сеть принесла пачку (запас вдвое больше нужного) — сразу сбрасываем лишнее, иначе задержка застрянет
                if (q > targetPackets * 2 + 10) {
                    repeat(q - targetPackets) { if (queue.poll() != null) dropped++ }
                    avgQueue = targetPackets.toFloat()
                    needFade = true
                }
                // Мелкий дрейф часов ПК/телефона — плавно, на один кадр за пакет
                var out = when {
                    avgQueue > targetPackets + 1.5f -> resampled(pcm, -1)
                    avgQueue < targetPackets - 1.5f && q > 0 -> resampled(pcm, +1)
                    else -> pcm
                }
                if (needFade) { needFade = false; out = fadedIn(out, rate) }

                // Проигрыватель сам остался без звука, хотя в очереди он был — его буфер мал для этого телефона: растим
                if (Build.VERSION.SDK_INT >= 24) {
                    try {
                        val u = track.underrunCount
                        if (u > trackUnderruns) {
                            trackUnderruns = u
                            if (q > 0) {
                                val bigger = (track.bufferSizeInFrames * 3 / 2).coerceAtMost(track.bufferCapacityInFrames)
                                track.setBufferSizeInFrames(bigger)
                                trackMs = track.bufferSizeInFrames * 1000 / rate
                                holdUntil = now + 60000
                            }
                        }
                    } catch (_: Exception) {}
                }
                // «Авто»: раз в 15 с смотрим, сколько запаса реально оставалось. Почти ноль — добавляем 5 мс;
                // стабильно три пакета и больше и минуту без заиканий — убираем 5 мс (не ниже 25 мс).
                if (adaptive && now - winStart > 15000) {
                    if (minQ <= 1) setTarget(targetPackets + 1)
                    else if (minQ >= 3 && now > holdUntil) setTarget(targetPackets - 1)
                    winStart = now; minQ = Int.MAX_VALUE
                    bluetooth = bluetoothOutput()
                }

                val w = try { track.write(out, 0, out.size) } catch (_: Exception) { -1 }
                if (w < 0) {
                    // проигрыватель «умер» (перезапуск звука в системе, смена наушников) — открываем заново
                    try { track.release() } catch (_: Exception) {}
                    track = null
                    needFade = true
                    Thread.sleep(100)
                }
            }
        } catch (_: InterruptedException) {
        } catch (e: Exception) {
            lastError = e.message ?: e.toString()
            state = "error"
        } finally {
            try { track?.pause(); track?.flush(); track?.release() } catch (_: Exception) {}
        }
    }
}
