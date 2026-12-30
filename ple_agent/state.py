"""Structured in-memory state for fact tracking, checklists, snapshots, and safety guards.

All state lives inside the harness process (never written into task deliverable
directories) so private scratch structures never pollute graded outputs.
"""

from __future__ import annotations

import collections
import dataclasses
import hashlib
import json
import re
from typing import Any


def _clean_str(val: Any) -> str:
  return "" if val is None else str(val).strip()


def _clean_str_list(val: Any) -> list[str]:
  if val is None:
    return []
  if isinstance(val, str):
    s = val.strip()
    return [s] if s else []
  if isinstance(val, (list, tuple, set)):
    out: list[str] = []
    for item in val:
      s = _clean_str(item)
      if s and s not in out:
        out.append(s)
    return out
  s = _clean_str(val)
  return [s] if s else []


@dataclasses.dataclass
class RequirementRecord:
  """One extracted requirement linking instruction source to validation and output."""

  req_id: str
  description: str
  deliverable_path: str = ""
  expected_format: str = ""
  units_or_rounding: str = ""
  source: str = ""
  explicit: bool = True
  validation_plan: str = ""
  status: str = "pending"  # pending | verified | failed | unknown
  notes: str = ""


@dataclasses.dataclass
class FactRecord:
  """One tracked engineering fact with provenance, revision authority, and dependents."""

  fact_id: str
  key: str
  value: str
  unit: str = ""
  source_locator: str = ""
  revision: str = ""
  authority: str = "working"  # issued | addendum | contract | draft | working
  scope: str = ""
  confidence: str = "verified"  # verified | tentative | unknown | superseded
  competing_readings: list[str] = dataclasses.field(default_factory=list)
  dependents: list[str] = dataclasses.field(default_factory=list)
  stale: bool = False


@dataclasses.dataclass
class SnapshotRecord:
  """Metadata for a snapshotted deliverable set stored under /tmp scratch."""

  snapshot_id: str
  label: str
  paths: list[str]
  audit_passed: bool
  hard_defect_count: int
  warning_count: int


class RequirementChecklist:
  """Tracks all explicit requirements, assumptions, and expected deliverable paths."""

  def __init__(self) -> None:
    self.items: dict[str, RequirementRecord] = {}

  def upsert(
      self,
      req_id: str,
      description: str,
      deliverable_path: str = "",
      expected_format: str = "",
      units_or_rounding: str = "",
      source: str = "",
      explicit: bool = True,
      validation_plan: str = "",
      status: str = "pending",
      notes: str = "",
  ) -> RequirementRecord:
    req_id = _clean_str(req_id)
    if not req_id:
      n = len(self.items) + 1
      while f"REQ-{n}" in self.items:
        n += 1
      req_id = f"REQ-{n}"
    norm_status = _clean_str(status).lower()
    rec = RequirementRecord(
        req_id=req_id,
        description=_clean_str(description),
        deliverable_path=_clean_str(deliverable_path),
        expected_format=_clean_str(expected_format),
        units_or_rounding=_clean_str(units_or_rounding),
        source=_clean_str(source),
        explicit=bool(explicit) if explicit is not None else True,
        validation_plan=_clean_str(validation_plan),
        status=norm_status if norm_status in ("pending", "verified", "failed", "unknown") else "pending",
        notes=_clean_str(notes),
    )
    self.items[req_id] = rec
    return rec

  def deliverable_paths(self) -> list[str]:
    seen: list[str] = []
    for rec in self.items.values():
      if rec.deliverable_path and rec.deliverable_path not in seen:
        seen.append(rec.deliverable_path)
    return seen

  def render_compact(self, limit: int = 40) -> str:
    if not self.items:
      return "(no structured requirements recorded yet)"
    lines = []
    for rec in list(self.items.values())[:limit]:
      kind = "EXPLICIT" if rec.explicit else "ASSUMPTION"
      path = f" -> {rec.deliverable_path}" if rec.deliverable_path else ""
      fmt = f" [{rec.expected_format}]" if rec.expected_format else ""
      lines.append(
          f"- [{rec.req_id}] ({kind}, {rec.status}){path}{fmt}: {rec.description}"
          + (f" | check: {rec.validation_plan}" if rec.validation_plan else "")
      )
    return "\n".join(lines)


