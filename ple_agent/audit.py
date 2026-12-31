"""Deterministic container preflight, deliverable discovery, export audit, and atomic snapshotting.

All scripts execute inside the task container with zero LLM token cost and
strictly keep temporary state under `/tmp/.ple_scratch_<sid>`, never inside
task deliverable paths.
"""

from __future__ import annotations

import base64
import json
import os
import shlex
import tempfile
import time
import zlib
from typing import Any

# Threshold above which base64 JSON payloads switch from argv[1] to stdin heredoc
# to avoid Linux's 128 KiB per-argument MAX_ARG_STRLEN limit (E2BIG).
_ARGV_PAYLOAD_LIMIT = 32768


def _python_exec_cmd(script: str, payload_obj: dict[str, Any] | None = None, raw_arg: str | None = None) -> str:
  """Builds a safe `python3 -c` command using zlib-compressed script and argv/stdin payload."""
  script_b64 = base64.b64encode(
      zlib.compress(script.encode("utf-8"), level=9)
  ).decode("ascii")
  runner = (
      "import base64, zlib; "
      f"exec(zlib.decompress(base64.b64decode({script_b64!r})).decode())"
  )
  if payload_obj is not None:
    payload_b64 = base64.b64encode(
        json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    if len(payload_b64) <= _ARGV_PAYLOAD_LIMIT:
      return f"python3 -c {shlex.quote(runner)} {shlex.quote(payload_b64)}"
    return (
        f"python3 -c {shlex.quote(runner)} - <<'__PLE_PAYLOAD_EOF__'\n"
        f"{payload_b64}\n"
        "__PLE_PAYLOAD_EOF__"
    )
  if raw_arg is not None:
    return f"python3 -c {shlex.quote(runner)} {shlex.quote(raw_arg)}"
  return f"python3 -c {shlex.quote(runner)}"


# Pure-Python container preflight script (bounded depth, entry count, and runtime).
# Also captures baseline file fingerprints `(size, mtime_ns)` so newly created or
# modified deliverables produced via `bash` scripts can be discovered automatically.
_PREFLIGHT_PY = r"""
import csv, itertools, json, os, re, shutil, sys, time

workdir = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
out = {
    "workdir": workdir,
    "entries": [],
    "file_fingerprints": {},
    "fingerprints_truncated": False,
    "preflight_started_ns": time.time_ns(),
    "python": sys.version.split()[0],
    "packages": {},
    "cli_tools": {},
    "template_schemas": {},
    "revision_signals": [],
    "starter_stubs": [],
    "validator_scripts": [],
    "source_documents": [],
    "archived_documents": [],
}

SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".venv", "venv"}
REV_SIGNAL_RE = re.compile(
    r"(?:rev[\s_.-]?\d|rev[\s_.-]?[a-z]\b|addend|rfi\b|amend|draft|errata|supersede|cancelled|canceled|obsolete|bulletin|change[_-]?order)",
    re.I,
)
_ARCHIVE_OR_SUP_RE = re.compile(
    r"(?:/|^)(?:90_archive|archive|archived|superseded|obsolete|cancelled|canceled|old)(?:/|_|-|\b)|(?:superseded|cancelled|canceled|obsolete)",
    re.I,
)
_LIBRARY_RE = re.compile(r"(?:/|^)library(?:/|$)", re.I)
_META_SKIP_BASENAMES = frozenset({
    "readme.txt", "readme.md", "sha256sums", "task.md", "instruction.md", ".keep",
})
TEMPLATE_FILE_RE = re.compile(r"template|register|schedule|matrix", re.I)
VALIDATOR_SCRIPT_RE = re.compile(
    r"(?:oracle|validat|check|verify|linter?|audit|self[_-]?test)", re.I
)
VALIDATOR_EXTS = {".py", ".sh"}
STUB_EXTS = {".py", ".ifc", ".dxf", ".xlsx", ".docx", ".csv", ".json"}
SOURCE_DOC_EXTS = {".pdf", ".xlsx", ".xls", ".csv", ".docx", ".ifc", ".dxf", ".json", ".md", ".txt", ".xml", ".eml"}
_tmpl_candidates = []

roots = []
seen_real = set()
for candidate in (workdir, "/app/output", "/filesystem"):
    if os.path.isdir(candidate):
        rp = os.path.realpath(candidate)
        if rp not in seen_real:
            seen_real.add(rp)
            roots.append(candidate)

seen_entries = 0
max_entries = 100
max_fingerprints = 5000
seen_file_reals = set()
for root in roots:
    base_depth = root.rstrip("/").count("/")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS
        )
        depth = dirpath.rstrip("/").count("/") - base_depth
        if depth > 6:
            dirnames[:] = []
            continue
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            full = os.path.join(dirpath, fn)
            if not os.path.islink(full):
                try:
                    rfull = os.path.realpath(full)
                except OSError:
                    rfull = full
                if rfull in seen_file_reals:
                    continue
                seen_file_reals.add(rfull)
            full_norm = full.replace("\\", "/")
            full_low = full_norm.lower()
            bn_low = fn.lower()
            ext = os.path.splitext(bn_low)[1]
            try:
                st = os.lstat(full)
                size = st.st_size
                mtime_ns = st.st_mtime_ns
            except OSError:
                size = -1
                mtime_ns = 0
            if len(out["file_fingerprints"]) < max_fingerprints:
                out["file_fingerprints"][full] = [size, mtime_ns]
            else:
                out["fingerprints_truncated"] = True
            is_archived = bool(_ARCHIVE_OR_SUP_RE.search(full_norm))
            if (
                len(out["revision_signals"]) < 20
                and (REV_SIGNAL_RE.search(bn_low) or is_archived)
                and full_norm not in out["revision_signals"]
            ):
                out["revision_signals"].append(full_norm)
            if (
                len(out["starter_stubs"]) < 12
                and ext in STUB_EXTS
                and ("/submission/" in full_low or "/output/" in full_low)
            ):
                out["starter_stubs"].append(full_norm)
            if (
                len(out["validator_scripts"]) < 10
                and ext in VALIDATOR_EXTS
                and VALIDATOR_SCRIPT_RE.search(bn_low)
                and "/submission/" not in full_low
                and "/output/" not in full_low
            ):
                out["validator_scripts"].append(full_norm)
            elif (
                ext in SOURCE_DOC_EXTS
                and bn_low not in _META_SKIP_BASENAMES
                and "/submission/" not in full_low
                and "/output/" not in full_low
                and "/template/" not in full_low
                and "/templates/" not in full_low
                and not full_low.startswith("/tmp/")
            ):
                if is_archived:
                    if len(out["archived_documents"]) < 25:
                        out["archived_documents"].append(full_norm)
                elif not _LIBRARY_RE.search(full_norm):
                    if len(out["source_documents"]) < 80:
                        out["source_documents"].append(full_norm)
            if (
                (ext in (".xlsx", ".csv") and 0 < size <= 10 * 1024 * 1024)
                or (ext == ".json" and 0 < size <= 2 * 1024 * 1024)
            ):
                is_strict = "/template/" in full_low or "/templates/" in full_low
                if is_strict or TEMPLATE_FILE_RE.search(bn_low):
                    _tmpl_candidates.append((0 if is_strict else 1, full, bn_low, ext, is_strict))
            if (
                depth <= 4
                and seen_entries < max_entries
                and bn_low not in (".keep", "sha256sums")
                and ext != ".pyc"
            ):
                out["entries"].append(f"{full} ({size}B)")
                seen_entries += 1
                if seen_entries >= max_entries:
                    out["entries"].append("... (truncated at 100 entries)")

# Extract compact template schemas (strict templates prioritized first, bounded to 12).
def _pick_xlsx_header_row(top_rows):
    if not top_rows:
        return None, None
    def _row_ne(row):
        return [
            (idx, str(v).strip(), not isinstance(v, (int, float)))
            for idx, v in enumerate(row or ())
            if v is not None and str(v).strip()
        ]
    r0_ne = _row_ne(top_rows[0])
    if len(r0_ne) >= 3:
        return 0, [s for _, s, _ in r0_ne][:30]
    for i in range(1, len(top_rows)):
        ne = _row_ne(top_rows[i])
        if len(ne) >= 3:
            str_hdrs = sum(
                1 for _, s, is_str in ne
                if is_str and not re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", s)
            )
            if str_hdrs >= 2:
                return i, [s for _, s, _ in ne][:30]
    if r0_ne:
        return 0, [s for _, s, _ in r0_ne][:30]
    return None, None

_tmpl_candidates.sort(key=lambda t: (t[0], t[1]))
_openpyxl_mod = None
_openpyxl_tried = False
for _prio, tpath, bn_low, ext, is_strict in _tmpl_candidates:
    if len(out["template_schemas"]) >= 12 and bn_low not in out["template_schemas"]:
        continue
    existing = out["template_schemas"].get(bn_low)
    if existing is not None and (existing.get("strict") or not is_strict):
        continue
    sheets = {}
    example_rows = {}
    try:
        if ext == ".csv":
            with open(tpath, "r", encoding="utf-8-sig", newline="", errors="replace") as fh:
                rdr = csv.reader(fh)
                r0 = next(rdr, None)
                r1 = next(rdr, None)
            if r0:
                hdrs = [str(h or "").strip() for h in r0 if str(h or "").strip()]
                if hdrs:
                    sheets["_csv"] = hdrs[:30]
                    if r1:
                        example_rows["_csv"] = [str(c or "").strip()[:60] for c in r1[:12]]
        elif ext == ".xlsx":
            if not _openpyxl_tried:
                _openpyxl_tried = True
                try:
                    import openpyxl as _openpyxl_mod
                except Exception:
                    _openpyxl_mod = None
            if _openpyxl_mod is not None:
                wb = _openpyxl_mod.load_workbook(tpath, read_only=True, data_only=True)
                try:
                    for sname in wb.sheetnames[:24]:
                        ws = wb[sname]
                        top_rows = list(itertools.islice(ws.iter_rows(values_only=True), 7))
                        hdr_idx, hdrs = _pick_xlsx_header_row(top_rows)
                        if hdrs:
                            sheets[str(sname)] = hdrs
                            if hdr_idx is not None and hdr_idx + 1 < len(top_rows) and top_rows[hdr_idx + 1]:
                                example_rows[str(sname)] = [
                                    "" if c is None else str(c).strip()[:60]
                                    for c in top_rows[hdr_idx + 1][:12]
                                ]
                finally:
                    wb.close()
        elif ext == ".json":
            with open(tpath, "r", encoding="utf-8-sig", errors="replace") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict) and obj:
                top_items = list(obj.items())[:40]
                sheets["_json_keys"] = [str(k) for k, _ in top_items]
                key_types = {
                    str(k): ("dict" if isinstance(v, dict) else "list")
                    for k, v in top_items
                    if isinstance(v, (dict, list))
                }
                if key_types:
                    sheets["_json_key_types"] = key_types
                nested_obj_keys = [
                    str(k)
                    for k, v in top_items
                    if isinstance(v, dict)
                    and v
                    and all(isinstance(cv, dict) for cv in list(v.values())[:5])
                ]
                if nested_obj_keys:
                    sheets["_json_nested_dict_keys"] = nested_obj_keys
                nested_req_keys = {}
                _GENERIC_NUM_KEY_RE = re.compile(
                    r"^(?:zone|item|case|circuit|feeder|node|row|entry|key|elem|element|group|obj|section|id|sample|example)[_-]?\d+$",
                    re.I,
                )
                for k, v in top_items:
                    if not (
                        isinstance(v, dict)
                        and 2 <= len(v) <= 40
                        and all(isinstance(cv, dict) for cv in v.values())
                    ):
                        continue
                    ckeys = [str(ck) for ck in v.keys()]
                    if all(
                        ck
                        and not _GENERIC_NUM_KEY_RE.match(ck)
                        and not any(
                            tok in ck.lower()
                            for tok in ("<", ">", "{", "}", "example", "sample", "placeholder", "your_")
                        )
                        for ck in ckeys
                    ):
                        nested_req_keys[str(k)] = ckeys
                if nested_req_keys:
                    sheets["_json_nested_required_keys"] = nested_req_keys
    except Exception:
        continue
    if sheets:
        out["template_schemas"][bn_low] = {
            "path": tpath.replace("\\", "/"),
            "strict": bool(is_strict),
            "sheets": sheets,
            "example_rows": example_rows,
        }

pkgs = [
    "numpy", "scipy", "pandas", "openpyxl", "xlrd", "docx", "pptx",
    "pypdf", "pypdf2", "pdfplumber", "pymupdf", "fitz", "PIL", "matplotlib",
    "ifcopenshell", "ezdxf", "shapely", "trimesh", "cvxpy", "pulp",
    "ortools", "yaml", "reportlab", "weasyprint",
]
import warnings
for pkg in pkgs:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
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


# Discovers files created or modified under workdir / /app/output / /filesystem
# since the preflight baseline (catches binary deliverables written by `bash`).
_DISCOVER_PY = r"""
import base64, json, os, sys

raw_b64 = sys.stdin.read().strip() if len(sys.argv) > 1 and sys.argv[1] == "-" else sys.argv[1]
cfg = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
workdir = cfg.get("workdir") or os.getcwd()
baseline = cfg.get("baseline") or {}
truncated = bool(cfg.get("truncated"))
started_ns = int(cfg.get("started_ns") or 0)

SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".venv", "venv"}
roots = []
seen_real = set()
for candidate in (workdir, "/app/output", "/filesystem"):
    if os.path.isdir(candidate):
        rp = os.path.realpath(candidate)
        if rp not in seen_real:
            seen_real.add(rp)
            roots.append(candidate)

changed = []
seen_file_reals = set()
for root in roots:
    base_depth = root.rstrip("/").count("/")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS
        )
        depth = dirpath.rstrip("/").count("/") - base_depth
        if depth > 6:
            dirnames[:] = []
            continue
        for fn in sorted(filenames):
            if fn.startswith(".") or fn.endswith(".ple_restore_tmp"):
                continue
            full = os.path.join(dirpath, fn)
            if not os.path.islink(full):
                try:
                    rfull = os.path.realpath(full)
                except OSError:
                    rfull = full
                if rfull in seen_file_reals:
                    continue
                seen_file_reals.add(rfull)
            try:
                st = os.lstat(full)
                fp = [st.st_size, st.st_mtime_ns]
            except OSError:
                continue
            old = baseline.get(full)
            if old is None:
                if truncated and started_ns > 0 and st.st_mtime_ns < started_ns - 500_000_000:
                    continue
                changed.append(full)
                if len(changed) >= 100:
                    break
            elif old != fp:
                changed.append(full)
                if len(changed) >= 100:
                    break
        if len(changed) >= 100:
            break
    if len(changed) >= 100:
        break

print(json.dumps({"ok": True, "changed": changed}))
"""


# Pure-Python deterministic reopened-file export & consistency auditor.
# Receives JSON payload via base64 argv[1] (or stdin when argv[1] == "-"):
#   {"paths": [...], "active_facts": [...], "superseded": [...]}
_AUDIT_PY = r"""
import ast, base64, csv, hashlib, itertools, json, math, os, re, shutil, subprocess, sys, tempfile, time, zipfile
import xml.etree.ElementTree as ET

raw_b64 = sys.stdin.read().strip() if len(sys.argv) > 1 and sys.argv[1] == "-" else sys.argv[1]
payload = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
paths = payload.get("paths") or []
active_facts = payload.get("active_facts") or []
superseded = payload.get("superseded") or []
stale_facts = payload.get("stale_facts") or []
template_schemas = payload.get("template_schemas") or {}
source_documents = payload.get("source_documents") or []
_lo_cfg = payload.get("has_libreoffice")
has_libreoffice = True if _lo_cfg is None else bool(_lo_cfg)
read_only = bool(payload.get("read_only", False))
workdir = str(payload.get("workdir") or "")
register_texts = []

_TMPL_SUFFIX_RE = re.compile(r"(?:[_-]+(?:template|blank|starter|example|sample))+$", re.I)

def _template_contract_for(label):
    if not isinstance(template_schemas, dict) or not template_schemas:
        return None
    tail = str(label or "").rsplit("::", 1)[-1].replace("\\", "/")
    bn = os.path.basename(tail).strip().lower()
    spec = template_schemas.get(bn)
    if isinstance(spec, dict) and spec.get("strict") is True and isinstance(spec.get("sheets"), dict):
        return spec
    stem, ext = os.path.splitext(bn)
    norm_stem = _TMPL_SUFFIX_RE.sub("", stem)
    if norm_stem:
        for k, cand in template_schemas.items():
            if not (isinstance(cand, dict) and cand.get("strict") is True and isinstance(cand.get("sheets"), dict)):
                continue
            k_stem, k_ext = os.path.splitext(str(k).strip().lower())
            if k_ext == ext and _TMPL_SUFFIX_RE.sub("", k_stem) == norm_stem:
                return cand
    return None

MAX_FILE_BYTES = 95 * 1024 * 1024
XLSX_ERRORS = frozenset({"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!"})
PLACEHOLDER_RE = re.compile(r"\b(TBD|TODO|FIXME|XXX|PLACEHOLDER)\b|\[INSERT\b", re.I)
TEMPLATE_ANGLE_RE = re.compile(
    r"<\s*(?:what|the|your|insert|enter|specify|fill|document|clause|value|wall|item|unit|source|name|date|id|description|requirement|notes?|list|path|number|title|scope|type|status|summary|rationale|key|pier|system|section|method)\b[^<>]{1,80}>",
    re.I,
)
TEMPLATE_CHOICE_RE = re.compile(
    r"^(?:hard\s+or\s+soft|yes\s+or\s+no|pass\s+or\s+fail|true\s+or\s+false|lrfd\s+or\s+asd|enter\s+value|insert\s+value)$",
    re.I,
)
REGISTER_NAME_RE = re.compile(r"register|schedule|matrix|compliance|findings|constraint", re.I)
CONSTRAINT_REG_RE = re.compile(r"constraint|compliance|register|findings", re.I)
FINDINGS_LOG_RE = re.compile(
    r"\b(?:findings?|defects?|discrepanc(?:y|ies)|markups?|issues?|punchlist)\b",
    re.I,
)
JSON_REGISTER_KEY_RE = re.compile(
    r"^(?:constraints?|requirements?|compliance|criteria|design_basis|code)[_-]?(?:register|list|table|items|rows|matrix)s?$|^(?:constraints|requirements|register)$",
    re.I,
)
DEMAND_PAIR_RE = re.compile(r"^(?:([a-z0-9_]+?)_)?demand(?:_([a-z0-9]+))?$", re.I)
CAP_PAIR_RE = re.compile(
    r"^(?:([a-z0-9_]+?)_)?(?:capacity|allowable|limit)(?:_([a-z0-9]+))?$",
    re.I,
)
SOURCE_DOC_COL_RE = re.compile(r"(?:source|doc(?:ument)?|ref(?:erence)?|drawing|spec)", re.I)
INFORMAL_DOC_NICKNAME_RE = re.compile(
    r"^(?:ahj|criteria|design\s+criteria|spec|specification|project\s+spec|drawing|drawings|code|codes|memo|plan|plans|report|various|multiple|tbd|n/?a|general|standard)$",
    re.I,
)
STRAY_SCRATCH_RE = re.compile(r"^(?:debug|tmp_|temp_|scratch|test_.*|.*_debug|.*_scratch|.*\.bak$|.*\.tmp$)", re.I)
SUBSTANTIVE_PDF_RE = re.compile(r"(?:calc|memo|report|validation|review|basis|study)", re.I)
SUBSTANTIVE_MD_RE = re.compile(
    r"(?:design[_-]?basis|basis[_-]?of[_-]?design|method[_-]?note|review[_-]?memo|validation[_-]?memo|disposition|feasibility|engineering[_-]?report|study[_-]?report|technical[_-]?report|design[_-]?report|final[_-]?report|conveyance[_-]?report|calc(?:ulation)?s?[_-]?(?:memo|report|summary))",
    re.I,
)
BASIS_DOC_RE = re.compile(
    r"(?:design[_-]?basis|basis[_-]?of[_-]?design|method[_-]?note)",
    re.I,
)
REPORT_DOC_RE = re.compile(
    r"(?:study[_-]?report|technical[_-]?report|design[_-]?report|engineering[_-]?report|final[_-]?report|conveyance[_-]?report|calc(?:ulation)?s?[_-]?report)",
    re.I,
)
SCOPE_COL_RE = re.compile(
    r"^(?:items?(?:[_ ]?bound)?|applies?[_ ]?to|bound[_ ]?items?|scope[_ ]?ids?)$",
    re.I,
)
GENERIC_SCOPE_WORD_RE = re.compile(r"^[a-z]{2,18}$")
OPTIONAL_COL_RE = re.compile(
    r"note|remark|comment|exception|waiver|override|resolution|action|owner|status|flag|warning|misc|other|url|link|duct_?ids?|shared_?with|overhead_?conductor|pole_?height|guy|tray_?ids?|conduit_?ids?|pier_?ids?",
    re.I,
)
ITEM_ID_COL_RE = re.compile(
    r"^(?:item_id|circuit_id|feeder_id|zone_id|corridor_id|scenario_id|element_id|pier_id|wall_id|equipment_id|panel_id|line_id|segment_id|asset_id)$",
    re.I,
)
ITEM_SKIP_SHEET_RE = re.compile(
    r"(?:exception|waiver|override|finding|issue|note|error|flag|summary|legend|readme|instruction|change|register|rfi|addend|bom|cost|rate|markup)",
    re.I,
)
ITEM_SKIP_VAL_RE = re.compile(r"^(?:total|totals|subtotal|summary|all|site|global|n/?a|none|-+)$", re.I)
OPTIONAL_EMPTY_SHEET_RE = re.compile(
    r"(?:exception|waiver|override|legend|readme|instruction|changelog|notes?$)",
    re.I,
)
CALC_COL_RE = re.compile(
    r"(?:cost|usd|rate|total|price|hours|mh|qty|quantity|length|ampacity|voltage|current|load|force|shear|moment|drift|deflection|velocity|flow|head|pressure|margin|dcr|ratio|status|pass|admissible|size|items_bound|applies_to)",
    re.I,
)
VALUE_COL_RE = re.compile(r"^(?:value|limit|req(?:uirement)?_value|threshold|criterion_value)$", re.I)
POINTER_VALUE_RE = re.compile(
    r"^(?:(?:see|per)\s+(?:table|fig(?:ure)?|section|clause|drawing|note|spec|sheet|code|standard)(?:\s+[A-Za-z0-9._-]+){0,3}|table\s+\d+(?:[.-]\d+)*|fig(?:ure)?\s+\d+(?:[.-]\d+)*|various|as\s+shown|tbd)$",
    re.I,
)
GOV_CASE_KEY_RE = re.compile(
    r"^(?:governing|controlling)[_-]?(?:scenario|case|load[_-]?case|combo|combination)(?:[_-]?id)?$",
    re.I,
)
UTIL_KEY_RE = re.compile(
    r"^(?:max[_-]?)?(?:utilization|util|dcr|demand[_-]?capacity[_-]?ratio|unity[_-]?ratio|interaction[_-]?ratio|governing[_-]?ratio)(?:[_-]?(?:pct|percent))?$",
    re.I,
)
CHECK_STATUS_KEY_RE = re.compile(
    r"^(?:pass|passed|passes|compliant|is_compliant|feasible|admissible|check_status|check_result|hard_pass|all_pass)$",
    re.I,
)
MARGIN_KEY_RE = re.compile(
    r"^(?:min[_-]?)?(?:margin|reserve_margin|safety_margin|capacity_margin|headroom)(?:[_-][a-z0-9]+)?$",
    re.I,
)
REVIEW_OR_LOG_RE = re.compile(
    r"(?:review|finding|audit|exception|waiver|override|issue|defect|violation|deficienc|register|existing|baseline|old|archive|comment|markup|rfi|addend|changelog)",
    re.I,
)
SCENARIO_UTIL_COL_RE = re.compile(
    r"^([A-Za-z]{1,4}\d{1,3})[_-]?(?:dcr|util(?:ization)?|ratio|unity)$",
    re.I,
)
FAIL_STATUS_TOKENS = frozenset({
    "fail", "failed", "false", "no", "non-compliant", "noncompliant",
    "violation", "exceeds", "infeasible", "ng", "not ok", "not_ok",
})
_ACTIVE_SRC_COUNT_SKIP_RE = re.compile(
    r"(?:/|^)(?:90_archive|archive|archived|superseded|obsolete|cancelled|canceled|old|library|reference_codes?)(?:/|_|-|\b)|(?:superseded|cancelled|canceled|obsolete)",
    re.I,
)
_ACTIVE_SRC_META_SKIP = frozenset({"readme.txt", "readme.md", "sha256sums", "task.md", "instruction.md"})
n_active_src_docs = sum(
    1
    for _sp in (source_documents or ())
    if os.path.basename(str(_sp or "")).lower() not in _ACTIVE_SRC_META_SKIP
    and os.path.splitext(str(_sp or "").lower())[1] not in (".ply", ".keep")
    and not _ACTIVE_SRC_COUNT_SKIP_RE.search(str(_sp or "").replace("\\", "/"))
)
GENERIC_VALUES = frozenset({
    "yes", "no", "true", "false", "ok", "pass", "fail", "none", "null", "n/a", "na",
})

report = {
    "ok": True,
    "hard_defects": [],
    "warnings": [],
    "files": {},
    "cross_doc_issues": [],
    "fact_coverage": {},
}

_seen_defects = set()

def add_defect(path, code, msg):
    key = (path, code, msg)
    if key in _seen_defects:
        return
    _seen_defects.add(key)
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

def build_value_regex(val):
    s = str(val or "").strip()
    if not s:
        return None
    norm_num = s.replace(",", "")
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", norm_num):
        sign = ""
        body = norm_num
        if body[0] in "+-":
            sign = re.escape(body[0])
            body = body[1:]
        if "." in body:
            int_part, frac_part = body.split(".", 1)
            frac_stripped = frac_part.rstrip("0")
        else:
            int_part, frac_stripped = body, ""
        # Allow optional comma grouping on integer part (e.g. 2500 or 2,500)
        if len(int_part) > 3:
            groups = []
            rem = int_part
            while len(rem) > 3:
                groups.append(rem[-3:])
                rem = rem[:-3]
            groups.append(rem)
            groups.reverse()
            int_pat = ",?".join(re.escape(g) for g in groups)
        else:
            int_pat = re.escape(int_part)
        if frac_stripped:
            num_pat = f"{sign}{int_pat}\\.{re.escape(frac_stripped)}0*"
        else:
            num_pat = f"{sign}{int_pat}(?:\\.0+)?"
        return re.compile(r"(?<![A-Za-z0-9.,])" + num_pat + r"(?![A-Za-z0-9]|\.[0-9])")
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(s) + r"(?![A-Za-z0-9])")

def is_specific_superseded_value(val):
    s = str(val or "").strip()
    if len(s) < 2 or s.lower() in GENERIC_VALUES:
        return False
    norm_num = s.replace(",", "")
    if re.fullmatch(r"[+-]?\d+", norm_num) and len(norm_num.lstrip("+-")) < 3:
        # Bare 1-2 digit integers like "10" cause false positives on page numbers/lists.
        return False
    return True

