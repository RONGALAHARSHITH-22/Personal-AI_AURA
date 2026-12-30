"""Microsoft OneDrive integration (OAuth 2.0 Device Code flow + Graph sync + offline queue + DPAPI token protection)."""

import base64
import ctypes
from ctypes import wintypes
import json
import os
import platform
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

DATA_DIR = Path(os.environ.get("AURA_DATA_DIR", Path(__file__).resolve().parent / "data"))
TOKEN_FILE = DATA_DIR / "onedrive_token.bin"
QUEUE_FILE = DATA_DIR / "onedrive_queue.json"
DEAD_LETTER_FILE = DATA_DIR / "onedrive_dead_letter.json"
CONFIG_FILE = DATA_DIR / "onedrive_config.json"
MAX_SYNC_RETRIES = 3

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
DEFAULT_SCOPES = "Files.ReadWrite.AppFolder offline_access User.Read"

ONEDRIVE_FOLDERS = [
    "Memory",
    "ImportantInformation",
    "UserPreferences",
    "ProjectMemory",
    "Conversations",
    "Tasks",
    "Documents",
    "Backups",
    "Logs",
    "Configuration",
]

_LOCK = threading.RLock()
IS_WINDOWS = platform.system().lower() == "windows"


# -----------------------------------------------------------------------------
# Local Protected Token Storage (Windows DPAPI when available)
# -----------------------------------------------------------------------------
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _protect_bytes(raw: bytes) -> bytes:
    if not IS_WINDOWS:
        return base64.b64encode(raw)
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        if crypt32.CryptProtectData(ctypes.byref(blob_in), "AURA_ONEDRIVE", None, None, None, 0, ctypes.byref(blob_out)):
            out = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            kernel32.LocalFree(blob_out.pbData)
            return b"DPAPI:" + out
    except Exception:
        pass
    return base64.b64encode(raw)


