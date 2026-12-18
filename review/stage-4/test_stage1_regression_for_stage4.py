"""Reviewer acceptance checks for Exposure stage 1 (reviewer-written, from the spec and the
checklist R1 to R35 of the coordinator's handoffs). Run against a running service:

    BASE_URL=http://127.0.0.1:PORT python -m pytest -q review/stage-1/test_stage1_reviewer.py

Every test resets the service first, so the order of tests does not matter. Checks that need
the container restarted are skipped unless RESTART_CMD names a command that restarts it.
"""
import os
import subprocess
import uuid

import httpx
import pytest

BASE = os.environ["BASE_URL"].rstrip("/")
FEED, SCANNER, OPS = "feed-token", "scanner-token", "ops-token"
T1, T2 = "team-token-t1", "team-token-t2"
RESTART_CMD = os.environ.get("RESTART_CMD")

FLEET = {
    "teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0, 3]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 1, "windows": [0, 1, 2, 3, 4, 5, 6]},
    ],
    "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS,
}


def req(method, path, token=None, json=None, key="auto", timeout=5):
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if key == "auto":
        key = str(uuid.uuid4())
    if key is not None:
        headers["Idempotency-Key"] = key
    return httpx.request(method, BASE + path, headers=headers, json=json, timeout=timeout)


def post(token, path, body, key="auto"):
    return req("POST", path, token, json=body, key=key)


def get(token, path):
    return req("GET", path, token, key=None)


def reset(body=None):
    r = req("POST", "/_test/reset", json=FLEET if body is None else body, key=None, timeout=10)
    assert r.status_code == 204, (r.status_code, r.text)


def release(pkg, ver, day=0, token=FEED):
    return post(token, "/releases", {"package": pkg, "version": ver, "day": day})


def advisory(aid, pkg, ranges, sev=75, lik=100, day=0, token=FEED):
    return post(token, "/advisories", {"advisory_id": aid, "package": pkg, "ranges": ranges,
                                       "severity": sev, "likelihood": lik, "day": day})


def scan(dep, day, pkgs, token=SCANNER):
    return post(token, f"/deployments/{dep}/scans", {"day": day, "packages": [
        {"package": p, "version": v} for p, v in pkgs]})


def exposures(token=OPS, query=""):
    r = get(token, "/exposures" + query)
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()


def libz_setup(day=0):
    """libz 1.0.0, 1.1.0, 1.2.0 released; A1 libz [1.0.0, 1.2.0) sev 75; d1 and d3 run 1.0.0."""
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        assert release("libz", v, day).status_code == 201
    assert advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}], day=day).status_code == 201
    assert scan("d1", day, [("libz", "1.0.0")]).status_code == 200
    assert scan("d3", day, [("libz", "1.0.0")]).status_code == 200


@pytest.fixture(autouse=True)
def fresh_fleet():
    reset()
    yield


# ---------- R15 health, R7 delivery files ----------

def test_R15_health_is_200():
    assert req("GET", "/health", key=None).status_code == 200


# ---------- R6/R17 reset ----------

def test_R17_reset_invalid_bodies_are_422_and_change_nothing():
    libz_setup()
    bad = [
        {**FLEET, "deployments": [{**FLEET["deployments"][0], "criticality": 6}]},
        {**FLEET, "deployments": [{**FLEET["deployments"][0], "criticality": 0}]},
        {**FLEET, "deployments": [{**FLEET["deployments"][0], "windows": []}]},
        {**FLEET, "deployments": [{**FLEET["deployments"][0], "windows": [0, 0]}]},
        {**FLEET, "deployments": [{**FLEET["deployments"][0], "windows": [7]}]},
        {**FLEET, "deployments": [{**FLEET["deployments"][0], "team_id": "nobody"}]},
        {**FLEET, "feed_token": FEED, "scanner_token": FEED},
    ]
    for body in bad:
        r = req("POST", "/_test/reset", json=body, key=None, timeout=10)
        assert r.status_code == 422, (body, r.status_code)
    assert exposures()["exposures"], "an invalid reset changed state"