def audit_xlsx(path, label):
    info = {
        "sheets": [],
        "formula_cells": 0,
        "stale_formula_caches": 0,
        "blank_if_formulas": 0,
        "error_cells": [],
        "external_link_cells": [],
        "broken_ref_cells": [],
        "template_placeholders": [],
        "blank_register_columns": [],
        "hidden_rows": 0,
        "hidden_cols": 0,
    }
    try:
        import openpyxl
    except ImportError:
        if not zipfile.is_zipfile(path):
            add_defect(label, "CORRUPT_XLSX", "File is not a valid XLSX/ZIP archive")
        return info
    wb_f = wb_v = None
    try:
        wb_f = openpyxl.load_workbook(path, data_only=False, read_only=True)
        wb_v = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception as exc:
        add_defect(label, "CORRUPT_XLSX", f"Failed to reopen XLSX: {exc}")
        return info
    text_parts = []
    sheet_headers_norm = {}
    sheet_data_rows = {}
    item_col_sheets = {}
    blank_calc_cols = []
    scanned_cells = 0
    max_cells = 200000
    scan_capped = False
    try:
        for name in wb_f.sheetnames:
            if scan_capped:
                break
            ws_f, ws_v = wb_f[name], wb_v[name]
            hidden = getattr(ws_f, "sheet_state", "visible") != "visible"
            info["sheets"].append({"name": name, "rows": ws_f.max_row, "cols": ws_f.max_column, "hidden": hidden})
            if hidden:
                add_warning(label, "HIDDEN_SHEET", f"Sheet '{name}' is hidden ({ws_f.sheet_state})")
            header_map = {}
            col_populated = {}
            nickname_hits = []
            pointer_hits = []
            reg_sources = set()
            reg_src_rows = 0
            scope_vals_by_col = {}
            sheet_item_ids = set()
            id_col_idx = None
            id_col_key = None
            is_constraint_sheet = bool(CONSTRAINT_REG_RE.search(f"{label} {name}"))
            skip_item_sheet = bool(ITEM_SKIP_SHEET_RE.search(name))
            _bn_xlsx = os.path.basename(str(label).rsplit("::", 1)[-1])
            is_review_sheet = bool(is_constraint_sheet or REVIEW_OR_LOG_RE.search(f"{_bn_xlsx} {name}"))
            design_viol_hits = []
            gov_mismatch_hits = []
            data_rows = 0
            reg_text_start = len(text_parts)
            pair_iter = itertools.zip_longest(
                ws_f.iter_rows(values_only=True),
                ws_v.iter_rows(values_only=True),
                fillvalue=(),
            )
            lead_pairs = list(itertools.islice(pair_iter, 6))
            header_row_idx = 1
            if lead_pairs:
                def _eff_row_ne(rf, rv):
                    out = []
                    for _vf, _vv in itertools.zip_longest(rf or (), rv or (), fillvalue=None):
                        _eff = _vv if _vv is not None else _vf
                        if _eff is not None and str(_eff).strip() != "":
                            out.append(_eff)
                    return out
                r1_ne = _eff_row_ne(lead_pairs[0][0], lead_pairs[0][1])
                if len(r1_ne) < 3:
                    for _li, (_lrf, _lrv) in enumerate(lead_pairs[1:], 2):
                        _ne = _eff_row_ne(_lrf, _lrv)
                        if len(_ne) >= 3:
                            _n_str = sum(
                                1 for _ev in _ne
                                if isinstance(_ev, str)
                                and not _ev.strip().startswith("=")
                                and not re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", _ev.strip())
                            )
                            if _n_str >= 2:
                                header_row_idx = _li
                                break
            for r_idx, (row_f, row_v) in enumerate(
                itertools.chain(lead_pairs, pair_iter),
                1,
            ):
                if scanned_cells >= max_cells:
                    add_warning(label, "XLSX_SCAN_CAPPED", f"Cell scan capped at {max_cells} cells")
                    scan_capped = True
                    break
                row_has_data = False
                for c_idx, (vf, vv) in enumerate(
                    itertools.zip_longest(row_f or (), row_v or (), fillvalue=None),
                    1,
                ):
                    scanned_cells += 1
                    coord = f"{name}!R{r_idx}C{c_idx}"
                    eff = vv if vv is not None else vf
                    eff_non_empty = eff is not None and str(eff).strip() != ""
                    if r_idx == header_row_idx:
                        if eff_non_empty:
                            hdr_s = str(eff).strip()
                            if len(hdr_s) >= 2:
                                header_map[c_idx] = hdr_s
                                col_populated[c_idx] = 0
                    elif r_idx > header_row_idx:
                        if eff_non_empty:
                            row_has_data = True
                            if c_idx in col_populated:
                                col_populated[c_idx] += 1
                            if c_idx in header_map:
                                hdr_name = header_map[c_idx]
                                eff_s = eff.strip() if isinstance(eff, str) else str(eff).strip()
                                if id_col_idx is None and not skip_item_sheet and ITEM_ID_COL_RE.fullmatch(hdr_name.strip()):
                                    id_col_idx = c_idx
                                    id_col_key = hdr_name.strip().lower()
                                if id_col_idx == c_idx and eff_s and not ITEM_SKIP_VAL_RE.fullmatch(eff_s):
                                    sheet_item_ids.add(eff_s.upper())
                                if is_constraint_sheet and not OPTIONAL_COL_RE.search(hdr_name):
                                    if SOURCE_DOC_COL_RE.search(hdr_name) and isinstance(eff, str) and eff_s:
                                        reg_src_rows += 1
                                        reg_sources.add(eff_s.lower())
                                        if len(nickname_hits) < 6 and INFORMAL_DOC_NICKNAME_RE.fullmatch(eff_s):
                                            nickname_hits.append(f"{coord}='{eff_s}'")
                                    if VALUE_COL_RE.fullmatch(hdr_name.strip()) and isinstance(eff, str) and eff_s:
                                        if len(pointer_hits) < 6 and POINTER_VALUE_RE.fullmatch(eff_s):
                                            pointer_hits.append(f"{coord}='{eff_s}'")
                                    if SCOPE_COL_RE.fullmatch(hdr_name.strip()) and isinstance(eff, str) and eff_s:
                                        scope_vals_by_col.setdefault(hdr_name.strip(), []).append(eff_s)
                    formula_text = None
                    if isinstance(vf, str) and vf.startswith("="):
                        formula_text = vf
                    elif hasattr(vf, "text") and isinstance(getattr(vf, "text", None), str) and vf.text.startswith("="):
                        formula_text = vf.text
                    if formula_text is not None:
                        info["formula_cells"] += 1
                        if re.search(r"\[\d+\]|file:///|https?://", formula_text, re.I):
                            info["external_link_cells"].append(f"{coord}={formula_text[:60]}")
                        unquoted_f = re.sub(r'"[^"]*"', '""', formula_text)
                        if re.search(r"!(?:[/*+\-)=,]|$)", unquoted_f):
                            info["broken_ref_cells"].append(f"{coord}={formula_text[:60]}")
                        if vv is None:
                            if '""' in formula_text:
                                info["blank_if_formulas"] += 1
                            else:
                                info["stale_formula_caches"] += 1
                    # Check exact spreadsheet error values (never substring-match prose or IFERROR formulas)
                    if isinstance(vv, str):
                        if vv.strip() in XLSX_ERRORS:
                            info["error_cells"].append(f"{coord}={vv.strip()}")
                        if len(info["template_placeholders"]) < 10 and (
                            TEMPLATE_ANGLE_RE.search(vv) or TEMPLATE_CHOICE_RE.fullmatch(vv.strip())
                        ):
                            info["template_placeholders"].append(f"{coord}={vv.strip()[:60]}")
                        text_parts.append(vv)
                    elif isinstance(vv, (int, float)):
                        if isinstance(vv, float) and (math.isnan(vv) or math.isinf(vv)):
                            info["error_cells"].append(f"{coord}={vv}")
                        else:
                            text_parts.append(str(vv))
                    if formula_text is None:
                        if isinstance(vf, str):
                            if vf.strip() in XLSX_ERRORS and f"{coord}={vf.strip()}" not in info["error_cells"]:
                                info["error_cells"].append(f"{coord}={vf.strip()}")
                            if vv is None:
                                if len(info["template_placeholders"]) < 10 and (
                                    TEMPLATE_ANGLE_RE.search(vf) or TEMPLATE_CHOICE_RE.fullmatch(vf.strip())
                                ):
                                    info["template_placeholders"].append(f"{coord}={vf.strip()[:60]}")
                                text_parts.append(vf)
                        elif isinstance(vf, (int, float)) and vv is None:
                            if isinstance(vf, float) and (math.isnan(vf) or math.isinf(vf)):
                                info["error_cells"].append(f"{coord}={vf}")
                            else:
                                text_parts.append(str(vf))
                if r_idx > header_row_idx and row_has_data:
                    data_rows += 1
                    if not is_review_sheet and header_map:
                        _row_gov_val = None
                        _row_scen_utils = {}
                        _row_demands = {}
                        _row_caps = {}
                        for _ci, _hdr_r in header_map.items():
                            _vf_r = row_f[_ci - 1] if _ci - 1 < len(row_f or ()) else None
                            _vv_r = row_v[_ci - 1] if _ci - 1 < len(row_v or ()) else None
                            _ev_r = _vv_r if _vv_r is not None else _vf_r
                            if _ev_r is None:
                                continue
                            _hl = _hdr_r.strip()
                            if len(design_viol_hits) < 8:
                                if CHECK_STATUS_KEY_RE.fullmatch(_hl):
                                    if _ev_r is False or (isinstance(_ev_r, str) and _ev_r.strip().lower() in FAIL_STATUS_TOKENS):
                                        design_viol_hits.append(f"{name}!R{r_idx} '{_hl}'={_ev_r!r}")
                                elif UTIL_KEY_RE.fullmatch(_hl) and isinstance(_ev_r, (int, float)) and not isinstance(_ev_r, bool) and math.isfinite(_ev_r):
                                    _ulim = 100.1 if _hl.lower().endswith(("pct", "percent")) else 1.001
                                    if float(_ev_r) > _ulim:
                                        design_viol_hits.append(f"{name}!R{r_idx} '{_hl}'={_ev_r:.4g}>{_ulim:g}")
                                elif MARGIN_KEY_RE.fullmatch(_hl) and isinstance(_ev_r, (int, float)) and not isinstance(_ev_r, bool) and math.isfinite(_ev_r):
                                    if float(_ev_r) < -1e-6:
                                        design_viol_hits.append(f"{name}!R{r_idx} '{_hl}'={_ev_r:.4g}<0")
                                elif isinstance(_ev_r, (int, float)) and not isinstance(_ev_r, bool) and math.isfinite(_ev_r):
                                    _md = DEMAND_PAIR_RE.fullmatch(_hl)
                                    if _md:
                                        _pk = ((_md.group(1) or "").lower(), (_md.group(2) or "").lower())
                                        _row_demands[_pk] = (_hl, float(_ev_r))
                                    else:
                                        _mc = CAP_PAIR_RE.fullmatch(_hl)
                                        if _mc:
                                            _pk = ((_mc.group(1) or "").lower(), (_mc.group(2) or "").lower())
                                            _row_caps[_pk] = (_hl, float(_ev_r))
                            if GOV_CASE_KEY_RE.fullmatch(_hl) and isinstance(_ev_r, str) and _ev_r.strip():
                                _row_gov_val = _ev_r.strip()
                            _msu = SCENARIO_UTIL_COL_RE.fullmatch(_hl)
                            if _msu and isinstance(_ev_r, (int, float)) and not isinstance(_ev_r, bool) and math.isfinite(_ev_r) and 0.0 <= float(_ev_r) <= 100.0:
                                _row_scen_utils[_msu.group(1).upper()] = float(_ev_r)
                        if len(design_viol_hits) < 8 and _row_demands and _row_caps:
                            for _pk, (_dh, _dv) in _row_demands.items():
                                if _pk in _row_caps and len(design_viol_hits) < 8:
                                    _ch, _cv = _row_caps[_pk]
                                    if _cv > 0.0 and _dv > _cv * 1.001:
                                        design_viol_hits.append(
                                            f"{name}!R{r_idx} '{_dh}'={_dv:.4g}>'{_ch}'={_cv:.4g}"
                                        )
                        if _row_gov_val and len(_row_scen_utils) >= 2 and len(gov_mismatch_hits) < 6:
                            _gk = _row_gov_val.upper()
                            if _gk in _row_scen_utils:
                                _best_k, _best_v = max(_row_scen_utils.items(), key=lambda kv: kv[1])
                                if _best_v > _row_scen_utils[_gk] + 0.005:
                                    gov_mismatch_hits.append(
                                        f"{name}!R{r_idx}: reported '{_row_gov_val}' ({_row_scen_utils[_gk]:.4g}) < max '{_best_k}' ({_best_v:.4g})"
                                    )
            if design_viol_hits:
                add_warning(
                    label,
                    "DESIGN_CHECK_VIOLATION_WARNING",
                    f"Design/check sheet '{name}' self-reports failing check(s), utilization > 1.0, or negative margin(s): {', '.join(design_viol_hits[:6])}. Satisfy 100% of hard physical constraints (margin >= 0) before finalizing.",
                )
            if gov_mismatch_hits:
                add_warning(
                    label,
                    "GOVERNING_CASE_INCONSISTENCY_WARNING",
                    f"Sheet '{name}' governing scenario/case does not match max utilization across all checked scenarios: {'; '.join(gov_mismatch_hits[:4])}. Recompute governing case as global argmax across ALL active load/operating scenarios.",
                )
            sheet_data_rows[str(name).strip().lower()] = data_rows
            if not skip_item_sheet:
                if id_col_idx is None:
                    for ci, hval in sorted(header_map.items()):
                        if ITEM_ID_COL_RE.fullmatch(hval.strip()):
                            id_col_idx = ci
                            id_col_key = hval.strip().lower()
                            break
                if id_col_key is not None:
                    item_col_sheets.setdefault(id_col_key, {})[name] = set(sheet_item_ids)
            if (
                REGISTER_NAME_RE.search(f"{label} {name}")
                and data_rows >= 5
                and len(header_map) >= 3
            ):
                for c_idx, hdr in header_map.items():
                    if OPTIONAL_COL_RE.search(hdr):
                        continue
                    blank = data_rows - col_populated.get(c_idx, 0)
                    if blank / data_rows >= 0.80:
                        info["blank_register_columns"].append(
                            f"{name}!'{hdr}' ({blank}/{data_rows} data rows blank)"
                        )
            elif (
                not REGISTER_NAME_RE.search(f"{label} {name}")
                and data_rows >= 5
                and len(header_map) >= 3
            ):
                for c_idx, hdr in header_map.items():
                    if OPTIONAL_COL_RE.search(hdr) or not CALC_COL_RE.search(hdr):
                        continue
                    blank = data_rows - col_populated.get(c_idx, 0)
                    if blank / data_rows >= 0.90:
                        blank_calc_cols.append(
                            f"{name}!'{hdr}' ({blank}/{data_rows} rows blank)"
                        )
            if (
                is_constraint_sheet
                and len(header_map) >= 3
                and data_rows == 0
            ):
                add_warning(
                    label,
                    "REGISTER_EMPTY_SHEET_WARNING",
                    f"Register/findings sheet '{name}' has 0 populated data rows (header only); populate EVERY governing constraint, code clause, catalog limit, and site/RFI finding with verbatim source document IDs before finalizing.",
                )
            elif (
                is_constraint_sheet
                and not FINDINGS_LOG_RE.search(f"{_bn_xlsx} {name}")
                and len(header_map) >= 3
                and 0 < data_rows < 15
            ):
                add_warning(
                    label,
                    "REGISTER_LOW_COVERAGE_WARNING",
                    f"Register/compliance sheet '{name}' has only {data_rows} populated data row(s); verify ALL 4 classes (physical hard limits, soft/cost targets, deliverable rules, and governing judgment overrides/exclusions) used in calculations are traced with verbatim source IDs (do not pad speculative rows).",
                )
            if is_constraint_sheet and data_rows >= 3 and nickname_hits:
                add_warning(
                    label,
                    "REGISTER_NICKNAME_WARNING",
                    f"Register/compliance sheet '{name}' uses informal source/document nickname(s) ({', '.join(nickname_hits[:6])}); replace with verbatim official document numbers/filenames/drawing IDs to protect register precision.",
                )
            if is_constraint_sheet and data_rows >= 5 and reg_src_rows >= 5 and len(reg_sources) <= 2:
                add_warning(
                    label,
                    "REGISTER_SINGLE_SOURCE_WARNING",
                    f"Register/compliance sheet '{name}' cites only {len(reg_sources)} distinct source document(s) across {reg_src_rows} rows; verify all governing drawings, specs, addenda, RFIs, and code clauses across the project package are enumerated.",
                )
            if is_constraint_sheet and len(pointer_hits) >= 2:
                add_warning(
                    label,
                    "REGISTER_POINTER_VALUE_WARNING",
                    f"Register/compliance sheet '{name}' contains pointer/non-numeric value(s) ({', '.join(pointer_hits[:6])}); replace table/drawing pointers with explicit atomic numeric limits and units.",
                )
            if is_constraint_sheet and scope_vals_by_col:
                for _shdr, _svals in scope_vals_by_col.items():
                    if len(_svals) >= 5:
                        _gen_vals = [_v for _v in _svals if GENERIC_SCOPE_WORD_RE.fullmatch(_v)]
                        _has_struct = any(re.search(r"\d|[A-Z]{2,}|[-_]", _v) for _v in _svals)
                        if not _has_struct and len(_gen_vals) >= 0.80 * len(_svals):
                            add_warning(
                                label,
                                "REGISTER_GENERIC_SCOPE_WARNING",
                                f"Register/compliance column '{_shdr}' uses generic labels ({', '.join(sorted(set(_gen_vals))[:6])}) on {len(_gen_vals)}/{len(_svals)} rows with no structured item/zone/circuit/scenario IDs; if sibling deliverables enumerate specific IDs, bind each row to exact applicable IDs.",
                            )
            if is_constraint_sheet and data_rows >= 1:
                reg_chunk = " ".join(text_parts[reg_text_start:])
                if reg_chunk:
                    register_texts.append(reg_chunk[:200000])
            sheet_headers_norm[str(name).strip().lower()] = {
                h.strip().lower() for h in header_map.values() if h.strip()
            }
    finally:
        for wb in (wb_f, wb_v):
            if wb is not None:
                try:
                    wb.close()
                except Exception:
                    pass
    # If every single formula in the workbook has None cache (even IF(..., "") ones),
    # check worksheet XML to distinguish LibreOffice/Excel recalculated blank strings
    # (which carry t="str"/"inlineStr") from unrecalculated openpyxl formulas.
    all_blank_if_unrecalc = False
    if (
        info["formula_cells"] > 0
        and info["stale_formula_caches"] == 0
        and info["blank_if_formulas"] == info["formula_cells"]
    ):
        all_blank_if_unrecalc = True
        try:
            with zipfile.ZipFile(path, "r") as zf:
                sheet_xmls = [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
                xml_formulas = 0
                xml_typed_str = 0
                for sname in sheet_xmls:
                    root = ET.fromstring(zf.read(sname))
                    for c_el in root.iter():
                        if not c_el.tag.endswith("}c") and c_el.tag != "c":
                            continue
                        has_f = any(ch.tag.endswith("}f") or ch.tag == "f" for ch in c_el)
                        if has_f:
                            xml_formulas += 1
                            if c_el.attrib.get("t") in ("str", "inlineStr"):
                                xml_typed_str += 1
                if xml_formulas > 0 and xml_typed_str == xml_formulas:
                    all_blank_if_unrecalc = False
        except Exception:
            pass
    if info["formula_cells"] > 0 and (
        info["stale_formula_caches"] > 0 or all_blank_if_unrecalc
    ):
        stale_total = info["stale_formula_caches"] + (
            info["blank_if_formulas"] if all_blank_if_unrecalc else 0
        )
        if has_libreoffice:
            add_defect(
                label,
                "STALE_XLSX_CACHE",
                f"{stale_total} of {info['formula_cells']} formula cells have None cached values (recalculate with LibreOffice or populate cached values).",
            )
        else:
            add_warning(
                label,
                "STALE_XLSX_CACHE_NO_LIBREOFFICE",
                f"{stale_total} of {info['formula_cells']} formula cells have None cached values and LibreOffice is not installed in this container; preserve live Excel formulas (do NOT overwrite formulas with static numbers just to clear openpyxl None caches).",
            )
    # Inspect worksheet XML inside the XLSX ZIP for hidden rows/columns so hidden data is not missed.
    try:
        with zipfile.ZipFile(path, "r") as zf:
            sheet_xmls = [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
            for sname in sheet_xmls:
                root = ET.fromstring(zf.read(sname))
                for el in root.iter():
                    tag_local = el.tag.rsplit("}", 1)[-1]
                    if el.attrib.get("hidden") in ("1", "true"):
                        if tag_local == "row":
                            info["hidden_rows"] += 1
                        elif tag_local == "col":
                            info["hidden_cols"] += 1
    except Exception:
        pass
    if info["hidden_rows"] > 0 or info["hidden_cols"] > 0:
        add_warning(
            label,
            "XLSX_HIDDEN_ROWS_OR_COLS",
            f"Workbook contains {info['hidden_rows']} hidden row(s) and {info['hidden_cols']} hidden column range(s); inspect hidden data before finalizing.",
        )
    if info["external_link_cells"]:
        add_defect(
            label,
            "XLSX_EXTERNAL_LINK",
            f"External workbook reference(s) in formula(s): {info['external_link_cells'][:8]}",
        )
    if info["broken_ref_cells"]:
        add_defect(
            label,
            "XLSX_BROKEN_FORMULA_REF",
            f"Syntactically corrupted/bash-expanded sheet reference(s) in formula(s): {info['broken_ref_cells'][:8]}",
        )
    if info["error_cells"]:
        add_defect(label, "XLSX_FORMULA_ERROR", f"Spreadsheet error values: {info['error_cells'][:8]}")
    if info["template_placeholders"]:
        add_defect(
            label,
            "XLSX_TEMPLATE_PLACEHOLDER",
            f"Unfilled template placeholder(s) remain: {info['template_placeholders'][:8]}",
        )
    if info["blank_register_columns"]:
        add_defect(
            label,
            "XLSX_REGISTER_BLANK_COLUMN",
            f"Register/schedule column(s) >=80% blank (check for shifted columns or omitted fields): {info['blank_register_columns'][:6]}",
        )
    if blank_calc_cols:
        add_warning(
            label,
            "XLSX_BLANK_CALC_COLUMN_WARNING",
            f"Calculation column(s) >=90% blank (verify formulas/values were populated and recalculated): {blank_calc_cols[:6]}",
        )
    for id_col_key, by_sheet in item_col_sheets.items():
        if len(by_sheet) < 2:
            continue
        union_ids = set().union(*by_sheet.values())
        if len(union_ids) < 3:
            continue
        for sname, sids in by_sheet.items():
            if len(sids) == 0 or (len(sids) == 1 and len(union_ids) >= 4):
                add_defect(
                    label,
                    "XLSX_INCOMPLETE_ITEM_COVERAGE",
                    f"Sheet '{sname}' covers only {len(sids)}/{len(union_ids)} '{id_col_key}' ID(s) ({sorted(sids)}) vs workbook union ({sorted(union_ids)[:10]}); populate ALL scoped items across every required tab.",
                )
            elif len(sids) < 0.5 * len(union_ids):
                add_warning(
                    label,
                    "XLSX_PARTIAL_ITEM_COVERAGE_WARNING",
                    f"Sheet '{sname}' covers only {len(sids)}/{len(union_ids)} '{id_col_key}' ID(s) ({sorted(sids)[:6]}) vs workbook union ({sorted(union_ids)[:10]}); verify no scoped items were omitted.",
                )
    contract = _template_contract_for(label)
    if contract is not None:
        wb_has_any_data = any(v > 0 for v in sheet_data_rows.values())
        for req_sheet, req_hdrs in contract["sheets"].items():
            if req_sheet == "_csv" or not isinstance(req_hdrs, list):
                continue
            rs_low = str(req_sheet).strip().lower()
            if rs_low not in sheet_headers_norm:
                add_defect(
                    label,
                    "XLSX_TEMPLATE_SCHEMA_MISMATCH",
                    f"Missing required template sheet '{req_sheet}' (delivered: {[s['name'] for s in info['sheets']]})",
                )
            else:
                got_hdrs = sheet_headers_norm[rs_low]
                missing_hdrs = [
                    str(h).strip()
                    for h in req_hdrs
                    if len(str(h).strip()) >= 2 and str(h).strip().lower() not in got_hdrs
                ]
                if missing_hdrs:
                    add_defect(
                        label,
                        "XLSX_TEMPLATE_SCHEMA_MISMATCH",
                        f"Sheet '{req_sheet}' is missing required template column(s): {missing_hdrs[:8]}",
                    )
                if wb_has_any_data and not OPTIONAL_EMPTY_SHEET_RE.search(str(req_sheet)) and sheet_data_rows.get(rs_low, 0) == 0:
                    add_warning(
                        label,
                        "XLSX_EMPTY_TEMPLATE_SHEET_WARNING",
                        f"Required template sheet '{req_sheet}' has 0 populated data rows; verify all required tabs are completed.",
                    )
    joined = " ".join(text_parts)
    extracted_texts[label] = joined[:200000]
    check_placeholders(label, joined)
    return info

def audit_pdf(path, label):
    info = {"pages": 0, "chars": 0}
    with open(path, "rb") as fh:
        head = fh.read(16)
        fh.seek(0, os.SEEK_END)
        fsize = fh.tell()
        fh.seek(max(0, fsize - 2048))
        tail = fh.read(2048)
    if not head.startswith(b"%PDF-"):
        add_defect(label, "CORRUPT_PDF", "Missing %PDF- header")
        return info
    text = ""
    parsed = False
    try:
        import pypdf
        try:
            reader = pypdf.PdfReader(path)
            info["pages"] = len(reader.pages)
            text = "\n".join((p.extract_text() or "") for p in reader.pages)
            parsed = True
        except Exception as exc:
            add_defect(label, "CORRUPT_PDF", f"pypdf failed to parse PDF: {exc}")
            return info
    except ImportError:
        pass
    if not parsed:
        try:
            import fitz
            try:
                doc = fitz.open(path)
                try:
                    info["pages"] = len(doc)
                    text = "\n".join(page.get_text() for page in doc)
                finally:
                    doc.close()
                parsed = True
            except Exception as exc:
                add_defect(label, "CORRUPT_PDF", f"PyMuPDF failed to parse PDF: {exc}")
                return info
        except ImportError:
            pass
    if not parsed and shutil.which("pdftotext"):
        try:
            r = subprocess.run(["pdftotext", path, "-"], capture_output=True, text=True, timeout=30)
            if r.returncode == 0:
                text = r.stdout
                info["pages"] = max(1, text.count("\x0c") + (1 if text.strip() else 0))
                parsed = True
            else:
                add_defect(label, "CORRUPT_PDF", f"pdftotext failed (rc={r.returncode}): {r.stderr[:200]}")
                return info
        except (subprocess.TimeoutExpired, OSError) as exc:
            add_warning(label, "PDF_TOOL_ERROR", f"pdftotext failed/timed out: {exc}")
    if not parsed and b"%%EOF" not in tail:
        add_defect(label, "CORRUPT_PDF", "Truncated PDF: missing %%EOF trailer")
        return info
    info["chars"] = len(text.strip())
    if parsed and info["pages"] == 0:
        add_defect(label, "EMPTY_PDF", "PDF contains 0 pages")
    elif not parsed and info["pages"] == 0 and info["chars"] == 0:
        add_warning(label, "PDF_UNEXTRACTED", "Could not verify PDF text/pages (no pypdf/fitz/pdftotext installed)")
    elif info["pages"] > 0 and info["chars"] == 0:
        _note = ""
        try:
            with open(path, "rb") as fh:
                _raw_pdf = fh.read(4 * 1024 * 1024)
            if (
                b"/Type /Page" in _raw_pdf
                and b"/Subtype /Image" not in _raw_pdf
                and b"/Subtype/Image" not in _raw_pdf
            ):
                _note = " (no embedded raster images detected — verify pages are not blank)"
        except OSError:
            pass
        add_warning(label, "PDF_NO_TEXT", f"PDF has {info['pages']} page(s) but 0 extracted text characters{_note}")
    elif (
        parsed
        and info["pages"] > 0
        and (0 < info["chars"] < 500 or (info["pages"] >= 2 and 0 < info["chars"] < 900))
        and SUBSTANTIVE_PDF_RE.search(os.path.basename(str(label).rsplit("::", 1)[-1]))
    ):
        add_warning(
            label,
            "STUB_PDF_WARNING",
            f"Substantive PDF has only {info['chars']} extracted text characters across {info['pages']} page(s); verify complete derivations, load inputs, and check summaries are included rather than a terse stub.",
        )
    extracted_texts[label] = text[:200000]
    check_placeholders(label, text)
    return info

def audit_docx(path, label):
    info = {"paragraphs": 0, "tables": 0, "chars": 0}
    if not zipfile.is_zipfile(path):
        add_defect(label, "CORRUPT_DOCX", "File is not a valid DOCX/ZIP archive")
        return info
    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                add_defect(label, "CORRUPT_DOCX", f"Corrupt DOCX ZIP member: {bad}")
                return info
    except Exception as exc:
        add_defect(label, "CORRUPT_DOCX", f"Failed to verify DOCX archive: {exc}")
        return info
    text = ""
    parsed = False
    try:
        import docx
        try:
            doc = docx.Document(path)
            parts = [p.text for p in doc.paragraphs if p.text]
            for tbl in doc.tables:
                for row in tbl.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells))
            for sec in getattr(doc, "sections", ()):
                for hf in (getattr(sec, "header", None), getattr(sec, "footer", None)):
                    if hf is None:
                        continue
                    for p in getattr(hf, "paragraphs", ()):
                        if p.text:
                            parts.append(p.text)
                    for tbl in getattr(hf, "tables", ()):
                        for row in tbl.rows:
                            parts.append(" | ".join(c.text.strip() for c in row.cells))
            info["paragraphs"] = len(doc.paragraphs)
            info["tables"] = len(doc.tables)
            text = "\n".join(parts)
            parsed = True
        except Exception as exc:
            add_defect(label, "CORRUPT_DOCX", f"python-docx failed to open DOCX: {exc}")
            return info
    except ImportError:
        pass
    if not parsed:
        try:
            with zipfile.ZipFile(path, "r") as zf:
                xml_parts = [zf.read("word/document.xml")]
                for name in sorted(zf.namelist()):
                    if name.startswith(("word/header", "word/footer")) and name.endswith(".xml"):
                        xml_parts.append(zf.read(name))
            chunks = []
            for xml_bytes in xml_parts:
                root = ET.fromstring(xml_bytes)
                chunks.extend(t.strip() for t in root.itertext() if t and t.strip())
            text = " ".join(chunks)
        except Exception as exc:
            add_defect(label, "CORRUPT_DOCX", f"Failed to read word/document.xml: {exc}")
            return info
    info["chars"] = len(text.strip())
    if info["chars"] == 0:
        add_defect(label, "EMPTY_DOCX", "DOCX contains no extractable text")
    extracted_texts[label] = text[:200000]
    check_placeholders(label, text)
    return info

