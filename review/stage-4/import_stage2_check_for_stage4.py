"""S3-16 reviewer check: a stage-2 export imported into stage 3.

    python import_stage2_check.py <stage2_base_url> <stage3_base_url>

Stage 2 is populated (wren and plain packages, an advisory, a scan, a plan, an exploit flag,
a yank) and exported; stage 3 is reset, imports the document, and must then show the same
exposures (ignoring `via`, which stage 3 adds) and summary, every release with `requires` = [],
packages keeping their ecosystem, the completed responses repeated exactly, and the guard:
`as_of` below the highest recorded day is 422; `as_of` at that day is accepted.
Exits non-zero on the first failure.
"""
import sys
import uuid

import httpx

s2, s3 = (u.rstrip("/") for u in sys.argv[1:3])
FEED, SCANNER, OPS = "feed-token", "scanner-token", "ops-token"
FLEET = {"teams": [{"team_id": "t1", "token": "team-token-t1"}],
         "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                          "windows": [0]},
                         {"deployment_id": "d3", "team_id": "t1", "criticality": 1,
                          "windows": [0, 1, 2, 3, 4, 5, 6]}],
         "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}


def call(base, method, path, token=None, body=None, key="auto", params=None):
    h = {}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if key == "auto":
        key = str(uuid.uuid4())
    if key:
        h["Idempotency-Key"] = key
    return httpx.request(method, base + path, headers=h, json=body, params=params,
                         timeout=10 if path.startswith("/_test") else 5)


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        sys.exit(1)


def strip_via(obj):
    if isinstance(obj, dict):
        return {k: strip_via(v) for k, v in obj.items() if k not in ("via", "accepted_until")}  # S4-12: stage-4 adds accepted_until
    if isinstance(obj, list):
        return [strip_via(v) for v in obj]
    return obj


assert call(s2, "POST", "/_test/reset", body=FLEET, key=None).status_code == 204
assert call(s2, "POST", "/releases", FEED, {"ecosystem": "wren", "package": "libz",
            "version": "1.0.0", "day": 0}).status_code == 201
assert call(s2, "POST", "/releases", FEED, {"ecosystem": "wren", "package": "libz",
            "version": "1.1.0", "day": 0}).status_code == 201
assert call(s2, "POST", "/releases", FEED, {"package": "libq", "version": "2.0.0",
            "day": 0}).status_code == 201
assert call(s2, "POST", "/advisories", FEED, {"advisory_id": "A1", "ecosystem": "wren",
            "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}],
            "severity": 80, "likelihood": 100, "day": 0}).status_code == 201
assert call(s2, "POST", "/deployments/d3/scans", SCANNER, {"day": 0, "packages": [
    {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
    {"package": "libq", "version": "2.0.0"}]}).status_code == 200
plan_key = "plan-before-export"
plan1 = call(s2, "POST", "/plans", OPS, {"day": 1, "slots": 2}, key=plan_key)
assert plan1.status_code == 201
assert call(s2, "POST", "/advisories/A1/exploited", FEED, {"day": 2}).status_code == 200
exposures2 = call(s2, "GET", "/exposures", OPS, key=None).json()
summary2 = call(s2, "GET", "/summary", OPS, key=None).json()
doc = call(s2, "GET", "/_test/export", key=None).json()
highest = summary2["day"]

assert call(s3, "POST", "/_test/reset", body=FLEET, key=None).status_code == 204
r = call(s3, "POST", "/_test/import", body=doc, key=None)
check(r.status_code == 204, f"import of stage-2 export answers 204 (got {r.status_code})")
got_exp = call(s3, "GET", "/exposures", OPS, key=None).json()
check(strip_via(got_exp) == strip_via(exposures2), "exposures equal stage-2 (ignoring via)")
check(call(s3, "GET", "/summary", OPS, key=None).json() == summary2, "summary equals stage-2")
check(all(x.get("via") is not None for x in got_exp["exposures"]),
      "every exposure after import shows via")
dep = call(s3, "GET", "/deployments/d3", OPS, key=None).json()["deployment"]
check(any(p.get("ecosystem") == "wren" and p["package"] == "libz" for p in dep["packages"]),
      "wren libz keeps its ecosystem")
check(any(p.get("ecosystem") == "plain" and p["package"] == "libq" for p in dep["packages"]),
      "plain libq stays plain")
replay = call(s3, "POST", "/plans", OPS, {"day": 1, "slots": 2}, key=plan_key)
check(replay.status_code == 201 and replay.json() == plan1.json(),
      "completed plan response is repeated exactly after import")
check(call(s3, "POST", "/releases", FEED, {"ecosystem": "wren", "package": "app",
            "version": "1.0.0", "day": highest}).json()["release"]["requires"] == [],
      "a release made after import requires nothing")
below = call(s3, "GET", "/exposures", OPS, params={"as_of": highest - 1}, key=None)
check(below.status_code == 422, f"as_of below the highest recorded day is 422 (got {below.status_code})")
at = call(s3, "GET", "/exposures", OPS, params={"as_of": highest}, key=None)
check(at.status_code == 200, f"as_of at the highest recorded day is 200 (got {at.status_code})")
print("S3-16 stage-2 import: all checks passed")
