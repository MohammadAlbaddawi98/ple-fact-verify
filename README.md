# ple-fact-verify

Autonomous engineering agent harness for **Physical-Engineering’s Last Exam (PLE)**.

## Architecture Overview

`ple-fact-verify` (`v4.4`) is a single-model, protocol-native WebSocket harness designed around PLE's hard-gate scoring structure (`s = 0.4p + 0.6 G O'`), where a single hard constraint violation, export defect, or obsolete revision caps item score at `0.4`.

1. **Zero-Turn Container Pre-Flight (`ple_agent/audit.py`)**: Runs a bounded (<2s) read-only inventory of `workdir` (depth 4, up to 100 entries so nested `project/10_drawings/<subdisc>/*` drawings are visible on Turn 1), installed Python/CLI engineering packages, disk space, up to 12 supplied template schemas extracting up to 24 sheets per workbook (`.xlsx`/`.csv`/`.json`, auto-detecting multi-row banner headers on rows 1–6 via `_pick_xlsx_header_row()`, marking `templates/` as `strict=True`, displaying up to 16 sheets/template in Turn-1 context), revision/addenda signals, starter stubs, workspace validator/checker scripts, and compact project-root-relative separated **`source_documents`** (up to 80 active non-archived, non-library files, sibling log series collapsed cleanly and deduplicated against raw `entries`) vs. **`archived_documents`** (up to 25 superseded/cancelled/archive files flagged do-not-cite).
2. **Path A — Check Derivation & Single-Source Fact Ledger (`ple_agent/state.py`)**: Extracts explicit vs. assumed requirements and tracks governing engineering facts with provenance, revision authority, competing readings, and transitive dependency invalidation (so updating a governing revision marks downstream values stale and flags lingering obsolete values on export).
3. **Path B — Feasibility-First Solving, Multimodal Vision & Atomic Delivery (`ple_agent/tools.py`)**: Adds native multimodal **`view_image`** (PNG/JPEG/GIF/WEBP direct read + PDF page render & normalized crop inside the container, standard `image_url` user-turn attachment with non-vision 400 fallback & image compaction pruning), line-numbered **`read_file(offset, limit)`** pagination, parallel `asyncio.gather` batching of strictly read-only non-bash calls, atomic writes (same-directory temp + POSIX `mv`), snapshots outside deliverable paths (`/tmp/.ple_scratch_<sid>`), MCP idempotency guards, nested `mcp_call` unwrapping, and loop detection.
4. **Deterministic Reopened-Deliverable Export Audit (`ple_agent/audit.py`)**: Zero-LLM-token check (120s bounded timeout) reopening every file on disk (and ZIP members) to catch missing files (`PACKAGED_IN_ZIP` / `UNMATCHED_CHECKLIST_PATH` reconciliation), symlinks, >95 MiB files, XLSX formula errors and stale `None` formula caches, multi-row banner-header tables (rows 1–6) for schema/register/item checks, template placeholder rows (`<...>`, `hard or soft`, `LRFD or ASD`), blank required register columns, suffix-normalized strict template-schema conformance (`*_TEMPLATE`/`*_blank`/`*_starter`/`*_example`/`*_sample` matching delivered filenames), multi-sheet item-ID coverage (`XLSX_INCOMPLETE_ITEM_COVERAGE` hard defect, `XLSX_PARTIAL_ITEM_COVERAGE_WARNING`), blank calculation columns (`XLSX_BLANK_CALC_COLUMN_WARNING`), empty strict template tabs (`XLSX_EMPTY_TEMPLATE_SHEET_WARNING`), corrupted ZIPs, unreadable PDF/DOCX files, **`ACTIONABLE_WARNING_CODES`** escalated ahead of informational warnings for Blind Verifier inspection and Repair handover (`REGISTER_LOW_COVERAGE_WARNING`, `REGISTER_NICKNAME_WARNING`, `REGISTER_SINGLE_SOURCE_WARNING`, `REGISTER_POINTER_VALUE_WARNING`, `REGISTER_GENERIC_SCOPE_WARNING`, `REGISTER_UNCITED_SOURCES_WARNING`, `STUB_PDF_WARNING`, `PDF_NO_TEXT`, `NARRATIVE_JSON_ONLY_WARNING`, `STUB_BASIS_WARNING`, `STRAY_SCRATCH_FILE_WARNING`, `IFC_MEP_DISCONNECTED_NETWORK_WARNING`, `IFC_MEP_ISOLATED_SEGMENT_WARNING`, `IFC_CORRIDOR_ROUND_CAP_OVERLAP`), 2D SAT road/corridor vs. `IfcBuilding` footprint checks, host-side AND container-side subprocess-isolated `ifcopenshell` lifecycle (surviving OpenCASCADE `SIGSEGV` crashes even during `ifcopenshell.open()`), SI-metre IFC unit-scale checks (`IFC_UNITS_UNLINKED`, `<0.5 m` / `>5 km`, `<0.10 m` micro-segment), prioritized 3D MEP clash detection up to 500 products at `0.02 m` SI tolerance across expanded structural/rack/sprinkler obstacles (`IFC_MEP_STRUCTURE_CLASH`), non-hard equipment hookup overlap warnings (`IFC_MEP_EQUIPMENT_OVERLAP_WARNING`), `IfcFlowSegment:ObjectType` service keys, `.py` CAD/BIM generator execution with fallback output discovery, JSON graph dangling references, and superseded revision values.
5. **Continuous Discipline Experts (`ple_agent/experts.py`)**: Semantic instruction-driven routing (never task IDs or fingerprints) activates concise domain guidance and a zero-LLM-token, read-only `engineering_check` tool with 10 deterministic handlers (`units_convert`, `mechanical_hydronics`, `electrical_feeder` including cumulative voltage-drop chain reconciliation with separately-derived resets, 3-phase unbalance/AIC/NEC 705.12 120% with optional `pv_breaker_a`, `structural_equilibrium` including chord/deflection, `civil_datum_geotech`, `cad_clearance_continuity`, `cost_lcc_reconcile`, `hvac_fire_cfd` including meteorological wind-FROM bearing vs. downstream EN flow vector checks, `hydraulics_shoring` including Rankine effective-stress submerged earth pressure and sweep-line peak concurrent resource checks, `load_combinations`) shared by both Solver and Blind Verifier with exact/post-rounding checks and `<5%` borderline margins.
6. **Fresh Blind Verifier, Active Source Handover & Convergence-Gated Repair (`ple_agent/workflow.py`)**: Runs in a fresh read-only conversation (with `view_image` + `read_file` pagination + read-only MCP) that withholds solver prose whenever deliverable files exist on disk, surfaces the collapsed `Active Project Source Documents` list, verifier-discovered `Actionable Audit Warnings`, and any `UNQUERIED BY SOLVER` connected MCP servers, protects `tool -> user(view_image)` triplets during compaction, enforces Tri-State evidence/fabrication-gate, AND-vs-OR governance, and **Explicit Declarative Directness** rules alongside unrounded precision and dual deltas, and keeps `MAX_REPAIR_ROUNDS: "1"` for subjective/prose reviews while allowing up to 2 bounded deterministic export-fix passes (`max_turns=10`) **only while** deterministic hard defects are strictly decreasing — with automatic snapshot rollback on any regression.
7. **Multi-Provider Streaming Client (`ple_agent/client.py`)**: Works unchanged across all 11 Google-sponsored models (`google-cloud/gemini-4-neon`, `google-cloud/claude-opus-5-5`, `google-cloud/gemini-4-carbon`, `google-cloud/gemini-4-hydrogen`, etc.) with 30-min reasoning HTTP timeout (`timeout=1800`), non-mutating consecutive-`user` role merging (`normalize_message_roles()`), transient mid-stream retry on `httpx/httpx2.HTTPError` / `OSError` disconnects, Claude ephemeral cache breakpoints on both string and multimodal list content blocks, signed `thinking_blocks`, Gemini `extra_content` thought signatures, token estimation safe against base64 images, `image_url` -> `input_image` Responses API mapping, strictly scoped non-vision 400 image-stripping fallback (preserving vision on unrelated 400 errors), and deadline-aware retry/compaction.

## Configuration (`submission.yaml` `env:`)

- `HARNESS_MODE`: `"fact_verify"` (default), `"simple_review"` (solver + 1 fresh blind review), or `"single"` (solver baseline)
- `REASONING_EFFORT`: `"default"` (defers to gateway maximum: `high` on Gemini 4 and gpt-oss, `max` on Claude Opus 5.5 and GLM 5.2), or `"low"`, `"medium"`, `"high"`, `"max"`
- `MAX_OUTPUT_TOKENS`: `"65536"` (model-aware default in `ple_agent/config.py`: `65536` on Gemini 3/3.8/4, `32000` otherwise; auto-shrinks on 400)
- `COMPACT_AT_TOKENS`: unset in `submission.yaml` — model-aware defaults in `ple_agent/config.py` (`780000` on Gemini 3/3.8/4; `450000` on Claude; `90000` on `gpt-oss`; `160000` otherwise)
- `TOOL_RESULT_CHARS`: `"36000"` (default in `ple_agent/config.py`)
- `MAX_REPAIR_ROUNDS`: `"1"` (evidence-backed default for subjective/rubric reviews; deterministic export-fix passes allow up to 2 strictly converging passes)
- `VERIFY_MIN_BUDGET_SEC`: `"900"`
- `BLIND_SPEC_FIRST`: `"0"` (optional clause-contract pre-pass; disabled by default after controlled negative ablation on `gemini-3-flash-preview`)
- `PREFLIGHT_PROBE`: `"1"`
- `DISCIPLINE_EXPERTS`: `"1"`
- `ADAPTIVE_EFFORT`: `"1"`
- `LOG_LEVEL`: `"info"`
- `MAX_TURNS_PER_PHASE`: `"280"` (`max_verifier_turns=36`, `max_repair_turns=50` defaults in `ple_agent/config.py`)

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