def check_json_graph_refs(obj, label, defect_cb, depth=0):
    if depth > 4:
        return
    NODE_KEYS = ("nodes", "vertices", "elements", "components")
    EDGE_KEYS = ("edges", "links", "connections")
    ID_KEYS = ("id", "name", "key", "node_id")
    PAIR_KEYS = (
        ("u", "v"),
        ("from", "to"),
        ("source", "target"),
        ("src", "dst"),
        ("start", "end"),
        ("node_a", "node_b"),
        ("a", "b"),
    )
    if isinstance(obj, dict):
        node_coll = next((obj[k] for k in NODE_KEYS if k in obj and isinstance(obj[k], (list, dict))), None)
        edge_coll = next((obj[k] for k in EDGE_KEYS if k in obj and isinstance(obj[k], list)), None)
        if node_coll is not None and edge_coll is not None:
            node_ids = set()
            if isinstance(node_coll, dict):
                for nk in list(node_coll.keys())[:500]:
                    if isinstance(nk, str) and nk.strip():
                        node_ids.add(nk.strip())
            else:
                for item in node_coll[:500]:
                    if isinstance(item, str) and item.strip():
                        node_ids.add(item.strip())
                    elif isinstance(item, dict):
                        for idk in ID_KEYS:
                            val = item.get(idk)
                            if isinstance(val, str) and val.strip():
                                node_ids.add(val.strip())
                                break
            if node_ids:
                dangling = []
                for edge in edge_coll[:500]:
                    endpoints = []
                    if isinstance(edge, (list, tuple)) and len(edge) == 2:
                        endpoints.extend(edge)
                    elif isinstance(edge, dict):
                        eps = edge.get("endpoints")
                        if isinstance(eps, (list, tuple)):
                            endpoints.extend(eps[:10])
                        for ka, kb in PAIR_KEYS:
                            if ka in edge:
                                endpoints.append(edge.get(ka))
                            if kb in edge:
                                endpoints.append(edge.get(kb))
                    for ep in endpoints:
                        if isinstance(ep, str) and ep.strip() and ep.strip() not in node_ids:
                            ep_s = ep.strip()
                            if ep_s not in dangling:
                                dangling.append(ep_s)
                                if len(dangling) >= 8:
                                    break
                    if len(dangling) >= 8:
                        break
                if dangling:
                    defect_cb(
                        label,
                        "JSON_GRAPH_DANGLING_REF",
                        f"Graph edge endpoint(s) not declared in nodes: {dangling[:8]}",
                    )
        for v in list(obj.values())[:100]:
            if isinstance(v, (dict, list)):
                check_json_graph_refs(v, label, defect_cb, depth + 1)
    elif isinstance(obj, list):
        for item in obj[:50]:
            if isinstance(item, (dict, list)):
                check_json_graph_refs(item, label, defect_cb, depth + 1)

def _collect_json_template_placeholders(obj, hits, depth=0, loc="$"):
    if depth > 5 or len(hits) >= 10:
        return
    if isinstance(obj, str):
        s = obj.strip()
        if s and (TEMPLATE_ANGLE_RE.search(s) or TEMPLATE_CHOICE_RE.fullmatch(s)):
            hits.append(f"{loc}={s[:60]}")
    elif isinstance(obj, dict):
        for k, v in list(obj.items())[:100]:
            if len(hits) >= 10:
                break
            _collect_json_template_placeholders(v, hits, depth + 1, f"{loc}.{k}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj[:50]):
            if len(hits) >= 10:
                break
            _collect_json_template_placeholders(item, hits, depth + 1, f"{loc}[{i}]")

def _extract_scenario_util(val, depth=0):
    if depth > 2:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        fv = float(val)
        return fv if 0.0 < fv <= 100.0 else None
    if isinstance(val, dict):
        best = None
        for k, v in list(val.items())[:40]:
            ks = str(k).strip()
            if UTIL_KEY_RE.fullmatch(ks) and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                fv = float(v)
                if 0.0 < fv <= 100.0 and (best is None or fv > best):
                    best = fv
            elif isinstance(v, dict):
                sub = _extract_scenario_util(v, depth + 1)
                if sub is not None and (best is None or sub > best):
                    best = sub
        return best
    return None

def _check_json_design_consistency(obj, label, gov_hits, viol_hits, is_review=False, depth=0, loc="$"):
    if depth > 5 or (len(gov_hits) >= 6 and len(viol_hits) >= 8):
        return
    if isinstance(obj, dict):
        gov_val = None
        gov_key = None
        _j_demands = {}
        _j_caps = {}
        for k, v in list(obj.items())[:100]:
            ks = str(k).strip()
            if gov_val is None and GOV_CASE_KEY_RE.fullmatch(ks) and isinstance(v, str) and v.strip():
                gov_val = v.strip()
                gov_key = ks
            if not is_review and len(viol_hits) < 8:
                if CHECK_STATUS_KEY_RE.fullmatch(ks):
                    if v is False or (isinstance(v, str) and v.strip().lower() in FAIL_STATUS_TOKENS):
                        viol_hits.append(f"{loc}.{ks}={v!r}")
                elif UTIL_KEY_RE.fullmatch(ks) and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                    ulim = 100.1 if ks.lower().endswith(("pct", "percent")) else 1.001
                    if float(v) > ulim:
                        viol_hits.append(f"{loc}.{ks}={float(v):.4g}>{ulim:g}")
                elif MARGIN_KEY_RE.fullmatch(ks) and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                    if float(v) < -1e-6:
                        viol_hits.append(f"{loc}.{ks}={float(v):.4g}<0")
                elif isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                    _md = DEMAND_PAIR_RE.fullmatch(ks)
                    if _md:
                        _pk = ((_md.group(1) or "").lower(), (_md.group(2) or "").lower())
                        _j_demands[_pk] = (ks, float(v))
                    else:
                        _mc = CAP_PAIR_RE.fullmatch(ks)
                        if _mc:
                            _pk = ((_mc.group(1) or "").lower(), (_mc.group(2) or "").lower())
                            _j_caps[_pk] = (ks, float(v))
        if not is_review and len(viol_hits) < 8 and _j_demands and _j_caps:
            for _pk, (_dk, _dv) in _j_demands.items():
                if _pk in _j_caps and len(viol_hits) < 8:
                    _ck, _cv = _j_caps[_pk]
                    if _cv > 0.0 and _dv > _cv * 1.001:
                        viol_hits.append(f"{loc}.{_dk}={_dv:.4g}>{_ck}={_cv:.4g}")
        if gov_val and len(gov_hits) < 6:
            scen_maps = []
            for sk in ("scenarios", "cases", "load_cases", "by_scenario", "scenario_checks", "scenario_results", "utilization_by_scenario", "dcr_by_scenario", "checks"):
                sv = obj.get(sk)
                if isinstance(sv, dict) and len(sv) >= 2:
                    scen_maps.append(sv)
            if not scen_maps and len(obj) >= 3:
                scen_maps.append(obj)
            for sm in scen_maps:
                utils = {}
                for mk, mv in list(sm.items())[:60]:
                    mks = str(mk).strip()
                    if mks == gov_key:
                        continue
                    u = _extract_scenario_util(mv)
                    if u is not None:
                        utils[mks.upper()] = (mks, u)
                g_up = gov_val.upper()
                if len(utils) >= 2 and g_up in utils:
                    best_up, (best_raw, best_u) = max(utils.items(), key=lambda kv: kv[1][1])
                    rep_u = utils[g_up][1]
                    if best_u > rep_u + 0.005:
                        gov_hits.append(
                            f"{loc}.{gov_key}='{gov_val}' ({rep_u:.4g}) < max '{best_raw}' ({best_u:.4g})"
                        )
                        break
        for k, v in list(obj.items())[:100]:
            if isinstance(v, (dict, list)):
                _check_json_design_consistency(v, label, gov_hits, viol_hits, is_review=is_review, depth=depth + 1, loc=f"{loc}.{k}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj[:60]):
            if isinstance(item, (dict, list)):
                _check_json_design_consistency(item, label, gov_hits, viol_hits, is_review=is_review, depth=depth + 1, loc=f"{loc}[{i}]")

def audit_json(path, label):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        def bad_const(c):
            raise ValueError(f"non-standard JSON constant {c}")
        parsed = json.loads(raw, parse_constant=bad_const)
        extracted_texts[label] = raw[:200000]
        check_placeholders(label, raw)
        check_json_graph_refs(parsed, label, add_defect)
        contract = _template_contract_for(label)
        if contract is not None and isinstance(contract["sheets"].get("_json_keys"), list):
            req_keys = [str(k) for k in contract["sheets"]["_json_keys"]]
            if not isinstance(parsed, dict):
                add_defect(
                    label,
                    "JSON_TEMPLATE_SCHEMA_MISMATCH",
                    f"Top-level JSON object expected matching template key(s): {req_keys[:12]}",
                )
            else:
                missing_keys = [k for k in req_keys if k not in parsed]
                if missing_keys:
                    add_defect(
                        label,
                        "JSON_TEMPLATE_SCHEMA_MISMATCH",
                        f"JSON is missing required template top-level key(s): {missing_keys[:12]}",
                    )
                key_types = contract["sheets"].get("_json_key_types")
                if isinstance(key_types, dict):
                    for tk, expected_t in key_types.items():
                        if tk not in parsed or parsed[tk] is None:
                            continue
                        if expected_t == "dict" and not isinstance(parsed[tk], dict):
                            add_defect(
                                label,
                                "JSON_TEMPLATE_TYPE_MISMATCH",
                                f"Key '{tk}' must be a JSON object (dict) per template, got {type(parsed[tk]).__name__}",
                            )
                        elif expected_t == "list" and not isinstance(parsed[tk], list):
                            add_defect(
                                label,
                                "JSON_TEMPLATE_TYPE_MISMATCH",
                                f"Key '{tk}' must be a JSON array (list) per template, got {type(parsed[tk]).__name__}",
                            )
                nested_dict_keys = contract["sheets"].get("_json_nested_dict_keys")
                if isinstance(nested_dict_keys, list):
                    for nk in nested_dict_keys:
                        if isinstance(parsed.get(nk), dict):
                            bad_children = [
                                str(ck)
                                for ck, cv in list(parsed[nk].items())[:20]
                                if not isinstance(cv, dict)
                            ]
                            if bad_children:
                                add_defect(
                                    label,
                                    "JSON_TEMPLATE_TYPE_MISMATCH",
                                    f"Key '{nk}' entries must be JSON objects (dict) per template; non-object entries: {bad_children[:6]}",
                                )
                nested_req_keys = contract["sheets"].get("_json_nested_required_keys")
                if contract.get("strict") and isinstance(nested_req_keys, dict):
                    for nk, req_children in nested_req_keys.items():
                        if not isinstance(parsed.get(nk), dict) or not isinstance(req_children, list):
                            continue
                        missing_children = [
                            str(ck)
                            for ck in req_children
                            if str(ck) not in parsed[nk] or not isinstance(parsed[nk].get(str(ck)), dict)
                        ]
                        if missing_children:
                            add_defect(
                                label,
                                "JSON_TEMPLATE_MISSING_NESTED_KEY",
                                f"Strict template key '{nk}' is missing required object sub-key(s): {missing_children[:10]}",
                            )
        tmpl_hits = []
        _collect_json_template_placeholders(parsed, tmpl_hits)
        if tmpl_hits:
            add_defect(
                label,
                "JSON_TEMPLATE_PLACEHOLDER",
                f"Unfilled template placeholder(s) remain in JSON: {tmpl_hits[:8]}",
            )
        gov_hits = []
        viol_hits = []
        _bn_json = os.path.basename(str(label).rsplit("::", 1)[-1])
        # Audit JSON constraint/requirement registers (top-level or nested list) for coverage,
        # nicknames, pointer values, generic scope, and active source-document citations.
        def _audit_json_reg_array(reg_name, arr):
            dict_rows = [r for r in arr if isinstance(r, dict)]
            n_rows = len(dict_rows)
            is_flog = bool(FINDINGS_LOG_RE.search(f"{_bn_json} {reg_name}"))
            if n_rows == 0:
                add_warning(
                    label,
                    "REGISTER_EMPTY_SHEET_WARNING",
                    f"JSON register '{reg_name}' has 0 populated row(s); populate EVERY governing constraint, code clause, catalog limit, and site/RFI finding with verbatim source document IDs before finalizing.",
                )
                return
            if not is_flog and 0 < n_rows < 15:
                add_warning(
                    label,
                    "REGISTER_LOW_COVERAGE_WARNING",
                    f"JSON register '{reg_name}' has only {n_rows} populated row(s); verify ALL 4 classes (physical hard limits, soft/cost targets, deliverable rules, and governing judgment overrides/exclusions) used in calculations are traced with verbatim source IDs (do not pad speculative rows).",
                )
            j_nick = []
            j_ptr = []
            j_srcs = set()
            j_src_rows = 0
            j_scopes = {}
            for ri, row in enumerate(dict_rows[:400], 1):
                for rk, rv in row.items():
                    rks = str(rk).strip()
                    if not rks or OPTIONAL_COL_RE.search(rks) or rv is None:
                        continue
                    rvs = ", ".join(str(x).strip() for x in rv if str(x).strip()) if isinstance(rv, list) else str(rv).strip()
                    if not rvs:
                        continue
                    if SOURCE_DOC_COL_RE.search(rks):
                        j_src_rows += 1
                        j_srcs.add(rvs.lower())
                        if len(j_nick) < 6 and INFORMAL_DOC_NICKNAME_RE.fullmatch(rvs):
                            j_nick.append(f"{reg_name}[{ri}].{rks}='{rvs}'")
                    if VALUE_COL_RE.fullmatch(rks) and len(j_ptr) < 6 and POINTER_VALUE_RE.fullmatch(rvs):
                        j_ptr.append(f"{reg_name}[{ri}].{rks}='{rvs}'")
                    if SCOPE_COL_RE.fullmatch(rks):
                        j_scopes.setdefault(rks, []).append(rvs)
            if n_rows >= 3 and j_nick:
                add_warning(
                    label,
                    "REGISTER_NICKNAME_WARNING",
                    f"JSON register '{reg_name}' uses informal source/document nickname(s) ({', '.join(j_nick[:6])}); replace with verbatim official document numbers/filenames/drawing IDs to protect register precision.",
                )
            if n_rows >= 5 and j_src_rows >= 5 and len(j_srcs) <= 2:
                add_warning(
                    label,
                    "REGISTER_SINGLE_SOURCE_WARNING",
                    f"JSON register '{reg_name}' cites only {len(j_srcs)} distinct source document(s) across {j_src_rows} rows; verify all governing drawings, specs, addenda, RFIs, and code clauses across the project package are enumerated.",
                )
            if len(j_ptr) >= 2:
                add_warning(
                    label,
                    "REGISTER_POINTER_VALUE_WARNING",
                    f"JSON register '{reg_name}' contains pointer/non-numeric value(s) ({', '.join(j_ptr[:6])}); replace table/drawing pointers with explicit atomic numeric limits and units.",
                )
            for _shdr, _svals in j_scopes.items():
                if len(_svals) >= 5:
                    _gen_vals = [_v for _v in _svals if GENERIC_SCOPE_WORD_RE.fullmatch(_v)]
                    _has_struct = any(re.search(r"\d|[A-Z]{2,}|[-_]", _v) for _v in _svals)
                    if not _has_struct and len(_gen_vals) >= 0.80 * len(_svals):
                        add_warning(
                            label,
                            "REGISTER_GENERIC_SCOPE_WARNING",
                            f"JSON register '{reg_name}' field '{_shdr}' uses generic labels ({', '.join(sorted(set(_gen_vals))[:6])}) on {len(_gen_vals)}/{len(_svals)} rows with no structured item/zone/circuit/scenario IDs; bind each row to exact applicable IDs.",
                        )
            try:
                register_texts.append(json.dumps(dict_rows[:400], ensure_ascii=False)[:200000])
            except Exception:
                pass

        if isinstance(parsed, list) and CONSTRAINT_REG_RE.search(_bn_json):
            if not parsed or all(isinstance(x, dict) for x in parsed[:5]):
                _audit_json_reg_array(_bn_json, parsed)
        elif isinstance(parsed, dict):
            for _jk, _jv in list(parsed.items())[:80]:
                if isinstance(_jv, list) and JSON_REGISTER_KEY_RE.fullmatch(str(_jk).strip()):
                    if not _jv or any(isinstance(x, dict) for x in _jv[:5]):
                        _audit_json_reg_array(str(_jk).strip(), _jv)
                elif isinstance(_jv, dict):
                    for _sjk, _sjv in list(_jv.items())[:40]:
                        if isinstance(_sjv, list) and JSON_REGISTER_KEY_RE.fullmatch(str(_sjk).strip()):
                            if not _sjv or any(isinstance(x, dict) for x in _sjv[:5]):
                                _audit_json_reg_array(f"{_jk}.{_sjk}", _sjv)
        _check_json_design_consistency(
            parsed,
            label,
            gov_hits,
            viol_hits,
            is_review=bool(REVIEW_OR_LOG_RE.search(_bn_json)),
        )
        if gov_hits:
            add_warning(
                label,
                "GOVERNING_CASE_INCONSISTENCY_WARNING",
                f"JSON governing scenario/case does not match max utilization across all checked scenarios: {'; '.join(gov_hits[:4])}. Recompute governing case as global argmax across ALL active load/operating scenarios.",
            )
        if viol_hits:
            add_warning(
                label,
                "DESIGN_CHECK_VIOLATION_WARNING",
                f"JSON deliverable self-reports failing check(s), utilization > 1.0, or negative margin(s): {', '.join(viol_hits[:6])}. Satisfy 100% of hard physical constraints (margin >= 0) before finalizing.",
            )
        return {"valid": True}
    except Exception as exc:
        add_defect(label, "INVALID_JSON", f"JSON parse error: {exc}")
        return {"valid": False}

def audit_csv(path, label):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            raw = fh.read()
        rows = list(csv.reader(raw.splitlines()))
        if not rows:
            add_defect(label, "EMPTY_CSV", "CSV has 0 rows")
        else:
            tmpl_hits = []
            headers = {}
            populated = {}
            for c_idx, hval in enumerate(rows[0]):
                hs = str(hval or "").strip()
                if len(hs) >= 2:
                    headers[c_idx] = hs
                    populated[c_idx] = 0
            data_rows = 0
            nickname_hits = []
            pointer_hits = []
            reg_sources = set()
            reg_src_rows = 0
            scope_vals_by_col = {}
            is_constraint_csv = bool(CONSTRAINT_REG_RE.search(label))
            _bn_csv = os.path.basename(str(label).rsplit("::", 1)[-1])
            is_review_csv = bool(is_constraint_csv or REVIEW_OR_LOG_RE.search(_bn_csv))
            design_viol_hits = []
            gov_mismatch_hits = []
            for r_idx, row in enumerate(rows[1:], 2):
                if any(str(cell or "").strip() != "" for cell in row):
                    data_rows += 1
                    _csv_gov = None
                    _csv_scens = {}
                    _csv_demands = {}
                    _csv_caps = {}
                    for c_idx, cell in enumerate(row):
                        cs = str(cell or "").strip()
                        if cs:
                            if c_idx in populated:
                                populated[c_idx] += 1
                            if len(tmpl_hits) < 10 and (
                                TEMPLATE_ANGLE_RE.search(cs) or TEMPLATE_CHOICE_RE.fullmatch(cs)
                            ):
                                tmpl_hits.append(f"R{r_idx}C{c_idx + 1}={cs[:60]}")
                            if not is_review_csv and c_idx in headers:
                                _ch = headers[c_idx].strip()
                                if len(design_viol_hits) < 8:
                                    if CHECK_STATUS_KEY_RE.fullmatch(_ch) and cs.lower() in FAIL_STATUS_TOKENS:
                                        design_viol_hits.append(f"R{r_idx} '{_ch}'='{cs}'")
                                    elif UTIL_KEY_RE.fullmatch(_ch):
                                        try:
                                            _fv = float(cs.rstrip("%"))
                                            _ulim = 100.1 if (_ch.lower().endswith(("pct", "percent")) or cs.endswith("%")) else 1.001
                                            if math.isfinite(_fv) and _fv > _ulim:
                                                design_viol_hits.append(f"R{r_idx} '{_ch}'={_fv:.4g}>{_ulim:g}")
                                        except ValueError:
                                            pass
                                    elif MARGIN_KEY_RE.fullmatch(_ch):
                                        try:
                                            _fv = float(cs)
                                            if math.isfinite(_fv) and _fv < -1e-6:
                                                design_viol_hits.append(f"R{r_idx} '{_ch}'={_fv:.4g}<0")
                                        except ValueError:
                                            pass
                                    else:
                                        _md = DEMAND_PAIR_RE.fullmatch(_ch)
                                        if _md:
                                            try:
                                                _fv = float(cs)
                                                if math.isfinite(_fv):
                                                    _csv_demands[((_md.group(1) or "").lower(), (_md.group(2) or "").lower())] = (_ch, _fv)
                                            except ValueError:
                                                pass
                                        else:
                                            _mc = CAP_PAIR_RE.fullmatch(_ch)
                                            if _mc:
                                                try:
                                                    _fv = float(cs)
                                                    if math.isfinite(_fv):
                                                        _csv_caps[((_mc.group(1) or "").lower(), (_mc.group(2) or "").lower())] = (_ch, _fv)
                                                except ValueError:
                                                    pass
                                if GOV_CASE_KEY_RE.fullmatch(_ch):
                                    _csv_gov = cs
                                _msu = SCENARIO_UTIL_COL_RE.fullmatch(_ch)
                                if _msu:
                                    try:
                                        _fv = float(cs.rstrip("%"))
                                        if math.isfinite(_fv) and 0.0 <= _fv <= 100.0:
                                            _csv_scens[_msu.group(1).upper()] = _fv
                                    except ValueError:
                                        pass
                            if is_constraint_csv and c_idx in headers and not OPTIONAL_COL_RE.search(headers[c_idx]):
                                hdr_c = headers[c_idx]
                                if SOURCE_DOC_COL_RE.search(hdr_c):
                                    reg_src_rows += 1
                                    reg_sources.add(cs.lower())
                                    if len(nickname_hits) < 6 and INFORMAL_DOC_NICKNAME_RE.fullmatch(cs):
                                        nickname_hits.append(f"R{r_idx}C{c_idx + 1}='{cs}'")
                                if VALUE_COL_RE.fullmatch(hdr_c.strip()) and len(pointer_hits) < 6 and POINTER_VALUE_RE.fullmatch(cs):
                                    pointer_hits.append(f"R{r_idx}C{c_idx + 1}='{cs}'")
                                if SCOPE_COL_RE.fullmatch(hdr_c.strip()):
                                    scope_vals_by_col.setdefault(hdr_c.strip(), []).append(cs)
                    if len(design_viol_hits) < 8 and _csv_demands and _csv_caps:
                        for _pk, (_dh, _dv) in _csv_demands.items():
                            if _pk in _csv_caps and len(design_viol_hits) < 8:
                                _ch, _cv = _csv_caps[_pk]
                                if _cv > 0.0 and _dv > _cv * 1.001:
                                    design_viol_hits.append(f"R{r_idx} '{_dh}'={_dv:.4g}>'{_ch}'={_cv:.4g}")
                    if _csv_gov and len(_csv_scens) >= 2 and len(gov_mismatch_hits) < 6:
                        _gk = _csv_gov.upper()
                        if _gk in _csv_scens:
                            _bk, _bv = max(_csv_scens.items(), key=lambda kv: kv[1])
                            if _bv > _csv_scens[_gk] + 0.005:
                                gov_mismatch_hits.append(f"R{r_idx}: reported '{_csv_gov}' ({_csv_scens[_gk]:.4g}) < max '{_bk}' ({_bv:.4g})")
            if design_viol_hits:
                add_warning(
                    label,
                    "DESIGN_CHECK_VIOLATION_WARNING",
                    f"CSV deliverable self-reports failing check(s), utilization > 1.0, or negative margin(s): {', '.join(design_viol_hits[:6])}. Satisfy 100% of hard physical constraints (margin >= 0) before finalizing.",
                )
            if gov_mismatch_hits:
                add_warning(
                    label,
                    "GOVERNING_CASE_INCONSISTENCY_WARNING",
                    f"CSV governing scenario/case does not match max utilization across all checked scenarios: {'; '.join(gov_mismatch_hits[:4])}. Recompute governing case as global argmax across ALL active load/operating scenarios.",
                )
            if tmpl_hits:
                add_defect(label, "CSV_TEMPLATE_PLACEHOLDER", f"Unfilled template placeholder(s) remain: {tmpl_hits[:8]}")
            if REGISTER_NAME_RE.search(label) and data_rows >= 5 and len(headers) >= 3:
                blank_cols = []
                for c_idx, hdr in headers.items():
                    if OPTIONAL_COL_RE.search(hdr):
                        continue
                    blank = data_rows - populated.get(c_idx, 0)
                    if blank / data_rows >= 0.80:
                        blank_cols.append(f"'{hdr}' ({blank}/{data_rows} data rows blank)")
                if blank_cols:
                    add_defect(
                        label,
                        "CSV_REGISTER_BLANK_COLUMN",
                        f"Register/schedule column(s) >=80% blank (check for shifted columns or omitted fields): {blank_cols[:6]}",
                    )
            if (
                is_constraint_csv
                and not FINDINGS_LOG_RE.search(_bn_csv)
                and len(headers) >= 3
                and 0 < data_rows < 15
            ):
                add_warning(
                    label,
                    "REGISTER_LOW_COVERAGE_WARNING",
                    f"Register/compliance sheet '{os.path.basename(label)}' has only {data_rows} populated data row(s); verify ALL 4 classes (physical hard limits, soft/cost targets, deliverable rules, and governing judgment overrides/exclusions) used in calculations are traced with verbatim source IDs (do not pad speculative rows).",
                )
            if is_constraint_csv and data_rows >= 3 and nickname_hits:
                add_warning(
                    label,
                    "REGISTER_NICKNAME_WARNING",
                    f"Register/compliance CSV '{os.path.basename(label)}' uses informal source/document nickname(s) ({', '.join(nickname_hits[:6])}); replace with verbatim official document numbers/filenames/drawing IDs to protect register precision.",
                )
            if is_constraint_csv and data_rows >= 5 and reg_src_rows >= 5 and len(reg_sources) <= 2:
                add_warning(
                    label,
                    "REGISTER_SINGLE_SOURCE_WARNING",
                    f"Register/compliance CSV '{os.path.basename(label)}' cites only {len(reg_sources)} distinct source document(s) across {reg_src_rows} rows; verify all governing drawings, specs, addenda, RFIs, and code clauses across the project package are enumerated.",
                )
            if is_constraint_csv and len(pointer_hits) >= 2:
                add_warning(
                    label,
                    "REGISTER_POINTER_VALUE_WARNING",
                    f"Register/compliance CSV '{os.path.basename(label)}' contains pointer/non-numeric value(s) ({', '.join(pointer_hits[:6])}); replace table/drawing pointers with explicit atomic numeric limits and units.",
                )
            if is_constraint_csv and scope_vals_by_col:
                for _shdr, _svals in scope_vals_by_col.items():
                    if len(_svals) >= 5:
                        _gen_vals = [_v for _v in _svals if GENERIC_SCOPE_WORD_RE.fullmatch(_v)]
                        _has_struct = any(re.search(r"\d|[A-Z]{2,}|[-_]", _v) for _v in _svals)
                        if not _has_struct and len(_gen_vals) >= 0.80 * len(_svals):
                            add_warning(
                                label,
                                "REGISTER_GENERIC_SCOPE_WARNING",
                                f"Register/compliance column '{_shdr}' uses generic labels ({', '.join(sorted(set(_gen_vals))[:6])}) on {len(_gen_vals)}/{len(_svals)} rows with no structured item/zone/circuit/scenario IDs; if sibling deliverables enumerate specific IDs, bind each row to exact applicable IDs.",
                            )
            contract = _template_contract_for(label)
            if contract is not None and isinstance(contract["sheets"].get("_csv"), list):
                got_csv_hdrs = {h.strip().lower() for h in headers.values() if h.strip()}
                missing_csv = [
                    str(h).strip()
                    for h in contract["sheets"]["_csv"]
                    if len(str(h).strip()) >= 2 and str(h).strip().lower() not in got_csv_hdrs
                ]
                if missing_csv:
                    add_defect(
                        label,
                        "CSV_TEMPLATE_SCHEMA_MISMATCH",
                        f"CSV is missing required template column(s): {missing_csv[:8]}",
                    )
        extracted_texts[label] = raw[:200000]
        if rows and is_constraint_csv and data_rows >= 1:
            register_texts.append(raw[:200000])
        check_placeholders(label, raw)
        return {"rows": len(rows), "cols": len(rows[0]) if rows else 0}
    except Exception as exc:
        add_defect(label, "INVALID_CSV", f"CSV parse error: {exc}")
        return {"valid": False}

def audit_py(path, label):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        ast.parse(src, filename=path)
        extracted_texts[label] = src[:200000]
        info = {"syntax_ok": True, "lines": len(src.splitlines())}
        if (
            not read_only
            and re.search(r"\bimport\s+(?:ifcopenshell|ezdxf)\b|\bfrom\s+(?:ifcopenshell|ezdxf)\b", src)
            and "__main__" in src
            and not re.search(r"\b(rmtree|os\.remove|os\.unlink|subprocess\.|os\.system)\b", src)
        ):
            gen_ext = ".ifc" if "ifcopenshell" in src else ".dxf"
            try:
                with tempfile.TemporaryDirectory(prefix="ple_gen_") as td:
                    os.makedirs(os.path.join(td, "output"), exist_ok=True)
                    tmp_out = os.path.join(td, "generated" + gen_ext)
                    proc = subprocess.run(
                        [sys.executable, path, tmp_out],
                        cwd=td,
                        capture_output=True,
                        text=True,
                        timeout=25,
                    )
                    if proc.returncode != 0:
                        err_tail = (proc.stderr or proc.stdout or "").strip()[-240:]
                        add_defect(
                            label,
                            "PYTHON_GENERATOR_EXEC_ERROR",
                            f"Generator script exited rc={proc.returncode}: {err_tail}",
                        )
                    else:
                        gen_target = None
                        if os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
                            gen_target = tmp_out
                        else:
                            for dp, dnames, fns in os.walk(td):
                                dnames.sort()
                                for fn in sorted(fns):
                                    if fn.lower().endswith(gen_ext):
                                        cand = os.path.join(dp, fn)
                                        if not os.path.islink(cand) and os.path.isfile(cand) and os.path.getsize(cand) > 0:
                                            gen_target = cand
                                            break
                                if gen_target is not None:
                                    break
                        if gen_target is not None:
                            rel_gen = os.path.relpath(gen_target, td).replace(os.sep, "/")
                            if gen_ext == ".ifc":
                                info["generated_audit"] = audit_ifc(gen_target, f"{label}::{rel_gen}")
                            else:
                                info["generated_audit"] = audit_dxf(gen_target, f"{label}::{rel_gen}")
            except subprocess.TimeoutExpired:
                add_defect(
                    label,
                    "PYTHON_GENERATOR_EXEC_ERROR",
                    "Generator script timed out after 25s when producing output.",
                )
            except Exception as g_exc:
                add_warning(label, "PYTHON_GENERATOR_AUDIT_SKIPPED", f"Could not execute generator: {str(g_exc)[:160]}")
        return info
    except SyntaxError as exc:
        add_defect(label, "PYTHON_SYNTAX_ERROR", f"Syntax error line {exc.lineno}: {exc.msg}")
        return {"syntax_ok": False}
    except (UnicodeDecodeError, ValueError, OSError) as exc:
        add_defect(label, "CORRUPT_PYTHON", f"Unreadable Python file: {exc}")
        return {"syntax_ok": False}

def audit_xml(path, label):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        ET.fromstring(raw)
        extracted_texts[label] = raw[:200000]
        check_placeholders(label, raw)
        return {"valid": True, "chars": len(raw)}
    except Exception as exc:
        add_defect(label, "INVALID_XML", f"XML parse error: {exc}")
        return {"valid": False}

def _butt_strip_intersects_aabb_2d(x1, y1, x2, y2, half_w, bx0, by0, bx1, by1, eps=0.05):
    dx = x2 - x1
    dy = y2 - y1
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return False
    if bx0 > bx1:
        bx0, bx1 = bx1, bx0
    if by0 > by1:
        by0, by1 = by1, by0
    if (bx1 - bx0) > 2.0 * eps and (by1 - by0) > 2.0 * eps:
        sx0, sy0, sx1, sy1 = bx0 + eps, by0 + eps, bx1 - eps, by1 - eps
    else:
        sx0, sy0, sx1, sy1 = bx0, by0, bx1, by1
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux
    hw = max(0.0, half_w)
    rc = (
        (x1 + hw * nx, y1 + hw * ny),
        (x1 - hw * nx, y1 - hw * ny),
        (x2 + hw * nx, y2 + hw * ny),
        (x2 - hw * nx, y2 - hw * ny),
    )
    bc = ((sx0, sy0), (sx0, sy1), (sx1, sy0), (sx1, sy1))
    for ax, ay in ((1.0, 0.0), (0.0, 1.0), (ux, uy), (nx, ny)):
        rp = [px * ax + py * ay for px, py in rc]
        bp = [px * ax + py * ay for px, py in bc]
        if max(rp) <= min(bp) or max(bp) <= min(rp):
            return False
    return True

def _point_to_aabb_dist_2d(px, py, bx0, by0, bx1, by1):
    dx = max(bx0 - px, 0.0, px - bx1)
    dy = max(by0 - py, 0.0, py - by1)
    return math.hypot(dx, dy)

def _seg_intersects_seg_2d(ax, ay, bx, by, cx, cy, dx, dy):
    def _cross(ux, uy, vx, vy):
        return ux * vy - uy * vx
    d1 = _cross(dx - cx, dy - cy, ax - cx, ay - cy)
    d2 = _cross(dx - cx, dy - cy, bx - cx, by - cy)
    d3 = _cross(bx - ax, by - ay, cx - ax, cy - ay)
    d4 = _cross(bx - ax, by - ay, dx - ax, dy - ay)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)):
        return True
    def _on(px, py, qx, qy, rx, ry):
        return min(px, rx) - 1e-12 <= qx <= max(px, rx) + 1e-12 and min(py, ry) - 1e-12 <= qy <= max(py, ry) + 1e-12
    if abs(d1) <= 1e-12 and _on(cx, cy, ax, ay, dx, dy):
        return True
    if abs(d2) <= 1e-12 and _on(cx, cy, bx, by, dx, dy):
        return True
    if abs(d3) <= 1e-12 and _on(ax, ay, cx, cy, bx, by):
        return True
    if abs(d4) <= 1e-12 and _on(ax, ay, dx, dy, bx, by):
        return True
    return False

