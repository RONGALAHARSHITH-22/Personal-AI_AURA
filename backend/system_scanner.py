"""Read-only Windows device scanner (health, security, drivers, problems) with strict predefined fix recipes."""

import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

try:
    import psutil
except ImportError:
    psutil = None

from db import get_conn, record_audit
from device_control import ARTIFACTS_DIR, TOOL_REGISTRY
from permissions import request_uac_command

IS_WINDOWS = platform.system().lower() == "windows"
_SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}

# Fixed allowlist of validated remediation recipes (NEVER arbitrary shell or LLM commands)
FIX_RECIPES: Dict[str, Dict[str, Any]] = {
    "enable_defender_realtime": {
        "label": "Enable Defender Real-Time Protection",
        "requires_admin": True,
        "auto_fixable": True,
        "ps_uac": "Set-MpPreference -DisableRealtimeMonitoring $false",
        "reason": "Re-enable Microsoft Defender real-time protection.",
    },
    "update_defender_signatures": {
        "label": "Update Defender Signatures",
        "requires_admin": True,
        "auto_fixable": True,
        "ps_uac": "Update-MpSignature",
        "reason": "Update Microsoft Defender antivirus definitions.",
    },
    "enable_firewall_profiles": {
        "label": "Enable Windows Firewall Profiles",
        "requires_admin": True,
        "auto_fixable": True,
        "ps_uac": "Set-NetFirewallProfile -Profile Domain,Public,Private -Enabled True",
        "reason": "Turn on Windows Firewall for all network profiles.",
    },
    "scan_windows_update": {
        "label": "Open Windows Update",
        "requires_admin": False,
        "auto_fixable": True,
        "reason": "Open Windows Update settings to review and install pending updates/drivers.",
    },
    "open_device_manager": {
        "label": "Open Device Manager",
        "requires_admin": False,
        "auto_fixable": False,
        "reason": "Open Device Manager for manual review of problem/unsigned drivers.",
    },
    "clean_temp_files": {
        "label": "Clean Old Temp Files (>7 days)",
        "requires_admin": False,
        "auto_fixable": True,
        "reason": "Safely delete old temporary files from user %TEMP% directory.",
    },
    "open_battery_report": {
        "label": "Generate Battery Report",
        "requires_admin": False,
        "auto_fixable": True,
        "reason": "Generate battery health report inside ARTIFACTS_DIR.",
    },
}


def _finding_id(category: str, slug: str) -> str:
    return hashlib.sha1(f"{category}:{slug}".encode("utf-8")).hexdigest()[:12]


def _make_finding(
    category: str,
    slug: str,
    severity: str,
    title: str,
    details: str,
    evidence: str = "",
    recipe_id: Optional[str] = None,
    label: Optional[str] = None,
    requires_admin: bool = False,
    auto_fixable: bool = False,
) -> Dict[str, Any]:
    sev = severity if severity in _SEVERITY_RANK else "low"
    recipe = FIX_RECIPES.get(recipe_id) if recipe_id else None
    return {
        "id": _finding_id(category, slug),
        "category": category,
        "severity": sev,
        "title": title,
        "details": details,
        "evidence": (evidence or "")[:500],
        "proposed_action": {
            "label": label or (recipe["label"] if recipe else "Review manually"),
            "recipe_id": recipe_id if recipe else None,
            "requires_admin": bool(recipe["requires_admin"]) if recipe else bool(requires_admin),
            "auto_fixable": bool(recipe["auto_fixable"]) if recipe else bool(auto_fixable),
        },
    }


def _run_ps_json(script: str, timeout: int = 8) -> Any:
    """Execute a read-only PowerShell snippet with bounded timeout and return parsed JSON or None."""
    if not IS_WINDOWS:
        return None
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (res.stdout or "").strip()
        if res.returncode != 0 or not out:
            return None
        return json.loads(out)
    except Exception:
        return None


