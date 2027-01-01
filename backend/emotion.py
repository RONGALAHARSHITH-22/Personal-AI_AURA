"""Emotional state model (valence/arousal/dominance + discrete label) with bounded deltas & decay."""

import time
from typing import Any, Dict, Optional

from db import get_emotion_row, save_emotion_row

EMOTION_LABELS = (
    "neutral",
    "calm",
    "happy",
    "curious",
    "focused",
    "concerned",
    "apologetic",
    "excited",
)

LABEL_ANCHORS = {
    "neutral": (0.0, 0.35, 0.55),
    "calm": (0.25, 0.18, 0.6),
    "happy": (0.7, 0.58, 0.65),
    "curious": (0.3, 0.52, 0.5),
    "focused": (0.15, 0.5, 0.72),
    "concerned": (-0.45, 0.55, 0.4),
    "apologetic": (-0.5, 0.35, 0.3),
    "excited": (0.8, 0.85, 0.7),
}

_MAX_STEP_DELTA = 0.25


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _infer_label(v: float, a: float, d: float) -> str:
    if v <= -0.35 and d < 0.4:
        return "apologetic"
    if v <= -0.25:
        return "concerned"
    if v >= 0.55 and a >= 0.7:
        return "excited"
    if v >= 0.4:
        return "happy"
    if a <= 0.26 and v >= 0.05:
        return "calm"
    if a >= 0.48 and d >= 0.65:
        return "focused"
    if a >= 0.45 and v >= 0.1:
        return "curious"
    return "neutral"


def get_state(apply_decay: bool = True) -> Dict[str, Any]:
    row = get_emotion_row()
    if not apply_decay:
        return row
    elapsed_min = max(0.0, (time.time() - float(row.get("updated_at") or time.time())) / 60.0)
    if elapsed_min >= 0.05:
        decay = 0.98 ** elapsed_min
        v = round(float(row["valence"]) * decay, 4)
        a = round(0.35 + (float(row["arousal"]) - 0.35) * decay, 4)
        d = round(0.55 + (float(row["dominance"]) - 0.55) * decay, 4)
        lbl = _infer_label(v, a, d)
        return save_emotion_row(v, a, d, lbl)
    return row


def apply_event_delta(dv: float = 0.0, da: float = 0.0, dd: float = 0.0, label_hint: Optional[str] = None) -> Dict[str, Any]:
    cur = get_state(apply_decay=True)
    nv = _clamp(cur["valence"] + _clamp(dv, -_MAX_STEP_DELTA, _MAX_STEP_DELTA), -1.0, 1.0)
    na = _clamp(cur["arousal"] + _clamp(da, -_MAX_STEP_DELTA, _MAX_STEP_DELTA), 0.0, 1.0)
    nd = _clamp(cur["dominance"] + _clamp(dd, -_MAX_STEP_DELTA, _MAX_STEP_DELTA), 0.0, 1.0)
    lbl = label_hint if label_hint in EMOTION_LABELS else _infer_label(nv, na, nd)
    return save_emotion_row(round(nv, 4), round(na, 4), round(nd, 4), lbl)


def set_emotion_manual(
    label: Optional[str] = None,
    valence: Optional[float] = None,
    arousal: Optional[float] = None,
    dominance: Optional[float] = None,
) -> Dict[str, Any]:
    cur = get_emotion_row()
    if label in LABEL_ANCHORS and valence is None and arousal is None and dominance is None:
        v, a, d = LABEL_ANCHORS[label]
        return save_emotion_row(v, a, d, label)
    v = _clamp(valence if valence is not None else cur["valence"], -1.0, 1.0)
    a = _clamp(arousal if arousal is not None else cur["arousal"], 0.0, 1.0)
    d = _clamp(dominance if dominance is not None else cur["dominance"], 0.0, 1.0)
    lbl = label if label in EMOTION_LABELS else _infer_label(v, a, d)
    return save_emotion_row(round(v, 4), round(a, 4), round(d, 4), lbl)


def update_from_user_text(text: str) -> Dict[str, Any]:
    t = (text or "").lower()
    dv = da = dd = 0.0
    if any(w in t for w in ("thank", "awesome", "great", "nice", "love", "good job", "perfect", "bagundi")):
        dv += 0.18
        da += 0.06
    if any(w in t for w in ("error", "broken", "fail", "crash", "wrong", "stuck", "bug", "bad")):
        dv -= 0.18
        da += 0.1
        dd -= 0.08
    if any(w in t for w in ("urgent", "quick", "asap", "now", "stop", "help")):
        da += 0.14
    if "?" in t:
        da += 0.05
    if "!" in t:
        da += 0.08
    if dv == 0.0 and da == 0.0 and dd == 0.0:
        return get_state(apply_decay=True)
    return apply_event_delta(dv, da, dd)


def update_from_task_outcome(ok: bool) -> Dict[str, Any]:
    if ok:
        return apply_event_delta(0.15, 0.05, 0.05)
    return apply_event_delta(-0.2, 0.08, -0.12, label_hint="concerned")
