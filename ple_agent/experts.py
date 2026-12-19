"""Continuous discipline experts: semantic routing and deterministic engineering checks.

Provides zero-LLM-token, pure-stdlib domain verification reusable by both the
Solver and the Read-Only Blind Verifier inside a single-model harness. Expert
activation inspects only general engineering terminology in the user instruction
(and general file extensions in preflight output) — never task IDs, session IDs,
or benchmark fingerprints.
"""

from __future__ import annotations

import math
import re
from typing import Any

# Ordered deterministically; general domain keywords only.
_EXPERT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "mechanical",
        re.compile(
            r"\b(?:heat\s+rejection|cooling|chiller|hvac|condenser|flow\s+rate|"
            r"mass\s+flow|volumetric\s+flow|gpm|l/s|cfm|pipe\s+velocity|"
            r"duct\s+velocity|pump\s+head|npsh|pressure\s+drop|cfd|les\s+mesh|"
            r"fire\s+(?:test|solve|suppression|simulation|validation|sprinkler)|"
            r"thermal|life[- ]?cycle\s+cost|btu/h|btuh|hydronic|flush(?:ing)?|"
            r"ahu|fan|compressor|boiler|refrigerant|enthalpy|psychrometric)\b",
            re.I,
        ),
    ),
    (
        "electrical",
        re.compile(
            r"\b(?:voltage(?:\s+drop)?|ampacity|3[- ]?phase|three[- ]?phase|"
            r"single[- ]?phase|1[- ]?phase|feeder|cable\s+sizing|conductor|"
            r"nec\b|ieee\b|panel\s+schedule|breaker|switchgear|transformer|"
            r"power\s+factor|short[- ]?circuit|arc\s+flash|solar|"
            r"interconnection|witness\s+test|energization|backfeed|"
            r"division\s+26|conduit|busway|kw\b|kva\b|mva\b|kvar\b|mw\b|"
            r"device\s+takeoff|receptacle|lighting|ups\b|pdu\b)\b",
            re.I,
        ),
    ),
    (
        "structural",
        re.compile(
            r"\b(?:diaphragm|shear\s+(?:wall|flow|transfer|capacity|design)|"
            r"seismic|wind\s+load|asce\s*7|beam|column|slab|roof\s+deck|"
            r"equilibrium|moment\s+(?:capacity|demand)|chord\s+force|"
            r"collector|drag\s+strut|dcr\b|drift|eor\b|structural\s+markup|"
            r"deflection|aisc|aci\s*318|steel\s+deck|fastener|rebar|truss|"
            r"lateral\s+force|base\s+shear|overturning)\b",
            re.I,
        ),
    ),
    (
        "civil",
        re.compile(
            r"\b(?:datum|navd\s*88|ngvd\s*29|grading|earthwork|cut\s*/\s*fill|"
            r"geotech(?:nical)?|footing|bearing\s+capacity|settlement|"
            r"compaction|proctor|shoring|excavation|spillway|drainage|"
            r"hydrology|stormwater|site\s+model|constructability|"
            r"engineer'?s\s+estimate|landscape|invert\s+elevation|"
            r"groundwater|water\s+table|soil\s+strata|culvert|weir|retaining\s+wall)\b",
            re.I,
        ),
    ),
    (
        "cad_bim",
        re.compile(
            r"(?:\.ifc\b|\.dxf\b|\.stp\b|\.step\b|"
            r"\b(?:3d\s+routing|bim\b|clash(?:\s+detection)?|clearance|"
            r"coordinate\s+origin|fitting|elevation\s+routing|pipe\s+route|"
            r"duct\s+route|ifc(?:pipe|duct|beam|slab|wall|building)|"
            r"modelspace|spatial\s+coordination|obstacle)\b)",
            re.I,
        ),
    ),
    (
        "review_mcp",
        re.compile(
            r"\b(?:disposition|review\s+memo|addendum|revision|supersede[sd]?|"
            r"chronology|mcp\b|work\s+package|submittal|rfi\b|approval|permit|"
            r"resubmittal|plan\s+check|acceptance\s+record|pre[- ]?application|"
            r"permission\s+to\s+operate|pto\b|supplemental\s+review|"
            r"comment\s+log|notice\s+to\s+proceed)\b",
            re.I,
        ),
    ),
)

_SOLVER_TIPS: dict[str, str] = {
    "mechanical": (
        "- Mechanical: verify mass/energy balances, explicit SI/IP units, "
        "velocity/head/envelope limits, and LCC assumptions with "
        "`engineering_check(mechanical_hydronics|units_convert)`."
    ),
    "electrical": (
        "- Electrical: check 3-phase sqrt(3) vs 1-phase conventions, "
        "continuous 1.25x & derating factors, voltage drop %, and independent "
        "schedule sums via `engineering_check(electrical_feeder)`."
    ),
    "structural": (
        "- Structural: verify static equilibrium (sum F=0, sum M=0), load "
        "paths, unit shear V/L, and DCR <= 1.0 (exact and rounded) via "
        "`engineering_check(structural_equilibrium)`."
    ),
    "civil": (
        "- Civil/Geotech: verify datum offset signs (NAVD88 vs local), relative "
        "depths, groundwater clearance, bearing FS, settlement, and compaction "
        "via `engineering_check(civil_datum_geotech)`."
    ),
    "cad_bim": (
        "- CAD/BIM: verify 3D clearances, endpoint continuity, object types, "
        "and transforms on reopened IFC/DXF via "
        "`engineering_check(cad_clearance_continuity)`."
    ),
    "review_mcp": (
        "- Review/MCP: build evidence chronology, check governing revision "
        "authority (issued/addendum vs draft), identify decision-flipping "
        "facts, and verify requested MCP state changes without duplicates."
    ),
}

