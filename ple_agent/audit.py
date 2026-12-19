"""Deterministic container preflight, reopened-deliverable export audit, and atomic snapshotting.

All scripts execute inside the task container with zero LLM token cost and
strictly keep temporary state under `/tmp/.ple_scratch_<sid>`, never inside
task deliverable paths.
"""

from __future__ import annotations

import base64
import json
import shlex
from typing import Any

# Pure-Python container preflight script (bounded depth, entry count, and runtime).
_PREFLIGHT_PY = r"""
import json, os, shutil, sys

workdir = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
out = {"workdir": workdir, "entries": [], "python": sys.version.split()[0], "packages": {}, "cli_tools": {}}

# Bounded walk of workdir + /filesystem if present
roots = [workdir]
if os.path.isdir("/filesystem") and os.path.realpath("/filesystem") != os.path.realpath(workdir):
    roots.append("/filesystem")

seen = 0
max_entries = 80
for root in roots:
    if not os.path.exists(root):
        continue
    base_depth = root.rstrip("/").count("/")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in ("__pycache__", "node_modules"))
        depth = dirpath.rstrip("/").count("/") - base_depth
        if depth > 3:
            dirnames[:] = []
            continue
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            full = os.path.join(dirpath, fn)
            try:
                st = os.lstat(full)
                size = st.st_size
            except OSError:
                size = -1
            out["entries"].append(f"{full} ({size}B)")
            seen += 1
            if seen >= max_entries:
                out["entries"].append("... (truncated at 80 entries)")
                break
        if seen >= max_entries:
            break

pkgs = [
    "numpy", "scipy", "pandas", "openpyxl", "xlrd", "docx", "pptx",
    "pypdf", "pypdf2", "pdfplumber", "fitz", "PIL", "matplotlib",
    "ifcopenshell", "ezdxf", "shapely", "trimesh", "cvxpy", "pulp",
    "ortools", "yaml", "reportlab", "weasyprint",
]
for pkg in pkgs:
    try:
        __import__(pkg)
        out["packages"][pkg] = True
    except Exception:
        pass

for tool in ("libreoffice", "soffice", "pdftoppm", "pdftotext", "pdfinfo", "gs", "zip", "unzip", "python3"):
    path = shutil.which(tool)
    if path:
        out["cli_tools"][tool] = path

try:
    st = os.statvfs(workdir if os.path.exists(workdir) else "/")
    out["free_disk_mb"] = round(st.f_bavail * st.f_frsize / (1024 * 1024), 1)
except Exception:
    pass

print(json.dumps(out))
"""