def scan_system_health(ps_runner: Callable[[str], Any] = _run_ps_json) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    if psutil:
        try:
            mem = psutil.virtual_memory()
            if mem.percent >= 88:
                findings.append(_make_finding(
                    "health", "high_ram", "medium",
                    f"High memory usage ({mem.percent:.0f}%)",
                    "System RAM is nearly full, which may slow down multitasking.",
                    f"Used {mem.used // (1024**2)} MB / {mem.total // (1024**2)} MB",
                    recipe_id="clean_temp_files",
                ))
        except Exception:
            pass
        try:
            for part in psutil.disk_partitions(all=False):
                try:
                    usage = psutil.disk_usage(part.mountpoint)
                except Exception:
                    continue
                free_gb = usage.free / (1024 ** 3)
                free_pct = 100.0 - usage.percent
                if free_pct < 10.0 or free_gb < 5.0:
                    sev = "high" if free_gb < 2.0 else "medium"
                    findings.append(_make_finding(
                        "health", f"low_disk_{part.device}", sev,
                        f"Low disk space on {part.device} ({free_gb:.1f} GB free)",
                        f"Drive {part.device} has only {free_pct:.1f}% free space remaining.",
                        f"{part.device} free={free_gb:.2f}GB ({free_pct:.1f}%)",
                        recipe_id="clean_temp_files",
                    ))
        except Exception:
            pass

    # Physical disk health (read-only)
    disks = ps_runner("Get-PhysicalDisk | Select-Object FriendlyName,HealthStatus,OperationalStatus | ConvertTo-Json -Compress")
    if isinstance(disks, dict):
        disks = [disks]
    if isinstance(disks, list):
        for d in disks:
            status = str(d.get("HealthStatus", "Healthy"))
            if status.lower() not in ("healthy", ""):
                name = str(d.get("FriendlyName", "Disk"))
                findings.append(_make_finding(
                    "health", f"disk_health_{name}", "critical",
                    f"Disk health warning: {name}",
                    f"Physical disk reported HealthStatus='{status}'. Back up important data immediately.",
                    json.dumps(d)[:300],
                    recipe_id=None,
                    auto_fixable=False,
                    label="Back up & inspect drive",
                ))

    # Optional battery report hint (only on laptops with battery)
    if psutil and getattr(psutil, "sensors_battery", None):
        try:
            bat = psutil.sensors_battery()
            if bat is not None and bat.percent is not None and bat.percent < 20 and not bat.power_plugged:
                findings.append(_make_finding(
                    "health", "low_battery", "low",
                    f"Low battery ({bat.percent:.0f}%)",
                    "Connect your charger soon or generate a battery health report.",
                    f"percent={bat.percent} plugged={bat.power_plugged}",
                    recipe_id="open_battery_report",
                ))
        except Exception:
            pass

    return findings