def _point_to_seg_dist_2d(px, py, x1, y1, x2, y2):
    vx, vy = x2 - x1, y2 - y1
    l2 = vx * vx + vy * vy
    if l2 <= 1e-18:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / l2))
    return math.hypot(px - (x1 + t * vx), py - (y1 + t * vy))

def _segment_to_aabb_dist_2d(x1, y1, x2, y2, bx0, by0, bx1, by1):
    if bx0 > bx1:
        bx0, bx1 = bx1, bx0
    if by0 > by1:
        by0, by1 = by1, by0
    if (bx0 <= x1 <= bx1 and by0 <= y1 <= by1) or (bx0 <= x2 <= bx1 and by0 <= y2 <= by1):
        return 0.0
    corners = ((bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1))
    for i in range(4):
        cx, cy = corners[i]
        dx, dy = corners[(i + 1) % 4]
        if _seg_intersects_seg_2d(x1, y1, x2, y2, cx, cy, dx, dy):
            return 0.0
    best = min(
        _point_to_aabb_dist_2d(x1, y1, bx0, by0, bx1, by1),
        _point_to_aabb_dist_2d(x2, y2, bx0, by0, bx1, by1),
    )
    for cx, cy in corners:
        best = min(best, _point_to_seg_dist_2d(cx, cy, x1, y1, x2, y2))
    return best

def _seg_intersects_aabb_shrunk_2d(x1, y1, x2, y2, bx0, by0, bx1, by1, inset=1.0):
    if bx0 > bx1:
        bx0, bx1 = bx1, bx0
    if by0 > by1:
        by0, by1 = by1, by0
    if (bx1 - bx0) <= 2.0 * inset or (by1 - by0) <= 2.0 * inset:
        return False
    sx0, sy0, sx1, sy1 = bx0 + inset, by0 + inset, bx1 - inset, by1 - inset
    dx, dy = x2 - x1, y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - sx0), (dx, sx1 - x1), (-dy, y1 - sy0), (dy, sy1 - y1)):
        if abs(p) < 1e-12:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 < t1 - 1e-6

def _check_ifc_network_building_clearances(parsed_prop, building_boxes, label, defect_cb, depth=0, warn_cb=None):
    if depth > 3 or not building_boxes:
        return
    if isinstance(parsed_prop, dict):
        violations = []
        seen_pairs = set()
        rc_warnings = []
        seen_rc = {}
        seen_util = {}
        for key in ("networks", "corridors", "roads", "utilities"):
            items = parsed_prop.get(key)
            if not isinstance(items, list):
                continue
            for item in items[:200]:
                if not isinstance(item, dict):
                    continue
                ntype = str(item.get("type") or item.get("kind") or item.get("category") or ("road" if key == "roads" else "")).lower()
                is_util = any(tok in ntype for tok in ("power", "mv", "lv", "elec", "pipe", "water", "chw", "sewer", "fiber", "telecom", "cable"))
                is_road = (not is_util) and any(tok in ntype for tok in ("road", "access", "corridor", "drive", "lane", "street", "fire_lane"))
                if not is_road and not is_util:
                    continue
                geom = item.get("geom") or item.get("points") or item.get("path")
                if not isinstance(geom, list) or len(geom) < 2:
                    continue
                try:
                    width = float(item.get("width_m") if item.get("width_m") is not None else (item.get("width") or 0.0))
                except (TypeError, ValueError):
                    width = 0.0
                if width < 0.0 or not math.isfinite(width):
                    width = 0.0
                half_w = width / 2.0
                nid = str(item.get("id") or item.get("name") or key)
                pts = []
                for pt in geom[:500]:
                    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                        try:
                            fx, fy = float(pt[0]), float(pt[1])
                            if math.isfinite(fx) and math.isfinite(fy):
                                pts.append((fx, fy))
                        except (TypeError, ValueError):
                            continue
                for i in range(len(pts) - 1):
                    x1, y1 = pts[i]
                    x2, y2 = pts[i + 1]
                    for bname, bx0, by0, bx1, by1 in building_boxes:
                        pair = (nid, bname)
                        if is_util:
                            if warn_cb is not None and _seg_intersects_aabb_shrunk_2d(x1, y1, x2, y2, bx0, by0, bx1, by1, inset=1.0):
                                ep1_in = (bx0 - 0.5 <= x1 <= bx1 + 0.5 and by0 - 0.5 <= y1 <= by1 + 0.5)
                                ep2_in = (bx0 - 0.5 <= x2 <= bx1 + 0.5 and by0 - 0.5 <= y2 <= by1 + 0.5)
                                pass_through = not (ep1_in or ep2_in)
                                if pass_through or pair not in seen_util:
                                    seen_util[pair] = bool(seen_util.get(pair) or pass_through)
                            continue
                        if pair in seen_pairs:
                            continue
                        if _butt_strip_intersects_aabb_2d(x1, y1, x2, y2, half_w, bx0, by0, bx1, by1):
                            seen_pairs.add(pair)
                            violations.append(f"{nid} crosses {bname}")
                        elif warn_cb is not None and half_w > 0.1:
                            dist = _segment_to_aabb_dist_2d(x1, y1, x2, y2, bx0, by0, bx1, by1)
                            if dist < half_w - 0.05:
                                prev = seen_rc.get(pair)
                                if prev is None or dist < prev:
                                    seen_rc[pair] = dist
        if violations:
            defect_cb(
                label,
                "IFC_CORRIDOR_INTERSECTS_BUILDING",
                f"{len(violations)} corridor/road-vs-building footprint intersection(s): {', '.join(violations[:8])}",
            )
        if warn_cb is not None and seen_rc:
            for (nid, bname), dist in sorted(seen_rc.items()):
                if (nid, bname) not in seen_pairs:
                    rc_warnings.append(f"{nid} within {dist:.2f}m of {bname}")
            if rc_warnings:
                warn_cb(
                    label,
                    "IFC_CORRIDOR_ROUND_CAP_OVERLAP",
                    f"{len(rc_warnings)} corridor/road centerline(s) lie within width/2 of building footprint(s) (round-capped buffer overlap): {', '.join(rc_warnings[:8])}. Pull centerline back >= width/2 clear of every building wall.",
                )
        if warn_cb is not None and seen_util:
            util_msgs = [
                f"{nid} passes through {bname}" if pt_flag else f"{nid} penetrates >1m into {bname}"
                for (nid, bname), pt_flag in sorted(seen_util.items(), key=lambda kv: (0 if kv[1] else 1, kv[0]))
            ]
            warn_cb(
                label,
                "IFC_UTILITY_CROSSES_BUILDING_WARNING",
                f"{len(util_msgs)} utility line/building footprint crossing(s): {', '.join(util_msgs[:8])}. Route utilities clear of building pads and terminate connections at exterior walls.",
            )
        for v in list(parsed_prop.values())[:50]:
            if isinstance(v, (dict, list)):
                _check_ifc_network_building_clearances(v, building_boxes, label, defect_cb, depth + 1, warn_cb=warn_cb)
    elif isinstance(parsed_prop, list):
        for item in parsed_prop[:50]:
            if isinstance(item, (dict, list)):
                _check_ifc_network_building_clearances(item, building_boxes, label, defect_cb, depth + 1, warn_cb=warn_cb)

