"""
macOS platform adapter (EXPERIMENTAL / BETA — community feedback & PRs welcome).

Requirements on macOS:
  - Node.js 20+ and Python 3.10+
  - Mic capture: `sox` (`brew install sox`) OR `ffmpeg` (`brew install ffmpeg`)
  - Global hotkey / mouse button: `pip install pynput`
  - Permissions: grant your terminal app Microphone + Accessibility (+ Input Monitoring) in System Settings.
"""

import queue
import shutil
import subprocess
import threading
import time

# ---------------------------------------------------------------------------
# Sound cues (built-in macOS afplay system sounds, non-blocking)
# ---------------------------------------------------------------------------
_MAC_SOUNDS = {
    "start": "/System/Library/Sounds/Tink.aiff",
    "stop": "/System/Library/Sounds/Pop.aiff",
    "cancel": "/System/Library/Sounds/Basso.aiff",
}


def play_cue(kind: str, enabled: bool) -> None:
    if not enabled:
        return
    path = _MAC_SOUNDS.get(kind)
    if path and shutil.which("afplay"):
        subprocess.Popen(["afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------------------
# Microphone Recorder (16 kHz, 16-bit, mono PCM via sox `rec` or `ffmpeg`)
# ---------------------------------------------------------------------------
class MicRecorder:
    def __init__(self, sample_rate: int = 16000):
        self.sample_rate = sample_rate
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._pcm = bytearray()
        self._chunk_q: queue.Queue | None = None
        self._stop_evt = threading.Event()
        self._error: str | None = None

    def _build_cmd(self) -> list[str]:
        if shutil.which("rec"):  # from `brew install sox`
            return [
                "rec", "-q", "-t", "raw",
                "-r", str(self.sample_rate),
                "-c", "1", "-b", "16", "-e", "signed-integer", "-",
            ]
        if shutil.which("ffmpeg"):
            return [
                "ffmpeg", "-nostdin", "-loglevel", "quiet",
                "-f", "avfoundation", "-i", ":default",
                "-ar", str(self.sample_rate), "-ac", "1",
                "-f", "s16le", "pipe:1",
            ]
        raise RuntimeError(
            "macOS mic capture requires `sox` (`brew install sox`) or `ffmpeg` (`brew install ffmpeg`)."
        )

    def start(self, chunk_queue: queue.Queue | None = None) -> None:
        self._pcm = bytearray()
        self._chunk_q = chunk_queue
        self._error = None
        self._stop_evt.clear()
        cmd = self._build_cmd()
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def _read_loop(self) -> None:
        chunk_bytes = int(self.sample_rate * 2 * 0.16)  # 160 ms
        try:
            assert self._proc is not None and self._proc.stdout is not None
            while not self._stop_evt.is_set():
                data = self._proc.stdout.read(chunk_bytes)
                if not data:
                    break
                if self._chunk_q is not None:
                    self._chunk_q.put(data)
                else:
                    self._pcm += data
        except Exception as e:
            self._error = str(e)

    def stop(self) -> bytes:
        self._stop_evt.set()
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                self._proc.kill()
            self._proc = None
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        if self._error:
            raise RuntimeError(self._error)
        return bytes(self._pcm)


# ---------------------------------------------------------------------------
# Clipboard + Paste at Cursor (pbcopy / pbpaste + AppleScript Cmd+V)
# ---------------------------------------------------------------------------
def get_clipboard_text() -> str | None:
    try:
        return subprocess.check_output(["pbpaste"], text=True, timeout=1.5)
    except Exception:
        return None


def set_clipboard_text(text: str) -> bool:
    try:
        subprocess.run(["pbcopy"], input=text, text=True, check=True, timeout=1.5)
        return True
    except Exception:
        return False


def paste_now(text: str) -> None:
    if not text:
        return
    if set_clipboard_text(text):
        time.sleep(0.04)
        subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to keystroke "v" using command down'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        time.sleep(0.04)


def restore_clipboard_later(prev_text: str | None) -> None:
    if prev_text is None:
        return
    def _restore():
        time.sleep(0.35)
        set_clipboard_text(prev_text)
    threading.Thread(target=_restore, daemon=True).start()


def send_backspaces_and_unicode(backspaces: int, text: str) -> None:
    """Fallback direct typing on macOS using pynput if live_mode='direct' is selected."""
    try:
        from pynput.keyboard import Controller, Key
    except ImportError:
        paste_now(text)
        return
    kb = Controller()
    for _ in range(backspaces):
        kb.tap(Key.backspace)
    clean = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    if clean:
        kb.type(clean)


# ---------------------------------------------------------------------------
# Global Hotkey / Mouse Listener via pynput
# ---------------------------------------------------------------------------
class HotkeyListener:
    def __init__(self, hotkey_spec: str, cancel_spec: str, event_queue: queue.Queue):
        try:
            from pynput import keyboard, mouse
        except ImportError as e:
            raise RuntimeError(
                "macOS global hotkeys require pynput. Install it with: pip install pynput"
            ) from e

        self.hotkey_spec = hotkey_spec.strip().lower()
        self.cancel_spec = cancel_spec.strip().lower()
        self.event_queue = event_queue
        self._listeners = []

        # Mouse button listener (middle click)
        if self.hotkey_spec in ("mouse_middle", "mousemiddle", "middle_mouse"):
            def on_click(_x, _y, button, pressed):
                if button == mouse.Button.middle:
                    self.event_queue.put("down" if pressed else "up")

            ml = mouse.Listener(on_click=on_click)
            ml.start()
            self._listeners.append(ml)

            if self.cancel_spec in ("escape", "esc"):
                def on_key_press(key):
                    if key == keyboard.Key.esc:
                        self.event_queue.put("cancel")

                kl = keyboard.Listener(on_press=on_key_press)
                kl.start()
                self._listeners.append(kl)
            return

        # Keyboard combo listener
        key_aliases = {
            "ctrl": {keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r},
            "right_ctrl": {keyboard.Key.ctrl_r},
            "left_ctrl": {keyboard.Key.ctrl_l},
            "shift": {keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r},
            "alt": {keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r},
            "option": {keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r},
            "right_alt": {keyboard.Key.alt_r},
            "cmd": {keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r},
            "win": {keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r},
            "space": {keyboard.Key.space},
            "f8": {keyboard.Key.f8},
            "f9": {keyboard.Key.f9},
            "f10": {keyboard.Key.f10},
        }
        required_groups = []
        for part in self.hotkey_spec.replace(" ", "").split("+"):
            if part in key_aliases:
                required_groups.append(key_aliases[part])
            elif len(part) == 1:
                required_groups.append({keyboard.KeyCode.from_char(part.lower())})
            else:
                raise ValueError(f"Unsupported macOS hotkey part: '{part}'")

        pressed_keys = set()
        combo_active = False

        def is_combo_down() -> bool:
            return all(any(k in pressed_keys for k in group) for group in required_groups)

        def on_press(key):
            nonlocal combo_active
            if key == keyboard.Key.esc and self.cancel_spec in ("escape", "esc"):
                self.event_queue.put("cancel")
                return
            pressed_keys.add(key)
            if not combo_active and is_combo_down():
                combo_active = True
                self.event_queue.put("down")

        def on_release(key):
            nonlocal combo_active
            pressed_keys.discard(key)
            if combo_active and not is_combo_down():
                combo_active = False
                self.event_queue.put("up")

        kl = keyboard.Listener(on_press=on_press, on_release=on_release)
        kl.start()
        self._listeners.append(kl)

    def close(self) -> None:
        for listener in self._listeners:
            try:
                listener.stop()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Lightweight status indicator on macOS (terminal log fallback; keeps focus safe)
# ---------------------------------------------------------------------------
class StatusIndicator:
    """Minimal console-safe indicator on macOS (avoids Tkinter main-thread crash on Cocoa)."""

    def __init__(self, enabled: bool, style: str = "dot"):
        self.enabled = enabled
        self.style = style
        self._last_state = ""

    def show(self, dot_color: str = "#ef4444", text: str = "") -> None:
        if not self.enabled:
            return
        state = f"{dot_color}:{text}"
        if state != self._last_state:
            self._last_state = state
            label = text or ("Listening..." if dot_color == "#ef4444" else "Finishing...")
            print(f"● {label}", flush=True)

    def hide(self) -> None:
        self._last_state = ""