# Pure-Python deterministic reopened-file export & consistency auditor.
# Receives JSON payload via base64 argv[1]:
#   {"paths": [...], "active_facts": [...], "superseded": [...], "scratch_dir": "..."}
_AUDIT_PY = r"""
import ast, base64, csv, hashlib, json, math, os, re, shutil, subprocess, sys, tempfile, zipfile
import xml.etree.ElementTree as ET

payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
paths = payload.get("paths") or []
active_facts = payload.get("active_facts") or []
superseded = payload.get("superseded") or []

MAX_FILE_BYTES = 95 * 1024 * 1024
XLSX_ERRORS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!")
PLACEHOLDER_RE = re.compile(r"\b(TBD|TODO|FIXME|XXX|PLACEHOLDER)\b|\[INSERT\b", re.I)

report = {
    "ok": True,
    "hard_defects": [],
    "warnings": [],
    "files": {},
    "cross_doc_issues": [],
}

def add_defect(path, code, msg):
    report["ok"] = False
    report["hard_defects"].append({"path": path, "code": code, "message": msg})

def add_warning(path, code, msg):
    report["warnings"].append({"path": path, "code": code, "message": msg})

def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()

extracted_texts = {}

def check_placeholders(label, text):
    matches = PLACEHOLDER_RE.findall(text or "")
    if matches:
        uniq = sorted(set(m if isinstance(m, str) else m[0] for m in matches if m))
        add_warning(label, "PLACEHOLDER_TOKEN", f"Found unresolved placeholder token(s): {uniq[:5]}")

def audit_xlsx(path, label):
    info = {"sheets": [], "formula_cells": 0, "stale_formula_caches": 0, "error_cells": []}
    try:
        import openpyxl
    except Exception:
        # Fallback: verify valid zip with xl/workbook.xml
        if not zipfile.is_zipfile(path):
            add_defect(label, "CORRUPT_XLSX", "File is not a valid XLSX/ZIP archive")
        return info
    try:
        wb_f = openpyxl.load_workbook(path, data_only=False)
        wb_v = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:
        add_defect(label, "CORRUPT_XLSX", f"Failed to reopen XLSX: {exc}")
        return info
    text_parts = []
    scanned_cells = 0
    max_cells = 200000
    for name in wb_f.sheetnames:
        ws_f, ws_v = wb_f[name], wb_v[name]
        hidden = getattr(ws_f, "sheet_state", "visible") != "visible"
        info["sheets"].append({"name": name, "rows": ws_f.max_row, "cols": ws_f.max_column, "hidden": hidden})
        if hidden:
            add_warning(label, "HIDDEN_SHEET", f"Sheet '{name}' is hidden ({ws_f.sheet_state})")
        for r_idx, (row_f, row_v) in enumerate(zip(ws_f.iter_rows(values_only=True), ws_v.iter_rows(values_only=True)), 1):
            if scanned_cells >= max_cells:
                add_warning(label, "XLSX_SCAN_CAPPED", f"Cell scan capped at {max_cells} cells")
                break
            for c_idx, (vf, vv) in enumerate(zip(row_f, row_v), 1):
                scanned_cells += 1
                coord = f"{name}!R{r_idx}C{c_idx}"
                if isinstance(vf, str) and vf.startswith("="):
                    info["formula_cells"] += 1
                    if vv is None:
                        info["stale_formula_caches"] += 1
                for val in (vf, vv):
                    if isinstance(val, str):
                        if any(err in val for err in XLSX_ERRORS):
                            info["error_cells"].append(f"{coord}={val}")
                        text_parts.append(val)
                    elif isinstance(val, (int, float)):
                        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
                            info["error_cells"].append(f"{coord}={val}")
                        else:
                            text_parts.append(str(val))
    if info["error_cells"]:
        add_defect(label, "XLSX_FORMULA_ERROR", f"Spreadsheet error values: {info['error_cells'][:8]}")
    if info["stale_formula_caches"] > 0:
        add_defect(
            label,
            "STALE_XLSX_CACHE",
            f"{info['stale_formula_caches']} of {info['formula_cells']} formula cells have None cached values (recalculate with LibreOffice or populate cached values).",
        )
    joined = " ".join(text_parts)
    extracted_texts[label] = joined[:200000]
    check_placeholders(label, joined)
    return info

def audit_pdf(path, label):
    info = {"pages": 0, "chars": 0}
    with open(path, "rb") as fh:
        head = fh.read(8)
    if not head.startswith(b"%PDF-"):
        add_defect(label, "CORRUPT_PDF", "Missing %PDF- header")
        return info
    text = ""
    try:
        import pypdf
        reader = pypdf.PdfReader(path)
        info["pages"] = len(reader.pages)
        text = "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:
        try:
            import fitz
            doc = fitz.open(path)
            info["pages"] = len(doc)
            text = "\n".join(page.get_text() for page in doc)
        except Exception:
            if shutil.which("pdftotext"):
                r = subprocess.run(["pdftotext", path, "-"], capture_output=True, text=True, timeout=30)
                if r.returncode == 0:
                    text = r.stdout
                    info["pages"] = max(1, text.count("\x0c") + (1 if text.strip() else 0))
    info["chars"] = len(text.strip())
    if info["pages"] == 0 and info["chars"] == 0:
        add_warning(label, "PDF_UNEXTRACTED", "Could not verify PDF text/pages (install/tool absent or image-only PDF)")
    elif info["pages"] > 0 and info["chars"] == 0:
        add_warning(label, "PDF_NO_TEXT", f"PDF has {info['pages']} page(s) but 0 extracted text characters")
    extracted_texts[label] = text[:200000]
    check_placeholders(label, text)
    return info

def audit_docx(path, label):
    info = {"paragraphs": 0, "tables": 0, "chars": 0}
    if not zipfile.is_zipfile(path):
        add_defect(label, "CORRUPT_DOCX", "File is not a valid DOCX/ZIP archive")
        return info
    text = ""
    try:
        import docx
        doc = docx.Document(path)
        parts = [p.text for p in doc.paragraphs if p.text]
        for tbl in doc.tables:
            for row in tbl.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        info["paragraphs"] = len(doc.paragraphs)
        info["tables"] = len(doc.tables)
        text = "\n".join(parts)
    except Exception:
        try:
            with zipfile.ZipFile(path) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            text = " ".join(t.strip() for t in root.itertext() if t and t.strip())
        except Exception as exc:
            add_defect(label, "CORRUPT_DOCX", f"Failed to read word/document.xml: {exc}")
            return info
    info["chars"] = len(text.strip())
    if info["chars"] == 0:
        add_defect(label, "EMPTY_DOCX", "DOCX contains no extractable text")
    extracted_texts[label] = text[:200000]
    check_placeholders(label, text)
    return info

def audit_json(path, label):
    try:
        raw = open(path, "r", encoding="utf-8").read()
        def bad_const(c):
            raise ValueError(f"non-standard JSON constant {c}")
        json.loads(raw, parse_constant=bad_const)
        extracted_texts[label] = raw[:200000]
        check_placeholders(label, raw)
        return {"valid": True}
    except Exception as exc:
        add_defect(label, "INVALID_JSON", f"JSON parse error: {exc}")
        return {"valid": False}

def audit_csv(path, label):
    try:
        raw = open(path, "r", encoding="utf-8-sig", newline="").read()
        rows = list(csv.reader(raw.splitlines()))
        if not rows:
            add_defect(label, "EMPTY_CSV", "CSV has 0 rows")
        extracted_texts[label] = raw[:200000]
        check_placeholders(label, raw)
        return {"rows": len(rows), "cols": len(rows[0]) if rows else 0}
    except Exception as exc:
        add_defect(label, "INVALID_CSV", f"CSV parse error: {exc}")
        return {"valid": False}

def audit_py(path, label):
    try:
        src = open(path, "r", encoding="utf-8").read()
        ast.parse(src, filename=path)
        extracted_texts[label] = src[:200000]
        return {"syntax_ok": True, "lines": len(src.splitlines())}
    except SyntaxError as exc:
        add_defect(label, "PYTHON_SYNTAX_ERROR", f"Syntax error line {exc.lineno}: {exc.msg}")
        return {"syntax_ok": False}

def audit_ifc(path, label):
    info = {}
    with open(path, "rb") as fh:
        head = fh.read(256).decode("ascii", "replace")
    if "ISO-10303-21" not in head:
        add_defect(label, "INVALID_IFC", "Missing ISO-10303-21 STEP header")
        return info
    try:
        import ifcopenshell
        model = ifcopenshell.open(path)
        info["schema"] = model.schema
        info["entities"] = len(list(model))
        if info["entities"] == 0:
            add_defect(label, "EMPTY_IFC", "IFC file contains 0 entities")
    except ImportError:
        info["note"] = "ifcopenshell not installed; header checked"
    except Exception as exc:
        add_defect(label, "CORRUPT_IFC", f"ifcopenshell failed to open IFC: {exc}")
    return info

def audit_dxf(path, label):
    info = {}
    try:
        import ezdxf
        doc = ezdxf.readfile(path)
        msp = doc.modelspace()
        info["dxfversion"] = doc.dxfversion
        info["entities"] = len(msp)
        if info["entities"] == 0:
            add_defect(label, "EMPTY_DXF", "DXF modelspace contains 0 entities")
    except ImportError:
        raw = open(path, "r", encoding="utf-8", errors="replace").read(4096)
        if "SECTION" not in raw:
            add_defect(label, "INVALID_DXF", "Missing DXF SECTION marker")
    except Exception as exc:
        add_defect(label, "CORRUPT_DXF", f"ezdxf failed to open DXF: {exc}")
    return info

def audit_single_file(path, label, depth=0):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xlsx":
        return audit_xlsx(path, label)
    if ext == ".pdf":
        return audit_pdf(path, label)
    if ext == ".docx":
        return audit_docx(path, label)
    if ext == ".json":
        return audit_json(path, label)
    if ext == ".csv":
        return audit_csv(path, label)
    if ext == ".py":
        return audit_py(path, label)
    if ext == ".ifc":
        return audit_ifc(path, label)
    if ext == ".dxf":
        return audit_dxf(path, label)
    if ext == ".zip" and depth == 0:
        return audit_zip(path, label)
    if ext in (".md", ".txt", ".yaml", ".yml", ".html", ".xml"):
        raw = open(path, "r", encoding="utf-8", errors="replace").read()
        extracted_texts[label] = raw[:200000]
        check_placeholders(label, raw)
        return {"chars": len(raw)}
    if ext in (".odt", ".ods", ".odp"):
        add_warning(label, "NON_PREFERRED_FORMAT", f"Format {ext} is not directly extracted by PLE rubric graders; prefer .docx/.xlsx/.pdf/.md")
    return {}

def audit_zip(path, label):
    info = {"members": [], "nested": {}}
    if not zipfile.is_zipfile(path):
        add_defect(label, "CORRUPT_ZIP", "Not a valid ZIP archive")
        return info
    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                add_defect(label, "CORRUPT_ZIP_CRC", f"Corrupt ZIP member: {bad}")
                return info
            infos = zf.infolist()
            if not infos:
                add_defect(label, "EMPTY_ZIP", "ZIP archive contains 0 members")
                return info
            tmpdir = tempfile.mkdtemp(prefix="ple_zip_audit_")
            try:
                for zi in infos:
                    if zi.is_dir():
                        continue
                    info["members"].append({"name": zi.filename, "size": zi.file_size})
                    if zi.file_size == 0:
                        add_defect(f"{label}::{zi.filename}", "EMPTY_FILE", "Zero-byte member inside ZIP")
                        continue
                    if zi.file_size > MAX_FILE_BYTES:
                        add_defect(f"{label}::{zi.filename}", "OVER_SIZE_LIMIT", f"Member exceeds 95 MiB ({zi.file_size}B)")
                        continue
                    norm = os.path.normpath(zi.filename)
                    if norm.startswith("..") or os.path.isabs(norm):
                        add_defect(f"{label}::{zi.filename}", "UNSAFE_ZIP_PATH", "Archive member path escapes root")
                        continue
                    target = os.path.join(tmpdir, norm)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with zf.open(zi) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    info["nested"][zi.filename] = audit_single_file(target, f"{label}::{zi.filename}", depth=1)
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
    except Exception as exc:
        add_defect(label, "CORRUPT_ZIP", f"Failed to inspect ZIP: {exc}")
    return info

for p in paths:
    if not os.path.lexists(p):
        add_defect(p, "MISSING_FILE", "Expected deliverable path does not exist on disk")
        report["files"][p] = {"exists": False}
        continue
    if os.path.islink(p):
        add_defect(p, "SYMLINK_FORBIDDEN", "Deliverable is a symlink; graders score symlink deliverables as 0")
        report["files"][p] = {"exists": True, "symlink": True}
        continue
    if os.path.isdir(p):
        # Audit all regular files directly inside directory
        children = []
        for dp, _, fns in os.walk(p):
            for fn in sorted(fns):
                full = os.path.join(dp, fn)
                if not os.path.islink(full):
                    children.append(full)
        report["files"][p] = {"exists": True, "is_dir": True, "file_count": len(children)}
        if not children:
            add_defect(p, "EMPTY_DIR", "Deliverable directory contains 0 files")
        for c in children[:50]:
            st = os.stat(c)
            if st.st_size == 0:
                add_defect(c, "EMPTY_FILE", "File is 0 bytes")
            elif st.st_size > MAX_FILE_BYTES:
                add_defect(c, "OVER_SIZE_LIMIT", f"File exceeds 95 MiB ({st.st_size}B)")
            else:
                audit_single_file(c, c, depth=0)
        continue
    st = os.stat(p)
    entry = {"exists": True, "size": st.st_size, "sha256": sha256_file(p)}
    if st.st_size == 0:
        add_defect(p, "EMPTY_FILE", "File is 0 bytes")
    elif st.st_size > MAX_FILE_BYTES:
        add_defect(p, "OVER_SIZE_LIMIT", f"File exceeds 95 MiB ({st.st_size}B)")
    else:
        entry["details"] = audit_single_file(p, p, depth=0)
    report["files"][p] = entry

# Cross-document check: flag any superseded/obsolete revision values that still
# appear verbatim as distinct tokens in delivered files without the updated value.
for sup in superseded:
    old_val = str(sup.get("old_value") or "").strip()
    new_val = str(sup.get("new_value") or "").strip()
    if len(old_val) < 2 or old_val == new_val:
        continue
    old_pat = re.compile(r"(?<![A-Za-z0-9.])" + re.escape(old_val) + r"(?![A-Za-z0-9.])")
    new_pat = re.compile(r"(?<![A-Za-z0-9.])" + re.escape(new_val) + r"(?![A-Za-z0-9.])") if new_val else None
    for label, txt in extracted_texts.items():
        if old_pat.search(txt) and (new_pat is None or not new_pat.search(txt)):
            msg = (
                f"Deliverable '{label}' contains superseded value '{old_val}' for '{sup.get('key')}'"
                f" (old rev={sup.get('old_revision')}) without updated value '{new_val}' (new rev={sup.get('new_revision')})."
            )
            report["cross_doc_issues"].append(msg)
            add_defect(label, "STALE_REVISION_VALUE", msg)

print(json.dumps(report))
"""