def audit_ifc(path, label):
    info = {}
    with open(path, "rb") as fh:
        head = fh.read(256).decode("ascii", "replace")
        fh.seek(0, os.SEEK_END)
        fsize = fh.tell()
        fh.seek(max(0, fsize - 1024))
        tail = fh.read(1024).decode("ascii", "replace")
    if "ISO-10303-21" not in head:
        add_defect(label, "INVALID_IFC", "Missing ISO-10303-21 STEP header")
        return info
    if "END-ISO-10303-21" not in tail:
        add_defect(label, "TRUNCATED_IFC", "Missing END-ISO-10303-21 STEP footer (file appears truncated)")
        return info
    try:
        import ifcopenshell
        geom_res = None
        psv_jsons = []
        if bool(getattr(ifcopenshell, "__file__", None)):
            ifc_sub_py = '''
import json, sys, time
import ifcopenshell
def _emit(payload):
    print(json.dumps(payload))
info = {}
defects = []
warnings = []
geom_res = None
psv_jsons = []
try:
    model = ifcopenshell.open(sys.argv[1])
except Exception as exc:
    defects.append(["CORRUPT_IFC", f"ifcopenshell failed to open IFC: {exc}"])
    _emit({"ran": True, "info": info, "defects": defects, "warnings": warnings, "geom_res": None, "psv_jsons": []})
    sys.exit(0)
info["schema"] = model.schema
try:
    info["entities"] = len(model)
except TypeError:
    info["entities"] = sum(1 for _ in model)
if info["entities"] == 0:
    defects.append(["EMPTY_IFC", "IFC file contains 0 entities"])
else:
    if hasattr(model, "by_type"):
        try:
            if not model.by_type("IfcUnitAssignment"):
                warnings.append(["IFC_MISSING_UNITS", "IFC model has no IfcUnitAssignment entity"])
            if not model.by_type("IfcProject"):
                warnings.append(["IFC_MISSING_PROJECT", "IFC model has no IfcProject entity"])
        except Exception:
            pass
    try:
        import ifcopenshell.validate as _ifc_validate
    except ImportError:
        _ifc_validate = None
    if _ifc_validate is not None:
        try:
            v_logger = _ifc_validate.json_logger()
            _ifc_validate.validate(model, v_logger, express_rules=False)
            v_errs = []
            v_warns = []
            for st in getattr(v_logger, "statements", None) or ():
                if not isinstance(st, dict):
                    v_errs.append(str(st)[:160])
                    continue
                lvl = str(st.get("level") or "error").lower()
                msg = str(st.get("message") or "").replace("\\n", " ").strip()[:160]
                attr = str(st.get("attribute") or "")[:80]
                inst = str(st.get("instance") or "")[:80]
                entry = f"{attr}: {msg}" if attr else msg
                if inst:
                    entry = f"{entry} ({inst})"
                if lvl == "warning":
                    v_warns.append(entry)
                else:
                    v_errs.append(entry)
            info["schema_errors"] = len(v_errs)
            if v_errs:
                defects.append(["IFC_SCHEMA_VIOLATION", f"{len(v_errs)} schema violation(s), first: " + "; ".join(v_errs[:5])])
            if v_warns:
                warnings.append(["IFC_SCHEMA_WARNING", f"{len(v_warns)} schema warning(s), first: " + "; ".join(v_warns[:3])])
        except Exception as v_exc:
            warnings.append(["IFC_VALIDATE_ERROR", f"ifcopenshell.validate failed: {str(v_exc)[:160]}"])
    length_prefix = "__UNSET__"
    try:
        for si_u in model.by_type("IfcSIUnit"):
            if getattr(si_u, "UnitType", None) == "LENGTHUNIT" and getattr(si_u, "Name", None) == "METRE":
                length_prefix = getattr(si_u, "Prefix", None)
                break
    except Exception:
        pass
    has_units_in_context = True
    try:
        projs = model.by_type("IfcProject")
        if projs and hasattr(projs[0], "UnitsInContext") and getattr(projs[0], "UnitsInContext") is None:
            has_units_in_context = False
    except Exception:
        pass
    if not has_units_in_context:
        if length_prefix == "MILLI":
            defects.append(["IFC_UNITS_UNLINKED", "IfcSIUnit declares MILLI-metre (mm) LENGTHUNIT, but IfcProject.UnitsInContext is None — ifcopenshell ignores unlinked units and treats mm coordinates as metres (1000x scale explosion); assign IfcUnitAssignment to IfcProject.UnitsInContext."])
        else:
            warnings.append(["IFC_UNITS_UNLINKED", "IfcProject.UnitsInContext is None; attach IfcUnitAssignment to IfcProject.UnitsInContext so unit conversions are explicit."])
    try:
        import ifcopenshell.geom as _ifc_geom
        GEOM_TYPES = frozenset({"SweptSolid", "Brep", "CSG", "Clipping", "Tessellation", "SolidModel", "MappedRepresentation", "SurfaceModel", "AdvancedSweptSolid"})
        SKIP_GEOM_CLASSES = ("IfcOpeningElement", "IfcSpace", "IfcAnnotation", "IfcGrid")
        MEP_CLASSES = frozenset({"IfcCableCarrierSegment", "IfcPipeSegment", "IfcDuctSegment", "IfcCableSegment", "IfcFlowSegment", "IfcDistributionFlowElement"})
        OBS_CLASSES = frozenset({
            "IfcColumn", "IfcBeam", "IfcSlab", "IfcWall", "IfcWallStandardCase",
            "IfcMember", "IfcPlate", "IfcRoof", "IfcStair", "IfcRamp",
            "IfcFooting", "IfcCurtainWall",
            "IfcFurniture", "IfcFurnishingElement", "IfcFireSuppressionTerminal",
        })
        EQUIP_CLASSES = frozenset({
            "IfcElectricDistributionBoard", "IfcUnitaryEquipment",
            "IfcChiller", "IfcPump", "IfcFan",
            "IfcCoolingTower", "IfcBoiler", "IfcTransformer", "IfcSwitchgear",
        })
        MINOR_OBS_CLASSES = frozenset({"IfcFurniture", "IfcFurnishingElement", "IfcFireSuppressionTerminal"})
        geom_settings = _ifc_geom.settings()
        try:
            geom_settings.set(geom_settings.USE_WORLD_COORDS, True)
        except Exception:
            try:
                geom_settings.set("use-world-coords", True)
            except Exception:
                pass
        t0 = time.monotonic()
        geom_checked = 0
        geom_failures = []
        g_min = [float("inf"), float("inf"), float("inf")]
        g_max = [float("-inf"), float("-inf"), float("-inf")]
        g_has_verts = False
        building_boxes_3d = []
        building_boxes_2d = []
        mep_boxes_3d = []
        obs_boxes_3d = []
        equip_boxes_3d = []
        def _prod_prio(p):
            cls = p.is_a()
            if cls == "IfcBuilding":
                return 0
            if cls in MEP_CLASSES:
                return 1
            if (cls in OBS_CLASSES and cls not in MINOR_OBS_CLASSES) or cls in EQUIP_CLASSES:
                return 2
            if cls in MINOR_OBS_CLASSES:
                return 3
            return 4
        products = sorted(model.by_type("IfcProduct"), key=_prod_prio)
        for elem in products:
            if geom_checked >= 500 or (time.monotonic() - t0) >= 10.0:
                break
            ecls = elem.is_a()
            if ecls in SKIP_GEOM_CLASSES:
                continue
            rep = getattr(elem, "Representation", None)
            if rep is None:
                continue
            has_body = False
            for r in getattr(rep, "Representations", None) or ():
                if not getattr(r, "Items", None):
                    continue
                if getattr(r, "RepresentationIdentifier", None) == "Body" or getattr(r, "RepresentationType", None) in GEOM_TYPES:
                    has_body = True
                    break
            if not has_body:
                continue
            geom_checked += 1
            ename = str(getattr(elem, "Name", None) or getattr(elem, "GlobalId", None) or elem.id())
            try:
                shape = _ifc_geom.create_shape(geom_settings, elem)
                geom = getattr(shape, "geometry", None)
                verts = getattr(geom, "verts", None)
                if verts is None or len(verts) == 0:
                    geom_failures.append(f"{ecls} {ename!r}: empty tessellation")
                elif len(verts) >= 3:
                    xs = verts[0::3]
                    ys = verts[1::3]
                    zs = verts[2::3]
                    bx0, bx1 = float(min(xs)), float(max(xs))
                    by0, by1 = float(min(ys)), float(max(ys))
                    bz0, bz1 = float(min(zs)), float(max(zs))
                    if bx0 < g_min[0]: g_min[0] = bx0
                    if by0 < g_min[1]: g_min[1] = by0
                    if bz0 < g_min[2]: g_min[2] = bz0
                    if bx1 > g_max[0]: g_max[0] = bx1
                    if by1 > g_max[1]: g_max[1] = by1
                    if bz1 > g_max[2]: g_max[2] = bz1
                    g_has_verts = True
                    if elem.is_a("IfcBuilding"):
                        building_boxes_3d.append([ename, bx0, by0, bz0, bx1, by1, bz1])
                        building_boxes_2d.append([ename, bx0, by0, bx1, by1])
                    elif ecls in MEP_CLASSES:
                        ot = str(getattr(elem, "ObjectType", None) or "").strip().lower()
                        svc_key = f"{ecls}:{ot}" if (ecls in ("IfcFlowSegment", "IfcDistributionFlowElement") and ot) else ecls
                        mep_boxes_3d.append([svc_key, ecls, ename, bx0, by0, bz0, bx1, by1, bz1])
                    elif ecls in OBS_CLASSES:
                        obs_boxes_3d.append([ename, bx0, by0, bz0, bx1, by1, bz1])
                    elif ecls in EQUIP_CLASSES:
                        equip_boxes_3d.append([ename, bx0, by0, bz0, bx1, by1, bz1])
            except Exception as g_exc:
                geom_failures.append(f"{ecls} {ename!r}: {str(g_exc)[:100]}")
        geom_res = {
            "ran": True,
            "geom_checked": geom_checked,
            "geom_failures": geom_failures,
            "g_min": g_min if g_has_verts else None,
            "g_max": g_max if g_has_verts else None,
            "g_has_verts": g_has_verts,
            "building_boxes_3d": building_boxes_3d,
            "building_boxes_2d": building_boxes_2d,
            "mep_boxes_3d": mep_boxes_3d,
            "obs_boxes_3d": obs_boxes_3d,
            "equip_boxes_3d": equip_boxes_3d,
        }
    except ImportError:
        pass
    except Exception as g_top_exc:
        warnings.append(["IFC_GEOM_CHECK_ERROR", f"ifcopenshell.geom check failed: {str(g_top_exc)[:160]}"])
    try:
        for psv in model.by_type("IfcPropertySingleValue")[:500]:
            nv = getattr(psv, "NominalValue", None)
            wv = getattr(nv, "wrappedValue", None)
            if isinstance(wv, str) and len(wv) <= 500000:
                ws = wv.strip()
                if ws.startswith("{") and ws.endswith("}"):
                    psv_jsons.append(ws)
    except Exception:
        pass
_emit({"ran": True, "info": info, "defects": defects, "warnings": warnings, "geom_res": geom_res, "psv_jsons": psv_jsons})
'''
            try:
                proc = subprocess.run(
                    [sys.executable, "-c", ifc_sub_py, path],
                    capture_output=True,
                    text=True,
                    timeout=25,
                )
            except subprocess.TimeoutExpired:
                add_defect(
                    label,
                    "IFC_GEOM_TIMEOUT",
                    "Container IFC validator timed out after 25s; simplify/fix malformed geometry.",
                )
                return info
            if proc.returncode != 0:
                add_defect(
                    label,
                    "IFC_GEOM_CRASH",
                    f"Container IFC validator crashed (rc={proc.returncode}, likely malformed STEP/OpenCASCADE geometry); rewrite valid IFC4 geometry and re-verify.",
                )
                return info
            sub_data = None
            sub_lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
            for ln in reversed(sub_lines):
                if ln.startswith("{") and ln.endswith("}"):
                    try:
                        cand = json.loads(ln)
                        if isinstance(cand, dict) and cand.get("ran"):
                            sub_data = cand
                            break
                    except ValueError:
                        continue
            if sub_data is None:
                add_warning(
                    label,
                    "IFC_SUBPROCESS_PARSE_ERROR",
                    f"Could not parse container IFC subprocess output: {(proc.stdout or proc.stderr or '')[:200]}",
                )
                return info
            info.update(sub_data.get("info") or {})
            for dcode, dmsg in sub_data.get("defects") or ():
                add_defect(label, dcode, dmsg)
            for wcode, wmsg in sub_data.get("warnings") or ():
                add_warning(label, wcode, wmsg)
            geom_res = sub_data.get("geom_res")
            psv_jsons = list(sub_data.get("psv_jsons") or ())
        else:
            model = ifcopenshell.open(path)
            info["schema"] = model.schema
            try:
                info["entities"] = len(model)
            except TypeError:
                info["entities"] = sum(1 for _ in model)
            if info["entities"] == 0:
                add_defect(label, "EMPTY_IFC", "IFC file contains 0 entities")
            else:
                if hasattr(model, "by_type"):
                    try:
                        if not model.by_type("IfcUnitAssignment"):
                            add_warning(label, "IFC_MISSING_UNITS", "IFC model has no IfcUnitAssignment entity")
                        if not model.by_type("IfcProject"):
                            add_warning(label, "IFC_MISSING_PROJECT", "IFC model has no IfcProject entity")
                    except Exception:
                        pass
                try:
                    import ifcopenshell.validate as _ifc_validate
                except ImportError:
                    _ifc_validate = None
                if _ifc_validate is not None:
                    try:
                        v_logger = _ifc_validate.json_logger()
                        _ifc_validate.validate(model, v_logger, express_rules=False)
                        v_errs = []
                        v_warns = []
                        for st in getattr(v_logger, "statements", None) or ():
                            if not isinstance(st, dict):
                                v_errs.append(str(st)[:160])
                                continue
                            lvl = str(st.get("level") or "error").lower()
                            msg = str(st.get("message") or "").replace("\n", " ").strip()[:160]
                            attr = str(st.get("attribute") or "")[:80]
                            inst = str(st.get("instance") or "")[:80]
                            entry = f"{attr}: {msg}" if attr else msg
                            if inst:
                                entry = f"{entry} ({inst})"
                            if lvl == "warning":
                                v_warns.append(entry)
                            else:
                                v_errs.append(entry)
                        info["schema_errors"] = len(v_errs)
                        if v_errs:
                            add_defect(
                                label,
                                "IFC_SCHEMA_VIOLATION",
                                f"{len(v_errs)} schema violation(s), first: {'; '.join(v_errs[:5])}",
                            )
                        if v_warns:
                            add_warning(
                                label,
                                "IFC_SCHEMA_WARNING",
                                f"{len(v_warns)} schema warning(s), first: {'; '.join(v_warns[:3])}",
                            )
                    except Exception as v_exc:
                        add_warning(label, "IFC_VALIDATE_ERROR", f"ifcopenshell.validate failed: {str(v_exc)[:160]}")
                length_prefix = "__UNSET__"
                try:
                    for si_u in model.by_type("IfcSIUnit"):
                        if getattr(si_u, "UnitType", None) == "LENGTHUNIT" and getattr(si_u, "Name", None) == "METRE":
                            length_prefix = getattr(si_u, "Prefix", None)
                            break
                except Exception:
                    pass
                has_units_in_context = True
                try:
                    projs = model.by_type("IfcProject")
                    if projs and hasattr(projs[0], "UnitsInContext") and getattr(projs[0], "UnitsInContext") is None:
                        has_units_in_context = False
                except Exception:
                    pass
                if not has_units_in_context:
                    if length_prefix == "MILLI":
                        add_defect(
                            label,
                            "IFC_UNITS_UNLINKED",
                            "IfcSIUnit declares MILLI-metre (mm) LENGTHUNIT, but IfcProject.UnitsInContext is None — ifcopenshell ignores unlinked units and treats mm coordinates as metres (1000x scale explosion); assign IfcUnitAssignment to IfcProject.UnitsInContext.",
                        )
                    else:
                        add_warning(
                            label,
                            "IFC_UNITS_UNLINKED",
                            "IfcProject.UnitsInContext is None; attach IfcUnitAssignment to IfcProject.UnitsInContext so unit conversions are explicit.",
                        )
                try:
                    import ifcopenshell.geom as _ifc_geom
                    GEOM_TYPES = frozenset({
                        "SweptSolid", "Brep", "CSG", "Clipping", "Tessellation",
                        "SolidModel", "MappedRepresentation", "SurfaceModel", "AdvancedSweptSolid",
                    })
                    SKIP_GEOM_CLASSES = ("IfcOpeningElement", "IfcSpace", "IfcAnnotation", "IfcGrid")
                    MEP_CLASSES = frozenset({
                        "IfcCableCarrierSegment", "IfcPipeSegment", "IfcDuctSegment",
                        "IfcCableSegment", "IfcFlowSegment", "IfcDistributionFlowElement",
                    })
                    OBS_CLASSES = frozenset({
                        "IfcColumn", "IfcBeam", "IfcSlab", "IfcWall", "IfcWallStandardCase",
                        "IfcMember", "IfcPlate", "IfcRoof", "IfcStair", "IfcRamp",
                        "IfcFooting", "IfcCurtainWall",
                        "IfcFurniture", "IfcFurnishingElement", "IfcFireSuppressionTerminal",
                    })
                    EQUIP_CLASSES = frozenset({
                        "IfcElectricDistributionBoard", "IfcUnitaryEquipment",
                        "IfcChiller", "IfcPump", "IfcFan",
                        "IfcCoolingTower", "IfcBoiler", "IfcTransformer", "IfcSwitchgear",
                    })
                    MINOR_OBS_CLASSES = frozenset({
                        "IfcFurniture", "IfcFurnishingElement", "IfcFireSuppressionTerminal",
                    })
                    geom_settings = _ifc_geom.settings()
                    try:
                        geom_settings.set(geom_settings.USE_WORLD_COORDS, True)
                    except Exception:
                        try:
                            geom_settings.set("use-world-coords", True)
                        except Exception:
                            pass
                    t0 = time.monotonic()
                    geom_checked = 0
                    geom_failures = []
                    g_min = [float("inf"), float("inf"), float("inf")]
                    g_max = [float("-inf"), float("-inf"), float("-inf")]
                    g_has_verts = False
                    building_boxes_3d = []
                    building_boxes_2d = []
                    mep_boxes_3d = []
                    obs_boxes_3d = []
                    equip_boxes_3d = []
                    def _prod_prio(p):
                        cls = p.is_a()
                        if cls == "IfcBuilding":
                            return 0
                        if cls in MEP_CLASSES:
                            return 1
                        if (cls in OBS_CLASSES and cls not in MINOR_OBS_CLASSES) or cls in EQUIP_CLASSES:
                            return 2
                        if cls in MINOR_OBS_CLASSES:
                            return 3
                        return 4
                    products = sorted(model.by_type("IfcProduct"), key=_prod_prio)
                    for elem in products:
                        if geom_checked >= 500 or (time.monotonic() - t0) >= 10.0:
                            break
                        ecls = elem.is_a()
                        if ecls in SKIP_GEOM_CLASSES:
                            continue
                        rep = getattr(elem, "Representation", None)
                        if rep is None:
                            continue
                        has_body = False
                        for r in getattr(rep, "Representations", None) or ():
                            if not getattr(r, "Items", None):
                                continue
                            if (
                                getattr(r, "RepresentationIdentifier", None) == "Body"
                                or getattr(r, "RepresentationType", None) in GEOM_TYPES
                            ):
                                has_body = True
                                break
                        if not has_body:
                            continue
                        geom_checked += 1
                        ename = str(getattr(elem, "Name", None) or getattr(elem, "GlobalId", None) or elem.id())
                        try:
                            shape = _ifc_geom.create_shape(geom_settings, elem)
                            geom = getattr(shape, "geometry", None)
                            verts = getattr(geom, "verts", None)
                            if verts is None or len(verts) == 0:
                                geom_failures.append(f"{ecls} '{ename}': empty tessellation")
                            elif len(verts) >= 3:
                                xs = verts[0::3]
                                ys = verts[1::3]
                                zs = verts[2::3]
                                bx0, bx1 = min(xs), max(xs)
                                by0, by1 = min(ys), max(ys)
                                bz0, bz1 = min(zs), max(zs)
                                if bx0 < g_min[0]: g_min[0] = bx0
                                if by0 < g_min[1]: g_min[1] = by0
                                if bz0 < g_min[2]: g_min[2] = bz0
                                if bx1 > g_max[0]: g_max[0] = bx1
                                if by1 > g_max[1]: g_max[1] = by1
                                if bz1 > g_max[2]: g_max[2] = bz1
                                g_has_verts = True
                                if elem.is_a("IfcBuilding"):
                                    building_boxes_3d.append((ename, bx0, by0, bz0, bx1, by1, bz1))
                                    building_boxes_2d.append((ename, bx0, by0, bx1, by1))
                                elif ecls in MEP_CLASSES:
                                    ot = str(getattr(elem, "ObjectType", None) or "").strip().lower()
                                    svc_key = f"{ecls}:{ot}" if (ecls in ("IfcFlowSegment", "IfcDistributionFlowElement") and ot) else ecls
                                    mep_boxes_3d.append((svc_key, ecls, ename, bx0, by0, bz0, bx1, by1, bz1))
                                elif ecls in OBS_CLASSES:
                                    obs_boxes_3d.append((ename, bx0, by0, bz0, bx1, by1, bz1))
                                elif ecls in EQUIP_CLASSES:
                                    equip_boxes_3d.append((ename, bx0, by0, bz0, bx1, by1, bz1))
                        except Exception as g_exc:
                            geom_failures.append(f"{ecls} '{ename}': {str(g_exc)[:100]}")
                    geom_res = {
                        "ran": True,
                        "geom_checked": geom_checked,
                        "geom_failures": geom_failures,
                        "g_min": g_min if g_has_verts else None,
                        "g_max": g_max if g_has_verts else None,
                        "g_has_verts": g_has_verts,
                        "building_boxes_3d": building_boxes_3d,
                        "building_boxes_2d": building_boxes_2d,
                        "mep_boxes_3d": mep_boxes_3d,
                        "obs_boxes_3d": obs_boxes_3d,
                        "equip_boxes_3d": equip_boxes_3d,
                    }
                except ImportError:
                    pass
                except Exception as g_top_exc:
                    add_warning(label, "IFC_GEOM_CHECK_ERROR", f"ifcopenshell.geom check failed: {str(g_top_exc)[:160]}")
                try:
                    for psv in model.by_type("IfcPropertySingleValue")[:500]:
                        nv = getattr(psv, "NominalValue", None)
                        wv = getattr(nv, "wrappedValue", None)
                        if isinstance(wv, str) and len(wv) <= 500000:
                            ws = wv.strip()
                            if ws.startswith("{") and ws.endswith("}"):
                                psv_jsons.append(ws)
                except Exception:
                    pass
        building_boxes_2d = []
        if geom_res is not None:
            geom_checked = int(geom_res.get("geom_checked") or 0)
            geom_failures = list(geom_res.get("geom_failures") or [])
            g_has_verts = bool(geom_res.get("g_has_verts"))
            g_min = geom_res.get("g_min") or [0.0, 0.0, 0.0]
            g_max = geom_res.get("g_max") or [0.0, 0.0, 0.0]
            building_boxes_3d = [tuple(x) for x in (geom_res.get("building_boxes_3d") or [])]
            building_boxes_2d = [tuple(x) for x in (geom_res.get("building_boxes_2d") or [])]
            mep_boxes_3d = [tuple(x) for x in (geom_res.get("mep_boxes_3d") or [])]
            obs_boxes_3d = [tuple(x) for x in (geom_res.get("obs_boxes_3d") or [])]
            equip_boxes_3d = [tuple(x) for x in (geom_res.get("equip_boxes_3d") or [])]
            info["geom_checked"] = geom_checked
            info["geom_failures"] = len(geom_failures)
            if geom_checked >= 3 and g_has_verts:
                max_extent = max(g_max[0] - g_min[0], g_max[1] - g_min[1], g_max[2] - g_min[2])
                info["scene_extent"] = round(max_extent, 3)
                if 0.0 < max_extent < 0.5:
                    add_defect(
                        label,
                        "IFC_UNIT_SCALE_MISMATCH",
                        f"Total 3D product extent in SI metres is only {max_extent:.4f} m (<0.5 m) — coordinates appear to be written in metres under a MILLI-metre (mm) IfcUnitAssignment (1000x under-scaled); scale coordinates to match IfcSIUnit or set Prefix=None for metres.",
                    )
                elif max_extent > 5000.0:
                    add_defect(
                        label,
                        "IFC_UNIT_SCALE_MISMATCH",
                        f"Total 3D product extent in SI metres is {max_extent:.1f} m (>5 km) — coordinates appear to be written in millimetres without an active MILLI-metre IfcProject.UnitsInContext (1000x over-scaled); link a MILLI IfcSIUnit to IfcProject.UnitsInContext or convert coordinates to metres.",
                    )
                if len(mep_boxes_3d) >= 3 and max_extent >= 5.0:
                    max_mep_seg_len = max(
                        max(bx1 - bx0, by1 - by0, bz1 - bz0)
                        for _sk, _mc, _mn, bx0, by0, bz0, bx1, by1, bz1 in mep_boxes_3d
                    )
                    if 0.0 < max_mep_seg_len < 0.10:
                        add_defect(
                            label,
                            "IFC_UNIT_SCALE_MISMATCH",
                            f"All {len(mep_boxes_3d)} MEP segments are <0.10 m long in SI metres (max segment = {max_mep_seg_len:.4f} m inside a {max_extent:.1f} m scene) — MEP extrusion lengths/profiles appear to be written in metres under a MILLI-metre unit context (1000x under-scaled).",
                        )
            if geom_failures:
                add_defect(
                    label,
                    "IFC_GEOM_TESSELLATION_ERROR",
                    f"{len(geom_failures)}/{geom_checked} product(s) failed Body tessellation: {'; '.join(geom_failures[:6])}",
                )
            b_overlaps = []
            for bi in range(len(building_boxes_3d)):
                n1, ax0, ay0, az0, ax1, ay1, az1 = building_boxes_3d[bi]
                for bj in range(bi + 1, len(building_boxes_3d)):
                    n2, cx0, cy0, cz0, cx1, cy1, cz1 = building_boxes_3d[bj]
                    ox = min(ax1, cx1) - max(ax0, cx0)
                    oy = min(ay1, cy1) - max(ay0, cy0)
                    oz = min(az1, cz1) - max(az0, cz0)
                    if ox > 0.05 and oy > 0.05 and oz > 0.05:
                        b_overlaps.append(f"{n1} vs {n2} ({ox:.2f}x{oy:.2f}x{oz:.2f})")
            if b_overlaps:
                add_defect(
                    label,
                    "IFC_BUILDING_OVERLAP",
                    f"{len(b_overlaps)} world-space IfcBuilding AABB overlap(s): {', '.join(b_overlaps[:8])}",
                )
            if mep_boxes_3d and obs_boxes_3d:
                clash_tol = 0.02
                mep_clashes = []
                for _sk, _mc, mn, mx0, my0, mz0, mx1, my1, mz1 in mep_boxes_3d:
                    for on, ox0, oy0, oz0, ox1, oy1, oz1 in obs_boxes_3d:
                        ox = min(mx1, ox1) - max(mx0, ox0)
                        oy = min(my1, oy1) - max(my0, oy0)
                        oz = min(mz1, oz1) - max(mz0, oz0)
                        if ox > clash_tol and oy > clash_tol and oz > clash_tol:
                            mep_clashes.append(f"{mn} vs {on}")
                            if len(mep_clashes) >= 8:
                                break
                    if len(mep_clashes) >= 8:
                        break
                if mep_clashes:
                    add_defect(
                        label,
                        "IFC_MEP_STRUCTURE_CLASH",
                        f"{len(mep_clashes)}+ 3D MEP-vs-structure/rack AABB clash(es): {', '.join(mep_clashes[:8])}",
                    )
            if mep_boxes_3d and equip_boxes_3d:
                clash_tol = 0.02
                eq_overlaps = []
                for _sk, _mc, mn, mx0, my0, mz0, mx1, my1, mz1 in mep_boxes_3d:
                    for eq_n, ex0, ey0, ez0, ex1, ey1, ez1 in equip_boxes_3d:
                        ox = min(mx1, ex1) - max(mx0, ex0)
                        oy = min(my1, ey1) - max(my0, ey0)
                        oz = min(mz1, ez1) - max(mz0, ez0)
                        if ox > clash_tol and oy > clash_tol and oz > clash_tol:
                            eq_overlaps.append(f"{mn} vs {eq_n}")
                            if len(eq_overlaps) >= 8:
                                break
                    if len(eq_overlaps) >= 8:
                        break
                if eq_overlaps:
                    add_warning(
                        label,
                        "IFC_MEP_EQUIPMENT_OVERLAP_WARNING",
                        f"{len(eq_overlaps)}+ 3D MEP-vs-equipment AABB overlap(s) (verify intentional service hookup rather than accidental routing clash through equipment): {', '.join(eq_overlaps[:8])}",
                    )
            if len(mep_boxes_3d) >= 2:
                clash_tol = 0.02
                xs_clashes = []
                same_clashes = []
                for mi in range(len(mep_boxes_3d)):
                    s1, c1, n1, ax0, ay0, az0, ax1, ay1, az1 = mep_boxes_3d[mi]
                    for mj in range(mi + 1, len(mep_boxes_3d)):
                        s2, c2, n2, cx0, cy0, cz0, cx1, cy1, cz1 = mep_boxes_3d[mj]
                        if s1 == s2 and len(same_clashes) >= 8:
                            continue
                        if s1 != s2 and len(xs_clashes) >= 8:
                            continue
                        ox = min(ax1, cx1) - max(ax0, cx0)
                        oy = min(ay1, cy1) - max(ay0, cy0)
                        oz = min(az1, cz1) - max(az0, cz0)
                        if ox > clash_tol and oy > clash_tol and oz > clash_tol:
                            if s1 == s2:
                                same_clashes.append(f"{n1} x {n2} ({s1})")
                            else:
                                xs_clashes.append(f"{n1} ({s1}) vs {n2} ({s2})")
                        if len(xs_clashes) >= 8 and len(same_clashes) >= 8:
                            break
                    if len(xs_clashes) >= 8 and len(same_clashes) >= 8:
                        break
                if xs_clashes:
                    add_defect(
                        label,
                        "IFC_MEP_CROSS_SERVICE_CLASH",
                        f"{len(xs_clashes)}+ 3D cross-service MEP-vs-MEP AABB clash(es): {', '.join(xs_clashes[:8])}",
                    )
                if same_clashes:
                    add_defect(
                        label,
                        "IFC_MEP_SAME_SERVICE_CLASH",
                        f"{len(same_clashes)}+ 3D same-service MEP-vs-MEP AABB overlap(s) (terminate branches cleanly at spine outer surface instead of penetrating through spine volume): {', '.join(same_clashes[:8])}",
                    )
            if len(mep_boxes_3d) >= 4:
                by_svc = {}
                for row in mep_boxes_3d:
                    by_svc.setdefault(row[0], []).append(row)
                isolated_segs = []
                disconnected_svcs = []
                for svc_key, grp in by_svc.items():
                    if len(grp) < 4:
                        continue
                    n_grp = len(grp)
                    parent = list(range(n_grp))
                    def _uf_find(x):
                        while parent[x] != x:
                            parent[x] = parent[parent[x]]
                            x = parent[x]
                        return x
                    def _uf_union(a, b):
                        ra, rb = _uf_find(a), _uf_find(b)
                        if ra != rb:
                            parent[rb] = ra
                    min_dist_arr = [float("inf")] * n_grp
                    pair_dists = []
                    for mi in range(n_grp):
                        _s1, _c1, _n1, ax0, ay0, az0, ax1, ay1, az1 = grp[mi]
                        for mj in range(mi + 1, n_grp):
                            _s2, _c2, _n2, cx0, cy0, cz0, cx1, cy1, cz1 = grp[mj]
                            dx = max(0.0, ax0 - cx1, cx0 - ax1)
                            dy = max(0.0, ay0 - cy1, cy0 - ay1)
                            dz = max(0.0, az0 - cz1, cz0 - az1)
                            dist = math.sqrt(dx * dx + dy * dy + dz * dz)
                            if dist < min_dist_arr[mi]:
                                min_dist_arr[mi] = dist
                            if dist < min_dist_arr[mj]:
                                min_dist_arr[mj] = dist
                            if dist <= 0.50:
                                _uf_union(mi, mj)
                            else:
                                pair_dists.append((dist, mi, mj))
                    for mi in range(n_grp):
                        if min_dist_arr[mi] > 0.50 and len(isolated_segs) < 6:
                            isolated_segs.append(f"{grp[mi][2]} ({svc_key}, nearest={min_dist_arr[mi]:.2f}m)")
                    comps = {}
                    for mi in range(n_grp):
                        comps.setdefault(_uf_find(mi), []).append(mi)
                    if len(comps) >= 2 and len(disconnected_svcs) < 4:
                        sizes = sorted((len(v) for v in comps.values()), reverse=True)
                        min_gap = float("inf")
                        for dist, mi, mj in pair_dists:
                            if _uf_find(mi) != _uf_find(mj) and dist < min_gap:
                                min_gap = dist
                        disconnected_svcs.append(
                            f"{svc_key} ({len(comps)} components, sizes={sizes[:6]}, min_gap={min_gap:.2f}m)"
                        )
                if isolated_segs:
                    add_warning(
                        label,
                        "IFC_MEP_ISOLATED_SEGMENT_WARNING",
                        f"{len(isolated_segs)}+ floating/isolated MEP segment(s) >0.50 m from nearest same-class neighbor (verify continuous routing from service entry to all consumers): {', '.join(isolated_segs[:6])}",
                    )
                if disconnected_svcs:
                    add_warning(
                        label,
                        "IFC_MEP_DISCONNECTED_NETWORK_WARNING",
                        f"MEP service network(s) split into multiple disconnected components (>0.50 m gap — verify continuous feed from service entry to every served row/equipment, ignoring legitimately separate supply/return loops): {', '.join(disconnected_svcs[:4])}",
                    )
                svc_extents = {}
                for svc_key, grp in by_svc.items():
                    if not grp:
                        continue
                    horiz_zs = [g[5] for g in grp if (g[8] - g[5]) < 0.45 and max(g[6] - g[3], g[7] - g[4]) >= 0.80]
                    svc_extents[svc_key] = {
                        "count": len(grp),
                        "min_m": [
                            round(min(g[3] for g in grp), 3),
                            round(min(g[4] for g in grp), 3),
                            round(min(g[5] for g in grp), 3),
                        ],
                        "max_m": [
                            round(max(g[6] for g in grp), 3),
                            round(max(g[7] for g in grp), 3),
                            round(max(g[8] for g in grp), 3),
                        ],
                        "horiz_z_min_m": round(min(horiz_zs), 3) if horiz_zs else None,
                    }
                if svc_extents:
                    info["mep_service_extents"] = svc_extents
                    # Cross-check declared service-entry/feed coordinates from nearby
                    # project JSON specs (schema-agnostic, scene-bounded, unit-safe).
                    try:
                        search_roots = []
                        pdir = os.path.dirname(os.path.abspath(path))
                        for cand_r in (pdir, os.path.dirname(pdir), workdir):
                            if cand_r and os.path.isdir(cand_r) and cand_r not in search_roots:
                                search_roots.append(cand_r)
                        declared_entries = []
                        seen_jf = set()
                        for sr in search_roots:
                            for r_dir, d_names, f_names in os.walk(sr):
                                d_names[:] = [d for d in d_names if d not in (".git", "node_modules", "__pycache__", "output", "outputs", "submission")]
                                rel_d = os.path.relpath(r_dir, sr)
                                if rel_d != "." and rel_d.count(os.sep) >= 3:
                                    d_names[:] = []
                                for fn in f_names:
                                    if not fn.lower().endswith(".json"):
                                        continue
                                    jf = os.path.join(r_dir, fn)
                                    if jf in seen_jf:
                                        continue
                                    seen_jf.add(jf)
                                    try:
                                        if os.path.getsize(jf) > 262144:
                                            continue
                                        with open(jf, "r", encoding="utf-8", errors="replace") as jfh:
                                            jobj = json.load(jfh)
                                    except Exception:
                                        continue
                                    def _scan_entries(node, depth=0, default_reach=2.5):
                                        if depth > 4 or len(declared_entries) >= 16:
                                            return
                                        if isinstance(node, dict):
                                            reach_m = default_reach
                                            for rk in ("reach_mm", "entry_reach_mm", "service_entry_reach_mm"):
                                                if isinstance(node.get(rk), (int, float)) and node[rk] > 0:
                                                    reach_m = float(node[rk]) / 1000.0
                                            for rk in ("reach_m", "entry_reach_m"):
                                                if isinstance(node.get(rk), (int, float)) and node[rk] > 0:
                                                    reach_m = float(node[rk])
                                            for ek in ("service_entries", "service_entry", "feed_points", "entry_points", "riser_entries"):
                                                ev = node.get(ek)
                                                if isinstance(ev, dict):
                                                    for sname, pt in ev.items():
                                                        xy = None
                                                        if isinstance(pt, (list, tuple)) and len(pt) >= 2 and all(isinstance(v, (int, float)) for v in pt[:2]):
                                                            xy = (float(pt[0]), float(pt[1]))
                                                        elif isinstance(pt, dict) and isinstance(pt.get("x"), (int, float)) and isinstance(pt.get("y"), (int, float)):
                                                            xy = (float(pt["x"]), float(pt["y"]))
                                                        if xy is not None:
                                                            declared_entries.append((str(sname), xy[0], xy[1], reach_m, os.path.basename(jf)))
                                            for v in node.values():
                                                if isinstance(v, (dict, list)):
                                                    _scan_entries(v, depth + 1, reach_m)
                                        elif isinstance(node, list):
                                            for item in node[:20]:
                                                if isinstance(item, dict):
                                                    _scan_entries(item, depth + 1, default_reach)
                                    _scan_entries(jobj)
                        if declared_entries and g_has_verts:
                            sc_x0, sc_y0 = float(g_min[0]), float(g_min[1])
                            sc_x1, sc_y1 = float(g_max[0]), float(g_max[1])
                            sc_span = max(abs(sc_x0), abs(sc_y0), abs(sc_x1), abs(sc_y1), 1.0)
                            unfed = []
                            for sname, ex_raw, ey_raw, reach_m, src_fn in declared_entries:
                                scale = 0.001 if (max(abs(ex_raw), abs(ey_raw)) > max(200.0, sc_span * 5.0)) else 1.0
                                ex, ey = ex_raw * scale, ey_raw * scale
                                # Only validate entries that fall within 10 m of the exported IFC scene bbox
                                if not (sc_x0 - 10.0 <= ex <= sc_x1 + 10.0 and sc_y0 - 10.0 <= ey <= sc_y1 + 10.0):
                                    continue
                                sn_low = sname.lower().replace("-", "_").replace(" ", "_")
                                matched_segs = []
                                _SVC_IFC_GROUPS = (
                                    ("busway", "cable", "tray", "conduit", "power", "elec", "fiber", "cablecarrier"),
                                    ("pipe", "water", "chilled", "cw", "plumb", "hydronic", "sprinkler", "fire"),
                                    ("duct", "hvac", "air", "vent", "exhaust", "supply"),
                                )
                                for sk, grp in by_svc.items():
                                    sk_low = sk.lower().replace("-", "_").replace(" ", "_")
                                    if sn_low in sk_low or any(
                                        any(t1 in sn_low for t1 in grp_toks)
                                        and any(t2 in sk_low for t2 in grp_toks)
                                        for grp_toks in _SVC_IFC_GROUPS
                                    ):
                                        matched_segs.extend(grp)
                                if not matched_segs:
                                    continue
                                min_d = min(
                                    math.hypot(max(0.0, g[3] - ex, ex - g[6]), max(0.0, g[4] - ey, ey - g[7]))
                                    for g in matched_segs
                                )
                                if min_d > reach_m:
                                    unfed.append(
                                        f"{sname} entry ({ex:.2f}m, {ey:.2f}m) from {src_fn}: nearest exported segment is {min_d:.2f}m away (limit {reach_m:.2f}m)"
                                    )
                            if unfed:
                                add_warning(
                                    label,
                                    "IFC_MEP_UNFED_SERVICE_WARNING",
                                    "Exported MEP service(s) do not reach declared service entry / feed coordinates: "
                                    + "; ".join(unfed[:4]),
                                )
                    except Exception:
                        pass
        for ws in psv_jsons:
            try:
                parsed_prop = json.loads(ws)
            except ValueError:
                continue
            check_json_graph_refs(parsed_prop, label, add_defect)
            _check_ifc_network_building_clearances(
                parsed_prop, building_boxes_2d, label, add_defect, warn_cb=add_warning
            )
    except ImportError:
        info["needs_host_ifc_audit"] = True
        info["note"] = "ifcopenshell not installed in task container; deferring to harness IFC auditor"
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
        else:
            if hasattr(doc, "header"):
                try:
                    if doc.header.get("$INSUNITS", None) == 0:
                        add_warning(label, "DXF_UNITLESS", "DXF header $INSUNITS is 0 (unitless)")
                except Exception:
                    pass
            try:
                bad_coords = []
                for idx_e, ent in enumerate(msp):
                    if idx_e >= 5000:
                        break
                    dxf_attr = getattr(ent, "dxf", None)
                    if dxf_attr is None:
                        continue
                    for pt_name in ("start", "end", "center", "insert"):
                        pt_val = getattr(dxf_attr, pt_name, None)
                        if pt_val is None or not isinstance(pt_val, (tuple, list)):
                            if pt_val is not None and hasattr(pt_val, "__iter__") and not isinstance(pt_val, (str, bytes)):
                                pass
                            else:
                                continue
                        try:
                            for coord in pt_val:
                                fv = float(coord)
                                if not math.isfinite(fv):
                                    bad_coords.append(f"entity#{idx_e}.{pt_name}={fv}")
                                    break
                        except (TypeError, ValueError):
                            continue
                        if len(bad_coords) >= 8:
                            break
                    if len(bad_coords) >= 8:
                        break
                if bad_coords:
                    add_defect(label, "DXF_NONFINITE_COORD", f"DXF contains non-finite coordinate(s): {bad_coords[:8]}")
                # Check LWPOLYLINE vertices and extract TEXT/MTEXT/ATTRIB across layouts.
                lw_bad = []
                if not bad_coords:
                    for idx_e, ent in enumerate(msp):
                        if idx_e >= 5000 or len(lw_bad) >= 8:
                            break
                        if ent.dxftype() != "LWPOLYLINE":
                            continue
                        try:
                            for xy in ent.get_points("xy"):
                                fx, fy = float(xy[0]), float(xy[1])
                                if not (math.isfinite(fx) and math.isfinite(fy)):
                                    lw_bad.append(f"entity#{idx_e}.lwpoly=({fx},{fy})")
                                    break
                        except Exception:
                            continue
                    if lw_bad:
                        add_defect(label, "DXF_NONFINITE_COORD", f"DXF contains non-finite LWPOLYLINE coordinate(s): {lw_bad[:8]}")
                text_parts = []
                ent_seen = 0
                for layout in getattr(doc, "layouts", (msp,)):
                    if ent_seen >= 5000:
                        break
                    for ent in layout:
                        if ent_seen >= 5000:
                            break
                        ent_seen += 1
                        et = ent.dxftype()
                        if et in ("TEXT", "ATTRIB"):
                            val = getattr(getattr(ent, "dxf", None), "text", "")
                            if val:
                                text_parts.append(str(val))
                        elif et == "MTEXT":
                            try:
                                val = ent.plain_text() if hasattr(ent, "plain_text") else getattr(ent, "text", "")
                            except Exception:
                                val = getattr(ent, "text", "")
                            if val:
                                text_parts.append(str(val))
                        elif et == "INSERT":
                            for att in getattr(ent, "attribs", ()) or ():
                                val = getattr(getattr(att, "dxf", None), "text", "")
                                if val:
                                    text_parts.append(str(val))
                info["text_entities"] = len(text_parts)
                full_text = "\n".join(text_parts)
                extracted_texts[label] = full_text[:200000]
                if full_text:
                    check_placeholders(label, full_text)
                bn_dxf = os.path.basename(str(label).rsplit("::", 1)[-1])
                m_sheet = re.match(r"^([A-Za-z]{1,3})-(\d{2,4}[A-Za-z]?)[_\s-]", bn_dxf)
                if m_sheet and len(text_parts) >= 5:
                    s_pfx, s_num = m_sheet.group(1), m_sheet.group(2)
                    sheet_pat = rf"(?<![A-Za-z0-9]){re.escape(s_pfx)}[\s_-]*{re.escape(s_num)}(?![A-Za-z0-9])"
                    if not re.search(sheet_pat, full_text, re.I):
                        add_warning(
                            label,
                            "DXF_TITLE_BLOCK_SHEET_WARNING",
                            f"DXF '{bn_dxf}' has {len(text_parts)} text entities across layouts but none contain sheet ID '{s_pfx}-{s_num}'; verify the title block / sheet border carries the exact sheet identifier.",
                        )
            except Exception:
                pass
    except ImportError:
        with open(path, "rb") as fh:
            head = fh.read(4096).decode("utf-8", errors="replace")
            fh.seek(0, os.SEEK_END)
            fsize = fh.tell()
            fh.seek(max(0, fsize - 1024))
            tail = fh.read(1024).decode("utf-8", errors="replace")
        if head.startswith("AutoCAD Binary DXF"):
            info["note"] = "ezdxf not installed; binary DXF header verified"
        elif "SECTION" not in head:
            add_defect(label, "INVALID_DXF", "Missing DXF SECTION marker")
        elif "EOF" not in tail:
            add_defect(label, "TRUNCATED_DXF", "Missing DXF EOF footer (file appears truncated)")
        else:
            try:
                with open(path, "rb") as fh:
                    raw_dxf = fh.read(512 * 1024).decode("utf-8", errors="replace")
                lines = raw_dxf.splitlines()
                cur_ent = ""
                text_parts = []
                for idx_l in range(0, len(lines) - 1, 2):
                    code = lines[idx_l].strip()
                    val = lines[idx_l + 1]
                    if code == "0":
                        cur_ent = val.strip().upper()
                    elif cur_ent in ("TEXT", "MTEXT", "ATTRIB") and code in ("1", "3"):
                        sv = val.strip()
                        if sv:
                            text_parts.append(sv)
                info["text_entities"] = len(text_parts)
                full_text = "\n".join(text_parts)
                extracted_texts[label] = full_text[:200000]
                if full_text:
                    check_placeholders(label, full_text)
            except Exception:
                pass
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
    if ext == ".xml":
        return audit_xml(path, label)
    if ext == ".ifc":
        return audit_ifc(path, label)
    if ext == ".dxf":
        return audit_dxf(path, label)
    if ext == ".zip" and depth == 0:
        return audit_zip(path, label)
    if ext in (".md", ".txt", ".yaml", ".yml", ".html"):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        if ext in (".md", ".txt"):
            bn_md = os.path.basename(str(label).rsplit("::", 1)[-1])
            if SUBSTANTIVE_MD_RE.search(bn_md):
                raw_stripped = raw.strip()
                prose_only = re.sub(r"```[\s\S]*?```", "", raw_stripped).strip()
                prose_chars = len(prose_only)
                if "```" in raw_stripped and len(raw_stripped) >= 200 and prose_chars < 300:
                    add_warning(
                        label,
                        "NARRATIVE_JSON_ONLY_WARNING",
                        f"Engineering basis/narrative document has only {prose_chars} chars of prose outside fenced code/JSON blocks; add explicit prose derivations, governing code/revision precedence, source clauses, and decision rationales alongside any structured JSON block.",
                    )
                elif BASIS_DOC_RE.search(bn_md) and len(raw_stripped) >= 120 and 0 < prose_chars < 2000:
                    add_warning(
                        label,
                        "STUB_BASIS_WARNING",
                        f"Engineering basis/method document has only {prose_chars} chars of prose; verify every governing parameter, revision/code precedence, calculation derivation, worst-case margin, and decision justification is stated explicitly in prose.",
                    )
                elif REPORT_DOC_RE.search(bn_md) and len(raw_stripped) >= 80 and 0 < prose_chars < 1200:
                    add_warning(
                        label,
                        "STUB_BASIS_WARNING",
                        f"Engineering report '{bn_md}' has only {prose_chars} chars of prose; verify complete per-item recommendations, alternatives analysis, governing constraints, and calculation derivations are stated explicitly.",
                    )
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
                    if STRAY_SCRATCH_RE.match(os.path.basename(zi.filename)):
                        add_warning(
                            f"{label}::{zi.filename}",
                            "STRAY_SCRATCH_FILE_WARNING",
                            "Deliverable package/directory contains a likely scratch/debug/temp file; keep scratch files strictly under /tmp so only clean requested deliverables are graded.",
                        )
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

