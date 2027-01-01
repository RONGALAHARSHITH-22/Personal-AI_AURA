"""v4.3 Bounded local document & data extraction tools (stdlib + optional pypdf/python-docx/openpyxl)."""

import csv
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
import zipfile

from db import DATA_DIR
from device_control import ARTIFACTS_DIR, TOOL_REGISTRY

MAX_DOC_BYTES = 25 * 1024 * 1024  # 25 MB hard cap
MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024  # 2 MB cap per file during content search
MAX_PDF_PAGES = 50
MAX_TABLE_ROWS = 200
IGNORE_DIRS = {"node_modules", ".git", "__pycache__", "dist", "release"}


def _allowed_roots() -> List[Path]:
    home = Path.home()
    roots = [
        ARTIFACTS_DIR.resolve(),
        DATA_DIR.resolve(),
        Path(tempfile.gettempdir()).resolve(),
        (home / "Desktop").resolve(),
        (home / "Documents").resolve(),
        (home / "Downloads").resolve(),
    ]
    return roots


def safe_resolve_path(raw_path: str) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    """Validate path against allowed roots and reject parent-traversal escapes."""
    text = (raw_path or "").strip()
    if not text:
        return None, {"status": "INVALID", "error": "File path is required."}
    # Reject explicit traversal targeting system directories before resolution
    normalized_raw = text.replace("/", "\\")
    if "..\\" in normalized_raw and any(s in normalized_raw.lower() for s in ("windows", "system32", "program files")):
        return None, {"status": "BLOCKED", "error": "Path traversal outside allowed folders is blocked."}
    try:
        p = Path(text).expanduser().resolve()
    except Exception:
        return None, {"status": "INVALID", "error": "Invalid file path."}
    if not any(p == r or str(p).startswith(str(r) + os.sep) for r in _allowed_roots()):
        return None, {
            "status": "BLOCKED",
            "error": f"Path '{p}' is outside allowed folders (Desktop, Documents, Downloads, ARTIFACTS_DIR, DATA_DIR).",
        }
    return p, None


