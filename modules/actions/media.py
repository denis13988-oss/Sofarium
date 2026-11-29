import os
import re
import time
import threading
import subprocess
import webbrowser
import urllib.parse
import urllib.request
import ctypes

DEFAULT_STEAM_PATH = ""
FIREFOX_PATH = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Mozilla Firefox", "firefox.exe")


def _prefer_firefox() -> bool:
    """config.json → "prefer_firefox": true — ссылки открывать в Firefox, даже если он не браузер по умолчанию.
    Без этой настройки ссылки открываются в браузере, который выбран в Windows."""
    try:
        from modules import appconfig
        return bool(appconfig.read().get("prefer_firefox"))
    except Exception:
        return False
LAST_SEARCH_VIDEOS = []
LAST_SEARCH_QUERY = ""

# Словарь распространенных каналов / стримеров / игр для сверхточного поиска
ALIASES = {
    "монгольд": "Asmongold",
    "монгола": "Asmongold",
    "монгол": "Asmongold",
    "асмангольт": "Asmongold",
    "асмангольд": "Asmongold",
    "османгольд": "Asmongold",
    "османгольт": "Asmongold",
    "osset mongol": "Asmongold",
    "мейдис оно": "Мэддисон",
    "мейдисона": "Мэддисон",
    "мейдисон": "Мэддисон",
    "мейдис": "Мэддисон",
    "майдеса": "Мэддисон",
    "майдес": "Мэддисон",
    "мэдисон": "Мэддисон",
    "мэддисон": "Мэддисон",
    "овсянкин": "Овсянкин",
    "всянкин": "Овсянкин",
    "во всянкин": "Овсянкин",
    "а всянки": "Овсянкин",
    "шутпито": "IShowSpeed",
    "испид": "IShowSpeed",
    "айшоуспид": "IShowSpeed",
    "батла": "Battlefield",
    "батлфилд": "Battlefield",
}

def clean_firefox_stale_locks():
    """
    Удаляет зависший parent.lock, если Firefox ранее упал и заблокировал профиль.
    """
    try:
        profile_dir = os.path.expandvars(r"%APPDATA%\Mozilla\Firefox\Profiles")
        if os.path.exists(profile_dir):
            for root, dirs, files in os.walk(profile_dir):
                if "parent.lock" in files:
                    lock_file = os.path.join(root, "parent.lock")
                    try:
                        os.remove(lock_file)
                    except Exception:
                        pass
    except Exception:
        pass

def open_url_safely(url: str):
    """
    Открывает URL в браузере надежно.
    """
    # 1. Firefox напрямую — только если так выбрано в настройках
    if _prefer_firefox() and os.path.exists(FIREFOX_PATH):
        clean_firefox_stale_locks()
        try:
            subprocess.Popen([FIREFOX_PATH, url])
            return
        except Exception as e:
            print(f"[Browser] Ошибка Firefox: {e}")

    # 2. Браузер по умолчанию
    try:
        os.startfile(url)
        return
    except Exception as e:
        print(f"[Browser] Ошибка os.startfile: {e}")

    # 3. Через explorer.exe (системная сессия пользователя)
    try:
        subprocess.Popen(["explorer.exe", url])
        return
    except Exception:
        pass

    # 4. Через webbrowser
    try:
        webbrowser.open(url)
        return
    except Exception:
        pass

def open_browser(user_name: str = "") -> str:
    """
    Открывает браузер.
    """
    open_url_safely("https://www.google.com")
    return f"Браузер открыт, {user_name}."

def clean_query_text(query: str) -> str:
    q = query.strip()
    # Убираем глаголы запуска в начале
    q = re.sub(r"^(?:включи|открой|запусти|найди|поищи|поставь|сыграй|покажи)\s+", "", q, flags=re.IGNORECASE)
    # Убираем служебные слова в начале
    q = re.sub(r"^(?:видео|ролик|клип|песню|песня|канал|стрим|серию)\s+", "", q, flags=re.IGNORECASE)
    q = re.sub(r"^(?:с|со|про|о|об|от|для|на)\s+", "", q, flags=re.IGNORECASE)
    
    # Заменяем сленговые названия (сортируем по длине ключа убыванию)
    for slang, real in sorted(ALIASES.items(), key=lambda x: len(x[0]), reverse=True):
        q = re.sub(rf"\b{re.escape(slang)}\b", real, q, flags=re.IGNORECASE)

    # Убираем служебные хвосты
    q = re.sub(r"\b(?:на\s+ютубе|в\s+ютубе|ютуб|youtube|тюп|ютюб)\b", "", q, flags=re.IGNORECASE)
    q = re.sub(r"\s+", " ", q).strip()
    return q

