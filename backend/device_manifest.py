"""Module A5: Capability Manifest derived directly from TOOL_REGISTRY (single source of truth)."""

from typing import Any, Dict, List

from device_control import TOOL_REGISTRY
import device_extended as _device_extended  # noqa: F401 - ensures extended tools are registered
import system_scanner as _system_scanner  # noqa: F401 - ensures scanner READ tools are registered
import ui_grounding as _ui_grounding  # noqa: F401 - ensures v4.1 UIA/OCR tools are registered
import doc_tools as _doc_tools  # noqa: F401 - ensures v4.3 document/data tools are registered

_DRY_RUN_TOOLS = {
    "organize_desktop_preview",
    "search_filesystem",
    "get_file_info",
    "list_startup_programs",
    "list_services",
    "get_service_status",
    "list_windows_detailed",
    "get_system_info",
    "get_network_adapters",
    "get_wifi_networks",
    "get_event_log_errors",
    "ping_host",
}


def build_capabilities() -> List[Dict[str, Any]]:
    caps: List[Dict[str, Any]] = []
    for name, meta in TOOL_REGISTRY.items():
        level = str(meta.get("permission", "READ"))
        caps.append({
            "name": name,
            "level": level,
            "description": meta.get("description", ""),
            "args_schema": meta.get("params", {}),
            "dry_run": name in _DRY_RUN_TOOLS,
            "dangerous": level == "ADMIN" or bool(meta.get("dangerous", False)),
            "risk_note": meta.get("risk_note", ""),
        })
    return caps


CAPABILITIES: List[Dict[str, Any]] = build_capabilities()


def get_capabilities_summary() -> str:
    by_level: Dict[str, List[str]] = {}
    for c in CAPABILITIES:
        by_level.setdefault(c["level"], []).append(c["name"])
    return "; ".join(f"{lvl}: {', '.join(names)}" for lvl, names in by_level.items())
