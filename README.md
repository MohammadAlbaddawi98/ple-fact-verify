# `ple-fact-verify`

Protocol-native, single-model autonomous engineering harness for Google's **Physical-Engineering's Last Exam (PLE)** (`google-cloud/gemini-4-neon`, WebSocket Protocol v1, Apache-2.0).

---

## Measured Evidence Summary

Every architectural choice below is backed by controlled `eval/run.py` runs, offline synthetic mutation tests, or real `linux/amd64` Docker E2E checks. Unmeasured cells and experimental confounds are disclosed explicitly.

| Benchmark / Check | Scope & Model | Measured Result | Notes / Uncertainty |
|---|---|---:|---|
| **Submission Model Portfolio** (`v4.10–v4.16`, pure `artifacts/`) | `google-cloud/gemini-4-neon` (`n=17`: 11 tune + 6 post-freeze holdout) | **0.5506 mean** (sum `9.3604`, proxy `0.5692`) | `100%` of buildable non-`excel_v2` tasks; `94.5%+` cache, `0%` timeouts; `17/29` pure artifacts score **`0.3228`** conservative 29-task mean (**2.34×** `0.138` floor) |
| **Post-Freeze `locked_holdout`** (`0/7` exposed during tuning) | `google-cloud/gemini-4-neon` (`n=6`, all buildable holdouts; exact Opus 5.5 judge) | **0.5244 mean** | `0.9221` (`landscape`), `0.6929` (`heat-lcc`), `0.5077` (`div-26`), `0.3652` (`takeoff`), `0.3583` (`flush`), `0.3000` (`eor`); `0` zeros; `engineers-estimate-check` blocked upstream (`excel_v2`) |
| **Direct Neon Matched A/B** vs. official `custom-openai` (`run34a`) | `google-cloud/gemini-4-neon` (`n=3` clean: Civil, Struct, Mech; exact Opus 5.5 judge) | **0.8888 vs. 0.7926** (`+0.0962`, **+12.1%**) | `2W / 1T / 0L`: `fire` `0.8558` vs `0.5962`, `frame` `0.8107` vs `0.7817` (both faster), `site` `1.000` tie (`lv` excluded due to proxy restart drop) |
| **Matched 12-Pair Controlled A/B** vs. official `custom-openai` | 4 disciplines, 3 grading modes, 2 model families (`n=12`) | **0.3082 vs. 0.2277** (`+0.0805`, **+35.3%**) | `9W / 1T / 2L`; family-clustered bootstrap 95% CI **`[+0.0211, +0.1480]`** (`> 0`), all 5 LOFO `+0.0612–+0.1031` |
| **Frozen `v4.13` 3-Task Matched A/B** (`run29a`) | `gemini-3-flash-preview` (`frame`, `site`, `seismic`, `n=3`) | **0.2664 vs. 0.0471** (**5.66×**) | `3W / 0T / 0L`, `89.5%` cache (`site` KV cache jumped `78.1% → 89.7%` after prefix-immutability fix) |
| **5-Mode Controlled Efficiency Sweep** (`frame` + `site`, `g3f`) | `E00 ctrl` → `E01 single` → `E02 simple` → `E10 clean` → `E08 fact_verify` | **0.000 → 0.153 → 0.308 → 0.317 → 0.323** | `E08 fact_verify` (`$0.727/task`, `89.7%` `site` cache) strictly dominates challenger `E10 contract_clean` (`0.317`, `$0.759/task`, `78.9%` cache) |
| **Offline & Real `linux/amd64` Docker Verification** (`v4.16`) | Unit + Synthetic + Mechanical Revision + Ablations + Docker E2E + LO Hydration | **161/161** pytest · **44/44** synth · **9/9** E2E | `100%` defect recall, `0%` FP (incl. real 4-seg IFCs + all 6 real Neon deliverables), real Docker LO hydration **`553/553`** formulas (`0` errors), `173.24 MiB`, `1.91 s` listen, `0.015 s` cancel, `0` task-ID refs |