def split_zip_member_path(p):
    m = re.search(r"\.zip/", p, re.IGNORECASE)
    if not m:
        return None
    zip_path = p[: m.end() - 1]
    member_raw = p[m.end() :]
    member_norm = member_raw.replace("\\", "/").lstrip("./")
    if not member_norm:
        return None
    return zip_path, member_norm

zip_path_set = {os.path.normpath(x) for x in paths if isinstance(x, str) and x.lower().endswith(".zip")}

for p in paths:
    if not os.path.lexists(p):
        zm = split_zip_member_path(p)
        if zm is not None:
            zip_path, member_norm = zm
            if not os.path.lexists(zip_path):
                add_defect(zip_path, "MISSING_FILE", "Expected deliverable path does not exist on disk")
                report["files"][p] = {"exists": False, "in_zip": zip_path, "member": member_norm}
                continue
            if not zipfile.is_zipfile(zip_path):
                add_defect(zip_path, "CORRUPT_ZIP", "Not a valid ZIP archive")
                report["files"][p] = {"exists": False, "in_zip": zip_path, "member": member_norm}
                continue
            try:
                with zipfile.ZipFile(zip_path, "r") as zf:
                    entries = [
                        (zi, zi.filename.replace("\\", "/").lstrip("./"))
                        for zi in zf.infolist()
                        if not zi.is_dir()
                    ]
                    matched = next((e for e in entries if e[1] == member_norm), None)
                    if matched is None and "/" not in member_norm:
                        bn_matches = [e for e in entries if os.path.basename(e[1]) == member_norm]
                        if len(bn_matches) == 1:
                            matched = bn_matches[0]
                    if matched is not None:
                        zi, matched_name = matched
                        entry = {
                            "exists": True,
                            "in_zip": zip_path,
                            "member": matched_name,
                            "size": zi.file_size,
                        }
                        if os.path.normpath(zip_path) not in zip_path_set:
                            member_label = f"{zip_path}::{zi.filename}"
                            if zi.file_size == 0:
                                add_defect(member_label, "EMPTY_FILE", "Zero-byte member inside ZIP")
                            elif zi.file_size > MAX_FILE_BYTES:
                                add_defect(member_label, "OVER_SIZE_LIMIT", f"Member exceeds 95 MiB ({zi.file_size}B)")
                            else:
                                norm_m = os.path.normpath(zi.filename)
                                if norm_m.startswith("..") or os.path.isabs(norm_m):
                                    add_defect(member_label, "UNSAFE_ZIP_PATH", "Archive member path escapes root")
                                else:
                                    tmpdir = tempfile.mkdtemp(prefix="ple_zmem_audit_")
                                    try:
                                        target = os.path.join(tmpdir, norm_m)
                                        os.makedirs(os.path.dirname(target), exist_ok=True)
                                        with zf.open(zi) as src, open(target, "wb") as dst:
                                            shutil.copyfileobj(src, dst)
                                        entry["details"] = audit_single_file(target, member_label, depth=1)
                                    finally:
                                        shutil.rmtree(tmpdir, ignore_errors=True)
                        report["files"][p] = entry
                    else:
                        add_defect(p, "MISSING_ZIP_MEMBER", f"Expected member '{member_norm}' not found inside '{zip_path}'")
                        report["files"][p] = {"exists": False, "in_zip": zip_path, "member": member_norm}
            except Exception as exc:
                add_defect(zip_path, "CORRUPT_ZIP", f"Failed to inspect ZIP: {exc}")
                report["files"][p] = {"exists": False, "in_zip": zip_path, "member": member_norm}
            continue
        add_defect(p, "MISSING_FILE", "Expected deliverable path does not exist on disk")
        report["files"][p] = {"exists": False}
        continue
    if os.path.islink(p):
        add_defect(p, "SYMLINK_FORBIDDEN", "Deliverable is a symlink; graders score symlink deliverables as 0")
        report["files"][p] = {"exists": True, "symlink": True}
        continue
    if os.path.isdir(p):
        children = []
        for dp, dnames, fns in os.walk(p):
            dnames[:] = sorted(d for d in dnames if not d.startswith(".") and d not in ("__pycache__", ".git"))
            for fn in sorted(fns):
                if fn.startswith("."):
                    continue
                full = os.path.join(dp, fn)
                if os.path.islink(full):
                    add_defect(full, "SYMLINK_FORBIDDEN", "Symlink inside deliverable directory; graders score task 0")
                else:
                    children.append(full)
        report["files"][p] = {"exists": True, "is_dir": True, "file_count": len(children)}
        if not children:
            add_defect(p, "EMPTY_DIR", "Deliverable directory contains 0 files")
        for c in children[:50]:
            if STRAY_SCRATCH_RE.match(os.path.basename(c)):
                add_warning(
                    c,
                    "STRAY_SCRATCH_FILE_WARNING",
                    "Deliverable package/directory contains a likely scratch/debug/temp file; keep scratch files strictly under /tmp so only clean requested deliverables are graded.",
                )
            st = os.stat(c)
            if st.st_size == 0:
                add_defect(c, "EMPTY_FILE", "File is 0 bytes")
            elif st.st_size > MAX_FILE_BYTES:
                add_defect(c, "OVER_SIZE_LIMIT", f"File exceeds 95 MiB ({st.st_size}B)")
            else:
                audit_single_file(c, c, depth=0)
        continue
    st = os.stat(p)
    entry = {"exists": True, "size": st.st_size}
    if st.st_size == 0:
        add_defect(p, "EMPTY_FILE", "File is 0 bytes")
    elif st.st_size > MAX_FILE_BYTES:
        add_defect(p, "OVER_SIZE_LIMIT", f"File exceeds 95 MiB ({st.st_size}B)")
    else:
        entry["sha256"] = sha256_file(p)
        entry["details"] = audit_single_file(p, p, depth=0)
    report["files"][p] = entry

# Reconcile standalone MISSING_FILE defects when a non-empty verified member
# with the exact same basename is already packaged inside an audited ZIP.
zip_member_basenames = {}
for zp, zinfo in report["files"].items():
    if not isinstance(zinfo, dict) or not zinfo.get("exists"):
        continue
    zdet = zinfo.get("details")
    if isinstance(zdet, dict):
        for m in zdet.get("members") or ():
            if isinstance(m, dict) and (m.get("size") or 0) > 0:
                mbn = os.path.basename(str(m.get("name") or "")).strip().lower()
                if mbn and mbn not in zip_member_basenames:
                    zip_member_basenames[mbn] = zp
if zip_member_basenames:
    kept_defects = []
    for d in report["hard_defects"]:
        if isinstance(d, dict) and d.get("code") == "MISSING_FILE":
            bn = os.path.basename(str(d.get("path") or "")).strip().lower()
            if bn and bn in zip_member_basenames:
                add_warning(
                    str(d.get("path") or ""),
                    "PACKAGED_IN_ZIP",
                    f"Standalone path not on disk, but member '{bn}' is verified inside '{zip_member_basenames[bn]}'.",
                )
                continue
        kept_defects.append(d)
    report["hard_defects"] = kept_defects
    report["ok"] = not bool(report["hard_defects"])

# Cross-document check 1: flag superseded/obsolete revision values that still
# appear in delivered files (including comma/decimal variants like 2,500 or 2500.0).
for sup in superseded:
    old_val = str(sup.get("old_value") or "").strip()
    new_val = str(sup.get("new_value") or "").strip()
    if old_val == new_val or not is_specific_superseded_value(old_val):
        continue
    old_pat = build_value_regex(old_val)
    new_pat = build_value_regex(new_val) if new_val else None
    if old_pat is None:
        continue
    for label, txt in extracted_texts.items():
        if not old_pat.search(txt):
            continue
        if new_pat is None or not new_pat.search(txt):
            msg = (
                f"Deliverable '{label}' contains superseded value '{old_val}' for '{sup.get('key')}'"
                f" (old rev={sup.get('old_revision')}) without updated value '{new_val}' (new rev={sup.get('new_revision')})."
            )
            report["cross_doc_issues"].append(msg)
            add_defect(label, "STALE_REVISION_VALUE", msg)
        else:
            msg = (
                f"Deliverable '{label}' mentions both superseded value '{old_val}' and updated value '{new_val}'"
                f" for '{sup.get('key')}'; verify old value appears only in revision history, not conclusions."
            )
            add_warning(label, "POSSIBLE_STALE_REVISION_VALUE", msg)

# Cross-document check 2: flag unresolved stale dependent facts in Fact Ledger.
for sf in stale_facts:
    fid = str(sf.get("fact_id") or "").strip() or "(unknown)"
    key = str(sf.get("key") or "").strip() or fid
    val = str(sf.get("value") or "").strip()
    unit = str(sf.get("unit") or "").strip()
    rev = str(sf.get("revision") or "").strip()
    found_in = []
    if is_specific_superseded_value(val):
        pat = build_value_regex(val)
        if pat is not None:
            found_in = [label for label, txt in extracted_texts.items() if pat.search(txt)]
    val_disp = f"{val} {unit}".strip() if val else "(empty)"
    rev_disp = f" (rev={rev})" if rev else ""
    where_disp = f"; stale value still appears in: {', '.join(found_in[:5])}" if found_in else ""
    msg = (
        f"Unresolved stale dependent fact '{fid}' ({key} = {val_disp}{rev_disp}){where_disp}. "
        f"Recompute affected value(s), update all deliverables, and re-record via record_fact."
    )
    if found_in:
        report["cross_doc_issues"].append(msg)
    add_defect("(fact_ledger)", "STALE_DEPENDENT_FACT", msg)

# Cross-document check 3: record where verified active facts appear across deliverables.
for af in active_facts[:40]:
    val = str(af.get("value") or "").strip()
    key = str(af.get("key") or "").strip()
    if not key or not is_specific_superseded_value(val):
        continue
    pat = build_value_regex(val)
    if pat is None:
        continue
    found_in = [label for label, txt in extracted_texts.items() if pat.search(txt)]
    report["fact_coverage"][f"{key}={val}"] = found_in

# Cross-document check 4: active project source-document coverage on constraint registers.
if register_texts and source_documents:
    _ACTIVE_SRC_SKIP_RE = re.compile(
        r"(?:/|^)(?:90_archive|archive|archived|superseded|obsolete|cancelled|canceled|old|library|reference_codes?)(?:/|_|-|\b)|(?:superseded|cancelled|canceled|obsolete)",
        re.I,
    )
    _REG_SKIP_BASENAMES = frozenset({"readme.txt", "readme.md", "sha256sums", "task.md", "instruction.md"})
    _GENERIC_TOKENS = frozenset({
        "report", "data", "plan", "study", "schedule", "model", "file", "sheet", "table",
        "extract", "document", "project", "general", "final", "blind",
        "rev0", "rev1", "rev2", "rev3", "rev4", "rev5", "rev6", "rev7", "rev8", "rev9",
        "reva", "revb", "revc", "revd",
        "2020", "2021", "2022", "2023", "2024", "2025", "2026", "2027", "2028", "2029",
    })
    _DOC_CODE_RE = re.compile(
        r"^([A-Za-z]{1,6}[-_]\d{2,6}(?:[-_][A-Za-z]?\d{1,6})*|[A-Za-z]{2,5}[-_][A-Za-z]{2,4}(?=[-_]))"
    )
    _CSI_SPEC_RE = re.compile(r"(?<!\d)(\d{2})[_\s-](\d{2})[_\s-](\d{2})(?!\d)")

    reg_corpus_raw = "\n".join(register_texts).lower()
    reg_corpus_norm = re.sub(r"[_\-]+", " ", reg_corpus_raw)

    # Filter active docs and bucket by (parent_dir, leading_alpha_prefix) to collapse homogeneous series
    _active_filtered = []
    for sp in source_documents:
        sp_norm = str(sp or "").replace("\\", "/")
        bn = os.path.basename(sp_norm)
        bn_low = bn.lower()
        ext = os.path.splitext(bn_low)[1]
        if not bn or bn_low in _REG_SKIP_BASENAMES or ext in (".ply", ".keep"):
            continue
        if _ACTIVE_SRC_SKIP_RE.search(sp_norm):
            continue
        _active_filtered.append((sp_norm, bn, os.path.splitext(bn)[0]))

    _dir_prefix_buckets = {}
    for sp_norm, bn, stem in _active_filtered:
        pdir = os.path.dirname(sp_norm)
        m_pre = re.match(r"^([A-Za-z]+(?:_[A-Za-z]+)*?)(?:[_-][A-Za-z]?\d|[_-]\d)", stem)
        pfx = m_pre.group(1) if m_pre else ""
        key = (pdir, pfx.lower()) if pfx else (pdir, bn.lower())
        _dir_prefix_buckets.setdefault(key, []).append((sp_norm, bn, stem, pfx))

    def _stem_needles(bn, stem):
        exact = {bn.lower(), stem.lower()}
        stem_norm = re.sub(r"[_\-]+", " ", stem.lower()).strip()
        if len(stem_norm) >= 4:
            exact.add(stem_norm)
        codes = set()
        mc = _DOC_CODE_RE.match(stem)
        if mc:
            c_raw = mc.group(1).lower()
            codes.add(c_raw)
            codes.add(re.sub(r"[_\-]+", "-", c_raw))
            codes.add(re.sub(r"[_\-]+", " ", c_raw))
            codes.add(re.sub(r"[_\-]+", "_", c_raw))
        for m_csi in _CSI_SPEC_RE.finditer(stem):
            g1, g2, g3 = m_csi.groups()
            codes.add(f"{g1} {g2} {g3}")
            codes.add(f"{g1}_{g2}_{g3}")
            codes.add(f"{g1}-{g2}-{g3}")
        toks = []
        for t in re.split(r"[^A-Za-z0-9]+", stem.lower()):
            if len(t) >= 4 and t not in _GENERIC_TOKENS and t not in toks:
                toks.append(t)
        return exact, codes, toks

    def _doc_is_cited(bn, stem):
        exact, codes, toks = _stem_needles(bn, stem)
        for ex in exact:
            if ex and (ex in reg_corpus_raw or ex in reg_corpus_norm):
                return True
        for cd in codes:
            if cd and len(cd) >= 4 and (cd in reg_corpus_raw or cd in reg_corpus_norm):
                return True
        if len(toks) >= 2:
            hits = sum(1 for t in toks if t in reg_corpus_norm)
            if hits >= 2:
                return True
        elif len(toks) == 1 and len(toks[0]) >= 8 and toks[0] in reg_corpus_norm:
            return True
        return False

    active_groups = []
    cited_groups = []
    uncited_labels = []
    for (pdir, _k), items in sorted(_dir_prefix_buckets.items()):
        if len(items) >= 5 and items[0][3]:
            pfx = items[0][3]
            dname = os.path.basename(pdir)
            g_label = f"{dname}/{pfx}_* ({len(items)} files)" if dname else f"{pfx}_* ({len(items)} files)"
            pfx_norm = re.sub(r"[_\-]+", " ", pfx.lower()).strip()
            is_cit = (len(pfx_norm) >= 4 and pfx_norm in reg_corpus_norm) or any(
                _doc_is_cited(bn, stem) for _sp, bn, stem, _pf in items
            )
            active_groups.append(g_label)
            if is_cit:
                cited_groups.append(g_label)
            else:
                uncited_labels.append(g_label)
        else:
            for _sp, bn, stem, _pf in items:
                active_groups.append(bn)
                if _doc_is_cited(bn, stem):
                    cited_groups.append(bn)
                else:
                    uncited_labels.append(bn)

    if (
        len(active_groups) >= 4
        and len(cited_groups) < 0.60 * len(active_groups)
        and len(uncited_labels) >= 3
    ):
        add_warning(
            "(constraint_registers)",
            "REGISTER_UNCITED_SOURCES_WARNING",
            f"Constraint register(s) cite only {len(cited_groups)}/{len(active_groups)} active project source document(s); uncited active file(s): {', '.join(uncited_labels[:12])}. Inspect each uncited active document (surveys, addenda, RFIs, vendor data, drawings) for missing governing limits — ignore archived/superseded files.",
        )

