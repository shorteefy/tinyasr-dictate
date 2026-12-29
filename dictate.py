"""
TinyASR Dictate — Ultra-lightweight local dictation powered by Telegram TinyASR (4-thread WASM).
Windows (x64 & ARM64): zero pip/npm packages (pure stdlib + Win32 DLLs + Node.js).
macOS (experimental/beta): Node.js + sox/ffmpeg + pynput.
"""

import base64
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from setup_models import ensure_models

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
EXAMPLE_CONFIG_PATH = BASE_DIR / "config.example.json"

if sys.platform == "win32":
    import platform_win as plat
elif sys.platform == "darwin":
    import platform_mac as plat
else:
    raise SystemExit(
        "tinyasr-dictate currently supports Windows (verified) and macOS (experimental/beta). "
        "Linux adapters are welcome via PR!"
    )


# ---------------------------------------------------------------------------
# Preflight Checks & Config
# ---------------------------------------------------------------------------
def check_node() -> str:
    node_bin = shutil.which("node")
    if not node_bin:
        raise SystemExit(
            "Node.js was not found on your PATH.\n"
            "Install Node.js 20+ from https://nodejs.org/ and re-run."
        )
    try:
        ver = subprocess.check_output([node_bin, "-v"], text=True, timeout=5).strip()
        major = int(ver.lstrip("v").split(".")[0])
        if major < 18:
            raise SystemExit(f"Node.js {ver} is too old. Please upgrade to Node.js 20+ from https://nodejs.org/.")
    except SystemExit:
        raise
    except Exception:
        pass
    return node_bin


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        if EXAMPLE_CONFIG_PATH.exists():
            shutil.copyfile(EXAMPLE_CONFIG_PATH, CONFIG_PATH)
            print("Created config.json from config.example.json — edit it anytime to customize.", flush=True)
        else:
            raise SystemExit("Missing config.json and config.example.json.")
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# Diff Helpers for Direct Live Typing Mode
# ---------------------------------------------------------------------------
def compute_edit_diff(old_text: str, new_text: str) -> tuple[int, str]:
    limit = min(len(old_text), len(new_text))
    i = 0
    while i < limit and old_text[i] == new_text[i]:
        i += 1
    deleted = old_text[i:]
    backspaces = len(deleted.encode("utf-16-le")) // 2
    return backspaces, new_text[i:]


def sanitize_partial(text: str) -> str:
    t = text.strip()
    if t.endswith("..."):
        t = t[:-3].rstrip()
    return t


