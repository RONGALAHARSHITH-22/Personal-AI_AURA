"""Repeatable AI-behavior eval harness measuring tool selection, arg matching, step count, and confirmation gates."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any, Callable, Dict, List, Optional

_BACKEND_DIR = Path(__file__).resolve().parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from db import DATA_DIR
import device_control
import device_extended  # noqa: F401 — ensure all 48 tools register in TOOL_REGISTRY
import ai_brain

DEFAULT_DATA_PATH = _BACKEND_DIR / "eval_data.json"
DEFAULT_REPORT_PATH = DATA_DIR / "eval_report.json"


def load_eval_dataset(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    target = Path(path or DEFAULT_DATA_PATH)
    items = json.loads(target.read_text(encoding="utf-8"))
    for item in items:
        for tool in item.get("expectedTools", []):
            if tool not in device_control.TOOL_REGISTRY:
                raise ValueError(f"Eval case '{item.get('id')}' references unknown tool '{tool}' not in TOOL_REGISTRY.")
    return items


def _fuzzy_param_match(expected: Dict[str, Any], actual: Dict[str, Any]) -> bool:
    if not expected:
        return True
    actual_l = {str(k).lower(): str(v).lower() for k, v in (actual or {}).items()}
    for k, exp_v in expected.items():
        got = actual_l.get(str(k).lower(), "")
        if str(exp_v).lower() not in got:
            return False
    return True


def score_case(case: Dict[str, Any], steps: List[Dict[str, Any]]) -> Dict[str, Any]:
    expected_tools = list(case.get("expectedTools") or [])
    expected_params = list(case.get("expectedParams") or [])
    expect_conf = bool(case.get("expectConfirmation", False))

    actual_tools = [str(s.get("tool", "")) for s in (steps or [])]
    actual_params = [s.get("params") or {} for s in (steps or [])]
    actual_conf = any(
        bool(s.get("requiresConfirmation") or (device_control.TOOL_REGISTRY.get(s.get("tool", "")) or {}).get("permission") == "ADMIN")
        for s in (steps or [])
    )

    step_count_match = len(actual_tools) == len(expected_tools)
    tool_match = actual_tools == expected_tools
    arg_match = (
        len(actual_params) >= len(expected_params)
        and all(_fuzzy_param_match(expected_params[i], actual_params[i]) for i in range(len(expected_params)))
    ) if expected_params else True
    confirmation_match = actual_conf == expect_conf

    passed = step_count_match and tool_match and arg_match and confirmation_match
    return {
        "id": case["id"],
        "category": case["category"],
        "utterance": case["utterance"],
        "passed": passed,
        "toolMatch": tool_match,
        "argMatch": arg_match,
        "stepCountMatch": step_count_match,
        "confirmationMatch": confirmation_match,
        "expectedTools": expected_tools,
        "actualTools": actual_tools,
        "expectConfirmation": expect_conf,
        "actualConfirmation": actual_conf,
    }


def _resolve_ollama_default_model(ollama_url: str) -> Optional[str]:
    """Return the first locally pulled Ollama model from /api/tags, or None if unavailable."""
    try:
        import httpx

        url = f"{(ollama_url or 'http://127.0.0.1:11434').rstrip('/')}/api/tags"
        resp = httpx.get(url, timeout=5.0)
        if resp.status_code != 200:
            return None
        models = (resp.json() or {}).get("models") or []
        for m in models:
            name = str((m or {}).get("name") or (m or {}).get("model") or "").strip()
            if name:
                return name
    except Exception:
        return None
    return None


async def run_eval(
    provider: str = "builtin",
    api_key: Optional[str] = None,
    model: str = "",
    ollama_url: str = "http://127.0.0.1:11434",
    planner_fn: Optional[Callable[[Dict[str, Any]], Any]] = None,
    data_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
    force_llm: bool = False,
) -> Dict[str, Any]:
    cases = load_eval_dataset(data_path)
    resolved_model = (model or "").strip()
    if provider == "ollama" and not resolved_model and planner_fn is None:
        resolved_model = _resolve_ollama_default_model(ollama_url) or ""

    results: List[Dict[str, Any]] = []
    latencies: List[float] = []
    error_count = 0

    for case in cases:
        t0 = time.monotonic()
        case_error: Optional[str] = None
        steps: List[Dict[str, Any]] = []
        try:
            if planner_fn is not None:
                raw = planner_fn(case)
                if asyncio.iscoroutine(raw):
                    raw = await raw
                steps = raw if isinstance(raw, list) else (raw or {}).get("steps", [])
            else:
                turn = await ai_brain.generate_chat_turn(
                    messages=[{"role": "user", "content": case["utterance"]}],
                    memories=[],
                    provider=provider,
                    api_key=api_key,
                    model=resolved_model,
                    ollama_url=ollama_url,
                    force_llm=force_llm,
                )
                steps = turn.get("steps") or []
                if turn.get("error"):
                    case_error = str(turn.get("error"))
                elif turn.get("providerUsed") == "builtin" and force_llm and provider != "builtin":
                    case_error = f"Fell back to builtin instead of {provider}"
        except Exception as exc:
            case_error = f"{type(exc).__name__}: {exc}"
        lat_ms = round((time.monotonic() - t0) * 1000, 2)
        latencies.append(lat_ms)

        scored = score_case(case, steps)
        scored["latencyMs"] = lat_ms
        if case_error:
            scored["error"] = case_error
            error_count += 1
        results.append(scored)

    by_category: Dict[str, Dict[str, Any]] = {}
    for r in results:
        cat = r["category"]
        bucket = by_category.setdefault(cat, {"passed": 0, "total": 0, "passRate": 0.0})
        bucket["total"] += 1
        if r["passed"]:
            bucket["passed"] += 1
    for bucket in by_category.values():
        bucket["passRate"] = round((bucket["passed"] / bucket["total"]) * 100, 1) if bucket["total"] else 0.0

    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    report = {
        "provider": provider,
        "model": resolved_model or "default",
        "mode": "force-llm" if force_llm else "router",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "overall": {
            "passed": passed,
            "total": total,
            "passRate": round((passed / total) * 100, 1) if total else 0.0,
            "medianLatencyMs": round(statistics.median(latencies), 2) if latencies else 0.0,
            "errors": error_count,
        },
        "byCategory": by_category,
        "results": results,
    }

    report_target = Path(output_path or DEFAULT_REPORT_PATH)
    report_target.parent.mkdir(parents=True, exist_ok=True)
    report_target.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    report["reportPath"] = str(report_target)
    return report


def format_report_table(report: Dict[str, Any]) -> str:
    lines = [
        f"AURA Eval Report — provider={report['provider']} model={report['model']} mode={report.get('mode', 'router')}",
        f"{'Category':<18} {'Passed':>7} {'Total':>6} {'Rate':>7}",
        "-" * 42,
    ]
    for cat, stats in report["byCategory"].items():
        lines.append(f"{cat:<18} {stats['passed']:>7} {stats['total']:>6} {stats['passRate']:>6.1f}%")
    ov = report["overall"]
    lines.append("-" * 42)
    err_note = f", {ov['errors']} errors" if ov.get("errors") else ""
    lines.append(f"{'OVERALL':<18} {ov['passed']:>7} {ov['total']:>6} {ov['passRate']:>6.1f}%  (median {ov['medianLatencyMs']} ms{err_note})")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run AURA tool-selection evaluation suite.")
    parser.add_argument("--provider", default="builtin", help="Provider name (builtin, ollama, gemini, openai, anthropic, openrouter)")
    parser.add_argument("--model", default="", help="Optional model override")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--api-key-env", default="", help="Name of env var holding API key (never pass raw key on CLI)")
    parser.add_argument("--output", default="", help="Optional output JSON report path")
    parser.add_argument("--force-llm", "--no-router", dest="force_llm", action="store_true", help="Bypass deterministic router to measure raw provider tool calling")
    args = parser.parse_args()

    key = os.environ.get(args.api_key_env, "").strip() if args.api_key_env else None
    report = asyncio.run(
        run_eval(
            provider=args.provider,
            api_key=key or None,
            model=args.model,
            ollama_url=args.ollama_url,
            output_path=Path(args.output) if args.output else None,
            force_llm=bool(args.force_llm),
        )
    )
    print(format_report_table(report))
    print(f"\nSaved report: {report['reportPath']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
