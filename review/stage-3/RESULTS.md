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

---

## Revision f161706 (F12 fix): ACCEPT, with timing note

Clean build: `docker build --no-cache` of `stage-3/` at f161706. The container ran with `--cpus 2 --memory 3g`.

| Check | Result |
|---|---|
| Stage-3 acceptance suite (`review/stage-3/test_stage3_reviewer.py`) | 41 of 41 |
| Stage-1 regression, stage-3 shapes, with restart (R10 run via `RESTART_CMD`) | 68 of 68 |
| Stage-2 API suite (`review/stage-2/test_stage2_reviewer.py`) | 96 of 96 |
| Shipped harness, `--stage 3` (`checks3/exp-s3-reviewer-run3`) | stage 3 pass; "claimed stage: 3" (stage 4 ran and failed; not reviewed) |
| Isolated harness, `--stage 3 --mode isolated` (`checks3/exp-s3-reviewer-isolated3`) | stage 3 pass; "claimed stage: 3" (stage 4 failed; not reviewed) |

### World_3 quarters, one at a time, seed 1 (fresh container, `timing_stage3.py`)

All six complete. The simulator's own rule-4 check and audit pass at every plan. No `WorldError` and no timeout occurred.

| Size | Profile | Calls | Loss | Slowest request | Slowest POST /plans |
|---|---|---|---|---|---|
| default | standard | 8858 | 224,254,905 | 0.312 s (POST /plans) | 0.312 s, mean 0.092 s |
| default | shared | 9078 | 321,947,473 | 0.249 s (POST /plans) | 0.249 s, mean 0.085 s |
| default | staggered | 9193 | 315,087,379 | 0.141 s (POST /plans) | 0.141 s, mean 0.065 s |
| largest | standard | 23013 | 1,108,244,815 | 0.323 s (POST /plans) | 0.323 s, mean 0.140 s |
| largest | shared | 23985 | 1,238,329,944 | 0.312 s (POST /plans) | 0.312 s, mean 0.091 s |
| largest | staggered | 23890 | 1,241,320,543 | 0.256 s (POST /plans) | 0.256 s, mean 0.093 s |

Per-kind timing for the default standard quarter (max / mean):

| Request | n | max | mean |
|---|---|---|---|
| GET /advisories/{id} | 400 | 0.044 s | 0.042 s |
| GET /deployments/{id} | 3000 | 0.047 s | 0.041 s |
| GET /exposures | 1016 | 0.194 s | 0.008 s |
| GET /summary | 15 | 0.049 s | 0.045 s |
| POST /_test/reset | 1 | 0.010 s | 0.010 s |
| POST /advisories | 400 | 0.047 s | 0.038 s |
| POST /advisories/{id}/exploited | 38 | 0.047 s | 0.040 s |
| POST /deployments/{id}/changes | 94 | 0.047 s | 0.039 s |
| POST /deployments/{id}/scans | 2921 | 0.058 s | 0.042 s |
| POST /freezes | 26 | 0.045 s | 0.042 s |
| POST /plans | 90 | 0.312 s | 0.092 s |
| POST /releases | 825 | 0.048 s | 0.041 s |
| POST /tokens | 10 | 0.045 s | 0.044 s |
| POST /yanks | 23 | 0.045 s | 0.037 s |

Per-kind figures for the other five quarters are in `/tmp/rev-s3-f16-timing.log`. The largest standard quarter (slowest POST /plans overall, 0.323 s) has these values: GET /exposures max 0.167 s, POST /plans max 0.323 s mean 0.140 s, all other kinds at or under 0.058 s.

### Cap / rule-4 finding

The three default-size cases from the 55b8142 rejection (standard seed 1 day 22, shared seed 1 day 24, staggered seed 1 day 21) no longer stop the simulator. All six quarters run to the end with the rule-4 check passing. I did not log the individual upgrade added on those days, so "each added upgrade appears" is shown by the simulator passing those days, not by a per-upgrade log.

### Timing note

The slowest `POST /plans` at default size is 0.312 s, which is under 0.5 s and under the 1 s limit. The coordinator's F11 target was "about 0.3 s", so this is slightly over that wording. Recorded as a note, not a defect.
