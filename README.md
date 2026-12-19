# ple-fact-verify

Autonomous engineering agent harness for **Physical-Engineering’s Last Exam (PLE)**.

## Architecture Overview

`ple-fact-verify` is a single-model, protocol-native WebSocket harness designed around PLE's hard-gate scoring structure (`s = 0.4p + 0.6 G O'`), where a single hard constraint violation, export defect, or obsolete revision caps item score at `0.4`.

1. **Zero-Turn Container Pre-Flight (`ple_agent/audit.py`)**: Runs a bounded (<2s) read-only inventory of `workdir`, installed Python/CLI engineering packages, and disk space before turn 1.
2. **Path A — Check Derivation & Single-Source Fact Ledger (`ple_agent/state.py`)**: Extracts explicit vs. assumed requirements and tracks governing engineering facts with provenance, revision authority, competing readings, and transitive dependency invalidation (so updating a governing revision marks downstream values stale and flags lingering obsolete values on export).
3. **Path B — Feasibility-First Solving & Atomic Delivery (`ple_agent/tools.py`)**: Writes valid baseline deliverables atomically (same-directory temp + POSIX `mv`), snapshots verified candidates outside deliverable paths (`/tmp/.ple_scratch_<sid>`), guards against duplicate state-mutating MCP actions on retry, and detects no-progress loops.
4. **Deterministic Reopened-Deliverable Export Audit (`ple_agent/audit.py`)**: Zero-LLM-token check reopening every file on disk to catch missing files, symlinks, >95 MiB files, XLSX formula errors (`#REF!`, `#DIV/0!`, etc.) and stale `None` formula caches, corrupted ZIPs and nested members, unreadable PDF/DOCX files, unresolved placeholders, IFC/DXF/JSON/CSV/PY parse failures, and superseded revision values.
5. **Continuous Discipline Experts (`ple_agent/experts.py`)**: Semantic instruction-driven routing (never task IDs or fingerprints) activates concise domain guidance and a zero-LLM-token, read-only `engineering_check` tool with 10 deterministic handlers (`units_convert`, `mechanical_hydronics`, `electrical_feeder` including 3-phase unbalance/AIC/NEC 705.12 120%, `structural_equilibrium` including chord/deflection, `civil_datum_geotech`, `cad_clearance_continuity`, `cost_lcc_reconcile`, `hvac_fire_cfd`, `hydraulics_shoring`, `load_combinations`) shared by both Solver and Blind Verifier with exact/post-rounding checks and `<5%` borderline margins.
6. **Fresh Blind Verifier & Value-of-Information Repair (`ple_agent/workflow.py`)**: Runs in a fresh read-only conversation that extracts high-consequence hard gates before reading the solver summary, reopens deliverables independently, and triggers bounded targeted repair only on high-consequence defects (`[HARD_GATE_FAIL]`, `[EXPORT_DEFECT]`, `[REVISION_CONFLICT]`, `[AMBIGUITY_FLIP]`, stale dependent facts) with automatic snapshot rollback if an edit regresses deterministic checks.
7. **Multi-Provider Streaming Client (`ple_agent/client.py`)**: Works unchanged across all 11 Google-sponsored models (`google-cloud/gemini-4-neon`, `google-cloud/claude-opus-5-5`, `google-cloud/gemini-4-carbon`, `google-cloud/gemini-4-hydrogen`, etc.) with Claude ephemeral cache breakpoints and signed `thinking_blocks`, Gemini `extra_content` thought signatures, gateway-default maximum reasoning (`REASONING_EFFORT="default"`), and deadline-aware retry/compaction.

## Configuration (`submission.yaml` `env:`)

- `HARNESS_MODE`: `"fact_verify"` (default), `"simple_review"` (solver + 1 fresh blind review), or `"single"` (solver baseline)
- `REASONING_EFFORT`: `"default"` (defers to gateway maximum: `high` on Gemini 4 and gpt-oss, `max` on Claude Opus 5.5 and GLM 5.2), or `"low"`, `"medium"`, `"high"`, `"max"`
- `MAX_OUTPUT_TOKENS`: `"32000"`
- `COMPACT_AT_TOKENS`: `"220000"`
- `MAX_REPAIR_ROUNDS`: `"2"`
- `VERIFY_MIN_BUDGET_SEC`: `"900"`
- `BLIND_SPEC_FIRST`: `"1"`
- `PREFLIGHT_PROBE`: `"1"`
- `DISCIPLINE_EXPERTS`: `"1"`
- `ADAPTIVE_EFFORT`: `"0"`
- `MAX_TURNS_PER_PHASE`: `"120"` (optional safety cap)

## Reproduction & Verification Commands

From the sibling official [`google-research/ple`](https://github.com/google-research/ple) repository (on Linux or WSL 2 with Docker, `uv`, `harbor==0.20.0 --with websockets`, `HF_TOKEN`, and local `kit/model_proxy` running):

```bash
uv run python -m kit check ../my-harness --cancel-test --rebuild
uv run python eval/run.py ../my-harness --env-file local.env
uv run python -m kit artifacts ../my-harness
git -C ../my-harness add -A && git -C ../my-harness commit -m "frozen harness and dev artifacts"
uv run python -m kit check ../my-harness --cancel-test --rebuild
uv run python -m kit artifacts ../my-harness
git -C ../my-harness rev-parse HEAD
```

## License

- Software and harness code: **Apache License 2.0** (see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE)).
- Documentation and accompanying writeups: **CC BY 4.0**.
