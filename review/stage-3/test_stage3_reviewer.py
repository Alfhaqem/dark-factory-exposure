"""Reviewer acceptance checks for Exposure stage 3 (requires, via, plan rule 3/4 changes,
as_of reading). Written from the stage-3 spec and room decisions F1 to F10, and the stage-2
and stage-1 texts. Run against a running service:

    BASE_URL=http://127.0.0.1:PORT python -m pytest -q review/stage-3/test_stage3_reviewer.py

Stage-1 and stage-2 regressions: review/stage-3/test_stage1_regression_for_stage3.py and
review/stage-2/test_stage2_reviewer.py, run against the same BASE_URL.
"""
import os
import uuid

import httpx
import pytest

BASE = os.environ["BASE_URL"].rstrip("/")
FEED, SCANNER, OPS = "feed-token", "scanner-token", "ops-token"
T1, T2 = "team-token-t1", "team-token-t2"

FLEET = {
    "teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0, 3]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 1,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
    ],
    "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS,
}


def req(method, path, token=None, json=None, key="auto", params=None, timeout=5):
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if key == "auto":
        key = str(uuid.uuid4())
    if key is not None:
        headers["Idempotency-Key"] = key
    return httpx.request(method, BASE + path, headers=headers, json=json, params=params,
                         timeout=timeout)


def post(token, path, body, key="auto"):
    return req("POST", path, token, json=body, key=key)


def get(token, path, params=None):
    return req("GET", path, token, key=None, params=params)


def reset():
    r = req("POST", "/_test/reset", json=FLEET, key=None, timeout=10)
    assert r.status_code == 204, (r.status_code, r.text)


@pytest.fixture(autouse=True)
def fresh():
    reset()
    yield


def rq(package, version, day=0, requires=(), eco="wren", token=FEED):
    body = {"ecosystem": eco, "package": package, "version": version, "day": day,
            "requires": [{"package": p, "range": {"introduced": i, "fixed": f}}
                         for p, i, f in requires]}
    return post(token, "/releases", body)


def adv(aid, package, ranges, sev=80, lik=100, day=0, eco="wren"):
    return post(FEED, "/advisories", {"advisory_id": aid, "ecosystem": eco, "package": package,
                                      "ranges": ranges, "severity": sev, "likelihood": lik,
                                      "day": day})


def scan(dep, day, **running):
    return post(SCANNER, f"/deployments/{dep}/scans", {"day": day, "packages": [
        {"ecosystem": "wren", "package": p, "version": v} for p, v in sorted(running.items())]})


def exposures(query=None, token=OPS):
    r = get(token, "/exposures", params=query)
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()


def plan(day, slots, token=OPS):
    return post(token, "/plans", {"day": day, "slots": slots})


# ---------- S3-1 requires validation, S3-2 shown always ----------