print(json.dumps(report))
"""


def check_json_graph_refs(obj: Any, label: str, defect_cb: Any, depth: int = 0) -> None:
  """Flags dangling graph/network edge endpoints not declared in the node collection."""
  if depth > 4:
    return
  node_keys = ("nodes", "vertices", "elements", "components")
  edge_keys = ("edges", "links", "connections")
  id_keys = ("id", "name", "key", "node_id")
  pair_keys = (
      ("u", "v"),
      ("from", "to"),
      ("source", "target"),
      ("src", "dst"),
      ("start", "end"),
      ("node_a", "node_b"),
      ("a", "b"),
  )
  if isinstance(obj, dict):
    node_coll = next((obj[k] for k in node_keys if k in obj and isinstance(obj[k], (list, dict))), None)
    edge_coll = next((obj[k] for k in edge_keys if k in obj and isinstance(obj[k], list)), None)
    if node_coll is not None and edge_coll is not None:
      node_ids: set[str] = set()
      if isinstance(node_coll, dict):
        for nk in list(node_coll.keys())[:500]:
          if isinstance(nk, str) and nk.strip():
            node_ids.add(nk.strip())
      else:
        for item in node_coll[:500]:
          if isinstance(item, str) and item.strip():
            node_ids.add(item.strip())
          elif isinstance(item, dict):
            for idk in id_keys:
              val = item.get(idk)
              if isinstance(val, str) and val.strip():
                node_ids.add(val.strip())
                break
      if node_ids:
        dangling: list[str] = []
        for edge in edge_coll[:500]:
          endpoints: list[Any] = []
          if isinstance(edge, (list, tuple)) and len(edge) == 2:
            endpoints.extend(edge)
          elif isinstance(edge, dict):
            eps = edge.get("endpoints")
            if isinstance(eps, (list, tuple)):
              endpoints.extend(eps[:10])
            for ka, kb in pair_keys:
              if ka in edge:
                endpoints.append(edge.get(ka))
              if kb in edge:
                endpoints.append(edge.get(kb))
          for ep in endpoints:
            if isinstance(ep, str) and ep.strip() and ep.strip() not in node_ids:
              ep_s = ep.strip()
              if ep_s not in dangling:
                dangling.append(ep_s)
                if len(dangling) >= 8:
                  break
          if len(dangling) >= 8:
            break
        if dangling:
          defect_cb(
              label,
              "JSON_GRAPH_DANGLING_REF",
              f"Graph edge endpoint(s) not declared in nodes: {dangling[:8]}",
          )
    for v in list(obj.values())[:100]:
      if isinstance(v, (dict, list)):
        check_json_graph_refs(v, label, defect_cb, depth + 1)
  elif isinstance(obj, list):
    for item in obj[:50]:
      if isinstance(item, (dict, list)):
        check_json_graph_refs(item, label, defect_cb, depth + 1)


def _butt_strip_intersects_aabb_2d(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    half_w: float,
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
    eps: float = 0.05,
) -> bool:
  """Returns True if a butt-capped 2D corridor strip overlaps a building interior via SAT."""
  import math  # pylint: disable=import-outside-toplevel

  dx = x2 - x1
  dy = y2 - y1
  length = math.hypot(dx, dy)
  if length < 1e-9:
    return False
  if bx0 > bx1:
    bx0, bx1 = bx1, bx0
  if by0 > by1:
    by0, by1 = by1, by0
  if (bx1 - bx0) > 2.0 * eps and (by1 - by0) > 2.0 * eps:
    sx0, sy0, sx1, sy1 = bx0 + eps, by0 + eps, bx1 - eps, by1 - eps
  else:
    sx0, sy0, sx1, sy1 = bx0, by0, bx1, by1
  ux, uy = dx / length, dy / length
  nx, ny = -uy, ux
  hw = max(0.0, half_w)
  rc = (
      (x1 + hw * nx, y1 + hw * ny),
      (x1 - hw * nx, y1 - hw * ny),
      (x2 + hw * nx, y2 + hw * ny),
      (x2 - hw * nx, y2 - hw * ny),
  )
  bc = ((sx0, sy0), (sx0, sy1), (sx1, sy0), (sx1, sy1))
  for ax, ay in ((1.0, 0.0), (0.0, 1.0), (ux, uy), (nx, ny)):
    rp = [px * ax + py * ay for px, py in rc]
    bp = [px * ax + py * ay for px, py in bc]
    if max(rp) <= min(bp) or max(bp) <= min(rp):
      return False
  return True


def _segment_to_aabb_dist_2d(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
) -> float:
  """Returns minimum Euclidean distance from a 2D line segment to an axis-aligned box."""
  import math  # pylint: disable=import-outside-toplevel

  if bx0 > bx1:
    bx0, bx1 = bx1, bx0
  if by0 > by1:
    by0, by1 = by1, by0
  if (bx0 <= x1 <= bx1 and by0 <= y1 <= by1) or (bx0 <= x2 <= bx1 and by0 <= y2 <= by1):
    return 0.0

  def _cross(ux: float, uy: float, vx: float, vy: float) -> float:
    return ux * vy - uy * vx

  def _on(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> bool:
    return (
        min(px, rx) - 1e-12 <= qx <= max(px, rx) + 1e-12
        and min(py, ry) - 1e-12 <= qy <= max(py, ry) + 1e-12
    )

  def _seg_hit(ax: float, ay: float, bx: float, by: float, cx: float, cy: float, dx: float, dy: float) -> bool:
    d1 = _cross(dx - cx, dy - cy, ax - cx, ay - cy)
    d2 = _cross(dx - cx, dy - cy, bx - cx, by - cy)
    d3 = _cross(bx - ax, by - ay, cx - ax, cy - ay)
    d4 = _cross(bx - ax, by - ay, dx - ax, dy - ay)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)):
      return True
    if abs(d1) <= 1e-12 and _on(cx, cy, ax, ay, dx, dy):
      return True
    if abs(d2) <= 1e-12 and _on(cx, cy, bx, by, dx, dy):
      return True
    if abs(d3) <= 1e-12 and _on(ax, ay, cx, cy, bx, by):
      return True
    if abs(d4) <= 1e-12 and _on(ax, ay, dx, dy, bx, by):
      return True
    return False

  corners = ((bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1))
  for i in range(4):
    cx, cy = corners[i]
    dx, dy = corners[(i + 1) % 4]
    if _seg_hit(x1, y1, x2, y2, cx, cy, dx, dy):
      return 0.0

  def _pt_box(px: float, py: float) -> float:
    return math.hypot(max(bx0 - px, 0.0, px - bx1), max(by0 - py, 0.0, py - by1))

  def _pt_seg(px: float, py: float) -> float:
    vx, vy = x2 - x1, y2 - y1
    l2 = vx * vx + vy * vy
    if l2 <= 1e-18:
      return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / l2))
    return math.hypot(px - (x1 + t * vx), py - (y1 + t * vy))

  best = min(_pt_box(x1, y1), _pt_box(x2, y2))
  for cx, cy in corners:
    best = min(best, _pt_seg(cx, cy))
  return best


def _seg_intersects_aabb_shrunk_2d(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
    inset: float = 1.0,
) -> bool:
  """Liang-Barsky 2D segment-vs-inset-AABB check for utility-crossing detection."""
  if bx0 > bx1:
    bx0, bx1 = bx1, bx0
  if by0 > by1:
    by0, by1 = by1, by0
  if (bx1 - bx0) <= 2.0 * inset or (by1 - by0) <= 2.0 * inset:
    return False
  sx0, sy0, sx1, sy1 = bx0 + inset, by0 + inset, bx1 - inset, by1 - inset
  dx, dy = x2 - x1, y2 - y1
  t0, t1 = 0.0, 1.0
  for p, q in ((-dx, x1 - sx0), (dx, sx1 - x1), (-dy, y1 - sy0), (dy, sy1 - y1)):
    if abs(p) < 1e-12:
      if q < 0.0:
        return False
    else:
      r = q / p
      if p < 0.0:
        if r > t1:
          return False
        if r > t0:
          t0 = r
      else:
        if r < t0:
          return False
        if r < t1:
          t1 = r
  return t0 < t1 - 1e-6


def _check_ifc_network_building_clearances(
    parsed_prop: Any,
    building_boxes: list[tuple[str, float, float, float, float]],
    label: str,
    defect_cb: Any,
    depth: int = 0,
    warn_cb: Any = None,
) -> None:
  """Flags embedded 2D road/access corridors and utility lines crossing IfcBuilding footprints."""
  import math  # pylint: disable=import-outside-toplevel

  if depth > 3 or not building_boxes:
    return
  if isinstance(parsed_prop, dict):
    violations: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    seen_rc: dict[tuple[str, str], float] = {}
    seen_util: dict[tuple[str, str], bool] = {}
    for key in ("networks", "corridors", "roads", "utilities"):
      items = parsed_prop.get(key)
      if not isinstance(items, list):
        continue
      for item in items[:200]:
        if not isinstance(item, dict):
          continue
        ntype = str(
            item.get("type")
            or item.get("kind")
            or item.get("category")
            or ("road" if key == "roads" else "")
        ).lower()
        is_util = any(
            tok in ntype
            for tok in (
                "power", "mv", "lv", "elec", "pipe", "water",
                "chw", "sewer", "fiber", "telecom", "cable",
            )
        )
        is_road = (not is_util) and any(
            tok in ntype
            for tok in ("road", "access", "corridor", "drive", "lane", "street", "fire_lane")
        )
        if not is_road and not is_util:
          continue
        geom = item.get("geom") or item.get("points") or item.get("path")
        if not isinstance(geom, list) or len(geom) < 2:
          continue
        try:
          raw_w = item.get("width_m") if item.get("width_m") is not None else (item.get("width") or 0.0)
          width = float(raw_w)
        except (TypeError, ValueError):
          width = 0.0
        if width < 0.0 or not math.isfinite(width):
          width = 0.0
        half_w = width / 2.0
        nid = str(item.get("id") or item.get("name") or key)
        pts: list[tuple[float, float]] = []
        for pt in geom[:500]:
          if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            try:
              fx, fy = float(pt[0]), float(pt[1])
              if math.isfinite(fx) and math.isfinite(fy):
                pts.append((fx, fy))
            except (TypeError, ValueError):
              continue
        for i in range(len(pts) - 1):
          x1, y1 = pts[i]
          x2, y2 = pts[i + 1]
          for bname, bx0, by0, bx1, by1 in building_boxes:
            pair = (nid, bname)
            if is_util:
              if warn_cb is not None and _seg_intersects_aabb_shrunk_2d(
                  x1, y1, x2, y2, bx0, by0, bx1, by1, inset=1.0
              ):
                ep1_in = bx0 - 0.5 <= x1 <= bx1 + 0.5 and by0 - 0.5 <= y1 <= by1 + 0.5
                ep2_in = bx0 - 0.5 <= x2 <= bx1 + 0.5 and by0 - 0.5 <= y2 <= by1 + 0.5
                pass_through = not (ep1_in or ep2_in)
                if pass_through or pair not in seen_util:
                  seen_util[pair] = bool(seen_util.get(pair) or pass_through)
              continue
            if pair in seen_pairs:
              continue
            if _butt_strip_intersects_aabb_2d(x1, y1, x2, y2, half_w, bx0, by0, bx1, by1):
              seen_pairs.add(pair)
              violations.append(f"{nid} crosses {bname}")
            elif warn_cb is not None and half_w > 0.1:
              dist = _segment_to_aabb_dist_2d(x1, y1, x2, y2, bx0, by0, bx1, by1)
              if dist < half_w - 0.05:
                prev = seen_rc.get(pair)
                if prev is None or dist < prev:
                  seen_rc[pair] = dist
    if violations:
      defect_cb(
          label,
          "IFC_CORRIDOR_INTERSECTS_BUILDING",
          f"{len(violations)} corridor/road-vs-building footprint intersection(s): {', '.join(violations[:8])}",
      )
    if warn_cb is not None and seen_rc:
      rc_warnings = [
          f"{nid} within {dist:.2f}m of {bname}"
          for (nid, bname), dist in sorted(seen_rc.items())
          if (nid, bname) not in seen_pairs
      ]
      if rc_warnings:
        warn_cb(
            label,
            "IFC_CORRIDOR_ROUND_CAP_OVERLAP",
            (
                f"{len(rc_warnings)} corridor/road centerline(s) lie within width/2 of building"
                f" footprint(s) (round-capped buffer overlap): {', '.join(rc_warnings[:8])}."
                " Pull centerline back >= width/2 clear of every building wall."
            ),
        )
    if warn_cb is not None and seen_util:
      util_msgs = [
          f"{nid} passes through {bname}" if pt_flag else f"{nid} penetrates >1m into {bname}"
          for (nid, bname), pt_flag in sorted(
              seen_util.items(), key=lambda kv: (0 if kv[1] else 1, kv[0])
          )
      ]
      warn_cb(
          label,
          "IFC_UTILITY_CROSSES_BUILDING_WARNING",
          (
              f"{len(util_msgs)} utility line/building footprint crossing(s):"
              f" {', '.join(util_msgs[:8])}. Route utilities clear of building pads"
              " and terminate connections at exterior walls."
          ),
      )
    for v in list(parsed_prop.values())[:50]:
      if isinstance(v, (dict, list)):
        _check_ifc_network_building_clearances(
            v, building_boxes, label, defect_cb, depth + 1, warn_cb=warn_cb
        )
  elif isinstance(parsed_prop, list):
    for item in parsed_prop[:50]:
      if isinstance(item, (dict, list)):
        _check_ifc_network_building_clearances(
            item, building_boxes, label, defect_cb, depth + 1, warn_cb=warn_cb
        )


def audit_ifc_bytes_locally(data: bytes, label: str) -> dict[str, Any]:
  """Runs host-side ifcopenshell EXPRESS schema + 3D Body tessellation audit.

  Imports `ifcopenshell` lazily so harness startup stays fast (<1s).
  """
  hard_defects: list[dict[str, str]] = []
  warnings: list[dict[str, str]] = []
  details: dict[str, Any] = {}
  seen_defects: set[tuple[str, str, str]] = set()

  def _add_defect(path: str, code: str, msg: str) -> None:
    key = (path, code, msg)
    if key not in seen_defects:
      seen_defects.add(key)
      hard_defects.append({"path": path, "code": code, "message": msg})

  def _add_warning(path: str, code: str, msg: str) -> None:
    warnings.append({"path": path, "code": code, "message": msg})

  try:
    import ifcopenshell  # pylint: disable=import-outside-toplevel
  except ImportError:
    return {
        "ran": False,
        "hard_defects": [],
        "warnings": [],
        "details": {"note": "ifcopenshell not installed on host"},
    }

  head = data[:256].decode("ascii", "replace")
  tail = data[-1024:].decode("ascii", "replace")
  if "ISO-10303-21" not in head:
    _add_defect(label, "INVALID_IFC", "Missing ISO-10303-21 STEP header")
    return {"ran": True, "hard_defects": hard_defects, "warnings": warnings, "details": details}
  if "END-ISO-10303-21" not in tail:
    _add_defect(label, "TRUNCATED_IFC", "Missing END-ISO-10303-21 STEP footer (file appears truncated)")
    return {"ran": True, "hard_defects": hard_defects, "warnings": warnings, "details": details}

  tmp_path = ""
  try:
    with tempfile.NamedTemporaryFile(suffix=".ifc", delete=False) as tf:
      tf.write(data)
      tmp_path = tf.name
    try:
      model = ifcopenshell.open(tmp_path)
    except Exception as exc:  # pylint: disable=broad-exception-caught
      _add_defect(label, "CORRUPT_IFC", f"ifcopenshell failed to open IFC: {exc}")
      return {"ran": True, "hard_defects": hard_defects, "warnings": warnings, "details": details}

    details["schema"] = model.schema
    try:
      details["entities"] = len(model)
    except TypeError:
      details["entities"] = sum(1 for _ in model)
    if details["entities"] == 0:
      _add_defect(label, "EMPTY_IFC", "IFC file contains 0 entities")
      return {"ran": True, "hard_defects": hard_defects, "warnings": warnings, "details": details}

    if hasattr(model, "by_type"):
      try:
        if not model.by_type("IfcUnitAssignment"):
          _add_warning(label, "IFC_MISSING_UNITS", "IFC model has no IfcUnitAssignment entity")
        if not model.by_type("IfcProject"):
          _add_warning(label, "IFC_MISSING_PROJECT", "IFC model has no IfcProject entity")
      except Exception:  # pylint: disable=broad-exception-caught
        pass

    try:
      import ifcopenshell.validate as _ifc_validate  # pylint: disable=import-outside-toplevel
    except ImportError:
      _ifc_validate = None
    if _ifc_validate is not None:
      try:
        v_logger = _ifc_validate.json_logger()
        _ifc_validate.validate(model, v_logger, express_rules=False)
        v_errs: list[str] = []
        v_warns: list[str] = []
        for st in getattr(v_logger, "statements", None) or ():
          if not isinstance(st, dict):
            v_errs.append(str(st)[:160])
            continue
          lvl = str(st.get("level") or "error").lower()
          msg = str(st.get("message") or "").replace("\n", " ").strip()[:160]
          attr = str(st.get("attribute") or "")[:80]
          inst = str(st.get("instance") or "")[:80]
          entry = f"{attr}: {msg}" if attr else msg
          if inst:
            entry = f"{entry} ({inst})"
          if lvl == "warning":
            v_warns.append(entry)
          else:
            v_errs.append(entry)
        details["schema_errors"] = len(v_errs)
        if v_errs:
          _add_defect(
              label,
              "IFC_SCHEMA_VIOLATION",
              f"{len(v_errs)} schema violation(s), first: {'; '.join(v_errs[:5])}",
          )
        if v_warns:
          _add_warning(
              label,
              "IFC_SCHEMA_WARNING",
              f"{len(v_warns)} schema warning(s), first: {'; '.join(v_warns[:3])}",
          )
      except Exception as v_exc:  # pylint: disable=broad-exception-caught
        _add_warning(label, "IFC_VALIDATE_ERROR", f"ifcopenshell.validate failed: {str(v_exc)[:160]}")

    building_boxes_3d: list[tuple[str, float, float, float, float, float, float]] = []
    building_boxes_2d: list[tuple[str, float, float, float, float]] = []
    try:
      import ifcopenshell.geom as _ifc_geom  # pylint: disable=import-outside-toplevel
      geom_types = frozenset({
          "SweptSolid", "Brep", "CSG", "Clipping", "Tessellation",
          "SolidModel", "MappedRepresentation", "SurfaceModel", "AdvancedSweptSolid",
      })
      skip_classes = ("IfcOpeningElement", "IfcSpace", "IfcAnnotation", "IfcGrid")
      mep_classes = frozenset({
          "IfcCableCarrierSegment", "IfcPipeSegment", "IfcDuctSegment",
          "IfcCableSegment", "IfcFlowSegment", "IfcDistributionFlowElement",
      })
      obs_classes = frozenset({
          "IfcColumn", "IfcBeam", "IfcSlab", "IfcWall", "IfcWallStandardCase",
          "IfcMember", "IfcPlate", "IfcRoof", "IfcStair", "IfcRamp",
          "IfcFooting", "IfcCurtainWall",
          "IfcFurniture", "IfcFurnishingElement", "IfcFireSuppressionTerminal",
      })
      equip_classes = frozenset({
          "IfcElectricDistributionBoard", "IfcUnitaryEquipment",
          "IfcChiller", "IfcPump", "IfcFan",
          "IfcCoolingTower", "IfcBoiler", "IfcTransformer", "IfcSwitchgear",
      })
      minor_obs_classes = frozenset({
          "IfcFurniture", "IfcFurnishingElement", "IfcFireSuppressionTerminal",
      })
      mep_boxes_3d: list[tuple[str, str, str, float, float, float, float, float, float]] = []
      obs_boxes_3d: list[tuple[str, float, float, float, float, float, float]] = []
      equip_boxes_3d: list[tuple[str, float, float, float, float, float, float]] = []
      length_prefix: Any = "__UNSET__"
      try:
        for si_u in model.by_type("IfcSIUnit"):
          if (
              getattr(si_u, "UnitType", None) == "LENGTHUNIT"
              and getattr(si_u, "Name", None) == "METRE"
          ):
            length_prefix = getattr(si_u, "Prefix", None)
            break
      except Exception:  # pylint: disable=broad-exception-caught
        pass
      has_units_in_context = True
      try:
        projs = model.by_type("IfcProject")
        if projs and hasattr(projs[0], "UnitsInContext") and getattr(projs[0], "UnitsInContext") is None:
          has_units_in_context = False
      except Exception:  # pylint: disable=broad-exception-caught
        pass
      if not has_units_in_context:
        if length_prefix == "MILLI":
          _add_defect(
              label,
              "IFC_UNITS_UNLINKED",
              "IfcSIUnit declares MILLI-metre (mm) LENGTHUNIT, but IfcProject.UnitsInContext is None — ifcopenshell ignores unlinked units and treats mm coordinates as metres (1000x scale explosion); assign IfcUnitAssignment to IfcProject.UnitsInContext.",
          )
        else:
          _add_warning(
              label,
              "IFC_UNITS_UNLINKED",
              "IfcProject.UnitsInContext is None; attach IfcUnitAssignment to IfcProject.UnitsInContext so unit conversions are explicit.",
          )
      geom_settings = _ifc_geom.settings()
      try:
        geom_settings.set(geom_settings.USE_WORLD_COORDS, True)
      except Exception:  # pylint: disable=broad-exception-caught
        try:
          geom_settings.set("use-world-coords", True)
        except Exception:  # pylint: disable=broad-exception-caught
          pass
      t0 = time.monotonic()
      geom_checked = 0
      geom_failures: list[str] = []
      g_min = [float("inf"), float("inf"), float("inf")]
      g_max = [float("-inf"), float("-inf"), float("-inf")]
      g_has_verts = False

      def _prod_prio(p: Any) -> int:
        cls = p.is_a()
        if cls == "IfcBuilding":
          return 0
        if cls in mep_classes:
          return 1
        if (cls in obs_classes and cls not in minor_obs_classes) or cls in equip_classes:
          return 2
        if cls in minor_obs_classes:
          return 3
        return 4

      products = sorted(model.by_type("IfcProduct"), key=_prod_prio)
      for elem in products:
        if geom_checked >= 500 or (time.monotonic() - t0) >= 10.0:
          break
        ecls = elem.is_a()
        if ecls in skip_classes:
          continue
        rep = getattr(elem, "Representation", None)
        if rep is None:
          continue
        has_body = False
        for r in getattr(rep, "Representations", None) or ():
          if not getattr(r, "Items", None):
            continue
          if (
              getattr(r, "RepresentationIdentifier", None) == "Body"
              or getattr(r, "RepresentationType", None) in geom_types
          ):
            has_body = True
            break
        if not has_body:
          continue
        geom_checked += 1
        ename = str(getattr(elem, "Name", None) or getattr(elem, "GlobalId", None) or elem.id())
        try:
          shape = _ifc_geom.create_shape(geom_settings, elem)
          geom = getattr(shape, "geometry", None)
          verts = getattr(geom, "verts", None)
          if verts is None or len(verts) == 0:
            geom_failures.append(f"{ecls} '{ename}': empty tessellation")
          elif len(verts) >= 3:
            xs = verts[0::3]
            ys = verts[1::3]
            zs = verts[2::3]
            bx0, bx1 = min(xs), max(xs)
            by0, by1 = min(ys), max(ys)
            bz0, bz1 = min(zs), max(zs)
            if bx0 < g_min[0]:
              g_min[0] = bx0
            if by0 < g_min[1]:
              g_min[1] = by0
            if bz0 < g_min[2]:
              g_min[2] = bz0
            if bx1 > g_max[0]:
              g_max[0] = bx1
            if by1 > g_max[1]:
              g_max[1] = by1
            if bz1 > g_max[2]:
              g_max[2] = bz1
            g_has_verts = True
            if elem.is_a("IfcBuilding"):
              building_boxes_3d.append((ename, bx0, by0, bz0, bx1, by1, bz1))
              building_boxes_2d.append((ename, bx0, by0, bx1, by1))
            elif ecls in mep_classes:
              ot = str(getattr(elem, "ObjectType", None) or "").strip().lower()
              svc_key = f"{ecls}:{ot}" if (ecls in ("IfcFlowSegment", "IfcDistributionFlowElement") and ot) else ecls
              mep_boxes_3d.append((svc_key, ecls, ename, bx0, by0, bz0, bx1, by1, bz1))
            elif ecls in obs_classes:
              obs_boxes_3d.append((ename, bx0, by0, bz0, bx1, by1, bz1))
            elif ecls in equip_classes:
              equip_boxes_3d.append((ename, bx0, by0, bz0, bx1, by1, bz1))
        except Exception as g_exc:  # pylint: disable=broad-exception-caught
          geom_failures.append(f"{ecls} '{ename}': {str(g_exc)[:100]}")
      details["geom_checked"] = geom_checked
      details["geom_failures"] = len(geom_failures)
      if geom_checked >= 3 and g_has_verts:
        max_extent = max(g_max[0] - g_min[0], g_max[1] - g_min[1], g_max[2] - g_min[2])
        details["scene_extent"] = round(max_extent, 3)
        if 0.0 < max_extent < 0.5:
          _add_defect(
              label,
              "IFC_UNIT_SCALE_MISMATCH",
              (
                  f"Total 3D product extent in SI metres is only {max_extent:.4f} m (<0.5 m)"
                  " — coordinates appear to be written in metres under a MILLI-metre (mm)"
                  " IfcUnitAssignment (1000x under-scaled); scale coordinates to match"
                  " IfcSIUnit or set Prefix=None for metres."
              ),
          )
        elif max_extent > 5000.0:
          _add_defect(
              label,
              "IFC_UNIT_SCALE_MISMATCH",
              (
                  f"Total 3D product extent in SI metres is {max_extent:.1f} m (>5 km)"
                  " — coordinates appear to be written in millimetres without an active"
                  " MILLI-metre IfcProject.UnitsInContext (1000x over-scaled); link a MILLI"
                  " IfcSIUnit to IfcProject.UnitsInContext or convert coordinates to metres."
              ),
          )
        if len(mep_boxes_3d) >= 3 and max_extent >= 5.0:
          max_mep_seg_len = max(
              max(bx1 - bx0, by1 - by0, bz1 - bz0)
              for _sk, _mc, _mn, bx0, by0, bz0, bx1, by1, bz1 in mep_boxes_3d
          )
          if 0.0 < max_mep_seg_len < 0.10:
            _add_defect(
                label,
                "IFC_UNIT_SCALE_MISMATCH",
                (
                    f"All {len(mep_boxes_3d)} MEP segments are <0.10 m long in SI metres"
                    f" (max segment = {max_mep_seg_len:.4f} m inside a {max_extent:.1f} m"
                    " scene) — MEP extrusion lengths/profiles appear to be written in metres"
                    " under a MILLI-metre unit context (1000x under-scaled)."
                ),
            )
      if geom_failures:
        _add_defect(
            label,
            "IFC_GEOM_TESSELLATION_ERROR",
            f"{len(geom_failures)}/{geom_checked} product(s) failed Body tessellation: {'; '.join(geom_failures[:6])}",
        )
      b_overlaps: list[str] = []
      for bi in range(len(building_boxes_3d)):
        n1, ax0, ay0, az0, ax1, ay1, az1 = building_boxes_3d[bi]
        for bj in range(bi + 1, len(building_boxes_3d)):
          n2, cx0, cy0, cz0, cx1, cy1, cz1 = building_boxes_3d[bj]
          ox = min(ax1, cx1) - max(ax0, cx0)
          oy = min(ay1, cy1) - max(ay0, cy0)
          oz = min(az1, cz1) - max(az0, cz0)
          if ox > 0.05 and oy > 0.05 and oz > 0.05:
            b_overlaps.append(f"{n1} vs {n2} ({ox:.2f}x{oy:.2f}x{oz:.2f})")
      if b_overlaps:
        _add_defect(
            label,
            "IFC_BUILDING_OVERLAP",
            f"{len(b_overlaps)} world-space IfcBuilding AABB overlap(s): {', '.join(b_overlaps[:8])}",
        )
      if mep_boxes_3d and obs_boxes_3d:
        clash_tol = 0.02
        mep_clashes: list[str] = []
        for _sk, _mc, mn, mx0, my0, mz0, mx1, my1, mz1 in mep_boxes_3d:
          for on, ox0, oy0, oz0, ox1, oy1, oz1 in obs_boxes_3d:
            ox = min(mx1, ox1) - max(mx0, ox0)
            oy = min(my1, oy1) - max(my0, oy0)
            oz = min(mz1, oz1) - max(mz0, oz0)
            if ox > clash_tol and oy > clash_tol and oz > clash_tol:
              mep_clashes.append(f"{mn} vs {on}")
              if len(mep_clashes) >= 8:
                break
          if len(mep_clashes) >= 8:
            break
        if mep_clashes:
          _add_defect(
              label,
              "IFC_MEP_STRUCTURE_CLASH",
              f"{len(mep_clashes)}+ 3D MEP-vs-structure/rack AABB clash(es): {', '.join(mep_clashes[:8])}",
          )
      if mep_boxes_3d and equip_boxes_3d:
        clash_tol = 0.02
        eq_overlaps: list[str] = []
        for _sk, _mc, mn, mx0, my0, mz0, mx1, my1, mz1 in mep_boxes_3d:
          for eq_n, ex0, ey0, ez0, ex1, ey1, ez1 in equip_boxes_3d:
            ox = min(mx1, ex1) - max(mx0, ex0)
            oy = min(my1, ey1) - max(my0, ey0)
            oz = min(mz1, ez1) - max(mz0, ez0)
            if ox > clash_tol and oy > clash_tol and oz > clash_tol:
              eq_overlaps.append(f"{mn} vs {eq_n}")
              if len(eq_overlaps) >= 8:
                break
          if len(eq_overlaps) >= 8:
            break
        if eq_overlaps:
          _add_warning(
              label,
              "IFC_MEP_EQUIPMENT_OVERLAP_WARNING",
              f"{len(eq_overlaps)}+ 3D MEP-vs-equipment AABB overlap(s) (verify intentional service hookup rather than accidental routing clash through equipment): {', '.join(eq_overlaps[:8])}",
          )
      if len(mep_boxes_3d) >= 2:
        clash_tol = 0.02
        xs_clashes: list[str] = []
        same_clashes: list[str] = []
        for mi in range(len(mep_boxes_3d)):
          s1, c1, n1, ax0, ay0, az0, ax1, ay1, az1 = mep_boxes_3d[mi]
          for mj in range(mi + 1, len(mep_boxes_3d)):
            s2, c2, n2, cx0, cy0, cz0, cx1, cy1, cz1 = mep_boxes_3d[mj]
            if s1 == s2 and len(same_clashes) >= 8:
              continue
            if s1 != s2 and len(xs_clashes) >= 8:
              continue
            ox = min(ax1, cx1) - max(ax0, cx0)
            oy = min(ay1, cy1) - max(ay0, cy0)
            oz = min(az1, cz1) - max(az0, cz0)
            if ox > clash_tol and oy > clash_tol and oz > clash_tol:
              if s1 == s2:
                same_clashes.append(f"{n1} x {n2} ({s1})")
              else:
                xs_clashes.append(f"{n1} ({s1}) vs {n2} ({s2})")
            if len(xs_clashes) >= 8 and len(same_clashes) >= 8:
              break
          if len(xs_clashes) >= 8 and len(same_clashes) >= 8:
            break
        if xs_clashes:
          _add_defect(
              label,
              "IFC_MEP_CROSS_SERVICE_CLASH",
              f"{len(xs_clashes)}+ 3D cross-service MEP-vs-MEP AABB clash(es): {', '.join(xs_clashes[:8])}",
          )
        if same_clashes:
          _add_defect(
              label,
              "IFC_MEP_SAME_SERVICE_CLASH",
              f"{len(same_clashes)}+ 3D same-service MEP-vs-MEP AABB overlap(s) (terminate branches cleanly at spine outer surface instead of penetrating through spine volume): {', '.join(same_clashes[:8])}",
          )
      if len(mep_boxes_3d) >= 4:
        import math as _math  # pylint: disable=import-outside-toplevel

        by_svc: dict[str, list[tuple[str, str, str, float, float, float, float, float, float]]] = {}
        for row in mep_boxes_3d:
          by_svc.setdefault(row[0], []).append(row)
        isolated_segs: list[str] = []
        disconnected_svcs: list[str] = []
        for svc_key, grp in by_svc.items():
          if len(grp) < 4:
            continue
          n_grp = len(grp)
          parent = list(range(n_grp))

          def _uf_find(x: int) -> int:
            while parent[x] != x:
              parent[x] = parent[parent[x]]
              x = parent[x]
            return x

          def _uf_union(a: int, b: int) -> None:
            ra, rb = _uf_find(a), _uf_find(b)
            if ra != rb:
              parent[rb] = ra

          min_dist_arr = [float("inf")] * n_grp
          pair_dists: list[tuple[float, int, int]] = []
          for mi in range(n_grp):
            _s1, _c1, _n1, ax0, ay0, az0, ax1, ay1, az1 = grp[mi]
            for mj in range(mi + 1, n_grp):
              _s2, _c2, _n2, cx0, cy0, cz0, cx1, cy1, cz1 = grp[mj]
              dx = max(0.0, ax0 - cx1, cx0 - ax1)
              dy = max(0.0, ay0 - cy1, cy0 - ay1)
              dz = max(0.0, az0 - cz1, cz0 - az1)
              dist = _math.sqrt(dx * dx + dy * dy + dz * dz)
              if dist < min_dist_arr[mi]:
                min_dist_arr[mi] = dist
              if dist < min_dist_arr[mj]:
                min_dist_arr[mj] = dist
              if dist <= 0.50:
                _uf_union(mi, mj)
              else:
                pair_dists.append((dist, mi, mj))
          for mi in range(n_grp):
            if min_dist_arr[mi] > 0.50 and len(isolated_segs) < 6:
              isolated_segs.append(f"{grp[mi][2]} ({svc_key}, nearest={min_dist_arr[mi]:.2f}m)")
          comps: dict[int, list[int]] = {}
          for mi in range(n_grp):
            comps.setdefault(_uf_find(mi), []).append(mi)
          if len(comps) >= 2 and len(disconnected_svcs) < 4:
            sizes = sorted((len(v) for v in comps.values()), reverse=True)
            min_gap = float("inf")
            for dist, mi, mj in pair_dists:
              if _uf_find(mi) != _uf_find(mj) and dist < min_gap:
                min_gap = dist
            disconnected_svcs.append(
                f"{svc_key} ({len(comps)} components, sizes={sizes[:6]}, min_gap={min_gap:.2f}m)"
            )
        if isolated_segs:
          _add_warning(
              label,
              "IFC_MEP_ISOLATED_SEGMENT_WARNING",
              f"{len(isolated_segs)}+ floating/isolated MEP segment(s) >0.50 m from nearest same-class neighbor (verify continuous routing from service entry to all consumers): {', '.join(isolated_segs[:6])}",
          )
        if disconnected_svcs:
          _add_warning(
              label,
              "IFC_MEP_DISCONNECTED_NETWORK_WARNING",
              f"MEP service network(s) split into multiple disconnected components (>0.50 m gap — verify continuous feed from service entry to every served row/equipment, ignoring legitimately separate supply/return loops): {', '.join(disconnected_svcs[:4])}",
          )
        svc_extents: dict[str, Any] = {}
        for svc_key, grp in by_svc.items():
          if not grp:
            continue
          horiz_zs = [
              g[5]
              for g in grp
              if (g[8] - g[5]) < 0.45 and max(g[6] - g[3], g[7] - g[4]) >= 0.80
          ]
          svc_extents[svc_key] = {
              "count": len(grp),
              "min_m": [
                  round(min(g[3] for g in grp), 3),
                  round(min(g[4] for g in grp), 3),
                  round(min(g[5] for g in grp), 3),
              ],
              "max_m": [
                  round(max(g[6] for g in grp), 3),
                  round(max(g[7] for g in grp), 3),
                  round(max(g[8] for g in grp), 3),
              ],
              "horiz_z_min_m": round(min(horiz_zs), 3) if horiz_zs else None,
          }
        if svc_extents:
          details["mep_service_extents"] = svc_extents
    except ImportError:
      pass
    except Exception as g_top_exc:  # pylint: disable=broad-exception-caught
      _add_warning(label, "IFC_GEOM_CHECK_ERROR", f"ifcopenshell.geom check failed: {str(g_top_exc)[:160]}")

    try:
      for psv in model.by_type("IfcPropertySingleValue")[:500]:
        nv = getattr(psv, "NominalValue", None)
        wv = getattr(nv, "wrappedValue", None)
        if isinstance(wv, str) and len(wv) <= 500_000:
          ws = wv.strip()
          if ws.startswith("{") and ws.endswith("}"):
            try:
              parsed_prop = json.loads(ws)
            except ValueError:
              continue
            check_json_graph_refs(parsed_prop, label, _add_defect)
            _check_ifc_network_building_clearances(
                parsed_prop, building_boxes_2d, label, _add_defect, warn_cb=_add_warning
            )
    except Exception:  # pylint: disable=broad-exception-caught
      pass
  finally:
    if tmp_path:
      try:
        os.unlink(tmp_path)
      except OSError:
        pass
  return {
      "ran": True,
      "hard_defects": hard_defects,
      "warnings": warnings,
      "details": details,
  }


def audit_ifc_bytes_isolated(
    data: bytes, label: str, timeout_sec: float = 25.0
) -> dict[str, Any]:
  """Runs `audit_ifc_bytes_locally` in a child subprocess to survive OpenCASCADE SIGSEGV."""
  import subprocess  # pylint: disable=import-outside-toplevel
  import sys  # pylint: disable=import-outside-toplevel

  tmp_path = ""
  try:
    with tempfile.NamedTemporaryFile(suffix=".ifc", delete=False) as tf:
      tf.write(data)
      tmp_path = tf.name
    src_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sub_env = dict(os.environ)
    existing_pp = sub_env.get("PYTHONPATH", "")
    sub_env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
    code = (
        "import json, pathlib, sys; "
        "from ple_agent.audit import audit_ifc_bytes_locally; "
        "print(json.dumps(audit_ifc_bytes_locally(pathlib.Path(sys.argv[1]).read_bytes(), sys.argv[2])))"
    )
    try:
      proc = subprocess.run(
          [sys.executable, "-c", code, tmp_path, label],
          capture_output=True,
          text=True,
          timeout=timeout_sec,
          env=sub_env,
      )
    except subprocess.TimeoutExpired:
      return {
          "ran": True,
          "hard_defects": [{
              "path": label,
              "code": "IFC_GEOM_TIMEOUT",
              "message": f"Host IFC validator timed out after {timeout_sec:.0f}s; simplify/fix malformed geometry.",
          }],
          "warnings": [],
          "details": {"timeout": True},
      }
    if proc.returncode != 0:
      return {
          "ran": True,
          "hard_defects": [{
              "path": label,
              "code": "IFC_GEOM_CRASH",
              "message": (
                  f"Host IFC validator crashed (rc={proc.returncode}, likely malformed"
                  " STEP/OpenCASCADE geometry); rewrite valid IFC4 geometry and re-verify."
              ),
          }],
          "warnings": [],
          "details": {"crash_rc": proc.returncode},
      }
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
      if ln.startswith("{") and ln.endswith("}"):
        try:
          parsed = json.loads(ln)
          if isinstance(parsed, dict) and "ran" in parsed:
            return parsed
        except ValueError:
          continue
    return {
        "ran": False,
        "hard_defects": [],
        "warnings": [{
            "path": label,
            "code": "IFC_HOST_AUDIT_PARSE_ERROR",
            "message": (proc.stdout or proc.stderr or "")[:200],
        }],
        "details": {},
    }
  finally:
    if tmp_path:
      try:
        os.unlink(tmp_path)
      except OSError:
        pass


def build_preflight_command(workdir: str) -> str:
  """Returns a safe bash command running the bounded preflight inventory."""
  return _python_exec_cmd(_PREFLIGHT_PY, raw_arg=workdir)


def build_discover_command(
    workdir: str,
    baseline: dict[str, list[int]],
    *,
    truncated: bool = False,
    started_ns: int = 0,
) -> str:
  """Returns a safe bash command discovering newly created/modified deliverables."""
  return _python_exec_cmd(
      _DISCOVER_PY,
      payload_obj={
          "workdir": workdir,
          "baseline": baseline,
          "truncated": truncated,
          "started_ns": started_ns,
      },
  )


def build_audit_command(
    paths: list[str],
    active_facts: list[dict[str, Any]] | None = None,
    superseded: list[dict[str, Any]] | None = None,
    stale_facts: list[dict[str, Any]] | None = None,
    template_schemas: dict[str, Any] | None = None,
    source_documents: list[str] | None = None,
    has_libreoffice: bool | None = None,
    read_only: bool = False,
    workdir: str = "",
) -> str:
  """Returns a safe bash command executing the deterministic reopened-file auditor."""
  payload = {
      "paths": paths,
      "active_facts": active_facts or [],
      "superseded": superseded or [],
      "stale_facts": stale_facts or [],
      "template_schemas": template_schemas or {},
      "source_documents": source_documents or [],
      "has_libreoffice": has_libreoffice,
      "read_only": bool(read_only),
      "workdir": str(workdir or ""),
  }
  return _python_exec_cmd(_AUDIT_PY, payload_obj=payload)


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
      "fact_coverage": {},
  }


ACTIONABLE_WARNING_CODES: frozenset[str] = frozenset({
    "REGISTER_UNCITED_SOURCES_WARNING",
    "REGISTER_EMPTY_SHEET_WARNING",
    "REGISTER_LOW_COVERAGE_WARNING",
    "REGISTER_GENERIC_SCOPE_WARNING",
    "REGISTER_SINGLE_SOURCE_WARNING",
    "REGISTER_NICKNAME_WARNING",
    "REGISTER_POINTER_VALUE_WARNING",
    "STUB_PDF_WARNING",
    "PDF_NO_TEXT",
    "NARRATIVE_JSON_ONLY_WARNING",
    "STUB_BASIS_WARNING",
    "IFC_MEP_DISCONNECTED_NETWORK_WARNING",
    "IFC_MEP_ISOLATED_SEGMENT_WARNING",
    "IFC_MEP_UNFED_SERVICE_WARNING",
    "IFC_CORRIDOR_ROUND_CAP_OVERLAP",
    "XLSX_BLANK_CALC_COLUMN_WARNING",
    "XLSX_PARTIAL_ITEM_COVERAGE_WARNING",
    "XLSX_EMPTY_TEMPLATE_SHEET_WARNING",
    "UNRESOLVED_COMPETING_READING",
    "STRAY_SCRATCH_FILE_WARNING",
    "DXF_TITLE_BLOCK_SHEET_WARNING",
    "IFC_UTILITY_CROSSES_BUILDING_WARNING",
    "GOVERNING_CASE_INCONSISTENCY_WARNING",
    "DESIGN_CHECK_VIOLATION_WARNING",
})


def format_audit_summary(report: dict[str, Any]) -> str:
  """Formats an audit report into concise actionable feedback for the model."""
  status = "PASS" if report.get("ok") else "FAIL"
  lines = [f"Deterministic Export Audit: {status}"]
  files = report.get("files") or {}
  for path, info in files.items():
    if info.get("exists"):
      size = info.get("size", info.get("file_count", "?"))
      lines.append(f"  FILE OK: {path} (size/count={size})")
      extents = info.get("mep_service_extents")
      if not isinstance(extents, dict) or not extents:
        det = info.get("details")
        if isinstance(det, dict):
          extents = det.get("mep_service_extents")
      if isinstance(extents, dict) and extents:
        parts = [
            f"{sk}({v.get('count')} segs X={v['min_m'][0]}..{v['max_m'][0]}m Y={v['min_m'][1]}..{v['max_m'][1]}m Z={v['min_m'][2]}..{v['max_m'][2]}m"
            + (f" horizZ>={v['horiz_z_min_m']}m" if v.get("horiz_z_min_m") is not None else "")
            + ")"
            for sk, v in list(extents.items())[:6]
            if isinstance(v, dict) and isinstance(v.get("min_m"), list) and isinstance(v.get("max_m"), list)
        ]
        if parts:
          lines.append(f"    MEP world extents: {'; '.join(parts)}")
    else:
      lines.append(f"  FILE MISSING: {path}")
  defects = report.get("hard_defects") or []
  if defects:
    lines.append("Hard Defects (MUST FIX):")
    for d in defects[:20]:
      lines.append(f"  - [{d.get('code')}] {d.get('path')}: {d.get('message')}")
  warnings = report.get("warnings") or []
  if warnings:
    actionable = [
        w for w in warnings if str(w.get("code") or "") in ACTIONABLE_WARNING_CODES
    ]
    informational = [
        w for w in warnings if str(w.get("code") or "") not in ACTIONABLE_WARNING_CODES
    ]
    if actionable:
      lines.append(
          "Actionable Audit Warnings (INSPECT BEFORE PASS — escalate to"
          " [HARD_GATE_FAIL]/[EXPORT_DEFECT] if real):"
      )
      for w in actionable[:15]:
        lines.append(f"  - [{w.get('code')}] {w.get('path')}: {w.get('message')}")
    if informational:
      lines.append("Warnings:")
      for w in informational[:10]:
        lines.append(f"  - [{w.get('code')}] {w.get('path')}: {w.get('message')}")
  return "\n".join(lines)


def build_snapshot_command(
    scratch_dir: str, snapshot_id: str, paths: list[str]
) -> str:
  """Snapshots regular deliverable files (expanding directories) into `/tmp` scratch."""
  py = r"""
