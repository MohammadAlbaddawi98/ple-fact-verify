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
            r"fire\s+(?:test|solve|suppression|simulation|validation|sprinkler|case)|"
            r"thermal(?:\s+validation)?|life[- ]?cycle\s+cost|btu/h|btuh|hydronic|flush(?:ing)?|"
            r"ahu|fan|compressor|boiler|refrigerant|enthalpy|psychrometric|"
            r"astm\s*e119|e119|wildfire|plume|resolution\s+index|cell\s+size|"
            r"mesh\s+resolution|transient\s+solve|heat\s+transfer|conduction|"
            r"radiation|thermocouple|furnace|turbulence|sgs\b|fvdom)\b",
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
            r"interconnect(?:ion)?|witness\s+test|energization|backfeed|"
            r"division\s+26|conduit|busway|kw\b|kva\b|mva\b|kvar\b|mw\b|"
            r"device\s+takeoff|receptacle|lighting|ups\b|pdu\b|"
            r"export\s+limit|hosting\s+capacity|protection\s+relay|recloser|"
            r"inverter|substation|conveyance|medium[- ]?voltage|low[- ]?voltage|"
            r"duct\s*bank)\b",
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
            r"lateral\s+force|base\s+shear|overturning|"
            r"joist|girder|snow\s+drift|parapet|uplift|anchorage|embedment|"
            r"masonry|cmu\b)\b",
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
            r"groundwater|water\s+table|soil\s+strata|culvert|weir|retaining\s+wall|"
            r"subgrade|embankment|outfall|detention|basin|freeboard|"
            r"rip[- ]?rap|apron|curb|gutter|hgl\b|egl\b)\b",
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
        "- Mech: check balances, units, velocity/head/NPSH, LES D*/dx, and LCC "
        "via `engineering_check(mechanical_hydronics|hvac_fire_cfd|cost_lcc_reconcile|units_convert)`."
    ),
    "electrical": (
        "- Elec: check sqrt(3), 1.25x, derating, VD%, unbalance, AIC, PV 120%, "
        "and BOM via `engineering_check(electrical_feeder|cost_lcc_reconcile)`."
    ),
    "structural": (
        "- Struct: check sum F/M=0, V/L, chord, L/d, ASCE 7 combos, and DCR via "
        "`engineering_check(structural_equilibrium|load_combinations)`."
    ),
    "civil": (
        "- Civil: check datum signs, GW, bearing FS, settlement, weir, Manning, "
        "shoring & est. via `engineering_check(civil_datum_geotech|hydraulics_shoring|cost_lcc_reconcile)`."
    ),
    "cad_bim": (
        "- CAD/BIM: verify 3D clearances, end-to-end feed-entry & terminal reach, "
        "continuity, units, and transforms on reopened IFC/DXF via `engineering_check(cad_clearance_continuity)`."
    ),
    "review_mcp": (
        "- Review/MCP: inspect MCP apps (mail, calendar, notes/wiki, trackers) — "
        "never rely only on /filesystem. Cross-check summary report claims against "
        "raw primary logs/drawings/sheets & flag mismatches. State explicitly when "
        "no authorizing record exists, never fabricate missing inputs, and cover "
        "cost-basis (overhead/contingency) and non-conforming parameters."
    ),
}