def test_R17_reset_clears_everything():
    libz_setup()
    reset()
    assert exposures()["exposures"] == []
    s = get(OPS, "/summary").json()
    assert s["day"] == 0 and s["risk"] == 0


# ---------- R18/R19 callers ----------

def test_R18_missing_or_unknown_token_is_401():
    assert req("GET", "/exposures", key=None).status_code == 401
    assert get("nope", "/exposures").status_code == 401


def test_R18_known_but_not_allowed_is_403():
    assert release("libz", "1.0.0", token=OPS).status_code == 403
    assert post(FEED, "/deployments/d1/scans", {"day": 0, "packages": []}).status_code == 403
    assert post(SCANNER, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}).status_code == 403
    assert post(T1, "/plans", {"day": 0, "slots": 1}).status_code == 403
    assert get(T1, "/summary").status_code == 403


def test_R19_team_sees_own_deployment_other_is_404():
    assert get(T1, "/deployments/d1").status_code == 200
    assert get(T1, "/deployments/d2").status_code == 404


def test_R16_check_order_auth_then_permission_then_path_then_body():
    # team token, wrong role, invalid body -> 403 (what the caller may do comes before body)
    assert post(T1, "/releases", {"bad": 1}).status_code == 403
    # ops on an unknown deployment with valid body -> 404 (ids before body)
    assert post(SCANNER, "/deployments/zz/scans", {"bad": 1}).status_code == 404
    # no token at all with invalid body -> 401
    assert req("POST", "/releases", json={"bad": 1}).status_code == 401


# ---------- R21 releases, R12 versions, R14 names ----------

def test_R21_release_body_exact_and_duplicate_409():
    r = release("libz", "1.0.0", 0)
    assert r.status_code == 201
    assert r.json() == {"release": {"ecosystem": "plain", "package": "libz", "version": "1.0.0", "day": 0, "requires": []}}  # S2-3, S3-2
    assert release("libz", "1.0.0", 0).status_code == 409
    assert release("libz", "1.0.0", 0).json()["error"]["code"] == "already_released"


@pytest.mark.parametrize("ver", ["01.0.0", "1.0", "1.0.0.0", " 1.0.0", "1.0.0 ", "1.a.0",
                                 "1.0.1234567890", "-1.0.0", "1.-0.0", "1..0", "", "v1.0.0"])
def test_R12_bad_versions_are_422(ver):
    assert release("libz", ver, 0).status_code == 422


def test_R12_nine_digits_ok_and_zero_ok():
    assert release("libz", "0.0.0", 0).status_code == 201
    assert release("libz", "999999999.999999999.999999999", 0).status_code == 201


@pytest.mark.parametrize("pkg", ["Libz", "-libz", "libz_x", "a" * 65, ""])
def test_R14_bad_package_names_are_422(pkg):
    assert post(FEED, "/releases", {"package": pkg, "version": "1.0.0", "day": 0}).status_code == 422


def test_R12_versions_compare_as_numbers():
    for v in ("1.9.0", "1.10.0"):
        release("libz", v, 0)
    assert advisory("A1", "libz", [{"introduced": "1.9.0", "fixed": "1.10.0"}]).status_code == 201
    scan("d1", 0, [("libz", "1.9.0")])
    # 1.9.0 is inside [1.9.0, 1.10.0): exposed
    assert len(exposures()["exposures"]) == 1
    scan("d1", 0, [("libz", "1.10.0")])
    assert exposures()["exposures"] == []


# ---------- R22/R23 advisories ----------

