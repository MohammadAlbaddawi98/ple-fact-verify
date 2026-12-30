"""Container, MCP, and structured engineering state tools for the harness.

Enforces read-only isolation for the independent blind verifier, atomic file
writes, external-action idempotency for mutating MCP calls, and deterministic
reopened-deliverable auditing.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import posixpath
import re
import secrets
import shlex
import zipfile
from typing import Any

import taskbridge

from ple_agent import audit, experts
from ple_agent.client import clip_text
from ple_agent.config import Config
from ple_agent.state import WorkspaceState


def _rel_to_root(path: str, root: str) -> str:
  if not root or not path:
    return path
  root_p = root.rstrip("/") + "/"
  norm = path.replace("\\", "/")
  return norm[len(root_p):] if norm.startswith(root_p) else path


def _collapse_preflight_docs(paths: list[str], cap: int = 35) -> list[str]:
  """Collapses >=5 sibling files sharing a leading prefix into one summary line."""
  buckets: dict[tuple[str, str], list[str]] = {}
  for raw in paths:
    norm = str(raw or "").replace("\\", "/")
    if not norm:
      continue
    pdir, bn = posixpath.split(norm)
    stem = posixpath.splitext(bn)[0]
    m_pre = re.match(r"^([A-Za-z]+(?:_[A-Za-z]+)*?)(?:[_-][A-Za-z]?\d|[_-]\d)", stem)
    pfx = m_pre.group(1) if m_pre else ""
    key = (pdir, pfx.lower()) if pfx else (pdir, bn.lower())
    buckets.setdefault(key, []).append(norm)
  out: list[str] = []
  for (pdir, _k), grp in sorted(buckets.items()):
    if len(grp) >= 5:
      grp_s = sorted(grp)
      first_bn = posixpath.basename(grp_s[0])
      last_bn = posixpath.basename(grp_s[-1])
      prefix = f"{pdir}/" if pdir else ""
      out.append(f"{prefix}{first_bn} .. {last_bn} ({len(grp_s)} files)")
    else:
      out.extend(sorted(grp))
  return out[:cap]


def tool_spec(
    name: str, description: str, required: list[str], /, **properties: Any
) -> dict[str, Any]:
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": properties,
              "required": required,
          },
      },
  }


def unique_tool_name(name: str, taken: Any) -> str:
  candidate, n = name[:64], 1
  while candidate in taken:
    n += 1
    candidate = f"{name[:63 - len(str(n))]}_{n}"
  return candidate


def _detect_server_subapps(
    server_name: str, tool_names: list[str]
) -> dict[str, str]:
  """Splits multiplexed MCP servers (>=10 tools, >=2 prefixes with >=2 tools) into units."""
  if len(tool_names) < 10:
    return {tn: server_name for tn in tool_names}
  prefix_re = re.compile(r"^([a-z][a-z0-9]*(?:_v\d+)?)_", re.I)
  prefixes: dict[str, str] = {}
  counts: dict[str, int] = {}
  for tn in tool_names:
    m = prefix_re.match(tn)
    if m:
      pfx = m.group(1).lower()
      prefixes[tn] = pfx
      counts[pfx] = counts.get(pfx, 0) + 1
  multi_prefixes = {pfx for pfx, cnt in counts.items() if cnt >= 2}
  if len(multi_prefixes) < 2:
    return {tn: server_name for tn in tool_names}
  return {
      tn: (
          f"{server_name}:{prefixes[tn]}"
          if prefixes.get(tn) in multi_prefixes
          else server_name
      )
      for tn in tool_names
  }


BASE_READ_TOOLS = [
    tool_spec(
        "bash",
        "Run a bash command in the task container starting in workdir. Each call"
        " starts a fresh shell; only files persist.",
        ["command"],
        command={"type": "string"},
        timeout_sec={
            "type": "integer",
            "description": "Command timeout in seconds (default 120, max 600).",
        },
    ),
    tool_spec(
        "read_file",
        "Read a UTF-8 text file from the task container. Optional 1-based offset"
        " and limit return line-numbered slices for long files (large unpaged"
        " files >12 KB or >350 lines auto-page with line numbers). NEVER use on"
        " binary files (.xlsx, .pdf, .docx, .zip, .ifc, .dxf, images);"
        " use view_image for images/PDF drawing pages and bash with python3 for"
        " other binary files.",
        ["path"],
        path={"type": "string"},
        offset={
            "type": "integer",
            "description": "Optional 1-based first line number to return.",
        },
        limit={
            "type": "integer",
            "description": "Optional max lines to return (default 2000 when offset is set).",
        },
    ),
    tool_spec(
        "view_image",
        "Inspect an image (.png, .jpg, .jpeg, .gif, .webp, .bmp, .tif) or"
        " render a PDF page visually via multimodal input. Use `page` (1-based)"
        " and optional normalized `crop=[x0, y0, x1, y1]` (0..1) to read"
        " framing grids, openings, title blocks, single-line diagrams, or QA"
        " rendered deliverable pages.",
        ["path"],
        path={"type": "string"},
        page={
            "type": "integer",
            "description": "1-based PDF page number (default 1; ignored for images).",
        },
        dpi={
            "type": "integer",
            "description": "PDF render resolution DPI, 72..300 (default 150).",
        },
        crop={
            "type": "array",
            "items": {"type": "number"},
            "description": "Optional normalized crop rectangle [x0, y0, x1, y1] in 0..1.",
        },
        detail={
            "type": "string",
            "enum": ["auto", "low", "high"],
            "description": "Vision detail level (default 'high').",
        },
    ),
    tool_spec(
        "audit_deliverables",
        "Deterministically reopen delivered files on disk and check existence,"
        " non-symlink regular file, size limit, XLSX formula errors and stale"
        " cached values, ZIP integrity + nested files, PDF/DOCX extractable"
        " text and placeholders, IFC/DXF/JSON/CSV/PY syntax, and superseded"
        " revision values from the Fact Ledger.",
        [],
        paths={
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Optional list of deliverable paths to audit. Defaults to all"
                " recorded requirement and modified paths."
            ),
        },
    ),
]

WRITE_TOOLS = [
    tool_spec(
        "write_file",
        "Create or overwrite a text file in the task container atomically;"
        " parent directories are created automatically.",
        ["path", "content"],
        path={"type": "string"},
        content={"type": "string"},
        append={
            "type": "boolean",
            "description": "Append to the file instead of overwriting.",
        },
    ),
    tool_spec(
        "edit_file",
        "Replace exact text in a file. old_text must match uniquely unless"
        " replace_all is true.",
        ["path", "old_text", "new_text"],
        path={"type": "string"},
        old_text={"type": "string"},
        new_text={"type": "string"},
        replace_all={"type": "boolean"},
    ),
]

STATE_TOOLS = [
    tool_spec(
        "record_requirement",
        "Register or update one or more requirements in the structured"
        " Requirement Checklist (stored in harness memory, never in task"
        " deliverables). Prefer batching multiple requirements via `items=[...]`"
        " in a single call.",
        [],
        items={
            "type": "array",
            "items": {"type": "object"},
            "description": (
                "Optional batch list of requirement objects (each accepting"
                " req_id, description, deliverable_path, expected_format,"
                " units_or_rounding, source, explicit, validation_plan,"
                " status, notes)."
            ),
        },
        req_id={"type": "string"},
        description={"type": "string"},
        deliverable_path={"type": "string"},
        expected_format={"type": "string"},
        units_or_rounding={"type": "string"},
        source={"type": "string"},
        explicit={"type": "boolean"},
        validation_plan={"type": "string"},
        status={
            "type": "string",
            "enum": ["pending", "verified", "failed", "unknown"],
        },
        notes={"type": "string"},
    ),
    tool_spec(
        "record_fact",
        "Record or update one or more verified engineering facts with value,"
        " unit, source locator, revision, authority, confidence, competing"
        " readings, and dependent fact IDs. Updating a value automatically"
        " invalidates dependents and records the old value as superseded."
        " Prefer batching multiple facts via `items=[...]` in a single call.",
        [],
        items={
            "type": "array",
            "items": {"type": "object"},
            "description": (
                "Optional batch list of fact objects (each accepting fact_id,"
                " key, value, unit, source_locator, revision, authority, scope,"
                " confidence, competing_readings, dependents)."
            ),
        },
        fact_id={"type": "string"},
        key={"type": "string"},
        value={"type": "string"},
        unit={"type": "string"},
        source_locator={"type": "string"},
        revision={"type": "string"},
        authority={
            "type": "string",
            "enum": ["issued", "addendum", "contract", "draft", "working"],
        },
        scope={"type": "string"},
        confidence={
            "type": "string",
            "enum": ["verified", "tentative", "unknown", "superseded"],
        },
        competing_readings={"type": "array", "items": {"type": "string"}},
        dependents={"type": "array", "items": {"type": "string"}},
    ),
    tool_spec(
        "invalidate_fact",
        "Invalidate a fact and all transitive dependent facts when a governing"
        " revision or calculation changes.",
        ["fact_id"],
        fact_id={"type": "string"},
        reason={"type": "string"},
    ),
    tool_spec(
        "snapshot_deliverables",
        "Save a verified candidate snapshot of current deliverables to scratch"
        " storage outside deliverable directories so bad edits can be rolled"
        " back.",
        ["label"],
        label={"type": "string"},
        paths={"type": "array", "items": {"type": "string"}},
    ),
    tool_spec(
        "rollback_deliverables",
        "Atomically restore a previously snapshotted valid deliverable set.",
        [],
        snapshot_id={
            "type": "string",
            "description": "Snapshot ID to restore (defaults to best valid snapshot).",
        },
    ),
]

MCP_CATALOG_TOOLS = [
    tool_spec(
        "mcp_find",
        "Search task MCP tool descriptions and parameter schemas.",
        ["query"],
        query={"type": "string"},
    ),
    tool_spec(
        "mcp_call",
        "Invoke one of the task's MCP tools by exact listed name.",
        ["tool", "arguments"],
        tool={"type": "string"},
        arguments={"type": "object"},
    ),
]

EXPERT_CHECK_TOOL = tool_spec(
    "engineering_check",
    "Run a deterministic zero-LLM-token, read-only discipline engineering "
    "verification check (units_convert, mechanical_hydronics, "
    "electrical_feeder, structural_equilibrium, civil_datum_geotech, "
    "cad_clearance_continuity, cost_lcc_reconcile, hvac_fire_cfd, "
    "hydraulics_shoring, load_combinations). Checks exact & rounded limits "
    "and flags <5% borderline margins.",
    ["check_type", "params"],
    check_type={
        "type": "string",
        "enum": list(experts.VALID_CHECK_TYPES),
    },
    params={
        "type": "object",
        "description": (
            "Parameters for check_type (unrecognized/empty keys return exact expected_params). "
            "Core keys: units_convert(value,from_unit,to_unit); "
            "mechanical_hydronics(heat_load_kw,dt_c,pipe_id_m|mm|in); "
            "electrical_feeder(voltage_v,load_kw|load_kva|current_a,...); "
            "structural_equilibrium(forces_kn|moments_kn_m|diaphragm_shear_kn+diaphragm_length_m|demand+capacity); "
            "civil_datum_geotech(datum_offset_m+local_elevations_m+reported_datum_elevations_m|footing_invert_m+groundwater_elev_m|q_applied_kpa+q_ult_kpa); "
            "cad_clearance_continuity(segments:[{id|name,p0|start,p1|end,radius_m}],obstacles:[{id|name,min,max|bbox}]); "
            "cost_lcc_reconcile(items|alternatives|capex+discount_rate+study_years); "
            "hvac_fire_cfd(hrr_kw+cell_size_m|flush_velocity_m_s+pipe_id_m|npsh_a_m+npsh_r_m|wind_from_deg_cw_north); "
            "hydraulics_shoring(weir_coeff+crest_length_m+head_m|manning_n+...|phi_deg+...|resource_intervals+resource_cap); "
            "load_combinations(method,D,L,Lr,S,R,W,E)."
        ),
    },
)

BINARY_EXTENSIONS = frozenset({
    ".xlsx", ".xls", ".xlsm", ".zip", ".pdf", ".docx", ".doc", ".pptx", ".ppt",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp",
    ".dwg", ".rvt", ".bin", ".tar", ".gz", ".7z", ".sqlite", ".db", ".parquet",
})
IMAGE_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
})
DIRECT_IMAGE_MAGIC = (
    (b"\x89PNG", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF8", "image/gif"),
    (b"RIFF", "image/webp"),
)
MAX_VIEW_IMAGE_BYTES = 4 * 1024 * 1024

_REQ_FIELDS = frozenset({
    "req_id",
    "description",
    "deliverable_path",
    "expected_format",
    "units_or_rounding",
    "source",
    "explicit",
    "validation_plan",
    "status",
    "notes",
})
_FACT_FIELDS = frozenset({
    "fact_id",
    "key",
    "value",
    "unit",
    "source_locator",
    "revision",
    "authority",
    "scope",
    "confidence",
    "competing_readings",
    "dependents",
})


class MCPServerWrapper(taskbridge.MCPClient):
  """Streamable HTTP MCP client for a single task application server."""

  def __init__(
      self, session: taskbridge.Session, spec: dict[str, Any], result_limit: int
  ) -> None:
    super().__init__(session, spec["url"], client="ple-fact-verify")
    self.name = spec["name"]
    self.result_limit = result_limit
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    await self.initialize()
    self.tools = await self.list_tools()

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    result = await self.call_tool(name, arguments)
    parts: list[str] = []
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        parts.append(json.dumps(item.get("resource"))[: self.result_limit])
      elif kind == "resource_link":
        parts.append(json.dumps(item)[: self.result_limit])
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    return f"error: {text}" if result.get("isError") else text


class ToolExecutor:
  """Executes container, MCP, and state tools with safety and idempotency guards."""

  def __init__(
      self,
      session: taskbridge.Session,
      config: Config,
      state: WorkspaceState,
      finish_margin_sec: float,
  ) -> None:
    self.session = session
    self.config = config
    self.state = state
    self.finish_margin_sec = finish_margin_sec
    self.mcp_map: dict[str, tuple[MCPServerWrapper, dict[str, Any]]] = {}
    self.mcp_tool_unit: dict[str, str] = {}
    self.mcp_direct_functions: list[dict[str, Any]] = []
    self.mcp_use_catalog = False
    self.mcp_prompt_section = ""
    self.mcp_verifier_prompt_section = ""
    self._preflight_captured = False
    self._fresh_audit_cache: tuple[tuple[str, ...], dict[str, Any], str] | None = None

  def _invalidate_audit_cache(self) -> None:
    self._fresh_audit_cache = None

  def _project_root_fallback(self, resolved: str) -> str | None:
    """Maps a missing workdir-relative read path into detected `project_root`."""
    proot = self.state.project_root
    if not proot:
      return None
    wd = self.session.workdir.rstrip("/") + "/"
    pr = proot.rstrip("/")
    if not resolved.startswith(wd):
      return None
    if resolved == pr or resolved.startswith(pr + "/"):
      return None
    rel = resolved[len(wd):]
    if not rel:
      return None
    return posixpath.normpath(posixpath.join(pr, rel))

  def resolve_path(self, path: str) -> str:
    if path.startswith("/"):
      return posixpath.normpath(path)
    return posixpath.normpath(posixpath.join(self.session.workdir, path))

  def resolve_audit_path(self, path: str) -> str:
    if path.startswith("/"):
      return posixpath.normpath(path)
    if self.state.project_root:
      base_name = posixpath.basename(self.state.project_root.rstrip("/"))
      norm_rel = posixpath.normpath(path).lstrip("/")
      if base_name and norm_rel != base_name and not norm_rel.startswith(f"{base_name}/"):
        return posixpath.normpath(posixpath.join(self.state.project_root, norm_rel))
    return self.resolve_path(path)

  def canonical_disk_path(self, path: str) -> str:
    """Resolves a deliverable path to its backing regular file (maps `*.zip/<member>` to `*.zip`)."""
    resolved = self.resolve_audit_path(path)
    m = re.search(r"\.zip/", resolved, re.IGNORECASE)
    if m:
      return resolved[: m.end() - 1]
    return resolved

  async def connect_mcp(self) -> str:
    """Connects to all declared task MCP servers and sets direct vs catalog mode."""
    for spec in self.session.mcp_servers:
      server = MCPServerWrapper(
          self.session, spec, self.config.tool_result_chars
      )
      try:
        await server.start()
      except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
        await self.session.log(f"MCP server {server.name} unavailable: {exc}")
        continue
      unit_map = _detect_server_subapps(
          server.name, [str(t["name"]) for t in server.tools]
      )
      units = sorted(set(unit_map.values()))
      for unit in units:
        if unit not in self.state.connected_mcp_servers:
          self.state.connected_mcp_servers.append(unit)
      for t in server.tools:
        raw_name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        exposed_name = unique_tool_name(raw_name, self.mcp_map)
        self.mcp_map[exposed_name] = (server, t)
        self.mcp_tool_unit[exposed_name] = unit_map.get(
            str(t["name"]), server.name
        )
      await self.session.log(
          f"MCP server {server.name}: connected ({len(server.tools)} tools)"
      )
    if not self.mcp_map:
      self.mcp_prompt_section = ""
      self.mcp_verifier_prompt_section = ""
      return ""
    functions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (t.get("description") or t["name"])[:1024],
                "parameters": (
                    {
                        k: v
                        for k, v in (t.get("inputSchema") or {}).items()
                        if k != "$schema"
                    }
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp_map.items()
    ]
    base_count = len(BASE_READ_TOOLS) + len(WRITE_TOOLS) + len(STATE_TOOLS) + (
        1 if self.config.discipline_experts else 0
    )
    if (
        len(json.dumps(functions)) <= self.config.direct_mcp_chars
        and base_count + len(functions) <= self.config.max_tools
    ):
      self.mcp_direct_functions = functions
      self.mcp_use_catalog = False
      self.mcp_prompt_section = (
          "\n\nTask MCP tools are directly available as `<server>__<tool>`."
          " Before invoking any state-mutating MCP action (send, create,"
          " close, update), verify evidence and never duplicate prior actions."
      )
      ro_count = sum(
          1
          for name, (_, t) in self.mcp_map.items()
          if not self.state.actions.is_mutating_tool(name, t.get("annotations"))
      )
      self.mcp_verifier_prompt_section = (
          f"\n\nRead-only task MCP tools ({ro_count} available as"
          " `<server>__<tool>`) may be queried to independently verify records"
          " and state changes."
          if ro_count
          else ""
      )
    else:
      self.mcp_direct_functions = []
      self.mcp_use_catalog = True
      by_server: dict[str, list[str]] = {}
      ro_by_server: dict[str, list[str]] = {}
      for name, (srv, t) in self.mcp_map.items():
        unit = self.mcp_tool_unit.get(name, srv.name)
        by_server.setdefault(unit, []).append(name)
        if not self.state.actions.is_mutating_tool(name, t.get("annotations")):
          ro_by_server.setdefault(unit, []).append(name)
      catalog = "\n".join(
          f"- {srv}: {', '.join(names)}" for srv, names in by_server.items()
      )
      self.mcp_prompt_section = (
          "\n\nTask MCP servers are available via `mcp_find` (inspect schema)"
          f" and `mcp_call` (invoke):\n{catalog}"
      )
      if ro_by_server:
        ro_catalog = "\n".join(
            f"- {srv}: {', '.join(names)}" for srv, names in ro_by_server.items()
        )
        self.mcp_verifier_prompt_section = (
            "\n\nRead-only task MCP tools are available via `mcp_find` and"
            f" `mcp_call` (mutating tools are blocked):\n{ro_catalog}"
        )
      else:
        self.mcp_verifier_prompt_section = ""
    return self.mcp_prompt_section

  def solver_tools(self, include_state_tools: bool = True) -> list[dict[str, Any]]:
    tools = list(BASE_READ_TOOLS) + list(WRITE_TOOLS)
    if self.config.discipline_experts:
      tools.append(EXPERT_CHECK_TOOL)
    if include_state_tools:
      tools += list(STATE_TOOLS)
    if self.mcp_map:
      if self.mcp_use_catalog:
        tools += list(MCP_CATALOG_TOOLS)
      else:
        tools += list(self.mcp_direct_functions)
    return tools

  def verifier_tools(self) -> list[dict[str, Any]]:
    """Strictly read-only tools for the Fresh Blind Verifier."""
    tools = list(BASE_READ_TOOLS)
    if self.config.discipline_experts:
      tools.append(EXPERT_CHECK_TOOL)
    if self.mcp_map:
      if self.mcp_use_catalog:
        tools += list(MCP_CATALOG_TOOLS)
      else:
        tools += [
            fn
            for fn in self.mcp_direct_functions
            if not self.state.actions.is_mutating_tool(
                fn["function"]["name"],
                self.mcp_map[fn["function"]["name"]][1].get("annotations"),
            )
        ]
    return tools

  async def run_preflight(self) -> str:
    """Runs bounded container preflight inventory with zero LLM cost."""
    if not self.config.preflight_probe:
      return ""
    try:
      cmd = audit.build_preflight_command(self.session.workdir)
      res = await self.session.exec(cmd, timeout_sec=20)
      if res.get("exit_code") != 0:
        return ""
      data = json.loads((res.get("output") or "").strip().splitlines()[-1])
      fps = data.get("file_fingerprints")
      if isinstance(fps, dict):
        self.state.baseline_files = {
            str(k): [int(v[0]), int(v[1])]
            for k, v in fps.items()
            if isinstance(v, list) and len(v) == 2
        }
        self.state.baseline_truncated = bool(data.get("fingerprints_truncated"))
        try:
          self.state.baseline_started_ns = int(data.get("preflight_started_ns") or 0)
        except (TypeError, ValueError):
          self.state.baseline_started_ns = 0
        self._preflight_captured = True
        wd_prefix = self.session.workdir.rstrip("/") + "/"
        top_dirs: set[str] = set()
        all_under_single = True
        for fp_path in self.state.baseline_files:
          if not fp_path.startswith(wd_prefix):
            continue
          rel = fp_path[len(wd_prefix):]
          if "/" not in rel:
            all_under_single = False
            break
          seg = rel.split("/", 1)[0]
          if not seg or seg.startswith("."):
            all_under_single = False
            break
          top_dirs.add(seg)
          if len(top_dirs) > 1:
            all_under_single = False
            break
        if all_under_single and len(top_dirs) == 1:
          only_dir = next(iter(top_dirs))
          self.state.project_root = posixpath.join(self.session.workdir.rstrip("/"), only_dir)
      pkgs = ", ".join(sorted((data.get("packages") or {}).keys())) or "(none)"
      cli_map = data.get("cli_tools") if isinstance(data.get("cli_tools"), dict) else {}
      self.state.has_libreoffice = bool(cli_map.get("libreoffice") or cli_map.get("soffice"))
      cli = ", ".join(sorted(cli_map.keys())) or "(none)"
      entries = data.get("entries") or []
      entries_str = "\n".join(f"  {e}" for e in entries[:60]) or "  (empty)"
      proj_line = (
          f"- Detected project directory: {self.state.project_root}\n"
          if self.state.project_root
          else ""
      )
      tmpl_raw = data.get("template_schemas")
      self.state.template_schemas = (
          {str(k).lower(): v for k, v in tmpl_raw.items() if isinstance(v, dict)}
          if isinstance(tmpl_raw, dict)
          else {}
      )
      tmpl_lines: list[str] = []
      for bn, spec in list(self.state.template_schemas.items())[:10]:
        sheets = spec.get("sheets") or {}
        kind = "STRICT" if spec.get("strict") else "REF"
        parts = []
        hdr_cap_default = 6 if len(sheets) > 6 else 10
        jtypes = sheets.get("_json_key_types") if isinstance(sheets.get("_json_key_types"), dict) else {}
        jnreq = sheets.get("_json_nested_required_keys") if isinstance(sheets.get("_json_nested_required_keys"), dict) else {}
        for sname, hdrs in list(sheets.items())[:16]:
          if sname in ("_json_key_types", "_json_nested_dict_keys", "_json_nested_required_keys"):
            continue
          if isinstance(hdrs, list) and hdrs:
            cap = 16 if sname == "_json_keys" else hdr_cap_default
            if sname == "_json_keys":
              fmt_keys = []
              for h in hdrs[:cap]:
                hs = str(h)
                if hs in jnreq and isinstance(jnreq[hs], list) and jnreq[hs]:
                  sub = ",".join(str(x) for x in jnreq[hs][:8])
                  more = ",..." if len(jnreq[hs]) > 8 else ""
                  fmt_keys.append(f"{hs}(dict:{sub}{more})")
                elif hs in jtypes:
                  fmt_keys.append(f"{hs}({jtypes[hs]})")
                else:
                  fmt_keys.append(hs)
              parts.append(f"{sname}: [{', '.join(fmt_keys)}]")
            else:
              parts.append(f"{sname}: [{', '.join(str(h) for h in hdrs[:cap])}]")
        if parts:
          tmpl_lines.append(f"  - {bn} ({kind}) -> {'; '.join(parts)}")
      tmpl_section = (
          "\n- Supplied Template Schemas (preserve exact sheet/column names; overwrite all example rows):\n"
          + "\n".join(tmpl_lines)
          if tmpl_lines
          else ""
      )
      rev_sigs = [str(p) for p in (data.get("revision_signals") or [])[:10]]
      rev_section = (
          "\n- Revision / Addenda Signals:\n" + "\n".join(f"  - {p}" for p in rev_sigs)
          if rev_sigs
          else ""
      )
      stubs = [str(p) for p in (data.get("starter_stubs") or [])[:8]]
      stub_section = (
          "\n- Starter Stubs (overwrite/verify):\n" + "\n".join(f"  - {p}" for p in stubs)
          if stubs
          else ""
      )
      validators = [str(p) for p in (data.get("validator_scripts") or [])[:10]]
      validator_section = (
          "\n- Workspace Validator / Checker Scripts (inspect and run on your deliverables before finishing):\n"
          + "\n".join(f"  - {p}" for p in validators)
          if validators
          else ""
      )
      self.state.source_documents = [
          str(p) for p in (data.get("source_documents") or []) if isinstance(p, str)
      ]
      self.state.archived_documents = [
          str(p) for p in (data.get("archived_documents") or []) if isinstance(p, str)
      ]
      proot = self.state.project_root
      rel_src_all = [_rel_to_root(p, proot) for p in self.state.source_documents]
      rel_arch_all = [_rel_to_root(p, proot) for p in self.state.archived_documents]
      src_docs = _collapse_preflight_docs(rel_src_all, cap=35)
      src_hdr = (
          f"Active Source Project Documents (relative to {proot}; scan ALL when building constraint registers/schedules/reviews):"
          if proot
          else "Active Source Project Documents (scan ALL when building constraint registers/schedules/reviews):"
      )
      src_doc_section = (
          f"\n- {src_hdr}\n" + "\n".join(f"  - {p}" for p in src_docs)
          if src_docs
          else ""
      )
      arch_docs = rel_arch_all[:12]
      arch_hdr = (
          f"Archived / Superseded Files (relative to {proot}; DO NOT cite as governing):"
          if proot
          else "Archived / Superseded Files (DO NOT cite as governing):"
      )
      arch_doc_section = (
          f"\n- {arch_hdr}\n" + "\n".join(f"  - {p}" for p in arch_docs)
          if arch_docs
          else ""
      )
      if src_doc_section or arch_doc_section:
        listed_abs = {
            p.replace("\\", "/")
            for p in (self.state.source_documents + self.state.archived_documents)
        }
        disp_entries: list[str] = []
        for e in entries[:60]:
          es = str(e)
          fpath_part = es.rsplit(" (", 1)[0].replace("\\", "/")
          if fpath_part in listed_abs:
            continue
          disp_entries.append(_rel_to_root(es, proot) if proot else es)
        entries_str = (
            "\n".join(f"  {e}" for e in disp_entries)
            or "  (see active/archived document lists above)"
        )
      elif proot:
        entries_str = (
            "\n".join(f"  {_rel_to_root(str(e), proot)}" for e in entries[:60])
            or "  (empty)"
        )
      summary = (
          f"Container Preflight Inventory (Python {data.get('python', '?')},"
          f" free_disk={data.get('free_disk_mb', '?')} MB):\n"
          f"- Installed Python libs: {pkgs}\n"
          f"- CLI tools: {cli}\n"
          f"{proj_line}"
          f"{tmpl_section}{rev_section}{stub_section}{validator_section}{src_doc_section}{arch_doc_section}"
          f"\n- Initial files under {self.session.workdir}"
          f" (and /filesystem if present):\n{entries_str}"
      )
      self.state.preflight_summary = summary[:7000]
      return self.state.preflight_summary
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await self.session.log(f"preflight skipped: {exc}")
      return ""

  async def discover_modified_deliverables(self) -> list[str]:
    """Discovers files created or modified since preflight (including via bash)."""
    if not self._preflight_captured:
      return []
    try:
      cmd = audit.build_discover_command(
          self.session.workdir,
          self.state.baseline_files,
          truncated=self.state.baseline_truncated,
          started_ns=self.state.baseline_started_ns,
      )
      res = await self.session.exec(cmd, timeout_sec=20)
      if res.get("exit_code") != 0:
        return []
      lines = [ln.strip() for ln in (res.get("output") or "").splitlines() if ln.strip()]
      if not lines:
        return []
      data = json.loads(lines[-1])
      changed = [str(p) for p in (data.get("changed") or []) if isinstance(p, str)]
      if set(changed) != set(self.state.discovered_paths):
        self._invalidate_audit_cache()
      self.state.update_discovered(changed)
      return changed
    except Exception:  # pylint: disable=broad-exception-caught
      return []

  async def run_audit(
      self,
      paths: list[str] | None = None,
      *,
      discover: bool = True,
      track_verifier: bool = False,
  ) -> tuple[dict[str, Any], str]:
    """Executes deterministic reopened-deliverable audit inside the task container."""
    if paths is None and discover:
      await self.discover_modified_deliverables()
    raw_paths = paths or self.state.candidate_deliverable_paths()
    resolved = list(dict.fromkeys(self.resolve_audit_path(p) for p in raw_paths if p))
    if (
        resolved
        and not track_verifier
        and self._fresh_audit_cache is not None
        and self._fresh_audit_cache[0] == tuple(resolved)
    ):
      cached_rep, cached_sum = self._fresh_audit_cache[1], self._fresh_audit_cache[2]
      self.state.last_audit = cached_rep
      return cached_rep, cached_sum
    stale = [
        {
            "fact_id": f.fact_id,
            "key": f.key,
            "value": f.value,
            "unit": f.unit,
            "revision": f.revision,
        }
        for f in self.state.facts.stale_facts()
    ]
    competing_warnings = [
        {
            "path": "(fact_ledger)",
            "code": "UNRESOLVED_COMPETING_READING",
            "message": (
                f"Active fact '{f.fact_id}' ({f.key} = {f.value} {f.unit}".strip()
                + f", conf={f.confidence}) has {len(f.competing_readings)}"
                f" competing reading(s): {f.competing_readings[:3]}. Verify"
                " whether competing readings flip any decision."
            ),
        }
        for f in self.state.facts.active_facts()
        if f.competing_readings and f.confidence in ("tentative", "unknown")
    ]
    if not resolved:
      hard_defects = [
          {
              "path": "(fact_ledger)",
              "code": "STALE_DEPENDENT_FACT",
              "message": (
                  f"Unresolved stale dependent fact '{sf['fact_id']}'"
                  f" ({sf['key']} = {sf['value']} {sf['unit']}".strip()
                  + (f", rev={sf['revision']}" if sf["revision"] else "")
                  + "). Recompute affected value(s) and re-record via record_fact."
              ),
          }
          for sf in stale
      ]
      empty = {
          "ok": not hard_defects,
          "hard_defects": hard_defects,
          "warnings": competing_warnings,
          "files": {},
          "cross_doc_issues": [],
          "fact_coverage": {},
      }
      if not (paths is None and self.state.verifier_hard_defects):
        self.state.last_audit = empty
      if hard_defects or competing_warnings:
        return empty, audit.format_audit_summary(empty)
      return empty, "Deterministic Export Audit: no candidate deliverable paths recorded yet."
    active = [
        {"key": f.key, "value": f.value, "unit": f.unit, "revision": f.revision}
        for f in self.state.facts.active_facts()
    ]
    actual_disk = {
        self.resolve_audit_path(p)
        for p in (self.state.modified_paths + self.state.discovered_paths)
        if p
    }
    req_only = {
        self.resolve_audit_path(p)
        for p in self.state.checklist.deliverable_paths()
        if p
    } - actual_disk
    cmd = audit.build_audit_command(
        resolved,
        active_facts=active,
        superseded=self.state.facts.superseded_entries(),
        stale_facts=stale,
        template_schemas=self.state.template_schemas,
        source_documents=self.state.source_documents,
        has_libreoffice=self.state.has_libreoffice,
        read_only=track_verifier,
        workdir=self.session.workdir,
    )
    left = self.session.time_left() if hasattr(self.session, "time_left") else None
    audit_to = 120 if left is None else max(15, min(120, int(left - self.finish_margin_sec)))
    res = await self.session.exec(cmd, timeout_sec=audit_to)
    parsed = audit.parse_audit_output(res.get("output") or "")
    await self._run_host_ifc_fallback(parsed)
    # Reconcile stale tentative Turn-1 checklist paths when real deliverables exist on disk.
    if paths is None and req_only:
      p_files = parsed.get("files") or {}
      existing_exts = {
          posixpath.splitext(p)[1].lower()
          for p, finfo in p_files.items()
          if p in actual_disk
          and isinstance(finfo, dict)
          and finfo.get("exists")
          and not (finfo.get("is_dir") and not finfo.get("file_count"))
      }
      if existing_exts:
        doc_exts = {".txt", ".md", ".docx", ".pdf"}
        kept_hd: list[dict[str, Any]] = []
        for d in parsed.get("hard_defects") or []:
          dpath = str(d.get("path") or "") if isinstance(d, dict) else ""
          if isinstance(d, dict) and d.get("code") == "MISSING_FILE" and dpath in req_only:
            dext = posixpath.splitext(dpath)[1].lower()
            if (
                dext in existing_exts
                or ".zip" in existing_exts
                or (dext in doc_exts and bool(existing_exts & doc_exts))
            ):
              parsed.setdefault("warnings", []).append({
                  "path": dpath,
                  "code": "UNMATCHED_CHECKLIST_PATH",
                  "message": (
                      "Tentative Turn-1 checklist path not on disk; real"
                      " deliverable(s) were written to discovered path(s) instead."
                  ),
              })
              continue
          kept_hd.append(d)
        parsed["hard_defects"] = kept_hd
        parsed["ok"] = not bool(kept_hd)
    if competing_warnings:
      parsed.setdefault("warnings", []).extend(competing_warnings)
    if track_verifier:
      self.state.update_verifier_defects(
          parsed, resolved, actionable_codes=audit.ACTIONABLE_WARNING_CODES
      )
    self.state.last_audit = parsed
    summary_str = audit.format_audit_summary(parsed)
    if not track_verifier:
      self._fresh_audit_cache = (tuple(resolved), parsed, summary_str)
    return parsed, summary_str

  async def _run_host_ifc_fallback(self, parsed: dict[str, Any]) -> None:
    """Audits IFC files on the harness host when the task container lacks `ifcopenshell`."""
    files = parsed.get("files") or {}
    if not isinstance(files, dict):
      return
    hard_defects = parsed.setdefault("hard_defects", [])
    warnings = parsed.setdefault("warnings", [])
    seen_defects = {
        (str(d.get("path") or ""), str(d.get("code") or ""), str(d.get("message") or ""))
        for d in hard_defects
        if isinstance(d, dict)
    }
    max_ifc_fetch_bytes = 9_500_000
    zip_cache: dict[str, bytes | None] = {}

    def _merge(target_details: dict[str, Any], host_res: dict[str, Any]) -> None:
      target_details.pop("needs_host_ifc_audit", None)
      target_details.update(host_res.get("details") or {})
      for d in host_res.get("hard_defects") or []:
        key = (str(d.get("path") or ""), str(d.get("code") or ""), str(d.get("message") or ""))
        if key not in seen_defects:
          seen_defects.add(key)
          hard_defects.append(d)
      warnings.extend(host_res.get("warnings") or [])

    for fpath, finfo in files.items():
      if not isinstance(finfo, dict) or not finfo.get("exists") or finfo.get("is_dir"):
        continue
      details = finfo.get("details")
      if not isinstance(details, dict):
        continue
      fsize = int(finfo.get("size") or 0)
      # Direct `.ifc` file or standalone zip-member `.ifc` file
      if details.get("needs_host_ifc_audit") is True and 0 < fsize <= max_ifc_fetch_bytes:
        raw_bytes: bytes | None = None
        label = fpath
        if finfo.get("in_zip") and finfo.get("member"):
          zpath = str(finfo["in_zip"])
          member_name = str(finfo["member"])
          label = f"{zpath}::{member_name}"
          if zpath not in zip_cache:
            try:
              zip_cache[zpath] = await self.session.read_file(zpath)
            except Exception:  # pylint: disable=broad-exception-caught
              zip_cache[zpath] = None
          zbytes = zip_cache[zpath]
          if zbytes and len(zbytes) <= max_ifc_fetch_bytes:
            try:
              with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                cand = next(
                    (
                        zi
                        for zi in zf.infolist()
                        if not zi.is_dir() and zi.filename.replace("\\", "/").lstrip("./") == member_name
                    ),
                    None,
                )
                if cand is not None:
                  raw_bytes = zf.read(cand)
            except Exception:  # pylint: disable=broad-exception-caught
              raw_bytes = None
        else:
          try:
            raw_bytes = await self.session.read_file(fpath)
          except Exception:  # pylint: disable=broad-exception-caught
            raw_bytes = None
        if raw_bytes:
          host_res = await asyncio.to_thread(audit.audit_ifc_bytes_isolated, raw_bytes, label)
          if host_res.get("ran"):
            _merge(details, host_res)
      # `.ifc` members nested inside an audited `.zip` file
      nested = details.get("nested")
      if isinstance(nested, dict) and 0 < fsize <= max_ifc_fetch_bytes:
        needed_members = [
            mname
            for mname, mdet in nested.items()
            if isinstance(mdet, dict) and mdet.get("needs_host_ifc_audit") is True
        ]
        if needed_members:
          if fpath not in zip_cache:
            try:
              zip_cache[fpath] = await self.session.read_file(fpath)
            except Exception:  # pylint: disable=broad-exception-caught
              zip_cache[fpath] = None
          zbytes = zip_cache[fpath]
          if zbytes:
            try:
              with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                for mname in needed_members:
                  try:
                    mbytes = zf.read(mname)
                  except Exception:  # pylint: disable=broad-exception-caught
                    continue
                  if 0 < len(mbytes) <= max_ifc_fetch_bytes:
                    host_res = await asyncio.to_thread(
                        audit.audit_ifc_bytes_isolated, mbytes, f"{fpath}::{mname}"
                    )
                    if host_res.get("ran"):
                      _merge(nested[mname], host_res)
            except Exception:  # pylint: disable=broad-exception-caught
              pass
    parsed["ok"] = not bool(hard_defects)

  async def compute_deliverable_hashes(
      self, paths: list[str] | None = None
  ) -> dict[str, str] | None:
    """Computes SHA-256 digests of candidate deliverables; returns None on exec error."""
    raw_paths = paths or self.state.candidate_deliverable_paths()
    resolved = list(dict.fromkeys(self.canonical_disk_path(p) for p in raw_paths if p))
    if not resolved:
      return {}
    try:
      cmd = audit.build_hash_command(resolved)
      res = await self.session.exec(cmd, timeout_sec=30)
      if res.get("exit_code") != 0:
        return None
      lines = [ln.strip() for ln in (res.get("output") or "").splitlines() if ln.strip()]
      if not lines:
        return None
      data = json.loads(lines[-1])
      digests = data.get("digests")
      return dict(digests) if isinstance(digests, dict) else None
    except Exception:  # pylint: disable=broad-exception-caught
      return None

  async def take_snapshot(
      self, label: str, paths: list[str] | None = None
  ) -> str:
    if paths is None:
      await self.discover_modified_deliverables()
    raw_paths = paths or self.state.candidate_deliverable_paths()
    resolved = list(dict.fromkeys(self.canonical_disk_path(p) for p in raw_paths if p))
    if not resolved:
      return "snapshot skipped: no deliverable paths to snapshot"
    if (
        self._fresh_audit_cache is not None
        and self._fresh_audit_cache[0] == tuple(resolved)
    ):
      report, summary = self._fresh_audit_cache[1], self._fresh_audit_cache[2]
    else:
      report, summary = await self.run_audit(resolved, discover=False)
    snap_id = f"snap_{len(self.state.snapshots) + 1:02d}"
    cmd = audit.build_snapshot_command(
        self.state.scratch_dir, snap_id, resolved
    )
    res = await self.session.exec(cmd, timeout_sec=30)
    if res.get("exit_code") != 0:
      return f"error: snapshot failed: {res.get('output', '')[:400]}"
    rec = self.state.register_snapshot(
        snapshot_id=snap_id,
        label=label,
        paths=resolved,
        audit_passed=bool(report.get("ok")),
        hard_defect_count=len(report.get("hard_defects") or []),
        warning_count=len(report.get("warnings") or []),
    )
    return (
        f"Saved snapshot {rec.snapshot_id} ({label}): {len(resolved)} path(s),"
        f" audit_ok={rec.audit_passed}, hard_defects={rec.hard_defect_count}.\n"
        + summary
    )

  async def rollback_snapshot(
      self,
      snapshot_id: str | None = None,
      remove_extra_paths: list[str] | None = None,
  ) -> str:
    clean_sid = str(snapshot_id).strip() if snapshot_id is not None else ""
    target = clean_sid or (
        self.state.best_snapshot.snapshot_id if self.state.best_snapshot else ""
    )
    if not target:
      return "error: no snapshot available to roll back to"
    resolved_extras = [
        self.resolve_path(str(p)) for p in (remove_extra_paths or []) if p
    ]
    cmd = audit.build_rollback_command(
        self.state.scratch_dir, target, remove_extra_paths=resolved_extras
    )
    res = await self.session.exec(cmd, timeout_sec=30)
    if res.get("exit_code") != 0:
      return f"error: rollback failed: {res.get('output', '')[:400]}"
    snap_rec = next(
        (s for s in self.state.snapshots if s.snapshot_id == target), None
    )
    if snap_rec is not None:
      self.state.restore_paths_to_snapshot(snap_rec)
    self._invalidate_audit_cache()
    return f"Rolled back deliverables atomically to snapshot {target}: {res.get('output', '').strip()}"

  async def cleanup_scratch(self) -> None:
    try:
      await self.session.exec(
          audit.build_cleanup_command(self.state.scratch_dir), timeout_sec=15
      )
    except Exception:  # pylint: disable=broad-exception-caught
      pass

  def find_mcp(self, query: str, *, read_only: bool = False) -> str:
    """BM25-ranked MCP tool search (Paper 2 Codex/Hermes §8.3)."""
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]
    candidates = [
        item
        for item in self.mcp_map.items()
        if not (
            read_only
            and self.state.actions.is_mutating_tool(
                item[0],
                item[1][1].get("annotations")
                if isinstance(item[1][1].get("annotations"), dict)
                else None,
            )
        )
    ]
    if not candidates:
      return f"no MCP tool matches {query!r}"

    # Pure-Python BM25 over tool name (3x boosted) + description + schema keys.
    docs: list[tuple[tuple[str, tuple[MCPServerWrapper, dict[str, Any]]], list[str]]] = []
    df: dict[str, int] = {}
    for item in candidates:
      name, (_, t) = item
      schema_props = " ".join(
          str(k) for k in ((t.get("inputSchema") or {}).get("properties") or {}).keys()
      )
      name_toks = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w]
      body_toks = [
          w
          for w in re.split(
              r"[^a-z0-9]+",
              f"{t.get('description') or ''} {schema_props}".lower(),
          )
          if w
      ]
      toks = name_toks * 3 + body_toks
      docs.append((item, toks))
      for tok in set(toks):
        df[tok] = df.get(tok, 0) + 1

    n_docs = len(docs)
    avgdl = max(1.0, sum(len(toks) for _, toks in docs) / float(n_docs))
    k1, b = 1.5, 0.75

    def bm25_score(
        entry: tuple[tuple[str, tuple[MCPServerWrapper, dict[str, Any]]], list[str]]
    ) -> float:
      item, toks = entry
      name = item[0]
      if query.strip().lower() == name.lower():
        return 1000.0
      if not words:
        return 0.0
      dl = float(len(toks))
      tf_map: dict[str, int] = {}
      for tk in toks:
        tf_map[tk] = tf_map.get(tk, 0) + 1
      sc = 0.0
      for w in words:
        tf = tf_map.get(w, 0)
        if tf == 0:
          # Substring fallback for partial compound tool identifiers
          if w in name.lower():
            sc += 1.5
          continue
        idf = math.log(1.0 + (n_docs - df.get(w, 0) + 0.5) / (df.get(w, 0) + 0.5))
        sc += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / avgdl))
      return sc

    scored = sorted(
        ((bm25_score(e), e[0]) for e in docs), key=lambda x: x[0], reverse=True
    )
    best = [item for sc, item in scored[:8] if sc > 0.0]
    if not best:
      return f"no MCP tool matches {query!r}"
    found = [
        f"{name}: {(t.get('description') or '')[:400]}\nparameters:"
        f" {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    while len(found) > 1 and len("\n\n".join(found)) > self.config.tool_result_chars:
      found.pop()
    return "\n\n".join(found)

  def is_parallel_safe_tool(self, name: str, args: dict[str, Any]) -> bool:
    """Returns True only for strictly read-only, non-bash calls safe to run concurrently."""
    if name in ("read_file", "view_image", "engineering_check", "mcp_find"):
      return True
    if name in self.mcp_map:
      ann = self.mcp_map[name][1].get("annotations")
      return not self.state.actions.is_mutating_tool(
          name, ann if isinstance(ann, dict) else None
      )
    if name == "mcp_call":
      target = str(args.get("tool") or "").strip()
      if target in self.mcp_map:
        ann = self.mcp_map[target][1].get("annotations")
        return not self.state.actions.is_mutating_tool(
            target, ann if isinstance(ann, dict) else None
        )
    return False

  async def execute(
      self, name: str, args: dict[str, Any], *, read_only: bool = False
  ) -> str:
    """Dispatches a tool call, enforcing read-only mode, idempotency, and loop guard."""
    text, _ = await self.execute_with_attachments(name, args, read_only=read_only)
    return text

  async def execute_with_attachments(
      self, name: str, args: dict[str, Any], *, read_only: bool = False
  ) -> tuple[str, list[dict[str, Any]]]:
    """Dispatches a tool call and returns `(clipped_text, image_attachments)`."""
    await self.session.log(
        f"{'[verify] ' if read_only else ''}{name} {json.dumps(args)[:350]}"
    )
    failed = False
    attachments: list[dict[str, Any]] = []
    try:
      if name == "view_image":
        out, attachments = await self._view_image(args)
      else:
        out = await self._dispatch(name, args, read_only=read_only)
      if out.startswith("error:") or (
          out.startswith("exit code ") and not out.startswith("exit code 0")
      ):
        failed = True
    except taskbridge.TaskError as exc:
      failed = True
      out = f"error: {exc}"
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
    ) as exc:
      failed = True
      out = f"error: {type(exc).__name__}: {exc}"

    clipped = clip_text(out, self.config.tool_result_chars)
    loop_hint = self.state.loop_detector.observe(name, args, failed=failed)
    if loop_hint:
      clipped = f"{clipped}\n\n{loop_hint}"
    return clipped, attachments

  async def _dispatch(
      self, name: str, args: dict[str, Any], *, read_only: bool
  ) -> str:
    if name == "mcp_find":
      return self.find_mcp(str(args.get("query", "")), read_only=read_only)

    if name == "mcp_call":
      target_name = str(args.get("tool") or "").strip()
      target_args = args.get("arguments")
      if target_args is None:
        target_args = {}
      if isinstance(target_args, str):
        target_args = json.loads(target_args)
      if not isinstance(target_args, dict):
        return "error: mcp_call arguments must be a JSON object"
      if not target_name and isinstance(target_args.get("tool"), str):
        target_name = str(target_args.get("tool") or "").strip()
        inner = target_args.get("arguments")
        if isinstance(inner, str):
          inner = json.loads(inner)
        target_args = (
            inner
            if isinstance(inner, dict)
            else {k: v for k, v in target_args.items() if k != "tool"}
        )
      elif target_name in self.mcp_map and "tool" in target_args:
        schema_props = (
            (self.mcp_map[target_name][1].get("inputSchema") or {}).get("properties") or {}
        )
        if "tool" not in schema_props:
          nested_tool = str(target_args.get("tool") or "").strip()
          nested_args = target_args.get("arguments")
          if isinstance(nested_args, str):
            nested_args = json.loads(nested_args)
          if nested_tool in self.mcp_map and isinstance(nested_args, dict):
            target_name = nested_tool
            target_args = nested_args
          else:
            target_args = {k: v for k, v in target_args.items() if k != "tool"}
      return await self._call_mcp(target_name, target_args, read_only=read_only)

    if name in self.mcp_map:
      return await self._call_mcp(name, args, read_only=read_only)

    if name == "bash":
      return await self._bash(
          str(args["command"]),
          int(args.get("timeout_sec") or 120),
          read_only=read_only,
      )
    if name == "read_file":
      return await self._read_file(
          str(args["path"]),
          offset=args.get("offset"),
          limit=args.get("limit"),
      )
    if name == "audit_deliverables":
      raw_paths = args.get("paths")
      if isinstance(raw_paths, str) and raw_paths.strip():
        audit_paths: list[str] | None = [raw_paths.strip()]
      elif isinstance(raw_paths, list):
        audit_paths = [str(p) for p in raw_paths if p]
      else:
        audit_paths = None
      _, summary = await self.run_audit(audit_paths, track_verifier=read_only)
      return summary
    if name == "engineering_check":
      if not self.config.discipline_experts:
        return "error: tool `engineering_check` is disabled (DISCIPLINE_EXPERTS=0)"
      check_type = str(args.get("check_type") or "")
      raw_params = args.get("params")
      if isinstance(raw_params, str):
        try:
          raw_params = json.loads(raw_params)
        except ValueError as exc:
          return f"error: invalid JSON params for engineering_check ({exc})"
      res = experts.run_engineering_check(
          check_type, raw_params if isinstance(raw_params, dict) else None
      )
      return json.dumps(res, ensure_ascii=False)

    if read_only:
      return f"error: tool `{name}` is disabled in read-only verification mode"

    if name == "write_file":
      return await self._write_file(
          str(args["path"]), str(args["content"]), bool(args.get("append", False))
      )
    if name == "edit_file":
      return await self._edit_file(
          str(args["path"]),
          str(args["old_text"]),
          str(args["new_text"]),
          bool(args.get("replace_all", False)),
      )
    if name == "record_requirement":
      self._invalidate_audit_cache()
      raw_items = args.get("items")
      if isinstance(raw_items, list):
        if not raw_items:
          return "error: record_requirement 'items' list is empty"
        out_lines: list[str] = []
        for idx, item in enumerate(raw_items):
          if not isinstance(item, dict) or "description" not in item or item.get("description") is None:
            out_lines.append(f"error: items[{idx}] requires 'description'")
            continue
          filtered = {k: v for k, v in item.items() if k in _REQ_FIELDS}
          filtered.setdefault("req_id", "")
          rec = self.state.checklist.upsert(**filtered)
          out_lines.append(f"Recorded requirement {rec.req_id} ({rec.status})")
        return "\n".join(out_lines)
      if "description" not in args or args.get("description") is None:
        return "error: record_requirement requires 'description'"
      filtered = {k: v for k, v in args.items() if k in _REQ_FIELDS}
      filtered.setdefault("req_id", "")
      rec = self.state.checklist.upsert(**filtered)
      return f"Recorded requirement {rec.req_id} ({rec.status})"
    if name == "record_fact":
      self._invalidate_audit_cache()
      raw_items = args.get("items")
      if isinstance(raw_items, list):
        if not raw_items:
          return "error: record_fact 'items' list is empty"
        out_lines = []
        for idx, item in enumerate(raw_items):
          if (
              not isinstance(item, dict)
              or "key" not in item
              or item.get("key") is None
              or "value" not in item
              or item.get("value") is None
          ):
            out_lines.append(f"error: items[{idx}] requires 'key' and 'value'")
            continue
          filtered = {k: v for k, v in item.items() if k in _FACT_FIELDS}
          filtered.setdefault("fact_id", "")
          rec, invalidated = self.state.facts.record(**filtered)
          msg = f"Recorded fact {rec.fact_id}: {rec.key} = {rec.value} {rec.unit}".strip()
          if invalidated:
            msg += f" | INVALIDATED dependent facts: {', '.join(invalidated)}"
          out_lines.append(msg)
        return "\n".join(out_lines)
      if "key" not in args or args.get("key") is None or "value" not in args or args.get("value") is None:
        return "error: record_fact requires 'key' and 'value'"
      filtered = {k: v for k, v in args.items() if k in _FACT_FIELDS}
      filtered.setdefault("fact_id", "")
      rec, invalidated = self.state.facts.record(**filtered)
      msg = f"Recorded fact {rec.fact_id}: {rec.key} = {rec.value} {rec.unit}".strip()
      if invalidated:
        msg += f" | INVALIDATED dependent facts: {', '.join(invalidated)}"
      return msg
    if name == "invalidate_fact":
      self._invalidate_audit_cache()
      if not args.get("fact_id"):
        return "error: invalidate_fact requires 'fact_id'"
      affected = self.state.facts.invalidate(
          str(args["fact_id"]), str(args.get("reason") or "")
      )
      return f"Invalidated facts: {', '.join(affected) or '(none)'}"
    if name == "snapshot_deliverables":
      raw_snap_paths = args.get("paths")
      if isinstance(raw_snap_paths, str) and raw_snap_paths.strip():
        snap_paths: list[str] | None = [raw_snap_paths.strip()]
      elif isinstance(raw_snap_paths, list):
        snap_paths = [str(p) for p in raw_snap_paths if p]
      else:
        snap_paths = None
      return await self.take_snapshot(
          str(args.get("label") or "checkpoint"),
          snap_paths,
      )
    if name == "rollback_deliverables":
      raw_sid = args.get("snapshot_id")
      sid = str(raw_sid).strip() or None if raw_sid is not None else None
      return await self.rollback_snapshot(sid)
    return f"error: unknown tool `{name}`"

  async def _call_mcp(
      self, name: str, args: dict[str, Any], *, read_only: bool
  ) -> str:
    if name not in self.mcp_map:
      return f"error: unknown MCP tool {name!r}; use mcp_find"
    server, t = self.mcp_map[name]
    annotations = t.get("annotations") if isinstance(t.get("annotations"), dict) else None
    if read_only and self.state.actions.is_mutating_tool(name, annotations):
      return (
          f"error: MCP tool `{name}` appears state-mutating and is blocked in"
          " read-only verifier mode"
      )
    dup = self.state.actions.check_duplicate(name, args, annotations)
    if dup is not None:
      return (
          f"[IDEMPOTENCY GUARD] Identical state-mutating MCP call `{name}`"
          f" (sig={dup['signature']}) already succeeded earlier with result:"
          f" {dup['result_preview']}. Skipped to avoid duplicate side effects."
      )
    out = await server.call(t["name"], args)
    if out.startswith("error:"):
      schema_obj = t.get("inputSchema")
      if isinstance(schema_obj, dict) and schema_obj:
        schema_str = json.dumps(schema_obj, ensure_ascii=False)[:1200]
        out = f"{out}\nExpected inputSchema for `{name}`: {schema_str}"
    else:
      self.state.queried_mcp_servers.add(
          self.mcp_tool_unit.get(name, server.name)
      )
      if self.state.actions.is_mutating_tool(name, annotations):
        self._invalidate_audit_cache()
      self.state.actions.record_success(name, args, out, annotations)
    return out

  _HARDLINE_BASH_BLOCK_RE = re.compile(
      r"(?:^|[;&|]\s*)rm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(?:--no-preserve-root\s+)?(?:/\*?|/filesystem/?|/app/?)(?:\s|$|[;&|])"
      r"|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
      re.I,
  )

  @staticmethod
  def _bash_error_steering_hint(exit_code: int, output: str) -> str:
    """Actionable deterministic steering hints on common tool errors (Paper 3 Table 2)."""
    if exit_code == 0 or not output:
      return ""
    out_low = output.lower()
    if "modulenotfounderror" in out_low or "no module named" in out_low:
      if "ifcopenshell" in out_low:
        return (
            "\n[TOOL HINT] `ifcopenshell` is not installed in the task container; "
            "call the `audit_deliverables` tool (which runs host-side ifcopenshell fallback) "
            "or parse/emit STEP text directly in stdlib Python."
        )
      return (
          "\n[TOOL HINT] Missing Python package in task container; inspect installed packages "
          "in Container Preflight or implement using installed stdlib/numpy/scipy packages."
      )
    if "command not found" in out_low and "libreoffice" in out_low:
      return (
          "\n[TOOL HINT] `libreoffice` is not installed here; write explicit pre-computed "
          "numeric values alongside formulas or verify workbook outputs via `openpyxl`."
      )
    if "audit_deliverables" in out_low and "command not found" in out_low:
      return (
          "\n[TOOL HINT] `audit_deliverables` is a structured function tool call, "
          "NOT a bash command — invoke the `audit_deliverables` tool directly."
      )
    if "no such file or directory" in out_low and "/app/" in out_low:
      return (
          "\n[TOOL HINT] Check exact project paths from Container Preflight (`Source Project Documents`) "
          "before retrying."
      )
    return ""

  _READONLY_VERIFIER_MUTATION_RE = re.compile(
      r"(?:^|[;&|\n])\s*zip\s+"
      r"|(?:^|[;&|\n])\s*mkdir\s+(?:-p\s+)?(?!/tmp/)(?:\S*/)?(?:output|outputs|submission|deliverables?)(?:\s|$|[;&|\n])"
      r"|(?:^|[;&|\n])\s*mv\s+(?:[^\n]*?\s+)?(?!/tmp/)(?:\S*/)?(?:output|outputs|submission|deliverables?|\S+\.(?:xlsx|docx|pdf|dxf|ifc|zip|csv|json|md))(?:\s|$|[;&|\n])"
      r"|cat\s+<<[^\n]*?>>?\s*(?!/tmp/|/dev/null)['\"]?(?:[A-Za-z0-9_./-]+\.(?:xlsx|docx|pdf|dxf|ifc|zip|csv|json|md|txt|py)|(?:\S*/)?(?:output|submission)\S*)"
      r"|(?:^|[;&|\n])\s*(?:echo|printf)\b[^\n]*?>>?\s*(?!/tmp/|/dev/null)['\"]?[A-Za-z0-9_./-]+\.(?:xlsx|docx|pdf|dxf|ifc|zip|csv|json|md)\b",
      re.I,
  )
  _READONLY_BASH_TOOL_MISUSE_RE = re.compile(r"^\s*audit_deliverables(?:\s|$)", re.I)

  async def _bash(
      self, command: str, timeout_sec: int = 120, *, read_only: bool = False
  ) -> str:
    if self._HARDLINE_BASH_BLOCK_RE.search(command or ""):
      return (
          "error: blocked by hardline safety floor — destructive root/workspace "
          "wipe command is forbidden. Clean only specific files or /tmp scratch paths."
      )
    if read_only:
      if self._READONLY_BASH_TOOL_MISUSE_RE.search(command or ""):
        return (
            "error: `audit_deliverables` is a structured tool call, NOT a bash "
            "command. Call the `audit_deliverables` tool directly."
        )
      if self._READONLY_VERIFIER_MUTATION_RE.search(command or ""):
        return (
            "error: blocked in read-only verifier mode — NEVER create, move, "
            "zip, or overwrite deliverable files outside /tmp. Inspect the "
            "EXISTING deliverables under Candidate Deliverable Paths (unpack "
            "or write temporary audit scripts strictly under /tmp) and report "
            "concrete defects tagged [HARD_GATE_FAIL]/[EXPORT_DEFECT] so the "
            "repair phase can fix them."
        )
    self._invalidate_audit_cache()
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.finish_margin_sec)))
    res = await self.session.exec(
        command, taskbridge.positive_int(timeout_sec, 120, cap)
    )
    self._invalidate_audit_cache()
    note = " (timed out)" if res.get("timed_out") else ""
    out_str = res["output"] or "(no output)"
    hint = self._bash_error_steering_hint(int(res["exit_code"]), out_str)
    return f"exit code {res['exit_code']}{note}\n{out_str}{hint}"

  async def _read_file(
      self,
      path: str,
      offset: int | None = None,
      limit: int | None = None,
  ) -> str:
    resolved = self.resolve_path(path)
    ext = posixpath.splitext(resolved)[1].lower()
    if ext in BINARY_EXTENSIONS:
      if ext in IMAGE_EXTENSIONS or ext == ".pdf":
        return (
            f"{resolved} is a binary {ext} file; use `view_image` to inspect it"
            " visually or use bash (python3 with openpyxl/pymupdf/python-docx/"
            "zipfile/etc.) instead of read_file."
        )
      return (
          f"{resolved} is a binary {ext} file; inspect with bash"
          " (python3 with openpyxl/pymupdf/python-docx/zipfile/etc.)"
          " instead of read_file."
      )
    used_fallback = False
    try:
      data = await self.session.read_file(resolved)
    except taskbridge.TaskError:
      alt = self._project_root_fallback(resolved)
      if not alt:
        raise
      try:
        data = await self.session.read_file(alt)
      except taskbridge.TaskError:
        raise
      resolved = alt
      used_fallback = True
    if b"\0" in data[:8192]:
      return (
          f"{resolved} is a binary file ({len(data)} bytes); inspect with bash"
          " (python3, openpyxl, pypdf, unzip -l, ...)"
      )
    decoded = data.decode("utf-8", "replace")
    self.state.mark_read(resolved)
    fb_prefix = f"[resolved via project_root: {resolved}]\n" if used_fallback else ""
    if offset is None and limit is None:
      if len(decoded) <= 12000 and decoded.count("\n") <= 350:
        return fb_prefix + (decoded or "(empty file)")
      lines = decoded.splitlines()
      max_lines = 300
      max_chars = max(4000, self.config.tool_result_chars - 2000)
      shown_auto: list[str] = []
      used_chars = len(fb_prefix)
      for n, line in enumerate(lines[:max_lines], 1):
        entry = f"{n:6d}\t{line}"
        if shown_auto and used_chars + len(entry) + 1 > max_chars:
          break
        shown_auto.append(entry)
        used_chars += len(entry) + 1
      shown_end = len(shown_auto)
      footer = (
          f"\n[lines 1-{shown_end} of {len(lines)} ({len(decoded)} chars);"
          f" use read_file(path, offset={shown_end + 1}, limit=300) to page"
          " further or bash/python3 to search specific sections; avoid"
          " repeatedly re-reading the full file after small edits]"
      )
      return fb_prefix + "\n".join(shown_auto) + footer
    lines = decoded.splitlines()
    if not lines:
      return fb_prefix + f"{resolved} is empty"
    start = taskbridge.positive_int(offset if offset is not None else 1, 1)
    if start > len(lines):
      return fb_prefix + (
          f"{resolved} has {len(lines)} line{'' if len(lines) == 1 else 's'};"
          f" offset {start} is past the end"
      )
    count = taskbridge.positive_int(limit if limit is not None else 2000, 2000)
    shown = lines[start - 1 : start - 1 + count]
    body = "\n".join(f"{n:6d}\t{line}" for n, line in enumerate(shown, start))
    more = (
        f"\n[lines {start}-{start + len(shown) - 1} of {len(lines)}]"
        if len(shown) < len(lines)
        else ""
    )
    return fb_prefix + body + more

  @staticmethod
  def _detect_image_mime(data: bytes) -> str | None:
    for magic, mime in DIRECT_IMAGE_MAGIC:
      if data.startswith(magic):
        if mime == "image/webp" and data[8:12] != b"WEBP":
          return None
        return mime
    return None

  async def _view_image(
      self, args: dict[str, Any]
  ) -> tuple[str, list[dict[str, Any]]]:
    raw_path = str(args.get("path") or "").strip()
    if not raw_path:
      return "error: view_image requires 'path'", []
    resolved = self.resolve_path(raw_path)
    ext = posixpath.splitext(resolved)[1].lower()
    if ext not in IMAGE_EXTENSIONS and ext != ".pdf":
      return (
          f"error: view_image supports images ({', '.join(sorted(IMAGE_EXTENSIONS))})"
          f" and .pdf; got {ext or '(no extension)'} for {resolved}",
          [],
      )
    page = max(1, int(args.get("page") or 1))
    dpi = max(72, min(300, int(args.get("dpi") or 150)))
    raw_detail = str(args.get("detail") or "high").strip().lower()
    detail = raw_detail if raw_detail in ("auto", "low", "high") else "high"
    raw_crop = args.get("crop")
    crop: list[float] | None = None
    if raw_crop is not None:
      if not isinstance(raw_crop, list) or len(raw_crop) != 4:
        return "error: crop must be a 4-element array [x0, y0, x1, y1] in 0..1", []
      try:
        x0, y0, x1, y1 = [float(v) for v in raw_crop]
      except (TypeError, ValueError):
        return "error: crop coordinates must be numbers in 0..1", []
      if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        return "error: crop must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1", []
      crop = [x0, y0, x1, y1]

    # Fast path: direct standard raster image without crop and within size cap.
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp") and crop is None:
      try:
        raw_bytes = await self.session.read_file(resolved)
      except taskbridge.TaskError as exc:
        alt = self._project_root_fallback(resolved)
        if not alt:
          return f"error: could not read {resolved}: {exc}", []
        try:
          raw_bytes = await self.session.read_file(alt)
          resolved = alt
        except taskbridge.TaskError:
          return f"error: could not read {resolved}: {exc}", []
      mime = self._detect_image_mime(raw_bytes)
      if mime and 0 < len(raw_bytes) <= MAX_VIEW_IMAGE_BYTES:
        self.state.mark_read(resolved)
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        meta = f"Attached image {resolved} ({mime}, {len(raw_bytes)} bytes, detail={detail})."
        return meta, [{"mime": mime, "b64": b64, "detail": detail, "label": resolved}]

    # Render PDF page, crop, convert BMP/TIFF, or downscale oversized image in container.
    cmd = audit.build_render_image_command(
        resolved,
        self.state.scratch_dir,
        page=page,
        dpi=dpi,
        crop=crop,
        max_bytes=3_500_000,
    )
    res = await self.session.exec(cmd, timeout_sec=45)
    if res.get("exit_code") != 0:
      return f"error: image render failed: {(res.get('output') or '')[:300]}", []
    lines = [ln.strip() for ln in (res.get("output") or "").splitlines() if ln.strip()]
    if not lines:
      return "error: image renderer returned empty output", []
    try:
      info = json.loads(lines[-1])
    except ValueError:
      return f"error: unreadable image renderer output: {lines[-1][:200]}", []
    if not info.get("ok"):
      err_low = str(info.get("error") or "").lower()
      alt = self._project_root_fallback(resolved)
      if alt and any(tok in err_low for tok in ("not found", "no such file", "does not exist")):
        alt_cmd = audit.build_render_image_command(
            alt,
            self.state.scratch_dir,
            page=page,
            dpi=dpi,
            crop=crop,
            max_bytes=3_500_000,
        )
        alt_res = await self.session.exec(alt_cmd, timeout_sec=45)
        alt_lines = (
            [ln.strip() for ln in (alt_res.get("output") or "").splitlines() if ln.strip()]
            if alt_res.get("exit_code") == 0
            else []
        )
        if alt_lines:
          try:
            alt_info = json.loads(alt_lines[-1])
            if alt_info.get("ok"):
              resolved = alt
              info = alt_info
          except ValueError:
            pass
    if not info.get("ok"):
      return f"error: {info.get('error') or 'failed to render image'}", []
    tmp_path = str(info["tmp_path"])
    try:
      img_bytes = await self.session.read_file(tmp_path)
    finally:
      if tmp_path.startswith("/tmp/"):
        try:
          await self.session.exec(f"rm -f {shlex.quote(tmp_path)}", timeout_sec=10)
        except Exception:  # pylint: disable=broad-exception-caught
          pass
    if not img_bytes or len(img_bytes) > MAX_VIEW_IMAGE_BYTES:
      return (
          f"error: rendered image size ({len(img_bytes)} bytes) outside allowed limit"
          f" (1..{MAX_VIEW_IMAGE_BYTES} bytes)",
          [],
      )
    mime = str(info.get("mime") or self._detect_image_mime(img_bytes) or "image/png")
    b64 = base64.b64encode(img_bytes).decode("ascii")
    w = info.get("width", "?")
    h = info.get("height", "?")
    pages = info.get("pages", 1)
    lbl = (
        f"{resolved} (page {page}/{pages}"
        + (f", crop={crop}" if crop else "")
        + f", {w}x{h}, {mime}, {len(img_bytes)} bytes)"
    )
    meta = f"Attached rendered image: {lbl}."
    return meta, [{"mime": mime, "b64": b64, "detail": detail, "label": lbl}]

  async def _atomic_write_text(self, resolved: str, content: str) -> int:
    """Writes text atomically via same-directory temp file + POSIX mv."""
    parent = posixpath.dirname(resolved) or "/"
    # Short random temp name prevents ENAMETOOLONG on near-255-byte filenames.
    tmp_path = posixpath.join(parent, f".ple_tmp_{secrets.token_hex(8)}")
    try:
      size = await self.session.write_file(tmp_path, content, append=False)
      res = await self.session.exec(
          f"mv -f {shlex.quote(tmp_path)} {shlex.quote(resolved)}",
          timeout_sec=30,
      )
      if res.get("exit_code") != 0:
        if not self.session.cancelled.is_set():
          await self.session.exec(f"rm -f {shlex.quote(tmp_path)}", timeout_sec=10)
        size = await self.session.write_file(resolved, content, append=False)
      return size
    except Exception:
      if not self.session.cancelled.is_set():
        try:
          await self.session.exec(f"rm -f {shlex.quote(tmp_path)}", timeout_sec=10)
        except Exception:  # pylint: disable=broad-exception-caught
          pass
      raise

  async def _write_file(self, path: str, content: str, append: bool) -> str:
    self._invalidate_audit_cache()
    resolved = self.resolve_path(path)
    if append:
      size = await self.session.write_file(resolved, content, append=True)
      self.state.mark_modified(resolved)
      self._invalidate_audit_cache()
      return f"{resolved} now holds {size} bytes"
    size = await self._atomic_write_text(resolved, content)
    self.state.mark_modified(resolved)
    self._invalidate_audit_cache()
    return f"{resolved} now holds {size} bytes"

  @staticmethod
  def _closest_snippet(text: str, needle: str) -> str:
    """Returns a short diagnostic snippet near the best-matching line when edit_file misses."""
    n_lines = [ln.strip() for ln in (needle or "").splitlines() if ln.strip()]
    if not n_lines:
      return ""
    anchor = n_lines[0].lower()
    src_lines = text.splitlines()
    best_i, best_sc = -1, 0.0
    a_toks = set(re.findall(r"[a-z0-9_]+", anchor))
    if not a_toks:
      return ""
    for i, ln in enumerate(src_lines):
      lt = set(re.findall(r"[a-z0-9_]+", ln.lower()))
      if not lt:
        continue
      ov = len(a_toks & lt) / float(max(1, len(a_toks)))
      if ov > best_sc:
        best_sc, best_i = ov, i
    if best_i < 0 or best_sc < 0.45:
      return ""
    lo = max(0, best_i - 1)
    hi = min(len(src_lines), best_i + 4)
    preview = "\n".join(f"  L{idx + 1}: {src_lines[idx][:120]}" for idx in range(lo, hi))
    return f"\nClosest region in file:\n{preview}"

  @staticmethod
  def _canonical_edit_replace(
      text: str, old_text: str, new_text: str, replace_all: bool
  ) -> tuple[str | None, int]:
    """Pi byte-fidelity canonicalization fallback (CRLF & trailing-whitespace tolerant, strictly unique)."""
    # 1. CRLF normalization while preserving target file line endings.
    eol = "\r\n" if "\r\n" in text else "\n"
    t_lf = text.replace("\r\n", "\n")
    o_lf = old_text.replace("\r\n", "\n")
    n_lf = new_text.replace("\r\n", "\n")
    cnt = t_lf.count(o_lf) if o_lf else 0
    if cnt == 1 or (cnt > 1 and replace_all):
      upd = t_lf.replace(o_lf, n_lf, -1 if replace_all else 1)
      return (upd.replace("\n", eol) if eol == "\r\n" else upd), (cnt if replace_all else 1)
    if cnt > 1:
      return None, cnt
    # 2. Line-by-line trailing-whitespace stripped exact match (never fuzzy similarity).
    t_lines = t_lf.splitlines(keepends=True)
    o_lines = o_lf.splitlines()
    if not o_lines or len(o_lines) > len(t_lines):
      return None, 0
    o_norm = [ln.rstrip() for ln in o_lines]
    t_norm = [ln.rstrip("\r\n").rstrip() for ln in t_lines]
    hits = [
        i
        for i in range(len(t_norm) - len(o_norm) + 1)
        if t_norm[i : i + len(o_norm)] == o_norm
    ]
    if len(hits) == 0:
      return None, 0
    if len(hits) > 1 and not replace_all:
      return None, len(hits)
    out_lines = list(t_lines)
    rep_block = n_lf + ("\n" if n_lf and not n_lf.endswith("\n") and o_lf.endswith("\n") else "")
    for idx in reversed(hits if replace_all else hits[:1]):
      tail_nl = "\n" if out_lines[idx + len(o_norm) - 1].endswith("\n") else ""
      piece = n_lf + (tail_nl if tail_nl and not n_lf.endswith("\n") else "")
      out_lines[idx : idx + len(o_norm)] = [piece]
    upd = "".join(out_lines)
    return (upd.replace("\n", eol) if eol == "\r\n" else upd), (len(hits) if replace_all else 1)

  async def _edit_file(
      self, path: str, old_text: str, new_text: str, replace_all: bool
  ) -> str:
    self._invalidate_audit_cache()
    resolved = self.resolve_path(path)
    text = (await self.session.read_file(resolved)).decode("utf-8")
    count = text.count(old_text) if old_text else 0
    if count == 0:
      upd_canon, c_cnt = self._canonical_edit_replace(text, old_text, new_text, replace_all)
      if upd_canon is not None:
        await self._atomic_write_text(resolved, upd_canon)
        self.state.mark_modified(resolved)
        self._invalidate_audit_cache()
        return f"replaced {c_cnt} occurrence(s) in {resolved} (canonicalized line endings/whitespace)"
      if c_cnt > 1:
        return (
            f"error: old_text occurs {c_cnt} times in {resolved} after whitespace"
            " normalization; add context or set replace_all=true"
        )
      snippet = self._closest_snippet(text, old_text)
      return f"error: old_text not found in {resolved}.{snippet}"
    if count > 1 and not replace_all:
      return (
          f"error: old_text occurs {count} times in {resolved}; add context or"
          " set replace_all=true"
      )
    updated = text.replace(old_text, new_text, -1 if replace_all else 1)
    await self._atomic_write_text(resolved, updated)
    self.state.mark_modified(resolved)
    self._invalidate_audit_cache()
    return f"replaced {count if replace_all else 1} occurrence(s) in {resolved}"