_VERIFIER_TIPS: dict[str, str] = {
    "mechanical": (
        "- Mechanical: independently recompute Q = m_dot*cp*dT, volumetric "
        "flow, velocity limits, and margins <5% post-rounding via "
        "`engineering_check(mechanical_hydronics|units_convert)`."
    ),
    "electrical": (
        "- Electrical: independently verify sqrt(3) 3-phase current, derated "
        "ampacity, VD%, and schedule sums (check <5% margins) via "
        "`engineering_check(electrical_feeder)`."
    ),
    "structural": (
        "- Structural: verify sum F=0, sum M=0, diaphragm unit shear, and "
        "exact/rounded DCR <= limit (flag <5% margins) via "
        "`engineering_check(structural_equilibrium)`."
    ),
    "civil": (
        "- Civil/Geotech: check datum shift signs, relative elevation "
        "invariance, GW clearance, FS, settlement, and compaction via "
        "`engineering_check(civil_datum_geotech)`."
    ),
    "cad_bim": (
        "- CAD/BIM: reopen serialized IFC/DXF and verify clearances, clashes, "
        "and segment endpoint continuity via "
        "`engineering_check(cad_clearance_continuity)`."
    ),
    "review_mcp": (
        "- Review/MCP: verify chronology, supersession authority, exact cited "
        "source locators, and confirm no unheld credentials/approvals are claimed."
    ),
}

_MAX_GUIDANCE_CHARS = 1400
_BORDERLINE_MARGIN_PCT = 5.0

# Unit conversion tables: normalized_unit -> (dimension, factor_to_si_base)
_UNIT_ALIASES: dict[str, str] = {
    "w": "w",
    "watt": "w",
    "watts": "w",
    "kw": "kw",
    "mw": "mw",
    "btu/h": "btu/h",
    "btu/hr": "btu/h",
    "btuh": "btu/h",
    "ton": "ton",
    "tons": "ton",
    "rt": "ton",
    "hp": "hp",
    "m3/s": "m3/s",
    "m^3/s": "m3/s",
    "cms": "m3/s",
    "l/s": "l/s",
    "lps": "l/s",
    "gpm": "gpm",
    "usgpm": "gpm",
    "cfm": "cfm",
    "m": "m",
    "mm": "mm",
    "cm": "cm",
    "ft": "ft",
    "in": "in",
    "inch": "in",
    "inches": "in",
    "pa": "pa",
    "kpa": "kpa",
    "mpa": "mpa",
    "bar": "bar",
    "psi": "psi",
    "ksi": "ksi",
    "psf": "psf",
    "ksf": "ksf",
    "ft_h2o": "ft_h2o",
    "fth2o": "ft_h2o",
    "ft-h2o": "ft_h2o",
    "m/s": "m/s",
    "ft/s": "ft/s",
    "fps": "ft/s",
    "fpm": "fpm",
    "n": "n",
    "kn": "kn",
    "lbf": "lbf",
    "lb": "lbf",
    "kip": "kip",
    "kips": "kip",
    "k": "k",
    "degk": "k",
    "c": "c",
    "degc": "c",
    "f": "f",
    "degf": "f",
    "r": "r",
    "degr": "r",
    "n*m": "n*m",
    "n-m": "n*m",
    "nm": "n*m",
    "kn*m": "kn*m",
    "kn-m": "kn*m",
    "knm": "kn*m",
    "ft*lb": "ft*lb",
    "lb*ft": "ft*lb",
    "ft-lb": "ft*lb",
    "lb-ft": "ft*lb",
    "ft*lbf": "ft*lb",
    "lbf*ft": "ft*lb",
    "kip*ft": "kip*ft",
    "ft*kip": "kip*ft",
    "kip-ft": "kip*ft",
    "ft-kip": "kip*ft",
}

_UNIT_TABLE: dict[str, tuple[str, float]] = {
    # Power (base: W)
    "w": ("power", 1.0),
    "kw": ("power", 1e3),
    "mw": ("power", 1e6),
    "btu/h": ("power", 0.2930710701722222),
    "ton": ("power", 3516.852842066667),
    "hp": ("power", 745.6998715822702),
    # Flow (base: m3/s)
    "m3/s": ("flow", 1.0),
    "l/s": ("flow", 1e-3),
    "gpm": ("flow", 6.30901964e-5),
    "cfm": ("flow", 4.719474432e-4),
    # Length (base: m)
    "m": ("length", 1.0),
    "mm": ("length", 1e-3),
    "cm": ("length", 1e-2),
    "ft": ("length", 0.3048),
    "in": ("length", 0.0254),
    # Pressure & Stress (base: Pa)
    "pa": ("pressure_stress", 1.0),
    "kpa": ("pressure_stress", 1e3),
    "mpa": ("pressure_stress", 1e6),
    "bar": ("pressure_stress", 1e5),
    "psi": ("pressure_stress", 6894.757293168),
    "ksi": ("pressure_stress", 6894757.293168),
    "psf": ("pressure_stress", 47.8802589803),
    "ksf": ("pressure_stress", 47880.2589803),
    "ft_h2o": ("pressure_stress", 2989.06692),
    # Velocity (base: m/s)
    "m/s": ("velocity", 1.0),
    "ft/s": ("velocity", 0.3048),
    "fpm": ("velocity", 0.00508),
    # Force (base: N)
    "n": ("force", 1.0),
    "kn": ("force", 1e3),
    "lbf": ("force", 4.4482216152605),
    "kip": ("force", 4448.2216152605),
    # Temperature delta (base: K)
    "k": ("temp_delta", 1.0),
    "c": ("temp_delta", 1.0),
    "f": ("temp_delta", 5.0 / 9.0),
    "r": ("temp_delta", 5.0 / 9.0),
    # Moment (base: N*m)
    "n*m": ("moment", 1.0),
    "kn*m": ("moment", 1e3),
    "ft*lb": ("moment", 1.3558179483314),
    "kip*ft": ("moment", 1355.8179483314),
}