def test_R22_advisory_body_and_validation():
    body = {"advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "day": 3}
    r = post(FEED, "/advisories", body)
    assert r.status_code == 201
    assert r.json() == {"advisory": {"advisory_id": "A1", "ecosystem": "plain", "package": "libz",  # S2-3
                                     "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                                     "severity": 75, "likelihood": 120,
                                     "published_day": 3, "exploited_day": None,
                                     "amended_day": None, "withdrawn_day": None}}  # S4-4
    assert post(FEED, "/advisories", body).status_code == 409
    assert post(FEED, "/advisories", body).json()["error"]["code"] == "already_exists"
    bad = [
        {**body, "advisory_id": "A2", "ranges": []},
        {**body, "advisory_id": "A2", "ranges": [{"introduced": None, "fixed": None}] * 11},
        {**body, "advisory_id": "A2", "severity": 101},
        {**body, "advisory_id": "A2", "severity": -1},
        {**body, "advisory_id": "A2", "likelihood": 1001},
        {**body, "advisory_id": "A2", "ranges": [{"introduced": "2.0.0", "fixed": "1.0.0"}]},
    ]
    for b in bad:
        assert post(FEED, "/advisories", b).status_code == 422, b


def test_R22_package_need_not_have_release():
    assert advisory("A9", "neverreleased", [{"introduced": None, "fixed": None}]).status_code == 201


def test_R23_exploited_once_then_409_and_get():
    advisory("A1", "libz", [{"introduced": None, "fixed": None}], day=0)
    r = post(FEED, "/advisories/A1/exploited", {"day": 2})
    assert r.status_code == 200 and r.json()["advisory"]["exploited_day"] == 2
    r2 = post(FEED, "/advisories/A1/exploited", {"day": 3})
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "already_exploited"
    got = get(OPS, "/advisories/A1")
    assert got.status_code == 200 and got.json()["advisory"]["exploited_day"] == 2
    assert get(OPS, "/advisories/none").status_code == 404


# ---------- R24/R25/R26 scans, deployments, changes ----------

def test_R24_unknown_release_409_duplicate_422_empty_list_runs_nothing():
    release("libz", "1.0.0", 0)
    assert scan("d1", 0, [("libz", "9.9.9")]).json()["error"]["code"] == "unknown_release"
    assert scan("d1", 0, [("libz", "1.0.0"), ("libz", "1.0.0")]).status_code == 422
    assert scan("d1", 0, [("libz", "1.0.0")]).status_code == 200
    r = scan("d1", 1, [])
    assert r.status_code == 200
    assert get(OPS, "/deployments/d1").json()["deployment"]["packages"] == []


def test_R25_deployment_body_package_order_and_last_scan_day():
    release("libz", "1.0.0", 0)
    release("abc", "2.0.0", 0)
    g = get(T1, "/deployments/d1").json()["deployment"]
    assert g["last_scan_day"] is None
    assert g == {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0],
                 "packages": [], "last_scan_day": None}
    scan("d1", 0, [("libz", "1.0.0"), ("abc", "2.0.0")])
    g = get(OPS, "/deployments/d1").json()["deployment"]
    assert [p["package"] for p in g["packages"]] == ["abc", "libz"]
    assert g["last_scan_day"] == 0


def test_R26_change_applies_and_keeps_fix_by():
    libz_setup(0)
    before = [e for e in exposures()["exposures"] if e["deployment_id"] == "d1"][0]
    r = post(OPS, "/deployments/d1/changes", {"day": 2, "criticality": 5, "windows": [1, 4]})
    assert r.status_code == 200
    d = r.json()["deployment"]
    assert d["criticality"] == 5 and d["windows"] == [1, 4]
    after = [e for e in exposures()["exposures"] if e["deployment_id"] == "d1"][0]
    assert after["fix_by"] == before["fix_by"]
    assert post(OPS, "/deployments/d1/changes", {"day": 3}).status_code == 422
    assert post(OPS, "/deployments/d1/changes", {"day": 3, "criticality": 0}).status_code == 422
    assert post(OPS, "/deployments/d1/changes", {"day": 3, "colour": "red"}).status_code == 422
    assert post(OPS, "/deployments/zz/changes", {"day": 3, "criticality": 2}).status_code == 404