class FactLedger:
  """Single source of verified engineering facts with revision-driven invalidation."""

  def __init__(self) -> None:
    self.facts: dict[str, FactRecord] = {}
    self.superseded_values: dict[str, list[dict[str, str]]] = {}

  def record(
      self,
      fact_id: str,
      key: str,
      value: str,
      unit: str = "",
      source_locator: str = "",
      revision: str = "",
      authority: str = "working",
      scope: str = "",
      confidence: str = "verified",
      competing_readings: list[str] | None = None,
      dependents: list[str] | None = None,
  ) -> tuple[FactRecord, list[str]]:
    """Records or updates a fact; if value or unit changes, invalidates dependents."""
    fact_id = _clean_str(fact_id)
    if not fact_id:
      n = len(self.facts) + 1
      while f"F-{n}" in self.facts:
        n += 1
      fact_id = f"F-{n}"
    new_value = _clean_str(value)
    new_unit = _clean_str(unit)
    new_revision = _clean_str(revision)
    previous = self.facts.get(fact_id)
    invalidated: list[str] = []
    if previous is not None and previous.value != new_value:
      # Keep old value in superseded registry so export auditor can flag stale
      # numbers that still linger in delivered files after a revision update.
      self.superseded_values.setdefault(fact_id, []).append({
          "key": previous.key,
          "old_value": previous.value,
          "new_value": new_value,
          "old_revision": previous.revision,
          "new_revision": new_revision,
      })
      invalidated = self.invalidate_dependents(fact_id)
    elif (
        previous is not None
        and previous.unit
        and new_unit
        and previous.unit.lower() != new_unit.lower()
    ):
      invalidated = self.invalidate_dependents(fact_id)
    prev_deps = list(previous.dependents) if previous else []
    new_deps = _clean_str_list(dependents)
    rec = FactRecord(
        fact_id=fact_id,
        key=_clean_str(key),
        value=new_value,
        unit=new_unit,
        source_locator=_clean_str(source_locator),
        revision=new_revision,
        authority=_clean_str(authority) or "working",
        scope=_clean_str(scope),
        confidence=_clean_str(confidence) or "verified",
        competing_readings=_clean_str_list(competing_readings),
        dependents=new_deps if new_deps else prev_deps,
        stale=False,
    )
    self.facts[fact_id] = rec
    return rec, invalidated

  def invalidate_dependents(self, fact_id: str) -> list[str]:
    """Transitively marks all facts depending on `fact_id` as stale."""
    visited: list[str] = []
    queue = collections.deque([fact_id])
    seen = {fact_id}
    while queue:
      cur = queue.popleft()
      rec = self.facts.get(cur)
      if not rec:
        continue
      for dep in rec.dependents:
        if dep not in seen:
          seen.add(dep)
          if dep in self.facts:
            self.facts[dep].stale = True
            visited.append(dep)
          queue.append(dep)
    return visited

  def invalidate(self, fact_id: str, reason: str = "") -> list[str]:
    """Marks `fact_id` and all transitive dependents as stale."""
    affected: list[str] = []
    if fact_id in self.facts:
      self.facts[fact_id].stale = True
      if reason:
        self.facts[fact_id].competing_readings.append(f"invalidated: {reason}")
      affected.append(fact_id)
    affected.extend(self.invalidate_dependents(fact_id))
    return affected

  def active_facts(self) -> list[FactRecord]:
    return [
        f
        for f in self.facts.values()
        if not f.stale and f.confidence != "superseded"
    ]

  def stale_facts(self) -> list[FactRecord]:
    return [f for f in self.facts.values() if f.stale]

  def superseded_entries(self) -> list[dict[str, str]]:
    """Returns active superseded-value entries reconciled against each fact's latest value."""
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for fid, entries in self.superseded_values.items():
      cur = self.facts.get(fid)
      cur_val = cur.value if cur is not None else None
      cur_rev = cur.revision if cur is not None else None
      for e in entries:
        old_val = e.get("old_value", "")
        if cur_val is not None and old_val == cur_val:
          continue
        dedup_key = (fid, old_val)
        if dedup_key in seen:
          continue
        seen.add(dedup_key)
        out.append({
            **e,
            "new_value": cur_val if cur_val is not None else e.get("new_value", ""),
            "new_revision": cur_rev if cur_rev is not None else e.get("new_revision", ""),
        })
    return out

  def render_compact(self, limit: int = 50) -> str:
    if not self.facts:
      return "(no facts recorded yet)"
    lines = []
    for f in list(self.facts.values())[:limit]:
      flags = []
      if f.stale:
        flags.append("STALE")
      if f.competing_readings:
        flags.append(f"competing={len(f.competing_readings)}")
      flag_str = f" [{' '.join(flags)}]" if flags else ""
      unit_str = f" {f.unit}" if f.unit else ""
      rev_str = f" rev={f.revision}" if f.revision else ""
      lines.append(
          f"- [{f.fact_id}]{flag_str} {f.key} = {f.value}{unit_str}"
          f" ({f.authority}{rev_str}, src={f.source_locator}, conf={f.confidence})"
      )
    return "\n".join(lines)