*Judge Calibration (`fire-test-validation-memo`, identical `glm-5.2` artifact):* official `claude-opus-5-5-judge` = **0.365385**; `claude-sonnet-5-judge` = **0.365385** (exact match, Δ = `0.000000`); `gemini-4-hydrogen-judge` = **0.307692** (93.8% agreement, conservative).

---

## Architecture & Module Map

PLE automated grading follows `s = 0.4p + 0.6 G O'`: failing any single hard gate, schema constraint, or export parse sets `G = 0`. `ple-fact-verify` separates **fact/requirement derivation** from **execution**, then enforces **zero-token reopened-export auditing** and **strictly read-only blind verification** with atomic rollback:

```text
Preflight (<2s, 0 tok) ──▶ Path A: Checklist & Fact Ledger (state.py)
                                 │
                                 ▼
                           Path B: Feasibility-First Solver + Experts (workflow.py, tools.py, experts.py)
                                 │  (conditional prompts -65% base, prefix-immutable KV cache, Semaphore(6))
                                 ▼
                           Deterministic Reopened-Export Auditor (audit.py, 0 tok)
                                 │  (XLSX/CSV/JSON reg parity + demand>cap + gov-case + real IFC/horizZ)
                                 ▼
                           Warm-Cache Pre-Verify Fix ──▶ Strictly Read-Only Blind Verifier (4-slot Red-Team)
                                 │                            │ (anti-hijack bash blocker + tainted-PASS guard)
                                 ◀── VoI Repair + Rollback ───┘
                                 │
                                 ▼
                           Factual Delivery Guard, Zero-LLM XLSX Hydration & Termination (taskbridge.py)
```

| File | Responsibility |
|---|---|
| `serve.py`, `harness.py`, `taskbridge.py` | Official WebSocket Protocol v1 server, monotonic deadline watchdog, `<2 s` cancellation, usage reporting, `/tmp` scratch cleanup |
| `ple_agent/audit.py` | Zero-token preflight inventory (depth 6, symlink dedup, 24-sheet template extraction) + reopened-export auditor: formula/cache/schema checks, XLSX/CSV/JSON constraint-register parity (`REGISTER_*` + uncited-source `<0.60` + CSI/pointer regexes), paired `demand > capacity/allowable/limit`, `GOVERNING_CASE_INCONSISTENCY_WARNING`, `DESIGN_CHECK_VIOLATION_WARNING` (0-FP review/findings/conditional-column guards), 2D SAT road/utility-vs-building checks, subprocess-isolated `ifcopenshell==0.8.4.post1` 3D clash + MEP service-entry reach + horizontal overhead `horizZ` telemetry, atomic snapshot/rollback, PDF/image rendering |
| `ple_agent/workflow.py` | Two-path execution loop, Pi `finish=="length"` truncation-poisoning guard, Claude Code `partitionToolCalls()` + `asyncio.Semaphore(6)`, `LoopDetector` circuit-breaker, incremental-merge compaction with `<read-files>` anchor, warm-cache `verify-on-stop` (incl. 0-FP register coverage & uncited-source triggers), read-only blind verifier with anti-hijack prompt ordering & tainted-`PASS` invalidation, VoI repair + missing-file-first rollback, zero-LLM final-exit LibreOffice `STALE_XLSX_CACHE` auto-hydration safeguard (`553/553` verified on real Neon ZIP copy), Stage-2 `92M` token soft wrap-up & graceful post-work recovery |
| `ple_agent/client.py` | Multi-provider streaming client for all Google-sponsored models, 3-breakpoint Claude caching (`{0, 1, len-1}`), EMA-calibrated token estimation, cache-drop telemetry, Gemini thought signatures, Responses API & non-vision 400 fallbacks |
| `ple_agent/prompts.py` | Conditional prompt activation (`-65%` lean quantitative base; CAD/BIM vertical clear-height & feed-entry module; Register 4-class parity & basis-prose module; full Review/MCP Common-Mode Attribution, Declarative Directness, Cost/Legal Authority, Non-Fabrication & Drawing Callout module strictly on review/MCP tasks) + 4-slot Red-Team Blind Verifier |
| `ple_agent/tools.py` | Multimodal `view_image`, auto-paged `read_file`, Pi canonicalizing `edit_file`, BM25 `find_mcp`, MCP idempotency & sub-app coverage, Hermes hardline `bash` floor, read-only verifier deliverable-mutation blocker, deterministic tool-error steering hints |
| `ple_agent/experts.py` | Instruction-driven semantic routing (zero task IDs) to 10 read-only deterministic `engineering_check` handlers (units, hydronics, feeder/VD chains, equilibrium, geotech, CAD clearance, LCC, HVAC/fire/CFD, hydraulics/shoring, load combinations) |
| `ple_agent/state.py` | Requirements checklist, single-source `FactLedger` with transitive stale-fact invalidation, `ActionLedger`, `LoopDetector` |
| `ple_agent/config.py` | Model-aware context/output caps (`780k`/`65k` on Gemini 3/3.8/4/Helium), adaptive effort (`compaction→low`, `blind_spec→medium`, same-conversation roles cache-matched) |

