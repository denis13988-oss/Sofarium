package com.example.jarvis

import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.Socket
import java.net.SocketTimeoutException
import kotlin.concurrent.thread

/**
 * Следит, подключён ли телефон к ПК кабелем, и по какому адресу там Jarvis.
 *
 * Два режима:
 *  1) «Отладка по USB» — Jarvis делает adb reverse, ПК доступен как 127.0.0.1 (только TCP);
 *  2) «USB-модем» — между телефоном и ПК есть отдельная сеть по проводу (rndis/ncm),
 *     ПК находим широковещательным запросом именно в этой сети (UDP и TCP).
 *
 * [host] обновляется в фоне каждые 2 секунды; null — кабеля нет.
 */
object UsbNet {
    const val ADB_HOST = "127.0.0.1"
    private const val DISCOVERY_PORT = 5052
    private const val AUDIO_PORT = 5051

    @Volatile var host: String? = null
        private set
    @Volatile var mode: String = ""     // "adb" | "tether" | ""
        private set
    @Volatile private var started = false

    fun start() {
        if (started) return
        started = true
        thread(isDaemon = true, name = "jarvis-usb-watch") {
            while (true) {
                try { refresh() } catch (_: Exception) {}
                try { Thread.sleep(2000) } catch (_: InterruptedException) { break }
            }
        }
    }

    private var misses = 0

    private fun refresh() {
        if (adbTunnel()) { host = ADB_HOST; mode = "adb"; misses = 0; return }
        val t = findOnTether()
        if (t != null) { host = t; mode = "tether"; misses = 0; return }
        // одна неудачная проверка (300 мс) — ещё не «кабель выдернули»: раньше из-за неё рабочий звук обрывался.
        // Считаем, что кабеля нет, только после трёх промахов подряд (~6 с).
        if (host != null && ++misses < 3) return
        host = null; mode = ""
    }

    private fun adbTunnel(): Boolean = try {
        Socket().use { it.connect(InetSocketAddress(ADB_HOST, AUDIO_PORT), 300) }
        true
    } catch (_: Exception) { false }

    /** Сетевые интерфейсы «по проводу»: USB-модем (rndis), ncm и т.п. */
    private fun usbInterfaces(): List<Pair<InetAddress, InetAddress>> {
        val out = mutableListOf<Pair<InetAddress, InetAddress>>()
        val all = try { NetworkInterface.getNetworkInterfaces()?.toList() ?: emptyList() } catch (_: Exception) { emptyList() }
        for (ni in all) {
            val name = ni.name.lowercase()
            val isUsb = name.startsWith("rndis") || name.startsWith("usb") || name.startsWith("ncm") ||
                name.startsWith("eth") && ni.displayName.lowercase().contains("usb")
            if (!isUsb || !ni.isUp || ni.isLoopback) continue
            for (ia in ni.interfaceAddresses) {
                val a = ia.address
                val b = ia.broadcast
                if (a is Inet4Address && b != null) out.add(a to b)
            }
        }
        return out
    }

    private fun findOnTether(): String? {
        for ((local, bcast) in usbInterfaces()) {
            try {
                DatagramSocket(InetSocketAddress(local, 0)).use { s ->
                    s.broadcast = true
                    s.soTimeout = 500
                    val msg = "JARVIS_DISCOVER".toByteArray()
                    s.send(DatagramPacket(msg, msg.size, bcast, DISCOVERY_PORT))
                    val buf = ByteArray(1024)
                    val p = DatagramPacket(buf, buf.size)
                    try {
                        s.receive(p)
                        if (String(p.data, 0, p.length).contains("jarvis")) return p.address.hostAddress
                    } catch (_: SocketTimeoutException) {}
                }
            } catch (_: Exception) {}
        }
        return null
    }
}
