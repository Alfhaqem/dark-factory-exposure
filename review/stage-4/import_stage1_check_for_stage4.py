"""S2-16 reviewer check: a stage-1 export imported into stage 2.

    python import_stage1_check.py <stage1_base_url> <stage2_base_url>

Stage 1 is populated and exported; stage 2 is reset, imports the document, and must then
show the same exposures and summary, every package as `plain`, the completed responses
repeated exactly, and the quarter continuing from the exported day. Exits non-zero on failure.
"""
import sys
import uuid

import httpx

s1, s2 = (u.rstrip("/") for u in sys.argv[1:3])
FEED, SCANNER, OPS = "feed-token", "scanner-token", "ops-token"
FLEET = {"teams": [{"team_id": "t1", "token": "team-token-t1"}],
         "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                          "windows": [0]},
                         {"deployment_id": "d3", "team_id": "t1", "criticality": 1,
                          "windows": [0, 1, 2, 3, 4, 5, 6]}],
         "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}


def call(base, method, path, token=None, body=None, key="auto"):
    h = {}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if key == "auto":
        key = str(uuid.uuid4())
    if key:
        h["Idempotency-Key"] = key
    timeout = 10 if path.startswith("/_test") else 5
    return httpx.request(method, base + path, headers=h, json=body, timeout=timeout)


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        sys.exit(1)


assert call(s1, "POST", "/_test/reset", body=FLEET, key=None).status_code == 204
for v in ("1.0.0", "1.1.0"):
    assert call(s1, "POST", "/releases", FEED, {"package": "libz", "version": v, "day": 0}
                ).status_code == 201
assert call(s1, "POST", "/advisories", FEED, {"advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 80,
            "likelihood": 100, "day": 0}).status_code == 201
assert call(s1, "POST", "/deployments/d1/scans", SCANNER, {"day": 0, "packages": [
    {"package": "libz", "version": "1.0.0"}]}).status_code == 200
plan_key = "plan-before-export"
plan1 = call(s1, "POST", "/plans", OPS, {"day": 0, "slots": 1}, key=plan_key)
assert plan1.status_code == 201
exposures1 = call(s1, "GET", "/exposures", OPS, key=None).json()
summary1 = call(s1, "GET", "/summary", OPS, key=None).json()
doc = call(s1, "GET", "/_test/export", key=None).json()

assert call(s2, "POST", "/_test/reset", body=FLEET, key=None).status_code == 204
r = call(s2, "POST", "/_test/import", body=doc, key=None)
check(r.status_code == 204, f"import of stage-1 export answers 204 (got {r.status_code})")
def plain_only(obj):
    """Stage 2 adds `ecosystem` to records; a stage-1 record has none. Imported packages are
    plain, so drop `ecosystem: plain` from stage 2's answer before comparing with stage 1."""
    if isinstance(obj, dict):
        # stage 3 adds `via` to exposures (S3-5); a stage-1 export has none
        return {k: plain_only(v) for k, v in obj.items()
                if not (k == "ecosystem" and v == "plain") and k not in ("via", "accepted_until")}  # S4-12: stage 4 adds accepted_until (null here)
    if isinstance(obj, list):
        return [plain_only(v) for v in obj]
    return obj


got_s1 = call(s2, "GET", "/exposures", OPS, key=None).json()
check(all(e.get("accepted_until") is None for e in got_s1["exposures"]), "accepted_until is null on every imported exposure (S4-12)")
check(plain_only(got_s1) == exposures1,
      "exposures after import equal stage-1 exposures (ecosystem plain aside)")
check(plain_only(call(s2, "GET", "/summary", OPS, key=None).json()) == summary1,
      "summary after import equals stage-1 summary")
dep = call(s2, "GET", "/deployments/d1", OPS, key=None).json()["deployment"]
check(all(p.get("ecosystem") == "plain" for p in dep["packages"]),
      "every imported package is plain")
replay = call(s2, "POST", "/plans", OPS, {"day": 0, "slots": 1}, key=plan_key)
check(replay.status_code == 201 and replay.json() == plan1.json(),
      "completed plan response is repeated exactly after import")
check(call(s2, "POST", "/plans", OPS, {"day": 0, "slots": 1}).json()["error"]["code"]
      == "already_planned", "the imported quarter already has the day-0 plan")
check(call(s2, "POST", "/releases", FEED, {"package": "libz", "version": "2.0.0", "day": 1}
           ).status_code == 201, "the quarter continues on day 1")
print("S2-16 import: all checks passed")