def build_preflight_command(workdir: str) -> str:
  """Returns a safe bash command running the bounded preflight inventory."""
  script_b64 = base64.b64encode(_PREFLIGHT_PY.encode("utf-8")).decode("ascii")
  return (
      "python3 -c "
      + shlex.quote(f"import base64; exec(base64.b64decode({script_b64!r}).decode())")
      + " "
      + shlex.quote(workdir)
  )


def build_audit_command(
    paths: list[str],
    active_facts: list[dict[str, Any]] | None = None,
    superseded: list[dict[str, Any]] | None = None,
) -> str:
  """Returns a safe bash command executing the deterministic reopened-file auditor."""
  payload = {
      "paths": paths,
      "active_facts": active_facts or [],
      "superseded": superseded or [],
  }
  payload_b64 = base64.b64encode(
      json.dumps(payload, ensure_ascii=False).encode("utf-8")
  ).decode("ascii")
  script_b64 = base64.b64encode(_AUDIT_PY.encode("utf-8")).decode("ascii")
  return (
      "python3 -c "
      + shlex.quote(f"import base64; exec(base64.b64decode({script_b64!r}).decode())")
      + " "
      + shlex.quote(payload_b64)
  )


def parse_audit_output(stdout: str) -> dict[str, Any]:
  """Parses JSON emitted by `build_audit_command`, falling back gracefully on error."""
  lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
  for ln in reversed(lines):
    if ln.startswith("{") and ln.endswith("}"):
      try:
        parsed = json.loads(ln)
        if isinstance(parsed, dict) and "ok" in parsed:
          return parsed
      except ValueError:
        continue
  return {
      "ok": False,
      "hard_defects": [{
          "path": "(audit)",
          "code": "AUDIT_PARSE_ERROR",
          "message": f"Audit script produced unreadable output: {(stdout or '')[:400]}",
      }],
      "warnings": [],
      "files": {},
      "cross_doc_issues": [],
  }


