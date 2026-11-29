"""Второй экран / телевизор: переключение вывода Windows (как Win+P) и, если в config.json задан "tv_mac",
включение телевизора по сети (Wake-on-LAN). Без "tv_mac" работает просто как переключатель экранов."""
import os
import json
import socket
import subprocess

CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "config.json")


def _broadcasts(tv_ip: str = "") -> list:
    """Куда слать пакет: общая рассылка, рассылка в своей подсети и (если известен) сам адрес телевизора."""
    out = ["255.255.255.255"]
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.168.0.1", 80))          # пакеты не уходят: узнаём только свой адрес в домашней сети
            mine = s.getsockname()[0]
        finally:
            s.close()
        out.append(".".join(mine.split(".")[:3] + ["255"]))
    except OSError:
        pass
    if tv_ip:
        out.append(tv_ip)
        out.append(".".join(tv_ip.split(".")[:3] + ["255"]))
    return list(dict.fromkeys(out))


def send_wake_on_lan(mac_address: str, tv_ip: str = ""):
    """
    Отправляет Magic Packet (Wake-on-LAN) по Wi-Fi/Ethernet для физического включения ТВ из спящего режима.
    """
    try:
        clean_mac = mac_address.replace(":", "").replace("-", "").strip()
        if len(clean_mac) != 12:
            return False
        data = bytes.fromhex("FF" * 6 + clean_mac * 16)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for host in _broadcasts(tv_ip):
                for port in (9, 7):
                    try:
                        s.sendto(data, (host, port))
                    except Exception:
                        pass
        print(f"[TV] Отправлен пакет Wake-on-LAN на MAC {mac_address}")
        return True
    except Exception as e:
        print(f"[TV] Ошибка WoL: {e}")
        return False


def get_tv_config():
    tv_mac = ""
    tv_ip = ""
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                tv_mac = str(cfg.get("tv_mac") or "")
                tv_ip = str(cfg.get("tv_ip") or "")
        except Exception:
            pass
    return tv_mac, tv_ip


def configured() -> bool:
    """Телевизор задан в настройках (есть его MAC) — можно будить по сети."""
    return bool(get_tv_config()[0])


def turn_on_tv(mode: str = "clone", user_name: str = "") -> str:
    """
    Будит ТВ по сети (если он задан) и переключает вывод на второй экран (/clone или /external).
    """
    try:
        tv_mac, tv_ip = get_tv_config()
        if tv_mac:
            send_wake_on_lan(tv_mac, tv_ip)

        switch_flag = f"/{mode}" if mode in ["external", "clone", "extend", "internal"] else "/external"
        subprocess.run(["DisplaySwitch.exe", switch_flag], check=False)
        what = {"/external": "только второй экран", "/clone": "оба экрана показывают одно",
                "/extend": "экраны расширены", "/internal": "только основной монитор"}[switch_flag]
        return f"{'Телевизор включаю, ' if tv_mac else ''}изображение: {what}."
    except Exception as e:
        return f"Не удалось переключить экран: {e}"


def turn_off_tv(user_name: str = "") -> str:
    """
    Возвращает изображение ТОЛЬКО на основной монитор ПК.
    """
    try:
        subprocess.run(["DisplaySwitch.exe", "/internal"], check=False)
        return "Изображение — только на основном мониторе."
    except Exception as e:
        return f"Не удалось переключить экран: {e}"
