"""Win32 API bridge: hidden listener window for clipboard updates, global hotkey, and tray icon; reads, writes, and pastes clipboard data."""
import ctypes
import logging
import os
import re
import struct
import threading
import time
from ctypes import wintypes as w

user32 = ctypes.WinDLL('user32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
shell32 = ctypes.WinDLL('shell32', use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


def _api(dll, name, restype, *args):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = restype, args
    return fn


OpenClipboard = _api(user32, 'OpenClipboard', w.BOOL, w.HWND)
CloseClipboard = _api(user32, 'CloseClipboard', w.BOOL)
EmptyClipboard = _api(user32, 'EmptyClipboard', w.BOOL)
EnumClipboardFormats = _api(user32, 'EnumClipboardFormats', w.UINT, w.UINT)
GetClipboardData = _api(user32, 'GetClipboardData', w.HANDLE, w.UINT)
SetClipboardData = _api(user32, 'SetClipboardData', w.HANDLE, w.UINT, w.HANDLE)
GetClipboardFormatNameW = _api(user32, 'GetClipboardFormatNameW', ctypes.c_int, w.UINT, w.LPWSTR, ctypes.c_int)
RegisterClipboardFormatW = _api(user32, 'RegisterClipboardFormatW', w.UINT, w.LPCWSTR)
GetClipboardSequenceNumber = _api(user32, 'GetClipboardSequenceNumber', w.DWORD)
AddClipboardFormatListener = _api(user32, 'AddClipboardFormatListener', w.BOOL, w.HWND)
GlobalAlloc = _api(kernel32, 'GlobalAlloc', w.HGLOBAL, w.UINT, ctypes.c_size_t)
GlobalLock = _api(kernel32, 'GlobalLock', w.LPVOID, w.HGLOBAL)
GlobalUnlock = _api(kernel32, 'GlobalUnlock', w.BOOL, w.HGLOBAL)
GlobalSize = _api(kernel32, 'GlobalSize', ctypes.c_size_t, w.HGLOBAL)
GlobalFree = _api(kernel32, 'GlobalFree', w.HGLOBAL, w.HGLOBAL)
GetModuleHandleW = _api(kernel32, 'GetModuleHandleW', w.HMODULE, w.LPCWSTR)
CreateMutexW = _api(kernel32, 'CreateMutexW', w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
RegisterHotKey = _api(user32, 'RegisterHotKey', w.BOOL, w.HWND, ctypes.c_int, w.UINT, w.UINT)
UnregisterHotKey = _api(user32, 'UnregisterHotKey', w.BOOL, w.HWND, ctypes.c_int)
VkKeyScanW = _api(user32, 'VkKeyScanW', ctypes.c_short, w.WCHAR)
GetForegroundWindow = _api(user32, 'GetForegroundWindow', w.HWND)
SetForegroundWindow = _api(user32, 'SetForegroundWindow', w.BOOL, w.HWND)
AllowSetForegroundWindow = _api(user32, 'AllowSetForegroundWindow', w.BOOL, w.DWORD)
GetAncestor = _api(user32, 'GetAncestor', w.HWND, w.HWND, w.UINT)
IsWindow = _api(user32, 'IsWindow', w.BOOL, w.HWND)
keybd_event = _api(user32, 'keybd_event', None, w.BYTE, w.BYTE, w.DWORD, ctypes.c_size_t)
DefWindowProcW = _api(user32, 'DefWindowProcW', LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
RegisterClassW = _api(user32, 'RegisterClassW', w.ATOM, ctypes.c_void_p)
CreateWindowExW = _api(user32, 'CreateWindowExW', w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int,
                       ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
GetMessageW = _api(user32, 'GetMessageW', w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
TranslateMessage = _api(user32, 'TranslateMessage', w.BOOL, ctypes.POINTER(w.MSG))
DispatchMessageW = _api(user32, 'DispatchMessageW', LRESULT, ctypes.POINTER(w.MSG))
PostMessageW = _api(user32, 'PostMessageW', w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
SendMessageW = _api(user32, 'SendMessageW', LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
PostQuitMessage = _api(user32, 'PostQuitMessage', None, ctypes.c_int)
RegisterWindowMessageW = _api(user32, 'RegisterWindowMessageW', w.UINT, w.LPCWSTR)
FindWindowW = _api(user32, 'FindWindowW', w.HWND, w.LPCWSTR, w.LPCWSTR)
CreatePopupMenu = _api(user32, 'CreatePopupMenu', w.HMENU)
AppendMenuW = _api(user32, 'AppendMenuW', w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
TrackPopupMenu = _api(user32, 'TrackPopupMenu', ctypes.c_int, w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int,
                      ctypes.c_int, w.HWND, ctypes.c_void_p)
DestroyMenu = _api(user32, 'DestroyMenu', w.BOOL, w.HMENU)
GetClipboardOwner = _api(user32, 'GetClipboardOwner', w.HWND)
GetWindowThreadProcessId = _api(user32, 'GetWindowThreadProcessId', w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
OpenProcess = _api(kernel32, 'OpenProcess', w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
QueryFullProcessImageNameW = _api(kernel32, 'QueryFullProcessImageNameW', w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR,
                                  ctypes.POINTER(w.DWORD))
CloseHandle = _api(kernel32, 'CloseHandle', w.BOOL, w.HANDLE)
SetTimer = _api(user32, 'SetTimer', ctypes.c_size_t, w.HWND, ctypes.c_size_t, w.UINT, ctypes.c_void_p)
KillTimer = _api(user32, 'KillTimer', w.BOOL, w.HWND, ctypes.c_size_t)
GetCursorPos = _api(user32, 'GetCursorPos', w.BOOL, ctypes.POINTER(w.POINT))
LoadImageW = _api(user32, 'LoadImageW', w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT)
Shell_NotifyIconW = _api(shell32, 'Shell_NotifyIconW', w.BOOL, w.DWORD, ctypes.c_void_p)
MonitorFromPoint = _api(user32, 'MonitorFromPoint', w.HMONITOR, w.POINT, w.DWORD)
GetMonitorInfoW = _api(user32, 'GetMonitorInfoW', w.BOOL, w.HMONITOR, ctypes.c_void_p)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', w.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                ('cbWndExtra', ctypes.c_int), ('hInstance', w.HINSTANCE), ('hIcon', w.HICON),
                ('hCursor', w.HANDLE), ('hbrBackground', w.HBRUSH), ('lpszMenuName', w.LPCWSTR),
                ('lpszClassName', w.LPCWSTR)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [('cbSize', w.DWORD), ('hWnd', w.HWND), ('uID', w.UINT), ('uFlags', w.UINT),
                ('uCallbackMessage', w.UINT), ('hIcon', w.HICON), ('szTip', w.WCHAR * 128),
                ('dwState', w.DWORD), ('dwStateMask', w.DWORD), ('szInfo', w.WCHAR * 256),
                ('uVersion', w.UINT), ('szInfoTitle', w.WCHAR * 64), ('dwInfoFlags', w.DWORD),
                ('guidItem', ctypes.c_byte * 16), ('hBalloonIcon', w.HICON)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [('cbSize', w.DWORD), ('rcMonitor', w.RECT), ('rcWork', w.RECT), ('dwFlags', w.DWORD)]


WINDOW_CLASS = 'ClipboardHistoryListener'
WM_CLIPBOARDUPDATE, WM_HOTKEY, WM_TIMER = 0x031D, 0x0312, 0x0113
READ_DELAY_MS = 250
WM_TRAY, WM_WRITE, WM_HOTKEY_SET, WM_OPEN, WM_EXIT = (0x8000 + n for n in range(1, 6))

STD_FORMATS = {1: 'CF_TEXT', 2: 'CF_BITMAP', 3: 'CF_METAFILEPICT', 7: 'CF_OEMTEXT', 8: 'CF_DIB', 13: 'CF_UNICODETEXT',
               14: 'CF_ENHMETAFILE', 15: 'CF_HDROP', 16: 'CF_LOCALE', 17: 'CF_DIBV5'}
STD_FORMAT_IDS = {v: k for k, v in STD_FORMATS.items()}
# CF_TEXT, CF_BITMAP, and CF_DIBV5 are excluded: Windows synthesizes them from CF_UNICODETEXT and CF_DIB.
KEEP_FORMATS = {'CF_UNICODETEXT', 'CF_HDROP', 'Preferred DropEffect', 'HTML Format', 'Rich Text Format', 'Csv',
                'XML Spreadsheet', 'Biff12', 'Biff8', 'PNG', 'CF_DIB'}
IMAGE_FORMATS = {'PNG', 'CF_DIB'}
# Markers set by password managers (KeePass, Bitwarden, 1Password) to exclude copies from history.
PRIVACY_FORMATS = {'ExcludeClipboardContentFromMonitorProcessing', 'Clipboard Viewer Ignore'}
# Microsoft Office adds this marker to every copy; ignoring it for Office keeps spreadsheet/document copies working.
OFFICE_APPS = {'excel.exe', 'winword.exe', 'powerpnt.exe', 'outlook.exe', 'onenote.exe', 'msaccess.exe'}
MODIFIERS = {'alt': 1, 'ctrl': 2, 'control': 2, 'shift': 4, 'win': 8}


def format_name(fmt_id):
    if fmt_id in STD_FORMATS:
        return STD_FORMATS[fmt_id]
    buf = ctypes.create_unicode_buffer(256)
    return buf.value if GetClipboardFormatNameW(fmt_id, buf, 256) else f'#{fmt_id}'


def format_id(name):
    return STD_FORMAT_IDS.get(name) or RegisterClipboardFormatW(name)


def parse_hotkey(text):
    """'win+v', 'ctrl+shift+f9', 'ctrl+alt+space' -> (modifiers, vk). Raises ValueError on invalid input."""
    mods, key = 0, None
    for part in (p.strip().lower() for p in text.split('+') if p.strip()):
        if part in MODIFIERS:
            mods |= MODIFIERS[part]
        elif re.fullmatch(r'f([1-9]|1\d|2[0-4])', part):
            key = 0x6F + int(part[1:])
        elif part == 'space':
            key = 0x20
        elif len(part) == 1 and (r := VkKeyScanW(part)) != -1:
            key = r & 0xFF
        else:
            raise ValueError(f'Unknown key: {part}')
    if key is None or not mods:
        raise ValueError('Hotkey must contain at least one modifier (ctrl, alt, shift, win) and one key.')
    return mods | 0x4000, key  # 0x4000 = MOD_NOREPEAT


def owner_process():
    """Lowercase executable name of the clipboard owner, or '' if unavailable."""
    pid = w.DWORD()
    GetWindowThreadProcessId(GetClipboardOwner(), ctypes.byref(pid))
    h = OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ''
    try:
        buf, size = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
        return os.path.basename(buf.value).lower() if QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ''
    finally:
        CloseHandle(h)


def _open_clipboard(hwnd):
    for _ in range(25):
        if OpenClipboard(hwnd):
            return True
        time.sleep(0.02)
    return False


def _read_format_data(fmt_id, limit):
    h = GetClipboardData(fmt_id)
    if not h:
        return None
    size = GlobalSize(h)
    if not size or size > limit:
        return None
    ptr = GlobalLock(h)
    if not ptr:
        return None
    try:
        return ctypes.string_at(ptr, size)
    finally:
        GlobalUnlock(h)


def read_clipboard(hwnd, limit):
    """Returns [(format_name, bytes)] for the current clipboard; [] if ignored; None if busy."""
    if not _open_clipboard(hwnd):
        logging.warning('Clipboard busy; copy skipped')
        return None
    try:
        present, fmt = [], 0
        while fmt := EnumClipboardFormats(fmt):
            present.append((fmt, format_name(fmt)))
        names = {n for _, n in present}
        if names & PRIVACY_FORMATS and owner_process() not in OFFICE_APPS:
            return []
        if 'CanIncludeInClipboardHistory' in names:
            flag = _read_format_data(format_id('CanIncludeInClipboardHistory'), 16)
            if flag and struct.unpack_from('<I', flag)[0] == 0:
                return []
        wanted = [(f, n) for f, n in present if n in KEEP_FORMATS]
        if 'CF_UNICODETEXT' in names and owner_process() in OFFICE_APPS:
            # Excel and Word attach a snapshot image alongside text; skip it when text is present.
            wanted = [(f, n) for f, n in wanted if n not in IMAGE_FORMATS]
        output = []
        for f, n in wanted:
            data = _read_format_data(f, limit)
            if data:
                output.append((n, data))
        return output
    finally:
        CloseClipboard()


def _write_clipboard(hwnd, formats):
    if not _open_clipboard(hwnd):
        return False
    try:
        EmptyClipboard()
        for name, data in formats:
            h = GlobalAlloc(0x0002, len(data))
            ptr = GlobalLock(h)
            ctypes.memmove(ptr, data, len(data))
            GlobalUnlock(h)
            if not SetClipboardData(format_id(name), h):
                GlobalFree(h)
        return True
    finally:
        CloseClipboard()


def send_ctrl_v():
    for vk, flags in ((0x11, 0), (0x56, 0), (0x56, 2), (0x11, 2)):
        keybd_event(vk, 0, flags, 0)


def root_window(hwnd):
    return GetAncestor(hwnd, 2) if hwnd else hwnd  # GA_ROOT


def work_area(x=None, y=None):
    """Returns (x, y, left, top, right, bottom) for the monitor closest to (x, y) or cursor."""
    pt = w.POINT()
    if x is None:
        GetCursorPos(ctypes.byref(pt))
    else:
        pt.x, pt.y = x, y
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    GetMonitorInfoW(MonitorFromPoint(pt, 2), ctypes.byref(info))
    r = info.rcWork
    return pt.x, pt.y, r.left, r.top, r.right, r.bottom


def rounded_corners(hwnd):
    try:
        value = ctypes.c_int(2)  # DWMWCP_ROUND (Windows 11)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(w.HWND(hwnd), 33, ctypes.byref(value), 4)
    except OSError:
        pass


def create_icon(path, color=(0x00, 0x5F, 0xB8)):
    """Generates a 32x32 clipboard .ico file for the tray and windows."""
    if os.path.exists(path):
        return
    size = 32
    white, clip, line = (255, 255, 255), (60, 60, 60), (150, 190, 230)

    def pixel(x, y):
        if 11 <= x <= 20 and 2 <= y <= 7:
            return clip
        if 9 <= x <= 22 and 9 <= y <= 26:
            return line if y in (13, 17, 21) and 11 <= x <= 20 else white
        if 5 <= x <= 26 and 4 <= y <= 30:
            corner = (x in (5, 26)) and (y in (4, 30))
            return None if corner else color
        return None

    pixels = bytearray()
    for y in range(size - 1, -1, -1):
        for x in range(size):
            c = pixel(x, y)
            pixels += bytes((c[2], c[1], c[0], 255)) if c else b'\x00\x00\x00\x00'
    mask = bytes(4 * size)
    bmp = struct.pack('<IiiHHIIiiII', 40, size, size * 2, 1, 32, 0, len(pixels) + len(mask), 0, 0, 0, 0)
    body = bmp + bytes(pixels) + mask
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(struct.pack('<HHH', 0, 1, 1) + struct.pack('<BBBBHHII', size, size, 0, 0, 1, 32, len(body), 22) + body)


class Listener(threading.Thread):
    """Background thread owning a hidden Win32 window for clipboard updates, global hotkey, and tray icon."""

    def __init__(self, event_queue, hotkey, icon_path, max_bytes):
        super().__init__(daemon=True)
        self.queue, self.hotkey, self.icon_path, self.limit = event_queue, hotkey, icon_path, max_bytes
        self.hwnd = None
        self.ready = threading.Event()
        self.paused = False
        self.hotkey_ok = False
        self._own_seq = None
        self._payload = None
        self._taskbar_msg = None

    def run(self):
        self._proc = WNDPROC(self._wndproc)
        instance = GetModuleHandleW(None)
        wc = WNDCLASSW(lpfnWndProc=self._proc, hInstance=instance, lpszClassName=WINDOW_CLASS)
        RegisterClassW(ctypes.byref(wc))
        self.hwnd = CreateWindowExW(0, WINDOW_CLASS, 'Clipboard History', 0, 0, 0, 0, 0, None, None, instance, None)
        self._taskbar_msg = RegisterWindowMessageW('TaskbarCreated')
        AddClipboardFormatListener(self.hwnd)
        self._register_hotkey()
        self._update_tray(0)
        self.ready.set()
        msg = w.MSG()
        while GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            TranslateMessage(ctypes.byref(msg))
            DispatchMessageW(ctypes.byref(msg))

    def write(self, formats):
        self._payload = formats
        return bool(SendMessageW(self.hwnd, WM_WRITE, 0, 0))

    def set_hotkey(self, hotkey):
        self._payload = hotkey
        return bool(SendMessageW(self.hwnd, WM_HOTKEY_SET, 0, 0))

    def stop(self):
        PostMessageW(self.hwnd, WM_EXIT, 0, 0)

    def _register_hotkey(self):
        UnregisterHotKey(self.hwnd, 1)
        try:
            mods, key = parse_hotkey(self.hotkey)
        except ValueError:
            self.hotkey_ok = False
        else:
            self.hotkey_ok = bool(RegisterHotKey(self.hwnd, 1, mods, key))
        return self.hotkey_ok

    def _update_tray(self, action):
        data = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1,
                               uFlags=0x1 | 0x2 | 0x4, uCallbackMessage=WM_TRAY)
        data.hIcon = LoadImageW(None, self.icon_path, 1, 0, 0, 0x10 | 0x40)
        data.szTip = 'Clipboard History' + (' (paused)' if self.paused else '')
        Shell_NotifyIconW(action, ctypes.byref(data))

    def _show_menu(self):
        menu = CreatePopupMenu()
        AppendMenuW(menu, 0, 1, 'Open')
        AppendMenuW(menu, 0, 2, 'Settings')
        AppendMenuW(menu, 0x8 if self.paused else 0, 3, 'Pause capture')
        AppendMenuW(menu, 0x800, 0, None)
        AppendMenuW(menu, 0, 4, 'Exit')
        pt = w.POINT()
        GetCursorPos(ctypes.byref(pt))
        SetForegroundWindow(self.hwnd)
        choice = TrackPopupMenu(menu, 0x0100 | 0x0020, pt.x, pt.y, 0, self.hwnd, None)
        DestroyMenu(menu)
        PostMessageW(self.hwnd, 0, 0, 0)
        if choice == 1:
            self.queue.put(('open', None))
        elif choice == 2:
            self.queue.put(('settings', None))
        elif choice == 3:
            self.paused = not self.paused
            self._update_tray(1)
        elif choice == 4:
            self.queue.put(('exit', None))

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_CLIPBOARDUPDATE:
                # Delay reading so multi-step writers (Office, .NET) finish populating the clipboard.
                SetTimer(hwnd, 1, READ_DELAY_MS, None)
                return 0
            if msg == WM_TIMER and wparam == 1:
                KillTimer(hwnd, 1)
                if not self.paused and GetClipboardSequenceNumber() != self._own_seq:
                    formats = read_clipboard(hwnd, self.limit)
                    if formats:
                        self.queue.put(('copy', formats))
                return 0
            if msg == WM_HOTKEY:
                self.queue.put(('hotkey', root_window(GetForegroundWindow())))
                return 0
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event == 0x0202:
                    self.queue.put(('open', None))
                elif event == 0x0205:
                    self._show_menu()
                return 0
            if msg == WM_WRITE:
                ok = _write_clipboard(hwnd, self._payload)
                self._own_seq = GetClipboardSequenceNumber()
                return int(ok)
            if msg == WM_HOTKEY_SET:
                self.hotkey = self._payload
                return int(self._register_hotkey())
            if msg == WM_OPEN:
                self.queue.put(('open', None))
                return 0
            if msg == WM_EXIT:
                self._update_tray(2)
                PostQuitMessage(0)
                return 0
            if msg == self._taskbar_msg:  # Explorer restarted and lost tray icons
                self._update_tray(0)
        except Exception:
            logging.exception('Hidden listener window error (msg %s)', msg)
        return DefWindowProcW(hwnd, msg, wparam, lparam)
