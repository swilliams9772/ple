# Failures

Every failure seen during development, kept even when fixed. Official dev-set
failures go here too once runs exist (from `research/ledger.jsonl`).

| # | Where | What happened | Cause | Status |
|---|---|---|---|---|
| F1 | vt selftest | `checks.balance` and `graph.dijkstra` called with wrong argument formats | self-test written against the wrong API | fixed |
| F2 | vt.reconcile | unit conversion used keys `units.evaluate` does not return | wrong assumption about the units API | fixed (`unit_factor`, temperature special case) |
| F3 | vt.ifc.check | property names 18-25 chars long reported as invalid GUIDs | GUID check applied to non-rooted entities | fixed (`is_root`) |
| F4 | docs_local PDF words | "P-101" split into "P" and "-101" | tight glyph boxes put the hyphen off the baseline | fixed (loose char boxes) |
| F5 | docs_local rotated PDFs | crops and word positions wrong on /Rotate 90/180/270 | page size swapped twice; boxes in unrotated user space | fixed (`frac_box` per rotation), verified on all four |
| F6 | docs_local rotated PDFs | one display line per word | lines grouped in display space | fixed (group in user space) |
| F7 | harness wrap-up | correct short final answer ("done") replaced by a wrap-up summary | wrap-up ran unconditionally | fixed (D9) |
| F8 | e2e 13 MB write | test timed out | mock SSE chunks too small (test double, not the harness) | fixed in mock |
| F9 | kit cancel stage | stage needs the harness still busy at 45 s; mock finished early | mock policy | fixed in mock (unrecognized tasks keep working) |
| F10 | kit check, model stage | `URLError: Connection timed out` through the egress proxy | VM: legacy iptables FORWARD DROP on bridge networks | fixed on the VM only (D13) |
| F11 | randomized tests | IFC duplicate-id corruption case not detected | test inserted the entity after `END-ISO`, outside DATA | test fixed; checker was right |
| F12 | vt.xlsx / vt.docx | ResourceWarning: unclosed files | `open(...).read()` without close | fixed |
| F13 | original Veritas 2.0 | `kit check`: files WARN, submission.yaml not at repo root | original layout | addressed by D1 |
| F14 | original vs new under mock | the mock's scripted policy does not parse the original's JSON-wrapped prompt; it falls back to a slow loop | test double is tailored to the new prompt format; in the kit run the original then sent `done` after 0 protocol requests (smoke FAIL, `research/kit_check_original_mock_model.log`) | **not a harness verdict**; the comparison needs a real model |
| F15 | kit check, artifacts stage | `[WARN] artifacts: no artifacts/ yet` | needs an official dev run with the real model | **open blocker** (needs authorization + credentials) |
| F16 | vt.dxf extents | rotated block inserts over-estimated (4.46 units on one case) | block bounding-box corners were transformed instead of the geometry | fixed: geometry transformed through nested inserts; exact for circles/arcs under any affine transform |
| F17 | vt.dxf extents | arcs spanning past 360 deg missed extreme points | candidate angles did not cover the whole sweep | fixed; 3,000 random affine arcs agree with 20k-point sampling to 5e-8 x radius |
| F18 | vt.dxf check | `$HANDSEED` reported below the largest handle | the header's own `$HANDSEED` value (group 5) was counted as a handle | fixed |
| F19 | DXF cross-check reference | ezdxf bounding boxes for ARC/ELLIPSE exceed the true curve (e.g. 159.02005 vs exact 159.01983) | ezdxf's bbox approximates curves | not ours; reference uses ezdxf's dense vertices / analytic sampling for curves |
| F20 | vt.dxf dimensions | dimension value empty for ezdxf R2018 files | group 42 (measurement) not written | fixed: rendered block text, else value from definition points; 101 random dims match ezdxf's get_measurement() |
| F21 | live model (Helium) | HTTP 503 "model is currently experiencing high demand" on 6 of 8 direct calls; kit smoke took 402 s | provider overload on the free tier | `llm.py` already retries 503 with backoff; kit stages passed. Use `--trials 1` for free-tier dev runs |
| F22 | dev dataset | `eval/run.py` refused: GatedRepoError | dataset is gated; no HF_TOKEN | resolved 2026-12-22: token stored outside git; all 29 dev tasks downloaded into the kit cache |
| F23 | live probes (Helium) | beam probe: no files after 694 s / 733 s; plan probe: no files after 1,885 s | Google AI Studio free tier allows 20 `gemini-helium` requests per day per project (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`); the quota ran out after 3 turns. Not a harness logic fault | free Helium cannot run even one full task; probes rerun once quota or a different model is available |
| F24 | llm.py retries | spent about 6 min retrying a 429 whose body said "retry in 23h9m" | retry ignored provider hints | fixed: `retry_hint()` reads `retryDelay` / "retry in ..." / per-day quota; a hint longer than the remaining deadline stops at once, a short one is waited out. `tests/test_llm_quota.py` |
| F25 | VM tooling | official `eval/run.py`: "Harbor is not installed", then every trial `RuntimeError` from `docker compose` | Harbor 0.20.0 and the Docker Compose v2 plugin were missing on this VM | VM-only fix: `uv tool install harbor==0.20.0 --with websockets`; `apt-get install docker-compose-v2` |
| F26 | zip validation | a corrupt DXF or an unclosed Markdown fence inside a zip was not reported | `check_zip` only recursed into py/json/xlsx/docx/pdf/ifc/csv | fixed: zip members of the common deliverable types are checked, with a size cap. `tests/test_formats.py` |