import base64, hashlib, json, os, shutil, sys
raw_b64 = sys.stdin.read().strip() if len(sys.argv) > 1 and sys.argv[1] == "-" else sys.argv[1]
cfg = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
dest_root = os.path.join(cfg["scratch_dir"], "snapshots", cfg["snapshot_id"])
os.makedirs(dest_root, exist_ok=True)

SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".venv", "venv"}
MAX_SNAP_FILES = 200
MAX_SNAP_BYTES = 256 * 1024 * 1024

targets = []
seen = set()
saved_dirs = []
known_dir_files = []
known_subdirs = []
for raw_p in cfg["paths"]:
    if not raw_p:
        continue
    p = os.path.abspath(raw_p)
    if os.path.islink(p):
        continue
    if os.path.isfile(p):
        if p not in seen:
            seen.add(p)
            targets.append(p)
    elif os.path.isdir(p):
        dir_files = []
        dir_subs = []
        dir_truncated = False
        for dp, dnames, fns in os.walk(p):
            dp_norm = os.path.abspath(dp)
            dnames[:] = sorted(d for d in dnames if d not in SKIP_DIRS)
            for dn in dnames:
                dir_subs.append(os.path.abspath(os.path.join(dp_norm, dn)))
            for fn in sorted(fns):
                if fn.endswith(".ple_restore_tmp") or fn.startswith(".ple_tmp_"):
                    continue
                full = os.path.abspath(os.path.join(dp_norm, fn))
                dir_files.append(full)
                if not os.path.islink(full) and os.path.isfile(full) and full not in seen:
                    if len(targets) < MAX_SNAP_FILES:
                        seen.add(full)
                        targets.append(full)
                    else:
                        dir_truncated = True
        if not dir_truncated:
            if p not in saved_dirs:
                saved_dirs.append(p)
            known_dir_files.extend(dir_files)
            known_subdirs.extend(dir_subs)

saved = []
total_bytes = 0
for idx, p in enumerate(targets[:MAX_SNAP_FILES]):
    try:
        sz = os.path.getsize(p)
    except OSError:
        continue
    if total_bytes + sz > MAX_SNAP_BYTES:
        continue
    blob = f"{idx:03d}_{hashlib.sha256(p.encode('utf-8')).hexdigest()[:16]}.bak"
    dst = os.path.join(dest_root, blob)
    shutil.copy2(p, dst)
    total_bytes += sz
    saved.append({"path": p, "blob": blob})

with open(os.path.join(dest_root, "_manifest.json"), "w", encoding="utf-8") as fh:
    json.dump({
        "saved": saved,
        "saved_dirs": saved_dirs,
        "known_dir_files": known_dir_files,
        "known_subdirs": known_subdirs,
    }, fh)
print(json.dumps({"ok": True, "saved": [s["path"] for s in saved], "saved_dirs": saved_dirs}))
"""
  return _python_exec_cmd(
      py,
      payload_obj={
          "scratch_dir": scratch_dir,
          "snapshot_id": snapshot_id,
          "paths": paths,
      },
  )


def build_rollback_command(
    scratch_dir: str,
    snapshot_id: str,
    remove_extra_paths: list[str] | None = None,
) -> str:
  """Atomically restores snapshotted deliverables and removes failed-repair extra files."""
  py = r"""
import base64, json, os, shutil, stat, sys
raw_b64 = sys.stdin.read().strip() if len(sys.argv) > 1 and sys.argv[1] == "-" else sys.argv[1]
cfg = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
src_root = os.path.join(cfg["scratch_dir"], "snapshots", cfg["snapshot_id"])
manifest = os.path.join(src_root, "_manifest.json")
if not os.path.isfile(manifest):
    print(json.dumps({"ok": False, "error": "snapshot not found"}))
    sys.exit(1)
with open(manifest, "r", encoding="utf-8") as fh:
    manifest_data = json.loads(fh.read())
saved = manifest_data.get("saved") or []
saved_dirs = [os.path.abspath(d) for d in (manifest_data.get("saved_dirs") or []) if d]
known_files = {os.path.abspath(p) for p in (manifest_data.get("known_dir_files") or []) if p}
known_subdirs = {os.path.abspath(p) for p in (manifest_data.get("known_subdirs") or []) if p}

def _force_rm_err(func, path, _exc):
    try:
        os.chmod(path, stat.S_IRWXU)
        func(path)
    except OSError:
        pass

def _rmtree_force(path):
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_rm_err)
    else:
        shutil.rmtree(path, onerror=_force_rm_err)

saved_paths = set()
restored = []
for entry in saved:
    p = os.path.abspath(entry["path"])
    blob = entry["blob"]
    saved_paths.add(p)
    src = os.path.join(src_root, blob)
    if os.path.isfile(src):
        parent = os.path.dirname(p) or "/"
        if os.path.lexists(parent) and not os.path.isdir(parent):
            os.unlink(parent)
        os.makedirs(parent, exist_ok=True)
        # If target regular file was replaced with a directory, clear it first
        # so atomic os.replace() never fails with IsADirectoryError/PermissionError.
        if os.path.isdir(p) and not os.path.islink(p):
            _rmtree_force(p)
        tmp = p + ".ple_restore_tmp"
        try:
            shutil.copy2(src, tmp)
            try:
                os.replace(tmp, p)
            except PermissionError:
                try:
                    os.chmod(p, stat.S_IRWXU)
                except OSError:
                    pass
                os.replace(tmp, p)
            restored.append(p)
        except Exception:
            try:
                if os.path.lexists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            raise
known_files |= saved_paths
removed = []
removed_set = set()
def _remove_extra(path):
    if not path:
        return
    norm = os.path.abspath(path)
    if norm in known_files or norm in removed_set:
        return
    if os.path.islink(norm) or os.path.isfile(norm):
        try:
            os.unlink(norm)
            removed.append(norm)
            removed_set.add(norm)
        except OSError:
            pass

for extra in cfg.get("remove_extra_paths") or []:
    _remove_extra(extra)

SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".venv", "venv"}
for d in saved_dirs:
    if not os.path.isdir(d) or os.path.islink(d):
        continue
    for dp, _dnames, fns in os.walk(d, topdown=False):
        dp_norm = os.path.abspath(dp)
        rel_parts = os.path.relpath(dp_norm, d).split(os.sep) if dp_norm != d else []
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        for fn in sorted(fns):
            if fn.endswith(".ple_restore_tmp") or fn.startswith(".ple_tmp_"):
                continue
            _remove_extra(os.path.join(dp_norm, fn))
        if dp_norm != d and dp_norm not in known_subdirs:
            try:
                os.rmdir(dp_norm)
            except OSError:
                # Only rmtree an unknown subdir if it contains no known files
                prefix = dp_norm + os.sep
                if not any(kf.startswith(prefix) for kf in known_files):
                    _rmtree_force(dp_norm)
print(json.dumps({"ok": True, "restored": restored, "removed": removed}))
"""
  return _python_exec_cmd(
      py,
      payload_obj={
          "scratch_dir": scratch_dir,
          "snapshot_id": snapshot_id,
          "remove_extra_paths": remove_extra_paths or [],
      },
  )


def build_hash_command(paths: list[str]) -> str:
  """Returns SHA-256 digests of regular files (expanding dirs) for read-only integrity checks."""
  py = r"""
import base64, hashlib, json, os, stat, sys
raw_b64 = sys.stdin.read().strip() if len(sys.argv) > 1 and sys.argv[1] == "-" else sys.argv[1]
cfg = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".venv", "venv"}
MAX_HASH_BYTES = 95 * 1024 * 1024
digests = {}
def hash_one(p):
    p = os.path.abspath(p)
    try:
        st = os.lstat(p)
    except OSError:
        digests[p] = "MISSING"
        return
    if os.path.islink(p):
        digests[p] = "SYMLINK:" + os.readlink(p)
        return
    if not stat.S_ISREG(st.st_mode):
        digests[p] = f"MODE:{oct(st.st_mode)}"
        return
    if st.st_size > MAX_HASH_BYTES:
        digests[p] = f"LARGE:{st.st_size}:{st.st_mtime_ns}"
        return
    try:
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        digests[p] = h.hexdigest()
    except OSError as exc:
        digests[p] = f"ERR:{type(exc).__name__}"

for raw_p in cfg.get("paths") or []:
    if not raw_p:
        continue
    p = os.path.abspath(raw_p)
    if os.path.isdir(p) and not os.path.islink(p):
        digests[p] = "DIR"
        for dp, dnames, fns in os.walk(p):
            dp_norm = os.path.abspath(dp)
            dnames[:] = sorted(d for d in dnames if d not in SKIP_DIRS)
            for fn in sorted(fns):
                if fn.endswith(".ple_restore_tmp") or fn.startswith(".ple_tmp_"):
                    continue
                hash_one(os.path.join(dp_norm, fn))
                if len(digests) >= 250:
                    break
            if len(digests) >= 250:
                break
    else:
        hash_one(p)
print(json.dumps({"ok": True, "digests": digests}))
"""
  return _python_exec_cmd(py, payload_obj={"paths": paths})


_RENDER_IMAGE_PY = r"""
import base64, io, json, os, re, secrets, shutil, subprocess, sys

raw_b64 = sys.stdin.read().strip() if len(sys.argv) > 1 and sys.argv[1] == "-" else sys.argv[1]
cfg = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
path = str(cfg["path"])
scratch_dir = str(cfg["scratch_dir"])
page = max(1, int(cfg.get("page") or 1))
dpi = max(72, min(300, int(cfg.get("dpi") or 150)))
crop = cfg.get("crop")
max_bytes = max(100_000, int(cfg.get("max_bytes") or 3_500_000))
max_dim = max(256, int(cfg.get("max_dim") or 2048))

def _fail(msg):
    print(json.dumps({"ok": False, "error": str(msg)[:400]}))
    sys.exit(0)

if not os.path.isfile(path):
    _fail(f"file not found: {path}")

os.makedirs(scratch_dir, exist_ok=True)
ext = os.path.splitext(path)[1].lower()
crop_vals = None
if isinstance(crop, (list, tuple)) and len(crop) == 4:
    try:
        x0, y0, x1, y1 = [float(v) for v in crop]
        if 0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0:
            crop_vals = (x0, y0, x1, y1)
        else:
            _fail(f"crop must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1 (got {crop})")
    except (TypeError, ValueError):
        _fail(f"invalid crop coordinates: {crop}")

pages = 1
raw_png = None
raw_mime = "image/png"
width = 0
height = 0
pil_img = None

try:
    from PIL import Image as _PILImage
except ImportError:
    _PILImage = None

if ext == ".pdf":
    rendered = False
    try:
        import fitz
        doc = fitz.open(path)
        try:
            pages = len(doc)
            if pages <= 0:
                _fail("PDF has 0 pages")
            if page > pages:
                _fail(f"requested page {page} exceeds PDF page count ({pages})")
            pg = doc[page - 1]
            clip = None
            if crop_vals is not None and _PILImage is None:
                r = pg.rect
                clip = fitz.Rect(
                    r.x0 + r.width * crop_vals[0],
                    r.y0 + r.height * crop_vals[1],
                    r.x0 + r.width * crop_vals[2],
                    r.y0 + r.height * crop_vals[3],
                )
            pix = pg.get_pixmap(dpi=dpi, clip=clip, alpha=False)
            raw_png = pix.tobytes("png")
            width, height = int(pix.width), int(pix.height)
            rendered = True
        finally:
            doc.close()
    except ImportError:
        pass
    except Exception as exc:
        _fail(f"PyMuPDF failed to render PDF: {exc}")

    if not rendered:
        pdftoppm = shutil.which("pdftoppm")
        if not pdftoppm:
            _fail("Cannot render PDF: neither PyMuPDF (fitz) nor pdftoppm is installed in the task container.")
        pdfinfo = shutil.which("pdfinfo")
        if pdfinfo:
            try:
                ir = subprocess.run([pdfinfo, path], capture_output=True, text=True, timeout=15)
                m = re.search(r"^Pages:\s*(\d+)", ir.stdout or "", re.M)
                if m:
                    pages = int(m.group(1))
                    if page > pages:
                        _fail(f"requested page {page} exceeds PDF page count ({pages})")
            except Exception:
                pass
        stem = os.path.join(scratch_dir, f"ppm_{secrets.token_hex(6)}")
        try:
            pr = subprocess.run(
                [pdftoppm, "-png", "-r", str(dpi), "-f", str(page), "-l", str(page), "-singlefile", path, stem],
                capture_output=True, text=True, timeout=30,
            )
            ppm_out = stem + ".png"
            if pr.returncode != 0 or not os.path.isfile(ppm_out):
                _fail(f"pdftoppm failed (rc={pr.returncode}): {(pr.stderr or '')[:200]}")
            with open(ppm_out, "rb") as fh:
                raw_png = fh.read()
            rendered = True
        finally:
            for cand in (stem + ".png",):
                try:
                    if os.path.exists(cand):
                        os.unlink(cand)
                except OSError:
                    pass

    if _PILImage is not None and raw_png is not None:
        pil_img = _PILImage.open(io.BytesIO(raw_png))
        pil_img.load()
        width, height = pil_img.size
        if crop_vals is not None:
            x0, y0, x1, y1 = crop_vals
            box = (
                max(0, int(round(x0 * width))),
                max(0, int(round(y0 * height))),
                min(width, max(1, int(round(x1 * width)))),
                min(height, max(1, int(round(y1 * height)))),
            )
            if box[2] > box[0] and box[3] > box[1]:
                pil_img = pil_img.crop(box)
                width, height = pil_img.size
elif _PILImage is not None:
    try:
        pil_img = _PILImage.open(path)
        pil_img.load()
        width, height = pil_img.size
        if crop_vals is not None:
            x0, y0, x1, y1 = crop_vals
            box = (
                max(0, int(round(x0 * width))),
                max(0, int(round(y0 * height))),
                min(width, max(1, int(round(x1 * width)))),
                min(height, max(1, int(round(y1 * height)))),
            )
            if box[2] > box[0] and box[3] > box[1]:
                pil_img = pil_img.crop(box)
                width, height = pil_img.size
    except Exception as exc:
        _fail(f"PIL failed to open image: {exc}")
else:
    if crop_vals is not None:
        _fail("PIL (Pillow) is not installed in the task container; cannot crop image.")
    with open(path, "rb") as fh:
        raw_png = fh.read()
    mime_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
    raw_mime = mime_map.get(ext, "image/png")

out_bytes = None
out_mime = raw_mime
out_ext = ".png"
if pil_img is not None:
    w, h = pil_img.size
    if max(w, h) > max_dim:
        scale = float(max_dim) / float(max(w, h))
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resamp = getattr(getattr(_PILImage, "Resampling", _PILImage), "LANCZOS", 1)
        pil_img = pil_img.resize((nw, nh), resamp)
    width, height = pil_img.size
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG", optimize=True)
    out_bytes = buf.getvalue()
    out_mime = "image/png"
    out_ext = ".png"
    if len(out_bytes) > max_bytes:
        rgb = pil_img.convert("RGB")
        for qual in (88, 72):
            jbuf = io.BytesIO()
            rgb.save(jbuf, format="JPEG", quality=qual, optimize=True)
            cand = jbuf.getvalue()
            out_bytes = cand
            out_mime = "image/jpeg"
            out_ext = ".jpg"
            if len(out_bytes) <= max_bytes:
                break
        if len(out_bytes) > max_bytes:
            w, h = rgb.size
            scale = 0.65
            resamp = getattr(getattr(_PILImage, "Resampling", _PILImage), "LANCZOS", 1)
            rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), resamp)
            width, height = rgb.size
            jbuf = io.BytesIO()
            rgb.save(jbuf, format="JPEG", quality=72, optimize=True)
            out_bytes = jbuf.getvalue()
else:
    out_bytes = raw_png
    out_ext = ".jpg" if out_mime == "image/jpeg" else ".png"

if not out_bytes:
    _fail("rendered image is empty")
if len(out_bytes) > max_bytes:
    _fail(f"image exceeds {max_bytes} bytes after compression ({len(out_bytes)} bytes); lower dpi or crop region")

tmp_out = os.path.join(scratch_dir, f"view_{secrets.token_hex(6)}{out_ext}")
with open(tmp_out, "wb") as fh:
    fh.write(out_bytes)

print(json.dumps({
    "ok": True,
    "tmp_path": tmp_out,
    "mime": out_mime,
    "width": int(width),
    "height": int(height),
    "pages": int(pages),
    "bytes": len(out_bytes),
}))
"""


def build_render_image_command(
    path: str,
    scratch_dir: str,
    *,
    page: int = 1,
    dpi: int = 150,
    crop: list[float] | None = None,
    max_bytes: int = 3_500_000,
    max_dim: int = 2048,
) -> str:
  """Returns a safe bash command rendering/cropping a PDF page or image into scratch."""
  return _python_exec_cmd(
      _RENDER_IMAGE_PY,
      payload_obj={
          "path": path,
          "scratch_dir": scratch_dir,
          "page": int(page),
          "dpi": int(dpi),
          "crop": crop,
          "max_bytes": int(max_bytes),
          "max_dim": int(max_dim),
      },
  )


def build_cleanup_command(scratch_dir: str) -> str:
  """Removes harness scratch directory under `/tmp` cleanly before `done`."""
  if not scratch_dir.startswith("/tmp/.ple_scratch_"):
    return "true"
  return f"rm -rf {shlex.quote(scratch_dir)}"


_HYDRATE_XLSX_CACHE_PY = r"""
import base64, json, os, shutil, subprocess, sys, tempfile, zipfile

payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
targets = payload.get("targets") or []
scratch_dir = payload.get("scratch_dir") or "/tmp"

XLSX_ERRORS = frozenset({"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!"})

lo_bin = shutil.which("libreoffice") or shutil.which("soffice")
if not lo_bin:
    print(json.dumps({"ok": False, "reason": "no_libreoffice", "hydrated": [], "skipped": targets}))
    raise SystemExit(0)

try:
    import openpyxl
except ImportError:
    print(json.dumps({"ok": False, "reason": "no_openpyxl", "hydrated": [], "skipped": targets}))
    raise SystemExit(0)

def _inspect_xlsx(path):
    wb_f = openpyxl.load_workbook(path, data_only=False, read_only=True)
    wb_v = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        sheets = list(wb_f.sheetnames)
        formulas = 0
        populated = 0
        stale = 0
        errors = 0
        for sn in sheets:
            ws_f = wb_f[sn]
            ws_v = wb_v[sn]
            for rf, rv in zip(ws_f.iter_rows(values_only=True), ws_v.iter_rows(values_only=True)):
                for vf, vv in zip(rf, rv):
                    ftxt = vf if (isinstance(vf, str) and vf.startswith("=")) else None
                    if ftxt is not None:
                        formulas += 1
                        if vv is None:
                            if '""' not in ftxt:
                                stale += 1
                        else:
                            populated += 1
                    if isinstance(vv, str) and vv.strip() in XLSX_ERRORS:
                        errors += 1
        return {
            "sheets": sheets,
            "formulas": formulas,
            "populated": populated,
            "stale": stale,
            "errors": errors,
        }
    finally:
        wb_f.close()
        wb_v.close()

def _recalc_one(src_xlsx, work_root):
    before = _inspect_xlsx(src_xlsx)
    if before["formulas"] == 0 or before["stale"] == 0:
        return None, "not_stale"
    sub_dir = tempfile.mkdtemp(prefix="hx_", dir=work_root)
    prof_dir = os.path.join(sub_dir, "lo_profile")
    out_dir = os.path.join(sub_dir, "out")
    os.makedirs(prof_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    in_copy = os.path.join(sub_dir, os.path.basename(src_xlsx))
    shutil.copy2(src_xlsx, in_copy)
    cmd = [
        lo_bin,
        f"-env:UserInstallation=file://{prof_dir}",
        "--headless",
        "--norestore",
        "--nodefault",
        "--nofirststartwizard",
        "--convert-to",
        "xlsx",
        "--outdir",
        out_dir,
        in_copy,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    out_xlsx = os.path.join(out_dir, os.path.basename(in_copy))
    if r.returncode != 0 or not os.path.isfile(out_xlsx):
        return None, f"lo_failed_rc_{r.returncode}"
    after = _inspect_xlsx(out_xlsx)
    if after["sheets"] != before["sheets"]:
        return None, "sheet_mismatch"
    if after["formulas"] < before["formulas"]:
        return None, "formula_loss"
    if after["errors"] > before["errors"]:
        return None, f"new_errors_{before['errors']}_to_{after['errors']}"
    if after["populated"] <= before["populated"] or after["stale"] >= before["stale"]:
        return None, "no_cache_improvement"
    return out_xlsx, {"before": before, "after": after}

hydrated = []
skipped = []
os.makedirs(scratch_dir, exist_ok=True)
work_root = tempfile.mkdtemp(prefix="hydrate_", dir=scratch_dir)
try:
    standalone = []
    by_zip = {}
    for t in targets[:8]:
        ts = str(t or "").strip()
        if not ts:
            continue
        if "::" in ts:
            zp, member = ts.split("::", 1)
            by_zip.setdefault(zp, []).append(member)
        else:
            standalone.append(ts)

    for xp in standalone:
        if not os.path.isfile(xp) or os.path.islink(xp):
            skipped.append({"target": xp, "reason": "missing_or_symlink"})
            continue
        try:
            out_xlsx, info = _recalc_one(xp, work_root)
            if out_xlsx is None:
                skipped.append({"target": xp, "reason": info})
                continue
            tmp_dst = xp + ".ple_hyd_tmp"
            shutil.copy2(out_xlsx, tmp_dst)
            os.replace(tmp_dst, xp)
            hydrated.append({"target": xp, **info})
        except Exception as exc:
            skipped.append({"target": xp, "reason": str(exc)[:140]})

    for zp, members in by_zip.items():
        if not os.path.isfile(zp) or os.path.islink(zp) or not zipfile.is_zipfile(zp):
            skipped.append({"target": zp, "reason": "invalid_zip"})
            continue
        replacements = {}
        try:
            with zipfile.ZipFile(zp, "r") as zf:
                names = set(zf.namelist())
                for m in members:
                    if m not in names:
                        skipped.append({"target": f"{zp}::{m}", "reason": "missing_member"})
                        continue
                    ext_dir = tempfile.mkdtemp(prefix="zm_", dir=work_root)
                    ext_path = os.path.join(ext_dir, os.path.basename(m) or "book.xlsx")
                    with open(ext_path, "wb") as out_fh:
                        out_fh.write(zf.read(m))
                    out_xlsx, info = _recalc_one(ext_path, work_root)
                    if out_xlsx is None:
                        skipped.append({"target": f"{zp}::{m}", "reason": info})
                    else:
                        with open(out_xlsx, "rb") as rf:
                            replacements[m] = (rf.read(), info)
            if replacements:
                tmp_zip = zp + ".ple_hyd_tmp"
                with zipfile.ZipFile(zp, "r") as zin, zipfile.ZipFile(
                    tmp_zip, "w", compression=zipfile.ZIP_DEFLATED
                ) as zout:
                    for zi in zin.infolist():
                        if zi.filename in replacements:
                            zout.writestr(zi.filename, replacements[zi.filename][0])
                        else:
                            zout.writestr(zi, zin.read(zi.filename))
                os.replace(tmp_zip, zp)
                for m, (_b, info) in replacements.items():
                    hydrated.append({"target": f"{zp}::{m}", **info})
        except Exception as exc:
            skipped.append({"target": zp, "reason": str(exc)[:140]})
finally:
    shutil.rmtree(work_root, ignore_errors=True)

print(json.dumps({"ok": bool(hydrated), "hydrated": hydrated, "skipped": skipped}))
"""


def build_hydrate_xlsx_cache_command(
    targets: list[str], scratch_dir: str = "/tmp"
) -> str:
  """Returns a safe zero-LLM command to hydrate STALE_XLSX_CACHE workbooks via LibreOffice."""
  return _python_exec_cmd(
      _HYDRATE_XLSX_CACHE_PY,
      payload_obj={"targets": list(targets[:8]), "scratch_dir": scratch_dir},
  )
