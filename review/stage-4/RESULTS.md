# Reviewer results: Exposure stage 4

Revision checked: `723636f` (folder `stage-4/`, `git archive` export, `docker build --no-cache`).
Container limits: `--cpus 2 --memory 3g`. Reviewer checks: `review/stage-4/`.

## Verdict: ACCEPT

No defect found against the stage-4 checklist (S4-1 to S4-17), the regressions (stages 1 to 3, dashboard) or the coordinator rulings G1 to G19.

## Checks

| Check | Result |
|---|---|
| Stage-4 acceptance suite (`review/stage-4/test_stage4_reviewer.py`, after the two corrections in `7d8edba`/`b01e338`) | 75 of 75 |
| Stage-1 regression with stage-4 shapes (`review/stage-4/test_stage1_regression_for_stage4.py`; R22 expects `amended_day` and `withdrawn_day`; restart run via `RESTART_CMD`) | 68 of 68 |
| Stage-2 API suite (`review/stage-2/test_stage2_reviewer.py`) | 96 of 96 |
| Stage-3 suite (`review/stage-3/test_stage3_reviewer.py`) | 41 of 41 |
| Dashboard at 390 and 1280 px (`review/stage-2/test_dashboard_reviewer.py`) | 16 of 16 |
| Stage-2 export imported into stage 4 (`review/stage-4/import_stage2_check_for_stage4.py`; strips `accepted_until` only) | all checks pass |
| Stage-1 export imported into stage 4 (`review/stage-4/import_stage1_check_for_stage4.py`; asserts `accepted_until` is null) | all checks pass |
| Stage-3 export imported into stage 4 (stage-4 suite, `fixtures/stage3_export.json`) | pass |
| Shipped harness, `--stage 4` (`checks3/exp-s4-reviewer-run1`) | stage 4 pass; "claimed stage: 4 on the shipped checks" |
| Isolated harness, `--stage 4 --mode isolated` (`checks3/exp-s4-reviewer-isolated1`) | stage 4 pass; "claimed stage: 4 on the shipped checks" |

Corrections made to the reviewer checks during this run (the service was right in both):
- S4-9: `as_of=9` above the highest accepted day 8 is now expected to be `422`.
- S4-9 and S4-13: package entries now expect `"ecosystem": "plain"`.

## Timing: world_4, default size, seed 1, one at a time

All four profiles complete, each with exit 0, no `WorldError`, no timeout, and the simulator's audit passes. The `known`/`as_of` reads that the audit makes are part of each timed run.

| Profile | Calls | Loss | Slowest request |
|---|---|---|---|
| standard | 13,028 | 264,684,883 | 0.215 s (GET /exposures) |
| shared | 13,311 | 357,566,545 | 0.286 s (POST /plans) |
| staggered | 13,326 | 341,455,425 | 0.246 s (GET /exposures) |
| interrupted | 13,235 | 377,832,213 | 0.283 s (POST /plans) |

Slowest request of each kind across the four runs (max):

| Request | Max |
|---|---|
| GET /advisories/{id} | 0.045 s |
| GET /deployments/{id} | 0.075 s |
| GET /exposures | 0.246 s |
| GET /summary | 0.237 s |
| POST /_test/reset | 0.071 s |
| POST /advisories | 0.199 s |
| POST /advisories/{id}/exploited | 0.207 s |
| POST /advisories/{id}/{id} (amendments and withdrawal; the timing script's kind labels do not know these words) | 0.212 s |
| POST /deployments/{id}/changes | 0.058 s |
| POST /deployments/{id}/scans | 0.083 s |
| POST /freezes | 0.046 s |
| POST /{id} (acceptances; same labelling caveat) | 0.106 s |
| POST /plans | 0.286 s |
| POST /releases | 0.079 s |
| POST /tokens | 0.046 s |
| POST /yanks | 0.045 s |

Every request is under the 0.5 s goal and under the 1 s limit. Largest-size quarters were not timed for stage 4; the coordinator asked for default size.

Raw log: `/tmp/rev-s4-timing.log`. Timing script: `review/stage-4/timing_stage4.py`.