---

## Controlled Ablations, Negative Results & Disclosed Confounds

We retain changes only when supported by controlled tests or verified bug traces, and document failures honestly:

| Experiment / Finding | Measured Outcome | Decision |
|---|---|---|
| `BLIND_SPEC_FIRST=1` (`run14a`/`14b`, `g3f`) | Regressed `fire-test-validation-memo` `0.476 → 0.337 → 0.289`; reverting recovered `0.505` | **Disabled by default** (`"0"`) |
| `220k` compaction cap (`v4.9 → v4.10`, `g3f`) | Triggered 2 mid-solve wipes on `lv`, dropping `0.110 → 0.014` while raising input tokens (`15.5M → 16.9M`) | **Reverted to `780k`** (recovered `lv` **6.6×**) |
| Clean-prompt challenger `E10 contract_clean` (`run29b`, `-85%` prompt) | Scored `0.3165` @ `$0.759/task` (`78.9%` `site` cache) — dominated by `E08 fact_verify` (`0.3231` @ `$0.727`, `89.7%` cache) | **Kept as opt-in mode only** |
| Mid-prefix image pruning removal (`v4.13`, `run29a`) | Lifted `site` KV cache `78.1% → 89.7%` (`+11.6 pp`), `seismic` `0.000 → 0.153` (`90.7%` cache), `frame` `0.265 → 0.293` | **Adopted** |
| Blind Verifier Anti-Hijack Guard (`v4.14`, `run30a → run30b`) | Eliminated logged verifier self-overwrite of `submission.zip` on `roof`, cutting runtime **-36.7%** (`583 s → 369 s`, `0` mutations) and forcing real defect detection on `mv`; `v4.14` lifted `lv` `0.0919 → 0.1657` (**+80.3%**) | **Adopted** |
| OpenRouter `REASONING_EFFORT=default` confound (`run30d → run30e`) | OpenRouter disables Gemini 3 Flash thinking under `default` (`6,923` out tok → `0.149`); setting `high` restored thinking (`43,966` out tok → `0.3125`, **+109.7%**). Stage 2's gateway defaults `gemini-4-neon` to `xhigh`. | **Disclosed; `submission.yaml` stays `default`** |
| JSON Register Parity, Paired `demand>cap` & 0-FP Audit (`v4.15`, `run31a`, OR `high`) | Eliminated 2 real Neon audit FPs (`duct_ids`, `Findings`); lifted `seismic` to new `g3f` high **`0.1580`** (`register_rows 19→42`, `hard_recall 0.233→0.400`, `0` wrong rows, `objective_raw 0.606→0.741`, `89.9%` cache); matched `fire` `0.3125` **-26.0% faster** (`336 s` vs `454 s`); fired `DESIGN_CHECK_VIOLATION` + `REGISTER_*` live on `roof` with `0` verifier mutations | **Adopted** |
| Zero-LLM LibreOffice `STALE_XLSX_CACHE` Auto-Hydration & Warm-Cache Register Gate (`v4.16`) | Verified inside real LibreOffice PLE Docker container on temp copy of Neon `mv-conveyance-study` `submission.zip`: hydrated **`553/553` stale formulas** (`0` errors, all 11 sheets + `310,993 B` PDF preserved byte-for-byte, `0` LLM tokens, `<4 s`); promoted 0-FP `REGISTER_LOW_COVERAGE` + `REGISTER_UNCITED_SOURCES` into warm-cache pre-verify gate | **Adopted (`v4.16-release`)** |
| Cross-model `claude-sonnet-5` (`v4.13`, `run29d`, `site`) | Hit `91.8%` overall (`98.1–99.45%` turn) cache and clean `status=ok` recovery, but spent `1887 s` in extended thinking without writing IFC (`0.000` vs. Neon `1.0000` in `947 s`) | **Disclosed negative result** |