def _unprotect_bytes(enc: bytes) -> bytes:
    if enc.startswith(b"DPAPI:") and IS_WINDOWS:
        payload = enc[6:]
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(payload, len(payload))
        blob_in = _DATA_BLOB(len(payload), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        if crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
            out = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            kernel32.LocalFree(blob_out.pbData)
            return out
    return base64.b64decode(enc)


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class OneDriveSyncService:
    def __init__(self) -> None:
        self._pending_device_code: Optional[Dict[str, Any]] = None
        self._last_sync_at: Optional[float] = None
        self._last_error: str = ""

    def get_config(self) -> Dict[str, Any]:
        cfg = _read_json(CONFIG_FILE, {})
        return {
            "clientId": cfg.get("clientId", ""),
            "tenantId": cfg.get("tenantId", "common"),
            "rootFolder": cfg.get("rootFolder", "Aura"),
            "autoSync": bool(cfg.get("autoSync", True)),
        }

    def save_config(self, client_id: str, tenant_id: str = "common", root_folder: str = "Aura", auto_sync: bool = True) -> Dict[str, Any]:
        cfg = {
            "clientId": client_id.strip(),
            "tenantId": (tenant_id or "common").strip(),
            "rootFolder": (root_folder or "Aura").strip().strip("/\\"),
            "autoSync": bool(auto_sync),
        }
        _write_json(CONFIG_FILE, cfg)
        return cfg

    def _load_tokens(self) -> Optional[Dict[str, Any]]:
        if not TOKEN_FILE.exists():
            return None
        try:
            raw = _unprotect_bytes(TOKEN_FILE.read_bytes())
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return None

    def _save_tokens(self, tokens: Dict[str, Any]) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tokens["saved_at"] = time.time()
        TOKEN_FILE.write_bytes(_protect_bytes(json.dumps(tokens).encode("utf-8")))

    def disconnect(self) -> Dict[str, Any]:
        if TOKEN_FILE.exists():
            TOKEN_FILE.unlink()
        self._pending_device_code = None
        return {"connected": False}

    def get_queue(self) -> List[Dict[str, Any]]:
        return _read_json(QUEUE_FILE, [])

    def get_dead_letter(self) -> List[Dict[str, Any]]:
        return _read_json(DEAD_LETTER_FILE, [])

    def enqueue_change(
        self,
        folder: str,
        filename: str,
        payload: Any,
        source: str = "memory",
        op: str = "upsert",
    ) -> Dict[str, Any]:
        """Queue an approved item locally for OneDrive sync (supports upsert and delete, works offline)."""
        with _LOCK:
            queue = self.get_queue()
            safe_folder = folder if folder in ONEDRIVE_FOLDERS else "Memory"
            safe_name = os.path.basename(filename)
            entry = {
                "id": f"sync_{int(time.time() * 1000)}_{len(queue)}",
                "folder": safe_folder,
                "filename": safe_name,
                "op": "delete" if op == "delete" else "upsert",
                "payload": payload,
                "source": source,
                "queuedAt": time.time(),
                "retries": 0,
            }
            # Replace existing queued item targeting the same folder/filename to avoid duplicates
            queue = [q for q in queue if not (q["folder"] == safe_folder and q["filename"] == safe_name)]
            queue.append(entry)
            _write_json(QUEUE_FILE, queue)
            return entry

    def get_status(self) -> Dict[str, Any]:
        cfg = self.get_config()
        tokens = self._load_tokens()
        queue = self.get_queue()
        dead_letter = self.get_dead_letter()
        connected = bool(tokens and tokens.get("access_token"))
        return {
            "configured": bool(cfg["clientId"]),
            "connected": connected,
            "clientId": cfg["clientId"],
            "tenantId": cfg["tenantId"],
            "rootFolder": cfg["rootFolder"],
            "autoSync": cfg["autoSync"],
            "folders": ONEDRIVE_FOLDERS,
            "queuedCount": len(queue),
            "deadLetterCount": len(dead_letter),
            "lastSyncAt": self._last_sync_at,
            "lastError": self._last_error,
            "pendingUserCode": self._pending_device_code.get("user_code") if self._pending_device_code else None,
            "verificationUri": self._pending_device_code.get("verification_uri") if self._pending_device_code else None,
            "tokenProtection": "Windows DPAPI" if IS_WINDOWS else "Base64 (non-Windows)",
        }

    async def start_device_auth(self) -> Dict[str, Any]:
        """Initiate Microsoft OAuth 2.0 Device Code flow (never asks for password)."""
        cfg = self.get_config()
        if not cfg["clientId"]:
            return {
                "status": "CONFIG_REQUIRED",
                "error": "Enter your Microsoft Entra / Azure App Registration Client ID first.",
            }
        url = f"https://login.microsoftonline.com/{cfg['tenantId']}/oauth2/v2.0/devicecode"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res = await client.post(url, data={"client_id": cfg["clientId"], "scope": DEFAULT_SCOPES})
                data = res.json()
                if res.status_code != 200:
                    return {"status": "ERROR", "error": data.get("error_description", "Device code request failed.")}
                self._pending_device_code = data
                return {
                    "status": "PENDING_USER_CONSENT",
                    "user_code": data.get("user_code"),
                    "verification_uri": data.get("verification_uri"),
                    "message": data.get("message"),
                    "expires_in": data.get("expires_in"),
                }
        except Exception as exc:
            return {"status": "ERROR", "error": str(exc)}

    async def poll_device_auth(self) -> Dict[str, Any]:
        """Poll Microsoft token endpoint once after user completes sign-in in browser."""
        cfg = self.get_config()
        if not self._pending_device_code:
            return {"status": "NO_PENDING_AUTH"}
        url = f"https://login.microsoftonline.com/{cfg['tenantId']}/oauth2/v2.0/token"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res = await client.post(
                    url,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "client_id": cfg["clientId"],
                        "device_code": self._pending_device_code["device_code"],
                    },
                )
                data = res.json()
                if res.status_code == 200 and "access_token" in data:
                    self._save_tokens(data)
                    self._pending_device_code = None
                    await self.ensure_folder_structure()
                    return {"status": "CONNECTED"}
                return {"status": data.get("error", "authorization_pending"), "message": data.get("error_description", "")}
        except Exception as exc:
            return {"status": "ERROR", "error": str(exc)}

    async def _get_valid_access_token(self) -> Optional[str]:
        tokens = self._load_tokens()
        if not tokens:
            return None
        expires_in = int(tokens.get("expires_in", 3600))
        saved_at = float(tokens.get("saved_at", 0))
        if time.time() < saved_at + expires_in - 120:
            return tokens.get("access_token")

        refresh_token = tokens.get("refresh_token")
        cfg = self.get_config()
        if not refresh_token or not cfg["clientId"]:
            return None
        url = f"https://login.microsoftonline.com/{cfg['tenantId']}/oauth2/v2.0/token"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res = await client.post(
                    url,
                    data={
                        "grant_type": "refresh_token",
                        "client_id": cfg["clientId"],
                        "refresh_token": refresh_token,
                        "scope": DEFAULT_SCOPES,
                    },
                )
                data = res.json()
                if res.status_code == 200 and "access_token" in data:
                    self._save_tokens(data)
                    return data["access_token"]
        except Exception as exc:
            self._last_error = str(exc)
        return None

    async def ensure_folder_structure(self) -> Dict[str, Any]:
        token = await self._get_valid_access_token()
        if not token:
            return {"status": "OFFLINE_OR_DISCONNECTED"}
        root = self.get_config()["rootFolder"]
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        created = []
        async with httpx.AsyncClient(timeout=15.0) as client:
            # Ensure the root Aura folder exists before creating child folders
            root_url = f"{GRAPH_BASE}/me/drive/root:/{root}"
            root_res = await client.get(root_url, headers=headers)
            if root_res.status_code == 404:
                create_root = await client.post(
                    f"{GRAPH_BASE}/me/drive/root/children",
                    headers=headers,
                    json={"name": root, "folder": {}, "@microsoft.graph.conflictBehavior": "replace"},
                )
                if create_root.status_code in (200, 201):
                    created.append(root)

            for folder in ONEDRIVE_FOLDERS:
                url = f"{GRAPH_BASE}/me/drive/root:/{root}/{folder}"
                res = await client.get(url, headers=headers)
                if res.status_code == 404:
                    parent_url = f"{GRAPH_BASE}/me/drive/root:/{root}:/children"
                    child_res = await client.post(
                        parent_url,
                        headers=headers,
                        json={"name": folder, "folder": {}, "@microsoft.graph.conflictBehavior": "replace"},
                    )
                    if child_res.status_code in (200, 201):
                        created.append(folder)
        return {"status": "OK", "created": created}

    async def flush_queue(self) -> Dict[str, Any]:
        """Synchronize queued offline memories/records to OneDrive/Aura/... with bounded retries and dead-letter state."""
        token = await self._get_valid_access_token()
        queue = self.get_queue()
        if not token:
            return {"status": "QUEUED_OFFLINE", "synced": 0, "remaining": len(queue), "deadLettered": 0}

        root = self.get_config()["rootFolder"]
        auth_headers = {"Authorization": f"Bearer {token}"}
        synced = 0
        dead_lettered = 0
        remaining: List[Dict[str, Any]] = []
        dead_letter = self.get_dead_letter()

        async with httpx.AsyncClient(timeout=20.0) as client:
            for item in queue:
                op = item.get("op", "upsert")
                item_url = f"{GRAPH_BASE}/me/drive/root:/{root}/{item['folder']}/{item['filename']}"
                try:
                    if op == "delete":
                        res = await client.delete(item_url, headers=auth_headers)
                        ok = res.status_code in (200, 204, 404)
                    else:
                        content = json.dumps(item["payload"], indent=2).encode("utf-8")
                        upload_headers = {**auth_headers, "Content-Type": "application/json; charset=utf-8"}
                        res = await client.put(f"{item_url}:/content", headers=upload_headers, content=content)
                        ok = res.status_code in (200, 201)

                    if ok:
                        synced += 1
                    else:
                        item["retries"] = int(item.get("retries", 0)) + 1
                        item["lastError"] = f"HTTP {res.status_code} syncing {item['filename']}"
                        self._last_error = item["lastError"]
                        if item["retries"] >= MAX_SYNC_RETRIES:
                            item["deadLetteredAt"] = time.time()
                            dead_letter.append(item)
                            dead_lettered += 1
                        else:
                            remaining.append(item)
                except Exception as exc:
                    item["retries"] = int(item.get("retries", 0)) + 1
                    item["lastError"] = str(exc)
                    self._last_error = str(exc)
                    if item["retries"] >= MAX_SYNC_RETRIES:
                        item["deadLetteredAt"] = time.time()
                        dead_letter.append(item)
                        dead_lettered += 1
                    else:
                        remaining.append(item)

        with _LOCK:
            _write_json(QUEUE_FILE, remaining)
            if dead_lettered > 0:
                _write_json(DEAD_LETTER_FILE, dead_letter[-100:])
        if synced > 0:
            self._last_sync_at = time.time()
            self._last_error = ""
        return {
            "status": "SYNCED",
            "synced": synced,
            "remaining": len(remaining),
            "deadLettered": dead_lettered,
        }


onedrive_service = OneDriveSyncService()
