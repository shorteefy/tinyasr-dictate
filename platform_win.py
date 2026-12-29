"""
Windows (x64 & ARM64) platform adapter — zero external pip dependencies.
Uses only built-in Win32 DLLs (user32.dll, kernel32.dll, winmm.dll) via ctypes + stdlib tkinter.
"""

import ctypes
from ctypes import wintypes
import math
import queue
import struct
import threading
import time

# ---------------------------------------------------------------------------
# Win32 API setup (explicit 64-bit / ARM64-safe signatures)
# ---------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
winmm = ctypes.WinDLL("winmm", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t

user32.GetAsyncKeyState.argtypes = [wintypes.INT]
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, wintypes.INT]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, wintypes.INT, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, wintypes.INT]
user32.ShowWindow.restype = wintypes.BOOL

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

WH_MOUSE_LL = 14
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_QUIT = 0x0012

HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.INT, WPARAM, LPARAM)
user32.SetWindowsHookExW.argtypes = [wintypes.INT, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, wintypes.INT, WPARAM, LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, WPARAM, LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.restype = wintypes.HGLOBAL

kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

SND_ASYNC = 0x0001
SND_NODEFAULT = 0x0002
SND_MEMORY = 0x0004
winmm.PlaySoundW.argtypes = [ctypes.c_void_p, wintypes.HMODULE, wintypes.DWORD]
winmm.PlaySoundW.restype = wintypes.BOOL

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_BACK = 0x08
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_V = 0x56


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), wintypes.INT]
user32.SendInput.restype = wintypes.UINT

WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
CALLBACK_EVENT = 0x00050000
WHDR_DONE = 0x00000001


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


winmm.waveInOpen.argtypes = [
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.UINT,
    ctypes.POINTER(WAVEFORMATEX),
    ctypes.c_size_t,
    ctypes.c_size_t,
    wintypes.DWORD,
]
winmm.waveInOpen.restype = wintypes.UINT
winmm.waveInPrepareHeader.argtypes = [wintypes.HANDLE, ctypes.POINTER(WAVEHDR), wintypes.UINT]
winmm.waveInPrepareHeader.restype = wintypes.UINT
winmm.waveInUnprepareHeader.argtypes = [wintypes.HANDLE, ctypes.POINTER(WAVEHDR), wintypes.UINT]
winmm.waveInUnprepareHeader.restype = wintypes.UINT
winmm.waveInAddBuffer.argtypes = [wintypes.HANDLE, ctypes.POINTER(WAVEHDR), wintypes.UINT]
winmm.waveInAddBuffer.restype = wintypes.UINT
winmm.waveInStart.argtypes = [wintypes.HANDLE]
winmm.waveInStart.restype = wintypes.UINT
winmm.waveInStop.argtypes = [wintypes.HANDLE]
winmm.waveInStop.restype = wintypes.UINT
winmm.waveInReset.argtypes = [wintypes.HANDLE]
winmm.waveInReset.restype = wintypes.UINT
winmm.waveInClose.argtypes = [wintypes.HANDLE]
winmm.waveInClose.restype = wintypes.UINT


# ---------------------------------------------------------------------------
# Sound cues
# ---------------------------------------------------------------------------
def _make_tone_wav(freq_start: float, freq_end: float, duration_ms: int = 45, volume: float = 0.14) -> bytes:
    sr = 16000
    n = int(sr * duration_ms / 1000)
    samples = bytearray()
    for i in range(n):
        t = i / n
        freq = freq_start + (freq_end - freq_start) * t
        env = math.sin(math.pi * t)
        val = int(32767 * volume * env * math.sin(2.0 * math.pi * freq * (i / sr)))
        samples += struct.pack("<h", max(-32768, min(32767, val)))
    data_size = len(samples)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE", b"fmt ", 16, 1, 1, sr, sr * 2, 2, 16, b"data", data_size,
    )
    return header + bytes(samples)


