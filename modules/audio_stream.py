"""
Трансляция звука ПК на телефон (телефон = беспроводные колонки).

Захват: WASAPI loopback (всё, что играет в системе) через pyaudiowpatch.
На телефон всегда уходит одно и то же: PCM 16 бит, стерео, 48 кГц (или 44,1 кГц), пакеты по 5 мс —
какое бы устройство ни стояло в Windows (192 кГц, 5.1, 7.1, моно): лишние каналы сводятся в стерео,
высокая частота аккуратно понижается. Пакет 972 байта — помещается в один кадр Wi-Fi, без дробления.

Передача:
  - основной канал: UDP (порт 5051) — минимальная задержка, потеря пакета = 5 мс;
  - запасной канал: TCP (тот же порт 5051), если UDP режет роутер/брандмауэр.

Протокол:
  телефон -> ПК (UDP): b"JHELLO " + pin, раз в секунду (keep-alive). Ответ: b"JOK", b"JPIN" или b"JOFF".
  телефон -> ПК (TCP): строка "JHELLO <pin>\\n", далее ПК шлёт кадры [uint16 len][пакет].
  Пакет: b"JA" | ver(1) | channels(1) | sample_rate(uint32 LE) | seq(uint32 LE) | PCM int16 LE
"""
import queue
import socket
import struct
import threading
import time

try:
    import pyaudiowpatch as pyaudio
except Exception:  # библиотека не установлена
    pyaudio = None
try:
    import numpy as np
except Exception:
    np = None

AUDIO_PORT = 5051
# GAMEMASTER_LOCAL_ONLY=1 — слушать только сам компьютер (проверка сборки без вопроса брандмауэра), см. main.py
from modules.pin_guard import from_home

BIND_HOST = "127.0.0.1" if __import__("os").environ.get("GAMEMASTER_LOCAL_ONLY") == "1" else "0.0.0.0"
PACKET_MS = 5
CLIENT_TIMEOUT = 4.0           # сек без keep-alive -> клиент отключён
HEADER = struct.Struct("<2sBBII")


def out_rate_for(rate: int):
    """(частота для телефона, во сколько раз понижаем)."""
    for base in (48000, 44100):
        for f in (4, 2):
            if rate == base * f:
                return base, f
    return rate, 1


class Decimator:
    """Понижение частоты в целое число раз: фильтр (окно Кайзера) + прореживание. Состояние между блоками сохраняется."""

    def __init__(self, factor: int, channels: int = 2):
        n = 32 * factor + 1
        t = np.arange(n) - (n - 1) / 2
        h = np.sinc(t / factor * 0.92) * np.kaiser(n, 8.0)
        self.h = (h / h.sum()).astype(np.float32)
        self.f = factor
        self.tail = np.zeros((n - 1, channels), np.float32)
        self.phase = 0

    def process(self, x):                       # (кадры, каналы) float32
        buf = np.concatenate([self.tail, x])
        self.tail = buf[-(len(self.h) - 1):]
        n = len(x)
        out = np.stack([np.convolve(buf[:, c], self.h, "valid")[self.phase::self.f] for c in range(x.shape[1])], 1)
        self.phase = (self.phase - n) % self.f
        return out


def downmix(x, ch: int):
    """Любое число каналов → стерео (float32). 5.1/7.1 — по стандартной формуле: центр и тылы подмешиваются в обе стороны,
    иначе на телефоне пропадают голоса (они в центральном канале)."""
    if ch == 2:
        return x
    if ch == 1:
        return np.repeat(x, 2, axis=1)
    k = 0.7071
    if ch >= 6:       # FL FR FC LFE BL BR [SL SR]
        c = k * x[:, 2]
        left = x[:, 0] + c + k * x[:, 4]
        right = x[:, 1] + c + k * x[:, 5]
        if ch >= 8:
            left = left + k * x[:, 6]
            right = right + k * x[:, 7]
        return np.stack([left, right], 1) * 0.5
    if ch >= 4:       # квадро: FL FR BL BR
        return np.stack([x[:, 0] + k * x[:, 2], x[:, 1] + k * x[:, 3]], 1) * 0.6
    return np.ascontiguousarray(x[:, :2])       # 3 канала (2.1): фронт как есть