# ---------------------------------------------------------------------------
# Node TinyASR WASM Engine Client
# ---------------------------------------------------------------------------
class TinyASREngine:
    def __init__(self, node_bin: str = "node"):
        self._lock = threading.Lock()
        self._req_id = 0
        creationflags = 0x08000000 if sys.platform == "win32" else 0
        self.proc = subprocess.Popen(
            [node_bin, "--expose-gc", str(BASE_DIR / "engine.mjs")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            creationflags=creationflags,
        )
        ready_line = self.proc.stdout.readline()
        if not ready_line:
            err = self.proc.stderr.read()
            raise RuntimeError(f"TinyASR engine failed to start:\n{err}")
        self.ready_info = json.loads(ready_line)

    def _call(self, payload: dict) -> dict:
        with self._lock:
            self._req_id += 1
            payload["id"] = self._req_id
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
            resp_line = self.proc.stdout.readline()
            if not resp_line:
                raise RuntimeError("TinyASR engine exited unexpectedly")
            resp = json.loads(resp_line)
            if not resp.get("ok"):
                raise RuntimeError(resp.get("error", "TinyASR error"))
            return resp

    def file_start(self, lang: str, beam: int, context_words: str = "") -> dict:
        return self._call({"cmd": "file_start", "lang": lang, "beam": beam, "context_words": context_words})

    def file_push(self, pcm_int16: bytes) -> dict:
        return self._call({"cmd": "file_push", "pcm_b64": base64.b64encode(pcm_int16).decode("ascii")})

    def file_finish(self) -> dict:
        return self._call({"cmd": "file_finish"})

    def file_cancel(self) -> dict:
        return self._call({"cmd": "file_cancel"})

    def session_start(self, lang: str, beam: int, context_words: str = "") -> dict:
        return self._call({"cmd": "session_start", "lang": lang, "beam": beam, "context_words": context_words, "low_cpu": 1})

    def session_push(self, pcm_int16: bytes) -> dict:
        return self._call({"cmd": "session_push", "pcm_b64": base64.b64encode(pcm_int16).decode("ascii")})

    def session_finish(self) -> dict:
        return self._call({"cmd": "session_finish"})

    def session_cancel(self) -> dict:
        return self._call({"cmd": "session_cancel"})

    def transcribe(self, pcm_int16: bytes, lang: str, beam: int, context_words: str = "") -> dict:
        return self._call({
            "cmd": "transcribe",
            "lang": lang,
            "beam": beam,
            "context_words": context_words,
            "pcm_b64": base64.b64encode(pcm_int16).decode("ascii"),
        })

    def close(self) -> None:
        try:
            self.proc.stdin.write('{"cmd":"quit"}\n')
            self.proc.stdin.flush()
            self.proc.wait(timeout=1.5)
        except Exception:
            self.proc.kill()


# ---------------------------------------------------------------------------
# Optional AI Cleanup (OpenAI-compatible / Gemini / Groq / Ollama)
# ---------------------------------------------------------------------------
def cleanup_text(raw_text: str, cfg: dict) -> str:
    c = cfg.get("cleanup") or {}
    if not c.get("enabled") or not raw_text.strip():
        return raw_text
    api_key = os.environ.get(c.get("api_key_env", ""), "") or c.get("api_key", "")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = json.dumps({
        "model": c.get("model", "gemini-2.5-flash-lite"),
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": c.get("prompt", "Clean up this dictated text.")},
            {"role": "user", "content": raw_text},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(c["base_url"], data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            cleaned = data["choices"][0]["message"]["content"].strip()
            return cleaned or raw_text
    except Exception as e:
        print(f"[cleanup skipped] {e}", flush=True)
        return raw_text


# ---------------------------------------------------------------------------
# Main Controller
# ---------------------------------------------------------------------------
def main() -> None:
    node_bin = check_node()
    cfg = load_config()
    ensure_models(cfg)

    hotkey_spec = cfg.get("hotkey", "ctrl+shift+space").strip().lower()
    mode = cfg.get("mode", "toggle").strip().lower()  # "toggle" or "hold"
    cancel_spec = cfg.get("cancel_key", "escape").strip().lower()
    streaming = bool(cfg.get("streaming", True))
    live_mode = cfg.get("live_mode", "end").strip().lower()  # "end", "sentence", or "direct"
    lang = cfg.get("language", "en")
    beam = int(cfg.get("beam", 1))
    sound_cues = bool(cfg.get("sound_cues", True))
    show_pill = bool(cfg.get("show_pill", True))
    pill_style = cfg.get("pill_style", "dot").strip().lower()
    append_space = bool(cfg.get("append_trailing_space", True))
    restore_clip = bool(cfg.get("restore_clipboard", True))
    context_words = cfg.get("context_words", "")

    if sys.platform == "darwin":
        print("Note: macOS support is experimental/beta. Grant Microphone + Accessibility permissions.", flush=True)

    print("Starting TinyASR WASM engine...", flush=True)
    engine = TinyASREngine(node_bin=node_bin)
    info = engine.ready_info
    mode_label = f"live-{live_mode}" if streaming else "batch"
    print(
        f"Ready! [{info['variant']} x{info.get('threads', 1)} | {mode_label}] model={info['model']} "
        f"boot={info['boot_ms']}ms engine_ram={info['rss_mb']}MB",
        flush=True,
    )
    action_desc = "Hold" if mode == "hold" else "Tap/Click"
    print(
        f"Hotkey: {action_desc} [{hotkey_spec}] to dictate ({lang}), [{cancel_spec}] to cancel. Press Ctrl+C to quit.",
        flush=True,
    )

    hotkey_q: queue.Queue = queue.Queue()
    listener = plat.HotkeyListener(hotkey_spec, cancel_spec, hotkey_q)
    indicator = plat.StatusIndicator(show_pill, style=pill_style)
    recorder = plat.MicRecorder(sample_rate=16000)

    recording = False
    saved_clipboard: str | None = None
    chunk_q: queue.Queue | None = None
    stream_stop_evt = threading.Event()
    stream_cancel_evt = threading.Event()
    stream_thread: threading.Thread | None = None

    def stream_worker(q: queue.Queue, orig_clip: str | None):
        pasted_any = False
        active_open = ""
        buffered_parts: list[str] = []

        def apply_direct(new_open: str):
            nonlocal active_open
            if new_open == active_open:
                return
            bs, to_type = compute_edit_diff(active_open, new_open)
            plat.send_backspaces_and_unicode(bs, to_type)
            active_open = new_open

        try:
            use_file_stream = live_mode == "end"
            if use_file_stream:
                engine.file_start(lang=lang, beam=beam, context_words=context_words)
            else:
                engine.session_start(lang=lang, beam=beam, context_words=context_words)

            while True:
                if stream_cancel_evt.is_set():
                    if live_mode == "direct" and active_open:
                        apply_direct("")
                    if use_file_stream:
                        engine.file_cancel()
                    else:
                        engine.session_cancel()
                    return
                try:
                    chunk = q.get(timeout=0.05)
                except queue.Empty:
                    if stream_stop_evt.is_set():
                        break
                    continue

                buf = bytearray(chunk)
                while True:
                    try:
                        buf += q.get_nowait()
                    except queue.Empty:
                        break

                if use_file_stream:
                    res = engine.file_push(bytes(buf))
                    committed = res.get("committed", "").strip()
                    if committed and not stream_cancel_evt.is_set():
                        buffered_parts.append(committed)
                    continue

                res = engine.session_push(bytes(buf))
                committed = res.get("committed", "").strip()
                partial = sanitize_partial(res.get("partial", ""))

                if live_mode == "direct":
                    if committed and not stream_cancel_evt.is_set():
                        final_str = cleanup_text(committed, cfg) + (" " if append_space else "")
                        apply_direct(final_str)
                        active_open = ""
                        pasted_any = True
                        print(f"[live] {committed}", flush=True)
                    if partial and not stream_cancel_evt.is_set():
                        apply_direct(partial)
                        pasted_any = True
                else:
                    if committed and not stream_cancel_evt.is_set():
                        out_txt = cleanup_text(committed, cfg) + (" " if append_space else "")
                        plat.paste_now(out_txt)
                        pasted_any = True
                        print(f"[live] {committed}", flush=True)
                    if pill_style != "dot" and (res.get("has_partial") or committed):
                        indicator.show("#22c55e" if partial else "#ef4444", partial or "Listening...")

            if stream_cancel_evt.is_set():
                if live_mode == "direct" and active_open:
                    apply_direct("")
                if use_file_stream:
                    engine.file_cancel()
                else:
                    engine.session_cancel()
                return

            indicator.show("#38bdf8", "Finishing...")
            fin = engine.file_finish() if use_file_stream else engine.session_finish()
            committed = fin.get("committed", "").strip()

            if live_mode == "end":
                if committed:
                    buffered_parts.append(committed)
                full_text = " ".join(buffered_parts).strip()
                if full_text:
                    cleaned = cleanup_text(full_text, cfg)
                    plat.paste_now(cleaned + (" " if append_space else ""))
                    pasted_any = True
                    print(
                        f"[done +{fin.get('finish_ms', 0)}ms | RAM {fin.get('rss_mb', '?')}MB] {cleaned}",
                        flush=True,
                    )
                else:
                    print("[no speech detected]", flush=True)
            elif live_mode == "direct":
                if committed:
                    final_str = cleanup_text(committed, cfg) + (" " if append_space else "")
                    apply_direct(final_str)
                    active_open = ""
                    pasted_any = True
                    print(
                        f"[final +{fin.get('finish_ms', 0)}ms | RAM {fin.get('rss_mb', '?')}MB] {committed}",
                        flush=True,
                    )
                elif active_open:
                    if append_space and not active_open.endswith(" "):
                        plat.send_backspaces_and_unicode(0, " ")
                    active_open = ""
                elif not pasted_any:
                    print("[no speech detected]", flush=True)
            else:
                if committed:
                    out_txt = cleanup_text(committed, cfg) + (" " if append_space else "")
                    plat.paste_now(out_txt)
                    pasted_any = True
                    print(
                        f"[final +{fin.get('finish_ms', 0)}ms | RAM {fin.get('rss_mb', '?')}MB] {committed}",
                        flush=True,
                    )
                elif not pasted_any:
                    print("[no speech detected]", flush=True)
        except Exception as e:
            print(f"[stream error] {e}", flush=True)
        finally:
            indicator.hide()
            if live_mode != "direct" and restore_clip and pasted_any:
                plat.restore_clipboard_later(orig_clip)

    def start_recording():
        nonlocal recording, saved_clipboard, chunk_q, stream_thread
        if stream_thread is not None and stream_thread.is_alive():
            stream_thread.join(timeout=1.5)
        recording = True
        saved_clipboard = plat.get_clipboard_text() if (restore_clip and live_mode != "direct") else None
        plat.play_cue("start", sound_cues)
        indicator.show("#ef4444", "Listening...")

        if streaming:
            chunk_q = queue.Queue()
            stream_stop_evt.clear()
            stream_cancel_evt.clear()
            recorder.start(chunk_queue=chunk_q)
            stream_thread = threading.Thread(target=stream_worker, args=(chunk_q, saved_clipboard), daemon=True)
            stream_thread.start()
        else:
            recorder.start(chunk_queue=None)

    def cancel_recording():
        nonlocal recording
        if not recording:
            return
        recording = False
        stream_cancel_evt.set()
        stream_stop_evt.set()
        try:
            recorder.stop()
        except Exception:
            pass
        plat.play_cue("cancel", sound_cues)
        indicator.hide()
        print("[cancelled]", flush=True)

    def stop_and_transcribe():
        nonlocal recording
        if not recording:
            return
        recording = False
        plat.play_cue("stop", sound_cues)

        if streaming:
            recorder.stop()
            stream_stop_evt.set()
            return

        pcm = recorder.stop()
        duration = len(pcm) / 32000.0
        if duration < 0.25:
            indicator.hide()
            return
        indicator.show("#38bdf8", "Transcribing...")
        orig_clip = saved_clipboard

        def _batch_worker():
            try:
                res = engine.transcribe(pcm, lang=lang, beam=beam, context_words=context_words)
                text = res.get("text", "").strip()
                if text:
                    text = cleanup_text(text, cfg)
                    plat.paste_now(text + (" " if append_space else ""))
                    if restore_clip:
                        plat.restore_clipboard_later(orig_clip)
                    speed = round(res["audio_sec"] / (res["elapsed_ms"] / 1000.0), 1) if res["elapsed_ms"] else 0
                    print(
                        f"[{res['audio_sec']}s -> {res['elapsed_ms']}ms ({speed}x RT) | "
                        f"RAM {res['rss_mb']}MB] {text}",
                        flush=True,
                    )
                else:
                    print(f"[{duration:.1f}s -> no speech detected]", flush=True)
            except Exception as e:
                print(f"[error] {e}", flush=True)
            finally:
                indicator.hide()

        threading.Thread(target=_batch_worker, daemon=True).start()

    try:
        while True:
            try:
                ev = hotkey_q.get(timeout=0.1)
            except queue.Empty:
                continue

            if ev == "cancel":
                if recording:
                    cancel_recording()
            elif mode == "toggle":
                if ev == "down":
                    if not recording:
                        start_recording()
                    else:
                        stop_and_transcribe()
            else:  # hold
                if ev == "down" and not recording:
                    start_recording()
                elif ev == "up" and recording:
                    stop_and_transcribe()
    except KeyboardInterrupt:
        print("\nStopping TinyASR Dictate...", flush=True)
    finally:
        if recording:
            stream_cancel_evt.set()
            stream_stop_evt.set()
            try:
                recorder.stop()
            except Exception:
                pass
        listener.close()
        engine.close()


if __name__ == "__main__":
    main()
