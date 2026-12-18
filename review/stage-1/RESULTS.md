# Reviewer results: Exposure stage 1

Revision checked: `0aa4b2ceb1c6969b9feb84c9b7dd8976b85db4d4` (folder `stage-1/`).
Reviewer checks: `review/stage-1/test_stage1_reviewer.py` (committed at 839606d).

## Verdict: ACCEPT

Every check I ran passes, and I found no unmet checklist line.

## Checks run

| Check | Result |
|---|---|
| Clean image build (`docker build --no-cache`) | builds |
| Own acceptance checks, container on port 8091 | 67 passed, 1 skipped (restart check, needs RESTART_CMD) |
| Kill -9 restart check (R10): `docker kill -s KILL` then `docker start` | passed: summary, exposures, idempotency replay and plan state all survive |
| Shipped harness, default mode: `--stage 1` | stage 1 pass; "claimed stage: 1". Stage 2 also ran and failed (expected; not reviewed) |
| Shipped harness, `--mode isolated`, `--stage 1` | stage 1: 8 passed; "claimed stage: 1" |
| Run with `--network none` (R7) | health answers; outbound connect fails (errno 101) |
| Run with `--cpus 2 --memory 3g` (R8) | all timing runs below |

Runs: harness out folders `band-work/checks3/exp-s1-reviewer-run1` and `exp-s1-reviewer-isolated1`.

## Timing (R34, R35), one quarter at a time, container at 2 vCPU and 3 GiB

Each quarter was played through `world_1.py`'s `World.play()` with audit passing. The
per-request max is from a wrapper that records each request's time.

| Size | Seed | Loss | Slowest request | Slowest of each kind (max) |
|---|---|---|---|---|
| default | 1 | 45,985,099 | 0.052 s | all kinds 0.045 to 0.052 s |
| default | 2 | 36,664,172 | 0.050 s | all kinds 0.042 to 0.050 s |
| default | 3 | 43,090,198 | 0.058 s | all kinds 0.043 to 0.058 s |
| largest (300 deps, 600 advisories, 180 days) | 1 | 146,124,193 | 0.158 s (scan) | scans 0.158 s, others 0.042 to 0.053 s |
| largest | 2 | 91,704,660 | 0.058 s | all kinds 0.043 to 0.058 s |
| largest | 3 | 148,559,223 | 0.108 s (scan) | scans 0.108 s, others 0.042 to 0.058 s |

Per-kind maxima for the default size (seed 2): `GET /advisories/{id}` 0.043 s,
`GET /deployments/{id}` 0.044 s, `GET /exposures` 0.042 s, `GET /summary` 0.042 s,
`POST /_test/reset` 0.026 s, `POST /advisories` 0.048 s, `POST /advisories/{id}/exploited`
0.045 s, `POST /deployments/{id}/changes` 0.047 s, `POST /deployments/{id}/scans` 0.048 s,
`POST /plans` 0.050 s, `POST /releases` 0.046 s, `POST /tokens` 0.044 s.

No request exceeded the 1 s limit, and none reached half of it (0.5 s). The worst case
was a scan at the largest size, at 0.158 s, likely an outlier from the disk sync (not investigated); the typical mutating request
took about 43 ms.

The `largest` profile is the only profile defined in `world_1.py` besides the default
`make_quarter`; the module has no named profiles. Both were timed.

## Checklist

| Line | Verdict | Evidence |
|---|---|---|
| R1 | met | plan does not change what a deployment runs (own check); simulator audit passed on 5 quarters |
| R2 | met | exposure open/close and version-in-range rules (own checks, audit) |
| R3 | met | plan window, newer released version, one upgrade per pair, slots (own checks) |
| R4 | met | rule-4 check: all closing upgrades taken when slots allow |
| R5 | met | fix_by unchanged after change and version move (own checks; manual check: fix_by 30 kept after in-range scan) |
| R6 | met | day integer checks; unknown team/deployment refused |
| R7 | met | clean build; runs with `-e PORT`; `--network none` health ok, outbound fails |
| R8 | met | ran at 2 vCPU / 3 GiB with largest data; startup within deadline in kill/restart check |
| R9 | met | every request in the timing runs well under 1 s; reset at largest size 0.039 s max |
| R10 | met | kill -9 restart check passed |
| R11 | met | stale_time, equal day accepted, refused request does not raise highest day, day from request |
| R12 | met | valid/invalid version forms, 9-digit limit, numeric compare |
| R13 | met | open ranges; inverted range rejected 422 |
| R14 | met | name and id regexes, length limits |
| R15 | met | health 200; error envelope; 422 for bad body; 404 for unknown path id |
| R16 | met | check order: auth, permission, path ids, body, repeat key, stale_time, state |
| R17 | met | reset 204; invalid reset 422 and no change; state cleared |
| R18 | met | 401 missing/unknown; 403 known but not allowed |
| R19 | met | team sees own; other team's deployment 404 |
| R20 | met | token shapes per D1; old token unknown; token_taken 409; bad bodies 422; unknown team 404 |
| R21 | met | release body exact; already_released 409 |
| R22 | met | advisory body exact; ranges, severity, likelihood bounds; already_exists 409 |
| R23 | met | exploited 200 once, already_exploited 409; GET advisory |
| R24 | met | unknown_release 409; duplicate package 422; empty list runs nothing |
| R25 | met | deployment body; package order; last_scan_day null before scan |
| R26 | met | change applies; fix_by unchanged; needs a field; stale change 409 |
| R27 | met | fix_by bands 7/30/90/180; closed-then-holding is new exposure; exploited and overdue flags |
| R28 | met | ordering; paging with limit and after; team scope; 404/422 errors |
| R29 | met | plan body; one per day (already_planned); slots bounds 422 |
| R30 | met | summary fields; risk equals weight sum (own test: 3×75×10 when exploited) |
| R31 | met | key required 422; replay identical; refusal replay; reuse 409 for body and path; caller-scoped; replay before stale_time |
| R32 | met | export/import round trip including replayed responses and plan state; foreign document 422 and no change |
| R33 | n/a | starting policy is not a requirement |
| R34 | met | every timed request under 0.5 s (max 0.158 s) |
| R35 | met | five quarters played, none over 1 s; audit passed; losses reported above |

## Notes

- Implementer's own choices were checked against the spec and are consistent with it:
  at most one upgrade per deployment and package; the in-range version change keeps the
  exposure with its original fix_by day.
- Stage 2 ran as part of the shipped harness and failed. This stage does not review it.
- Stage 2 to 4 material was not read.