_VERIFIER_TIPS: dict[str, str] = {
    "mechanical": (
        "- Mech: recompute Q=m*cp*dT, velocity, NPSH, LES D*/dx, LCC, and <5% "
        "margins via `engineering_check(mechanical_hydronics|hvac_fire_cfd|cost_lcc_reconcile)`."
    ),
    "electrical": (
        "- Elec: verify sqrt(3), ampacity, VD%, unbalance, AIC, PV 120%, sums "
        "& BOM via `engineering_check(electrical_feeder|cost_lcc_reconcile)`."
    ),
    "structural": (
        "- Struct: verify sum F/M=0, V/L, chord, deflection, ASCE 7 combos, DCR, "
        "re-derive reported summary demands (incl. 0.6D/0.9D uplift counteraction) "
        "& governing scenario IDs via `engineering_check(structural_equilibrium|load_combinations)`."
    ),
    "civil": (
        "- Civil: verify datum signs, GW, FS, settlement, weir, Manning, "
        "shoring & est. via `engineering_check(civil_datum_geotech|hydraulics_shoring|cost_lcc_reconcile)`."
    ),
    "cad_bim": (
        "- CAD/BIM: reopen IFC/DXF and verify clearances, clashes, exact project "
        "service-entry/terminal reach, units & continuity via `engineering_check(cad_clearance_continuity)`."
    ),
    "review_mcp": (
        "- Review/MCP: confirm MCP correspondence/records were checked, summary "
        "claims match raw primary logs/drawings/sheets, missing authorizations are "
        "stated explicitly (never assumed), no missing inputs were fabricated, and "
        "cost-basis (overhead/contingency) + non-conformances are addressed."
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
    instruction: str,
    preflight_summary: str = "",
    *,
    has_mcp: bool = False,
) -> list[str]:
  """Routes general engineering terminology (and live MCP presence) to active expert lenses."""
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
  if has_mcp and "review_mcp" not in active:
    active.append("review_mcp")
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

    separately_derived = bool(params.get("separately_derived", False))
    if (
        params.get("upstream_vd_pct") is not None
        or params.get("max_cumulative_vd_pct") is not None
        or params.get("reported_cumulative_vd_pct") is not None
    ):
      upstream_vd = (
          0.0
          if separately_derived
          else _to_float(params.get("upstream_vd_pct", 0.0), "upstream_vd_pct")
      )
      cum_vd_pct = upstream_vd + vd_pct
      metrics["upstream_vd_pct"] = round(upstream_vd, 4)
      metrics["cumulative_vd_pct"] = round(cum_vd_pct, 4)
      metrics["vd_chain_reset"] = separately_derived
      if params.get("reported_cumulative_vd_pct") is not None:
        rep_cum_vd = _to_float(
            params["reported_cumulative_vd_pct"], "reported_cumulative_vd_pct"
        )
        cum_tol = max(0.05, abs(cum_vd_pct) * rel_tol)
        cum_err = abs(rep_cum_vd - cum_vd_pct)
        metrics["cumulative_vd_abs_err_pct"] = round(cum_err, 6)
        if cum_err > cum_tol:
          violations.append(
              f"CUMULATIVE_VD_MISMATCH:reported={rep_cum_vd:.3f}% "
              f"expected={cum_vd_pct:.3f}% (upstream={upstream_vd:.3f}%+"
              f"segment={vd_pct:.3f}%, reset={separately_derived})"
          )
      max_cum_vd = _to_float(
          params.get("max_cumulative_vd_pct", 5.0), "max_cumulative_vd_pct"
      )
      _check_upper_limit(
          "cumulative_vd_pct",
          cum_vd_pct,
          max_cum_vd,
          round_digits,
          margins,
          violations,
          warnings,
          "%",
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

  # Optional 3-phase load/current unbalance check
  unbal_vals = params.get("phase_currents_a") or params.get("phase_loads_kva")
  if isinstance(unbal_vals, list) and len(unbal_vals) == 3:
    nums = [_to_float(v, "phase_values[]") for v in unbal_vals]
    if any(v <= 0 for v in nums):
      raise ValueError("phase_currents_a/phase_loads_kva entries must be > 0")
    mean_v = sum(nums) / 3.0
    unbal_pct = max(abs(v - mean_v) for v in nums) / mean_v * 100.0
    metrics["phase_unbalance_pct"] = round(unbal_pct, 4)
    if params.get("max_unbalance_pct") is not None:
      max_unbal = _to_float(params["max_unbalance_pct"], "max_unbalance_pct")
      _check_upper_limit(
          "phase_unbalance_pct",
          unbal_pct,
          max_unbal,
          round_digits,
          margins,
          violations,
          warnings,
          "%",
      )

  # Optional transformer FLA & bolted short-circuit / breaker AIC check
  if params.get("transformer_kva") is not None and params.get("transformer_z_pct") is not None:
    xfmr_kva = _to_float(params["transformer_kva"], "transformer_kva")
    xfmr_z_pct = _to_float(params["transformer_z_pct"], "transformer_z_pct")
    if xfmr_kva <= 0 or xfmr_z_pct <= 0:
      raise ValueError("transformer_kva and transformer_z_pct must be > 0")
    i_fla = (
        (xfmr_kva * 1000.0) / (math.sqrt(3.0) * voltage_v)
        if phases == 3
        else (xfmr_kva * 1000.0) / voltage_v
    )
    i_sc_ka = (i_fla / (xfmr_z_pct / 100.0)) / 1000.0
    metrics["transformer_fla_a"] = round(i_fla, 4)
    metrics["bolted_sc_ka"] = round(i_sc_ka, 4)
    if params.get("breaker_aic_ka") is not None:
      aic_ka = _to_float(params["breaker_aic_ka"], "breaker_aic_ka")
      _check_upper_limit(
          "aic", i_sc_ka, aic_ka, round_digits, margins, violations, warnings, "kA"
      )

  # Optional solar PV NEC 705.12 120% busbar rule check
  if (
      params.get("bus_rating_a") is not None
      and params.get("main_breaker_a") is not None
      and (
          params.get("pv_inverter_a") is not None
          or params.get("pv_breaker_a") is not None
      )
  ):
    bus_a = _to_float(params["bus_rating_a"], "bus_rating_a")
    main_a = _to_float(params["main_breaker_a"], "main_breaker_a")
    pv_a = (
        _to_float(params["pv_inverter_a"], "pv_inverter_a")
        if params.get("pv_inverter_a") is not None
        else None
    )
    brk_a = (
        _to_float(params["pv_breaker_a"], "pv_breaker_a")
        if params.get("pv_breaker_a") is not None
        else None
    )
    bus_factor = _to_float(params.get("bus_factor", 1.20), "bus_factor")
    if (
        bus_a <= 0
        or main_a < 0
        or (pv_a is not None and pv_a < 0)
        or (brk_a is not None and brk_a < 0)
        or bus_factor <= 0
    ):
      raise ValueError("invalid NEC 705.12 busbar parameters")
    if pv_a is not None and brk_a is not None:
      pv_ocpd_a = max(1.25 * pv_a, brk_a)
    elif pv_a is not None:
      pv_ocpd_a = 1.25 * pv_a
    else:
      pv_ocpd_a = brk_a if brk_a is not None else 0.0
    supply_a = main_a + pv_ocpd_a
    allow_a = bus_factor * bus_a
    metrics["busbar_supply_a"] = round(supply_a, 4)
    metrics["busbar_allow_a"] = round(allow_a, 4)
    _check_upper_limit(
        "busbar_120pct", supply_a, allow_a, round_digits, margins, violations, warnings, "A"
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

  # Optional diaphragm aspect ratio & chord force check
  if params.get("diaphragm_span_m") is not None and params.get("diaphragm_width_m") is not None:
    span_m = _to_float(params["diaphragm_span_m"], "diaphragm_span_m")
    width_m = _to_float(params["diaphragm_width_m"], "diaphragm_width_m")
    if span_m <= 0 or width_m <= 0:
      raise ValueError("diaphragm_span_m and diaphragm_width_m must be > 0")
    aspect = span_m / width_m
    metrics["diaphragm_aspect_ratio"] = round(aspect, 4)
    if params.get("max_aspect_ratio") is not None:
      max_ar = _to_float(params["max_aspect_ratio"], "max_aspect_ratio")
      _check_upper_limit(
          "aspect_ratio", aspect, max_ar, round_digits, margins, violations, warnings
      )
    if params.get("uniform_load_kn_m") is not None:
      w_kn_m = _to_float(params["uniform_load_kn_m"], "uniform_load_kn_m")
      moment_kn_m = w_kn_m * span_m * span_m / 8.0
      chord_kn = moment_kn_m / width_m
      metrics["diaphragm_moment_kn_m"] = round(moment_kn_m, 4)
      metrics["chord_force_kn"] = round(chord_kn, 4)
      if params.get("chord_capacity_kn") is not None:
        chord_cap = _to_float(params["chord_capacity_kn"], "chord_capacity_kn")
        _check_upper_limit(
            "chord_force", chord_kn, chord_cap, round_digits, margins, violations, warnings, "kN"
        )

  # Optional deflection ratio check (e.g. L/240 or L/360)
  if (
      params.get("span_mm") is not None
      and params.get("deflection_mm") is not None
      and params.get("max_deflection_ratio") is not None
  ):
    span_mm = _to_float(params["span_mm"], "span_mm")
    defl_mm = _to_float(params["deflection_mm"], "deflection_mm")
    ratio = _to_float(params["max_deflection_ratio"], "max_deflection_ratio")
    if span_mm <= 0 or ratio <= 0:
      raise ValueError("span_mm and max_deflection_ratio must be > 0")
    allow_mm = span_mm / ratio
    metrics["allowable_deflection_mm"] = round(allow_mm, 4)
    metrics["deflection_mm"] = round(defl_mm, 4)
    _check_upper_limit(
        "deflection", defl_mm, allow_mm, round_digits, margins, violations, warnings, "mm"
    )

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
  if not isinstance(raw, (list, tuple)) or len(raw) not in (2, 3):
    raise ValueError(f"'{name}' must be a 2- or 3-element coordinate list [x, y(, z)]")
  z = _to_float(raw[2], name) if len(raw) == 3 else 0.0
  return (_to_float(raw[0], name), _to_float(raw[1], name), z)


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
    sid = str(s.get("id") or s.get("name") or f"seg_{idx}")
    raw_p0 = s.get("p0") if s.get("p0") is not None else s.get("start")
    raw_p1 = s.get("p1") if s.get("p1") is not None else s.get("end")
    p0 = _apply_shift(_vec3(raw_p0, f"{sid}.p0"))
    p1 = _apply_shift(_vec3(raw_p1, f"{sid}.p1"))
    radius = _to_float(s.get("radius_m", 0.0), f"{sid}.radius_m")
    if radius < 0:
      raise ValueError(f"{sid}.radius_m must be >= 0")
    segs.append((sid, p0, p1, radius))

  obstacles: list[tuple[str, tuple[float, float, float], tuple[float, float, float]]] = []
  for idx, o in enumerate(raw_obs):
    oid = str(o.get("id") or o.get("name") or f"obs_{idx}")
    raw_bbox = o.get("bbox")
    if raw_bbox is not None and o.get("min") is None and o.get("max") is None:
      if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 2:
        raise ValueError(f"{oid}.bbox must be a 2-element list [min_pt, max_pt]")
      bmin = _apply_shift(_vec3(raw_bbox[0], f"{oid}.bbox[0]"))
      bmax = _apply_shift(_vec3(raw_bbox[1], f"{oid}.bbox[1]"))
    else:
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


def _pwf(rate: float, escalation: float, years: float) -> float:
  """Exact present-worth factor for geometrically escalating annual end-of-year cash flows."""
  if years <= 0:
    return 0.0
  if abs(rate - escalation) < 1e-12:
    return years / (1.0 + rate)
  return (1.0 - ((1.0 + escalation) / (1.0 + rate)) ** years) / (rate - escalation)


def _compute_single_lcc(
    opt: dict[str, Any], default_r: float | None, default_n: float | None
) -> float:
  capex = _to_float(opt.get("capex"), "capex")
  annual_om = _to_float(opt.get("annual_om", 0.0), "annual_om")
  r = _to_float(opt.get("discount_rate", default_r), "discount_rate")
  n = _to_float(opt.get("study_years", default_n), "study_years")
  if r <= -1.0 or n <= 0:
    raise ValueError("discount_rate must be > -1 and study_years > 0")
  g_en = _to_float(opt.get("energy_escalation_rate", 0.0), "energy_escalation_rate")
  g_om = _to_float(opt.get("om_escalation_rate", 0.0), "om_escalation_rate")
  salvage = _to_float(opt.get("salvage_value", 0.0), "salvage_value")
  energy_cost = 0.0
  if opt.get("annual_energy_kwh") is not None and opt.get("energy_rate_usd_kwh") is not None:
    energy_cost = _to_float(opt["annual_energy_kwh"], "annual_energy_kwh") * _to_float(
        opt["energy_rate_usd_kwh"], "energy_rate_usd_kwh"
    )
  return (
      capex
      + annual_om * _pwf(r, g_om, n)
      + energy_cost * _pwf(r, g_en, n)
      - salvage / ((1.0 + r) ** n)
  )


def _check_cost_lcc_reconcile(params: dict[str, Any]) -> dict[str, Any]:
  rel_tol = _to_float(params.get("rel_tol", 0.005), "rel_tol")
  abs_tol = _to_float(params.get("abs_tol", 0.01), "abs_tol")
  metrics: dict[str, Any] = {}
  margins: dict[str, Any] = {}
  violations: list[str] = []
  warnings: list[str] = []

  # BOM / Engineer's Estimate reconciliation
  items = params.get("items")
  subtotal: float | None = None
  if isinstance(items, list) and items:
    running = 0.0
    for idx, it in enumerate(items):
      if not isinstance(it, dict):
        raise ValueError("each entry in 'items' must be a JSON object")
      item_id = str(it.get("id") or f"item_{idx}")
      qty = _to_float(it.get("qty"), f"{item_id}.qty")
      unit_cost = _to_float(it.get("unit_cost"), f"{item_id}.unit_cost")
      ext = qty * unit_cost
      running += ext
      if it.get("reported_ext") is not None:
        rep_ext = _to_float(it["reported_ext"], f"{item_id}.reported_ext")
        tol = max(abs_tol, abs(ext) * rel_tol)
        if abs(rep_ext - ext) > tol:
          violations.append(
              f"LINE_EXT_MISMATCH:{item_id} reported={rep_ext:.2f} expected={ext:.2f}"
          )
    subtotal = running
    metrics["computed_subtotal"] = round(subtotal, 2)
    if params.get("reported_subtotal") is not None:
      rep_sub = _to_float(params["reported_subtotal"], "reported_subtotal")
      tol = max(abs_tol, abs(subtotal) * rel_tol)
      if abs(rep_sub - subtotal) > tol:
        violations.append(
            f"SUBTOTAL_MISMATCH:reported={rep_sub:.2f} expected={subtotal:.2f}"
        )
  elif params.get("reported_subtotal") is not None:
    subtotal = _to_float(params["reported_subtotal"], "reported_subtotal")
    metrics["computed_subtotal"] = round(subtotal, 2)

  has_grand_inputs = any(
      params.get(k) is not None
      for k in ("reported_grand_total", "tax_pct", "markup_pct", "contingency_pct")
  )
  if subtotal is not None and has_grand_inputs:
    tax_pct = _to_float(params.get("tax_pct", 0.0), "tax_pct")
    markup_pct = _to_float(params.get("markup_pct", 0.0), "markup_pct")
    cont_pct = _to_float(params.get("contingency_pct", 0.0), "contingency_pct")
    if params.get("additive_markups"):
      grand = subtotal * (1.0 + (markup_pct + cont_pct + tax_pct) / 100.0)
    else:
      grand = subtotal * (1.0 + markup_pct / 100.0) * (1.0 + cont_pct / 100.0) * (1.0 + tax_pct / 100.0)
    metrics["computed_grand_total"] = round(grand, 2)
    if params.get("reported_grand_total") is not None:
      rep_grand = _to_float(params["reported_grand_total"], "reported_grand_total")
      tol = max(abs_tol, abs(grand) * rel_tol)
      if abs(rep_grand - grand) > tol:
        violations.append(
            f"GRAND_TOTAL_MISMATCH:reported={rep_grand:.2f} expected={grand:.2f}"
        )

  # LCC / NPV single-option or multi-alternative check
  default_r = params.get("discount_rate")
  default_n = params.get("study_years")
  alternatives = params.get("alternatives")
  if isinstance(alternatives, list) and alternatives:
    lcc_map: dict[str, float] = {}
    for idx, alt in enumerate(alternatives):
      if not isinstance(alt, dict):
        raise ValueError("each entry in 'alternatives' must be a JSON object")
      name = str(alt.get("name") or f"alt_{idx}")
      lcc_val = _compute_single_lcc(alt, default_r, default_n)
      lcc_map[name] = round(lcc_val, 2)
      if alt.get("reported_lcc") is not None:
        rep_lcc = _to_float(alt["reported_lcc"], f"{name}.reported_lcc")
        tol = max(abs_tol, abs(lcc_val) * rel_tol)
        if abs(rep_lcc - lcc_val) > tol:
          violations.append(
              f"LCC_MISMATCH:{name} reported={rep_lcc:.2f} expected={lcc_val:.2f}"
          )
    best_name = min(lcc_map, key=lambda k: lcc_map[k])
    metrics["alternative_lccs"] = lcc_map
    metrics["lowest_lcc_winner"] = best_name
    if params.get("reported_winner") is not None:
      rep_w = str(params["reported_winner"]).strip()
      if rep_w.lower() != best_name.strip().lower():
        violations.append(
            f"WRONG_LCC_WINNER:reported={rep_w} expected={best_name}"
        )
    if len(lcc_map) >= 2:
      sorted_vals = sorted(lcc_map.values())
      gap_pct = ((sorted_vals[1] - sorted_vals[0]) / max(abs(sorted_vals[0]), 1e-9)) * 100.0
      margins["lcc_winner_gap_pct"] = round(gap_pct, 3)
      if 0.0 <= gap_pct < _BORDERLINE_MARGIN_PCT:
        warnings.append(
            f"BORDERLINE_MARGIN:LCC winner gap={gap_pct:.2f}% ({best_name})"
        )
  elif params.get("capex") is not None:
    lcc_val = _compute_single_lcc(params, default_r, default_n)
    metrics["computed_lcc"] = round(lcc_val, 2)
    if params.get("reported_lcc") is not None:
      rep_lcc = _to_float(params["reported_lcc"], "reported_lcc")
      tol = max(abs_tol, abs(lcc_val) * rel_tol)
      if abs(rep_lcc - lcc_val) > tol:
        violations.append(
            f"LCC_MISMATCH:reported={rep_lcc:.2f} expected={lcc_val:.2f}"
        )

  return _result(
      "cost_lcc_reconcile",
      metrics=metrics,
      margins=margins,
      violations=violations,
      warnings=warnings,
  )


def _check_hvac_fire_cfd(params: dict[str, Any]) -> dict[str, Any]:
  round_digits = int(params.get("round_digits", 3))
  rel_tol = _to_float(params.get("rel_tol", 0.015), "rel_tol")
  g = _to_float(params.get("g", 9.81), "g")
  metrics: dict[str, Any] = {}
  margins: dict[str, Any] = {}
  violations: list[str] = []
  warnings: list[str] = []

  # Fire LES D*/dx & CFL check
  if params.get("hrr_kw") is not None and params.get("cell_size_m") is not None:
    hrr_kw = _to_float(params["hrr_kw"], "hrr_kw")
    dx = _to_float(params["cell_size_m"], "cell_size_m")
    if hrr_kw <= 0 or dx <= 0:
      raise ValueError("hrr_kw and cell_size_m must be > 0")
    rho_inf = _to_float(params.get("rho_inf", 1.204), "rho_inf")
    cp_inf = _to_float(params.get("cp_inf", 1.005), "cp_inf")
    t_inf = _to_float(params.get("t_inf_k", 293.15), "t_inf_k")
    d_star = (hrr_kw / (rho_inf * cp_inf * t_inf * math.sqrt(g))) ** 0.4
    ratio = d_star / dx
    metrics["d_star_m"] = round(d_star, 5)
    metrics["les_dstar_dx"] = round(ratio, 4)

    if params.get("reported_d_star_m") is not None:
      rep_d = _to_float(params["reported_d_star_m"], "reported_d_star_m")
      if abs(rep_d - d_star) / max(d_star, 1e-9) > rel_tol:
        violations.append(
            f"D_STAR_MISMATCH:reported={rep_d:.4f}m expected={d_star:.4f}m"
        )
    if params.get("reported_ratio") is not None:
      rep_r = _to_float(params["reported_ratio"], "reported_ratio")
      if abs(rep_r - ratio) / max(ratio, 1e-9) > rel_tol:
        violations.append(
            f"LES_RATIO_MISMATCH:reported={rep_r:.3f} expected={ratio:.3f}"
        )

    min_ratio = _to_float(params.get("min_ratio", 4.0), "min_ratio")
    max_ratio = _to_float(params.get("max_ratio", 16.0), "max_ratio")
    _check_lower_limit("les_dstar_dx", ratio, min_ratio, round_digits, margins, violations, warnings)
    _check_upper_limit("les_dstar_dx", ratio, max_ratio, round_digits, margins, violations, warnings)

    if params.get("velocity_m_s") is not None and params.get("dt_s") is not None:
      vel = _to_float(params["velocity_m_s"], "velocity_m_s")
      dt_s = _to_float(params["dt_s"], "dt_s")
      cfl = vel * dt_s / dx
      max_cfl = _to_float(params.get("max_cfl", 1.0), "max_cfl")
      metrics["cfl"] = round(cfl, 4)
      _check_upper_limit("cfl", cfl, max_cfl, round_digits, margins, violations, warnings)

  # Flushing & Reynolds turbulent regime check
  if params.get("flush_velocity_m_s") is not None and params.get("pipe_id_m") is not None:
    fv = _to_float(params["flush_velocity_m_s"], "flush_velocity_m_s")
    d_m = _to_float(params["pipe_id_m"], "pipe_id_m")
    nu = _to_float(params.get("kinematic_viscosity_m2_s", 1.004e-6), "kinematic_viscosity_m2_s")
    if fv < 0 or d_m <= 0 or nu <= 0:
      raise ValueError("invalid flushing/Reynolds parameters")
    re_num = fv * d_m / nu
    metrics["reynolds"] = round(re_num, 2)
    min_re = _to_float(params.get("min_reynolds", 4000.0), "min_reynolds")
    _check_lower_limit("reynolds", re_num, min_re, 1, margins, violations, warnings)
    if params.get("min_flush_velocity_m_s") is not None:
      min_fv = _to_float(params["min_flush_velocity_m_s"], "min_flush_velocity_m_s")
      _check_lower_limit(
          "flush_velocity", fv, min_fv, round_digits, margins, violations, warnings, "m/s"
      )

  # Pump shaft power & NPSH check
  has_flow = params.get("vol_flow_m3_s") is not None or params.get("gpm") is not None
  has_head = params.get("head_m") is not None or params.get("head_ft") is not None
  if has_flow and has_head and params.get("efficiency") is not None:
    if params.get("vol_flow_m3_s") is not None:
      q_m3_s = _to_float(params["vol_flow_m3_s"], "vol_flow_m3_s")
    else:
      q_m3_s, _ = _convert_units_raw(_to_float(params["gpm"], "gpm"), "GPM", "m3/s")
    if params.get("head_m") is not None:
      h_m = _to_float(params["head_m"], "head_m")
    else:
      h_m = _to_float(params["head_ft"], "head_ft") * 0.3048
    eff = _to_float(params["efficiency"], "efficiency")
    rho = _to_float(params.get("rho_kg_m3", 997.0), "rho_kg_m3")
    if not (0.0 < eff <= 1.0) or q_m3_s < 0 or h_m < 0:
      raise ValueError("efficiency must be in (0, 1] and flow/head non-negative")
    power_kw = (rho * g * q_m3_s * h_m) / (1000.0 * eff)
    metrics["pump_shaft_power_kw"] = round(power_kw, 4)
    if params.get("reported_power_kw") is not None:
      rep_p = _to_float(params["reported_power_kw"], "reported_power_kw")
      if abs(rep_p - power_kw) / max(power_kw, 1e-9) > rel_tol:
        violations.append(
            f"PUMP_POWER_MISMATCH:reported={rep_p:.3f}kW expected={power_kw:.3f}kW"
        )

  if params.get("npsh_a_m") is not None and params.get("npsh_r_m") is not None:
    npsh_a = _to_float(params["npsh_a_m"], "npsh_a_m")
    npsh_r = _to_float(params["npsh_r_m"], "npsh_r_m")
    npsh_margin = _to_float(params.get("npsh_margin_m", 0.5), "npsh_margin_m")
    req_npsh = npsh_r + npsh_margin
    metrics["npsh_required_with_margin_m"] = round(req_npsh, 4)
    _check_lower_limit(
        "npsh_a", npsh_a, req_npsh, round_digits, margins, violations, warnings, "m"
    )

  # Optional meteorological wind/bearing vector check ("FROM" deg CW from North -> downstream EN)
  if params.get("wind_from_deg_cw_north") is not None:
    from_deg = _to_float(params["wind_from_deg_cw_north"], "wind_from_deg_cw_north") % 360.0
    to_deg = (from_deg + 180.0) % 360.0
    to_rad = math.radians(to_deg)
    exp_vx = math.sin(to_rad)
    exp_vy = math.cos(to_rad)
    metrics["wind_from_deg_cw_north"] = round(from_deg, 3)
    metrics["flow_to_deg_cw_north"] = round(to_deg, 3)
    metrics["expected_flow_unit_vec_en"] = [round(exp_vx, 5), round(exp_vy, 5)]
    if params.get("wind_speed_m_s") is not None:
      spd = _to_float(params["wind_speed_m_s"], "wind_speed_m_s")
      metrics["expected_flow_vec_en_m_s"] = [round(spd * exp_vx, 4), round(spd * exp_vy, 4)]
    rep_vec = params.get("reported_flow_vec")
    if rep_vec is not None:
      if not isinstance(rep_vec, (list, tuple)) or len(rep_vec) not in (2, 3):
        raise ValueError("reported_flow_vec must be a 2- or 3-element numeric list [vx, vy(, vz)]")
      rvx = _to_float(rep_vec[0], "reported_flow_vec[0]")
      rvy = _to_float(rep_vec[1], "reported_flow_vec[1]")
      hnorm = math.hypot(rvx, rvy)
      if hnorm <= 1e-12:
        violations.append("FLOW_VECTOR_ZERO:reported horizontal wind/flow vector has zero magnitude")
      else:
        ux, uy = rvx / hnorm, rvy / hnorm
        dot = max(-1.0, min(1.0, ux * exp_vx + uy * exp_vy))
        deg_err = math.degrees(math.acos(dot))
        angle_tol = _to_float(params.get("angle_tol_deg", 2.0), "angle_tol_deg")
        metrics["flow_vector_angle_err_deg"] = round(deg_err, 3)
        if deg_err > angle_tol:
          violations.append(
              f"FLOW_VECTOR_MISMATCH:reported=[{rvx},{rvy}] expected_unit=[{exp_vx:.4f},{exp_vy:.4f}] "
              f"angle_err={deg_err:.2f}deg (wind FROM {from_deg:.1f}deg CW-N blows TOWARD {to_deg:.1f}deg CW-N)"
          )

  return _result(
      "hvac_fire_cfd",
      metrics=metrics,
      margins=margins,
      violations=violations,
      warnings=warnings,
  )


def _check_hydraulics_shoring(params: dict[str, Any]) -> dict[str, Any]:
  round_digits = int(params.get("round_digits", 3))
  metrics: dict[str, Any] = {}
  margins: dict[str, Any] = {}
  violations: list[str] = []
  warnings: list[str] = []

  # Spillway weir & freeboard check
  if (
      params.get("weir_coeff") is not None
      and params.get("crest_length_m") is not None
      and params.get("head_m") is not None
  ):
    c_w = _to_float(params["weir_coeff"], "weir_coeff")
    l_m = _to_float(params["crest_length_m"], "crest_length_m")
    h_m = _to_float(params["head_m"], "head_m")
    if c_w <= 0 or l_m <= 0 or h_m < 0:
      raise ValueError("invalid spillway weir parameters")
    q_weir = c_w * l_m * (h_m ** 1.5)
    metrics["spillway_flow_m3_s"] = round(q_weir, 4)
    if params.get("design_flow_m3_s") is not None:
      q_des = _to_float(params["design_flow_m3_s"], "design_flow_m3_s")
      _check_lower_limit(
          "spillway_flow", q_weir, q_des, round_digits, margins, violations, warnings, "m3/s"
      )

  if params.get("dam_top_elev_m") is not None and params.get("wse_elev_m") is not None:
    top_e = _to_float(params["dam_top_elev_m"], "dam_top_elev_m")
    wse_e = _to_float(params["wse_elev_m"], "wse_elev_m")
    fb = top_e - wse_e
    metrics["freeboard_m"] = round(fb, 4)
    if params.get("min_freeboard_m") is not None:
      min_fb = _to_float(params["min_freeboard_m"], "min_freeboard_m")
      _check_lower_limit(
          "freeboard", fb, min_fb, round_digits, margins, violations, warnings, "m"
      )

  # Manning open-channel check
  if (
      params.get("manning_n") is not None
      and params.get("area_m2") is not None
      and params.get("wetted_perimeter_m") is not None
      and params.get("slope") is not None
  ):
    n_val = _to_float(params["manning_n"], "manning_n")
    area = _to_float(params["area_m2"], "area_m2")
    perim = _to_float(params["wetted_perimeter_m"], "wetted_perimeter_m")
    slope = _to_float(params["slope"], "slope")
    if n_val <= 0 or area <= 0 or perim <= 0 or slope < 0:
      raise ValueError("invalid Manning channel parameters")
    units = str(params.get("units", "si")).strip().lower()
    k_unit = 1.0 if units == "si" else 1.486
    r_h = area / perim
    vel = (k_unit / n_val) * (r_h ** (2.0 / 3.0)) * math.sqrt(slope)
    q_ch = area * vel
    metrics["hydraulic_radius"] = round(r_h, 4)
    metrics["manning_velocity"] = round(vel, 4)
    metrics["manning_flow"] = round(q_ch, 4)
    if params.get("min_flow_m3_s") is not None:
      _check_lower_limit(
          "channel_flow",
          q_ch,
          _to_float(params["min_flow_m3_s"], "min_flow_m3_s"),
          round_digits,
          margins,
          violations,
          warnings,
      )
    if params.get("max_velocity_m_s") is not None:
      _check_upper_limit(
          "channel_velocity",
          vel,
          _to_float(params["max_velocity_m_s"], "max_velocity_m_s"),
          round_digits,
          margins,
          violations,
          warnings,
      )

  # Rankine shoring / retaining wall stability check
  if (
      params.get("phi_deg") is not None
      and params.get("wall_height_m") is not None
      and params.get("gamma_kn_m3") is not None
  ):
    phi = _to_float(params["phi_deg"], "phi_deg")
    h_w = _to_float(params["wall_height_m"], "wall_height_m")
    gamma = _to_float(params["gamma_kn_m3"], "gamma_kn_m3")
    if not (0.0 < phi < 90.0) or h_w <= 0 or gamma <= 0:
      raise ValueError("phi_deg must be in (0, 90), wall_height_m > 0, gamma_kn_m3 > 0")
    surcharge = _to_float(params.get("surcharge_kpa", 0.0), "surcharge_kpa")
    water_h = _to_float(params.get("water_height_m", 0.0), "water_height_m")
    gamma_w = _to_float(params.get("gamma_w_kn_m3", 9.81), "gamma_w_kn_m3")
    gamma_sat = _to_float(params.get("gamma_sat_kn_m3", gamma), "gamma_sat_kn_m3")
    if surcharge < 0 or water_h < 0 or water_h > h_w or gamma_sat <= 0:
      raise ValueError("invalid surcharge_kpa, water_height_m, or gamma_sat_kn_m3")
    ka = math.tan(math.radians(45.0 - phi / 2.0)) ** 2
    kp = math.tan(math.radians(45.0 + phi / 2.0)) ** 2
    h_dry = h_w - water_h
    gamma_eff = max(0.0, gamma_sat - gamma_w)
    p_dry = 0.5 * ka * gamma * h_dry * h_dry
    p_sub_rect = ka * gamma * h_dry * water_h
    p_sub_tri = 0.5 * ka * gamma_eff * water_h * water_h
    p_soil = p_dry + p_sub_rect + p_sub_tri
    p_sur = ka * surcharge * h_w
    p_water = 0.5 * gamma_w * water_h * water_h
    total_driving = p_soil + p_sur + p_water
    ot_moment = (
        p_dry * (water_h + h_dry / 3.0)
        + p_sub_rect * (water_h / 2.0)
        + (p_sub_tri + p_water) * (water_h / 3.0)
        + p_sur * (h_w / 2.0)
    )
    metrics["rankine_ka"] = round(ka, 5)
    metrics["rankine_kp"] = round(kp, 5)
    metrics["total_active_thrust_kn_m"] = round(total_driving, 4)
    metrics["overturning_moment_kn_m_per_m"] = round(ot_moment, 4)
    if params.get("resisting_force_kn") is not None and total_driving > 0:
      res_f = _to_float(params["resisting_force_kn"], "resisting_force_kn")
      fs_sl = res_f / total_driving
      min_fs_sl = _to_float(params.get("min_fs_sliding", 1.5), "min_fs_sliding")
      metrics["fs_sliding"] = round(fs_sl, 4)
      _check_lower_limit(
          "fs_sliding", fs_sl, min_fs_sl, round_digits, margins, violations, warnings
      )
    if params.get("overturning_resisting_kn_m") is not None and ot_moment > 0:
      res_m = _to_float(params["overturning_resisting_kn_m"], "overturning_resisting_kn_m")
      fs_ot = res_m / ot_moment
      min_fs_ot = _to_float(params.get("min_fs_overturning", 2.0), "min_fs_overturning")
      metrics["fs_overturning"] = round(fs_ot, 4)
      _check_lower_limit(
          "fs_overturning", fs_ot, min_fs_ot, round_digits, margins, violations, warnings
      )

  # Optional sweep-line peak concurrent resource usage check across schedule intervals
  raw_intervals = params.get("resource_intervals")
  if isinstance(raw_intervals, list) and raw_intervals and params.get("resource_cap") is not None:
    cap_val = _to_float(params["resource_cap"], "resource_cap")
    rname = str(params.get("resource_name") or "resource").strip() or "resource"
    runit = str(params.get("resource_unit") or "").strip()
    inclusive = bool(params.get("inclusive", False))
    events_by_t: dict[float, list[tuple[int, int, str, float]]] = {}
    for idx, item in enumerate(raw_intervals):
      if not isinstance(item, dict):
        raise ValueError(f"resource_intervals[{idx}] must be an object")
      iid = str(item.get("id") or f"item_{idx}")
      t_start = _to_float(item.get("start"), f"resource_intervals[{idx}].start")
      t_end = _to_float(item.get("end"), f"resource_intervals[{idx}].end")
      demand = _to_float(item.get("demand"), f"resource_intervals[{idx}].demand")
      if t_end < t_start:
        raise ValueError(f"resource_intervals[{idx}] ({iid}): end < start")
      if demand < 0:
        raise ValueError(f"resource_intervals[{idx}] ({iid}): demand < 0")
      events_by_t.setdefault(t_start, []).append((1, idx, iid, demand))
      end_kind = 2 if (inclusive or t_end == t_start) else 0
      events_by_t.setdefault(t_end, []).append((end_kind, idx, iid, demand))
    active: dict[int, tuple[str, float]] = {}
    peak_val = 0.0
    peak_time: float | None = None
    peak_active_ids: list[str] = []
    for t_cur in sorted(events_by_t):
      ev_list = events_by_t[t_cur]
      for kind, idx, _iid, _dem in ev_list:
        if kind == 0:
          active.pop(idx, None)
      for kind, idx, iid, dem in ev_list:
        if kind == 1:
          active[idx] = (iid, dem)
      cur_usage = sum(dem for _, dem in active.values())
      if peak_time is None or cur_usage > peak_val + 1e-12:
        peak_val = cur_usage
        peak_time = t_cur
        peak_active_ids = sorted(iid for iid, _ in active.values())
      for kind, idx, _iid, _dem in ev_list:
        if kind == 2:
          active.pop(idx, None)
    metrics[f"peak_{rname}_usage"] = round(peak_val, 4)
    metrics[f"peak_{rname}_time"] = peak_time
    metrics[f"peak_{rname}_active_ids"] = peak_active_ids
    _check_upper_limit(
        f"peak_{rname}",
        peak_val,
        cap_val,
        round_digits,
        margins,
        violations,
        warnings,
        runit,
    )

  return _result(
      "hydraulics_shoring",
      metrics=metrics,
      margins=margins,
      violations=violations,
      warnings=warnings,
  )


def _check_load_combinations(params: dict[str, Any]) -> dict[str, Any]:
  method = str(params.get("method") or "LRFD").strip().upper()
  if method not in ("LRFD", "ASD"):
    raise ValueError("method must be 'LRFD' or 'ASD'")
  d = _to_float(params.get("D", 0.0), "D")
  lv = _to_float(params.get("L", 0.0), "L")
  lr = _to_float(params.get("Lr", 0.0), "Lr")
  s = _to_float(params.get("S", 0.0), "S")
  r = _to_float(params.get("R", 0.0), "R")
  w = _to_float(params.get("W", 0.0), "W")
  e = _to_float(params.get("E", 0.0), "E")
  include_rev = bool(params.get("include_reversals", False))
  round_digits = int(params.get("round_digits", 3))

  roof_max = max(lr, s, r)
  combos: dict[str, float] = {}
  if method == "LRFD":
    combos["1.4D"] = 1.4 * d
    combos["1.2D+1.6L+0.5(Lr/S/R)"] = 1.2 * d + 1.6 * lv + 0.5 * roof_max
    combos["1.2D+1.6(Lr/S/R)+max(L,0.5W)"] = 1.2 * d + 1.6 * roof_max + max(lv, 0.5 * abs(w) if include_rev else 0.5 * w)
    combos["1.2D+1.0W+L+0.5(Lr/S/R)"] = 1.2 * d + 1.0 * w + lv + 0.5 * roof_max
    combos["0.9D+1.0W"] = 0.9 * d + 1.0 * w
    combos["1.2D+1.0E+L+0.2S"] = 1.2 * d + 1.0 * e + lv + 0.2 * s
    combos["0.9D+1.0E"] = 0.9 * d + 1.0 * e
    if include_rev:
      combos["1.2D-1.0W+L+0.5(Lr/S/R)"] = 1.2 * d - 1.0 * w + lv + 0.5 * roof_max
      combos["0.9D-1.0W"] = 0.9 * d - 1.0 * w
      combos["1.2D-1.0E+L+0.2S"] = 1.2 * d - 1.0 * e + lv + 0.2 * s
      combos["0.9D-1.0E"] = 0.9 * d - 1.0 * e
  else:
    combos["D"] = d
    combos["D+L"] = d + lv
    combos["D+(Lr/S/R)"] = d + roof_max
    combos["D+0.75L+0.75(Lr/S/R)"] = d + 0.75 * lv + 0.75 * roof_max
    combos["D+0.6W"] = d + 0.6 * w
    combos["D+0.75L+0.75(0.6W)+0.75(Lr/S/R)"] = d + 0.75 * lv + 0.45 * w + 0.75 * roof_max
    combos["0.6D+0.6W"] = 0.6 * d + 0.6 * w
    combos["D+0.7E"] = d + 0.7 * e
    combos["D+0.75L+0.75(0.7E)+0.75S"] = d + 0.75 * lv + 0.525 * e + 0.75 * s
    combos["0.6D+0.7E"] = 0.6 * d + 0.7 * e
    if include_rev:
      combos["D-0.6W"] = d - 0.6 * w
      combos["D+0.75L-0.75(0.6W)+0.75(Lr/S/R)"] = d + 0.75 * lv - 0.45 * w + 0.75 * roof_max
      combos["0.6D-0.6W"] = 0.6 * d - 0.6 * w
      combos["D-0.7E"] = d - 0.7 * e
      combos["D+0.75L-0.75(0.7E)+0.75S"] = d + 0.75 * lv - 0.525 * e + 0.75 * s
      combos["0.6D-0.7E"] = 0.6 * d - 0.7 * e

  ctrl_name = max(combos, key=lambda k: combos[k])
  ctrl_val = combos[ctrl_name]
  min_name = min(combos, key=lambda k: combos[k])
  min_val = combos[min_name]
  abs_ctrl_name = max(combos, key=lambda k: abs(combos[k]))
  abs_ctrl_val = abs(combos[abs_ctrl_name])

  metrics: dict[str, Any] = {
      "method": method,
      "controlling_combo": ctrl_name,
      "controlling_value": round(ctrl_val, 4),
      "min_combo": min_name,
      "min_value": round(min_val, 4),
      "abs_controlling_combo": abs_ctrl_name,
      "abs_controlling_value": round(abs_ctrl_val, 4),
      "combinations": {k: round(v, 4) for k, v in combos.items()},
  }
  margins: dict[str, Any] = {}
  violations: list[str] = []
  warnings: list[str] = []

  if params.get("reported_controlling") is not None:
    rep_c = str(params["reported_controlling"]).strip()
    rep_norm = rep_c.replace(" ", "").lower()
    ok_names = {ctrl_name.replace(" ", "").lower(), abs_ctrl_name.replace(" ", "").lower()}
    if rep_norm not in ok_names:
      violations.append(
          f"CONTROLLING_COMBO_MISMATCH:reported={rep_c} expected={ctrl_name}"
      )

  if params.get("capacity") is not None:
    cap = _to_float(params["capacity"], "capacity")
    if cap <= 0:
      raise ValueError("capacity must be > 0")
    demand_env = abs_ctrl_val if include_rev else max(0.0, ctrl_val)
    dcr = demand_env / cap
    max_dcr = _to_float(params.get("max_dcr", 1.0), "max_dcr")
    metrics["dcr"] = round(dcr, 5)
    _check_upper_limit("dcr", dcr, max_dcr, round_digits, margins, violations, warnings)

  return _result(
      "load_combinations",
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
    "cost_lcc_reconcile": _check_cost_lcc_reconcile,
    "hvac_fire_cfd": _check_hvac_fire_cfd,
    "hydraulics_shoring": _check_hydraulics_shoring,
    "load_combinations": _check_load_combinations,
}

VALID_CHECK_TYPES = tuple(_HANDLERS)

CHECK_PARAM_HINTS: dict[str, str] = {
    "units_convert": "value, from_unit, to_unit",
    "mechanical_hydronics": (
        "heat_load_kw (or heat_load+heat_load_unit), dt_c (or dt_f), "
        "pipe_id_m|pipe_id_mm|pipe_id_in, [max_velocity_m_s, reported_mass_flow_kg_s, reported_velocity_m_s]"
    ),
    "electrical_feeder": (
        "voltage_v, load_kw|load_kva|current_a, [phases, power_factor, continuous_factor, parallel_sets, "
        "base_ampacity_a, temp_derate, bundling_derate, length_m|length_ft, r_ohm_per_km|r_ohm_per_kft, "
        "x_ohm_per_km|x_ohm_per_kft, max_vd_pct, upstream_vd_pct, separately_derived, max_cumulative_vd_pct, "
        "branch_loads_kw, reported_total_kw, phase_currents_a, transformer_kva, transformer_z_pct, "
        "breaker_aic_ka, bus_rating_a, main_breaker_a, pv_inverter_a, pv_breaker_a]"
    ),
    "structural_equilibrium": (
        "forces_kn ([[fx,fy(,fz)],...]) | moments_kn_m | diaphragm_shear_kn+diaphragm_length_m | "
        "demand+capacity | diaphragm_span_m+diaphragm_width_m(+uniform_load_kn_m) | span_mm+deflection_mm+max_deflection_ratio"
    ),
    "civil_datum_geotech": (
        "datum_offset_m+local_elevations_m+reported_datum_elevations_m | footing_invert_m+groundwater_elev_m | "
        "q_applied_kpa+q_ult_kpa | settlement_mm+max_settlement_mm | compaction_pct+min_compaction_pct"
    ),
    "cad_clearance_continuity": (
        "segments:[{id|name, p0|start:[x,y(,z)], p1|end:[x,y(,z)], radius_m}], "
        "obstacles:[{id|name, min:[x,y(,z)], max:[x,y(,z)] | bbox:[min,max]}], "
        "[min_clearance_m, continuity_tol_m, origin_shift]"
    ),
    "cost_lcc_reconcile": (
        "items:[{id, qty, unit_cost, reported_ext}] (+reported_subtotal, tax_pct, markup_pct, contingency_pct, reported_grand_total) | "
        "alternatives:[{name, capex, annual_om, discount_rate, study_years, annual_energy_kwh, energy_rate_usd_kwh, salvage_value, reported_lcc}] | "
        "capex+discount_rate+study_years"
    ),
    "hvac_fire_cfd": (
        "hrr_kw+cell_size_m (+velocity_m_s, dt_s, min_ratio, max_ratio) | flush_velocity_m_s+pipe_id_m | "
        "(vol_flow_m3_s|gpm)+(head_m|head_ft)+efficiency | npsh_a_m+npsh_r_m | "
        "wind_from_deg_cw_north (+wind_speed_m_s, reported_flow_vec:[vx,vy])"
    ),
    "hydraulics_shoring": (
        "weir_coeff+crest_length_m+head_m | dam_top_elev_m+wse_elev_m | "
        "manning_n+area_m2+wetted_perimeter_m+slope | "
        "phi_deg+wall_height_m+gamma_kn_m3 (+water_height_m, gamma_sat_kn_m3, surcharge_kpa) | "
        "resource_intervals:[{id,start,end,demand}]+resource_cap"
    ),
    "load_combinations": (
        "method:'LRFD'|'ASD', D, L, Lr, S, R, W, E, [include_reversals, reported_controlling, capacity, max_dcr]"
    ),
}


def run_engineering_check(check_type: str, params: dict[str, Any] | None) -> dict[str, Any]:
  """Runs a deterministic discipline verification check with zero LLM cost."""
  key = (check_type or "").strip().lower()
  handler = _HANDLERS.get(key)
  if handler is None:
    res = _result(
        key or "(unknown)",
        violations=[
            f"UNKNOWN_CHECK_TYPE:expected one of {', '.join(VALID_CHECK_TYPES)}"
        ],
    )
    res["valid_check_types"] = list(VALID_CHECK_TYPES)
    return res
  hint = CHECK_PARAM_HINTS.get(key, "")
  if not isinstance(params, dict):
    res = _result(key, violations=["INVALID_PARAMS:params must be a JSON object"])
    res["expected_params"] = hint
    return res
  try:
    out = handler(params)
  except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
    res = _result(key, violations=[f"INVALID_PARAMS:{exc}"])
    res["expected_params"] = hint
    return res
  if (
      out.get("ok") is True
      and not out.get("metrics")
      and not out.get("hard_gate_violations")
      and not out.get("warnings")
  ):
    res = _result(
        key,
        violations=[
            "NO_RECOGNIZED_PARAMS:none of the supplied keys matched this check_type"
        ],
    )
    res["expected_params"] = hint
    return res
  return out
