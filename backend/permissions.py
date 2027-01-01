"""Centralized dynamic permission manager (LEVEL 1 BASIC, LEVEL 2 CONTROL, LEVEL 3 ELEVATED) + legitimate Windows UAC."""

import base64
import ctypes
import platform
import subprocess
import time
import uuid
from typing import Any, Dict, List, Optional

IS_WINDOWS = platform.system().lower() == "windows"

PERMISSION_LEVELS = {
    1: "BASIC",
    2: "CONTROL",
    3: "ELEVATED",
}


class PermissionManager:
    def __init__(self) -> None:
        self._grants: Dict[str, Dict[str, Any]] = {}
        self._history: List[Dict[str, Any]] = []

    def _prune_expired(self) -> None:
        now = time.time()
        expired = [gid for gid, g in self._grants.items() if g.get("expiresAt") and g["expiresAt"] < now]
        for gid in expired:
            self._grants.pop(gid, None)

    def grant(
        self,
        tool: str,
        level: int,
        duration_seconds: int = 0,
        reason: str = "",
        scope: str = "once",
        resource: str = "",
    ) -> Dict[str, Any]:
        """Grant a temporary or single-task scoped permission. Never grants silent Level 3 elevation."""
        now = time.time()
        gid = f"perm_{uuid.uuid4().hex[:8]}"
        expires_at = (now + duration_seconds) if duration_seconds > 0 else None
        effective_scope = "once" if level >= 3 else scope
        entry = {
            "id": gid,
            "tool": tool,
            "level": level,
            "levelName": PERMISSION_LEVELS.get(level, "BASIC"),
            "scope": effective_scope,
            "resource": resource.strip().lower() if resource else "",
            "reason": reason,
            "grantedAt": now,
            "expiresAt": expires_at,
        }
        if effective_scope != "once":
            self._grants[gid] = entry
        self._history.append({**entry, "event": "granted"})
        self._history = self._history[-100:]
        return entry

    def check_grant(self, tool: str, level: int, resource: str = "") -> Optional[Dict[str, Any]]:
        """Check if a valid scoped grant covers this exact tool and optional resource (never skips Level 3 UAC)."""
        if level >= 3:
            return None
        self._prune_expired()
        req_res = (resource or "").strip().lower()
        for g in self._grants.values():
            if g["tool"] != tool or g["level"] < level:
                continue
            grant_res = g.get("resource", "")
            # If the grant is scoped to a specific resource, require an exact match
            if grant_res and req_res != grant_res:
                continue
            return g
        return None

    def revoke(self, grant_id: str) -> bool:
        removed = self._grants.pop(grant_id, None)
        if removed:
            self._history.append({**removed, "event": "revoked", "revokedAt": time.time()})
            return True
        return False

    def revoke_all(self) -> int:
        count = len(self._grants)
        now = time.time()
        for g in self._grants.values():
            self._history.append({**g, "event": "revoked_all", "revokedAt": now})
        self._grants.clear()
        return count

    def list_active(self) -> List[Dict[str, Any]]:
        self._prune_expired()
        return list(self._grants.values())

    def list_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        return list(reversed(self._history[-int(limit):]))


permission_manager = PermissionManager()


def is_process_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def encode_powershell_command(command: str) -> str:
    """Encode a PowerShell script as UTF-16LE Base64 for safe -EncodedCommand invocation."""
    return base64.b64encode((command or "").encode("utf-16le")).decode("ascii")


def build_uac_launcher_script(encoded_command: str) -> str:
    """Construct the Start-Process launcher using only safe Base64 characters (no nested quote interpolation)."""
    if not encoded_command or not all(c.isalnum() or c in "+/=" for c in encoded_command):
        raise ValueError("Invalid encoded PowerShell payload.")
    return (
        f"Start-Process -FilePath 'powershell.exe' "
        f"-ArgumentList @('-NoProfile','-EncodedCommand','{encoded_command}') "
        f"-Verb RunAs -Wait"
    )


def request_uac_command(command: str, reason: str = "") -> Dict[str, Any]:
    """Invoke a command using the legitimate Windows UAC prompt with -EncodedCommand (no string interpolation)."""
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "error": "Windows UAC elevation is only available on Windows."}
    clean_cmd = (command or "").strip()
    if not clean_cmd:
        return {"status": "INVALID", "error": "Empty command."}

    encoded = encode_powershell_command(clean_cmd)
    ps_launcher = build_uac_launcher_script(encoded)
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_launcher],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if res.returncode == 0:
            return {"status": "ELEVATED_EXECUTED", "reason": reason, "command": clean_cmd}
        return {
            "status": "UAC_CANCELLED_OR_FAILED",
            "exitCode": res.returncode,
            "error": res.stderr.strip() or "User declined UAC or command failed.",
        }
    except subprocess.TimeoutExpired:
        return {"status": "TIMEOUT", "error": "Elevated operation timed out waiting for completion."}
    except Exception as exc:
        return {"status": "FAILED", "error": str(exc)}