def scan_security_posture(ps_runner: Callable[[str], Any] = _run_ps_json) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []

    mp = ps_runner("Get-MpComputerStatus | Select-Object RealTimeProtectionEnabled,AntivirusSignatureAge | ConvertTo-Json -Compress")
    if isinstance(mp, dict):
        if mp.get("RealTimeProtectionEnabled") is False:
            findings.append(_make_finding(
                "security", "defender_disabled", "critical",
                "Microsoft Defender Real-Time Protection is OFF",
                "Your PC is missing real-time malware protection.",
                "RealTimeProtectionEnabled=False",
                recipe_id="enable_defender_realtime",
            ))
        sig_age = mp.get("AntivirusSignatureAge")
        if isinstance(sig_age, (int, float)) and sig_age > 7:
            findings.append(_make_finding(
                "security", "defender_stale_sigs", "medium",
                f"Defender signatures are {int(sig_age)} days old",
                "Updating antivirus definitions improves protection against new threats.",
                f"AntivirusSignatureAge={int(sig_age)}",
                recipe_id="update_defender_signatures",
            ))

    fw = ps_runner("Get-NetFirewallProfile | Select-Object Name,Enabled | ConvertTo-Json -Compress")
    if isinstance(fw, dict):
        fw = [fw]
    if isinstance(fw, list):
        disabled = [str(p.get("Name")) for p in fw if p.get("Enabled") is False or str(p.get("Enabled")).lower() == "false"]
        if disabled:
            findings.append(_make_finding(
                "security", "firewall_disabled", "high",
                f"Windows Firewall disabled ({', '.join(disabled)})",
                "One or more Windows Firewall profiles are turned off.",
                f"disabled_profiles={disabled}",
                recipe_id="enable_firewall_profiles",
            ))

    sb = ps_runner("try { @{SecureBoot=(Confirm-SecureBootUEFI)} | ConvertTo-Json -Compress } catch { '' }")
    if isinstance(sb, dict) and sb.get("SecureBoot") is False:
        findings.append(_make_finding(
            "security", "secure_boot_off", "medium",
            "Secure Boot is disabled",
            "UEFI Secure Boot helps block unsigned boot-level malware. Enable it in BIOS/UEFI firmware settings.",
            "Confirm-SecureBootUEFI=False",
            recipe_id=None,
            auto_fixable=False,
            label="Enable in BIOS/UEFI",
        ))

    uac = ps_runner("try { Get-ItemPropertyValue 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System' -Name EnableLUA | ConvertTo-Json -Compress } catch { '' }")
    if uac == 0 or uac == "0":
        findings.append(_make_finding(
            "security", "uac_disabled", "high",
            "User Account Control (UAC) is disabled",
            "Disabling UAC allows apps to make system changes silently. Re-enable it in Windows Security settings.",
            "EnableLUA=0",
            recipe_id=None,
            auto_fixable=False,
            label="Review UAC settings",
        ))

    # Bounded summary of externally exposed listening ports (excluding loopback)
    if psutil:
        try:
            exposed = sorted({
                c.laddr.port
                for c in psutil.net_connections(kind="inet")
                if c.status == "LISTEN" and c.laddr and c.laddr.ip not in ("127.0.0.1", "::1")
            })[:15]
            risky = [p for p in exposed if p in (21, 23, 445, 3389, 5900)]
            if risky:
                findings.append(_make_finding(
                    "security", "risky_ports", "medium",
                    f"Sensitive listening ports detected: {risky}",
                    "Verify whether remote-access or file-sharing services on these ports are intentionally enabled.",
                    f"ports={risky}",
                    recipe_id="enable_firewall_profiles",
                ))
        except Exception:
            pass

    return findings


def scan_drivers(ps_runner: Callable[[str], Any] = _run_ps_json) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    devs = ps_runner("Get-PnpDevice -Status Error,Unknown | Select-Object -First 15 FriendlyName,Class,Status | ConvertTo-Json -Compress")
    if isinstance(devs, dict):
        devs = [devs]
    if isinstance(devs, list) and devs:
        names = ", ".join(str(d.get("FriendlyName") or d.get("Class") or "Device") for d in devs[:5])
        findings.append(_make_finding(
            "driver", "pnp_problem_devices", "medium",
            f"{len(devs)} device(s) reporting driver errors",
            f"Devices: {names}. Review in Device Manager or Windows Update. AURA never downloads third-party drivers.",
            json.dumps(devs[:5])[:400],
            recipe_id="open_device_manager",
            auto_fixable=False,
            label="Open Device Manager",
        ))

    unsigned = ps_runner("Get-CimInstance Win32_PnPSignedDriver | Where-Object { $_.IsSigned -eq $false -and $_.DeviceName } | Select-Object -First 10 DeviceName,DriverVersion | ConvertTo-Json -Compress")
    if isinstance(unsigned, dict):
        unsigned = [unsigned]
    if isinstance(unsigned, list) and unsigned:
        names = ", ".join(str(d.get("DeviceName")) for d in unsigned[:5])
        findings.append(_make_finding(
            "driver", "unsigned_drivers", "medium",
            f"{len(unsigned)} unsigned driver(s) found",
            f"Unsigned drivers: {names}. Check Windows Update or official vendor support.",
            json.dumps(unsigned[:5])[:400],
            recipe_id="scan_windows_update",
            auto_fixable=False,
            label="Open Windows Update",
        ))
    return findings


