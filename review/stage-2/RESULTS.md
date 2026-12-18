# Reviewer results: Exposure stage 2

Revision checked: `d4d1c0145cf8ea577b3e8d1e57af4a87f55f8046` (folder `stage-2/`, clean build with `--no-cache`).
Reviewer checks: `review/stage-2/` (API suite, dashboard suite, stage-1 regression copy, import check, timing script).

## Verdict: ACCEPT

Every check I ran passes, and I found no unmet checklist line. One item is verified only in the source, not in a screenshot: the loading state (see Notes).

## Checks run on d4d1c01

| Check | Result |
|---|---|
| Clean image build | builds |
| Stage-2 API suite (`review/stage-2/test_stage2_reviewer.py`) | all pass |
| Stage-1 regression copy (`review/stage-2/test_stage1_regression_for_stage2.py`) | 67 pass, 1 skipped (restart check, needs RESTART_CMD) |
| Dashboard browser suite (`review/stage-2/test_dashboard_reviewer.py`, 390 px and 1280 px) | 16 pass |
| Stage-1 to stage-2 import (`review/stage-2/import_stage1_check.py`) | 7 of 7 pass (ecosystem `plain` field aside, which stage 2 adds) |
| Shipped harness, `--stage 2` (out `checks3/exp-s2-reviewer-run1`) | stage 2 pass; "claimed stage: 2" (stage 3 also ran and failed; not reviewed) |
| Isolated harness, `--stage 2 --mode isolated` (out `checks3/exp-s2-reviewer-isolated1`) | stage 2: 12 passed; "claimed stage: 2" |

## Dashboard (S2-17, S2-18, S2-21, E7, E8)

Screenshots are in `review/stage-2/screens/`.

- Opens with the ops token; `summary-*` and `exposure-*` rows appear after `dashboard-open` (checked at 390 px and 1280 px).
- A non-ops token and a wrong token each show `dashboard-error` with a message and no fleet data.
- Ecosystem select has five options (empty, plain, wren, heron, crane); filtering works; a package shows as `wren libz`.
- Rows show deployment and advisory ids, package, version, fix-by day and a state. States are distinct by colour and text: `open` (amber), `exploited` (purple).
- The empty state reads "No open exposures in this view." (checked for crane).
- The error state is clear (checked at 390 px).
- No horizontal scroll at 390 px or 1280 px.
- No external host is requested when the page loads.

## Timing (S2-20, R34, R35)

World 2 has no profile argument and no `largest()`, so I timed default-size quarters, as in stage 1: seeds 1 to 3 at default size and seeds 1 to 3 at the largest data sizes (`world_1.largest()`). Each quarter was played alone, with the container at 2 vCPU and 3 GiB.

| Size | Seed | Loss | Slowest request |
|---|---|---|---|
| default | 1 | 57,469,505 | 0.058 s |
| default | 2 | 21,931,248 | 0.064 s |
| default | 3 | 28,434,786 | 0.053 s |
| largest | 1 | 87,907,290 | 0.093 s (plan) |
| largest | 2 | 96,084,732 | 0.088 s (scan) |
| largest | 3 | 65,119,575 | 0.082 s (scan) |

Every request was under 0.1 s, against a 1 s limit and a 0.5 s goal. The simulator's audit passed on all six quarters. The slowest request of each kind, per quarter, is in the batch log `/tmp/rev-s2-timing-batch.log`.

Kinds in the table: `POST /{id}` covers both `POST /yanks` and `POST /freezes`, which the timing script's path normaliser does not list.

## Notes

- The loading state ("Loading the fleet…", set in the `dashboard-status` element when the page starts a request) is present in the page source. I did not capture it visually: the delayed-request probe did not hold the page in its loading state.
- The coordinator's ruling on wren ordering (numeric identifiers are newer than alphanumeric ones) is applied in the stage-2 API suite.
- The stage-1 suite run unchanged against stage 2 gives five expected shape failures (R1, R3, R21, R22, R29), which the stage-2 regression copy corrects.
- Stage 3 and stage 4 material was not read.
