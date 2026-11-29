import os
import sys
import io

# Ensure site-packages from venv are accessible
venv_site_packages = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".venv", "Lib", "site-packages")
if os.path.exists(venv_site_packages) and venv_site_packages not in sys.path:
    sys.path.insert(0, venv_site_packages)

import json
import asyncio
from aiohttp import web

# Output configuration
if sys.stdout is not None:
    try:
        sys.stdout.reconfigure(encoding='utf-8', line_buffering=True)
    except Exception:
        pass
if sys.stderr is not None:
    try:
        sys.stderr.reconfigure(encoding='utf-8', line_buffering=True)
    except Exception:
        pass

# File logger
class Logger:
    def __init__(self, filename):
        self.terminal = sys.stdout
        # Простая ротация: лог больше 2 МБ уходит в gamemaster.log.1
        try:
            if os.path.exists(filename) and os.path.getsize(filename) > 2 * 1024 * 1024:
                os.replace(filename, filename + ".1")
        except Exception:
            pass
        try:
            self.log = open(filename, "a", encoding="utf-8")
        except Exception:
            self.log = None

    def write(self, message):
        if self.terminal:
            try:
                self.terminal.write(message)
            except Exception:
                pass
        if self.log:
            try:
                self.log.write(message)
                self.log.flush()
            except Exception:
                pass

    def flush(self):
        if self.terminal:
            try:
                self.terminal.flush()
            except Exception:
                pass
        if self.log:
            try:
                self.log.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    def fileno(self):
        if self.log:
            return self.log.fileno()
        raise io.UnsupportedOperation("fileno")

LOG_FILE = os.path.join(os.path.dirname(__file__), "gamemaster.log")
_logger = Logger(LOG_FILE)
sys.stdout = _logger
sys.stderr = _logger

import random

from modules.actions import system, tv, media
from modules.router import CommandRouter
from modules.web_remote import create_web_remote_app, get_local_ip, VERSION
from modules.audio_stream import AudioStreamer

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.json")
# Переменная окружения GAMEMASTER_LOCAL_ONLY=1 — слушать только сам компьютер (127.0.0.1), без сети:
# нужно для проверки сборки, чтобы Windows не спрашивала про брандмауэр. В обычной работе не используется.
BIND_HOST = "127.0.0.1" if os.environ.get("GAMEMASTER_LOCAL_ONLY") == "1" else "0.0.0.0"


def ensure_pin(config: dict) -> str:
    """
    PIN защищает ПК от управления чужими устройствами в той же Wi-Fi сети.
    Создаётся один раз и сохраняется в config.json ("remote_pin"). Пустая строка = без PIN.
    """
    import secrets
    from modules import appconfig
    old = str(config.get("remote_pin", "")).strip()
    if "remote_pin" in config:            # уже стояла прежняя версия: то, что было по умолчанию тогда, так и оставляем
        if "couch_theme" not in config:
            appconfig.update(couch_theme="xbox")
            config["couch_theme"] = "xbox"
    if "remote_pin" in config and (not old or len(old) >= 6):
        return old
    # короткий PIN (раньше был из 4 цифр) меняем на 6 цифр; список знакомых телефонов чистим — тогда при
    # подключении телефона новый PIN сам покажется на мониторе
    if old:
        print("[Main] PIN был короче 6 цифр — создан новый (экран Sofarium: ⚙ Настройки → Телефон).")
        appconfig.update(trusted_phones=[])
    pin = f"{secrets.randbelow(1_000_000):06d}"     # 6 цифр, из криптографического генератора
    config["remote_pin"] = pin
    try:
        appconfig.update(remote_pin=pin)
    except Exception as e:
        print(f"[Main] Не удалось сохранить PIN в config.json: {e}")
    return pin

def load_config():
    # Ничего личного по умолчанию: имя берётся из Windows, Steam ищется в реестре, телевизор не задан.
    default_config = {
        "assistant_name": "GameMaster",
        "user_name": "",
        "steam_path": "",
        "tv_mac": "",
        "tv_ip": ""
    }
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                default_config.update(cfg)
        except Exception as e:
            print(f"[Main] Ошибка чтения config.json: {e}")
    return default_config