# ---------- R27 exposures ----------

def test_R27_fix_by_by_severity_bands():
    release("libz", "1.0.0", 0)
    release("libz", "1.2.0", 0)
    rng = [{"introduced": "1.0.0", "fixed": "1.2.0"}]
    for aid, sev in (("S90", 90), ("S70", 70), ("S40", 40), ("S39", 39)):
        assert advisory(aid, "libz", rng, sev=sev).status_code == 201
    assert scan("d1", 0, [("libz", "1.0.0")]).status_code == 200
    got = {e["advisory_id"]: e["fix_by"] for e in exposures()["exposures"]}
    assert got == {"S90": 7, "S70": 30, "S40": 90, "S39": 180}


def test_R27_closed_then_holding_is_new_exposure_with_new_fix_by():
    libz_setup(0)  # A1 severity 75: fix_by 30
    assert scan("d1", 1, [("libz", "1.2.0")]).status_code == 200
    assert [e for e in exposures()["exposures"] if e["deployment_id"] == "d1"] == []
    assert scan("d1", 2, [("libz", "1.0.0")]).status_code == 200
    e = [e for e in exposures()["exposures"] if e["deployment_id"] == "d1"][0]
    assert e["opened_day"] == 2 and e["fix_by"] == 32
    assert set(e) >= {"deployment_id", "advisory_id", "package", "version", "opened_day",
                      "fix_by", "exploited", "overdue"}
    assert e["version"] == "1.0.0"


def test_R27_exploited_and_overdue_flags():
    libz_setup(0)  # fix_by 30 for d1 and d3
    assert post(FEED, "/advisories/A1/exploited", {"day": 1}).status_code == 200
    e = [x for x in exposures()["exposures"] if x["deployment_id"] == "d1"][0]
    assert e["exploited"] is True and e["overdue"] is False
    # Any state-changing request on day 31 makes the highest accepted day 31 > fix_by
    assert release("other", "1.0.0", 31).status_code == 201
    e = [x for x in exposures()["exposures"] if x["deployment_id"] == "d1"][0]
    assert e["overdue"] is True


def test_R28_order_team_scope_paging_and_errors():
    libz_setup(0)  # d1 and d3 exposed to A1
    listed = exposures()
    assert [(e["deployment_id"], e["advisory_id"]) for e in listed["exposures"]] == \
        [("d1", "A1"), ("d3", "A1")]
    assert listed["has_more"] is False
    page = exposures(query="?limit=1")
    assert len(page["exposures"]) == 1 and page["has_more"] is True
    nxt = exposures(query="?limit=1&after=d1/A1")
    assert [(e["deployment_id"], e["advisory_id"]) for e in nxt["exposures"]] == [("d3", "A1")]
    assert nxt["has_more"] is False
    team = exposures(token=T1)
    assert {e["deployment_id"] for e in team["exposures"]} == {"d1", "d3"}
    t2 = exposures(token=T2)
    assert t2["exposures"] == []
    assert get(T2, "/exposures?deployment_id=d1").status_code == 404
    assert get(OPS, "/exposures?deployment_id=zz").status_code == 404
    assert get(OPS, "/exposures?limit=0").status_code == 422
    assert get(OPS, "/exposures?limit=501").status_code == 422
    assert get(OPS, "/exposures?after=d1").status_code == 422
    assert get(OPS, "/exposures?limit=500").status_code == 200
    only = exposures(query="?deployment_id=d3")
    assert [e["deployment_id"] for e in only["exposures"]] == ["d3"]


# ---------- R29/R3/R4 plans ----------

