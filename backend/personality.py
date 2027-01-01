"""Personality traits and voice style presets (Calm / JARVIS / Friendly)."""

from typing import Any, Dict

from db import get_all_settings, update_settings

DEFAULT_TRAITS: Dict[str, float] = {
    "warmth": 0.7,
    "formality": 0.4,
    "humour": 0.3,
    "energy": 0.6,
    "verbosity": 0.5,
}

VOICE_STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "calm": {
        "label": "Calm",
        "traits": {"warmth": 0.75, "formality": 0.45, "humour": 0.15, "energy": 0.3, "verbosity": 0.45},
        "tts": {"voiceRate": 0.95, "voicePitch": 1.0},
        "emotion": "calm",
    },
    "jarvis": {
        "label": "JARVIS",
        "traits": {"warmth": 0.45, "formality": 0.8, "humour": 0.4, "energy": 0.55, "verbosity": 0.4},
        "tts": {"voiceRate": 1.05, "voicePitch": 0.9},
        "emotion": "focused",
    },
    "friendly": {
        "label": "Friendly",
        "traits": {"warmth": 0.85, "formality": 0.25, "humour": 0.55, "energy": 0.75, "verbosity": 0.6},
        "tts": {"voiceRate": 1.1, "voicePitch": 1.1},
        "emotion": "happy",
    },
}


def _clamp01(v: Any, fallback: float) -> float:
    try:
        return round(max(0.0, min(1.0, float(v))), 2)
    except Exception:
        return fallback


def get_personality() -> Dict[str, float]:
    stored = get_all_settings().get("personality") or {}
    return {k: _clamp01(stored.get(k), default) for k, default in DEFAULT_TRAITS.items()}


def set_personality(updates: Dict[str, Any]) -> Dict[str, float]:
    cur = get_personality()
    for k in DEFAULT_TRAITS:
        if k in updates:
            cur[k] = _clamp01(updates[k], cur[k])
    update_settings({"personality": cur})
    return cur


def apply_preset(preset_name: str) -> Dict[str, Any]:
    key = (preset_name or "").strip().lower()
    preset = VOICE_STYLE_PRESETS.get(key)
    if not preset:
        raise ValueError(f"Unknown preset '{preset_name}'. Choose one of: {', '.join(VOICE_STYLE_PRESETS)}.")
    traits = set_personality(preset["traits"])
    update_settings(preset["tts"])
    return {"preset": key, "traits": traits, "tts": preset["tts"], "emotion": preset["emotion"]}