def scan_system_problems(ps_runner: Callable[[str], Any] = _run_ps_json) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    evts = ps_runner(
        "try { Get-WinEvent -FilterHashtable @{LogName='System';Level=1,2;StartTime=(Get-Date).AddHours(-24)} -MaxEvents 10 "
        "| Select-Object TimeCreated,ProviderName,Id,Message | ConvertTo-Json -Compress } catch { '' }"
    )
    if isinstance(evts, dict):
        evts = [evts]
    if isinstance(evts, list) and evts:
        providers = sorted({str(e.get("ProviderName", "System")) for e in evts})[:5]
        findings.append(_make_finding(
            "performance", "event_log_errors_24h", "medium" if len(evts) >= 5 else "low",
            f"{len(evts)} System error event(s) in the last 24h",
            f"Top sources: {', '.join(providers)}.",
            str((evts[0].get("Message") or ""))[:280],
            recipe_id="scan_windows_update",
            auto_fixable=False,
        ))
    return findings


def _get_active_dismissals() -> Dict[str, float]:
    now = time.time()
    rows = get_conn().execute(
        "SELECT finding_id, snooze_until FROM finding_dismissals WHERE snooze_until > ?", (now,)
    ).fetchall()
    return {str(r["finding_id"]): float(r["snooze_until"]) for r in rows}


