"""Core agent loop and Value-of-Information (VoI) verification/repair workflow.

Supports three matched experimental modes controlled via `HARNESS_MODE`:
- `single`: Single strong solver with streaming, compaction, and deterministic export audit.
- `simple_review`: Solver followed by one fresh blind review of reopened deliverables + bounded repair.
- `fact_verify`: Full Path A/B Fact Ledger + zero-turn preflight + deterministic export audit +
  Fresh Blind Verifier (blind spec first) + VoI-gated targeted repair with automatic rollback.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
from typing import Any

import openai
import taskbridge

from ple_agent import experts, prompts
from ple_agent.client import (
    _STREAM_RETRY_ERRORS,
    UNREAD_KEEP,
    CutOff,
    ModelClient,
    OutOfTime,
    clip_text,
    has_harmony_leak,
    parse_tool_arguments,
    visible_text,
)
from ple_agent.config import Config
from ple_agent.state import WorkspaceState
from ple_agent.tools import ToolExecutor

_RECOVERABLE_API_ERRORS: tuple[type[BaseException], ...] = (
    openai.OpenAIError,
    *_STREAM_RETRY_ERRORS,
)

# High-precision zero-token warnings that justify 1 warm-cache pre-verify pass
# while Solver's ~95%-cached KV prefix is still hot (Paper 2 Hermes verify-on-stop).
_WARM_CACHE_ACTIONABLE_WARNINGS = frozenset({
    "IFC_MEP_UNFED_SERVICE_WARNING",
    "IFC_MEP_DISCONNECTED_NETWORK_WARNING",
    "STUB_PDF_WARNING",
    "STUB_BASIS_WARNING",
    "NARRATIVE_JSON_ONLY_WARNING",
    "REGISTER_EMPTY_SHEET_WARNING",
    "REGISTER_LOW_COVERAGE_WARNING",
    "REGISTER_UNCITED_SOURCES_WARNING",
    "GOVERNING_CASE_INCONSISTENCY_WARNING",
    "DESIGN_CHECK_VIOLATION_WARNING",
})

SEVERITY_TAGS = (
    "HARD_GATE_FAIL",
    "EXPORT_DEFECT",
    "REVISION_CONFLICT",
    "AMBIGUITY_FLIP",
    "OPTIMIZATION_GAP",
    "MINOR",
)
HIGH_SEVERITY = frozenset({
    "HARD_GATE_FAIL",
    "EXPORT_DEFECT",
    "REVISION_CONFLICT",
    "AMBIGUITY_FLIP",
})
_FACT_LEDGER_DEFECT_CODES = frozenset({
    "STALE_DEPENDENT_FACT",
    "STALE_REVISION_VALUE",
})
SEVERITY_RE = re.compile(
    r"\[(" + "|".join(SEVERITY_TAGS) + r")\]", re.IGNORECASE
)


@dataclasses.dataclass(frozen=True)
class VerifierAssessment:
  """Parsed structured outcome from the Fresh Blind Verifier."""

  passed: bool
  counts: dict[str, int]
  raw: str

  @property
  def high_count(self) -> int:
    return sum(self.counts.get(k, 0) for k in HIGH_SEVERITY)

  @property
  def optimization_count(self) -> int:
    return self.counts.get("OPTIMIZATION_GAP", 0)

  @property
  def minor_count(self) -> int:
    return self.counts.get("MINOR", 0)


_DELIVERABLE_HINT_RE = re.compile(
    r"(?:\.(?:zip|xlsx|xlsm|pdf|docx|ifc|dxf|json|csv|md|txt|py|xml)\b"
    r"|(?:/|^|\s)(?:output|deliverables?)/"
    r"|/(?:filesystem|app)/"
    r"|\b(?:deliverables?|submission|workbook|spreadsheet|report|memo|save to|write to)\b)",
    re.I,
)


def _path_defect_count(defects: list[dict[str, Any]], path: str) -> int:
  p_low = path.lower()
  prefix_member = f"{path}::"
  prefix_zip = f"{p_low}/"
  count = 0
  for d in defects:
    if not isinstance(d, dict):
      continue
    dp = str(d.get("path") or "")
    if dp == path or dp.startswith(prefix_member) or dp.lower().startswith(prefix_zip):
      count += 1
  return count


def should_rollback_repair(
    pre_hard: list[dict[str, Any]],
    post_hard: list[dict[str, Any]],
    pre_paths: set[str],
    post_paths: set[str],
    post_files: dict[str, Any],
) -> tuple[bool, str]:
  """Decides whether a repair round regressed deliverables enough to roll back."""
  missing_codes = {"MISSING_FILE", "NO_DELIVERABLES_FOUND"}
  pre_missing = sum(
      1 for d in pre_hard if isinstance(d, dict) and str(d.get("code") or "") in missing_codes
  )
  post_missing = sum(
      1 for d in post_hard if isinstance(d, dict) and str(d.get("code") or "") in missing_codes
  )
  # Check missing-deliverable regressions FIRST (deleting a 2-defect file drops total
  # defect count to 1 MISSING_FILE and must ALWAYS roll back!).
  if post_missing > pre_missing:
    return True, f"missing deliverables increased ({pre_missing} -> {post_missing})"
  if len(post_hard) <= len(pre_hard):
    return False, f"hard defects did not increase ({len(pre_hard)} -> {len(post_hard)})"
  pre_existing_regressed = any(
      _path_defect_count(post_hard, p) > _path_defect_count(pre_hard, p)
      for p in pre_paths
  )
  extra_created = sorted(post_paths - pre_paths)
  new_valid = [
      p
      for p in extra_created
      if isinstance(post_files.get(p), dict)
      and post_files[p].get("exists")
      and _path_defect_count(post_hard, p) == 0
  ]
  if new_valid and not pre_existing_regressed:
    return (
        False,
        f"repair created {len(new_valid)} valid new deliverable(s) without regressing pre-existing files",
    )
  if post_missing < pre_missing and not pre_existing_regressed:
    return (
        False,
        f"repair reduced missing deliverables ({pre_missing} -> {post_missing}) without regressing pre-existing files",
    )
  return True, f"repair increased hard export defects ({len(pre_hard)} -> {len(post_hard)})"


def _instruction_expects_deliverables(instruction: str) -> bool:
  return bool(_DELIVERABLE_HINT_RE.search(instruction or ""))


def parse_verifier_verdict(text: str) -> VerifierAssessment:
  """Parses verifier text into structured severity counts and pass/fail state."""
  cleaned = (text or "").strip()
  norm = cleaned.strip("*_`.\r\n\t ").upper()
  if not norm:
    return VerifierAssessment(
        passed=False, counts={"HARD_GATE_FAIL": 1}, raw="(empty verifier output)"
    )
  if norm == "PASS":
    return VerifierAssessment(passed=True, counts={}, raw=cleaned)
  counts: dict[str, int] = {}
  for m in SEVERITY_RE.finditer(cleaned):
    tag = m.group(1).upper()
    counts[tag] = counts.get(tag, 0) + 1
  # If verifier wrote non-PASS prose without explicit severity tags, treat as a
  # single HARD_GATE_FAIL so unformatted real defects are never silently ignored.
  if not counts and not norm.startswith("PASS"):
    counts["HARD_GATE_FAIL"] = 1
  return VerifierAssessment(
      passed=(sum(counts.values()) == 0), counts=counts, raw=cleaned
  )


def should_trigger_repair(
    assessment: VerifierAssessment,
    audit_report: dict[str, Any] | None,
    time_left_sec: float | None,
    total_budget_sec: float | None,
    finish_margin_sec: float,
    round_index: int,
    max_rounds: int,
    stale_fact_count: int = 0,
) -> tuple[bool, str]:
  """Transparent Value-of-Information (VoI) decision rule for triggering repair.

  Prioritizes high-consequence hard-gate, export, revision, and decision-flipping
  defects (which cap PLE item scores at 0.4 via G=0). Avoids spending tokens or
  risking regression on minor-only cosmetic feedback.
  """
  if round_index >= max_rounds:
    return False, "max repair rounds reached"
  min_repair_window = max(120.0, finish_margin_sec + 90.0)
  if time_left_sec is not None and time_left_sec < min_repair_window:
    return False, f"insufficient time left ({time_left_sec:.0f}s < {min_repair_window:.0f}s)"

  hard_export_defects = len((audit_report or {}).get("hard_defects") or [])
  if hard_export_defects > 0:
    return True, f"deterministic export audit found {hard_export_defects} hard defect(s)"
  if stale_fact_count > 0:
    return True, f"fact ledger has {stale_fact_count} unresolved stale dependent fact(s)"
  if assessment.passed:
    return False, "verifier passed all checks"
  if assessment.high_count > 0:
    return True, f"verifier found {assessment.high_count} high-consequence defect(s)"
  if assessment.optimization_count > 0:
    # Optimize only when >= 25% of budget remains (or untimed).
    if total_budget_sec is None or time_left_sec is None:
      return True, "optimization opportunity with untimed budget"
    if time_left_sec >= 0.25 * total_budget_sec:
      return True, "optimization opportunity with >=25% budget remaining"
    return False, "skipping optimization-only edit to protect valid deliverable and budget"
  if assessment.minor_count > 0:
    return False, "only minor findings; stopping to preserve passing hard gates"
  return False, "no actionable defects"


def _dedup_superseded_file_reads(
    messages: list[dict[str, Any]], unread: set[int]
) -> int:
  """Replaces earlier duplicate `read_file` tool outputs during compaction."""
  call_map: dict[str, tuple[str, dict[str, Any]]] = {}
  for m in messages:
    if m.get("role") != "assistant":
      continue
    for tc in m.get("tool_calls") or ():
      if not isinstance(tc, dict):
        continue
      tc_id = str(tc.get("id") or "")
      fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
      name = str(fn.get("name") or tc.get("name") or "")
      if not tc_id or not name:
        continue
      raw_args = fn.get("arguments", tc.get("arguments"))
      if isinstance(raw_args, dict):
        args_dict = raw_args
      elif isinstance(raw_args, str):
        try:
          parsed = json.loads(raw_args)
        except ValueError:
          continue
        if not isinstance(parsed, dict):
          continue
        args_dict = parsed
      else:
        continue
      call_map[tc_id] = (name, args_dict)

  groups: dict[tuple[str, Any, Any], list[tuple[int, str]]] = {}
  for idx, m in enumerate(messages):
    if m.get("role") != "tool":
      continue
    tc_id = str(m.get("tool_call_id") or "")
    entry = call_map.get(tc_id)
    if not entry or entry[0] != "read_file":
      continue
    args_dict = entry[1]
    path = str(args_dict.get("path") or "").strip()
    if not path:
      continue
    key = (path, args_dict.get("offset"), args_dict.get("limit"))
    groups.setdefault(key, []).append((idx, path))

  replaced = 0
  for items in groups.values():
    if len(items) < 2:
      continue
    for idx, path in items[:-1]:
      msg = messages[idx]
      content = str(msg.get("content") or "")
      if id(msg) in unread or len(content) <= 600:
        continue
      msg["content"] = (
          f"[... superseded earlier read_file({path}) removed during compaction;"
          " latest copy retained below ...]"
      )
      replaced += 1
  return replaced


def _prune_old_images(messages: list[dict[str, Any]], keep_last: int = 4) -> int:
  """Keeps raw `image_url` blocks in the newest `keep_last` image messages and strips older ones."""
  kept = 0
  replaced = 0
  for m in reversed(messages):
    content = m.get("content")
    if not isinstance(content, list):
      continue
    has_img = any(
        isinstance(blk, dict) and blk.get("type") == "image_url"
        for blk in content
    )
    if not has_img:
      continue
    if kept < keep_last:
      kept += 1
      continue
    new_blocks: list[Any] = []
    for blk in content:
      if isinstance(blk, dict) and blk.get("type") == "image_url":
        new_blocks.append({
            "type": "text",
            "text": (
                "[earlier image compacted to save bandwidth; call view_image"
                " again if needed]"
            ),
        })
        replaced += 1
      else:
        new_blocks.append(blk)
    m["content"] = new_blocks
  return replaced


def _shrink_executed_tool_calls(msg: dict[str, Any], limit: int = 4000) -> bool:
  """Compacts oversized executed tool_call JSON arguments while preserving signatures."""
  calls = msg.get("tool_calls")
  if not isinstance(calls, list):
    return False
  changed = False
  for call in calls:
    if not isinstance(call, dict):
      continue
    fn = call.get("function")
    if not isinstance(fn, dict):
      continue
    raw_args = fn.get("arguments")
    if not isinstance(raw_args, str) or len(raw_args) <= limit:
      continue
    compact: dict[str, Any] = {
        "_compacted_arguments": True,
        "original_chars": len(raw_args),
    }
    try:
      parsed = json.loads(raw_args)
      if isinstance(parsed, dict):
        for keep_k in ("path", "tool", "req_id", "fact_id", "label"):
          if keep_k in parsed and isinstance(parsed[keep_k], (str, int, float)):
            compact[keep_k] = str(parsed[keep_k])[:200]
    except ValueError:
      pass
    fn["arguments"] = json.dumps(compact, ensure_ascii=False)
    changed = True
  return changed


class WorkflowRunner:
  """Runs the complete task lifecycle with monotonic deadline guards and rollback safety."""

  def __init__(
      self,
      session: taskbridge.Session,
      config: Config,
      client: ModelClient | None = None,
  ) -> None:
    self.session = session
    self.config = config
    self.total_budget = session.time_left()
    self.finish_margin = (
        float(config.finish_margin_sec)
        if self.total_budget is None
        else min(float(config.finish_margin_sec), max(self.total_budget, 0.0) / 4.0)
    )
    self.state = WorkspaceState(
        session_id=str(session.task.get("session") or "task"),
        repeat_limit=config.loop_repeat_limit,
    )
    self.client = client or ModelClient(session, config)
    self.owns_client = client is None
    self.tools = ToolExecutor(
        session, config, self.state, finish_margin_sec=self.finish_margin
    )
    self.active_experts: list[str] = []

  async def run(self) -> str:
    try:
      return await self._run_impl()
    finally:
      if not self.session.cancelled.is_set():
        await self.tools.cleanup_scratch()
      if self.owns_client:
        await self.client.aclose()

  async def _run_impl(self) -> str:
    mcp_section = await self.tools.connect_mcp()
    preflight = await self.tools.run_preflight()
    if self.config.discipline_experts:
      self.active_experts = experts.detect_active_experts(
          self.session.instruction,
          preflight,
          has_mcp=bool(mcp_section or self.session.mcp_servers),
      )
      self.state.active_experts = list(self.active_experts)
      await self.session.log(
          f"active discipline experts: {', '.join(self.active_experts)}"
      )
    else:
      self.active_experts = []
      self.state.active_experts = []
    minutes = (
        int(self.total_budget // 60)
        if self.total_budget is not None
        else "unlimited"
    )
    use_structured = self.config.mode == "fact_verify"
    is_contract_clean = self.config.mode == "contract_clean"
    user_content = self.session.instruction
    if preflight:
      user_content = f"{user_content}\n\n---\n{preflight}"

    if use_structured:
      exp_guide = (
          experts.render_expert_guidance(self.active_experts, role="solver")
          if self.config.discipline_experts
          else ""
      )
      sys_prompt = prompts.build_solver_system(
          workdir=self.session.workdir,
          minutes=minutes,
          mcp=mcp_section,
          instruction=self.session.instruction,
          active_experts=self.active_experts,
          preflight=preflight,
          has_mcp=bool(mcp_section or self.session.mcp_servers),
          expert_guidance=exp_guide,
      )
    elif is_contract_clean:
      sys_prompt = prompts.CONTRACT_CLEAN_SOLVER_SYSTEM.format(
          workdir=self.session.workdir,
          mcp=mcp_section,
          minutes=minutes,
      )
    else:
      sys_prompt = prompts.SINGLE_SOLVER_SYSTEM.format(
          workdir=self.session.workdir,
          mcp=mcp_section,
          minutes=minutes,
      )
    work_messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_content},
    ]

    # Determine whether verification phase should be reserved on the clock.
    verify_enabled = self.config.mode in (
        "simple_review",
        "fact_verify",
        "contract_clean",
    ) and (
        self.total_budget is None
        or self.total_budget >= self.config.verify_min_budget_sec
    )
    solver_reserve = (
        self.finish_margin
        if not verify_enabled or self.total_budget is None
        else max(
            self.finish_margin,
            min(self.total_budget * self.config.verify_reserve_share, 2400.0),
        )
    )

    solver_tools = self.tools.solver_tools(include_state_tools=use_structured)
    api_interrupted_note = ""
    try:
      summary = await self._run_loop(
          work_messages,
          solver_tools,
          reserve_sec=solver_reserve,
          role="solver",
          read_only=False,
          update_final=True,
      )
    except _RECOVERABLE_API_ERRORS as exc:
      if self.client.total_calls == 0:
        raise
      api_interrupted_note = f"Model API interrupted during solver phase after {self.client.total_calls} call(s): {str(exc)[:200]}"
      await self.session.log(f"graceful post-work recovery: {api_interrupted_note}")
      summary = self.session.final_message or ""

    # Always run zero-token deterministic audit if deliverables exist.
    audit_report, audit_summary = await self.tools.run_audit()
    await self.session.log(f"post-solve audit: ok={audit_report.get('ok')}")

    # Expanded Hermes-style warm-cache pre-verify gate (Paper 2 §6.2): fix
    # concrete export hard defects, high-precision actionable warnings (unfed/
    # disconnected MEP, stub PDF/basis, empty register sheet), OR unqueried MCPs
    # while Solver's ~95%-cached KV prefix is still hot, BEFORE cold verification.
    if (
        not api_interrupted_note
        and not self._token_budget_exhausted(reserve_tokens=2_000_000)
        and verify_enabled
        and self.config.max_repair_rounds > 0
        and self._has_time_for(solver_reserve + 90.0)
    ):
      export_hard = [
          d
          for d in (audit_report.get("hard_defects") or [])
          if isinstance(d, dict)
          and str(d.get("code") or "") not in _FACT_LEDGER_DEFECT_CODES
      ]
      high_prec_warns = [
          w
          for w in (audit_report.get("warnings") or [])
          if isinstance(w, dict)
          and str(w.get("code") or "") in _WARM_CACHE_ACTIONABLE_WARNINGS
      ]
      unqueried_mcps = self.state.unqueried_mcp_servers()
      if export_hard or high_prec_warns or unqueried_mcps:
        pre_ef_snap = None
        if self.state.candidate_deliverable_paths():
          await self.tools.take_snapshot("pre_exportfix_baseline")
          pre_ef_snap = self.state.snapshots[-1] if self.state.snapshots else None
        pre_ef_paths = self._resolved_candidate_paths()
        pre_ef_hard = list(audit_report.get("hard_defects") or [])
        pre_ef_summary = summary
        reasons = []
        if export_hard:
          reasons.append(f"{len(export_hard)} export hard defect(s)")
        if high_prec_warns:
          reasons.append(f"{len(high_prec_warns)} high-precision warning(s)")
        if unqueried_mcps:
          reasons.append(f"{len(unqueried_mcps)} unqueried MCP server(s): {', '.join(unqueried_mcps)}")
        await self.session.log(
            f"pre-verify warm-cache export-fix triggered ({'; '.join(reasons)})"
        )
        mcp_note = (
            f"\nUnqueried connected MCP server(s): {', '.join(unqueried_mcps)} — "
            "query them read-only to confirm no missed rulings/addenda/correspondence."
            if unqueried_mcps
            else ""
        )
        work_messages.append({
            "role": "user",
            "content": (
                "Pre-verify deterministic audit found actionable items on disk:\n"
                f"{audit_summary}{mcp_note}\n\nFix every real defect/warning cleanly"
                " before independent verification, re-run audit_deliverables, and"
                " reply with your updated factual summary."
            ),
        })
        try:
          ef_summary = await self._run_loop(
              work_messages,
              solver_tools,
              reserve_sec=solver_reserve,
              role="repair",
              read_only=False,
              update_final=True,
              max_turns=12,
          )
        except _RECOVERABLE_API_ERRORS as exc:
          api_interrupted_note = f"Model API interrupted during pre-verify export-fix: {str(exc)[:200]}"
          await self.session.log(f"graceful post-work recovery: {api_interrupted_note}")
          ef_summary = ""
        post_ef_audit, post_ef_summary = await self.tools.run_audit()
        post_ef_hard = list(post_ef_audit.get("hard_defects") or [])
        post_ef_paths = self._resolved_candidate_paths()
        do_rb, rb_reason = should_rollback_repair(
            pre_ef_hard,
            post_ef_hard,
            pre_ef_paths,
            post_ef_paths,
            post_ef_audit.get("files") or {},
        )
        if pre_ef_snap is not None and do_rb:
          extra_ef = sorted(post_ef_paths - pre_ef_paths)
          rb_msg = await self.tools.rollback_snapshot(
              pre_ef_snap.snapshot_id, remove_extra_paths=extra_ef
          )
          self.session.final_message = pre_ef_summary
          await self.session.log(
              f"ROLLBACK triggered (pre-verify export-fix): {rb_reason}. {rb_msg}"
          )
          audit_report, audit_summary = await self.tools.run_audit(discover=False)
        else:
          summary = ef_summary or summary
          audit_report, audit_summary = post_ef_audit, post_ef_summary

    # Even in `single` mode, if deterministic audit catches a fatal export defect
    # (e.g., stale XLSX cache, corrupt ZIP, missing deliverable) and time allows,
    # feed that concrete export error back for 1 clean fix.
    if (
        not api_interrupted_note
        and not self._token_budget_exhausted(reserve_tokens=2_000_000)
        and not verify_enabled
        and not audit_report.get("ok")
        and self.config.max_repair_rounds > 0
        and self._has_time_for(self.finish_margin + 60.0)
    ):
      work_messages.append({
          "role": "user",
          "content": (
              "Deterministic export audit of your files on disk failed:\n"
              f"{audit_summary}\n\nFix these export defects, verify on disk,"
              " and reply with your updated factual summary."
          ),
      })
      try:
        summary = (
            await self._run_loop(
                work_messages,
                solver_tools,
                reserve_sec=self.finish_margin,
                role="repair",
                read_only=False,
                update_final=True,
            )
            or summary
        )
      except _RECOVERABLE_API_ERRORS as exc:
        api_interrupted_note = f"Model API interrupted during export-fix: {str(exc)[:200]}"
        await self.session.log(f"graceful post-work recovery: {api_interrupted_note}")
      audit_report, audit_summary = await self.tools.run_audit()

    # Conditional Critic Skip for experimental `contract_clean` mode (E10):
    # Skip cold critic ONLY when task is non-MCP/non-rubric, audit passed with
    # 0 hard defects & 0 actionable warnings, AND `/tmp/contract_verify.py` passed.
    run_cold_verify = verify_enabled
    if run_cold_verify and is_contract_clean:
      from ple_agent import audit as _audit_mod  # pylint: disable=import-outside-toplevel

      has_actionable_w = any(
          isinstance(w, dict)
          and str(w.get("code") or "") in _audit_mod.ACTIONABLE_WARNING_CODES
          for w in (audit_report.get("warnings") or [])
      )
      is_review_or_mcp = bool(self.state.connected_mcp_servers) or bool(
          re.search(
              r"\b(memo|review|disposition|validation|rfi|submittal|rubric|email|correspondence|report)\b",
              self.session.instruction or "",
              re.I,
          )
      )
      if audit_report.get("ok") and not has_actionable_w and not is_review_or_mcp:
        c_res = await self.session.exec(
            "test -f /tmp/contract_verify.py && python3 /tmp/contract_verify.py",
            timeout_sec=45,
        )
        if c_res.get("exit_code") == 0:
          await self.session.log(
              "contract_clean: skipping cold critic (0 audit defects/warnings + /tmp/contract_verify.py PASS)"
          )
          run_cold_verify = False

    if (
        not api_interrupted_note
        and not self._token_budget_exhausted(reserve_tokens=2_000_000)
        and run_cold_verify
        and self.config.max_repair_rounds > 0
    ):
      try:
        summary = await self._verify_and_repair(
            work_messages, solver_tools, summary, audit_report, audit_summary
        )
      except _RECOVERABLE_API_ERRORS as exc:
        api_interrupted_note = f"Model API interrupted during verify/repair: {str(exc)[:200]}"
        await self.session.log(f"graceful post-work recovery: {api_interrupted_note}")

    final_audit, _ = await self.tools.run_audit()
    if await self._auto_hydrate_stale_xlsx_caches(final_audit):
      final_audit, _ = await self.tools.run_audit(discover=False)
    out_summary = await self._apply_factual_delivery_guard(
        summary or self.session.final_message, final_audit
    )
    if api_interrupted_note:
      out_summary = f"{out_summary}\n\nNote: {api_interrupted_note}".strip()
    return out_summary

  async def _auto_hydrate_stale_xlsx_caches(
      self, audit_report: dict[str, Any]
  ) -> bool:
    """Zero-LLM final safeguard: hydrates 100%-stale XLSX formula caches via LibreOffice."""
    stale_targets = [
        str(d.get("path") or "")
        for d in (audit_report.get("hard_defects") or [])
        if isinstance(d, dict)
        and str(d.get("code") or "") == "STALE_XLSX_CACHE"
        and str(d.get("path") or "")
    ]
    if not stale_targets or not self._has_time_for(25.0):
      return False
    from ple_agent import audit as _audit_mod  # pylint: disable=import-outside-toplevel

    cmd = _audit_mod.build_hydrate_xlsx_cache_command(
        stale_targets, scratch_dir=self.state.scratch_dir
    )
    try:
      res = await self.session.exec(cmd, timeout_sec=75)
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await self.session.log(f"auto-hydrate XLSX skipped (exec error): {str(exc)[:160]}")
      return False
    out_s = str(res.get("stdout") or "").strip()
    hydrated: list[Any] = []
    for ln in reversed(out_s.splitlines()):
      ln = ln.strip()
      if ln.startswith("{") and ln.endswith("}"):
        try:
          parsed = json.loads(ln)
          hydrated = list(parsed.get("hydrated") or [])
          break
        except ValueError:
          continue
    if hydrated:
      self.tools._fresh_audit_cache = None  # pylint: disable=protected-access
      await self.session.log(
          f"auto-hydrate XLSX: hydrated {len(hydrated)} workbook(s) via LibreOffice"
          f" ({', '.join(str(h.get('target', '')) for h in hydrated[:4])})"
      )
      return True
    return False

  def _token_budget_exhausted(self, reserve_tokens: int = 0) -> bool:
    used = self.client.total_input_tokens + self.client.total_output_tokens
    return used >= max(0, self.config.max_total_tokens - reserve_tokens)

  def _has_time_for(self, needed_sec: float) -> bool:
    left = self.session.time_left()
    return left is None or left >= needed_sec

  def _resolved_candidate_paths(self) -> set[str]:
    return {
        self.tools.canonical_disk_path(p)
        for p in self.state.candidate_deliverable_paths()
        if p
    }

  async def _guard_readonly_integrity(
      self,
      pre_hashes: dict[str, str] | None,
      pre_paths: set[str],
      phase_label: str,
      snap: Any = None,
  ) -> bool:
    """Restores deliverables and cleans stray files if a read-only phase mutated disk.

    Returns True iff disk deliverables were mutated and restored.
    """
    target_snap = snap or (self.state.snapshots[-1] if self.state.snapshots else None)
    if target_snap is None or pre_hashes is None:
      return False
    await self.tools.discover_modified_deliverables()
    post_paths = self._resolved_candidate_paths()
    post_hashes = await self.tools.compute_deliverable_hashes()
    extra_discovered = post_paths - pre_paths
    hash_changed = post_hashes is None or post_hashes != pre_hashes
    if not hash_changed and not extra_discovered:
      return False
    extra_from_hashes = (
        {
            self.tools.resolve_path(p)
            for p in (set(post_hashes) - set(pre_hashes))
            if p
        }
        if post_hashes is not None
        else set()
    )
    extra_paths = sorted(extra_discovered | extra_from_hashes)
    rb = await self.tools.rollback_snapshot(
        target_snap.snapshot_id, remove_extra_paths=extra_paths
    )
    await self.session.log(
        f"{phase_label} READ-ONLY GUARD: restored mutated deliverables and"
        f" removed {len(extra_paths)} extra path(s). {rb}"
    )
    return True

  async def _verify_and_repair(
      self,
      work_messages: list[dict[str, Any]],
      solver_tools: list[dict[str, Any]],
      summary: str,
      audit_report: dict[str, Any],
      audit_summary: str,
  ) -> str:
    """Runs Fresh Blind Verifier + VoI-gated targeted repair with rollback guard."""
    # Snapshot baseline solver deliverables before any verification/repair edits.
    if self.state.candidate_deliverable_paths():
      await self.tools.take_snapshot("pre_verify_baseline")
    last_accepted_snap = self.state.snapshots[-1] if self.state.snapshots else None

    # Step 1 (optional blind spec): extract hard gates BEFORE seeing solver output.
    blind_spec = ""
    verifier_tools = self.tools.verifier_tools()
    verifier_mcp = self.tools.mcp_verifier_prompt_section
    if (
        self.config.mode == "fact_verify"
        and self.config.blind_spec_first
        and self._has_time_for(self.finish_margin + 180.0)
    ):
      pre_spec_paths = self._resolved_candidate_paths()
      pre_spec_hashes = await self.tools.compute_deliverable_hashes()
      spec_reserve = (
          self.finish_margin
          if self.total_budget is None
          else max(self.finish_margin, min(self.total_budget * 0.14, 1500.0))
      )
      spec_messages = [
          {
              "role": "system",
              "content": prompts.BLIND_SPEC_SYSTEM.format(
                  workdir=self.session.workdir,
                  mcp=verifier_mcp,
                  expert_guidance=(
                      experts.render_expert_guidance(
                          self.active_experts, role="blind_spec"
                      )
                      if self.config.discipline_experts
                      else ""
                  ),
              ),
          },
          {
              "role": "user",
              "content": (
                  "Independently extract the hard gates, exact deliverable"
                  " paths, revision constraints, and executable verification"
                  f" checks for this task:\n\n{self.session.instruction}"
                  + (
                      f"\n\n---\n{self.state.preflight_summary}"
                      if self.state.preflight_summary
                      else ""
                  )
              ),
          },
      ]
      blind_spec = await self._run_loop(
          spec_messages,
          verifier_tools,
          reserve_sec=spec_reserve,
          role="blind_spec",
          read_only=True,
          update_final=False,
          max_turns=self.config.max_blind_spec_turns,
      )
      await self._guard_readonly_integrity(
          pre_spec_hashes, pre_spec_paths, "BLIND_SPEC", snap=last_accepted_snap
      )
      await self.session.log(f"blind spec extracted ({len(blind_spec)} chars)")

    max_rounds = (
        1 if self.config.mode == "simple_review" else self.config.max_repair_rounds
    )
    for round_idx in range(max_rounds):
      if not self._has_time_for(self.finish_margin + 150.0) or self._token_budget_exhausted(reserve_tokens=2_000_000):
        break
      self.state.reset_verifier_defects()
      verify_reserve = (
          self.finish_margin
          if self.total_budget is None
          else max(self.finish_margin, min(self.total_budget * 0.08, 900.0))
      )
      pre_verify_paths = self._resolved_candidate_paths()
      pre_verify_hashes = await self.tools.compute_deliverable_hashes()
      candidate_paths = self.state.candidate_deliverable_paths()
      review_prompt_parts = [
          "## Candidate Deliverable Paths (ALREADY ON DISK — INSPECT THESE EXISTING FILES FIRST; DO NOT RECREATE OR OVERWRITE THEM)\n"
          + (
              "\n".join(f"- {p}" for p in candidate_paths)
              or "(check workdir for deliverables)"
          ),
          f"## Deterministic Export Audit\n{audit_summary}",
          "## Task Requirements (READ-ONLY SPECIFICATION — DO NOT RE-SOLVE; AUDIT EXISTING DELIVERABLES AGAINST THESE REQUIREMENTS)\n"
          f"<TASK_REQUIREMENTS_READ_ONLY>\n{self.session.instruction}\n</TASK_REQUIREMENTS_READ_ONLY>",
      ]
      if blind_spec:
        review_prompt_parts.append(
            f"## Independent Blind Verification Contract\n{blind_spec}"
        )
      if self.state.source_documents:
        from ple_agent.tools import _collapse_preflight_docs  # pylint: disable=import-outside-toplevel

        collapsed_docs = _collapse_preflight_docs(self.state.source_documents, cap=30)
        if collapsed_docs:
          review_prompt_parts.append(
              "## Active Project Source Documents (verify every active survey,"
              " addendum, RFI, vendor catalog, and drawing was checked; ignore"
              " archived/superseded files)\n"
              + "\n".join(f"- {p}" for p in collapsed_docs)
          )
      if self.state.actions.calls:
        review_prompt_parts.append(
            "## Executed State-Mutating MCP Actions (verify via read-only tools;"
            f" do not duplicate)\n{self.state.actions.render_compact()}"
        )
      if self.state.connected_mcp_servers:
        queried = [
            s
            for s in self.state.connected_mcp_servers
            if s in self.state.queried_mcp_servers
        ]
        unqueried = self.state.unqueried_mcp_servers()
        cov_lines = [f"- Queried by solver: {', '.join(queried) or '(none)'}"]
        if unqueried:
          cov_lines.append(
              "- UNQUERIED BY SOLVER (inspect read-only before PASS to confirm"
              " no missed correspondence, rulings, or acceptance records):"
              f" {', '.join(unqueried)}"
          )
        review_prompt_parts.append(
            "## Connected MCP Server Coverage (Solver Phase)\n"
            + "\n".join(cov_lines)
        )
      # Truly blind verification: withhold solver narrative when pure file
      # deliverables exist on disk so the verifier cannot anchor on solver prose.
      # Include `final_message.md` inside `<UNTRUSTED_DELIVERABLE_TEXT>` when NO
      # files exist OR when connected MCP / explicit reply-graded workflows make
      # the final response itself a primary audited deliverable (H009).
      expose_final_msg = (not candidate_paths) or (
          bool(summary)
          and (
              bool(self.state.connected_mcp_servers)
              or bool(
                  re.search(
                      r"\b(?:final\s+response|reply\s+with\s+(?:a|your)|in\s+your\s+final\s+message)\b",
                      self.session.instruction or "",
                      re.I,
                  )
              )
          )
      )
      if expose_final_msg and summary:
        if not candidate_paths:
          review_prompt_parts.append(
              "## Solver Final Response (verify independently; do not trust)\n"
              f"<UNTRUSTED_DELIVERABLE_TEXT>\n{summary}\n</UNTRUSTED_DELIVERABLE_TEXT>"
          )
        else:
          review_prompt_parts.append(
              "## Delivered final_message.md Summary (UNTRUSTED deliverable prose"
              " — verify every claim against reopened files & primary sources;"
              " do NOT trust without independent check)\n"
              f"<UNTRUSTED_DELIVERABLE_TEXT>\n{clip_text(summary, 6000)}\n</UNTRUSTED_DELIVERABLE_TEXT>"
          )
      if self.config.mode == "contract_clean":
        verifier_sys = prompts.CONTRACT_CLEAN_CRITIC_SYSTEM.format(
            workdir=self.session.workdir,
            mcp=verifier_mcp,
        )
      else:
        verifier_sys = prompts.build_verifier_system(
            workdir=self.session.workdir,
            mcp=verifier_mcp,
            instruction=self.session.instruction,
            active_experts=self.active_experts,
            preflight=self.state.preflight_summary,
            has_mcp=bool(verifier_mcp or self.session.mcp_servers),
            expert_guidance=(
                experts.render_expert_guidance(self.active_experts, role="verifier")
                if self.config.discipline_experts
                else ""
            ),
        )
      verify_messages = [
          {"role": "system", "content": verifier_sys},
          {"role": "user", "content": "\n\n".join(review_prompt_parts)},
      ]
      verdict_text = await self._run_loop(
          verify_messages,
          verifier_tools,
          reserve_sec=verify_reserve,
          role="verifier",
          read_only=True,
          update_final=False,
          max_turns=self.config.max_verifier_turns,
      )
      # Guard read-only verifier integrity: if verifier altered deliverables or
      # created stray files via bash despite instructions, restore immediately.
      verifier_mutated = await self._guard_readonly_integrity(
          pre_verify_hashes, pre_verify_paths, "VERIFIER", snap=last_accepted_snap
      )

      effective_hard: list[dict[str, Any]] = []
      seen_keys: set[tuple[str, str]] = set()
      for src_d in list(audit_report.get("hard_defects") or []) + list(
          self.state.verifier_hard_defects
      ):
        if not isinstance(src_d, dict):
          continue
        k = (str(src_d.get("path") or ""), str(src_d.get("code") or ""))
        if k not in seen_keys:
          seen_keys.add(k)
          effective_hard.append(dict(src_d))
      if (
          not self.state.candidate_deliverable_paths()
          and not self.state.actions.calls
          and _instruction_expects_deliverables(self.session.instruction)
      ):
        k_nd = ("(deliverables)", "NO_DELIVERABLES_FOUND")
        if k_nd not in seen_keys:
          seen_keys.add(k_nd)
          effective_hard.append({
              "path": "(deliverables)",
              "code": "NO_DELIVERABLES_FOUND",
              "message": (
                  "Zero deliverable files were created or modified on disk and"
                  " zero MCP actions were executed."
              ),
          })
      effective_audit = {
          **(audit_report or {}),
          "ok": not effective_hard,
          "hard_defects": effective_hard,
      }
      repair_audit_summary = audit_summary
      extra_ver_lines = [
          f"- [{d.get('code')}] {d.get('path')}: {d.get('message')}"
          for d in effective_hard
          if (str(d.get("path") or ""), str(d.get("code") or ""))
          not in {
              (str(a.get("path") or ""), str(a.get("code") or ""))
              for a in (audit_report.get("hard_defects") or [])
              if isinstance(a, dict)
          }
      ]
      if extra_ver_lines:
        repair_audit_summary = (
            audit_summary
            + "\n\nVerifier-discovered hard audit defects:\n"
            + "\n".join(extra_ver_lines)
        )
      base_warn_keys = {
          (str(w.get("path") or ""), str(w.get("code") or ""))
          for w in (audit_report.get("warnings") or [])
          if isinstance(w, dict)
      }
      extra_ver_warns = [
          f"- [{w.get('code')}] {w.get('path')}: {w.get('message')}"
          for w in self.state.verifier_actionable_warnings
          if isinstance(w, dict)
          and (str(w.get("path") or ""), str(w.get("code") or "")) not in base_warn_keys
      ]
      if extra_ver_warns:
        repair_audit_summary = (
            repair_audit_summary
            + "\n\nVerifier-discovered actionable audit warnings:\n"
            + "\n".join(extra_ver_warns[:12])
        )

      assessment = parse_verifier_verdict(verdict_text)
      if verifier_mutated and assessment.passed:
        from ple_agent import audit as _audit_mod  # pylint: disable=import-outside-toplevel

        rem_actionable = [
            f"- [{w.get('code')}] {w.get('path')}: {w.get('message')}"
            for w in (audit_report.get("warnings") or [])
            if isinstance(w, dict)
            and str(w.get("code") or "") in _audit_mod.ACTIONABLE_WARNING_CODES
        ]
        await self.session.log(
            "VERIFIER PASS INVALIDATED: read-only verifier mutated deliverables before returning PASS"
            f" (effective_hard={len(effective_hard)}, actionable_warnings={len(rem_actionable)})"
        )
        if effective_hard or rem_actionable:
          verdict_text = (
              "[HARD_GATE_FAIL] Read-only verifier verdict was discarded because it attempted to rewrite deliverables; "
              "address all remaining deterministic audit defects/warnings on the existing files:\n"
              + "\n".join(rem_actionable[:8])
          )
          assessment = parse_verifier_verdict(verdict_text)
      await self.session.log(
          f"verifier round {round_idx + 1}: passed={assessment.passed}"
          f" counts={assessment.counts}"
          f" effective_hard={len(effective_hard)}"
      )

      do_repair, reason = should_trigger_repair(
          assessment=assessment,
          audit_report=effective_audit,
          time_left_sec=self.session.time_left(),
          total_budget_sec=self.total_budget,
          finish_margin_sec=self.finish_margin,
          round_index=round_idx,
          max_rounds=max_rounds,
          stale_fact_count=len(self.state.facts.stale_facts()),
      )
      await self.session.log(f"VoI repair decision: {do_repair} ({reason})")
      if not do_repair:
        break

      # Record pre-repair defect baseline so we can roll back on regression.
      pre_hard_defects = len(effective_hard)
      pre_snap = last_accepted_snap or self.state.best_snapshot
      pre_paths = self._resolved_candidate_paths()

      repair_msg = prompts.REPAIR_PROMPT_TEMPLATE.format(
          verdict=verdict_text or "(see deterministic export audit)",
          audit_section=f"## Latest Deterministic Export Audit\n{repair_audit_summary}",
      )
      work_messages.append({"role": "user", "content": repair_msg})
      repair_api_err = False
      try:
        new_summary = await self._run_loop(
            work_messages,
            solver_tools,
            reserve_sec=self.finish_margin,
            role="repair",
            read_only=False,
            update_final=True,
            max_turns=self.config.max_repair_turns,
        )
      except _RECOVERABLE_API_ERRORS as exc:
        repair_api_err = True
        new_summary = ""
        await self.session.log(f"repair API error (checking rollback): {str(exc)[:200]}")
      post_audit, post_audit_summary = await self.tools.run_audit()
      post_hard = list(post_audit.get("hard_defects") or [])
      post_paths = self._resolved_candidate_paths()

      # Automatic rollback guard: roll back only on true regressions (missing
      # deliverables increasing, pre-existing files degrading, or adding only
      # broken files), while preserving valid newly created deliverables in the
      # project directory.
      do_rb, rb_reason = should_rollback_repair(
          effective_hard,
          post_hard,
          pre_paths,
          post_paths,
          post_audit.get("files") or {},
      )
      if pre_snap is not None and do_rb:
        extra_created = sorted(post_paths - pre_paths)
        rb_msg = await self.tools.rollback_snapshot(
            pre_snap.snapshot_id, remove_extra_paths=extra_created
        )
        self.session.final_message = summary
        await self.session.log(f"ROLLBACK triggered: {rb_reason}. {rb_msg}")
        audit_report, audit_summary = await self.tools.run_audit(discover=False)
        break

      summary = new_summary or summary
      audit_report, audit_summary = post_audit, post_audit_summary
      if self.state.candidate_deliverable_paths():
        await self.tools.take_snapshot(f"post_repair_{round_idx + 1}")
        last_accepted_snap = self.state.snapshots[-1]
      if repair_api_err:
        break

      # Convergence-gated deterministic export-fix loop: allow up to 2 surgical
      # passes ONLY while hard export/IFC/PDF/XLSX defects strictly decrease
      # (preserves MAX_REPAIR_ROUNDS=1 for subjective/rubric reviews).
      prev_fix_hard = list(post_hard)
      cur_fix_paths = set(post_paths)
      for fix_pass in range(1, 3):
        if not prev_fix_hard or not self._has_time_for(self.finish_margin + 90.0):
          break
        await self.session.log(
            f"export-fix pass triggered (pass {fix_pass}/2, {len(prev_fix_hard)} remaining hard defect(s))"
        )
        pre_fix_snap = last_accepted_snap
        pre_fix_paths = set(cur_fix_paths)
        pre_fix_hard = list(prev_fix_hard)
        pre_fix_summary = summary
        fix_msg = prompts.REPAIR_PROMPT_TEMPLATE.format(
            verdict=(
                "Deterministic export audit still reports actionable hard"
                f" defects after repair (export-fix pass {fix_pass}/2)."
            ),
            audit_section=f"## Latest Deterministic Export Audit\n{audit_summary}",
        )
        work_messages.append({"role": "user", "content": fix_msg})
        fix_api_err = False
        try:
          fix_summary = await self._run_loop(
              work_messages,
              solver_tools,
              reserve_sec=self.finish_margin,
              role="repair",
              read_only=False,
              update_final=True,
              max_turns=10,
          )
        except _RECOVERABLE_API_ERRORS as exc:
          fix_api_err = True
          fix_summary = ""
          await self.session.log(
              f"export-fix {fix_pass} API error (checking rollback): {str(exc)[:200]}"
          )
        post_audit2, post_audit_summary2 = await self.tools.run_audit()
        post_hard2 = list(post_audit2.get("hard_defects") or [])
        post_paths2 = self._resolved_candidate_paths()
        do_rb2, rb_reason2 = should_rollback_repair(
            pre_fix_hard,
            post_hard2,
            pre_fix_paths,
            post_paths2,
            post_audit2.get("files") or {},
        )
        if pre_fix_snap is not None and do_rb2:
          extra_fix = sorted(post_paths2 - pre_fix_paths)
          rb_msg2 = await self.tools.rollback_snapshot(
              pre_fix_snap.snapshot_id, remove_extra_paths=extra_fix
          )
          self.session.final_message = pre_fix_summary
          await self.session.log(
              f"ROLLBACK triggered (export-fix {fix_pass}): {rb_reason2}. {rb_msg2}"
          )
          audit_report, audit_summary = await self.tools.run_audit(discover=False)
          break
        summary = fix_summary or summary
        audit_report, audit_summary = post_audit2, post_audit_summary2
        if self.state.candidate_deliverable_paths():
          await self.tools.take_snapshot(f"post_exportfix_{round_idx + 1}_{fix_pass}")
          last_accepted_snap = self.state.snapshots[-1]
        if fix_api_err:
          break
        if len(post_hard2) >= len(pre_fix_hard):
          await self.session.log(
              f"export-fix pass {fix_pass} stopped: hard defects did not decrease ({len(pre_fix_hard)} -> {len(post_hard2)})"
          )
          break
        prev_fix_hard = post_hard2
        cur_fix_paths = set(post_paths2)

    return summary

  async def _run_loop(
      self,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]],
      *,
      reserve_sec: float,
      role: str,
      read_only: bool,
      update_final: bool,
      max_turns: int | None = None,
  ) -> str:
    """Runs a streaming tool-calling loop with compaction, turn cap, and deadline wrap-up."""
    turn_limit = max_turns if max_turns is not None else self.config.max_turns_per_phase
    nudges, zero_deliv_nudges, head, turns = 0, 0, "", 0
    while True:
      left = self.session.time_left()
      if left is not None and left < reserve_sec:
        return await self._wrap_up(
            messages, tools, role=role, reason="Time for this phase is up.", update_final=update_final
        )
      if self._token_budget_exhausted():
        return await self._wrap_up(
            messages,
            tools,
            role=role,
            reason="Cumulative token budget approaching Stage 2 limit.",
            update_final=update_final,
        )
      if turns >= turn_limit:
        return await self._wrap_up(
            messages,
            tools,
            role=role,
            reason=f"Phase turn limit ({turn_limit}) reached.",
            update_final=update_final,
        )
      turns += 1
      try:
        reply = await self.client.complete(
            messages,
            tools,
            tool_choice="auto",
            reserve_sec=reserve_sec,
            role=role,
            head=head if update_final else None,
            compact_fn=lambda msgs, force=False: self._compact(
                msgs, tools=tools, force=force
            ),
        )
      except (OutOfTime, CutOff):
        return await self._wrap_up(
            messages,
            tools,
            role=role,
            reason="Step time budget reached.",
            update_final=update_final,
        )

      parsed_args = [parse_tool_arguments(call) for call in reply.calls.values()]
      if reply.text or reply.calls:
        messages.append(reply.message())
      text = visible_text(head + reply.text)
      if update_final and text:
        self.session.final_message = text

      if not reply.calls:
        if has_harmony_leak(reply.text) and nudges < 3:
          nudges += 1
          messages.append({
              "role": "user",
              "content": (
                  "Invoke tools using structured function tool calls (not raw"
                  " <|channel|> text). Continue solving and finish only after"
                  " delivering and verifying all required files on disk."
              ),
          })
          continue
        if visible_text(reply.text) and reply.finish == "length":
          nudges, head = 0, head + reply.text
          messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at {self.client.max_output} tokens."
                  " Continue where it stopped, and place long outputs in files."
              ),
          })
          continue
        if (
            role == "solver"
            and zero_deliv_nudges < 2
            and not self.state.actions.calls
            and _instruction_expects_deliverables(self.session.instruction)
            and self._has_time_for(reserve_sec + 60.0)
        ):
          await self.tools.discover_modified_deliverables()
          if not self.state.modified_paths and not self.state.discovered_paths:
            zero_deliv_nudges += 1
            messages.append({
                "role": "user",
                "content": (
                    "No deliverable files have been created or modified on disk"
                    " yet. Write and verify every required deliverable file on"
                    " disk before returning your final summary."
                ),
            })
            continue
        if visible_text(reply.text) or nudges >= 2:
          return text or (self.session.final_message if update_final else "")
        nudges += 1
        messages.append({
            "role": "user",
            "content": "Continue and finish with your concise answer.",
        })
        continue

      nudges, head = 0, ""
      calls = list(reply.calls.values())

      # Pi Truncation-Poisoning Guard (Paper 2 §6.2 / H004): when output hit
      # max_output_tokens mid-tool-batch, fail ALL calls in this turn unexecuted
      # so partial/corrupted arguments never mutate disk or external MCP state.
      if reply.finish == "length":
        for call in calls:
          err_msg = (
              f"error: tool call `{call['name']}` was skipped unexecuted because"
              f" assistant output was truncated at {self.client.max_output}"
              " tokens (finish_reason=length). Split large edits/writes or"
              " multi-tool batches into smaller steps and retry."
          )
          guard = self.state.loop_detector.observe_parse_error(
              call["name"], "truncated_length_batch"
          )
          if guard:
            err_msg = f"{err_msg}\n{guard}"
          messages.append(
              {"role": "tool", "tool_call_id": call["id"], "content": err_msg}
          )
        if self.state.loop_detector.is_hard_stuck():
          return await self._wrap_up(
              messages,
              tools,
              role=role,
              reason="Repeated truncated/failing tool calls hit the loop circuit-breaker.",
              update_final=update_final,
          )
        continue

      # Claude Code `partitionToolCalls()` + asyncio.Semaphore(6) (Paper 2 §6.2 / H005):
      # partition into contiguous runs of parallel-safe calls vs solo non-safe calls,
      # staying cleanly below PLE WebSocket protocol's 8-concurrent-request cap.
      sem = asyncio.Semaphore(6)

      async def _run_bounded(
          c_name: str, c_args: dict[str, Any]
      ) -> tuple[str, list[dict[str, Any]]]:
        async with sem:
          return await self.tools.execute_with_attachments(
              c_name, c_args, read_only=read_only
          )

      exec_results: list[tuple[str, list[dict[str, Any]]]] = []
      idx_c = 0
      while idx_c < len(calls):
        c_cur, a_cur = calls[idx_c], parsed_args[idx_c]
        if isinstance(a_cur, dict) and self.tools.is_parallel_safe_tool(
            c_cur["name"], a_cur
        ):
          run_end = idx_c + 1
          while (
              run_end < len(calls)
              and isinstance(parsed_args[run_end], dict)
              and self.tools.is_parallel_safe_tool(
                  calls[run_end]["name"], parsed_args[run_end]
              )
          ):
            run_end += 1
          if run_end - idx_c > 1:
            batch_res = await asyncio.gather(*(
                _run_bounded(calls[k]["name"], parsed_args[k])
                for k in range(idx_c, run_end)
            ))
            exec_results.extend(batch_res)
          else:
            exec_results.append(await _run_bounded(c_cur["name"], a_cur))
          idx_c = run_end
        else:
          if isinstance(a_cur, dict):
            exec_results.append(
                await self.tools.execute_with_attachments(
                    c_cur["name"], a_cur, read_only=read_only
                )
            )
          else:
            guard = self.state.loop_detector.observe_parse_error(
                c_cur["name"], str(a_cur)
            )
            err_txt = f"{a_cur}\n{guard}" if guard else str(a_cur)
            exec_results.append((err_txt, []))
          idx_c += 1

      pending_images: list[dict[str, Any]] = []
      for call, args, (result, atts) in zip(calls, parsed_args, exec_results):
        messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result}
        )
        if atts:
          pending_images.extend(atts)

      left = self.session.time_left()
      if left is not None:
        step_left = max(0, int((left - reserve_sec) // 60))
        total_left = max(0, int(left // 60))
        messages[-1]["content"] += (
            f"\n[{step_left} min left in phase; {total_left} min total]"
        )

      if pending_images and self.client.allow_images:
        labels = "; ".join(str(att.get("label") or "image") for att in pending_images)
        content_blocks: list[dict[str, Any]] = [{
            "type": "text",
            "text": f"Visual image attachment(s) from view_image: {labels}",
        }]
        for att in pending_images:
          content_blocks.append({
              "type": "image_url",
              "image_url": {
                  "url": f"data:{att['mime']};base64,{att['b64']}",
                  "detail": str(att.get("detail") or "high"),
              },
          })
        messages.append({"role": "user", "content": content_blocks})
        # H003 (Paper 2 Hermes/Claude Code): NEVER mutate older messages mid-loop
        # via _prune_old_images — keep KV prefix append-only and strip old images
        # strictly at compaction boundaries!

      if self.state.loop_detector.is_hard_stuck():
        return await self._wrap_up(
            messages,
            tools,
            role=role,
            reason=(
                f"Reached {self.state.loop_detector.consecutive_failures}"
                " consecutive failing tool calls (doom-loop circuit-breaker)."
            ),
            update_final=update_final,
        )

      if self.client.prompt_tokens_for(messages) > self.client.compact_threshold():
        await self._compact(messages, tools=tools, force=False)

  async def _wrap_up(
      self,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]],
      *,
      role: str,
      reason: str,
      update_final: bool,
  ) -> str:
    messages.append({
        "role": "user",
        "content": (
            f"{reason} Stop calling tools and return your concise factual"
            " answer now."
        ),
    })
    left = self.session.time_left()
    wrap_reserve = (
        0.0
        if left is None
        else max(0.0, left - max(5.0, taskbridge.time_share(left, 45)))
    )
    try:
      reply = await self.client.complete(
          messages,
          tools,
          tool_choice="none",
          reserve_sec=wrap_reserve,
          role="wrap_up" if role != "verifier" else "verifier",
          head="" if update_final else None,
          compact_fn=lambda msgs, force=False: self._compact(
              msgs, tools=tools, force=force
          ),
      )
      text = visible_text(reply.text)
    except Exception:  # pylint: disable=broad-exception-caught
      text = ""
    if update_final and text:
      self.session.final_message = text
    return text or (self.session.final_message if update_final else "")

  async def _compact(
      self,
      messages: list[dict[str, Any]],
      *,
      tools: list[dict[str, Any]] | None = None,
      force: bool = False,
  ) -> bool:
    """Compacts old tool results and turns while preserving the Fact Ledger & Checklist."""
    unread = {id(m) for m in self.client.unread_tool_messages(messages)}
    tool_msgs = [
        (i, m) for i, m in enumerate(messages) if m.get("role") == "tool"
    ]
    cuts = 0
    threshold = self.client.compact_threshold()
    pruned_imgs = _prune_old_images(messages, keep_last=0 if force else 2)
    if pruned_imgs:
      await self.session.log(f"compaction: pruned {pruned_imgs} older image attachment(s)")
      est_after_img = self.client.estimate_tokens(messages)
      self.client.set_prompt_tokens(messages, est_after_img)
      # Only stop early if pruning actually reclaimed meaningful headroom below threshold (H003).
      if (force and (not self.client.context_window or est_after_img <= threshold)) or (
          not force and est_after_img <= int(threshold * 0.85)
      ):
        return True
    deduped = _dedup_superseded_file_reads(messages, unread)
    if deduped:
      await self.session.log(
          f"compaction: deduplicated {deduped} superseded read_file output(s)"
      )
      est_after_dd = self.client.estimate_tokens(messages)
      self.client.set_prompt_tokens(messages, est_after_dd)
      if (force and (not self.client.context_window or est_after_dd <= threshold)) or (
          not force and est_after_dd <= int(threshold * 0.85)
      ):
        return True
    size = max(
        self.client.estimate_tokens(messages),
        self.client.prompt_tokens_for(messages) if force else 0,
    )
    # Preserve prefix caching: skip shallow in-place micro-trimming during normal
    # background compaction on conversations with >=14 messages and jump straight
    # to a single deep anchored compaction instead.
    if force or len(messages) < 14:
      target = tool_msgs if force else tool_msgs[: -self.config.keep_recent_results]
      for _, m in target:
        if force and self.client.context_window and size <= threshold:
          break
        content = m.get("content") or ""
        if len(content) > 600 and id(m) not in unread:
          size -= (len(content) - 400) // 4
          m["content"] = (
              content[:400]
              + "\n[... trimmed to save context; re-read if needed ...]"
          )
          cuts += 1
      if cuts:
        await self.session.log(f"compaction: trimmed {cuts} old tool outputs")
        self.client.set_prompt_tokens(messages, self.client.estimate_tokens(messages))
        if (
            not force
            or not self.client.context_window
            or self.client.prompt_tokens_for(messages) <= threshold
        ):
          return True

    # Token-budgeted verbatim tail (Paper 2 Pi/Gemini CLI Rec 7 / H010): keep at
    # least 6 messages AND up to min(24K, 25% of current est) verbatim tokens on
    # long conversations while leaving enough earlier turns (>=10) to summarize.
    cur_est = self.client.estimate_tokens(messages)
    tail_budget = min(24000, max(0, cur_est // 4))
    cut = max(2, len(messages) - 6)
    min_cut = max(10, len(messages) // 2)
    tail_toks = self.client.estimate_tokens(messages[cut:]) if cut < len(messages) else 0
    while cut > min_cut and tail_toks < tail_budget:
      cut -= 1
      tail_toks = self.client.estimate_tokens(messages[cut:])
    while cut > 2 and (
        messages[cut].get("role") == "tool"
        or (
            messages[cut].get("role") == "user"
            and messages[cut - 1].get("role") == "tool"
        )
    ):
      cut -= 1

    short_forced = False
    if cut < 10:
      if not force:
        return bool(cuts)
      has_large_unread = any(
          len(m.get("content") or "") > 2 * UNREAD_KEEP
          for m in self.client.unread_tool_messages(messages)
      )
      if has_large_unread:
        return bool(cuts)
      cut = len(messages) - 1
      while cut > 2 and (
          messages[cut].get("role") == "tool"
          or (
              messages[cut].get("role") == "user"
              and messages[cut - 1].get("role") == "tool"
          )
      ):
        cut -= 1
      short_forced = True

    dropped_slice = messages[2:cut] if cut > 2 else []
    already_single_compacted = (
        len(dropped_slice) == 1
        and str(dropped_slice[0].get("content") or "").startswith(
            "## Compacted Engineering State"
        )
    )
    if cut > 2 and dropped_slice and not already_single_compacted:
      before_est = self.client.estimate_tokens(messages)
      notes_text = ""
      if not short_forced:
        # Retry with tools=[] fallback if tool-bearing summary call fails (Paper 2 Mistral Vibe §9.5).
        for attempt_tools in (tools or [], []):
          try:
            notes_reply = await self.client.stream_once(
                messages[:cut]
                + [{"role": "user", "content": prompts.COMPACTION_SUMMARY_PROMPT}],
                tools=attempt_tools,
                tool_choice="none",
                reserve_sec=self.finish_margin,
                role="compaction",
            )
            # Pass messages=None to prevent temporary slice id() leak into _conv_tokens!
            await self.client.record_usage(notes_reply, None)
            if notes_reply.finish is not None:
              notes_text = visible_text(notes_reply.text)
            if notes_text:
              break
          except Exception as exc:  # pylint: disable=broad-exception-caught
            await self.session.log(f"compaction notes failed: {str(exc)[:180]}")
            if not attempt_tools:
              break

      if not notes_text:
        if not force:
          return bool(cuts)
        notes_text = (
            "(Earlier turns compacted deterministically to recover from context"
            " window overflow; rely on the preserved state below and re-read"
            " files on disk as needed.)"
        )
      anchor = self.state.render_compaction_anchor()
      compacted_content = (
          "## Compacted Engineering State (earlier turns summarized)\n\n"
          f"{notes_text}\n\n{anchor}"
      )
      candidate = (
          messages[:2]
          + [{"role": "user", "content": compacted_content}]
          + messages[cut:]
      )
      if force and self.client.estimate_tokens(candidate) >= before_est:
        # Ensure forced compaction strictly shrinks estimated prompt tokens.
        dropped_chars = sum(
            len(json.dumps({k: v for k, v in m.items() if k != "output_items"}))
            for m in dropped_slice
        )
        max_note_chars = max(300, dropped_chars // 2)
        if len(compacted_content) > max_note_chars:
          compacted_content = clip_text(compacted_content, max_note_chars)
          candidate = (
              messages[:2]
              + [{"role": "user", "content": compacted_content}]
              + messages[cut:]
          )
      if not force or self.client.estimate_tokens(candidate) < before_est:
        messages[:] = candidate
        await self.session.log(
            f"compaction: replaced {cut - 2} messages with anchored notes"
        )
        self.client.set_prompt_tokens(
            messages, self.client.estimate_tokens(messages)
        )
        return True

    if not force:
      return bool(cuts)

    # Final bounded emergency shrink for forced 400 overflow when no earlier
    # turns can be dropped. Pass 1 shrinks messages[2:] (reasoning_content,
    # oversized executed tool_call arguments, and large text) WITHOUT touching
    # the original task instruction messages[1]. Pass 2 shrinks messages[1]
    # ONLY as a last resort if Pass 1 made zero reduction.
    shrunk = False
    for m in messages[2:]:
      rsn = m.get("reasoning_content")
      if isinstance(rsn, str) and len(rsn) > 400:
        m["reasoning_content"] = clip_text(rsn, 200)
        shrunk = True
      if m.get("role") == "assistant" and _shrink_executed_tool_calls(m):
        shrunk = True
      content = m.get("content")
      if isinstance(content, str) and len(content) > 4000 and id(m) not in unread:
        m["content"] = clip_text(content, max(2000, len(content) // 2))
        shrunk = True
    if not shrunk and len(messages) > 1:
      content = messages[1].get("content")
      if isinstance(content, str) and len(content) > 4000:
        messages[1]["content"] = clip_text(content, max(2000, len(content) // 2))
        shrunk = True
    if shrunk:
      await self.session.log(
          "compaction: emergency shrink applied to oversized message content"
      )
      self.client.set_prompt_tokens(
          messages, self.client.estimate_tokens(messages)
      )
      return True
    return bool(cuts)

  async def _apply_factual_delivery_guard(
      self, summary: str, audit_report: dict[str, Any]
  ) -> str:
    """Appends an objective on-disk verification block so missing files are never misreported."""
    files = dict(audit_report.get("files") or {})
    # Also verify any container deliverable path explicitly claimed as written
    # in `summary` (catches hallucinated deliverables even without record_requirement).
    claimed_paths: list[str] = []
    if summary and not self.session.cancelled.is_set():
      claim_re = re.compile(
          r"(?:wrote|written|created|saved|delivered|exported|generated|produced)"
          r"[^.\n]{0,60}?(`?/(?:app|filesystem)/[A-Za-z0-9_./-]+[A-Za-z0-9_-]`?)",
          re.I,
      )
      for m in claim_re.finditer(summary):
        p = m.group(1).strip("`.,:;)'\"")
        if p and p not in files and p not in claimed_paths:
          claimed_paths.append(p)
      if claimed_paths:
        extra_rep, _ = await self.tools.run_audit(claimed_paths[:15], discover=False)
        for p, info in (extra_rep.get("files") or {}).items():
          files.setdefault(p, info)
    if not files:
      return summary or "Task completed."
    missing = [p for p, info in files.items() if not info.get("exists")]
    verified = [p for p, info in files.items() if info.get("exists")]
    if not missing:
      return summary or f"Verified deliverables on disk: {', '.join(verified)}."
    lines = [
        summary.strip(),
        "",
        "### Factual Deliverable Status (Verified On Disk)",
        f"- Verified present: {', '.join(verified) if verified else '(none)'}",
        f"- NOT present on disk (do not treat as delivered): {', '.join(missing)}",
    ]
    return "\n".join(lines).strip()
