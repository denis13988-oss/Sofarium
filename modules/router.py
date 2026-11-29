import re
import time
from typing import Tuple
from modules.actions import media, tv, system
from modules import vision

class CommandRouter:
    def __init__(self, steam_path: str = "", user_name: str = ""):
        self.steam_path = steam_path
        self.user_name = user_name

    def route(self, text: str) -> Tuple[bool, str]:
        if not text or not text.strip():
            return False, f"Я не услышал вашего запроса, {self.user_name}."

        t = text.lower().strip()
        t_clean = re.sub(r"[^\w\s]", " ", t)
        # Очищаем только грубые паразиты и междометия, сохраняя указательные местоимения (это, то) и предлоги (на, в, с)
        t_clean = re.sub(r"\b(?:блять|бля|плесть|ебать|нахуй|сука|блин|пожалуйста|быстро|ну|же)\b", " ", t_clean)
        t_clean = re.sub(r"\s+", " ", t_clean).strip()
        # Очищаем имена активации в начале команды (HAL 9000, Хал, Хэл, Хелл, GameMaster, Эй Хэл)
        t_clean = re.sub(r"^(?:эй\s+|хей\s+)?(?:хал\s*9000|хэл\s*9000|hal\s*9000|холл|хол|хало|хала|хал|хэл|хелл|хэлл|hal|hell|hall|геймастер|царвис|зарвис|жарвис|дарвис|джарни|чарвис)\s+", "", t_clean)
        t_clean = re.sub(r"^(?:эй|хей|хал|хэл|хелл|холл|хол|hal|геймастер)\s+", "", t_clean)
        t_clean = re.sub(r"\s+", " ", t_clean).strip()

        print(f"[Router] Обработка команды: '{t_clean}'")

        # 0. ИГНОРИРОВАНИЕ ЖАЛОБ / РАССУЖДЕНИЙ
        if re.search(r"\b(?:не\s+(?:переключает|включает|открывает|работает|слышит|может|реагирует)|почему|зачем|ситуаци\w*|проблем\w*)\b", t_clean):
            return True, f"Мне жаль, {self.user_name}. Я готов выполнить команду. Скажите четко: 'включи монитор', 'открой ютуб', 'выбери это видео' или 'закрой стим'."

        # 1. ВОСПРОИЗВЕДЕНИЕ (ПЛЕЙ / ПРОДОЛЖИТЬ / СНЯТЬ С ПАУЗЫ)
        # Одиночные команды нажатия на кнопку плей
        if re.search(r"^(?:плей|нажми\s+плей|нажми\s+на\s+плей|включи\s+плей|продолжи|продолжай|сними\s+с\s+паузы|играй|play|resume|hit\s+play|press\s+play)$", t_clean) or \
           re.search(r"^(?:play|resume)(?:\s+(?:video|music|it))?$", t_clean) or \
           t_clean in ["плей", "играй", "продолжи", "продолжай", "сними с паузы", "нажми плей", "play", "resume", "пуск"]:
            msg = system.press_play(user_name=self.user_name)
            return True, msg

        # 2. ПАУЗА / СТОП
        if re.search(r"\b(?:пауза|стоп|останови|на\s+паузу|поставь\s+на\s+паузу|pause|stop)\b", t_clean):
            msg = system.press_pause(user_name=self.user_name)
            return True, msg

        # 3. ПЕРЕМОТКА ВПЕРЕД / НАЗАД
        if re.search(r"\b(?:перемотай\s+вперед|вперед\s+по\s+видео|fast\s*forward)\b", t_clean):
            msg = system.seek_forward(user_name=self.user_name)
            return True, msg

        if re.search(r"\b(?:перемотай\s+назад|назад\s+по\s+видео|rewind)\b", t_clean):
            msg = system.seek_backward(user_name=self.user_name)
            return True, msg

        # 4. СЛЕДУЮЩЕЕ / ПРЕДЫДУЩЕЕ ВИДЕО
        if re.search(r"\b(?:следующее\s+видео|следующий\s+ролик|следующее|next\s+video|next)\b", t_clean):
            msg = system.next_video(user_name=self.user_name)
            return True, msg

        # 5. НАВИГАЦИЯ (НАЗАД / ВПЕРЕД)
        if re.search(r"\b(?:назад|вернись\s+назад|шаг\s+назад|back)\b", t_clean):
            msg = system.navigate_back(user_name=self.user_name)
            return True, msg

        if re.search(r"\b(?:вперед|вернись\s+вперед|шаг\s+вперед|forward)\b", t_clean):
            msg = system.navigate_forward(user_name=self.user_name)
            return True, msg

        # 6. ПОЛНЫЙ ЭКРАН ("HAL, сделай полный экран", "на весь экран", "full screen")
        if re.search(r"\b(?:полный\s+экран|на\s+весь\s+экран|во\s+весь\s+экран|весь\s+экран|разверни(?:\s+видео|\s+экран)?|full\s*screen)\b", t_clean):
            msg = system.toggle_fullscreen(user_name=self.user_name)
            return True, msg

        # 7. ЭКРАННОЕ ВЗАИМОДЕЙСТВИЕ (КЛИК МЫШЬЮ НА ВЫБРАННОЕ ВИДЕО / ФИЛЬМ)
        if re.search(r"\b(?:выбери|нажми|кликни|тыкни)\s+(?:это|то|вот\s+это|вот\s+то|сюда|по\s+этому|на\s+это)(?:\s+видео|\s+ролик|\s+фильм)?\b", t_clean) or \
           re.search(r"\b(?:выбери|кликни|нажми)\s+(?:видео|ролик|фильм)\b", t_clean) or \
           t_clean in ["выбери это", "выбери то", "кликни", "клик", "нажми", "нажми сюда", "выбери", "выбери это видео", "выбери то видео"]:
            msg = system.click_current_target(user_name=self.user_name)
            return True, msg

        # 8. ТОЧЕЧНОЕ ЗАКРЫТИЕ STEAM / BIG PICTURE
        if re.search(r"\b(?:закрой|выруби|выключи|выйди\s+из|close)\b.*(?:стим|steam|биг\s*пикчер|big\s*picture)", t_clean):
            msg = system.close_steam()
            return True, msg

        # 9. ТОЧЕЧНОЕ ЗАКРЫТИЕ YOUTUBE
        if re.search(r"\b(?:закрой|выруби|выключи|close)\b.*(?:ютуб|youtube|ролик|тюп)", t_clean):
            msg = system.close_youtube()
            return True, msg

        # 11. ЗАКРЫТИЕ ВКЛАДКИ ("HAL, закрой вкладку", "close tab")
        if re.search(r"\b(?:закрой|выруби|убери|close)\b.*(?:вкладк\w*|страниц\w*|tab)", t_clean) or \
           t_clean in ["закрой вкладку", "закрой эту вкладку", "закрой страницу", "вкладку", "close tab"]:
            msg = system.close_tab()
            return True, msg

        # 12. ЗАКРЫТИЕ БРАУЗЕРА ("HAL, закрой браузер", "close browser")
        if re.search(r"\b(?:закрой|выруби|выключи|заверши|close)\b.*(?:браузер|browser|файрфокс|firefox|хром|chrome|эдж|edge)", t_clean) or \
           t_clean in ["закрой браузер", "выруби браузер", "выключи браузер", "close browser"]:
            msg = system.close_browser()
            return True, msg

        # 13. ОБЩЕЕ ЗАКРЫТИЕ ОКНА
        if re.search(r"\b(?:закрой|выруби|выключи|убери|close)\b.*(?:окн|программ|приложен|window)", t_clean) or \
           re.match(r"^(?:закрой|выруби|выключи|убери)(?:\s+(?:окно|это|вс[её]))?$", t_clean):
            msg = system.close_window()
            return True, msg

        # 14. STEAM НА ТЕЛЕВИЗОРЕ (комбинированная команда)
        if any(w in t_clean for w in ["стим", "steam", "биг пикчер", "big picture"]) and \
           any(w in t_clean for w in ["телевизор", "тв", "телек", "левизор", "ливизор", "экран"]):
            tv.turn_on_tv()
            time.sleep(1)
            media.open_steam_bigpicture(self.steam_path)
            return True, f"Включаю телевизор и запускаю Steam Big Picture, {self.user_name}."

        # 15. STEAM BIG PICTURE (обычный)
        if any(w in t_clean for w in ["стим", "steam", "биг пикчер", "big picture"]):
            msg = media.open_steam_bigpicture(self.steam_path)
            return True, msg

        # 16. ТЕЛЕВИЗОР: ВЫКЛЮЧЕНИЕ ТВ И ВОЗВРАТ НА МОНИТОР (/internal)
        if re.search(r"\b(?:выключ\w*|отключ\w*|погаси\w*).*(?:телевизор|тв|телек|левизор|ливизор)", t_clean) or \
           re.search(r"\b(?:включ\w*|верни\w*|ключ\w*|переключ\w*).*(?:монитор|манетор|манитор|монет|менедменитор)", t_clean) or \
           t_clean in ["монитор", "включи монитор", "верни монитор", "выключи телек", "выключи телевизор"]:
            msg = tv.turn_off_tv()
            return True, msg

        # 17. ТЕЛЕВИЗОР: ВКЛЮЧЕНИЕ ТОЛЬКО НА ТВ (/external + WoL)
        if re.search(r"\b(?:включ\w*|переключ\w*|вывед\w*|ключ\w*).*(?:телевизор|тв|телек|левизор|ливизор|второй экран)", t_clean):
            msg = tv.turn_on_tv()
            return True, msg

        # 19. ГРОМКОСТЬ / ЗВУК
        if re.search(r"\b(?:прибавь|увеличь|сделай|подними)\b.*(?:громкость|звук)\b.*(?:громче|больше)?\b|\b(?:сделай\s+)?громче\b|\bпогромче\b|\bvolume\s*up\b|\blouder\b", t_clean) or \
           t_clean in ["громче", "сделай громче", "прибавь звук", "прибавь громкость", "сделай звук громче", "сделай громкость громче", "volume up", "louder"]:
            msg = system.volume_up()
            return True, msg

        if re.search(r"\b(?:убавь|уменьши|сделай|снизь)\b.*(?:громкость|звук)\b.*(?:тише|меньше)?\b|\b(?:сделай\s+)?тише\b|\bпотише\b|\bvolume\s*down\b|\bquieter\b", t_clean) or \
           t_clean in ["тише", "сделай тише", "убавь звук", "убавь громкость", "сделай звук тише", "сделай громкость тише", "volume down", "quieter"]:
            msg = system.volume_down()
            return True, msg

        if re.search(r"\b(?:выключи|включи|заглуши|верни)\b.*(?:звук|громкость)\b|\bбез\s+звука\b|\bмут\b|\bmute\b", t_clean) or \
           t_clean in ["выключи звук", "включи звук", "заглуши звук", "без звука", "mute"]:
            msg = system.volume_mute()
            return True, msg

        # 20. ПРЯМОЙ КЛИК ПО ТЕКСТУ НА ЭКРАНЕ ЧЕРЕЗ ЗРЕНИЕ ("нажми на X", "кликни на X", "click on X")
        click_screen_match = re.search(r"^(?:нажми(?:\s+на)?|кликни(?:\s+на)?|тыкни(?:\s+на)?|click(?:\s+on)?)\s+(.+)", t_clean)
        if click_screen_match:
            target_txt = click_screen_match.group(1).strip()
            ok, msg = vision.click_on_text(target_txt, user_name=self.user_name)
            return True, msg

        # 21. ЭКРАННОЕ ЗРЕНИЕ: КЛИК ПО ПОРЯДКОВОМУ ВИДЕО / РЕКОМЕНДАЦИЯМ НА ЭКРАНЕ
        # "открой видео", "открой первое видео", "включи второе видео", "третье видео"
        video_idx = None
        if re.search(r"\b(?:перв\w*|1-?[ее]|номер один|first)\b", t_clean):
            video_idx = 0
        elif re.search(r"\b(?:втор\w*|2-?[ее]|номер два|second)\b", t_clean):
            video_idx = 1
        elif re.search(r"\b(?:трет\w*|3-?[ее]|номер три|third)\b", t_clean):
            video_idx = 2
        elif re.search(r"\b(?:четверт\w*|4-?[ое]|номер четыре|fourth)\b", t_clean):
            video_idx = 3
        elif re.search(r"\b(?:пят\w*|5-?[ое]|номер пять|fifth)\b", t_clean):
            video_idx = 4
        elif t_clean in ["открой видео", "включи видео", "запусти видео", "видео", "open video"]:
            video_idx = 0

        if video_idx is not None:
            clean_q = re.sub(r"\b(?:перв\w*|втор\w*|трет\w*|четверт\w*|пят\w*|1-?[ее]|2-?[ее]|3-?[ее]|4-?[ое]|5-?[ое]|номер один|номер два|номер три|номер четыре|номер пять|first|second|third|fourth|fifth|видео|ролик|клип|video|включи|открой|запусти|поставь|play)\b", " ", t_clean)
            clean_q = re.sub(r"\s+", " ", clean_q).strip()
            if clean_q:
                msg = media.play_youtube_video(clean_q, video_index=video_idx)
                return True, msg
            else:
                ok, msg = vision.click_nth_video(video_idx, user_name=self.user_name)
                return True, msg

        # 22. YOUTUBE: ГЛАВНАЯ СТРАНИЦА ("включи ютуб", "открой youtube", "open youtube")
        yt_home_triggers = [
            "ютуб", "ютуп", "ютюб", "youtube", "тюп",
            "открой ютуб", "открой youtube", "включи ютуб", "включи youtube",
            "запусти ютуб", "запусти youtube", "открой тюп", "включи тюп",
            "open youtube", "start youtube"
        ]
        if t_clean in yt_home_triggers or re.match(r"^(?:включи|открой|запусти|open)\s+(?:ютуб|youtube|ютуп|ютюб|тюп)$", t_clean):
            msg = media.play_youtube_video()
            return True, msg

        # 23. ЯВНЫЙ ЗАПУСК ДЕСКТОПНЫХ ПРИЛОЖЕНИЙ ИЛИ ИГР НА ПК (Только при явном указании!)
        # "открой программу X", "запусти игру X", "открой ярлык X", "открой телеграм", "открой дискорд"
        explicit_app_match = re.search(r"^(?:открой|запусти)\s+(?:приложение|программу|игру|ярлык)\s+(.+)", t_clean)
        if explicit_app_match:
            target_app = explicit_app_match.group(1).strip()
            ok, app_msg = system.launch_app_or_shortcut(target_app, user_name=self.user_name)
            if ok:
                return True, app_msg

        # Проверка прямого названия известных системных приложений ("открой телеграм", "открой дискорд", "калькулятор")
        known_direct_apps = ["телеграм", "telegram", "дискорд", "discord", "калькулятор", "блокнот", "проводник", "диспетчер задач", "paint", "паинт"]
        for direct_app in known_direct_apps:
            if t_clean == direct_app or t_clean == f"открой {direct_app}" or t_clean == f"запусти {direct_app}":
                ok, app_msg = system.launch_app_or_shortcut(direct_app, user_name=self.user_name)
                if ok:
                    return True, app_msg

        # 24. YOUTUBE: ПОИСК И ВОСПРОИЗВЕДЕНИЕ (В СТИЛЕ АЛИСЫ / SIRI)
        # Обрабатывает любые запросы вида: "включи X", "поставь X", "найди X", "play X", "search X", "открой X"
        # Английские или русские: "включи MrBeast", "включи Shadow of the Tomb Raider", "play asmongold", "найди трейлер GTA"
        yt_search_match = re.search(r"^(?:найди|поищи|search|find)\s+(?:на\s+ютубе|в\s+ютубе|ютуб|youtube)?\s*(.+)", t_clean)
        if yt_search_match:
            query = yt_search_match.group(1).strip()
            msg = media.play_youtube_video(query)
            return True, msg

        generic_yt_match = re.search(r"^(?:включи|поставь|запусти|сыграй|покажи|открой|play|watch)\s+(.+)", t_clean)
        if generic_yt_match:
            query = generic_yt_match.group(1).strip()
            # Проверяем алиасы
            for slang, canonical in media.ALIASES.items():
                if slang in query:
                    query = re.sub(r"\b" + re.escape(slang) + r"\b", canonical, query)
            msg = media.play_youtube_video(query)
            return True, msg

        # 25. ПРОВЕРКА ПО ИМЕНАМ АЛИАСОВ (если пользователь просто назвал имя стримера / игры)
        for slang in media.ALIASES:
            if slang in t_clean:
                msg = media.play_youtube_video(t_clean)
                return True, msg

        # 26. ДИАЛОГ / СТАТУС В СТИЛЕ ГОЛОСОВОГО АССИСТЕНТА
        if any(w in t_clean for w in ["слышь", "слышишь", "слышно", "ты меня слышь", "ты меня слышишь", "ты тут", "меня слышно", "can you hear me"]):
            return True, f"Да, {self.user_name}. Я слышу вас отлично. Все системы GameMaster функционируют нормально."

        if any(w in t_clean for w in ["привет", "здравствуй", "добрый день", "добрый вечер", "hello", "hi"]):
            return True, f"Добрый день, {self.user_name}. GameMaster готов к работе."

        if any(w in t_clean for w in ["кто ты", "ты кто", "как тебя зовут", "who are you"]):
            return True, f"Я GameMaster. Ваш персональный голосовой ассистент, {self.user_name}."

        if any(w in t_clean for w in ["как дела", "как жизнь", "как ты", "статус", "how are you"]):
            return True, f"Все системы GameMaster работают на максимум, {self.user_name}. Сбоев не обнаружено."

        if any(w in t_clean for w in ["спасибо", "благодарю", "молодец", "thank you", "thanks"]):
            return True, f"Всегда к вашим услугам, {self.user_name}."

        # Резервный поиск на YouTube если фраза содержит осмысленный запрос
        if len(t_clean) > 2 and not any(w in t_clean for w in ["почему", "зачем", "что"]):
            msg = media.play_youtube_video(t_clean, user_name=self.user_name)
            return True, msg

        print(f"[Router] Команда не распознана: '{t_clean}'")
        return False, f"Мне жаль, {self.user_name}, я не понял команду. Повторите точнее."