@pytest.mark.parametrize("requires", [
    [{"package": "libz", "range": {"introduced": None, "fixed": None}}] * 2,          # duplicate
    [{"package": "libz", "range": {"introduced": "1", "fixed": None}}],               # bad version
    [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": "1.0.0"}}],        # inverted
    [{"package": "libz", "range": {"introduced": None, "fixed": None}, "x": 1}],      # extra field
    [{"package": "libz", "range": {"introduced": None, "fixed": None}}] * 11,         # > 10
    [{"package": "Libz", "range": {"introduced": None, "fixed": None}}],              # bad name
])
def test_S3_1_bad_requires_are_422(requires):
    body = {"ecosystem": "wren", "package": "api", "version": "1.0.0", "day": 0,
            "requires": requires}
    assert post(FEED, "/releases", body).status_code == 422, requires


def test_S3_1_requirement_may_name_a_package_with_no_release_and_open_range():
    r = rq("api", "1.0.0", requires=[("notreleased", None, None)])
    assert r.status_code == 201
    assert r.json()["release"]["requires"] == [{"package": "notreleased",
                                                "range": {"introduced": None, "fixed": None}}]


def test_S3_1_own_package_requirement_is_422():
    assert rq("api", "1.0.0", requires=[("api", None, None)]).status_code == 422


def test_S3_1_requirement_range_in_release_ecosystem_order():
    assert rq("api", "1.0.0", eco="heron", requires=[("libz", "1!0.1", None)]).status_code == 201
    assert rq("api", "1.0.1", eco="wren", requires=[("libz", "1.0", None)]).status_code == 422


def test_S3_2_release_always_shows_requires_in_order_written():
    rq("libz", "1.0.0")
    got = rq("api", "1.0.0", requires=[("zeta", None, None), ("alpha", "1.0.0", "2.0.0")])
    assert got.status_code == 201
    assert got.json()["release"]["requires"] == [
        {"package": "zeta", "range": {"introduced": None, "fixed": None}},
        {"package": "alpha", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]
    plain = rq("libq", "1.0.0")
    assert plain.json()["release"]["requires"] == []


# ---------- S3-3/S3-4/S3-5 via and top-level ----------

def test_S3_5_a_top_level_package_is_its_own_via():
    rq("libz", "1.0.0")
    rq("libz", "1.1.0")
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d3", 0, libz="1.0.0")
    e = exposures()["exposures"][0]
    assert e["via"] == ["libz"]   # libz is top-level and reaches itself


def test_S3_4_and_3_via_names_top_level_packages_that_reach_it():
    rq("libz", "1.0.0"); rq("libz", "1.1.0")
    rq("api", "1.0.0", requires=[("libz", None, "1.1.0")])
    rq("worker", "1.0.0", requires=[("libz", None, None)])
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d3", 0, api="1.0.0", worker="1.0.0", libz="1.0.0")
    e = exposures()["exposures"]
    assert [(x["package"], x["via"]) for x in e] == [("libz", ["api", "worker"])]


def test_S3_3_edge_exists_whether_or_not_the_requirement_holds():
    """api requires libz below 2.0.0, but d3 runs libz 2.5.0: the requirement does not hold,
    yet the relation still links api to libz for `via`."""
    rq("libz", "2.5.0")
    rq("libz", "1.0.0")
    rq("api", "1.0.0", requires=[("libz", None, "2.0.0")])
    adv("A1", "libz", [{"introduced": None, "fixed": "1.0.0"}])   # 2.5.0 not exposed
    adv("A2", "libz", [{"introduced": "2.0.0", "fixed": None}], sev=60, day=0)
    scan("d3", 0, api="1.0.0", libz="2.5.0")
    e = {x["advisory_id"]: x for x in exposures()["exposures"]}
    assert e["A2"]["via"] == ["api"]


def test_S3_4_top_level_only_reaches_through_running_packages():
    """api requires libz, but d3 does not run libz: api does not reach anything there."""
    rq("libz", "1.0.0")
    rq("api", "1.0.0", requires=[("libz", None, None)])
    adv("A1", "libz", [{"introduced": None, "fixed": None}])
    scan("d3", 0, api="1.0.0")
    assert exposures()["exposures"] == []


def test_S3_4_cycle_has_no_top_level_so_via_is_empty():
    rq("a", "1.0.0", requires=[("b", None, None)])
    rq("b", "1.0.0", requires=[("a", None, None)])
    adv("A1", "a", [{"introduced": None, "fixed": None}])
    scan("d3", 0, a="1.0.0", b="1.0.0")
    e = exposures()["exposures"]
    assert len(e) == 1 and e[0]["via"] == []


def test_S3_5_via_chain_names_only_the_top_of_the_chain():
    rq("libz", "1.0.0")
    rq("api", "1.0.0", requires=[("libz", None, None)])
    rq("app", "1.0.0", requires=[("api", None, None)])
    adv("A1", "libz", [{"introduced": None, "fixed": None}])
    scan("d3", 0, app="1.0.0", api="1.0.0", libz="1.0.0")
    e = exposures()["exposures"]
    assert e[0]["via"] == ["app"]


# ---------- S3-6/7/8/9 plans: worked example ----------

def example_setup():
    rq("libz", "1.0.0")
    rq("libz", "1.1.0")
    rq("libz", "2.0.0")
    rq("api", "1.0.0", requires=[("libz", None, "1.1.0")])
    rq("api", "2.0.0", requires=[("libz", "1.1.0", None)])
    rq("worker", "1.0.0", requires=[("libz", None, "1.1.0")])
    rq("worker", "2.0.0", requires=[("libz", "1.1.0", "2.0.0")])
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d3", 0, api="1.0.0", worker="1.0.0", libz="1.0.0")


def running_model():
    """Requirements and released versions of the worked example, for checking plans."""
    key = lambda v: tuple(int(x) for x in v.split("."))  # noqa: E731
    reqs = {("api", "1.0.0"): [("libz", None, "1.1.0")],
            ("api", "2.0.0"): [("libz", "1.1.0", None)],
            ("worker", "1.0.0"): [("libz", None, "1.1.0")],
            ("worker", "2.0.0"): [("libz", "1.1.0", "2.0.0")]}
    released = {"libz": ["1.0.0", "1.1.0", "2.0.0"], "api": ["1.0.0", "2.0.0"],
                "worker": ["1.0.0", "2.0.0"]}
    return key, reqs, released


def in_range(v, i, f, key):
    return v is not None and (i is None or key(v) >= key(i)) and (f is None or key(v) < key(f))


def plan_is_valid(upgrades, key, reqs, released):
    """Checks rules 3 and 4's shape for the worked example's deployment d3."""
    running = {"api": "1.0.0", "worker": "1.0.0", "libz": "1.0.0"}
    new = dict(running)
    for u in upgrades:
        assert u["version"] in released[u["package"]], u
        assert key(u["version"]) > key(running[u["package"]]), u
        new[u["package"]] = u["version"]
    assert len({u["package"] for u in upgrades}) == len(upgrades), "one upgrade per package"
    for p, v in new.items():
        for q, i, f in reqs.get((p, v), []):
            if p in {u["package"] for u in upgrades} or q in {u["package"] for u in upgrades}:
                if not in_range(new.get(q), i, f, key):
                    return False, f"requirement of {p} {v} on {q} does not hold"
    return True, ""


def test_S3_9_worked_example_three_slots_closes_with_the_three_upgrades():
    example_setup()
    got = plan(0, 3).json()["plan"]["upgrades"]
    assert sorted((u["package"], u["version"]) for u in got) == \
        [("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")]
    assert all(u["deployment_id"] == "d3" for u in got)
    for u in got:
        assert u["ecosystem"] == "wren"


def test_S3_9_worked_example_three_slots_closes_after_carry_out():
    example_setup()
    plan(0, 3)
    assert scan("d3", 1, api="2.0.0", worker="2.0.0", libz="1.1.0").status_code == 200
    assert exposures()["exposures"] == []


def test_S3_9_two_slots_plan_is_valid_and_upgrades_nothing_that_breaks_a_requirement():
    example_setup()
    key, reqs, released = running_model()
    upgrades = plan(0, 2).json()["plan"]["upgrades"]
    ok, why = plan_is_valid(upgrades, key, reqs, released)
    assert ok, why


def test_S3_9_one_slot_has_no_valid_upgrade_so_the_plan_is_empty():
    example_setup()
    assert plan(0, 1).json()["plan"]["upgrades"] == []


def test_S3_6_lone_api_upgrade_is_not_planned():
    """api 2.0.0 alone needs libz 1.1.0, which is not carried out with it: rule 3 forbids it."""
    example_setup()
    upgrades = plan(0, 2).json()["plan"]["upgrades"]
    assert not any(u["package"] == "api" and u["version"] == "2.0.0" and
                   not any(x["package"] == "libz" for x in upgrades) for u in upgrades)


def test_S3_6_libz_2_0_0_with_worker_is_not_planned():
    """libz 2.0.0 is outside the range worker 2.0.0 requires: the plan must not move libz to it
    while worker stays at 1.0.0 or moves to 2.0.0."""
    example_setup()
    upgrades = plan(0, 3).json()["plan"]["upgrades"]
    assert not any(u["package"] == "libz" and u["version"] == "2.0.0" for u in upgrades)


def test_S3_7_rule_4_fewer_slots_only_when_no_set_closes():
    """With slots 3 the only closing set takes 3 slots: a plan with fewer slots is wrong."""
    example_setup()
    upgrades = plan(0, 3).json()["plan"]["upgrades"]
    assert len(upgrades) == 3


def test_S3_8_same_day_upgrades_are_carried_out_together():
    """libz 1.1.0 alone breaks api 1.0.0 and worker 1.0.0; together with both 2.0.0 it holds."""
    example_setup()
    upgrades = plan(0, 3).json()["plan"]["upgrades"]
    assert {u["package"] for u in upgrades} == {"api", "worker", "libz"}


# ---------- S3-10 as_of validation ----------

@pytest.mark.parametrize("bad", ["-1", "1.5", "abc", "", "99999"])
def test_S3_10_bad_as_of_is_422_on_exposures_and_summary(bad):
    example_setup()
    assert get(OPS, "/exposures", params={"as_of": bad}).status_code == 422
    assert get(OPS, "/summary", params={"as_of": bad}).status_code == 422


def test_S3_10_as_of_order_limit_and_after_before_as_of():
    example_setup()
    assert get(OPS, "/exposures", params={"as_of": "abc", "limit": "0"}).status_code == 422
    assert get(OPS, "/exposures", params={"as_of": "abc", "after": "bad"}).status_code == 422
    assert get(OPS, "/exposures", params={"as_of": "0", "limit": "0"}).status_code == 422


def test_S3_10_as_of_before_404_for_deployment_id():
    example_setup()
    assert get(OPS, "/exposures", params={"as_of": "abc", "deployment_id": "zz"}).status_code == 422
    assert get(OPS, "/exposures", params={"as_of": "0", "deployment_id": "zz"}).status_code == 404


# ---------- S3-11/12/13/15: as_of exposures, summary, other params, state at day ----------

def history():
    """libz 1.0.0 and 1.1.0 and 1.2.0 released; A1 libz [None, 1.2.0) severity 80 (fix_by 30)
    on d3; d3 runs 1.0.0 from day 0 and 1.1.0 from day 10; exploited on day 5; highest day 31."""
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        rq("libz", v)
    assert adv("A1", "libz", [{"introduced": None, "fixed": "1.2.0"}], sev=80).status_code == 201
    assert scan("d3", 0, libz="1.0.0").status_code == 200
    assert post(FEED, "/advisories/A1/exploited", {"day": 5}).status_code == 200
    assert scan("d3", 10, libz="1.1.0").status_code == 200
    assert rq("other", "1.0.0", day=31).status_code == 201


def open_at(as_of):
    got = get(OPS, "/exposures", params={"as_of": as_of}).json()["exposures"]
    return {(e["deployment_id"], e["advisory_id"]): e for e in got}


def test_S3_11_exposures_as_they_stood_version_and_exploited():
    history()
    e4 = open_at(4)[("d3", "A1")]
    assert (e4["version"], e4["exploited"], e4["overdue"]) == ("1.0.0", False, False)
    e5 = open_at(5)[("d3", "A1")]
    assert (e5["version"], e5["exploited"], e5["overdue"]) == ("1.0.0", True, False)
    e10 = open_at(10)[("d3", "A1")]
    assert e10["version"] == "1.1.0" and e10["exploited"] is True
    assert open_at(30)[("d3", "A1")]["overdue"] is False
    assert open_at(31)[("d3", "A1")]["overdue"] is True


def test_S3_11_via_as_it_stood_and_fields_present():
    history()
    e = open_at(1)[("d3", "A1")]
    assert e["via"] == ["libz"]
    for field in ("deployment_id", "advisory_id", "ecosystem", "package", "version",
                  "opened_day", "fix_by", "exploited", "overdue", "via"):
        assert field in e


def test_S3_12_summary_as_of_day_counts_and_risk_by_that_day():
    history()
    s4 = get(OPS, "/summary", params={"as_of": 4}).json()
    assert (s4["day"], s4["open_exposures"], s4["overdue"], s4["exploited_open"], s4["risk"]) == \
        (4, 1, 0, 0, 1 * 80)
    s5 = get(OPS, "/summary", params={"as_of": 5}).json()
    assert (s5["day"], s5["exploited_open"], s5["risk"]) == (5, 1, 1 * 80 * 10)
    s31 = get(OPS, "/summary", params={"as_of": 31}).json()
    assert (s31["day"], s31["overdue"], s31["risk"]) == (31, 1, 1 * 80 * 10 * 5)


def test_S3_13_other_params_apply_with_as_of():
    history()
    team = get(T1, "/exposures", params={"as_of": 5}).json()["exposures"]
    assert [e["deployment_id"] for e in team] == ["d3"]
    assert get(T2, "/exposures", params={"as_of": 5}).json()["exposures"] == []
    assert get(T2, "/exposures", params={"as_of": 5, "deployment_id": "d3"}).status_code == 404
    lim = get(OPS, "/exposures", params={"as_of": 5, "limit": 1}).json()
    assert len(lim["exposures"]) == 1 and lim["has_more"] is False
    eco = get(OPS, "/exposures", params={"as_of": 5, "ecosystem": "heron"}).json()
    assert eco["exposures"] == []
    assert get(OPS, "/exposures", params={"as_of": 5, "after": "d3/A1"}).json()["exposures"] == []
    assert [e["advisory_id"] for e in get(OPS, "/exposures", params={
        "as_of": 5, "after": "d3/A0"}).json()["exposures"]] == ["A1"]


def test_S3_15_state_at_as_of_includes_only_days_up_to_it():
    """The advisory published on day 2 is absent at as_of 1 and present at as_of 2."""
    rq("libz", "1.0.0", day=0)
    rq("libz", "1.1.0", day=0)
    assert adv("A9", "libz", [{"introduced": None, "fixed": "1.1.0"}], day=2).status_code == 201
    assert scan("d3", 2, libz="1.0.0").status_code == 200
    assert ("d3", "A9") not in open_at(1)
    assert ("d3", "A9") in open_at(2)


# ---------- S3-14 deployment as_of ----------

def dep_history():
    rq("libz", "1.0.0")
    rq("libz", "1.1.0")
    assert scan("d3", 1, libz="1.0.0").status_code == 200
    assert post(OPS, "/deployments/d3/changes", {"criticality": 4, "day": 2,
                                                 "windows": [0]}).status_code == 200
    assert scan("d3", 3, libz="1.1.0").status_code == 200


def test_S3_14_deployment_as_it_stood():
    dep_history()
    d0 = get(OPS, "/deployments/d3", params={"as_of": 0}).json()["deployment"]
    assert d0["packages"] == [] and d0["last_scan_day"] is None and d0["criticality"] == 1
    d1 = get(OPS, "/deployments/d3", params={"as_of": 1}).json()["deployment"]
    assert d1["packages"] == [{"ecosystem": "wren", "package": "libz", "version": "1.0.0"}]
    assert d1["last_scan_day"] == 1 and d1["criticality"] == 1
    assert d1["windows"] == [0, 1, 2, 3, 4, 5, 6]
    d2 = get(OPS, "/deployments/d3", params={"as_of": 2}).json()["deployment"]
    assert d2["criticality"] == 4 and d2["windows"] == [0]
    assert d2["last_scan_day"] == 1 and d2["packages"][0]["version"] == "1.0.0"
    now = get(OPS, "/deployments/d3").json()["deployment"]
    assert now["last_scan_day"] == 3


def test_S3_14_deployment_as_of_validation_and_team_scope():
    dep_history()
    assert get(OPS, "/deployments/d3", params={"as_of": "abc"}).status_code == 422
    assert get(OPS, "/deployments/d3", params={"as_of": 99}).status_code == 422
    assert get(T2, "/deployments/d3", params={"as_of": 1}).status_code == 404
    assert get(T1, "/deployments/d3", params={"as_of": 1}).status_code == 200


# ---------- S3-16 export/import (own round trip; stage-2 and stage-1 imports in scripts) ----------

def test_S3_16_round_trip_keeps_requires_and_as_of_guard():
    rq("libz", "1.0.0")
    rq("api", "1.0.0", requires=[("libz", None, None)])
    adv("A1", "libz", [{"introduced": None, "fixed": None}])
    scan("d3", 0, api="1.0.0", libz="1.0.0")
    assert post(OPS, "/plans", {"day": 1, "slots": 1}).status_code == 201
    before = {"e": exposures(), "rel": get(OPS, "/summary").json()}
    doc = req("GET", "/_test/export", key=None, timeout=10).json()
    reset()
    assert req("POST", "/_test/import", json=doc, key=None, timeout=10).status_code == 204
    assert exposures() == before["e"]
    assert get(OPS, "/summary").json() == before["rel"]
    rel = get(OPS, "/deployments/d3").json()["deployment"]
    assert rel["packages"][0]["package"] in ("api", "libz")


def test_S3_16_bad_document_is_422_and_changes_nothing():
    rq("libz", "1.0.0")
    before = get(OPS, "/summary").json()
    assert req("POST", "/_test/import", json={"hello": "world"}, key=None,
               timeout=10).status_code == 422
    assert get(OPS, "/summary").json() == before


# ---------- S3-18 performance (quick sanity; the timing run uses world_3) ----------

def test_S3_18_new_read_paths_under_half_a_second():
    import time
    example_setup()
    for path, params in (("/exposures", {"as_of": 0}), ("/summary", {"as_of": 0}),
                         ("/deployments/d3", {"as_of": 0})):
        t = time.monotonic()
        r = get(OPS, path, params=params)
        assert r.status_code == 200, (path, r.text)
        assert time.monotonic() - t < 0.5, path
    t = time.monotonic()
    assert plan(0, 3).status_code == 201
    assert time.monotonic() - t < 0.5, "plan"
