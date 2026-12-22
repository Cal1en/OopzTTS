"""Windows Raw Input keyboard receiver. It observes, never intercepts input."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import os
import threading


LRESULT = C.c_ssize_t
WPARAM = C.c_size_t
LPARAM = C.c_ssize_t
WNDPROC = getattr(C, "WINFUNCTYPE", C.CFUNCTYPE)(LRESULT, W.HWND, W.UINT, WPARAM, LPARAM)


class WNDCLASSW(C.Structure):
    _fields_ = [("style", W.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", C.c_int),
                ("cbWndExtra", C.c_int), ("hInstance", W.HINSTANCE), ("hIcon", W.HICON),
                ("hCursor", W.HANDLE), ("hbrBackground", W.HBRUSH),
                ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR)]


class RAWINPUTDEVICE(C.Structure):
    _fields_ = [("usUsagePage", W.USHORT), ("usUsage", W.USHORT), ("dwFlags", W.DWORD), ("hwndTarget", W.HWND)]


class RAWINPUTHEADER(C.Structure):
    _fields_ = [("dwType", W.DWORD), ("dwSize", W.DWORD), ("hDevice", W.HANDLE), ("wParam", WPARAM)]


class RAWKEYBOARD(C.Structure):
    _fields_ = [("MakeCode", W.USHORT), ("Flags", W.USHORT), ("Reserved", W.USHORT),
                ("VKey", W.USHORT), ("Message", W.UINT), ("ExtraInformation", W.ULONG)]


class MSG(C.Structure):
    _fields_ = [("hwnd", W.HWND), ("message", W.UINT), ("wParam", WPARAM), ("lParam", LPARAM),
                ("time", W.DWORD), ("pt", W.POINT), ("lPrivate", W.DWORD)]


def decode_keyboard(make_code, flags, vkey, map_virtual=None):
    """Return (physical scan, down), None for auxiliary keys, or 'reset'."""
    if make_code == 0xFF:
        return "reset"
    if vkey >= 0xFF:
        return None
    if not make_code:
        make_code = map_virtual(vkey) if map_virtual else 0
        if not make_code:
            return None
    prefix = 0xE000 if flags & 2 else 0xE100 if flags & 4 else (make_code & 0xFF00)
    code = prefix | (make_code & 0x7F)
    if code in (0xE02A, 0xE036) or not (code & 0xFF):
        return None
    return code, not bool(flags & 1)


class RawKeyboardBackend:
    """Owns one message-only HWND and its registration on a dedicated thread."""

    def __init__(self, on_event, on_reset, on_status):
        self.on_event = on_event  # callback(device, physical_key, down)
        self.on_reset = on_reset  # callback(reason, device=None)
        self.on_status = on_status
        self._thread = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._api = None
        self._wndproc = None
        self.hwnd = None
        self.thread_id = 0
        self.last_error = None
        self.running = False

    def _load_api(self):
        api = C.WinDLL("user32", use_last_error=True)
        api.RegisterClassW.argtypes = [C.POINTER(WNDCLASSW)]
        api.RegisterClassW.restype = W.ATOM
        api.UnregisterClassW.argtypes = [W.LPCWSTR, W.HINSTANCE]
        api.UnregisterClassW.restype = W.BOOL
        api.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                                        C.c_int, C.c_int, C.c_int, C.c_int, W.HWND,
                                        W.HMENU, W.HINSTANCE, C.c_void_p]
        api.CreateWindowExW.restype = W.HWND
        api.DefWindowProcW.argtypes = [W.HWND, W.UINT, WPARAM, LPARAM]
        api.DefWindowProcW.restype = LRESULT
        api.DestroyWindow.argtypes = [W.HWND]
        api.DestroyWindow.restype = W.BOOL
        api.IsWindow.argtypes = [W.HWND]
        api.IsWindow.restype = W.BOOL
        api.GetMessageW.argtypes = [C.POINTER(MSG), W.HWND, W.UINT, W.UINT]
        api.GetMessageW.restype = C.c_int
        api.TranslateMessage.argtypes = [C.POINTER(MSG)]
        api.TranslateMessage.restype = W.BOOL
        api.DispatchMessageW.argtypes = [C.POINTER(MSG)]
        api.DispatchMessageW.restype = LRESULT
        api.PostMessageW.argtypes = [W.HWND, W.UINT, WPARAM, LPARAM]
        api.PostMessageW.restype = W.BOOL
        api.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, WPARAM, LPARAM]
        api.PostThreadMessageW.restype = W.BOOL
        api.PostQuitMessage.argtypes = [C.c_int]
        api.PostQuitMessage.restype = None
        api.RegisterRawInputDevices.argtypes = [C.POINTER(RAWINPUTDEVICE), W.UINT, W.UINT]
        api.RegisterRawInputDevices.restype = W.BOOL
        api.GetRawInputData.argtypes = [W.HANDLE, W.UINT, C.c_void_p, C.POINTER(W.UINT), W.UINT]
        api.GetRawInputData.restype = W.UINT
        api.MapVirtualKeyW.argtypes = [W.UINT, W.UINT]
        api.MapVirtualKeyW.restype = W.UINT
        kernel = C.WinDLL("kernel32", use_last_error=True)
        kernel.GetModuleHandleW.argtypes = [W.LPCWSTR]
        kernel.GetModuleHandleW.restype = W.HMODULE
        kernel.GetCurrentThreadId.argtypes = []
        kernel.GetCurrentThreadId.restype = W.DWORD
        return api, kernel

    def start(self):
        if self.running:
            return True
        if os.name != "nt":
            self.last_error = "全局快捷键目前仅支持 Windows。"
            self.on_status(self.last_error)
            return False
        if self._thread is not None and self._thread.is_alive():
            return False
        self._ready.clear()
        self._stop.clear()
        self.last_error = None
        self._thread = threading.Thread(target=self._run, name="OopzTTS raw keyboard", daemon=True)
        self._thread.start()
        if not self._ready.wait(4):
            self.last_error = "键盘监听启动超时，请重新启用快捷键。"
            self.on_status(self.last_error)
            self.close()
            return False
        return self.running

    def close(self):
        self._stop.set()
        api = self._api
        if api is not None:
            if self.hwnd:
                api.PostMessageW(self.hwnd, 0x0010, 0, 0)  # WM_CLOSE, own window only
            elif self.thread_id:
                api.PostThreadMessageW(self.thread_id, 0x0012, 0, 0)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=4)
        return not bool(thread and thread.is_alive())

    def _read_input(self, handle):
        size = W.UINT()
        api = self._api
        header_size = C.sizeof(RAWINPUTHEADER)
        if api.GetRawInputData(handle, 0x10000003, None, C.byref(size), header_size) == 0xFFFFFFFF:
            return
        if size.value < header_size + C.sizeof(RAWKEYBOARD) or size.value > 1024 * 1024:
            return
        data = (C.c_ubyte * size.value)()
        received = api.GetRawInputData(handle, 0x10000003, data, C.byref(size), header_size)
        if received == 0xFFFFFFFF or received < header_size + C.sizeof(RAWKEYBOARD):
            return
        header = RAWINPUTHEADER.from_buffer_copy(data)
        if header.dwType != 1:
            return
        keyboard = RAWKEYBOARD.from_buffer_copy(data, header_size)
        decoded = decode_keyboard(keyboard.MakeCode, keyboard.Flags, keyboard.VKey,
                                  lambda key: api.MapVirtualKeyW(key, 4))
        device = int(header.hDevice or 0)
        if decoded == "reset":
            self.on_reset("键盘按键状态已重置，请松开已按下的组合键", None)
        elif decoded is not None:
            key, down = decoded
            self.on_event(device, key, down)
            # Pause is a pulse on many keyboards, with no matching break.
            if key & 0xFF00 == 0xE100 and down:
                self.on_event(device, key, False)

    def _window_proc(self, hwnd, message, wparam, lparam):
        try:
            if message == 0x00FF:  # WM_INPUT
                if not self._stop.is_set():
                    self._read_input(lparam)
                # Foreground WM_INPUT requires DefWindowProc cleanup. Always
                # delegate, including the background INPUTSINK notification.
            elif message == 0x00FE:  # WM_INPUT_DEVICE_CHANGE
                self.on_reset("键盘设备已变化", int(lparam or 0))
            elif message == 0x0218:  # WM_POWERBROADCAST
                if wparam in (4, 7, 18):
                    self.on_reset("系统恢复后快捷键状态已重置", None)
                return 1
            elif message == 0x02B1:  # WM_WTSSESSION_CHANGE
                self.on_reset("会话切换后快捷键状态已重置", None)
            elif message == 0x0010:
                self._api.DestroyWindow(hwnd)
                return 0
            elif message == 0x0002:
                self.hwnd = None
                self._api.PostQuitMessage(0)
                return 0
        except Exception:
            # A malformed device packet must not escape a ctypes callback or
            # disrupt other applications. Never include typed input in errors.
            self.on_reset("键盘输入异常，已重置快捷键状态", None)
        return self._api.DefWindowProcW(hwnd, message, wparam, lparam)

    def _run(self):
        api = None
        instance = None
        window = None
        atom = None
        registered = False
        session_registered = False
        power_notify = None
        wts = None
        name = f"OopzTTSRawKeyboard_{os.getpid()}_{id(self):x}"
        try:
            api, kernel = self._load_api()
            self._api = api
            self.thread_id = kernel.GetCurrentThreadId()
            instance = kernel.GetModuleHandleW(None)
            self._wndproc = WNDPROC(self._window_proc)  # pin callback lifetime
            cls = WNDCLASSW()
            cls.lpfnWndProc = self._wndproc
            cls.hInstance = instance
            cls.lpszClassName = name
            atom = api.RegisterClassW(C.byref(cls))
            if not atom:
                raise C.WinError(C.get_last_error())
            window = api.CreateWindowExW(0, name, "", 0, 0, 0, 0, 0, W.HWND(-3), None, instance, None)
            if not window:
                raise C.WinError(C.get_last_error())
            self.hwnd = window
            device = RAWINPUTDEVICE(1, 6, 0x00000100 | 0x00002000, window)
            if not api.RegisterRawInputDevices(C.byref(device), 1, C.sizeof(RAWINPUTDEVICE)):
                raise C.WinError(C.get_last_error())
            registered = True
            # Explicit registrations reach a message-only window as well;
            # unlike ordinary broadcast messages, they have a target HWND.
            try:
                wts = C.WinDLL("wtsapi32", use_last_error=True)
                wts.WTSRegisterSessionNotification.argtypes = [W.HWND, W.DWORD]
                wts.WTSRegisterSessionNotification.restype = W.BOOL
                wts.WTSUnRegisterSessionNotification.argtypes = [W.HWND]
                wts.WTSUnRegisterSessionNotification.restype = W.BOOL
                session_registered = bool(wts.WTSRegisterSessionNotification(window, 0))
                api.RegisterSuspendResumeNotification.argtypes = [W.HANDLE, W.DWORD]
                api.RegisterSuspendResumeNotification.restype = W.HANDLE
                api.UnregisterSuspendResumeNotification.argtypes = [W.HANDLE]
                api.UnregisterSuspendResumeNotification.restype = W.BOOL
                power_notify = api.RegisterSuspendResumeNotification(window, 0)
            except (OSError, AttributeError):
                pass
            self.running = True
            self.on_status("键盘后台监听已就绪")
            self._ready.set()
            msg = MSG()
            while not self._stop.is_set():
                result = api.GetMessageW(C.byref(msg), None, 0, 0)
                if result == -1:
                    raise C.WinError(C.get_last_error())
                if result == 0:
                    break
                api.TranslateMessage(C.byref(msg))
                api.DispatchMessageW(C.byref(msg))
        except Exception as error:
            self.last_error = f"全局快捷键监听失败：{error}"
            self.on_status(self.last_error)
        finally:
            self.running = False
            self._ready.set()
            if api is not None:
                if registered:
                    device = RAWINPUTDEVICE(1, 6, 0x00000001, None)  # REMOVE needs a NULL target
                    api.RegisterRawInputDevices(C.byref(device), 1, C.sizeof(RAWINPUTDEVICE))
                if power_notify:
                    api.UnregisterSuspendResumeNotification(power_notify)
                if session_registered:
                    wts.WTSUnRegisterSessionNotification(window)
                if window and api.IsWindow(window):
                    api.DestroyWindow(window)
                if atom:
                    api.UnregisterClassW(name, instance)
            self.hwnd = None
            self.thread_id = 0
            self._api = None
            # The pinned callback remains alive at least until DestroyWindow
            # and UnregisterClass have completed on this owning thread.