# Token-level verb sets for identifying state-mutating vs. read-only MCP tools.
# Always inspect the bare tool name (after `<server>__`) and MCP annotations
# so server prefixes like `openproject__` or nouns like `workbook`/`output`/
# `schedule`/`issue` never misclassify read-only tools.
READ_ONLY_MCP_VERBS = frozenset({
    "get",
    "list",
    "read",
    "search",
    "find",
    "fetch",
    "show",
    "describe",
    "view",
    "query",
    "lookup",
    "check",
    "inspect",
    "count",
    "head",
    "stat",
    "info",
    "preview",
    "download",
    "ping",
    "health",
    "whoami",
    "exists",
    "diff",
    "validate",
    "verify",
    "audit",
    "browse",
    "export",
})

MUTATING_MCP_VERBS = frozenset({
    "send",
    "reply",
    "forward",
    "create",
    "add",
    "new",
    "make",
    "delete",
    "del",
    "remove",
    "rm",
    "drop",
    "purge",
    "update",
    "edit",
    "modify",
    "change",
    "set",
    "unset",
    "patch",
    "put",
    "post",
    "submit",
    "close",
    "reopen",
    "approve",
    "reject",
    "cancel",
    "schedule",
    "reschedule",
    "book",
    "reserve",
    "invite",
    "issue",
    "publish",
    "unpublish",
    "assign",
    "unassign",
    "write",
    "append",
    "upload",
    "move",
    "mv",
    "rename",
    "copy",
    "cp",
    "mkdir",
    "archive",
    "unarchive",
    "mark",
    "flag",
    "tag",
    "untag",
    "comment",
    "complete",
    "resolve",
    "transition",
    "dispatch",
    "trigger",
    "execute",
    "run",
    "start",
    "stop",
    "restart",
    "sync",
    "import",
    "merge",
    "lock",
    "unlock",
    "grant",
    "revoke",
    "link",
    "unlink",
    "save",
    "draft",
    "store",
    "attach",
    "detach",
    "share",
    "unshare",
    "accept",
    "decline",
    "confirm",
    "clear",
    "reset",
})

# Tokens that commonly appear as nouns (e.g. `mail_get_draft`, `word_v2_read_comment`,
# `calendar_v2_list_schedules`) when prefixed by a multiplexed sub-app name.
# Omit `"post"` so `post_*` remains a strong mutating verb.
_NOUN_OR_VERB_MUTATORS = frozenset({
    "draft",
    "comment",
    "schedule",
    "archive",
    "issue",
    "tag",
    "link",
    "flag",
    "lock",
    "mark",
    "share",
    "store",
    "book",
    "reserve",
})
_STRONG_MUTATING_VERBS = MUTATING_MCP_VERBS - _NOUN_OR_VERB_MUTATORS

_SCRATCH_PREFIXES = ("/tmp/", "/var/tmp/", "/dev/shm/")


def _tokenize_tool_name(tool_name: str) -> list[str]:
  """Extracts lowercase word tokens from a bare MCP tool name (strips server prefix)."""
  bare = tool_name.split("__", 1)[-1]
  camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", bare)
  return [tok for tok in re.split(r"[^a-z0-9]+", camel_split.lower()) if tok]


def is_scratch_path(path: str, scratch_dir: str = "") -> bool:
  """Returns True when `path` resides in temporary/scratch storage."""
  if not path:
    return True
  norm = path.rstrip("/")
  if scratch_dir and (norm == scratch_dir.rstrip("/") or path.startswith(scratch_dir.rstrip("/") + "/")):
    return True
  return norm in ("/tmp", "/var/tmp", "/dev/shm") or path.startswith(_SCRATCH_PREFIXES)


