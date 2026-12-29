"""
Auto-downloader for Telegram TinyASR WASM binaries, Silero VAD, and language packs.
Uses only Python stdlib (urllib) — zero external dependencies.
"""

import os
import sys
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"

WASM_BASE = "https://raw.githubusercontent.com/dkaraush/tinyasr/main/web/"
HF_MODELS_BASE = "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models/"

# Official language code -> model filename mapping from TelegramMessenger/TinyASR
LANG_TO_MODEL = {
    "en": "en-ru-uk.tzf.gz",
    "ru": "en-ru-uk.tzf.gz",
    "uk": "en-ru-uk.tzf.gz",
    "es": "en-es-it-pt.tzf.gz",
    "it": "en-es-it-pt.tzf.gz",
    "pt": "en-es-it-pt.tzf.gz",
    "fr": "fr-de.tzf.gz",
    "de": "fr-de.tzf.gz",
    "hi": "hi-mr-ur.tzf.gz",
    "hi-deva": "hi-mr-ur.tzf.gz",
    "mr": "hi-mr-ur.tzf.gz",
    "mr-deva": "hi-mr-ur.tzf.gz",
    "ur": "hi-mr-ur.tzf.gz",
    "ta": "ta-te-kn-ml.tzf.gz",
    "te": "ta-te-kn-ml.tzf.gz",
    "kn": "ta-te-kn-ml.tzf.gz",
    "ml": "ta-te-kn-ml.tzf.gz",
    "gu": "gu-bn-pa-si-or-as.tzf.gz",
    "bn": "bn.tzf.gz",
    "pa": "gu-bn-pa-si-or-as.tzf.gz",
    "zh-hans": "zh.tzf.gz",
    "zh-hant": "zh.tzf.gz",
    "zh": "zh.tzf.gz",
    "ja": "ja.tzf.gz",
    "ko": "ko.tzf.gz",
    "ar": "ar.tzf.gz",
    "tr": "tr-az.tzf.gz",
    "id": "id-ms.tzf.gz",
    "ms": "id-ms.tzf.gz",
    "vi": "vi.tzf.gz",
    "pl": "pl-cs-sk.tzf.gz",
    "cs": "pl-cs-sk.tzf.gz",
    "sk": "pl-cs-sk.tzf.gz",
    "nl": "nl-sv-no-da-is-af.tzf.gz",
    "sv": "nl-sv-no-da-is-af.tzf.gz",
    "da": "nl-sv-no-da-is-af.tzf.gz",
    "fa": "fa.tzf.gz",
    "he": "he.tzf.gz",
    "th": "th-lo.tzf.gz",
    "el": "el.tzf.gz",
    "hu": "hu-fi-et.tzf.gz",
    "fi": "hu-fi-et.tzf.gz",
    "ro": "ro-sq.tzf.gz",
}


def download_file(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"Downloading {dest.name} ...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "tinyasr-dictate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last_pct = -1
            with open(tmp, "wb") as f:
                while True:
                    chunk = resp.read(131072)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if total > 0:
                        pct = int(done * 100 / total)
                        if pct >= last_pct + 10 or pct == 100:
                            mb = done / (1024 * 1024)
                            tot_mb = total / (1024 * 1024)
                            print(f"  {dest.name}: {pct}% ({mb:.1f}/{tot_mb:.1f} MB)", flush=True)
                            last_pct = pct
        os.replace(tmp, dest)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def ensure_models(cfg: dict) -> None:
    """Download TinyASR WASM binaries, Silero VAD, and configured language model if missing."""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Prebuilt WASM binaries (multi-threaded + fallback)
    for wasm_name in ("tinyasr-mt-relaxed.wasm", "tinyasr-relaxed.wasm"):
        dest = MODELS_DIR / wasm_name
        if not dest.exists() or dest.stat().st_size < 100_000:
            download_file(WASM_BASE + wasm_name, dest)

    # 2. Silero VAD
    vad_rel = cfg.get("vad_model", "models/silero_vad.onnx.gz")
    vad_path = Path(vad_rel) if Path(vad_rel).is_absolute() else BASE_DIR / vad_rel
    if not vad_path.exists() or vad_path.stat().st_size < 100_000:
        download_file(HF_MODELS_BASE + vad_path.name, vad_path)

    # 3. Language ASR model pack
    model_rel = cfg.get("model", "")
    if not model_rel:
        lang = cfg.get("language", "en").lower()
        model_file = LANG_TO_MODEL.get(lang, "en-ru-uk.tzf.gz")
        model_rel = f"models/{model_file}"
        cfg["model"] = model_rel
    model_path = Path(model_rel) if Path(model_rel).is_absolute() else BASE_DIR / model_rel
    if not model_path.exists() or model_path.stat().st_size < 1_000_000:
        download_file(HF_MODELS_BASE + model_path.name, model_path)


if __name__ == "__main__":
    import json

    cfg_path = BASE_DIR / "config.json"
    if not cfg_path.exists():
        cfg_path = BASE_DIR / "config.example.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    if len(sys.argv) > 1:
        lang_arg = sys.argv[1].lower()
        if lang_arg in LANG_TO_MODEL:
            cfg["model"] = f"models/{LANG_TO_MODEL[lang_arg]}"
        elif lang_arg.endswith(".tzf.gz"):
            cfg["model"] = f"models/{lang_arg}"
    ensure_models(cfg)
    print("All required TinyASR model files are ready.")