def format_audit_summary(report: dict[str, Any]) -> str:
  """Formats an audit report into concise actionable feedback for the model."""
  status = "PASS" if report.get("ok") else "FAIL"
  lines = [f"Deterministic Export Audit: {status}"]
  files = report.get("files") or {}
  for path, info in files.items():
    if info.get("exists"):
      size = info.get("size", info.get("file_count", "?"))
      lines.append(f"  FILE OK: {path} (size/count={size})")
    else:
      lines.append(f"  FILE MISSING: {path}")
  defects = report.get("hard_defects") or []
  if defects:
    lines.append("Hard Defects (MUST FIX):")
    for d in defects[:20]:
      lines.append(f"  - [{d.get('code')}] {d.get('path')}: {d.get('message')}")
  warnings = report.get("warnings") or []
  if warnings:
    lines.append("Warnings:")
    for w in warnings[:15]:
      lines.append(f"  - [{w.get('code')}] {w.get('path')}: {w.get('message')}")
  return "\n".join(lines)


def build_snapshot_command(
    scratch_dir: str, snapshot_id: str, paths: list[str]
) -> str:
  """Snapshots regular deliverable files into `/tmp` scratch outside deliverable dirs."""
  payload = {"scratch_dir": scratch_dir, "snapshot_id": snapshot_id, "paths": paths}
  payload_b64 = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
  py = r"""
import base64, hashlib, json, os, shutil, sys
cfg = json.loads(base64.b64decode(sys.argv[1]).decode())
dest_root = os.path.join(cfg["scratch_dir"], "snapshots", cfg["snapshot_id"])
os.makedirs(dest_root, exist_ok=True)
saved = []
for idx, p in enumerate(cfg["paths"]):
    if os.path.isfile(p) and not os.path.islink(p):
        blob = f"{idx:03d}_{hashlib.sha256(p.encode('utf-8')).hexdigest()[:16]}.bak"
        dst = os.path.join(dest_root, blob)
        shutil.copy2(p, dst)
        saved.append({"path": p, "blob": blob})
with open(os.path.join(dest_root, "_manifest.json"), "w") as fh:
    json.dump({"saved": saved}, fh)
print(json.dumps({"ok": True, "saved": [s["path"] for s in saved]}))
"""
  py_b64 = base64.b64encode(py.encode("utf-8")).decode("ascii")
  return (
      "python3 -c "
      + shlex.quote(f"import base64; exec(base64.b64decode({py_b64!r}).decode())")
      + " "
      + shlex.quote(payload_b64)
  )