def find_youtube_videos(query: str):
    """
    Ищет список ID видео по запросу на YouTube через веб-запрос.
    """
    try:
        clean = urllib.parse.quote(query)
        url = f"https://www.youtube.com/results?search_query={clean}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
        )
        with urllib.request.urlopen(req, timeout=4) as resp:
            html = resp.read().decode("utf-8")
        raw_vids = re.findall(r'/watch\?v=([a-zA-Z0-9_-]{11})', html)
        # Убираем дубликаты, сохраняя порядок
        seen = set()
        vids = []
        for v in raw_vids:
            if v not in seen:
                seen.add(v)
                vids.append(v)
        return vids
    except Exception as e:
        print(f"[YouTube] Ошибка поиска: {e}")
        return []
def trigger_auto_play(delay: float = 1.8):
    def _worker():
        time.sleep(delay)
        try:
            from modules.actions import system
            system.find_and_activate_window(["firefox", "youtube", "chrome", "edge", "браузер"])
            time.sleep(0.1)
            system.press_play()
        except Exception:
            pass
    threading.Thread(target=_worker, daemon=True).start()

def play_youtube_video(query: str = "", video_index: int = 0, user_name: str = "") -> str:
    """
    Находит и СРАЗУ включает видео на YouTube по индексу (0 - первое, 1 - второе и т.д.).
    Если query пустой, открывает главную страницу YouTube.
    """
    global LAST_SEARCH_VIDEOS, LAST_SEARCH_QUERY
    clean_q = clean_query_text(query)

    if not clean_q:
        open_url_safely("https://www.youtube.com")
        return f"Открываю YouTube, {user_name}."

    LAST_SEARCH_QUERY = clean_q
    print(f"[YouTube] Поиск видео по чистому запросу: '{clean_q}' (индекс {video_index})...")
    vids = find_youtube_videos(clean_q)

    if vids:
        LAST_SEARCH_VIDEOS = vids
        idx = min(video_index, len(vids) - 1)
        target_vid = vids[idx]
        url = f"https://www.youtube.com/watch?v={target_vid}&autoplay=1"
        open_url_safely(url)
        trigger_auto_play(delay=2.0)
        nth_str = f" #{idx + 1}" if idx > 0 else ""
        return f"Включаю видео{nth_str}: {clean_q}, {user_name}."
    else:
        encoded = urllib.parse.quote(clean_q)
        open_url_safely(f"https://www.youtube.com/results?search_query={encoded}")
        return f"Ищу на YouTube: {clean_q}, {user_name}."

def open_youtube_nth_result(index: int = 0, query: str = "", user_name: str = "") -> str:
    """
    Открывает N-е видео (0 - первое, 1 - второе и т.д.).
    """
    global LAST_SEARCH_VIDEOS, LAST_SEARCH_QUERY
    if query:
        return play_youtube_video(query, video_index=index, user_name=user_name)

    if LAST_SEARCH_VIDEOS:
        idx = min(index, len(LAST_SEARCH_VIDEOS) - 1)
        target_vid = LAST_SEARCH_VIDEOS[idx]
        url = f"https://www.youtube.com/watch?v={target_vid}&autoplay=1"
        open_url_safely(url)
        trigger_auto_play(delay=2.0)
        return f"Включаю видео номер {idx + 1}, {user_name}."
    elif LAST_SEARCH_QUERY:
        return play_youtube_video(LAST_SEARCH_QUERY, video_index=index, user_name=user_name)
    else:
        open_url_safely("https://www.youtube.com")
        return f"Открываю YouTube, {user_name}."

def open_steam_bigpicture(steam_path: str = DEFAULT_STEAM_PATH, user_name: str = "") -> str:
    """
    Открывает Steam в режиме Big Picture.
    """
    try:
        res = subprocess.run(["tasklist", "/FI", "IMAGENAME eq steam.exe"], capture_output=True, text=True)
        is_running = "steam.exe" in res.stdout.lower()

        if is_running:
            # Если Steam уже запущен, протокол переключает режим без конфликта процессов
            subprocess.run(["cmd.exe", "/c", "start", "steam://open/bigpicture"], check=False)
        else:
            # Если Steam выключен, запускаем с ключом gamepadui
            if os.path.exists(steam_path):
                subprocess.Popen([steam_path, "-gamepadui"])
            else:
                subprocess.run(["cmd.exe", "/c", "start", "steam://open/bigpicture"], check=False)
    except Exception as e:
        print(f"[Steam] Ошибка Big Picture: {e}")
        try:
            subprocess.run(["cmd.exe", "/c", "start", "steam://open/bigpicture"], check=False)
        except Exception:
            pass

    return f"Запускаю Steam в режиме Big Picture, {user_name}."

def open_browser(url: str = "https://www.google.com", user_name: str = "") -> str:
    try:
        open_url_safely(url)
        return f"Открываю браузер, {user_name}."
    except Exception as e:
        return f"Не удалось открыть браузер: {e}"