def main():
    # Второй экземпляр не нужен и вреден: до того как он заметит занятый порт, он успел бы сбросить счётчик FPS,
    # схему питания и защиту мыши у первого. Проверяем самым первым делом (именованный замок Windows).
    import ctypes
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\GameMasterServer")
    if ctypes.windll.kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
        print("[Main] Sofarium уже запущен — второй экземпляр не нужен, выхожу.")
        return
    main._mutex = _mutex                                   # держим ссылку до конца работы

    print("=" * 50)
    print("      SOFARIUM — PC TO CONSOLE EDITION        ")
    print("=" * 50)

    # 1. Защита от залипания мыши и блокировки панели задач Windows
    print("[System] Сброс клавиш мыши (защита панели задач Windows)...")
    system.release_all_mouse_buttons()

    config = load_config()
    from modules import appconfig
    user_name = str(config.get("user_name") or "").strip() or appconfig.windows_user_name()
    steam_path = config.get("steam_path", "")

    pin = ensure_pin(config)
    # Путь в config.json мог устареть — находим Steam через реестр
    from modules.couch import find_steam_exe, migrate_appdata
    migrate_appdata()   # разовый переезд %LOCALAPPDATA%\Jarvis → GameMaster (до запуска браузера дивана)
    steam_path = find_steam_exe(steam_path)
    print(f"[Main] Steam: {steam_path or 'не установлен'}")

    from modules.pin_guard import PinGuard
    guard = PinGuard(pin)                 # одна защита от подбора на пульт и звук
    audio = AudioStreamer(guard)
    audio.start()

    # Звук на телефон — ТОЛЬКО когда сам выбрал «Телефон» (кнопкой в приложении или на экране). Иначе телефону
    # отказываем (он сам выключает звук): после перезапуска сервера / переподключения телефона звук не должен
    # дублироваться — и в колонках, и на телефоне. Проверяем при старте и потом раз в 5 с.
    def _audio_gate():
        import threading as _th
        import time as _t
        from modules import audio_output

        def run():
            try:
                audio_output.startup_restore()      # колонки могли остаться приглушёнными с прошлого запуска
            except Exception as e:
                print(f"[Audio] Восстановление звука: {e}")
            failed = 0
            idle_since = None
            while True:
                try:
                    allowed = audio_output.phone_allowed()
                    if audio.enabled and not allowed:
                        audio.set_enabled(False)
                        print("[Audio] Режим «Телефон» не выбран — телефону звук не отдаю (включается кнопкой «Телефон»)")
                    if audio_output.phone_selected():
                        clients = audio.status().get("clients", 0)
                        if clients:
                            idle_since = None
                            # колонки приглушены, а в захвате ноль при живом звуке — эта карта глушит и захват
                            audio_output.mute_selftest(_t.monotonic() - audio.last_signal)
                        else:
                            idle_since = idle_since or _t.monotonic()
                            if _t.monotonic() - idle_since > 25:
                                # телефон пропал (вышел из Wi-Fi, закрыли приложение) — не оставляем компьютер немым
                                if audio_output.phone_off("телефон отключился"):
                                    audio.set_enabled(False)
                                idle_since = None
                    else:
                        idle_since = None
                    failed = 0
                except Exception as e:
                    failed += 1
                    if failed in (1, 20):           # не засыпаем лог одной и той же ошибкой каждые 5 с
                        print(f"[Audio] Проверка выхода: {e}")
                _t.sleep(5)
        _th.Thread(target=run, daemon=True, name="audio-gate").start()
    _audio_gate()

    # Телефон по USB-кабелю: звук и пульт через adb-туннель
    from modules.usb_link import UsbLink
    usb = UsbLink()
    usb.start()

    router = CommandRouter(steam_path=steam_path, user_name=user_name)
    app = create_web_remote_app(router=router, user_name=user_name, steam_path=steam_path, pin=pin,
                                audio=audio, usb=usb, guard=guard)

    # Диванный экран сам открывается: включение ПК, выход из сна, включение геймпада
    from modules.couch_auto import CouchAuto
    from modules import web_remote
    import time as _time
    auto = CouchAuto(open_func=web_remote.SERVER._couch_open_sync,
                     launching=lambda: _time.time() < getattr(web_remote.SERVER, "_launch_grace_until", 0))
    auto.start()

    # Автоприоритет фильма: пока в браузере идёт видео, Steam/Xbox качают с лимитом, остальное время — на полную
    from modules.download_priority import DownloadPriority
    web_remote.SERVER.download_priority = DownloadPriority()
    web_remote.SERVER.download_priority.start()

    # «Мышь не сбивает геймпад в играх» (⚙ дивана): случайные движения мыши не доходят до игры, пока играешь с геймпада
    from modules.mouse_guard import GUARD as _mouse_guard
    _mouse_guard.start()

    # Авто-HDR: игра запущена — HDR на мониторе включается, закрыта — как было (настройка «HDR в играх»)
    from modules.auto_hdr import AUTO as _auto_hdr
    _auto_hdr.start()

    # «Всё для игры»: игра запущена через Sofarium — остальные программы на паузе и отдают ей память (⚙ дивана)
    from modules.game_focus import FOCUS as _game_focus
    _game_focus.start()

    from modules import renamed
    renamed.run()

    # Автообновление через GitHub (работает только в установленной версии; папку разработки не трогает)
    from modules.updater import Updater
    web_remote.SERVER.updater = Updater(busy=web_remote.SERVER.update_busy)
    web_remote.SERVER.updater.start()

    # Счётчик FPS в правом верхнем углу (кнопка «FPS» в главном меню дивана)
    from modules.fps_overlay import FpsOverlay
    from modules.couch_auto import load_settings as _couch_settings
    web_remote.SERVER.fps_overlay = FpsOverlay()
    if _couch_settings().get("fps_overlay"):
        web_remote.SERVER.fps_overlay.set_enabled(True)

    # «Умный сон» (кнопка «Погасить»): экономия энергии, через 30 мин — настоящий сон
    from modules import gamepad_mouse
    from modules.doze import Doze
    doze = Doze(web_remote.SERVER, gamepad_mouse.DOZE)
    web_remote.SERVER.doze = doze

    def on_gamepad_wake(reason):
        doze.exit(reason)          # проснулись — вернуть схему питания, звук и т.д.
        auto.on_gamepad(reason)    # монитор + диван

    # Геймпад как мышь в браузере (YouTube и сайты) + пробуждение монитора геймпадом
    gamepad_mouse.GamepadMouse(on_wake=on_gamepad_wake).start()

    ip = get_local_ip()
    print(f"[Main] Sofarium {VERSION} запущен для пользователя: {user_name}")
    print(f"[Main] Локальный адрес (ПК):       http://localhost:5050")
    print(f"[Main] Адрес для телефона (Wi-Fi): http://{ip}:5050")
    print(f"[Main] Скачать APK на телефон:     http://{ip}:5050/download/gamemaster.apk")
    print(f"[Main] PIN для телефона:           {'на экране Sofarium: ⚙ Настройки → Телефон' if pin else '(отключён)'}")
    print(f"[Main] Функции: Диван, звук на телефон, живая клавиатура, тачпад, ТВ, YouTube, Steam.")
    print("=" * 50)

    try:
        # handle_signals=False is required for headless / wscript / background execution on Windows
        # телефон по кабелю (adb) приходит на отдельный порт: иначе его не отличить от запросов самого компьютера
        import socket
        socks = []
        for addr, port in ((BIND_HOST, 5050), ("127.0.0.1", web_remote.USB_PORT)):
            for attempt in range(20):      # сразу после перезапуска Windows может ещё держать порт прежнего сервера
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)   # другая программа не подсядет на порт
                    s.bind((addr, port))
                    socks.append(s)
                    break
                except OSError as e:
                    s.close()
                    if attempt < 19 and port == 5050:
                        _time.sleep(1)
                        continue
                    if port == 5050:
                        raise
                    print(f"[USB] Порт {port} занят — пульт по кабелю недоступен: {e}")
                    break
        web.run_app(app, sock=socks, handle_signals=False, print=None)
    except OSError as e:
        if "10048" in str(e):
            print("[Main] Порт 5050 уже занят (сервер уже запущен).")
        else:
            print(f"[Main] Сетевая ошибка: {e}")
    except Exception as e:
        print(f"[Main] Ошибка сервера: {e}")
    except KeyboardInterrupt:
        print("\n[Main] Остановка сервера...")
    finally:
        system.release_all_mouse_buttons()
        print("[Main] Клавиши мыши освобождены. Работа завершена.")

if __name__ == "__main__":
    main()
