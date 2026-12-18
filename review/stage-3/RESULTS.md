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
