"""
Масштаб Windows (100/125/150/175...%) для каждого монитора — меняется сразу, без выхода из системы.
Использует тот же механизм, что и «Параметры → Дисплей → Масштаб»
(DisplayConfigGet/SetDeviceInfo с недокументированными типами -3/-4).
"""
import ctypes
from ctypes import wintypes

DPI_VALUES = [100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500]

QDC_ONLY_ACTIVE_PATHS = 0x2
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DPI_GET = -3
DPI_SET = -4

user32 = ctypes.WinDLL("user32")


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", wintypes.UINT), ("modeInfoIdx", wintypes.UINT),
                ("statusFlags", wintypes.UINT)]


class RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]


class PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", wintypes.UINT), ("modeInfoIdx", wintypes.UINT),
                ("outputTechnology", wintypes.UINT), ("rotation", wintypes.UINT), ("scaling", wintypes.UINT),
                ("refreshRate", RATIONAL), ("scanLineOrdering", wintypes.UINT), ("targetAvailable", wintypes.BOOL),
                ("statusFlags", wintypes.UINT)]


class PATH_INFO(ctypes.Structure):
    _fields_ = [("sourceInfo", PATH_SOURCE_INFO), ("targetInfo", PATH_TARGET_INFO), ("flags", wintypes.UINT)]


class MODE_INFO(ctypes.Structure):
    # 64 байта: тип + id + LUID + union(48)
    _fields_ = [("infoType", wintypes.UINT), ("id", wintypes.UINT), ("adapterId", LUID),
                ("data", ctypes.c_byte * 48)]


class HEADER(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("size", wintypes.UINT), ("adapterId", LUID), ("id", wintypes.UINT)]


class DPI_GET_STRUCT(ctypes.Structure):
    _fields_ = [("header", HEADER), ("minScaleRel", ctypes.c_int), ("curScaleRel", ctypes.c_int),
                ("maxScaleRel", ctypes.c_int)]


class DPI_SET_STRUCT(ctypes.Structure):
    _fields_ = [("header", HEADER), ("scaleRel", ctypes.c_int)]


class SOURCE_NAME(ctypes.Structure):
    _fields_ = [("header", HEADER), ("viewGdiDeviceName", wintypes.WCHAR * 32)]


user32.GetDisplayConfigBufferSizes.argtypes = (wintypes.UINT, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT))
user32.QueryDisplayConfig.argtypes = (wintypes.UINT, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(PATH_INFO),
                                      ctypes.POINTER(wintypes.UINT), ctypes.POINTER(MODE_INFO), ctypes.c_void_p)
user32.DisplayConfigGetDeviceInfo.argtypes = (ctypes.c_void_p,)
user32.DisplayConfigSetDeviceInfo.argtypes = (ctypes.c_void_p,)


def _sources():
    n_paths, n_modes = wintypes.UINT(), wintypes.UINT()
    if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes)):
        return []
    paths = (PATH_INFO * n_paths.value)()
    modes = (MODE_INFO * n_modes.value)()
    if user32.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), paths, ctypes.byref(n_modes), modes, None):
        return []
    out, seen = [], set()
    for p in paths[:n_paths.value]:
        key = (p.sourceInfo.adapterId.LowPart, p.sourceInfo.adapterId.HighPart, p.sourceInfo.id)
        if key not in seen:
            seen.add(key)
            out.append(p.sourceInfo)
    return out


def _source_name(src) -> str:
    sn = SOURCE_NAME()
    sn.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
    sn.header.size = ctypes.sizeof(SOURCE_NAME)
    sn.header.adapterId = src.adapterId
    sn.header.id = src.id
    user32.DisplayConfigGetDeviceInfo(ctypes.byref(sn))
    return sn.viewGdiDeviceName


def _get(src):
    g = DPI_GET_STRUCT()
    g.header.type = DPI_GET
    g.header.size = ctypes.sizeof(DPI_GET_STRUCT)
    g.header.adapterId = src.adapterId
    g.header.id = src.id
    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(g)) != 0:
        return None
    rec = abs(g.minScaleRel)
    cur = min(max(rec + g.curScaleRel, 0), len(DPI_VALUES) - 1)
    mx = min(rec + g.maxScaleRel, len(DPI_VALUES) - 1)
    return {"current": DPI_VALUES[cur], "recommended": DPI_VALUES[rec],
            "available": DPI_VALUES[:mx + 1], "_rec_idx": rec}


def list_monitors():
    out = []
    for i, src in enumerate(_sources()):
        info = _get(src)
        if info:
            info = {k: v for k, v in info.items() if not k.startswith("_")}
            info.update(index=i, name=_source_name(src))
            out.append(info)
    return out


def _primary_index() -> int:
    """Индекс основного монитора (на нём открывается диванный экран)."""
    MONITORINFOF_PRIMARY = 1

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    primary = ""
    MonitorEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                         ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(hmon, hdc, rect, data):
        nonlocal primary
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        if mi.dwFlags & MONITORINFOF_PRIMARY:
            primary = mi.szDevice
        return True

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(cb), 0)
    for i, src in enumerate(_sources()):
        if _source_name(src) == primary:
            return i
    return 0


def primary_height() -> int:
    """Настоящая высота основного экрана в пикселях (не зависит от масштаба Windows). 0 — не удалось узнать."""
    class DEVMODEW(ctypes.Structure):
        _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                    ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD),
                    ("dmFields", wintypes.DWORD), ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
                    ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
                    ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                    ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
                    ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD),
                    ("dmPelsHeight", wintypes.DWORD), ("dmDisplayFlags", wintypes.DWORD),
                    ("dmDisplayFrequency", wintypes.DWORD), ("dmICM", wintypes.DWORD * 8)]
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(DEVMODEW)
    try:
        if user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):       # ENUM_CURRENT_SETTINGS, основной экран
            return int(min(dm.dmPelsWidth, dm.dmPelsHeight)) if dm.dmPelsWidth and dm.dmPelsHeight else 0
    except Exception:
        pass
    return 0


def get_scale(index: int = None):
    srcs = _sources()
    if not srcs:
        return None
    if index is None:
        index = _primary_index()
    info = _get(srcs[min(index, len(srcs) - 1)])
    return info["current"] if info else None


def set_scale(percent: int, index: int = None):
    """Ставит ближайший доступный масштаб. Возвращает установленное значение или None."""
    srcs = _sources()
    if not srcs:
        return None
    if index is None:
        index = _primary_index()
    src = srcs[min(index, len(srcs) - 1)]
    info = _get(src)
    if not info:
        return None
    avail = info["available"]
    target = min(avail, key=lambda v: (abs(v - percent), v))
    if target == info["current"]:
        return target
    s = DPI_SET_STRUCT()
    s.header.type = DPI_SET
    s.header.size = ctypes.sizeof(DPI_SET_STRUCT)
    s.header.adapterId = src.adapterId
    s.header.id = src.id
    s.scaleRel = DPI_VALUES.index(target) - info["_rec_idx"]
    if user32.DisplayConfigSetDeviceInfo(ctypes.byref(s)) != 0:
        return None
    return target