class ActionLedger:
  """Tracks MCP tool invocations to prevent duplicate external side effects on retry."""

  def __init__(self) -> None:
    self.calls: dict[str, dict[str, Any]] = {}

  @staticmethod
  def is_mutating_tool(
      tool_name: str, annotations: dict[str, Any] | None = None
  ) -> bool:
    """Classifies whether an MCP tool mutates simulated external state.

    Respects MCP `annotations` (`readOnlyHint`, `destructiveHint`) when present,
    then checks token-level verbs on the bare tool name (excluding `<server>__`).
    """
    if isinstance(annotations, dict):
      if annotations.get("readOnlyHint") is True:
        return False
      if annotations.get("destructiveHint") is True or annotations.get("readOnlyHint") is False:
        return True
    tokens = _tokenize_tool_name(tool_name)
    if not tokens:
      return False
    first = tokens[0]
    if first in MUTATING_MCP_VERBS:
      return True
    if first in READ_ONLY_MCP_VERBS:
      return False
    if any(tok in _STRONG_MUTATING_VERBS for tok in tokens):
      return True
    if tokens[-1] in READ_ONLY_MCP_VERBS:
      return False
    for tok in tokens:
      if tok in READ_ONLY_MCP_VERBS:
        return False
      if tok in MUTATING_MCP_VERBS:
        return True
    return False

  @staticmethod
  def signature(tool_name: str, arguments: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"tool": tool_name, "arguments": arguments},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8", "replace")).hexdigest()[:16]

  def check_duplicate(
      self,
      tool_name: str,
      arguments: dict[str, Any],
      annotations: dict[str, Any] | None = None,
  ) -> dict[str, Any] | None:
    if not self.is_mutating_tool(tool_name, annotations):
      return None
    sig = self.signature(tool_name, arguments)
    return self.calls.get(sig)

  def record_success(
      self,
      tool_name: str,
      arguments: dict[str, Any],
      result_preview: str,
      annotations: dict[str, Any] | None = None,
  ) -> None:
    if not self.is_mutating_tool(tool_name, annotations):
      return
    sig = self.signature(tool_name, arguments)
    self.calls[sig] = {
        "tool": tool_name,
        "signature": sig,
        "result_preview": result_preview[:300],
    }

  def render_compact(self) -> str:
    if not self.calls:
      return "(no external state-mutating MCP actions executed)"
    return "\n".join(
        f"- {c['tool']} (sig={c['signature']}): {c['result_preview'][:120]}"
        for c in self.calls.values()
    )


class LoopDetector:
  """Detects no-progress repetitive calls, A-B-A-B failure cycles, and malformed-JSON loops."""

  def __init__(self, repeat_limit: int = 4) -> None:
    self.repeat_limit = max(2, repeat_limit)
    self._recent: collections.deque[tuple[str, bool]] = collections.deque(
        maxlen=16
    )
    self.consecutive_failures: int = 0

  @property
  def hard_stop_limit(self) -> int:
    return max(8, self.repeat_limit * 2)

  def observe(self, tool_name: str, args: dict[str, Any], failed: bool) -> str | None:
    sig_raw = json.dumps(
        {"tool": tool_name, "args": args}, sort_keys=True, ensure_ascii=False
    )
    sig = hashlib.sha256(sig_raw.encode("utf-8", "replace")).hexdigest()[:12]
    key = f"{tool_name}:{sig}"
    self._recent.append((key, failed))
    if failed:
      self.consecutive_failures += 1
    else:
      self.consecutive_failures = 0

    same_count = sum(1 for item, _ in self._recent if item == key)
    if same_count >= self.repeat_limit:
      return (
          f"[LOOP GUARD] Tool call `{tool_name}` with identical arguments has"
          f" repeated {same_count} times recently. Stop repeating this call,"
          " inspect the root cause differently, or move to the next step."
      )
    # OpenHands Scenario 4 (Paper 2 §6.2): detect alternating A-B-A-B failure cycles.
    if len(self._recent) >= 4:
      last4 = list(self._recent)[-4:]
      if (
          all(f for _, f in last4)
          and last4[0][0] == last4[2][0]
          and last4[1][0] == last4[3][0]
          and last4[0][0] != last4[1][0]
      ):
        return (
            "[LOOP GUARD] Detected alternating A-B-A-B failing tool cycle."
            " Pause, inspect the underlying error/file state differently, and"
            " change approach instead of oscillating."
        )
    recent_tail = list(self._recent)[-self.repeat_limit :]
    if len(recent_tail) == self.repeat_limit and all(f for _, f in recent_tail):
      return (
          f"[LOOP GUARD] The last {self.repeat_limit} consecutive tool calls"
          " failed. Pause, check available files/tools/syntax, and change"
          " strategy before issuing another command."
      )
    return None

  def observe_parse_error(self, tool_name: str, error_text: str) -> str | None:
    """Tracks malformed tool-call JSON errors so broken syntax cannot loop indefinitely."""
    return self.observe(
        tool_name or "_parse_error",
        {"_parse_error": (error_text or "")[:160]},
        failed=True,
    )

  def is_hard_stuck(self) -> bool:
    """Returns True when consecutive failing/looping calls exceed the hard circuit-breaker."""
    return self.consecutive_failures >= self.hard_stop_limit


