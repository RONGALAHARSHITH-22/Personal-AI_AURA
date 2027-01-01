"""v4.2.1 Local offline STT adapter (off-loop executor, timeout, concurrency cap, WAV validation, user-consented fetch)."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Optional
import wave

from db import DATA_DIR

MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB hard cap per utterance chunk
MAX_CONCURRENT_STT = 2
INFERENCE_TIMEOUT_SECONDS = 30.0
MODELS_DIR = Path(os.environ.get("AURA_STT_MODELS_DIR", DATA_DIR / "stt_models"))
SUPPORTED_SIZES = ("tiny", "base", "small", "medium")

_LOCK = threading.RLock()
_CACHED_ENGINE: Optional[str] = None
_CACHED_MODEL: Any = None
_CACHED_SIZE: Optional[str] = None
_STT_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aura-stt")
_STT_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_STT)


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def detect_stt_engine() -> Optional[str]:
    if _has_module("faster_whisper"):
        return "faster-whisper"
    if _has_module("vosk"):
        return "vosk"
    return None


def _find_local_model_dir(engine: str, model_size: str) -> Optional[Path]:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    if engine == "faster-whisper":
        for cand in (MODELS_DIR / f"faster-whisper-{model_size}", MODELS_DIR / model_size):
            if cand.exists() and cand.is_dir():
                return cand
    elif engine == "vosk":
        for cand in sorted(MODELS_DIR.glob("vosk-model*")):
            if cand.is_dir():
                return cand
    return None


DEFAULT_SETUP_CMD = "powershell -NoProfile -ExecutionPolicy Bypass -File scripts\\setup_local_stt.ps1 -ModelSize {size}"


def _can_self_install_engine() -> bool:
    """Return True only when running outside a packaged embeddable runtime and pip is available."""
    if os.environ.get("AURA_PACKAGED", "") == "1":
        return False
    return _has_module("pip")


def get_stt_status(model_size: str = "base", selected_engine: str = "auto") -> Dict[str, Any]:
    size = model_size if model_size in SUPPORTED_SIZES else "base"
    engine = detect_stt_engine()
    engine_installed = bool(engine)
    model_dir = _find_local_model_dir(engine, size) if engine else None
    model_ready = bool(engine_installed and model_dir is not None)
    can_install = _can_self_install_engine()
    expected_path = str(MODELS_DIR / f"faster-whisper-{size}") if (engine in (None, "faster-whisper")) else str(MODELS_DIR)
    setup_cmd = DEFAULT_SETUP_CMD.format(size=size)
    hint = ""
    if not engine_installed:
        hint = (
            "Local STT engine package is not installed. Run scripts\\setup_local_stt.ps1 "
            "(or scripts\\install_deps.ps1 -IncludeLocalStt) to enable offline voice in Electron."
        )
    elif model_dir is None:
        hint = (
            f"Local STT engine '{engine}' is installed, but model '{size}' is missing in {MODELS_DIR}. "
            "Use 'Fetch model' in Settings → Voice or scripts\\fetch_stt_model.ps1."
        )
    return {
        # Explicit v4.2.2+ status contract
        "engineSelected": selected_engine or "auto",
        "engineInstalled": engine_installed,
        "engineAvailable": engine or "none",
        "modelReady": model_ready,
        "modelPath": str(model_dir) if model_dir else expected_path,
        "canInstallEngine": can_install,
        "size": size,
        "installHint": hint,
        "setupCommand": setup_cmd,
        # Backward-compatible v4.2/v4.2.1 fields
        "available": model_ready,
        "engine": engine or "none",
        "packageInstalled": engine_installed,
        "modelSize": size,
        "modelFound": bool(model_dir),
        "modelsDir": str(MODELS_DIR),
    }


def _validate_wav_bytes(wav_bytes: bytes) -> Optional[str]:
    if not wav_bytes:
        return "Audio payload is empty."
    if len(wav_bytes) > MAX_AUDIO_BYTES:
        return f"Audio chunk exceeds {MAX_AUDIO_BYTES // (1024 * 1024)} MB limit."
    if len(wav_bytes) < 44 or wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        return "Audio payload must be a valid RIFF/WAVE file."
    return None


def _load_model(engine: str, model_size: str) -> Any:
    """Single-flight lazy model loader protected by _LOCK (never double-loads)."""
    global _CACHED_ENGINE, _CACHED_MODEL, _CACHED_SIZE
    with _LOCK:
        if _CACHED_MODEL is not None and _CACHED_ENGINE == engine and _CACHED_SIZE == model_size:
            return _CACHED_MODEL
        model_dir = _find_local_model_dir(engine, model_size)
        if model_dir is None:
            raise FileNotFoundError(f"Local STT model '{model_size}' not found in {MODELS_DIR} (auto-download disabled).")
        if engine == "faster-whisper":
            from faster_whisper import WhisperModel  # type: ignore

            _CACHED_MODEL = WhisperModel(str(model_dir), device="cpu", compute_type="int8")
        elif engine == "vosk":
            from vosk import Model  # type: ignore

            _CACHED_MODEL = Model(str(model_dir))
        else:
            raise RuntimeError(f"Unsupported STT engine '{engine}'.")
        _CACHED_ENGINE = engine
        _CACHED_SIZE = model_size
        return _CACHED_MODEL


def transcribe_wav_bytes(
    wav_bytes: bytes,
    language: Optional[str] = None,
    model_size: str = "base",
    engine_fn: Optional[Callable[[bytes, Optional[str]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Transcribe mono PCM WAV bytes via local STT engine (never auto-downloads models)."""
    wav_err = _validate_wav_bytes(wav_bytes)
    if wav_err:
        return {"ok": False, "status": "INVALID", "error": wav_err, "text": "", "engine": "none"}

    t0 = time.monotonic()
    if engine_fn is not None:
        out = engine_fn(wav_bytes, language)
        dur_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "ok": bool(out.get("ok", True)),
            "text": str(out.get("text", "")).strip(),
            "language": out.get("language", language or "auto"),
            "confidence": out.get("confidence"),
            "engine": out.get("engine", "mock"),
            "model": out.get("model", model_size),
            "duration_ms": dur_ms,
        }

    size = model_size if model_size in SUPPORTED_SIZES else "base"
    engine = detect_stt_engine()
    if not engine:
        return {
            "ok": False,
            "status": "UNSUPPORTED",
            "engine": "none",
            "text": "",
            "error": "Local STT engine not installed (run scripts\\install_deps.ps1 -IncludeLocalStt).",
        }

    if _find_local_model_dir(engine, size) is None:
        return {
            "ok": False,
            "status": "NEEDS_MODEL",
            "engine": engine,
            "model": size,
            "text": "",
            "error": f"Model '{size}' is not downloaded yet. Use 'Fetch model' in Settings or scripts\\fetch_stt_model.ps1.",
        }

    lang_code = None
    if language:
        low = language.strip().lower()
        if low.startswith("te"):
            lang_code = "te"
        elif low.startswith("en"):
            lang_code = "en"

    try:
        model = _load_model(engine, size)
    except Exception as exc:
        return {"ok": False, "status": "NEEDS_MODEL", "engine": engine, "model": size, "text": "", "error": str(exc)}

    try:
        if engine == "faster-whisper":
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tf.write(wav_bytes)
                tmp_path = Path(tf.name)
            try:
                segments, info = model.transcribe(str(tmp_path), language=lang_code, vad_filter=True)
                text = " ".join(s.text.strip() for s in segments if getattr(s, "text", "").strip()).strip()
                dur_ms = round((time.monotonic() - t0) * 1000, 1)
                return {
                    "ok": True,
                    "text": text,
                    "language": getattr(info, "language", lang_code or "auto"),
                    "confidence": round(float(getattr(info, "language_probability", 0.0)), 3),
                    "engine": engine,
                    "model": size,
                    "duration_ms": dur_ms,
                }
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

        if engine == "vosk":
            from vosk import KaldiRecognizer  # type: ignore

            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                rec = KaldiRecognizer(model, wf.getframerate())
                while True:
                    data = wf.readframes(4000)
                    if not data:
                        break
                    rec.AcceptWaveform(data)
                res = json.loads(rec.FinalResult() or "{}")
            dur_ms = round((time.monotonic() - t0) * 1000, 1)
            return {
                "ok": True,
                "text": str(res.get("text", "")).strip(),
                "language": lang_code or "auto",
                "engine": engine,
                "model": size,
                "duration_ms": dur_ms,
            }
    except Exception as exc:
        return {"ok": False, "engine": engine, "model": size, "text": "", "error": str(exc)}

    return {"ok": False, "engine": engine, "text": "", "error": "Unsupported STT engine."}