class AudioStreamer:
    def __init__(self, guard, port: int = AUDIO_PORT):
        self.guard = guard                 # общая с пультом защита PIN (modules/pin_guard.py)
        self.port = port
        self.udp_clients = {}          # addr -> last_seen (monotonic)
        self.tcp_clients = {}          # sock -> Queue
        self.lock = threading.Lock()
        self.running = True
        self.capturing = False
        self.device_name = ""
        self.sample_rate = 48000       # частота, которая уходит на телефон
        self.device_rate = 0           # частота устройства Windows
        self.device_channels = 0
        self.channels = 2
        self.packets_sent = 0
        self.overflows = 0             # сколько раз Windows отдала звук с пропуском (перегруз)
        self.last_error = ""
        self.last_signal = 0.0         # когда в захвате последний раз был НЕ ноль (monotonic)
        self.udp_sock = None
        self._wake = threading.Event()
        self._restart = threading.Event()
        self._seq = 0                  # сквозной счётчик пакетов: не сбрасывается при перезапуске захвата
        self._session = 0              # номер сеанса захвата (для слежения за сменой устройства)
        # False — выбран режим «Наушники/Колонки»: телефону отвечаем JOFF, и он сам выключает звук
        self.enabled = True

    def set_enabled(self, on: bool):
        self.enabled = bool(on)
        if not on:
            with self.lock:
                udp = list(self.udp_clients.keys())
                self.udp_clients.clear()
                tcp = list(self.tcp_clients.items())
            for a in udp:
                try:
                    self.udp_sock.sendto(b"JOFF", a)
                except (OSError, AttributeError):
                    pass
            for conn, q in tcp:
                self._drain(q)
                try:
                    q.put_nowait(None)  # закрываем TCP-клиентов
                except queue.Full:
                    try:
                        conn.close()
                    except OSError:
                        pass
            if udp or tcp:
                print("[Audio] Звук на телефон выключен (выбран другой выход).")

    def request_restart(self):
        """Устройство вывода Windows сменили — захват надо открыть заново (он привязан к старому устройству)."""
        self._restart.set()

    # ------------------------------------------------------------ public

    @property
    def available(self) -> bool:
        return pyaudio is not None and np is not None

    def start(self):
        if not self.available:
            print("[Audio] Нет pyaudiowpatch или numpy — трансляция звука недоступна.")
            return
        threading.Thread(target=self._udp_server, daemon=True, name="audio-udp").start()
        threading.Thread(target=self._tcp_server, daemon=True, name="audio-tcp").start()
        threading.Thread(target=self._capture_loop, daemon=True, name="audio-capture").start()
        threading.Thread(target=self._device_watch, daemon=True, name="audio-device-watch").start()
        print(f"[Audio] Трансляция звука готова (UDP/TCP порт {self.port}).")

    def status(self) -> dict:
        n_udp, n_tcp = self._count_clients()
        return {
            "available": self.available,
            "capturing": self.capturing,
            "clients": n_udp + n_tcp,
            "udp_clients": n_udp,
            "tcp_clients": n_tcp,
            "device": self.device_name,
            "sample_rate": self.sample_rate,
            "device_rate": self.device_rate,
            "device_channels": self.device_channels,
            "port": self.port,
            "packets": self.packets_sent,
            "overflows": self.overflows,
            "error": self.last_error,
        }

    def _count_clients(self):
        """Заодно убирает телефоны, от которых давно нет сигнала (раньше это делалось только пока шёл звук)."""
        now = time.monotonic()
        with self.lock:
            dead = [a for a, t in self.udp_clients.items() if now - t > CLIENT_TIMEOUT]
            for a in dead:
                del self.udp_clients[a]
            n = (len(self.udp_clients), len(self.tcp_clients))
        for a in dead:
            print(f"[Audio] Телефон {a[0]} пропал (таймаут).")
        return n

    def has_clients(self) -> bool:
        return sum(self._count_clients()) > 0

    # ------------------------------------------------------------ сеть

    def _udp_server(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
            s.bind((BIND_HOST, self.port))
        except OSError as e:
            self.last_error = f"порт {self.port}/UDP занят: {e}"
            print(f"[Audio] Не открылся порт {self.port}/UDP — звука на телефон по Wi-Fi не будет: {e}")
            return
        self.udp_sock = s
        while self.running:
            try:
                data, addr = s.recvfrom(256)
            except ConnectionResetError:
                # Windows шлёт ICMP «port unreachable» как ошибку recv — игнорируем
                continue
            except OSError:
                time.sleep(0.2)
                continue
            if not from_home(addr[0]):
                continue                            # не из своей сети — молчим
            if data.startswith(b"JHELLO"):
                pin = data[6:].decode("utf-8", "ignore").strip()
                with self.lock:
                    known = addr in self.udp_clients
                if not known and not self.guard.check(addr[0], pin, "udp:"):
                    s.sendto(b"JPIN", addr)
                elif known and not self.guard.same(pin):
                    with self.lock:
                        self.udp_clients.pop(addr, None)
                    s.sendto(b"JPIN", addr)
                elif not self.enabled:
                    s.sendto(b"JOFF", addr)
                else:
                    with self.lock:
                        is_new = addr not in self.udp_clients
                        self.udp_clients[addr] = time.monotonic()
                    if is_new:
                        print(f"[Audio] Телефон подключился к звуку (UDP): {addr[0]}")
                        self._wake.set()
                    s.sendto(b"JOK", addr)
            elif data.startswith(b"JBYE"):
                with self.lock:
                    if self.udp_clients.pop(addr, None) is not None:
                        print(f"[Audio] Телефон отключился от звука: {addr[0]}")

    def _tcp_server(self):
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            # не даём другой программе «подсесть» на тот же порт (на Windows SO_REUSEADDR это разрешает)
            srv.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
            srv.bind((BIND_HOST, self.port))
            srv.listen(4)
        except OSError as e:
            print(f"[Audio] Не открылся порт {self.port}/TCP (запасной канал звука и кабель): {e}")
            return
        while self.running:
            try:
                conn, addr = srv.accept()
            except OSError:
                time.sleep(0.2)
                continue
            threading.Thread(target=self._tcp_client, args=(conn, addr), daemon=True).start()

    @staticmethod
    def _drain(q):
        try:
            while True:
                q.get_nowait()
        except queue.Empty:
            pass

    def _tcp_client(self, conn: socket.socket, addr):
        conn.settimeout(5)
        try:
            if not from_home(addr[0]):
                return
            line = b""
            while not line.endswith(b"\n") and len(line) < 256:
                chunk = conn.recv(256)
                if not chunk:
                    return
                line += chunk
            text = line.decode("utf-8", "ignore").strip()
            if not text.startswith("JHELLO") or not self.guard.check(addr[0], text[6:].strip(), "tcp:"):
                conn.sendall(b"JPIN\n")
                return
            if not self.enabled:
                conn.sendall(b"JOFF\n")
                return
            conn.sendall(b"JOK\n")
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            conn.settimeout(10)                 # телефон исчез без «до свидания» — отправка встанет, отпускаем
            q = queue.Queue(maxsize=40)
            with self.lock:
                self.tcp_clients[conn] = q
            print(f"[Audio] Телефон подключился к звуку (TCP): {addr[0]}")
            self._wake.set()
            while self.running:
                try:
                    pkt = q.get(timeout=5)
                except queue.Empty:
                    continue                    # звука сейчас нет (захват перезапускается) — ждём дальше
                if pkt is None:
                    break
                conn.sendall(struct.pack("<H", len(pkt)) + pkt)
        except OSError:
            pass
        finally:
            with self.lock:
                if self.tcp_clients.pop(conn, None) is not None:
                    print(f"[Audio] Телефон отключился от звука (TCP): {addr[0]}")
            try:
                conn.close()
            except OSError:
                pass

    def _broadcast(self, pkt: bytes):
        with self.lock:
            udp = list(self.udp_clients.keys())
            tcp = list(self.tcp_clients.values())
        if self.udp_sock:
            for a in udp:
                try:
                    self.udp_sock.sendto(pkt, a)
                except OSError:
                    pass
        for q in tcp:
            try:
                q.put_nowait(pkt)
            except queue.Full:
                # Клиент не успевает — выкидываем накопившееся, чтобы не росла задержка, и кладём свежий пакет
                self._drain(q)
                try:
                    q.put_nowait(pkt)
                except queue.Full:
                    pass
        self.packets_sent += 1

    # ------------------------------------------------------------ захват

    def _device_watch(self):
        """Раз в 2 с смотрит, не сменили ли в Windows устройство вывода. PortAudio сам этого не замечает:
        захват продолжал бы слушать старое устройство, а телефон — молчать."""
        from modules import audio_output
        seen, base = -1, ""
        while self.running:
            time.sleep(2.0)
            if not self.capturing:
                continue
            try:
                cur = audio_output.default_name()
            except Exception:
                continue
            if self._session != seen:           # новый сеанс захвата: запоминаем, какое устройство было по умолчанию
                seen, base = self._session, cur
                continue
            if cur and base and cur != base:
                print(f"[Audio] Устройство вывода сменилось ({base} → {cur}) — переподключаю захват.")
                seen = -1
                self._restart.set()

    def _capture_loop(self):
        while self.running:
            if not self.has_clients():
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            try:
                self._restart.clear()
                self._capture_session()
            except Exception as e:
                self.last_error = str(e)
                print(f"[Audio] Ошибка захвата: {e}")
                time.sleep(1.0)
            finally:
                self.capturing = False

    @staticmethod
    def _boost_thread():
        """Поток захвата — в класс Windows «Pro Audio» (MMCSS): когда игра грузит процессор,
        звук всё равно забирается вовремя (без этого бывают заикания и «плавающая» задержка)."""
        try:
            import ctypes
            task = ctypes.c_ulong(0)
            avrt = ctypes.WinDLL("avrt")
            avrt.AvSetMmThreadCharacteristicsW.restype = ctypes.c_void_p
            h = avrt.AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(task))
            if h:
                avrt.AvSetMmThreadPriority(ctypes.c_void_p(h), 2)   # AVRT_PRIORITY_HIGH
            ctypes.windll.kernel32.SetThreadPriority(ctypes.windll.kernel32.GetCurrentThread(), 2)  # HIGHEST
            return h
        except Exception as e:
            print(f"[Audio] Приоритет захвата не поднят: {e}")
            return None

    @staticmethod
    def _unboost_thread(h):
        if h:
            try:
                import ctypes
                ctypes.WinDLL("avrt").AvRevertMmThreadCharacteristics(ctypes.c_void_p(h))
            except Exception:
                pass

    def _capture_session(self):
        mm = self._boost_thread()
        pa = pyaudio.PyAudio()
        silence_stream = None
        stream = None
        chunks = queue.Queue(maxsize=400)       # сырой звук из потока Windows → в поток обработки

        def _on_audio(in_data, frame_count, time_info, status):
            if status & pyaudio.paInputOverflow:
                self.overflows += 1
            try:
                chunks.put_nowait(in_data)
            except queue.Full:
                pass
            return (None, pyaudio.paContinue)

        try:
            dev = pa.get_default_wasapi_loopback()
            rate = int(dev["defaultSampleRate"])
            in_ch = max(1, int(dev["maxInputChannels"]))
            out_rate, factor = out_rate_for(rate)
            self.device_name = dev["name"].replace(" [Loopback]", "")
            self.device_rate, self.device_channels, self.sample_rate = rate, in_ch, out_rate
            frames = max(64, int(rate * PACKET_MS / 1000))
            out_bytes = int(out_rate * PACKET_MS / 1000) * 4          # байт в одном пакете (5 мс, стерео, 16 бит)
            decim = Decimator(factor, 2) if factor > 1 else None

            # WASAPI loopback молчит (не отдаёт данные), когда в системе тишина.
            # Играем «пустой» звук в то же устройство, чтобы поток не замирал.
            try:
                out_index = self._find_output_for_loopback(pa, dev)
                if out_index is not None:
                    out_ch = max(1, min(8, int(pa.get_device_info_by_index(out_index).get("maxOutputChannels", 2))))

                    def _silence_cb(in_data, frame_count, time_info, status):
                        return (bytes(frame_count * out_ch * 2), pyaudio.paContinue)

                    silence_stream = pa.open(format=pyaudio.paInt16, channels=out_ch, rate=rate,
                                             output=True, output_device_index=out_index,
                                             frames_per_buffer=frames * 4, stream_callback=_silence_cb)
            except Exception as e:
                print(f"[Audio] Не удалось открыть поток тишины: {e}")

            stream = pa.open(format=pyaudio.paFloat32, channels=in_ch, rate=rate, input=True,
                             input_device_index=dev["index"], frames_per_buffer=frames, stream_callback=_on_audio)
            lat = 0.0
            try:   # в лог — чтобы видеть, сколько задержки даёт сам захват
                lat = stream.get_input_latency()
            except Exception:
                pass
            self._session += 1
            self.capturing = True
            self.last_error = ""
            self.last_signal = time.monotonic()
            note = f" → на телефон {out_rate} Гц стерео" if (factor > 1 or in_ch != 2) else ""
            print(f"[Audio] Захват звука: {self.device_name}, {rate} Гц, {in_ch} кан.{note}; задержка захвата {lat * 1000:.0f} мс")

            pending = bytearray()
            idle = 0.0
            last_clients = time.monotonic()
            while self.running:
                if self._restart.is_set():
                    return
                now = time.monotonic()
                if now - last_clients > 0.5:
                    last_clients = now
                    if not self.has_clients():
                        return
                try:
                    data = chunks.get(timeout=0.25)
                except queue.Empty:
                    idle += 0.25
                    if idle >= 2.0:             # Windows перестала отдавать звук (устройство пропало, сон) — открываем заново
                        print("[Audio] Захват замолчал — открываю заново.")
                        return
                    continue
                idle = 0.0
                x = np.frombuffer(data, dtype=np.float32)
                if in_ch != 1:
                    x = x[:len(x) - len(x) % in_ch]
                x = x.reshape(-1, in_ch)
                if x.size and float(np.abs(x).max()) > 1e-5:
                    self.last_signal = now
                x = downmix(x, in_ch)
                if decim is not None:
                    x = decim.process(x)
                pcm = np.clip(np.rint(x * 32767.0), -32768, 32767).astype("<i2")
                pending += pcm.tobytes()
                while len(pending) >= out_bytes:
                    pkt = HEADER.pack(b"JA", 1, 2, out_rate, self._seq & 0xFFFFFFFF) + bytes(pending[:out_bytes])
                    del pending[:out_bytes]
                    self._seq += 1
                    self._broadcast(pkt)
        finally:
            for st in (stream, silence_stream):
                if st is not None:
                    try:
                        st.stop_stream()
                        st.close()
                    except Exception:
                        pass
            pa.terminate()
            self._unboost_thread(mm)
            if self.capturing:
                print("[Audio] Захват звука остановлен.")

    @staticmethod
    def _find_output_for_loopback(pa, loop_dev):
        name = loop_dev["name"].replace(" [Loopback]", "")
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        except Exception:
            return None
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if (d.get("hostApi") == wasapi["index"] and d.get("maxOutputChannels", 0) > 0
                    and not d.get("isLoopbackDevice", False) and d["name"] == name):
                return i
        return None