def detect_active_experts(
    instruction: str, preflight_summary: str = ""
) -> list[str]:
  """Routes general engineering terminology to active discipline expert lenses."""
  combined = f"{instruction or ''}"
  if preflight_summary:
    # Inspect only general file extension tokens in preflight summary.
    exts = re.findall(r"\.(?:ifc|dxf|stp|step)\b", preflight_summary, re.I)
    if exts:
      combined += " " + " ".join(exts)
  active: list[str] = []
  for name, pattern in _EXPERT_PATTERNS:
    if pattern.search(combined):
      active.append(name)
  return active or ["general"]


def render_expert_guidance(active_experts: list[str], role: str) -> str:
  """Formats concise active-expert addendum (<= 1,400 chars) for solver or verifier."""
  filtered = [e for e in active_experts if e != "general"]
  if not filtered:
    return ""
  tips_map = _SOLVER_TIPS if role == "solver" else _VERIFIER_TIPS
  header = (
      "\n\n### Active Discipline Expert Checks ("
      + ", ".join(filtered)
      + ")\n"
  )
  lines: list[str] = []
  total_len = len(header)
  for name in filtered:
    tip = tips_map.get(name)
    if not tip:
      continue
    extra = len(tip) + (1 if lines else 0)
    if total_len + extra > _MAX_GUIDANCE_CHARS:
      break
    lines.append(tip)
    total_len += extra
  if not lines:
    return ""
  return header + "\n".join(lines)


def _norm_unit(unit: str) -> str:
  raw = (unit or "").strip().lower().replace("°", "").replace("·", "*").replace(" ", "")
  raw = raw.replace("³/s", "3/s")
  return _UNIT_ALIASES.get(raw, raw)


def _to_float(val: Any, name: str) -> float:
  if isinstance(val, bool) or val is None:
    raise ValueError(f"parameter '{name}' must be a finite number")
  out = float(val)
  if not math.isfinite(out):
    raise ValueError(f"parameter '{name}' must be finite (got {val!r})")
  return out