def test_R29_plan_body_and_one_per_day():
    libz_setup(0)
    r = post(OPS, "/plans", {"day": 0, "slots": 12})
    assert r.status_code == 201
    plan = r.json()["plan"]
    assert plan["day"] == 0 and plan["slots"] == 12
    assert all(set(u) == {"deployment_id", "ecosystem", "package", "version"} for u in plan["upgrades"])  # S2-3
    assert post(OPS, "/plans", {"day": 0, "slots": 1}).json()["error"]["code"] == "already_planned"
    assert post(OPS, "/plans", {"day": 1, "slots": 1001}).status_code == 422
    assert post(OPS, "/plans", {"day": 1, "slots": -1}).status_code == 422


def test_R1_plan_changes_nothing_a_deployment_runs():
    libz_setup(0)
    post(OPS, "/plans", {"day": 0, "slots": 12})
    g = get(OPS, "/deployments/d1").json()["deployment"]
    assert g["packages"] == [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]  # S2-3


def test_R3_plan_upgrades_only_in_window_and_newer_released_once_per_pair():
    libz_setup(0)
    # d1 window is [0]; day 1 is not in it -> d1 gets no upgrade. d3 window is every day.
    plan = post(OPS, "/plans", {"day": 1, "slots": 12}).json()["plan"]
    deps = [u["deployment_id"] for u in plan["upgrades"]]
    assert "d1" not in deps
    assert deps.count("d3") <= 1
    for u in plan["upgrades"]:
        assert u["version"] in ("1.1.0", "1.2.0")  # released and newer than 1.0.0


def test_R3_slots_limit_and_rule_4_takes_all_closing_upgrades():
    libz_setup(0)
    # one plan per day: slots 0 on day 0 is empty; slots 1 on day 7 (d1 window 0 holds) gives one
    p0 = post(OPS, "/plans", {"day": 0, "slots": 0}).json()["plan"]
    assert p0["upgrades"] == []
    p1 = post(OPS, "/plans", {"day": 7, "slots": 1}).json()["plan"]
    assert len(p1["upgrades"]) == 1
    # slots 5 on a later day: each of d1 and d3 can be closed; the plan must not stop at fewer.
    # Day 7 already planned, so use day 8 (d1 not in window; d3 is) -> at most d3 is upgraded.
    p2 = post(OPS, "/plans", {"day": 14, "slots": 5}).json()["plan"]
    got = sorted(u["deployment_id"] for u in p2["upgrades"])
    assert got == ["d1", "d3"]
    for u in p2["upgrades"]:
        assert u["version"] in ("1.1.0", "1.2.0")


