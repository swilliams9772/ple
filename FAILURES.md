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