def build_rollback_command(scratch_dir: str, snapshot_id: str) -> str:
  """Atomically restores snapshotted deliverables via temp-file + os.replace."""
  payload = {"scratch_dir": scratch_dir, "snapshot_id": snapshot_id}
  payload_b64 = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
  py = r"""
import base64, json, os, shutil, sys
cfg = json.loads(base64.b64decode(sys.argv[1]).decode())
src_root = os.path.join(cfg["scratch_dir"], "snapshots", cfg["snapshot_id"])
manifest = os.path.join(src_root, "_manifest.json")
if not os.path.isfile(manifest):
    print(json.dumps({"ok": False, "error": "snapshot not found"}))
    sys.exit(1)
saved = json.loads(open(manifest).read()).get("saved") or []
restored = []
for entry in saved:
    p, blob = entry["path"], entry["blob"]
    src = os.path.join(src_root, blob)
    if os.path.isfile(src):
        os.makedirs(os.path.dirname(p) or "/", exist_ok=True)
        tmp = p + ".ple_restore_tmp"
        shutil.copy2(src, tmp)
        os.replace(tmp, p)
        restored.append(p)
print(json.dumps({"ok": True, "restored": restored}))
"""
  py_b64 = base64.b64encode(py.encode("utf-8")).decode("ascii")
  return (
      "python3 -c "
      + shlex.quote(f"import base64; exec(base64.b64decode({py_b64!r}).decode())")
      + " "
      + shlex.quote(payload_b64)
  )


def build_cleanup_command(scratch_dir: str) -> str:
  """Removes harness scratch directory under `/tmp` cleanly before `done`."""
  if not scratch_dir.startswith("/tmp/.ple_scratch_"):
    return "true"
  return f"rm -rf {shlex.quote(scratch_dir)}"