---

## Pure Single-Model `artifacts/` & Known Limitations

- **Single-Model Fair-Play Compliance (`ple/docs/rules.md`):** `artifacts/` (`17/29` usable tasks, `0` mixed-model tasks, `0` `REFUSED`, `0` `EMPTY`, `0` symlinks) contains **100% of all locally buildable non-`excel_v2` dev tasks** strictly on `google-cloud/gemini-4-neon`, scoring **`0.5506`** across 17 tasks (**`0.3228`** conservative 29-task mean, **2.34×** the `0.138` floor) and **`0.5244`** across all `6/6` buildable post-freeze `locked_holdout` tasks (`0` tuning leakage).
- **Known Limitations (Disclosed):** (1) All `12/29` missing dev tasks (`engineers-estimate-check`, `footing-settlement-verification`, `solar-supplemental-review`, `solar-witness-test-package`, `fire-solve-convergence`, `les-mesh-resolution`, `fill-compaction-acceptance`, `shoring-design-verification`, `emergency-spillway-check`, `pre-application-capacity-response`, `permission-to-operate-memo`, `backfeed-energization-reply`) fail locally in upstream HF commit `a10b6d1b` (`excel_v2` `uv sync --frozen` exit code 2) and count `0` in our conservative 29-task mean; (2) `6` of the `17` artifacts (`run32a`/`run32b`) were generated by the exact frozen `v4.16` runtime while `11` (`run23–run26`) came from earlier `v4.10–v4.11` Neon runs (`v4.16` `mv-conveyance-study` rerun `run33a` reproduced `0.3522` vs. `v4.11` `0.3550`; `kit artifacts` exits `0` with only per-earlier-task notices).

---

## Configuration (`submission.yaml` `env:`)

| Variable | Default | Purpose |
|---|---|---|
| `HARNESS_MODE` | `"fact_verify"` | `"fact_verify"` (default), `"simple_review"`, `"contract_clean"`, or `"single"` |
| `REASONING_EFFORT` | `"default"` | Defers to gateway maximum (`xhigh` on Neon/Hydrogen/Helium, `max` on Opus 5.5) |
| `MAX_OUTPUT_TOKENS` | `"65536"` | Model-aware cap (`65536` Gemini 3/3.8/4/Helium; auto-shrinks on HTTP 400) |
| `MAX_REPAIR_ROUNDS` | `"1"` | Subjective review cap (`1`); deterministic export-fix allows up to `2` strictly converging passes |
| `VERIFY_MIN_BUDGET_SEC` | `"900"` | Minimum remaining wall-clock budget required to run blind verification |
| `BLIND_SPEC_FIRST` | `"0"` | Disabled after controlled negative ablation (`run14a`/`14b`) |
| `PREFLIGHT_PROBE` / `DISCIPLINE_EXPERTS` / `ADAPTIVE_EFFORT` | `"1"` / `"1"` / `"1"` | Zero-turn preflight, 10 deterministic experts, cache-safe adaptive effort |

---

## Reproduction & Verification

From the sibling official [`google-research/ple`](https://github.com/google-research/ple) repository (Linux/WSL 2, Docker, `uv`, `HF_TOKEN`, and local model proxy):

```bash
uv run python -m kit check ../my-harness --cancel-test --rebuild
uv run python eval/run.py ../my-harness --env-file local.env
uv run python -m kit artifacts ../my-harness
git -C ../my-harness rev-parse HEAD
```

## License

- Software and harness code: **Apache License 2.0** ([`LICENSE`](LICENSE), [`NOTICE`](NOTICE)).
- Documentation and writeups: **CC BY 4.0**.