def _has_mod(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _check_file_size(p: Path, max_bytes: Optional[int] = None) -> Optional[Dict[str, Any]]:
    cap = MAX_DOC_BYTES if max_bytes is None else max_bytes
    if not p.exists() or not p.is_file():
        return {"status": "NOT_FOUND", "error": f"File '{p.name}' not found."}
    size = p.stat().st_size
    if size > cap:
        return {"status": "INVALID", "error": f"File exceeds {cap // (1024 * 1024)} MB safety limit ({size} bytes)."}
    return None


def extract_text_from_file(path: str, max_chars: int = 20000) -> Dict[str, Any]:
    """Extract bounded plain text from TXT/MD/JSON/LOG/CSV (stdlib) or PDF/DOCX/XLSX (optional libs)."""
    p, err = safe_resolve_path(path)
    if err:
        return err
    sz_err = _check_file_size(p)
    if sz_err:
        return sz_err

    cap = max(200, min(50000, int(max_chars or 20000)))
    ext = p.suffix.lower()

    try:
        if ext in (".txt", ".md", ".log", ".json", ".py", ".js", ".yml", ".yaml", ".ini", ".xml", ".html"):
            text = p.read_text(encoding="utf-8", errors="replace")
            return {"status": "OK", "path": str(p), "format": ext.lstrip("."), "text": text[:cap], "truncated": len(text) > cap}

        if ext == ".csv":
            rows: List[str] = []
            with p.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.reader(fh)
                for idx, row in enumerate(reader):
                    if idx >= MAX_TABLE_ROWS:
                        break
                    rows.append(" | ".join(str(c) for c in row))
            text = "\n".join(rows)
            return {"status": "OK", "path": str(p), "format": "csv", "text": text[:cap], "truncated": len(text) > cap}

        if ext == ".pdf":
            if not _has_mod("pypdf"):
                return {
                    "status": "UNSUPPORTED",
                    "error": "Optional dependency 'pypdf' is not installed. Run: pip install pypdf",
                }
            import pypdf  # type: ignore

            reader = pypdf.PdfReader(str(p))
            chunks = []
            for page in reader.pages[:MAX_PDF_PAGES]:
                chunks.append((page.extract_text() or "").strip())
            text = "\n\n".join(c for c in chunks if c)
            return {"status": "OK", "path": str(p), "format": "pdf", "pagesRead": min(len(reader.pages), MAX_PDF_PAGES), "text": text[:cap], "truncated": len(text) > cap or len(reader.pages) > MAX_PDF_PAGES}

        if ext == ".docx":
            if not _has_mod("docx"):
                return {
                    "status": "UNSUPPORTED",
                    "error": "Optional dependency 'python-docx' is not installed. Run: pip install python-docx",
                }
            import docx  # type: ignore

            d = docx.Document(str(p))
            text = "\n".join(par.text for par in d.paragraphs if par.text)
            return {"status": "OK", "path": str(p), "format": "docx", "text": text[:cap], "truncated": len(text) > cap}

        if ext in (".xlsx", ".xlsm"):
            if not _has_mod("openpyxl"):
                return {
                    "status": "UNSUPPORTED",
                    "error": "Optional dependency 'openpyxl' is not installed. Run: pip install openpyxl",
                }
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
            try:
                lines: List[str] = []
                for name in wb.sheetnames[:3]:
                    ws = wb[name]
                    lines.append(f"## Sheet: {name}")
                    for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                        if r_idx >= MAX_TABLE_ROWS:
                            break
                        lines.append(" | ".join("" if v is None else str(v) for v in row))
                text = "\n".join(lines)
                return {"status": "OK", "path": str(p), "format": "xlsx", "sheets": wb.sheetnames[:3], "text": text[:cap], "truncated": len(text) > cap}
            finally:
                wb.close()

        return {"status": "UNSUPPORTED", "error": f"Unsupported file format '{ext or 'none'}'."}
    except Exception as exc:
        return {"status": "FAILED", "error": str(exc)}


def summarize_or_query_file(path: str, question: str = "Summarize the key points.") -> Dict[str, Any]:
    """Extract bounded text and return source-grounded preview/answer metadata."""
    ext = extract_text_from_file(path, max_chars=8000)
    if ext.get("status") != "OK":
        return ext
    text = ext.get("text", "")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    q_terms = [w.lower() for w in re.findall(r"[a-zA-Z0-9]{3,}", question or "")][:6]
    matched = [ln for ln in lines if any(t in ln.lower() for t in q_terms)][:6] if q_terms else []
    summary_lines = matched if matched else lines[:6]
    return {
        "status": "OK",
        "path": ext["path"],
        "format": ext.get("format"),
        "question": question,
        "answer": "\n".join(summary_lines)[:2000] if summary_lines else "(File is empty.)",
        "truncated": bool(ext.get("truncated")),
    }


def read_table_data(path: str, sheet: Optional[str] = None, max_rows: int = MAX_TABLE_ROWS) -> Dict[str, Any]:
    """Return structured headers and bounded rows for CSV (stdlib) or XLSX (optional openpyxl)."""
    p, err = safe_resolve_path(path)
    if err:
        return err
    sz_err = _check_file_size(p)
    if sz_err:
        return sz_err
    cap = max(1, min(500, int(max_rows or MAX_TABLE_ROWS)))
    ext = p.suffix.lower()

    if ext == ".csv":
        headers: List[str] = []
        rows: List[List[str]] = []
        with p.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh)
            for idx, r in enumerate(reader):
                if idx == 0:
                    headers = [str(c) for c in r]
                elif idx <= cap:
                    rows.append([str(c) for c in r])
                else:
                    return {"status": "OK", "path": str(p), "headers": headers, "rows": rows, "rowCount": len(rows), "truncated": True}
        return {"status": "OK", "path": str(p), "headers": headers, "rows": rows, "rowCount": len(rows), "truncated": False}

    if ext in (".xlsx", ".xlsm"):
        if not _has_mod("openpyxl"):
            return {"status": "UNSUPPORTED", "error": "Optional dependency 'openpyxl' is not installed. Run: pip install openpyxl"}
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
        try:
            ws_name = sheet if (sheet and sheet in wb.sheetnames) else wb.sheetnames[0]
            ws = wb[ws_name]
            headers = []
            rows = []
            truncated = False
            for idx, r in enumerate(ws.iter_rows(values_only=True)):
                vals = ["" if v is None else str(v) for v in r]
                if idx == 0:
                    headers = vals
                elif idx <= cap:
                    rows.append(vals)
                else:
                    truncated = True
                    break
            return {"status": "OK", "path": str(p), "sheet": ws_name, "headers": headers, "rows": rows, "rowCount": len(rows), "truncated": truncated}
        finally:
            wb.close()

    return {"status": "UNSUPPORTED", "error": f"Table reader supports .csv and .xlsx (got '{ext}')."}


