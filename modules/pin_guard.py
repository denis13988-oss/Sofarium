"""Защита PIN от подбора — одна на все входы (пульт, звук по UDP и TCP): обойти её через другой порт нельзя.

Считаются только РАЗНЫЕ неверные PIN: телефон, который раз за разом присылает один и тот же старый PIN, — не подбор.
  • с одного адреса 10 разных неверных — пауза 1 мин, дальше 2, 4, 8 … до часа;
  • со всей сети 30 разных неверных за час (адреса можно менять) — на час закрыто для незнакомых устройств;
    знакомые телефоны (уже вводили верный PIN) этой общей паузой не задеваются.
PIN из 6 цифр при таких паузах подбирается годами, а человек, который ошибся несколько раз, ничего не заметит.
"""
import hmac
import ipaddress
import threading
import time

PER_IP, PER_NET = 10, 30
NET_WINDOW = NET_PAUSE = 3600.0
MAX_PAUSE_MIN = 60
FORGET = 24 * 3600.0


class PinGuard:
    def __init__(self, pin: str = "", clock=time.monotonic):
        self.pin = str(pin or "").strip()
        self.trusted = set()          # адреса телефонов, которые уже входили (наполняет web_remote)
        self._clock = clock
        self._lock = threading.Lock()
        self._bad = {}                # источник -> {"pins": set, "n": всего разных, "until": пауза до, "at": последняя ошибка}
        self._net = [0, 0.0, 0.0]     # разных неверных за окно, начало окна, закрыто до

    def same(self, pin) -> bool:
        return not self.pin or hmac.compare_digest(str(pin).strip().encode("utf-8"), self.pin.encode("utf-8"))

    def _is_locked(self, src: str, ip: str, now: float) -> bool:
        rec = self._bad.get(src)
        return bool((rec and rec["until"] > now) or (self._net[2] > now and ip not in self.trusted))

    def locked(self, ip: str, channel: str = "") -> bool:
        with self._lock:
            return bool(self.pin) and self._is_locked(channel + ip, ip, self._clock())

    def check(self, ip: str, pin: str, channel: str = "") -> bool:
        """channel — отдельный счётчик адреса. Адрес отправителя UDP можно подделать: без этого чужой мог бы
        «наошибаться» от имени твоего телефона и закрыть ему пульт."""
        if not self.pin:
            return True
        src, pin = channel + ip, str(pin).strip()[:64]
        with self._lock:
            now = self._clock()
            if self._is_locked(src, ip, now):
                return False                                  # на паузе PIN даже не сверяем
            if self.same(pin):
                self._bad.pop(src, None)
                return True
            rec = self._bad.get(src)
            if rec is None or now - rec["at"] > FORGET:
                if len(self._bad) > 2000:                     # засыпали разными адресами: старое выбрасываем, паузы оставляем
                    self._bad = {k: v for k, v in self._bad.items() if v["until"] > now}
                rec = self._bad[src] = {"pins": set(), "n": 0, "until": 0.0, "at": now}
            rec["at"] = now
            if pin in rec["pins"]:
                return False
            rec["pins"].add(pin)
            rec["n"] += 1
            if rec["n"] % PER_IP == 0:
                minutes = min(MAX_PAUSE_MIN, 2 ** min(10, rec["n"] // PER_IP - 1))
                rec["until"] = now + 60 * minutes
                print(f"[Auth] {ip}: {rec['n']} разных неверных PIN — {minutes} мин не принимаю PIN с этого адреса.")
            if now - self._net[1] > NET_WINDOW:
                self._net[0], self._net[1] = 0, now
            self._net[0] += 1
            if self._net[0] >= PER_NET:
                self._net[0], self._net[2] = 0, now + NET_PAUSE
                print("[Auth] Похоже на подбор PIN из сети — час принимаю только знакомые телефоны.")
            return False


# ---------------------------------------------------------------- «своя сеть»: чужим адресам не отвечаем вовсе
_nets = (0.0, [])


def _local_nets() -> list:
    global _nets
    if time.monotonic() - _nets[0] < 15 and _nets[1]:
        return _nets[1]
    out = []
    try:
        import psutil
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                try:
                    if getattr(a.family, "name", "") == "AF_INET" and a.netmask:
                        n = ipaddress.ip_network(f"{a.address}/{a.netmask}", strict=False)
                        if n.prefixlen >= 8:
                            out.append(n)
                except ValueError:
                    continue
    except Exception:
        pass
    _nets = (time.monotonic(), out)
    return out


def from_home(ip: str) -> bool:
    """Адрес из той же сети, что и компьютер (Wi-Fi, кабель, USB-модем), или с самого компьютера."""
    try:
        a = ipaddress.ip_address((ip or "").split("%")[0])
        a = getattr(a, "ipv4_mapped", None) or a
    except ValueError:
        return False
    if a.is_loopback:
        return True
    if a.version == 6:
        return a.is_link_local
    nets = _local_nets()
    return any(a in n for n in nets) if nets else (a.is_private or a.is_link_local)