def test_R3_no_upgrade_to_a_version_not_released_or_older():
    release("libz", "1.0.0", 0)
    release("libz", "2.0.0", 0)
    advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.5.0"}], day=0)
    scan("d1", 0, [("libz", "1.0.0")])
    plan = post(OPS, "/plans", {"day": 0, "slots": 5}).json()["plan"]
    # 2.0.0 is newer and released but outside the range, so it closes the exposure
    assert plan["upgrades"] == [{"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "2.0.0"}]  # S2-3


def test_R3_exposure_stays_when_no_released_version_closes_it():
    release("libz", "1.0.0", 0)
    advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": None}], day=0)
    scan("d1", 0, [("libz", "1.0.0")])
    plan = post(OPS, "/plans", {"day": 0, "slots": 5}).json()["plan"]
    assert plan["upgrades"] == []


# ---------- R5/R2 rule consistency across scans ----------

def test_R5_fix_by_fixed_across_later_events():
    libz_setup(0)
    f0 = [e for e in exposures()["exposures"] if e["deployment_id"] == "d1"][0]["fix_by"]
    release("libz", "3.0.0", 5)
    post(FEED, "/advisories/A1/exploited", {"day": 6})
    f1 = [e for e in exposures()["exposures"] if e["deployment_id"] == "d1"][0]["fix_by"]
    assert f0 == f1 == 30


# ---------- R11 days ----------

def test_R11_stale_time_refuses_lower_day_and_equal_is_fine():
    release("libz", "1.0.0", 5)
    r = release("libz", "1.1.0", 4)
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_time"
    assert release("libz", "1.1.0", 5).status_code == 201


def test_R11_refused_request_does_not_raise_highest_day():
    release("libz", "1.0.0", 0)
    assert release("libz", "1.0.0", 50).status_code == 409  # already_released, refused
    assert release("libz", "1.1.0", 3).status_code == 201   # not stale: 50 was never accepted


def test_R11_day_comes_from_request_not_clock():
    assert release("libz", "1.0.0", 0).status_code == 201
    assert release("libz", "1.1.0", 1).status_code == 201


def test_R16_stale_time_precedes_state_error():
    release("libz", "1.0.0", 10)
    r = release("libz", "1.0.0", 2)  # already released AND stale: stale_time wins
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_time"


def test_R11_day_must_be_integer_0_or_more():
    assert release("libz", "1.0.0", -1).status_code == 422
    assert release("libz", "1.0.0", "3").status_code == 422
    assert release("libz", "1.0.0", 1.5).status_code == 422


# ---------- R20 tokens ----------

def test_R20_team_token_then_old_unknown_new_acts():
    r = post(OPS, "/tokens", {"team_id": "t1", "token": "t1-new", "day": 0})
    assert r.status_code == 200
    body = r.json()
    assert body == {"token": {"team_id": "t1", "day": 0}}
    assert "t1-new" not in r.text
    assert get(T1, "/deployments/d1").status_code == 401
    assert get("t1-new", "/deployments/d1").status_code == 200


def test_R20_feed_token_replaced_and_taken_tokens_409():
    assert post(OPS, "/tokens", {"role": "feed", "token": "feed-2", "day": 0}).status_code == 200
    assert release("libz", "1.0.0", 0, token="feed-2").status_code == 201
    assert release("libz", "1.1.0", 0, token=FEED).status_code == 401
    assert post(OPS, "/tokens", {"role": "scanner", "token": "feed-2", "day": 0}).status_code == 409
    assert post(OPS, "/tokens", {"role": "scanner", "token": OPS, "day": 0}).status_code == 409


def test_R20_bad_bodies_and_unknown_team():
    assert post(OPS, "/tokens", {"team_id": "t1", "role": "feed", "token": "x", "day": 0}).status_code == 422
    assert post(OPS, "/tokens", {"token": "x", "day": 0}).status_code == 422
    assert post(OPS, "/tokens", {"team_id": "nope", "token": "x", "day": 0}).status_code == 404


# ---------- R31 idempotency ----------

def test_R31_missing_or_invalid_key_is_422():
    assert post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key=None).status_code == 422
    assert post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key="").status_code == 422
    assert post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key="k" * 201).status_code == 422


def test_R31_same_key_same_body_replays_first_response():
    k = "rel-1"
    a = post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key=k)
    b = post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key=k)
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert len(get(OPS, "/exposures").json()["exposures"]) == 0


def test_R31_same_key_refusal_replays():
    release("libz", "1.0.0", 0)
    a = post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key="dup")
    b = post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key="dup")
    assert a.status_code == 409 and b.status_code == 409 and a.json() == b.json()


def test_R31_same_key_different_body_is_reuse_409():
    k = "reuse-1"
    assert post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key=k).status_code == 201
    r = post(FEED, "/releases", {"package": "libz", "version": "1.1.0", "day": 0}, key=k)
    assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_key_reuse"


def test_R31_same_key_different_path_is_reuse_409():
    k = "reuse-2"
    assert post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key=k).status_code == 201
    advisory("A1", "libz", [{"introduced": None, "fixed": None}], day=0)
    r = post(FEED, "/advisories/A1/exploited", {"day": 0}, key=k)
    assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_key_reuse"


def test_R31_key_scoped_to_caller_not_token():
    k = "scope-1"
    assert post(FEED, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key=k).status_code == 201
    # The scanner using the same key is a different caller: not a replay, its own request
    r = post(SCANNER, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key=k)
    assert r.status_code == 403