def ocr_image(path: str) -> Dict[str, Any]:
    """Validate image path and run local Windows WinRT OCR (never uploads image to cloud)."""
    p, err = safe_resolve_path(path)
    if err:
        return err
    sz_err = _check_file_size(p)
    if sz_err:
        return sz_err
    if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".bmp", ".webp"):
        return {"status": "UNSUPPORTED", "error": f"Unsupported image format '{p.suffix}'."}
    try:
        import ui_grounding

        script = r"""
try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
  $null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
  $null = [Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]
  $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
  function Await($op, $t) { $asTaskGeneric.MakeGenericMethod($t).Invoke($null, @($op)).GetAwaiter().GetResult() }
  $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
  if (-not $engine) { Write-Output '{"unsupported":true,"error":"No Windows OCR language pack available."}'; exit 0 }
  $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:AURA_IMG)) ([Windows.Storage.StorageFile])
  $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
  @{ text = [string]$result.Text } | ConvertTo-Json -Compress
} catch {
  @{ unsupported = $true; error = $_.Exception.Message } | ConvertTo-Json -Compress
}
"""
        rc, out, stderr = ui_grounding._run_ps_env(script, {"AURA_IMG": str(p)}, timeout=15)
        if rc != 0 or not out:
            return {"status": "UNSUPPORTED", "error": stderr or "Windows OCR unavailable."}
        parsed = json.loads(out)
        if parsed.get("unsupported"):
            return {"status": "UNSUPPORTED", "error": parsed.get("error", "Windows OCR unavailable.")}
        return {"status": "OK", "path": str(p), "text": str(parsed.get("text", ""))}
    except Exception as exc:
        return {"status": "UNSUPPORTED", "error": str(exc)}


def extract_archive_listing(path: str, max_entries: int = 200) -> Dict[str, Any]:
    """List ZIP archive contents safely without extracting any files."""
    p, err = safe_resolve_path(path)
    if err:
        return err
    sz_err = _check_file_size(p)
    if sz_err:
        return sz_err
    if p.suffix.lower() != ".zip":
        return {"status": "UNSUPPORTED", "error": "Archive listing currently supports .zip files only."}
    cap = max(1, min(500, int(max_entries or 200)))
    try:
        with zipfile.ZipFile(str(p), "r") as zf:
            infos = zf.infolist()
            entries = [
                {"name": i.filename[:240], "size": i.file_size, "compressedSize": i.compress_size}
                for i in infos[:cap]
            ]
            return {"status": "OK", "path": str(p), "totalEntries": len(infos), "truncated": len(infos) > cap, "entries": entries}
    except Exception as exc:
        return {"status": "FAILED", "error": str(exc)}


