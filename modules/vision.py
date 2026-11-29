import os
import re
import time
import ctypes
from ctypes import wintypes
import asyncio
from typing import List, Tuple, Optional

user32 = ctypes.windll.user32

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

class POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]

def click_coords(x: int, y: int):
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    pt = POINT(int(x), int(y))
    hwnd = user32.WindowFromPoint(pt)
    if hwnd:
        root = user32.GetAncestor(hwnd, 2)
        target = root if root else hwnd
        user32.SetForegroundWindow(target)
        time.sleep(0.05)

    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

async def _run_winrt_ocr_on_pil(img) -> List[Tuple[str, int, int, int, int]]:
    import io
    import winrt.windows.media.ocr as ocr
    import winrt.windows.globalization as glob
    import winrt.windows.graphics.imaging as imaging
    import winrt.windows.storage.streams as streams

    buf = io.BytesIO()
    img.save(buf, format='BMP')
    raw = buf.getvalue()

    writer = streams.DataWriter()
    writer.write_bytes(raw)
    ibuffer = writer.detach_buffer()

    mem = streams.InMemoryRandomAccessStream()
    await mem.write_async(ibuffer)
    mem.seek(0)

    decoder = await imaging.BitmapDecoder.create_async(mem)
    bitmap = await decoder.get_software_bitmap_async()

    engine = ocr.OcrEngine.try_create_from_user_profile_languages()
    if not engine:
        engine = ocr.OcrEngine.try_create_from_language(glob.Language('ru'))

    ocr_result = await engine.recognize_async(bitmap)
    results = []
    for line in ocr_result.lines:
        t = line.text.strip()
        if not t:
            continue
        words = line.words
        if words and len(words) > 0:
            min_x = min(w.bounding_rect.x for w in words)
            min_y = min(w.bounding_rect.y for w in words)
            max_x = max(w.bounding_rect.x + w.bounding_rect.width for w in words)
            max_y = max(w.bounding_rect.y + w.bounding_rect.height for w in words)
            results.append((t, int(min_x), int(min_y), int(max_x - min_x), int(max_y - min_y)))
        else:
            results.append((t, 0, 0, 0, 0))
    return results

def get_screen_elements() -> List[Tuple[str, int, int, int, int]]:
    from PIL import ImageGrab
    try:
        img = ImageGrab.grab()
        return asyncio.run(_run_winrt_ocr_on_pil(img))
    except Exception as e:
        print(f'[Vision] Захват экрана: {e}')
        return []

def click_on_text(query: str, user_name: str = '') -> Tuple[bool, str]:
    q_words = [w.lower() for w in re.findall(r'\w+', query) if len(w) > 2]
    if not q_words:
        return False, f'Уточните, что именно нажать на экране, {user_name}.'

    elements = get_screen_elements()
    best_match = None
    best_score = 0

    for text, x, y, w, h in elements:
        t_lower = text.lower()
        matched = sum(1 for qw in q_words if qw in t_lower)
        if matched > best_score:
            best_score = matched
            best_match = (text, x + w // 2, y + h // 2)

    if best_match and best_score > 0:
        found_text, cx, cy = best_match
        click_coords(cx, cy)
        print(f'[Vision] Найден элемент: {found_text} в ({cx}, {cy}).')
        return True, f'Открываю «{found_text[:40]}», {user_name}.'

    return False, f'Я осмотрел экран, но не нашел «{query}», {user_name}.'

def click_nth_video(index: int = 0, user_name: str = '') -> Tuple[bool, str]:
    elements = get_screen_elements()
    
    video_cards = []
    for text, x, y, w, h in elements:
        if y > 140 and len(text) > 10 and not any(kw in text.lower() for kw in ['подписки', 'главная', 'shorts', 'библиотека', 'настройки', 'поделиться']):
            video_cards.append((text, x + w // 2, y + h // 2, y, x))

    video_cards.sort(key=lambda item: (item[3] // 100, item[4]))

    if video_cards:
        target_idx = min(index, len(video_cards) - 1)
        v_title, cx, cy, _, _ = video_cards[target_idx]
        click_coords(cx, cy)
        nth_str = f'номер {target_idx + 1}' if target_idx > 0 else 'первое'
        return True, f'Открываю {nth_str} видео: «{v_title[:35]}», {user_name}.'

    click_coords(480, 320)
    return True, f'Кликнул по первому видео на экране, {user_name}.'