_CUES = {
    "start": _make_tone_wav(580, 820, 42, 0.15),
    "stop": _make_tone_wav(740, 480, 42, 0.15),
    "cancel": _make_tone_wav(420, 300, 60, 0.15),
}


def play_cue(kind: str, enabled: bool) -> None:
    if not enabled:
        return
    wav_bytes = _CUES.get(kind)
    if wav_bytes:
        winmm.PlaySoundW(ctypes.c_char_p(wav_bytes), None, SND_MEMORY | SND_ASYNC | SND_NODEFAULT)


# ---------------------------------------------------------------------------
# Microphone Recorder (16 kHz, 16-bit, mono PCM)
# ---------------------------------------------------------------------------
class MicRecorder:
    def __init__(self, sample_rate: int = 16000):
        self.sample_rate = sample_rate
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._pcm = bytearray()
        self._chunk_q: queue.Queue | None = None
        self._error: str | None = None

    def start(self, chunk_queue: queue.Queue | None = None) -> None:
        self._pcm = bytearray()
        self._chunk_q = chunk_queue
        self._error = None
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._record_loop, daemon=True)
        self._thread.start()

    def stop(self) -> bytes:
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._error:
            raise RuntimeError(self._error)
        return bytes(self._pcm)

    def _emit_chunk(self, data: bytes) -> None:
        if self._chunk_q is not None:
            self._chunk_q.put(data)
        else:
            self._pcm += data

    def _record_loop(self) -> None:
        h_event = kernel32.CreateEventW(None, False, False, None)
        h_wave = wintypes.HANDLE()
        wfx = WAVEFORMATEX(
            wFormatTag=WAVE_FORMAT_PCM,
            nChannels=1,
            nSamplesPerSec=self.sample_rate,
            nAvgBytesPerSec=self.sample_rate * 2,
            nBlockAlign=2,
            wBitsPerSample=16,
            cbSize=0,
        )
        res = winmm.waveInOpen(ctypes.byref(h_wave), WAVE_MAPPER, ctypes.byref(wfx), h_event, 0, CALLBACK_EVENT)
        if res != 0:
            kernel32.CloseHandle(h_event)
            self._error = f"waveInOpen failed with code {res} (check microphone permission/device)"
            return

        num_bufs = 8
        buf_bytes = int(self.sample_rate * 2 * 0.16)
        raw_bufs = [(ctypes.c_char * buf_bytes)() for _ in range(num_bufs)]
        headers = []
        hdr_size = ctypes.sizeof(WAVEHDR)

        try:
            for b in raw_bufs:
                hdr = WAVEHDR()
                hdr.lpData = ctypes.addressof(b)
                hdr.dwBufferLength = buf_bytes
                winmm.waveInPrepareHeader(h_wave, ctypes.byref(hdr), hdr_size)
                winmm.waveInAddBuffer(h_wave, ctypes.byref(hdr), hdr_size)
                headers.append(hdr)

            winmm.waveInStart(h_wave)
            while not self._stop_evt.is_set():
                kernel32.WaitForSingleObject(h_event, 60)
                for b, hdr in zip(raw_bufs, headers):
                    if hdr.dwFlags & WHDR_DONE:
                        if hdr.dwBytesRecorded > 0:
                            self._emit_chunk(b.raw[: hdr.dwBytesRecorded])
                        if not self._stop_evt.is_set():
                            hdr.dwBytesRecorded = 0
                            hdr.dwFlags &= ~WHDR_DONE
                            winmm.waveInAddBuffer(h_wave, ctypes.byref(hdr), hdr_size)

            winmm.waveInStop(h_wave)
            winmm.waveInReset(h_wave)
            for b, hdr in zip(raw_bufs, headers):
                if hdr.dwBytesRecorded > 0 and (hdr.dwFlags & WHDR_DONE):
                    self._emit_chunk(b.raw[: hdr.dwBytesRecorded])
                    hdr.dwBytesRecorded = 0
        finally:
            for hdr in headers:
                winmm.waveInUnprepareHeader(h_wave, ctypes.byref(hdr), hdr_size)
            winmm.waveInClose(h_wave)
            kernel32.CloseHandle(h_event)