class WorkspaceState:
  """Aggregates all per-session structured state for one task."""

  def __init__(self, session_id: str, repeat_limit: int = 4) -> None:
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:24] or "session"
    self.scratch_dir = f"/tmp/.ple_scratch_{safe_sid}"
    self.checklist = RequirementChecklist()
    self.facts = FactLedger()
    self.actions = ActionLedger()
    self.loop_detector = LoopDetector(repeat_limit=repeat_limit)
    self.baseline_files: dict[str, list[int]] = {}
    self.baseline_truncated: bool = False
    self.baseline_started_ns: int = 0
    self.modified_paths: list[str] = []
    self.discovered_paths: list[str] = []
    self.read_files: list[str] = []
    self.snapshots: list[SnapshotRecord] = []
    self.best_snapshot: SnapshotRecord | None = None
    self.last_audit: dict[str, Any] | None = None
    self.preflight_summary: str = ""
    self.template_schemas: dict[str, dict[str, Any]] = {}
    self.source_documents: list[str] = []
    self.archived_documents: list[str] = []
    self.active_experts: list[str] = []
    self.project_root: str = ""
    self.verifier_hard_defects: list[dict[str, Any]] = []
    self.verifier_actionable_warnings: list[dict[str, Any]] = []
    self.connected_mcp_servers: list[str] = []
    self.queried_mcp_servers: set[str] = set()
    self.has_libreoffice: bool | None = None

  def unqueried_mcp_servers(self) -> list[str]:
    return [s for s in self.connected_mcp_servers if s not in self.queried_mcp_servers]

  def reset_verifier_defects(self) -> None:
    self.verifier_hard_defects = []
    self.verifier_actionable_warnings = []

  def update_verifier_defects(
      self,
      report: dict[str, Any],
      audited_paths: list[str] | None = None,
      actionable_codes: frozenset[str] | set[str] | None = None,
  ) -> None:
    new_defects = [
        d
        for d in (report.get("hard_defects") or [])
        if isinstance(d, dict)
        and not is_scratch_path(str(d.get("path") or ""), self.scratch_dir)
    ]
    failed_paths = {str(d.get("path") or "") for d in new_defects}
    cleared_paths = {
        str(p) for p in (report.get("files") or {}) if str(p) not in failed_paths
    }
    if audited_paths:
      for p in audited_paths:
        sp = str(p)
        if sp and sp not in failed_paths:
          cleared_paths.add(sp)
    if cleared_paths:
      self.verifier_hard_defects = [
          d
          for d in self.verifier_hard_defects
          if str(d.get("path") or "") not in cleared_paths
      ]
    seen = {
        (str(d.get("path") or ""), str(d.get("code") or ""))
        for d in self.verifier_hard_defects
    }
    for d in new_defects:
      key = (str(d.get("path") or ""), str(d.get("code") or ""))
      if key not in seen:
        seen.add(key)
        self.verifier_hard_defects.append(dict(d))
    if actionable_codes:
      new_aw = [
          w
          for w in (report.get("warnings") or [])
          if isinstance(w, dict)
          and str(w.get("code") or "") in actionable_codes
          and not is_scratch_path(str(w.get("path") or ""), self.scratch_dir)
      ]
      seen_aw = {
          (str(w.get("path") or ""), str(w.get("code") or ""))
          for w in self.verifier_actionable_warnings
      }
      for w in new_aw:
        wkey = (str(w.get("path") or ""), str(w.get("code") or ""))
        if wkey not in seen_aw:
          seen_aw.add(wkey)
          self.verifier_actionable_warnings.append(dict(w))

  def mark_read(self, path: str) -> None:
    if path and not is_scratch_path(path, self.scratch_dir) and path not in self.read_files:
      self.read_files.append(path)

  def mark_modified(self, path: str) -> None:
    if path and not is_scratch_path(path, self.scratch_dir) and path not in self.modified_paths:
      self.modified_paths.append(path)

  def update_discovered(self, paths: list[str]) -> None:
    cleaned: list[str] = []
    for p in paths:
      if p and not is_scratch_path(p, self.scratch_dir) and p not in cleaned:
        cleaned.append(p)
    self.discovered_paths = cleaned

  def candidate_deliverable_paths(self) -> list[str]:
    paths: list[str] = []
    # Explicit requirement paths are always audited (even if in unusual dirs).
    for p in self.checklist.deliverable_paths():
      if p and p not in paths:
        paths.append(p)
    for p in self.modified_paths + self.discovered_paths:
      if p and not is_scratch_path(p, self.scratch_dir) and p not in paths:
        paths.append(p)
    return paths

  def restore_paths_to_snapshot(self, snap: SnapshotRecord) -> None:
    """Resets tracked modified/discovered paths back to a rolled-back snapshot."""
    allowed = set(snap.paths)
    self.modified_paths = [p for p in self.modified_paths if p in allowed]
    self.discovered_paths = [p for p in self.discovered_paths if p in allowed]

  def register_snapshot(
      self,
      snapshot_id: str,
      label: str,
      paths: list[str],
      audit_passed: bool,
      hard_defect_count: int,
      warning_count: int,
  ) -> SnapshotRecord:
    rec = SnapshotRecord(
        snapshot_id=snapshot_id,
        label=label,
        paths=list(paths),
        audit_passed=audit_passed,
        hard_defect_count=hard_defect_count,
        warning_count=warning_count,
    )
    self.snapshots.append(rec)
    # Keep best valid snapshot (fewest hard defects, then fewest warnings, then newest).
    if self.best_snapshot is None or (
        (rec.hard_defect_count, rec.warning_count)
        <= (self.best_snapshot.hard_defect_count, self.best_snapshot.warning_count)
    ):
      self.best_snapshot = rec
    return rec

  def render_compaction_anchor(self) -> str:
    """Compact structured state block preserved across context compaction."""
    sections = []
    if self.active_experts:
      sections.append(
          "### Active Discipline Experts\n" + ", ".join(self.active_experts)
      )
    sections.extend([
        "### Preserved Requirement Checklist\n" + self.checklist.render_compact(),
        "### Preserved Fact Ledger\n" + self.facts.render_compact(),
        "### Modified / Candidate Deliverable Paths\n"
        + ("\n".join(f"- {p}" for p in self.candidate_deliverable_paths()) or "(none)"),
        "### Executed State-Mutating MCP Actions (DO NOT DUPLICATE)\n"
        + self.actions.render_compact(),
    ])
    if self.read_files:
      sections.append(
          "### Files Already Read (Cumulative Retrieval Breadth)\n"
          + "\n".join(f"- {p}" for p in self.read_files[-30:])
      )
    if isinstance(self.last_audit, dict):
      hd = len(self.last_audit.get("hard_defects") or [])
      ok_s = "PASS" if self.last_audit.get("ok") else f"FAIL ({hd} hard defect(s))"
      sections.append(f"### Latest Export Audit Status\n- {ok_s}")
    if self.connected_mcp_servers:
      queried = [s for s in self.connected_mcp_servers if s in self.queried_mcp_servers]
      unqueried = self.unqueried_mcp_servers()
      sections.append(
          "### MCP Server Coverage\n"
          f"- Queried: {', '.join(queried) or '(none)'}\n"
          f"- Unqueried: {', '.join(unqueried) or '(none)'}"
      )
    return "\n\n".join(sections)