def _result(
    check_type: str,
    *,
    metrics: dict[str, Any] | None = None,
    margins: dict[str, Any] | None = None,
    violations: list[str] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
  viol = list(violations or [])
  return {
      "ok": len(viol) == 0,
      "check_type": check_type,
      "metrics": metrics or {},
      "margins": margins or {},
      "hard_gate_violations": viol,
      "warnings": list(warnings or []),
  }


def _convert_units_raw(value: float, from_unit: str, to_unit: str) -> tuple[float, str]:
  fn = _norm_unit(from_unit)
  tn = _norm_unit(to_unit)
  if fn not in _UNIT_TABLE:
    raise ValueError(f"unsupported from_unit '{from_unit}'")
  if tn not in _UNIT_TABLE:
    raise ValueError(f"unsupported to_unit '{to_unit}'")
  dim_f, fac_f = _UNIT_TABLE[fn]
  dim_t, fac_t = _UNIT_TABLE[tn]
  if dim_f != dim_t:
    raise ValueError(
        f"incompatible dimensions: '{from_unit}' ({dim_f}) vs '{to_unit}' ({dim_t})"
    )
  return value * fac_f / fac_t, dim_f


def _check_units_convert(params: dict[str, Any]) -> dict[str, Any]:
  value = _to_float(params.get("value"), "value")
  from_unit = str(params.get("from_unit") or "")
  to_unit = str(params.get("to_unit") or "")
  converted, dimension = _convert_units_raw(value, from_unit, to_unit)
  return _result(
      "units_convert",
      metrics={
          "input_value": value,
          "from_unit": _norm_unit(from_unit),
          "to_unit": _norm_unit(to_unit),
          "dimension": dimension,
          "converted_value": round(converted, 8),
      },
  )


def _check_upper_limit(
    label: str,
    exact: float,
    limit: float,
    round_digits: int,
    margins: dict[str, Any],
    violations: list[str],
    warnings: list[str],
    unit: str = "",
) -> None:
  rounded = round(exact, round_digits)
  margin_pct = ((limit - exact) / limit) * 100.0 if limit > 0 else 0.0
  margins[f"{label}_margin_pct"] = round(margin_pct, 3)
  u = f" {unit}" if unit else ""
  if exact > limit or rounded > limit:
    violations.append(
        f"HARD_GATE_{label.upper()}_EXCEEDED:exact={exact:.4f}{u} "
        f"rounded={rounded:.{round_digits}f}{u} limit={limit:.{round_digits}f}{u}"
    )
  elif 0.0 <= margin_pct < _BORDERLINE_MARGIN_PCT:
    warnings.append(
        f"BORDERLINE_MARGIN:{label} margin={margin_pct:.2f}% "
        f"(exact={exact:.4f}{u} vs limit={limit:.{round_digits}f}{u})"
    )


def _check_lower_limit(
    label: str,
    exact: float,
    limit: float,
    round_digits: int,
    margins: dict[str, Any],
    violations: list[str],
    warnings: list[str],
    unit: str = "",
) -> None:
  rounded = round(exact, round_digits)
  denom = abs(limit) if abs(limit) > 1e-9 else 1.0
  margin_pct = ((exact - limit) / denom) * 100.0
  margins[f"{label}_margin_pct"] = round(margin_pct, 3)
  u = f" {unit}" if unit else ""
  if exact < limit or rounded < limit:
    violations.append(
        f"HARD_GATE_{label.upper()}_BELOW_MIN:exact={exact:.4f}{u} "
        f"rounded={rounded:.{round_digits}f}{u} min={limit:.{round_digits}f}{u}"
    )
  elif 0.0 <= margin_pct < _BORDERLINE_MARGIN_PCT:
    warnings.append(
        f"BORDERLINE_MARGIN:{label} margin={margin_pct:.2f}% "
        f"(exact={exact:.4f}{u} vs min={limit:.{round_digits}f}{u})"
    )


def _check_mechanical_hydronics(params: dict[str, Any]) -> dict[str, Any]:
  if params.get("heat_load_kw") is not None:
    q_kw = _to_float(params["heat_load_kw"], "heat_load_kw")
  elif params.get("heat_load") is not None:
    q_raw = _to_float(params["heat_load"], "heat_load")
    q_unit = str(params.get("heat_load_unit") or "kW")
    q_kw, _ = _convert_units_raw(q_raw, q_unit, "kW")
  else:
    raise ValueError("requires 'heat_load_kw' or 'heat_load' (+ optional 'heat_load_unit')")
  if q_kw < 0:
    raise ValueError("heat load must be non-negative")

  if params.get("dt_c") is not None:
    dt_c = _to_float(params["dt_c"], "dt_c")
  elif params.get("dt_f") is not None:
    dt_c, _ = _convert_units_raw(_to_float(params["dt_f"], "dt_f"), "F", "C")
  else:
    raise ValueError("requires 'dt_c' or 'dt_f'")
  if dt_c <= 0:
    raise ValueError("temperature differential dt must be > 0")

  if params.get("pipe_id_m") is not None:
    pipe_d_m = _to_float(params["pipe_id_m"], "pipe_id_m")
  elif params.get("pipe_id_mm") is not None:
    pipe_d_m = _to_float(params["pipe_id_mm"], "pipe_id_mm") * 1e-3
  elif params.get("pipe_id_in") is not None:
    pipe_d_m = _to_float(params["pipe_id_in"], "pipe_id_in") * 0.0254
  else:
    raise ValueError("requires 'pipe_id_m', 'pipe_id_mm', or 'pipe_id_in'")
  if pipe_d_m <= 0:
    raise ValueError("pipe inner diameter must be > 0")

  cp = _to_float(params.get("cp_kj_kg_k", 4.184), "cp_kj_kg_k")
  rho = _to_float(params.get("rho_kg_m3", 997.0), "rho_kg_m3")
  if cp <= 0 or rho <= 0:
    raise ValueError("cp_kj_kg_k and rho_kg_m3 must be > 0")
  round_digits = int(params.get("round_digits", 2))
  rel_tol = _to_float(params.get("rel_tol", 0.015), "rel_tol")
  if rel_tol < 0:
    raise ValueError("rel_tol must be >= 0")

  mass_flow_kg_s = q_kw / (cp * dt_c)
  vol_flow_m3_s = mass_flow_kg_s / rho
  area_m2 = math.pi * (pipe_d_m / 2.0) ** 2
  velocity_m_s = vol_flow_m3_s / area_m2
  gpm, _ = _convert_units_raw(vol_flow_m3_s, "m3/s", "GPM")

  metrics: dict[str, Any] = {
      "heat_load_kw": round(q_kw, 4),
      "dt_c": round(dt_c, 4),
      "pipe_id_m": round(pipe_d_m, 5),
      "mass_flow_kg_s": round(mass_flow_kg_s, 4),
      "vol_flow_m3_s": round(vol_flow_m3_s, 6),
      "vol_flow_gpm": round(gpm, 3),
      "velocity_m_s": round(velocity_m_s, 4),
  }
  margins: dict[str, Any] = {}
  violations: list[str] = []
  warnings: list[str] = []

  if params.get("reported_mass_flow_kg_s") is not None:
    rep_m = _to_float(params["reported_mass_flow_kg_s"], "reported_mass_flow_kg_s")
    rel_err = abs(rep_m - mass_flow_kg_s) / max(abs(mass_flow_kg_s), 1e-9)
    metrics["mass_flow_rel_err"] = round(rel_err, 6)
    if rel_err > rel_tol:
      violations.append(
          f"MASS_FLOW_MISMATCH:reported={rep_m:.4f}kg/s "
          f"expected={mass_flow_kg_s:.4f}kg/s rel_err={rel_err:.4%}"
      )

  if params.get("reported_velocity_m_s") is not None:
    rep_v = _to_float(params["reported_velocity_m_s"], "reported_velocity_m_s")
    rel_err = abs(rep_v - velocity_m_s) / max(abs(velocity_m_s), 1e-9)
    metrics["velocity_rel_err"] = round(rel_err, 6)
    if rel_err > rel_tol:
      violations.append(
          f"VELOCITY_MISMATCH:reported={rep_v:.4f}m/s "
          f"expected={velocity_m_s:.4f}m/s rel_err={rel_err:.4%}"
      )

  if params.get("max_velocity_m_s") is not None:
    v_lim = _to_float(params["max_velocity_m_s"], "max_velocity_m_s")
    _check_upper_limit(
        "velocity", velocity_m_s, v_lim, round_digits, margins, violations, warnings, "m/s"
    )

  return _result(
      "mechanical_hydronics",
      metrics=metrics,
      margins=margins,
      violations=violations,
      warnings=warnings,
  )


def _check_electrical_feeder(params: dict[str, Any]) -> dict[str, Any]:
  phases = int(params.get("phases", 3))
  if phases not in (1, 3):
    raise ValueError("phases must be 1 or 3")
  voltage_v = _to_float(params.get("voltage_v"), "voltage_v")
  if voltage_v <= 0:
    raise ValueError("voltage_v must be > 0")
  pf = _to_float(params.get("power_factor", 0.9), "power_factor")
  if not (0.0 < pf <= 1.0):
    raise ValueError("power_factor must be in (0, 1]")
  cont_factor = _to_float(params.get("continuous_factor", 1.25), "continuous_factor")
  parallel_sets = int(params.get("parallel_sets", 1))
  if parallel_sets < 1:
    raise ValueError("parallel_sets must be >= 1")
  round_digits = int(params.get("round_digits", 2))
  rel_tol = _to_float(params.get("rel_tol", 0.015), "rel_tol")
  if rel_tol < 0:
    raise ValueError("rel_tol must be >= 0")

  if params.get("load_kw") is not None:
    load_kw = _to_float(params["load_kw"], "load_kw")
    if phases == 3:
      current_a = (load_kw * 1000.0) / (math.sqrt(3.0) * voltage_v * pf)
    else:
      current_a = (load_kw * 1000.0) / (voltage_v * pf)
  elif params.get("load_kva") is not None:
    load_kva = _to_float(params["load_kva"], "load_kva")
    if phases == 3:
      current_a = (load_kva * 1000.0) / (math.sqrt(3.0) * voltage_v)
    else:
      current_a = (load_kva * 1000.0) / voltage_v
    load_kw = load_kva * pf
  elif params.get("current_a") is not None:
    current_a = _to_float(params["current_a"], "current_a")
    if phases == 3:
      load_kw = math.sqrt(3.0) * voltage_v * current_a * pf / 1000.0
    else:
      load_kw = voltage_v * current_a * pf / 1000.0
  else:
    raise ValueError("requires 'load_kw', 'load_kva', or 'current_a'")

  design_current_a = current_a * cont_factor
  metrics: dict[str, Any] = {
      "phases": phases,
      "voltage_v": voltage_v,
      "load_kw": round(load_kw, 4),
      "current_a": round(current_a, 4),
      "design_current_a": round(design_current_a, 4),
  }
  margins: dict[str, Any] = {}
  violations: list[str] = []
  warnings: list[str] = []

  if params.get("reported_current_a") is not None:
    rep_i = _to_float(params["reported_current_a"], "reported_current_a")
    rel_err = abs(rep_i - current_a) / max(abs(current_a), 1e-9)
    metrics["current_rel_err"] = round(rel_err, 6)
    if rel_err > rel_tol:
      violations.append(
          f"CURRENT_MISMATCH:reported={rep_i:.3f}A "
          f"expected={current_a:.3f}A rel_err={rel_err:.4%}"
      )

  if params.get("base_ampacity_a") is not None:
    base_amp = _to_float(params["base_ampacity_a"], "base_ampacity_a")
    t_derate = _to_float(params.get("temp_derate", 1.0), "temp_derate")
    b_derate = _to_float(params.get("bundling_derate", 1.0), "bundling_derate")
    eff_amp = base_amp * t_derate * b_derate * parallel_sets
    metrics["effective_ampacity_a"] = round(eff_amp, 4)
    _check_upper_limit(
        "design_current",
        design_current_a,
        eff_amp,
        round_digits,
        margins,
        violations,
        warnings,
        "A",
    )

  has_length = params.get("length_m") is not None or params.get("length_ft") is not None
  has_r = params.get("r_ohm_per_km") is not None or params.get("r_ohm_per_kft") is not None
  if has_length and has_r:
    if params.get("length_m") is not None:
      length_km = _to_float(params["length_m"], "length_m") / 1000.0
    else:
      length_km = _to_float(params["length_ft"], "length_ft") * 0.3048 / 1000.0

    if params.get("r_ohm_per_km") is not None:
      r_km = _to_float(params["r_ohm_per_km"], "r_ohm_per_km")
    else:
      r_km = _to_float(params["r_ohm_per_kft"], "r_ohm_per_kft") / 0.3048

    if params.get("x_ohm_per_km") is not None:
      x_km = _to_float(params["x_ohm_per_km"], "x_ohm_per_km")
    elif params.get("x_ohm_per_kft") is not None:
      x_km = _to_float(params["x_ohm_per_kft"], "x_ohm_per_kft") / 0.3048
    else:
      x_km = 0.0

    sin_phi = math.sqrt(max(0.0, 1.0 - pf * pf))
    phase_mult = math.sqrt(3.0) if phases == 3 else 2.0
    vd_v = phase_mult * (current_a / parallel_sets) * length_km * (r_km * pf + x_km * sin_phi)
    vd_pct = (vd_v / voltage_v) * 100.0
    metrics["vd_v"] = round(vd_v, 4)
    metrics["vd_pct"] = round(vd_pct, 4)

    if params.get("reported_vd_pct") is not None:
      rep_vd = _to_float(params["reported_vd_pct"], "reported_vd_pct")
      rel_err = abs(rep_vd - vd_pct) / max(abs(vd_pct), 1e-9)
      metrics["vd_pct_rel_err"] = round(rel_err, 6)
      if rel_err > rel_tol:
        violations.append(
            f"VOLTAGE_DROP_MISMATCH:reported={rep_vd:.3f}% "
            f"expected={vd_pct:.3f}% rel_err={rel_err:.4%}"
        )

    max_vd_pct = _to_float(params.get("max_vd_pct", 3.0), "max_vd_pct")
    _check_upper_limit(
        "voltage_drop_pct", vd_pct, max_vd_pct, round_digits, margins, violations, warnings, "%"
    )

  branch_loads = params.get("branch_loads_kw")
  if isinstance(branch_loads, list) and params.get("reported_total_kw") is not None:
    exact_total = sum(_to_float(v, "branch_loads_kw[]") for v in branch_loads)
    rep_total = _to_float(params["reported_total_kw"], "reported_total_kw")
    metrics["schedule_sum_kw"] = round(exact_total, 4)
    metrics["reported_total_kw"] = round(rep_total, 4)
    tol = max(1e-3, abs(exact_total) * rel_tol)
    if abs(rep_total - exact_total) > tol:
      violations.append(
          f"SCHEDULE_SUM_MISMATCH:reported={rep_total:.3f}kW "
          f"expected={exact_total:.3f}kW"
      )

  return _result(
      "electrical_feeder",
      metrics=metrics,
      margins=margins,
      violations=violations,
      warnings=warnings,
  )


def _check_structural_equilibrium(params: dict[str, Any]) -> dict[str, Any]:
  eq_tol = _to_float(params.get("eq_tol", 1e-3), "eq_tol")
  round_digits = int(params.get("round_digits", 3))
  metrics: dict[str, Any] = {}
  margins: dict[str, Any] = {}
  violations: list[str] = []
  warnings: list[str] = []

  forces = params.get("forces_kn")
  if isinstance(forces, list) and forces:
    sum_f = [0.0, 0.0, 0.0]
    for fvec in forces:
      if not isinstance(fvec, (list, tuple)) or len(fvec) not in (2, 3):
        raise ValueError("each entry in 'forces_kn' must be [fx, fy] or [fx, fy, fz]")
      for idx in range(len(fvec)):
        sum_f[idx] += _to_float(fvec[idx], f"forces_kn[][{idx}]")
    metrics["force_residual_kn"] = [round(v, 6) for v in sum_f]
    for axis, val in zip(("Fx", "Fy", "Fz"), sum_f):
      if abs(val) > eq_tol:
        violations.append(f"EQUILIBRIUM_FORCE_UNBALANCED:{axis}={val:.5f}kN tol={eq_tol}")

  moments = params.get("moments_kn_m")
  if isinstance(moments, list) and moments:
    if isinstance(moments[0], (list, tuple)):
      sum_m = [0.0, 0.0, 0.0]
      for mvec in moments:
        if not isinstance(mvec, (list, tuple)) or len(mvec) not in (2, 3):
          raise ValueError("vector entries in 'moments_kn_m' must have length 2 or 3")
        for idx in range(len(mvec)):
          sum_m[idx] += _to_float(mvec[idx], f"moments_kn_m[][{idx}]")
      metrics["moment_residual_kn_m"] = [round(v, 6) for v in sum_m]
      for axis, val in zip(("Mx", "My", "Mz"), sum_m):
        if abs(val) > eq_tol:
          violations.append(f"EQUILIBRIUM_MOMENT_UNBALANCED:{axis}={val:.5f}kN-m tol={eq_tol}")
    else:
      sum_ms = sum(_to_float(v, "moments_kn_m[]") for v in moments)
      metrics["moment_residual_kn_m"] = round(sum_ms, 6)
      if abs(sum_ms) > eq_tol:
        violations.append(f"EQUILIBRIUM_MOMENT_UNBALANCED:M={sum_ms:.5f}kN-m tol={eq_tol}")

  if params.get("diaphragm_shear_kn") is not None and params.get("diaphragm_length_m") is not None:
    shear_v = _to_float(params["diaphragm_shear_kn"], "diaphragm_shear_kn")
    length_m = _to_float(params["diaphragm_length_m"], "diaphragm_length_m")
    if length_m <= 0:
      raise ValueError("diaphragm_length_m must be > 0")
    unit_shear = shear_v / length_m
    metrics["unit_shear_kn_m"] = round(unit_shear, 4)
    if params.get("unit_shear_capacity_kn_m") is not None:
      cap = _to_float(params["unit_shear_capacity_kn_m"], "unit_shear_capacity_kn_m")
      _check_upper_limit(
          "unit_shear", unit_shear, cap, round_digits, margins, violations, warnings, "kN/m"
      )

  if params.get("demand") is not None and params.get("capacity") is not None:
    demand = _to_float(params["demand"], "demand")
    capacity = _to_float(params["capacity"], "capacity")
    if capacity <= 0:
      raise ValueError("capacity must be > 0")
    dcr = demand / capacity
    max_dcr = _to_float(params.get("max_dcr", 1.0), "max_dcr")
    metrics["dcr"] = round(dcr, 5)
    _check_upper_limit("dcr", dcr, max_dcr, round_digits, margins, violations, warnings)

  return _result(
      "structural_equilibrium",
      metrics=metrics,
      margins=margins,
      violations=violations,
      warnings=warnings,
  )


def _check_civil_datum_geotech(params: dict[str, Any]) -> dict[str, Any]:
  abs_tol = _to_float(params.get("abs_tol", 1e-3), "abs_tol")
  round_digits = int(params.get("round_digits", 2))
  metrics: dict[str, Any] = {}
  margins: dict[str, Any] = {}
  violations: list[str] = []
  warnings: list[str] = []

  local_map = params.get("local_elevations_m")
  rep_map = params.get("reported_datum_elevations_m")
  if (
      params.get("datum_offset_m") is not None
      and isinstance(local_map, dict)
      and isinstance(rep_map, dict)
  ):
    offset = _to_float(params["datum_offset_m"], "datum_offset_m")
    checked: dict[str, float] = {}
    for label, z_loc_raw in local_map.items():
      if label not in rep_map:
        continue
      z_loc = _to_float(z_loc_raw, f"local_elevations_m[{label}]")
      z_rep = _to_float(rep_map[label], f"reported_datum_elevations_m[{label}]")
      z_exp = z_loc + offset
      err = z_rep - z_exp
      checked[label] = round(err, 5)
      if abs(err) > abs_tol:
        violations.append(
            f"DATUM_SHIFT_MISMATCH:{label} reported={z_rep:.4f}m "
            f"expected={z_exp:.4f}m (local={z_loc:.4f}m + offset={offset:.4f}m)"
        )
    metrics["datum_errors_m"] = checked

    shared = [k for k in local_map if k in rep_map]
    if len(shared) >= 2:
      k0 = shared[0]
      rel_diffs_ok = True
      for k in shared[1:]:
        d_loc = _to_float(local_map[k], k) - _to_float(local_map[k0], k0)
        d_rep = _to_float(rep_map[k], k) - _to_float(rep_map[k0], k0)
        if abs(d_rep - d_loc) > abs_tol:
          rel_diffs_ok = False
      metrics["relative_elevations_invariant"] = rel_diffs_ok

  if params.get("footing_invert_m") is not None and params.get("groundwater_elev_m") is not None:
    inv = _to_float(params["footing_invert_m"], "footing_invert_m")
    gw = _to_float(params["groundwater_elev_m"], "groundwater_elev_m")
    clr = inv - gw
    min_clr = _to_float(params.get("min_gw_clearance_m", 0.0), "min_gw_clearance_m")
    metrics["gw_clearance_m"] = round(clr, 4)
    _check_lower_limit(
        "gw_clearance", clr, min_clr, round_digits, margins, violations, warnings, "m"
    )

  if params.get("q_applied_kpa") is not None and params.get("q_ult_kpa") is not None:
    q_app = _to_float(params["q_applied_kpa"], "q_applied_kpa")
    q_ult = _to_float(params["q_ult_kpa"], "q_ult_kpa")
    if q_app <= 0:
      raise ValueError("q_applied_kpa must be > 0")
    fs = q_ult / q_app
    min_fs = _to_float(params.get("min_fs", 3.0), "min_fs")
    metrics["bearing_fs"] = round(fs, 4)
    _check_lower_limit("bearing_fs", fs, min_fs, round_digits, margins, violations, warnings)

  if params.get("settlement_mm") is not None and params.get("max_settlement_mm") is not None:
    sett = _to_float(params["settlement_mm"], "settlement_mm")
    max_sett = _to_float(params["max_settlement_mm"], "max_settlement_mm")
    metrics["settlement_mm"] = round(sett, 4)
    _check_upper_limit(
        "settlement", sett, max_sett, round_digits, margins, violations, warnings, "mm"
    )

  if params.get("compaction_pct") is not None and params.get("min_compaction_pct") is not None:
    comp = _to_float(params["compaction_pct"], "compaction_pct")
    min_comp = _to_float(params["min_compaction_pct"], "min_compaction_pct")
    metrics["compaction_pct"] = round(comp, 4)
    _check_lower_limit(
        "compaction", comp, min_comp, round_digits, margins, violations, warnings, "%"
    )

  return _result(
      "civil_datum_geotech",
      metrics=metrics,
      margins=margins,
      violations=violations,
      warnings=warnings,
  )


def _point_aabb_dist_sq(
    p: tuple[float, float, float],
    bmin: tuple[float, float, float],
    bmax: tuple[float, float, float],
) -> float:
  dx = max(bmin[0] - p[0], 0.0, p[0] - bmax[0])
  dy = max(bmin[1] - p[1], 0.0, p[1] - bmax[1])
  dz = max(bmin[2] - p[2], 0.0, p[2] - bmax[2])
  return dx * dx + dy * dy + dz * dz


def _exact_segment_aabb_distance(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    bmin: tuple[float, float, float],
    bmax: tuple[float, float, float],
) -> float:
  """Exact 3D Euclidean distance from segment p0-p1 to axis-aligned box [bmin, bmax].

  Splits [0, 1] at all plane crossings with the six box faces so distance^2 is a
  single pure quadratic on each sub-interval and evaluates exact vertices.
  """
  d = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
  breaks = [0.0, 1.0]
  for axis in range(3):
    if abs(d[axis]) > 1e-12:
      for plane in (bmin[axis], bmax[axis]):
        t = (plane - p0[axis]) / d[axis]
        if 0.0 < t < 1.0:
          breaks.append(t)
  breaks.sort()

  best_sq = min(_point_aabb_dist_sq(p0, bmin, bmax), _point_aabb_dist_sq(p1, bmin, bmax))
  for i in range(len(breaks) - 1):
    t0, t1 = breaks[i], breaks[i + 1]
    if t1 - t0 < 1e-12:
      continue
    tm = 0.5 * (t0 + t1)
    a_coef = 0.0
    b_coef = 0.0
    for axis in range(3):
      xm = p0[axis] + tm * d[axis]
      if xm < bmin[axis]:
        a_coef += d[axis] * d[axis]
        b_coef += 2.0 * (p0[axis] - bmin[axis]) * d[axis]
      elif xm > bmax[axis]:
        a_coef += d[axis] * d[axis]
        b_coef += 2.0 * (p0[axis] - bmax[axis]) * d[axis]
    cand_ts = [t1]
    if a_coef > 1e-12:
      tv = -b_coef / (2.0 * a_coef)
      if t0 < tv < t1:
        cand_ts.append(tv)
    for tc in cand_ts:
      pt = (p0[0] + tc * d[0], p0[1] + tc * d[1], p0[2] + tc * d[2])
      best_sq = min(best_sq, _point_aabb_dist_sq(pt, bmin, bmax))
  return math.sqrt(best_sq)


def _vec3(raw: Any, name: str) -> tuple[float, float, float]:
  if not isinstance(raw, (list, tuple)) or len(raw) != 3:
    raise ValueError(f"'{name}' must be a 3-element coordinate list [x, y, z]")
  return (_to_float(raw[0], name), _to_float(raw[1], name), _to_float(raw[2], name))


def _check_cad_clearance_continuity(params: dict[str, Any]) -> dict[str, Any]:
  raw_segs = params.get("segments")
  raw_obs = params.get("obstacles") or []
  if not isinstance(raw_segs, list) or not raw_segs:
    raise ValueError("requires non-empty 'segments' list")
  min_clr_m = _to_float(params.get("min_clearance_m", 0.0), "min_clearance_m")
  cont_tol_m = _to_float(params.get("continuity_tol_m", 1e-3), "continuity_tol_m")
  round_digits = int(params.get("round_digits", 3))

  shift = (0.0, 0.0, 0.0)
  if params.get("origin_shift") is not None:
    shift = _vec3(params["origin_shift"], "origin_shift")

  def _apply_shift(p: tuple[float, float, float]) -> tuple[float, float, float]:
    return (p[0] + shift[0], p[1] + shift[1], p[2] + shift[2])

  segs: list[tuple[str, tuple[float, float, float], tuple[float, float, float], float]] = []
  for idx, s in enumerate(raw_segs):
    sid = str(s.get("id") or f"seg_{idx}")
    p0 = _apply_shift(_vec3(s.get("p0"), f"{sid}.p0"))
    p1 = _apply_shift(_vec3(s.get("p1"), f"{sid}.p1"))
    radius = _to_float(s.get("radius_m", 0.0), f"{sid}.radius_m")
    if radius < 0:
      raise ValueError(f"{sid}.radius_m must be >= 0")
    segs.append((sid, p0, p1, radius))

  obstacles: list[tuple[str, tuple[float, float, float], tuple[float, float, float]]] = []
  for idx, o in enumerate(raw_obs):
    oid = str(o.get("id") or f"obs_{idx}")
    bmin = _apply_shift(_vec3(o.get("min"), f"{oid}.min"))
    bmax = _apply_shift(_vec3(o.get("max"), f"{oid}.max"))
    if any(bmin[a] > bmax[a] for a in range(3)):
      raise ValueError(f"{oid} min must be <= max on every axis")
    obstacles.append((oid, bmin, bmax))

  total_len = 0.0
  violations: list[str] = []
  warnings: list[str] = []
  margins: dict[str, Any] = {}
  max_gap = 0.0

  for i, (sid, p0, p1, _) in enumerate(segs):
    total_len += math.dist(p0, p1)
    if i > 0:
      prev_id, _, prev_end, _ = segs[i - 1]
      gap = math.dist(prev_end, p0)
      max_gap = max(max_gap, gap)
      if gap > cont_tol_m:
        violations.append(
            f"ENDPOINT_DISCONTINUITY:{prev_id}_to_{sid}={gap:.5f}m>{cont_tol_m:.5f}m"
        )

  min_found: float | None = None
  worst_pair = ""
  for sid, p0, p1, radius in segs:
    for oid, bmin, bmax in obstacles:
      clr = _exact_segment_aabb_distance(p0, p1, bmin, bmax) - radius
      if min_found is None or clr < min_found:
        min_found = clr
        worst_pair = f"{sid}_vs_{oid}"
      rounded_clr = round(clr, round_digits)
      if clr < min_clr_m - 1e-6 or rounded_clr < min_clr_m:
        violations.append(
            f"CLEARANCE_VIOLATION:{sid}_vs_{oid}={clr:.4f}m<{min_clr_m:.{round_digits}f}m"
        )

  metrics: dict[str, Any] = {
      "segment_count": len(segs),
      "obstacle_count": len(obstacles),
      "total_length_m": round(total_len, 4),
      "max_endpoint_gap_m": round(max_gap, 6),
      "origin_shift_applied": list(shift),
  }
  if min_found is not None:
    metrics["min_clearance_m"] = round(min_found, 4)
    metrics["worst_pair"] = worst_pair
    if min_found >= min_clr_m - 1e-6 and min_clr_m > 0:
      margin_pct = ((min_found - min_clr_m) / min_clr_m) * 100.0
      margins["min_clearance_margin_pct"] = round(margin_pct, 3)
      if 0.0 <= margin_pct < _BORDERLINE_MARGIN_PCT:
        warnings.append(
            f"BORDERLINE_MARGIN:clearance {worst_pair} margin={margin_pct:.2f}% "
            f"(exact={min_found:.4f}m vs min={min_clr_m:.{round_digits}f}m)"
        )

  return _result(
      "cad_clearance_continuity",
      metrics=metrics,
      margins=margins,
      violations=violations,
      warnings=warnings,
  )


_HANDLERS = {
    "units_convert": _check_units_convert,
    "mechanical_hydronics": _check_mechanical_hydronics,
    "electrical_feeder": _check_electrical_feeder,
    "structural_equilibrium": _check_structural_equilibrium,
    "civil_datum_geotech": _check_civil_datum_geotech,
    "cad_clearance_continuity": _check_cad_clearance_continuity,
}

VALID_CHECK_TYPES = tuple(_HANDLERS)


def run_engineering_check(check_type: str, params: dict[str, Any] | None) -> dict[str, Any]:
  """Runs a deterministic discipline verification check with zero LLM cost."""
  key = (check_type or "").strip().lower()
  handler = _HANDLERS.get(key)
  if handler is None:
    return _result(
        key or "(unknown)",
        violations=[
            f"UNKNOWN_CHECK_TYPE:expected one of {', '.join(VALID_CHECK_TYPES)}"
        ],
    )
  if not isinstance(params, dict):
    return _result(key, violations=["INVALID_PARAMS:params must be a JSON object"])
  try:
    return handler(params)
  except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
    return _result(key, violations=[f"INVALID_PARAMS:{exc}"])
