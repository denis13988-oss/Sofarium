"""Программа раньше называлась GameMaster. После автообновления ярлыки и запись в списке программ меняют имя.

Трогаем только своё: ярлык должен вести в папку этой установки. Папка установки, настройки и правило брандмауэра остаются
прежними — от их имени зависят обновления и разрешения.
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLD, NEW = "GameMaster", "Sofarium"


def _folder(csidl: int) -> str:
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    return buf.value if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 else ""


def _ours(path: str, root: str) -> bool:
    try:
        data = open(path, "rb").read(65536).lower()
    except OSError:
        return False
    r = root.lower()
    return r.encode("utf-16-le") in data or r.encode("mbcs", "ignore") in data


def rename_links(desktop: str, programs: str, startup: str, root: str = ROOT) -> list:
    done = []
    jobs = [(desktop, f"{OLD}.lnk", f"{NEW}.lnk"), (startup, f"{OLD}.lnk", f"{NEW}.lnk")]
    menu = os.path.join(programs, OLD) if programs else ""
    for a, b in ((f"{OLD}.lnk", f"{NEW}.lnk"), (f"Удалить {OLD}.lnk", f"Удалить {NEW}.lnk"), (f"Видалити {OLD}.lnk", f"Видалити {NEW}.lnk"),
                 (f"Uninstall {OLD}.lnk", f"Uninstall {NEW}.lnk")):
        jobs.append((menu, a, b))
    for folder, a, b in jobs:
        src, dst = os.path.join(folder, a), os.path.join(folder, b)
        if folder and os.path.isfile(src) and not os.path.exists(dst) and _ours(src, root):
            try:
                os.rename(src, dst)
                done.append(b)
            except OSError:
                pass
    new_menu = os.path.join(programs, NEW) if programs else ""
    if menu and os.path.isdir(menu) and not os.path.exists(new_menu) and any(_ours(os.path.join(menu, f), root) for f in os.listdir(menu)):
        try:
            os.rename(menu, new_menu)
            done.append("папка меню «Пуск»")
        except OSError:
            pass
    return done


def run():
    """Один раз после обновления (в папке разработки ничего не делает)."""
    if not os.path.isfile(os.path.join(ROOT, "runtime", "python.exe")):
        return
    try:
        done = rename_links(_folder(0x10), _folder(0x02), _folder(0x07))
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\GameMaster", 0,
                            winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            if os.path.normcase(winreg.QueryValueEx(k, "InstallLocation")[0]) == os.path.normcase(ROOT) and winreg.QueryValueEx(k, "DisplayName")[0] == OLD:
                winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, NEW)
                done.append("список программ")
        if done:
            print("[Sofarium] Новое имя: " + ", ".join(done))
    except OSError:
        pass
