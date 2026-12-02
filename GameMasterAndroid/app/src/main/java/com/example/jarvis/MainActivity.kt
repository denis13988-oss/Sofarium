package com.example.jarvis

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.media.AudioManager
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.provider.Settings
import android.speech.RecognizerIntent
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.FrameLayout
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException
import kotlin.concurrent.thread

class MainActivity : Activity() {
    private lateinit var webView: WebView

    companion object {
        private const val REQ_VOICE = 1001
        private const val REQ_NOTIF = 1002
        private const val DISCOVERY_PORT = 5052
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // Кнопки громкости телефона регулируют звук с ПК
        volumeControlStream = AudioManager.STREAM_MUSIC
        Lang.set(getSharedPreferences("gm", MODE_PRIVATE).getString("lang", "") ?: "")
        UsbNet.start()

        // Рисуем на весь экран сами и отступаем от статус-бара, жестов и клавиатуры.
        // (Android 15+ всё равно включает edge-to-edge и игнорирует adjustResize.)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }
        val root = FrameLayout(this).apply { setBackgroundColor(Color.parseColor("#070b14")) }
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            v.setPadding(bars.left, bars.top, bars.right, maxOf(bars.bottom, ime.bottom))
            WindowInsetsCompat.CONSUMED
        }

        webView = WebView(this).apply {
            layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
            setBackgroundColor(Color.parseColor("#070b14"))
            overScrollMode = WebView.OVER_SCROLL_NEVER
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                allowFileAccess = false      // файлы телефона странице не нужны (file:///android_asset открывается и так)
                allowContentAccess = false
                @Suppress("DEPRECATION")
                allowUniversalAccessFromFileURLs = true
                mediaPlaybackRequiresUserGesture = false
                cacheMode = WebSettings.LOAD_NO_CACHE
                mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
                textZoom = 100
            }
            webChromeClient = object : WebChromeClient() {
                override fun onPermissionRequest(request: PermissionRequest?) {
                    request?.deny()          // камера и микрофон странице не нужны: диктовка идёт через систему
                }
            }
            webViewClient = object : WebViewClient() {
                // В окне приложения живёт только его собственная страница: у неё есть доступ к функциям телефона.
                // Любой другой адрес сюда не пускаем.
                override fun shouldOverrideUrlLoading(view: WebView?, request: android.webkit.WebResourceRequest?): Boolean =
                    request?.url?.toString()?.startsWith("file:///android_asset/") != true
            }
            addJavascriptInterface(Bridge(), "Android")
        }
        root.addView(webView)
        setContentView(root)
        webView.loadUrl("file:///android_asset/index.html")
    }

    private fun js(code: String) = runOnUiThread { webView.evaluateJavascript(code, null) }

    // ------------------------------------------------------------------ JS bridge

    inner class Bridge {
        @JavascriptInterface fun isNativeApp(): Boolean = true

        @JavascriptInterface fun getAppVersion(): String =
            try { packageManager.getPackageInfo(packageName, 0).versionName ?: "" } catch (_: Exception) { "" }

        /** Имя телефона для окна «Подключить телефон?» на компьютере, например «Samsung SM-S918B». */
        @JavascriptInterface fun getDeviceName(): String {
            val maker = Build.MANUFACTURER.orEmpty().replaceFirstChar { it.uppercase() }
            val model = Build.MODEL.orEmpty()
            return if (model.startsWith(maker, ignoreCase = true)) model else "$maker $model".trim()
        }

        /** Открыть ссылку в браузере (скачать новую версию приложения с ПК). Только http/https. */
        @JavascriptInterface fun openUrl(url: String) = runOnUiThread {
            if (url.startsWith("http://") || url.startsWith("https://")) {
                try { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) } catch (_: Exception) {
                    Toast.makeText(this@MainActivity, Lang.t("Не нашёлся браузер, чтобы скачать обновление", "No browser found to download the update", "Не знайшлося браузера, щоб завантажити оновлення"), Toast.LENGTH_SHORT).show()
                }
            }
        }

        /** Язык из настроек приложения ("" — как в телефоне): для уведомлений и диктовки. */
        @JavascriptInterface fun setLang(v: String) {
            Lang.set(v)
            getSharedPreferences("gm", MODE_PRIVATE).edit().putString("lang", v).apply()
        }

        @JavascriptInterface fun showToast(message: String) = runOnUiThread {
            Toast.makeText(this@MainActivity, message, Toast.LENGTH_SHORT).show()
        }

        @JavascriptInterface fun vibrate(ms: Int) {
            val dur = ms.coerceIn(5, 400).toLong()
            try {
                val v: Vibrator = if (Build.VERSION.SDK_INT >= 31)
                    (getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager).defaultVibrator
                else @Suppress("DEPRECATION") (getSystemService(Context.VIBRATOR_SERVICE) as Vibrator)
                if (Build.VERSION.SDK_INT >= 26) v.vibrate(VibrationEffect.createOneShot(dur, VibrationEffect.DEFAULT_AMPLITUDE))
                else @Suppress("DEPRECATION") v.vibrate(dur)
            } catch (_: Exception) {}
        }

        @JavascriptInterface fun keepScreenOn(on: Boolean) = runOnUiThread {
            if (on) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }

        @JavascriptInterface fun startVoiceRecognition() = runOnUiThread {
            try {
                val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                    putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                    putExtra(RecognizerIntent.EXTRA_LANGUAGE, Lang.voice)
                    putExtra(RecognizerIntent.EXTRA_PROMPT, Lang.t("Говорите — текст появится на ПК", "Speak — the text will appear on the PC", "Говоріть — текст з'явиться на ПК"))
                }
                @Suppress("DEPRECATION")
                startActivityForResult(intent, REQ_VOICE)
            } catch (e: Exception) {
                Toast.makeText(this@MainActivity, Lang.t("Голосовой ввод недоступен", "Voice input is unavailable", "Голосове введення недоступне") + ": ${e.message}", Toast.LENGTH_SHORT).show()
            }
        }

        // ---------- звук с ПК

        @JavascriptInterface fun startAudio(host: String, pin: String, mode: String, bufferMs: Int) = runOnUiThread {
            requestNotificationPermission()
            val i = Intent(this@MainActivity, AudioService::class.java).apply {
                action = AudioService.ACTION_START
                putExtra(AudioService.EXTRA_HOST, host.substringBefore(':'))
                putExtra(AudioService.EXTRA_PIN, pin)
                putExtra(AudioService.EXTRA_MODE, mode)
                putExtra(AudioService.EXTRA_BUFFER, bufferMs)
            }
            try {
                ContextCompat.startForegroundService(this@MainActivity, i)
            } catch (e: Exception) {
                // Android 12+: звук нельзя запустить, пока приложение свёрнуто (например, «Телефон» выбрали геймпадом
                // на экране ПК, а телефон лежит с погашенным экраном). Раньше приложение здесь просто падало.
                AudioService.lastError = Lang.t("Открой Sofarium на телефоне, чтобы включить звук", "Open Sofarium on the phone to turn the sound on", "Відкрий Sofarium на телефоні, щоб увімкнути звук")
                AudioService.state = "error"
                js("window.onAudioStartFailed && window.onAudioStartFailed();")
            }
        }

        @JavascriptInterface fun stopAudio() = runOnUiThread {
            if (AudioService.running) {
                startService(Intent(this@MainActivity, AudioService::class.java).setAction(AudioService.ACTION_STOP))
            }
        }

        @JavascriptInterface fun getAudioState(): String = AudioService.stateJson()

        /** Адрес ПК по кабелю ("127.0.0.1" при отладке по USB, IP в сети USB-модема) или "". */
        @JavascriptInterface fun getUsbHost(): String = UsbNet.host ?: ""
        @JavascriptInterface fun getUsbMode(): String = UsbNet.mode

        @JavascriptInterface fun isBatteryOptimized(): Boolean {
            if (Build.VERSION.SDK_INT < 23) return false
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            return !pm.isIgnoringBatteryOptimizations(packageName)
        }

        @SuppressLint("BatteryLife")
        @JavascriptInterface fun openBatterySettings() = runOnUiThread {
            try {
                startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
            } catch (_: Exception) {
                try { startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) } catch (_: Exception) {}
            }
        }

        // ---------- сеть

        /** Ищет ПК с Jarvis в локальной сети. Результат: window.onDiscovered([...]) */
        @JavascriptInterface fun discover() {
            thread {
                val found = JSONArray()
                val seen = HashSet<String>()
                try {
                    DatagramSocket().use { s ->
                        s.broadcast = true
                        s.soTimeout = 400
                        val msg = "JARVIS_DISCOVER".toByteArray()
                        val targets = broadcastAddresses()
                        fun ask() { for (addr in targets) try { s.send(DatagramPacket(msg, msg.size, addr, DISCOVERY_PORT)) } catch (_: Exception) {} }
                        ask()
                        val buf = ByteArray(1024)
                        val start = System.currentTimeMillis()
                        var asked = 1
                        while (System.currentTimeMillis() - start < 2200) {
                            // один потерянный пакет не должен стоить целого круга поиска — спрашиваем три раза
                            if (asked < 3 && System.currentTimeMillis() - start > asked * 500L) { ask(); asked++ }
                            val p = DatagramPacket(buf, buf.size)
                            try { s.receive(p) } catch (_: SocketTimeoutException) { continue }
                            val ip = p.address.hostAddress ?: continue
                            try {
                                val o = JSONObject(String(p.data, 0, p.length, Charsets.UTF_8))
                                if (!o.has("jarvis")) continue        // отвечает что-то постороннее, не Sofarium
                                if (!seen.add(ip)) continue
                                o.put("ip", ip)
                                found.put(o)
                            } catch (_: Exception) {}
                        }
                    }
                } catch (_: Exception) {}
                js("window.onDiscovered && window.onDiscovered(${found});")
            }
        }

        /** Wake-on-LAN: будит ПК из сна (если сетевая карта это поддерживает). */
        @JavascriptInterface fun wakeOnLan(mac: String): Boolean {
            val hex = mac.lineSequence().firstOrNull().orEmpty().replace(":", "").replace("-", "").trim()
            if (hex.length != 12 || !hex.all { it.isDigit() || it.lowercaseChar() in 'a'..'f' }) return false
            val macBytes = ByteArray(6) { hex.substring(it * 2, it * 2 + 2).toInt(16).toByte() }
            val packet = ByteArray(6 + 16 * 6)
            for (i in 0 until 6) packet[i] = 0xFF.toByte()
            for (i in 0 until 16) System.arraycopy(macBytes, 0, packet, 6 + i * 6, 6)
            thread {
                try {
                    DatagramSocket().use { s ->
                        s.broadcast = true
                        repeat(3) {
                            for (addr in broadcastAddresses()) for (port in intArrayOf(9, 7)) {
                                try { s.send(DatagramPacket(packet, packet.size, addr, port)) } catch (_: Exception) {}
                            }
                            Thread.sleep(100)
                        }
                    }
                } catch (_: Exception) {}
            }
            return true
        }
    }

    private fun broadcastAddresses(): List<InetAddress> {
        val list = mutableListOf(InetAddress.getByName("255.255.255.255"))
        // все сетевые интерфейсы телефона (Wi-Fi, точка доступа, USB-модем): у каждого своя «рассылка всем»
        try {
            for (ni in java.util.Collections.list(java.net.NetworkInterface.getNetworkInterfaces())) {
                if (!ni.isUp || ni.isLoopback) continue
                for (ia in ni.interfaceAddresses) {
                    val b = ia.broadcast ?: continue
                    if (list.none { it == b }) list.add(b)
                }
            }
        } catch (_: Exception) {}
        try {
            val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            @Suppress("DEPRECATION")
            val dhcp = wm.dhcpInfo
            if (dhcp != null && dhcp.ipAddress != 0) {
                val mask = if (dhcp.netmask != 0) dhcp.netmask else 0x00FFFFFF
                val bcast = (dhcp.ipAddress and mask) or mask.inv()
                val bytes = ByteArray(4) { ((bcast shr (it * 8)) and 0xFF).toByte() }
                list.add(InetAddress.getByAddress(bytes))
            }
        } catch (_: Exception) {}
        return list
    }

    private fun requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_NOTIF)
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQ_VOICE && resultCode == RESULT_OK) {
            val spoken = data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()
            if (!spoken.isNullOrEmpty()) {
                js("window.handleNativeVoiceResult(${JSONObject.quote(spoken)});")
            }
        }
    }

    override fun onResume() {
        super.onResume()
        js("window.onAppResume && window.onAppResume();")
    }

    override fun onPause() {
        super.onPause()
        js("window.cancelAllTouches && window.cancelAllTouches();")
    }

    override fun onDestroy() {
        // без этого после «смахнули и открыли снова» старая страница могла остаться жить рядом с новой:
        // два соединения с ПК и двойная реакция на команды
        try {
            (webView.parent as? ViewGroup)?.removeView(webView)
            webView.removeJavascriptInterface("Android")
            webView.destroy()
        } catch (_: Exception) {}
        super.onDestroy()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        webView.evaluateJavascript("(window.onAndroidBack && window.onAndroidBack()) ? 'handled' : 'no'") { res ->
            if (res?.contains("handled") != true) {
                // Сворачиваем, а не закрываем — звук и подключение продолжают работать
                moveTaskToBack(true)
            }
        }
    }
}