def test_R31_replay_before_stale_time():
    k = "old-1"
    assert release("libz", "1.0.0", 0).status_code == 201
    assert post(FEED, "/releases", {"package": "libz", "version": "1.1.0", "day": 9}, key=k).status_code == 201
    assert post(FEED, "/releases", {"package": "libz", "version": "1.1.0", "day": 9}, key=k).status_code == 201


# ---------- R32 export / import ----------

def test_R32_export_import_round_trip_including_replays():
    libz_setup(0)
    assert post(OPS, "/plans", {"day": 2, "slots": 3}).status_code == 201
    k = "replay-me"
    first = post(FEED, "/advisories/A1/exploited", {"day": 2}, key=k)
    assert first.status_code == 200
    summary_before = get(OPS, "/summary").json()
    exposures_before = exposures()
    doc = req("GET", "/_test/export", key=None, timeout=10)
    assert doc.status_code == 200
    reset()
    assert exposures()["exposures"] == []
    r = req("POST", "/_test/import", json=doc.json(), key=None, timeout=10)
    assert r.status_code == 204
    assert get(OPS, "/summary").json() == summary_before
    assert exposures() == exposures_before
    again = post(FEED, "/advisories/A1/exploited", {"day": 2}, key=k)
    assert again.status_code == 200 and again.json() == first.json()
    assert post(OPS, "/plans", {"day": 2, "slots": 1}).json()["error"]["code"] == "already_planned"


def test_R32_foreign_document_is_422_and_changes_nothing():
    libz_setup(0)
    before = exposures()
    r = req("POST", "/_test/import", json={"hello": "world"}, key=None, timeout=10)
    assert r.status_code == 422
    assert exposures() == before


# ---------- R10 restart (needs RESTART_CMD) ----------

@pytest.mark.skipif(not RESTART_CMD, reason="set RESTART_CMD to kill and restart the container")
def test_R10_state_and_keys_survive_kill():
    libz_setup(0)
    post(OPS, "/plans", {"day": 2, "slots": 1})
    k = "survive-1"
    first = post(FEED, "/advisories/A1/exploited", {"day": 2}, key=k)
    before = {"s": get(OPS, "/summary").json(), "e": exposures()}
    subprocess.run(RESTART_CMD, shell=True, check=True)
    import time
    deadline = time.monotonic() + 60
    while True:
        try:
            if req("GET", "/health", key=None).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        assert time.monotonic() < deadline, "no /health within 60 s"
        time.sleep(0.25)
    assert get(OPS, "/summary").json() == before["s"]
    assert exposures() == before["e"]
    again = post(FEED, "/advisories/A1/exploited", {"day": 2}, key=k)
    assert again.status_code == 200 and again.json() == first.json()
    assert post(OPS, "/plans", {"day": 2, "slots": 1}).json()["error"]["code"] == "already_planned"


# ---------- R13 ranges, R14 ids ----------

def test_R13_open_ranges_match_everything():
    release("libz", "0.0.1", 0)
    release("libz", "99.0.0", 0)
    advisory("A1", "libz", [{"introduced": None, "fixed": None}], day=0)
    scan("d1", 0, [("libz", "0.0.1")])
    assert len(exposures()["exposures"]) == 1


@pytest.mark.parametrize("aid", ["has space", "a" * 65, "", "a/b"])
def test_R14_bad_advisory_ids_are_422(aid):
    assert post(FEED, "/advisories", {"advisory_id": aid, "package": "libz", "ranges": [
        {"introduced": None, "fixed": None}], "severity": 1, "likelihood": 1, "day": 0}).status_code == 422


# ---------- R34 quick latency sanity (the reviewer's timing run uses the simulator) ----------

def test_R34_small_requests_under_half_a_second():
    libz_setup(0)
    import time
    for path in ("/exposures", "/summary", "/deployments/d1"):
        t = time.monotonic()
        assert get(OPS, path).status_code == 200
        assert time.monotonic() - t < 0.5, path