def search_files_content(root: str, query: str, extensions: Optional[List[str]] = None, max_results: int = 30) -> Dict[str, Any]:
    """Bounded text search across files skipping ignored directories and large files."""
    base, err = safe_resolve_path(root)
    if err:
        return err
    if not base.exists() or not base.is_dir():
        return {"status": "NOT_FOUND", "error": f"Directory '{base}' not found."}
    q = (query or "").strip().lower()
    if len(q) < 2:
        return {"status": "INVALID", "error": "Search query must be at least 2 characters."}
    allowed_exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in (extensions or [".txt", ".md", ".csv", ".json", ".py", ".js", ".log"])}
    cap = max(1, min(100, int(max_results or 30)))
    matches: List[Dict[str, Any]] = []
    for cur_root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
        for fname in files:
            if len(matches) >= cap:
                return {"status": "OK", "root": str(base), "query": query, "count": len(matches), "truncated": True, "matches": matches}
            fp = Path(cur_root) / fname
            if fp.suffix.lower() not in allowed_exts:
                continue
            try:
                if fp.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                content = fp.read_text(encoding="utf-8", errors="ignore")
                if q in content.lower():
                    idx = content.lower().find(q)
                    snippet = content[max(0, idx - 40):idx + 80].replace("\n", " ").strip()
                    matches.append({"path": str(fp), "snippet": snippet})
            except Exception:
                continue
    return {"status": "OK", "root": str(base), "query": query, "count": len(matches), "truncated": False, "matches": matches}


def create_report_file(title: str, content: str, format: str = "md", dir: Optional[str] = None) -> Dict[str, Any]:
    """Write a safe report file (.md or .txt) into ARTIFACTS_DIR or validated Desktop/Documents."""
    fmt = "txt" if (format or "").strip().lower() == "txt" else "md"
    slug = re.sub(r"[^a-zA-Z0-9_\-]+", "-", (title or "report").strip()).strip("-").lower()[:64] or "report"
    if dir:
        base, err = safe_resolve_path(dir)
        if err:
            return err
    else:
        base = ARTIFACTS_DIR.resolve()
    base.mkdir(parents=True, exist_ok=True)
    target = (base / f"{slug}.{fmt}").resolve()
    if target.parent != base:
        return {"status": "BLOCKED", "error": "Invalid report filename."}
    body = str(content or "")[:200000]
    target.write_text(body, encoding="utf-8")
    return {"status": "CREATED", "path": str(target), "sizeBytes": target.stat().st_size, "format": fmt}


DOC_TOOLS: Dict[str, Dict[str, Any]] = {
    "extract_text_from_file": {"description": "Extract bounded text from TXT/MD/CSV/JSON or optional PDF/DOCX/XLSX.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"path": "string", "max_chars": "int?"}, "risk_note": "Read-only bounded extraction."},
    "summarize_or_query_file": {"description": "Extract bounded text from a file and answer/summarize based on a question.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"path": "string", "question": "string"}, "risk_note": "Read-only query."},
    "read_table_data": {"description": "Read structured CSV/XLSX table headers and bounded rows.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"path": "string", "sheet": "string?", "max_rows": "int?"}, "risk_note": "Read-only table preview."},
    "ocr_image": {"description": "Run local Windows WinRT OCR on an image file.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"path": "string"}, "risk_note": "Read-only local OCR."},
    "extract_archive_listing": {"description": "Safely list ZIP archive contents without extracting.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"path": "string"}, "risk_note": "Read-only archive listing."},
    "search_files_content": {"description": "Search text inside bounded files under an allowed folder.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"root": "string", "query": "string", "extensions": "list?"}, "risk_note": "Read-only bounded search."},
    "create_report_file": {"description": "Write a safe .md or .txt report into ARTIFACTS_DIR or validated Desktop/Documents.", "permission": "CONTROL", "tier": 2, "requiresConfirmation": False, "params": {"title": "string", "content": "string", "format": "string?", "dir": "string?"}, "risk_note": "Creates report file in allowed folder."},
}

TOOL_REGISTRY.update(DOC_TOOLS)