def run_full_scan(
    categories: Optional[List[str]] = None,
    ps_runner: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    runner = ps_runner or _run_ps_json
    cats = [c.lower() for c in (categories or ["health", "security", "driver", "performance"])]
    all_findings: List[Dict[str, Any]] = []
    if "health" in cats:
        all_findings.extend(scan_system_health(runner))
    if "security" in cats:
        all_findings.extend(scan_security_posture(runner))
    if "driver" in cats or "drivers" in cats:
        all_findings.extend(scan_drivers(runner))
    if "performance" in cats or "problems" in cats:
        all_findings.extend(scan_system_problems(runner))

    dismissed = _get_active_dismissals()
    for f in all_findings:
        f["snoozedUntil"] = dismissed.get(f["id"])
        f["dismissed"] = f["id"] in dismissed

    counts = {"low": 0, "medium": 0, "high": 0, "critical": 0}
    for f in all_findings:
        if not f["dismissed"]:
            counts[f["severity"]] = counts.get(f["severity"], 0) + 1

    scan_id = f"scan_{uuid.uuid4().hex[:10]}"
    now = time.time()
    summary = {"total": len(all_findings), "active": sum(counts.values()), "bySeverity": counts}

    conn = get_conn()
    conn.execute(
        "INSERT INTO system_scans (id, categories_json, findings_json, summary_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (scan_id, json.dumps(cats), json.dumps(all_findings), json.dumps(summary), now),
    )
    conn.commit()
    record_audit("device_scan", "READ", {"categories": cats}, True, "completed", summary)
    return {"scan_id": scan_id, "created_at": now, "categories": cats, "summary": summary, "findings": all_findings}


def get_latest_scan() -> Optional[Dict[str, Any]]:
    row = get_conn().execute("SELECT * FROM system_scans ORDER BY created_at DESC LIMIT 1").fetchone()
    if not row:
        return None
    findings = json.loads(row["findings_json"] or "[]")
    dismissed = _get_active_dismissals()
    for f in findings:
        f["snoozedUntil"] = dismissed.get(f["id"])
        f["dismissed"] = f["id"] in dismissed
    return {
        "scan_id": row["id"],
        "created_at": row["created_at"],
        "categories": json.loads(row["categories_json"] or "[]"),
        "summary": json.loads(row["summary_json"] or "{}"),
        "findings": findings,
    }


def dismiss_finding(finding_id: str, snooze_hours: float = 24.0, reason: str = "") -> Dict[str, Any]:
    now = time.time()
    hours = max(0.1, min(720.0, float(snooze_hours or 24.0)))
    until = now + hours * 3600.0
    conn = get_conn()
    conn.execute(
        "INSERT INTO finding_dismissals (finding_id, snooze_until, reason, dismissed_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(finding_id) DO UPDATE SET snooze_until=excluded.snooze_until, reason=excluded.reason, dismissed_at=excluded.dismissed_at",
        (str(finding_id), until, (reason or "")[:200], now),
    )
    conn.commit()
    record_audit("finding_dismiss", "READ", {"finding_id": finding_id, "snooze_hours": hours}, True, "snoozed", {"snooze_until": until})
    return {"finding_id": finding_id, "snoozed": True, "snooze_until": until}


def execute_fix_recipe(recipe_id: str, finding_id: str, confirmed: bool = False) -> Dict[str, Any]:
    """Execute ONLY predefined allowlisted remediation recipes; never arbitrary commands."""
    recipe = FIX_RECIPES.get(recipe_id)
    if not recipe:
        raise ValueError(f"Unknown or disallowed recipe_id '{recipe_id}'.")
    if recipe["requires_admin"] and not confirmed:
        raise PermissionError(f"Recipe '{recipe_id}' requires explicit user confirmation.")

    if recipe_id in ("enable_defender_realtime", "update_defender_signatures", "enable_firewall_profiles"):
        res = request_uac_command(recipe["ps_uac"], recipe["reason"])
        record_audit("finding_fix", "ADMIN", {"finding_id": finding_id, "recipe_id": recipe_id}, confirmed, str(res.get("status", "ok")).lower(), res)
        return {"status": res.get("status", "OK"), "recipe_id": recipe_id, "result": res}

    if recipe_id == "scan_windows_update":
        if IS_WINDOWS:
            subprocess.Popen(["cmd", "/c", "start", "", "ms-settings:windowsupdate"], shell=False)
        res = {"status": "OPENED", "target": "ms-settings:windowsupdate"}
        record_audit("finding_fix", "CONTROL", {"finding_id": finding_id, "recipe_id": recipe_id}, confirmed, "completed", res)
        return {"status": "OK", "recipe_id": recipe_id, "result": res}

    if recipe_id == "open_device_manager":
        if IS_WINDOWS:
            subprocess.Popen(["mmc.exe", "devmgmt.msc"], shell=False)
        res = {"status": "OPENED", "target": "devmgmt.msc"}
        record_audit("finding_fix", "CONTROL", {"finding_id": finding_id, "recipe_id": recipe_id}, confirmed, "completed", res)
        return {"status": "OK", "recipe_id": recipe_id, "result": res}

    if recipe_id == "clean_temp_files":
        cutoff = time.time() - (7 * 86400)
        removed = 0
        tmp_dir = Path(tempfile.gettempdir())
        for p in list(tmp_dir.glob("*"))[:500]:
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except Exception:
                continue
        res = {"status": "CLEANED", "removedFiles": removed}
        record_audit("finding_fix", "CONTROL", {"finding_id": finding_id, "recipe_id": recipe_id}, confirmed, "completed", res)
        return {"status": "OK", "recipe_id": recipe_id, "result": res}

    if recipe_id == "open_battery_report":
        ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
        out = ARTIFACTS_DIR / "battery.html"
        if IS_WINDOWS:
            subprocess.run(["powercfg", "/batteryreport", "/output", str(out)], capture_output=True, timeout=15)
        res = {"status": "GENERATED" if out.exists() else "UNSUPPORTED", "path": str(out)}
        record_audit("finding_fix", "CONTROL", {"finding_id": finding_id, "recipe_id": recipe_id}, confirmed, "completed", res)
        return {"status": "OK", "recipe_id": recipe_id, "result": res}

    raise ValueError(f"Unhandled recipe_id '{recipe_id}'.")


# Register 5 READ-level scanner tools in TOOL_REGISTRY (exposed to Gemini / Ollama schemas)
SCANNER_TOOLS: Dict[str, Dict[str, Any]] = {
    "scan_system_health": {"description": "Read-only scan of disk space, physical disk health, RAM, and battery.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only diagnostics."},
    "scan_security_posture": {"description": "Read-only scan of Defender, firewall, Secure Boot, UAC, and risky ports.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only security audit."},
    "scan_drivers": {"description": "Read-only scan of problem PnP devices and unsigned drivers.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only driver check."},
    "scan_system_problems": {"description": "Read-only scan of recent critical/error Windows System events (24h).", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only event log check."},
    "run_full_device_scan": {"description": "Run full read-only health, security, driver, and problems scan.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only full device audit."},
}

TOOL_REGISTRY.update(SCANNER_TOOLS)
