# Reviewer results: Exposure stage 3

Revision checked: `3759686` (folder `stage-3/`, clean build with `--no-cache`).
Reviewer checks: `review/stage-3/` (acceptance suite, regression bases, import checks, timing script).

## Verdict: REJECT (performance: POST /plans over 1 s)

## Checks that pass on 3759686

| Check | Result |
|---|---|
| Clean image build | builds |
| Stage-3 acceptance suite (`review/stage-3/test_stage3_reviewer.py`) | 41 of 41 |
| Stage-1 regression with stage-3 shapes (`review/stage-3/test_stage1_regression_for_stage3.py`) | 67 pass, 1 skipped |
| Stage-2 API suite (`review/stage-2/test_stage2_reviewer.py`) | 96 of 96 |
| Dashboard suite (`review/stage-2/test_dashboard_reviewer.py`, 390 and 1280 px) | 16 of 16 |
| Import of a stage-2 export (`review/stage-3/import_stage2_check.py`) | all checks pass |
| Import of a stage-1 export (`review/stage-3/import_stage1_check_for_stage3.py`) | all checks pass |
| Shipped harness, `--stage 3` (`checks3/exp-s3-reviewer-run1`) | stage 3 pass; "claimed stage: 3" (stage 4 ran and failed; not reviewed) |
| Isolated harness, `--stage 3 --mode isolated` (`checks3/exp-s3-reviewer-isolated1`) | stage 3: 6 passed; "claimed stage: 3" |

## Timing: FAILED (S3-18, R34, R35)

The simulator (`challenges/exposure/test/world_3.py`) stopped in all six runs at `POST /plans` with `no response within 1 s`:

| Size | Profile | Seed | Result |
|---|---|---|---|
| default | standard | 1 | aborted at POST /plans (no response within 1 s) |
| default | shared | 1 | aborted at POST /plans (no response within 1 s) |
| default | staggered | 1 | aborted at POST /plans (no response within 1 s) |
| largest | standard | 1 | aborted at POST /plans (no response within 1 s) |
| largest | shared | 1 | aborted at POST /plans (no response within 1 s) |
| largest | staggered | 1 | aborted at POST /plans (no response within 1 s) |

No loss figure was produced, because no quarter completed.

Replay of the default standard quarter (seed 1), recording each POST /plans:

| Day | Slots | Plan time |
|---|---|---|
| 47 | 6 | 0.160 s |
| 48 | 6 | 0.167 s |
| 49 | 18 | 0.611 s |
| 50 | 18 | 0.527 s |
| 51 | 18 | 0.744 s |
| 52 | 18 | 1.001 s (over the limit) |

Six of 53 plan requests were over 0.5 s, and the run stopped on the one over 1 s. Plan time grows with `slots`, so the set search (RUN.md: 6 upgrades per set, 20,000 steps per plan) does not hold a plan under the 1 s limit at default size.

## Notes

- Stage-4 material was not read.

---

## Revision 55b8142 (F11 fix): REJECT (rule 4 violated under the work budget)

Checks that pass on 55b8142:

| Check | Result |
|---|---|
| Clean image build | builds |
| Stage-3 acceptance suite | 41 of 41 |
| Stage-1 regression (stage-3 shapes) | 67 pass, 1 skipped |
| Stage-2 API suite | 96 of 96 |
| Shipped harness, `--stage 3` (`checks3/exp-s3-reviewer-run2`) | stage 3 pass; "claimed stage: 3" |
| Isolated harness, `--stage 3 --mode isolated` (`checks3/exp-s3-reviewer-isolated2`) | stage 3 pass; "claimed stage: 3" |

Timing and the cap check: all six world_3 quarters (default and largest, standard, shared and staggered, seed 1) stop with the simulator's rule-4 check, which raises a `WorldError` when a plan leaves slots unused while an exact search finds a set of upgrades that would close an open exposure:

| Size | Profile | Stopped at | Message |
|---|---|---|---|
| default | standard | day 22 | 14 of 18 slots used while `d001 heron lib015 4.0` would close ADV-0001 |
| default | shared | day 24 | 6 of 18 slots used while `d006 plain lib021 1.3.2` would close ADV-0002 |
| default | staggered | day 21 | 17 of 18 slots used while `d001 heron lib015 5.0` would close ADV-0051 |
| largest | standard | day 21 | 17 of 18 slots used while `d005 wren lib010 2.0.0` would close ADV-0050 |
| largest | shared | day 21 | 17 of 18 slots used while `d002 plain lib001 2.0.0` would close ADV-0008 |
| largest | staggered | day 21 | 8 of 18 slots used while `d002 heron lib007 3.2rc1` would close ADV-0005 |

The violating set in each case is one upgrade, so the budget cut a closing set that is cheap to find. The cause is inferred from the pattern: the plan stopped with slots unused. I did not instrument the service to confirm that the budget ran out.

Plan timing before each stop (`POST /plans`, the same runs, recorded per request):

| Quarter | Plans before stop | Max | Mean |
|---|---|---|---|
| default standard | 23 | 0.113 s | 0.048 s |
| largest standard | 22 | 0.132 s | 0.044 s |
| largest shared | 22 | 0.134 s | 0.047 s |
| largest staggered | 22 | 0.151 s | 0.048 s |

These cover days 0 to 22 only. No full quarter completed, so no loss figure exists yet, and the per-kind table for the other requests is not available.
