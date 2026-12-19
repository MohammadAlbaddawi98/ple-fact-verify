"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import dataclasses
import os

VALID_MODES = ("single", "simple_review", "fact_verify")
VALID_EFFORTS = ("default", "low", "medium", "high", "max")


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
  raw = os.environ.get(name, "").strip()
  if not raw:
    return default
  try:
    value = int(raw)
  except ValueError:
    return default
  return max(minimum, min(maximum, value))


def _bool_env(name: str, default: bool) -> bool:
  raw = os.environ.get(name, "").strip().lower()
  if not raw:
    return default
  return raw in ("1", "true", "yes", "on")


@dataclasses.dataclass(frozen=True)
class Config:
  """Typed, bounded harness configuration."""

  model_name: str
  model_base_url: str
  model_api_key: str
  mode: str
  reasoning_effort: str
  max_output_tokens: int
  compact_at_tokens: int
  max_repair_rounds: int
  verify_min_budget_sec: int
  blind_spec_first: bool
  preflight_probe: bool
  discipline_experts: bool
  adaptive_effort: bool
  finish_margin_sec: int
  verify_reserve_share: float
  tool_result_chars: int
  direct_mcp_chars: int
  max_tools: int
  keep_recent_results: int
  loop_repeat_limit: int
  max_turns_per_phase: int
  log_level: str

  @classmethod
  def from_env(cls) -> "Config":
    model_name = os.environ.get("MODEL_NAME", "").strip()
    mode = os.environ.get("HARNESS_MODE", "fact_verify").strip().lower()
    if mode not in VALID_MODES:
      mode = "fact_verify"
    effort = os.environ.get("REASONING_EFFORT", "default").strip().lower()
    if effort not in VALID_EFFORTS:
      effort = "default"
    # Gemini 4 caps output tokens at 65,536 (docs/models.md).
    max_out_cap = 65536 if "gemini" in model_name.lower() else 128000
    max_output_tokens = _int_env("MAX_OUTPUT_TOKENS", 32000, 1024, max_out_cap)
    return cls(
        model_name=model_name,
        model_base_url=os.environ.get("MODEL_BASE_URL", "").strip(),
        model_api_key=os.environ.get("MODEL_API_KEY", "").strip() or "none",
        mode=mode,
        reasoning_effort=effort,
        max_output_tokens=max_output_tokens,
        compact_at_tokens=_int_env("COMPACT_AT_TOKENS", 220000, 16000, 900000),
        max_repair_rounds=_int_env("MAX_REPAIR_ROUNDS", 2, 0, 5),
        verify_min_budget_sec=_int_env("VERIFY_MIN_BUDGET_SEC", 900, 0, 7200),
        blind_spec_first=_bool_env("BLIND_SPEC_FIRST", True),
        preflight_probe=_bool_env("PREFLIGHT_PROBE", True),
        discipline_experts=_bool_env("DISCIPLINE_EXPERTS", True),
        adaptive_effort=_bool_env("ADAPTIVE_EFFORT", False),
        finish_margin_sec=_int_env("FINISH_MARGIN_SEC", 180, 15, 900),
        verify_reserve_share=0.22,
        tool_result_chars=_int_env("TOOL_RESULT_CHARS", 28000, 4000, 80000),
        direct_mcp_chars=40000,
        max_tools=128,
        keep_recent_results=12,
        loop_repeat_limit=_int_env("LOOP_REPEAT_LIMIT", 4, 2, 10),
        max_turns_per_phase=_int_env("MAX_TURNS_PER_PHASE", 120, 10, 500),
        log_level=os.environ.get("LOG_LEVEL", "info").strip().lower(),
    )

  @property
  def is_claude(self) -> bool:
    return "claude" in self.model_name.lower()

  @property
  def is_gemini(self) -> bool:
    return "gemini" in self.model_name.lower()

  @property
  def supports_reasoning_effort(self) -> bool:
    low = self.model_name.lower()
    return any(k in low for k in ("claude", "gemini", "glm", "gpt", "deepseek"))

  def effort_for_role(self, role: str) -> str | None:
    """Returns reasoning_effort value to send, or None to defer to gateway max."""
    if (
        self.adaptive_effort
        and self.supports_reasoning_effort
        and role in ("wrap_up", "blind_spec")
    ):
      return "medium"
    if self.reasoning_effort == "default":
      # Omitting reasoning_effort lets the evaluation gateway / kit model_proxy
      # inject each model's maximum (`high` on Gemini 4 & gpt-oss, `max` on
      # Claude Opus 5.5 & GLM 5.2; omitted for Gemma/Llama).
      return None
    # Gemini 4 refuses `max` on OpenAI-compatible routes; clamp to `high`.
    if self.is_gemini and self.reasoning_effort == "max":
      return "high"
    return self.reasoning_effort