async def transcribe_wav_async(
    wav_bytes: bytes,
    language: Optional[str] = None,
    model_size: str = "base",
    timeout_s: float = INFERENCE_TIMEOUT_SECONDS,
    engine_fn: Optional[Callable[[bytes, Optional[str]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run local STT off the FastAPI event loop with bounded concurrency and timeout."""
    acquired = _STT_SEMAPHORE.acquire(blocking=False)
    if not acquired:
        return {
            "ok": False,
            "status": "BUSY",
            "engine": detect_stt_engine() or "none",
            "text": "",
            "error": "STT engine is busy handling another request. Please retry.",
        }
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(_STT_EXECUTOR, transcribe_wav_bytes, wav_bytes, language, model_size, engine_fn),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "status": "TIMEOUT",
            "engine": detect_stt_engine() or "none",
            "text": "",
            "error": f"Local STT inference timed out after {int(timeout_s)}s.",
        }
    finally:
        _STT_SEMAPHORE.release()


def install_stt_engine(confirmed: bool = False) -> Dict[str, Any]:
    """Install optional faster-whisper in dev runtime only after explicit user confirmation.

    Packaged embeddable runtimes cannot safely self-install pip packages, so this returns
    structured remediation guidance with the exact PowerShell command.
    """
    if not confirmed:
        raise PermissionError("Explicit user confirmation (confirm=true) is required before installing Local STT.")
    existing = detect_stt_engine()
    if existing:
        return {
            "ok": True,
            "status": "ALREADY_INSTALLED",
            "engine": existing,
            "canInstallEngine": _can_self_install_engine(),
            "message": f"Local STT engine '{existing}' is already installed.",
        }
    setup_cmd = DEFAULT_SETUP_CMD.format(size="base")
    if not _can_self_install_engine():
        return {
            "ok": False,
            "status": "MANUAL_REQUIRED",
            "canInstallEngine": False,
            "command": setup_cmd,
            "error": (
                "This packaged runtime cannot self-install pip packages safely. "
                "Run scripts\\setup_local_stt.ps1 from PowerShell and restart AURA."
            ),
        }
    env = os.environ.copy()
    env.pop("PIP_USER", None)
    env["PIP_USER"] = "0"
    env["PIP_CONFIG_FILE"] = "NUL"
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--isolated", "--no-user", "faster-whisper>=1.0.0"],
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
        )
    except Exception as exc:
        return {
            "ok": False,
            "status": "FAILED",
            "canInstallEngine": True,
            "command": setup_cmd,
            "error": f"Failed invoking pip: {exc}",
        }
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        summary = " ".join(tail)[:300] or f"pip exited with code {proc.returncode}"
        return {
            "ok": False,
            "status": "FAILED",
            "canInstallEngine": True,
            "command": setup_cmd,
            "error": f"faster-whisper install failed: {summary}",
        }
    engine = detect_stt_engine()
    if not engine:
        return {
            "ok": False,
            "status": "FAILED",
            "canInstallEngine": True,
            "command": setup_cmd,
            "error": "Install finished, but faster_whisper is still not importable in the active runtime.",
        }
    return {
        "ok": True,
        "status": "INSTALLED",
        "engine": engine,
        "canInstallEngine": True,
        "message": f"Installed '{engine}'. Now fetch a model ('tiny', 'base', or 'small') to start offline voice.",
    }


def fetch_stt_model(model_size: str = "base", confirmed: bool = False) -> Dict[str, Any]:
    """Explicitly download a faster-whisper model into AURA_DATA_DIR/stt_models (never runs silently)."""
    if not confirmed:
        raise PermissionError("Explicit user confirmation (confirm=true) is required before downloading an STT model.")
    size = model_size if model_size in SUPPORTED_SIZES else "base"
    if not _has_module("faster_whisper"):
        return {
            "ok": False,
            "status": "UNSUPPORTED",
            "error": "faster-whisper is not installed. Run scripts\\install_deps.ps1 -IncludeLocalStt first.",
        }
    target = MODELS_DIR / f"faster-whisper-{size}"
    target.mkdir(parents=True, exist_ok=True)
    try:
        from faster_whisper.utils import download_model  # type: ignore

        path = download_model(size, output_dir=str(target))
        return {"ok": True, "status": "READY", "modelSize": size, "modelPath": str(path)}
    except Exception as exc:
        return {"ok": False, "status": "FAILED", "modelSize": size, "error": str(exc)}