# ---------------------------------------------------------------------------
# Clipboard, Paste & Direct Unicode Typing
# ---------------------------------------------------------------------------
def wait_modifiers_released(timeout_sec: float = 0.45) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        ctrl = (user32.GetAsyncKeyState(VK_CONTROL) & 0x8000) != 0
        shift = (user32.GetAsyncKeyState(VK_SHIFT) & 0x8000) != 0
        alt = (user32.GetAsyncKeyState(VK_MENU) & 0x8000) != 0
        if not (ctrl or shift or alt):
            return
        time.sleep(0.015)


def send_backspaces_and_unicode(backspaces: int, text: str) -> None:
    clean = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    utf16_bytes = clean.encode("utf-16-le")
    code_units = [struct.unpack_from("<H", utf16_bytes, off)[0] for off in range(0, len(utf16_bytes), 2)]
    total_events = (backspaces + len(code_units)) * 2
    if total_events == 0:
        return

    wait_modifiers_released()
    inputs = (INPUT * total_events)()
    idx = 0
    for _ in range(backspaces):
        inputs[idx].type = INPUT_KEYBOARD
        inputs[idx].ki = KEYBDINPUT(wVk=VK_BACK, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
        idx += 1
        inputs[idx].type = INPUT_KEYBOARD
        inputs[idx].ki = KEYBDINPUT(wVk=VK_BACK, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        idx += 1
    for unit in code_units:
        inputs[idx].type = INPUT_KEYBOARD
        inputs[idx].ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
        idx += 1
        inputs[idx].type = INPUT_KEYBOARD
        inputs[idx].ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        idx += 1
    user32.SendInput(total_events, inputs, ctypes.sizeof(INPUT))


def get_clipboard_text() -> str | None:
    for _ in range(5):
        if user32.OpenClipboard(0):
            try:
                h_data = user32.GetClipboardData(CF_UNICODETEXT)
                if not h_data:
                    return None
                ptr = kernel32.GlobalLock(h_data)
                if not ptr:
                    return None
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(h_data)
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return None


def set_clipboard_text(text: str) -> bool:
    encoded = (text + "\0").encode("utf-16-le")
    for _ in range(5):
        if user32.OpenClipboard(0):
            try:
                user32.EmptyClipboard()
                h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
                if not h_mem:
                    return False
                ptr = kernel32.GlobalLock(h_mem)
                if not ptr:
                    kernel32.GlobalFree(h_mem)
                    return False
                ctypes.memmove(ptr, encoded, len(encoded))
                kernel32.GlobalUnlock(h_mem)
                if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                    kernel32.GlobalFree(h_mem)
                    return False
                return True
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return False


def paste_now(text: str) -> None:
    if not text:
        return
    wait_modifiers_released()
    if set_clipboard_text(text):
        time.sleep(0.03)
        inputs = (INPUT * 4)()
        inputs[0].type = INPUT_KEYBOARD
        inputs[0].ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
        inputs[1].type = INPUT_KEYBOARD
        inputs[1].ki = KEYBDINPUT(wVk=VK_V, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
        inputs[2].type = INPUT_KEYBOARD
        inputs[2].ki = KEYBDINPUT(wVk=VK_V, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        inputs[3].type = INPUT_KEYBOARD
        inputs[3].ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        user32.SendInput(4, inputs, ctypes.sizeof(INPUT))
        time.sleep(0.04)


def restore_clipboard_later(prev_text: str | None) -> None:
    if prev_text is None:
        return
    def _restore():
        time.sleep(0.35)
        set_clipboard_text(prev_text)
    threading.Thread(target=_restore, daemon=True).start()


# ---------------------------------------------------------------------------
# Unified Hotkey & Mouse Listener
# ---------------------------------------------------------------------------
MOUSE_BUTTONS = {
    "mouse_middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, 0),
    "mousemiddle": (WM_MBUTTONDOWN, WM_MBUTTONUP, 0),
    "middle_mouse": (WM_MBUTTONDOWN, WM_MBUTTONUP, 0),
    "mouse_x1": (WM_XBUTTONDOWN, WM_XBUTTONUP, 1),
    "mouse_x2": (WM_XBUTTONDOWN, WM_XBUTTONUP, 2),
}

VK_MAP = {
    "escape": 0x1B, "esc": 0x1B,
    "right_ctrl": 0xA3, "rctrl": 0xA3,
    "left_ctrl": 0xA2, "ctrl": 0x11,
    "right_alt": 0xA5, "ralt": 0xA5,
    "left_alt": 0xA4, "alt": 0x12,
    "right_shift": 0xA1, "left_shift": 0xA0, "shift": 0x10,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "cmd": 0x5B,
    "space": 0x20, "caps_lock": 0x14, "scroll_lock": 0x91, "pause": 0x13,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
    "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


def _parse_hotkey(spec: str) -> list[int]:
    codes = []
    for part in spec.lower().replace(" ", "").split("+"):
        if part in VK_MAP:
            codes.append(VK_MAP[part])
        elif len(part) == 1 and part.isalnum():
            codes.append(ord(part.upper()))
        else:
            raise ValueError(f"Unknown key '{part}' in hotkey '{spec}'")
    return codes


def _is_pressed(vk_codes: list[int]) -> bool:
    return all((user32.GetAsyncKeyState(vk) & 0x8000) != 0 for vk in vk_codes)


class HotkeyListener:
    """Emits 'down', 'up', and 'cancel' events onto an output queue."""

    def __init__(self, hotkey_spec: str, cancel_spec: str, event_queue: queue.Queue):
        self.hotkey_spec = hotkey_spec.strip().lower()
        self.cancel_spec = cancel_spec.strip().lower()
        self.event_queue = event_queue
        self._stop = threading.Event()
        self._use_mouse = self.hotkey_spec in MOUSE_BUTTONS
        self._cancel_vks = _parse_hotkey(self.cancel_spec) if self.cancel_spec else []
        self._key_vks = [] if self._use_mouse else _parse_hotkey(self.hotkey_spec)

        self._hook = None
        self._cb = None
        self._hook_tid = 0
        self._hook_ready = threading.Event()
        self._threads: list[threading.Thread] = []

        if self._use_mouse:
            t = threading.Thread(target=self._mouse_hook_loop, daemon=True)
            t.start()
            self._threads.append(t)
            self._hook_ready.wait(timeout=2.0)
            if not self._hook:
                raise RuntimeError("Failed to install Windows mouse hook")

        t_poll = threading.Thread(target=self._poll_loop, daemon=True)
        t_poll.start()
        self._threads.append(t_poll)

    def _mouse_hook_loop(self) -> None:
        down_msg, up_msg, xbtn_id = MOUSE_BUTTONS[self.hotkey_spec]
        self._hook_tid = kernel32.GetCurrentThreadId()

        def _proc(n_code, wparam, lparam):
            if n_code >= 0:
                if wparam == down_msg or wparam == up_msg:
                    matched = True
                    if xbtn_id:
                        info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        matched = ((info.mouseData >> 16) & 0xFFFF) == xbtn_id
                    if matched:
                        self.event_queue.put("down" if wparam == down_msg else "up")
                        return 1
            return user32.CallNextHookEx(self._hook, n_code, wparam, lparam)

        self._cb = HOOKPROC(_proc)
        self._hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._cb, None, 0)
        self._hook_ready.set()
        if not self._hook:
            return
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    def _poll_loop(self) -> None:
        prev_key = False
        prev_cancel = False
        while not self._stop.is_set():
            if not self._use_mouse:
                now_key = _is_pressed(self._key_vks)
                if now_key and not prev_key:
                    self.event_queue.put("down")
                elif not now_key and prev_key:
                    self.event_queue.put("up")
                prev_key = now_key
            if self._cancel_vks:
                now_cancel = _is_pressed(self._cancel_vks)
                if now_cancel and not prev_cancel:
                    self.event_queue.put("cancel")
                prev_cancel = now_cancel
            time.sleep(0.02)

    def close(self) -> None:
        self._stop.set()
        if self._hook_tid:
            user32.PostThreadMessageW(self._hook_tid, WM_QUIT, 0, 0)
        for t in self._threads:
            t.join(timeout=1.5)


# ---------------------------------------------------------------------------
# Focus-safe minimal recording dot (or optional text pill)
# ---------------------------------------------------------------------------
class StatusIndicator:
    def __init__(self, enabled: bool, style: str = "dot"):
        self.enabled = enabled
        self.style = style
        self._q: queue.Queue = queue.Queue()
        self._started = threading.Event()
        if enabled:
            threading.Thread(target=self._run_ui, daemon=True).start()
            self._started.wait(timeout=2.0)

    def show(self, dot_color: str = "#ef4444", text: str = "") -> None:
        if self.enabled:
            if len(text) > 74:
                text = "…" + text[-72:]
            self._q.put(("show", dot_color, text))

    def hide(self) -> None:
        if self.enabled:
            self._q.put(("hide", "", ""))

    def _run_ui(self) -> None:
        try:
            import tkinter as tk
        except Exception:
            self.enabled = False
            self._started.set()
            return

        root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)

        if self.style == "dot":
            key_bg = "#010101"
            root.configure(bg=key_bg)
            root.attributes("-transparentcolor", key_bg)
            canvas = tk.Canvas(root, width=22, height=22, bg=key_bg, highlightthickness=0, bd=0)
            canvas.pack()
            canvas.create_oval(1, 1, 21, 21, fill="#141418", outline="#32323d", width=1)
            dot_oval = canvas.create_oval(6, 6, 16, 16, fill="#ef4444", outline="")
            dot_lbl = None
            lbl = None
        else:
            root.configure(bg="#141418")
            root.attributes("-alpha", 0.94)
            frame = tk.Frame(root, bg="#141418", padx=14, pady=7, highlightbackground="#2e2e38", highlightthickness=1)
            frame.pack()
            dot_lbl = tk.Label(frame, text="●", fg="#ef4444", bg="#141418", font=("Segoe UI", 10, "bold"))
            dot_lbl.pack(side="left", padx=(0, 8))
            lbl = tk.Label(frame, text="Listening...", fg="#f4f4f6", bg="#141418", font=("Segoe UI", 10))
            lbl.pack(side="left")
            canvas = None
            dot_oval = None

        root.update_idletasks()
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        GWL_EXSTYLE = -20
        WS_EX_NOACTIVATE = 0x08000000
        WS_EX_TOOLWINDOW = 0x00000080
        ex_style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        user32.ShowWindow(hwnd, SW_HIDE)

        visible = False
        self._started.set()

        def position_bottom_center():
            root.update_idletasks()
            w = root.winfo_reqwidth()
            h = root.winfo_reqheight()
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            root.geometry(f"+{(sw - w) // 2}+{sh - h - 64}")

        def poll():
            nonlocal visible
            latest = None
            try:
                while True:
                    latest = self._q.get_nowait()
            except queue.Empty:
                pass
            if latest is not None:
                action, color, text = latest
                if action == "show":
                    if self.style == "dot":
                        canvas.itemconfig(dot_oval, fill=color)
                    else:
                        dot_lbl.config(fg=color)
                        lbl.config(text=text or "Listening...")
                    position_bottom_center()
                    if not visible:
                        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                        visible = True
                elif action == "hide" and visible:
                    user32.ShowWindow(hwnd, SW_HIDE)
                    visible = False
            root.after(40, poll)

        root.after(40, poll)
        root.mainloop()
