"""Multilingual engine supporting English, Indian English, Telugu, and mixed-language (code-switched) commands."""

import re
from typing import Dict, List

TELUGU_UNICODE_RE = re.compile(r"[\u0C00-\u0C7F]")

ROMANIZED_TELUGU_MARKERS = {
    "tarvatha": "then",
    "tarvata": "then",
    "tharuvaatha": "then",
    "naa": "my",
    "na": "my",
    "cheyyi": "do",
    "chey": "do",
    "cheppu": "tell",
    "chupinchu": "show",
    "ela": "how",
    "unnav": "are you",
    "unnaru": "are you",
    "samayam": "time",
    "entha": "what",
    "teeyyi": "open",
    "teruvu": "open",
    "aapu": "stop",
    "bandh": "close",
    "aapey": "stop",
    "gurthu": "remember",
    "pettu": "keep",
    "battery": "battery",
}

SUPPORTED_LANGUAGES: Dict[str, Dict[str, str]] = {
    "auto": {"label": "Auto-detect", "speechLocale": "en-IN", "dateLocale": "en-IN"},
    "en-US": {"label": "English (US)", "speechLocale": "en-US", "dateLocale": "en-US"},
    "en-IN": {"label": "English (India)", "speechLocale": "en-IN", "dateLocale": "en-IN"},
    "te-IN": {"label": "Telugu (తెలుగు)", "speechLocale": "te-IN", "dateLocale": "te-IN"},
}

PHRASES: Dict[str, Dict[str, str]] = {
    "greeting": {
        "en": "I'm doing great! What can I help you with today?",
        "te": "నేను బాగున్నాను! ఈరోజు నేను మీకు ఎలా సహాయం చేయగలను?",
    },
    "ready": {
        "en": "Hey! I'm listening.",
        "te": "చెప్పండి, నేను వింటున్నాను.",
    },
    "thanks": {
        "en": "Anytime! Let me know if you need anything else.",
        "te": "పరవాలేదు! ఇంకేదైనా కావాలంటే చెప్పండి.",
    },
    "stopped": {
        "en": "Stopped immediately.",
        "te": "వెంటనే ఆపేశాను.",
    },
    "cancelled": {
        "en": "Okay, I cancelled that action.",
        "te": "సరే, ఆ పనిని రద్దు చేశాను.",
    },
    "approval_prompt": {
        "en": "This requires {perm} permission. Should I proceed?",
        "te": "దీనికి {perm} అనుమతి అవసరం. నేను కొనసాగించనా?",
    },
    "uac_prompt": {
        "en": "This requires Windows administrator permission. Should I request Windows elevation?",
        "te": "దీనికి విండోస్ అడ్మినిస్ట్రేటర్ అనుమతి అవసరం. నేను అడగనా?",
    },
}


def detect_language(text: str, preferred: str = "auto") -> str:
    """Detect English ('en') or Telugu ('te') including romanized Telugu cues."""
    if preferred and preferred.startswith("te"):
        return "te"
    if TELUGU_UNICODE_RE.search(text or ""):
        return "te"
    tokens = set(re.findall(r"[a-zA-Z]+", (text or "").lower()))
    if len(tokens.intersection(ROMANIZED_TELUGU_MARKERS.keys())) >= 2:
        return "te"
    if preferred and preferred.startswith("en"):
        return "en"
    return "en"


def is_mixed_language(text: str) -> bool:
    t = (text or "").lower()
    has_te = bool(TELUGU_UNICODE_RE.search(t)) or any(
        re.search(rf"\b{k}\b", t) for k in ROMANIZED_TELUGU_MARKERS
    )
    has_en = bool(re.search(r"\b(open|close|check|find|create|take|battery|chrome|spotify|antigravity|project|time|folder|screenshot|run|stop|yes|no)\b", t))
    return has_te and has_en


_ACTION_VERB_LOOKAHEAD = (
    r"(?:open|launch|close|kill|check|get|show|list|take|capture|find|search|"
    r"create|make|focus|switch|minimize|increase|decrease|lower|turn|mute|unmute|"
    r"play|pause|resume|next|skip|previous|lock|run|powershell|exec|copy|set|"
    r"read|calculate|preview|organize|organise|system\s+diagnostics)\b"
)


def split_clauses(text: str) -> List[str]:
    """Split multi-step instructions across English and Telugu connectors without breaking URLs, filenames, or noun pairs."""
    raw = re.sub(r"^(hey\s+aura|hi\s+aura|ok\s+aura|okay\s+aura|aura)[,\s:]+", "", (text or "").strip(), flags=re.IGNORECASE)
    parts = re.split(
        rf"(?:\.\s+|\btarvatha\b|\btarvata\b|\btharuvaatha\b|\band then\b|\bthen\b|తర్వాత|ఆపై|\s+(?:and|&)\s+(?={_ACTION_VERB_LOOKAHEAD}))",
        raw,
        flags=re.IGNORECASE,
    )
    return [p.strip(" ,.") for p in parts if p.strip(" ,.")]


def normalize_command_clause(clause: str) -> str:
    """Map mixed Telugu/romanized action phrasing into clean intent tokens without changing user's reply language."""
    c = clause.strip()
    lower = c.lower()

    # Telugu script shortcuts
    if "క్రోమ్" in c or "chrome" in lower:
        if any(w in lower or w in c for w in ("open", "cheyyi", "teruvu", "తెరువు", "ఓపెన్")):
            return "open chrome"
    if any(w in lower for w in ("naa project", "my project")):
        if any(w in lower or w in c for w in ("open", "cheyyi", "teruvu", "తెరువు")):
            return "open antigravity"
    if "బ్యాటరీ" in c or ("battery" in lower and any(w in lower for w in ("entha", "cheppu", "check"))):
        return "check battery"
    if "స్క్రీన్ షాట్" in c or "screenshot" in lower:
        return "take a screenshot"
    if "ఆపు" in c or lower in ("aapu", "aapey", "stop"):
        return "stop"
    if re.search(r"\bopen\s+cheyyi\b", lower):
        target = re.sub(r"\b(open\s+cheyyi|cheyyi)\b", "", lower).strip()
        target = re.sub(r"^(naa|na)\s+", "", target).strip()
        if "project" in target:
            return "open antigravity"
        if target:
            return f"open {target}"
    return c


def parse_verbal_approval(text: str) -> str:
    """Return 'approve', 'deny', 'cancel', or '' from English or Telugu verbal confirmation."""
    t = (text or "").strip().lower()
    if any(w in t for w in ("yes", "yeah", "yep", "approve", "allow", "proceed", "go ahead", "ok", "okay", "sure", "avunu", "sari", "sare", "అవును", "సరే")):
        return "approve"
    if any(w in t for w in ("cancel", "stop", "abort", "aapu", "రద్దు", "ఆపు")):
        return "cancel"
    if any(w in t for w in ("no", "nope", "deny", "don't", "do not", "reject", "vaddu", "వద్దు", "కాదు")):
        return "deny"
    return ""


def get_phrase(key: str, lang: str = "en", **fmt: str) -> str:
    bucket = PHRASES.get(key, {})
    tpl = bucket.get(lang) or bucket.get("en") or ""
    return tpl.format(**fmt) if fmt else tpl
