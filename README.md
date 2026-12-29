# TinyASR Dictate

An ultra-lightweight, 100% offline local dictation tool powered by **Telegram's TinyASR** (4-thread WebAssembly SIMD).

No Electron. No Docker. Zero `pip` or `npm` packages on Windows.

- **~190 MB active RAM** (182 MB private across 2 processes) vs ~1.1 GB+ for Electron-based cloud dictation apps
- **~33 MB INT4 model** covering 75 languages, kept permanently warm in memory with Silero VAD
- **~0.3 s finish latency** even on long 20–60s dictations (background chunked streaming via `tinyasr_file_push` on 4 WASM threads)
- **Calm, distraction-free flow:** tap hotkey (or scroll wheel click) → tiny floating red dot → speak → tap again and everything pastes cleanly at your cursor while preserving your clipboard

## Platform Support

| Platform | Status | Requirements |
|---|---|---|
| **Windows (x64 & ARM64)** | **Verified** | Python 3.10+ and Node.js 20+ (zero `pip`/`npm` installs!) |
| **macOS (Apple Silicon & Intel)** | **Experimental / Beta** *(PRs & testing welcome)* | Python 3.10+, Node.js 20+, `brew install sox` (or `ffmpeg`), `pip install pynput` |

---

## Quick Start (Windows)

1. Clone this repo:
   ```bash
   git clone https://github.com/shorteefy/tinyasr-dictate.git
   cd tinyasr-dictate
   ```
2. Run:
   ```bash
   python dictate.py
   ```
   *(Or double-click `start.bat`)*
   - On first run, it automatically creates `config.json` and downloads Telegram's prebuilt `tinyasr-mt-relaxed.wasm` (~935 KB), `silero_vad.onnx.gz` (~1.9 MB), and the English model (`en-ru-uk.tzf.gz`, ~33 MB).
3. Click into any text box and press **`Ctrl + Shift + Space`** → speak → press **`Ctrl + Shift + Space`** again to paste. Press **`Esc`** anytime to cancel.
4. **Silent background mode:** double-click `start_silent.vbs` (no console window; drop a shortcut in `Win+R` → `shell:startup` to start on login). Run `stop.bat` anytime to stop it.

---

## Quick Start (macOS — Experimental / Beta)

> **Note:** macOS support (`platform_mac.py`) has not been live-tested on macOS hardware yet. Feedback and PRs are very welcome!

1. Install mic & hotkey prerequisites:
   ```bash
   brew install sox
   pip3 install pynput
   ```
2. Run:
   ```bash
   ./start.sh
   ```
3. Grant your terminal app **Microphone**, **Accessibility**, and **Input Monitoring** permissions in **System Settings → Privacy & Security**.

---

## Configuration (`config.json`)

`config.json` is auto-created from `config.example.json` on first run (and gitignored so your personal tweaks stay local).

| Option | Default | Notes |
|---|---|---|
| `hotkey` | `"ctrl+shift+space"` | Keyboard combos (`"ctrl+shift+space"`, `"right_ctrl"`, `"f8"`, `"f9"`) or mouse buttons (`"mouse_middle"` for scroll wheel click, `"mouse_x1"`, `"mouse_x2"` on Windows). |
| `mode` | `"toggle"` | `"toggle"` (tap once to start, tap again to finish) or `"hold"` (hold while speaking). |
| `cancel_key` | `"escape"` | Cancels an active recording without pasting. |
| `live_mode` | `"end"` | `"end"` (Wispr-style: background streams while speaking, pastes everything once at stop in ~0.3 s), `"sentence"` (pastes each punctuated sentence at pauses), or `"direct"` (live word-by-word typing at cursor). |
| `language` | `"en"` | Any language code supported by your chosen model pack. |
| `model` | `"models/en-ru-uk.tzf.gz"` | Automatically downloaded from Hugging Face if missing. See below for other languages. |
| `threads` | `4` | WASM worker threads (`2` or `4` recommended). |
| `beam` | `1` | `1` (fastest greedy pass) or `4` (highest accuracy beam search). |
| `pill_style` | `"dot"` | `"dot"` (tiny 22 px floating red dot, Windows) or `"text"` (live caption pill). |
| `context_words` | `""` | Comma-separated names/jargon to bias recognition (personal dictionary). |
| `cleanup` | `enabled: false` | Optional Wispr-style AI post-processing via any OpenAI-compatible chat endpoint (Gemini Flash Lite, Groq, OpenAI, or local Ollama). |

### Switching Languages (75 Languages Available)
Set `"language"` and `"model"` in `config.json` and restart—the new model pack downloads automatically on startup. Popular packs:

- **English / Russian / Ukrainian:** `"language": "en"`, `"model": "models/en-ru-uk.tzf.gz"`
- **Hindi / Marathi / Urdu (with inline English):** `"language": "hi"`, `"model": "models/hi-mr-ur.tzf.gz"`
- **Tamil / Telugu / Kannada / Malayalam:** `"language": "ta"`, `"model": "models/ta-te-kn-ml.tzf.gz"`
- **Spanish / Italian / Portuguese:** `"language": "es"`, `"model": "models/en-es-it-pt.tzf.gz"`
- **French / German:** `"language": "fr"`, `"model": "models/fr-de.tzf.gz"`
- **Chinese / Japanese / Korean / Arabic:** `zh.tzf.gz`, `ja.tzf.gz`, `ko.tzf.gz`, `ar.tzf.gz`

Full list of 75 languages: https://huggingface.co/TelegramMessenger/TinyASR/tree/main/models

---

## Architecture

- **`engine.mjs` + `wasm_worker.mjs`** — Persistent Node.js worker running Telegram's prebuilt `tinyasr-mt-relaxed.wasm` across 4 `worker_threads` via `SharedArrayBuffer`, exposing a tiny JSON-lines RPC protocol (`file_start` / `file_push` / `file_finish` for zero-waste background streaming, plus `session_*` for live partial captions).
- **`dictate.py`** — Main controller, preflight checks, optional AI cleanup, and platform dispatcher.
- **`platform_win.py`** — Pure Win32 (`ctypes` → `winmm.dll`, `user32.dll`, `kernel32.dll`) mic capture, low-level mouse hook (`WH_MOUSE_LL` swallows middle-click cleanly), clipboard preserve/paste, Unicode `SendInput`, and focus-safe (`WS_EX_NOACTIVATE`) floating dot.
- **`platform_mac.py`** — Experimental macOS adapter (`sox`/`ffmpeg`, `pynput`, `pbcopy`/`osascript`, `afplay`).
- **`setup_models.py`** — Stdlib-only auto-downloader for WASM binaries, Silero VAD, and Hugging Face model packs.

---

## Credits & Licensing

- Wrapper code in this repository is licensed under the **MIT License** (`LICENSE`).
- Speech recognition runtime and models are downloaded directly at first run from Telegram's **TinyASR** ([dkaraush/tinyasr](https://github.com/dkaraush/tinyasr) and [TelegramMessenger/TinyASR](https://huggingface.co/TelegramMessenger/TinyASR)), which are distributed under their own license (GPL-3.0 with license exception).
